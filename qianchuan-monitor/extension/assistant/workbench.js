/*
 * 千川追投批量助手 - 完整工作台（扩展内页面）
 *
 * 这里只干一件事：把小面板存在 chrome.storage.local 里的东西摊开给人看、整理、备份。
 * 不碰千川页面，不点任何"提交 / 下一步 / 发布"，也不发起任何网络请求。
 * 所有改动都会把 rev 加 1，小面板通过 chrome.storage.onChanged 立刻同步。
 */
(function () {
  'use strict';

  var STORE_KEY = 'qf_state_v1';
  var Core = globalThis.QFCore;
  var SS = globalThis.QFSearchSelect || null;   // 可搜索下拉（content/search-select.js）
  if (SS) {
    try {
      var qfxStyle = document.createElement('style');
      qfxStyle.id = 'qfx-css'; qfxStyle.textContent = SS.CSS;
      document.head.appendChild(qfxStyle);
    } catch (eQfx) {}
  }
  var ACC_COLORS = ['#2563eb', '#0d9488', '#7c3aed', '#db2777', '#d97706', '#059669', '#475569', '#dc2626'];
  var TAB_DEFS = [
    ['dashboard', '总览 / 账户看板'], ['records', '任务记录'], ['search', '素材搜索'],
    ['queue', '追投队列'], ['monitor', '流速监控'], ['logs', '日志'], ['settings', '设置'], ['backup', '数据备份']
  ];
  var DEFAULT_SETTINGS = {
    groupMode: 'auto', autoReadMaterials: true, autoUncheckExtras: true,
    headerOverrides: {}, taskNameTemplate: '{plan}', taskNameOverrides: {}, fieldCalib: {}, accountProfiles: {},
    queueAutoNext: false,
    autoQueueOnSelect: true, // v1.14.0：追投任务列表页勾选任务时自动加入控成本队列（待创建，只入队不开始）
    tabOrder: ['capture', 'material', 'search', 'records', 'monitor', 'dashboard', 'logs', 'settings'],
    tabHidden: { dashboard: true, logs: true, settings: true }, maxLogs: 500,
    uiMode: 'expert',
    theme: { accent: '#2563eb', mode: 'light' },
    monitor: { enabled: true, intervalSec: 300, windowMin: 5, slowRatio: 0.3, deadMin: 10, graceMin: 20, keepMin: 180, cooldownMin: 30, recoverRatio: 0.45, minPeak: 20 }
  };
  var PANEL_TABS = [['capture', '采集'], ['material', '追投'], ['search', '素材搜索'], ['records', '任务记录'], ['monitor', '监控'], ['dashboard', '账户看板'], ['logs', '日志'], ['settings', '设置']];

  var S = null, localRev = -1, toastTimer = null, kwTimer = null, logKwTimer = null, deferTimer = null;
  var ui = {
    tab: 'dashboard', dashExpand: '', recAccount: 'all', recGroup: 'all', recKw: '',
    expandRec: '', recEdit: '', searchQuery: '', searchMode: 'any', searchAccount: 'all',
    searchGroup: 'all', searchResult: null, logLevel: 'all', logKw: '',
    queueAccount: null, recShowAll: false,
    monFilter: 'all', monAccount: 'all', monCfgOpen: false,
    backupText: '', importPreview: null, lastSync: ''
  };

  /* ------------------------------ 小工具 ------------------------------ */
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function pad(n) { return n < 10 ? '0' + n : '' + n; }
  function stamp() {
    var d = new Date();
    return d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate()) + '_' + pad(d.getHours()) + pad(d.getMinutes()) + pad(d.getSeconds());
  }
  function nowLabel() { var d = new Date(); return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()); }
  function toast(msg, ms) {
    var el = document.getElementById('toast');
    if (!el) return;
    el.textContent = msg; el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.remove('show'); }, ms || 2600);
  }
  function download(filename, text, mime) {
    try {
      var blob = new Blob([text], { type: mime || 'text/plain;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url; a.download = filename; a.style.display = 'none';
      document.body.appendChild(a); a.click();
      setTimeout(function () { document.body.removeChild(a); URL.revokeObjectURL(url); }, 1500);
      return true;
    } catch (e) { return false; }
  }
  function copyText(text) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text; ta.setAttribute('readonly', '');
      ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
      document.body.appendChild(ta); ta.select();
      document.execCommand('copy'); document.body.removeChild(ta);
    } catch (e) {}
    if (navigator.clipboard && navigator.clipboard.writeText) {
      try { var p = navigator.clipboard.writeText(text); if (p && p.then) p.then(null, function () {}); } catch (e2) {}
    }
  }
  function num(v) { return Core ? Core.cleanNumber(v) : String(v == null ? '' : v).trim(); }

  /* ------------------------------ 主题（与小面板共用 settings.theme） ------------------------------ */
  var mqDark = null;
  function currentTheme() {
    var th = (S && S.settings && S.settings.theme) || {};
    return {
      accent: (Core && Core.normHex && Core.normHex(th.accent)) || ((Core && Core.THEME_DEFAULT) || '#2563eb'),
      mode: (th.mode === 'dark' || th.mode === 'auto') ? th.mode : 'light'
    };
  }
  function prefersDark() {
    try {
      if (!mqDark && window.matchMedia) mqDark = window.matchMedia('(prefers-color-scheme: dark)');
      return !!(mqDark && mqDark.matches);
    } catch (e) { return false; }
  }
  function applyTheme() {
    if (!S) return;
    var th = currentTheme();
    var dark = (Core && Core.resolveThemeMode) ? (Core.resolveThemeMode(th.mode, prefersDark()) === 'dark') : (th.mode === 'dark');
    var vars = (Core && Core.themeVars) ? Core.themeVars(th.accent, dark) : {};
    var rootEl = document.documentElement;
    Object.keys(vars).forEach(function (k) { rootEl.style.setProperty(k, vars[k]); });
    rootEl.setAttribute('data-theme', dark ? 'dark' : 'light');
  }

  /* ------------------------------ 流速监控（v1.10.0） ------------------------------ */
  function wbNormMarks(raw) {
    var seen = {}, out = [];
    (Array.isArray(raw) ? raw : []).forEach(function (m, i) {
      if (!m || typeof m !== 'object') return;
      var t = +m.t; if (!isFinite(t) || t <= 0) return;
      var label = String(m.label || '动作').slice(0, 16);
      var id = String(m.id || ('m' + t.toString(36) + '_' + i));
      if (seen[id]) return; seen[id] = 1;
      out.push({
        id: id, t: t, auto: !!m.auto, field: String(m.field || ''), type: String(m.type || 'other'),
        label: label, text: String(m.text || label).slice(0, 160), note: String(m.note || '').slice(0, 120),
        from: (m.from != null && isFinite(m.from)) ? +m.from : null,
        to: (m.to != null && isFinite(m.to)) ? +m.to : null
      });
    });
    out.sort(function (a, b) { return a.t - b.t; });
    if (out.length > 40) out = out.slice(out.length - 40);
    return out;
  }
  function normalizeMonitor(raw) {
    raw = raw || {};
    var out = { plans: {}, byAcc: {} };
    var plans = (raw.plans && typeof raw.plans === 'object') ? raw.plans : {};
    Object.keys(plans).forEach(function (k) {
      var p = plans[k];
      if (!p || typeof p !== 'object') return;
      var pts = [];
      (Array.isArray(p.pts) ? p.pts : []).forEach(function (pt) {
        if (Array.isArray(pt) && isFinite(pt[0]) && isFinite(pt[1])) pts.push([+pt[0], +pt[1], isFinite(pt[2]) ? +pt[2] : -1, isFinite(pt[3]) ? +pt[3] : -1]);
      });
      pts.sort(function (a, b) { return a[0] - b[0]; });
      if (pts.length > 240) pts = pts.slice(pts.length - 240);
      var numOr = function (v, d) { return isFinite(v) ? +v : d; };
      var nullOrNum = function (v) { return (v == null || !isFinite(v)) ? null : +v; };
      var delSeen = {}, delMats = [];
      (Array.isArray(p.delMats) ? p.delMats : []).forEach(function (x) { x = String(x || ''); if (x && !delSeen[x]) { delSeen[x] = 1; delMats.push(x); } });
      var q = {
        k: k, id: String(p.id || ''), name: String(p.name || ''),
        accountKey: p.accountKey || 'unknown', accountName: p.accountName || '未识别账户',
        recId: String(p.recId || ''), budget: numOr(p.budget, 0), statusText: String(p.statusText || ''),
        firstAt: +p.firstAt || (pts.length ? pts[0][0] : 0), lastAt: +p.lastAt || (pts.length ? pts[pts.length - 1][0] : 0),
        bornAt: +p.bornAt || 0, pts: pts, st: p.st || 'pending', stAt: +p.stAt || 0, note: String(p.note || ''),
        speed: numOr(p.speed, 0), peak: numOr(p.peak, 0), lastDelta: numOr(p.lastDelta, 0),
        showSpeed: (p.showSpeed == null || !isFinite(p.showSpeed)) ? null : +p.showSpeed,
        muted: !!p.muted, alertAt: +p.alertAt || 0, rebuiltAt: +p.rebuiltAt || 0, replacedBy: String(p.replacedBy || ''),
        lastCost: numOr(p.lastCost, pts.length ? pts[pts.length - 1][1] : 0),
        lastBid: nullOrNum(p.lastBid), lastRoi: nullOrNum(p.lastRoi), lastRoi1h: nullOrNum(p.lastRoi1h),
        actRoi: nullOrNum(p.actRoi), actRoi1h: nullOrNum(p.actRoi1h),
        delMats: delMats, delPlan: !!p.delPlan, marks: wbNormMarks(p.marks)
      };
      out.plans[k] = q;
    });
    var byAcc = (raw.byAcc && typeof raw.byAcc === 'object') ? raw.byAcc : {};
    Object.keys(byAcc).forEach(function (k) {
      var a = byAcc[k]; if (!a || typeof a !== 'object') return;
      var ac = (a.cols && typeof a.cols === 'object') ? a.cols : {};
      out.byAcc[k] = { at: +a.at || 0, name: String(a.name || ''), count: +a.count || 0, err: String(a.err || ''),
        cols: { cost: String(ac.cost || ''), actRoi: String(ac.actRoi || ''), actRoi1h: String(ac.actRoi1h || '') } };
    });
    return out;
  }
  // 工作台监控页状态筛选（与小面板一致）
  function wbMonFilterPlans(list, f) {
    f = f || 'all';
    return (list || []).filter(function (p) {
      if (p.replacedBy || p.muted) return f === 'all';
      if (f === 'all') return true;
      if (f === 'bad') return Core.monitorIsBad(p.st);
      if (f === 'other') return !(p.st === 'dead' || p.st === 'slow' || p.st === 'pending' || p.st === 'normal');
      return p.st === f;
    });
  }
  function wbMonRoiHtml(p) {
    var a = p.actRoi, a1 = p.actRoi1h;
    if (a == null && a1 == null) return '<div class="small">实际ROI：本页没读到</div>';
    var out = '';
    if (a != null) out += '<div class="small">实际支付ROI <b>' + esc(Core.monitorRoiText(a)) + '</b>' + (p.lastRoi != null ? ' / 目标 ' + esc(Core.monitorRoiText(p.lastRoi)) : '') + '</div>';
    if (a1 != null) out += '<div class="small">实际1小时ROI <b>' + esc(Core.monitorRoiText(a1)) + '</b>' + (p.lastRoi1h != null ? ' / 目标 ' + esc(Core.monitorRoiText(p.lastRoi1h)) : '') + '</div>';
    return out;
  }
  function wbMonCfg() {
    return (Core && Core.monitorConfig) ? Core.monitorConfig(S && S.settings && S.settings.monitor) : Object.assign({}, DEFAULT_SETTINGS.monitor);
  }
  function wbMonTime(ts, withDate) {
    if (!ts) return '-';
    var d = new Date(ts);
    if (withDate) return (d.getMonth() + 1) + '-' + d.getDate() + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
  }
  function wbMonMoney(n) {
    n = Number(n) || 0;
    var s = (Math.round(n * 100) / 100).toFixed(2), parts = s.split('.');
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    return parts.join('.');
  }
  function wbMonAll() {
    var arr = Object.keys(S.monitor.plans).map(function (k) { return S.monitor.plans[k]; });
    arr.sort(function (a, b) {
      var ra = (a.replacedBy || a.muted) ? 9 : Core.monitorRank(a.st), rb = (b.replacedBy || b.muted) ? 9 : Core.monitorRank(b.st);
      if (ra !== rb) return ra - rb;
      return (b.lastAt || 0) - (a.lastAt || 0);
    });
    return arr;
  }
  function wbMonBadCount() {
    return wbMonAll().filter(function (p) { return !p.replacedBy && !p.muted && Core.monitorIsBad(p.st); }).length;
  }
  function wbMonSpark(p, now, minutes, w, h) {
    var from = now - minutes * 60000;
    var pts = (p.pts || []).filter(function (x) { return x[0] >= from - 60000; });
    if (pts.length < 2) return '<span class="small">数据还少</span>';
    var t0 = Math.max(from, pts[0][0]), t1 = Math.max(now, pts[pts.length - 1][0]);
    var c0 = pts[0][1], c1 = pts[pts.length - 1][1];
    var flat = (c1 - c0) < 0.005;
    var spanC = Math.max(0.01, c1 - c0), spanT = Math.max(60000, t1 - t0), padY = 5;
    var d = pts.map(function (x, i) {
      var px = 2 + (x[0] - t0) / spanT * (w - 4);
      var py = flat ? h / 2 : (h - padY - (x[1] - c0) / spanC * (h - padY * 2));
      return (i ? 'L' : 'M') + (Math.round(px * 10) / 10) + ' ' + (Math.round(py * 10) / 10);
    }).join(' ');
    var marksSvg = '';
    (p.marks || []).forEach(function (mk) {
      if (mk.t < t0 || mk.t > t1) return;
      var mx = 2 + (mk.t - t0) / spanT * (w - 4);
      mx = Math.max(2, Math.min(w - 2, Math.round(mx * 10) / 10));
      marksSvg += '<line class="mark" x1="' + mx + '" y1="2" x2="' + mx + '" y2="' + (h - padY) + '"/>';
    });
    return '<svg class="spark" width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + ' ' + h + '" aria-hidden="true">' +
      '<line class="base" x1="2" y1="' + (h - padY) + '" x2="' + (w - 2) + '" y2="' + (h - padY) + '"/>' +
      marksSvg +
      '<path class="curve" d="' + d + '"/></svg>';
  }

  /* ------------------------------ 状态读写 ------------------------------ */
  function normalize(st) {
    st = st || {};
    var s = {
      rev: st.rev || 0,
      records: (st.records && typeof st.records === 'object') ? st.records : {},
      order: Array.isArray(st.order) ? st.order : [],
      currentGroupKey: st.currentGroupKey || null,
      selectedPlanIds: Array.isArray(st.selectedPlanIds) ? st.selectedPlanIds : [],
      lastScan: st.lastScan || null, materialAudit: st.materialAudit || null,
      logs: Array.isArray(st.logs) ? st.logs : [],
      settings: Object.assign({}, DEFAULT_SETTINGS, st.settings || {}),
      manualGroups: Array.isArray(st.manualGroups) ? st.manualGroups : [],
      groups: Array.isArray(st.groups) ? st.groups : [],
      lastInvestPlanId: st.lastInvestPlanId || '',
      activeAccountKey: st.activeAccountKey || '',
      accountState: (st.accountState && typeof st.accountState === 'object') ? st.accountState : {},
      queue: Array.isArray(st.queue) ? st.queue : [],
      monitor: normalizeMonitor(st.monitor)
    };
    s.settings.monitor = (Core && Core.monitorConfig) ? Core.monitorConfig(s.settings.monitor) : Object.assign({}, DEFAULT_SETTINGS.monitor);
    if (!s.settings.fieldCalib || typeof s.settings.fieldCalib !== 'object') s.settings.fieldCalib = {};
    if (!s.settings.taskNameOverrides || typeof s.settings.taskNameOverrides !== 'object') s.settings.taskNameOverrides = {};
    s.settings.autoQueueOnSelect = s.settings.autoQueueOnSelect !== false;
    if (!s.settings.accountProfiles || typeof s.settings.accountProfiles !== 'object') s.settings.accountProfiles = {};
    if (!s.settings.tabHidden || typeof s.settings.tabHidden !== 'object') s.settings.tabHidden = Object.assign({}, DEFAULT_SETTINGS.tabHidden);
    if (!Array.isArray(s.settings.tabOrder) || !s.settings.tabOrder.length) s.settings.tabOrder = DEFAULT_SETTINGS.tabOrder.slice();
    // v1.10.0：旧数据的页签顺序里没有「监控」，插到「任务记录」后面（和小面板一致）
    if (s.settings.tabOrder.indexOf('monitor') === -1) {
      var wo = s.settings.tabOrder.filter(function (id) { return id !== 'monitor'; });
      var wat = wo.indexOf('records'); if (wat === -1) wat = wo.indexOf('material');
      if (wat === -1) wat = wo.length - 1;
      wo.splice(wat + 1, 0, 'monitor');
      s.settings.tabOrder = wo;
    }
    var thRaw = (s.settings.theme && typeof s.settings.theme === 'object') ? s.settings.theme : {};
    s.settings.theme = {
      accent: (Core && Core.normHex && Core.normHex(thRaw.accent)) || ((Core && Core.THEME_DEFAULT) || '#2563eb'),
      mode: (thRaw.mode === 'dark' || thRaw.mode === 'auto') ? thRaw.mode : 'light'
    };
    // 记录保护：开启后清空账户不会删掉它；手动分组里的记录默认开启保护（旧数据自动补上）
    Object.keys(s.records).forEach(function (id) {
      var rec = s.records[id];
      if (!rec || typeof rec !== 'object') return;
      if (typeof rec.protected !== 'boolean') rec.protected = !!rec.manualGroup;
    });
    return s;
  }
  function load() {
    return new Promise(function (resolve) {
      chrome.storage.local.get(STORE_KEY, function (res) {
        S = normalize(res && res[STORE_KEY]);
        localRev = S.rev || 0;
        ui.lastSync = nowLabel();
        render(); resolve(S);
      });
    });
  }
  // 每次写入都先取最新一份，避免工作台与小面板互相覆盖；rev + 1 让小面板立刻同步
  function commit(mutator, msg) {
    chrome.storage.local.get(STORE_KEY, function (res) {
      var st = normalize(res && res[STORE_KEY]);
      try {
        mutator(st);
        st.rev = (st.rev || 0) + 1;
        localRev = st.rev;
        S = st;
        var p = {}; p[STORE_KEY] = st;
        chrome.storage.local.set(p, function () {
          ui.lastSync = nowLabel();
          render();
          if (msg) toast(msg);
        });
      } catch (e) {
        toast('操作失败：' + (e && e.message ? e.message : e), 4200);
      }
    });
  }
  function addLog(st, level, action, target, result, detail) {
    st.logs.unshift({ ts: nowLabel(), level: level, action: action, target: target || '', result: result || '', detail: detail || '' });
    var max = st.settings.maxLogs || 500;
    if (st.logs.length > max) st.logs.length = max;
  }

  /* ------------------------------ 账户 ------------------------------ */
  function allRecords() { return S.order.map(function (id) { return S.records[id]; }).filter(Boolean); }
  function accProfile(key) {
    var p = (S.settings.accountProfiles || {})[key] || {};
    return { alias: String(p.alias || '').trim(), color: String(p.color || '').trim() };
  }
  function displayName(key, fallback) {
    var p = accProfile(key);
    return p.alias || fallback || '未识别账户';
  }
  function accColor(key) {
    var p = accProfile(key);
    if (p.color) return p.color;
    var s = String(key || ''), h = 0;
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return ACC_COLORS[h % ACC_COLORS.length];
  }
  function accountOptions() {
    var map = {}, out = [];
    allRecords().forEach(function (r) {
      var k = r.accountKey || 'unknown';
      if (!map[k]) { map[k] = { key: k, name: r.accountName || '未识别账户', id: r.accountId || '', count: 0, prot: 0, mats: {}, groups: {} }; out.push(map[k]); }
      map[k].count++;
      if (r.protected) map[k].prot++;
      (r.materialIds || []).forEach(function (m) { map[k].mats[m] = 1; });
      if (r.manualGroup) map[k].groups[r.manualGroup] = 1;
    });
    return out;
  }
  function accLabel(key) {
    var a = accountOptions().filter(function (x) { return x.key === key; })[0];
    return displayName(key, a ? a.name : '未识别账户');
  }
  /* 追投队列按账号分类：默认定位到当前页面账号（小面板写进 storage 的 activeAccountKey），
     一次只处理一个账号；用户可在下拉里随时切，选择记在 ui 层、不落盘。 */
  function queueAccountKey() {
    var accs = accountOptions();
    if (ui.queueAccount && (ui.queueAccount === 'all' || accs.some(function (a) { return a.key === ui.queueAccount; }))) return ui.queueAccount;
    var cur = S.activeAccountKey || '';
    var pick = cur && accs.some(function (a) { return a.key === cur; }) ? cur : (accs.length ? accs[0].key : 'all');
    ui.queueAccount = pick;
    return pick;
  }
  function queueRecords() {
    var k = queueAccountKey();
    return allRecords().filter(function (r) { return k === 'all' || (r.accountKey || 'unknown') === k; });
  }
  function queueList() {
    var k = queueAccountKey();
    return (S.queue || []).filter(function (q) { return k === 'all' || (q.accountKey || 'unknown') === k; });
  }

  /* ------------------------------ 渲染框架 ------------------------------ */
  function render() {
    if (!S) return;
    if (SS) SS.close(); // 重绘会换掉下拉，先把打开的可搜索下拉收起
    applyTheme();
    var sync = document.getElementById('sync');
    if (sync) sync.innerHTML = '本机数据 · 已同步 ' + esc(ui.lastSync) + '<br><b>' + accountOptions().length + '</b> 个账户 · <b>' + S.order.length + '</b> 条任务 · <b>' + S.logs.length + '</b> 条日志';
    renderNav();
    var main = document.getElementById('main');
    var html = '';
    try {
      if (ui.tab === 'dashboard') html = renderDashboard();
      else if (ui.tab === 'records') html = renderRecords();
      else if (ui.tab === 'search') html = renderSearch();
      else if (ui.tab === 'queue') html = renderQueue();
      else if (ui.tab === 'monitor') html = renderMonitor();
      else if (ui.tab === 'logs') html = renderLogs();
      else if (ui.tab === 'settings') html = renderSettings();
      else html = renderBackup();
    } catch (e) {
      html = '<div class="note warn"><b>这个页面渲染出错了：</b>' + esc(String(e && e.message || e)) + '</div>';
    }
    main.innerHTML = html;
    if (SS) SS.enhance(main, { popHost: document.body }); // 所有下拉 → 可搜索下拉
  }
  function renderNav() {
    var counts = {
      dashboard: accountOptions().length, records: S.order.length, search: '',
      queue: (S.queue || []).filter(function (q) { return q.status === 'pending' || q.status === 'failed' || q.status === 'filled'; }).length,
      monitor: wbMonBadCount() || '',
      logs: S.logs.length, settings: '', backup: ''
    };
    document.getElementById('nav').innerHTML =
      '<div class="nav-tip">数据全部存在你自己的浏览器里，<br>不会上传，也不碰千川的提交按钮。</div>' +
      TAB_DEFS.map(function (t) {
        return '<button data-act="tab" data-tab="' + t[0] + '"' + (ui.tab === t[0] ? ' class="active"' : '') + '>' + t[1] + (counts[t[0]] !== '' ? '<span class="n">' + counts[t[0]] + '</span>' : '') + '</button>';
      }).join('') +
      '<div class="sep"></div><div class="nav-tip">小面板只留了 采集 / 追投 /<br>素材搜索 / 任务记录 / 监控五页，<br>其余都搬到这里了。</div>';
  }
  function head(title, desc, ops) {
    return '<div class="page-head"><div><h1>' + esc(title) + '</h1><p>' + desc + '</p></div>' + (ops ? '<div class="ops">' + ops + '</div>' : '') + '</div>';
  }
  function stats(items) {
    return '<div class="stats">' + items.map(function (x) {
      return '<div class="stat"><b>' + esc(x[0]) + '</b><span>' + esc(x[1]) + '</span></div>';
    }).join('') + '</div>';
  }
  function empty(title, desc, ops) {
    return '<div class="card"><div class="empty"><b>' + esc(title) + '</b>' + desc + (ops ? '<div class="row mt10" style="justify-content:center">' + ops + '</div>' : '') + '</div></div>';
  }
  function accountSelect(id, value, withAll) {
    var opts = accountOptions();
    return '<select class="sel" id="' + id + '" data-act="filter">' + (withAll ? '<option value="all">全部账户</option>' : '') +
      opts.map(function (a) { return '<option value="' + esc(a.key) + '"' + (value === a.key ? ' selected' : '') + ' data-kw="' + esc([a.name, a.id].filter(Boolean).join(' ')) + '">' + esc(displayName(a.key, a.name)) + '（' + a.count + '）</option>'; }).join('') + '</select>';
  }
  function groupSelect(id, value, withAll) {
    return '<select class="sel" id="' + id + '" data-act="filter"><option value="all">全部分组</option>' +
      (withAll ? '<option value="none"' + (value === 'none' ? ' selected' : '') + '>未分组</option>' : '') +
      (S.manualGroups || []).map(function (g) { return '<option value="' + esc(g) + '"' + (value === g ? ' selected' : '') + '>' + esc(g) + '</option>'; }).join('') + '</select>';
  }

  /* ------------------------------ 总览 / 账户看板 ------------------------------ */
  function renderDashboard() {
    var accs = accountOptions(), recs = allRecords(), mats = {};
    recs.forEach(function (r) { (r.materialIds || []).forEach(function (m) { mats[m] = 1; }); });
    var pend = (S.queue || []).filter(function (q) { return q.status === 'pending' || q.status === 'failed'; }).length;
    var h = [];
    h.push(head('总览 / 账户看板', '按页面右上角账户分开记账：别的账户的数据在这里也能看清、也能清掉，不用切回那个账户的千川页面。',
      '<button class="btn" data-act="export-all">导出全部数据</button><button class="btn primary" data-act="tab" data-tab="backup">去数据备份</button>'));
    h.push(stats([[accs.length, '账户'], [recs.length, '任务记录'], [Object.keys(mats).length, '去重素材ID'], [pend, '队列待办'], [S.logs.length, '日志']]));
    h.push('<div class="note info"><b>为什么小面板里看不到别的账户？</b>采集页和追投页只显示当前页面右上角账户的数据，免得把别的账户素材勾进本账户。' +
      '但长期记录、素材搜索、账户看板一直是<b>全部账户</b>的——这里就是那个"摊开看"的地方。改简称、换颜色、清空某个账户，都会立刻同步回小面板。</div>');
    if (!accs.length) {
      h.push(empty('还没有采集到任何任务', '回到千川追投任务列表页，点小面板「采集列表」开始攒数据。', '<button class="btn primary" data-act="tab" data-tab="backup">看看数据备份</button>'));
      return h.join('');
    }
    h.push('<div class="sec-title">各账户明细<span class="hint">共 ' + accs.length + ' 个账户 · 点"展开记录"看该账户下的任务</span></div>');
    accs.forEach(function (a) {
      var p = accProfile(a.key), color = accColor(a.key);
      var list = recs.filter(function (r) { return (r.accountKey || 'unknown') === a.key; });
      var open = ui.dashExpand === a.key;
      h.push('<div class="card"><div class="split"><div class="name"><span class="dot" style="background:' + color + '"></span>' + esc(displayName(a.key, a.name)) +
        (p.alias ? ' <span class="small">（原名 ' + esc(a.name) + '）</span>' : '') + '</div>' +
        '<div class="row"><span class="badge blue">' + a.count + ' 条任务</span>' +
        (a.prot ? '<span class="badge green" title="已开启保护的记录，清空此账户时会保留">已保护 ' + a.prot + '</span>' : '') +
        '<span class="badge gray">素材ID ' + Object.keys(a.mats).length + ' 个</span>' +
        (a.id ? '<span class="badge gray">ID ' + esc(a.id) + '</span>' : '') + '</div></div>');
      h.push('<div class="row mt10"><span class="lbl">简称</span><input class="inp w160" data-act="acc-alias" data-key="' + esc(a.key) + '" value="' + esc(p.alias) + '" placeholder="' + esc(a.name) + '">' +
        '<span class="lbl">颜色</span><input type="color" data-act="acc-color" data-key="' + esc(a.key) + '" value="' + color + '" style="width:38px;height:32px;padding:2px;border:1px solid #d5dbe6;border-radius:7px;background:#fff;cursor:pointer">' +
        '<button class="btn sm" data-act="acc-color-clear" data-key="' + esc(a.key) + '">恢复默认色</button>' +
        '<button class="btn soft sm" data-act="dash-to-records" data-key="' + esc(a.key) + '">看任务记录</button>' +
        '<button class="btn sm" data-act="dash-toggle" data-key="' + esc(a.key) + '">' + (open ? '收起记录' : '展开记录') + '</button>' +
        '<button class="btn danger sm" data-act="dash-clear" data-key="' + esc(a.key) + '"' + (a.prot ? ' title="已开启保护的 ' + a.prot + ' 条会保留，只清空未保护的记录"' : '') + '>' + (a.prot ? '清空此账户（保留已保护 ' + a.prot + ' 条）' : '清空此账户') + '</button></div>');
      if (open) {
        h.push('<div class="mt10">' + (list.length ? list.map(function (r) {
          return '<div class="list-item split"><span>' + esc(r.name || r.id) + '</span><span class="row">' +
            (r.protected ? '<span class="badge green" title="已开启保护：清空此账户时会保留">已保护</span>' : '') +
            '<span class="badge ' + (r.manualGroup ? 'blue' : 'gray') + '">' + esc(r.manualGroup || '未分组') + '</span>' +
            '<span class="badge gray">素材 ' + (r.materialIds || []).length + '</span></span></div>';
        }).join('') : '<div class="small">这个账户还没有任务记录。</div>') + '</div>');
      }
      h.push('</div>');
    });
    return h.join('');
  }

  /* ------------------------------ 任务记录 ------------------------------ */
  function filteredRecords() {
    var kw = String(ui.recKw || '').trim().toLowerCase();
    return allRecords().filter(function (r) {
      if (ui.recAccount !== 'all' && (r.accountKey || 'unknown') !== ui.recAccount) return false;
      var mg = r.manualGroup || '';
      if (ui.recGroup === 'none') { if (mg) return false; }
      else if (ui.recGroup !== 'all' && mg !== ui.recGroup) return false;
      if (kw) {
        var hay = [r.name, r.planId, r.id, (r.materialIds || []).join(' '), r.accountName].join(' ').toLowerCase();
        if (hay.indexOf(kw) === -1) return false;
      }
      return true;
    });
  }
  function fieldBadges(r) {
    var f = r.fields || {}, out = [];
    function b(v, label, cls) { if (num(v)) out.push('<span class="badge ' + cls + '">' + esc(label) + ' ' + esc(num(v)) + '</span>'); }
    var rp = Core.pickRoi(f);
    b(f.budget, '预算', 'blue');
    if (rp.value) out.push('<span class="badge amber" title="有效 ROI：ROI目标 / 1小时ROI 里取有值的那个">ROI ' + esc(num(rp.value)) + '（' + esc(rp.label) + '）</span>');
    else out.push('<span class="badge red" title="ROI目标 和 1小时ROI 都空着：追投并填数据（控成本·ROI）前先编辑补上">ROI 待填写</span>');
    b(f.bid, '出价', 'amber'); b(f.duration, '时长', 'gray');
    var ids = r.materialIds || [];
    out.push('<span class="badge ' + (ids.length && (!r.materialCount || ids.length >= r.materialCount) ? 'green' : (ids.length ? 'amber' : 'gray')) + '">素材 ' + ids.length + (r.materialCount ? '/' + r.materialCount : '') + '</span>');
    return out.join('');
  }
  function recordCard(r) {
    var open = ui.expandRec === r.id, editing = ui.recEdit === r.id;
    var ak = r.accountKey || 'unknown';
    var h = [];
    h.push('<div class="card tight"><div class="split"><span class="name">' + esc(r.name || r.id) + '</span><div class="row">' +
      (r.protected ? '<span class="badge green" title="已开启保护：清空账户时这条记录会保留">已保护</span>' : '') +
      '<span class="badge gray" title="' + esc((r.accountName || '未记录账户') + (r.accountId ? '（ID ' + r.accountId + '）' : '')) + '"><span class="dot" style="background:' + accColor(ak) + '"></span>账户：' + esc(displayName(ak, r.accountName).slice(0, 18)) + '</span>' +
      '<span class="badge ' + (r.manualGroup ? 'blue' : 'gray') + '">' + esc(r.manualGroup || '未分组') + '</span></div></div>');
    h.push('<div class="row mt6">' + fieldBadges(r) + (r.planId ? '<span class="badge gray">计划ID ' + esc(r.planId) + '</span>' : '') + '</div>');
    h.push('<div class="row mt10"><span class="lbl">手动分组</span><select class="sel" data-act="rec-group" data-id="' + esc(r.id) + '">' +
      '<option value="">未分组</option>' + (S.manualGroups || []).map(function (g) {
        return '<option value="' + esc(g) + '"' + (r.manualGroup === g ? ' selected' : '') + '>' + esc(g) + '</option>';
      }).join('') + '</select>' +
      '<button class="btn sm' + (r.protected ? ' soft' : '') + '" data-act="rec-protect" data-id="' + esc(r.id) + '" title="' + (r.protected ? '已开启保护：清空账户时这条记录不会被删掉。点一下解除保护。' : '开启保护后，清空账户时这条记录不会被删掉（放进手动分组的记录默认开启保护）。') + '">' + (r.protected ? '解除保护' : '开启保护') + '</button>' +
      '<button class="btn sm" data-act="rec-toggle" data-id="' + esc(r.id) + '">' + (open ? '收起素材ID' : '素材ID（' + (r.materialIds || []).length + '）') + '</button>' +
      '<button class="btn sm' + (editing ? ' on' : '') + '" data-act="rec-edit" data-id="' + esc(r.id) + '">编辑任务名 / 预设数值</button>' +
      '<button class="btn danger sm" data-act="rec-delete" data-id="' + esc(r.id) + '" title="' + (r.protected ? '已开启保护：先点「解除保护」再删除' : '删除这条记录（下次采集可重新收集）') + '">删除记录</button></div>');
    if (editing) {
      function ed(key, label, w) {
        return '<label class="lbl" style="display:flex;flex-direction:column;gap:2px;flex:1;min-width:' + (w || 88) + 'px">' + label +
          '<input class="inp" data-rec-field="' + key + '" value="' + esc(key === 'name' ? (r.name || '') : ((r.fields || {})[key] == null ? '' : (r.fields || {})[key])) + '"></label>';
      }
      h.push('<div class="note info mt10" data-rec-edit="' + esc(r.id) + '" style="margin-bottom:0">' +
        '<b>只改本机记录里的快照</b>，不会动千川页面，也不会被下次采集覆盖（同名任务仍只记一次）。' +
        '<div class="row gap10 mt6">' + ed('name', '任务名', 190) + ed('budget', '预算') + ed('roi', 'ROI目标') + ed('roi1h', '1小时ROI') + ed('bid', '出价') + ed('duration', '时长(h)') + '</div>' +
        '<div class="row mt10"><button class="btn primary sm" data-act="rec-save" data-id="' + esc(r.id) + '">保存</button>' +
        '<button class="btn sm" data-act="rec-budget300" data-id="' + esc(r.id) + '">预算一键 300</button>' +
        '<button class="btn sm" data-act="rec-edit" data-id="' + esc(r.id) + '">取消</button>' +
        '<span class="small">改了任务名之后，下次采集遇到旧名字会当成新任务重新收集，留意一下。</span></div></div>');
    }
    if (open) {
      var ids = r.materialIds || [];
      h.push('<div class="raw mt10">' + (ids.length ? ids.map(function (m) {
        var d = (r.materialsDetail || []).filter(function (x) { return x.id === m; })[0];
        return esc(m) + (d && d.name ? '  ' + esc(d.name) : '');
      }).join('\n') : '（没有读到素材ID，可回列表页补读浮层）') + '</div>');
    }
    h.push('</div>');
    return h.join('');
  }
  function renderRecords() {
    var list = filteredRecords(), accs = accountOptions();
    var h = [];
    h.push(head('任务记录', '采集过的追投任务长期存在这里，按账户、手动分组、关键词翻；任务名、预算 / ROI / 出价都能直接改。',
      '<button class="btn" data-act="export-records">导出记录 JSON</button>'));
    h.push('<div class="card tight"><div class="row">' + accountSelect('rec-account', ui.recAccount, true) + groupSelect('rec-group', ui.recGroup, true) +
      '<input class="inp grow" id="rec-kw" data-act="rec-kw" value="' + esc(ui.recKw) + '" placeholder="搜任务名 / 计划ID / 素材ID / 账户名">' +
      '<button class="btn sm" data-act="rec-clear-filter">清除筛选</button></div>' +
      '<div class="small mt6">共 ' + S.order.length + ' 条任务，当前筛出 <b>' + list.length + '</b> 条；' + (S.manualGroups || []).length + ' 个手动分组。带「已保护」的记录清空账户时会保留；放进手动分组的记录默认开启保护，点「解除保护」才可被清空 / 删除。</div></div>');
    h.push('<div class="card tight"><div class="card-title">手动分组<span class="hint">给自己看得顺手的归类，跟千川页面里的计划组不是一回事</span></div>' +
      '<div class="row"><input class="inp w160" id="new-group" placeholder="新分组名，如 双12主推">' +
      '<button class="btn primary sm" data-act="group-add">新建分组</button>' +
      (ui.recGroup !== 'all' && ui.recGroup !== 'none' ? '<button class="btn sm" data-act="group-rename" data-g="' + esc(ui.recGroup) + '">重命名当前组</button><button class="btn danger sm" data-act="group-remove" data-g="' + esc(ui.recGroup) + '">删除当前组</button>' : '') + '</div></div>');
    if (!list.length) {
      h.push(empty('没有符合条件的任务', '换个账户 / 分组 / 关键词，或者回千川页面点小面板「采集列表」补一批。'));
      return h.join('');
    }
    h.push('<div class="sec-title">任务清单<span class="hint">按采集顺序，新的在前</span></div>');
    var LIST_LIMIT = 50;
    var showAll = !!ui.recShowAll || list.length <= LIST_LIMIT;
    var shown = showAll ? list : list.slice(0, LIST_LIMIT);
    shown.forEach(function (r) { h.push(recordCard(r)); });
    if (!showAll) {
      h.push('<div class="row mt10" style="justify-content:center"><button class="btn" data-act="rec-show-all">展开剩余 ' + (list.length - LIST_LIMIT) + ' 条（共 ' + list.length + ' 条）</button></div>');
    }
    return h.join('');
  }

  /* ------------------------------ 素材搜索 ------------------------------ */
  function renderSearch() {
    var h = [];
    h.push(head('素材搜索', '贴一个或多个素材 ID，反查它出现在哪些追投任务里；也能查"同时包含这几个素材ID"的任务（交集）。',
      '<button class="btn" data-act="search-export">导出结果 CSV</button>'));
    h.push('<div class="card tight"><div class="row"><span class="lbl">账户</span>' + accountSelect('search-account', ui.searchAccount, true) +
      '<span class="lbl">分组</span>' + groupSelect('search-group', ui.searchGroup, true) + '</div>' +
      '<div class="mt10"><textarea class="ta" id="search-q" data-act="search-q" placeholder="粘贴素材ID，多个用空格 / 逗号 / 换行分开&#10;例如 7718951722897899611 7718951722897899612">' + esc(ui.searchQuery) + '</textarea></div>' +
      '<div class="row mt10"><button class="btn sm' + (ui.searchMode === 'any' ? ' on' : '') + '" data-act="search-mode" data-mode="any">分别命中</button>' +
      '<button class="btn sm' + (ui.searchMode === 'all' ? ' on' : '') + '" data-act="search-mode" data-mode="all">同时包含（交集）</button>' +
      '<button class="btn primary sm" data-act="search-run">搜索</button>' +
      '<button class="btn sm" data-act="search-clear">清空</button>' +
      '<span class="small">数据来自本机长期记录，不联网、不查千川接口。</span></div></div>');
    var sr = ui.searchResult;
    if (!sr) {
      h.push('<div class="note info">怎么用：从素材页复制一个素材ID贴进来，就能看到它挂在哪些任务下、属于哪个账户、有没有分组。' +
        '贴多个 ID 时，"分别命中"是各查各的，"同时包含"只看把这批素材都用上的任务。同名任务只记一次，所以结果里不会出现重复任务名。</div>');
      return h.join('');
    }
    h.push('<div class="sec-title">搜索结果<span class="hint">' + sr.tokens.length + ' 个素材ID · 命中 ' + sr.totalHits + ' 次 · 交集任务 ' + sr.intersectionCount + ' 条 · 在 ' + sr.recordCount + '/' + sr.totalCount + ' 条任务里查</span></div>');
    if (!sr.tokens.length) { h.push(empty('还没贴素材ID', '把素材ID贴到上面的框里，点「搜索」。')); return h.join(''); }
    if (ui.searchMode === 'all') {
      var its = sr.intersection || [];
      h.push('<div class="card"><div class="card-title">同时包含全部 ' + sr.tokens.length + ' 个素材ID 的任务<span class="hint">' + its.length + ' 条</span></div>' +
        (its.length ? its.map(function (r) {
          return '<div class="list-item split"><span class="name">' + esc(r.name || r.id) + '</span><span class="row">' +
            '<span class="badge gray"><span class="dot" style="background:' + accColor(r.accountKey || 'unknown') + '"></span>' + esc(accLabel(r.accountKey || 'unknown')) + '</span>' +
            '<span class="badge ' + (r.manualGroup ? 'blue' : 'gray') + '">' + esc(r.manualGroup || '未分组') + '</span>' +
            '<span class="badge green">素材 ' + (r.materialIds || []).length + '</span></span></div>';
        }).join('') : '<div class="small">没有任务同时用上这批素材ID。</div>') + '</div>');
    }
    sr.results.forEach(function (one) {
      h.push('<div class="card"><div class="card-title">' + esc(one.id) + '<span class="hint">命中 ' + one.count + ' 条任务 <button class="btn sm" data-act="search-copy" data-token="' + esc(one.id) + '">复制任务名</button></span></div>' +
        (one.hits.length ? one.hits.map(function (r) {
          return '<div class="list-item split"><span>' + esc(r.name || r.id) + '</span><span class="row">' +
            '<span class="badge gray"><span class="dot" style="background:' + accColor(r.accountKey || 'unknown') + '"></span>' + esc(accLabel(r.accountKey || 'unknown')) + '</span>' +
            '<span class="badge ' + (r.manualGroup ? 'blue' : 'gray') + '">' + esc(r.manualGroup || '未分组') + '</span></span></div>';
        }).join('') : '<div class="small">没有任务用到这个素材ID（可能还没采集到，或者属于别的账户 / 分组被筛掉了）。</div>') + '</div>');
    });
    return h.join('');
  }

  /* ------------------------------ 追投队列 ------------------------------ */
  var QSTATUS = { pending: ['待执行', 'gray'], filling: ['填写中', 'blue'], filled: ['已填好等你提交', 'amber'], submitted: ['已提交', 'green'], skipped: ['已跳过', 'gray'], failed: ['失败', 'red'] };
  function renderQueue() {
    var ak = queueAccountKey(), recs = queueRecords(), q = queueList(), allQ = S.queue || [];
    var accName = ak === 'all' ? '全部账户' : accLabel(ak);
    var h = [];
    h.push(head('追投队列', '按账号把要追投的任务排成一条队：在千川页面点小面板「追投队列 → 开始」，扩展会逐条勾素材、开弹窗、填数，然后停住等你提交。',
      '<button class="btn" data-act="queue-clear-done">' + (ak === 'all' ? '清理已结束/失败项' : '清理本账号已结束/失败项') + '</button>'));
    h.push('<div class="note info"><b>这里只管清单，真正执行要回千川页面。</b>队列的勾选和填数需要页面上下文，工作台没有千川页面可点，' +
      '所以你在工作台能加、能删、能重排状态，但"开始 / 已提交，下一条"请到页面右下角小面板的「追投」页里操作。每条填完都会停住，<b>扩展绝不点提交</b>。</div>');

    // 账号分类：任务下拉、队列清单、加入动作都限定在这一个账号
    h.push('<div class="card tight"><div class="card-title">账号分类 <span class="hint">一次只加一个账号的队列</span></div><div class="row">' +
      '<span class="lbl">当前账号</span>' + accountSelect('queue-account', ak, true) +
      '<span class="badge blue">本账号 ' + recs.length + ' 条任务</span>' +
      '<span class="badge gray">本账号队列 ' + q.length + ' 条</span>' +
      (allQ.length > q.length ? '<span class="badge gray">其他账号还有 ' + (allQ.length - q.length) + ' 条</span>' : '') + '</div>' +
      '<div class="small mt6">切换账号后，下面的任务下拉、队列清单和批量加入都只作用于这个账号；默认自动定位到当前页面账号，选「全部账户」可看总览。</div></div>');

    h.push('<div class="card tight"><div class="card-title">手动加一条到队列' + (ak === 'all' ? '' : '（' + esc(accName) + '）') + '</div><div class="row">' +
      '<select class="sel grow" id="queue-rec" style="max-width:420px">' + (recs.length ? recs.map(function (r) {
        return '<option value="' + esc(r.id) + '">' + esc((r.name || r.id).slice(0, 60)) + (ak === 'all' ? ' · ' + esc(accLabel(r.accountKey || 'unknown')) : '') + '</option>';
      }).join('') : '<option value="">这个账号还没有采集到任务</option>') + '</select>' +
      '<button class="btn primary sm" data-act="queue-add" data-mode="volume">加入（放量）</button>' +
      '<button class="btn soft sm" data-act="queue-add" data-mode="cost">加入（控成本）</button></div>' +
      (ak !== 'all' && recs.length ? '<div class="row mt10"><button class="btn sm" data-act="queue-add-account" data-mode="volume">把本账号 ' + recs.length + ' 条都加入（放量）</button>' +
        '<button class="btn sm" data-act="queue-add-account" data-mode="cost">把本账号都加入（控成本）</button></div>' : '') +
      '<div class="small mt6">只从上面这个账号里挑，加入时还会核对账户；队列不会自动执行，加入后到千川页面小面板点「开始 / 继续队列」。</div></div>');

    if (!q.length) {
      h.push(empty(ak === 'all' ? '队列是空的' : '这个账号的队列是空的',
        '可以在上面挑一条任务加进来、点「把本账号都加入」，或在小面板「任务记录」里点「＋放量队列 / ＋控成本队列」；想看别的账号就切换上面的账号分类。'));
      return h.join('');
    }
    var byAcc = {};
    q.forEach(function (it) { var k = it.accountKey || 'unknown'; (byAcc[k] = byAcc[k] || []).push(it); });
    Object.keys(byAcc).forEach(function (k) {
      h.push('<div class="sec-title"><span><span class="dot" style="background:' + accColor(k) + '"></span>' + esc(accLabel(k)) + '</span><span class="hint">' + byAcc[k].length + ' 条</span></div>');
      byAcc[k].forEach(function (it, i) {
        var st = QSTATUS[it.status] || QSTATUS.pending;
        h.push('<div class="card tight"><div class="split"><span class="name">' + (i + 1) + '. ' + esc(it.name || it.recordId) + '</span>' +
          '<span class="row"><span class="badge ' + st[1] + '">' + st[0] + '</span><span class="badge blue">' + (it.mode === 'volume' ? '放量' : '控成本') + '</span></span></div>' +
          (it.note ? '<div class="small mt6">备注：' + esc(it.note) + '</div>' : '') +
          '<div class="row mt10">' + ((it.status === 'failed' || it.status === 'skipped') ? '<button class="btn sm" data-act="queue-retry" data-id="' + esc(it.id) + '">重新排队</button>' : '') +
          '<button class="btn danger sm" data-act="queue-remove" data-id="' + esc(it.id) + '">移除</button></div></div>');
      });
    });
    return h.join('');
  }

  /* ------------------------------ 流速监控（v1.10.0） ------------------------------ */
  function renderMonitor() {
    var cfg = wbMonCfg(), now = Date.now();
    var all = wbMonAll();
    var accMap = {}, accOrder = [];
    all.forEach(function (p) {
      var k = p.accountKey || 'unknown';
      if (!accMap[k]) { accMap[k] = { key: k, name: p.accountName || '未识别账户', n: 0, bad: 0 }; accOrder.push(k); }
      accMap[k].n++;
      if (!p.replacedBy && !p.muted && Core.monitorIsBad(p.st)) accMap[k].bad++;
    });
    if (ui.monAccount !== 'all' && !accMap[ui.monAccount]) ui.monAccount = 'all';
    var list = all.filter(function (p) { return ui.monAccount === 'all' || (p.accountKey || 'unknown') === ui.monAccount; });
    var bad = list.filter(function (p) { return !p.replacedBy && !p.muted && Core.monitorIsBad(p.st); });
    var cnt = { dead: 0, slow: 0, pending: 0, normal: 0, other: 0, muted: 0 };
    list.forEach(function (p) {
      if (p.replacedBy || p.muted) { cnt.muted++; return; }
      if (p.st === 'dead') cnt.dead++; else if (p.st === 'slow') cnt.slow++; else if (p.st === 'pending') cnt.pending++; else if (p.st === 'normal') cnt.normal++; else cnt.other++;
    });
    var lastAt = 0, lastAcc = '';
    Object.keys(S.monitor.byAcc || {}).forEach(function (k) {
      var a = S.monitor.byAcc[k];
      if (a && a.at > lastAt) { lastAt = a.at; lastAcc = k; }
    });
    var h = [];
    var monFilter = ui.monFilter || 'all';
    var shown = wbMonFilterPlans(list, monFilter);
    var delPlanList = list.filter(function (p) { return !!p.delPlan; });
    var badAllN = list.filter(function (p) { return Core.monitorIsBad(p.st); }).length;
    h.push(head('流速监控', '消耗是累计值：停在千川「追投任务列表 / 追投计划列表」页时，小面板每 ' + cfg.intervalSec + ' 秒只读一次当前筛选页的「消耗」列，用两次的差值算流速（元/时）。停流 / 变慢的计划排在最前面，点「重建」把它加入追投队列——提交仍由你在千川页面点。上面的状态统计卡可以点，只看那一类；采样时还会顺带比对出价 / ROI / 预算变化，自动标在走势上。',
      '<button class="chip' + (monFilter === 'bad' ? ' active' : '') + '" data-act="mon-only">只看异常（' + bad.length + '）</button>' +
      '<button class="btn" data-act="mon-export">导出监控 CSV</button>' +
      '<button class="btn danger" data-act="mon-clear">清空监控数据</button>'));
    var statDefs = [
      ['bad', bad.length, '需重建（停流+变慢）'],
      ['dead', cnt.dead, '停流'],
      ['slow', cnt.slow, '变慢'],
      ['pending', cnt.pending, '观察中'],
      ['normal', cnt.normal, '正常'],
      ['all', all.length, '监控中计划']
    ];
    h.push('<div class="stats">' + statDefs.map(function (x) {
      return '<div class="stat clickable' + (monFilter === x[0] ? ' active' : '') + '" data-act="mon-st" data-st="' + x[0] + '" title="点一下只看这一类，再点一次回到全部"><b>' + esc(x[1]) + '</b><span>' + esc(x[2]) + '</span></div>';
    }).join('') + '</div>');
    h.push('<div class="note info"><b>采样只在千川列表页标签开着的时候进行</b>（可以挂在后台标签页，不耽误做别的）。页面关了或停在别的页，采样就停；下面写「最后采样」的时间，超过 3 个间隔没更新就说明停了，不会假装还有数据。' +
      (lastAt ? ' 最近一次采样：' + esc(wbMonTime(lastAt)) + (lastAcc ? '（' + esc(accLabel(lastAcc)) + '）' : '') + '。' : ' 还没有任何采样。') +
      ' 只读当前筛选页，<b>不会替你点翻页</b>；计划超过一页时请先筛选（例如只看调控中）再翻页查看。</div>');
    h.push('<div class="card" id="mon-cfg"><div class="card-title">判定规则<span class="hint">改完立刻保存，小面板按新规则重算；采样间隔最短 20 秒</span></div>');
    var fields = [
      ['intervalSec', '采样间隔（秒）', 20, 600, cfg.intervalSec],
      ['windowMin', '流速窗口（分钟）', 2, 30, cfg.windowMin],
      ['slowRatio', '变慢阈值（峰速 %）', 5, 95, Math.round(cfg.slowRatio * 100)],
      ['deadMin', '停流判定（分钟没涨）', 3, 60, cfg.deadMin],
      ['graceMin', '新计划保护（分钟）', 0, 180, cfg.graceMin],
      ['keepMin', '保留多久（分钟）', 30, 720, cfg.keepMin],
      ['cooldownMin', '告警冷却（分钟，0=关）', 0, 720, cfg.cooldownMin],
      ['recoverRatio', '恢复正常阈值（峰速 %）', 10, 100, Math.round(cfg.recoverRatio * 100)],
      ['minPeak', '低量门槛（元/时，低于只判停流）', 0, 500, cfg.minPeak]
    ];
    h.push('<div class="row gap10">' + fields.map(function (f) {
      return '<span class="row"><span class="lbl">' + esc(f[1]) + '</span><input class="inp w80" type="number" data-act="mon-cfg" data-key="' + f[0] + '" min="' + f[2] + '" max="' + f[3] + '" value="' + esc(String(f[4])) + '"></span>';
    }).join('') + '</div>');
    h.push('<div class="small mt6">默认：每 300 秒（5 分钟）读一次；近 5 分钟流速低于自身峰速 30%（连续两个 5 分钟窗口都低）→ <b>变慢</b>；近 10 分钟消耗一点没涨 → <b>停流</b>；创建 20 分钟内的新计划只观察不判；同一计划告警后 30 分钟内不重复提醒；异常恢复要回到峰速 45% 才算正常；峰速低于 20 元/时的低量计划只判停流不判变慢；累计消耗达到调控预算 98% → <b>预算跑完</b>（不算异常）；状态列是已暂停 / 审核中 / 已结束的直接按状态说明，不算掉流速。</div></div>');
    if (!all.length) {
      h.push(empty('还没有监控到计划', '停在千川「追投任务列表 / 追投计划列表」页，小面板开着监控就会自动读当前页的「消耗」列；也可以在小面板「监控」页点「立即采样一次」。'));
      return h.join('');
    }
    h.push('<div class="card tight"><div class="row"><span class="lbl">账户分类</span><select class="sel" id="mon-account" data-act="filter">' +
      '<option value="all"' + (ui.monAccount === 'all' ? ' selected' : '') + '>全部账户（' + all.length + '）</option>' +
      accOrder.map(function (k) { var a = accMap[k]; return '<option value="' + esc(k) + '"' + (ui.monAccount === k ? ' selected' : '') + ' data-kw="' + esc([a.name, k].filter(Boolean).join(' ')) + '">' + esc(displayName(k, a.name)) + '（' + a.n + (a.bad ? ' · 异常 ' + a.bad : '') + '）</option>'; }).join('') +
      '</select><span class="small">共 ' + list.length + ' 个计划：停流 ' + cnt.dead + ' · 变慢 ' + cnt.slow + ' · 观察中 ' + cnt.pending + ' · 正常 ' + cnt.normal + (cnt.other ? ' · 其他 ' + cnt.other : '') + (cnt.muted ? ' · 已忽略/已重建 ' + cnt.muted : '') + '</span></div></div>');
    h.push('<div class="card tight"><div class="card-title">待删计划<span class="hint">先标待删 → 回千川「追投任务列表」页 → 小面板「监控」点「按待删计划勾选当前页」；扩展只勾行、不点删除</span></div>' +
      '<div class="row"><button class="btn sm" data-act="mon-plan-all">全选当前筛选（' + shown.length + '）</button>' +
      '<button class="btn sm" data-act="mon-plan-bad">全选异常（' + badAllN + '）</button>' +
      (delPlanList.length ? '<button class="btn sm" data-act="mon-plan-none">取消待删标记（' + delPlanList.length + '）</button>' : '') +
      '<span class="small">当前已标待删 <b>' + delPlanList.length + '</b> 个；也可以在下面表格每行勾「待删」。勾上只是本机标记，不点删除。</span></div></div>');
    if (!shown.length) { h.push(empty('当前筛选下没有计划', monFilter === 'bad' ? '当前筛选下没有停流 / 变慢的计划。点「只看异常」可以切回全部。' : '点上面高亮的状态卡或再点一次状态卡取消筛选。')); return h.join(''); }
    h.push('<div class="card"><table class="tb"><thead><tr><th style="width:84px">状态</th><th>任务名 / 计划ID</th><th style="width:78px">账户</th><th style="width:100px">当前流速</th><th style="width:80px">峰速</th><th style="width:180px">消耗 / 预算 · ROI</th><th style="width:130px">近 1 小时走势</th><th style="width:82px">最后采样</th><th style="width:214px">操作</th></tr></thead><tbody>');
    shown.forEach(function (p) {
      var rec = p.recId ? S.records[p.recId] : null;
      var isBad = Core.monitorIsBad(p.st) && !p.replacedBy && !p.muted;
      var lab = p.replacedBy ? '已重建' : (p.muted ? '已忽略' : Core.monitorStatusLabel(p.st));
      var cls = (p.replacedBy || p.muted) ? 'gray' : Core.monitorStatusClass(p.st);
      var budget = p.budget || 0, cost = p.lastCost || 0, speed = p.speed || 0;
      var pct = budget > 0 ? Math.max(0, Math.min(100, Math.round(cost / budget * 100))) : 0;
      var remain = Core.monitorRemainMin(budget, cost, speed);
      var rowCls = ((isBad ? 'mon-bad-row ' : '') + (p.delPlan ? 'mon-del-row' : '')).trim();
      var badCellBg = rowCls ? ' class="' + rowCls + '"' : '';
      h.push('<tr' + badCellBg + '><td><span class="badge ' + cls + '">' + esc(lab) + '</span>' +
        ((p.st === 'paused' || p.st === 'ended' || p.st === 'review') && p.statusText ? '<div class="small">' + esc(p.statusText) + '</div>' : '') +
        '<label class="small" style="display:flex;gap:4px;align-items:center;margin-top:3px;cursor:pointer" title="勾上=待删计划；回千川页面小面板「监控」点「按待删计划勾选当前页」，删除由你自己点"><input type="checkbox" data-act="mon-del-plan" data-key="' + esc(p.k) + '"' + (p.delPlan ? ' checked' : '') + '> 待删</label></td>');
      h.push('<td><div class="name" style="font-size:12.5px">' + esc(p.name || p.id) + '</div><div class="small">' + (p.id ? 'ID ' + esc(p.id) + ' · ' : '') +
        (rec && rec.manualGroup ? '分组「' + esc(rec.manualGroup) + '」· ' : '') + (rec ? '已对上任务记录' : '没找到同名记录') + '</div>' +
        (p.note ? '<div class="small"' + (isBad ? ' style="color:var(--bad)"' : '') + '>' + esc(p.note) + '</div>' : '') +
        (p.replacedBy && S.monitor.plans[p.replacedBy] ? '<div class="small">→ 新计划「' + esc(String(S.monitor.plans[p.replacedBy].name || '').slice(0, 30)) + '」' +
          (S.monitor.plans[p.replacedBy].id ? '（ID ' + esc(String(S.monitor.plans[p.replacedBy].id).slice(-8)) + '）' : '') + ' · ' + esc(S.monitor.plans[p.replacedBy].muted ? '已忽略' : Core.monitorStatusLabel(S.monitor.plans[p.replacedBy].st)) + '</div>' : '') +
        (p.delMats && p.delMats.length ? '<div class="small">待删素材 ' + p.delMats.length + ' 个（点重建时不带上）</div>' : '') +
        (p.marks && p.marks.length ? p.marks.slice(-3).reverse().map(function (mk) {
          var oc = Core.monitorMarkOutcome(p.pts, mk, cfg, now);
          var ocCls = oc.phase === 'resumed' ? 'ok' : (oc.phase === 'failed' ? 'bad' : '');
          return '<div class="small mon-mark"><b>' + esc(wbMonTime(mk.t)) + ' ' + esc(mk.label) + (mk.auto ? '·自动' : '') + '</b> ' + esc(mk.text) +
            ' · <span class="' + ocCls + '">' + esc(oc.text) + '</span>' +
            ' <button class="btn sm" style="padding:1px 5px;font-size:11px" data-act="mon-mark-del" data-key="' + esc(p.k) + '" data-mid="' + esc(mk.id) + '">删</button></div>';
        }).join('') : '') + '</td>');
      h.push('<td><span class="small">' + esc(displayName(p.accountKey, p.accountName)) + '</span></td>');
      h.push('<td><b style="font-size:15px">' + esc(Core.monitorSpeedText(speed)) + '</b> <span class="small">元/时</span><div class="small">近 ' + cfg.windowMin + ' 分钟 ' + (p.lastDelta >= 0 ? '+' : '') +
        esc(wbMonMoney(p.lastDelta).replace(/\.00$/, '')) + ' 元' + (p.showSpeed != null ? ' · 展示 ' + esc(Core.monitorSpeedText(p.showSpeed)) + ' 次/时' : '') + '</div></td>');
      h.push('<td>' + esc(Core.monitorSpeedText(p.peak || 0)) + ' <span class="small">元/时</span>' + (p.peak > 0 ? '<div class="small">当前占峰速 ' + Math.round(speed / p.peak * 100) + '%</div>' : '') + '</td>');
      h.push('<td>' + (budget > 0
        ? '<div>' + esc(wbMonMoney(cost)) + ' / ' + esc(wbMonMoney(budget)) + ' <span class="small">(' + pct + '%)</span></div><div class="bar' + (p.st === 'dead' ? ' bad' : (p.st === 'slow' ? ' warn' : '')) + '"><i style="width:' + pct + '%"></i></div>' +
          (remain != null && !Core.monitorIsBad(p.st) ? '<div class="small">按当前流速还能跑' + esc(Core.monitorDurationText(remain)) + '</div>' : '')
        : '<div>' + esc(wbMonMoney(cost)) + ' <span class="small">（列表里没读到预算列）</span></div>') + wbMonRoiHtml(p) + '</td>');
      h.push('<td>' + wbMonSpark(p, now, 60, 118, 30) + '</td>');
      h.push('<td class="small">' + esc(wbMonTime(p.lastAt)) + (p.bornAt ? '<div>创建 ' + esc(wbMonTime(p.bornAt, true)) + '</div>' : '') + '</td>');
      h.push('<td><div class="row">' +
        (isBad ? '<button class="btn primary sm" data-act="mon-rebuild" data-key="' + esc(p.k) + '"' + (rec ? '' : ' disabled title="没找到同名任务记录"') + '>重建（加入队列）</button>' : '') +
        '<button class="btn sm" data-act="mon-mark-add" data-key="' + esc(p.k) + '" title="手动标注一次动作（如：加出价 180→200、降ROI 2.5→2.2），会记当前时间并显示之后有没有重新起量">标注</button>' +
        ((p.delMats || []).length ? '<button class="btn sm" data-act="mon-del-clear" data-key="' + esc(p.k) + '" title="清空这条计划的待删素材清单">清待删</button>' : '') +
        '<button class="btn sm" data-act="mon-mute" data-key="' + esc(p.k) + '">' + (p.muted ? '恢复提醒' : '忽略') + '</button>' +
        '<button class="btn sm" data-act="mon-remove" data-key="' + esc(p.k) + '">移出</button></div></td></tr>');
    });
    h.push('</tbody></table></div>');
    h.push('<div class="small">每个计划最多留 240 个采样点（默认 5 分钟一次 ≈ 20 小时），超出自动滚掉最旧的；计划连续 12 小时没再出现会自动从监控里清掉。重建 = 把对应任务记录加入当前账号的追投队列（控成本），执行请回千川页面小面板点「开始」；扩展不会点提交。</div>');
    return h.join('');
  }

  /* ------------------------------ 日志 ------------------------------ */
  function renderLogs() {
    var kw = String(ui.logKw || '').trim().toLowerCase();
    var list = (S.logs || []).filter(function (l) {
      if (ui.logLevel !== 'all' && l.level !== ui.logLevel) return false;
      if (kw && [l.ts, l.action, l.target, l.result, l.detail].join(' ').toLowerCase().indexOf(kw) === -1) return false;
      return true;
    });
    var h = [];
    h.push(head('操作日志', '扩展每次采集、勾选、填数、出错都留一条，方便回头对账；导出的日志已脱敏，可以直接发回来排查问题。',
      '<button class="btn" data-act="logs-csv">导出 CSV</button><button class="btn" data-act="logs-json">导出 JSON</button><button class="btn" data-act="logs-copy">复制文本</button><button class="btn danger" data-act="logs-clear">清空日志</button>'));
    h.push('<div class="card tight"><div class="row"><select class="sel" data-act="log-level">' +
      [['all', '全部级别'], ['ok', '成功'], ['info', '信息'], ['warn', '警告'], ['error', '错误']].map(function (x) {
        return '<option value="' + x[0] + '"' + (ui.logLevel === x[0] ? ' selected' : '') + '>' + x[1] + '</option>';
      }).join('') + '</select>' +
      '<input class="inp grow" id="log-kw" data-act="log-kw" value="' + esc(ui.logKw) + '" placeholder="搜动作 / 结果 / 详情">' +
      '<span class="small">共 ' + S.logs.length + ' 条，筛出 ' + list.length + ' 条</span></div></div>');
    if (!list.length) { h.push(empty('没有日志', '去千川页面点一下小面板「采集列表」，这里就会有内容了。')); return h.join(''); }
    h.push('<div class="card"><table class="tb"><thead><tr><th style="width:66px">时间</th><th style="width:52px">级别</th><th style="width:130px">动作</th><th>结果 / 详情</th></tr></thead><tbody>' +
      list.map(function (l) {
        var cls = l.level === 'ok' ? 'green' : (l.level === 'warn' ? 'amber' : (l.level === 'error' ? 'red' : 'gray'));
        return '<tr><td class="small">' + esc(l.ts) + '</td><td><span class="badge ' + cls + '">' + esc(l.level) + '</span></td>' +
          '<td>' + esc(l.action) + (l.target ? '<div class="small">' + esc(String(l.target).slice(0, 60)) + '</div>' : '') + '</td>' +
          '<td>' + esc(l.result || '') + (l.detail ? '<div class="small">' + esc(String(l.detail).slice(0, 240)) + '</div>' : '') + '</td></tr>';
      }).join('') + '</tbody></table></div>');
    return h.join('');
  }

  /* ------------------------------ 设置 ------------------------------ */
  function renderSettings() {
    var stg = S.settings || {}, ord = stg.tabOrder || [], hid = stg.tabHidden || {};
    var meta = {}; PANEL_TABS.forEach(function (t) { meta[t[0]] = t[1]; });
    var h = [];
    h.push(head('设置', '跟小面板共用同一份设置，改完立刻同步；小面板默认只留五个页签（采集 / 追投 / 素材搜索 / 任务记录 / 监控），其余的都在这台工作台里。'));
    var theme = currentTheme();
    var presets = (Core && Core.THEME_PRESETS) || [];
    var darkNow = (Core && Core.resolveThemeMode ? Core.resolveThemeMode(theme.mode, prefersDark()) : theme.mode) === 'dark';
    h.push('<div class="card" id="theme-card"><div class="card-title">外观<span class="hint">主题色与深浅模式；小面板、工作台同时生效，改完立刻保存</span></div>' +
      '<div class="row"><span class="lbl">主题色</span><span class="swatches">' +
      presets.map(function (p) {
        return '<button class="swatch' + (p.color === theme.accent ? ' on' : '') + '" data-act="theme-color" data-color="' + esc(p.color) + '" title="' + esc(p.name) + '" style="background:' + esc(p.color) + '"></button>';
      }).join('') + '</span>' +
      '<input type="color" class="theme-picker" data-act="theme-custom" value="' + esc(theme.accent) + '" title="自定义颜色">' +
      '<input class="inp w110" data-act="theme-hex" value="' + esc(theme.accent) + '" maxlength="7" placeholder="#2563eb" title="输入十六进制色值，如 #10b981">' +
      '<button class="btn sm" data-act="theme-reset">恢复默认</button>' +
      '<span class="badge blue">' + esc(theme.accent) + '</span></div>' +
      '<div class="row mt10"><span class="lbl">深浅模式</span>' +
      '<button class="chip' + (theme.mode === 'light' ? ' active' : '') + '" data-act="theme-mode" data-mode="light">浅色</button>' +
      '<button class="chip' + (theme.mode === 'dark' ? ' active' : '') + '" data-act="theme-mode" data-mode="dark">深色</button>' +
      '<button class="chip' + (theme.mode === 'auto' ? ' active' : '') + '" data-act="theme-mode" data-mode="auto">跟随系统</button>' +
      '<span class="small">' + (theme.mode === 'auto' ? ('跟随系统：当前' + (darkNow ? '深色' : '浅色')) : (theme.mode === 'dark' ? '当前：深色' : '当前：浅色')) + '</span></div>' +
      '<div class="small mt6">主题色会自动生成整套强调色（按钮 / 选中态 / 焦点环 / 徽标 / 顶栏 Logo）；成功 / 警告 / 危险等语义色保持固定。</div></div>');
    h.push('<div class="card"><div class="card-title">小面板页签顺序与显示<span class="hint">上 / 下 调顺序；勾上才在小面板里露面</span></div>');
    ord.concat(PANEL_TABS.map(function (t) { return t[0]; })).filter(function (v, i, a) { return a.indexOf(v) === i && meta[v]; }).forEach(function (id, i, arr) {
      h.push('<div class="list-item split"><span class="row"><label class="lbl" style="display:flex;align-items:center;gap:6px;min-width:150px">' +
        '<input type="checkbox" data-act="tab-show" data-id="' + esc(id) + '"' + (hid[id] ? '' : ' checked') + '>' + esc(meta[id]) + '</label>' +
        '<span class="badge ' + (hid[id] ? 'gray' : 'blue') + '">' + (hid[id] ? '工作台' : '小面板') + '</span></span>' +
        '<span class="row"><button class="btn sm" data-act="tab-up" data-id="' + esc(id) + '"' + (i === 0 ? ' disabled' : '') + '>↑</button>' +
        '<button class="btn sm" data-act="tab-down" data-id="' + esc(id) + '"' + (i === arr.length - 1 ? ' disabled' : '') + '>↓</button></span></div>');
    });
    h.push('</div>');
    h.push('<div class="card"><div class="card-title">常用开关</div>' +
      '<div class="list-item"><label class="lbl" style="display:flex;align-items:center;gap:8px"><input type="checkbox" data-act="set" data-key="autoReadMaterials"' + (stg.autoReadMaterials !== false ? ' checked' : '') + '>采集列表后自动悬停素材列、读浮层里的素材ID</label></div>' +
      '<div class="list-item"><label class="lbl" style="display:flex;align-items:center;gap:8px"><input type="checkbox" data-act="set" data-key="autoUncheckExtras"' + (stg.autoUncheckExtras !== false ? ' checked' : '') + '>勾选前自动取消页面上已勾、但不属于本次目标的素材</label></div>' +
      '<div class="list-item"><label class="lbl" style="display:flex;align-items:center;gap:8px"><input type="checkbox" data-act="set" data-key="queueAutoNext"' + (stg.queueAutoNext ? ' checked' : '') + '>弹窗关闭后自动准备队列下一条（默认关：每条由你点"已提交，下一条"更稳）</label></div>' +
      '<div class="list-item"><label class="lbl" style="display:flex;align-items:center;gap:8px"><input type="checkbox" data-act="set" data-key="autoQueueOnSelect"' + (stg.autoQueueOnSelect !== false ? ' checked' : '') + '>停在追投任务列表页时，页面新勾选的任务自动加入当前账户追投队列（控成本 · 待创建，只入队不开始）</label></div></div>');
    var uiMode = stg.uiMode === 'beginner' ? 'beginner' : 'expert';
    h.push('<div class="card"><div class="card-title">界面密度<span class="hint">小面板注释太多太挤？切到老手版，隐藏说明性注释，只留操作与数据</span></div>' +
      '<div class="row" style="gap:10px">' +
      '<button class="btn sm' + (uiMode === 'expert' ? ' primary' : '') + '" data-act="set-uimode" data-mode="expert">老手版（精简）</button>' +
      '<button class="btn sm' + (uiMode === 'beginner' ? ' primary' : '') + '" data-act="set-uimode" data-mode="beginner">小白版（带注释）</button>' +
      '</div>' +
      '<div class="small mt6">' + (uiMode === 'expert' ? '当前：老手版。隐藏"只做两件事"等说明文字，界面更干净；需要时随时切回。' : '当前：小白版。保留操作说明与引导注释，适合第一次用。') + '</div></div>');
    h.push('<div class="card"><div class="card-title">任务名称与日志</div>' +
      '<div class="row"><span class="lbl">追投任务名模板</span><input class="inp grow" id="set-template" value="' + esc(stg.taskNameTemplate || '{plan}') + '">' +
      '<button class="btn primary sm" data-act="set-template">保存</button></div>' +
      '<div class="small mt6">默认 <b>{plan}</b>：直接照抄复刻任务名。还支持 {date} / {time} / {mode} 占位符。</div>' +
      '<div class="row mt10"><span class="lbl">最多保留日志</span><input class="inp w110" id="set-maxlogs" type="number" min="50" max="5000" value="' + esc(stg.maxLogs || 500) + '">' +
      '<button class="btn sm" data-act="set-maxlogs">保存</button></div></div>');
    var fc = stg.fieldCalib || {};
    var calCount = Object.keys(fc).reduce(function (n, m) { return n + Object.keys(fc[m] || {}).length; }, 0);
    h.push('<div class="card"><div class="card-title">字段校准<span class="hint">在千川追投弹窗里点一下输入框，告诉扩展"这个框是预算"，之后填数更准</span></div>' +
      (calCount ? '<table class="tb"><thead><tr><th>模式</th><th>已校准字段</th><th></th></tr></thead><tbody>' +
        Object.keys(fc).map(function (m) {
          var keys = Object.keys(fc[m] || {});
          return keys.length ? '<tr><td>' + esc(m === 'volume' ? '放量' : '控成本') + '</td><td>' + esc(keys.join('、')) + '</td>' +
            '<td><button class="btn danger sm" data-act="calib-clear" data-mode="' + esc(m) + '">清除</button></td></tr>' : '';
        }).join('') + '</tbody></table>' : '<div class="small">还没有校准过。到千川页面小面板「追投」页的"字段校准"里点一下要校准的字段，再在弹窗里点对应输入框即可。</div>') + '</div>');
    h.push('<div class="note warn">改页签顺序 / 显示不会丢数据；小面板会按新的顺序重排。想给账户改简称、换颜色，去「总览 / 账户看板」。</div>');
    return h.join('');
  }

  /* ------------------------------ 数据备份 ------------------------------ */
  function exportPayload() {
    return { exportedAt: new Date().toISOString(), records: S.records, order: S.order, groups: S.groups,
      manualGroups: S.manualGroups, accountState: S.accountState, activeAccountKey: S.activeAccountKey,
      queue: S.queue, logs: S.logs, settings: S.settings, monitor: S.monitor };
  }
  function renderBackup() {
    var h = [];
    h.push(head('数据备份', '东西都攒在你自己的浏览器里。换电脑、重装扩展、或者想留个底，就导出一份；要恢复就贴回来。'));
    h.push('<div class="note info"><b>导出的文件只在本机生成，不会上传。</b>里面是采集到的任务名、素材ID、预算 / ROI 快照、日志和设置；' +
      '日志文本经过脱敏处理，导出的记录 JSON 里不含任何登录凭据。</div>');
    h.push('<div class="card"><div class="card-title">导出</div><div class="row">' +
      '<button class="btn primary" data-act="export-all">导出全部数据 JSON</button>' +
      '<button class="btn" data-act="export-records">只导出长期记录</button>' +
      '<button class="btn" data-act="logs-csv">导出操作日志 CSV</button>' +
      '<button class="btn" data-act="logs-json">导出操作日志 JSON</button></div>' +
      '<div class="small mt6">当前：' + S.order.length + ' 条任务、' + (S.queue || []).length + ' 条队列、' + S.logs.length + ' 条日志、' + (S.manualGroups || []).length + ' 个手动分组。</div></div>');
    h.push('<div class="card"><div class="card-title">导入 / 恢复</div>' +
      '<div class="row"><input type="file" id="import-file" accept=".json,application/json" class="inp" style="max-width:320px">' +
      '<span class="small">选一个之前导出的 JSON，或直接把内容贴在下面</span></div>' +
      '<textarea class="ta mt10" id="import-text" data-act="import-text" placeholder="把导出的 JSON 内容整段贴到这里">' + esc(ui.backupText) + '</textarea>' +
      '<div class="row mt10"><button class="btn sm" data-act="import-preview">先看看里面有什么</button>' +
      '<button class="btn primary sm" data-act="import-merge">合并导入（只补本机没有的）</button>' +
      '<button class="btn warn sm" data-act="import-replace">覆盖导入（用文件替换现有数据）</button></div>' +
      (ui.importPreview ? '<div class="note ok mt10"><b>预览：</b>' + ui.importPreview + '</div>' : '') + '</div>');
    h.push('<div class="card"><div class="card-title">清空</div><div class="small mb10">清空只删本机记录，不影响千川页面上的任何计划。</div>' +
      '<div class="row"><button class="btn danger" data-act="reset-all">清空全部设置与数据</button></div></div>');
    return h.join('');
  }

  /* ------------------------------ 动作 ------------------------------ */
  function parseBackup(text) {
    var d = JSON.parse(text);
    if (!d || typeof d !== 'object') throw new Error('不是有效的 JSON 对象');
    var recs = d.records && typeof d.records === 'object' ? d.records : null;
    if (!recs) throw new Error('文件里没有 records（任务记录），不像是本扩展导出的备份');
    // 旧备份没有 protected 字段：分组里的记录默认开启保护，其余默认不保护
    Object.keys(recs).forEach(function (id) {
      var r = recs[id];
      if (r && typeof r === 'object' && typeof r.protected !== 'boolean') r.protected = !!r.manualGroup;
    });
    var order = Array.isArray(d.order) ? d.order.filter(function (id) { return !!recs[id]; }) : Object.keys(recs);
    Object.keys(recs).forEach(function (id) { if (order.indexOf(id) === -1) order.push(id); });
    return { records: recs, order: order, manualGroups: Array.isArray(d.manualGroups) ? d.manualGroups : [],
      queue: Array.isArray(d.queue) ? d.queue : [], logs: Array.isArray(d.logs) ? d.logs : [],
      settings: (d.settings && typeof d.settings === 'object') ? d.settings : {},
      accountState: (d.accountState && typeof d.accountState === 'object') ? d.accountState : {},
      activeAccountKey: d.activeAccountKey || '',
      monitor: d.monitor || null };
  }
  function backdrop() { return document.getElementById('import-text'); }

  var ACTIONS = {
    tab: function (t) { ui.tab = t.getAttribute('data-tab'); ui.importPreview = null; render(); window.scrollTo(0, 0); },
    'rec-show-all': function () { ui.recShowAll = true; render(); },
    'theme-color': function (t) {
      var c = (Core && Core.normHex) ? Core.normHex(t.getAttribute('data-color')) : '';
      if (!c) return;
      commit(function (st) { st.settings.theme.accent = c; }, '主题色已切换');
    },
    'theme-reset': function () {
      commit(function (st) { st.settings.theme.accent = (Core && Core.THEME_DEFAULT) || '#2563eb'; }, '已恢复默认主题色');
    },
    'theme-mode': function (t) {
      var m = t.getAttribute('data-mode');
      m = (m === 'dark' || m === 'auto') ? m : 'light';
      commit(function (st) { st.settings.theme.mode = m; }, m === 'dark' ? '已切到深色模式' : (m === 'auto' ? '深浅跟随系统' : '已切到浅色模式'));
    },
    'set-uimode': function (t) {
      var um = t.getAttribute('data-mode') === 'beginner' ? 'beginner' : 'expert';
      commit(function (st) { st.settings.uiMode = um; }, um === 'expert' ? '已切到老手版（精简）' : '已切到小白版（带注释）');
    },
    'mon-only': function () { ui.monFilter = (ui.monFilter === 'bad') ? 'all' : 'bad'; render(); },
    'mon-st': function (t) {
      var st = t.getAttribute('data-st') || 'all';
      ui.monFilter = (st === 'all' || ui.monFilter === st) ? 'all' : st;
      render();
    },
    'mon-plan-all': function () {
      var f = ui.monFilter || 'all', acc = ui.monAccount || 'all';
      var vis = wbMonFilterPlans(wbMonAll().filter(function (p) { return acc === 'all' || (p.accountKey || 'unknown') === acc; }), f);
      if (!vis.length) { toast('当前筛选下没有可标记的计划'); return; }
      commit(function (st) {
        vis.forEach(function (p) { var pp = st.monitor && st.monitor.plans && st.monitor.plans[p.k]; if (pp) pp.delPlan = true; });
        addLog(st, 'info', '全选待删计划', '完整工作台', '当前筛选标记 ' + vis.length + ' 个计划为待删', '只是本机标记；回千川页面小面板「监控」点「按待删计划勾选当前页」，删除由你自己点');
      }, '当前筛选已标待删（' + vis.length + ' 个）');
    },
    'mon-plan-bad': function () {
      var acc = ui.monAccount || 'all';
      var badList = wbMonAll().filter(function (p) { return (acc === 'all' || (p.accountKey || 'unknown') === acc) && Core.monitorIsBad(p.st); });
      if (!badList.length) { toast('当前范围没有异常计划（停流 / 变慢）'); return; }
      commit(function (st) {
        badList.forEach(function (p) { var pp = st.monitor && st.monitor.plans && st.monitor.plans[p.k]; if (pp) pp.delPlan = true; });
        addLog(st, 'info', '全选异常待删计划', '完整工作台', '标记 ' + badList.length + ' 个异常计划（停流+变慢）为待删', '只是本机标记；回千川页面小面板「监控」点「按待删计划勾选当前页」，删除由你自己点');
      }, '已把 ' + badList.length + ' 个异常计划标为待删');
    },
    'mon-plan-none': function () {
      var acc = ui.monAccount || 'all';
      commit(function (st) {
        var n = 0;
        Object.keys((st.monitor && st.monitor.plans) || {}).forEach(function (k) {
          var p = st.monitor.plans[k];
          if (p && p.delPlan && (acc === 'all' || (p.accountKey || 'unknown') === acc)) { p.delPlan = false; n++; }
        });
        addLog(st, 'info', '取消待删计划标记', '完整工作台', '取消 ' + n + ' 个待删计划标记', '只清本机标记，不动千川页面、采样和任务记录');
      }, '已取消待删计划标记');
    },
    'mon-mark-add': function (t) {
      var k = t.getAttribute('data-key');
      var p = S.monitor.plans[k]; if (!p) return;
      var txt = '';
      try { txt = window.prompt('标注一次动作（记下当前时间，之后自动看有没有重新开始消耗）\n例如：加出价 180→200 / 降ROI 2.5→2.2 / 换素材', ''); } catch (e) { txt = null; }
      if (txt == null) return;
      txt = String(txt).trim().slice(0, 80);
      if (!txt) { toast('没有填写内容，未标注'); return; }
      var nowT = Date.now();
      var mk = { id: 'm' + nowT.toString(36) + Math.random().toString(36).slice(2, 5), t: nowT, auto: false, type: 'note', label: '标注', text: txt, note: txt };
      commit(function (st) {
        var pp = st.monitor && st.monitor.plans && st.monitor.plans[k];
        if (!pp) return;
        pp.marks = (pp.marks || []).concat([mk]).sort(function (a, b) { return a.t - b.t; }).slice(-40);
        addLog(st, 'info', '标注动作', p.name || k, txt, '完整工作台手动标注；之后每次采样会对照这之后的消耗，看有没有重新开始消耗');
      }, '已标注，之后会显示这之后有没有重新开始消耗');
    },
    'mon-mark-del': function (t) {
      var k = t.getAttribute('data-key'), mid = t.getAttribute('data-mid');
      commit(function (st) {
        var pp = st.monitor && st.monitor.plans && st.monitor.plans[k];
        if (pp) pp.marks = (pp.marks || []).filter(function (mk) { return mk.id !== mid; });
      }, '已删除这条动作标注');
    },
    'mon-del-clear': function (t) {
      var k = t.getAttribute('data-key');
      commit(function (st) {
        var pp = st.monitor && st.monitor.plans && st.monitor.plans[k];
        if (pp) pp.delMats = [];
      }, '已清空这条计划的待删素材');
    },
    'mon-cfg-open': function () { ui.monCfgOpen = !ui.monCfgOpen; render(); },
    'mon-mute': function (t) {
      var k = t.getAttribute('data-key');
      var p = S.monitor.plans[k]; if (!p) return;
      var next = !p.muted;
      commit(function (st) { if (st.monitor && st.monitor.plans[k]) st.monitor.plans[k].muted = next; },
        next ? '已忽略这条的告警（仍继续采样，只是不再提醒）' : '已恢复这条的提醒');
    },
    'mon-remove': function (t) {
      var k = t.getAttribute('data-key');
      commit(function (st) { if (st.monitor && st.monitor.plans) delete st.monitor.plans[k]; }, '已移出监控（不影响任务记录）');
    },
    'mon-clear': function () {
      var n = Object.keys(S.monitor.plans || {}).length;
      if (!n) { toast('监控里还没有计划'); return; }
      if (!confirm('清空流速监控的 ' + n + ' 个计划与全部采样点？\n只清监控数据，任务记录、队列、日志都不动。')) return;
      commit(function (st) {
        st.monitor = { plans: {}, byAcc: {} };
        addLog(st, 'info', '清空监控数据', n + ' 个计划', '已清空采样与告警状态', '完整工作台「流速监控」');
      }, '已清空监控数据');
    },
    'mon-export': function () {
      var lines = ['状态,任务名称,计划ID,账户,当前流速(元/时),峰速(元/时),累计消耗,调控预算,近窗增量,说明,最后采样,创建时间,实际支付ROI,实际1小时ROI,支付ROI目标,1小时ROI目标,待删计划'];
      wbMonAll().forEach(function (p) {
        lines.push([p.muted ? '已忽略' : (p.replacedBy ? '已重建' : Core.monitorStatusLabel(p.st)), p.name || '', p.id || '', displayName(p.accountKey, p.accountName),
          Core.monitorSpeedText(p.speed || 0), Core.monitorSpeedText(p.peak || 0), p.lastCost || 0, p.budget || '', p.lastDelta || 0, p.note || '',
          p.lastAt ? new Date(p.lastAt).toLocaleString() : '', p.bornAt ? new Date(p.bornAt).toLocaleString() : '',
          p.actRoi == null ? '' : Core.monitorRoiText(p.actRoi), p.actRoi1h == null ? '' : Core.monitorRoiText(p.actRoi1h),
          p.lastRoi == null ? '' : Core.monitorRoiText(p.lastRoi), p.lastRoi1h == null ? '' : Core.monitorRoiText(p.lastRoi1h), p.delPlan ? '待删' : '']
          .map(function (v) { return '"' + String(v).replace(/"/g, '""') + '"'; }).join(','));
      });
      download('追投助手流速监控_' + stamp() + '.csv', '\ufeff' + lines.join('\n'), 'text/csv;charset=utf-8');
      toast('监控 CSV 已开始下载');
    },
    // 重建 = 把对应任务记录加进“控成本”追投队列（账号取计划自己的账户），执行仍回千川页面小面板，提交永远由人点
    'mon-rebuild': function (t) {
      var k = t.getAttribute('data-key');
      var p = S.monitor.plans[k];
      if (!p) { toast('这个计划已不在监控里'); return; }
      var ak = p.accountKey || 'unknown';
      function nk(s) { return String(s || '').replace(/\s+/g, ' ').trim().toLowerCase(); }
      var rid = p.recId && S.records[p.recId] ? p.recId : '';
      if (!rid) {
        var hit = allRecords().filter(function (r) { return (r.accountKey || 'unknown') === ak && nk(r.name) === nk(p.name); })[0];
        rid = hit ? hit.id : '';
      }
      var rec = rid ? S.records[rid] : null;
      if (!rec) { toast('没找到同名的任务记录，没法自动加入队列；可到「任务记录」里手动挑一条加入', 4400); return; }
      if (!(rec.materialIds || []).length) { toast('「' + (rec.name || rid) + '」还没有素材ID：先在千川列表页采集 / 补读素材ID 再加入队列', 4800); return; }
      var omitSet = {}, omit = [];
      (p.delMats || []).forEach(function (id) { id = String(id || ''); if (id && !omitSet[id]) { omitSet[id] = 1; omit.push(id); } });
      var leftIds = (rec.materialIds || []).map(String).filter(function (id) { return !omitSet[id]; });
      if (!leftIds.length && omit.length) { toast('「' + (rec.name || rid) + '」的素材全部标成待删了：重建没有可用的素材，请先去小面板监控页取消一部分待删', 4800); return; }
      var dup = (S.queue || []).filter(function (q) { return q.recordId === rid && q.mode === 'cost' && (q.status === 'pending' || q.status === 'filled'); })[0];
      if (dup) { toast('队列里已有这条（控成本）且未结束，没有重复加', 3600); return; }
      commit(function (st) {
        st.queue.push({ id: 'q' + rid + '_' + Date.now(), recordId: rid, name: rec.name || rid, mode: 'cost', optimize: 'auto',
          status: 'pending', accountKey: rec.accountKey || 'unknown', accountName: rec.accountName || '', accountId: rec.accountId || '',
          addedAt: Date.now(), filledAt: 0, values: null, omitMats: omit, note: '流速异常重建' + (omit.length ? '（已排除待删素材 ' + omit.length + ' 个）' : '') });
        var pp = st.monitor && st.monitor.plans && st.monitor.plans[k];
        if (pp) pp.rebuiltAt = Date.now();
        addLog(st, 'warn', '流速异常 → 加入追投队列', p.name || k, '原因：' + (p.note || Core.monitorStatusLabel(p.st)) + ' · 控成本 · 队列第 ' + st.queue.length + ' 条' + (omit.length ? ' · 已排除待删素材 ' + omit.length + ' 个' : ''),
          '完整工作台「流速监控」点重建' + (omit.length ? '（不带上待删素材）' : '') + '；仍需回千川页面小面板点开始并逐条核对提交，扩展不点提交');
      }, '已把「' + (rec.name || rid) + '」加入追投队列（控成本' + (omit.length ? '，已排除待删素材 ' + omit.length + ' 个' : '') + '）；回千川页面小面板「追投」页点开始');
    },
    'export-all': function () { download('追投助手数据_' + stamp() + '.json', JSON.stringify(exportPayload(), null, 2), 'application/json'); toast('全部数据已导出'); },
    'export-records': function () {
      download('追投助手长期记录_' + stamp() + '.json', JSON.stringify({ exportedAt: new Date().toISOString(), manualGroups: S.manualGroups, records: allRecords() }, null, 2), 'application/json');
      commit(function (st) { addLog(st, 'info', '导出长期记录', 'JSON', S.order.length + ' 条任务 / ' + (S.manualGroups || []).length + ' 个手动分组', '完整工作台导出'); }, '长期记录 JSON 已开始下载');
    },
    'dash-toggle': function (t) { var k = t.getAttribute('data-key'); ui.dashExpand = ui.dashExpand === k ? '' : k; render(); },
    'dash-to-records': function (t) { ui.recAccount = t.getAttribute('data-key') || 'all'; ui.recGroup = 'all'; ui.recKw = ''; ui.tab = 'records'; render(); window.scrollTo(0, 0); },
    'dash-clear': function (t) {
      var k = t.getAttribute('data-key');
      var list = allRecords().filter(function (r) { return (r.accountKey || 'unknown') === k; });
      if (!list.length) { toast('这个账户没有记录'); return; }
      var part = Core.partitionProtected(list);
      var keepN = part.kept.length;
      if (!part.removable.length) { toast('「' + accLabel(k) + '」的 ' + keepN + ' 条记录都已开启保护，没有清空；要清空请先解除保护', 4000); return; }
      if (!confirm('清空账户「' + accLabel(k) + '」的 ' + part.removable.length + ' 条任务记录？' +
        (keepN ? '\n另有 ' + keepN + ' 条已开启保护（含手动分组里的），会保留不动。' : '') +
        '\n只删本机记录，千川页面上的计划不受影响；下次采集会重新收集。')) return;
      commit(function (st) {
        var all = st.order.map(function (id) { return st.records[id]; }).filter(function (r) { return r && (r.accountKey || 'unknown') === k; });
        var p = Core.partitionProtected(all);
        var ids = p.removable.map(function (r) { return r.id; });
        var keep = p.kept.length;
        ids.forEach(function (id) { delete st.records[id]; });
        st.order = st.order.filter(function (id) { return ids.indexOf(id) === -1; });
        st.selectedPlanIds = (st.selectedPlanIds || []).filter(function (id) { return ids.indexOf(id) === -1; });
        st.queue = (st.queue || []).filter(function (q) { return ids.indexOf(q.recordId) === -1; });
        if (st.accountState && !keep) delete st.accountState[k];
        addLog(st, 'warn', '清空账户采集', accLabel(k), '已清空 ' + ids.length + ' 条任务' + (keep ? '；受保护保留 ' + keep + ' 条' : ''), '完整工作台按账户清空；' + (keep ? '已开启保护的记录不参与清空；' : '') + '其他账户数据不动');
      }, '已清空该账户 ' + part.removable.length + ' 条本机记录' + (keepN ? '（' + keepN + ' 条受保护保留）' : ''));
    },
    'rec-protect': function (t) {
      var id = t.getAttribute('data-id'), rec = S.records[id];
      if (!rec) return;
      var next = !rec.protected;
      commit(function (st) {
        var r = st.records[id]; if (!r) return;
        r.protected = next;
        addLog(st, next ? 'info' : 'warn', next ? '开启记录保护' : '关闭记录保护', r.name || id,
          next ? '已保护（清空账户时不会删除）' : ('已解除保护' + (r.manualGroup ? '（仍在手动分组「' + r.manualGroup + '」里）' : '')), '完整工作台操作');
      }, next ? '已开启保护：清空账户时这条记录会保留' : ('已解除保护' + (rec.manualGroup ? '（它在手动分组「' + rec.manualGroup + '」里，清空账户时会被一起清掉）' : '')));
    },
    'rec-toggle': function (t) { var id = t.getAttribute('data-id'); ui.expandRec = ui.expandRec === id ? '' : id; render(); },
    'rec-edit': function (t) { var id = t.getAttribute('data-id'); ui.recEdit = ui.recEdit === id ? '' : id; render(); },
    'rec-delete': function (t) {
      var id = t.getAttribute('data-id'), rec = S.records[id];
      if (!rec) return;
      if (rec.protected) { toast('「' + (rec.name || id) + '」已开启保护，不会被删掉；要删除请先点「解除保护」', 3800); return; }
      if (!confirm('删除任务记录「' + (rec.name || id) + '」？\n删除后下次采集会把它当作新任务重新收集。')) return;
      commit(function (st) {
        delete st.records[id];
        st.order = st.order.filter(function (x) { return x !== id; });
        st.selectedPlanIds = (st.selectedPlanIds || []).filter(function (x) { return x !== id; });
        st.queue = (st.queue || []).filter(function (q) { return q.recordId !== id || q.status === 'filling'; });
        if (st.lastInvestPlanId === id) st.lastInvestPlanId = '';
        addLog(st, 'warn', '删除任务记录', rec.name || id, '已删除（下次采集可重新收集）', '完整工作台操作');
      }, '已删除记录');
    },
    'rec-save': function (t) {
      var id = t.getAttribute('data-id');
      var box = document.querySelector('[data-rec-edit="' + id + '"]');
      if (!box) return;
      var inputs = Array.prototype.slice.call(box.querySelectorAll('input[data-rec-field]'));
      var vals = {}, errs = [];
      inputs.forEach(function (inp) {
        var key = inp.getAttribute('data-rec-field'), raw = String(inp.value || '').trim();
        if (key === 'name') { vals.name = raw; return; }
        if (raw === '') { vals[key] = null; return; }
        var c = num(raw);
        if (!c) { errs.push(key + '=' + raw); return; }
        vals[key] = c;
      });
      if (errs.length) { toast('这些不是有效数字：' + errs.join('、') + '；请改成数字（如 300 / 2.5）', 4200); return; }
      if (!vals.name) { toast('任务名不能为空'); return; }
      commit(function (st) {
        var rec = st.records[id]; if (!rec) return;
        if (!rec.fields) rec.fields = {};
        var old = rec.name;
        rec.name = vals.name;
        ['budget', 'roi', 'roi1h', 'bid', 'duration'].forEach(function (k) {
          if (vals[k] === null) delete rec.fields[k];
          else if (vals[k] !== undefined) rec.fields[k] = vals[k];
        });
        addLog(st, 'info', '编辑任务名 / 预设数值', rec.name, '已保存：任务名=' + rec.name + ' 预算=' + (rec.fields.budget || '-') + ' ROI=' + (rec.fields.roi || '-') + ' 出价=' + (rec.fields.bid || '-'),
          '只改本机记录快照，未改动千川页面' + (old !== rec.name ? '；任务名由「' + old + '」改为「' + rec.name + '」' : ''));
      }, '已保存（只改本机记录）');
      ui.recEdit = '';
    },
    'rec-budget300': function (t) {
      var id = t.getAttribute('data-id');
      commit(function (st) {
        var rec = st.records[id]; if (!rec) return;
        if (!rec.fields) rec.fields = {};
        rec.fields.budget = '300';
        addLog(st, 'info', '编辑预设数值', rec.name || id, '预算设为 300', '完整工作台一键设置，只改本机记录');
      }, '预算已设为 300');
    },
    'rec-clear-filter': function () { ui.recAccount = 'all'; ui.recGroup = 'all'; ui.recKw = ''; render(); },
    'group-add': function () {
      var inp = document.getElementById('new-group');
      var name = inp ? String(inp.value || '').trim() : '';
      if (!name) { toast('请输入分组名'); return; }
      if (name === 'all' || name === 'none') { toast('「' + name + '」是保留名，换个名字吧'); return; }
      commit(function (st) {
        if ((st.manualGroups || []).indexOf(name) === -1) st.manualGroups.push(name);
        addLog(st, 'info', '新建手动分组', name, '共 ' + st.manualGroups.length + ' 个手动分组', '完整工作台');
      }, '已新建分组「' + name + '」');
      ui.recGroup = name;
    },
    'group-rename': function (t) {
      var cur = t.getAttribute('data-g');
      var next = prompt('把手动分组「' + cur + '」重命名为：', cur);
      if (next == null) return;
      next = String(next).trim();
      if (!next || next === cur) return;
      if (next === 'all' || next === 'none' || (S.manualGroups || []).indexOf(next) !== -1) { toast('分组名重复或是保留名'); return; }
      commit(function (st) {
        var i = (st.manualGroups || []).indexOf(cur); if (i === -1) return;
        st.manualGroups[i] = next;
        var n = 0;
        Object.keys(st.records).forEach(function (id) { if (st.records[id] && st.records[id].manualGroup === cur) { st.records[id].manualGroup = next; n++; } });
        addLog(st, 'info', '重命名手动分组', cur + ' → ' + next, '组内任务 ' + n + ' 条', '完整工作台');
      }, '已重命名');
      ui.recGroup = next;
    },
    'group-remove': function (t) {
      var cur = t.getAttribute('data-g');
      if (!confirm('删除手动分组「' + cur + '」？组里的任务会回到「未分组」，不会删任务。')) return;
      commit(function (st) {
        var n = 0;
        Object.keys(st.records).forEach(function (id) { if (st.records[id] && st.records[id].manualGroup === cur) { st.records[id].manualGroup = ''; n++; } });
        st.manualGroups = (st.manualGroups || []).filter(function (g) { return g !== cur; });
        addLog(st, 'warn', '删除手动分组', cur, '任务移回未分组 ' + n + ' 条', '完整工作台');
      }, '已删除分组');
      ui.recGroup = 'all';
    },
    'search-mode': function (t) { ui.searchMode = t.getAttribute('data-mode') === 'all' ? 'all' : 'any'; render(); },
    'search-run': function () {
      var ta = document.getElementById('search-q');
      if (ta) ui.searchQuery = String(ta.value || '');
      ui.searchResult = Core.searchMaterialRecords(allRecords(), ui.searchQuery, {
        accountKey: ui.searchAccount, manualGroup: ui.searchGroup, match: ui.searchMode
      });
      render();
    },
    'search-clear': function () { ui.searchQuery = ''; ui.searchResult = null; render(); },
    'search-copy': function (t) {
      var tok = t.getAttribute('data-token') || '';
      var one = (Core.searchMaterialRecords(allRecords(), tok, { accountKey: ui.searchAccount, manualGroup: ui.searchGroup }).results || [])[0];
      if (!one || !one.count) { toast('没有命中任务可复制'); return; }
      copyText(one.hits.map(function (r) { return r.name || r.id; }).join('\n'));
      toast('已复制 ' + one.count + ' 条命中任务名');
    },
    'search-export': function () {
      if (!ui.searchResult || !ui.searchResult.tokens.length) { toast('先搜一下再导出'); return; }
      var lines = ['素材ID,匹配方式,任务名称,账户,手动分组,素材数'];
      ui.searchResult.results.forEach(function (one) {
        one.hits.forEach(function (r) {
          lines.push([one.id, ui.searchMode === 'all' ? '交集' : '分别命中', r.name || r.id, accLabel(r.accountKey || 'unknown'), r.manualGroup || '', (r.materialIds || []).length]
            .map(function (v) { return '"' + String(v).replace(/"/g, '""') + '"'; }).join(','));
        });
      });
      download('追投助手素材搜索_' + stamp() + '.csv', '\ufeff' + lines.join('\n'), 'text/csv;charset=utf-8');
      toast('搜索结果 CSV 已开始下载');
    },
    'queue-add': function (t) {
      var sel = document.getElementById('queue-rec');
      var id = sel && sel.value;
      if (!id || !S.records[id]) { toast('先挑一条任务'); return; }
      var mode = t.getAttribute('data-mode') === 'volume' ? 'volume' : 'cost';
      var rec = S.records[id];
      var ak = queueAccountKey();
      // 账号分类下的硬校验：只允许把当前账号的任务加进队列，防止下拉重绘竞态串账号
      if (ak !== 'all' && (rec.accountKey || 'unknown') !== ak) { toast('这条任务不属于当前账号，请先在「账号分类」切换', 3600); return; }
      commit(function (st) {
        var dup = (st.queue || []).filter(function (q) { return q.recordId === id && q.mode === mode && (q.status === 'pending' || q.status === 'filled'); })[0];
        if (dup) return;
        st.queue.push({ id: 'q' + id + '_' + Date.now(), recordId: id, name: rec.name || id, mode: mode, optimize: 'auto',
          status: 'pending', accountKey: rec.accountKey || 'unknown', accountName: rec.accountName || '', accountId: rec.accountId || '',
          addedAt: Date.now(), filledAt: 0, values: null, note: '' });
        addLog(st, 'info', '加入追投队列', rec.name || id, (mode === 'volume' ? '放量' : '控成本') + ' · 队列第 ' + st.queue.length + ' 条', '完整工作台手动加入；账号分类=' + accLabel(ak === 'all' ? (rec.accountKey || 'unknown') : ak) + '；执行请回千川页面小面板');
      }, '已加入队列（回千川页面点「开始」执行）');
    },
    // 一次把当前账号的全部任务排进队列（跳过已在队列且未结束的），仍然只涉及一个账号
    'queue-add-account': function (t) {
      var ak = queueAccountKey();
      if (ak === 'all') { toast('先在「账号分类」里选一个账号'); return; }
      var recs = queueRecords();
      if (!recs.length) { toast('这个账号还没有采集到任务'); return; }
      var mode = t.getAttribute('data-mode') === 'volume' ? 'volume' : 'cost';
      var label = accLabel(ak);
      if (!confirm('把「' + label + '」的 ' + recs.length + ' 条任务按' + (mode === 'volume' ? '放量' : '控成本') + '加入队列？\n已在队列里且未结束的会自动跳过，其他账号不受影响。')) return;
      commit(function (st) {
        var n = 0;
        recs.forEach(function (rec) {
          var id = rec.id;
          var dup = (st.queue || []).filter(function (q) { return q.recordId === id && q.mode === mode && (q.status === 'pending' || q.status === 'filled'); })[0];
          if (dup) return;
          st.queue.push({ id: 'q' + id + '_' + Date.now() + '_' + n, recordId: id, name: rec.name || id, mode: mode, optimize: 'auto',
            status: 'pending', accountKey: rec.accountKey || 'unknown', accountName: rec.accountName || '', accountId: rec.accountId || '',
            addedAt: Date.now(), filledAt: 0, values: null, note: '' });
          n++;
        });
        addLog(st, 'info', '批量加入追投队列', label, (mode === 'volume' ? '放量' : '控成本') + ' · 新增 ' + n + ' 条', '完整工作台按账号分类批量加入；执行请回千川页面小面板');
      }, '已把「' + label + '」的任务加入队列');
    },
    'queue-remove': function (t) {
      var id = t.getAttribute('data-id');
      commit(function (st) { st.queue = (st.queue || []).filter(function (q) { return q.id !== id; }); }, '已从队列移除');
    },
    'queue-retry': function (t) {
      var id = t.getAttribute('data-id');
      commit(function (st) {
        (st.queue || []).forEach(function (q) { if (q.id === id) { q.status = 'pending'; q.note = ''; } });
      }, '已重新排队');
    },
    'queue-clear-done': function () {
      var ak = queueAccountKey(), label = ak === 'all' ? '已结束/失败项' : accLabel(ak) + ' 的已结束/失败项';
      commit(function (st) {
        var before = (st.queue || []).length;
        st.queue = (st.queue || []).filter(function (q) {
          if (ak !== 'all' && (q.accountKey || 'unknown') !== ak) return true; // 其他账号的队列不受影响
          return q.status === 'pending' || q.status === 'filled' || q.status === 'filling';
        });
        addLog(st, 'info', '清理追投队列', label, '清理 ' + (before - st.queue.length) + ' 条', '完整工作台按账号分类清理');
      }, ak === 'all' ? '已清理已结束/失败项' : '已清理本账号已结束/失败项');
    },
    'logs-csv': function () { if (!S.logs.length) { toast('暂无日志'); return; } download('追投助手日志_' + stamp() + '.csv', Core.logsToCSV(S.logs), 'text/csv;charset=utf-8'); toast('CSV 已开始下载'); },
    'logs-json': function () { if (!S.logs.length) { toast('暂无日志'); return; } download('追投助手日志_' + stamp() + '.json', JSON.stringify({ exportedAt: new Date().toISOString(), logs: S.logs }, null, 2), 'application/json'); toast('JSON 已开始下载'); },
    'logs-copy': function () {
      if (!S.logs.length) { toast('暂无日志'); return; }
      copyText(S.logs.map(function (l) { return l.ts + ' [' + l.level + '] ' + l.action + ' · ' + l.target + ' · ' + l.result + (l.detail ? '｜' + l.detail : ''); }).join('\n'));
      toast('日志已复制');
    },
    'logs-clear': function () {
      if (!S.logs.length) { toast('暂无日志'); return; }
      if (!confirm('清空全部操作日志？建议先导出留底。')) return;
      commit(function (st) { st.logs = []; }, '日志已清空');
    },
    'tab-up': function (t) { moveTab(t.getAttribute('data-id'), -1); },
    'tab-down': function (t) { moveTab(t.getAttribute('data-id'), 1); },
    'calib-clear': function (t) {
      var m = t.getAttribute('data-mode');
      commit(function (st) { if (st.settings.fieldCalib) delete st.settings.fieldCalib[m]; }, '已清除该模式校准');
    },
    'set-template': function () {
      var v = String((document.getElementById('set-template') || {}).value || '').trim();
      if (!v) { toast('模板不能为空'); return; }
      commit(function (st) { st.settings.taskNameTemplate = v; }, '任务名模板已保存');
    },
    'set-maxlogs': function () {
      var v = parseInt(String((document.getElementById('set-maxlogs') || {}).value || ''), 10);
      if (!v || v < 50 || v > 5000) { toast('请输入 50–5000 之间的数字'); return; }
      commit(function (st) { st.settings.maxLogs = v; }, '日志上限已保存');
    },
    'import-preview': function () {
      var ta = backdrop();
      ui.backupText = ta ? String(ta.value || '') : '';
      try {
        var d = parseBackup(ui.backupText);
        var accs = {};
        d.order.forEach(function (id) { var r = d.records[id]; if (r) accs[r.accountKey || 'unknown'] = 1; });
        ui.importPreview = d.order.length + ' 条任务、' + Object.keys(accs).length + ' 个账户、' + d.logs.length + ' 条日志、' + d.queue.length + ' 条队列、' + d.manualGroups.length + ' 个手动分组。确认无误后选「合并导入」或「覆盖导入」。';
      } catch (e) { ui.importPreview = '读不出来：' + (e && e.message ? e.message : e); }
      render();
    },
    'import-merge': function () { doImport(false); },
    'import-replace': function () { doImport(true); },
    'reset-all': function () {
      var protN = allRecords().filter(function (r) { return r.protected; }).length;
      if (!confirm('清空全部设置与数据？\n任务记录、队列、日志、分组、账户简称都会清掉，建议先「导出全部数据」。')) return;
      if (!confirm('再确认一次：真的要清空吗？此操作不能撤销。' + (protN ? '\n注意：其中 ' + protN + ' 条记录已开启保护，会连同受保护记录一起清除。' : ''))) return;
      chrome.storage.local.get(STORE_KEY, function (res) {
        var st = normalize(res && res[STORE_KEY]);
        var rev = (st.rev || 0) + 1;
        var fresh = normalize(null); fresh.rev = rev;
        var p = {}; p[STORE_KEY] = fresh;
        chrome.storage.local.set(p, function () {
          localRev = rev; S = fresh; ui.lastSync = nowLabel();
          ui.dashExpand = ''; ui.recEdit = ''; ui.expandRec = ''; ui.importPreview = null;
          render(); toast('已清空全部数据');
        });
      });
    }
  };

  function moveTab(id, delta) {
    commit(function (st) {
      var ord = (st.settings.tabOrder || []).slice();
      PANEL_TABS.forEach(function (t) { if (ord.indexOf(t[0]) === -1) ord.push(t[0]); });
      var i = ord.indexOf(id), to = i + delta;
      if (i < 0 || to < 0 || to >= ord.length) return;
      var tmp = ord[i]; ord[i] = ord[to]; ord[to] = tmp;
      st.settings.tabOrder = ord;
    }, '页签顺序已保存');
  }

  function doImport(replace) {
    var ta = backdrop();
    ui.backupText = ta ? String(ta.value || '') : ui.backupText;
    var d;
    try { d = parseBackup(ui.backupText); } catch (e) { toast('导入失败：' + (e && e.message ? e.message : e), 4200); return; }
    if (replace && !confirm('覆盖导入会用备份文件替换现有的全部任务、队列、日志和设置。确定吗？')) return;
    commit(function (st) {
      if (replace) {
        st.records = d.records; st.order = d.order; st.manualGroups = d.manualGroups;
        st.queue = d.queue; st.logs = d.logs; st.accountState = d.accountState;
        st.activeAccountKey = d.activeAccountKey;
        st.settings = Object.assign({}, DEFAULT_SETTINGS, d.settings);
        st.settings.monitor = (Core && Core.monitorConfig) ? Core.monitorConfig(d.settings && d.settings.monitor) : Object.assign({}, DEFAULT_SETTINGS.monitor);
        st.monitor = d.monitor ? normalizeMonitor(d.monitor) : { plans: {}, byAcc: {} };
        st.selectedPlanIds = []; st.currentGroupKey = null; st.lastInvestPlanId = '';
        st.lastScan = null; st.materialAudit = null;
      } else {
        var added = 0;
        d.order.forEach(function (id) {
          if (!st.records[id]) { st.records[id] = d.records[id]; st.order.push(id); added++; }
        });
        (d.manualGroups || []).forEach(function (g) { if ((st.manualGroups || []).indexOf(g) === -1) st.manualGroups.push(g); });
        var have = {}; (st.queue || []).forEach(function (q) { have[q.id] = 1; });
        (d.queue || []).forEach(function (q) { if (!have[q.id]) st.queue.push(q); });
        st.order = st.order.filter(function (id, i, a) { return a.indexOf(id) === i && !!st.records[id]; });
        addLog(st, 'ok', replace ? '覆盖导入数据' : '合并导入数据', '备份文件',
          replace ? ('已用备份替换：' + d.order.length + ' 条任务') : ('新增 ' + added + ' 条任务，本机共 ' + st.order.length + ' 条'),
          '完整工作台导入；本地数据只存在浏览器里');
        return;
      }
      addLog(st, 'ok', '覆盖导入数据', '备份文件', '已用备份替换：' + d.order.length + ' 条任务', '完整工作台导入');
    }, replace ? '已用备份覆盖现有数据' : '合并导入完成');
    ui.importPreview = null;
  }

  /* ------------------------------ 事件 ------------------------------ */
  function onClick(ev) {
    var t = ev.target.closest('[data-act]');
    if (!t) return;
    var act = t.getAttribute('data-act');
    // 输入框 / 下拉 / textarea 的 data-act 交给 change / input，点击不触发动作
    if (['filter', 'rec-kw', 'search-q', 'log-kw', 'import-text', 'acc-alias', 'acc-color', 'rec-group', 'set', 'tab-show', 'log-level', 'theme-custom', 'theme-hex', 'mon-cfg', 'mon-del-plan'].indexOf(act) !== -1) return;
    var fn = ACTIONS[act];
    if (fn) { ev.preventDefault(); fn(t); }
  }
  function onChange(ev) {
    var t = ev.target, act = t.getAttribute('data-act') || t.id, v = t.value;
    if (act === 'mon-del-plan') {
      var dk = t.getAttribute('data-key') || '';
      var flag = !!t.checked;
      commit(function (st) {
        var pp = st.monitor && st.monitor.plans && st.monitor.plans[dk];
        if (!pp) return;
        pp.delPlan = flag;
        addLog(st, 'info', flag ? '标记待删计划' : '取消待删计划', pp.name || pp.id || dk, flag ? '已标为待删计划' : '已取消待删标记', '完整工作台标记；回千川页面小面板「监控」点「按待删计划勾选当前页」，删除由你自己点');
      }, flag ? '已标为待删计划' : '已取消待删标记');
      return;
    }
    if (act === 'theme-custom') {
      var cc = (Core && Core.normHex) ? Core.normHex(v) : '';
      if (cc) commit(function (st) { st.settings.theme.accent = cc; }, '主题色已切换');
      return;
    }
    if (act === 'theme-hex') {
      var hx = (Core && Core.normHex) ? Core.normHex(v) : '';
      if (!hx) { toast('色值格式不对，用 #RRGGBB，例如 #10b981', 3000); render(); return; }
      commit(function (st) { st.settings.theme.accent = hx; }, '主题色已切换');
      return;
    }
    if (act === 'mon-cfg') {
      var mk = t.getAttribute('data-key') || '', mv = parseFloat(v);
      if (!isFinite(mv)) { toast('请输入数字（如 60）'); render(); return; }
      var raw = Object.assign({}, wbMonCfg());
      raw[mk] = (mk === 'slowRatio' || mk === 'recoverRatio') ? (mv / 100) : mv;
      var nextCfg = Core.monitorConfig(raw);
      commit(function (st) {
        st.settings.monitor = nextCfg;
        // 按新规则把已有计划重算一遍（不触发新提醒；不带上次状态，避免恢复阈值迟滞卡住新规则）
        var nowT = Date.now();
        Object.keys((st.monitor && st.monitor.plans) || {}).forEach(function (k2) {
          var p = st.monitor.plans[k2];
          var j = Core.monitorJudge({ pts: p.pts, bornAt: p.bornAt, budget: p.budget, statusText: p.statusText, prevSt: '' }, nextCfg, nowT);
          p.st = j.st; p.note = j.note; p.speed = j.speed; p.peak = j.peak; p.lastDelta = j.delta; p.showSpeed = j.showSpeed;
        });
        addLog(st, 'info', '调整监控规则', mk, JSON.stringify(nextCfg), '完整工作台「流速监控」；只影响本机流速判定阈值');
      }, '监控规则已更新，已按新规则重算');
      return;
    }
    if (act === 'filter') {
      if (t.id === 'rec-account') ui.recAccount = v;
      else if (t.id === 'rec-group') ui.recGroup = v;
      else if (t.id === 'search-account') ui.searchAccount = v;
      else if (t.id === 'search-group') ui.searchGroup = v;
      else if (t.id === 'queue-account') ui.queueAccount = v;
      else if (t.id === 'mon-account') ui.monAccount = v;
      render(); return;
    }
    if (act === 'log-level') { ui.logLevel = v; render(); return; }
    if (act === 'rec-group') {
      var id = t.getAttribute('data-id');
      var ng = v || '';
      var curRec = S.records[id];
      var autoProt = !!(ng && curRec && !curRec.protected);
      commit(function (st) {
        if (!st.records[id]) return;
        st.records[id].manualGroup = ng;
        // 分组素材默认开启保护
        if (ng && !st.records[id].protected) st.records[id].protected = true;
      }, autoProt ? '分组已更新（分组素材默认开启保护）' : '分组已更新');
      return;
    }
    if (act === 'set') {
      var key = t.getAttribute('data-key'), checked = !!t.checked;
      commit(function (st) { st.settings[key] = checked; }, '设置已保存'); return;
    }
    if (act === 'set-uimode') {
      var um = t.getAttribute('data-mode');
      commit(function (st) { st.settings.uiMode = um; }, um === 'expert' ? '已切到老手版（精简）' : '已切到小白版（带注释）'); return;
    }
    if (act === 'tab-show') {
      var tid = t.getAttribute('data-id'), show = !!t.checked;
      commit(function (st) { st.settings.tabHidden[tid] = !show; }, show ? '已显示到小面板' : '已从小面板收起（工作台仍可看）'); return;
    }
    if (act === 'acc-alias') {
      var k = t.getAttribute('data-key'), alias = String(v || '').trim();
      commit(function (st) {
        st.settings.accountProfiles[k] = st.settings.accountProfiles[k] || {};
        if (alias) st.settings.accountProfiles[k].alias = alias;
        else delete st.settings.accountProfiles[k].alias;
      }, '账户简称已保存'); return;
    }
    if (act === 'acc-color') {
      var ck = t.getAttribute('data-key'), color = String(v || '');
      commit(function (st) {
        st.settings.accountProfiles[ck] = st.settings.accountProfiles[ck] || {};
        st.settings.accountProfiles[ck].color = color;
      }, '账户颜色已保存'); return;
    }
  }
  function onInput(ev) {
    var t = ev.target, act = t.getAttribute('data-act') || '';
    if (act === 'rec-kw') {
      ui.recKw = t.value;
      // 防抖重绘列表，并把光标还回输入框，不打断打字
      clearTimeout(kwTimer);
      kwTimer = setTimeout(function () {
        render();
        var again = document.getElementById('rec-kw');
        if (again) { again.focus(); try { again.setSelectionRange(again.value.length, again.value.length); } catch (e) {} }
      }, 280);
      return;
    }
    if (act === 'log-kw') {
      ui.logKw = t.value;
      clearTimeout(logKwTimer);
      logKwTimer = setTimeout(function () {
        render();
        var again = document.getElementById('log-kw');
        if (again) { again.focus(); try { again.setSelectionRange(again.value.length, again.value.length); } catch (e) {} }
      }, 280);
      return;
    }
    if (act === 'search-q') { ui.searchQuery = t.value; return; }
    if (act === 'import-text') { ui.backupText = t.value; return; }
  }
  function onKey(ev) {
    if (ev.key === 'Enter' && (ev.target.id === 'rec-kw' || ev.target.id === 'log-kw')) { render(); }
    if (ev.key === 'Enter' && ev.target.id === 'new-group') { ACTIONS['group-add'](ev.target); }
  }
  function onFile(ev) {
    var f = ev.target.files && ev.target.files[0];
    if (!f) return;
    var reader = new FileReader();
    reader.onload = function () {
      ui.backupText = String(reader.result || '');
      var ta = backdrop(); if (ta) ta.value = ui.backupText;
      try {
        var d = parseBackup(ui.backupText);
        ui.importPreview = '已读入文件「' + f.name + '」：' + d.order.length + ' 条任务、' + d.logs.length + ' 条日志。确认后选「合并导入」或「覆盖导入」。';
      } catch (e) { ui.importPreview = '文件读不出来：' + (e && e.message ? e.message : e); }
      render();
    };
    reader.readAsText(f);
  }

  document.addEventListener('click', onClick);
  document.addEventListener('change', onChange);
  document.addEventListener('input', onInput);
  document.addEventListener('keydown', onKey);
  document.addEventListener('change', function (ev) { if (ev.target && ev.target.id === 'import-file') onFile(ev); });
  try {
    if (window.matchMedia) {
      mqDark = window.matchMedia('(prefers-color-scheme: dark)');
      var onMq = function () { if (S && currentTheme().mode === 'auto') { applyTheme(); render(); } };
      if (mqDark.addEventListener) mqDark.addEventListener('change', onMq);
      else if (mqDark.addListener) mqDark.addListener(onMq);
    }
  } catch (e) {}

  try {
    chrome.storage.onChanged.addListener(function (changes, area) {
      if (area !== 'local' || !changes[STORE_KEY]) return;
      var nv = changes[STORE_KEY].newValue;
      if (!nv || nv.rev == null || nv.rev <= localRev) return;
      localRev = nv.rev;
      S = normalize(nv);
      ui.lastSync = nowLabel();
      // 小面板的流速监控每分钟会写一次采样：如果这里正开着可搜索下拉，等下拉收起再重绘，别把它关掉
      if (SS && document.querySelector('.qfx-pop.open')) {
        if (!deferTimer) {
          deferTimer = setInterval(function () {
            if (document.querySelector('.qfx-pop.open')) return;
            clearInterval(deferTimer); deferTimer = null;
            render();
          }, 1200);
        }
        return;
      }
      render();
    });
  } catch (e) {}

  load();
})();
