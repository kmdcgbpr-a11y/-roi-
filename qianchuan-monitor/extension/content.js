(() => {
  'use strict';
  // 扩展重载 / 旧脚本残留时：先停掉旧实例再初始化，避免重复消息与心跳
  try { if (window.__qcInst && typeof window.__qcInst.stop === 'function') window.__qcInst.stop(); } catch (_) {}
  let livePort = null;
  const ME = {
    stopped: false,
    stop() {
      this.stopped = true;
      try { if (livePort) livePort.disconnect(); } catch (_) {}
      livePort = null;
    }
  };
  window.__qcInst = ME;
  // v1.13.0：旧版助手悬浮面板（已集成到软件内）残留在已打开页面上的宿主节点，重载后顺手清掉
  try { const _oh = document.getElementById('qf-helper-host'); if (_oh && _oh.parentNode) _oh.parentNode.removeChild(_oh); } catch (_) {}

  const T = e => ((e && (e.innerText || e.textContent)) || '').replace(/\u00a0/g, ' ').trim();
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const NUM = s => {
    if (s == null) return null;
    const m = String(s).replace(/[\s,¥￥元]/g, '').match(/-?\d+(?:\.\d+)?/);
    return m ? parseFloat(m[0]) : null;
  };
  const norm = s => String(s || '').replace(/\s+/g, '');
  const NUMRE = /^[¥￥]?\s*-?[\d,]+(?:\.\d+)?\s*(?:元|%)?$/;

  /* ── 表格识别（兼容固定列 / 多级表头 / 自绘表格） ──────────
   * 思路：不要求表头在同一父容器，而是按表头文字各自定位列矩形，
   * 再按横坐标把数值归到「调控预算 / 调控消耗」列，按纵坐标配对成行。 */
  function ownText(e) {
    let s = '';
    for (const n of e.childNodes) if (n.nodeType === 3) s += n.nodeValue;
    return s.replace(/\u00a0/g, ' ').trim();
  }
  function isVisible(r) {
    return !!r && r.width > 1 && r.height > 1 && r.bottom > 0 && r.right > 0 && r.top < innerHeight + 3000;
  }
  function inOwnBanner(e) {
    return !!(e.closest && e.closest('#qc-monitor-ring-banner'));
  }
  // 元素内文字的实际边界（避免单元格被拉伸后 top/center 失真）
  function textRect(e) {
    try {
      const rng = document.createRange();
      rng.selectNodeContents(e);
      const r = rng.getBoundingClientRect();
      if (r && r.width > 0 && r.height > 0) return r;
    } catch (_) {}
    return e.getBoundingClientRect();
  }

  const HEAD_KW = { name: ['任务名称', '计划名称'], budget: ['调控预算'], cost: ['调控消耗'], status: ['调控状态'], tou: ['追投方式'], roi: ['调控支付ROI'] };

  // 从表头文字节点向上取「表头单元格」矩形（整列宽度）
  function headerBox(el) {
    const r = el.getBoundingClientRect();
    let best = { el, r };
    let p = el.parentElement;
    const cy = (r.top + r.bottom) / 2;
    for (let i = 0; p && p !== document.body && i < 5; i++, p = p.parentElement) {
      const pr = p.getBoundingClientRect();
      if (pr.height > Math.max(76, r.height * 3.4)) break;
      if (pr.width > 640) break;
      if (Math.abs((pr.top + pr.bottom) / 2 - cy) > 14) break;
      if (pr.width >= best.r.width) best = { el: p, r: pr };
    }
    return best;
  }

  function detectTable() {
    const hits = { name: [], budget: [], cost: [], status: [], tou: [], roi: [] };
    for (const e of document.querySelectorAll('body *')) {
      if (inOwnBanner(e)) continue;
      const ot = ownText(e);
      if (!ot || ot.length > 12) continue;
      for (const k in HEAD_KW) {
        for (const kw of HEAD_KW[k]) {
          if (ot.indexOf(kw) !== -1 && ot.length <= kw.length + 4) {
            const r = e.getBoundingClientRect();
            if (isVisible(r)) hits[k].push({ el: e, r });
          }
        }
      }
    }
    // 同一行（纵坐标接近）、且最靠上的那组表头
    let g = null, bestScore = 1e18;
    for (const bb of hits.budget) {
      for (const cc of hits.cost) {
        const dy = Math.abs(bb.r.top - cc.r.top);
        if (dy > 14) continue;
        const y = (bb.r.top + cc.r.top) / 2;
        const nn = hits.name.find(x => Math.abs(x.r.top - y) <= 14) || null;
        const score = (nn ? 0 : 10000) + y + dy;
        if (score < bestScore) { bestScore = score; g = { b: bb, c: cc, n: nn }; }
      }
    }
    if (!g) return null;
    const bBox = headerBox(g.b.el);
    const cBox = headerBox(g.c.el);
    const nBox = g.n ? headerBox(g.n.el) : null;
    // 调控状态列（只有调控列表有：调控中 / 已暂停 / 调控失败）：用于只监控「调控中」任务
    let sBox = null;
    for (const s of hits.status) {
      if (Math.abs(s.r.top - g.b.r.top) > 14) continue;
      const bx = headerBox(s.el);
      if (!sBox || bx.r.left < sBox.r.left) sBox = bx;
    }
    // 追投方式列（控成本追投 / 放量追投）：只监控追投计划，并用这一列标注 控成本 / 放量
    let tBox = null;
    for (const x of hits.tou) {
      if (Math.abs(x.r.top - g.b.r.top) > 14) continue;
      const bx = headerBox(x.el);
      if (!tBox || bx.r.width > tBox.r.width) tBox = bx;
    }
    // 调控支付ROI 列（表头「调控支付ROI」，不是「支付ROI」）：用于 ROI 预警（规则在软件里单独设置）
    let rBox = null;
    for (const x of hits.roi) {
      if (Math.abs(x.r.top - g.b.r.top) > 14) continue;
      const bx = headerBox(x.el);
      if (!rBox || bx.r.width > rBox.r.width) rBox = bx;
    }
    return {
      bottom: Math.max(g.b.r.bottom, g.c.r.bottom),
      budgetCol: bBox.r,
      costCol: cBox.r,
      nameCol: nBox ? nBox.r : null,
      statusCol: sBox ? sBox.r : null,
      touCol: tBox ? tBox.r : null,
      roiCol: rBox ? rBox.r : null,
      budgetEl: bBox.el
    };

  }

  // 从单元格向上找到「行容器」：高度不超过整行，且只包含当前这一个预算单元格
  function rowAncestor(cellEl, allBudgetEls) {
    let best = cellEl;
    let p = cellEl;
    for (let i = 0; i < 8 && p; i++, p = p.parentElement) {
      if (p === document.body || p === document.documentElement) break;
      const r = p.getBoundingClientRect();
      if (r.height > 150) break;
      if (r.height >= 18) {
        let cnt = 0;
        for (const x of allBudgetEls) if (p.contains(x.el)) cnt++;
        if (cnt > 1) break;
      }
      best = p;
    }
    return best;
  }

  function collectRows(tb) {
    const minY = tb.bottom - 6;
    const nL = tb.nameCol ? tb.nameCol.left - 18 : -1e9;
    const nR = tb.nameCol ? tb.nameCol.right + 12 : tb.budgetCol.left - 8;
    const tolB = Math.max(14, Math.min(44, tb.budgetCol.width * 0.3));
    const tolC = Math.max(14, Math.min(44, tb.costCol.width * 0.3));
    const tolS = tb.statusCol ? Math.max(11, Math.min(52, tb.statusCol.width * 0.45)) : 0;
    const tolT = tb.touCol ? Math.max(12, Math.min(60, tb.touCol.width * 0.45)) : 0;
    const tolR = tb.roiCol ? Math.max(12, Math.min(46, tb.roiCol.width * 0.45)) : 0;
    const bs = [], cs = [], names = [], sts = [], tps = [], ros = [];
    for (const e of document.querySelectorAll('body *')) {
      if (inOwnBanner(e)) continue;
      const t = ownText(e);
      if (!t || t.length > 160) continue;
      const r = textRect(e);
      if (!isVisible(r) || r.bottom < minY) continue;
      const cx = (r.left + r.right) / 2, cy = (r.top + r.bottom) / 2;
      if (t.length <= 14 && /\d/.test(t) && NUMRE.test(t)) {
        if (cx >= tb.budgetCol.left - tolB && cx <= tb.budgetCol.right + tolB) {
          bs.push({ el: e, y: cy, val: NUM(t), r });
        } else if (cx >= tb.costCol.left - tolC && cx <= tb.costCol.right + tolC) {
          cs.push({ el: e, y: cy, val: NUM(t), r });
        } else if (tb.roiCol && cx >= tb.roiCol.left - tolR && cx <= tb.roiCol.right + tolR) {
          ros.push({ el: e, y: cy, val: NUM(t), r });
        }
      } else if (tb.statusCol && t.length <= 8 && cx >= tb.statusCol.left - tolS && cx <= tb.statusCol.right + tolS &&
                 /调控中|已暂停|调控失败/.test(t)) {
        sts.push({ el: e, y: cy, t, r });
      } else if (tb.touCol && t.length <= 16 && cx >= tb.touCol.left - tolT && cx <= tb.touCol.right + tolT &&
                 /控成本|放量|主计划/.test(t)) {
        tps.push({ el: e, y: cy, t, r });
      } else if (cx >= nL && cx <= nR && t.length >= 2) {
        names.push({ t, cy, top: r.top, el: e });
      }
    }
    if (!bs.length) return [];
    bs.sort((a, b) => a.y - b.y);
    cs.sort((a, b) => a.y - b.y);
    ros.sort((a, b) => a.y - b.y);
    const usedC = new Set(), usedB = new Set();
    const rows = [];
    for (const b of bs) {
      if (b.y <= tb.bottom + 2) continue;
      if (usedB.has(b.y)) continue;   // 同一行重复的数值节点
      usedB.add(b.y);
      let c = null, bd = 1e9;
      for (const x of cs) {
        if (usedC.has(x)) continue;
        const d = Math.abs(x.y - b.y);
        if (d < bd) { bd = d; c = x; }
      }
      if (!c || bd > 20) continue;
      usedC.add(c);

      // 调控支付ROI：同一行（纵向对齐）的 ROI 数值（该列没识别到 / 单元格是「—」时为 null）
      let roi = null;
      if (tb.roiCol && ros.length) {
        let rd = 1e9, br = null;
        for (const x of ros) {
          if (x.y <= tb.bottom + 2) continue;
          const d = Math.abs(x.y - b.y);
          if (d < rd) { rd = d; br = x; }
        }
        if (br && rd <= 20 && br.val != null && isFinite(br.val)) roi = br.val;
      }

      const cand = names
        .filter(n => Math.abs(n.cy - b.y) <= 32)
        .sort((a, c2) => a.top - c2.top);
      let text = '';
      for (const n of cand) text += (text ? '\n' : '') + n.t;
      const id = (text.match(/\d{12,}/) || [])[0] || '';
      let name = (text.replace(/\s*ID[:：]\s*\d+/ig, '').split('\n')
        .map(s => s.trim()).filter(Boolean)[0] || '');
      name = name.replace(/\s*ID[:：].*$/i, '').trim().slice(0, 80);
      if (!name) continue;
      if (/共\s*\d+\s*条(任务|记录)/.test(name)) continue;

      // 调控状态：只监控「调控中」；已暂停 / 调控失败 一律跳过（未识别到状态列时保持全量兼容）
      let stText = '';
      if (tb.statusCol && sts.length) {
        let sd = 1e9, bestSt = null;
        for (const s of sts) {
          if (s.y <= tb.bottom - 2) continue;
          const d = Math.abs(s.y - b.y);
          if (d < sd) { sd = d; bestSt = s; }
        }
        if (bestSt && sd <= 22) stText = bestSt.t;
        if (stText && stText.indexOf('调控中') === -1) continue;
      }

      const rightRow = rowAncestor(b.el, bs);
      const els = [rightRow];
      if (cand.length) {
        const rh = rightRow.getBoundingClientRect().height || 44;
        let lr = cand[0].el, p = cand[0].el.parentElement;
        for (let i = 0; p && p !== document.body && i < 6; i++, p = p.parentElement) {
          const pr = p.getBoundingClientRect();
          if (pr.height > rh * 1.15) break;
          lr = p;
        }
        if (lr && !rightRow.contains(lr) && !lr.contains(rightRow)) els.push(lr);
      }
      // 追投方式：控成本追投 = 控成本计划，放量追投 = 放量计划；主计划 / 非追投行一律跳过
      let tpText = '', ptype = '';
      if (tb.touCol) {
        let td = 1e9, bestTp = null;
        for (const x of tps) {
          if (x.y <= tb.bottom + 2) continue;
          const d = Math.abs(x.y - b.y);
          if (d < td) { td = d; bestTp = x; }
        }
        if (bestTp && td <= 26) tpText = bestTp.t;
        if (/控成本/.test(tpText)) ptype = '控成本';
        else if (/放量/.test(tpText)) ptype = '放量';
        if (/主计划/.test(tpText)) continue;
        if (tpText && !ptype) continue;
        if (!tpText && tps.length) continue;
      }
      rows.push({ name, id, budget: b.val, cost: c.val, status: stText, ptype, roi, els });
    }
    return rows;
  }

  function readTable() {
    let tb = null;
    try { tb = detectTable(); } catch (_) { tb = null; }
    if (!tb) return { tb: null, rows: [] };
    let rows = [];
    try { rows = collectRows(tb); } catch (_) { rows = []; }
    return { tb, rows };
  }

  async function ensureTiaokongTab() {
    if (detectTable()) return true;
    const els = Array.from(document.querySelectorAll('[role="tab"],a,button,div,span,li'))
      .filter(e => {
        const t = T(e);
        if (e.children.length && e.getAttribute('role') !== 'tab') return false;
        return t === '调控' || (e.getAttribute('role') === 'tab' && t.indexOf('调控') !== -1 && t.length <= 8);
      });
    els.sort((a, b) => (b.getAttribute('role') === 'tab') - (a.getAttribute('role') === 'tab'));
    for (const e of els.slice(0, 6)) {
      try {
        e.click();
        for (let i = 0; i < 12; i++) {
          await sleep(180);
          if (detectTable()) return true;
        }
      } catch (_) {}
    }
    return !!detectTable();
  }

  function extractPlans() {
    const out = new Map();
    for (const a of document.querySelectorAll('a[href*="adId="]')) {
      const m = a.href.match(/adId=(\d{10,})/);
      if (m) out.set(m[1], { id: m[1], name: T(a).slice(0, 60) || m[1], href: a.href.split('#')[0] });
    }
    if (!out.size) {
      for (const e of document.querySelectorAll('[data-ad-id],[data-id]')) {
        const id = e.getAttribute('data-ad-id') || e.getAttribute('data-id');
        if (id && /^\d{10,}$/.test(id)) out.set(id, { id, name: T(e).slice(0, 60) || id, href: '' });
      }
    }
    return Array.from(out.values());
  }

  /* ── 户信息 / 在投直播间：只读页面顶部文字，不点击、不修改页面 ── */
  function parseMoneyText(s) {
    if (s == null) return null;
    const t = String(s).replace(/[\s,¥￥元]/g, '');
    const m = t.match(/^(\d+(?:\.\d+)?)(万)?$/);
    if (!m) return null;
    return Math.round(parseFloat(m[1]) * (m[2] ? 10000 : 1) * 100) / 100;
  }

  function topInnerText() {
    try {
      return ((document.body && document.body.innerText) || '').slice(0, 8000).replace(/\u00a0/g, ' ');
    } catch (_) { return ''; }
  }

  function urlParam(names) {
    try {
      const q = new URLSearchParams(location.search);
      for (const n of names) {
        const v = q.get(n);
        if (v) return v;
      }
    } catch (_) {}
    for (const n of names) {
      const m = location.href.match(new RegExp('[?&#]' + n + '=(\\d{5,})'));
      if (m) return m[1];
    }
    return '';
  }

  const trimStatusTail = s => String(s || '').replace(/(直播中|正在直播|未开播|已下播|直播已结束|已结束).*$/, '').replace(/^[\s:：·\-|｜]+|[\s·\-|｜]+$/g, '').trim();

  // 选「当前选中」的投放模式：文字更深 / 更粗的那个
  function activeMode(top) {
    const cands = [];
    try {
      const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n, guard = 0;
      while ((n = w.nextNode()) && guard++ < 6000) {
        const s = (n.nodeValue || '').replace(/\u00a0/g, ' ').trim();
        if (s !== '全域投放' && s !== '标准投放') continue;
        const el = n.parentElement;
        if (!el) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2 || r.top < 0 || r.top > 360) continue;
        const st = getComputedStyle(el);
        const fw = parseInt(st.fontWeight, 10) || 400;
        const cm = (st.color || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/);
        const lum = cm ? (0.299 * +cm[1] + 0.587 * +cm[2] + 0.114 * +cm[3]) : 128;
        cands.push({ s, score: (fw >= 600 ? 100 : 0) + (100 - Math.min(100, lum)) });
      }
    } catch (_) {}
    if (cands.length) {
      cands.sort((a, b) => b.score - a.score);
      return cands[0].s;
    }
    if (/全域投放/.test(top)) return '全域投放';
    if (/标准投放/.test(top)) return '标准投放';
    return '';
  }

  // 右上角账号切换器：账户名 + 「ID: 1859901421880364」（只读，不点击）
  function extractTopAccount() {
    try {
      const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n, guard = 0;
      while ((n = w.nextNode()) && guard++ < 4000) {
        const s = (n.nodeValue || '').replace(/\u00a0/g, ' ').trim();
        if (!s || s.length > 40) continue;
        const m = s.match(/^(?:ID|id|Id)\s*[:：]\s*(\d{6,})$/);
        if (!m) continue;
        const el = n.parentElement;
        if (!el) continue;
        const r = el.getBoundingClientRect();
        // 账号切换器在页面最顶部（<140px）；调控任务表行里也可能出现「ID: 数字」，必须排除
        if (r.width < 2 || r.height < 2 || r.top < 0 || r.top > 140) continue;
        let box = el;
        for (let k = 0; k < 5 && box && box !== document.body; k++, box = box.parentElement) {
          const t = T(box).replace(/\s+/g, ' ').trim();
          if (t.length > 160) break;
          const before = t.split(/ID\s*[:：]\s*\d{6,}/)[0].trim();
          const nm = before.replace(/^[^\u4e00-\u9fa5A-Za-z0-9]+|[^\u4e00-\u9fa5A-Za-z0-9]+$/g, '').slice(0, 40);
          const isTaskLike = /\d{1,2}:\d{2}/.test(nm) || /^\d{8}[_-]/.test(nm) || /追投|预算|消耗|调控|计划/.test(nm);
          if (nm.length >= 2 && !isTaskLike &&
              !/^(ID|抖音电商|巨量千川|全域投放|标准投放|账户|账号)$/.test(nm)) {
            return { name: nm, id: m[1] };
          }
        }
      }
    } catch (_) {}
    return { name: '', id: '' };
  }

  function extractAccount() {
    const t = topInnerText();
    let aavid = urlParam(['aavid', 'aadvid', 'advertiser_id', 'account_id']);
    let balance = null, daily = '';
    let m = t.match(/(?:千川)?可用余额\s*(?:[（(]\s*元\s*[）)])?\s*[:：]?\s*[¥￥]?\s*([\d,]+(?:\.\d+)?\s*万?)/);
    if (m) balance = parseMoneyText(m[1]);
    m = t.match(/(?:千川)?日预算\s*(?:[（(]\s*元\s*[）)])?\s*[:：]?\s*(不限|[¥￥]?\s*[\d,]+(?:\.\d+)?\s*万?)/);
    if (m) daily = m[1].replace(/\s+/g, '');
    let name = '';
    // 户名优先取右上角账号切换器（真实千川户名），取不到再用 抖音号/账户名 兜底
    const ta = extractTopAccount();
    if (!aavid && ta.id) aavid = ta.id;
    if (ta.name) name = trimStatusTail(ta.name).slice(0, 30);
    if (!name) {
      m = t.match(/(?:账户名(?:称)?|抖音号)\s*[:：]\s*([^\s|｜，,>（(]{1,40})/);
      if (m) name = trimStatusTail(m[1]).slice(0, 30);
    }
    return { aavid, name, balance, daily, mode: activeMode(t), url: location.href, title: document.title };
  }

  // 直播大屏 / 含直播状态条页面的顶部行：… 直播间名 + 直播中/未开播 … + 开播时间 …
  function findTopStatusRow() {
    try {
      const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n, guard = 0;
      while ((n = w.nextNode()) && guard++ < 5000) {
        const s = (n.nodeValue || '').replace(/\u00a0/g, ' ').trim();
        if (!s || s.length > 40) continue;
        const isTime = s.indexOf('开播时间') !== -1;
        const isSt = /^(直播中|未开播|已下播|直播已结束|已结束)(\s*\d+\s*(?:小时|分钟|天).*)?$/.test(s);
        if (!isTime && !isSt) continue;
        let el = n.parentElement;
        if (!el) continue;
        const r0 = el.getBoundingClientRect();
        if (r0.width < 2 || r0.height < 2 || r0.top < 0 || r0.top > 280) continue;
        for (let k = 0; k < 6 && el && el !== document.body; k++, el = el.parentElement) {
          const t = T(el).replace(/\s+/g, ' ');
          if (t.length > 260) break;
          const sm = t.match(/(直播中|未开播|已下播|直播已结束)/);
          if (!sm) continue;
          // 必须同时带上直播间名（状态徽标本身可能只有「直播中 1小时48分钟」）
          const before = t.slice(0, sm.index).trim();
          if (before.length >= 2 && /[\u4e00-\u9fa5A-Za-z]/.test(before)) return t;
        }
      }
    } catch (_) {}
    return '';
  }

  // 当前千川户绑定的在投直播间：只认页面顶部那一处「抖音号：xxx / 直播间：xxx」，
  // 不扫表格 / 卡片 / 弹层里的其它账号，避免把别的直播间或抖音号当成直播间名
  function findTopRoomByAccount() {
    const bad = /[:：]|状态|直播中|未开播|已下播|开播时间|小时|分钟|更多|切换|全部|不限|请选择|暂无数据|加载中|搜索|输入|收起|展开|返回|刷新|关闭|确定|取消/;
    const accept = (raw) => {
      let nm = trimStatusTail(String(raw || '')).replace(/^直播间|^抖音号/, '').trim().slice(0, 40);
      if (!nm || nm.length < 2) return '';
      if (nm.length > 30) return '';
      if (bad.test(nm)) return '';
      if (/^[\d,.\s]+$/.test(nm)) return '';
      return nm;
    };
    try {
      const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n, guard = 0, best = null;
      while ((n = w.nextNode()) && guard++ < 6000) {
        const s = (n.nodeValue || '').replace(/\u00a0/g, ' ').trim();
        if (!s || s.length > 45 || s.indexOf('抖音号') === -1) continue;
        let el = n.parentElement;
        if (!el) continue;
        // 向上找 1~2 层，兼容「抖音号：」与名字被拆成两个节点的写法
        let cand = '';
        let box = el;
        for (let k = 0; k < 3 && box && box !== document.body; k++, box = box.parentElement) {
          const t = T(box).replace(/\s+/g, ' ').trim();
          if (t.length > 60) break;
          const m = t.match(/^抖音号\s*[:：]\s*(.+)$/);
          if (m) { cand = accept(m[1]); if (cand) break; }
        }
        if (!cand) {
          const m = s.match(/^抖音号\s*[:：]\s*(.+)$/);
          if (m) cand = accept(m[1]);
        }
        if (!cand) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) continue;
        if (r.top > 200 || r.bottom < -40) continue;      // 只要页面顶部栏，表格里靠下的不算
        if (el.closest('tr, [role="row"], table, [role="dialog"], [class*="modal"], [class*="drawer"]')) continue;
        if (!best || r.top < best.top) best = { name: cand, top: r.top };
      }
      return best ? best.name : '';
    } catch (_) { return ''; }
  }

  function extractLives() {
    const out = [];
    const add = (name, status, roomId) => {
      if (out.length >= 1) return;                     // 一个浏览器 = 一个直播间，只保留一条
      let nm = trimStatusTail(name).replace(/^直播间|^抖音号/, '').trim();
      nm = trimStatusTail(nm).slice(0, 30);
      if (!nm || nm.length < 2) return;
      if (/^(直播间|抖音号|推直播间|直播中|未开播|已下播|更多|切换|全部|不限|收起|展开|返回|刷新|关闭|确定|取消)$/.test(nm)) return;
      if (/^(请选择|选择|全部直播间|所有直播间|搜索|请输入|暂无数据|加载中)/.test(nm)) return;
      if (/^[\d,.\s]+$/.test(nm) || /[:：]|状态|开播时间|数据口径|小时|分钟|资质|到期|提醒|查看|点击/.test(nm)) return;
      out.push({ name: nm, status: status || '', roomId: roomId || '' });
    };
    const roomId = urlParam(['live_room_id', 'room_id', 'liveRoomId']);
    // ① 顶部直播状态行（带真实开播状态，如「双星休闲品牌店 直播中」）：最可信
    let rowText = '';
    try { rowText = findTopStatusRow(); } catch (_) {}
    if (rowText) {
      const sm = rowText.match(/(直播中|未开播|已下播|直播已结束)/);
      if (sm) {
        const before = rowText.slice(0, sm.index).trim();
        const nm = before.match(/([^\s|｜]{2,30})\s*$/);
        if (nm) add(nm[1], sm[1], roomId);
        if (out.length) return out;
      }
    }
    // ② 顶部「推直播间」旁的「抖音号：xxx」：当前千川户绑定的在投直播间
    let topRoom = '';
    try { topRoom = findTopRoomByAccount(); } catch (_) {}
    if (topRoom) { add(topRoom, '', roomId); if (out.length) return out; }
    // ③ 兜底：只看页面最顶部一小段文字，且只取第一处，不再全页扫描
    const head = topInnerText().slice(0, 700);
    const m = head.match(/(?:抖音号|直播间)\s*[:：]\s*([^\s|｜，,>（(]{2,40})/);
    if (m) { add(m[1], '', roomId); if (out.length) return out; }
    const lm = head.match(/([^\s|｜]{2,30})\s*\n?\s*直播中/);
    if (lm) add(lm[1], '直播中', roomId);
    return out;
  }

  function collect() {
    const res = readTable();
    const rows = res.rows.map(r => ({ name: r.name, id: r.id, budget: r.budget, cost: r.cost, status: r.status || '', ptype: r.ptype || '', roi: (r.roi == null ? null : r.roi) }));
    const drNow = findDateRange();
    return {
      url: location.href,
      title: document.title,
      rows,
      plans: extractPlans(),
      hasTable: !!res.tb,
      hasStatus: !!(res.tb && res.tb.statusCol),
      planInfo: planInfo(),
      planTypes: planTypeCounts(res.rows, res.tb),
      dateEnd: drNow ? drNow.end : '',
      statusFilter: statusFilterValue(),
      touFilter: touFilterValue(),
      rowsFound: rows.length,
      sample: rows.length ? '' : document.body.innerText.slice(0, 1200)
    };
  }

  /* ── 日期范围自动切「今天」+ 刷新（仅在监控页调用） ─────────── */
  function localToday() {
    const d = new Date();
    const p = n => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }
  const DATE_RE = /(\d{4}-\d{2}-\d{2})\s*[-~至—–]\s*(\d{4}-\d{2}-\d{2})/;

  function visibleFast(e) {
    if (!e || !e.getBoundingClientRect) return false;
    const r = e.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    try {
      if (e.checkVisibility) return e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
    } catch (_) {}
    const st = getComputedStyle(e);
    return st.display !== 'none' && st.visibility !== 'hidden' && Number(st.opacity) !== 0;
  }

  // 页面上「开始日期 / 结束日期」两个只读输入框（投放管理右上角日期组件就是这样：两个 input，
  // 没有一整段文本，因此只能按 placeholder / 值成对识别）
  function dateInputPair() {
    const ins = [];
    try {
      for (const ip of document.querySelectorAll('input')) {
        if (inOwnBanner(ip) || !visibleFast(ip)) continue;
        const r = ip.getBoundingClientRect();
        // 允许略微滚出窗口上方（点击前会先滚回视野），只排除明显在页面下方/远处的
        if (r.top > 480 || r.bottom < -260 || r.width < 30) continue;
        const v = String(ip.value || '').trim();
        const ph = String(ip.getAttribute('placeholder') || '');
        if (!/^\d{4}-\d{2}-\d{2}$/.test(v) && !/日期/.test(ph)) continue;
        ins.push({ el: ip, v, ph, r });
      }
    } catch (_) {}
    ins.sort((a, b) => a.r.top - b.r.top || a.r.left - b.r.left);
    for (let i = 0; i < ins.length; i++) {
      const a = ins[i];
      for (let j = i + 1; j < ins.length; j++) {
        const b = ins[j];
        if (Math.abs(b.r.top - a.r.top) > 14) continue;
        if (b.r.left <= a.r.left + 10) continue;
        // 同一行左右两个日期框：左=开始日期，右=结束日期
        const r = {
          top: Math.min(a.r.top, b.r.top), left: a.r.left, right: b.r.right,
          bottom: Math.max(a.r.bottom, b.r.bottom), width: b.r.right - a.r.left,
          height: Math.max(a.r.bottom, b.r.bottom) - Math.min(a.r.top, b.r.top)
        };
        return {
          el: a.el, startEl: a.el, endEl: b.el, start: a.v, end: b.v, r,
          text: (a.v || a.ph || '开始日期') + ' ~ ' + (b.v || b.ph || '结束日期')
        };
      }
    }
    return null;
  }

  // 找页面上可见的日期范围控件（两个只读 input、或一整段文本 2026-12-18 ~ 2026-12-18、或两个分开的日期文本）
  function findDateRange() {
    // ① 最稳：成对的开始/结束日期 input
    const pair = dateInputPair();
    if (pair) return pair;
    let best = null;
    const consider = (el, text) => {
      if (!el || inOwnBanner(el)) return;
      const m = String(text || '').match(DATE_RE);
      if (!m) return;
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2 || !visibleFast(el)) return;
      if (!best || r.top < best.r.top - 4 || (Math.abs(r.top - best.r.top) <= 4 && r.left < best.r.left)) {
        best = { el, startEl: el, start: m[1], end: m[2], r, text: String(text).trim() };
      }
    };
    try {
      for (const ip of document.querySelectorAll('input')) {
        const v = (ip.value || '') + ' ' + (ip.getAttribute('placeholder') || '');
        if (DATE_RE.test(v)) consider(ip, v);
      }
    } catch (_) {}
    if (best) return best;
    try {
      const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n;
      while ((n = w.nextNode())) {
        const s = (n.nodeValue || '').replace(/\u00a0/g, ' ').trim();
        if (!s || s.length > 70 || s.indexOf('20') === -1 || !DATE_RE.test(s)) continue;
        consider(n.parentElement, s);
      }
    } catch (_) {}
    if (best) return best;
    // 起止日期拆成两个元素（常见于自绘日期组件）
    const singles = [];
    try {
      const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n;
      while ((n = w.nextNode())) {
        const s = (n.nodeValue || '').trim();
        if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) continue;
        const el = n.parentElement;
        if (!el || !visibleFast(el) || inOwnBanner(el)) continue;
        const r = el.getBoundingClientRect();
        if (r.top > 320) continue;
        singles.push({ el, text: s, r });
      }
    } catch (_) {}
    singles.sort((a, b) => a.r.top - b.r.top || a.r.left - b.r.left);
    for (let i = 0; i < singles.length; i++) {
      const a = singles[i];
      const b = singles.find(x => x !== a && Math.abs(x.r.top - a.r.top) <= 14 && x.r.left > a.r.left + 20);
      if (b) {
        best = {
          el: b.el, startEl: a.el, endEl: b.el, start: a.text, end: b.text,
          r: { top: a.r.top, left: a.r.left, right: b.r.right, bottom: Math.max(a.r.bottom, b.r.bottom) },
          text: a.text + ' - ' + b.text
        };
        break;
      }
    }
    return best;
  }

  function dateRangeIsToday(today) {
    const dr = findDateRange();
    return !!(dr && dr.start === today && dr.end === today);
  }

  function clickEl(el) {
    if (!el) return false;
    try { el.click(); return true; } catch (_) {
      return strongClick(el);
    }
  }

  // 完整鼠标事件序列（pointerdown→mousedown→pointerup→mouseup→click）：
  // 有些下拉/日期组件只监听 mousedown，单纯 el.click() 打不开
  function strongClick(el) {
    if (!el) return false;
    try {
      const r = el.getBoundingClientRect();
      const o = {
        bubbles: true, cancelable: true, view: window, button: 0,
        clientX: r.left + Math.max(1, r.width) / 2, clientY: r.top + Math.max(1, r.height) / 2
      };
      try { el.scrollIntoView({ block: 'nearest' }); } catch (_) {}
      for (const pair of [['pointerdown', 'mousedown'], ['pointerup', 'mouseup']]) {
        if (typeof PointerEvent === 'function') {
          try { el.dispatchEvent(new PointerEvent(pair[0], o)); } catch (_) {}
        }
        try { el.dispatchEvent(new MouseEvent(pair[1], o)); } catch (_) {}
      }
      try { el.click(); } catch (_) {
        try { el.dispatchEvent(new MouseEvent('click', o)); } catch (_) {}
      }
      return true;
    } catch (_) { return false; }
  }

  // 在弹层和页面上找文字完全等于 words 的可点击小控件（「今天」「确定」等）
  function findTextControls(words) {
    const out = [];
    const seen = new Set();
    const push = e => {
      if (!e || seen.has(e) || inOwnBanner(e)) return;
      const t = T(e);
      if (!t || t.length > 6 || words.indexOf(t) === -1) return;
      if (!visibleFast(e)) return;
      const r = e.getBoundingClientRect();
      if (r.width > 190 || r.height > 64) return;
      seen.add(e);
      out.push({ el: e, r, t });
    };
    const q = '[class*="picker"] button,[class*="picker"] span,[class*="picker"] div,[class*="picker"] a,' +
      '[class*="calendar"] button,[class*="calendar"] span,[class*="calendar"] div,' +
      '[class*="preset"] *, [class*="dropdown"] button,[class*="dropdown"] li,[class*="dropdown"] span,' +
      '[class*="popover"] button,[class*="popover"] span,[class*="popover"] div,' +
      '[role="button"], button, a, li';
    try { for (const e of document.querySelectorAll(q)) push(e); } catch (_) {}
    if (!out.length) {
      try {
        for (const e of document.querySelectorAll('span,div,button,a,li,label')) push(e);
      } catch (_) {}
    }
    // 去掉被其他同名候选包住的外层容器（保留最内层）
    return out.filter(a => !out.some(b => b !== a && a.el.contains(b.el) && b.el !== a.el));
  }

  function closePickerPopup() {
    try {
      const ae = document.activeElement || document.body;
      for (const t of [ae, document]) {
        t.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true }));
      }
    } catch (_) {}
    try { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); } catch (_) {}
  }

  // 在弹层附近挑「文字完全等于 words」的最合适小控件：优先浮层容器内、其次离锚点近、面积小
  function pickControl(words, anchorRect) {
    const cands = findTextControls(words);
    const popSel = '[class*="picker" i],[class*="dropdown" i],[class*="popup" i],[class*="overlay" i],' +
      '[class*="calendar" i],[class*="preset" i],[class*="portal" i],[class*="popover" i],[class*="trigger" i],' +
      '[class*="select" i],[role="listbox"],[role="dialog"],[class*="modal" i]';
    const A = anchorRect || null;
    let best = null, bestScore = 1e9;
    for (const c of cands) {
      if (!visibleFast(c.el)) continue;
      const r = c.r;
      if (r.width < 6 || r.height < 6) continue;
      let score = (r.width * r.height) / 100;
      let inPop = false;
      try { inPop = !!(c.el.closest && c.el.closest(popSel)); } catch (_) {}
      if (!inPop) score += 5000;
      if (A) {
        const ax = A.left + (A.right != null ? A.right - A.left : (A.width || 0)) / 2;
        const ay = A.top + (A.bottom != null ? A.bottom - A.top : (A.height || 0)) / 2;
        const dx = Math.abs((r.left + r.right) / 2 - ax);
        const dy = Math.abs((r.top + r.bottom) / 2 - ay);
        if (dx > 640 || dy > 640) score += 20000;
        score += Math.min(dx + dy, 600);
      }
      if (score < bestScore) { bestScore = score; best = c; }
    }
    return best;
  }

  async function setRangeToToday(today) {
    for (let attempt = 0; attempt < 2; attempt++) {
      let dr = findDateRange();
      if (!dr) return false;
      if (dr.start === today && dr.end === today) return true;
      const opener = dr.startEl || dr.el;
      // 日期框滚出视野（例如表格往下滚了很多）时先滚回来，否则日历弹层会定位到屏幕外
      try {
        const o0 = opener.getBoundingClientRect();
        if (o0.top < 4 || o0.bottom > innerHeight - 4) {
          opener.scrollIntoView({ block: 'center', inline: 'nearest' });
          await sleep(180);
          dr = findDateRange() || dr;
        }
      } catch (_) {}
      clickEl(opener);
      let btn = null;
      for (let i = 0; i < 14; i++) {
        await sleep(160);
        btn = pickControl(['今天', '今日', '当天'], dr.r);
        if (btn) break;
      }
      if (!btn) {
        strongClick(opener);
        for (let i = 0; i < 14; i++) {
          await sleep(160);
          btn = pickControl(['今天', '今日', '当天'], dr.r);
          if (btn) break;
        }
      }
      if (!btn) { closePickerPopup(); await sleep(200); continue; }
      clickEl(btn.el);
      let ok = false;
      for (let i = 0; i < 16; i++) {
        await sleep(180);
        if (dateRangeIsToday(today)) { ok = true; break; }
      }
      if (!ok && btn.el && btn.el.isConnected) {
        strongClick(btn.el);
        for (let i = 0; i < 10; i++) {
          await sleep(180);
          if (dateRangeIsToday(today)) { ok = true; break; }
        }
      }
      if (!ok) {
        // 有些组件点完预设还需点「确定」才会应用
        const okBtn = pickControl(['确定', '确认', '应用', '完成'], dr.r);
        if (okBtn) {
          clickEl(okBtn.el);
          for (let i = 0; i < 10; i++) {
            await sleep(180);
            if (dateRangeIsToday(today)) { ok = true; break; }
          }
        }
      }
      if (ok) { closePickerPopup(); return true; }
      closePickerPopup();
      await sleep(220);
    }
    return false;
  }

  /* ── 「投放状态」筛选：监控时切到「调控中」，只监控调控中计划 ─────────
     投放管理 → 调控 顶部筛选「投放状态」选项：全部（包括已删除）/ 调控中 / 已暂停 / 调控失败 / 已删除 */
  const STATUS_FILTER_VALS = ['全部（包括已删除）', '全部(包括已删除)', '全部（包括已暂停）', '全部(包括已暂停）', '调控中', '已暂停', '调控失败', '已删除'];

  function findStatusFilterInput() {
    // ① 已选中某项：靠值识别（值为上述选项之一、且不是日期框）
    try {
      for (const ip of document.querySelectorAll('input')) {
        if (inOwnBanner(ip) || !visibleFast(ip)) continue;
        const r = ip.getBoundingClientRect();
        if (r.top > 480 || r.bottom < -260 || r.width < 30) continue;
        if (/日期/.test(String(ip.getAttribute('placeholder') || ''))) continue;
        const v = String(ip.value || '').trim();
        if (STATUS_FILTER_VALS.indexOf(v) !== -1 || v === '全部') return ip;
      }
    } catch (_) {}
    // ② 空值时（显示 placeholder「请选择」）：靠左侧「投放状态」文字，取同一行右边最近的 input
    try {
      const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      let n, guard = 0;
      while ((n = w.nextNode()) && guard++ < 8000) {
        const s = (n.nodeValue || '').replace(/\u00a0/g, ' ');
        if (s.indexOf('投放状态') === -1) continue;
        const el = n.parentElement;
        if (!el) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 1 || r.top > 460 || r.bottom < -260) continue;
        let best = null, bd = 1e9;
        for (const ip of document.querySelectorAll('input')) {
          if (!visibleFast(ip)) continue;
          if (/日期/.test(String(ip.getAttribute('placeholder') || ''))) continue;
          const ir = ip.getBoundingClientRect();
          if (Math.abs(ir.top - r.top) > 26) continue;
          const d = ir.left - r.right;
          if (d < -40 || d > 280) continue;
          if (d < bd) { bd = d; best = ip; }
        }
        if (best) return best;
      }
    } catch (_) {}
    return null;
  }

  function statusFilterValue() {
    const ip = findStatusFilterInput();
    return ip ? String(ip.value || '').trim() : '';
  }

  async function setStatusFilterToActive() {
    const ip0 = findStatusFilterInput();
    if (!ip0) return { ok: false, changed: false, value: '' };
    if (String(ip0.value || '').trim() === '调控中') return { ok: true, changed: false, value: '调控中' };
    let ir = ip0.getBoundingClientRect();
    try {
      if (ir.top < 4 || ir.bottom > innerHeight - 4) {
        ip0.scrollIntoView({ block: 'center', inline: 'nearest' });
        await sleep(180);
        ir = ip0.getBoundingClientRect();
      }
    } catch (_) {}
    // 在下拉弹层里找文字为「调控中」的选项（排除表格里「调控状态」列的调控中）
    const findOpt = () => {
      const out = [];
      const popSel = '[class*="select" i],[class*="dropdown" i],[class*="popup" i],[class*="overlay" i],' +
        '[class*="portal" i],[role="listbox"],[class*="popover" i],[class*="picker" i],[class*="popper" i]';
      try {
        const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        let n, guard = 0;
        while ((n = w.nextNode()) && guard++ < 12000) {
          const s = String(n.nodeValue || '').replace(/\u00a0/g, ' ').trim();
          if (s !== '调控中') continue;
          const el = n.parentElement;
          if (!el || inOwnBanner(el)) continue;
          if (T(el) !== '调控中') continue;
          if (!visibleFast(el)) continue;
          const r = el.getBoundingClientRect();
          if (r.width < 8 || r.height < 8 || r.width > 320 || r.height > 60) continue;
          // 选项就在筛选框正下方/正上方一点；表格行在更下面，用几何范围排除
          if (r.bottom < ir.top - 12 || r.top > ir.bottom + 140) continue;
          if (r.right < ir.left - 60 || r.left > ir.right + 90) continue;
          try { if (el.closest('tr,[role="row"],table')) continue; } catch (_) {}
          if (out.some(x => x.el === el)) continue;
          let inPop = false;
          try { inPop = !!(el.closest && el.closest(popSel)); } catch (_) {}
          out.push({ el, r, inPop });
        }
      } catch (_) {}
      // 优先弹层容器里的选项（表格行里的「调控中」不能当选项点）
      const pops = out.filter(x => x.inPop);
      const pool = pops.length ? pops : out;
      pool.sort((a, b) => (a.r.width * a.r.height) - (b.r.width * b.r.height));
      return pool[0] || null;
    };
    clickEl(ip0);
    let opt = null;
    for (let i = 0; i < 12 && !opt; i++) { await sleep(140); opt = findOpt(); }
    if (!opt) {
      strongClick(ip0);
      for (let i = 0; i < 12 && !opt; i++) { await sleep(140); opt = findOpt(); }
    }
    if (!opt) { closePickerPopup(); return { ok: false, changed: false, value: statusFilterValue() }; }
    clickEl(opt.el);
    let ok = false;
    for (let i = 0; i < 14; i++) {
      await sleep(160);
      if (statusFilterValue() === '调控中') { ok = true; break; }
    }
    if (!ok) {
      const o2 = findOpt();
      if (o2) {
        strongClick(o2.el);
        for (let i = 0; i < 10; i++) {
          await sleep(160);
          if (statusFilterValue() === '调控中') { ok = true; break; }
        }
      }
    }
    if (!ok) closePickerPopup();
    return { ok, changed: ok, value: statusFilterValue() };
  }

  /* ── 「追投方式」筛选：要同时看到控成本追投 / 放量追投两类计划，
     若筛选被选中了某一类，自动点「清空 ✕」或选「全部」取消选择。 ───────── */
  const TOU_FILTER_VALS = ['控成本追投', '放量追投', '控成本投放', '放量投放', '控成本', '放量'];
  const TOU_ALL_VALS = ['', '请选择', '全部', '不限', '全部（包括已删除）', '全部(包括已删除)', '全部（包括已暂停）', '全部(包括已暂停)'];

  function findTouFilterInput() {
    // 只有选中某一类时 input.value 才会是「控成本追投 / 放量追投」；未选时是空或「请选择」
    try {
      for (const ip of document.querySelectorAll('input')) {
        if (inOwnBanner(ip) || !visibleFast(ip)) continue;
        const r = ip.getBoundingClientRect();
        if (r.top > 480 || r.bottom < -260 || r.width < 24) continue;
        if (/日期/.test(String(ip.getAttribute('placeholder') || ''))) continue;
        const v = String(ip.value || '').trim();
        if (TOU_FILTER_VALS.indexOf(v) !== -1) return ip;
      }
    } catch (_) {}
    return null;
  }

  function touFilterValue() {
    const ip = findTouFilterInput();
    return ip ? String(ip.value || '').trim() : '';
  }

  function touFilterCleared(v) {
    return TOU_ALL_VALS.indexOf(String(v || '').trim()) !== -1;
  }

  // 下拉框选中值后才会出现「清空 ✕」小按钮（允许清空的下拉组件）
  function findTouClearBtn(ip) {
    let box = ip;
    for (let i = 0; i < 6 && box && box !== document.body; i++, box = box.parentElement) {
      try {
        if (box.querySelectorAll('input').length > 1) break;
        const cands = box.querySelectorAll(
          '[class*="clear" i],[aria-label*="清空"],[aria-label*="清除"],[title*="清空"],[title*="清除"]');
        for (const c of cands) {
          if (c === ip) continue;
          const r = c.getBoundingClientRect();
          if (r.width < 4 || r.height < 4) continue;
          return c;
        }
      } catch (_) {}
    }
    return null;
  }

  async function clearTouFilter() {
    const ip0 = findTouFilterInput();
    if (!ip0) return { ok: true, changed: false, value: '' };
    const v0 = String(ip0.value || '').trim();
    if (touFilterCleared(v0)) return { ok: true, changed: false, value: v0 };
    let ir = ip0.getBoundingClientRect();
    try {
      if (ir.top < 4 || ir.bottom > innerHeight - 4) {
        ip0.scrollIntoView({ block: 'center', inline: 'nearest' });
        await sleep(160);
        ir = ip0.getBoundingClientRect();
      }
    } catch (_) {}
    const checkDone = () => {
      const v = touFilterValue();
      return touFilterCleared(v) ? { ok: true, changed: true, value: v } : null;
    };
    // ① 点下拉框里的「清空 ✕」
    try { ip0.dispatchEvent(new MouseEvent('mouseover', { bubbles: true })); } catch (_) {}
    await sleep(120);
    let clr = findTouClearBtn(ip0);
    if (clr) {
      strongClick(clr);
      for (let i = 0; i < 10; i++) {
        await sleep(140);
        const d = checkDone();
        if (d) return d;
      }
    }
    // ② 打开下拉框，选「全部 / 不限」
    clickEl(ip0);
    await sleep(240);
    let picked = false;
    for (const word of ['全部', '不限', '清空', '重置']) {
      const opt = pickControl([word], ir);
      if (opt) {
        clickEl(opt.el);
        picked = true;
        break;
      }
    }
    if (picked) {
      for (let i = 0; i < 12; i++) {
        await sleep(140);
        const d = checkDone();
        if (d) return d;
      }
    }
    // ③ 弹层打开后再找一次清空按钮
    clr = findTouClearBtn(ip0);
    if (clr) {
      strongClick(clr);
      for (let i = 0; i < 8; i++) {
        await sleep(140);
        const d = checkDone();
        if (d) return d;
      }
    }
    closePickerPopup();
    await sleep(140);
    const vf = touFilterValue();
    return { ok: touFilterCleared(vf), changed: false, value: vf };
  }

  // 表格前几行签名：切日期/切筛选后等数据从旧值变成新值且连续两次一致再采集
  function tableSig() {
    try {
      const rows = readTable().rows || [];
      return rows.slice(0, 6).map(r => (r.name || '') + '|' + r.budget + '|' + r.cost + '|' + (r.status || '') + '|' + (r.roi == null ? '' : r.roi)).join(',');
    } catch (_) { return ''; }
  }

  async function waitTableChanged(pre, maxMs) {
    const t0 = Date.now();
    let prev = null, stable = 0;
    while (Date.now() - t0 < (maxMs || 2800)) {
      await sleep(240);
      let txt = '';
      try { txt = document.body.innerText || ''; } catch (_) {}
      if (/暂无数据|没有找到|没有符合/.test(txt)) return true;
      const sg = tableSig();
      if (sg && sg !== pre) {
        if (prev === sg) stable++; else stable = 0;
        if (stable >= 2) return true;
      } else stable = 0;
      prev = sg;
    }
    return false;
  }

  function findRefreshControl() {
    const hits = [];
    const sel = '[aria-label*="刷新"],[title*="刷新"],[data-testid*="refresh" i],[data-testid*="reload" i],' +
      '[class*="refresh" i],[class*="reload" i]';
    try {
      for (const e of document.querySelectorAll(sel)) {
        if (inOwnBanner(e)) continue;
        const r = e.getBoundingClientRect();
        if (r.width < 6 || r.height < 6 || r.width > 72 || r.height > 72) continue;
        if (!visibleFast(e)) continue;
        // 尽量避免点到「刷新时间」这类文字块
        const t = T(e);
        if (t.length > 6 && !e.querySelector('svg')) continue;
        hits.push({ el: e, r, score: r.top + (e.tagName === 'BUTTON' ? -20 : 0) });
      }
    } catch (_) {}
    if (!hits.length) {
      for (const b of findTextControls(['刷新', '刷新数据', '更新数据'])) hits.push({ el: b.el, r: b.r, score: b.r.top });
    }
    if (!hits.length) return null;
    hits.sort((a, b) => a.score - b.score);
    const e = hits[0].el;
    return e.closest('button,[role="button"],a') || e;
  }

  // 计划详情页（含「数据 / 效果诊断 / 素材 / 调控 / 详情 / 日志 / 保障历史」标签栏）≠ 投放管理调控列表页
  function isDetailPage() {
    try {
      // 注意：投放管理列表页的网址里也可能带空的 adId=，只有真实 adId 数字才是计划详情页
      if (/[?&]adId=\d{6,}/.test(location.href)) return true;
    } catch (_) {}
    try {
      const s = document.querySelectorAll('[role="tab"], [class*="tabs-tab"], [class*="tab-item"]');
      let cnt = 0, hasDetailTab = false;
      for (const e of s) {
        const t = T(e);
        if (t === '素材' || t === '调控' || t === '效果诊断' || t === '数据' || t === '详情' || t === '日志' || t === '保障历史') {
          cnt++;
          if (t === '效果诊断' || t === '保障历史' || t === '日志') hasDetailTab = true;
        }
      }
      if (cnt >= 3 && hasDetailTab) return true;
    } catch (_) {}
    return false;
  }

  // 计划详情页内部当前选中的子标签（数据 / 效果诊断 / 素材 / 调控 / 详情 / 日志 / 保障历史）
  // 只有真正停在「调控」子标签时，表格才是调控任务表；素材等页即使有相似列也不采集
  function activeInnerTab() {
    const names = ['数据', '效果诊断', '素材', '调控', '详情', '日志', '保障历史'];
    let active = '';
    try {
      const sel = '[role="tab"], [class*="tabs-tab"], [class*="tab-item"], [class*="tabItem"]';
      for (const e of document.querySelectorAll(sel)) {
        const t = T(e).replace(/\s+/g, ' ').trim();
        if (names.indexOf(t) === -1) continue;
        let cls = '';
        try { cls = String((e.className && e.className.baseVal !== undefined) ? e.className.baseVal : (e.className || '')); } catch (_) {}
        const on = e.getAttribute('aria-selected') === 'true' ||
          e.getAttribute('aria-current') === 'page' ||
          /(?:^|[\s_-])(active|selected|current|checked)(?:$|[\s_-])/i.test(cls) ||
          /active|selected/i.test(cls);
        if (on) active = t;
      }
    } catch (_) {}
    return active;
  }

  /* ── 计划投放方式：控成本 / 放量（每个账号单独统计条数） ─────
   * 计划详情页页头有「投放方式： 控成本 / 放量」+「计划ID：...」，按计划ID去重；
   * 投放管理计划列表页的「投放设置」列逐行写着「控成本投放 / 放量投放」，逐行计数。 */
  function planInfo() {
    let mode = '', planId = '';
    try {
      const m0 = String(location.href || '').match(/[?&]adId=(\d{6,})/);
      if (m0) planId = m0[1];
      const t = topInnerText();
      const m1 = t.match(/投放方式\s*[:：]\s*(控成本|放量)/);
      if (m1) mode = m1[1];
      if (!planId) {
        const m2 = t.match(/计划ID\s*[:：]\s*(\d{10,})/);
        if (m2) planId = m2[1];
      }
    } catch (_) {}
    if (!mode) {
      // 文本被拆成多个节点时兜底：找「投放方式」所在小容器再匹配 控成本 / 放量
      try {
        const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        let n, guard = 0;
        while ((n = w.nextNode()) && guard++ < 5000) {
          const s = String(n.nodeValue || '').replace(/\u00a0/g, ' ').trim();
          if (!s || s.length > 40 || s.indexOf('投放方式') === -1) continue;
          const el = n.parentElement;
          let box = el;
          for (let k = 0; k < 3 && box && box !== document.body; k++, box = box.parentElement) {
            const bt = T(box);
            if (bt.length > 120) break;
            const m = bt.match(/投放方式\s*[:：]?\s*(控成本|放量)/);
            if (m) { mode = m[1]; break; }
          }
          if (mode) break;
        }
      } catch (_) {}
    }
    return { planId: planId, mode: mode };
  }

  /* ── 计划条数：只统计「追投计划」，不统计主计划 ──────────────
   * 调控表「追投方式」列：控成本追投 = 控成本计划，放量追投 = 放量计划；
   * 只数当前表里「调控中」且带追投方式的行（主计划已被 collectRows 过滤掉）。
   * 页面不是调控列表页 / 找不到「追投方式」列时返回 null（界面显示「—」，不显示假的 0 条）。 */
  function planTypeCounts(rows, tb) {
    try {
      if (!tb) {
        const res = readTable();
        tb = res.tb;
        if (!rows) rows = res.rows;
      }
      if (!tb || !tb.touCol) return null;
      let cost = 0, volume = 0;
      for (const r of (rows || [])) {
        if (!r) continue;
        if (r.ptype === '控成本') cost++;
        else if (r.ptype === '放量') volume++;
      }
      return { cost: cost, volume: volume, total: cost + volume };
    } catch (_) { return null; }
  }

  // 仅监控页调用：① 右上角日期切「今天」② 「投放状态」筛选切「调控中」
  // 两边都没动时才点一次刷新按钮让数据最新
  async function ensureTodayAndRefresh() {
    const today = localToday();
    let changed = false, dateChanged = false, dateOk = false;
    let filterChanged = false, filterOk = false;
    let touChanged = false, touOk = false, touVal = '';
    try {
      const dr = findDateRange();
      if (dr) {
        if (dr.start === today && dr.end === today) {
          dateOk = true;
        } else {
          dateChanged = true;
          dateOk = await setRangeToToday(today);
          await sleep(500);
        }
      }
    } catch (_) {}
    try {
      const fr = await setStatusFilterToActive();
      filterOk = !!(fr && fr.ok);
      filterChanged = !!(fr && fr.changed);
      if (filterChanged) await sleep(450);
    } catch (_) {}
    try {
      const tr = await clearTouFilter();
      touOk = !!(tr && tr.ok);
      touChanged = !!(tr && tr.changed);
      touVal = (tr && tr.value) || '';
      if (touChanged) await sleep(450);
    } catch (_) {}
    let refreshed = false;
    if (!dateChanged && !filterChanged && !touChanged) {
      try {
        const btn = findRefreshControl();
        if (btn) { clickEl(btn); refreshed = true; await sleep(300); }
      } catch (_) {}
    }
    changed = (dateChanged && dateOk) || filterChanged || touChanged;
    return {
      today: dateOk || dateRangeIsToday(today),
      changed: changed, dateChanged: dateChanged, dateOk: dateOk,
      filterChanged: filterChanged, filterOk: filterOk,
      filter: statusFilterValue(), refreshed: refreshed,
      touChanged: touChanged, touOk: touOk, touFilter: touVal
    };
  }

  /* ── 圈选标记 + 命中计划清单 ───────────────────────────── */
  const STYLE_ID = 'qc-monitor-ring-style';
  const BANNER_ID = 'qc-monitor-ring-banner';
  let hlTimer = null, retryTimer = null, activeCmd = null, focusKey = '';
  let watchTimer = null, watchBusy = false, watchLastSig = '';

  function ensureStyle() {
    if (document.getElementById(STYLE_ID)) return;
    const s = document.createElement('style');
    s.id = STYLE_ID;
    s.textContent = [
      '@keyframes qcRingFlash {',
      ' 0%,100% { box-shadow:0 0 0 3px rgba(229,72,77,.95), 0 0 14px 3px rgba(229,72,77,.35); }',
      ' 50% { box-shadow:0 0 0 5px #E5484D, 0 0 26px 9px rgba(229,72,77,.72); }',
      '}',
      '.qc-ring { outline:3px solid #E5484D !important; outline-offset:-3px !important;',
      ' border-radius:8px !important; background-color:rgba(255,238,238,.72) !important;',
      ' animation:qcRingFlash 1s ease-in-out infinite !important; position:relative !important;',
      ' z-index:2147483000 !important; }',
      '.qc-ring-soft { outline:2px dashed #E5484D !important; outline-offset:-2px !important;',
      ' border-radius:6px !important; background-color:rgba(255,246,246,.55) !important; }',
      '.qc-banner { position:fixed !important; top:0 !important; left:0 !important; right:0 !important;',
      ' z-index:2147483647 !important; background:#FFFFFF !important; border-bottom:3px solid #E5484D !important;',
      ' box-shadow:0 6px 24px rgba(20,30,50,.18) !important; color:#1B2430 !important;',
      ' font:13px/1.5 "Microsoft YaHei",sans-serif !important; padding:10px 130px 11px 18px !important;',
      ' letter-spacing:.2px !important; }',
      '.qc-banner-title { font-weight:700 !important; color:#C62B31 !important; font-size:14px !important; margin-right:12px !important; }',
      '.qc-hint { color:#6B7787 !important; font-size:12px !important; }',
      '.qc-hit { display:inline-block !important; margin:5px 6px 0 0 !important; padding:3px 9px !important;',
      ' border:1px solid #F3C8CA !important; background:#FFF5F5 !important; border-radius:4px !important;',
      ' color:#C62B31 !important; cursor:pointer !important; font:12px/1.4 "Microsoft YaHei",sans-serif !important; }',
      '.qc-hit:hover { background:#FFE3E4 !important; }',
      '.qc-hit.active { background:#E5484D !important; color:#fff !important; border-color:#E5484D !important; font-weight:700 !important; }',
      '.qc-close { position:absolute !important; right:16px !important; top:12px !important;',
      ' background:#F1F3F6 !important; color:#1B2430 !important; border:1px solid #E5E9EF !important;',
      ' border-radius:4px !important; padding:5px 12px !important; cursor:pointer !important;',
      ' font:12px/1.4 "Microsoft YaHei",sans-serif !important; }',
      '.qc-close:hover { background:#E7EBF0 !important; }'
    ].join('\n');
    (document.head || document.documentElement).appendChild(s);
  }

  function clearHighlight() {
    clearTimeout(hlTimer);
    clearTimeout(retryTimer);
    clearTimeout(watchTimer);
    watchTimer = null;
    document.querySelectorAll('.qc-ring,.qc-ring-soft')
      .forEach(e => e.classList.remove('qc-ring', 'qc-ring-soft'));
    const b = document.getElementById(BANNER_ID);
    if (b) b.remove();
  }

  function hitKey(h) { return String(h.id || h.name || ''); }
  // 0 不匹配 / 2 前缀匹配（需金额一致，避免同名批次误圈）/ 3 精确匹配（ID 或全名）
  function hitScore(r, h) {
    const t = norm((r.id || '') + ' ' + (r.name || ''));
    if (!t) return 0;
    if (h.id && (r.id === String(h.id) || t.indexOf(norm(h.id)) !== -1)) return 3;
    const hn = norm(h.name);
    if (hn && t.indexOf(hn) !== -1) return 3;
    if (hn && hn.length >= 6 && t.indexOf(hn.slice(0, 10)) !== -1) {
      const bOk = h.budget == null || Number(h.budget) === Number(r.budget);
      const cOk = h.cost == null || Number(h.cost) === Number(r.cost);
      return (bOk && cOk) ? 2 : 0;
    }
    return 0;
  }

  // 列表是虚拟滚动时，逐屏滚动把目标行滚进 DOM
  let scrollDir = 1;
  function scrollListOnce() {
    const tb = detectTable();
    if (!tb) return false;
    let c = tb.budgetEl.parentElement;
    while (c && c !== document.body) {
      const st = getComputedStyle(c);
      if (/(auto|scroll|overlay)/.test(st.overflowY) && c.scrollHeight > c.clientHeight + 40) break;
      c = c.parentElement;
    }
    if (!c || c === document.body) {
      const root = document.scrollingElement || document.documentElement;
      if (root && root.scrollHeight > root.clientHeight + 40) c = root; else return false;
    }
    const max = c.scrollHeight - c.clientHeight;
    if (c.scrollTop >= max - 4) scrollDir = -1;
    else if (c.scrollTop <= 4) scrollDir = 1;
    const before = c.scrollTop;
    c.scrollTop = Math.max(0, Math.min(max, before + scrollDir * Math.max(120, c.clientHeight * 0.8)));
    return c.scrollTop !== before;
  }

  function hitPct(h) {
    if (h && h.pct != null && isFinite(Number(h.pct))) return Number(h.pct);
    const b = Number(h && h.budget), c = Number(h && h.cost);
    return (isFinite(b) && b > 0 && isFinite(c)) ? (c / b * 100) : null;
  }

  /* ── 预警规则（与 monitor.py 的 pick_rule / eval_budget 完全一致）──
     新协议：rules.items = [{min,min_inc,max,max_inc,mode:'pct'|'remain',orange,red}, ...]
       · 按调控预算范围匹配；同时命中多条时取范围更窄的那条（同范围按先后）；
       · mode='pct'：消耗占预算 ≥ orange 橙 / ≥ red 红；
       · mode='remain'：剩余预算 < orange 橙 / < red 红；
       · 默认规则（全部预算兜底）也是 items 里 id='base' 的一条，可在软件里编辑 / 删除；
       · 没有任何规则命中（例如默认规则被删除）→ 不预警。
     旧版命令没有 items 时，退回原来的固定三档逻辑。 */
  function ruleCfg(cmd) {
    const r = (cmd && cmd.rules) || {};
    const num = (v, d) => (v != null && isFinite(Number(v))) ? Number(v) : d;
    return {
      items: Array.isArray(r.items) ? r.items : null,
      orange_pct: num(r.base_orange_pct, num(r.orange_pct, num(cmd && cmd.orange_pct, 50))),
      red_pct: num(r.base_red_pct, num(r.red_pct, num(cmd && cmd.red_pct, 70))),
      small_lt: num(r.small_lt, 200),
      small_orange_pct: num(r.small_orange_pct, 40),
      small_red_pct: num(r.small_red_pct, 50),
      mid_gt: num(r.mid_gt, 1000),
      mid_orange_left: num(r.mid_orange_left, 500),
      mid_red_left: num(r.mid_red_left, 300),
      high_gt: num(r.high_gt, 2000),
      high_orange_left: num(r.high_orange_left, 800),
      high_red_left: num(r.high_red_left, 500),
      // 调控支付ROI 预警规则列表（独立规则）：[{enabled,min_cost,kind:'value'|'drop',orange,red}]
      roi_rules: Array.isArray(r.roi_rules) ? r.roi_rules : []
    };
  }

  function ruleMatch(rl, b) {
    if (!rl || typeof rl !== 'object') return null;
    const has = v => v != null && v !== '';
    const mn = has(rl.min) ? Number(rl.min) : null;
    const mx = has(rl.max) ? Number(rl.max) : null;
    if (mn !== null && !isFinite(mn)) return null;
    if (mx !== null && !isFinite(mx)) return null;
    if (mn !== null) {
      if (rl.min_inc ? (b < mn) : (b <= mn)) return null;
    }
    if (mx !== null) {
      if (rl.max_inc ? (b > mx) : (b >= mx)) return null;
    }
    const fo = Number(rl.orange), fr = Number(rl.red);
    if (!isFinite(fo) || !isFinite(fr)) return null;
    const md = (rl.mode === 'remain' || rl.mode === 'left') ? 'remain' : 'pct';
    return { rl: rl, mn: mn, mx: mx, mode: md, orange: fo, red: fr };
  }

  function evalBudget(b, c, rules) {
    b = Number(b); c = Number(c);
    if (!(b > 0) || !isFinite(c)) return { level: '', tag: '', pct: null, balance: null };
    const pct = c / b * 100;
    const bal = b - c;
    const fmt = x => String(Math.round(x * 100) / 100);
    let mode = 'pct', o = rules.orange_pct, rd = rules.red_pct, prefix = '';
    if (Array.isArray(rules.items)) {
      let best = null, bestKey = null;
      rules.items.forEach((rl, idx) => {
        const hit = ruleMatch(rl, b);
        if (!hit) return;
        let key;
        if (hit.mn !== null && hit.mx !== null) key = [0, hit.mx - hit.mn, idx];
        else if (hit.mn !== null) key = [1, -hit.mn, idx];
        else if (hit.mx !== null) key = [1, hit.mx, idx];
        else key = [2, 0, idx];
        const better = !bestKey || key[0] < bestKey[0] ||
          (key[0] === bestKey[0] && (key[1] < bestKey[1] ||
            (key[1] === bestKey[1] && key[2] < bestKey[2])));
        if (better) { bestKey = key; best = hit; }
      });
      if (!best) {
        // 新协议：没有任何规则命中（例如默认规则被删除）→ 不预警
        return { level: '', tag: '', pct: pct, balance: bal };
      }
      mode = best.mode; o = best.orange; rd = best.red;
      if (best.mn !== null && best.mx !== null) {
        prefix = '预算' + fmt(best.mn) + '~' + fmt(best.mx);
      } else if (best.mn !== null) {
        prefix = '预算' + (best.rl.min_inc ? '≥' : '>') + fmt(best.mn);
      } else if (best.mx !== null) {
        prefix = '预算' + (best.rl.max_inc ? '≤' : '<') + fmt(best.mx);
      }
    } else {
      // 旧协议兜底：原来的固定三档（预算<200 / >1000 / >2000）
      if (b < rules.small_lt) {
        o = rules.small_orange_pct; rd = rules.small_red_pct;
        prefix = '预算<' + fmt(rules.small_lt);
      } else if (b > rules.high_gt) {
        mode = 'remain'; o = rules.high_orange_left; rd = rules.high_red_left;
        prefix = '预算>' + fmt(rules.high_gt);
      } else if (b > rules.mid_gt) {
        mode = 'remain'; o = rules.mid_orange_left; rd = rules.mid_red_left;
        prefix = '预算>' + fmt(rules.mid_gt);
      }
    }
    let level = '';
    if (mode === 'pct') level = (pct >= rd) ? 'red' : ((pct >= o) ? 'orange' : '');
    else level = (bal < rd) ? 'red' : ((bal < o) ? 'orange' : '');
    const line = (level === 'red') ? rd : o;
    const body = (mode === 'pct') ? ('占比≥' + fmt(line) + '%') : ('余额<' + fmt(line));
    const tag = prefix ? (prefix + ' ' + body) : body;
    return { level: level, tag: tag, pct: pct, balance: bal };
  }

  function showBanner(cmd, found) {
    const list = (cmd.hits && cmd.hits.length) ? cmd.hits : [cmd];
    const rules = ruleCfg(cmd);
    const sig = [found, focusKey,
      list.map(h => hitKey(h) + ':' + h.budget + ':' + h.cost).join(',')].join('|');
    const old = document.getElementById(BANNER_ID);
    if (old && old.dataset.sig === sig) return;   // 内容没变就不重建，避免重试时闪烁
    if (old) old.remove();
    const b = document.createElement('div');
    b.id = BANNER_ID;
    b.className = 'qc-banner';
    b.dataset.sig = sig;
    const title = document.createElement('span');
    title.className = 'qc-banner-title';
    title.textContent = '⚠ 已达红色预警线　共 ' + list.length + ' 条';
    b.appendChild(title);
    const hint = document.createElement('span');
    hint.className = 'qc-hint';
    hint.textContent = found ? '点击名称可切换圈选目标：' : '正在切到「调控」页并定位任务…';
    b.appendChild(hint);
    const line = document.createElement('div');
    for (const h of list.slice(0, 12)) {
      const btn = document.createElement('button');
      btn.className = 'qc-hit' + (hitKey(h) === focusKey ? ' active' : '');
      const ev = evalBudget(h.budget, h.cost, rules);
      const pct = ev.pct != null ? ev.pct : hitPct(h);
      const bal = ev.balance != null ? ev.balance : h.balance;
      const tag = ev.tag || h.rule_tag || '';
      const pt = String(h.ptype || '').trim();
      btn.textContent = (pt ? '【' + pt + '】' : '') +
        String(h.name || h.id || '未命名任务').slice(0, 30) +
        '　已用 ' + (pct != null ? Number(pct).toFixed(1) + '%' : '—') +
        '　余额 ' + (bal != null ? Number(bal).toFixed(2) : '—') +
        (tag ? '　' + tag : '');
      btn.onclick = () => {
        focusKey = hitKey(h);
        activeCmd = Object.assign({}, cmd, {
          id: h.id, name: h.name, budget: h.budget, cost: h.cost, balance: bal, pct: pct,
          rule_tag: tag, ptype: pt
        });
        mark(activeCmd);
      };
      line.appendChild(btn);
    }
    b.appendChild(line);
    const close = document.createElement('button');
    close.className = 'qc-close';
    close.textContent = '取消标记 ✕';
    close.onclick = () => {
      activeCmd = null;          // 用户手动取消：之后不再被同步/重试重新标出来
      focusKey = '';
      clearHighlight();
      try { chrome.runtime.sendMessage({ type: 'highlightAck' }); } catch (_) {}
    };
    b.appendChild(close);
    (document.body || document.documentElement).appendChild(b);
  }

  function mark(cmd) {
    ensureStyle();
    const res = readTable();
    const rows = res.rows;
    document.querySelectorAll('.qc-ring,.qc-ring-soft')
      .forEach(e => e.classList.remove('qc-ring', 'qc-ring-soft'));
    const list = (cmd.hits && cmd.hits.length) ? cmd.hits : [cmd];
    const pairs = [];
    for (const h of list) {
      let best = null, bs = 0;
      for (const r of rows) {
        const s = hitScore(r, h);
        if (s > bs) { bs = s; best = r; }
      }
      if (best) pairs.push({ row: best, hit: h });
    }
    const focusNeed = focusKey || hitKey(cmd);
    let focused = null;
    const any = pairs.length > 0;
    for (const p of pairs) {
      const isFocus = hitKey(p.hit) === focusNeed;
      for (const e of p.row.els) e.classList.add(isFocus ? 'qc-ring' : 'qc-ring-soft');
      if (isFocus) focused = p.row;
    }
    if (focused) {
      try { focused.els[0].scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (_) {}
    }
    showBanner(cmd, any);
    return { found: any, focused: !!focused };
  }

  /* 加预算后的即时检测：页面高亮期间每 2 秒读一次表格，一旦发现命中任务的预算/占比
     发生变化就立刻通知后台采集上报（不等 5 分钟定时）；若全部命中任务占比都已低于
     红色阈值，立即在页面上自动取消标记。 */
  function stopWatch() {
    clearTimeout(watchTimer);
    watchTimer = null;
  }

  function startWatch() {
    stopWatch();
    const tick = () => {
      watchTimer = null;
      if (!activeCmd) return;
      watchTimer = setTimeout(tick, 2000);
      if (watchBusy) return;
      watchBusy = true;
      try { checkPageBudget(); } catch (_) {}
      watchBusy = false;
    };
    watchTimer = setTimeout(tick, 2000);
  }

  function checkPageBudget() {
    const cmd = activeCmd;
    if (!cmd) return;
    let rows = [];
    try { rows = (readTable().rows) || []; } catch (_) { rows = []; }
    if (!rows.length) return;
    const list = (cmd.hits && cmd.hits.length) ? cmd.hits : [cmd];
    const rules = ruleCfg(cmd);
    let changed = false, matched = 0, allBelow = true;
    const sig = [];
    for (const h of list) {
      let best = null, bs = 0;
      for (const r of rows) {
        const sc = hitScore(r, h);
        if (sc > bs) { bs = sc; best = r; }
      }
      if (!best) { allBelow = false; sig.push(hitKey(h) + ':?'); continue; }
      matched++;
      const b = Number(best.budget), c = Number(best.cost);
      const ev = evalBudget(b, c, rules);
      if (ev.pct == null) { allBelow = false; sig.push(hitKey(h) + ':?'); continue; }
      const pct = Math.round(ev.pct * 100) / 100;
      const bal = Math.round(ev.balance * 100) / 100;
      const oldB = (h.budget == null || h.budget === '') ? NaN : Number(h.budget);
      const oldP = hitPct(h);
      if (!isFinite(oldB) || oldP == null || Math.abs(oldB - b) > 0.005 || Math.abs(oldP - pct) > 0.05) {
        h.budget = b; h.cost = c; h.pct = pct; h.balance = bal; h.rule_tag = ev.tag || '';
        changed = true;
      }
      if (ev.level === 'red') allBelow = false;   // 按预算档位规则仍达红线 → 保留标记
      // 调控支付ROI（独立规则，可多条）：任一规则仍达红色阈值 → 也算仍为红色，不自动取消页面标记
      let roiRed = false;
      const rv0 = (best.roi == null || best.roi === '') ? null : Number(best.roi);
      if (rv0 != null && isFinite(rv0)) {
        if (h.roi == null || Math.abs(Number(h.roi) - rv0) > 0.005) { h.roi = rv0; changed = true; }
        for (const rr of (rules.roi_rules || [])) {
          if (!rr || rr.enabled === false) continue;
          const mnc = Number(rr.min_cost) || 0;
          if (mnc > 0 && !(c > mnc)) continue;          // 消耗前提不满足：这条规则不判
          const rd = Number(rr.red) || 0;
          if (String(rr.kind || '') === 'drop') {
            const pv = (h.roi_prev == null || h.roi_prev === '') ? null : Number(h.roi_prev);
            if (pv == null || !(pv > 0)) continue;
            if ((pv - rv0) / pv * 100 >= rd) { roiRed = true; break; }
          } else if (rv0 <= rd) { roiRed = true; break; }
        }
      }
      if (roiRed) allBelow = false;
      sig.push(hitKey(h) + ':' + b + ':' + pct + ':' + (ev.level || '-') + (roiRed ? ':roi' : ''));
    }
    if (!changed) return;
    const s = sig.join(',');
    if (s === watchLastSig) return;
    watchLastSig = s;
    // 全部命中任务都已不再达到红色预警线（按预算档位 / 占比规则）→ 立即自动取消页面标记（软件端随后也会确认清除）
    if (matched === list.length && list.length > 0 && allBelow) {
      activeCmd = null;
      focusKey = '';
      clearHighlight();
    }
    // 通知后台立即采集并上报一次，让软件马上更新预警与提醒窗
    try { chrome.runtime.sendMessage({ type: 'budgetChanged', sig: s, url: location.href }); } catch (_) {}
  }

  async function highlight(cmd) {
    ensureStyle();
    clearHighlight();
    activeCmd = cmd;
    focusKey = hitKey(cmd);
    watchLastSig = '';
    // 这是「去改预算」触发的跳转：先把监控页日期切到今天、筛选切到调控中，数据刷新后再圈选
    if (detectTable()) {
      try {
        const preSig = tableSig();
        const a = await ensureTodayAndRefresh();
        if (a && (a.dateChanged || a.filterChanged)) await waitTableChanged(preSig, 2800);
        await sleep(450);
      } catch (_) {}
    }
    let tries = 0;
    let autoSwitchLeft = 1;   // 只有收到「去改预算」指令时才自动切一次「调控」标签
    scrollDir = 1;
    const attempt = async () => {
      if (!activeCmd) return;    // 用户已点「取消标记 ✕」，停止重试
      if (!detectTable() && autoSwitchLeft > 0) {
        autoSwitchLeft--;
        try { await ensureTiaokongTab(); } catch (_) {}
      }
      const res = mark(activeCmd);
      if (res.focused) {
        startWatch();
        try {
          chrome.runtime.sendMessage({
            type: 'highlightAck', seq: cmd.seq, focused: true, title: document.title
          });
        } catch (_) {}
        return;
      }
      // 未命中：隔次向下滚动列表（虚拟滚动 / 目标在下方时），最多 15 次
      if (++tries < 15) {
        if (tries % 2 === 1) { try { scrollListOnce(); } catch (_) {} }
        retryTimer = setTimeout(attempt, 1000);
        return;
      }
      try {
        chrome.runtime.sendMessage({
          type: 'highlightAck', seq: cmd.seq, focused: false, reason: 'not-found', title: document.title
        });
      } catch (_) {}
    };
    await attempt();
    hlTimer = setTimeout(clearHighlight, 300000);  // 5 分钟后自动收起
  }

  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (ME.stopped) return;
    if (msg && msg.type === 'ping') {
      sendResponse({ ok: true });
      return;
    }
    if (msg && msg.type === 'probe') {
      // 只探测、不改动页面：告诉后台这个标签是不是「调控列表页」、是不是计划详情页
      let hasTable = false, hasName = false, detail = false, tkActive = false;
      try { const tb = detectTable(); hasTable = !!tb; hasName = !!(tb && tb.nameCol); } catch (_) {}
      try { detail = isDetailPage(); } catch (_) {}
      try { tkActive = (activeInnerTab() === '调控'); } catch (_) {}
      let dateEnd = '', statusFilter = '', hasStatus = false;
      try { const d = findDateRange(); dateEnd = d ? d.end : ''; } catch (_) {}
      try { statusFilter = statusFilterValue(); } catch (_) {}
      try { const tb = detectTable(); hasStatus = !!(tb && tb.statusCol); } catch (_) {}
      // 只读顶部户信息 / 直播间（不点击、不修改页面），供主面板一打开即可展示
      let account = null, lives = [];
      try { account = extractAccount(); } catch (_) {}
      try { lives = extractLives(); } catch (_) {}
      let planInf = { planId: '', mode: '' }, planTypes = null;
      try { planInf = planInfo(); } catch (_) {}
      try { planTypes = planTypeCounts(); } catch (_) {}
      sendResponse({ ok: true, hasTable, hasName, detail, tkActive, hasStatus, dateEnd, statusFilter,
        planInfo: planInf, planTypes: planTypes, touFilter: touFilterValue(),
        account, lives, url: location.href, title: document.title });
      return;
    }
    if (msg && msg.type === 'extract') {
      // 只读取当前页面，绝不点「调控」或切换标签；auto=true（仅专门调控列表页）时先把日期切今天、投放状态切调控中
      (async () => {
        try {
          let auto = null;
          if (msg.auto) {
            let tb0 = null;
            try { tb0 = detectTable(); } catch (_) {}
            // 调控列表页认定：有调控预算/消耗表；详情页要求「调控」子标签激活，或表头带「调控状态」列（该列只有调控表有）
            const canAuto = !!tb0 && (!isDetailPage() || activeInnerTab() === '调控' || !!tb0.statusCol);
            if (canAuto) {
              const preSig = tableSig();
              try { auto = await ensureTodayAndRefresh(); } catch (_) {}
              if (auto && auto.changed) await waitTableChanged(preSig, 2800);
              await sleep(250);
            }
          }
          const data = collect();
          if (auto) data.auto = auto;
          sendResponse({ ok: true, data });
        } catch (err) {
          sendResponse({ ok: false, error: String(err) });
        }
      })();
      return true;
    }
    if (msg && msg.type === 'highlight') {
      try { highlight(msg.cmd || {}); sendResponse({ ok: true }); }
      catch (e) { sendResponse({ ok: false, error: String(e) }); }
      return;
    }
    if (msg && msg.type === 'clearHighlight') {
      // 红色预警已解除（预算加上去了 / 阈值调高）：立刻清掉圈选和顶部横幅，之后不再恢复
      activeCmd = null;
      focusKey = '';
      clearHighlight();
      sendResponse({ ok: true });
      return;
    }
    if (msg && msg.type === 'syncHits') {
      // 红色名单减少（部分任务加了预算）：原地更新横幅与圈选，不刷新页面、不切标签
      const list = (msg.cmd && msg.cmd.hits) || [];
      if (!activeCmd) { sendResponse({ ok: true, skipped: true }); return; }
      if (!list.length) {
        activeCmd = null;
        focusKey = '';
        clearHighlight();
        sendResponse({ ok: true });
        return;
      }
      const cur = list.find(h => hitKey(h) === focusKey) || list[0];
      focusKey = hitKey(cur);
      activeCmd = Object.assign({}, activeCmd, cur, {
        hits: list,
        rules: (msg.cmd && msg.cmd.rules) || activeCmd.rules,
        red_pct: (msg.cmd && msg.cmd.red_pct != null) ? msg.cmd.red_pct : activeCmd.red_pct,
        threshold: (msg.cmd && msg.cmd.red_pct != null) ? msg.cmd.red_pct : activeCmd.threshold
      });
      try { mark(activeCmd); } catch (_) {}
      startWatch();
      sendResponse({ ok: true });
      return;
    }
  });

  // 1 秒心跳：唤醒后台 service worker 并立刻取「加预算」指令
  // service worker 被 Chrome 回收时 port 会断开，这里自动重连
  function connectPort() {
    if (ME.stopped) return;
    try {
      livePort = chrome.runtime.connect({ name: 'qc-live' });
      livePort.onDisconnect.addListener(() => {
        livePort = null;
        if (!ME.stopped) setTimeout(connectPort, 1000);
      });
      try { livePort.postMessage({ type: 'poll' }); } catch (_) {}
    } catch (_) {
      livePort = null;
      if (!ME.stopped) setTimeout(connectPort, 1000);
    }
  }
  connectPort();
  setInterval(() => {
    if (ME.stopped) return;
    if (!livePort) { connectPort(); return; }
    try { livePort.postMessage({ type: 'poll' }); } catch (_) { livePort = null; }
  }, 1000);
  // 页面（重新）加载后，主动请求补发尚未完成的高亮
  setTimeout(() => {
    if (ME.stopped) return;
    try { chrome.runtime.sendMessage({ type: 'needHighlight' }); } catch (_) {}
  }, 1500);
})();
