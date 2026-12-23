/*
 * 千川追投批量助手 - 页面适配层
 * 只做两件事：读取页面数据（含悬停素材列读素材浮层里的素材ID）、按素材ID勾选素材行复选框。
 * 不填写任何表单字段，绝不点击任何“提交 / 发布 / 确定创建”类按钮。
 */
(function (root) {
  'use strict';

  var Core = root.QFCore;

  function norm(s) { return Core.norm(s); }

  function isVisible(el) {
    if (!el || !el.getClientRects || !el.getClientRects().length) return false;
    var cs = getComputedStyle(el);
    return cs.display !== 'none' && cs.visibility !== 'hidden';
  }

  /* ---------------------------- 表格识别 ---------------------------- */

  function cellText(c) {
    if (!c) return '';
    var t = norm(c.innerText || c.textContent);
    if (!t) {
      var inp = c.querySelector && c.querySelector('input:not([type=checkbox]):not([type=radio]),textarea');
      if (inp && inp.value) t = norm(inp.value);
    }
    return t;
  }

  function rowCellEls(tr) {
    var all = Array.prototype.slice.call(tr.children || []).filter(function (c) { return c.tagName === 'TD' || c.tagName === 'TH'; });
    var vis = all.filter(isVisible);
    return vis.length >= 2 ? vis : all;
  }

  /**
   * 找到可作为表头的候选行：
   *  1) 本表 thead 里的每一行（有的组件 thead 里会混入汇总行/占位行，必须逐行评估）
   *  2) 全部单元格为 TH 的行
   *  3) 表头、表体拆成两个 <table> 的组件（Semi / Arco 固定表头）——到外层容器里找真正的表头行
   *  4) 没有 thead 的普通表格：取最前面几行
   */
  function headerCandidateRows(table) {
    var rows = [];
    function add(tr) { if (tr && rows.indexOf(tr) === -1) rows.push(tr); }
    Array.prototype.forEach.call(table.querySelectorAll('thead tr'), add);
    var trs = Array.prototype.slice.call(table.querySelectorAll('tr')).filter(function (tr) { return tr.closest('table') === table; });
    trs.slice(0, 8).forEach(function (tr) {
      var cells = Array.prototype.slice.call(tr.children);
      if (cells.length && cells.every(function (c) { return c.tagName === 'TH'; })) add(tr);
    });
    if (!rows.length) {
      var scope = table.parentElement, depth = 0;
      while (scope && depth < 5 && !rows.length) {
        Array.prototype.forEach.call(scope.querySelectorAll('thead tr,[class*="table-header"] tr,[class*="Table-header"] tr,[class*="tableHeader"] tr'), function (tr) {
          if (tr.closest('table') === table) return;
          add(tr);
        });
        scope = scope.parentElement; depth++;
      }
    }
    trs.slice(0, 3).forEach(add);
    return rows;
  }

  function evaluateHeaderTexts(texts, extra) {
    var mapping = Core.mapHeaders(texts, extra);
    var keys = mapping.keys || [];
    var idKeys = 0;
    ['planName', 'planId', 'materials'].forEach(function (k) { if (mapping.headerMap[k] != null) idKeys++; });
    var junk = 0;
    texts.forEach(function (t) {
      if (!t || /^[\d.,%¥￥\/\\|+\-]+$/.test(t) || /^共\s*\d+\s*条/.test(t)) junk++;
    });
    // 识别到的身份字段（名称/ID/素材）权重最高；识别到的字段越多越好；数字、"/"、"共N条"等非表头内容扣分
    var score = idKeys * 30 + keys.length * 8 - junk * 12;
    return { headerMap: mapping.headerMap, keys: keys, idKeys: idKeys, junk: junk, score: score };
  }

  function bodyRowsOf(table) {
    var rows = Array.prototype.slice.call(table.querySelectorAll('tbody tr'));
    if (!rows.length) {
      rows = Array.prototype.slice.call(table.querySelectorAll('tr')).filter(function (tr) { return tr.closest('table') === table; });
    }
    return rows.filter(function (tr) { return tr.closest('table') === table && !tr.closest('thead') && isVisible(tr); });
  }

  function inspectTables(headerExtra) {
    var out = [];
    var allTables = Array.prototype.slice.call(document.querySelectorAll('table'));
    allTables.forEach(function (table) {
      if (!isVisible(table)) return;
      var bodyRows = bodyRowsOf(table);
      if (!bodyRows.length) return;

      var best = null;
      headerCandidateRows(table).forEach(function (tr) {
        var texts = rowCellEls(tr).map(cellText);
        if (texts.length < 2 || !texts.some(Boolean)) return;
        var ev = evaluateHeaderTexts(texts, headerExtra);
        if (!best || ev.score > best.ev.score ||
          (ev.score === best.ev.score && ev.keys.length > best.ev.keys.length) ||
          (ev.score === best.ev.score && ev.keys.length === best.ev.keys.length && ev.idKeys > best.ev.idKeys)) {
          best = { tr: tr, texts: texts, ev: ev };
        }
      });
      if (!best) return;
      // 至少要能认出 1 个身份字段（名称/ID/素材）+ 共 2 个字段，或者认出 3 个以上字段，才算数据表
      if (!(best.ev.idKeys >= 1 && best.ev.keys.length >= 2) && best.ev.keys.length < 3) return;

      var headerThead = best.tr.closest('thead');
      var rows = bodyRows.filter(function (tr) {
        if (tr === best.tr) return false;
        if (headerThead && tr.closest('thead') === headerThead) return false;
        if (tr.getAttribute('aria-hidden') === 'true') return false;
        var cells = Array.prototype.slice.call(tr.children);
        if (cells.length && cells.every(function (c) { return c.tagName === 'TH'; })) return false;
        return true;
      });
      if (!rows.length) return;
      out.push({
        table: table,
        headers: best.texts,
        headerMap: best.ev.headerMap,
        rows: rows,
        score: best.ev.score + Math.min(rows.length, 20),
        ev: best.ev
      });
    });
    out.sort(function (a, b) { return b.score - a.score; });
    return out;
  }

  /**
   * 把一行的单元格对齐到表头的列下标（处理 colspan；正文缺少开头的空勾选列时自动平移一列）
   */
  function alignRow(cells, headers) {
    var n = headers.length;
    var offset = (cells.length === n - 1 && headers[0] === '') ? 1 : 0;
    var texts = [], els = [];
    for (var i = 0; i < n; i++) { texts.push(''); els.push(null); }
    var col = offset, hasSpan = false;
    cells.forEach(function (c) {
      var cs = parseInt(c.getAttribute('colspan') || '1', 10) || 1;
      if (cs > 1) hasSpan = true;
      var t = cellText(c);
      for (var k = 0; k < cs; k++) {
        if (col + k < n) { if (k === 0) texts[col + k] = t; if (!els[col + k]) els[col + k] = c; }
      }
      col += cs;
    });
    return { texts: texts, els: els, hasSpan: hasSpan, cols: col };
  }

  var ID_ATTR_RE = /^(?:src|href|style|data-id|data-[a-z0-9-]*(?:material|video|vid|item|creative|aweme|log|track|param)[a-z0-9-]*|[a-z0-9-]*(?:material|video|creative|aweme)[a-z0-9-]*)$/i;

  function idsFromValue(v) {
    if (!v || v.length > 4000) return [];
    var out = [];
    try { out = Core.extractIds(decodeURIComponent(v)); } catch (e) { out = []; }
    if (!out.length) out = Core.extractIds(v);
    return out;
  }

  /**
   * 收集单元格里的长数字 ID。
   * broad=true 时扫描该元素上所有可能带素材/视频标识的属性（只在“素材”这一格用，避免把别的列 ID 误当素材ID）。
   */
  function collectAttrIds(cell, broad) {
    var ids = [];
    if (!cell) return ids;
    if (broad) {
      var all = [cell].concat(Array.prototype.slice.call(cell.querySelectorAll('*')));
      var limit = Math.min(all.length, 80);
      for (var i = 0; i < limit; i++) {
        var attrs = all[i].attributes || [];
        for (var a = 0; a < attrs.length; a++) {
          var nm = attrs[a].name || '';
          if (!ID_ATTR_RE.test(nm)) continue;
          ids = ids.concat(idsFromValue(attrs[a].value));
        }
      }
      return Core.uniq(ids);
    }
    var nodes = cell.querySelectorAll('img[src],a[href],video[src],source[src],[data-id],[data-material-id],[data-item-id],[data-video-id],[data-materialid],[data-videoid]');
    Array.prototype.forEach.call(nodes, function (n) {
      ['src', 'href', 'data-id', 'data-material-id', 'data-item-id', 'data-video-id', 'data-materialid', 'data-videoid'].forEach(function (a) {
        var v = n.getAttribute && n.getAttribute(a);
        if (v) ids = ids.concat(idsFromValue(v));
      });
    });
    return Core.uniq(ids);
  }

  /**
   * 采集当前视图（表格）里的数据
   * @returns {{ok:boolean, error?:string, headers?:string[], headerMap?:Object, records?:Array, tableRows?:number, diag?:Object}}
   */
  function scanPage(settings) {
    var extra = (settings && settings.headerOverrides) || {};
    var tables = inspectTables(extra);
    if (!tables.length) {
      var total = document.querySelectorAll('table').length;
      return {
        ok: false,
        error: total
          ? '当前页面有 ' + total + ' 个表格，但表头都没有匹配到“计划/任务名称、计划ID、素材、预算”等字段。可切换到“设置 → 表头补充关键词”补充，或把列表滚动到数据加载完成后再试。'
          : '当前页面没有找到数据表格（请确认列表已加载完成；若是详情/编辑表单，请改用“读取当前页表单”）。'
      };
    }
    var picked = tables[0];
    var headers = picked.headers, headerMap = picked.headerMap;
    if (headerMap.planName == null && headerMap.planId == null && headerMap.materials == null && headerMap.budget == null) {
      return {
        ok: false,
        headers: headers,
        error: '找到了表格，但表头里没有识别到“计划/任务名称、计划ID、素材ID、预算”等字段。识别到的表头：' + headers.join(' / ').slice(0, 200)
      };
    }

    var records = [];
    var matCells = {};       // rec.id -> 素材列 <td>（只用于随后逐行悬停读取素材浮层，不写入存储）
    var headerRowCount = 0;
    var skipped = 0;
    var currentGroupHeader = null;
    var rowShapes = {};
    var noteShape = function (key) { rowShapes[key] = (rowShapes[key] || 0) + 1; };

    picked.rows.forEach(function (tr, idx) {
      var rawCells = rowCellEls(tr);
      if (!rawCells.length) return;
      var textAll = norm(tr.innerText);
      if (!textAll) return;

      // 分组标题 / 汇总行（如“共13条任务”或“追投计划 … 追投计划ID: …”）
      var gh = Core.detectGroupHeader(textAll);
      if (gh) {
        headerRowCount++;
        currentGroupHeader = gh;
        return;
      }

      var aligned = alignRow(rawCells, headers);
      noteShape(rawCells.length + '格/' + aligned.cols + '列');
      if (aligned.hasSpan) { skipped++; return; }
      if (aligned.cols !== headers.length) { skipped++; return; }

      var matIdx = headerMap.materials;
      var extraIds = matIdx != null && aligned.els[matIdx] ? collectAttrIds(aligned.els[matIdx], true) : [];
      var rowIds = Core.uniq(collectAttrIds(tr).concat(Core.extractIds(textAll)));
      var parsed = Core.parseRow(aligned.texts, { headers: headers, headerMap: headerMap, extraIds: extraIds, rowIds: rowIds });
      if (!parsed.planId && parsed.name === '未命名计划') { skipped++; return; }

      var parsedPlanId = parsed.planId || ('name:' + parsed.name);
      var rec = {
        id: parsedPlanId,
        planId: parsed.planId || '',
        name: parsed.name,
        materialIds: parsed.materialIds,
        materialCount: parsed.materialCount || 0,
        materialsText: parsed.fields.materialsText || '',
        fields: parsed.fields,
        raw: parsed.raw,
        groupHeader: currentGroupHeader,
        source: 'list',
        pageUrl: location.href,
        capturedAt: Date.now(),
        checked: (function () { var cb = tr.querySelector('input[type=checkbox]'); return !!(cb && cb.checked); })(),
        rowIndex: idx
      };
      if (matIdx != null && aligned.els[matIdx]) matCells[rec.id] = aligned.els[matIdx];
      records.push(rec);
    });

    var result = {
      ok: true,
      headers: headers,
      headerMap: headerMap,
      records: records,
      matCells: matCells,
      tableRows: picked.rows.length,
      headerRowCount: headerRowCount,
      skippedRows: skipped,
      tableCount: tables.length,
      diag: { headerCols: headers.length, rowShapes: rowShapes, mapped: Object.keys(headerMap) }
    };
    if (!records.length) {
      result.ok = false;
      result.error = '表头已识别（' + headers.join(' / ').slice(0, 160) + '），但 ' + picked.rows.length + ' 行正文没有解析出计划（行结构：' +
        Object.keys(rowShapes).map(function (k) { return k + '×' + rowShapes[k]; }).join('、') + '，表头 ' + headers.length + ' 列）。可能列表还在加载，或页面列结构特殊；可把这段信息反馈给开发者适配。';
    }
    return result;
  }

  /* ---------------------------- 素材行 ---------------------------- */

  function classStr(el) {
    if (!el) return '';
    if (typeof el.className === 'string') return el.className;
    return (el.getAttribute && el.getAttribute('class')) || '';
  }

  // 页面自绘复选框的可视勾选标记（class/aria/data-*）。返回 true/false，认不出返回 null。
  // 真实千川/组件库（Arco/Semi 等）的勾选样式由外层元素的 checked 类或 aria-checked 决定，
  // 原生 input.checked 只是被浏览器切换了属性，不代表页面状态真的变了。
  function checkedMark(cb) {
    var el = cb, row = cb && cb.closest && cb.closest('tr'), depth = 0;
    while (el && el !== row && depth < 8) {
      if (el.getAttribute) {
        var aria = el.getAttribute('aria-checked');
        if (aria === 'true') return true;
        if (aria === 'false') return false;
        var ds = el.getAttribute('data-state');
        if (ds === 'checked') return true;
        if (ds === 'unchecked') return false;
        var dc = el.getAttribute('data-checked');
        if (dc === 'true') return true;
        if (dc === 'false') return false;
      }
      var cls = classStr(el);
      if (/(?:^|[\s_-])(?:is-)?checked(?:$|[\s_-])/i.test(cls)) return true;
      el = el.parentElement;
      depth++;
    }
    return null;
  }

  // 只要页面里任意复选框带可视勾选标记，就说明这页的“勾上了没有”由框架状态/class 决定，不能信原生 input.checked
  function pageUsesCheckedMark() {
    var inputs = document.querySelectorAll('input[type=checkbox]');
    for (var i = 0; i < inputs.length && i < 500; i++) {
      if (checkedMark(inputs[i]) !== null) return true;
    }
    return false;
  }

  function materialContainerOf(cb) {
    var container = cb.closest && cb.closest('tr');
    if (!container) {
      var p = cb.parentElement, depth = 0;
      while (p && depth < 7) {
        if (Core.extractIds(p.innerText || '').length) { container = p; break; }
        p = p.parentElement; depth++;
      }
    }
    return container || null;
  }

  function materialRowIds(container) {
    var text = norm(container.innerText || '');
    var ids = Core.extractIds(text);
    var nodes = container.querySelectorAll('img[src],a[href],video[src],[data-id],[data-material-id],[data-item-id]');
    Array.prototype.forEach.call(nodes, function (n) {
      ['src', 'href', 'data-id', 'data-material-id', 'data-item-id'].forEach(function (a) {
        var v = n.getAttribute && n.getAttribute(a);
        if (v) {
          var dec = v;
          try { dec = decodeURIComponent(v); } catch (e) {}
          ids = ids.concat(Core.extractIds(dec));
        }
      });
    });
    return { ids: Core.uniq(ids), text: text };
  }

  function scanMaterialRows() {
    var visualMode = pageUsesCheckedMark();
    var entries = [];
    Array.prototype.slice.call(document.querySelectorAll('input[type=checkbox]')).forEach(function (cb) {
      var container = materialContainerOf(cb);
      if (!container || !isVisible(container)) return;
      var extracted = materialRowIds(container);
      if (!extracted.ids.length) return;
      var cbVisible = isVisible(cb) || (cb.getClientRects && cb.getClientRects().length > 0);
      var existing = null;
      for (var i = 0; i < entries.length; i++) if (entries[i].el === container) { existing = entries[i]; break; }
      if (!existing) {
        entries.push({ el: container, checkbox: cb, cbVisible: cbVisible, ids: extracted.ids, text: extracted.text });
      } else if (cbVisible && !existing.cbVisible) {
        // 同一行有多个复选框时，优先用真正可见的那个（避免点到隐藏的装饰 input）
        existing.checkbox = cb; existing.cbVisible = true;
      }
    });
    return entries.map(function (e) {
      var mark = visualMode ? checkedMark(e.checkbox) : null;
      var checked = visualMode ? (mark === true) : !!e.checkbox.checked;
      return {
        ids: e.ids, checked: checked, visual: visualMode, mark: mark,
        text: e.text.slice(0, 90), checkbox: e.checkbox, el: e.el, visible: true
      };
    });
  }

  function setNativeChecked(cb, val) {
    try {
      var desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'checked');
      if (desc && desc.set) desc.set.call(cb, !!val); else cb.checked = !!val;
    } catch (e) { try { cb.checked = !!val; } catch (e2) {} }
  }

  function fireClickSequence(cb, rowEl) {
    // 兜底：某些组件把 onClick 绑在外层 label / 自绘框上，按真实指针顺序补发一次（只发一次，不点任何提交类按钮）
    var target = cb;
    var p = cb.parentElement, d = 0;
    while (p && p !== rowEl && d < 5) {
      var cls = classStr(p), role = p.getAttribute && (p.getAttribute('role') || '');
      if (/checkbox|check-box|check_item/i.test(cls) || /checkbox/i.test(role) || p.tagName === 'LABEL') { target = p; break; }
      p = p.parentElement; d++;
    }
    var rect = target.getBoundingClientRect();
    var x = Math.round(rect.left + rect.width / 2), y = Math.round(rect.top + rect.height / 2);
    ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].forEach(function (type) {
      try {
        if (/^pointer/.test(type) && typeof PointerEvent === 'function') {
          target.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, view: window, clientX: x, clientY: y, button: 0, buttons: type === 'pointerdown' ? 1 : 0, pointerType: 'mouse', isPrimary: true }));
        } else {
          target.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, view: window, clientX: x, clientY: y, button: 0, buttons: type === 'mousedown' ? 1 : 0 }));
        }
      } catch (e) {}
    });
  }

  async function waitRowChecked(tid, timeout) {
    var deadline = Date.now() + (timeout || 800);
    for (;;) {
      await sleep(60);
      var rr = scanMaterialRows().filter(function (r) { return r.ids.indexOf(tid) !== -1; })[0];
      if (rr && rr.checked) return true;
      if (Date.now() >= deadline) return false;
    }
  }

  function rowDebugHint(row) {
    var out = [];
    try {
      out.push('input=' + String(row.checkbox.outerHTML || '').slice(0, 110));
      var p = row.checkbox.parentElement, n = 0;
      while (p && p !== row.el && n < 4) {
        var cls = (typeof p.className === 'string' ? p.className : '').split(/\s+/).filter(Boolean).slice(0, 3).join('.');
        out.push('up' + n + '=' + p.tagName.toLowerCase() + (cls ? '.' + cls : ''));
        p = p.parentElement; n++;
      }
    } catch (e) {}
    return out.join(' | ').slice(0, 260);
  }

  // 读页面自己的“已选 N 个视频/素材”数量（素材列表工具栏上一般都有），用来交叉验证勾选是不是真的生效
  function readPageSelectedCount() {
    try {
      var t = document.body ? (document.body.innerText || '') : '';
      if (!t) return null;
      var re = /已选\s*(\d+)\s*(?:个|项|条)\s*(?:视频|素材|创意|计划|任务)?/g, m;
      while ((m = re.exec(t))) {
        var n = parseInt(m[1], 10);
        if (!isNaN(n)) return n;
      }
    } catch (e) {}
    return null;
  }

  async function waitSelectedCountUp(before, timeout) {
    if (before == null) return null;
    var deadline = Date.now() + (timeout || 460);
    for (;;) {
      var cur = readPageSelectedCount();
      if (cur != null && cur > before) return cur;
      if (Date.now() >= deadline) return cur;
      await sleep(70);
    }
  }

  async function clickRowAndVerify(row, tid, tset) {
    var cb = row.checkbox;
    var beforeNative = !!cb.checked;
    var beforeCount = readPageSelectedCount();
    try { cb.focus({ preventScroll: true }); } catch (e) {}
    try { cb.click(); } catch (e) {}
    var ok = await waitRowChecked(tid, 800);
    if (!ok) {
      // 第一次没让页面真的勾上：把原生状态恢复后，改在外层自绘复选框上按指针顺序点一次（仅兜底一次）
      var cur = scanMaterialRows().filter(function (r) { return r.ids.indexOf(tid) !== -1; })[0];
      if (cur && !cur.checked) {
        setNativeChecked(cur.checkbox, beforeNative);
        fireClickSequence(cur.checkbox, cur.el);
        ok = await waitRowChecked(tid, 800);
      }
    }
    if (ok) {
      // 等页面状态稳定后再确认一次，避免“刚点完瞬间是勾的、下一帧又被重渲染回去”
      await sleep(140);
      var rr = scanMaterialRows().filter(function (r) { return r.ids.indexOf(tid) !== -1; })[0];
      if (rr && rr.checked) {
        // 与页面自己的“已选 N 个…”交叉验证：DOM 看起来勾了但页面计数没涨，说明只是假勾/页面没接受
        if (beforeCount != null) {
          var afterCount = await waitSelectedCountUp(beforeCount, 480);
          if (afterCount != null && afterCount <= beforeCount) {
            return {
              ok: false, ids: [],
              reason: '点了复选框、样式也像勾上了，但页面“已选 ' + beforeCount + ' 个”没有增加（页面实际没选中）',
              hint: rowDebugHint(rr)
            };
          }
        }
        return { ok: true, ids: rr.ids.filter(function (id) { return tset[id]; }) };
      }
    }
    return { ok: false, ids: [], reason: '点击后页面没有变成已勾选', hint: rowDebugHint(row) };
  }

  async function waitRowUnchecked(tid, timeout) {
    var deadline = Date.now() + (timeout || 800);
    for (;;) {
      await sleep(60);
      var rr = scanMaterialRows().filter(function (r) { return r.ids.indexOf(tid) !== -1; })[0];
      if (rr && !rr.checked) return true;
      if (Date.now() >= deadline) return false;
    }
  }

  // 取消勾选一行并确认页面真的取消（视觉状态 + 页面“已选 N 个”减少），点后没生效同样兜底一次
  async function uncheckRowAndVerify(row, tid) {
    var cb = row.checkbox;
    var beforeNative = !!cb.checked;
    var beforeCount = readPageSelectedCount();
    try { cb.focus({ preventScroll: true }); } catch (e) {}
    try { cb.click(); } catch (e) {}
    var ok = await waitRowUnchecked(tid, 800);
    if (!ok) {
      var cur = scanMaterialRows().filter(function (r) { return r.ids.indexOf(tid) !== -1; })[0];
      if (cur && cur.checked) {
        setNativeChecked(cur.checkbox, beforeNative);
        fireClickSequence(cur.checkbox, cur.el);
        ok = await waitRowUnchecked(tid, 800);
      }
    }
    if (ok) {
      await sleep(140);
      var rr = scanMaterialRows().filter(function (r) { return r.ids.indexOf(tid) !== -1; })[0];
      if (rr && !rr.checked) {
        if (beforeCount != null) {
          var deadline = Date.now() + 480;
          var curCount = readPageSelectedCount();
          while (curCount != null && curCount >= beforeCount && Date.now() < deadline) {
            await sleep(70);
            curCount = readPageSelectedCount();
          }
          if (curCount != null && curCount >= beforeCount) {
            return {
              ok: false, ids: [],
              reason: '点了取消勾选、样式也像取消了，但页面“已选 ' + beforeCount + ' 个”没有减少（页面实际没取消）',
              hint: rowDebugHint(rr)
            };
          }
        }
        return { ok: true, ids: rr.ids };
      }
    }
    return { ok: false, ids: [], reason: '点击后页面没有取消勾选', hint: rowDebugHint(row) };
  }

  /**
   * 按素材ID勾选当前页素材行（只勾选，不提交）。
   * 真实千川页面的复选框由页面框架状态控制：一次性连续点 6 个，页面往往只认 1 个，
   * 其余原生 input.checked 被浏览器改成 true 但页面并没选中（“幽灵勾选”）。
   * 所以这里改为：每次只点一行 → 等页面可视状态真的变成已勾选并稳定 → 再重新扫描 DOM 点下一行；
   * 点完未生效的绝不谎报成功，放在 clickFailed 里。
   * 默认（opts.uncheckExtra !== false）还会把页面上“已勾选但不属于本次目标”的素材逐个取消勾选，
   * 让页面“已选 N 个”与目标素材一致；取消未生效的放在 uncheckFailed 里。
   * @param {string[]} targetIds
   * @param {boolean} [dryRun]
   * @param {{onProgress?:function(number, number, string, string), uncheckExtra?:boolean}} [opts]
   * @returns {Promise<Object>} audit（含 clicked / clickFailed / unchecked / uncheckFailed / alreadyChecked / matched / missingOnPage / extraChecked / pageIds / rowCount）
   */
  async function checkMaterials(targetIds, dryRun, opts) {
    opts = opts || {};
    var targets = Core.uniq(targetIds || []);
    var tset = {};
    targets.forEach(function (id) { tset[id] = 1; });
    var initialRows = scanMaterialRows();
    var unchecked = [], uncheckFailed = [], uncheckFailedInfo = [];
    function finish(rowsAfter, clicked, clickFailed, failInfos) {
      var audit = Core.auditMaterials(targets, rowsAfter);
      audit.clicked = clicked || [];
      audit.clickFailed = clickFailed || [];
      audit.clickFailedInfo = failInfos || [];
      audit.unchecked = unchecked || [];
      audit.uncheckFailed = uncheckFailed || [];
      audit.uncheckFailedInfo = uncheckFailedInfo || [];
      var failSet = {};
      (clickFailed || []).forEach(function (id) { failSet[id] = 1; });
      // 点击后未生效的素材不算“已勾选/原本已勾选”，避免面板与日志再次出现“明明没勾上却显示已勾选”
      audit.alreadyChecked = (audit.alreadyChecked || []).filter(function (id) { return !failSet[id]; });
      audit.rowCount = rowsAfter.length;
      audit.pageIds = Core.uniq([].concat.apply([], rowsAfter.map(function (r) { return r.ids; })));
      return audit;
    }
    if (dryRun) return finish(initialRows, [], []);

    // 先取消“已勾选但不属于本次目标”的素材（逐个确认真的取消、页面已选数同步减少）
    if (opts.uncheckExtra !== false) {
      for (var e = 0; e < initialRows.length; e++) {
        var er = initialRows[e];
        if (!er.checked) continue;
        var isTargetRow = er.ids.some(function (id) { return !!tset[id]; });
        if (isTargetRow) continue;
        var etid = er.ids[0];
        if (!etid) continue;
        var erow = scanMaterialRows().filter(function (r) { return r.ids.indexOf(etid) !== -1; })[0];
        if (!erow || !erow.checked) continue;
        var ures = await uncheckRowAndVerify(erow, etid);
        if (ures.ok) {
          ures.ids.forEach(function (id) { if (!tset[id] && unchecked.indexOf(id) === -1) unchecked.push(id); });
        } else {
          erow.ids.forEach(function (id) { if (!tset[id] && uncheckFailed.indexOf(id) === -1) uncheckFailed.push(id); });
          uncheckFailedInfo.push({ id: etid, reason: ures.reason || '点击后页面没有取消勾选', hint: ures.hint || '' });
        }
      }
    }

    var initiallyChecked = {};
    initialRows.forEach(function (r) {
      if (r.checked) r.ids.forEach(function (id) { if (tset[id]) initiallyChecked[id] = 1; });
    });

    var clicked = [], clickFailed = [], clickFailedInfo = [];
    var done = 0, total = targets.length;
    function report(id, state) {
      done++;
      if (opts.onProgress) { try { opts.onProgress(done, total, id, state); } catch (e) {} }
    }

    for (var i = 0; i < targets.length; i++) {
      var tid = targets[i];
      if (initiallyChecked[tid]) { report(tid, 'already'); continue; }
      var rows = scanMaterialRows();
      var row = rows.filter(function (r) { return r.ids.indexOf(tid) !== -1; })[0];
      if (!row) { report(tid, 'missing'); continue; }
      if (row.checked) { report(tid, 'already'); continue; } // 同一行刚才已经勾上，或页面状态已勾选
      var res = await clickRowAndVerify(row, tid, tset);
      if (res.ok) {
        res.ids.forEach(function (id) {
          if (tset[id] && !initiallyChecked[id] && clicked.indexOf(id) === -1) clicked.push(id);
        });
        report(tid, 'ok');
      } else {
        if (clickFailed.indexOf(tid) === -1) clickFailed.push(tid);
        clickFailedInfo.push({ id: tid, reason: res.reason || '点击后页面没有变成已勾选', hint: res.hint || '' });
        report(tid, 'failed');
      }
    }
    await sleep(280);
    return finish(scanMaterialRows(), clicked, clickFailed, clickFailedInfo);
  }

  /* ---------------------- 素材浮层读取（悬停素材列 → 浮层里的素材ID） ---------------------- */
  /*
   * 真实追投任务列表的素材列只显示缩略图 + “共6条视频”，单个素材的“素材ID”只有在鼠标悬停素材列时
   * 展开的浮层里才有。真实页面里浮层的结构/文案/出现时机并不固定（可能先是 loading 再异步填数据，
   * 也可能标签写成“视频ID/编号”），所以这里不只看“含素材ID的现成文字”，而是：
   *   1) 悬停前挂 MutationObserver，记录悬停后新出现/变化的 DOM 节点；
   *   2) 只要新节点是可见的浮层（不在表格正文、不在扩展面板），就收集它的文本；
   *   3) 文本先按“素材ID: 数字”解析，再按“素材ID/视频ID/编号 + 数字”，最后按任意 14–25 位数字兜底；
   *   4) 同时兼容页面里本来就存在的“素材ID”浮层（例如演示页的 portal）。
   * 全程只悬停/移开/按 Esc/点空白，不点击任何按钮或链接。
   */

  var POP_TIMEOUT = 3200; // 等浮层出现（含异步加载）的上限；真实页面接口慢时给足时间

  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  function inHelper(el) {
    return !!(el && el.closest && el.closest('#qf-helper-host'));
  }

  function fireMouse(el, type, related, x, y) {
    if (!el || !el.dispatchEvent) return;
    var bubble = !/(enter|leave)$/.test(type);
    var init = {
      bubbles: bubble, cancelable: true, view: window,
      clientX: x || 0, clientY: y || 0, relatedTarget: related || null,
      button: 0, buttons: 0
    };
    try {
      var ev;
      if (/^pointer/.test(type) && typeof PointerEvent === 'function') {
        init.pointerType = 'mouse';
        init.isPrimary = true;
        ev = new PointerEvent(type, init);
      } else {
        ev = new MouseEvent(type, init);
      }
      el.dispatchEvent(ev);
    } catch (e) {}
  }

  // 一行里可能触发素材浮层的元素：素材格本身、“共N条视频”文字所在祖先链、缩略图/媒体组件的祖先链
  function hoverTargets(cell) {
    var out = [];
    function add(el) { if (el && out.indexOf(el) === -1 && (el === cell || cell.contains(el))) out.push(el); }
    function addChain(el, maxUp) {
      var chain = [], cur = el, n = 0;
      while (cur && n < (maxUp || 12)) { chain.push(cur); if (cur === cell) break; cur = cur.parentElement; n++; }
      for (var i = chain.length - 1; i >= 0; i--) add(chain[i]);
    }
    add(cell);
    var all = Array.prototype.slice.call(cell.querySelectorAll('*'));
    var countEl = null;
    for (var i = 0; i < all.length && i < 160; i++) {
      var t = (all[i].textContent || '').replace(/\s+/g, ' ').trim();
      if (/^共\s*\d+\s*条/.test(t) && t.length <= 14) countEl = all[i]; // 取最深/最后一个匹配
    }
    var seeds = [];
    if (countEl) seeds.push(countEl);
    Array.prototype.slice.call(cell.querySelectorAll('img,video,canvas,picture,[data-auto-id*="media"],[data-auto-id*="material"],[data-e2e*="media"]')).slice(0, 4).forEach(function (x) { seeds.push(x); });
    if (!seeds.length && cell.firstElementChild) seeds.push(cell.firstElementChild);
    seeds.forEach(function (s) { addChain(s, 10); });
    // 再补一层“浅层叶子后代”：有些页面的浮层触发器绑在某个不在上面链路里的小组件（计数容器、图标按钮等）上
    var extra = 0;
    Array.prototype.slice.call(cell.querySelectorAll('*')).forEach(function (el) {
      if (out.length >= 34 || extra >= 18) return;
      if (el.children && el.children.length > 3) return;
      if (out.indexOf(el) === -1) { out.push(el); extra++; }
    });
    return out.slice(0, 34);
  }

  function hoverAll(targets) {
    targets.forEach(function (el) {
      var r = el.getBoundingClientRect();
      var x = Math.round(r.left + Math.min(r.width / 2, 24)), y = Math.round(r.top + Math.min(r.height / 2, 16));
      ['pointerover', 'mouseover', 'mouseenter', 'pointerenter'].forEach(function (t) {
        fireMouse(el, t, document.body, x, y);
      });
      var r2 = el.getBoundingClientRect();
      fireMouse(el, 'mousemove', document.body, Math.round(r2.left + r2.width / 2), Math.round(r2.top + r2.height / 2));
    });
  }

  function unhoverAll(targets, related) {
    related = related || document.body;
    targets.slice().reverse().forEach(function (el) {
      ['mouseout', 'mouseleave', 'pointerout', 'pointerleave'].forEach(function (t) {
        fireMouse(el, t, related, 1, 1);
      });
    });
  }

  // 浮层候选的“强特征”：fixed 定位 / tooltip 等 role / class·id·data-* 里带 popover/tooltip/drawer 等字样
  function overlayHint(el) {
    if (!el || el.nodeType !== 1 || inHelper(el)) return false;
    var cs;
    try { cs = getComputedStyle(el); } catch (e) { return false; }
    if (cs.position === 'fixed') return true;
    var role = (el.getAttribute('role') || '').toLowerCase();
    if (/^(tooltip|dialog|menu|listbox|alertdialog|tree|grid)$/.test(role)) return true;
    var cls = typeof el.className === 'string' ? el.className : ((el.className && el.className.baseVal) || '');
    var hint = cls + ' ' + (el.id || '') + ' ' + (el.getAttribute('data-auto-id') || '') + ' ' + (el.getAttribute('data-testid') || '') + ' ' + (el.getAttribute('data-e2e') || '') + ' ' + (el.getAttribute('aria-label') || '');
    return /(popover|tooltip|dropdown|popper|drawer|modal|overlay|portal|trigger|layer|floating|popup|picker|preview|oc-.*(?:popup|layer|panel|tip))/i.test(hint);
  }

  function isFloatingLayer(el) {
    if (!el || el.nodeType !== 1) return false;
    if (overlayHint(el)) return true;
    var cs;
    try { cs = getComputedStyle(el); } catch (e) { return false; }
    return cs.position === 'fixed' || cs.position === 'absolute';
  }

  // 悬停期间监听新出现/变化的节点（浮层无论叫什么、用什么标签都能抓到）
  function startOverlayWatch() {
    var entries = [];
    function push(n) { if (n && n.nodeType === 1 && entries.length < 700) entries.push(n); }
    var mo = new MutationObserver(function (muts) {
      for (var i = 0; i < muts.length; i++) {
        var mu = muts[i];
        if (mu.type === 'childList') {
          for (var a = 0; a < mu.addedNodes.length; a++) {
            var n = mu.addedNodes[a];
            if (n.nodeType === 1) push(n);
            else if (n.nodeType === 3 && n.parentElement) push(n.parentElement);
          }
        } else if (mu.type === 'characterData') {
          push(mu.target.parentElement);
        } else if (mu.type === 'attributes') {
          push(mu.target);
        }
      }
    });
    try {
      mo.observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['style', 'class', 'hidden', 'aria-hidden', 'open'] });
    } catch (e) {}
    return { nodes: entries, stop: function () { try { mo.disconnect(); } catch (e) {} } };
  }

  function addedRoots(watch, cell) {
    var roots = [];
    var list = watch ? watch.nodes.slice() : [];
    for (var i = 0; i < list.length && roots.length < 4; i++) {
      var el = list[i];
      if (!el || el.nodeType !== 1 || !document.documentElement.contains(el)) continue;
      if (inHelper(el)) continue;
      if (cell && el.contains(cell)) continue;
      if (cell && cell.contains(el) && !isFloatingLayer(el)) continue; // 素材格内新冒出来的浮层（绝对/固定定位）也要
      if (!isVisible(el)) continue;
      var t = el.innerText || '';
      if (!t || t.length > 9000) continue;
      if (el.closest('table') && !isFloatingLayer(el)) continue; // 表格正文里单元格自己的刷新不算浮层
      if (roots.some(function (r) { return r.contains(el); })) continue;
      roots = roots.filter(function (r) { return !el.contains(r); });
      roots.push(el);
    }
    return roots;
  }

  function clipText(s, n) {
    s = String(s == null ? '' : s);
    return s.length > n ? s.slice(0, n) + '…' : s;
  }

  // 从一组浮层根节点的文本里解析素材（带排除 ID，如当前行的计划ID）
  function readRoots(roots, excludeIds) {
    var texts = [];
    (roots || []).forEach(function (r) {
      if (r && document.documentElement.contains(r)) {
        var t = r.innerText || '';
        if (t) texts.push(t);
      }
    });
    var text = texts.join('\n');
    var items = Core.parseMaterialOverlayText(text, { excludeIds: excludeIds || [] });
    return { roots: roots || [], text: text, items: items, ids: items.map(function (x) { return x.id; }) };
  }

  // 页面里现成的含“素材ID / 视频ID”的可见浮层（不在表格里），兼容 portal 常驻/演示页
  function popoverHits() {
    var hits = [];
    if (!document.body || !document.createTreeWalker) return hits;
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null, false);
    var node;
    while ((node = walker.nextNode())) {
      var v = node.nodeValue || '';
      if (!/(素材|视频|创意|作品)\s*I[Dd]/.test(v)) continue;
      var el = node.parentElement;
      if (!el || inHelper(el) || (el.closest && el.closest('script,style,noscript'))) continue;
      var cand = null, cur = el;
      for (var up = 0; cur && up < 6; up++, cur = cur.parentElement) {
        if (cur === document.body || cur === document.documentElement) break;
        if (cur.closest && cur.closest('table') && !isFloatingLayer(cur)) break; // 正文表格里的素材列不算浮层（浮层本身绝对/固定定位的除外）
        var it = cur.innerText || '';
        if (it.length > 6000) break;
        if (/\d{12,25}/.test(it)) { cand = cur; break; }
      }
      if (!cand || !isVisible(cand)) continue;
      if (hits.indexOf(cand) === -1) hits.push(cand);
    }
    return hits;
  }

  function snapshotTextPopover(excludeIds) {
    var hits = popoverHits();
    if (!hits.length) return null;
    var root = hits[0].parentElement, guard = 0;
    while (root && guard++ < 10 && root !== document.body && root !== document.documentElement &&
      !hits.every(function (h) { return root.contains(h); })) root = root.parentElement;
    if (root === document.body || root === document.documentElement) root = null;
    if (root && (root.innerText || '').length > 6000) root = null;
    var roots = root ? [root] : hits.slice(0, 3);
    var s = readRoots(roots, excludeIds);
    if (!s.items.length) {
      s = readRoots(hits.slice(0, 6), excludeIds);
    }
    return s.items.length ? s : null;
  }

  function currentOverlay(watch, cell, excludeIds) {
    var roots = addedRoots(watch, cell);
    if (roots.length) {
      var a = readRoots(roots, excludeIds);
      if (a.items.length) return a;
    }
    return snapshotTextPopover(excludeIds);
  }

  // 浮层内部（或紧邻祖先）可滚动的列表容器；用滚动补全被虚拟列表/懒渲染藏起来的素材
  function findPopoverScrollers(snap) {
    if (!snap) return [];
    var list = [];
    function add(el) { if (el && list.indexOf(el) === -1) list.push(el); }
    function overflowOk(el) {
      if (!el || el === document.body || el === document.documentElement) return false;
      if (el.clientHeight < 24 || el.clientHeight > 720) return false;
      if (el.scrollHeight <= el.clientHeight + 8) return false;
      var cs = getComputedStyle(el);
      return /(auto|scroll|overlay)/.test(cs.overflowY);
    }
    (snap.roots || []).forEach(function (root) {
      var cur = root, n = 0;
      while (cur && cur !== document.body && n < 8) { if (overflowOk(cur)) { add(cur); break; } cur = cur.parentElement; n++; }
      var all = root.querySelectorAll ? root.querySelectorAll('*') : [];
      for (var i = 0; i < all.length && i < 320; i++) if (overflowOk(all[i])) add(all[i]);
    });
    return list.slice(0, 2);
  }

  async function collectPopoverItems(snap, expected, excludeIds) {
    var map = {}, items = [];
    function merge(list) {
      (list || []).forEach(function (it) {
        if (!it || !it.id || map[it.id]) return;
        map[it.id] = 1; items.push(it);
      });
    }
    merge(snap.items);
    var scrolled = false;
    var scrollers = findPopoverScrollers(snap);
    for (var si = 0; si < scrollers.length; si++) {
      if (expected && items.length >= expected) break;
      var sc = scrollers[si];
      var orig = sc.scrollTop;
      var maxTop = Math.max(0, sc.scrollHeight - sc.clientHeight);
      var step = Math.max(48, Math.floor(sc.clientHeight * 0.75));
      scrolled = true;
      for (var pos = step; ; pos += step) {
        var top = Math.min(pos, maxTop);
        sc.scrollTop = top;
        await sleep(160);
        merge(readRoots(snap.roots, excludeIds).items);
        if (expected && items.length >= expected) break;
        if (top >= maxTop) break;
      }
      sc.scrollTop = orig;
      await sleep(90);
    }
    return { items: items, ids: items.map(function (x) { return x.id; }), scrolled: scrolled };
  }

  // 关闭素材浮层：先把“鼠标”移开；还在就按 Esc；还在就点一下 body 空白（不是任何按钮/链接）
  async function dismissPopovers(triggers) {
    if (triggers && triggers.length) unhoverAll(triggers);
    await sleep(110);
    if (!snapshotTextPopover()) {
      fireMouse(document.body, 'mousemove', document.documentElement, 1, 1);
      await sleep(80);
      if (!snapshotTextPopover()) return true;
    }
    ['pointerover', 'mouseover', 'mousemove'].forEach(function (t) { fireMouse(document.body, t, document.documentElement, 1, 1); });
    await sleep(140);
    if (!snapshotTextPopover()) return true;
    try {
      [document, document.body].forEach(function (t) {
        t.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true }));
        t.dispatchEvent(new KeyboardEvent('keyup', { key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true }));
      });
    } catch (e) {}
    await sleep(140);
    if (!snapshotTextPopover()) return true;
    try {
      ['mousedown', 'mouseup', 'click'].forEach(function (t) {
        document.body.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window, button: 0, clientX: 1, clientY: 1 }));
      });
    } catch (e) {}
    await sleep(170);
    return !snapshotTextPopover();
  }

  /**
   * 读取某一行的素材浮层（悬停 → 等浮层 → 收集 → 关闭）
   * @param {Element} cell 素材列 <td>
   * @param {Object} opts {expected: 素材列“共N条视频”的 N, timeout, excludeIds}
   * @returns {Promise<{ok:boolean, items:Array, ids:string[], error?:string, probe?:Object}>}
   */
  async function readCellMaterialPopover(cell, opts) {
    opts = opts || {};
    var expected = opts.expected || 0;
    var timeout = opts.timeout || POP_TIMEOUT;
    var excludeIds = (opts.excludeIds || []).slice();
    if (!cell || !document.documentElement.contains(cell)) return { ok: false, items: [], ids: [], error: '该行已不在当前页面' };
    var triggers = hoverTargets(cell);
    if (!triggers.length) return { ok: false, items: [], ids: [], error: '素材单元格已不在页面上' };

    // 素材格在视口外时先轻轻滚进来（nearest 最小滚动），保证浮层定位/懒加载能触发
    try {
      var r = cell.getBoundingClientRect();
      if (r.width && r.height && (r.bottom < 80 || r.top > window.innerHeight - 40)) {
        cell.scrollIntoView({ block: 'center', inline: 'nearest' });
        await sleep(200);
        triggers = hoverTargets(cell);
      }
    } catch (e) {}

    await dismissPopovers();
    var pre = snapshotTextPopover(excludeIds);
    var preKey = pre ? pre.ids.slice().sort().join(',') : '';
    var startedAt = Date.now();
    var st = { sawText: '', sawNodes: 0, sawOverlay: false, totalNodes: 0 };

    async function pollPhase(triggersList, watch, deadline, stopOnOverlayText) {
      hoverAll(triggersList);
      var snap = null;
      while (Date.now() < deadline) {
        await sleep(70);
        var t0 = triggersList[triggersList.length - 1] || cell;
        if (t0 && t0.getBoundingClientRect) {
          var r0 = t0.getBoundingClientRect();
          fireMouse(t0, 'mousemove', document.body, Math.round(r0.left + r0.width / 2), Math.round(r0.top + r0.height / 2));
        }
        var roots = addedRoots(watch, cell);
        if (roots.length) {
          var rr = readRoots(roots, excludeIds);
          if (rr.text) { st.sawText = rr.text; st.sawNodes = watch.nodes.length; }
          if (rr.items.length) {
            st.sawOverlay = true;
            if (!(preKey && rr.ids.slice().sort().join(',') === preKey)) { snap = rr; break; }
          } else if (rr.text && /\d/.test(rr.text)) {
            st.sawOverlay = true; // 出现了浮层但可能还在 loading / 暂未解析到 ID，继续等到超时
          }
        }
        var s = snapshotTextPopover(excludeIds);
        if (s && s.items.length && !(preKey && s.ids.slice().sort().join(',') === preKey)) { snap = s; break; }
        if (stopOnOverlayText && st.sawOverlay) break;
      }
      return snap;
    }

    // 第 1 轮：直接在素材格及其常见触发器上模拟悬停
    var watch = startOverlayWatch();
    var phase1End = startedAt + Math.min(timeout, 1900);
    var snap = await pollPhase(triggers, watch, phase1End, true);
    watch.stop();
    st.totalNodes = Math.max(st.totalNodes, watch.nodes.length);

    // 第 2 轮（第 1 轮完全没看到浮层时）：先彻底关掉旧浮层、把素材格滚到视口正中间，
    // 再对素材格内所有浅层后代重新派发一遍悬停事件（有些行浮层触发器绑得深/位置被吸顶表头挡住）
    if (!snap && !st.sawOverlay) {
      await dismissPopovers(triggers);
      try {
        var r2 = cell.getBoundingClientRect();
        if (r2.width && r2.height) {
          cell.scrollIntoView({ block: 'center', inline: 'center' });
          await sleep(260);
        }
      } catch (e) {}
      triggers = hoverTargets(cell);
      await dismissPopovers();
      var pre2 = snapshotTextPopover(excludeIds);
      if (pre2) preKey = pre2.ids.slice().sort().join(',');
      var watch2 = startOverlayWatch();
      var phase2End = Math.max(Date.now() + 1500, startedAt + timeout + 900);
      // 额外补一次 pointermove/pointerenter，有些组件库靠它触发
      triggers.forEach(function (el) {
        var rr0 = el.getBoundingClientRect();
        fireMouse(el, 'pointermove', document.body, Math.round(rr0.left + rr0.width / 2), Math.round(rr0.top + rr0.height / 2));
      });
      snap = await pollPhase(triggers, watch2, phase2End, false);
      watch = watch2;
      watch.stop();
      st.totalNodes = Math.max(st.totalNodes, watch2.nodes.length);
    } else if (snap) {
      // 第 1 轮已经看到浮层文本（比如 loading）但还没出 ID 时，继续在同一 watch 上等到总超时
      if (!snap && st.sawOverlay) {
        var watch3 = startOverlayWatch();
        snap = await pollPhase(triggers, watch3, startedAt + timeout + 500, false);
        if (snap) { watch = watch3; watch.stop(); }
        else watch3.stop();
      }
    }

    if (!snap && st.sawOverlay) {
      // 出现过浮层文本（loading 等）但到点还没解析出 ID：再给一次最后机会
      var watch4 = startOverlayWatch();
      snap = await pollPhase(triggers, watch4, Date.now() + 1600, false);
      if (snap) { watch = watch4; watch.stop(); } else watch4.stop();
    }

    if (!snap) {
      var finalRoots = addedRoots(watch, cell);
      var finalText = st.sawText || readRoots(finalRoots, excludeIds).text || '';
      var probe = {
        ms: Date.now() - startedAt, timeout: timeout, newNodes: Math.max(st.sawNodes, st.totalNodes || 0),
        sawOverlay: !!(st.sawOverlay || finalText), text: clipText(finalRoots.map(function (r) { return r.innerText || ''; }).join('\n') || finalText, 500)
      };
      await dismissPopovers(triggers);
      return {
        ok: false, items: [], ids: [], probe: probe,
        error: probe.sawOverlay ? '悬停后出现了浮层，但没从里面解析到素材ID' : '悬停素材列后没有出现素材浮层（重试了整格悬停）'
      };
    }
    await sleep(120);
    var again = currentOverlay(watch, cell, excludeIds);
    if (again && again.items.length) snap = again;
    var got = await collectPopoverItems(snap, expected, excludeIds);
    await dismissPopovers(triggers);
    return {
      ok: got.items.length > 0, items: got.items, ids: got.ids, scrolled: got.scrolled,
      probe: { ms: Date.now() - startedAt, timeout: timeout, newNodes: st.totalNodes || 0, sawOverlay: true, text: clipText(snap.text || '', 300) },
      error: got.items.length ? '' : '浮层里没有解析到素材ID'
    };
  }

  /**
   * 逐行顺序读取当前页各计划的素材浮层素材ID（同一时刻只展开一个浮层）
   * @param {Array} plans [{id, planId, name, materialCount}]
   * @param {Object} matCells  planId/id -> 素材列 <td>（scanPage 返回）
   * @param {Object} opts {timeout, onProgress(done, total, plan, result?)}
   * @returns {Promise<Array<{id, planId, name, ok, items, ids, error, probe?}>>}
   */
  async function readPageMaterials(plans, matCells, opts) {
    opts = opts || {};
    var out = [];
    var list = (plans || []).filter(function (p) { return p && matCells && matCells[p.id]; });
    for (var i = 0; i < list.length; i++) {
      var p = list[i];
      var cell = matCells[p.id];
      if (opts.onProgress) { try { opts.onProgress(i, list.length, p); } catch (e) {} }
      var res;
      if (!cell || !document.documentElement.contains(cell)) {
        res = { ok: false, items: [], ids: [], error: '该行已不在当前页面（可能被筛选或翻页）' };
      } else {
        res = await readCellMaterialPopover(cell, { expected: p.materialCount || 0, timeout: opts.timeout || POP_TIMEOUT, excludeIds: [p.planId, p.id] });
      }
      res.id = p.id; res.planId = p.planId || ''; res.name = p.name || '';
      out.push(res);
      if (opts.onProgress) { try { opts.onProgress(i + 1, list.length, p, res); } catch (e) {} }
    }
    return out;
  }

  /**
   * 手动兜底：用户自己把鼠标停在素材列的缩略图/“共N条视频”上让浮层展开，这里只读屏（不再派发任何鼠标事件）。
   * 通过 :hover 链认出当前悬停的是哪一行的素材列，再读取页面上可见浮层里的素材ID。
   * @param {Object} matCells 采集记录 id -> 素材列 <td>
   * @returns {{ok:boolean, rowId?:string, items:Array, ids:string[], text?:string, reason?:string}}
   */
  async function readHoveredOverlay(matCells, opts) {
    opts = opts || {};
    var hovered = [];
    try { hovered = Array.prototype.slice.call(document.querySelectorAll(':hover')); } catch (e) {}
    var deep = hovered.length ? hovered[hovered.length - 1] : null;
    var rowId = '';
    if (deep && matCells) {
      Object.keys(matCells).forEach(function (k) {
        var c = matCells[k];
        if (!rowId && c && (c === deep || c.contains(deep) || deep.contains(c))) rowId = k;
      });
    }
    // 可见浮层候选：强特征元素 + 现成含“素材ID/视频ID”的浮层
    var cands = [];
    function addCand(el) {
      if (!el || el.nodeType !== 1 || cands.indexOf(el) !== -1) return;
      if (inHelper(el) || !isVisible(el)) return;
      if (rowId && matCells[rowId] && (matCells[rowId].contains(el) || el.contains(matCells[rowId]))) return;
      var t = el.innerText || '';
      if (!t || t.length > 6000) return;
      if (el.closest('table')) return;
      cands.push(el);
    }
    popoverHits().forEach(addCand);
    var body = document.body;
    if (body && body.querySelectorAll) {
      var all = body.querySelectorAll('*');
      for (var i = 0; i < all.length && i < 12000; i++) {
        var el = all[i];
        if (inHelper(el)) continue;
        if (!overlayHint(el)) continue;
        addCand(el);
      }
    }
    // 只留最外层候选，避免父子重复拼接
    cands = cands.filter(function (el) { return !cands.some(function (o) { return o !== el && o.contains(el); }); });
    function readCands() {
      var text = cands.map(function (el) { return el.innerText || ''; }).join('\n');
      var list = Core.parseMaterialOverlayText(text, {});
      return { text: text, items: list, ids: list.map(function (x) { return x.id; }) };
    }
    var cur = readCands();
    var items = cur.items.slice(), seen = {};
    items.forEach(function (it) { seen[it.id] = 1; });
    var expected = (opts.expectedByRow && rowId && opts.expectedByRow[rowId]) || 0;
    // 浮层如果是虚拟列表/懒加载，只渲染了前几条：在浮层内部滚动补全（不移动真实鼠标、不点击）
    if (rowId && expected && items.length < expected && cands.length) {
      var scrollers = findPopoverScrollers({ roots: cands });
      for (var si = 0; si < scrollers.length && items.length < expected; si++) {
        var sc = scrollers[si];
        var orig = sc.scrollTop;
        var maxTop = Math.max(0, sc.scrollHeight - sc.clientHeight);
        var step = Math.max(48, Math.floor(sc.clientHeight * 0.75));
        for (var pos = step; ; pos += step) {
          var top = Math.min(pos, maxTop);
          sc.scrollTop = top;
          await sleep(150);
          cur = readCands();
          cur.items.forEach(function (it) { if (it && it.id && !seen[it.id]) { seen[it.id] = 1; items.push(it); } });
          if (items.length >= expected || top >= maxTop) break;
        }
        sc.scrollTop = orig;
        await sleep(80);
      }
    }
    var outText = cur.text || '';
    return { ok: items.length > 0, rowId: rowId, items: items, ids: items.map(function (x) { return x.id; }), text: clipText(outText, 800), reason: items.length ? '' : (rowId ? '鼠标所在行的素材列附近没有可见的素材浮层' : '没认出鼠标悬停在那一行的素材列上') };
  }

  /* ---------------------- 追投弹窗：自动点“追投”并填写记录的数据 ---------------------- */
  /*
   * 流程：在素材列表页点页面上的“追投”（优先顶部工具栏的“追投”，没有就用行内操作里的“追投”）
   *   → 等追投弹窗出现（含“任务名称”与“追投方式/追投素材”）
   *   → 切到“放量追投 / 控成本追投”，控成本再按记录选“1小时净成交ROI / 直播间成交”
   *   → 按标签文字（调控日预算/调控总预算/1小时净成交ROI目标/我的出价/调控时长/任务名称）找到输入框，
   *     用原生 setter + input/change/blur 填值，并回读确认页面真的接受。
   * 只点“追投”入口与弹窗里的选项，绝不点弹窗里的“提交”按钮。
   */
  function ownText(el) { return norm(el ? (el.innerText || el.textContent || '') : ''); }

  function isDisabledEl(el) {
    var cur = el, n = 0;
    while (cur && n < 3) {
      if (cur.disabled || (cur.getAttribute && (cur.getAttribute('aria-disabled') === 'true' || cur.hasAttribute('disabled')))) return true;
      var cls = classStr(cur);
      if (/(^|[\s_-])disabled($|[\s_-])/i.test(cls)) return true;
      cur = cur.parentElement; n++;
    }
    return false;
  }

  function clickEl(el) {
    if (!el) return false;
    try { el.scrollIntoView({ block: 'nearest', inline: 'nearest' }); } catch (e) {}
    try { el.focus && el.focus({ preventScroll: true }); } catch (e) {}
    try { el.click(); } catch (e) {}
    return true;
  }

  function clickElStrong(el) {
    clickEl(el);
    try {
      var r = el.getBoundingClientRect();
      var x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
      ['pointerdown', 'mousedown', 'pointerup', 'mouseup'].forEach(function (t) {
        if (/^pointer/.test(t) && typeof PointerEvent === 'function') {
          el.dispatchEvent(new PointerEvent(t, { bubbles: true, cancelable: true, view: window, clientX: x, clientY: y, button: 0, buttons: t === 'pointerdown' ? 1 : 0, pointerType: 'mouse', isPrimary: true }));
        } else {
          el.dispatchEvent(new MouseEvent(t, { bubbles: true, cancelable: true, view: window, clientX: x, clientY: y, button: 0, buttons: t === 'mousedown' ? 1 : 0 }));
        }
      });
    } catch (e) {}
  }

  function insideModalLike(el) {
    var p = el, d = 0;
    while (p && d < 8) {
      if (p.getAttribute && /dialog/i.test(p.getAttribute('role') || '')) return true;
      if (p.querySelector && p.innerText) {
        var t = p.innerText;
        if (t.indexOf('任务名称') !== -1 && t.indexOf('追投方式') !== -1) return true;
      }
      p = p.parentElement; d++;
    }
    return false;
  }

  function findChaseTrigger() {
    if (!document.body) return null;
    var all = document.body.querySelectorAll('button,a,[role="button"],span,div');
    var outside = [], inside = [];
    for (var i = 0; i < all.length && i < 6000; i++) {
      var el = all[i];
      if (inHelper(el) || !isVisible(el)) continue;
      if (ownText(el) !== '追投') continue;
      if (insideModalLike(el)) continue;
      if (el.querySelector && el.querySelector('button,a')) continue;
      (el.closest('table') ? inside : outside).push(el);
    }
    var list = outside.length ? outside : inside;
    if (!list.length) return null;
    // 优先未禁用的，其次选 DOM 中第一个（工具栏按钮通常在前）
    var enabled = list.filter(function (el) { return !isDisabledEl(el); });
    var pick = enabled[0] || list[0];
    var btn = pick.closest && pick.closest('button,a,[role="button"]');
    var target = (btn && isVisible(btn)) ? btn : pick;
    return { el: target, disabled: isDisabledEl(target) || isDisabledEl(pick) };
  }

  function findChaseModal() {
    if (!document.body) return null;
    var nodes = document.body.querySelectorAll('div,section,form,article,[role="dialog"]');
    var best = null, bestLen = 1e9;
    for (var i = 0; i < nodes.length && i < 9000; i++) {
      var el = nodes[i];
      if (inHelper(el) || !isVisible(el)) continue;
      var t = el.innerText || '';
      if (t.length < 20 || t.length > 7000) continue;
      if (t.indexOf('任务名称') === -1) continue;
      if (t.indexOf('追投方式') === -1 && t.indexOf('追投素材') === -1) continue;
      if (!el.querySelector('input,textarea')) continue;
      if (t.length < bestLen) { bestLen = t.length; best = el; }
    }
    return best;
  }

  function findTextTarget(root, text) {
    if (!root) return null;
    var want = norm(text).replace(/\s+/g, '');
    var all = root.querySelectorAll('button,[role="button"],[role="radio"],[role="tab"],label,span,div,a');
    var best = null, bestDepth = -1, loose = null;
    for (var i = 0; i < all.length && i < 3000; i++) {
      var el = all[i];
      if (inHelper(el) || !isVisible(el)) continue;
      var t = ownText(el).replace(/\s+/g, '');
      if (!t) continue;
      var hit = (t === want);
      if (!hit && t.length <= want.length + 3 && t.indexOf(want) !== -1) hit = true;
      if (!hit) continue;
      var d = 0, cur = el;
      while (cur) { d++; cur = cur.parentElement; }
      if (t === want) {
        if (d > bestDepth) { best = el; bestDepth = d; }
      } else if (!loose) loose = el;
    }
    return best || loose;
  }

  function visibleFieldInputs(root) {
    var out = [];
    if (!root) return out;
    Array.prototype.forEach.call(root.querySelectorAll('input,textarea'), function (inp) {
      var type = (inp.getAttribute('type') || 'text').toLowerCase();
      if (/^(checkbox|radio|hidden|file|submit|button|image|range|color)$/.test(type)) return;
      if (!isVisible(inp)) return;
      out.push(inp);
    });
    return out;
  }

  function fieldKeyFromText(text) {
    var s = String(text || '').replace(/\s+/g, '');
    if (/任务名称|任务名/.test(s)) return 'taskName';
    if (/调控日预算|调控总预算|日预算|总预算|预算/.test(s)) return 'budget';
    if (/1小时净成交ROI目标|净成交ROI目标|1小时ROI目标|ROI目标/i.test(s)) return 'roi';
    if (/我的出价|出价/.test(s)) return 'bid';
    if (/调控时长|追投时长|时长/.test(s)) return 'duration';
    return '';
  }

  // 输入框附近能读到的标签文字（校准用）
  function inputNearLabel(inp) {
    if (!inp) return '';
    var t = '';
    try {
      var id = inp.getAttribute('id') || '';
      if (id) {
        var lab = document.querySelector('label[for="' + id.replace(/"/g, '\\"') + '"]');
        if (lab) t = ownText(lab);
      }
      if (!t && inp.closest) {
        var box = inp.closest('label');
        if (box && box.querySelectorAll('input,textarea').length === 1) t = ownText(box);
      }
      if (!t) {
        var p = inp.parentElement;
        for (var d = 0; p && d < 3 && !t; d++, p = p.parentElement) {
          if (p === document.body) break;
          var ins = p.querySelectorAll ? p.querySelectorAll('input,textarea') : [];
          if (ins.length === 1) {
            var tt = ownText(p);
            if (tt && tt.length <= 40) t = tt;
          }
        }
      }
    } catch (e) {}
    return t.replace(/\s+/g, ' ').trim().slice(0, 48);
  }

  function inputDescOf(inp) {
    return {
      placeholder: String(inp.getAttribute('placeholder') || '').slice(0, 48),
      aria: String(inp.getAttribute('aria-label') || '').slice(0, 48),
      label: inputNearLabel(inp),
      name: String(inp.getAttribute('name') || '').slice(0, 32),
      tag: inp.tagName === 'TEXTAREA' ? 'textarea' : 'input'
    };
  }

  /** 字段校准：把用户在追投弹窗里点选的输入框描述下来（不保存任何输入值） */
  function describeFieldInput(inp) {
    if (!inp || !inp.tagName) return null;
    var modal = findChaseModal();
    var inputs = visibleFieldInputs(modal || document);
    var desc = inputDescOf(inp);
    desc.index = inputs.indexOf(inp);
    desc.total = inputs.length;
    desc.at = Date.now();
    return desc;
  }

  function inputMatchesDesc(inp, desc) {
    if (!inp || !desc) return false;
    var cur = inputDescOf(inp);
    if (desc.placeholder && cur.placeholder && cur.placeholder === desc.placeholder) return true;
    if (desc.aria && cur.aria && cur.aria === desc.aria) return true;
    if (desc.label && cur.label && cur.label === desc.label) return true;
    if (desc.name && cur.name && cur.name === desc.name) return true;
    return false;
  }

  function findFieldInputs(root, calib) {
    var map = {};
    var inputs = visibleFieldInputs(root);
    if (!inputs.length) return map;
    function used(inp) { return Object.keys(map).some(function (k) { return map[k].input === inp; }); }
    // 0) 手动校准的字段优先（用户在追投弹窗里点选过对应的输入框）
    if (calib && typeof calib === 'object') {
      Object.keys(calib).forEach(function (key) {
        var desc = calib[key];
        if (!desc || map[key]) return;
        var hit = inputs.filter(function (inp) { return !used(inp) && inputMatchesDesc(inp, desc); })[0] || null;
        if (!hit && typeof desc.index === 'number' && desc.total === inputs.length && inputs[desc.index] && !used(inputs[desc.index])) {
          // 描述文字完全匹配不上时，只在该位置输入框没有任何提示文字时按位置兜底
          var cur = inputDescOf(inputs[desc.index]);
          if (!cur.placeholder && !cur.aria && !cur.label) hit = inputs[desc.index];
        }
        if (hit) map[key] = { input: hit, label: (desc.label || desc.placeholder || desc.name || '已校准'), calibrated: true };
      });
    }
    // 1) 标签文字 → 表单项容器里唯一的输入框
    var labels = root.querySelectorAll('label,[class*="label"],[class*="Label"],[class*="title"],[class*="Title"],span,div,p');
    for (var i = 0; i < labels.length && i < 2500; i++) {
      var el = labels[i];
      if (inHelper(el) || !isVisible(el)) continue;
      if (el.querySelector && el.querySelector('input,textarea')) continue;
      var t = ownText(el);
      if (!t || t.length > 26) continue;
      if (/请输入|^元|小时$|\d{2}:\d{2}/.test(t)) continue;
      var key = fieldKeyFromText(t);
      if (!key || map[key]) continue;
      var cur = el.parentElement, n = 0, found = null;
      while (cur && cur !== root && n < 6) {
        var ins = visibleFieldInputs(cur);
        if (ins.length === 1) { found = ins[0]; break; }
        if (ins.length > 1) break;
        cur = cur.parentElement; n++;
      }
      if (found) map[key] = { input: found, label: t };
    }
    // 2) placeholder / aria-label 兜底
    inputs.forEach(function (inp) {
      if (used(inp)) return;
      var hint = (inp.getAttribute('placeholder') || '') + ' ' + (inp.getAttribute('aria-label') || '');
      var h = hint.replace(/\s+/g, '');
      var key = '';
      if (/1小时净成交ROI|净成交ROI|ROI目标/i.test(h)) key = 'roi';
      else if (/成交成本|出价/.test(h)) key = 'bid';
      else if (/调控时长|追投时长/.test(h)) key = 'duration';
      else if (/预算/.test(h)) key = 'budget';
      else if (/任务名称/.test(h)) key = 'taskName';
      if (key && !map[key]) map[key] = { input: inp, label: hint.trim().slice(0, 24) };
    });
    // 3) 任务名称还空着：找当前值像默认任务名（如 20261221_素材追投_05:34:11）的输入框
    inputs.forEach(function (inp) {
      if (map.taskName || used(inp)) return;
      var v = String(inp.value || '');
      if (/^\d{8}.*追投/.test(v) || /任务名称/.test(v)) map.taskName = { input: inp, label: '任务名称(默认名识别)' };
    });
    return map;
  }

  function fillField(inp, value) {
    if (!inp) return '';
    var v = String(value == null ? '' : value);
    try { inp.focus({ preventScroll: true }); } catch (e) {}
    try { inp.select && inp.select(); } catch (e) {}
    var proto = inp.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    var desc = Object.getOwnPropertyDescriptor(proto, 'value');
    try { if (desc && desc.set) desc.set.call(inp, v); else inp.value = v; } catch (e) { try { inp.value = v; } catch (e2) {} }
    try {
      inp.dispatchEvent(new InputEvent('input', { bubbles: true, cancelable: false, inputType: 'insertText', data: v }));
    } catch (e) {
      try { inp.dispatchEvent(new Event('input', { bubbles: true })); } catch (e2) {}
    }
    try { inp.dispatchEvent(new Event('change', { bubbles: true })); } catch (e) {}
    try { inp.dispatchEvent(new FocusEvent('blur', { bubbles: false })); inp.blur && inp.blur(); } catch (e) {}
    return String(inp.value);
  }

  /* ---------- v1.16.0：重建提交 & 暂停计划（仅在追投弹窗 / 对应计划行内操作，找不到就报错不误点） ---------- */
  function _btnVisible(el) {
    try {
      if (!el || !document.documentElement.contains(el)) return false;
      if (isDisabledEl(el)) return false;
      var r = el.getBoundingClientRect();
      if (!r.width || !r.height) return false;
      var cs = getComputedStyle(el);
      if (!cs || cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity || '1') === 0) return false;
      return true;
    } catch (e) { return false; }
  }
  function _btnCands(rootEl) {
    var out = [];
    try {
      var nodes = (rootEl || document).querySelectorAll('button,[role="button"],a,input[type="button"],input[type="submit"]');
      for (var i = 0; i < nodes.length; i++) {
        var el = nodes[i];
        if (!_btnVisible(el)) continue;
        var t = norm(el.innerText || el.textContent || el.value || '');
        if (t) out.push({ el: el, text: t });
      }
    } catch (e) {}
    return out;
  }
  function findSubmitButton(modal) {
    var order = ['提交', '提交审核', '提交并发布', '发布计划', '发布', '确认提交', '创建追投', '开始投放', '确定', '确认', '完成'];
    // findChaseModal 可能只匹配到弹窗里的表单 body（提交按钮在父级 footer 里）→ 逐级向上找 3 层
    var roots = [];
    var cur = modal;
    for (var up = 0; up < 4 && cur && cur !== document.body; up++) {
      roots.push(cur);
      cur = cur.parentElement;
    }
    if (!roots.length) roots.push(document);
    for (var i = 0; i < order.length; i++) {
      for (var r = 0; r < roots.length; r++) {
        var cs = _btnCands(roots[r]);
        for (var j = 0; j < cs.length; j++) if (cs[j].text === order[i]) return cs[j].el;
      }
    }
    return null;
  }
  function findConfirmDialogButton() {
    try {
      var dlgSel = '.arco-modal,.semi-modal,.byted-modal,[role="dialog"],.ant-modal,.modal,[class*="modal"],[class*="dialog"],[class*="confirm"]';
      var dlgs = document.querySelectorAll(dlgSel);
      var order = ['确定', '确认', '提交', '继续', '同意'];
      for (var d = 0; d < dlgs.length; d++) {
        var el = dlgs[d];
        if (!_btnVisible(el)) continue;
        var cs = _btnCands(el);
        for (var i = 0; i < order.length; i++) {
          for (var j = 0; j < cs.length; j++) if (cs[j].text === order[i]) return cs[j].el;
        }
      }
    } catch (e) {}
    return null;
  }
  async function pausePlans(targets) {
    targets = (Array.isArray(targets) ? targets : []).filter(function (t) { return t && (t.name || t.planId || t.id); });
    var results = [];
    function rowText(tr) { return norm(tr && (tr.innerText || tr.textContent || '')); }
    function findRow(t) {
      var trs = Array.prototype.slice.call(document.querySelectorAll('table tr'));
      var byId = [], byName = [];
      for (var i = 0; i < trs.length; i++) {
        var tr = trs[i];
        if (!tr || !tr.getClientRects || !tr.getClientRects().length) continue;
        var tx = rowText(tr);
        if (!tx) continue;
        var pid = String(t.planId || ''), nm = String(t.name || '').replace(/\s+/g, ' ').trim();
        if (pid && pid.length >= 8 && tx.indexOf(pid) !== -1) { byId.push(tr); continue; }
        if (nm && nm.length >= 2 && tx.indexOf(nm) !== -1) byName.push(tr);
      }
      return byId[0] || byName[0] || null;
    }
    function findPauseControl(tr) {
      var cands = [];
      try { cands = Array.prototype.slice.call(tr.querySelectorAll('button,[role="button"],a,span,div')); } catch (e) {}
      var pauseRe = /^(暂停|暂停追投|暂停投放|停投|停止|暂停计划|关闭计划)$/;
      for (var i = 0; i < cands.length; i++) {
        var el = cands[i];
        if (!_btnVisible(el)) continue;
        var t = norm(el.innerText || el.textContent || '');
        if (pauseRe.test(t)) {
          // 只取最内层（避免点到包着多个按钮的父容器）
          var childHas = false;
          try { childHas = !!el.querySelector('button,[role="button"],a'); } catch (e) {}
          if (!childHas) return { el: el, kind: 'button', text: t };
        }
      }
      try {
        var sw = tr.querySelector('[role="switch"],.arco-switch,.semi-switch,.ant-switch,[class*="switch"]');
        if (sw && _btnVisible(sw)) {
          var cls = String(sw.className || '');
          var on = sw.getAttribute('aria-checked') === 'true' || /checked|open|active/i.test(cls);
          return { el: sw, kind: 'switch', on: on };
        }
      } catch (e) {}
      return null;
    }
    for (var i = 0; i < targets.length; i++) {
      var t = targets[i];
      var res = { name: t.name || t.planId || '', planId: String(t.planId || ''), ok: false, error: '', already: false };
      try {
        var tr = findRow(t);
        if (!tr) { res.error = '当前页面没找到这条计划（可能已翻页 / 已消失）'; results.push(res); continue; }
        var tx = rowText(tr);
        if (/(已暂停|已结束|已完成|已停投|已删除)/.test(tx) && !/调控中/.test(tx)) { res.ok = true; res.already = true; results.push(res); continue; }
        var ctl = findPauseControl(tr);
        if (!ctl) { res.error = '该行没找到“暂停”按钮或暂停开关'; results.push(res); continue; }
        if (ctl.kind === 'switch' && ctl.on === false) { res.ok = true; res.already = true; results.push(res); continue; }
        clickElStrong(ctl.el);
        await sleep(420);
        var cbtn = findConfirmDialogButton();
        if (cbtn) { clickElStrong(cbtn); await sleep(550); }
        res.ok = true;
        results.push(res);
        await sleep(350);
      } catch (e) { res.error = String((e && e.message) || e).slice(0, 120); results.push(res); }
    }
    var okN = results.filter(function (x) { return x.ok; }).length;
    return { ok: results.length > 0 && okN > 0, results: results, okCount: okN, total: targets.length };
  }

  async function autoInvestAndFill(opts) {
    opts = opts || {};
    var mode = opts.mode === 'volume' ? 'volume' : 'cost';
    var values = opts.values || {};
    var result = {
      ok: false, stage: '', mode: mode, optimize: opts.optimize || '', inputValues: values,
      filled: [], missingFields: [], missingValues: [], failFilled: [], warnings: [],
      actual: {}, submitClicked: false, ms: 0
    };
    var calib = (opts.calib && typeof opts.calib === 'object') ? opts.calib : null;
    var started = Date.now();
    try {
      var modal = findChaseModal();
      if (!modal) {
        var trig = findChaseTrigger();
        if (!trig) { result.stage = 'trigger'; result.error = '页面上没找到可点的“追投”按钮（请确认在素材列表页，并已勾选要追投的素材）'; return result; }
        if (trig.disabled) { result.stage = 'trigger'; result.error = '页面上的“追投”按钮是灰的：说明素材还没真的被页面选中（看页面顶部“已选 N 个视频”是否为 0 或不含目标素材）。请先点“按素材ID勾选未勾选项”并核对页面“已选”，再点追投并填写数据'; return result; }
        result.stage = 'modal';
        clickElStrong(trig.el);
        var until = Date.now() + 3000;
        while (Date.now() < until) {
          await sleep(120);
          modal = findChaseModal();
          if (modal) break;
        }
        if (!modal) {
          try { trig.el.click(); } catch (e) {}
          await sleep(900);
          modal = findChaseModal();
        }
        if (!modal) { result.stage = 'modal'; result.error = '点了“追投”但没等到追投弹窗出现（可能页面弹了提示/需要重新登录/页面结构变了）'; return result; }
      }
      result.stage = 'fill';
      var modeText = mode === 'volume' ? '放量追投' : '控成本追投';
      var modeEl = findTextTarget(modal, modeText);
      if (modeEl) { clickElStrong(modeEl); await sleep(380); }
      modal = findChaseModal() || modal;
      if (mode === 'cost' && (opts.optimize === 'roi' || opts.optimize === 'bid')) {
        var optText = opts.optimize === 'bid' ? '直播间成交' : '1小时净成交ROI';
        var optEl = findTextTarget(modal, optText);
        if (optEl) { clickElStrong(optEl); await sleep(360); }
        modal = findChaseModal() || modal;
      }
      await sleep(150);
      modal = findChaseModal() || modal;
      var map = findFieldInputs(modal, calib);
      var want = [];
      if (mode === 'volume') {
        want.push({ key: 'budget', label: '调控总预算', value: values.budget });
        want.push({ key: 'duration', label: '调控时长', value: values.duration });
      } else {
        want.push({ key: 'budget', label: '调控日预算', value: values.budget });
        // 控成本拆成两个明确的模式：ROI 只填 ROI 目标字段；出价只填“我的出价”（没出价就留空，不拿别的值顶替）
        if (opts.optimize === 'bid') want.push({ key: 'bid', label: '我的出价', value: values.bid });
        else want.push({ key: 'roi', label: '1小时净成交ROI目标', value: values.roi1h || values.roi });
      }
      want.push({ key: 'taskName', label: '任务名称', value: values.taskName });
      want.forEach(function (w) {
        if (!w.value) { result.missingValues.push(w.label); return; }
        var hit = map[w.key];
        if (!hit || !hit.input) { result.missingFields.push(w.label); return; }
        var actual = fillField(hit.input, w.value);
        result.filled.push({ key: w.key, label: w.label, want: String(w.value), actual: actual });
      });
      await sleep(200);
      modal = findChaseModal() || modal;
      function readBack() {
        var m = findFieldInputs(findChaseModal() || modal, calib);
        result.filled.forEach(function (f) { var hit = m[f.key]; if (hit && hit.input) f.actual = String(hit.input.value); });
      }
      readBack();
      var reverted = result.filled.filter(function (f) { return norm(f.actual) !== norm(f.want); });
      if (reverted.length) {
        // 有的组件在失焦/重绘后清空值：再补填一次并回读
        var m2 = findFieldInputs(findChaseModal() || modal, calib);
        reverted.forEach(function (f) { var hit = m2[f.key]; if (hit && hit.input) f.actual = fillField(hit.input, f.want); });
        await sleep(180);
        readBack();
      }
      result.actual = {};
      result.filled.forEach(function (f) { result.actual[f.key] = f.actual; });
      result.failFilled = result.filled.filter(function (f) { return norm(f.actual) !== norm(f.want); }).map(function (f) { return f.label; });
      if (result.failFilled.length) result.warnings.push('以下字段填了但页面没接受：' + result.failFilled.join('、'));
      if (result.missingFields.length) result.warnings.push('弹窗里没找到这些输入框：' + result.missingFields.join('、'));
      if (result.missingValues.length) result.warnings.push('记录里这些数据为空，未填写：' + result.missingValues.join('、'));
      result.ok = result.filled.length > 0 && !result.failFilled.length && !result.missingFields.length && !result.missingValues.length;
      result.stage = 'done';
      result.ms = Date.now() - started;
      result.submitClicked = false;
      // v1.16.0：只有显式 opts.submit=true（重建计划）才点提交；原来的追投队列（不传 submit）仍然绝不点提交
      if (result.ok && opts.submit) {
        result.stage = 'submit';
        var sbtn = findSubmitButton(modal);
        if (!sbtn) {
          result.ok = false;
          result.stage = 'submit';
          result.error = '数据已填好，但弹窗里没找到“提交 / 发布 / 确定”按钮，未提交';
          result.ms = Date.now() - started;
          return result;
        }
        clickElStrong(sbtn);
        result.submitClicked = true;
        await sleep(500);
        var cbtn = findConfirmDialogButton();
        if (cbtn) { clickElStrong(cbtn); await sleep(550); }
        result.stage = 'done';
        result.ms = Date.now() - started;
      }
      return result;
    } catch (e) {
      result.stage = 'error';
      result.error = String((e && e.message) || e).slice(0, 160);
      result.ms = Date.now() - started;
      return result;
    }
  }

  /* ---------------------------- 账户识别（店铺 / 直播间名） ---------------------------- */
  /*
   * 目标：认出页面里“店铺 / 直播间名”那一块（用户画框的位置，如“双星亲子品牌店”），
   *   而不是顶部导航，也不再靠右上角那串 ID 数字来认名字。
   * 主策略（锚点法）：店铺名所在行旁边总跟着一行“店铺详情小字”——抖音号 / 投放方式 /
   *   起投日均 / 1小时净成交ROI / 返还成交目标 等，这是页面里独有的特征。先找到含这些
   *   关键词的文本，向上找能同时包住店名和这行小字的共同容器，再在容器里挑
   *   “最靠左 + 加粗 + 中文短文本”作为店铺名。
   * 兜底：左上角区域（top 0~200、left 前 60%）里的中文短文本，排除导航词 / 纯数字 /
   *   字段名，按“加粗、越靠左上、长度 4~20”打分取最高。
   * 账户 ID：URL 的 aavid 等参数 → 右上角 “ID: 数字” → 店铺详情行里的 “抖音号/账户ID: 数字”。
   * 返回 name / id / key / source / diag（diag 供页面诊断输出，便于排查识别失败）。
   */
  function detectAccount() {
    var out = { id: '', name: '', key: '', source: '', diag: '', anchorText: '' };
    var u = '';
    try { u = String(location.href || ''); } catch (e) {}
    try {
      var um = u.match(/[?&#](?:aavid|advertiser_id|advertiserId|account_id|accountId|shop_id|shopId)=(\d{6,20})/);
      if (um) { out.id = um[1]; out.idSource = 'url'; }
    } catch (e) {}

    var vw = window.innerWidth || 1280;
    var idRe = /(?:^|[\s(（])ID\s*[:：]?\s*(\d{6,20})(?=$|[\s)）])/i;
    // 只在“整段文本恰好等于这些词”时排除，避免误杀含这些字的真实店名。
    var NAV = {};
    ['首页', '全局推广', '全域推广', '标准推广', '品牌专区', '数据', '工具', '学堂', '效果诊断',
      '素材', '词控', '详情', '日志', '保量历史', '推广管理', '投放管理', '查看详情', '查看',
      '筛选', '全部', '收起', '展开', '确定', '取消', '查询', '重置', '下载', '导出', '新建',
      '编辑', '删除', '抖音号', '投放方式', '起投日均', '返还成交目标', '账户ID', '平均支付ROI',
      '平均ROI出价', '直营传统商务版', '投放中', '审核状态', '操作', '视频', '标签', '创建时间'
    ].forEach(function (w) { NAV[w] = 1; });
    var CN_RE = /[\u4e00-\u9fa5]/;
    var DASH_RE = /[：:]/;
    var LONGNUM_RE = /\d{6,}/;
    var diag = { anchorText: '', anchorFound: false, cands: [], hit: '', idSource: out.idSource || '' };

    function clean(s) { return String(s == null ? '' : s).replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim(); }
    function isBadName(v) {
      if (!v || v.length < 2 || v.length > 40) return true;
      if (!CN_RE.test(v)) return true;                   // 必须含中文
      if (NAV[clean(v)]) return true;                    // 精确匹配导航/标签词
      if (DASH_RE.test(v) || LONGNUM_RE.test(v)) return true; // 排除“抖音号: xxx”这类字段行
      if (/^(?:共|已选|已)\s*\d+/.test(v)) return true;
      return false;
    }
    function fontWeight(el) {
      var w = 400;
      try { w = parseInt(getComputedStyle(el).fontWeight, 10) || 400; } catch (e) {}
      try { if (el.closest && el.closest('b,strong,h1,h2,h3,h4')) w = Math.max(w, 700); } catch (e) {}
      return w;
    }
    function textNodesIn(rootEl, limit) {
      var arr = [], tw = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT, null, false), nd, i = 0;
      while ((nd = tw.nextNode()) && i < (limit || 2000)) { i++; arr.push(nd); }
      return arr;
    }
    // 给一个文本节点打“像不像店铺名”的分；不像返回 null
    function scoreNode(nd) {
      var v = clean(nd.nodeValue);
      if (isBadName(v)) return null;
      var el = nd.parentElement;
      if (!el || inHelper(el)) return null;
      var r;
      try { r = el.getBoundingClientRect(); } catch (e) { return null; }
      if (!r.width || !r.height) return null;
      var bold = fontWeight(el) >= 600;
      var clickable = !!(el.closest && el.closest('a,button,[role="button"],[onclick]'));
      if (clickable && /^(查看详情|查看|详情|更多)$/.test(v)) return null;
      var sc = (bold ? 100 : 0) + Math.max(0, 30 - Math.round(r.left / 40)) + (v.length >= 4 && v.length <= 20 ? 20 : 0);
      return { text: v, left: r.left, top: r.top, bold: bold, score: sc };
    }

    // —— 主策略：找“店铺详情行”锚点 ——
    var ANCHOR_RE = /(抖音号|投放方式|起投(?:日均|金额)?|1\s*小时(?:净)?成交ROI|返还成交目标|净成交ROI|账户\s*ID|直播\s*间\s*ID)/;
    var anchorRow = null, anchorText = '';
    try {
      if (document.body && document.createTreeWalker) {
        var tw = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null, false), nd, n = 0;
        while ((nd = tw.nextNode()) && n < 12000) {
          n++;
          var v = clean(nd.nodeValue);
          if (!v || v.length > 600 || !ANCHOR_RE.test(v)) continue;
          var el = nd.parentElement;
          if (!el || inHelper(el)) continue;
          // 向上最多 5 层，找能同时含店名候选与锚点关键词的容器
          var box = el;
          for (var up = 0; up < 5 && box && box !== document.body; up++) {
            var txt = clean(box.innerText || '');
            if (txt.length > 700) break;
            if (ANCHOR_RE.test(txt)) {
              var nodes = textNodesIn(box, 300), hasName = false;
              for (var k = 0; k < nodes.length; k++) { if (scoreNode(nodes[k])) { hasName = true; break; } }
              if (hasName) { anchorRow = box; anchorText = txt; break; }
            }
            box = box.parentElement;
          }
          if (anchorRow) break;
        }
      }
    } catch (e) {}
    diag.anchorFound = !!anchorRow;
    diag.anchorText = anchorText.slice(0, 400);
    out.anchorText = diag.anchorText;

    var best = null;
    if (anchorRow) {
      var ns = textNodesIn(anchorRow, 300);
      for (var i = 0; i < ns.length; i++) {
        var c = scoreNode(ns[i]);
        if (!c) continue;
        if (c.top < -20 || c.top > 320 || c.left > vw * 0.72) continue;
        diag.cands.push(c.text + '(' + (c.bold ? '加粗' : '常规') + '/' + Math.round(c.left) + ')');
        if (!best || c.score > best.score) best = c;
      }
      if (best) { out.name = best.text.slice(0, 40); out.source = 'anchor'; }
    }

    // —— 兜底：左上角区域中文短文本 ——
    if (!out.name) {
      try {
        if (document.body && document.createTreeWalker) {
          var tw2 = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null, false), nd2, n2 = 0;
          var list = [];
          while ((nd2 = tw2.nextNode()) && n2 < 12000) {
            n2++;
            var c2 = scoreNode(nd2);
            if (!c2) continue;
            if (c2.top < -6 || c2.top > 200 || c2.left < 0 || c2.left > vw * 0.6) continue;
            list.push(c2);
            diag.cands.push(c2.text + '(' + (c2.bold ? '加粗' : '常规') + '/' + Math.round(c2.left) + ')');
          }
          list.sort(function (a, b) { return b.score - a.score || a.top - b.top || a.left - b.left; });
          if (list.length) { best = list[0]; out.name = best.text.slice(0, 40); out.source = 'topleft'; }
        }
      } catch (e) {}
    }
    if (best) diag.hit = best.text;

    // —— 账户 ID ——
    if (!out.id) {
      // a) 右上角 “ID: 数字”
      var bestId = '', bestLen = 1e9;
      try {
        if (document.body && document.createTreeWalker) {
          var tw3 = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null, false), nd3, n3 = 0;
          while ((nd3 = tw3.nextNode()) && n3 < 8000) {
            n3++;
            var v3 = clean(nd3.nodeValue);
            if (!v3 || v3.length > 80 || !/id/i.test(v3)) continue;
            var mm = v3.match(idRe);
            if (!mm) continue;
            var el3 = nd3.parentElement;
            if (!el3 || inHelper(el3) || (el3.closest && el3.closest('table,#qf-helper-host'))) continue;
            var r3;
            try { r3 = el3.getBoundingClientRect(); } catch (e) { continue; }
            if (!r3.width || !r3.height || r3.top < -10 || r3.top > 200 || r3.left < vw * 0.38 || r3.width > 420) continue;
            if (!isVisible(el3)) continue;
            if (v3.length >= bestLen) continue;
            bestId = mm[1]; bestLen = v3.length;
          }
        }
      } catch (e) {}
      if (bestId) { out.id = bestId; diag.idSource = 'topright'; }
    }
    // b) 店铺详情行里的 “抖音号 / 账户ID: 数字”
    if (!out.id && anchorText) {
      var dm = anchorText.match(/(?:抖音号|账户\s*ID|直播\s*间\s*ID)\s*[:：]?\s*(\d{6,20})/);
      if (dm) { out.id = dm[1]; diag.idSource = 'anchor'; }
    }
    if (!diag.idSource && out.id) diag.idSource = out.idSource || '?';

    if (!out.id && !out.name) {
      out.diag = '未找到店铺详情锚点；左上角候选：' + (diag.cands.slice(0, 6).join(' | ') || '无');
      return out;
    }
    out.name = out.name || ('账户' + String(out.id || '').slice(-4));
    out.key = out.id ? ('id:' + out.id) : ('name:' + out.name);
    out.diag = '命中=' + (diag.hit || out.name) + '，来源=' + (out.source || 'none') +
      '；锚点行=' + (diag.anchorFound ? '找到' : '未找到') +
      '；候选=' + (diag.cands.slice(0, 8).join(' | ') || '无') +
      '；ID=' + (out.id ? '有(' + diag.idSource + ')' : '无');
    return out;
  }

  /* ---------------------------- 页面诊断（脱敏用结构摘要） ---------------------------- */

  function attrDump(cell, limit) {
    var out = [];
    if (!cell) return out;
    var all = [cell].concat(Array.prototype.slice.call(cell.querySelectorAll('*')));
    var n = Math.min(all.length, limit || 60);
    for (var i = 0; i < n && out.length < 24; i++) {
      var el = all[i], attrs = el.attributes || [];
      for (var a = 0; a < attrs.length && out.length < 24; a++) {
        var nm = attrs[a].name || '';
        if (!/^(?:src|href|data-[a-z0-9-]+|style)$/i.test(nm)) continue;
        var v = String(attrs[a].value || '');
        var ids = idsFromValue(v);
        if (/^style$/i.test(nm) && !ids.length) continue;
        var shown = v.length > 90 ? v.slice(0, 90) + '…' : v;
        out.push(el.tagName.toLowerCase() + '.' + nm + '="' + shown + '"' + (ids.length ? ' →长数字' + ids.length + '个' : ''));
      }
    }
    return Core.uniq(out);
  }

  function headerRowLabel(tr, table, idx) {
    var thead = tr.closest('thead');
    if (thead) {
      var rows = Array.prototype.slice.call(thead.querySelectorAll('tr'));
      return 'thead第' + (rows.indexOf(tr) + 1) + '行';
    }
    var cells = Array.prototype.slice.call(tr.children);
    if (cells.length && cells.every(function (c) { return c.tagName === 'TH'; })) return '全TH行(候选' + (idx + 1) + ')';
    if (tr.closest('table') !== table) return '外层容器表头行(候选' + (idx + 1) + ')';
    return '普通行(候选' + (idx + 1) + ')';
  }

  function tableDiagnostics(headerExtra) {
    var out = [];
    var allTables = Array.prototype.slice.call(document.querySelectorAll('table'));
    allTables.forEach(function (table) {
      if (!isVisible(table)) return;
      var bodyRows = bodyRowsOf(table);
      if (!bodyRows.length) return;

      var candidates = [], best = null;
      headerCandidateRows(table).slice(0, 12).forEach(function (tr, ci) {
        var texts = rowCellEls(tr).map(cellText);
        if (texts.length < 2 || !texts.some(Boolean)) return;
        var ev = evaluateHeaderTexts(texts, headerExtra);
        var cand = { where: headerRowLabel(tr, table, ci), cols: texts.length, cells: texts, score: ev.score, ev: ev, tr: tr };
        candidates.push(cand);
        if (!best || ev.score > best.ev.score ||
          (ev.score === best.ev.score && ev.keys.length > best.ev.keys.length) ||
          (ev.score === best.ev.score && ev.keys.length === best.ev.keys.length && ev.idKeys > best.ev.idKeys)) best = cand;
      });
      if (!best) return;

      var headerThead = best.tr.closest('thead');
      var rows = bodyRows.filter(function (tr) {
        if (tr === best.tr) return false;
        if (headerThead && tr.closest('thead') === headerThead) return false;
        if (tr.getAttribute('aria-hidden') === 'true') return false;
        var cells = Array.prototype.slice.call(tr.children);
        if (cells.length && cells.every(function (c) { return c.tagName === 'TH'; })) return false;
        return true;
      });
      if (!rows.length) return;

      var shown = candidates.filter(function (c) { return c === best || c.ev.score > best.ev.score - 60; }).slice(0, 8);
      var shapes = {}, samples = [];
      rows.forEach(function (tr, idx) {
        var rawCells = rowCellEls(tr);
        if (!rawCells.length) return;
        var aligned = alignRow(rawCells, best.cells);
        var shapeKey = rawCells.length + '格/' + aligned.cols + '列';
        shapes[shapeKey] = (shapes[shapeKey] || 0) + 1;
        if (samples.length < 3) {
          var cb = tr.querySelector('input[type=checkbox]');
          var matIdx = best.ev.headerMap.materials;
          samples.push({
            idx: idx,
            shape: shapeKey,
            span: aligned.hasSpan,
            checked: !!(cb && cb.checked),
            texts: aligned.texts,
            matAttrs: matIdx != null && aligned.els[matIdx] ? attrDump(aligned.els[matIdx], 70) : [],
            rowAttrIds: collectAttrIds(tr, true).length
          });
        }
      });
      out.push({
        rowCount: rows.length,
        candidates: shown.map(function (c) { return { where: c.where, cols: c.cols, cells: c.cells, score: c.score, picked: c === best }; }),
        mapped: Object.keys(best.ev.headerMap).reduce(function (o, k) { o[k] = best.cells[best.ev.headerMap[k]]; return o; }, {}),
        rowShapes: Object.keys(shapes).map(function (k) { return k + '×' + shapes[k]; }).join('、'),
        samples: samples
      });
    });
    return out;
  }

  function checkboxRowsDiag() {
    var seen = [], rows = [], count = 0;
    Array.prototype.forEach.call(document.querySelectorAll('input[type=checkbox]'), function (cb) {
      if (!isVisible(cb)) return;
      var container = cb.closest('tr');
      if (!container) {
        var p = cb.parentElement, depth = 0;
        while (p && depth < 7 && p !== document.body) {
          if (norm(p.innerText || '').length > 8) { container = p; break; }
          p = p.parentElement; depth++;
        }
      }
      if (!container || seen.indexOf(container) !== -1) return;
      seen.push(container);
      var text = norm(container.innerText || '');
      if (!text) return;
      count++;
      if (rows.length >= 6) return;
      rows.push({ checked: !!cb.checked, text: text, ids: Core.extractIds(text), attrs: attrDump(container, 60) });
    });
    return { count: count, rows: rows };
  }

  /* ---------------------- 列表接口只读旁路（MAIN world 抓同源 JSON，这里解析素材ID兜底） ---------------------- */
  var apiReqSeq = 0;

  function rawApiItems(timeout) {
    return new Promise(function (resolve) {
      var done = false, id = 'qf' + (++apiReqSeq) + '_' + Date.now();
      function finish(items) {
        if (done) return; done = true;
        try { window.removeEventListener('message', onMsg); } catch (e) {}
        resolve(Array.isArray(items) ? items : []);
      }
      function onMsg(ev) {
        if (!ev || ev.source !== window || !ev.data || ev.data.__qf !== 'api-res' || ev.data.id !== id) return;
        finish(ev.data.items);
      }
      try { window.addEventListener('message', onMsg); } catch (e) { finish([]); return; }
      try { window.postMessage({ __qf: 'api-req', id: id }, '*'); } catch (e) { finish([]); return; }
      setTimeout(function () { finish([]); }, timeout || 160);
    });
  }

  function longNum(v) {
    if (v == null) return '';
    if (typeof v === 'number') { var s = String(Math.round(v)); return /^\d{10,25}$/.test(s) ? s : ''; }
    if (typeof v === 'string') { var t = v.trim(); return /^\d{10,25}$/.test(t) ? t : ''; }
    return '';
  }
  var API_ID_KEY = /^(id|task_id|taskid|promotion_id|promotionid|ad_id|adid|plan_id|planid|uni_id|uni_promotion_id|seq_id)$/i;
  var API_NAME_KEY = /^(name|task_name|taskname|promotion_name|promotionname|ad_name|adname|title)$/i;
  var API_MAT_KEY = /(material|creative|video|aweme|item_ids|material_ids|materialids|creative_ids|video_ids)/i;

  function collectIdsDeep(v, out, depth) {
    if (v == null || depth > 4) return;
    var s = longNum(v);
    if (s) { if (out.indexOf(s) === -1) out.push(s); return; }
    if (Array.isArray(v)) { v.forEach(function (x) { collectIdsDeep(x, out, depth + 1); }); return; }
    if (typeof v === 'object') {
      Object.keys(v).forEach(function (k) {
        if (/^(id|material_id|materialid|creative_id|creativeid|video_id|videoid|aweme_id|awemeid|item_id|itemid)$/i.test(k)) {
          var idv = longNum(v[k]);
          if (idv && out.indexOf(idv) === -1) out.push(idv);
        } else if (API_MAT_KEY.test(k)) {
          collectIdsDeep(v[k], out, depth + 1);
        }
      });
    }
  }

  function looksLikeTask(obj, materialIds) {
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return false;
    var hasId = false, hasName = false;
    Object.keys(obj).forEach(function (k) {
      if (API_ID_KEY.test(k) && longNum(obj[k])) hasId = true;
      if (API_NAME_KEY.test(k) && typeof obj[k] === 'string' && obj[k].trim()) hasName = true;
    });
    return (hasId || hasName) && materialIds.length > 0;
  }

  // 从接口返回 JSON 里尽量通用地找“任务/计划对象 + 素材ID列表”（不依赖固定字段名；找不到就返回空）
  function extractApiTasks(items) {
    var found = [], map = {}, endpoints = [];
    (items || []).forEach(function (it) {
      if (!it || !it.data) return;
      if (it.url && endpoints.indexOf(it.url) === -1) endpoints.push(it.url);
      var seen = 0;
      function visit(node, depth) {
        if (!node || typeof node !== 'object' || depth > 9 || seen > 6000) return;
        seen++;
        if (Array.isArray(node)) { for (var i = 0; i < node.length && i < 800; i++) visit(node[i], depth + 1); return; }
        var obj = node;
        var matIds = [];
        Object.keys(obj).forEach(function (k) {
          if (API_MAT_KEY.test(k)) collectIdsDeep(obj[k], matIds, 0);
        });
        if (matIds.length && looksLikeTask(obj, matIds)) {
          var tid = '', nm = '';
          Object.keys(obj).forEach(function (k) {
            if (!tid && API_ID_KEY.test(k)) tid = longNum(obj[k]);
            if (!nm && API_NAME_KEY.test(k) && typeof obj[k] === 'string') nm = obj[k].trim().slice(0, 80);
          });
          if (tid || nm) {
            var key = (tid || ('name:' + nm)) + '|' + (obj.account_id || obj.advertiser_id || '');
            if (!map[key]) { map[key] = { taskId: tid, name: nm, materialIds: [], url: it.url || '' }; found.push(map[key]); }
            matIds.forEach(function (id) { if (map[key].materialIds.indexOf(id) === -1) map[key].materialIds.push(id); });
          }
        }
        Object.keys(obj).forEach(function (k) {
          if (obj[k] && typeof obj[k] === 'object') visit(obj[k], depth + 1);
        });
      }
      visit(it.data, 0);
    });
    return { tasks: found, endpoints: endpoints.slice(0, 8) };
  }

  async function fetchApiHints(timeout) {
    var items = [];
    try { items = await rawApiItems(timeout || 180); } catch (e) { items = []; }
    var ex = extractApiTasks(items);
    return { captured: items.length, endpoints: ex.endpoints, tasks: ex.tasks };
  }

  /**
   * 生成当前页结构摘要（未脱敏的原始文字交给 Core.buildDiagnosticsText 统一打码）
   */
  function pageDiagnostics(settings, meta) {
    var extra = (settings && settings.headerOverrides) || {};
    var tables = tableDiagnostics(extra);
    // 账户识别诊断：把“认成了什么、怎么认的、候选有哪些、锚点行文本”都带上，
    // 便于真实页面识别失败时精确定位（文字会经 Core.buildDiagnosticsText 统一脱敏）。
    var acc = null;
    try {
      var a = detectAccount();
      acc = {
        name: a.name || '', id: a.id || '', key: a.key || '',
        source: a.source || '', diag: a.diag || '', anchorText: a.anchorText || ''
      };
    } catch (e) { acc = { name: '', id: '', key: '', source: '', diag: 'detectAccount 抛错：' + String(e && e.message || e), anchorText: '' }; }
    return {
      at: Date.now(),
      version: (meta && meta.version) || '',
      path: location.pathname || '/',
      title: document.title || '',
      settings: { groupMode: (settings && settings.groupMode) || 'auto', headerOverrides: extra },
      lastScan: (meta && meta.lastScan) || null,
      account: acc,
      tables: tables,
      // 已经有可识别的数据表格时，表格样例里已包含勾选状态，不再重复列出复选框行
      checkboxRows: tables.length ? { count: 0, rows: [] } : checkboxRowsDiag()
    };
  }

  function pageInfo() {
    return {
      url: location.href,
      title: document.title,
      host: location.hostname,
      isQianchuan: /(^|\.)qianchuan\.jinritemai\.com$/.test(location.hostname)
    };
  }

  /* --------- 追投任务列表：只读当前页每行的勾选状态（v1.14.0，自动收勾选进队列用） --------- */
  function rowCheckboxOf(tr) {
    var cbs = Array.prototype.slice.call(tr.querySelectorAll('input[type=checkbox]'));
    if (cbs.length) {
      var enabled = cbs.filter(function (cb) { return !cb.disabled; });
      var vis = enabled.filter(function (cb) { return isVisible(cb); });
      return vis[0] || enabled[0] || cbs[0] || null;
    }
    return tr.querySelector('[role="checkbox"]') || null;
  }
  function rowCheckState(tr) {
    var cb = rowCheckboxOf(tr);
    if (!cb) return { checked: false, found: false, disabled: false };
    if (cb.tagName === 'INPUT') {
      var dis = !!cb.disabled;
      var mark = checkedMark(cb);
      var raw = mark != null ? (mark === true) : !!cb.checked;
      return { checked: raw && !dis, found: true, disabled: dis };
    }
    var dis2 = cb.getAttribute('aria-disabled') === 'true' || /(?:^|[\s_-])disabled(?:$|[\s_-])/i.test(classStr(cb));
    var aria = cb.getAttribute('aria-checked');
    var ds = cb.getAttribute('data-state') || '';
    var dc = cb.getAttribute('data-checked') || '';
    var raw2 = aria === 'true' || ds === 'checked' || dc === 'true' || /(?:^|[\s_-])(?:is-)?checked(?:$|[\s_-])/i.test(classStr(cb));
    return { checked: raw2 && !dis2, found: true, disabled: dis2 };
  }
  /**
   * 轻量扫描当前“追投任务列表”页：每行的计划ID / 名称 / 是否勾选。
   * 只读 DOM（不点击、不滚动、不发请求），用于面板自动把用户勾选的任务收进追投队列。
   */
  function scanCheckedPlans(settings) {
    var extra = (settings && settings.headerOverrides) || {};
    var tables = inspectTables(extra);
    if (!tables.length) return { ok: false, error: '当前页没有识别到任务列表表格', rows: [], selected: [], selectedCount: 0 };
    var picked = null;
    for (var ti = 0; ti < tables.length; ti++) {
      var t = tables[ti], hm = t.headerMap || {};
      if (hm.planName == null && hm.planId == null) continue;
      // 必须是追投任务列表：表头里有“追投 / 调控”类列（排除素材列表 / 普通计划列表误触发）
      var looksChase = (t.headers || []).some(function (h) { return /追投|调控/.test(String(h || '')); });
      if (!looksChase) continue;
      picked = t; break;
    }
    if (!picked) return { ok: false, error: '当前不是追投任务列表页（没识别到追投 / 调控列）', rows: [], selected: [], selectedCount: 0 };
    var headers = picked.headers, headerMap = picked.headerMap;
    var rows = [], selected = [];
    (picked.rows || []).forEach(function (tr) {
      var rawCells = rowCellEls(tr);
      if (!rawCells.length) return;
      var textAll = norm(tr.innerText);
      if (!textAll) return;
      if (Core.detectGroupHeader(textAll)) return;
      var aligned = alignRow(rawCells, headers);
      if (aligned.hasSpan || aligned.cols !== headers.length) return;
      var rowIds = Core.uniq(collectAttrIds(tr).concat(Core.extractIds(textAll)));
      var parsed = null;
      try { parsed = Core.parseRow(aligned.texts, { headers: headers, headerMap: headerMap, extraIds: [], rowIds: rowIds }); } catch (e) { parsed = null; }
      if (!parsed || (!parsed.planId && (!parsed.name || parsed.name === '未命名计划'))) return;
      var chk = rowCheckState(tr);
      var item = {
        key: parsed.planId ? ('p:' + parsed.planId) : ('n:' + norm(parsed.name).toLowerCase()),
        planId: parsed.planId || '', name: parsed.name || '',
        checked: !!chk.checked, hasCheckbox: !!chk.found, disabled: !!chk.disabled
      };
      rows.push(item);
      if (item.checked) selected.push(item);
    });
    return { ok: true, headers: headers, rows: rows, selected: selected, selectedCount: selected.length };
  }

  root.QFDom = {
    scanPage: scanPage,
    scanCheckedPlans: scanCheckedPlans,
    pageDiagnostics: pageDiagnostics,
    inspectTables: inspectTables,
    scanMaterialRows: scanMaterialRows,
    checkMaterials: checkMaterials,
    pageInfo: pageInfo,
    readCellMaterialPopover: readCellMaterialPopover,
    readPageMaterials: readPageMaterials,
    readHoveredOverlay: readHoveredOverlay,
    detectAccount: detectAccount,
    autoInvestAndFill: autoInvestAndFill,
    pausePlans: pausePlans,
    findSubmitButton: findSubmitButton,
    findChaseModal: findChaseModal,
    findFieldInputs: findFieldInputs,
    describeFieldInput: describeFieldInput,
    inputDescOf: inputDescOf,
    fetchApiHints: fetchApiHints,
    extractApiTasks: extractApiTasks
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);
