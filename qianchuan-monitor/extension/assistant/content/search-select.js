/*
 * 千川追投批量助手 - 可搜索下拉（QFSearchSelect）
 *
 * 把页面里每个原生 <select> 增强成「点开 → 顶部搜索框 + 选项列表」：
 *   - 原生 select 仍留在 DOM 里（视觉隐藏），选中后写回 value 并派发 change 事件，
 *     所以原有 data-act / data-set 的处理逻辑一行都不用改；
 *   - 原生的 optgroup 显示为分组标题，支持多关键词（空格分隔，全部命中才算命中），
 *     命中文字高亮；option 上的 data-kw 也会参与匹配（可以放隐藏的搜索词，如计划ID、手动分组）；
 *   - 键盘：↑↓ 移动、回车确认、Esc 关闭、Tab 关闭并把焦点还回触发按钮；
 *   - 点面板/页面其它地方自动收起；面板重绘前由调用方 close() 一下即可；
 *   - 样式只用 CSS 变量（--surface / --line / --ink / --accent* 等），
 *     面板（Shadow DOM）与工作台共用同一份样式，深浅主题自动跟着变。
 */
(function (root) {
  'use strict';

  var CSS = `
.qfx-wrap-el { display: inline-flex; max-width: 100%; min-width: 0; vertical-align: middle; position: relative; }
.qfx-wrap-el.grow { min-width: 150px; }
.qfx-wrap-el.qf-select, .qfx-wrap-el.sel { border: 0 !important; padding: 0 !important; background: transparent !important; box-shadow: none !important; }
.qfx-native { position: absolute !important; left: 0; top: 0; width: 1px !important; height: 1px !important; opacity: 0 !important; pointer-events: none !important; margin: 0 !important; padding: 0 !important; border: 0 !important; overflow: hidden; clip: rect(0 0 0 0); }
.qfx-btn { display: flex; align-items: center; width: 100%; min-width: 0; flex: 1 1 auto; font-family: inherit; font-size: 12.5px; line-height: 1.45; color: var(--ink); border: 1px solid var(--input-line); border-radius: 8px; padding: 6px 26px 6px 9px; background: var(--surface); cursor: pointer; position: relative; text-align: left; outline: none; transition: border-color .12s ease, box-shadow .12s ease; }
.qfx-btn:hover { border-color: var(--accent); }
.qfx-btn:focus-visible, .qfx-btn[aria-expanded="true"] { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-ring); }
.qfx-btn:disabled { opacity: .5; cursor: not-allowed; }
.qfx-txt { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.qfx-arrow { position: absolute; right: 9px; top: 50%; margin-top: -2px; width: 0; height: 0; border-left: 4px solid transparent; border-right: 4px solid transparent; border-top: 5px solid var(--muted); pointer-events: none; }
.qfx-pop { position: fixed; z-index: 2147483647; display: none; box-sizing: border-box; max-width: calc(100vw - 16px); background: var(--surface); color: var(--ink); border: 1px solid var(--line); border-radius: 12px; box-shadow: var(--shadow-pop, var(--shadow, 0 14px 36px rgba(15,23,42,.16))); padding: 8px; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif; font-size: 12.5px; line-height: 1.45; text-align: left; }
.qfx-pop.open { display: block; }
.qfx-pop * { box-sizing: border-box; }
.qfx-pop-head { display: flex; align-items: center; gap: 6px; }
.qfx-search { flex: 1; min-width: 0; width: 100%; font-family: inherit; font-size: 12.5px; color: var(--ink); background: var(--bg-soft, var(--surface-2)); border: 1px solid var(--input-line); border-radius: 8px; padding: 6px 8px; outline: none; }
.qfx-search:focus { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-ring); background: var(--surface); }
.qfx-search::placeholder { color: var(--faint); }
.qfx-count { flex: none; font-size: 11px; color: var(--faint); white-space: nowrap; }
.qfx-opts { position: relative; margin-top: 7px; max-height: 264px; overflow-y: auto; overscroll-behavior: contain; }
.qfx-opts::-webkit-scrollbar { width: 8px; }
.qfx-opts::-webkit-scrollbar-thumb { background: var(--input-line); border-radius: 4px; }
.qfx-opt { display: flex; align-items: flex-start; gap: 6px; padding: 8px 8px 7px; border-radius: 9px; cursor: pointer; color: var(--ink); border: 1px solid transparent; }
.qfx-opt + .qfx-opt { margin-top: 1px; }
.qfx-opt:hover, .qfx-opt.active { background: var(--accent-soft); }
.qfx-opt.on { background: var(--accent-soft); border-color: var(--accent-line); }
.qfx-opt.dis { opacity: .45; cursor: not-allowed; }
.qfx-opt.dis:hover { background: transparent; }
.qfx-opt .qfx-tick { flex: none; width: 13px; padding-top: 1px; font-size: 12px; font-weight: 700; line-height: 1.45; color: var(--accent); visibility: hidden; }
.qfx-opt.on .qfx-tick { visibility: visible; }
.qfx-opt .qfx-txt { flex: 1; min-width: 0; overflow: visible; white-space: normal; word-break: break-word; }
.qfx-opt-name { display: block; font-size: 13px; font-weight: 600; line-height: 1.45; color: var(--ink); letter-spacing: 0; }
.qfx-opt.on .qfx-opt-name { color: var(--accent-ink); }
.qfx-opt-desc { display: block; margin-top: 2px; font-size: 11.5px; font-weight: 400; line-height: 1.5; color: var(--muted); font-variant-numeric: tabular-nums; }
.qfx-opt.on .qfx-opt-desc { color: var(--ink-2); }
.qfx-opt mark { background: transparent; color: var(--accent-ink); font-weight: 700; padding: 0; }
.qfx-empty { display: none; padding: 16px 8px 12px; text-align: center; color: var(--faint); font-size: 12px; line-height: 1.6; }
.qfx-foot { margin-top: 6px; padding-top: 6px; border-top: 1px dashed var(--line-soft); font-size: 11px; color: var(--faint); display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
@media (prefers-reduced-motion: reduce) { .qfx-btn { transition: none; } }
`;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return c === '&' ? '&amp;' : c === '<' ? '&lt;' : c === '>' ? '&gt;' : c === '"' ? '&quot;' : '&#39;';
    });
  }
  function reEsc(s) { return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
  // 把命中的关键词包上 <mark>，其余转义；关键词为空时就是普通转义
  function highlight(text, tokens) {
    text = String(text == null ? '' : text);
    if (!tokens || !tokens.length) return esc(text);
    var re = new RegExp('(' + tokens.map(reEsc).join('|') + ')', 'gi');
    var out = '', last = 0, m;
    while ((m = re.exec(text))) {
      if (!m[0]) { re.lastIndex++; continue; }
      out += esc(text.slice(last, m.index)) + '<mark>' + esc(m[0]) + '</mark>';
      last = m.index + m[0].length;
    }
    return out + esc(text.slice(last));
  }

  // 当前打开的浮层状态（面板与工作台各自一个 JS 世界，模块级单例即可）
  var st = { pop: null, popHost: null, sel: null, trig: null, items: [], visible: [], cur: -1, docOk: false, input: null, listEl: null, countEl: null, emptyEl: null, footEl: null };

  function mkItem(o, g) {
    return {
      label: String(o.textContent == null ? '' : o.textContent).replace(/\s+/g, ' ').trim(),
      group: g || '',
      kw: o.getAttribute('data-kw') || '',
      value: o.value,
      disabled: !!o.disabled,
      selected: !!o.selected
    };
  }
  function collect(sel) {
    var out = [], nodes = sel.children, i, j, n, o;
    for (i = 0; i < nodes.length; i++) {
      n = nodes[i];
      if (n.tagName === 'OPTGROUP') {
        for (j = 0; j < n.children.length; j++) {
          o = n.children[j];
          if (o.tagName === 'OPTION') out.push(mkItem(o, n.label || ''));
        }
      } else if (n.tagName === 'OPTION') {
        out.push(mkItem(n, ''));
      }
    }
    return out;
  }

  function ensurePop(popHost) {
    if (st.pop && st.popHost === popHost) return st.pop;
    if (st.pop && st.pop.parentNode) st.pop.parentNode.removeChild(st.pop);
    var pop = document.createElement('div');
    pop.className = 'qfx-pop';
    pop.setAttribute('role', 'presentation');
    pop.innerHTML = '<div class="qfx-pop-head"><input class="qfx-search" type="text" placeholder="输入关键词搜索…" autocomplete="off" spellcheck="false" role="combobox" aria-expanded="true"><span class="qfx-count"></span></div>' +
      '<div class="qfx-opts" role="listbox"></div><div class="qfx-empty">没有匹配的选项</div>' +
      '<div class="qfx-foot"><span>↑↓ 选择 · 回车确认 · Esc 关闭</span><span class="qfx-sort"></span></div>';
    popHost.appendChild(pop);
    st.pop = pop; st.popHost = popHost;
    st.input = pop.querySelector('.qfx-search');
    st.listEl = pop.querySelector('.qfx-opts');
    st.countEl = pop.querySelector('.qfx-count');
    st.emptyEl = pop.querySelector('.qfx-empty');
    st.footEl = pop.querySelector('.qfx-foot');
    // 冒泡阶段拦下事件，别让面板/工作台的全局 click / input 处理逻辑看到浮层里的操作
    ['click', 'mousedown', 'mouseup', 'change', 'input', 'keydown'].forEach(function (ev) {
      pop.addEventListener(ev, function (e) { e.stopPropagation(); });
    });
    bindPop(pop);
    return pop;
  }

  function bindPop(pop) {
    st.input.addEventListener('input', function () { renderList(true); });
    st.input.addEventListener('keydown', function (e) {
      var k = e.key;
      if (k === 'ArrowDown') { e.preventDefault(); move(1); }
      else if (k === 'ArrowUp') { e.preventDefault(); move(-1); }
      else if (k === 'Enter') { e.preventDefault(); var it = activeItem(); if (it && !it.disabled) pick(it); }
      else if (k === 'Escape') { e.preventDefault(); var t = st.trig; close(); if (t && t.focus) { try { t.focus(); } catch (e2) {} } }
      else if (k === 'Tab') { e.preventDefault(); var t2 = st.trig; close(); if (t2 && t2.focus) { try { t2.focus(); } catch (e3) {} } }
    });
    st.listEl.addEventListener('click', function (e) {
      var row = e.target && e.target.closest ? e.target.closest('.qfx-opt') : null;
      if (!row || row.classList.contains('dis')) return;
      var idx = parseInt(row.getAttribute('data-i'), 10);
      var it = st.items[idx];
      if (it && !it.disabled) pick(it);
    });
    st.listEl.addEventListener('mousemove', function (e) {
      var row = e.target && e.target.closest ? e.target.closest('.qfx-opt') : null;
      if (!row || row.classList.contains('dis')) return;
      var pos = parseInt(row.getAttribute('data-pos'), 10);
      if (!isNaN(pos) && pos !== st.cur) setActive(pos, false);
    });
    st.listEl.addEventListener('mousedown', function (e) { e.preventDefault(); });
  }

  function installDoc() {
    if (st.docOk) return;
    st.docOk = true;
    document.addEventListener('mousedown', function (e) {
      if (!st.sel) return;
      var path = (e.composedPath && e.composedPath()) || [];
      if (st.pop && path.indexOf(st.pop) !== -1) return;
      if (st.trig && path.indexOf(st.trig) !== -1) return;
      close();
    }, true);
    var onMove = function () { if (st.sel) position(); };
    window.addEventListener('resize', onMove, true);
    window.addEventListener('scroll', onMove, true);
  }

  function setActive(pos, scroll) {
    if (!st.listEl) return;
    var old = st.listEl.querySelector('.qfx-opt.active');
    if (old) old.classList.remove('active');
    st.cur = pos;
    if (pos < 0) return;
    var row = st.listEl.querySelector('.qfx-opt[data-pos="' + pos + '"]');
    if (!row) return;
    row.classList.add('active');
    if (scroll !== false) {
      var top = row.offsetTop, bot = top + row.offsetHeight;
      if (top < st.listEl.scrollTop) st.listEl.scrollTop = top;
      else if (bot > st.listEl.scrollTop + st.listEl.clientHeight) st.listEl.scrollTop = bot - st.listEl.clientHeight;
    }
  }
  function activeItem() { return (st.cur >= 0 && st.cur < st.visible.length) ? st.items[st.visible[st.cur]] : null; }
  function move(d) {
    var n = st.visible.length;
    if (!n) return;
    var pos = st.cur;
    if (pos < 0) pos = d > 0 ? -1 : 0;
    for (var step = 0; step < n; step++) {
      pos = (pos + d + n) % n;
      var it = st.items[st.visible[pos]];
      if (it && !it.disabled) { setActive(pos, true); return; }
    }
  }

  // 把“名称（说明…）”拆成两行：名称加粗、括号里的说明小号弱化，不再显示重复的灰色分组小字
  function optParts(label) {
    var s = String(label == null ? '' : label).replace(/\s+/g, ' ').trim();
    var m = /^(.*?)（([\s\S]*)）$/.exec(s);
    if (m && m[1].trim() && m[2].trim()) return { name: m[1].trim(), desc: m[2].trim() };
    return { name: s, desc: '' };
  }
  function optHtml(it, tokens) {
    var p = optParts(it.label);
    if (!p.desc) return '<span class="qfx-opt-name">' + highlight(p.name, tokens) + '</span>';
    return '<span class="qfx-opt-name">' + highlight(p.name, tokens) + '</span><span class="qfx-opt-desc">' + highlight(p.desc, tokens) + '</span>';
  }
  function renderList(resetActive) {
    var items = st.items, tokens = String(st.input.value || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
    var out = [], vis = [], selPos = -1, firstPos = -1, any = false;
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      // 分组名不再显示；仍留在搜索词里（搜计划组名还能命中）
      var hay = (it.label + ' ' + it.group + ' ' + it.kw).toLowerCase();
      var ok = true;
      for (var k = 0; k < tokens.length; k++) { if (hay.indexOf(tokens[k]) === -1) { ok = false; break; } }
      if (!ok) continue;
      var pos = vis.length;
      vis.push(i);
      if (it.selected && selPos === -1 && !it.disabled) selPos = pos;
      if (firstPos === -1 && !it.disabled) firstPos = pos;
      out.push('<div class="qfx-opt' + (it.selected ? ' on' : '') + (it.disabled ? ' dis' : '') + '" data-i="' + i + '" data-pos="' + pos + '" role="option" aria-selected="' + (it.selected ? 'true' : 'false') + '"><span class="qfx-tick">✓</span><span class="qfx-txt">' + optHtml(it, tokens) + '</span></div>');
      any = true;
    }
    st.visible = vis;
    st.listEl.innerHTML = out.join('');
    st.listEl.style.display = any ? 'block' : 'none';
    st.emptyEl.style.display = any ? 'none' : 'block';
    st.countEl.textContent = tokens.length ? ('命中 ' + vis.length + ' / ' + items.length) : ('共 ' + items.length + ' 项');
    st.listEl.scrollTop = 0;
    if (resetActive) setActive(tokens.length ? firstPos : (selPos !== -1 ? selPos : firstPos), true);
    else setActive(selPos !== -1 ? selPos : firstPos, true);
  }

  function position() {
    if (!st.sel || !st.trig || !st.pop) return;
    if (!st.trig.isConnected) { close(); return; }
    var r = st.trig.getBoundingClientRect();
    var vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    var vh = window.innerHeight || document.documentElement.clientHeight || 768;
    var pop = st.pop;
    var w = Math.round(Math.min(Math.max(r.width, 272), Math.min(460, vw - 16)));
    pop.style.width = w + 'px';
    var left = r.left;
    if (left + w > vw - 8) left = vw - w - 8;
    if (left < 8) left = 8;
    var below = vh - r.bottom - 8;
    var above = r.top - 8;
    var useBelow = below >= 220 || below >= above;
    var maxH = Math.max(120, Math.min(useBelow ? below : above, vh - 16));
    pop.style.maxHeight = maxH + 'px';
    var listMax = Math.max(70, Math.min(290, maxH - 92));
    if (st.listEl) st.listEl.style.maxHeight = listMax + 'px';
    var ph = pop.offsetHeight;
    var top = useBelow ? (r.bottom + 6) : Math.max(8, r.top - 6 - ph);
    if (useBelow && top + ph > vh - 8) top = Math.max(8, vh - ph - 8);
    pop.style.left = Math.round(left) + 'px';
    pop.style.top = Math.round(Math.max(8, top)) + 'px';
  }

  function openFor(sel, trig, popHost) {
    close();
    installDoc();
    var pop = ensurePop(popHost);
    st.sel = sel; st.trig = trig;
    st.items = collect(sel);
    st.input.value = '';
    st.input.placeholder = sel.getAttribute('data-qfx-ph') || '输入关键词搜索…';
    renderList(false);
    pop.style.visibility = 'hidden';
    pop.classList.add('open');
    trig.setAttribute('aria-expanded', 'true');
    position();
    pop.style.visibility = '';
    try { st.input.focus(); } catch (e) {}
  }

  function sync(sel) {
    if (!sel) return;
    var trig = sel.__qfxTrig, txt = sel.__qfxTxt;
    if (!trig || !txt) return;
    var o = sel.options[sel.selectedIndex];
    var label = o ? String(o.textContent || '').replace(/\s+/g, ' ').trim() : '';
    txt.textContent = label || sel.getAttribute('data-qfx-empty') || '请选择';
    trig.title = label || '';
    trig.disabled = !!sel.disabled;
  }

  function close() {
    if (st.pop) st.pop.classList.remove('open');
    if (st.trig) { try { st.trig.setAttribute('aria-expanded', 'false'); } catch (e) {} }
    st.sel = null; st.trig = null; st.items = []; st.visible = []; st.cur = -1;
    if (st.input) st.input.value = '';
  }

  function pick(it) {
    var sel = st.sel, trig = st.trig;
    if (!sel) { close(); return; }
    var same = it.selected && sel.value === it.value;
    close();
    if (same) return;
    var old = sel.value;
    try { sel.value = it.value; } catch (e) {}
    sync(sel);
    if (sel.value === old && sel.value !== it.value) return;
    try { sel.dispatchEvent(new Event('change', { bubbles: true })); } catch (e2) {}
    void trig;
  }

  /*
   * enhance(container, opts)
   *   container：要扫描 <select> 的容器（面板传 .qf-body，工作台传 #main）
   *   opts.popHost：浮层挂在哪（面板传 .qf-wrap，工作台传 document.body）
   * 返回本次新增强的下拉个数；重复调用不会重复包装。
   */
  function enhance(container, opts) {
    if (!container || !container.querySelectorAll) return 0;
    opts = opts || {};
    var popHost = opts.popHost || document.body;
    var list = container.querySelectorAll('select');
    var n = 0;
    for (var i = 0; i < list.length; i++) {
      var sel = list[i];
      if (sel.__qfxDone) { sync(sel); continue; }
      if (sel.getAttribute('data-no-search') === '1') continue;
      sel.__qfxDone = true;
      var wrapEl = document.createElement('span');
      wrapEl.className = 'qfx-wrap-el' + (sel.className ? ' ' + sel.className : '');
      var stl = sel.getAttribute('style');
      if (stl) wrapEl.setAttribute('style', stl);
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'qfx-btn';
      btn.setAttribute('aria-haspopup', 'listbox');
      btn.setAttribute('aria-expanded', 'false');
      if (sel.id) btn.setAttribute('data-for', sel.id);
      if (sel.getAttribute('title')) btn.title = sel.getAttribute('title');
      btn.innerHTML = '<span class="qfx-txt"></span><span class="qfx-arrow"></span>';
      sel.parentNode.insertBefore(wrapEl, sel);
      wrapEl.appendChild(sel);
      wrapEl.appendChild(btn);
      sel.classList.add('qfx-native');
      sel.setAttribute('tabindex', '-1');
      sel.setAttribute('aria-hidden', 'true');
      sel.__qfxTrig = btn;
      sel.__qfxTxt = btn.querySelector('.qfx-txt');
      sync(sel);
      (function (s, b) {
        s.addEventListener('change', function () { sync(s); });
        b.addEventListener('click', function (e) {
          e.preventDefault(); e.stopPropagation();
          if (s.disabled) return;
          if (st.sel === s) { close(); return; }
          openFor(s, b, popHost);
        });
        b.addEventListener('keydown', function (e) {
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            if (s.disabled) return;
            if (st.sel !== s) openFor(s, b, popHost);
          }
        });
      })(sel, btn);
      n++;
    }
    return n;
  }

  root.QFSearchSelect = {
    CSS: CSS,
    enhance: enhance,
    close: close,
    isOpen: function () { return !!st.sel; },
    highlight: highlight
  };
})(typeof globalThis !== 'undefined' ? globalThis : this);
