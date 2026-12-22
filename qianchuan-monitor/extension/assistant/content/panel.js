/*
 * 千川追投批量助手 - 面板 UI 与状态管理（v1.2 精简版）
 *
 * 只做一件事：帮你把“指定的组合（选中的计划/追投任务）”所对应的素材，在创建组页 / 关闭素材页
 * 按素材ID把左侧复选框打上勾；其余预算、出价、ROI、提交等全部由你在千川页面自己操作。
 *
 * 设计原则：
 *  1) 所有采集、读取素材浮层、勾选都由你点击触发；
 *  2) 勾选只增不减：只勾选匹配素材ID且未勾选的行，不取消已勾选的，不点“下一步 / 提交 / 发布”；
 *  3) 不保存、不预填任何出价 / ROI / 预算等表单字段。
 */
(function (root) {
  'use strict';

  var Core = root.QFCore;
  var Dom = root.QFDom;
  var STORE_KEY = 'qf_state_v1';

  var TAB_DEFS = [
    ['capture', '采集'], ['material', '追投'], ['search', '素材搜索'], ['records', '任务记录'], ['monitor', '监控'],
    ['dashboard', '账户看板'], ['logs', '日志'], ['settings', '设置']
  ];
  var DEFAULT_TAB_HIDDEN = { dashboard: true, logs: true, settings: true }; // 小面板默认只显示 采集/追投/素材搜索/任务记录/监控

  var DEFAULT_SETTINGS = {
    groupMode: 'auto',        // auto | header | prefix | single
    autoReadMaterials: true,  // 采集列表后，逐行悬停素材列展开浮层读取素材ID（约每行 0.5–1.5 秒）
    autoUncheckExtras: true,  // 按素材ID勾选 / 追投前自动勾选时，先取消页面上已勾选但不属于本次目标的素材
    headerOverrides: {},      // { key: '额外关键词,逗号分隔' }
    taskNameTemplate: '{plan}', // 追投任务名称模板：默认直接照抄来源计划名（与复刻任务同名）
    fieldCalib: {},           // 字段校准：{ volume|cost: { budget/roi/bid/duration/taskName: {placeholder,aria,label,name,index,total} } }
    accountProfiles: {},      // 账户简称 / 颜色：{ accountKey: { alias, color } }
    queueAutoNext: false,     // 追投队列：弹窗关闭后是否自动准备下一条（默认关：每条需你确认已提交）
    tabOrder: ['capture', 'material', 'search', 'records', 'monitor', 'dashboard', 'logs', 'settings'],
    tabHidden: Object.assign({}, DEFAULT_TAB_HIDDEN),
    maxLogs: 500,
    uiMode: 'expert',        // 'expert' 老手版（隐藏说明性注释，界面精简）| 'beginner' 小白版（保留注释）
    theme: { accent: '#2563eb', mode: 'light' }, // 主题色任意 hex；深浅模式 light | dark | auto（跟随系统）
    monitor: { enabled: true, intervalSec: 300, windowMin: 5, slowRatio: 0.3, deadMin: 10, graceMin: 20, keepMin: 180, cooldownMin: 30, recoverRatio: 0.45, minPeak: 20 }, // 流速监控规则（v1.12，可调；默认每 5 分钟采一次）
    taskNameOverrides: {}, // 追投任务名称：按任务记录 ID 记住你改过的“本次任务名”（不改记录本身，也不影响同名去重/监控）
    autoQueueOnSelect: true // v1.14.0：停在追投任务列表页时，页面新勾选的任务自动加入当前账户追投队列（控成本，待创建）
  };
  var ACC_COLORS = ['#2563eb', '#0d9488', '#7c3aed', '#db2777', '#d97706', '#059669', '#475569', '#dc2626'];

  var S = null;
  var ui = {
    tab: 'capture', minimized: true,   // 默认收起成右下角小球，点一下才展开
    themePanel: false,                 // 头部主题色板浮层是否展开
    logFilter: 'all', diagText: null, readingMaterials: null, checkingMaterials: null,
    investing: null, investPlanId: '', investOptimize: 'auto', lastInvest: null,
    investSort: 'recent',              // 数据来源计划排序：recent 最近在前 | name 名称 A→Z
    comboKw: '', planKw: '',           // 合并多条记录清单 / 采集页本组计划清单的搜索词（只过滤显示，不影响已勾选）
    searchQuery: '', searchMode: 'any', searchAccount: 'all', searchGroup: 'all',
    recGroup: 'all', recKw: '', expandRec: '', recEdit: '', recAccount: 'all',
    dashExpand: '', account: null,
    calibTarget: null, calibMode: 'cost',       // 字段校准：正在等待用户在追投弹窗里点选输入框
    comboMode: 'source', comboIds: [], manualIds: '', // 组合追投：素材来源
    queueRunning: false, queuePaused: false, queueWait: null, // 追投队列运行状态
    monFilter: 'all', monCfgOpen: false, monErr: '', monMatsKey: '', monMarkKey: '', monMarkType: 'bid_up', // 流速监控：状态筛选（all/bad/dead/slow/pending/normal/other）/ 展开规则 / 当前页读不到的原因 / 展开素材的计划 / 标注表单（仅内存）
    askFill: null // v1.14.0：追投缺 ROI / 出价时的补填弹窗 { planId, mode, optimize, kind:'roi'|'bid', targetIds, value, err }
  };
  var host, shadow, wrap, toastEl, toastTimer = null, saveTimer = null, lastLocalRev = -1;
  var drag = null;
  var lastCells = null;            // 最近一次采集到的 planId -> 素材列 <td>（仅内存，不落盘）
  var manualTimer = null;
  var manual = { active: false, read: 0, done: {}, busy: false };  // 手动悬停读取浮层（真实鼠标）

  /* ------------------------------ 小工具 ------------------------------ */
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  // 说明性注释：老手版（uiMode==='expert'）下返回空串（隐藏），小白版正常渲染。
  // 只包“解释/引导”类文字；数据、数字、状态、错误原因等仍照常显示。
  function hint(html) {
    return (S && S.settings && S.settings.uiMode === 'expert') ? '' : (html || '');
  }

  /* ------------------------------ 主题（主题色 + 深浅模式） ------------------------------ */
  var mqDark = null;
  function currentTheme() {
    var th = (S && S.settings && S.settings.theme) || {};
    var accent = (Core && Core.normHex) ? Core.normHex(th.accent) : '';
    return {
      accent: accent || ((Core && Core.THEME_DEFAULT) || '#2563eb'),
      mode: (th.mode === 'dark' || th.mode === 'auto') ? th.mode : 'light'
    };
  }
  function prefersDark() {
    try {
      if (!mqDark && window.matchMedia) mqDark = window.matchMedia('(prefers-color-scheme: dark)');
      return !!(mqDark && mqDark.matches);
    } catch (e) { return false; }
  }
  // 把主题色色阶 + 深浅标记写到 .qf-wrap（中性/语义色由样式表的 [data-theme] 负责）
  function applyTheme() {
    if (!wrap) return;
    var th = currentTheme();
    var dark = (Core && Core.resolveThemeMode) ? (Core.resolveThemeMode(th.mode, prefersDark()) === 'dark') : (th.mode === 'dark');
    var vars = (Core && Core.themeVars) ? Core.themeVars(th.accent, dark) : {};
    Object.keys(vars).forEach(function (k) { wrap.style.setProperty(k, vars[k]); });
    wrap.setAttribute('data-theme', dark ? 'dark' : 'light');
    ui._dark = dark;
    var dot = wrap.querySelector('.qf-theme-dot i');
    if (dot) dot.style.background = vars['--accent'] || th.accent;
  }
  function saveTheme(patch, msg) {
    if (!S) return;
    var th = currentTheme();
    if (patch && patch.accent != null) th.accent = patch.accent;
    if (patch && patch.mode != null) th.mode = patch.mode;
    S.settings.theme = th;
    S.rev++; saveNow(); render();
    if (msg) toast(msg, 1800);
  }
  function themePopHtml() {
    var th = currentTheme();
    var presets = (Core && Core.THEME_PRESETS) || [];
    var h = [];
    h.push('<div class="ttl">主题色</div><div class="qf-swatches">');
    presets.forEach(function (p) {
      h.push('<button class="qf-swatch' + (p.color === th.accent ? ' on' : '') + '" data-act="theme-color" data-color="' + esc(p.color) + '" title="' + esc(p.name) + '" style="background:' + esc(p.color) + '"></button>');
    });
    h.push('</div>');
    h.push('<div class="qf-theme-row"><input type="color" data-act="theme-custom" value="' + esc(th.accent) + '" title="自定义颜色">' +
      '<input class="qf-inp" data-act="theme-hex" value="' + esc(th.accent) + '" placeholder="#2563eb" maxlength="7" title="输入十六进制色值，如 #10b981">' +
      '<button class="btn" data-act="theme-reset" title="恢复默认靛蓝">恢复</button></div>');
    h.push('<div class="qf-theme-seg">' +
      '<button class="' + (th.mode === 'light' ? 'on' : '') + '" data-act="theme-mode" data-mode="light">浅色</button>' +
      '<button class="' + (th.mode === 'dark' ? 'on' : '') + '" data-act="theme-mode" data-mode="dark">深色</button>' +
      '<button class="' + (th.mode === 'auto' ? 'on' : '') + '" data-act="theme-mode" data-mode="auto">跟随系统</button></div>');
    return h.join('');
  }
  function pad(n) { return n < 10 ? '0' + n : '' + n; }
  function nowLabel() { var d = new Date(); return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds()); }
  function stamp() {
    var d = new Date();
    return d.getFullYear() + pad(d.getMonth() + 1) + pad(d.getDate()) + '_' + pad(d.getHours()) + pad(d.getMinutes()) + pad(d.getSeconds());
  }
  function toast(msg, ms) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { toastEl.classList.remove('show'); }, ms || 2400);
  }
  function copyText(text) {
    var ok = false;
    try {
      var ta = document.createElement('textarea');
      ta.value = text; ta.setAttribute('readonly', '');
      ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;';
      document.body.appendChild(ta); ta.select();
      ok = document.execCommand('copy');
      document.body.removeChild(ta);
    } catch (e) { ok = false; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      // 以 execCommand 的结果为准；Clipboard API 作为补充（页面未聚焦时会 reject，静默忽略）
      try {
        var p = navigator.clipboard.writeText(text);
        if (p && p.then) p.then(null, function () {});
      } catch (e) {}
    }
    return ok;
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

  /* ------------------------------ 状态 ------------------------------ */
  function normalizeState(st) {
    st = st || {};
    var s = {
      rev: st.rev || 0,
      records: (st.records && typeof st.records === 'object') ? st.records : {},
      order: Array.isArray(st.order) ? st.order : [],
      currentGroupKey: st.currentGroupKey || null,
      selectedPlanIds: Array.isArray(st.selectedPlanIds) ? st.selectedPlanIds : [],
      lastScan: st.lastScan || null,
      materialAudit: st.materialAudit || null,
      logs: Array.isArray(st.logs) ? st.logs : [],
      settings: Object.assign({}, DEFAULT_SETTINGS, st.settings || {}),
      lastInvestPlanId: st.lastInvestPlanId || '',
      activeAccountKey: st.activeAccountKey || '',
      accountState: (st.accountState && typeof st.accountState === 'object') ? st.accountState : {},
      queue: [],
      groups: [],
      manualGroups: [],
      monitor: normalizeMonitor(st.monitor)
    };
    // 页签顺序 / 显示设置清洗
    var stg = s.settings;
    var order = Array.isArray(stg.tabOrder) ? stg.tabOrder : [];
    var validIds = TAB_DEFS.map(function (x) { return x[0]; });
    var cleanOrder = [];
    order.concat(validIds).forEach(function (id) {
      if (validIds.indexOf(id) !== -1 && cleanOrder.indexOf(id) === -1) cleanOrder.push(id);
    });
    // v1.10.0：旧数据的页签顺序里没有「监控」，插到「任务记录」后面（老用户也能直接看到）
    if (order.indexOf('monitor') === -1) {
      cleanOrder = cleanOrder.filter(function (id) { return id !== 'monitor'; });
      var monAt = cleanOrder.indexOf('records');
      if (monAt === -1) monAt = cleanOrder.indexOf('material');
      cleanOrder.splice(monAt + 1, 0, 'monitor');
    }
    stg.tabOrder = cleanOrder;
    stg.tabHidden = Object.assign({}, DEFAULT_TAB_HIDDEN, (stg.tabHidden && typeof stg.tabHidden === 'object') ? stg.tabHidden : {});
    if (!stg.fieldCalib || typeof stg.fieldCalib !== 'object') stg.fieldCalib = {};
    if (!stg.accountProfiles || typeof stg.accountProfiles !== 'object') stg.accountProfiles = {};
    if (!stg.taskNameOverrides || typeof stg.taskNameOverrides !== 'object') stg.taskNameOverrides = {};
    stg.autoQueueOnSelect = stg.autoQueueOnSelect !== false;
    stg.queueAutoNext = !!stg.queueAutoNext;
    // 流速监控规则清洗（旧数据自动补默认值）
    stg.monitor = (Core && Core.monitorConfig) ? Core.monitorConfig(stg.monitor) : Object.assign({}, DEFAULT_SETTINGS.monitor);
    // 主题：主题色（任意 hex）+ 深浅模式（light / dark / auto）；旧数据自动补默认
    var thRaw = (stg.theme && typeof stg.theme === 'object') ? stg.theme : {};
    var thAccent = (Core && Core.normHex) ? Core.normHex(thRaw.accent) : '';
    stg.theme = {
      accent: thAccent || ((Core && Core.THEME_DEFAULT) || '#2563eb'),
      mode: (thRaw.mode === 'dark' || thRaw.mode === 'auto') ? thRaw.mode : 'light'
    };
    // 追投队列（按记录 id 关联；中断时停在 filling 的条恢复为 pending）
    var rawQ = Array.isArray(st.queue) ? st.queue : [];
    s.queue = rawQ.filter(function (q) { return q && (q.id || q.recordId); }).map(function (q) {
      var status = ['pending', 'filling', 'filled', 'submitted', 'skipped', 'failed'].indexOf(q.status) !== -1 ? q.status : 'pending';
      if (status === 'filling') status = 'pending';
      return {
        id: String(q.id || ('q' + (q.recordId || '') + '_' + (q.addedAt || Date.now()))),
        recordId: String(q.recordId || ''), name: String(q.name || ''),
        mode: q.mode === 'volume' ? 'volume' : 'cost',
        optimize: (q.optimize === 'roi' || q.optimize === 'bid') ? q.optimize : 'auto',
        status: status, accountKey: q.accountKey || 'unknown', accountName: q.accountName || '', accountId: q.accountId || '',
        addedAt: q.addedAt || Date.now(), filledAt: q.filledAt || 0,
        values: (q.values && typeof q.values === 'object') ? q.values : null,
        omitMats: (Array.isArray(q.omitMats) ? q.omitMats : []).map(String).filter(Boolean),
        note: String(q.note || '')
      };
    }).filter(function (q) { return !!(q.recordId && s.records[q.recordId]); });
    // 每个账户各自的当前计划组 / 选中计划 / 数据来源计划（互不串扰）
    Object.keys(s.accountState).forEach(function (k) {
      var a = s.accountState[k];
      if (!a || typeof a !== 'object') { delete s.accountState[k]; return; }
      s.accountState[k] = {
        currentGroupKey: a.currentGroupKey || '',
        selectedPlanIds: Array.isArray(a.selectedPlanIds) ? a.selectedPlanIds.slice() : [],
        lastInvestPlanId: a.lastInvestPlanId || ''
      };
    });
    s.order = s.order.filter(function (id) { return Boolean(s.records[id]); });
    // 手动分组（任务记录页长期维护）与每条记录的手动分组归属
    (Array.isArray(st.manualGroups) ? st.manualGroups : []).forEach(function (g) {
      g = String(g == null ? '' : g).trim();
      if (g && s.manualGroups.indexOf(g) === -1) s.manualGroups.push(g);
    });
    Object.keys(s.records).forEach(function (id) {
      var rec = s.records[id];
      if (!rec || typeof rec !== 'object') return;
      var mg = String(rec.manualGroup == null ? '' : rec.manualGroup).trim();
      rec.manualGroup = (mg && s.manualGroups.indexOf(mg) !== -1) ? mg : '';
      // 保护开关：开启后“清空账户 / 清空其他账户”不会删掉这条记录；手动分组里的记录默认开启保护（旧数据自动补上）
      if (typeof rec.protected !== 'boolean') rec.protected = !!rec.manualGroup;
      // 账户归属：旧版记录的账户标为“未记录账户”，新版采集时写入右上角账户名与账户ID
      if (!rec.accountKey) {
        rec.accountKey = 'unknown';
        rec.accountId = rec.accountId || '';
        rec.accountName = rec.accountName || '未记录账户';
      }
    });
    if (!s.settings.headerOverrides || typeof s.settings.headerOverrides !== 'object') s.settings.headerOverrides = {};
    // v1.3.2 迁移：旧默认模板（{date}_素材追投_{time}_{mode}）改为与复刻任务同名（{plan}）；用户自己改过的模板保留
    if (typeof s.settings.taskNameTemplate !== 'string' || !s.settings.taskNameTemplate ||
      s.settings.taskNameTemplate === '{date}_素材追投_{time}_{mode}' || s.settings.taskNameTemplate === '') {
      s.settings.taskNameTemplate = '{plan}';
    }
    return s;
  }

  function loadState() {
    return new Promise(function (resolve) {
      try {
        chrome.storage.local.get(STORE_KEY, function (res) {
          S = normalizeState(res && res[STORE_KEY]);
          lastLocalRev = S.rev || 0;
          recomputeGroups();
          resolve(S);
        });
      } catch (e) {
        S = normalizeState(null);
        resolve(S);
      }
    });
  }

  function scheduleSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveNow, 260);
  }
  function saveNow() {
    try {
      snapshotAccountState();
      var plain = JSON.parse(JSON.stringify({
        rev: S.rev, records: S.records, order: S.order, currentGroupKey: S.currentGroupKey,
        selectedPlanIds: S.selectedPlanIds, lastScan: S.lastScan, materialAudit: S.materialAudit,
        logs: S.logs, settings: S.settings, manualGroups: S.manualGroups,
        lastInvestPlanId: S.lastInvestPlanId || '',
        activeAccountKey: S.activeAccountKey || '', accountState: S.accountState || {},
        queue: (S.queue || []).slice(),
        monitor: S.monitor || null
      }));
      lastLocalRev = plain.rev;
      var payload = {};
      payload[STORE_KEY] = plain;
      chrome.storage.local.set(payload);
    } catch (e) { /* ignore quota errors */ }
  }

  function log(level, action, target, result, detail) {
    S.logs.unshift({ ts: nowLabel(), level: level, action: action, target: target || '', result: result || '', detail: detail || '' });
    var max = S.settings.maxLogs || 500;
    if (S.logs.length > max) S.logs.length = max;
  }

  /* ------------------------------ 账户（按右上角当前账户隔离） ------------------------------ */
  function activeAccountKey() {
    return (ui.account && ui.account.key) || (S && S.activeAccountKey) || 'unknown';
  }
  // 账户显示名：优先用用户手动改过的简称 / 手动账户名（accountProfiles.alias），否则回退到页面识别到的原名
  function recAccountLabel(r) {
    return accountDisplayName((r && r.accountKey) || 'unknown', (r && r.accountName) || '未识别账户');
  }
  function accountNameOfRec(r) {
    return recAccountLabel(r);
  }
  // 账户简称 / 颜色（账户看板可改，记录卡片 / 搜索 / 页脚都用简称）
  function accProfile(key) {
    var p = (S && S.settings && S.settings.accountProfiles && S.settings.accountProfiles[key]) || {};
    return { alias: String(p.alias || '').trim(), color: String(p.color || '').trim() };
  }
  function accountDisplayName(key, fallback) {
    var p = accProfile(key);
    return p.alias || fallback || '未识别账户';
  }
  function accountColorOf(key) {
    var p = accProfile(key);
    if (p.color) return p.color;
    var s = String(key || '');
    var h = 0;
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return ACC_COLORS[h % ACC_COLORS.length];
  }
  function activeAccountInfo() {
    if (ui.account && (ui.account.name || ui.account.key)) return ui.account;
    var k = activeAccountKey();
    var nm = '';
    if (S && S.records) {
      Object.keys(S.records).some(function (id) {
        var r = S.records[id];
        if (r && (r.accountKey || 'unknown') === k) { nm = r.accountName || ''; return true; }
        return false;
      });
    }
    return { key: k, id: '', name: nm || '未识别账户' };
  }
  function snapshotAccountState() {
    if (!S) return;
    if (!S.accountState) S.accountState = {};
    var key = S.activeAccountKey || 'unknown';
    S.accountState[key] = {
      currentGroupKey: S.currentGroupKey || '',
      selectedPlanIds: (S.selectedPlanIds || []).slice(),
      lastInvestPlanId: S.lastInvestPlanId || ''
    };
  }
  function activateAccount(acc) {
    if (!acc) return false;
    var key = acc.key || (acc.id ? ('id:' + acc.id) : ('name:' + (acc.name || '未识别账户')));
    var name = acc.name || (acc.id ? ('账户' + String(acc.id).slice(-4)) : '未识别账户');
    if (S.activeAccountKey === key) {
      ui.account = { key: key, id: acc.id || (ui.account && ui.account.id) || '', name: name,
        source: acc.source || (ui.account && ui.account.source) || '', diag: acc.diag || (ui.account && ui.account.diag) || '' };
      return false;
    }
    if (S.activeAccountKey) snapshotAccountState();
    if (!S.accountState) S.accountState = {};
    var prev = S.accountState[key] || {};
    S.activeAccountKey = key;
    S.currentGroupKey = prev.currentGroupKey || '';
    S.selectedPlanIds = Array.isArray(prev.selectedPlanIds) ? prev.selectedPlanIds.slice() : [];
    S.lastInvestPlanId = prev.lastInvestPlanId || '';
    S.accountState[key] = { currentGroupKey: S.currentGroupKey, selectedPlanIds: S.selectedPlanIds.slice(), lastInvestPlanId: S.lastInvestPlanId };
    ui.account = { key: key, id: acc.id || '', name: name, source: acc.source || '', diag: acc.diag || '' };
    ui.investPlanId = '';
    ui.expandRec = '';
    return true;
  }
  function initAccount() {
    var acc = null;
    try { acc = Dom.detectAccount ? Dom.detectAccount() : null; } catch (e) {}
    if (acc && (acc.id || acc.name)) {
      activateAccount({ key: acc.key || (acc.id ? ('id:' + acc.id) : ('name:' + acc.name)), id: acc.id || '', name: acc.name || '', source: acc.source || '', diag: acc.diag || '' });
    } else {
      var key = S.activeAccountKey || 'unknown';
      var nm = '';
      if (S.records) {
        Object.keys(S.records).some(function (id) {
          var r = S.records[id];
          if (r && (r.accountKey || 'unknown') === key) { nm = r.accountName || ''; return true; }
          return false;
        });
      }
      ui.account = { key: key, id: '', name: nm || '未识别账户' };
      if (!S.activeAccountKey) S.activeAccountKey = key;
    }
  }
  // 从当前页面右上角重新识别账户；账户变化时切换为该账户自己的状态
  function syncAccountFromPage() {
    var acc = null;
    try { acc = Dom.detectAccount ? Dom.detectAccount() : null; } catch (e) {}
    if (!acc || (!acc.id && !acc.name)) return false;
    var key = acc.key || (acc.id ? ('id:' + acc.id) : ('name:' + acc.name));
    var changed = activateAccount({ key: key, id: acc.id || '', name: acc.name || '', source: acc.source || '', diag: acc.diag || '' });
    if (!changed) { ui.account.source = acc.source || ''; ui.account.diag = acc.diag || ''; }
    if (changed) recomputeGroups();
    return changed;
  }

  function recomputeGroups() {
    var recs = S.order.map(function (id) { return S.records[id]; }).filter(Boolean);
    // 先按账户拆分，再在每个账户内分组；组 key 带账户前缀，避免不同账户同名计划组互相串
    var byAcc = {}, accOrder = [], accInfo = {};
    recs.forEach(function (r) {
      var ak = r.accountKey || 'unknown';
      if (!byAcc[ak]) { byAcc[ak] = []; accOrder.push(ak); accInfo[ak] = { name: r.accountName || '未识别账户', id: r.accountId || '' }; }
      byAcc[ak].push(r);
    });
    var all = [];
    accOrder.forEach(function (ak) {
      Core.assignGroups(byAcc[ak], S.settings.groupMode).forEach(function (g) {
        g.accountKey = ak;
        g.accountName = accInfo[ak].name;
        g.accountId = accInfo[ak].id;
        g.key = ak + '::' + g.key;
        all.push(g);
      });
    });
    S.groups = all;
    var akNow = activeAccountKey();
    S.selectedPlanIds = (S.selectedPlanIds || []).filter(function (id) {
      var r = S.records[id];
      return r && (r.accountKey || 'unknown') === akNow;
    });
    var mine = all.filter(function (g) { return g.accountKey === akNow; });
    if (!mine.length) { S.currentGroupKey = null; S.selectedPlanIds = []; return; }
    var cur = mine.filter(function (g) { return g.key === S.currentGroupKey; })[0];
    if (!cur) {
      S.currentGroupKey = mine[0].key;
      S.selectedPlanIds = mine[0].planIds.slice();
    } else if (!S.selectedPlanIds.length) {
      S.selectedPlanIds = cur.planIds.slice();
    }
  }
  function activeGroups() {
    var ak = activeAccountKey();
    return (S.groups || []).filter(function (g) { return g.accountKey === ak; });
  }
  function currentGroup() {
    var ak = activeAccountKey();
    return (S.groups || []).filter(function (g) { return g.key === S.currentGroupKey && g.accountKey === ak; })[0] || null;
  }
  function groupPlans(g) {
    return g ? g.planIds.map(function (id) { return S.records[id]; }).filter(Boolean) : [];
  }
  function selectedPlans() {
    var g = currentGroup();
    var ak = activeAccountKey();
    if (!g) return [];
    return g.planIds.filter(function (id) { return S.selectedPlanIds.indexOf(id) !== -1 && S.records[id] && (S.records[id].accountKey || 'unknown') === ak; }).map(function (id) { return S.records[id]; });
  }
  // 本次追投要勾选的素材：由“素材来源”决定 —— ①来源计划自带（默认）②合并多条记录 ③手动粘贴素材ID
  function targetInfo() {
    var ak = activeAccountKey();
    var src = S && pickInvestSource(activeRecordList());
    if (!src) return { src: null, ids: [], mode: 'source', records: [] };
    var mode = (ui.comboMode === 'merge' || ui.comboMode === 'manual') ? ui.comboMode : 'source';
    if (mode === 'merge') {
      var recs = allRecordList().filter(function (r) { return (r.accountKey || 'unknown') === ak && (ui.comboIds || []).indexOf(r.id) !== -1; });
      var mids = [];
      recs.forEach(function (r) { mids = mids.concat(r.materialIds || []); });
      return { src: src, ids: Core.uniq(mids.map(String)), mode: mode, records: recs };
    }
    if (mode === 'manual') {
      return { src: src, ids: Core.parseSearchIds(ui.manualIds || ''), mode: mode, records: [] };
    }
    return { src: src, ids: Core.uniq((src.materialIds || []).slice()), mode: 'source', records: [src] };
  }
  function materialTargets() {
    var ti = targetInfo();
    if (ti.src) return ti.ids;
    return Core.collectMaterials(selectedPlans()).map(function (m) { return m.id; });
  }
  function investAuditKey() {
    var src = S && pickInvestSource(activeRecordList());
    if (!src) return '';
    var ti = targetInfo();
    var sig = ti.mode === 'merge' ? (ui.comboIds || []).slice().sort().join(',') :
      (ti.mode === 'manual' ? Core.parseSearchIds(ui.manualIds || '').slice().sort().join(',') : '');
    return 'invest:' + src.id + '|' + ti.mode + '|' + sig;
  }
  function modeLabel() {
    return { auto: '自动', header: '按分组标题行', prefix: '按名称前缀', single: '每行一组' }[S.settings.groupMode] || S.settings.groupMode;
  }

  /* ------------------------ 采集 + 素材浮层读取 ------------------------ */
  function materialProgressHtml() {
    var rm = ui.readingMaterials;
    if (!rm) return '';
    return '<b>正在逐行读取素材浮层：</b>' + rm.done + ' / ' + rm.total +
      '（已读到 ' + rm.ok + ' 条计划 / ' + rm.ids + ' 个素材ID' + (rm.failed ? '；未读到 ' + rm.failed + ' 条' : '') + '）' +
      (rm.current ? '<div class="qf-small" style="margin-top:4px">当前：' + esc(String(rm.current).slice(0, 46)) + hint('　扩展正在把鼠标停在素材列上，读取浮层里的“素材ID”（不会点任何提交按钮）') + '</div>' : '');
  }

  function updateMaterialProgress() {
    var el = wrap && wrap.querySelector('#qf-mat-progress');
    if (el && ui.readingMaterials) el.innerHTML = materialProgressHtml();
  }

  function manualProgressHtml() {
    if (!manual.active) return '';
    return '<b>手动读取中：</b>请用自己的鼠标依次停在<b>未读行</b>素材列的缩略图 / “共N条视频”上（每行停约 1 秒，等浮层出现）' +
      '<div class="qf-small" style="margin-top:4px">已读到 ' + manual.read + ' 行' + hint('；扩展只读取你当前悬停那一行对应的浮层，不会移动鼠标、不会点任何按钮。读完后点“停止手动读取”') + '</div>';
  }

  function updateManualProgress() {
    var el = wrap && wrap.querySelector('#qf-manual-progress');
    if (el) el.innerHTML = manualProgressHtml();
    var btn = wrap && wrap.querySelector('[data-act="manual-popover"]');
    if (btn) btn.textContent = manual.active ? '停止手动读取' : '手动读取浮层';
  }

  function currentPagePlanIds() {
    var cells = lastCells || {};
    return Object.keys(cells).filter(function (id) { return !!S.records[id]; });
  }

  // 按“当前页全部计划”的最终读取状态重算素材浮层读取汇总（补读/手动读取后都用它）
  function recalcMaterialSummary() {
    var pageIds = currentPagePlanIds();
    if (!pageIds.length) return;
    var ok = 0, ids = 0, failed = [];
    pageIds.forEach(function (id) {
      var rec = S.records[id] || {};
      if ((rec.materialIds || []).length && !rec.materialReadError) { ok++; ids += rec.materialIds.length; }
      else failed.push(rec.name || id);
    });
    S.lastScan = Object.assign({}, S.lastScan || {}, {
      materialRead: Object.assign({}, (S.lastScan && S.lastScan.materialRead) || {}, { at: Date.now(), tried: pageIds.length, ok: ok, failed: failed.length, ids: ids, failedNames: failed.slice(0, 8) })
    });
  }

  function manualTick() {
    if (!manual.active || manual.busy) return;
    manual.busy = true;
    var expMap = {};
    Object.keys(lastCells || {}).forEach(function (id) { if (S.records[id]) expMap[id] = S.records[id].materialCount || 0; });
    Promise.resolve().then(function () { return Dom.readHoveredOverlay(lastCells || {}, { expectedByRow: expMap }); }).then(function (res) {
      manual.busy = false;
      if (!manual.active || !res || !res.ok || !res.rowId) return;
      var rec = S.records[res.rowId];
      if (!rec) return;
      var exp = rec.materialCount || 0, have = (rec.materialIds || []).length;
      if (have && (!exp || have >= exp) && !rec.materialReadError) return; // 已读全，不覆盖
      var key = res.ids.slice().sort().join(',');
      if (manual.done[res.rowId] === key) return;
      manual.done[res.rowId] = key;
      applyMaterialResult(rec.id, { ok: true, ids: res.ids, items: res.items });
      manual.read++;
      S.rev++; saveNow();
      render();
    }, function () { manual.busy = false; });
  }

  function startManualRead() {
    if (ui.checkingMaterials) { toast('正在逐个勾选素材，请等它勾完再手动读取…'); return; }
    if (ui.readingMaterials) { toast('正在自动读取素材浮层，请稍候…'); return; }
    var cells = lastCells;
    if (!cells || !Object.keys(cells).length) {
      var sc = Dom.scanPage(S.settings);
      cells = (sc && sc.matCells) || {};
      lastCells = cells;
    }
    if (!Object.keys(cells).length) { toast('当前页没找到素材列，请停留在计划 / 追投任务列表页', 3000); return; }
    manual = { active: true, read: 0, done: {}, busy: false };
    render();
    manualTimer = setInterval(manualTick, 420);
    toast('手动读取已开始：把鼠标依次停在未读行的素材列上，让浮层出现并停约 1 秒', 4200);
  }

  function stopManualRead(silent) {
    if (manualTimer) { clearInterval(manualTimer); manualTimer = null; }
    if (!manual.active) return;
    manual.active = false;
    var read = manual.read;
    recalcMaterialSummary();
    if (read) log('ok', '手动读取素材浮层', currentGroup() ? currentGroup().name : '', '读到 ' + read + ' 行素材ID', '由用户把鼠标停在素材列上展开浮层，扩展只读取屏幕上的浮层文本；未移动鼠标、未点击任何按钮。');
    else log('info', '手动读取素材浮层', currentGroup() ? currentGroup().name : '', '未读到新的行', '请确认停在未读行的素材列（缩略图 / “共N条视频”）上并等浮层出现。');
    S.rev++; saveNow(); render();
    if (!silent) toast(read ? ('手动读取完成：读到 ' + read + ' 行素材ID') : '手动读取结束：没有读到新的素材ID');
  }

  function toggleManualRead() {
    if (manual.active) stopManualRead(false);
    else startManualRead();
  }

  // 把某一行读到的素材浮层结果写回采集记录
  function applyMaterialResult(planId, res) {
    var rec = S.records[planId];
    if (!rec) return;
    if (res.ok && res.ids && res.ids.length) {
      rec.materialIds = res.ids.slice();
      rec.materialsDetail = (res.items || []).map(function (x) { return { id: String(x.id), name: String(x.name || '') }; });
      rec.materialsSource = 'popover';
      rec.materialReadError = '';
      rec.materialReadAt = Date.now();
    } else {
      rec.materialReadError = res.error || '未读到素材ID';
      rec.materialReadAt = Date.now();
    }
  }

  /**
   * 顺序逐行读取素材浮层
   * @param {Array} plans [{id, planId, name, materialCount}]
   * @param {Object} cellMap planId -> 素材列 <td>
   * @param {Object} opts {reason:'capture'|'retry', timeout, added, updated, silent}
   */
  function runMaterialRead(plans, cellMap, opts) {
    opts = opts || {};
    var list = (plans || []).filter(function (p) { return p && cellMap && cellMap[p.id]; });
    if (!list.length) {
      if (opts.reason === 'capture') toast('已采集：新增 ' + (opts.added || 0) + ' 条，更新 ' + (opts.updated || 0) + ' 条');
      else toast('当前页没有可展开素材浮层的行');
      return Promise.resolve([]);
    }
    ui.readingMaterials = { done: 0, total: list.length, ok: 0, failed: 0, ids: 0, current: list[0].name || '', reason: opts.reason || 'capture' };
    render();
    var startedAt = Date.now();
    var summaryProbe = null;
    return Dom.readPageMaterials(list, cellMap, {
      timeout: opts.timeout || 3200,
      onProgress: function (done, total, p, res) {
        var rm = ui.readingMaterials;
        if (!rm) return;
        rm.done = done; rm.total = total;
        if (res) {
          if (res.ok) { rm.ok++; rm.ids += (res.ids || []).length; } else rm.failed++;
          if (res.probe && !res.ok && (!summaryProbe || (!summaryProbe.text && res.probe.text))) summaryProbe = { row: p.name || p.id, ms: res.probe.ms, timeout: res.probe.timeout, newNodes: res.probe.newNodes, sawOverlay: res.probe.sawOverlay, text: res.probe.text || '' };
          applyMaterialResult(p.id, res);
        }
        rm.current = done < total ? (list[done] && list[done].name) || '' : '';
        S.rev++; saveNow();
        updateMaterialProgress();
      }
    }).then(function (results) {
      var okN = results.filter(function (x) { return x.ok; }).length;
      var failed = results.filter(function (x) { return !x.ok; });
      var failedNames = failed.map(function (x) { return x.name || x.id; });
      var idsN = results.reduce(function (n, x) { return n + ((x.ids && x.ids.length) || 0); }, 0);
      var summary;
      if (opts.reason === 'retry' && opts.pagePlans && opts.pagePlans.length) {
        // 补读只重试了一部分行：汇总按“当前页全部计划”的最终读取状态重新计算，避免把 3/4 条读到的说成只读到 0 条
        var okAll = 0, idsAll = 0, failedAll = [];
        opts.pagePlans.forEach(function (p) {
          var rec = S.records[p.id] || {};
          if ((rec.materialIds || []).length && !rec.materialReadError) { okAll++; idsAll += rec.materialIds.length; }
          else failedAll.push(rec.name || p.name || p.id);
        });
        summary = { at: Date.now(), tried: opts.pagePlans.length, ok: okAll, failed: opts.pagePlans.length - okAll, ids: idsAll, failedNames: failedAll.slice(0, 8), ms: Date.now() - startedAt };
        if (S.lastScan && S.lastScan.materialRead && S.lastScan.materialRead.probe) summary.probe = S.lastScan.materialRead.probe;
      } else {
        summary = { at: Date.now(), tried: results.length, ok: okN, failed: failed.length, ids: idsN, failedNames: failedNames.slice(0, 8), ms: Date.now() - startedAt };
      }
      if (summaryProbe) summary.probe = summaryProbe;
      S.lastScan = Object.assign({}, S.lastScan || {}, { materialRead: summary });
      ui.readingMaterials = null;
      if (opts.reason === 'capture') {
        log(failed.length ? 'warn' : 'ok', '展开素材浮层读素材ID', currentGroup() ? currentGroup().name : '',
          '成功 ' + okN + ' / ' + results.length + ' 条计划，读到 ' + idsN + ' 个素材ID' + (failed.length ? '；' + failed.length + ' 条未读到' : ''),
          (failed.length ? '未读到：' + failedNames.slice(0, 6).join('、') + '（' + (summaryProbe && summaryProbe.sawOverlay ? '悬停后出现了浮层，但没解析到素材ID' : '悬停素材列后没有出现浮层（可能页面需要真实鼠标悬停）') + '）；可点“补读素材ID”自动重试，或点“手动读取浮层”后自己把鼠标停在素材列上让扩展直接读取；未点击任何提交按钮。' : '逐行悬停素材列，读取浮层里的素材ID；未点击任何提交按钮。'));
      } else {
        log(failed.length ? 'warn' : 'ok', '补读素材浮层素材ID', currentGroup() ? currentGroup().name : '',
          '成功 ' + okN + ' / ' + results.length + ' 条，读到 ' + idsN + ' 个素材ID' + (failed.length ? '；仍未读到 ' + failed.length + ' 条' : ''),
          failed.length ? '仍未读到：' + failedNames.slice(0, 6).join('、') : '补读全部成功');
      }
      S.rev++; saveNow(); render();
      if (!opts.silent) {
        var head = opts.reason === 'capture' ? ('已采集：新增 ' + (opts.added || 0) + ' 条，更新 ' + (opts.updated || 0) + ' 条；') : '';
        toast(head + '素材ID 读到 ' + okN + '/' + results.length + ' 条计划（' + idsN + ' 个）' + (failed.length ? '，' + failed.length + ' 条未读到，可点“补读素材ID”重试' : ''), 4600);
      }
    }, function (err) {
      ui.readingMaterials = null;
      log('error', '展开素材浮层读素材ID', '', '中断', String((err && err.message) || err || '').slice(0, 120));
      S.rev++; saveNow(); render();
    });
  }

  function retryMaterialRead() {
    ui.diagText = null;
    syncAccountFromPage();
    if (ui.checkingMaterials) { toast('正在逐个勾选素材，请等它勾完再补读…'); return; }
    if (ui.readingMaterials) { toast('正在读取素材浮层，请稍候…'); return; }
    if (manual.active) stopManualRead(true);
    var scan = Dom.scanPage(S.settings);
    if (!scan.ok || !scan.records) { toast(scan.error || '当前页没有可识别的数据表格', 3200); return; }
    var cellMap = scan.matCells || {};
    lastCells = cellMap;
    var onPage = scan.records.filter(function (r) { return S.records[r.id]; });
    if (!onPage.length) { toast('当前页还没有采集记录，请先点“采集当前页（计划/追投任务列表）”', 3200); return; }
    var targets = [];
    onPage.forEach(function (r) {
      var rec = S.records[r.id];
      var expected = rec.materialCount || r.materialCount || 0;
      var have = (rec.materialIds || []).length;
      if (!have || rec.materialReadError || (expected && have < expected)) {
        targets.push({ id: rec.id, planId: rec.planId, name: rec.name, materialCount: expected });
      }
    });
    if (!targets.length) { toast('当前页的计划都已读到素材ID'); return; }
    runMaterialRead(targets, cellMap, { reason: 'retry', timeout: 3200, pagePlans: onPage });
  }

  function nameKeyNorm(s) { return String(s || '').replace(/\s+/g, ' ').trim().toLowerCase(); }

  // 用接口旁路读到的任务素材ID补全表格记录（只补还没读全/没读到的行，不覆盖已读全的；不覆盖预设数值）
  function applyApiHints(records, api) {
    var out = { captured: (api && api.captured) || 0, hints: ((api && api.tasks) || []).length, matched: 0, filled: 0, endpoints: (api && api.endpoints) || [], note: '' };
    var hints = (api && api.tasks) || [];
    if (!hints.length) {
      out.note = out.captured ? '响应里没解析到“任务 + 素材ID”结构' : '没旁听到同源 JSON 响应（可能页面未发起列表请求或用了别的加载方式）';
      return out;
    }
    records.forEach(function (r) {
      var have = (r.materialIds || []).length, exp = r.materialCount || 0;
      if (have && (!exp || have >= exp)) return; // 已读全，不动
      var hint = hints.filter(function (h) {
        if (h.taskId && (String(h.taskId) === String(r.planId || '') || String(h.taskId) === String(r.id || ''))) return true;
        return h.name && r.name && nameKeyNorm(h.name) === nameKeyNorm(r.name);
      })[0];
      if (!hint) return;
      out.matched++;
      if ((hint.materialIds || []).length > have) {
        r.materialIds = hint.materialIds.slice();
        r.materialsSource = 'api';
        r.materialsDetail = hint.materialIds.map(function (id) { return { id: id, name: '' }; });
        if (!r.materialCount) r.materialCount = hint.materialIds.length;
        delete r.materialReadError;
        out.filled++;
      }
    });
    return out;
  }

  async function capturePage() {
    ui.diagText = null;
    if (ui.investing) { toast('正在追投并填写，请等它填完再采集…'); return; }
    if (ui.checkingMaterials) { toast('正在逐个勾选素材，请等它勾完再采集…'); return; }
    if (manual.active) stopManualRead(true);
    if (ui.readingMaterials) { toast('正在逐行读取素材浮层，请等它读完再采集…'); return; }
    syncAccountFromPage(); // 重新识别右上角账户；切了账户会自动换成该账户的计划组与选中状态
    var res = Dom.scanPage(S.settings);
    if (!res.ok) {
      // 失败也把识别到的表头/行结构记下来，方便在面板和日志里看清原因（也便于反馈适配）
      S.lastScan = {
        at: Date.now(), url: location.href, error: res.error,
        headers: res.headers || [], headerMap: {}, parsed: 0, added: 0, skipped: 0,
        tableRows: res.tableRows != null ? res.tableRows : 0, diag: res.diag || null
      };
      log('error', '采集当前页(列表)', location.href, '失败', res.error + (res.headers && res.headers.length ? '｜识别到的表头：' + res.headers.join(' / ') : ''));
      S.rev++; saveNow(); render();
      toast(res.error, 3600);
      return;
    }
    // 接口只读旁路兜底：先从页面内存里拿同源列表接口返回的 JSON，补全表格里素材列只显示“共N条视频”的行
    var apiRead = null;
    try {
      var api = await Dom.fetchApiHints(180);
      apiRead = applyApiHints(res.records, api);
    } catch (e) { apiRead = { captured: 0, hints: 0, matched: 0, filled: 0, endpoints: [], note: '接口旁路不可用' }; }
    // 账户归属：记录写入当前页面右上角识别的账户，后续按账户分组/隔离
    var accNow = activeAccountInfo();
    var accKeyNow = activeAccountKey();
    res.records.forEach(function (r) {
      r.accountKey = accKeyNow;
      r.accountName = accNow.name || '未识别账户';
      r.accountId = accNow.id || '';
    });
    // 同名任务记录在册：已记录过的任务（同 id 或同名）不再二次收集，只收集新增任务
    var merged = Core.mergeCapturedRecords(S.records, res.records);
    var added = 0, newIds = [];
    var skipped = merged.skipped.length;
    var sameNameCount = merged.skipped.filter(function (x) { return x.reason === 'sameName'; }).length;
    var sameNameDiff = merged.skipped.filter(function (x) { return x.reason === 'sameName' && String(x.id) !== String(x.existingId); });
    merged.added.forEach(function (r) {
      S.records[r.id] = Object.assign({ firstCapturedAt: Date.now(), manualGroup: '', protected: false }, r);
      S.order.push(r.id);
      added++; newIds.push(r.id);
    });
    S.lastScan = { at: Date.now(), url: location.href, headers: res.headers, headerMap: res.headerMap, tableRows: res.tableRows, headerRowCount: res.headerRowCount, skippedRows: res.skippedRows, parsed: res.records.length, added: added, skipped: skipped, sameName: sameNameCount, diag: res.diag || null, error: '', materialRead: null, apiRead: apiRead };
    recomputeGroups();

    var g = currentGroup();
    if (g) {
      var selInGroup = S.selectedPlanIds.filter(function (id) { return g.planIds.indexOf(id) !== -1; });
      if (!selInGroup.length) {
        S.selectedPlanIds = g.planIds.slice();
      } else {
        newIds.forEach(function (id) {
          if (g.planIds.indexOf(id) !== -1 && S.selectedPlanIds.indexOf(id) === -1) S.selectedPlanIds.push(id);
        });
      }
    }
    log('ok', '采集当前页(列表)', '表头：' + res.headers.join(' / '),
      '解析 ' + res.records.length + ' 条（新增 ' + added + '，跳过已记录/同名 ' + skipped + (res.skippedRows ? '，跳过 ' + res.skippedRows + ' 行' : '') + '）',
      '账户：' + accountDisplayName(accNow.key || accKeyNow, accNow.name || '未识别账户') + (accNow.id ? '（ID ' + accNow.id + '）' : '') + '；分组方式：' + modeLabel() + '；累计本账户 ' + activeRecordList().length + ' 条 / 本账户 ' + activeGroups().length + ' 个组（全部账户累计 ' + S.order.length + ' 条）；识别字段：' + Object.keys(res.headerMap).map(function (k) { return (Core.FIELD_BY_KEY[k] || {}).label || k; }).join('、') +
      (sameNameCount ? '；同名已记录不二次收集：' + merged.skippedNames.slice(0, 6).join('、') + (merged.skippedNames.length > 6 ? ' 等' : '') +
        (sameNameDiff.length ? '；其中同名但任务ID不同被跳过（若是新任务请确认已加后缀或到任务记录删除旧记录）：' + Core.uniq(sameNameDiff.map(function (x) { return x.name; })).slice(0, 6).join('、') : '') : '') +
      (apiRead ? '；接口旁路：旁听 ' + apiRead.captured + ' 个响应 / 疑似任务 ' + apiRead.hints + ' 条 / 补全素材ID ' + apiRead.filled + ' 条' + (apiRead.note ? '（' + apiRead.note + '）' : '') : ''));
    S.rev++; saveNow(); render();

    var cellMap = res.matCells || {};
    lastCells = cellMap;
    // 只为本次“新增”的任务展开素材浮层读取素材ID；已在册的同名/同 id 任务不再二次收集
    var targets = merged.added.filter(function (r) {
      if (!cellMap[r.id]) return false;
      var have = (r.materialIds || []).length, exp = r.materialCount || 0;
      return !have || (exp && have < exp);
    }).map(function (r) {
      return { id: r.id, planId: r.planId || '', name: r.name || '', materialCount: r.materialCount || 0 };
    });
    var skipTip = skipped ? '，跳过已记录/同名 ' + skipped + ' 条' : '';
    if (!S.settings.autoReadMaterials || !targets.length) {
      toast('已采集：新增 ' + added + ' 条' + skipTip +
        (!S.settings.autoReadMaterials || !merged.added.length ? '' : (merged.added.some(function (r) { return cellMap[r.id]; }) ? '（素材ID已随列文本读到，无需展开素材浮层）' : '（本页没有可定位的素材列）')));
      return;
    }
    runMaterialRead(targets, cellMap, { reason: 'capture', added: added, updated: 0 });
  }

  /* ------------------------------ 素材核对与勾选 ------------------------------ */
  function readMaterialPage() {
    syncAccountFromPage();
    var g = currentGroup();
    var targets = materialTargets();
    if (ui.checkingMaterials) { toast('正在逐个勾选素材，等它勾完再读取核对…'); return; }
    if (ui.readingMaterials) { toast('正在读取素材浮层，请稍候…'); return; }
    if (!targets.length) {
      var rows0 = Dom.scanMaterialRows();
      log('warn', '核对当前页素材', g ? g.name : '-', '目标 0 个；页面识别 ' + rows0.length + ' 行', '当前数据来源计划还没有素材ID（没读到素材ID，或还没选数据来源计划）；请先回列表页采集并补读/手动读取素材浮层，再回来核对。');
      S.rev++; saveNow(); render();
      toast('当前数据来源计划还没有素材ID：请先回列表页采集，并对未读到的行补读素材ID', 4200);
      return;
    }
    var rows = Dom.scanMaterialRows();
    var audit = Core.auditMaterials(targets, rows);
    S.materialAudit = Object.assign({ groupKey: investAuditKey(), at: Date.now(), url: location.href, rowCount: rows.length, pageIds: Core.uniq([].concat.apply([], rows.map(function (r) { return r.ids; }))) }, audit);
    log(audit.matched.length === targets.length && targets.length ? 'ok' : 'warn', '核对当前页素材', g ? g.name : '-',
      '目标 ' + targets.length + ' 个；页面识别 ' + rows.length + ' 行；已找到 ' + audit.matched.length + ' 个' + (audit.extraChecked.length ? '；非目标但已勾选 ' + audit.extraChecked.length + ' 个' : ''),
      audit.missingOnPage.length ? '页面未找到：' + audit.missingOnPage.join('、') : '全部目标素材ID均在本页出现');
    S.rev++; saveNow(); render();
    toast('页面识别到 ' + rows.length + ' 行素材，匹配 ' + audit.matched.length + '/' + targets.length);
  }

  function checkMaterialsOnPage() {
    syncAccountFromPage();
    var g = currentGroup();
    var targets = materialTargets();
    if (ui.checkingMaterials) { toast('正在逐个勾选素材，请稍候…'); return; }
    if (ui.readingMaterials) { toast('正在读取素材浮层，请等它读完再勾选…'); return; }
    if (!targets.length) { toast('当前数据来源计划没有可用的素材ID（请确认该计划已采集到素材ID）'); return; }
    var autoUncheck = S.settings.autoUncheckExtras !== false;
    ui.checkingMaterials = { done: 0, total: targets.length, current: targets[0] || '', ok: 0, failed: 0, already: 0, missing: 0 };
    render();
    toast('开始按素材ID勾选 ' + targets.length + ' 个素材：每勾一个都会等页面确认已勾选后再勾下一个' + (autoUncheck ? '；会先自动取消不是本次目标的已勾选素材' : '') + '，请留在当前页…', 4600);
    Promise.resolve().then(function () {
      return Dom.checkMaterials(targets, false, {
        uncheckExtra: autoUncheck,
        onProgress: function (done, total, id, state) {
          var c = ui.checkingMaterials; if (!c) return;
          c.done = done; c.total = total; c.current = id;
          if (state === 'ok') c.ok++; else if (state === 'failed') c.failed++; else if (state === 'already') c.already++; else if (state === 'missing') c.missing++;
          render();
        }
      });
    }).then(function (audit) {
      ui.checkingMaterials = null;
      S.materialAudit = Object.assign({ groupKey: investAuditKey(), at: Date.now(), url: location.href, rowCount: audit.rowCount }, audit);
      var failedN = (audit.clickFailed || []).length;
      var uncheckN = (audit.unchecked || []).length;
      var unFailedN = (audit.uncheckFailed || []).length;
      var failInfos = audit.clickFailedInfo || [];
      var unfailInfos = audit.uncheckFailedInfo || [];
      var failText = (audit.clickFailed || []).map(function (id) {
        var fi = failInfos.filter(function (x) { return x.id === id; })[0];
        return id + (fi && fi.reason ? '（' + fi.reason + '）' : '');
      }).join('；');
      var unfailText = (audit.uncheckFailed || []).map(function (id) {
        var fi = unfailInfos.filter(function (x) { return x.id === id; })[0];
        return id + (fi && fi.reason ? '（' + fi.reason + '）' : '');
      }).join('；');
      var lv = (!audit.missingOnPage.length && !audit.extraChecked.length && !failedN && !unFailedN) ? 'ok' : 'warn';
      log(lv, '按素材ID勾选', g ? g.name : '-',
        '确认勾选 ' + audit.clicked.length + ' 个' + (audit.alreadyChecked.length ? '；已勾选 ' + audit.alreadyChecked.length + ' 个' : '') +
        (uncheckN ? '；取消非目标已勾选 ' + uncheckN + ' 个' : '') + (failedN ? '；点了未生效 ' + failedN + ' 个' : '') +
        (unFailedN ? '；取消非目标未生效 ' + unFailedN + ' 个' : '') + '；未找到 ' + audit.missingOnPage.length + ' 个',
        (failedN ? '点了但页面没有勾上：' + failText + '（可能页面弹了提示/正在刷新，或该页复选框结构特殊；已把这几条从“已勾选”里剔除，不会误报）；' : '') +
        (unFailedN ? '取消非目标勾选但页面没取消：' + unfailText + '（请手动取消这几条）；' : '') +
        (audit.missingOnPage.length ? '未找到：' + audit.missingOnPage.join('、') + '；' : '') +
        (audit.unchecked && audit.unchecked.length ? '已取消非目标已勾选：' + audit.unchecked.join('、') + '；' : '') +
        (audit.extraChecked.length ? (autoUncheck ? '仍非目标但已勾选（自动取消失败或未生效）：' : '非目标但已勾选（未改动，可在设置开启“自动取消非目标已勾选素材”）：') + audit.extraChecked.join('、') : ''));
      S.rev++; saveNow(); render();
      toast('按素材ID勾选完成：确认勾选 ' + audit.clicked.length + ' 个' + (audit.alreadyChecked.length ? '，已勾选 ' + audit.alreadyChecked.length + ' 个' : '') + (uncheckN ? '，已取消非目标勾选 ' + uncheckN + ' 个' : '') + (failedN ? '，点击后没生效 ' + failedN + ' 个（请看提示手动勾）' : '') + (unFailedN ? '，非目标取消失败 ' + unFailedN + ' 个（请手动取消）' : '') + (audit.missingOnPage.length ? '，未在本页找到 ' + audit.missingOnPage.length + ' 个' : ''), 5200);
    }, function (err) {
      ui.checkingMaterials = null;
      log('error', '按素材ID勾选', g ? g.name : '-', '中断', String((err && err.message) || err || '').slice(0, 160));
      S.rev++; saveNow(); render();
      toast('勾选过程出错：' + String((err && err.message) || err || '').slice(0, 100), 4200);
    });
  }

  // 删除一批记录 id（只删采集记录本身：records/order/选中/来源指针），不动日志与其他账户
  // 已开启保护的记录一律跳过（再兜底一层：就算调用方漏筛选，保护记录也不会被批量删掉）
  function removeRecordIds(ids) {
    if (!ids || !ids.length) return 0;
    var set = {};
    ids.forEach(function (id) {
      var rec = S.records[id];
      if (rec && rec.protected) return;
      set[id] = 1; delete S.records[id];
    });
    S.order = S.order.filter(function (id) { return !set[id]; });
    S.selectedPlanIds = S.selectedPlanIds.filter(function (id) { return !set[id]; });
    if (set[S.lastInvestPlanId]) { S.lastInvestPlanId = ''; ui.investPlanId = ''; }
    if (ui.expandRec && set[ui.expandRec]) ui.expandRec = '';
    if (ui.recEdit && set[ui.recEdit]) ui.recEdit = '';
    S.queue = (S.queue || []).filter(function (q) { return !set[q.recordId] && q.status !== 'filling'; });
    (S.accountState && Object.keys(S.accountState)).forEach(function (ak) {
      var a = S.accountState[ak];
      if (!a) return;
      a.selectedPlanIds = (a.selectedPlanIds || []).filter(function (id) { return !set[id]; });
      if (set[a.lastInvestPlanId]) a.lastInvestPlanId = '';
    });
    return Object.keys(set).length;
  }

  // 清空某个账户的采集记录（账户看板 / 采集页共用）；已开启保护的记录会保留
  function clearAccountRecords(ak) {
    ak = ak || activeAccountKey();
    var list = allRecordList().filter(function (r) { return (r.accountKey || 'unknown') === ak; });
    if (!list.length) { toast('该账户没有采集记录'); return; }
    var first = list[0];
    var nm = accountDisplayName(ak, first.accountName || '未识别账户');
    var idTxt = first.accountId ? '（ID ' + first.accountId + '）' : '';
    var part = Core.partitionProtected(list);
    var keepN = part.kept.length;
    if (!part.removable.length) {
      toast('账户“' + nm + '”的 ' + list.length + ' 条记录都已开启保护，没有清空；要清空请先解除保护', 3800);
      return;
    }
    if (!confirm('确定清空账户“' + nm + '”' + idTxt + '的 ' + part.removable.length + ' 条采集记录吗？\n' +
      (keepN ? '另有 ' + keepN + ' 条已开启保护，会保留不动。\n' : '') +
      '只清空该账户的采集记录（日志与其他账户记录保留）。')) return;
    var ids = part.removable.map(function (r) { return r.id; });
    var removed = removeRecordIds(ids);
    if (ui.recAccount === ak && !keepN) ui.recAccount = 'all';
    if (ui.dashExpand === ak) ui.dashExpand = '';
    if (ak === activeAccountKey()) { S.materialAudit = null; S.lastScan = null; }
    recomputeGroups();
    log('info', '清空账户采集记录', '账户 ' + nm, '已清空 ' + removed + ' 条' + (keepN ? '；受保护保留 ' + keepN + ' 条' : ''), (keepN ? '已开启保护的记录不参与清空；' : '') + '只清空该账户的采集记录；日志与其他账户保留');
    S.rev++; saveNow(); render();
    toast('已清空账户“' + nm + '”的 ' + removed + ' 条采集记录' + (keepN ? '（' + keepN + ' 条受保护保留）' : ''), keepN ? 3600 : 2400);
  }

  // 清空“不是当前页面账户”的所有采集记录（采集页 / 账户看板）；已开启保护的记录会保留
  function clearOtherAccountRecords() {
    var ak = activeAccountKey();
    var list = allRecordList().filter(function (r) { return (r.accountKey || 'unknown') !== ak; });
    if (!list.length) { toast('没有其他账户的采集记录'); return; }
    var accs = accountOptions().filter(function (a) { return a.key !== ak; });
    var part = Core.partitionProtected(list);
    var keepN = part.kept.length;
    if (!part.removable.length) {
      toast('其他账户的 ' + list.length + ' 条记录都已开启保护，没有清空；要清空请先解除保护', 3800);
      return;
    }
    if (!confirm('确定清空其他 ' + accs.length + ' 个账户的 ' + part.removable.length + ' 条采集记录吗？\n' +
      (keepN ? '另有 ' + keepN + ' 条已开启保护（含手动分组里的），会保留不动。\n' : '') +
      '当前页面账户的记录会保留，日志保留。')) return;
    var ids = part.removable.map(function (r) { return r.id; });
    var removed = removeRecordIds(ids);
    if (ui.recAccount && ui.recAccount !== ak && ui.recAccount !== 'all') ui.recAccount = 'all';
    if (ui.dashExpand && ui.dashExpand !== ak) ui.dashExpand = '';
    recomputeGroups();
    log('warn', '清空其他账户采集记录', accs.length + ' 个账户', '已清空 ' + removed + ' 条' + (keepN ? '；受保护保留 ' + keepN + ' 条' : ''), (keepN ? '已开启保护的记录不参与清空；' : '') + '当前页面账户的记录保留；日志保留');
    S.rev++; saveNow(); render();
    toast('已清空其他账户的 ' + removed + ' 条采集记录（当前账户保留' + (keepN ? '，' + keepN + ' 条受保护保留' : '') + '）', keepN ? 3600 : 2400);
  }

  function clearRecords() {
    clearAccountRecords(activeAccountKey());
  }

  function resetAll() {
    var protN = allRecordList().filter(function (r) { return r.protected; }).length;
    if (!confirm('确定重置全部数据吗？采集记录、日志和设置都会被清除，且无法恢复。')) return;
    if (protN && !confirm('提醒：有 ' + protN + ' 条记录已开启保护。重置会连同受保护记录一起清除，确定继续吗？')) return;
    var keepRev = S.rev + 1;
    S = normalizeState(null);
    S.rev = keepRev;
    ui.tab = 'capture'; ui.diagText = null; ui.readingMaterials = null;
    log('warn', '重置全部数据', '-', '已重置', '');
    S.rev++; saveNow(); render();
    toast('已重置全部数据');
  }

  /* ------------------------------ 页面诊断 ------------------------------ */
  function exportDiagnostics() {
    var ver = '';
    try { ver = chrome.runtime.getManifest().version; } catch (e) {}
    var raw = Dom.pageDiagnostics(S.settings, { version: ver, lastScan: S.lastScan });
    var text = Core.buildDiagnosticsText(raw);
    ui.diagText = text;
    var copied = copyText(text);
    log('info', '导出页面诊断', location.pathname, '已生成（已脱敏，' + text.length + ' 字符）', copied ? '已复制到剪贴板' : '需手动复制');
    S.rev++; saveNow(); render();
    toast(copied ? '诊断文本已生成并复制（已脱敏），直接粘贴即可' : '诊断文本已生成，请在面板里手动复制文本框内容', 3600);
  }

  function diagCardHtml() {
    if (!ui.diagText) return '';
    return '<div class="qf-card" style="border-color:#bfdbfe;background:#f8fbff">' +
      '<div class="qf-split"><span class="qf-name">页面诊断（已脱敏）</span><span class="qf-small">' + esc(ui.diagText.length) + ' 字符</span></div>' +
      '<div class="qf-small qf-mt6">≥10 位长数字、长 token、邮箱已打码，URL 只保留路径（不含参数、账号、cookie、请求头）。把下面整段复制给开发者即可。</div>' +      '<textarea class="qf-textarea qf-mt6" id="qf-diag-text" readonly style="min-height:150px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:11px;line-height:1.45">' + esc(ui.diagText) + '</textarea>' +
      '<div class="qf-btns qf-mt6">' +
      '<button class="btn primary sm" data-act="diag-copy">复制诊断文本</button>' +
      '<button class="btn soft sm" data-act="diag-download">下载 .txt</button>' +
      '<button class="btn sm" data-act="diag-close">关闭</button></div></div>';
  }

  /* ------------------------------ 流速监控（v1.10.0） ------------------------------
   * 只读当前列表页已经渲染好的「消耗」列（Dom.scanPage + Core.monitorReadings），不点击任何按钮、不发请求。
   * 每隔 intervalSec 读一次，把 [时间, 累计消耗, 展示, 点击] 追加到该计划的 pts，
   * 用近 windowMin 分钟的消耗增量 ÷ 时间算流速（元/小时），再按规则判定 正常 / 变慢 / 停流。
   * 采样只发生在“开着追投任务 / 追投计划列表页”的标签页里；页面关了采样就停，不会假装有数据。
   * ---------------------------------------------------------------------------- */
  function emptyMonitor() { return { plans: {}, byAcc: {} }; }
  function normalizeMonitorMarks(raw) {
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
  function normalizeMonitorPlan(p) {
    p = p || {};
    var pts = [];
    (Array.isArray(p.pts) ? p.pts : []).forEach(function (pt) {
      if (!Array.isArray(pt) || !isFinite(pt[0]) || !isFinite(pt[1])) return;
      pts.push([+pt[0], +pt[1], isFinite(pt[2]) ? +pt[2] : -1, isFinite(pt[3]) ? +pt[3] : -1]);
    });
    pts.sort(function (a, b) { return a[0] - b[0]; });
    if (pts.length > 240) pts = pts.slice(pts.length - 240);
    var numOr = function (v, d) { return isFinite(v) ? +v : d; };
    var nullOrNum = function (v) { return (v == null || !isFinite(v)) ? null : +v; };
    var delSeen = {}, delMats = [];
    (Array.isArray(p.delMats) ? p.delMats : []).forEach(function (x) { x = String(x || ''); if (x && !delSeen[x]) { delSeen[x] = 1; delMats.push(x); } });
    return {
      k: String(p.k || ''), id: String(p.id || ''), name: String(p.name || ''),
      accountKey: p.accountKey || 'unknown', accountName: p.accountName || '未识别账户',
      recId: String(p.recId || ''), budget: numOr(p.budget, 0),
      statusText: String(p.statusText || ''),
      firstAt: +p.firstAt || (pts.length ? pts[0][0] : 0), lastAt: +p.lastAt || (pts.length ? pts[pts.length - 1][0] : 0),
      bornAt: +p.bornAt || 0, pts: pts,
      st: p.st || 'pending', stAt: +p.stAt || 0, note: String(p.note || ''),
      speed: numOr(p.speed, 0), peak: numOr(p.peak, 0), lastDelta: numOr(p.lastDelta, 0), showSpeed: (p.showSpeed == null || !isFinite(p.showSpeed)) ? null : +p.showSpeed,
      muted: !!p.muted, alertAt: +p.alertAt || 0, rebuiltAt: +p.rebuiltAt || 0, replacedBy: String(p.replacedBy || ''),
      lastCost: numOr(p.lastCost, pts.length ? pts[pts.length - 1][1] : 0),
      lastBid: nullOrNum(p.lastBid), lastRoi: nullOrNum(p.lastRoi), lastRoi1h: nullOrNum(p.lastRoi1h),
      actRoi: nullOrNum(p.actRoi), actRoi1h: nullOrNum(p.actRoi1h),
      delMats: delMats, delPlan: !!p.delPlan, marks: normalizeMonitorMarks(p.marks)
    };
  }
  // 给计划加一条动作标注（自动识别到的出价 / ROI / 预算变化，或手动标注）
  function monPushMark(p, mk) {
    if (!p.marks) p.marks = [];
    var t = +mk.t || Date.now();
    var m = {
      id: String(mk.id || ('m' + t.toString(36) + Math.random().toString(36).slice(2, 5))),
      t: t, auto: !!mk.auto, field: String(mk.field || ''), type: String(mk.type || 'other'),
      label: String(mk.label || '动作').slice(0, 16), text: String(mk.text || mk.label || '').slice(0, 160), note: String(mk.note || '').slice(0, 120),
      from: (mk.from == null || !isFinite(mk.from)) ? null : +mk.from,
      to: (mk.to == null || !isFinite(mk.to)) ? null : +mk.to
    };
    p.marks.push(m);
    p.marks.sort(function (a, b) { return a.t - b.t; });
    if (p.marks.length > 40) p.marks = p.marks.slice(p.marks.length - 40);
    return m;
  }
  // 当前账户全部计划的待删素材（去重）：用于“按待删素材勾选当前页”
  function monDelList(ak) {
    ak = ak || activeAccountKey();
    var seen = {}, out = [];
    monPlans(ak).forEach(function (p) {
      if (p.replacedBy) return;
      (p.delMats || []).forEach(function (id) { if (!seen[id]) { seen[id] = 1; out.push(id); } });
    });
    return out;
  }
  function normalizeMonitor(raw) {
    raw = raw || {};
    var out = emptyMonitor();
    var plans = (raw.plans && typeof raw.plans === 'object') ? raw.plans : {};
    Object.keys(plans).forEach(function (k) {
      var p = plans[k];
      if (!p || typeof p !== 'object') return;
      p.k = k;
      out.plans[k] = normalizeMonitorPlan(p);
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
  function monCfg() {
    return (Core && Core.monitorConfig) ? Core.monitorConfig(S && S.settings && S.settings.monitor) : Object.assign({}, DEFAULT_SETTINGS.monitor);
  }
  function monTimeLabel(ts, withDate) {
    if (!ts) return '-';
    var d = new Date(ts);
    if (withDate) return (d.getMonth() + 1) + '-' + d.getDate() + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
  }
  function monMoney(n) {
    n = Number(n) || 0;
    var s = (Math.round(n * 100) / 100).toFixed(2), parts = s.split('.');
    parts[0] = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    return parts.join('.');
  }
  // 监控计划按“任务名 + 账户”对回任务记录（追投任务名默认与复刻任务同名）
  function monFindRecordId(name, ak) {
    var key = nameKeyNorm(name);
    if (!key) return '';
    var hit = '';
    (S.order || []).forEach(function (id) {
      if (hit) return;
      var r = S.records[id];
      if (r && (r.accountKey || 'unknown') === (ak || 'unknown') && nameKeyNorm(r.name) === key) hit = id;
    });
    return hit;
  }
  // 监控页状态筛选（小面板与批量选待删共用）
  function monFilterPlans(list, f) {
    f = f || 'all';
    return (list || []).filter(function (p) {
      if (p.replacedBy || p.muted) return f === 'all';
      if (f === 'all') return true;
      if (f === 'bad') return Core.monitorIsBad(p.st);
      if (f === 'other') return !(p.st === 'dead' || p.st === 'slow' || p.st === 'pending' || p.st === 'normal');
      return p.st === f;
    });
  }
  // 当前账户待删计划（delPlan=true 的监控计划）
  function monDelPlanList(ak) {
    return monPlans(ak || activeAccountKey()).filter(function (p) { return !!p.delPlan; });
  }
  function monPlanRank(p) {
    if (p.replacedBy || p.muted) return 9;
    return (Core && Core.monitorRank) ? Core.monitorRank(p.st) : 5;
  }
  function monPlans(ak) {
    var arr = Object.keys(S.monitor.plans).map(function (k) { return S.monitor.plans[k]; });
    if (ak) arr = arr.filter(function (p) { return (p.accountKey || 'unknown') === ak; });
    arr.sort(function (a, b) {
      var ra = monPlanRank(a), rb = monPlanRank(b);
      if (ra !== rb) return ra - rb;
      return (b.lastAt || 0) - (a.lastAt || 0);
    });
    return arr;
  }
  // 按当前规则把所有计划重算一遍（改规则后调用；不触发新的弹窗提醒）
  function monRejudge() {
    var cfg = monCfg(), now = Date.now();
    Object.keys(S.monitor.plans).forEach(function (k) {
      var p = S.monitor.plans[k];
      // 改规则后按新规则重新判一遍：不带上次状态（不受恢复阈值迟滞影响）
      var j = Core.monitorJudge({ pts: p.pts, bornAt: p.bornAt, budget: p.budget, statusText: p.statusText, prevSt: '' }, cfg, now);
      if (j.st !== p.st) { p.st = j.st; p.stAt = p.lastAt || now; }
      p.note = j.note; p.speed = j.speed; p.peak = j.peak; p.lastDelta = j.delta; p.showSpeed = j.showSpeed;
    });
  }
  function monSample(opts) {
    opts = opts || {};
    if (!S) return { ok: false, error: '状态未就绪' };
    var cfg = monCfg();
    if (!opts.manual && !cfg.enabled) return { ok: false, error: '监控已关闭' };
    try { syncAccountFromPage(); } catch (e) {}
    var acc = activeAccountInfo();
    var ak = activeAccountKey();
    var now = Date.now();
    var res = Dom.scanPage(S.settings);
    if (!res || !res.ok) {
      ui.monErr = (res && res.error) ? String(res.error).slice(0, 130) : '当前页面没有识别到可监控的列表';
      if (opts.manual) { saveNow(); render(); toast('这个页面读不到消耗：' + ui.monErr.slice(0, 70), 4400); }
      return { ok: false, error: ui.monErr };
    }
    var read = Core.monitorReadings(res.records, res.headers);
    if (!read.col.cost) {
      ui.monErr = '当前页面的表头里没有「消耗」列（认到的表头：' + (res.headers || []).join(' / ').slice(0, 70) + '）';
      if (opts.manual) { saveNow(); render(); toast('表头里没有「消耗」列：监控只在追投任务列表 / 追投计划列表页有效', 4600); }
      return { ok: false, error: ui.monErr };
    }
    if (!read.rows.length) {
      ui.monErr = '这一页有「消耗」列，但没解析出带消耗的计划行（可能还在加载，或这一页全是汇总行）';
      if (opts.manual) { saveNow(); render(); toast(ui.monErr, 4200); }
      return { ok: false, error: ui.monErr };
    }
    ui.monErr = '';
    var alerted = [], seen = {}, autoMarked = [];
    read.rows.forEach(function (row) {
      var key = row.planId ? ('p:' + row.planId) : ('n:' + ak + ':' + row.name);
      if (seen[key]) return; seen[key] = 1;
      var p = S.monitor.plans[key];
      if (!p) {
        p = normalizeMonitorPlan({ k: key, id: row.planId, name: row.name, accountKey: ak, accountName: acc.name || '未识别账户', firstAt: now, pts: [] });
        p.st = 'pending'; p.stAt = now;
      }
      p.name = row.name || p.name;
      p.id = row.planId || p.id;
      p.accountKey = ak;
      p.accountName = acc.name || p.accountName || '未识别账户';
      // 自动动作标注：出价 / ROI 目标 / 预算和上一次采样相比变了，就记一条动作（第一次读到只当基线）
      var autoMarks = Core.monitorAutoMarks(
        { bid: p.lastBid, roi: p.lastRoi, roi1h: p.lastRoi1h, budget: (p.budget > 0 ? p.budget : null) },
        { bid: row.bid, roi: row.roi, roi1h: row.roi1h, budget: (row.budget != null && row.budget > 0) ? row.budget : null },
        now
      );
      if (autoMarks.length) {
        autoMarks.forEach(function (mk) { monPushMark(p, mk); autoMarked.push({ name: p.name || p.id, mk: mk }); });
      }
      if (row.bid != null) p.lastBid = row.bid;
      if (row.roi != null) p.lastRoi = row.roi;
      if (row.roi1h != null) p.lastRoi1h = row.roi1h;
      // 实际 ROI（页面指标列）：每轮采样按当前页读数；页面没有该列或为 '-' 时置空
      p.actRoi = row.actRoi == null ? null : row.actRoi;
      p.actRoi1h = row.actRoi1h == null ? null : row.actRoi1h;
      if (row.budget != null && row.budget > 0) p.budget = row.budget;
      if (row.statusText) p.statusText = row.statusText;
      var born = Core.monitorBornMs(row.createdText, now);
      if (born) p.bornAt = born;
      var show = row.show == null ? -1 : row.show, clicks = row.clicks == null ? -1 : row.clicks;
      var last = p.pts[p.pts.length - 1];
      if (last && now - last[0] < 20000) { last[0] = now; last[1] = row.cost; last[2] = show; last[3] = clicks; }
      else p.pts.push([now, row.cost, show, clicks]);
      var keepFrom = now - cfg.keepMin * 60000;
      while (p.pts.length > 2 && p.pts[0][0] < keepFrom) p.pts.shift();
      if (p.pts.length > 240) p.pts = p.pts.slice(p.pts.length - 240);
      if (!p.firstAt) p.firstAt = now;
      p.lastAt = now; p.lastCost = row.cost;
      p.recId = monFindRecordId(p.name, ak);
      var prevSt = p.st;
      var j = Core.monitorJudge({ pts: p.pts, bornAt: p.bornAt, budget: p.budget, statusText: p.statusText, prevSt: prevSt }, cfg, now);
      p.st = j.st; p.note = j.note; p.speed = j.speed; p.peak = j.peak; p.lastDelta = j.delta; p.showSpeed = j.showSpeed;
      if (j.st !== prevSt) p.stAt = now;
      // 告警：新进入异常 + 不在冷却期内（避免阈值附近来回触发时反复写日志/弹窗）
      var cooled = !p.alertAt || (now - p.alertAt >= (cfg.cooldownMin || 0) * 60000);
      if (Core.monitorIsBad(j.st) && !Core.monitorIsBad(prevSt) && !p.muted && !p.replacedBy && cooled) {
        p.alertAt = now;
        alerted.push({ p: p, j: j, prevSt: prevSt });
      }
      S.monitor.plans[key] = p;
    });
    // 重建后新计划出现：把点过「重建」的老计划标为“已重建 → 新计划”
    Object.keys(S.monitor.plans).forEach(function (k) {
      var p = S.monitor.plans[k];
      if (!p.rebuiltAt || p.replacedBy || seen[k]) return;
      var better = '';
      Object.keys(S.monitor.plans).forEach(function (k2) {
        if (k2 === k) return;
        var q = S.monitor.plans[k2];
        if (!q || q.accountKey !== p.accountKey) return;
        if (nameKeyNorm(q.name) !== nameKeyNorm(p.name)) return;
        if ((q.firstAt || 0) >= p.rebuiltAt - 5000 && q.lastAt >= now - 120000) better = k2;
      });
      if (better) p.replacedBy = better;
    });
    // 清理太久没再出现的计划（12 小时）与超出上限的（最多 300 个）
    Object.keys(S.monitor.plans).forEach(function (k) {
      var p = S.monitor.plans[k];
      if ((p.lastAt || 0) < now - 12 * 3600 * 1000) delete S.monitor.plans[k];
    });
    var keys = Object.keys(S.monitor.plans);
    if (keys.length > 300) {
      keys.sort(function (a, b) { return (S.monitor.plans[a].lastAt || 0) - (S.monitor.plans[b].lastAt || 0); });
      keys.slice(0, keys.length - 300).forEach(function (k) { delete S.monitor.plans[k]; });
    }
    S.monitor.byAcc[ak] = { at: now, name: acc.name || '未识别账户', count: read.rows.length, err: '',
      cols: { cost: read.col.cost || '', actRoi: read.col.actRoi || '', actRoi1h: read.col.actRoi1h || '' } };
    if (autoMarked.length) {
      log('info', '监控到页面参数变化（自动标注）', autoMarked.slice(0, 3).map(function (x) { return x.name; }).join('、') + (autoMarked.length > 3 ? ' 等 ' : ''),
        autoMarked.slice(0, 4).map(function (x) { return x.mk.label + ' ' + x.mk.text; }).join('；'),
        '采样时自动比对列表页的出价 / ROI 目标 / 预算列，变了就记成动作标注并画在走势上；之后看消耗有没有重新起来');
    }
    if (alerted.length) {
      var names = alerted.map(function (x) { return x.p.name; });
      var hasDead = alerted.some(function (x) { return x.j.st === 'dead'; });
      var hasSlow = alerted.some(function (x) { return x.j.st === 'slow'; });
      log('warn', '流速异常（需重建）', names.slice(0, 3).join('、') + (names.length > 3 ? ' 等 ' : '') + names.length + ' 个',
        (hasDead ? '停流 ' + alerted.filter(function (x) { return x.j.st === 'dead'; }).length + ' 个' : '') +
        (hasDead && hasSlow ? '；' : '') + (hasSlow ? '变慢 ' + alerted.filter(function (x) { return x.j.st === 'slow'; }).length + ' 个' : ''),
        alerted.map(function (x) { return x.p.name + '：' + x.j.note; }).join('；').slice(0, 320) + '｜可在「监控」页点「重建」加入追投队列；扩展不会自动提交');
    }
    S.rev++; saveNow();
    if (alerted.length) {
      toast('流速异常：' + names.slice(0, 2).join('、') + (names.length > 2 ? ' 等 ' + names.length + ' 个' : '') + '，到「监控」页可一键重建', 5400);
      render();
    } else if (opts.manual || (!ui.minimized && ui.tab === 'monitor')) {
      if (autoMarked.length) toast('检测到动作：' + autoMarked.slice(0, 2).map(function (x) { return x.mk.label + '（' + x.mk.text + '）'; }).join('、') + (autoMarked.length > 2 ? ' 等 ' + autoMarked.length + ' 条' : '') + '，已标在监控走势上', 4600);
      render();
    }
    return { ok: true, count: read.rows.length, alerted: alerted.length, marks: autoMarked.length };
  }
  var monTimer = null, monLastTry = 0, monBusy = false;
  var selTimer = null, selSeen = {}, selAccSig = '', selTickBusy = false; // v1.14.0：页面勾选自动入队（仅内存，按当前选中集合做边沿触发）
  function monAutoTick() {
    if (!S || !S.settings) return;
    if (monBusy) return;
    var cfg = monCfg();
    if (!cfg.enabled) return;
    var now = Date.now();
    if (now - monLastTry < cfg.intervalSec * 1000) return;
    // 不打断正在进行的操作：素材读取/勾选、追投填数、手动读取浮层，以及打开的下拉 / 正在输入
    if (ui.investing || ui.readingMaterials || ui.checkingMaterials || manual.active) return;
    try {
      if (root.QFSearchSelect && shadow && shadow.querySelector('.qfx-pop.open')) return;
      var ae = shadow && shadow.activeElement;
      if (ae && ae.tagName && /^(INPUT|TEXTAREA|SELECT)$/.test(ae.tagName)) return;
    } catch (e) {}
    if (!document.querySelector('table')) return;
    monLastTry = now;
    monBusy = true;
    try { monSample({ auto: true }); } catch (e) { try { console.error('QF monitor error', e); } catch (e2) {} }
    monBusy = false;
  }
  function monStart() {
    if (monTimer) return;
    monTimer = setInterval(monAutoTick, 10000);
  }

  /* ------------------------ v1.14.0：追投任务列表页勾选 → 自动加入待创建追投队列 ------------------------ */
  function selRememberCurrent() {
    selSeen = {};
    try {
      var r = Dom.scanCheckedPlans(S.settings);
      if (r && r.ok) (r.selected || []).forEach(function (x) { selSeen[x.key] = 1; });
    } catch (e) {}
  }
  function selAutoTick() {
    if (!S || !wrap || selTickBusy) return;
    if (S.settings.autoQueueOnSelect === false) { selSeen = {}; selAccSig = ''; return; }
    if (ui.investing || ui.readingMaterials || ui.checkingMaterials || manual.active || ui.calibTarget || ui.askFill) return;
    if (document.hidden) return;
    try {
      if (shadow && shadow.querySelector('.qfx-pop.open')) return;
      var ae = document.activeElement;
      if (ae && (ae.tagName === 'TEXTAREA' || (ae.tagName === 'INPUT' && !/checkbox|radio/i.test(ae.type || '')))) return;
    } catch (e) {}
    var res;
    try { res = Dom.scanCheckedPlans(S.settings); } catch (eScan) { return; }
    if (!res || !res.ok) { selAccSig = ''; selSeen = {}; return; }
    syncAccountFromPage();
    var ak = activeAccountKey();
    if (selAccSig !== ak) { selAccSig = ak; selSeen = {}; }
    var curSel = res.selected || [];
    if (!curSel.length) { selSeen = {}; return; }
    var newOnes = curSel.filter(function (x) { return !selSeen[x.key]; });
    var curMap = {};
    curSel.forEach(function (x) { curMap[x.key] = 1; });
    if (!newOnes.length) { selSeen = curMap; return; }
    selSeen = curMap;
    selTickBusy = true;
    try {
      var byPid = {}, byName = {};
      Object.keys(S.records || {}).forEach(function (id) {
        var r = S.records[id];
        if (!r || (r.accountKey || 'unknown') !== ak) return;
        if (r.planId) byPid[String(r.planId)] = id;
        if (r.name) { var nk = nameKeyNorm(r.name); if (!byName[nk]) byName[nk] = id; }
      });
      var added = [], dupN = 0, noMat = [], noRec = [], delSkip = 0;
      var monPlans = (S.monitor && S.monitor.plans) || {};
      newOnes.forEach(function (it) {
        var mp = it.planId ? monPlans['p:' + it.planId] : null;
        if (mp && mp.delPlan) { delSkip++; return; }
        var rec = (it.planId && S.records[it.planId]) || null;
        if (rec && (rec.accountKey || 'unknown') !== ak) rec = null;
        if (!rec && it.planId && byPid[String(it.planId)]) rec = S.records[byPid[String(it.planId)]] || null;
        if (!rec && it.name) { var nk2 = nameKeyNorm(it.name); if (byName[nk2]) rec = S.records[byName[nk2]] || null; }
        if (!rec || (rec.accountKey || 'unknown') !== ak) { noRec.push(it.name || it.planId || it.key); return; }
        if (!(rec.materialIds || []).length) { noMat.push(rec.name || rec.id); return; }
        var dup = (S.queue || []).some(function (q) { return (q.accountKey || 'unknown') === ak && q.recordId === rec.id && q.mode === 'cost' && (q.status === 'pending' || q.status === 'filled' || q.status === 'filling'); });
        if (dup) { dupN++; return; }
        if (addToQueue(rec.id, 'cost', 'auto', true, { note: '页面勾选自动入队' })) added.push(rec.name || rec.id);
        else dupN++;
      });
      var extraTxt = '';
      if (dupN) extraTxt += '已在队列 ' + dupN + ' 个';
      if (delSkip) extraTxt += (extraTxt ? '、' : '') + '已标待删跳过 ' + delSkip + ' 个';
      if (noRec.length) extraTxt += (extraTxt ? '、' : '') + '没对上记录 ' + noRec.length + ' 个';
      if (noMat.length) extraTxt += (extraTxt ? '、' : '') + '记录缺素材ID ' + noMat.length + ' 个';
      if (added.length) {
        log('info', '页面勾选自动入队', '追投任务列表', '已自动加入 ' + added.length + ' 个任务（控成本 · 待创建，当前账户共 ' + queueOfAccount(ak).length + ' 条）',
          '任务：' + added.join('、') + (extraTxt ? '；' + extraTxt : '') + '；只加入队列，不会自动开始，也不点提交；到素材页小面板「追投」点“开始 / 继续队列”。');
        toast('已自动把页面勾选的 ' + added.length + ' 个任务加入追投队列（控成本，待创建）' + (extraTxt ? '；' + extraTxt : ''), 4800);
      } else if (extraTxt) {
        var miss = noRec.length || noMat.length;
        var msg = miss
          ? '页面上新勾选的 ' + newOnes.length + ' 个任务没能自动入队：' +
            (noRec.length ? '没对上任务记录 ' + noRec.length + ' 个（先到采集页采集）' : '') +
            (noMat.length ? (noRec.length ? '；' : '') + '记录缺素材ID ' + noMat.length + ' 个' : '')
          : '页面新勾选的 ' + newOnes.length + ' 个任务：' + extraTxt + '，没有重复加入队列';
        log(miss ? 'warn' : 'info', '页面勾选自动入队', '追投任务列表', '未加入：' + extraTxt,
          (noRec.length ? '没对上记录：' + noRec.slice(0, 8).join('、') + (noRec.length > 8 ? ' 等' : '') + '；' : '') +
          (noMat.length ? '记录缺素材ID：' + noMat.slice(0, 8).join('、') + (noMat.length > 8 ? ' 等' : '') + '；' : '') +
          (delSkip ? '已标待删的计划会跳过；' : '') + '不点页面任何按钮；请先采集对应任务或补读素材ID，再勾选 / 重试。');
        toast(msg, 5200);
      }
      if (added.length || noRec.length || noMat.length) { S.rev++; saveNow(); render(); }
    } finally { selTickBusy = false; }
  }
  function selStart() {
    if (selTimer) return;
    selTimer = setInterval(selAutoTick, 1600);
  }
  function monSparkSvg(p, now, minutes, w, h) {
    var from = now - minutes * 60000;
    var pts = (p.pts || []).filter(function (x) { return x[0] >= from - 60000; });
    if (pts.length < 2) return '<span class="qf-small qf-mon-nospark">数据还少，<br>再采几次就有曲线</span>';
    var t0 = Math.max(from, pts[0][0]), t1 = Math.max(now, pts[pts.length - 1][0]);
    var c0 = pts[0][1], c1 = pts[pts.length - 1][1];
    var flat = (c1 - c0) < 0.005;
    var spanC = Math.max(0.01, c1 - c0), spanT = Math.max(60000, t1 - t0), padY = 4;
    var xy = pts.map(function (x) {
      var px = 2 + (x[0] - t0) / spanT * (w - 4);
      var py = flat ? h / 2 : (h - padY - (x[1] - c0) / spanC * (h - padY * 2));
      return [Math.round(px * 10) / 10, Math.round(py * 10) / 10];
    });
    var d = xy.map(function (q, i) { return (i ? 'L' : 'M') + q[0] + ' ' + q[1]; }).join(' ');
    // 动作标注：在走势上画一根小竖线，方便对照“改完之后有没有开始涨”
    var marksSvg = '';
    (p.marks || []).forEach(function (mk) {
      if (mk.t < t0 || mk.t > t1) return;
      var mx = 2 + (mk.t - t0) / spanT * (w - 4);
      mx = Math.max(2, Math.min(w - 2, Math.round(mx * 10) / 10));
      marksSvg += '<line class="mark" x1="' + mx + '" y1="2" x2="' + mx + '" y2="' + (h - padY) + '"/>';
    });
    return '<svg class="qf-spark" width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + ' ' + h + '" aria-hidden="true">' +
      '<line class="base" x1="2" y1="' + (h - padY) + '" x2="' + (w - 2) + '" y2="' + (h - padY) + '"/>' +
      marksSvg +
      '<path class="curve" d="' + d + '"/></svg>';
  }
  function monCfgInputsHtml(cfg) {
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
    return '<div class="qf-card qf-mt6"><div class="qf-grid2">' + fields.map(function (f) {
      return '<div><div class="qf-label" style="margin-bottom:2px">' + esc(f[1]) + '</div>' +
        '<input class="qf-inp" type="number" data-act="mon-cfg" data-key="' + f[0] + '" min="' + f[2] + '" max="' + f[3] + '" value="' + esc(String(f[4])) + '"></div>';
    }).join('') + '</div>' +
      '<div class="qf-small qf-mt6">改完立刻按新规则重算。默认：每 300 秒（5 分钟）读一次；近 5 分钟流速低于自身峰速 30%（连续两个窗口）算「变慢」；近 10 分钟消耗一点没涨算「停流」；新建 20 分钟内只观察不判；同一计划告警后 30 分钟内不重复提醒；异常恢复要回到峰速 45% 才算正常；峰速低于 20 元/时的低量计划只判停流不判变慢。</div></div>';
  }
  // 监控卡片：实际 ROI（支付 / 1小时）与目标对照
  function monRoiLineHtml(p) {
    var a = p.actRoi, a1 = p.actRoi1h;
    if (a == null && a1 == null) {
      return '<div class="qf-small qf-mt6">实际ROI：本页没读到（支持「调控支付ROI / 调控1小时净成交ROI / 整体支付ROI」列）</div>';
    }
    var out = '';
    if (a != null) {
      out += '<span class="qf-badge blue" title="页面实际支付ROI' + (p.lastRoi != null ? '；目标 ' + esc(Core.monitorRoiText(p.lastRoi)) : '') + '">实际支付ROI <b>' + esc(Core.monitorRoiText(a)) + '</b>' +
        (p.lastRoi != null ? '<span style="font-weight:400"> / 目标 ' + esc(Core.monitorRoiText(p.lastRoi)) + '</span>' : '') + '</span>';
    }
    if (a1 != null) {
      out += '<span class="qf-badge blue" title="页面实际1小时净成交ROI' + (p.lastRoi1h != null ? '；目标 ' + esc(Core.monitorRoiText(p.lastRoi1h)) : '') + '">实际1小时ROI <b>' + esc(Core.monitorRoiText(a1)) + '</b>' +
        (p.lastRoi1h != null ? '<span style="font-weight:400"> / 目标 ' + esc(Core.monitorRoiText(p.lastRoi1h)) + '</span>' : '') + '</span>';
    }
    return '<div class="qf-row qf-mt6">' + out + '</div>';
  }
  function renderMonitor() {
    var cfg = monCfg();
    var ak = activeAccountKey();
    var now = Date.now();
    var all = monPlans(ak);
    var bad = all.filter(function (p) { return !p.replacedBy && !p.muted && Core.monitorIsBad(p.st); });
    var cnt = { dead: 0, slow: 0, pending: 0, normal: 0, other: 0 };
    all.forEach(function (p) {
      if (p.replacedBy || p.muted) return;
      if (p.st === 'dead') cnt.dead++;
      else if (p.st === 'slow') cnt.slow++;
      else if (p.st === 'pending') cnt.pending++;
      else if (p.st === 'normal') cnt.normal++;
      else cnt.other++;
    });
    var byA = (S.monitor.byAcc || {})[ak] || null;
    var stale = !!(byA && byA.at && (now - byA.at) > Math.max(180000, cfg.intervalSec * 3 * 1000));
    var roiColsHint = '';
    if (byA && byA.cols) {
      var cok = [];
      if (byA.cols.actRoi) cok.push('实际支付ROI「' + byA.cols.actRoi + '」');
      if (byA.cols.actRoi1h) cok.push('实际1小时ROI「' + byA.cols.actRoi1h + '」');
      roiColsHint = ' · 实际ROI列：' + (cok.length ? esc(cok.join('、')) : '<span class="qf-mon-bad">没识别到（支持「调控支付ROI / 调控1小时净成交ROI / 整体支付ROI」）</span>');
    }
    var h = [];
    h.push('<div class="qf-sec"><div class="qf-sec-title">流速监控' + hint('<span class="hint">只读列表页的「消耗」列算消耗速度，不点页面</span>') + '</div>');
    var monFilter = ui.monFilter || 'all';
    h.push('<div class="qf-btns">' +
      '<button class="btn ' + (cfg.enabled ? 'soft' : '') + ' sm" data-act="mon-toggle" title="开启/关闭自动采样">' + (cfg.enabled ? '监控：已开启' : '监控：已关闭') + '</button>' +
      '<button class="btn primary sm" data-act="mon-sample" title="马上读一次当前列表页的消耗并更新流速">立即采样一次</button>' +
      '<button class="qf-chip' + (monFilter === 'bad' ? ' active' : '') + '" data-act="mon-only">只看异常（' + bad.length + '）</button>' +
      '<button class="btn sm" data-act="mon-cfg-open">' + (ui.monCfgOpen ? '收起规则' : '监控规则') + '</button>' +
      '</div>');
    if (ui.monCfgOpen) h.push(monCfgInputsHtml(cfg));
    if (ui.checkingMaterials && (ui.checkingMaterials.delMode || ui.checkingMaterials.planMode)) {
      h.push('<div class="qf-alert info qf-mt6"><b>正在' + (ui.checkingMaterials.planMode ? '按待删计划勾选当前页' : '按待删素材逐个勾选') + '：</b>' + ui.checkingMaterials.done + ' / ' + ui.checkingMaterials.total + (ui.checkingMaterials.current ? '（' + esc(String(ui.checkingMaterials.current).slice(0, 24)) + '）' : '') + '</div>');
    }
    // 采样状态
    if (byA && byA.at) {
      h.push('<div class="qf-small qf-mt6">上次采样 <b>' + esc(monTimeLabel(byA.at)) + '</b> · 本页 ' + byA.count + ' 条 · 每 ' + cfg.intervalSec + ' 秒自动读一次（只读当前筛选页，不替你翻页）' +
        (stale ? ' · <span class="qf-mon-bad">已 ' + Math.round((now - byA.at) / 60000) + ' 分钟没采到新数据（列表页关了或停在其他页）</span>' : '') + roiColsHint + '</div>');
    } else {
      h.push('<div class="qf-small qf-mt6">本账户还没采样过：停在「追投任务列表 / 追投计划列表」页' + (cfg.enabled ? '，每 ' + cfg.intervalSec + ' 秒自动读一次当前页消耗' : '，点「立即采样一次」或先开启监控') + '。</div>');
    }
    if (!cfg.enabled) h.push(hint('<div class="qf-small qf-mt6">监控已关闭：不会自动采样；已有采样和告警保留。</div>'));
    if (ui.monErr) h.push('<div class="qf-alert warn qf-mt6"><b>当前页面没采到：</b>' + esc(ui.monErr) + '</div>');
    if (bad.length) {
      h.push('<div class="qf-alert danger qf-mt6"><b>' + bad.length + ' 个计划流速异常（' +
        (cnt.dead ? '停流 ' + cnt.dead + ' 个' : '') + (cnt.dead && cnt.slow ? '，' : '') + (cnt.slow ? '变慢 ' + cnt.slow + ' 个' : '') +
        '）：</b>点下面每条计划的「重建」把它加进追投队列（控成本），再去「追投」页点开始并逐条核对提交；扩展不会自动提交。</div>');
    }
    var delTotal = monDelList(ak);
    var delPlanList = monDelPlanList(ak);
    var list = monFilterPlans(all, monFilter);
    var badAllN = all.filter(function (p) { return Core.monitorIsBad(p.st); }).length;
    if (all.length) {
      var monStChips = [
        ['all', '全部 ' + all.length, 'gray'],
        ['dead', '停流 ' + cnt.dead, 'red'],
        ['slow', '变慢 ' + cnt.slow, 'amber'],
        ['pending', '观察中 ' + cnt.pending, 'blue'],
        ['normal', '正常 ' + cnt.normal, 'green'],
        ['other', '其他 ' + cnt.other, 'gray']
      ];
      h.push('<div class="qf-row qf-mt6">' + monStChips.map(function (c) {
        return '<button class="qf-badge ' + c[2] + ' qf-mon-st' + (monFilter === c[0] ? ' active' : '') + '" data-act="mon-st" data-st="' + c[0] + '" title="点一下只看这一类，再点一次回到全部">' + esc(c[1]) + '</button>';
      }).join('') + '</div>');
      h.push('<div class="qf-btns qf-mt6">' +
        '<button class="btn sm" data-act="mon-plan-all" title="把当前筛选出来的 ' + list.length + ' 个计划全标成待删计划">全选当前筛选（' + list.length + '）</button>' +
        '<button class="btn sm" data-act="mon-plan-bad" title="把本账户全部异常计划（停流+变慢，含已忽略/已重建）标成待删计划">全选异常（' + badAllN + '）</button>' +
        (delPlanList.length ? '<button class="btn sm" data-act="mon-plan-none">取消待删标记（' + delPlanList.length + '）</button>' : '') +
        '</div>');
      h.push('<div class="qf-card qf-mt6"><div class="qf-split"><span class="qf-small">待删计划：<b>' + delPlanList.length + '</b> 个（整条追投任务/计划）</span><span class="qf-row">' +
        '<button class="btn soft sm" data-act="mon-check-plan"' + (delPlanList.length && !ui.checkingMaterials && !ui.investing && !ui.readingMaterials ? '' : ' disabled') + ' title="停在千川「追投任务列表」页（行首有复选框那页）点它：按计划ID把待删计划的行勾上；不点删除">按待删计划勾选当前页</button>' +
        '</span></div><div class="qf-small qf-mt6">在卡片右上角勾「待删」，或点上面「全选当前筛选 / 全选异常」；停在千川「追投任务列表」页点上面按钮：扩展只勾待删计划的行，并会取消页面上其他已勾选的计划（防误删）；核对后由你自己点删除。扩展绝不点删除/确认。</div></div>');
      h.push('<div class="qf-card qf-mt6"><div class="qf-split"><span class="qf-small">待删素材：<b>' + delTotal.length + '</b> 个（本账户所有计划的待删清单，已去重）</span><span class="qf-row">' +
        '<button class="btn soft sm" data-act="mon-check-del"' + (delTotal.length && !ui.checkingMaterials && !ui.investing ? '' : ' disabled') + ' title="停在千川素材 / 关闭素材列表页（有复选框那页）点它">按待删素材勾选当前页</button>' +
        (delTotal.length ? '<button class="btn sm" data-act="mon-clear-del">清空待删清单</button>' : '') +
        '</span></div>' +
        '<div class="qf-small qf-mt6">展开卡片下的「素材 / 待删」勾选要删的素材：①停在千川素材列表页点上面按钮，扩展只把待删素材逐个勾上（不动你已勾的其他素材）；②点「重建」默认不带上待删素材。删除 / 关闭仍由你自己点。</div></div>');
    }
    if (!all.length) {
      h.push('<div class="qf-empty"><b>还没有监控到计划</b>停在千川「追投任务列表 / 追投计划列表」页（筛选好你要看的视图），' +
        '监控会每 ' + cfg.intervalSec + ' 秒只读一次当前页的「消耗」列。<br>计划超过一页时，先筛选（例如只看调控中）再翻页看；采样只读当前筛选页，不会替你点翻页。</div>');
    } else if (!list.length) {
      var fl = monFilter === 'bad' ? '停流 / 变慢' : (monFilter === 'other' ? '其他状态（预算跑完 / 暂停 / 审核 / 结束）' : ({ dead: '停流', slow: '变慢', pending: '观察中', normal: '正常' }[monFilter] || ''));
      h.push('<div class="qf-empty"><b>当前筛选下没有计划</b>' + (monFilter === 'bad' ? '当前 ' + all.length + ' 个计划里没有停流 / 变慢的；点「只看异常」可切回全部。' : '没有「' + fl + '」状态的计划；点上面的「全部」或再点一次状态徽标回到全部。') + '</div>');
    }
    list.forEach(function (p) {
      var rec = p.recId ? S.records[p.recId] : null;
      var isBad = Core.monitorIsBad(p.st) && !p.replacedBy && !p.muted;
      var lab = p.replacedBy ? '已重建' : (p.muted ? '已忽略' : Core.monitorStatusLabel(p.st));
      var cls = (p.replacedBy || p.muted) ? 'gray' : Core.monitorStatusClass(p.st);
      h.push('<div class="qf-card qf-mt6' + (isBad ? ' qf-mon-card-bad' : '') + (p.delPlan ? ' qf-mon-del-plan' : '') + '" data-mon-key="' + esc(p.k) + '">');
      h.push('<div class="qf-split"><span class="qf-name" style="font-size:12.5px">' + esc(String(p.name || p.id).slice(0, 46)) + '</span><span class="qf-row">' +
        '<label class="qf-small qf-row qf-mon-delchk' + (p.delPlan ? ' qf-mon-bad' : '') + '" title="勾上 = 待删计划：停在千川「追投任务列表」页点「按待删计划勾选当前页」会把这个计划的行勾上；删除由你自己点"><input type="checkbox" data-act="mon-del-plan" data-key="' + esc(p.k) + '"' + (p.delPlan ? ' checked' : '') + '> 待删</label>' +
        '<span class="qf-badge ' + cls + '">' + esc(lab) + '</span></span></div>');
      h.push('<div class="qf-row qf-mt6">' +
        (rec && rec.manualGroup ? '<span class="qf-badge blue">' + esc(rec.manualGroup) + '</span>' : '') +
        (p.statusText ? '<span class="qf-small">状态：' + esc(p.statusText) + '</span>' : '') +
        (p.id ? '<span class="qf-small qf-mono" title="计划ID ' + esc(p.id) + '">ID ' + esc(String(p.id).slice(-8)) + '</span>' : '') +
        '</div>');
      var speed = p.speed || 0;
      h.push('<div class="qf-mon-flow qf-mt6"><div class="qf-grow">' +
        '<span class="qf-mon-speed">' + esc(Core.monitorSpeedText(speed)) + '</span><span class="qf-small"> 元/时（近 ' + cfg.windowMin + ' 分钟 ' + (p.lastDelta >= 0 ? '+' : '') + esc(monMoney(p.lastDelta).replace(/\.00$/, '')) + ' 元）</span>' +
        '<div class="qf-small">自身峰速 ' + esc(Core.monitorSpeedText(p.peak || 0)) + ' 元/时' +
        (p.showSpeed != null ? ' · 展示 ' + esc(Core.monitorSpeedText(p.showSpeed)) + ' 次/时' : '') + '</div></div>' +
        monSparkSvg(p, now, 60, 118, 30) + '</div>');
      var budget = p.budget || 0, cost = p.lastCost || 0;
      if (budget > 0) {
        var pct = Math.max(0, Math.min(100, Math.round(cost / budget * 100)));
        var remain = Core.monitorRemainMin(budget, cost, speed);
        h.push('<div class="qf-mt6"><div class="qf-split"><span class="qf-small">消耗 <b>' + esc(monMoney(cost)) + '</b> / 预算 ' + esc(monMoney(budget)) + '（' + pct + '%）</span>' +
          (remain != null && !Core.monitorIsBad(p.st) ? '<span class="qf-small">按当前流速还能跑' + esc(Core.monitorDurationText(remain)) + '</span>' : '') + '</div>' +
          '<div class="qf-bar' + (p.st === 'dead' ? ' bad' : (p.st === 'slow' ? ' warn' : '')) + '"><i style="width:' + pct + '%"></i></div></div>');
      } else {
        h.push('<div class="qf-small qf-mt6">累计消耗 <b>' + esc(monMoney(cost)) + '</b> 元（列表里没读到预算列）</div>');
      }
      h.push(monRoiLineHtml(p));
      if (p.note) h.push('<div class="qf-small qf-mt6' + (isBad ? ' qf-mon-bad' : '') + '">' + esc(p.note) + '</div>');
      if (p.replacedBy) {
        var np = S.monitor.plans[p.replacedBy];
        h.push('<div class="qf-small qf-mt6">已重建 → 新计划' + (np ? '「' + esc(String(np.name || '').slice(0, 26)) + '」' + (np.id ? '（ID ' + esc(String(np.id).slice(-8)) + '）' : '') + ' · ' + esc(np.muted ? '已忽略' : Core.monitorStatusLabel(np.st)) : '') + '</div>');
      }
      // 动作标注：自动检测到的出价 / ROI / 预算变化 + 手动标注，对照动作后有没有重新开始消耗
      var marks = p.marks || [];
      if (marks.length) {
        h.push('<div class="qf-mon-marks">');
        marks.slice(-5).reverse().forEach(function (mk) {
          var oc = Core.monitorMarkOutcome(p.pts, mk, cfg, now);
          var ocCls = oc.phase === 'resumed' ? 'qf-ok' : (oc.phase === 'failed' ? 'qf-bad' : '');
          h.push('<div class="qf-mon-mark"><b>' + esc(monTimeLabel(mk.t)) + ' ' + esc(mk.label) + (mk.auto ? ' <span class="qf-small">自动</span>' : '') + '</b>' +
            '<span>' + esc(mk.text) + (mk.note && mk.text.indexOf(mk.note) === -1 ? '（' + esc(mk.note) + '）' : '') + '</span>' +
            '<span class="' + ocCls + '">' + esc(oc.text) + '</span>' +
            '<button class="btn sm" style="padding:1px 6px;font-size:11px" data-act="mon-mark-del" data-key="' + esc(p.k) + '" data-mid="' + esc(mk.id) + '" title="删除这条标注">删</button></div>');
        });
        if (marks.length > 5) h.push('<div class="qf-small">共 ' + marks.length + ' 条动作标注，只显示最近 5 条</div>');
        h.push('</div>');
      }
      if (ui.monMarkKey === p.k) {
        var mtypes = Core.MONITOR_MARK_LABELS || {};
        h.push('<div class="qf-card qf-mt6" style="background:var(--surface-2)"><div class="qf-label">标注一次动作（记下现在的时间，之后自动看有没有重新开始消耗）</div>' +
          '<div class="qf-row qf-mt6">' + Object.keys(mtypes).map(function (mt) {
            return '<button class="qf-chip' + (ui.monMarkType === mt ? ' active' : '') + '" data-act="mon-mark-type" data-type="' + mt + '" data-key="' + esc(p.k) + '">' + esc(mtypes[mt]) + '</button>';
          }).join('') + '</div>' +
          '<div class="qf-btns qf-mt6"><input class="qf-inp qf-grow" id="qf-mon-mark-note" placeholder="备注（可不填），如：出价 180→200 / ROI 2.5→2.2" maxlength="80" value="">' +
          '<button class="btn primary sm" data-act="mon-mark-save" data-key="' + esc(p.k) + '">保存标注</button>' +
          '<button class="btn sm" data-act="mon-mark-open" data-key="' + esc(p.k) + '">取消</button></div></div>');
      }
      var mats = (rec && Array.isArray(rec.materialIds)) ? rec.materialIds : [];
      var delN = (p.delMats || []).length;
      h.push('<div class="qf-small qf-mt6">' + (p.bornAt ? '创建 ' + esc(monTimeLabel(p.bornAt, true)) + ' · ' : '') + '最后采样 ' + esc(monTimeLabel(p.lastAt)) + '</div>');
      h.push('<div class="qf-btns qf-mt6">' +
        (isBad ? '<button class="btn primary sm" data-act="mon-rebuild" data-key="' + esc(p.k) + '"' + (rec ? '' : ' disabled title="没找到同名任务记录，没法自动加入队列"') + '>重建（加入追投队列）</button>' : '') +
        '<button class="btn sm" data-act="mon-mark-open" data-key="' + esc(p.k) + '">' + (ui.monMarkKey === p.k ? '收起标注' : '标注动作') + '</button>' +
        '<button class="btn sm" data-act="mon-mats" data-key="' + esc(p.k) + '">' + (ui.monMatsKey === p.k ? '收起素材' : '素材 / 待删') + '（' + mats.length + ' 个' + (delN ? ' · 待删 ' + delN : '') + '）</button>' +
        '<button class="btn sm" data-act="mon-mute" data-key="' + esc(p.k) + '">' + (p.muted ? '恢复提醒' : '忽略这条') + '</button>' +
        '<button class="btn sm" data-act="mon-remove" data-key="' + esc(p.k) + '">移出监控</button>' +
        (isBad && !rec ? '<span class="qf-small">没找到同名记录：可到「任务记录」里手动加入队列</span>' : '') +
        '</div>');
      if (ui.monMatsKey === p.k) {
        if (!rec || !mats.length) {
          h.push('<div class="qf-small qf-mt6">还没有素材ID：这个计划没对上同名任务记录，或记录的素材ID还没读到。到「采集」页采集 / 补读素材ID后再来选。</div>');
        } else {
          var nameMap = {};
          (rec.materialsDetail || []).forEach(function (d) { if (d && d.id) nameMap[String(d.id)] = d.name || ''; });
          var delSet = {};
          (p.delMats || []).forEach(function (id) { delSet[id] = 1; });
          h.push('<div class="qf-card qf-mt6" style="background:var(--surface-2)"><div class="qf-split"><span class="qf-label">勾选要删的素材（待删 ' + delN + ' / 共 ' + mats.length + '）' + (rec.materialCount && mats.length < rec.materialCount ? ' · 记录标注共 ' + rec.materialCount + ' 条，只读到 ' + mats.length + ' 个ID' : '') + '</span>' +
            '<span class="qf-row"><button class="btn sm" data-act="mon-mat-all" data-key="' + esc(p.k) + '">全选</button>' +
            '<button class="btn sm" data-act="mon-mat-inv" data-key="' + esc(p.k) + '">反选</button>' +
            '<button class="btn sm" data-act="mon-mat-clear" data-key="' + esc(p.k) + '">清空待删</button></span></div>');
          mats.forEach(function (mid) {
            var nm = nameMap[mid] || '';
            h.push('<label class="qf-mon-mat"><input type="checkbox" data-act="mon-mat" data-key="' + esc(p.k) + '" data-mid="' + esc(mid) + '"' + (delSet[mid] ? ' checked' : '') + '>' +
              '<span title="素材ID ' + esc(mid) + '">' + esc(nm ? nm.slice(0, 30) + ' · ' : '') + 'ID …' + esc(String(mid).slice(-8)) + '</span></label>');
          });
          h.push('<div class="qf-small qf-mt6">勾上 = 待删：停在千川素材列表页点上方「按待删素材勾选当前页」逐个勾上；点「重建」默认不带上待删素材；删除 / 关闭由你自己点。</div></div>');
        }
      }
      h.push('</div>');
    });
    h.push('</div>');
    return h.join('');
  }

  /* ------------------------------ 渲染 ------------------------------ */
  function render() {
    if (!wrap || !S) return;
    if (root.QFSearchSelect) root.QFSearchSelect.close(); // 重绘会换掉下拉，先把打开的可搜索下拉收起
    applyTheme();
    recomputeGroups();
    var g = currentGroup();
    if (g) S.selectedPlanIds = S.selectedPlanIds.filter(function (id) { return g.planIds.indexOf(id) !== -1; });

    wrap.querySelector('.qf-bubble').style.display = ui.minimized ? 'flex' : 'none';
    wrap.querySelector('.qf-panel').classList.toggle('hidden', !!ui.minimized);
    var modeBtn = wrap.querySelector('[data-act="toggle-ui-mode"]');
    if (modeBtn) {
      var isExpert = (S.settings.uiMode !== 'beginner');
      modeBtn.textContent = isExpert ? '老手' : '小白';
      modeBtn.title = isExpert
        ? '当前：老手版（隐藏说明注释）。点此切换到小白版，保留操作说明。'
        : '当前：小白版（保留说明注释）。点此切换到老手版，界面更精简。';
    }
    var tpop = wrap.querySelector('.qf-theme-pop');
    if (tpop) {
      if (ui.themePanel && !ui.minimized) { tpop.style.display = 'block'; tpop.innerHTML = themePopHtml(); }
      else { tpop.style.display = 'none'; tpop.innerHTML = ''; }
    }
    var badge = wrap.querySelector('.qf-bubble-badge');
    var tcount = materialTargets().length;
    badge.textContent = tcount;
    badge.style.display = tcount ? 'block' : 'none';

    if (ui.minimized) return;

    var monBadN = monPlans(activeAccountKey()).filter(function (p) { return !p.replacedBy && !p.muted && Core.monitorIsBad(p.st); }).length;
    var tabBadges = { capture: S.order.length || '', dashboard: accountOptions().length || '', material: tcount || '', search: '', records: '', monitor: monBadN || '', logs: S.logs.length || '', settings: '' };
    var tabMeta = {};
    TAB_DEFS.forEach(function (x) { tabMeta[x[0]] = x[1]; });
    var hidTabs = S.settings.tabHidden || {};
    var tOrder = (S.settings.tabOrder && S.settings.tabOrder.length) ? S.settings.tabOrder : TAB_DEFS.map(function (x) { return x[0]; });
    var tabs = tOrder.filter(function (id) { return tabMeta[id] && !hidTabs[id]; }).map(function (id) {
      return { id: id, label: tabMeta[id], badge: tabBadges[id] };
    });
    if (!tabs.length) tabs = [{ id: 'capture', label: '采集', badge: S.order.length || '' }];
    if (!tabs.some(function (t) { return t.id === ui.tab; })) ui.tab = tabs[0].id;
    wrap.querySelector('.qf-tabs').innerHTML = tabs.map(function (t) {
      return '<button class="qf-tab' + (ui.tab === t.id ? ' active' : '') + '" data-act="tab" data-tab="' + t.id + '">' + t.label +
        (t.badge !== '' ? '<span class="qf-tab-badge">' + t.badge + '</span>' : '') + '</button>';
    }).join('');

    var body = wrap.querySelector('.qf-body');
    var html = '';
    var tabKey = 'tab:' + ui.tab;
    var prevScroll = body.scrollTop, sameView = ui._lastViewKey === tabKey;
    // 重绘前记住焦点（输入框 id + 光标），重绘后还原，避免打字时跳焦点
    var focused = null;
    try {
      var ae = shadow && shadow.activeElement;
      if (ae && ae.id && body.contains(ae) && ae.tagName && /^(INPUT|TEXTAREA)$/.test(ae.tagName)) {
        focused = { id: ae.id, s: ae.selectionStart, e: ae.selectionEnd };
      }
    } catch (eFocus) {}
    try {
      if (ui.tab === 'capture') html = renderCapture();
      else if (ui.tab === 'dashboard') html = renderDashboard();
      else if (ui.tab === 'material') html = renderMaterial();
      else if (ui.tab === 'search') html = renderSearch();
      else if (ui.tab === 'records') html = renderRecords();
      else if (ui.tab === 'monitor') html = renderMonitor();
      else if (ui.tab === 'logs') html = renderLogs();
      else html = renderSettings();
    } catch (err) {
      try { console.error('QF render error', err && (err.stack || err.message || err)); } catch (e2) {}
      html = '<div class="qf-alert warn"><b>面板渲染出错：</b>' + esc(String((err && err.message) || err)) + '<div class="qf-small">可点“导出页面诊断（脱敏）”把信息发回来。</div></div>';
    }
    body.innerHTML = html;
    body.scrollTop = sameView ? prevScroll : 0;
    if (focused) {
      try {
        var again = body.querySelector('#' + focused.id);
        if (again && again.focus) {
          again.focus();
          if (focused.s != null && again.setSelectionRange) { try { again.setSelectionRange(focused.s, focused.e); } catch (eSel) {} }
        }
      } catch (eFocus2) {}
    }
    ui._lastViewKey = tabKey;
    if (root.QFSearchSelect) root.QFSearchSelect.enhance(body, { popHost: wrap }); // 所有下拉 → 可搜索下拉

    var foot = wrap.querySelector('.qf-foot');
    var cg = currentGroup();
    var accF = activeAccountInfo();
    foot.innerHTML = '<span title="' + esc((accF.name || '') + (accF.id ? '（ID ' + accF.id + '）' : '')) + '">账户：<b>' + esc(accountDisplayName(activeAccountKey(), accF.name || '未识别账户').slice(0, 12)) + '</b> · 当前组：<b>' + esc(cg ? cg.name : '未选择') + '</b> · 选中 <b>' + S.selectedPlanIds.length + '</b></span><span>目标素材ID <b>' + tcount + '</b> · 本账户记录 <b>' + activeRecordList().length + '</b> · 队列 <b>' + queueOfAccount().length + '</b> · 日志 <b>' + S.logs.length + '</b></span>';

    // v1.14.0：追投前缺值补填弹窗（挂在 .qf-panel 内，覆盖整块面板）
    var askHost = wrap.querySelector('.qf-ask-host');
    if (askHost) askHost.innerHTML = ui.askFill ? askHtml() : '';
    if (ui.askFill) {
      try {
        var askInp = wrap.querySelector('#qf-ask-input');
        if (askInp && shadow && shadow.activeElement !== askInp) askInp.focus();
      } catch (eAsk) {}
    }
  }

  function headerNote() {
    // 老手版：整块说明隐藏（顶部只留操作按钮）；小白版：保留完整说明。
    if ((S.settings.uiMode) === 'expert') return '';
    return '<div class="qf-alert info"><b>只做两件事：</b>①在创建组页 / 关闭素材页按 <b>素材ID</b> 把对应行的复选框打上勾；②在素材列表页点页面上的“追投”，把记录的计划数据（预算 / ROI / 出价 / 时长）和任务名称填进追投弹窗。' +
      '<b>弹窗里的“提交”和后续操作都由你核对后自己点</b>，扩展不会点提交 / 下一步 / 发布。' +
      '<div class="qf-small qf-mt6">采集与追投按页面右上角<b>账户</b>自动分组：每条记录标出所属账户；切换账户后只显示该账户的计划组 / 数据来源 / 目标素材，其他账户保留在“<b>账户看板</b> / 任务记录 / 素材搜索”，要看清或清空其他账户请到“账户看板”。追投页“数据来源计划”决定本次任务数据与目标素材ID（换计划后素材清单同步换）；勾选时自动取消非目标已勾选素材（可在设置关闭）。同一账户内同名任务只记一次、只收新增任务。</div></div>';
  }

  // 计划行上的素材徽章：读到几个 / 应有几个；来源（素材浮层 / 行属性）；读不到时显示素材列原文
  function planMaterialBadge(p) {
    var ids = p.materialIds || [];
    var exp = p.materialCount || 0;
    if (ids.length) {
      var partial = exp && ids.length < exp;
      var tip = (p.materialsDetail && p.materialsDetail.length)
        ? p.materialsDetail.map(function (x) { return x.id + (x.name ? ' ' + x.name : ''); }).join('\n')
        : ids.join('\n');
      var label = '素材 ' + ids.length + (exp ? '/' + exp : '') + (p.materialsSource === 'popover' ? ' · 浮层' : (p.materialsSource === 'api' ? ' · 接口' : ''));
      return '<span class="qf-badge ' + (partial ? 'amber' : 'green') + '" title="' + esc(tip.slice(0, 800)) + '">' + esc(label) + '</span>';
    }
    return '<span class="qf-badge ' + (p.materialsText ? 'amber' : 'gray') + '" title="' + esc(p.materialReadError || '素材列没有读到素材ID（自动展开素材浮层也没读到）') + '">' +
      (p.materialsText ? '素材列：' + esc(p.materialsText).slice(0, 14) : '素材 0') + '</span>';
  }

  function renderCapture() {
    var h = [];
    h.push(headerNote());
    h.push('<div class="qf-sec"><div class="qf-btns">' +
      '<button class="btn primary" data-act="capture-list">采集当前页（计划/追投任务列表）</button>' +
      '<button class="btn soft sm" data-act="retry-materials"' + (ui.readingMaterials ? ' disabled' : '') + ' title="对当前页还没读到/没读全素材ID的计划，再逐行悬停素材列展开浮层读一次">补读素材ID</button>' +
      '<button class="btn soft sm' + (manual.active ? ' primary' : '') + '" data-act="manual-popover" title="自动悬停读不到时用：点它后用自己的鼠标依次停在未读行的素材列上（让浮层出现约 1 秒），扩展只读取当前浮层文本">' + (manual.active ? '停止手动读取' : '手动读取浮层') + '</button>' +
      '<button class="btn soft sm" data-act="export-diag" title="生成当前页结构摘要（已脱敏），反馈适配问题时直接粘贴">导出页面诊断（脱敏）</button>' +
      (activeRecordList().length ? '<button class="btn danger sm" data-act="clear-records" title="只清空当前账户的采集记录，其他账户记录保留">清空本账户采集</button>' : '') +
      '</div></div>');

    h.push(diagCardHtml());
    if (ui.readingMaterials) h.push('<div class="qf-alert info" id="qf-mat-progress" style="border-color:#bfdbfe;background:#eff6ff">' + materialProgressHtml() + '</div>');
    if (manual.active) h.push('<div class="qf-alert info" id="qf-manual-progress" style="border-color:#bfdbfe;background:#eff6ff">' + manualProgressHtml() + '</div>');

    // 当前账户（按页面右上角识别）：采集/分组/追投都以当前账户为范围，不同账户互不串
    var accInfo = activeAccountInfo();
    var arecs = activeRecordList();
    var ags = activeGroups();
    var otherN = S.order.length - arecs.length;
    h.push('<div class="qf-alert info" id="qf-account-bar" title="' + esc((accInfo.diag || ('识别来源：' + (accInfo.source || '未知')))) + '"><span style="display:inline-block;width:9px;height:9px;border-radius:50%;background:' + accountColorOf(activeAccountKey()) + ';margin-right:5px"></span><b>当前账户：</b>' + esc(accountDisplayName(activeAccountKey(), accInfo.name)) + (accInfo.id ? '（ID ' + esc(accInfo.id) + '）' : '') +
      '<span class="qf-small"> · 本账户 ' + arecs.length + ' 条记录 / ' + ags.length + ' 个计划组' +
      (otherN ? ' · 其他账户还有 ' + otherN + ' 条（到“账户看板 / 任务记录 / 素材搜索”查看）' : '') + '</span>' +
      '<button class="btn soft sm" data-act="refresh-account" style="margin-left:6px" title="重新读取页面里的店铺/直播间名；切换千川账户后点它可立刻切换">重新识别账户</button>' +
      '<button class="btn sm" data-act="set-account-name" style="margin-left:6px" title="自动识别对不上时，手动给当前账户起个名字（只影响面板显示）">改账户名</button>' +
      (otherN ? '<button class="btn danger sm" data-act="clear-other-records" style="margin-left:6px" title="清空不是当前页面账户的采集记录；当前账户记录保留">清空其他账户(' + otherN + ')</button>' : '') +
      '</div>');

    if (S.lastScan) {
      var ls = S.lastScan;
      var mapped = Object.keys(ls.headerMap || {});
      var failed = !!ls.error;
      h.push('<div class="qf-card"' + (failed ? ' style="border-color:#fca5a5;background:#fef2f2"' : '') + '><div class="qf-split"><span class="qf-name">上次采集' + (failed ? '（未成功）' : '') + '</span><span class="qf-small">' + esc((ls.headers || []).length) + ' 列 → 识别 ' + mapped.length + ' 个字段' + (ls.parsed != null && !failed ? ' → ' + esc(ls.parsed) + ' 条' : '') + '</span></div>' +
        (failed ? '<div class="qf-small" style="color:#b91c1c;margin-top:6px"><b>原因：</b>' + esc(ls.error) + '</div>' : '') +
        (mapped.length ? '<div class="qf-row qf-mt6">' + mapped.map(function (k) {
          return '<span class="qf-badge ' + (k === 'bid' || k === 'roi' ? 'amber' : 'blue') + '">' + esc((Core.FIELD_BY_KEY[k] || {}).label || k) + '</span>';
        }).join('') + '</div>' : '') +
        ((ls.headers || []).length ? '<div class="qf-small qf-mt6">识别到的表头（' + esc((ls.headers || []).length) + ' 列）：' + esc((ls.headers || []).join(' / ').slice(0, 220)) + '</div>' : '') +
        (ls.materialRead ? '<div class="qf-small qf-mt6">素材浮层读取：尝试 ' + esc(ls.materialRead.tried) + ' 条，<b style="color:' + (ls.materialRead.failed ? '#b45309' : '#15803d') + '">成功 ' + esc(ls.materialRead.ok) + ' 条</b>' +
          (ls.materialRead.failed ? '，未读到 ' + esc(ls.materialRead.failed) + ' 条' : '') + '，读到 ' + esc(ls.materialRead.ids) + ' 个素材ID' +
          (ls.materialRead.failedNames && ls.materialRead.failedNames.length ? '；未读到：' + esc(ls.materialRead.failedNames.slice(0, 4).join('、')) + (ls.materialRead.failed > 4 ? ' 等' : '') : '') +
          hint(ls.materialRead.failed ? '（自动悬停没读到时：可点“补读素材ID”再试；仍不行就点“手动读取浮层”，用自己的鼠标停在素材列上让扩展读取）' : '') + '</div>' +
          (ls.materialRead.probe ? '<div class="qf-small qf-mt6">悬停探测：新增 DOM ' + esc(ls.materialRead.probe.newNodes || 0) + ' 个节点' + (ls.materialRead.probe.sawOverlay ? '，出现了浮层' : '，没出现浮层候选') + (ls.materialRead.probe.text ? '；浮层文本（已脱敏）：' + esc(Core.maskSensitive(String(ls.materialRead.probe.text)).slice(0, 220)) : '') + '</div>' : '') +
          '</div>' : '') +
        (ls.apiRead ? '<div class="qf-small qf-mt6">接口旁路（只读）：旁听 ' + esc(ls.apiRead.captured || 0) + ' 个同源响应 · 疑似任务 ' + esc(ls.apiRead.hints || 0) + ' 条 · 匹配 ' + esc(ls.apiRead.matched || 0) + ' 条 · 补全素材ID ' + esc(ls.apiRead.filled || 0) + ' 条' + (ls.apiRead.note ? '（' + esc(ls.apiRead.note) + '）' : '') + '</div>' : '') +
        '</div>');
    }

    if (!S.order.length) {
      h.push('<div class="qf-empty"><b>还没有采集任何计划</b>在千川“追投任务 / 追投计划”列表页筛选好目标视图后，点上面的“采集当前页”。<br>扩展会读取每条任务的任务ID，并把鼠标逐行停在素材列上，读取悬停浮层里每个素材的“素材ID”。<br>翻页后再点采集，记录会按任务ID合并，不会重复。</div>');
      return h.join('');
    }

    var groups = ags;
    var accShow = accountDisplayName(activeAccountKey(), accInfo.name || '未识别账户');
    h.push('<div class="qf-sec"><div class="qf-sec-title">计划组（本账户 ' + groups.length + ' 个，' + arecs.length + ' 条计划）' + hint('<span class="hint">账户：' + esc(accShow) + ' · 分组方式：' + esc(modeLabel()) + '（可到设置修改）</span>') + '</div>');
    if (!groups.length) {
      h.push('<div class="qf-empty"><b>当前账户还没有采集到计划</b>请停留在“' + esc(accShow) + '”的千川计划 / 追投任务列表页，点上面的“采集当前页”。' +
        (otherN ? '<br>其他账户已有 ' + otherN + ' 条记录：到“账户看板”可查看/清空所有账户；切到对应账户的页面会自动显示该账户的计划组。' +
          '<div class="qf-btns qf-mt6" style="justify-content:center"><button class="btn primary sm" data-act="tab" data-tab="dashboard">查看全部账户（' + accountOptions().length + ' 个）</button>' +
          '<button class="btn danger sm" data-act="clear-other-records">清空其他账户采集（' + otherN + ' 条）</button></div>' : '') + '</div></div>');
      return h.join('');
    }
    groups.forEach(function (grp) {
      var plans = groupPlans(grp);
      var mats = Core.collectMaterials(plans);
      var sel = grp.key === S.currentGroupKey;
      h.push('<div class="qf-group' + (sel ? ' sel' : '') + '" data-act="select-group" data-key="' + esc(grp.key) + '">' +
        '<span class="qf-radio"></span>' +
        '<div class="qf-grow"><div class="qf-name">' + esc(grp.name) + '</div>' +
        '<div class="qf-small">计划 ' + plans.length + ' 条 · 素材ID ' + mats.length + ' 个' + hint(grp.key.indexOf('g:未分组') === 0 ? ' · 未检测到分组标题，可在设置改分组方式' : '') + '</div></div>' +
        (sel ? '<span class="qf-badge blue">当前组</span>' : '') + '</div>');
      if (sel) {
        var ptoks = String(ui.planKw || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
        var visPlans = plans.filter(function (p) {
          if (!ptoks.length) return true;
          var hay = [p.name, p.planId, (p.materialIds || []).join(' ')].join(' ').toLowerCase();
          for (var pi = 0; pi < ptoks.length; pi++) { if (hay.indexOf(ptoks[pi]) === -1) return false; }
          return true;
        });
        h.push('<div class="qf-card" style="padding:6px 8px">');
        if (plans.length > 3 || ptoks.length) {
          h.push('<div class="qf-btns qf-mb6"><input class="qf-inp" id="qf-plan-kw" data-act="plan-kw" style="flex:1;min-width:0" placeholder="搜索本组 ' + plans.length + ' 条计划：任务名 / 计划ID / 素材ID" value="' + esc(ui.planKw || '') + '">' +
            (ptoks.length ? '<span class="qf-small">筛出 ' + visPlans.length + ' / ' + plans.length + ' 条</span>' : '') + '</div>');
        }
        visPlans.forEach(function (p) {
          var checked = S.selectedPlanIds.indexOf(p.id) !== -1;
          h.push('<label class="qf-plan"><input type="checkbox" data-act="toggle-plan" data-id="' + esc(p.id) + '"' + (checked ? ' checked' : '') + '>' +
            '<span class="nm" title="' + esc(p.name) + '">' + esc(p.name) + '</span>' +
            '<span class="qf-small">' + (p.planId ? 'ID ' + esc(p.planId) : '无ID') + '</span>' +
            planMaterialBadge(p) + '</label>');
        });
        if (!visPlans.length) h.push('<div class="qf-empty" style="padding:12px 6px">本组没有匹配“' + esc(ui.planKw) + '”的计划<br>已勾选的计划不会因为搜索而取消，“全选本组”仍对整组生效</div>');
        h.push('<div class="qf-btns qf-mt6"><button class="btn sm" data-act="select-all-plans">全选本组</button>' +
          '<button class="btn sm" data-act="unselect-all-plans">取消全选</button>' +
          '<button class="btn sm soft" data-act="view-group-raw" data-key="' + esc(grp.key) + '">查看原始行</button></div>');
        h.push('</div>');

        // 指定组合 = 当前组里勾选的计划；这里给出汇总并引导到素材页去勾选
        var selPlans = selectedPlans();
        var tIds = Core.collectMaterials(selPlans).map(function (m) { return m.id; });
        var noMat = selPlans.filter(function (p) { return !(p.materialIds && p.materialIds.length); }).length;
        var partMat = selPlans.filter(function (p) { return (p.materialIds || []).length && p.materialCount && p.materialIds.length < p.materialCount; }).length;
        h.push('<div class="qf-alert ' + (selPlans.length && tIds.length && !noMat && !partMat ? 'ok' : 'warn') + '" id="qf-combo">' +
          '<b>指定组合：</b>已选 ' + selPlans.length + ' 条计划 → 去重后 <b>' + tIds.length + ' 个素材ID</b>' +
          (noMat ? '；<b>' + noMat + ' 条计划未读到素材ID</b>' : '') + (partMat ? '；<b>' + partMat + ' 条计划素材ID没读全</b>' : '') +
          '<div class="qf-btns qf-mt6"><button class="btn primary sm" data-act="goto-material"' + (tIds.length ? '' : ' disabled') + '>以首条选中计划为数据来源 → 去“追投”页</button>' +
          (noMat || partMat ? '<button class="btn soft sm" data-act="retry-materials"' + (ui.readingMaterials ? ' disabled' : '') + '>回列表页补读素材ID</button>' : '') + '</div>' +
          hint('<div class="qf-small" style="margin-top:5px">采集页可多选计划做汇总；到“追投”页后按“数据来源计划”那一条的素材ID作为本次追投目标（可在下拉里换任意计划，下面的素材清单会跟着换）。先到追投页把素材勾好、或直接“追投并填写数据”；创建组页 / 关闭素材页在“追投”页签里按素材ID勾选。</div>') + '</div>');
      }
    });
    h.push('</div>');

    if (ui.showRawGroup) {
      var rg = S.groups.filter(function (x) { return x.key === ui.showRawGroup; })[0];
      if (rg) {
        var rawText = groupPlans(rg).map(function (p) {
          return '■ ' + p.name + (p.planId ? '  [ID ' + p.planId + ']' : '') +
            (p.materialIds && p.materialIds.length ? '\n  素材ID：' + p.materialIds.join('、') : '') +
            (p.materialsDetail && p.materialsDetail.length ? '\n  素材名称：' + p.materialsDetail.map(function (x) { return x.name || x.id; }).join(' ｜ ') : '') +
            '\n  ' + JSON.stringify(p.raw);
        }).join('\n\n');
        h.push('<div class="qf-sec"><div class="qf-sec-title">原始行快照（' + esc(rg.name) + '）<button class="btn sm" data-act="view-group-raw" data-key="">收起</button></div><div class="qf-raw">' + esc(rawText.slice(0, 6000)) + '</div></div>');
      }
    }
    return h.join('');
  }

  function investModeLabel(mode, optimize) {
    if (mode === 'volume') return '放量追投';
    return '控成本追投' + (optimize === 'bid' ? '（直播间成交 · 我的出价）' : (optimize === 'roi' ? '（1小时净成交ROI）' : ''));
  }

  // 追投任务名称的“单次覆盖”：按任务记录 ID 记住用户在追投页改过的名字；不改记录本身（不影响同名去重和监控对上）
  function investTaskNameOverride(rec) {
    var map = (S && S.settings && S.settings.taskNameOverrides) || {};
    var v = (rec && rec.id) ? map[rec.id] : '';
    return v ? String(v) : '';
  }
  function pickInvestSource(all) {
    var ak = activeAccountKey();
    var list = (all || activeRecordList()).filter(function (r) { return (r.accountKey || 'unknown') === ak; });
    var wanted = [ui.investPlanId, S.lastInvestPlanId].filter(function (x) { return !!x; });
    for (var i = 0; i < wanted.length; i++) {
      var r = S.records[wanted[i]];
      if (r && (r.accountKey || 'unknown') === ak) return r;
    }
    var sel = selectedPlans();
    if (sel.length) return sel[0];
    return list[0] || null;
  }

  var CALIB_FIELDS = {
    volume: [['budget', '预算（调控总预算）'], ['duration', '追投时长'], ['taskName', '任务名称']],
    cost: [['budget', '预算（调控日预算）'], ['roi', 'ROI目标（1小时净成交ROI）'], ['bid', '出价（我的出价）'], ['taskName', '任务名称']]
  };

  function comboSectionHtml(src, busy) {
    var ti = targetInfo();
    var h = [];
    h.push('<div class="qf-sec"><div class="qf-sec-title">素材来源（本次追投要勾哪些素材）' + hint('<span class="hint">数值与任务名仍取上面的数据来源计划</span>') + '</div>');
    var srcIds = Core.uniq((src.materialIds || []).slice());
    h.push('<div class="qf-btns">' +
      '<button class="btn sm' + (ti.mode === 'source' ? ' primary' : '') + '" data-act="combo-mode" data-mode="source"' + (busy ? ' disabled' : '') + '>本计划自带（' + srcIds.length + '）</button>' +
      '<button class="btn sm' + (ti.mode === 'merge' ? ' primary' : '') + '" data-act="combo-mode" data-mode="merge"' + (busy ? ' disabled' : '') + '>合并多条记录</button>' +
      '<button class="btn sm' + (ti.mode === 'manual' ? ' primary' : '') + '" data-act="combo-mode" data-mode="manual"' + (busy ? ' disabled' : '') + '>手动粘贴素材ID</button></div>');
    if (ti.mode === 'merge') {
      var recs = Core.sortPickerRecords ? Core.sortPickerRecords(activeRecordList(), ui.investSort === 'name' ? 'name' : 'recent') : activeRecordList().slice().reverse();
      var ctoks = String(ui.comboKw || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
      var visRecs = recs.filter(function (r) {
        if (!ctoks.length) return true;
        var hay = [r.name, r.id, r.planId, r.manualGroup, groupNameOfRecord(r.id), (r.materialIds || []).join(' ')].join(' ').toLowerCase();
        for (var ci = 0; ci < ctoks.length; ci++) { if (hay.indexOf(ctoks[ci]) === -1) return false; }
        return true;
      });
      var hiddenSel = (ui.comboIds || []).filter(function (id) { return !visRecs.some(function (r) { return r.id === id; }); }).length;
      h.push('<div class="qf-small qf-mt6">勾选要合并素材的记录（当前账户 ' + recs.length + ' 条；已选 ' + ti.records.length + ' 条 → 去重后 <b>' + ti.ids.length + '</b> 个素材ID）：</div>');
      if (recs.length > 5 || ctoks.length) {
        h.push('<div class="qf-btns qf-mt6"><input class="qf-inp" id="qf-combo-kw" data-act="combo-kw" style="flex:1;min-width:0" placeholder="搜索记录：任务名 / 计划组 / 手动分组 / 计划ID / 素材ID" value="' + esc(ui.comboKw || '') + '">' +
          (ctoks.length ? '<span class="qf-small">筛出 ' + visRecs.length + ' / ' + recs.length + ' 条' + (hiddenSel ? '；另有 ' + hiddenSel + ' 条已选被隐藏，仍算已选' : '') + '</span>' : '') + '</div>');
      }
      h.push('<div class="qf-card qf-mt6" style="max-height:190px;overflow:auto;padding:4px 8px">' + (visRecs.length ? visRecs.map(function (r) {
        var cnt = (r.materialIds || []).length;
        var on = (ui.comboIds || []).indexOf(r.id) !== -1;
        return '<label class="qf-plan" style="padding:3px 2px"><input type="checkbox" data-act="combo-rec" data-id="' + esc(r.id) + '"' + (on ? ' checked' : '') + '>' +
          '<span class="nm" style="font-size:12px">' + esc(String(r.name || r.id).slice(0, 40)) + '</span>' +
          '<span class="qf-badge ' + (cnt ? 'gray' : 'amber') + '">' + cnt + ' 个</span></label>';
      }).join('') : '<div class="qf-empty" style="padding:12px 6px">没有匹配“' + esc(ui.comboKw) + '”的记录<br>已勾选的记录不会因为搜索而取消</div>') + '</div>');
      if (!ti.records.length) h.push('<div class="qf-small qf-mt6" style="color:#b45309">还没有勾选任何记录：至少勾选 1 条才有可勾的素材。</div>');
    } else if (ti.mode === 'manual') {
      h.push(hint('<div class="qf-small qf-mt6">每行/空格/逗号分隔都行；只决定要勾哪些素材（不改动来源计划的数值）：</div>'));
      h.push('<textarea class="qf-textarea qf-mt6" id="qf-manual-ids" data-act="combo-manual-ids" placeholder="粘贴素材ID，如 7718951722897899611，或每行一个">' + esc(ui.manualIds || '') + '</textarea>');
      h.push('<div class="qf-small qf-mt6">已解析 <b>' + ti.ids.length + '</b> 个素材ID</div>');
    } else {
      h.push(hint('<div class="qf-small qf-mt6">默认只勾选当前数据来源计划自己的素材（' + ti.ids.length + ' 个）。</div>'));
    }
    h.push('</div>');
    return h.join('');
  }

  function calibSectionHtml() {
    var fc = S.settings.fieldCalib || {};
    var h = [];
    h.push('<div class="qf-sec"><div class="qf-sec-title">字段校准' + hint('<span class="hint">弹窗里认不到输入框 / 填错位置时用：点校准后再到弹窗里点一下对应输入框</span>') + '</div>');
    if (ui.calibTarget) {
      h.push('<div class="qf-alert info" style="border-color:#bfdbfe;background:#eff6ff"><b>正在校准：' + esc(investModeLabel(ui.calibTarget.mode, ui.calibTarget.mode === 'cost' ? 'roi' : '')) + ' · ' + esc(ui.calibTarget.label) + '</b>' +
        '<div class="qf-small" style="margin-top:4px">请打开追投弹窗（可手动点页面“追投”，或点上面的“追投并填写数据”打开弹窗），然后<b>直接点击弹窗里对应的输入框</b>——扩展会记住它，不会改动里面的值；点完自动退出校准。</div>' +
        '<div class="qf-btns qf-mt6"><button class="btn sm" data-act="calib-cancel">取消校准</button></div></div>');
    }
    ['volume', 'cost'].forEach(function (mode) {
      var cal = fc[mode] || {};
      h.push('<div class="qf-row qf-mt6"><span class="qf-badge ' + (mode === 'volume' ? 'gray' : 'blue') + '">' + (mode === 'volume' ? '放量追投' : '控成本追投') + '</span>' +
        CALIB_FIELDS[mode].map(function (f) {
          var ok = !!cal[f[0]];
          var active = ui.calibTarget && ui.calibTarget.mode === mode && ui.calibTarget.key === f[0];
          return '<button class="btn sm' + (active ? ' primary' : (ok ? ' soft' : '')) + '" data-act="calib-start" data-mode="' + mode + '" data-key="' + f[0] + '" title="' + (ok ? '已校准；点击可重新校准' : '未校准：点击后到弹窗里点一下这个输入框') + '">' + (ok ? '✓ ' : '') + esc(f[1]) + '</button>';
        }).join('') +
        (Object.keys(cal).length ? '<button class="btn sm danger" data-act="calib-clear" data-mode="' + mode + '">清除' + (mode === 'volume' ? '放量' : '控成本') + '校准</button>' : '') +
        '</div>');
    });
    h.push(hint('<div class="qf-small qf-mt6">校准按“放量 / 控成本”分别保存；校准过的字段优先于自动识别；只保存输入框的位置特征（标签 / 占位文字 / 序号），不保存任何数值。</div>') + '</div>');
    return h.join('');
  }

  function queueSectionHtml(src, busy) {
    var list = queueOfAccount();
    var h = [];
    var autoSelOn = S.settings.autoQueueOnSelect !== false;
    h.push('<div class="qf-card qf-mt6" style="padding:6px 8px"><div class="qf-split"><span class="qf-small"><b>自动收页面勾选：</b>' + (autoSelOn ? '已开启' : '已关闭') + '（在千川追投任务列表页勾选任务 → 自动加入本账户追投队列 · 控成本 · 待创建）</span>' +
      '<button class="btn sm' + (autoSelOn ? ' soft' : '') + '" data-act="queue-auto-sel">' + (autoSelOn ? '关闭自动入队' : '开启自动入队') + '</button></div>' +
      '<div class="qf-small qf-mt6">只读页面勾选框，不点页面按钮；已标「待删计划」的跳过；已在队列里的不重复加；没对上任务记录 / 缺素材ID 的会提示先采集。</div></div>');
    h.push('<div class="qf-sec" id="qf-queue-sec"><div class="qf-sec-title">追投队列' + hint('<span class="hint">逐条自动勾素材 → 开弹窗 → 填数 → 停住等你提交；绝不点提交</span>') + '</div>');
    if (src) {
      h.push('<div class="qf-btns qf-mb10"><button class="btn sm" data-act="queue-add" data-id="' + esc(src.id) + '" data-mode="volume"' + (busy ? ' disabled' : '') + '>把当前数据来源加入队列（放量）</button>' +
        '<button class="btn sm" data-act="queue-add" data-id="' + esc(src.id) + '" data-mode="cost"' + (busy ? ' disabled' : '') + '>加入队列（控成本）</button></div>');
    }
    if (!list.length) {
      h.push(hint('<div class="qf-small">当前账户队列为空。可在“任务记录”卡片里把预设计划加入队列，或点上面的按钮加入当前数据来源。</div>') + '</div>');
      return h.join('');
    }
    var filled = list.filter(function (q) { return q.status === 'filled'; })[0];
    if (filled) {
      h.push('<div class="qf-alert info" id="qf-queue-wait" style="border-color:#93c5fd;background:#eff6ff"><b>已填好“' + esc(filled.name) + '”（' + esc(investModeLabel(filled.mode, filled.optimize)) + '）</b>' +
        '<div class="qf-small" style="margin-top:4px">请在千川弹窗里核对数值和任务名称，自行点击“提交”。扩展<b>不会点提交</b>。提交后点下面【已提交，下一条】；如果这条不投了，点【跳过这条】。</div>' +
        '<div class="qf-btns qf-mt6"><button class="btn primary" data-act="queue-confirm">已提交，下一条</button><button class="btn" data-act="queue-skip">跳过这条</button>' +
        (S.settings.queueAutoNext ? '' : hint('<span class="qf-small">提交后需要点一下；想自动可在工作台设置开启“弹窗关闭后自动下一条”</span>')) + '</div></div>');
    }
    h.push('<div class="qf-card qf-mt6" style="padding:4px 8px">' + list.map(function (q, i) {
      return '<div class="qf-dash-item"><div class="qf-split"><span class="qf-name" style="font-size:12.5px">' + (i + 1) + '. ' + esc(q.name || q.recordId) + '</span>' + queueStatusBadge(q.status) + '</div>' +
        '<div class="qf-row qf-mt6"><span class="qf-badge gray">' + esc(investModeLabel(q.mode, q.optimize)) + '</span>' +
        (q.status === 'filled' && q.values ? '<span class="qf-small">已填：' + esc(Object.keys(q.values).map(function (k) { return k + '=' + q.values[k]; }).join('、').slice(0, 80)) + '</span>' : '') +
        (q.note ? '<span class="qf-small" style="color:#b45309">' + esc(q.note) + '</span>' : '') +
        '</div>' +
        '<div class="qf-btns qf-mt6">' +
        ((q.status === 'failed' || q.status === 'skipped') ? '<button class="btn sm" data-act="queue-retry" data-id="' + esc(q.id) + '">重试</button>' : '') +
        '<button class="btn sm" data-act="queue-remove" data-id="' + esc(q.id) + '"' + (q.status === 'filling' ? ' disabled' : '') + '>移除</button></div></div>';
    }).join('') + '</div>');
    h.push('<div class="qf-row qf-mt6">' +
      (ui.queueRunning ? '<span class="qf-badge amber">队列运行中</span>' : (list.some(function (q) { return q.status === 'pending' || q.status === 'failed'; }) ? '<button class="btn primary sm" data-act="queue-start"' + (busy ? ' disabled' : '') + '>开始 / 继续队列</button>' : '')) +
      (ui.queueRunning ? '<button class="btn sm" data-act="queue-pause">暂停</button>' : '') +
      '<button class="btn sm" data-act="queue-clear-done">清理已结束/失败项</button>' +
      '<span class="qf-small">共 ' + list.length + ' 条</span></div>');
    h.push(hint('<div class="qf-small qf-mt6">队列只对当前页面账户生效（' + esc(accountDisplayName(activeAccountKey(), activeAccountInfo().name || '未识别账户')) + '）。每条流程：按记录自己的素材ID自动取消非目标 → 逐个勾好并核对页面“已选 N 个”→ 点“追投”→ 填数 → 停住等你提交。勾选/弹窗失败会停在那一条并写明原因，不会悄悄跳过。</div>') + '</div>');
    return h.join('');
  }

  function investSectionHtml() {
    var h = [];
    h.push('<div class="qf-sec"><div class="qf-sec-title">追投并填写数据' + hint('<span class="hint">自动点页面上的“追投”，把记录的数据填进弹窗；不点提交</span>') + '</div>');
    var all = activeRecordList();
    if (!all.length) {
      h.push(hint('<div class="qf-empty">还没有任务记录：请先到“采集”页采集计划 / 追投任务列表，记录预算 / ROI / 出价 / 追投时长后，这里就可以直接选数据来源计划。</div>') + '</div>');
      return h.join('');
    }
    var src = pickInvestSource(all);
    ui.investPlanId = src.id;
    var f = src.fields || {};
    function v(k) { return Core.cleanNumber(f[k]); }
    var rp = Core.pickRoi(f);
    var roiMiss = !rp.value;
    var tpl = S.settings.taskNameTemplate || '{plan}';
    var nameVol = Core.buildTaskName(src, 'volume', { template: tpl });
    var nameCost = Core.buildTaskName(src, 'cost', { template: tpl });
    var nameSame = nameVol === nameCost;
    var nameDefault = nameSame ? nameVol : '';
    var nameOv = investTaskNameOverride(src);
    var taskInputVal = nameOv || nameDefault;
    var taskPlaceholder = nameSame ? ('留空按模板：' + nameVol) : ('留空按模板：放量 ' + nameVol + ' / 控成本 ' + nameCost);
    var finalNameVol = nameOv || nameVol, finalNameCost = nameOv || nameCost;
    var busy = !!(ui.investing || ui.checkingMaterials || ui.readingMaterials);

    h.push('<div class="qf-card">');
    var sortMode = ui.investSort === 'name' ? 'name' : 'recent';
    h.push('<div class="qf-split"><div class="qf-small"><b>数据来源计划</b>（点开可搜，共 ' + all.length + ' 条）</div>' +
      '<div class="qf-row" title="下拉列表的排列顺序：按最近采集，或按任务名称 A→Z"><span class="qf-small">排序</span>' +
      '<button class="qf-chip' + (sortMode === 'recent' ? ' active' : '') + '" data-act="invest-sort" data-sort="recent" title="最近采集的排最前">最近在前</button>' +
      '<button class="qf-chip' + (sortMode === 'name' ? ' active' : '') + '" data-act="invest-sort" data-sort="name" title="按任务名称 A→Z（数字按大小）">名称A→Z</button></div></div>');
    var ordered = Core.sortPickerRecords ? Core.sortPickerRecords(all, sortMode) : all.slice().reverse();
    var buckets = {}, bOrder = [];
    ordered.forEach(function (p) {
      var gn = groupNameOfRecord(p.id) || '未归组';
      if (!buckets[gn]) { buckets[gn] = []; bOrder.push(gn); }
      buckets[gn].push(p);
    });
    h.push('<select class="qf-select qf-mt6" data-act="invest-plan">' + bOrder.map(function (gn) {
      return '<optgroup label="' + esc(gn) + '">' + buckets[gn].map(function (p) {
        var pf = p.fields || {};
        var prp = Core.pickRoi(pf);
        var desc = '预算 ' + (Core.cleanNumber(pf.budget) || '-') + ' · ROI ' + (prp.value ? (prp.value + '（' + prp.label + '）') : '待填') + ' · 出价 ' + (Core.cleanNumber(pf.bid) || '无');
        var kw = [p.planId, p.manualGroup, p.id, Core.cleanNumber(pf.budget), prp.value, Core.cleanNumber(pf.bid)].filter(function (x) { return !!x || x === 0; }).join(' ');
        return '<option value="' + esc(p.id) + '" data-kw="' + esc(kw) + '"' + (p.id === src.id ? ' selected' : '') + '>' + esc(String(p.name).slice(0, 34)) + '（' + esc(desc) + '）</option>';
      }).join('') + '</optgroup>';
    }).join('') + '</select>');
    h.push('<div class="qf-small qf-mt6">全部长期记录都可直接选（共 ' + all.length + ' 条长期记录 · ' + bOrder.length + ' 个计划组），已按「' + (sortMode === 'name' ? '名称 A→Z' : '最近采集在前') + '」排列，计划组也跟着排。点开下拉直接打字就能搜：任务名、计划组、计划ID、手动分组（多个词用空格隔开）。选过的来源计划会记住；选中哪条，下方的追投目标、素材ID清单、核对与追投前自动勾选的素材都会同步换成这条计划的。</div>');
    h.push('<div class="qf-row qf-mt6">' +
      '<span class="qf-badge ' + (v('budget') ? 'blue' : 'gray') + '">预算 ' + esc(v('budget') || '-') + '</span>' +
      (rp.value
        ? '<span class="qf-badge amber" title="有效 ROI：自动取「ROI目标 / 1小时ROI」里有值的那个（' + esc(rp.label) + '）">ROI ' + esc(rp.value) + '（' + esc(rp.label) + '）</span>'
        : '<span class="qf-badge red" title="ROI目标 和 1小时ROI 都没值：点「控成本·ROI」会直接弹出补填框，填上就继续；也可以改用「控成本·出价」">ROI 待填写</span>') +
      '<span class="qf-badge ' + (v('bid') ? 'blue' : 'gray') + '">出价 ' + esc(v('bid') || '无（点了可补填）') + '</span>' +
      '<span class="qf-badge ' + (v('duration') ? 'blue' : 'gray') + '">追投时长 ' + esc(v('duration') || '-') + ' 小时</span>' +
      '</div>');
    if (roiMiss) {
      h.push('<div class="qf-alert warn qf-mt6"><b>这条记录的两个 ROI 都空着：</b>点「控成本·ROI」会先弹出补填框，填一个数值（会写回任务记录）就自动继续追投，不用再去记录里到处找；点「控成本·出价」缺出价时也会弹框，可填上或选「留空继续」。</div>');
    }

    h.push('<div class="qf-card qf-mt6" style="padding:6px 8px"><div class="qf-small"><b>本次任务名称（可改）</b>：只改这一次填进弹窗的名字，不改任务记录本身（同名去重 / 监控仍按原计划名对上）。</div>' +
      '<div class="qf-btns qf-mt6"><input class="qf-inp" id="qf-invest-taskname" data-act="invest-taskname" style="flex:1;min-width:0" value="' + esc(taskInputVal) + '" placeholder="' + esc(taskPlaceholder) + '" title="留空 = 按设置里的任务名模板">' +
      (nameOv ? '<button class="btn sm" data-act="invest-taskname-reset" title="清掉自定义名称，回到默认模板">恢复默认</button>' : '') + '</div>' +
      '<div class="qf-small qf-mt6">本次将填：放量 → <b>' + esc(finalNameVol) + '</b>；控成本（ROI / 出价）→ <b>' + esc(finalNameCost) + '</b>' + (nameOv ? '（已自定义）' : '') + '</div></div>');

    h.push('<div class="qf-btns qf-mt6">' +
      '<button class="btn primary" data-act="invest-volume"' + (busy ? ' disabled' : '') + ' title="点页面上的“追投”，切到放量追投，填调控总预算 / 调控时长 / 任务名称；不点提交">追投并填写数据（放量）</button>' +
      '<button class="btn primary' + (roiMiss ? ' qf-need' : '') + '" data-act="invest-cost" data-opt="roi"' + (busy ? ' disabled' : '') + ' title="' + (roiMiss ? '缺 ROI：点了会先弹出补填框，填上 1小时净成交ROI目标（会写回记录）就自动继续追投；也可以改用控成本·出价' : '点页面上的“追投”，切到控成本追投 → 1小时净成交ROI，只填 ROI 目标（ROI目标 / 1小时ROI 取有值的）+ 调控日预算 + 任务名称；不点提交') + '">追投并填写数据（控成本·ROI）</button>' +
      '<button class="btn primary" data-act="invest-cost" data-opt="bid"' + (busy ? ' disabled' : '') + ' title="点页面上的“追投”，切到控成本追投 → 直播间成交，只填 我的出价（没有出价时先弹补填框，可填上保存或选留空继续）+ 调控日预算 + 任务名称；不点提交">追投并填写数据（控成本·出价）</button>' +
      '</div>');
    h.push('<div class="qf-small qf-mt6">用法：先在本页把要追投的素材勾好（或页面上已选中素材）→ 点上面任一按钮。扩展会替你点页面上的“追投”打开弹窗并填好数据，<b>不会点弹窗里的“提交”</b>，请核对后自己点提交。<b>控成本·ROI</b> 只填 ROI 字段（取有数值的那个），记录里两个 ROI 都空时会先弹出补填框；<b>控成本·出价</b> 只填「我的出价」，记录里没出价时也会弹框，可填上保存或选「留空继续」（留空时其余照填）。</div>');

    h.push(comboSectionHtml(src, busy));
    h.push(calibSectionHtml());
    h.push(queueSectionHtml(src, busy));
    h.push(investStatusHtml());
    h.push('</div></div>');
    return h.join('');
  }

  function investStatusHtml() {
    var h = [];
    if (ui.investing) {
      h.push('<div class="qf-alert info" id="qf-invest-progress" style="border-color:#bfdbfe;background:#eff6ff"><b>正在' + esc(investModeLabel(ui.investing.mode, ui.investing.built && ui.investing.built.optimize)) + '：</b>' +
        (ui.investing.stage === 'check' ? '先按素材ID把要追投的素材逐个勾好并确认页面“已选 N 个”同步，再点“追投”填写数据…' : (ui.investing.stage === 'trigger' ? '正在点击页面上的“追投”按钮并等待弹窗出现…' : '弹窗已打开，正在填写记录的数据…')) + '</div>');
    }
    var li = ui.lastInvest;
    if (li) {
      var r = li.res || {};
      h.push('<div class="qf-card qf-mt6" id="qf-invest-result" style="border-color:' + (r.ok ? '#86efac' : '#fcd34d') + ';background:' + (r.ok ? '#f0fdf4' : '#fffbeb') + '">' +
        '<div class="qf-split"><span class="qf-name">上次追投填写：' + esc(investModeLabel(li.mode, li.optimize)) + (r.ok ? ' · 已填写' : (r.stage === 'done' ? ' · 部分完成' : ' · 未完成')) + '</span><span class="qf-small">' + esc(new Date(li.at).toLocaleTimeString()) + '</span></div>' +
        ((r.filled && r.filled.length) ? '<div class="qf-small qf-mt6">' + r.filled.map(function (ft) {
          var diff = (ft.actual !== ft.want);
          return '<div>· ' + esc(ft.label) + '：<b>' + esc(ft.actual || '（空）') + '</b>' + (diff ? '（期望 ' + esc(ft.want) + '）' : '') + '</div>';
        }).join('') + '</div>' : '') +
        ((r.error) ? '<div class="qf-small qf-mt6" style="color:#b91c1c"><b>失败原因：</b>' + esc(r.error) + '</div>' : '') +
        ((li.warnings && li.warnings.length) ? '<div class="qf-small qf-mt6">' + li.warnings.map(function (w) { return '· ' + esc(w); }).join('<br>') + '</div>' : '') +
        ((r.warnings && r.warnings.length) ? '<div class="qf-small qf-mt6">' + r.warnings.map(function (w) { return '· ' + esc(w); }).join('<br>') + '</div>' : '') +
        '<div class="qf-small qf-mt6"><b>没有点击弹窗里的“提交”</b>，请核对数字和任务名称后自己点提交。</div>' +
        '</div>');
    }
    return h.join('');
  }

  /* ------------------------ v1.14.0：追投前缺 ROI / 出价 → 面板内补填弹窗 ------------------------ */
  function askHtml() {
    var a = ui.askFill;
    if (!a) return '';
    var rec = S.records[a.planId] || {};
    var isRoi = a.kind === 'roi';
    var title = isRoi ? '缺 1小时净成交ROI目标，先补上再追投' : '缺「我的出价」，先补上再追投';
    var desc = isRoi
      ? '「控成本·ROI」只填 1小时净成交ROI目标。这里填的数值会写回这条任务记录（只改本机快照，不动千川页面），保存后马上继续自动勾选素材、点“追投”并填数。'
      : '「控成本·出价」只填“我的出价”。填上会写回任务记录并继续；暂时没有出价可点「留空继续」，弹窗里“我的出价”留空、其余照填（提交仍由你点）。';
    return '<div class="qf-ask-mask" data-act="ask-cancel-mask">' +
      '<div class="qf-card qf-ask" role="dialog" aria-modal="true" aria-label="' + esc(title) + '">' +
      '<div class="qf-split"><span class="qf-name">' + esc(title) + '</span><span class="qf-small" title="' + esc(rec.name || a.planId) + '">' + esc(String(rec.name || a.planId).slice(0, 18)) + '</span></div>' +
      '<div class="qf-small qf-mt6">' + esc(desc) + '</div>' +
      '<div class="qf-small qf-mt6"><b>' + (isRoi ? '1小时净成交ROI目标' : '我的出价（元）') + '</b></div>' +
      '<input class="qf-inp qf-ask-inp' + (a.err ? ' qf-need' : '') + '" id="qf-ask-input" data-act="ask-input" type="text" inputmode="decimal" autocomplete="off" spellcheck="false" placeholder="' + (isRoi ? '如 7.2' : '如 180') + '" value="' + esc(a.value || '') + '">' +
      '<div class="qf-small qf-ask-err" id="qf-ask-err">' + (a.err ? esc(a.err) : '') + '</div>' +
      '<div class="qf-btns qf-mt6">' +
      '<button class="btn primary" data-act="ask-save">保存并继续追投</button>' +
      (isRoi ? '' : '<button class="btn" data-act="ask-skip">留空继续</button>') +
      '<button class="btn" data-act="ask-cancel">取消</button></div>' +
      '</div></div>';
  }
  function askSetErr(msg) {
    var a = ui.askFill; if (!a) return;
    a.err = msg;
    var el = wrap && wrap.querySelector('#qf-ask-err');
    var inp = wrap && wrap.querySelector('#qf-ask-input');
    if (el) el.textContent = msg;
    if (inp) { inp.classList.add('qf-need'); try { inp.focus(); } catch (e) {} }
  }
  function askSave(skip) {
    var a = ui.askFill; if (!a) return;
    if (skip && a.kind === 'roi') return;
    var rec = S.records[a.planId];
    if (!rec) { ui.askFill = null; render(); toast('这条记录已不存在'); return; }
    var inp = wrap && wrap.querySelector('#qf-ask-input');
    var raw = inp ? String(inp.value || '').trim() : String(a.value || '').trim();
    if (!skip) {
      if (!raw) { askSetErr(a.kind === 'roi' ? '请先填 1小时净成交ROI目标，再点「保存并继续追投」' : '请先填出价；没有出价可以点「留空继续」'); return; }
      var num = Core.cleanNumber(raw);
      if (!num || !(parseFloat(num) > 0)) { askSetErr('请输入大于 0 的数字（如 ' + (a.kind === 'roi' ? '7.2' : '180') + '），不要带单位或文字'); return; }
      if (!rec.fields || typeof rec.fields !== 'object') rec.fields = {};
      var key = a.kind === 'roi' ? 'roi1h' : 'bid';
      rec.fields[key] = num;
      log('info', '补填预设计数值', rec.name || a.planId, (a.kind === 'roi' ? '1小时ROI目标=' : '出价=') + num,
        '在追投前补填弹窗里填写，已写回本机任务记录（只改记录快照，不动千川页面）；随后继续自动勾选素材 / 点“追投”并填数，不点提交。');
      toast('已保存到任务记录：' + (a.kind === 'roi' ? '1小时净成交ROI目标 ' : '我的出价 ') + num + '，继续追投…', 2800);
    } else {
      log('info', '控成本·出价留空继续', rec.name || a.planId, '记录里没有出价：弹窗里“我的出价”留空、其余照填', '按你的选择不补出价；核对弹窗时请手动补上出价，扩展不点提交。');
    }
    var ctx = { planId: a.planId, mode: a.mode === 'volume' ? 'volume' : 'cost', optimize: a.optimize || 'roi', askDone: true };
    if (a.targetIds) ctx.targetIds = a.targetIds;
    ui.askFill = null;
    S.rev++; saveNow(); render();
    doInvest(ctx.mode, ctx);
  }
  function doInvest(mode, opts) {
    opts = opts || {};
    syncAccountFromPage();
    if (ui.investing) { toast('正在追投并填写，请稍候…'); return Promise.resolve(null); }
    if (ui.checkingMaterials) { toast('正在逐个勾选素材，等它勾完再追投'); return Promise.resolve(null); }
    if (ui.readingMaterials) { toast('正在读取素材浮层，等它读完再追投'); return Promise.resolve(null); }
    var g = currentGroup();
    var all = allRecordList();
    var src = (opts.planId && S.records[opts.planId]) || pickInvestSource(all);
    if (!src) { toast('还没有任务记录：请先在“采集”页采集计划 / 追投任务列表'); return Promise.resolve(null); }
    var gname = g ? g.name : (src.name || '');
    ui.investPlanId = src.id;
    S.lastInvestPlanId = src.id;
    var optimize = opts.optimize || 'auto';
    // v1.14.0：手动点「控成本·ROI / 控成本·出价」缺值时，直接弹面板内补填框（不动页面、不点追投）；队列自动执行不弹
    if (mode === 'cost' && !opts.fromQueue && !opts.askDone) {
      var askFields = src.fields || {};
      if (optimize === 'roi' && !Core.pickRoi(askFields).value) {
        ui.lastInvest = null;
        ui.askFill = { planId: src.id, mode: mode, optimize: 'roi', kind: 'roi', targetIds: opts.targetIds ? opts.targetIds.slice() : null, value: '', err: '' };
        S.rev++; saveNow(); render();
        return Promise.resolve(null);
      }
      if (optimize === 'bid' && !Core.cleanNumber(askFields.bid)) {
        ui.lastInvest = null;
        ui.askFill = { planId: src.id, mode: mode, optimize: 'bid', kind: 'bid', targetIds: opts.targetIds ? opts.targetIds.slice() : null, value: '', err: '' };
        S.rev++; saveNow(); render();
        return Promise.resolve(null);
      }
    }
    var built = Core.buildInvestPlan(src, mode, { optimize: optimize, template: S.settings.taskNameTemplate, taskName: opts.taskName || investTaskNameOverride(src) || undefined });
    if (mode === 'cost') {
      if (built.optimize === 'roi' && !(built.values.roi || built.values.roi1h)) {
        toast('这条记录没填 ROI（ROI目标 / 1小时ROI 都为空）：先在“任务记录 → 编辑预设计数值”补上，或改用「控成本·出价」', 5000);
        return Promise.resolve(null);
      }
      if (!built.optimize) {
        toast('控成本追投缺少出价 / ROI 记录：请先在列表页采集该计划，或在“任务记录 → 编辑预设计数值”补上 ROI / 出价，再点对应的控成本按钮', 4800);
        return Promise.resolve(null);
      }
    }
    var targets = opts.targetIds ? Core.uniq(opts.targetIds) : materialTargets();
    if (!targets.length && !opts.targetIds && ui.comboMode && ui.comboMode !== 'source') {
      toast('素材来源里还没有可用的素材ID：请勾选要合并的记录，或粘贴素材ID', 4200);
      return Promise.resolve(null);
    }
    var meta = { mode: mode, optimize: built.optimize, planName: src.name, planId: src.id, taskName: built.taskName, values: built.values, warnings: built.warnings.slice() };
    ui.lastInvest = null;
    ui.investing = { mode: mode, stage: targets.length ? 'check' : 'trigger', planName: src.name, built: built };
    if (targets.length) {
      ui.checkingMaterials = { done: 0, total: targets.length, current: targets[0] || '', ok: 0, failed: 0, already: 0, missing: 0, forInvest: true };
    }
    render();

    var abortedRes = null;
    function abortBeforeInvest(reason, detail) {
      ui.checkingMaterials = null;
      ui.investing = null;
      var res = { ok: false, stage: 'check-before-invest', error: reason, filled: [], warnings: [], submitClicked: false };
      abortedRes = res;
      ui.lastInvest = { at: Date.now(), mode: mode, optimize: built.optimize, planName: src.name, taskName: built.taskName, values: built.values, warnings: built.warnings.slice(), res: res };
      log('warn', '追投并填写数据', gname, '未点“追投”：' + reason, detail || '没有点击提交。');
      S.rev++; saveNow(); render();
      toast(reason + '；已停在当前页，没有点“追投”', 5600);
    }

    var chain = Promise.resolve(true);
    if (targets.length) {
      chain = Promise.resolve().then(function () {
        return Dom.checkMaterials(targets, false, {
          uncheckExtra: S.settings.autoUncheckExtras !== false,
          onProgress: function (done, total, id, state) {
            var c = ui.checkingMaterials; if (!c) return;
            c.done = done; c.total = total; c.current = id;
            if (state === 'ok') c.ok++; else if (state === 'failed') c.failed++; else if (state === 'already') c.already++; else if (state === 'missing') c.missing++;
            render();
          }
        });
      }).then(function (audit) {
        ui.checkingMaterials = null;
        audit = audit || {};
        S.materialAudit = Object.assign({ groupKey: investAuditKey(), at: Date.now(), url: location.href, rowCount: audit.rowCount || 0 }, audit);
        var clicked = audit.clicked || [];
        var already = audit.alreadyChecked || [];
        var failed = audit.clickFailed || [];
        var missing = audit.missingOnPage || [];
        var uncheckedN = (audit.unchecked || []).slice();
        var unFailed = (audit.uncheckFailed || []).slice();
        var infos = audit.clickFailedInfo || [];
        var unfailInfos = audit.uncheckFailedInfo || [];
        var ckResult = '确认勾选 ' + clicked.length + ' 个' + (already.length ? '；已勾选 ' + already.length + ' 个' : '') + (uncheckedN.length ? '；取消非目标已勾选 ' + uncheckedN.length + ' 个' : '') + (failed.length ? '；点了没生效 ' + failed.length + ' 个' : '') + (unFailed.length ? '；取消非目标未生效 ' + unFailed.length + ' 个' : '') + (missing.length ? '；未找到 ' + missing.length + ' 个' : '');
        if (failed.length || missing.length || unFailed.length) {
          var reason = '追投前自动勾选素材未完成：' + (failed.length ? failed.length + ' 个点了没生效' : '') + (failed.length && (missing.length || unFailed.length) ? '、' : '') + (missing.length ? missing.length + ' 个本页没找到' : '') + (missing.length && unFailed.length ? '、' : '') + (unFailed.length ? unFailed.length + ' 个非目标取消失败' : '');
          var detail = (infos.length ? '未生效原因：' + infos.slice(0, 5).map(function (x) { return x.id + '（' + (x.reason || '点后页面没有变成已勾选') + '）'; }).join('；') + '；' : '') +
            (unFailed.length ? '非目标取消失败：' + unFailed.map(function (id) { var fi = unfailInfos.filter(function (x) { return x.id === id; })[0]; return id + (fi && fi.reason ? '（' + fi.reason + '）' : ''); }).join('；') + '；' : '') +
            (missing.length ? '本页未找到：' + missing.join('、') + '；' : '') +
            '已确认勾上 ' + clicked.length + ' 个' + (already.length ? '，原本已勾选 ' + already.length + ' 个' : '') + (uncheckedN.length ? '，已取消非目标 ' + uncheckedN.length + ' 个' : '') +
            '；请核对页面顶部“已选 N 个视频”是否包含目标素材并手动处理后，再点“追投并填写数据”；没有点“追投”，也没有点提交。';
          // 只是“本页没找到”且已经有找到的素材：给一个选择——只勾本页找到的继续，或取消留在当前页
          var canPartial = !failed.length && !unFailed.length && missing.length > 0 && (clicked.length + already.length) > 0 && !opts.fromQueue;
          var goPartial = false;
          if (canPartial) {
            try {
              goPartial = window.confirm('本页没找到 ' + missing.length + ' 个素材：\n' + missing.slice(0, 15).join('、') + (missing.length > 15 ? ' 等' : '') +
                '\n\n点【确定】：只勾本页找到的 ' + (clicked.length + already.length) + ' 个，继续点“追投”并填写（缺的素材写进日志，本次不勾）\n点【取消】：不继续，留在当前页重新选素材 / 换来源');
            } catch (e) { goPartial = false; }
          }
          if (!goPartial) {
            log((clicked.length || already.length || uncheckedN.length) ? 'warn' : 'info', '追投前自动勾选素材', gname, ckResult, '这是点“追投并填写数据”前的自动勾选；没有点“追投”，也没有点提交。');
            abortBeforeInvest(reason, detail);
            return false;
          }
          var skipNote = '本页没找到 ' + missing.length + ' 个素材（' + missing.slice(0, 12).join('、') + (missing.length > 12 ? ' 等' : '') + '），按你的选择只勾本页找到的 ' + (clicked.length + already.length) + ' 个继续追投';
          built.warnings.push(skipNote);
          meta.warnings = built.warnings.slice();
          log('warn', '追投前自动勾选素材', gname, '只勾本页找到的继续：' + ckResult,
            '本页没找到 ' + missing.join('、') + '；按你的选择跳过缺的素材继续点页面上的“追投”并填写数据；缺的素材本次没有勾选，也没有点提交。');
        } else {
          log('ok', '追投前自动勾选素材', gname, ckResult,
            '这是点“追投并填写数据”前的自动勾选：先按素材ID把要追投的素材逐个勾好，并取消页面上其他已勾选的非目标素材，确认页面“已选 N 个”同步，再点页面上的“追投”；没有点击提交。');
        }
        if (ui.investing) ui.investing.stage = 'trigger';
        S.rev++; saveNow(); render();
        return true;
      });
    }

    return chain.then(function (go) {
      if (go === false) return { aborted: true, res: abortedRes, meta: meta };
      if (ui.investing) ui.investing.stage = 'trigger';
      render();
      var calib = (S.settings.fieldCalib && S.settings.fieldCalib[mode]) || {};
      return Dom.autoInvestAndFill({ mode: mode, optimize: built.optimize, values: built.values, calib: calib }).then(function (res) {
        ui.investing = null;
        ui.lastInvest = { at: Date.now(), mode: mode, optimize: built.optimize, planName: src.name, taskName: built.taskName, values: built.values, warnings: built.warnings.slice(), res: res };
        var filledText = (res.filled || []).map(function (f) { return f.label + '=' + (f.actual || f.want); }).join('、');
        var allWarnings = built.warnings.concat(res.warnings || []);
        if (res.ok) {
          log('ok', '追投并填写数据', gname, '已点“追投”并填写 ' + (res.filled || []).length + ' 项：' + filledText,
            '模式：' + investModeLabel(mode, built.optimize) + '；数据来源计划：' + src.name + '；' + (allWarnings.length ? '提示：' + allWarnings.join('；') + '；' : '') + '没有点击弹窗里的“提交”，请核对后自己点提交。');
          toast('已点“追投”并填好：' + filledText.slice(0, 64) + '；请核对后自己点提交', 5400);
        } else if (res.stage === 'done') {
          log('warn', '追投并填写数据', gname, '弹窗已打开，填写不完整' + (filledText ? '：' + filledText : ''),
            '模式：' + investModeLabel(mode, built.optimize) + '；' + (allWarnings.length ? allWarnings.join('；') : '弹窗里没认到可填的字段') + '；没有点击提交。');
          toast('弹窗已打开，但有些字段没填上：' + (allWarnings[0] || '请手动补填'), 5200);
        } else {
          log('error', '追投并填写数据', gname, '失败（' + res.stage + '）', (res.error || '') + (allWarnings.length ? '｜' + allWarnings.join('；') : '') + '；没有点击提交。');
          toast(res.error || '追投并填写数据失败，请确认停在素材列表页并已勾选素材', 4800);
        }
        S.rev++; saveNow(); render();
        return { aborted: false, res: res, meta: meta };
      });
    }).catch(function (err) {
      ui.checkingMaterials = null;
      ui.investing = null;
      log('error', '追投并填写数据', gname, '中断', String((err && err.message) || err || '').slice(0, 160));
      S.rev++; saveNow(); render();
      toast('追投并填写出错：' + String((err && err.message) || err || '').slice(0, 100), 4200);
      return { aborted: false, res: { ok: false, stage: 'error', error: String((err && err.message) || err || '').slice(0, 160), filled: [], warnings: [], submitClicked: false }, meta: meta };
    });
  }

  function investFromRecord(id, mode, optimize) {
    var rec = S.records[id];
    if (!rec) { toast('这条记录不存在或已被删除'); return; }
    syncAccountFromPage();
    if ((rec.accountKey || 'unknown') !== activeAccountKey()) {
      toast('这条记录属于账户“' + accountNameOfRec(rec) + '”，请先切到该账户的千川素材列表页再直接追投', 5200);
      return;
    }
    if (ui.investing) { toast('正在追投并填写，请稍候…'); return; }
    if (ui.checkingMaterials) { toast('正在逐个勾选素材，等它勾完再追投'); return; }
    if (ui.readingMaterials) { toast('正在读取素材浮层，等它读完再追投'); return; }
    var ids = (rec.materialIds || []).slice();
    if (!ids.length) {
      toast('这条记录还没有素材ID：请先到“采集”页补读素材ID / 手动读取浮层；或在素材页手动勾选后到“追投”页操作', 5200);
      return;
    }
    ui.investPlanId = id;
    S.lastInvestPlanId = id;
    S.rev++; saveNow();
    var om = mode === 'volume' ? 'volume' : (optimize === 'bid' ? 'bid' : 'roi');
    doInvest(mode === 'volume' ? 'volume' : 'cost', { planId: id, targetIds: ids, optimize: om });
  }

  /* ------------------------------ 追投队列（半自动：一条一条填好，停住等你提交） ------------------------------ */
  function queueOfAccount(ak) {
    ak = ak || activeAccountKey();
    return (S.queue || []).filter(function (q) { return (q.accountKey || 'unknown') === ak; });
  }
  function queueItemById(id) { return (S.queue || []).filter(function (q) { return q.id === id; })[0] || null; }
  function queueStatusLabel(st) {
    return ({ pending: '待处理', filling: '正在填写…', filled: '已填好 · 等你提交', submitted: '已提交', skipped: '已跳过', failed: '失败' })[st] || st;
  }
  function queueStatusBadge(st) {
    var cls = st === 'submitted' ? 'green' : (st === 'filled' ? 'blue' : (st === 'failed' ? 'red' : (st === 'filling' ? 'amber' : 'gray')));
    return '<span class="qf-badge ' + cls + '">' + esc(queueStatusLabel(st)) + '</span>';
  }
  // extra（可选）：{ omitMats: [不参与的素材ID（监控里的待删素材）], note: '队列备注' }
  function addToQueue(recordId, mode, optimize, silent, extra) {
    var rec = S.records[recordId];
    if (!rec) return false;
    if ((rec.accountKey || 'unknown') !== activeAccountKey()) {
      toast('这条记录属于账户“' + accountNameOfRec(rec) + '”，请先切到该账户的千川页面再入队', 4200);
      return false;
    }
    if (!(rec.materialIds || []).length) { toast('这条记录还没有素材ID：先到采集页补读/手动读取后再入队', 3800); return false; }
    extra = extra || {};
    var omitSet = {}, omit = [];
    (extra.omitMats || []).forEach(function (id) { id = String(id || ''); if (id && !omitSet[id]) { omitSet[id] = 1; omit.push(id); } });
    var leftIds = (rec.materialIds || []).map(String).filter(function (id) { return !omitSet[id]; });
    if (!leftIds.length && omit.length) { toast('这个计划的素材全部标成待删了：重建没有可用的素材，请先取消一部分待删', 4600); return false; }
    mode = mode === 'volume' ? 'volume' : 'cost';
    var dup = (S.queue || []).filter(function (q) { return q.recordId === recordId && q.mode === mode && (q.status === 'pending' || q.status === 'filled'); })[0];
    if (dup) { toast('队列里已有这条（' + (mode === 'volume' ? '放量' : '控成本') + '）', 2800); return false; }
    S.queue.push({
      id: 'q' + Date.now().toString(36) + Math.random().toString(36).slice(2, 5),
      recordId: recordId, name: rec.name || recordId, mode: mode,
      optimize: (optimize === 'roi' || optimize === 'bid') ? optimize : 'auto',
      status: 'pending', accountKey: rec.accountKey || 'unknown', accountName: rec.accountName || '', accountId: rec.accountId || '',
      addedAt: Date.now(), filledAt: 0, values: null, omitMats: omit, note: String(extra.note || '')
    });
    S.rev++; saveNow();
    if (!silent) {
      log('info', '加入追投队列', rec.name || recordId, (mode === 'volume' ? '放量' : '控成本') + ' · 队列第 ' + queueOfAccount().length + ' 条', '队列逐条自动勾选并填数，每条填完停住等你提交；扩展不点提交。');
      render(); toast('已加入追投队列');
    }
    return true;
  }
  function removeQueueItem(id) {
    var it = queueItemById(id); if (!it) return;
    if (it.status === 'filling') { toast('这条正在填写，请等它结束'); return; }
    S.queue = (S.queue || []).filter(function (q) { return q.id !== id; });
    S.rev++; saveNow(); render();
  }
  function clearQueueDone() {
    var ak = activeAccountKey();
    var before = (S.queue || []).length;
    S.queue = (S.queue || []).filter(function (q) { return (q.accountKey || 'unknown') !== ak || q.status === 'pending' || q.status === 'filled' || q.status === 'filling'; });
    S.rev++; saveNow(); render();
    toast('已清理当前账户 ' + (before - S.queue.length) + ' 条已结束/失败项');
  }
  function pauseQueue() {
    ui.queuePaused = true; ui.queueRunning = false; render();
    toast('已暂停队列（不会自动开下一条；当前正在填的那条仍会完成填写）');
  }
  function startQueue() {
    if (ui.investing) { toast('正在追投并填写，请稍候…'); return; }
    var list = queueOfAccount();
    if (!list.length) { toast('当前账户的追投队列是空的：先在任务记录把预设计划加入队列，或在追投页把“当前数据来源”加入队列', 4600); return; }
    var filled = list.filter(function (q) { return q.status === 'filled'; })[0];
    if (filled) { toast('队列里有一条已填好待提交：请先在页面核对并提交，再点“已提交，下一条”或“跳过这条”', 5000); render(); return; }
    if (!list.some(function (q) { return q.status === 'pending'; })) {
      var failed0 = list.filter(function (q) { return q.status === 'failed'; })[0];
      if (failed0) { failed0.status = 'pending'; failed0.note = ''; }
      else { toast('队列里没有待处理的条目（只剩已提交/跳过/失败）'); return; }
    }
    ui.queueRunning = true; ui.queuePaused = false;
    render();
    queueRunNext();
  }
  function queueRunNext() {
    if (!ui.queueRunning || ui.queuePaused) { ui.queueRunning = false; render(); return; }
    var list = queueOfAccount();
    if (list.some(function (q) { return q.status === 'filled'; })) { ui.queueRunning = false; S.rev++; saveNow(); render(); return; }
    var item = list.filter(function (q) { return q.status === 'pending'; })[0];
    if (!item) { ui.queueRunning = false; S.rev++; saveNow(); render(); toast('追投队列已完成当前账户全部条目'); return; }
    var rec = S.records[item.recordId];
    if (!rec) { item.status = 'failed'; item.note = '记录已不存在'; S.rev++; saveNow(); render(); queueRunNext(); return; }
    var omitSet = {};
    (item.omitMats || []).forEach(function (id) { omitSet[String(id)] = 1; });
    var qTargets = (rec.materialIds || []).map(String).filter(function (id) { return !omitSet[id]; });
    if (!(rec.materialIds || []).length) {
      item.status = 'failed'; item.note = '没有素材ID';
      ui.queueRunning = false; S.rev++; saveNow(); render();
      log('warn', '追投队列', item.name, '停在“' + item.name + '”：没有素材ID', '请先补读素材ID，或在队列里移除/跳过该条后点“继续队列”。');
      toast('队列停在“' + item.name + '”：没有素材ID；请先补读或跳过该条', 5200);
      return;
    }
    if (!qTargets.length) {
      item.status = 'failed'; item.note = '素材全部标为待删，没有可用素材';
      ui.queueRunning = false; S.rev++; saveNow(); render();
      log('warn', '追投队列', item.name, '停在“' + item.name + '”：素材全部标为待删', '这条队列项排除了待删素材后没有剩余素材；请回监控页取消部分待删，或在队列里重试/跳过。');
      toast('队列停在“' + item.name + '”：素材全部标为待删；请先取消部分待删或跳过该条', 5200);
      return;
    }
    item.status = 'filling'; item.note = '';
    S.rev++; saveNow(); render();
    doInvest(item.mode, { planId: item.recordId, targetIds: qTargets, optimize: item.optimize || 'auto', fromQueue: true }).then(function (out) {
      if (item.status === 'filling') item.status = 'pending';
      var res = out && out.res;
      if (!out || !res) { item.status = 'failed'; item.note = '未执行（可能被其他操作占用）'; ui.queueRunning = false; S.rev++; saveNow(); render(); return; }
      if (out.aborted || (!res.ok && res.stage !== 'done')) {
        item.status = 'failed';
        item.note = String(res.error || res.stage || '未完成').slice(0, 120);
        ui.queueRunning = false;
        S.rev++; saveNow(); render();
        log('warn', '追投队列', item.name, '停在“' + item.name + '”：' + item.note, '没有点“追投”/没有点提交；请在页面处理或跳过该条后点“继续队列”。');
        toast('队列停在“' + item.name + '”：' + item.note.slice(0, 48), 5200);
        return;
      }
      item.status = 'filled'; item.filledAt = Date.now();
      item.values = res.actual || (out.meta && out.meta.values) || null;
      item.note = res.ok ? '' : ((res.warnings || []).join('；').slice(0, 160));
      var idx = list.indexOf(item) + 1;
      S.rev++; saveNow(); render();
      log('ok', '追投队列', item.name, '第 ' + idx + ' 条已填好，等你核对并提交', '模式：' + investModeLabel(item.mode, out.meta && out.meta.optimize) + '；扩展没有点提交。' + (S.settings.queueAutoNext ? '已开启“弹窗关闭后自动下一条”。' : '提交后请回面板点“已提交，下一条”。'));
      toast('队列第 ' + idx + ' 条已填好：请核对弹窗并自己点提交', 4200);
      if (S.settings.queueAutoNext) waitQueueModalClose(item.id);
    }).catch(function (err) {
      if (item.status === 'filling') item.status = 'failed';
      item.note = String((err && err.message) || err).slice(0, 100);
      ui.queueRunning = false; S.rev++; saveNow(); render();
    });
  }
  function waitQueueModalClose(itemId) {
    if (ui.queueWait && ui.queueWait.timer) clearTimeout(ui.queueWait.timer);
    var started = Date.now();
    function tick() {
      if (!S.settings.queueAutoNext) { ui.queueWait = null; return; }
      var open = false;
      try { open = !!Dom.findChaseModal(); } catch (e) {}
      if (!open) {
        var it = queueItemById(itemId);
        if (it && it.status === 'filled') {
          it.status = 'submitted'; it.note = '弹窗关闭后自动标记已处理（可能是提交或取消，请留意）';
          log('info', '追投队列', it.name, '弹窗已关闭，自动准备下一条', '扩展没有点提交；如果是取消/关闭弹窗，请到队列把这条改为跳过。');
        }
        ui.queueWait = null;
        S.rev++; saveNow(); render();
        setTimeout(function () { if (ui.queueRunning) queueRunNext(); }, 1500);
        return;
      }
      if (Date.now() - started > 180000) { ui.queueWait = null; return; }
      ui.queueWait = { timer: setTimeout(tick, 700), itemId: itemId };
    }
    ui.queueWait = { timer: setTimeout(tick, 900), itemId: itemId };
  }
  function queueConfirmCurrent() {
    var list = queueOfAccount();
    var filled = list.filter(function (q) { return q.status === 'filled'; })[0];
    if (!filled) { toast('队列里没有“已填好待提交”的条目'); return; }
    filled.status = 'submitted'; filled.note = '已确认提交';
    log('ok', '追投队列', filled.name, '已确认提交，准备下一条', '提交由你本人在千川弹窗里点击；扩展只记录状态。');
    S.rev++; saveNow(); render();
    toast('已记录为已提交，准备下一条…', 2200);
    ui.queueRunning = true; ui.queuePaused = false;
    setTimeout(function () { queueRunNext(); }, 900);
  }
  function queueSkipCurrent() {
    var list = queueOfAccount();
    var cur = list.filter(function (q) { return q.status === 'filled'; })[0] || list.filter(function (q) { return q.status === 'pending'; })[0];
    if (!cur) { toast('队列里没有可跳过的条目'); return; }
    cur.status = 'skipped'; cur.note = '手动跳过';
    log('info', '追投队列', cur.name, '已跳过', '');
    S.rev++; saveNow(); render();
    ui.queueRunning = true; ui.queuePaused = false;
    setTimeout(function () { queueRunNext(); }, 500);
  }
  function queueRetry(itemId) {
    var it = queueItemById(itemId); if (!it) return;
    if (it.status === 'failed' || it.status === 'skipped') { it.status = 'pending'; it.note = ''; S.rev++; saveNow(); render(); startQueue(); }
  }

  function renderMaterial() {
    var all = activeRecordList();
    var accInfo = activeAccountInfo();
    if (!all.length) {
      var otherN0 = S.order.length;
      return headerNote() + '<div class="qf-empty"><b>当前账户还没有任务记录</b>当前账户：' + esc(accountDisplayName(activeAccountKey(), accInfo.name || '未识别账户')) + (accInfo.id ? '（ID ' + esc(accInfo.id) + '）' : '') +
        '<br>为什么看不到其他账户的记录：采集页 / 追投页默认只显示当前页面右上角账户的数据，避免把别的账户素材勾进本账户。其他账户的长期记录保留在“账户看板 / 任务记录 / 素材搜索”。' +
        (otherN0 ? '<div class="qf-btns qf-mt6" style="justify-content:center"><button class="btn primary sm" data-act="tab" data-tab="dashboard">查看全部账户（' + accountOptions().length + ' 个 · ' + otherN0 + ' 条）</button>' +
          '<button class="btn danger sm" data-act="clear-other-records">清空其他账户采集（' + otherN0 + ' 条）</button></div>' : '') + '</div>';
    }
    var src = pickInvestSource(all);
    ui.investPlanId = src.id;
    var plans = [src];
    var ti = targetInfo();
    var targets = ti.ids;
    var mats = targets.map(function (id) {
      var pids = [];
      if (ti.mode === 'merge') ti.records.forEach(function (r) { if ((r.materialIds || []).indexOf(id) !== -1) pids.push(r.id); });
      else if (ti.mode === 'source') pids.push(src.id);
      return { id: id, count: Math.max(1, pids.length), planIds: pids };
    });
    var audit = S.materialAudit && S.materialAudit.groupKey === investAuditKey() ? S.materialAudit : null;
    var h = [];
    h.push(headerNote());
    h.push(diagCardHtml());

    // 追投目标 = 素材来源（本计划自带 / 合并多条记录 / 手动粘贴素材ID）；数值与任务名仍取当前数据来源计划
    var noMat = plans.filter(function (p) { return !(p.materialIds && p.materialIds.length); });
    var partMat = plans.filter(function (p) { return (p.materialIds || []).length && p.materialCount && p.materialIds.length < p.materialCount; });
    var srcModeLabel = ti.mode === 'source' ? '本计划自带' : (ti.mode === 'merge' ? ('合并 ' + ti.records.length + ' 条记录') : '手动粘贴素材ID');
    h.push('<div class="qf-sec"><div class="qf-sec-title">追投目标：' + esc(src.name) + '<span class="hint">素材来源：' + esc(srcModeLabel) + ' → ' + targets.length + ' 个素材ID</span></div>');
    h.push('<div class="qf-card" style="padding:6px 8px">' +
      '<div class="qf-plan" style="padding:4px 4px"><span class="nm">' + esc(src.name) + '</span><span class="qf-small">' + (src.planId ? 'ID ' + esc(src.planId) : '无ID') + '</span>' + planMaterialBadge(src) + '</div>' +
      '<div class="qf-small" style="padding:0 4px 4px">数据来源计划决定追投弹窗里的预算 / ROI / 出价 / 时长与任务名；要勾哪些素材由下面“追投”页的“素材来源”决定（默认本计划自带）。</div>' +
      '<div class="qf-btns qf-mt6"><button class="btn sm" data-act="tab" data-tab="capture">去采集页</button>' +
      '<button class="btn soft sm" data-act="retry-materials"' + (ui.readingMaterials ? ' disabled' : '') + ' title="需停留在追投任务列表页：对还没读到/没读全素材ID的计划重新悬停素材列读取浮层">补读素材ID（素材浮层）</button>' +
      '<button class="btn soft sm" data-act="export-diag" title="生成当前页结构摘要（已脱敏），反馈适配问题时直接粘贴">导出页面诊断（脱敏）</button></div></div>');
    if (ui.readingMaterials) h.push('<div class="qf-alert info" id="qf-mat-progress" style="border-color:#bfdbfe;background:#eff6ff">' + materialProgressHtml() + '</div>');
    if (noMat.length || partMat.length) {
      h.push('<div class="qf-alert warn"><b>当前数据来源计划没读到全部素材ID：</b>' +
        noMat.concat(partMat).slice(0, 8).map(function (p) {
          return '<div class="qf-small" style="margin-top:2px">· ' + esc(p.name) + '：' + (p.materialIds && p.materialIds.length ? '读 ' + p.materialIds.length + '/' + p.materialCount : '未读到') +
            (p.materialReadError ? '（' + esc(p.materialReadError) + '）' : '') + '</div>';
        }).join('') +
        '<div class="qf-small" style="margin-top:4px">请回到追投任务列表页，点“补读素材ID（素材浮层）”；或在列表页把鼠标移到对应行素材列上确认是否能出现“素材ID”浮层。缺少的素材不会被勾选，请在页面上手动补勾。自动补读仍读不到时，回采集页点“手动读取浮层”，自己把鼠标停在未读行的素材列上让扩展读取。</div></div>');
    }
    h.push('</div>');

    h.push(investSectionHtml());

    if (!mats.length) {
      var noTargetMsg = ti.mode === 'merge'
        ? '“合并多条记录”里还没有勾选出有素材ID的记录：请在上方“素材来源”里勾选至少 1 条已读到素材ID的记录。'
        : (ti.mode === 'manual'
          ? '“手动粘贴素材ID”里还没有解析到素材ID：请在上方“素材来源”里粘贴素材ID（空格/逗号/换行分隔）。'
          : '当前数据来源计划还没有识别到素材ID。素材列只显示“共N条视频”，单个素材的“素材ID”在鼠标悬停素材列展开的浮层里；可回列表页采集 / 补读素材ID，或在上方“数据来源计划”里换一条已读到素材ID的计划，或改用“素材来源 → 合并 / 手动粘贴”。');
      h.push('<div class="qf-alert warn"><b>本次追投还没有可用的素材ID。</b>' + noTargetMsg + '</div>');
      h.push('<div class="qf-btns qf-mt6"><button class="btn" data-act="read-materials">读取当前页素材行</button></div>');
      h.push('</div>');
      return h.join('');
    }

    h.push('<div class="qf-sec"><div class="qf-sec-title">按素材ID勾选页面素材（素材列表 / 关闭素材页 / 创建组页通用）<span class="hint">逐个勾选并确认真的勾上；自动取消非目标已勾选（可在设置关）；不点下一步/提交</span></div>');
    if (ui.checkingMaterials) {
      var ck = ui.checkingMaterials;
      h.push('<div class="qf-alert info" id="qf-check-progress" style="border-color:#bfdbfe;background:#eff6ff"><b>正在逐个按素材ID勾选：' + ck.done + ' / ' + ck.total + '</b>' +
        '<div class="qf-small" style="margin-top:4px">每勾一个都会等页面真的显示为已勾选并稳定后再勾下一个（避免连续点击被页面状态冲突吞掉只生效一个）；已确认 ' + ck.ok + '、原本已勾选 ' + ck.already + (ck.failed ? '、点击未生效 ' + ck.failed : '') + (ck.missing ? '、未找到 ' + ck.missing : '') + '。当前：' + esc(ck.current || '') + '</div></div>');
    }
    if (audit) {
      h.push('<div class="qf-card"><div class="qf-row">' +
        '<span class="qf-badge blue">目标 ' + targets.length + '</span>' +
        '<span class="qf-badge green">页面已找到 ' + audit.matched.length + '</span>' +
        '<span class="qf-badge ' + (audit.missingOnPage.length ? 'red' : 'gray') + '">页面未找到 ' + audit.missingOnPage.length + '</span>' +
        '<span class="qf-badge ' + (audit.extraChecked.length ? 'amber' : 'gray') + '">非目标但已勾选 ' + audit.extraChecked.length + '</span>' +
        ((audit.unchecked && audit.unchecked.length) ? '<span class="qf-badge blue">已取消非目标 ' + audit.unchecked.length + '</span>' : '') +
        ((audit.clickFailed && audit.clickFailed.length) ? '<span class="qf-badge red">点击后未生效 ' + audit.clickFailed.length + '</span>' : '') +
        ((audit.uncheckFailed && audit.uncheckFailed.length) ? '<span class="qf-badge red">取消失败 ' + audit.uncheckFailed.length + '</span>' : '') +
        '</div><div class="qf-small qf-mt6">核对时间 ' + esc(new Date(audit.at).toLocaleTimeString()) + ' · 页面识别到 ' + audit.rowCount + ' 行素材' +
        (audit.clicked ? ' · 最近一次自动勾选 ' + audit.clicked.length + ' 个' + ((audit.clickFailed && audit.clickFailed.length) ? '（' + audit.clickFailed.length + ' 个未生效）' : '') : '') +
        ((audit.unchecked && audit.unchecked.length) ? ' · 取消非目标已勾选 ' + audit.unchecked.length + ' 个' : '') +
        ((audit.uncheckFailed && audit.uncheckFailed.length) ? ' · 非目标取消失败 ' + audit.uncheckFailed.length + ' 个' : '') + '</div></div>');
      if (audit.clickFailed && audit.clickFailed.length) {
        h.push('<div class="qf-alert danger"><b>以下素材ID扩展点了复选框，但页面没有确认勾选：</b><br>' +
          (audit.clickFailedInfo && audit.clickFailedInfo.length
            ? audit.clickFailedInfo.slice(0, 6).map(function (x) { return '<div class="qf-small">· <span class="qf-mono">' + esc(x.id) + '</span>：' + esc(x.reason || '点击后页面没有变成已勾选') + (x.hint ? '<div style="opacity:.75;word-break:break-all">' + esc(x.hint) + '</div>' : '') + '</div>'; }).join('')
            : '<span class="qf-mono">' + audit.clickFailed.map(esc).join('、') + '</span>') +
          '<br>扩展不会把它们算成已勾选。可能是页面弹了提示、需要先处理弹窗，或该行结构特殊；请你在页面上手动勾这几条，再点“读取当前页素材行”复核。</div>');
      }
      if (audit.missingOnPage.length) {
        h.push('<div class="qf-alert danger"><b>以下素材ID在当前页没有找到</b>（可能不在本页、被筛选掉，或未加载）：<br><span class="qf-mono">' + audit.missingOnPage.map(esc).join('、') + '</span><br>请翻页后再点“读取当前页素材行”，或在页面上手动勾选。</div>');
      }
      if (audit.uncheckFailed && audit.uncheckFailed.length) {
        var uInfos = audit.uncheckFailedInfo || [];
        h.push('<div class="qf-alert danger"><b>以下“不属于本次目标的已勾选素材”自动取消勾选没生效：</b><br>' +
          (uInfos.length
            ? uInfos.slice(0, 6).map(function (x) { return '<div class="qf-small">· <span class="qf-mono">' + esc(x.id) + '</span>：' + esc(x.reason || '点击后页面没有取消勾选') + (x.hint ? '<div style="opacity:.75;word-break:break-all">' + esc(x.hint) + '</div>' : '') + '</div>'; }).join('')
            : '<span class="qf-mono">' + audit.uncheckFailed.map(esc).join('、') + '</span>') +
          '<br>它们仍在页面上处于已勾选状态，请在页面上手动取消；否则追投会把它们也带上。</div>');
      }
      if (audit.extraChecked.length) {
        var autoUn = S.settings.autoUncheckExtras !== false;
        h.push('<div class="qf-alert warn"><b>页面已勾选、但不属于本次追投目标的素材ID：</b><br><span class="qf-mono">' + audit.extraChecked.map(esc).join('、') + '</span><br>' +
          (autoUn
            ? '扩展尝试自动取消但没生效（可能页面弹了提示、正在刷新，或该页复选框结构特殊），请手动取消勾选；再点“读取当前页素材行”复核。'
            : '当前“设置 → 自动取消非目标已勾选素材”是关闭的，扩展没有取消它们，请手动取消；或到设置打开后重新点“按素材ID勾选未勾选项”。') + '</div>');
      }
    }
    h.push('<div class="qf-btns qf-mb10"><button class="btn" data-act="read-materials"' + (ui.checkingMaterials ? ' disabled' : '') + '>读取当前页素材行</button><button class="btn primary" data-act="check-materials"' + (ui.checkingMaterials ? ' disabled' : '') + '>' + (ui.checkingMaterials ? '正在逐个勾选…' : '按素材ID勾选未勾选项') + '</button></div>');
    h.push('<div class="qf-sec-title">素材ID清单（' + targets.length + ' 个）<span class="hint">数字 = 被几条记录合并 / 使用；悬停可看素材名称</span></div>');
    h.push('<div class="qf-mat-list">');
    mats.forEach(function (m) {
      var st = '', label = '未核对';
      if (audit) {
        var onPage = audit.pageIds && audit.pageIds.indexOf(m.id) !== -1;
        var isFailed = (audit.clickFailed || []).indexOf(m.id) !== -1;
        var checked = audit.alreadyChecked.indexOf(m.id) !== -1 || (audit.clicked || []).indexOf(m.id) !== -1;
        if (isFailed) { st = 'red'; label = '点击后未生效'; }
        else if (onPage && checked) { st = 'ok'; label = '页面已找到 · 已勾选'; }
        else if (onPage) { st = 'warn'; label = '页面已找到 · 未勾选'; }
        else { st = 'red'; label = '当前页未找到'; }
      }
      var name = '';
      (m.planIds || []).some(function (pid) {
        var p = S.records[pid];
        var d = p && p.materialsDetail && p.materialsDetail.filter(function (x) { return String(x.id) === String(m.id); })[0];
        if (d && d.name) { name = d.name; return true; }
        return false;
      });
      h.push('<div class="qf-mat" title="' + esc(name || m.id) + '"><span class="qf-dot ' + (st || 'gray') + '"></span><span class="id">' + esc(m.id) + '</span>' +
        '<span class="qf-badge gray">×' + m.count + '</span><span class="qf-small qf-grow" style="text-align:right">' + label + '</span></div>');
    });
    h.push('</div>');
    h.push('<div class="qf-btns qf-mt6"><button class="btn sm" data-act="copy-material-ids">复制全部素材ID</button></div>');
    h.push('</div>');
    return h.join('');
  }

  function allRecordList() {
    return S.order.map(function (id) { return S.records[id]; }).filter(function (r) { return !!r; });
  }
  function activeRecordList() {
    var ak = activeAccountKey();
    return allRecordList().filter(function (r) { return (r.accountKey || 'unknown') === ak; });
  }
  function accountOptions() {
    var map = {}, out = [];
    allRecordList().forEach(function (r) {
      var k = r.accountKey || 'unknown';
      if (!map[k]) { map[k] = { key: k, name: r.accountName || '未识别账户', id: r.accountId || '', count: 0 }; out.push(map[k]); }
      map[k].count++;
    });
    return out;
  }
  function groupNameOfRecord(id) {
    for (var i = 0; i < S.groups.length; i++) {
      if (S.groups[i].planIds.indexOf(id) !== -1) return S.groups[i].name;
    }
    return '';
  }

  function searchOpts() {
    return { match: ui.searchMode === 'all' ? 'all' : 'any', accountKey: ui.searchAccount || 'all', manualGroup: ui.searchGroup || 'all' };
  }
  function searchHitHtml(r) {
    var f = (r.fields || {});
    var gname = groupNameOfRecord(r.id);
    var ak = r.accountKey || 'unknown';
    var aname = accountDisplayName(ak, r.accountName || '未识别账户');
    return '<div class="qf-record-hit qf-mt6"><div class="qf-name" style="font-size:12.5px">' + esc(r.name || r.id) + '</div>' +
      '<div class="qf-row qf-mt6">' +
      '<span class="qf-badge gray" title="' + esc((r.accountName || '未识别账户') + (r.accountId ? '（ID ' + r.accountId + '）' : '')) + '"><i style="display:inline-block;width:7px;height:7px;border-radius:50%;background:' + accountColorOf(ak) + ';margin-right:4px"></i>账户：' + esc(aname.slice(0, 16)) + '</span>' +
      '<span class="qf-badge blue">手动分组：' + esc(r.manualGroup || '未分组') + '</span>' +
      (gname ? '<span class="qf-badge gray">计划组：' + esc(gname.slice(0, 24)) + '</span>' : '') +
      '<span class="qf-badge gray">素材 ' + (r.materialIds || []).length + (r.materialCount ? '/' + r.materialCount : '') + ' 个</span>' +
      (Core.cleanNumber(f.budget) ? '<span class="qf-badge gray">预算 ' + esc(Core.cleanNumber(f.budget)) + '</span>' : '') +
      (Core.cleanNumber(f.roi) ? '<span class="qf-badge gray">ROI ' + esc(Core.cleanNumber(f.roi)) + '</span>' : '') +
      (Core.cleanNumber(f.bid) ? '<span class="qf-badge gray">出价 ' + esc(Core.cleanNumber(f.bid)) + '</span>' : '') +
      '</div></div>';
  }
  function csvCell(v) {
    var s = String(v == null ? '' : v);
    return /[",\n\r]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }
  function exportSearchCsv() {
    var sr = Core.searchMaterialRecords(allRecordList(), ui.searchQuery || '', searchOpts());
    if (!sr.tokens.length) { toast('先在搜索框输入素材ID'); return; }
    var rows = [['素材ID', '命中方式', '任务名称', '账户', '账户ID', '手动分组', '预算', 'ROI目标', '出价', '素材数']];
    function pushRow(r, token, how) {
      var f = r.fields || {};
      var ak = r.accountKey || 'unknown';
      rows.push([token, how, r.name || r.id, accountDisplayName(ak, r.accountName || ''), r.accountId || '', r.manualGroup || '', Core.cleanNumber(f.budget), Core.cleanNumber(f.roi), Core.cleanNumber(f.bid), (r.materialIds || []).length]);
    }
    if (sr.match === 'all') {
      sr.intersection.forEach(function (r) { pushRow(r, sr.tokens.join('+'), '同时包含全部'); });
    } else {
      sr.results.forEach(function (res) { res.hits.forEach(function (r) { pushRow(r, res.id, '包含'); }); });
      sr.intersection.forEach(function (r) { if (sr.tokens.length > 1) pushRow(r, sr.tokens.join('+'), '同时包含全部'); });
    }
    var csv = rows.map(function (x) { return x.map(csvCell).join(','); }).join('\n');
    download('素材搜索_' + stamp() + '.csv', '\ufeff' + csv, 'text/csv;charset=utf-8');
    log('info', '导出素材搜索结果', 'CSV', rows.length - 1 + ' 行', '素材ID：' + sr.tokens.slice(0, 6).join('、'));
    S.rev++; saveNow(); render();
    toast('已导出搜索结果 CSV（' + (rows.length - 1) + ' 行）');
  }

  function runSearch() {
    var inp = wrap && wrap.querySelector('#qf-mat-search');
    var q = inp ? String(inp.value || '').trim() : (ui.searchQuery || '');
    ui.searchQuery = q;
    var sr = Core.searchMaterialRecords(allRecordList(), q, searchOpts());
    if (sr.tokens.length) {
      log('info', '素材搜索', sr.tokens.slice(0, 4).join('、') + (sr.tokens.length > 4 ? ' 等' : ''),
        '搜索 ' + sr.tokens.length + ' 个素材ID（' + (sr.match === 'all' ? '同时包含' : '任一命中') + '）；命中 ' + sr.totalHits + ' 条任务，交集 ' + sr.intersectionCount + ' 条（筛选后记录 ' + sr.recordCount + ' / 总 ' + sr.totalCount + ' 条）', '');
      S.rev++; saveNow();
    }
    render();
  }

  function renderSearch() {
    var q = ui.searchQuery || '';
    var list = allRecordList();
    var sr = Core.searchMaterialRecords(list, q, searchOpts());
    var matCount = 0;
    list.forEach(function (r) { matCount += (r.materialIds || []).length; });
    var allAcc = accountOptions();
    if (ui.searchAccount && ui.searchAccount !== 'all' && !allAcc.some(function (a) { return a.key === ui.searchAccount; })) ui.searchAccount = 'all';
    var mgs = S.manualGroups || [];
    if (ui.searchGroup && ui.searchGroup !== 'all' && ui.searchGroup !== 'none' && mgs.indexOf(ui.searchGroup) === -1) ui.searchGroup = 'all';
    var h = [];
    h.push('<div class="qf-alert info"><b>素材搜索：</b>输入素材ID，查出它出现在哪些追投任务里（搜索范围为「任务记录」里全部账户的长期记录）。多个素材ID可用空格 / 逗号 / 换行分隔，可选<b>任一命中</b>或<b>同时包含（交集）</b>；还能按账户、手动分组筛选并导出 CSV。</div>');
    h.push('<div class="qf-sec"><div class="qf-sec-title">按素材ID搜索追投任务</div>' +
      '<div class="qf-btns"><input class="qf-inp" id="qf-mat-search" data-act="mat-search" style="flex:1;min-width:0" placeholder="粘贴素材ID，多个用空格或逗号分隔" value="' + esc(q) + '">' +
      '<button class="btn primary" data-act="run-search">搜索</button>' +
      (q ? '<button class="btn sm" data-act="clear-search">清空</button>' : '') + '</div>' +
      '<div class="qf-btns qf-mt6">' +
      '<button class="btn sm' + (sr.match === 'any' ? ' primary' : '') + '" data-act="search-mode" data-mode="any">任一命中</button>' +
      '<button class="btn sm' + (sr.match === 'all' ? ' primary' : '') + '" data-act="search-mode" data-mode="all">同时包含（交集）</button>' +
      '</div>' +
      '<div class="qf-btns qf-mt6">' +
      '<select class="qf-select" data-act="search-account" style="width:auto;max-width:170px" title="按账户筛选">' +
      '<option value="all"' + ((ui.searchAccount || 'all') === 'all' ? ' selected' : '') + '>全部账户</option>' +
      allAcc.map(function (a) { return '<option value="' + esc(a.key) + '"' + (ui.searchAccount === a.key ? ' selected' : '') + ' data-kw="' + esc([a.name, a.id].filter(Boolean).join(' ')) + '">' + esc(accountDisplayName(a.key, a.name)) + '（' + a.count + '）</option>'; }).join('') +
      '</select>' +
      '<select class="qf-select" data-act="search-group" style="width:auto;max-width:170px" title="按手动分组筛选">' +
      '<option value="all"' + ((ui.searchGroup || 'all') === 'all' ? ' selected' : '') + '>全部分组</option>' +
      '<option value="none"' + (ui.searchGroup === 'none' ? ' selected' : '') + '>未分组</option>' +
      mgs.map(function (g) { return '<option value="' + esc(g) + '"' + (ui.searchGroup === g ? ' selected' : '') + '>' + esc(g) + '</option>'; }).join('') +
      '</select>' +
      (sr.tokens.length ? '<button class="btn sm" data-act="search-export">导出搜索结果 CSV</button>' : '') +
      '</div>' +
      '<div class="qf-small qf-mt6">长期记录共 <b>' + list.length + '</b> 条任务、累计素材ID <b>' + matCount + '</b> 个；当前筛选范围 <b>' + sr.recordCount + '</b> 条。</div></div>');
    if (!sr.tokens.length) {
      h.push('<div class="qf-empty"><b>还没有输入素材ID</b>在上面输入素材ID后点“搜索”（回车也可以）。结果会列出包含该素材ID的追投任务名称、账户、预算 / ROI / 出价与手动分组。</div>');
      return h.join('');
    }
    if (sr.match === 'all') {
      h.push('<div class="qf-card"><div class="qf-split"><span class="qf-name">同时包含全部 ' + sr.tokens.length + ' 个素材ID的任务（交集）</span>' +
        '<span class="qf-badge ' + (sr.intersectionCount ? 'green' : 'gray') + '">' + (sr.intersectionCount ? sr.intersectionCount + ' 条' : '没有任务同时包含') + '</span></div>');
      if (!sr.intersectionCount) {
        h.push('<div class="qf-small qf-mt6">在当前筛选范围的 ' + sr.recordCount + ' 条记录里，没有任务同时包含这些素材ID。可以点“任一命中”看每个素材ID分别出现在哪些任务，或放宽账户 / 分组筛选。</div>');
      } else {
        sr.intersection.forEach(function (r) { h.push(searchHitHtml(r)); });
        h.push('<div class="qf-btns qf-mt6"><button class="btn soft sm" data-act="copy-search-intersection">复制交集任务名（' + sr.intersectionCount + ' 条）</button><button class="btn sm" data-act="goto-records">去“任务记录”查看</button></div>');
      }
      h.push('</div>');
      return h.join('');
    }
    sr.results.forEach(function (res) {
      var tid = res.id;
      h.push('<div class="qf-card"><div class="qf-split"><span class="qf-name">素材ID <span class="qf-mono">' + esc(tid) + '</span></span>' +
        '<span class="qf-badge ' + (res.count ? 'green' : 'gray') + '">' + (res.count ? '出现在 ' + res.count + ' 个追投任务' : '未找到') + '</span></div>');
      if (!res.count) {
        h.push('<div class="qf-small qf-mt6">在当前筛选范围（' + sr.recordCount + ' 条记录）里没有找到这个素材ID。可能是还没采集包含它的任务，或当时该任务的素材列没读全（可回列表页“补读素材ID / 手动读取浮层”）；也可以放宽上面的账户 / 分组筛选。</div>');
      } else {
        res.hits.forEach(function (r) { h.push(searchHitHtml(r)); });
        h.push('<div class="qf-btns qf-mt6"><button class="btn soft sm" data-act="copy-search-names" data-token="' + esc(tid) + '">复制命中任务名（' + res.count + ' 条）</button>' +
          '<button class="btn sm" data-act="goto-records">去“任务记录”查看</button></div>');
      }
      h.push('</div>');
    });
    if (sr.tokens.length > 1) {
      h.push('<div class="qf-small qf-mt6">想看“同时包含这些素材ID”的任务？点上面的<b>同时包含（交集）</b>，当前交集 <b>' + sr.intersectionCount + '</b> 条。</div>');
    }
    return h.join('');
  }

  function addManualGroup() {
    var inp = wrap && wrap.querySelector('#qf-new-group');
    var name = inp ? String(inp.value || '').trim() : '';
    if (!name) { toast('请输入手动分组名'); return; }
    if (name === 'all' || name === 'none') { toast('“' + name + '”是保留名，请换个分组名'); return; }
    if (S.manualGroups.indexOf(name) === -1) S.manualGroups.push(name);
    ui.recGroup = name;
    log('info', '新建手动分组', name, '共 ' + S.manualGroups.length + ' 个手动分组', '');
    S.rev++; saveNow(); render();
    toast('已新建手动分组“' + name + '”');
  }

  function renameManualGroup() {
    var cur = ui.recGroup;
    if (!cur || cur === 'all' || cur === 'none') return;
    var nextName = prompt('重命名手动分组“' + cur + '”为：', cur);
    if (nextName == null) return;
    nextName = String(nextName).trim();
    if (!nextName || nextName === cur) return;
    if (nextName === 'all' || nextName === 'none' || S.manualGroups.indexOf(nextName) !== -1) { toast('分组名重复或是保留名，请换一个'); return; }
    var i = S.manualGroups.indexOf(cur);
    if (i === -1) return;
    S.manualGroups[i] = nextName;
    var moved = 0;
    Object.keys(S.records).forEach(function (id) {
      if (S.records[id] && S.records[id].manualGroup === cur) { S.records[id].manualGroup = nextName; moved++; }
    });
    ui.recGroup = nextName;
    log('info', '重命名手动分组', cur + ' → ' + nextName, '组内任务 ' + moved + ' 条', '');
    S.rev++; saveNow(); render();
    toast('已重命名为“' + nextName + '”');
  }

  function removeManualGroup() {
    var cur = ui.recGroup;
    if (!cur || cur === 'all' || cur === 'none') return;
    if (!confirm('删除手动分组“' + cur + '”？组里的任务会回到“未分组”，不会删除任务。')) return;
    var n = 0;
    Object.keys(S.records).forEach(function (id) {
      if (S.records[id] && S.records[id].manualGroup === cur) { S.records[id].manualGroup = ''; n++; }
    });
    S.manualGroups = S.manualGroups.filter(function (g) { return g !== cur; });
    ui.recGroup = 'all';
    log('warn', '删除手动分组', cur, '任务移回未分组 ' + n + ' 条；手动分组剩 ' + S.manualGroups.length + ' 个', '');
    S.rev++; saveNow(); render();
    toast('已删除分组“' + cur + '”，' + n + ' 条任务移回未分组');
  }

  function deleteRecord(id) {
    var rec = S.records[id];
    if (!rec) return;
    if (rec.protected) {
      toast('这条记录已开启保护，不会被删掉；要删除请先点“解除保护”', 3400);
      return;
    }
    if (!confirm('删除任务记录“' + (rec.name || id) + '”？删除后下次采集会把它当作新任务重新收集。')) return;
    delete S.records[id];
    S.order = S.order.filter(function (x) { return x !== id; });
    S.selectedPlanIds = S.selectedPlanIds.filter(function (x) { return x !== id; });
    if (ui.expandRec === id) ui.expandRec = '';
    if (ui.recEdit === id) ui.recEdit = '';
    if (ui.investPlanId === id) ui.investPlanId = '';
    if (S.lastInvestPlanId === id) S.lastInvestPlanId = '';
    S.queue = (S.queue || []).filter(function (q) { return q.recordId !== id || q.status === 'filling'; });
    if (ui.recAccount && ui.recAccount !== 'all') {
      var still = Object.keys(S.records).some(function (k) { return (S.records[k].accountKey || 'unknown') === ui.recAccount; });
      if (!still) ui.recAccount = 'all';
    }
    recomputeGroups();
    log('warn', '删除任务记录', '[' + recAccountLabel(rec) + '] ' + (rec.name || id), '已删除（下次采集可重新收集）', '');
    S.rev++; saveNow(); render();
    toast('已删除记录；下次采集可重新收集');
  }

  // 保护开关：开启后清空账户 / 清空其他账户 / 单条删除都不会动这条记录（手动分组里的记录默认开启）
  function toggleRecordProtect(id) {
    var rec = S.records[id];
    if (!rec) return;
    rec.protected = !rec.protected;
    var who = (rec.accountName ? '[' + recAccountLabel(rec) + '] ' : '') + (rec.name || id);
    if (rec.protected) {
      log('info', '开启记录保护', who, '已保护（清空账户时不会删除）', '');
      S.rev++; saveNow(); render();
      toast('已开启保护：清空账户采集时这条记录会保留', 2600);
    } else {
      log('warn', '关闭记录保护', who, '已解除保护' + (rec.manualGroup ? '（仍在手动分组“' + rec.manualGroup + '”里）' : ''), '');
      S.rev++; saveNow(); render();
      toast('已解除保护' + (rec.manualGroup ? '（它在手动分组“' + rec.manualGroup + '”里，清空账户时会被一起清掉）' : ''), rec.manualGroup ? 4200 : 2400);
    }
  }

  function renderRecords() {
    var allAcc = accountOptions();
    var accSel = ui.recAccount || 'all';
    if (accSel !== 'all' && !allAcc.some(function (a) { return a.key === accSel; })) { accSel = 'all'; ui.recAccount = 'all'; }
    var list = allRecordList().filter(function (r) { return accSel === 'all' || (r.accountKey || 'unknown') === accSel; });
    var groups = S.manualGroups || [];
    var counts = { all: list.length, none: 0 };
    groups.forEach(function (g) { counts[g] = 0; });
    list.forEach(function (r) {
      if (r.manualGroup && groups.indexOf(r.manualGroup) !== -1) counts[r.manualGroup]++;
      else counts.none++;
    });
    var cur = ui.recGroup || 'all';
    if (cur !== 'all' && cur !== 'none' && groups.indexOf(cur) === -1) { cur = 'all'; ui.recGroup = 'all'; }
    var kw = String(ui.recKw || '').trim().toLowerCase();
    var shown = list.slice().reverse().filter(function (r) {
      var mg = (r.manualGroup && groups.indexOf(r.manualGroup) !== -1) ? r.manualGroup : '';
      if (cur === 'none') { if (mg) return false; }
      else if (cur !== 'all') { if (mg !== cur) return false; }
      if (kw && String(r.name || '').toLowerCase().indexOf(kw) === -1) return false;
      return true;
    });
    var h = [];
    h.push('<div class="qf-alert info"><b>任务记录（长期）：</b>采集到的计划 / 追投任务长期保存在本机浏览器扩展存储里（刷新、重启浏览器后仍在）。记录按右上角<b>账户</b>归属并标出账户名，长期跨账户保留；下方可按账户筛选。相同的任务名称只记录一次，之后采集只收新增任务。你可以手动把任务分到自己的分组里（和列表的“计划组”无关，纯手动标签），方便长期维护预设计划。<div class="qf-small qf-mt6"><b>直接建追投：</b>先停留在千川素材列表页（有“追投”按钮的页面），在下面任一记录卡片点<b>“追投并填数据（放量 / 控成本·ROI / 控成本·出价）”</b>：扩展会先用这条记录的素材ID在当前页逐个勾好并确认页面“已选 N 个”，再点页面“追投”，把该记录的预算 / ROI / 出价 / 任务名称填进弹窗（不点提交）。<b>控成本·ROI</b> 只填 1小时净成交ROI目标（自动取「ROI目标 / 1小时ROI」里有值的那个）；两个 ROI 都为空的记录，ROI 按钮会<b>标红</b>，点它时会先弹出补填框，填上数值（会写回记录）就自动继续追投；没有出价点 <b>控成本·出价</b> 时同样会弹框，可填上保存或选「留空继续」。直接追投只对当前页面账户的记录生效；要改本次任务名称可点「去追投页改名称/数值」。</div></div>');
    h.push(investStatusHtml());
    h.push('<div class="qf-sec"><div class="qf-sec-title">手动分组 <span class="hint">长期保存，可随时调整</span></div>' +
      '<div class="qf-row">' +
      '<button class="qf-chip' + (cur === 'all' ? ' active' : '') + '" data-act="rec-filter" data-group="all">全部 ' + counts.all + '</button>' +
      '<button class="qf-chip' + (cur === 'none' ? ' active' : '') + '" data-act="rec-filter" data-group="none">未分组 ' + counts.none + '</button>' +
      groups.map(function (g) {
        return '<button class="qf-chip' + (cur === g ? ' active' : '') + '" data-act="rec-filter" data-group="' + esc(g) + '">' + esc(g) + ' ' + (counts[g] || 0) + '</button>';
      }).join('') + '</div>');
    h.push('<div class="qf-btns qf-mt6"><input class="qf-inp" id="qf-new-group" style="flex:1;min-width:0" placeholder="新建手动分组名，如：主力预设计划" value="">' +
      '<button class="btn soft sm" data-act="add-manual-group">新建分组</button></div>');
    if (cur !== 'all' && cur !== 'none') {
      h.push('<div class="qf-btns qf-mt6"><button class="btn sm" data-act="rename-manual-group">重命名“' + esc(cur) + '”</button>' +
        '<button class="btn danger sm" data-act="remove-manual-group">删除“' + esc(cur) + '”</button></div>');
    }
    h.push('<div class="qf-small qf-mt6">每条记录下面的下拉框可以直接改它属于哪个手动分组（“未分组”即不归任何组）；删除分组只会把任务移回“未分组”，不会删任务。点记录上的<b>开启保护</b>后，清空账户 / 清空其他账户都不会删掉它；放进手动分组的记录默认开启保护（右上角带「已保护」标记），要清掉得先点“解除保护”。</div></div>');
    h.push('<div class="qf-sec"><div class="qf-sec-title">记录列表 <span class="hint">共 ' + list.length + ' 条' + (groups.length ? ' · ' + groups.length + ' 个手动分组' : '') + '</span></div>' +
      '<div class="qf-btns qf-mb10">' +
      '<select class="qf-select" data-act="rec-account" style="width:auto;max-width:170px" title="按右上角账户筛选记录">' +
      '<option value="all"' + (accSel === 'all' ? ' selected' : '') + '>全部账户（' + allRecordList().length + '）</option>' +
      allAcc.map(function (a) { return '<option value="' + esc(a.key) + '"' + (accSel === a.key ? ' selected' : '') + ' data-kw="' + esc([a.name, a.id].filter(Boolean).join(' ')) + '">' + esc(accountDisplayName(a.key, a.name)) + '（' + a.count + '）</option>'; }).join('') +
      '</select>' +
      '<input class="qf-inp" id="qf-rec-kw" data-act="rec-kw" style="flex:1;min-width:0" placeholder="按任务名称筛选…" value="' + esc(ui.recKw || '') + '">' +
      '<button class="btn sm" data-act="export-records-json">导出记录 JSON</button></div>');
    if (!shown.length) {
      h.push('<div class="qf-empty"><b>' + (list.length ? '这个筛选条件下没有任务' : '还没有任务记录') + '</b>' +
        (list.length ? '换个手动分组或清空名称筛选看看。' : '先到“采集”页对着千川计划 / 追投任务列表点“采集当前页”。') + '</div></div>');
      return h.join('');
    }
    shown.forEach(function (r) {
      h.push(recordCardHtml(r, groups));
    });
    h.push('</div>');
    return h.join('');
  }

  function recordCardHtml(r, groups) {
    var f = (r.fields || {});
    var ids = r.materialIds || [];
    var open = ui.expandRec === r.id;
    var gname = groupNameOfRecord(r.id);
    var h = [];
    h.push('<div class="qf-card qf-mt6" data-rec-id="' + esc(r.id) + '">');
    h.push('<div class="qf-split"><span class="qf-name" style="font-size:12.5px">' + esc(r.name || r.id) + '</span>' +
      '<span class="qf-row">' +
      (r.protected ? '<span class="qf-badge green" title="已开启保护：清空账户 / 清空其他账户时不会被删掉">已保护</span>' : '') +
      '<span class="qf-badge ' + (r.manualGroup ? 'blue' : 'gray') + '">' + esc(r.manualGroup || '未分组') + '</span></span></div>');
    var rp = Core.pickRoi(f);
    var roiMiss = !rp.value;
    h.push('<div class="qf-row qf-mt6">' +
      '<span class="qf-badge gray" title="' + esc((r.accountName || '未记录账户') + (r.accountId ? '（ID ' + r.accountId + '）' : '')) + '"><i style="display:inline-block;width:7px;height:7px;border-radius:50%;background:' + accountColorOf(r.accountKey || 'unknown') + ';margin-right:4px"></i>账户：' + esc(accountDisplayName(r.accountKey || 'unknown', r.accountName || '未记录账户').slice(0, 16)) + '</span>' +
      (Core.cleanNumber(f.budget) ? '<span class="qf-badge blue">预算 ' + esc(Core.cleanNumber(f.budget)) + '</span>' : '') +
      (rp.value
        ? '<span class="qf-badge amber" title="有效 ROI：ROI目标 / 1小时ROI 里取有值的那个（' + esc(rp.label) + '）">ROI ' + esc(rp.value) + '（' + esc(rp.label) + '）</span>'
        : '<span class="qf-badge red" title="ROI目标 和 1小时ROI 都空着：点「控成本·ROI」会先弹出补填框，填上就继续；也可用「控成本·出价」">ROI 待填写</span>') +
      (Core.cleanNumber(f.bid) ? '<span class="qf-badge amber">出价 ' + esc(Core.cleanNumber(f.bid)) + '</span>' : '<span class="qf-badge gray" title="没记录到出价：点控成本·出价时会弹出补填框（可填上保存，或选留空继续）">出价 无</span>') +
      (Core.cleanNumber(f.duration) ? '<span class="qf-badge gray">时长 ' + esc(Core.cleanNumber(f.duration)) + 'h</span>' : '') +
      '<span class="qf-badge ' + (ids.length && (!r.materialCount || ids.length >= r.materialCount) ? 'green' : (ids.length ? 'amber' : 'gray')) + '">素材 ' + ids.length + (r.materialCount ? '/' + r.materialCount : '') + '</span>' +
      (gname ? '<span class="qf-badge gray">计划组 ' + esc(gname.slice(0, 24)) + '</span>' : '') +
      '</div>');
    h.push('<div class="qf-btns qf-mt6"><select class="qf-select" data-act="rec-manual-group" data-id="' + esc(r.id) + '" style="width:auto;max-width:180px">' +
      '<option value=""' + (!r.manualGroup ? ' selected' : '') + '>未分组</option>' +
      groups.map(function (g) { return '<option value="' + esc(g) + '"' + (r.manualGroup === g ? ' selected' : '') + '>' + esc(g) + '</option>'; }).join('') +
      '</select>' +
      '<button class="btn sm' + (r.protected ? ' soft' : '') + '" data-act="rec-protect" data-id="' + esc(r.id) + '" title="' + (r.protected ? '已开启保护：清空账户 / 清空其他账户时这条记录不会被删掉。点一下解除保护。' : '开启保护后，清空账户 / 清空其他账户时这条记录不会被删掉（放进手动分组的记录默认开启保护）。') + '">' + (r.protected ? '解除保护' : '开启保护') + '</button>' +
      '<button class="btn sm" data-act="rec-toggle-mats" data-id="' + esc(r.id) + '">' + (open ? '收起素材ID' : '素材ID（' + ids.length + '）') + '</button>' +
      '<button class="btn sm" data-act="rec-edit" data-id="' + esc(r.id) + '">' + (ui.recEdit === r.id ? '收起数值编辑' : '编辑预设计数值') + '</button>' +
      '<button class="btn danger sm" data-act="rec-delete" data-id="' + esc(r.id) + '" title="' + (r.protected ? '已开启保护：先点“解除保护”再删除' : '删除这条记录（下次采集可重新收集）') + '">删除记录</button></div>');
    var busy = !!(ui.investing || ui.checkingMaterials || ui.readingMaterials);
    var noIds = !ids.length;
    var otherAcc = (r.accountKey || 'unknown') !== activeAccountKey();
    var dis = busy || noIds || otherAcc;
    var tip = otherAcc ? ('这条记录属于账户“' + recAccountLabel(r) + '”，请先切到该账户的千川页面再直接追投') : (noIds ? '这条记录还没有素材ID，先补读或手动勾选' : '先用这条记录的素材ID在当前素材列表页勾好，再点页面“追投”填数据；不点提交');
    var roiTip = otherAcc || noIds ? tip : (roiMiss ? '缺 ROI：ROI目标 / 1小时ROI 都为空。点了会先用弹框补填（保存到记录），或改用「控成本·出价」' : tip);
    var bidTip = otherAcc || noIds ? tip : (Core.cleanNumber(f.bid) ? tip : '这条记录没有出价：点了会弹补填框，填上保存后继续；也可以选「留空继续」，弹窗里“我的出价”留空、其余照填');
    h.push('<div class="qf-btns qf-mt6">' +
      '<button class="btn primary sm" data-act="rec-invest" data-id="' + esc(r.id) + '" data-mode="volume"' + (dis ? ' disabled' : '') + ' title="' + esc(tip) + '">追投并填数据（放量）</button>' +
      '<button class="btn primary sm' + (roiMiss && !otherAcc && !noIds ? ' qf-need' : '') + '" data-act="rec-invest" data-id="' + esc(r.id) + '" data-mode="cost" data-opt="roi"' + (dis ? ' disabled' : '') + ' title="' + esc(roiTip) + '">追投并填数据（控成本·ROI）</button>' +
      '<button class="btn primary sm" data-act="rec-invest" data-id="' + esc(r.id) + '" data-mode="cost" data-opt="bid"' + (dis ? ' disabled' : '') + ' title="' + esc(bidTip) + '">追投并填数据（控成本·出价）</button>' +
      '<button class="btn soft sm" data-act="rec-queue" data-id="' + esc(r.id) + '" data-mode="volume"' + (dis ? ' disabled' : '') + ' title="' + esc(tip) + '">＋放量队列</button>' +
      '<button class="btn soft sm" data-act="rec-queue" data-id="' + esc(r.id) + '" data-mode="cost"' + (dis ? ' disabled' : '') + ' title="' + esc(tip) + '">＋控成本队列</button>' +
      '<button class="btn soft sm" data-act="rec-to-invest" data-id="' + esc(r.id) + '"' + (otherAcc ? ' disabled title="' + esc(tip) + '"' : '') + '>去“追投”页改名称/数值</button></div>');
    if (ui.recEdit === r.id) {
      function edInp(key, label) {
        return '<label class="qf-small" style="display:flex;flex-direction:column;gap:2px;flex:1;min-width:70px">' + label +
          '<input class="qf-inp" data-rec-field="' + key + '" value="' + esc(f[key] == null ? '' : f[key]) + '"></label>';
      }
      h.push('<div class="qf-card qf-mt6" data-rec-edit="' + esc(r.id) + '">' +
        '<div class="qf-small"><b>编辑预设计划数值</b>（只改本机记录里保存的快照；不会改动千川页面，也不会重新采集覆盖）</div>' +
        '<div class="qf-row qf-mt6">' + edInp('budget', '预算') + edInp('roi', 'ROI目标') + edInp('roi1h', '1小时ROI') + edInp('bid', '出价') + edInp('duration', '时长(h)') + '</div>' +
        '<div class="qf-btns qf-mt6"><button class="btn primary sm" data-act="rec-save-values" data-id="' + esc(r.id) + '">保存数值</button>' +
        '<button class="btn soft sm" data-act="rec-budget-300" data-id="' + esc(r.id) + '">预算一键设为 300</button>' +
        '<button class="btn sm" data-act="rec-edit" data-id="' + esc(r.id) + '">取消</button></div></div>');
    }
    if (open) {
      h.push('<div class="qf-raw qf-mt6">' + (ids.length ? ids.map(function (mid) {
        var d = (r.materialsDetail || []).filter(function (x) { return x.id === mid; })[0];
        return mid + (d && d.name ? '  ' + d.name : '');
      }).join('\n') : '（没有读到素材ID）') + '</div>');
    }
    h.push('<div class="qf-small qf-mt6">采集时间 ' + esc(new Date(r.firstCapturedAt || r.capturedAt || Date.now()).toLocaleString()) + '</div>');
    h.push('</div>');
    return h.join('');
  }

  /* ------------------------ 预设计划数值编辑（只改本机记录快照） ------------------------ */
  function saveRecordValues(id) {
    var rec = S.records[id]; if (!rec) return;
    var box = null;
    Array.prototype.slice.call(wrap.querySelectorAll('[data-rec-edit]')).forEach(function (b) { if (b.getAttribute('data-rec-edit') === id) box = b; });
    if (!box) return;
    if (!rec.fields) rec.fields = {};
    var errs = [];
    Array.prototype.slice.call(box.querySelectorAll('input[data-rec-field]')).forEach(function (inp) {
      var key = inp.getAttribute('data-rec-field');
      var raw = String(inp.value || '').trim();
      if (raw === '') { delete rec.fields[key]; return; }
      var clean = Core.cleanNumber(raw);
      if (!clean) { errs.push(key + '=' + raw); return; }
      rec.fields[key] = clean;
    });
    if (errs.length) { toast('这些不是有效数字：' + errs.join('、') + '；请改成数字（如 300 / 2.5）', 4200); return; }
    ui.recEdit = ''; ui.lastInvest = null;
    log('info', '编辑预设计划数值', rec.name || id, '已保存：预算=' + (rec.fields.budget || '-') + ' ROI=' + (rec.fields.roi || '-') + ' 1小时ROI=' + (rec.fields.roi1h || '-') + ' 出价=' + (rec.fields.bid || '-') + ' 时长=' + (rec.fields.duration || '-'), '只改本机记录快照，未改动千川页面');
    S.rev++; saveNow(); render();
    toast('已保存预设计划数值（只改本机记录）');
  }
  function setRecordBudget300(id) {
    var rec = S.records[id]; if (!rec) return;
    if (!rec.fields) rec.fields = {};
    rec.fields.budget = '300';
    ui.lastInvest = null;
    log('info', '预算一键设为 300', rec.name || id, '预算=300', '只改本机记录快照，未改动千川页面');
    S.rev++; saveNow(); render();
    toast('已把这条预设计划的预算设为 300');
  }

  /* ------------------------ 全部账户看板（跨账户汇总 / 查看 / 清理） ------------------------ */
  function accountSummaries() {
    var map = {}, out = [], gByAcc = {};
    (S.groups || []).forEach(function (g) {
      var k = g.accountKey || 'unknown';
      if (!gByAcc[k]) gByAcc[k] = [];
      gByAcc[k].push(g);
    });
    allRecordList().forEach(function (r) {
      var k = r.accountKey || 'unknown';
      var a = map[k];
      if (!a) {
        a = map[k] = { key: k, name: r.accountName || '未识别账户', origName: r.accountName || '未识别账户', id: r.accountId || '', count: 0, prot: 0, records: [], matIds: [], matSet: {}, noMat: 0, lastAt: 0, groups: [], manualGroups: {} };
        out.push(a);
      }
      a.count++;
      if (r.protected) a.prot++;
      a.records.push(r);
      if (!a.id && r.accountId) a.id = r.accountId;
      var ids = Core.uniq((r.materialIds || []).map(String));
      if (!ids.length) a.noMat++;
      ids.forEach(function (id) { if (!a.matSet[id]) { a.matSet[id] = 1; a.matIds.push(id); } });
      if (r.manualGroup) a.manualGroups[r.manualGroup] = 1;
      var tv = r.firstCapturedAt || r.capturedAt || 0;
      if (typeof tv === 'string') { var p = Date.parse(tv); tv = isNaN(p) ? 0 : p; }
      if (tv > a.lastAt) a.lastAt = tv;
    });
    var curKey = activeAccountKey();
    out.forEach(function (a) { a.groups = gByAcc[a.key] || []; a.matTotal = a.matIds.length; a.isCurrent = a.key === curKey; a.name = accountDisplayName(a.key, a.origName); });
    out.sort(function (x, y) {
      if (x.isCurrent !== y.isCurrent) return x.isCurrent ? -1 : 1;
      if (y.count !== x.count) return y.count - x.count;
      return String(x.name).localeCompare(String(y.name));
    });
    return out;
  }

  function renderDashboard() {
    var accounts = accountSummaries();
    var curInfo = activeAccountInfo();
    var curKey = activeAccountKey();
    var totalRec = S.order.length;
    var allMatSet = {}, allMatN = 0;
    allRecordList().forEach(function (r) {
      Core.uniq((r.materialIds || []).map(String)).forEach(function (id) { if (!allMatSet[id]) { allMatSet[id] = 1; allMatN++; } });
    });
    var groupN = (S.groups || []).length;
    var otherRecN = totalRec - activeRecordList().length;
    var curHas = accounts.some(function (a) { return a.key === curKey; });
    var h = [];
    h.push('<div class="qf-alert info"><b>全部账户看板：</b>汇总所有账户的长期记录（记录挂在页面右上角识别到的账户下）。这里可跨账户查看记录与素材ID、按账户清空采集；<b>采集 / 勾选 / 追投操作仍只针对当前页面账户</b>，避免把别的账户素材勾进本账户。要操作某账户，切到那个账户的千川页面即可。</div>');
    h.push('<div class="qf-card" id="qf-dash-summary"><div class="qf-split"><span class="qf-name">汇总</span><span class="qf-small">当前页面账户：' + esc(accountDisplayName(curKey, curInfo.name || '未识别账户').slice(0, 20)) + (curInfo.id ? '（ID ' + esc(curInfo.id) + '）' : '') + '</span></div>' +
      '<div class="qf-row qf-mt6">' +
      '<span class="qf-badge blue">账户 ' + accounts.length + ' 个</span>' +
      '<span class="qf-badge gray">采集记录 ' + totalRec + ' 条</span>' +
      '<span class="qf-badge gray">素材ID 去重 ' + allMatN + ' 个</span>' +
      '<span class="qf-badge gray">计划组 ' + groupN + ' 个</span>' +
      '<span class="qf-badge ' + (otherRecN ? 'amber' : 'green') + '">其他账户 ' + otherRecN + ' 条</span>' +
      '</div>' +
      (accounts.length ? '<div class="qf-btns qf-mt6">' +
        '<button class="btn sm" data-act="export-records-json">导出全部记录 JSON</button>' +
        (otherRecN ? '<button class="btn danger sm" data-act="clear-other-records" title="清空所有非当前页面账户的采集记录；当前账户记录保留">清空其他账户采集（' + otherRecN + ' 条）</button>' : '') +
        '</div>' : '') +
      '</div>');

    if (!accounts.length) {
      h.push('<div class="qf-empty"><b>还没有任何账户的采集记录</b>停留在千川计划 / 追投任务列表页，点“采集当前页”即可。</div>');
      return h.join('');
    }
    if (!curHas && totalRec) {
      h.push('<div class="qf-alert warn"><b>当前页面账户“' + esc(curInfo.name || '未识别账户') + '”还没有采集记录：</b>之所以采集 / 追投页看不到其他账户的素材，是因为它们默认只显示当前页面账户（防止把别的账户素材勾进本账户）。其他账户的 ' + totalRec + ' 条记录都在下面：可展开查看素材ID、按账户清空，或“清空其他账户采集”。要采集本账户请点“采集当前页”。</div>');
    }
    accounts.forEach(function (a) {
      var open = ui.dashExpand === a.key;
      h.push('<div class="qf-card" data-dash-acc="' + esc(a.key) + '"' + (a.isCurrent ? ' style="border-color:#bfdbfe"' : '') + '>' +
        '<div class="qf-split"><span class="qf-name">' + esc(a.name || '未识别账户') + (a.isCurrent ? ' <span class="qf-badge blue">当前页面账户</span>' : '') + '</span>' +
        '<span class="qf-small">' + (a.id ? 'ID ' + esc(a.id) : esc(a.key)) + '</span></div>' +
        '<div class="qf-row qf-mt6">' +
        '<span class="qf-badge gray">记录 ' + a.count + ' 条</span>' +
        (a.prot ? '<span class="qf-badge green" title="已开启保护的记录，清空此账户时会保留">已保护 ' + a.prot + ' 条</span>' : '') +
        '<span class="qf-badge gray">计划组 ' + a.groups.length + ' 个</span>' +
        '<span class="qf-badge ' + (a.matTotal ? 'green' : 'amber') + '">素材ID ' + a.matTotal + ' 个</span>' +
        (a.noMat ? '<span class="qf-badge amber" title="这些记录还没读到素材ID，切到该账户列表页可点补读/手动读取">未读到素材 ' + a.noMat + ' 条</span>' : '') +
        (a.lastAt ? '<span class="qf-small">最近采集 ' + esc(new Date(a.lastAt).toLocaleString()) + '</span>' : '') +
        '</div>' +
        (Object.keys(a.manualGroups).length ? '<div class="qf-row qf-mt6">' + Object.keys(a.manualGroups).slice(0, 8).map(function (g) { return '<span class="qf-badge blue">手动分组：' + esc(g) + '</span>'; }).join('') + '</div>' : '') +
        '<div class="qf-btns qf-mt6">' +
        '<button class="btn sm" data-act="dash-toggle" data-key="' + esc(a.key) + '">' + (open ? '收起记录与素材' : '展开记录与素材（' + a.count + ' 条）') + '</button>' +
        '<button class="btn soft sm" data-act="dash-to-records" data-key="' + esc(a.key) + '">在任务记录中筛选此账户</button>' +
        '<button class="btn danger sm" data-act="dash-clear" data-key="' + esc(a.key) + '"' + (a.prot ? ' title="已开启保护的 ' + a.prot + ' 条会保留，只清空未保护的记录"' : '') + '>' + (a.prot ? '清空此账户采集（保留已保护 ' + a.prot + ' 条）' : '清空此账户采集') + '</button>' +
        '</div>');
      if (open) {
        h.push('<div class="qf-mt6" data-dash-list="' + esc(a.key) + '">');
        a.records.forEach(function (r) {
          var f = r.fields || {};
          var gname = groupNameOfRecord(r.id);
          h.push('<div class="qf-dash-item">' +
            '<div class="qf-split"><span class="qf-name" style="font-size:12.5px">' + esc(r.name || r.id) + '</span>' +
            '<span class="qf-badge ' + ((r.materialIds || []).length ? 'green' : 'amber') + '">素材 ' + (r.materialIds || []).length + (r.materialCount ? '/' + r.materialCount : '') + '</span></div>' +
            '<div class="qf-row qf-mt6">' +
            (r.protected ? '<span class="qf-badge green" title="已开启保护：清空此账户时会保留">已保护</span>' : '') +
            (r.manualGroup ? '<span class="qf-badge blue">' + esc(r.manualGroup) + '</span>' : '') +
            (gname ? '<span class="qf-badge gray">计划组：' + esc(gname.slice(0, 24)) + '</span>' : '') +
            (Core.cleanNumber(f.budget) ? '<span class="qf-badge gray">预算 ' + esc(Core.cleanNumber(f.budget)) + '</span>' : '') +
            (Core.cleanNumber(f.roi) ? '<span class="qf-badge gray">ROI ' + esc(Core.cleanNumber(f.roi)) + '</span>' : '') +
            (Core.cleanNumber(f.bid) ? '<span class="qf-badge gray">出价 ' + esc(Core.cleanNumber(f.bid)) + '</span>' : '') +
            '</div>' +
            '<div class="qf-small qf-mt6 qf-mono">' + ((r.materialIds || []).length ? esc((r.materialIds || []).slice(0, 30).join('、')) + ((r.materialIds || []).length > 30 ? ' 等' : '') : '（还没读到素材ID）') + '</div>' +
            '</div>');
        });
        h.push('</div>');
      }
      h.push('</div>');
    });
    return h.join('');
  }

  function renderLogs() {
    var filters = [['all', '全部'], ['ok', '成功'], ['warn', '提醒'], ['error', '失败'], ['info', '记录']];
    var h = [];
    h.push('<div class="qf-btns qf-mb10">' +
      '<button class="btn soft sm" data-act="logs-csv">导出 CSV</button>' +
      '<button class="btn sm" data-act="logs-json">导出 JSON</button>' +
      '<button class="btn sm" data-act="logs-copy">复制日志</button>' +
      '<button class="btn danger sm" data-act="logs-clear">清空日志</button>' +
      '<select class="qf-select" data-act="log-filter" style="width:auto;margin-left:auto">' + filters.map(function (f) {
        return '<option value="' + f[0] + '"' + (ui.logFilter === f[0] ? ' selected' : '') + '>' + f[1] + '</option>';
      }).join('') + '</select></div>');
    var logs = S.logs.filter(function (l) { return ui.logFilter === 'all' || l.level === ui.logFilter; });
    if (!logs.length) return h.join('') + '<div class="qf-empty"><b>暂无日志</b>采集、读取素材浮层、核对与勾选素材等操作都会记录在这里。</div>';
    h.push('<div class="qf-card" style="padding:4px 8px">' + logs.slice(0, 250).map(function (l) {
      return '<div class="qf-log"><span class="t">' + esc(l.ts) + '</span><span class="lv ' + esc(l.level) + '">' + esc(({ info: '记录', ok: '成功', warn: '提醒', error: '失败' })[l.level] || l.level) + '</span>' +
        '<div><span class="a">' + esc(l.action) + '</span>' + (l.target ? ' <span class="qf-muted">· ' + esc(l.target) + '</span>' : '') +
        '<div class="d">' + esc(l.result) + (l.detail ? '｜' + esc(l.detail) : '') + '</div></div></div>';
    }).join('') + '</div>');
    if (logs.length > 250) h.push('<div class="qf-small" style="text-align:center;padding:6px">仅显示最近 250 条，导出可获取全部 ' + logs.length + ' 条</div>');
    return h.join('');
  }

  function renderSettings() {
    var st = S.settings;
    var modes = [['auto', '自动（有分组标题行就按标题，否则按名称前缀）'], ['header', '按分组标题行（追投计划组）'], ['prefix', '按名称前缀（去掉日期时间后相同的归一组）'], ['single', '每行计划各自一组']];
    var h = [];
    h.push('<div class="qf-sec"><div class="qf-sec-title">小面板页签（显示与顺序）<span class="hint">默认只显示 采集 / 追投 / 素材搜索 / 任务记录</span></div>' +
      (S.settings.tabOrder || []).map(function (id, i) {
        var meta = TAB_DEFS.filter(function (x) { return x[0] === id; })[0] || [id, id];
        var hid = !!(S.settings.tabHidden && S.settings.tabHidden[id]);
        return '<div class="qf-row qf-mt6"><label class="qf-check" style="flex:1"><input type="checkbox" data-act="tab-show" data-id="' + esc(id) + '"' + (hid ? '' : ' checked') + '><span>' + (i + 1) + '. ' + esc(meta[1]) + '</span></label>' +
          '<button class="btn sm" data-act="tab-up" data-id="' + esc(id) + '"' + (i === 0 ? ' disabled' : '') + '>↑</button>' +
          '<button class="btn sm" data-act="tab-down" data-id="' + esc(id) + '"' + (i === (S.settings.tabOrder || []).length - 1 ? ' disabled' : '') + '>↓</button></div>';
      }).join('') +
      '<div class="qf-small qf-mt6">勾选 = 在小面板显示；↑↓ 调顺序。账户看板 / 日志 / 设置默认收进“完整工作台”，在这里也可以重新显示到小面板。</div>' +
      '<div class="qf-btns qf-mt6"><button class="btn primary sm" data-act="open-workbench">打开完整工作台（看板 / 记录 / 搜索 / 队列 / 日志 / 设置 / 备份）</button></div></div>');

    h.push('<div class="qf-sec"><div class="qf-sec-title">分组方式</div>' +
      '<select class="qf-select" data-set="groupMode">' + modes.map(function (m) { return '<option value="' + m[0] + '"' + (st.groupMode === m[0] ? ' selected' : '') + '>' + esc(m[1]) + '</option>'; }).join('') + '</select>' +
      '<div class="qf-small qf-mt6">列表里有“追投计划 … 追投计划ID: …”这类分组行时，保持“自动/按分组标题行”即可；如果页面结构特殊导致分组不对，可换“名称前缀”。修改后立即按新方式重新分组。</div></div>');

    h.push('<div class="qf-sec"><div class="qf-sec-title">素材ID读取</div>' +
      '<label class="qf-check"><input type="checkbox" data-set="autoReadMaterials"' + (st.autoReadMaterials !== false ? ' checked' : '') + '><span>采集列表后自动逐行“悬停素材列”，展开浮层读取每个素材的“素材ID”（约每行 0.5–1.5 秒；只悬停/移开，不点击提交）</span></label>' +
      '<div class="qf-small qf-mt6">追投任务列表的素材列只显示缩略图 + “共N条视频”，单个素材的“素材ID”藏在悬停素材列后出现的浮层里。开启后，点“采集当前页”会依次展开每一行的素材浮层，把浮层里所有“素材ID: …”读进该计划；某行没读到时可以点“补读素材ID”再试。</div></div>');

    h.push('<div class="qf-sec"><div class="qf-sec-title">自动取消非目标已勾选素材</div>' +
      '<label class="qf-check"><input type="checkbox" data-set="autoUncheckExtras"' + (st.autoUncheckExtras !== false ? ' checked' : '') + '><span>按素材ID勾选 / 追投并填写数据前，自动把页面上已勾选但不属于本次追投目标的素材取消勾选</span></label>' +
      '<div class="qf-small qf-mt6">开启后，会先把不是本次目标（当前数据来源计划的素材ID）却已勾选的素材逐个取消，并确认页面真的取消、顶部“已选 N 个视频”同步减少；再逐个勾上目标素材。这样弹窗里“已添加素材”就只包含本次追投的素材。关闭则保持只增不减，只在面板提示非目标已勾选、不自动取消。</div></div>');

    h.push('<div class="qf-sec"><div class="qf-sec-title">表头补充关键词 <span class="hint">JSON，可留空</span></div>' +
      '<textarea class="qf-textarea" data-set="headerOverrides" placeholder=\'{"planName":"任务名称,计划名称","materials":"素材,素材ID"}\'>' + esc(JSON.stringify(st.headerOverrides || {}, null, 2)) + '</textarea>' +
      '<div class="qf-btns qf-mt6"><button class="btn soft sm" data-act="save-overrides">保存关键词</button><button class="btn sm" data-act="show-defaults">查看默认关键词</button></div>' +
      '<div class="qf-small qf-mt6">当千川改版后某个字段识别不到时，把该列表头文字加进对应字段（key 见下方），再重新采集即可。</div></div>');

    h.push('<div class="qf-sec"><div class="qf-sec-title">默认字段词典</div><div class="qf-raw">' +
      Core.FIELDS.map(function (f) { return f.key + '（' + f.label + '）：' + (f.keywords || []).join(' / '); }).join('\n') + '</div></div>');

    h.push('<div class="qf-sec"><div class="qf-sec-title">追投任务名称模板</div>' +
      '<input class="qf-inp" type="text" data-set="taskNameTemplate" value="' + esc(st.taskNameTemplate || '{plan}') + '">' +
      '<div class="qf-small qf-mt6">默认 <b>{plan}</b>：直接照抄“复刻任务”（来源计划）的名称；想区分追投方式可改成 <b>{plan}_{mode}</b>（如 12.21主力跑量ROI1_控成本）或使用 {date}=YYYYMMDD、{time}=HH:MM:SS、{mode}=放量 / 控成本；最长 50 字。当前生成示例（来源计划名用“12.21主力跑量ROI1”）：' + esc(Core.buildTaskName({ name: '12.21主力跑量ROI1' }, 'cost', { template: st.taskNameTemplate })) + '</div></div>');

    h.push('<div class="qf-sec"><div class="qf-sec-title">追投队列</div>' +
      '<label class="qf-check"><input type="checkbox" data-set="queueAutoNext"' + (st.queueAutoNext ? ' checked' : '') + '><span>“弹窗关闭后自动下一条”：弹窗关闭就当作已处理并自动准备队列里的下一条（默认关闭：每条填完后你点“已提交，下一条”，更稳、台账更准）</span></label>' +
      '<div class="qf-small qf-mt6">关闭时：每条填好后面板停住，你在千川弹窗里核对并点“提交”，再回面板点“已提交，下一条”。开启时：扩展检测到弹窗关闭后自动标记已处理并准备下一条（无法区分提交还是取消，需留意）。两种方式扩展都不会点提交。</div></div>');

    h.push('<div class="qf-sec"><div class="qf-sec-title">数据与安全</div>' +
      '<div class="qf-alert info" style="margin-bottom:8px">所有数据（含长期任务记录、手动分组、字段校准、追投队列）只存在你本机浏览器的扩展存储里，不会上传到任何服务器。扩展只申请了 qianchuan.jinritemai.com 与本地演示页面的访问权限。采集时相同任务名只记录一次，只收新增任务；需要重收某条可在“任务记录”删除它。数据备份 / 导入恢复请到“完整工作台 → 设置”。</div>' +
      '<div class="qf-btns"><button class="btn sm" data-act="export-all">导出全部数据</button><button class="btn sm" data-act="reset-all">清空全部设置与数据</button></div></div>');
    return h.join('');
  }

  /* ------------------------------ 事件 ------------------------------ */
  function onClick(e) {
    // 点面板里别的地方时收起主题色板（点色板内部 / 主题色点本身不收起）
    if (ui.themePanel && !(e.target.closest && e.target.closest('.qf-theme-pop, [data-act="theme-panel"]'))) {
      ui.themePanel = false; render();
    }
    var t = e.target.closest('[data-act]');
    if (!t) return;
    var act = t.getAttribute('data-act');
    if (act === 'tab') {
      ui.tab = t.getAttribute('data-tab');
      render(); return;
    }
    if (t.tagName === 'INPUT' || t.tagName === 'SELECT' || t.tagName === 'TEXTAREA') return; // 交给 change 事件

    switch (act) {
      case 'minimize': ui.minimized = true; render(); break;
      case 'expand': ui.minimized = false; render(); break;
      case 'toggle-ui-mode': {
        S.settings.uiMode = (S.settings.uiMode === 'beginner') ? 'expert' : 'beginner';
        S.rev++; saveNow(); render();
        toast(S.settings.uiMode === 'expert' ? '已切到老手版：隐藏说明注释，界面更精简' : '已切到小白版：保留操作说明注释');
        break;
      }
      case 'theme-panel': ui.themePanel = !ui.themePanel; render(); break;
      case 'theme-color': {
        var tc = t.getAttribute('data-color');
        if (tc) saveTheme({ accent: tc }, '主题色已切换');
        break;
      }
      case 'theme-reset':
        saveTheme({ accent: (Core && Core.THEME_DEFAULT) || '#2563eb' }, '已恢复默认主题色');
        break;
      case 'theme-mode': {
        var tm = t.getAttribute('data-mode');
        saveTheme({ mode: tm === 'dark' ? 'dark' : (tm === 'auto' ? 'auto' : 'light') },
          tm === 'dark' ? '已切到深色模式' : (tm === 'auto' ? '深浅跟随系统' : '已切到浅色模式'));
        break;
      }
      case 'capture-list': capturePage(); break;
      case 'refresh-account': {
        var chAcc = syncAccountFromPage();
        S.rev++; saveNow(); render();
        var ai = activeAccountInfo();
        toast((chAcc ? '已识别并切到当前页账户：' : '当前账户：') + accountDisplayName(activeAccountKey(), ai.name) + (ai.id ? '（ID ' + ai.id + '）' : ''), 3600);
        break;
      }
      case 'set-account-name': {
        var curName = accountDisplayName(activeAccountKey(), activeAccountInfo().name);
        var v;
        try { v = window.prompt('给当前账户起个名字（用于面板显示，建议照抄页面左上角的店铺 / 直播间名）：', curName); } catch (e) { v = null; }
        if (v == null) break;
        var key = activeAccountKey();
        if (!S.settings.accountProfiles) S.settings.accountProfiles = {};
        S.settings.accountProfiles[key] = S.settings.accountProfiles[key] || {};
        var alias = String(v).trim().slice(0, 40);
        if (alias) S.settings.accountProfiles[key].alias = alias;
        else delete S.settings.accountProfiles[key].alias;
        S.rev++; saveNow(); render();
        toast(alias ? '当前账户名已设为“' + alias + '”' : '已清除手动账户名');
        break;
      }
      case 'retry-materials': retryMaterialRead(); break;
      case 'manual-popover': toggleManualRead(); break;
      case 'export-diag': exportDiagnostics(); break;
      case 'diag-copy': {
        if (!ui.diagText) { toast('请先生成页面诊断'); break; }
        copyText(ui.diagText);
        toast('诊断文本已复制（已脱敏），直接粘贴给开发者即可');
        break;
      }
      case 'diag-download': {
        if (!ui.diagText) { toast('请先生成页面诊断'); break; }
        download('千川页面诊断_' + stamp() + '.txt', ui.diagText, 'text/plain;charset=utf-8');
        toast('诊断文本已开始下载');
        break;
      }
      case 'diag-close': ui.diagText = null; render(); break;
      case 'clear-records': clearRecords(); break;
      case 'open-workbench': {
        try {
          var wbUrl = chrome.runtime.getURL('assistant/workbench.html');
          chrome.runtime.sendMessage({ type: 'qf:openTab', url: wbUrl }, function () { if (chrome.runtime.lastError) { try { window.open(wbUrl, '_blank'); } catch (e) {} } });
        } catch (e) { try { window.open(chrome.runtime.getURL('assistant/workbench.html'), '_blank'); } catch (e2) {} }
        toast('已打开完整工作台（新标签页）', 2200);
        break;
      }
      case 'search-mode': ui.searchMode = t.getAttribute('data-mode') === 'all' ? 'all' : 'any'; render(); break;
      case 'search-export': exportSearchCsv(); break;
      case 'copy-search-intersection': {
        var srr = Core.searchMaterialRecords(allRecordList(), ui.searchQuery || '', searchOpts());
        if (!srr.intersectionCount) { toast('没有交集任务可复制'); break; }
        copyText(srr.intersection.map(function (r) { return r.name || r.id; }).join('\n'));
        toast('已复制交集任务名（' + srr.intersectionCount + ' 条）');
        break;
      }
      case 'invest-sort': {
        var ism = t.getAttribute('data-sort') === 'name' ? 'name' : 'recent';
        if (ui.investSort !== ism) { ui.investSort = ism; render(); }
        break;
      }
      case 'combo-mode': {
        var cm = t.getAttribute('data-mode');
        ui.comboMode = (cm === 'merge' || cm === 'manual') ? cm : 'source';
        if (ui.comboMode === 'merge' && !(ui.comboIds || []).length) {
          var csrc = pickInvestSource(activeRecordList());
          if (csrc) ui.comboIds = [csrc.id];
        }
        S.rev++; scheduleSave(); render();
        break;
      }
      case 'calib-start': {
        var cmode = t.getAttribute('data-mode') === 'volume' ? 'volume' : 'cost';
        var ckey = t.getAttribute('data-key') || '';
        var cfd = CALIB_FIELDS[cmode].filter(function (f) { return f[0] === ckey; })[0];
        if (!cfd) break;
        ui.calibTarget = { mode: cmode, key: ckey, label: cfd[1] };
        render();
        toast('正在校准“' + cfd[1] + '”：请打开追投弹窗后，直接点击对应的输入框', 4200);
        break;
      }
      case 'calib-cancel': ui.calibTarget = null; render(); toast('已取消校准'); break;
      case 'calib-clear': {
        var clm = t.getAttribute('data-mode') === 'volume' ? 'volume' : 'cost';
        if (S.settings.fieldCalib) delete S.settings.fieldCalib[clm];
        ui.calibTarget = null; S.rev++; saveNow(); render();
        toast('已清除' + (clm === 'volume' ? '放量' : '控成本') + '追投的字段校准');
        break;
      }
      case 'queue-add': addToQueue(t.getAttribute('data-id'), t.getAttribute('data-mode') === 'volume' ? 'volume' : 'cost', null); break;
      case 'queue-start': startQueue(); break;
      case 'queue-pause': pauseQueue(); break;
      case 'queue-confirm': queueConfirmCurrent(); break;
      case 'queue-skip': queueSkipCurrent(); break;
      case 'queue-retry': queueRetry(t.getAttribute('data-id')); break;
      case 'queue-remove': removeQueueItem(t.getAttribute('data-id')); break;
      case 'queue-clear-done': clearQueueDone(); break;
      case 'rec-queue': addToQueue(t.getAttribute('data-id'), t.getAttribute('data-mode') === 'volume' ? 'volume' : 'cost', null); break;
      case 'rec-edit': {
        var reid = t.getAttribute('data-id') || '';
        ui.recEdit = (ui.recEdit === reid) ? '' : reid;
        render();
        break;
      }
      case 'rec-save-values': saveRecordValues(t.getAttribute('data-id')); break;
      case 'rec-budget-300': setRecordBudget300(t.getAttribute('data-id')); break;
      case 'tab-up': case 'tab-down': {
        var tid2 = t.getAttribute('data-id');
        var ord = (S.settings.tabOrder || []).slice();
        var idx = ord.indexOf(tid2);
        var to = t.getAttribute('data-act') === 'tab-up' ? idx - 1 : idx + 1;
        if (idx < 0 || to < 0 || to >= ord.length) break;
        var tmp = ord[idx]; ord[idx] = ord[to]; ord[to] = tmp;
        S.settings.tabOrder = ord; S.rev++; saveNow(); render();
        break;
      }
      case 'clear-other-records': clearOtherAccountRecords(); break;
      case 'dash-toggle': {
        var dk = t.getAttribute('data-key') || '';
        ui.dashExpand = (ui.dashExpand === dk) ? '' : dk;
        render();
        break;
      }
      case 'dash-clear': {
        var ckAcc = t.getAttribute('data-key');
        if (ckAcc) clearAccountRecords(ckAcc);
        break;
      }
      case 'dash-to-records': {
        ui.recAccount = t.getAttribute('data-key') || 'all';
        ui.tab = 'records'; render();
        break;
      }
      case 'select-group': {
        var key = t.getAttribute('data-key');
        if (key && key !== S.currentGroupKey) {
          S.currentGroupKey = key;
          var g = currentGroup();
          S.selectedPlanIds = g ? g.planIds.slice() : [];
          ui.showRawGroup = '';
          ui.planKw = '';   // 换组后清掉上一组的计划搜索词，免得看不到新组的计划
          S.rev++; saveNow(); render();
        }
        break;
      }
      case 'select-all-plans': { var cg = currentGroup(); S.selectedPlanIds = cg ? cg.planIds.slice() : []; render(); break; }
      case 'unselect-all-plans': S.selectedPlanIds = []; render(); break;
      case 'goto-material': {
        var sp = selectedPlans();
        if (sp.length) { ui.investPlanId = sp[0].id; S.lastInvestPlanId = sp[0].id; S.rev++; saveNow(); }
        ui.tab = 'material'; render();
        break;
      }
      case 'view-group-raw': { var k2 = t.getAttribute('data-key'); ui.showRawGroup = k2 && ui.showRawGroup !== k2 ? k2 : ''; render(); break; }
      case 'save-overrides': applyHeaderOverrides(); break;
      case 'show-defaults': toast('默认关键词见下方“默认字段词典”', 2000); break;
      case 'read-materials': readMaterialPage(); break;
      case 'check-materials': checkMaterialsOnPage(); break;
      case 'invest-volume': doInvest('volume'); break;
      case 'invest-cost': doInvest('cost', { optimize: t.getAttribute('data-opt') === 'bid' ? 'bid' : 'roi' }); break;
      case 'ask-save': askSave(false); break;
      case 'ask-skip': askSave(true); break;
      case 'ask-cancel': ui.askFill = null; render(); break;
      case 'ask-cancel-mask': if (e.target === t) { ui.askFill = null; render(); } break;
      case 'queue-auto-sel': {
        var aqOn = !(S.settings.autoQueueOnSelect !== false);
        S.settings.autoQueueOnSelect = aqOn;
        selSeen = {}; selAccSig = '';
        log('info', aqOn ? '开启页面勾选自动入队' : '关闭页面勾选自动入队', '追投队列', aqOn ? '之后在追投任务列表页勾选任务会自动加入当前账户控成本队列（待创建）' : '不再自动收页面勾选；已有队列项不受影响', '只读页面勾选框，不点删除 / 提交');
        S.rev++; saveNow(); render();
        toast(aqOn ? '已开启：在追投任务列表页勾选任务会自动加入追投队列' : '已关闭页面勾选自动入队', 3600);
        break;
      }
      case 'invest-taskname-reset': {
        var tnsrc = pickInvestSource(activeRecordList());
        if (tnsrc && S.settings.taskNameOverrides) delete S.settings.taskNameOverrides[tnsrc.id];
        ui.lastInvest = null; S.rev++; saveNow(); render();
        toast('本次任务名称已恢复默认（按任务名模板）', 2600);
        break;
      }
      case 'copy-material-ids': {
        var ids = materialTargets();
        if (!ids.length) { toast('没有素材ID可复制'); break; }
        copyText(ids.join('\n'));
        log('info', '复制素材ID', '素材', ids.length + ' 个', '');
        S.rev++; saveNow(); render();
        toast('已复制 ' + ids.length + ' 个素材ID');
        break;
      }
      case 'logs-csv': {
        if (!S.logs.length) { toast('暂无日志'); break; }
        download('追投助手日志_' + stamp() + '.csv', Core.logsToCSV(S.logs), 'text/csv;charset=utf-8');
        log('info', '导出日志', 'CSV', S.logs.length + ' 条', ''); S.rev++; saveNow(); render(); toast('CSV 已开始下载');
        break;
      }
      case 'logs-json': {
        if (!S.logs.length) { toast('暂无日志'); break; }
        download('追投助手日志_' + stamp() + '.json', JSON.stringify({ exportedAt: new Date().toISOString(), logs: S.logs }, null, 2), 'application/json');
        log('info', '导出日志', 'JSON', S.logs.length + ' 条', ''); S.rev++; saveNow(); render(); toast('JSON 已开始下载');
        break;
      }
      case 'logs-copy': {
        if (!S.logs.length) { toast('暂无日志'); break; }
        copyText(S.logs.map(function (l) { return l.ts + ' [' + l.level + '] ' + l.action + ' · ' + l.target + ' · ' + l.result + (l.detail ? '｜' + l.detail : ''); }).join('\n'));
        toast('日志已复制');
        break;
      }
      case 'logs-clear': {
        if (!S.logs.length) break;
        if (confirm('确定清空全部操作日志吗？建议先导出。')) {
          S.logs = []; S.rev++; saveNow(); render(); toast('日志已清空');
        }
        break;
      }
      case 'export-all': {
        download('追投助手数据_' + stamp() + '.json', JSON.stringify({ exportedAt: new Date().toISOString(), records: S.records, order: S.order, groups: S.groups, manualGroups: S.manualGroups, accountState: S.accountState, activeAccountKey: S.activeAccountKey, queue: S.queue, logs: S.logs, settings: S.settings }, null, 2), 'application/json');
        toast('全部数据已导出');
        break;
      }
      case 'run-search': runSearch(); break;
      case 'clear-search': ui.searchQuery = ''; render(); break;
      case 'add-manual-group': addManualGroup(); break;
      case 'rename-manual-group': renameManualGroup(); break;
      case 'remove-manual-group': removeManualGroup(); break;
      case 'rec-filter': ui.recGroup = t.getAttribute('data-group') || 'all'; ui.expandRec = ''; render(); break;
      case 'rec-toggle-mats': {
        var rid = t.getAttribute('data-id');
        ui.expandRec = (ui.expandRec === rid) ? '' : rid;
        render();
        break;
      }
      case 'rec-protect': toggleRecordProtect(t.getAttribute('data-id')); break;
      case 'rec-delete': deleteRecord(t.getAttribute('data-id')); break;
      case 'mon-toggle': {
        var mc = monCfg();
        S.settings.monitor = Core.monitorConfig(Object.assign({}, mc, { enabled: !mc.enabled }));
        S.rev++; saveNow(); render();
        toast(S.settings.monitor.enabled ? '流速监控已开启：停在列表页就会每 ' + S.settings.monitor.intervalSec + ' 秒自动读一次消耗' : '流速监控已关闭（已有采样与告警保留）', 3400);
        break;
      }
      case 'mon-sample': {
        if (ui.readingMaterials || ui.investing) { toast('正在读取素材/追投，等它结束再采样'); break; }
        monLastTry = Date.now();
        var mres = monSample({ manual: true });
        if (mres && mres.ok) toast('已采样：本页 ' + mres.count + ' 条计划' + (mres.alerted ? '，其中 ' + mres.alerted + ' 个流速异常' : ''), 3200);
        break;
      }
      case 'mon-only': ui.monFilter = (ui.monFilter === 'bad') ? 'all' : 'bad'; render(); break;
      case 'mon-st': {
        var msSt = t.getAttribute('data-st') || 'all';
        ui.monFilter = (msSt === 'all' || ui.monFilter === msSt) ? 'all' : msSt;
        render();
        break;
      }
      case 'mon-plan-all': {
        var paAk = activeAccountKey();
        var paList = monFilterPlans(monPlans(paAk), ui.monFilter || 'all');
        if (!paList.length) { toast('当前筛选下没有可标记的计划'); break; }
        paList.forEach(function (p) { p.delPlan = true; });
        log('info', '全选待删计划', accountDisplayName(paAk, activeAccountInfo().name), '当前筛选标记 ' + paList.length + ' 个计划为待删', '只是本机标记；去千川「追投任务列表」页点「按待删计划勾选当前页」勾行，删除由你自己点');
        S.rev++; saveNow(); render();
        toast('已把当前筛选的 ' + paList.length + ' 个计划标为待删；去千川追投任务列表页点「按待删计划勾选当前页」', 3800);
        break;
      }
      case 'mon-plan-bad': {
        var pbAk = activeAccountKey();
        var pbList = monPlans(pbAk).filter(function (p) { return Core.monitorIsBad(p.st); });
        if (!pbList.length) { toast('当前没有异常计划（停流 / 变慢）'); break; }
        pbList.forEach(function (p) { p.delPlan = true; });
        log('info', '全选异常待删计划', accountDisplayName(pbAk, activeAccountInfo().name), '标记 ' + pbList.length + ' 个异常计划（停流+变慢）为待删', '只是本机标记；去千川「追投任务列表」页点「按待删计划勾选当前页」勾行，删除由你自己点');
        S.rev++; saveNow(); render();
        toast('已把本账户 ' + pbList.length + ' 个异常计划（停流+变慢）标为待删', 3600);
        break;
      }
      case 'mon-plan-none': {
        var pnAk = activeAccountKey();
        var pnN = 0;
        monPlans(pnAk).forEach(function (p) { if (p.delPlan) { p.delPlan = false; pnN++; } });
        if (!pnN) break;
        log('info', '取消待删计划标记', accountDisplayName(pnAk, activeAccountInfo().name), '已取消 ' + pnN + ' 个待删计划标记', '只清本机标记，不动千川页面、采样和任务记录');
        S.rev++; saveNow(); render();
        toast('已取消 ' + pnN + ' 个待删计划标记');
        break;
      }
      case 'mon-mats': {
        var mmk = t.getAttribute('data-key') || '';
        ui.monMatsKey = (ui.monMatsKey === mmk) ? '' : mmk;
        render();
        break;
      }
      case 'mon-mat-all': {
        var mallK = t.getAttribute('data-key') || '';
        var mallP = S.monitor.plans[mallK];
        var mallRec = mallP && mallP.recId ? S.records[mallP.recId] : null;
        if (mallP && mallRec) {
          mallP.delMats = (mallRec.materialIds || []).map(String);
          S.rev++; saveNow(); render();
          toast('已把「' + (mallP.name || mallP.id) + '」的 ' + mallP.delMats.length + ' 个素材都标成待删');
        }
        break;
      }
      case 'mon-mat-inv': {
        var minvK = t.getAttribute('data-key') || '';
        var minvP = S.monitor.plans[minvK];
        var minvRec = minvP && minvP.recId ? S.records[minvP.recId] : null;
        if (minvP && minvRec) {
          var invSet = {};
          (minvP.delMats || []).forEach(function (id) { invSet[id] = 1; });
          minvP.delMats = (minvRec.materialIds || []).map(String).filter(function (id) { return !invSet[id]; });
          S.rev++; saveNow(); render();
        }
        break;
      }
      case 'mon-mat-clear': {
        var mclrK = t.getAttribute('data-key') || '';
        var mclrP = S.monitor.plans[mclrK];
        if (mclrP) {
          mclrP.delMats = [];
          S.rev++; saveNow(); render();
          toast('已清空这条计划的待删素材');
        }
        break;
      }
      case 'mon-clear-del': {
        var curAkDel = activeAccountKey();
        var clearedN = 0;
        monPlans(curAkDel).forEach(function (p) { if ((p.delMats || []).length) { clearedN += p.delMats.length; p.delMats = []; } });
        if (!clearedN) break;
        if (!confirm('清空「' + accountDisplayName(curAkDel, activeAccountInfo().name) + '」全部计划的待删素材清单（' + clearedN + ' 条）？\n只清待删标记，不动监控计划、采样和任务记录。')) break;
        log('info', '清空待删素材清单', accountDisplayName(curAkDel, activeAccountInfo().name), '已清空 ' + clearedN + ' 条待删标记', '');
        S.rev++; saveNow(); render();
        toast('已清空待删素材清单');
        break;
      }
      case 'mon-check-del': {
        if (ui.checkingMaterials) { toast('正在逐个勾选素材，请稍候…'); break; }
        if (ui.investing || ui.readingMaterials) { toast('正在读取/追投，等它结束再勾选待删素材'); break; }
        syncAccountFromPage();
        var delTargets = monDelList();
        if (!delTargets.length) { toast('待删清单是空的：先在卡片「素材 / 待删」里勾选要删的素材'); break; }
        ui.checkingMaterials = { done: 0, total: delTargets.length, current: delTargets[0] || '', ok: 0, failed: 0, already: 0, missing: 0, delMode: true };
        render();
        toast('开始按待删素材ID勾选 ' + delTargets.length + ' 个：只勾待删的，不会动你页面上已勾的其他素材；删除/关闭由你自己点', 4800);
        Promise.resolve().then(function () {
          return Dom.checkMaterials(delTargets, false, {
            uncheckExtra: false,
            onProgress: function (done, total, id, state) {
              var c = ui.checkingMaterials; if (!c) return;
              c.done = done; c.total = total; c.current = id;
              if (state === 'ok') c.ok++; else if (state === 'failed') c.failed++; else if (state === 'already') c.already++; else if (state === 'missing') c.missing++;
              render();
            }
          });
        }).then(function (audit) {
          ui.checkingMaterials = null;
          audit = audit || {};
          var clickedD = (audit.clicked || []).length, alreadyD = (audit.alreadyChecked || []).length;
          var failedD = (audit.clickFailed || []).length, missingD = (audit.missingOnPage || []).length;
          var extraD = (audit.extraChecked || []).length;
          var lv = (!failedD && !missingD) ? (missingD ? 'warn' : 'ok') : 'warn';
          log(lv, '按待删素材ID勾选', delTargets.length + ' 个待删素材',
            '确认勾选 ' + clickedD + ' 个' + (alreadyD ? '；原本已勾选 ' + alreadyD + ' 个' : '') + (failedD ? '；点了没生效 ' + failedD + ' 个' : '') + '；本页未找到 ' + missingD + ' 个',
            '只勾待删清单里的素材，没有取消页面上其他已勾选素材' + (extraD ? '（页面上还有其他已勾选 ' + extraD + ' 个未改动，删除前请核对“已选 N 个”）' : '') + '；没有点击删除 / 关闭 / 提交，删除或关闭由你自己点。');
          S.rev++; saveNow(); render();
          toast('待删素材勾选完成：确认勾选 ' + clickedD + ' 个' + (alreadyD ? '，已勾选 ' + alreadyD + ' 个' : '') + (failedD ? '，没生效 ' + failedD + ' 个' : '') + (missingD ? '，本页没找到 ' + missingD + ' 个' : '') + '；请核对后自己点删除/关闭', 5400);
        }, function (err) {
          ui.checkingMaterials = null;
          log('error', '按待删素材ID勾选', delTargets.length + ' 个待删素材', '中断', String((err && err.message) || err || '').slice(0, 160));
          S.rev++; saveNow(); render();
          toast('勾选待删素材出错：' + String((err && err.message) || err || '').slice(0, 100), 4200);
        });
        break;
      }
      case 'mon-check-plan': {
        if (ui.checkingMaterials) { toast('正在逐个勾选，请稍候…'); break; }
        if (ui.investing || ui.readingMaterials) { toast('正在读取/追投，等它结束再勾选待删计划'); break; }
        syncAccountFromPage();
        var cpPlans = monDelPlanList(activeAccountKey());
        if (!cpPlans.length) { toast('待删计划是空的：先在卡片右上角勾「待删」，或用「全选当前筛选 / 全选异常」'); break; }
        var cpNoId = cpPlans.filter(function (p) { return !p.id; });
        var cpTargets = [];
        cpPlans.forEach(function (p) { if (p.id) cpTargets.push(p.id); });
        cpTargets = Core.uniq(cpTargets);
        if (!cpTargets.length) { toast('待删计划都没有计划ID，没法按ID在页面勾选'); break; }
        ui.checkingMaterials = { done: 0, total: cpTargets.length, current: cpTargets[0] || '', ok: 0, failed: 0, already: 0, missing: 0, delMode: true, planMode: true };
        render();
        toast('开始按待删计划勾选当前页 ' + cpTargets.length + ' 个：会取消页面上其他已勾选的计划；扩展不点删除', 5200);
        Promise.resolve().then(function () {
          return Dom.checkMaterials(cpTargets, false, { uncheckExtra: true });
        }).then(function (audit) {
          ui.checkingMaterials = null;
          selRememberCurrent(); // 这批是扩展按“待删计划”勾的，不算用户新勾选，不自动入队
          audit = audit || {};
          var clickedP = (audit.clicked || []).length, alreadyP = (audit.alreadyChecked || []).length;
          var uncheckedP = (audit.unchecked || []).length, failedP = (audit.clickFailed || []).length;
          var unFailedP = (audit.uncheckFailed || []).length, missingP = (audit.missingOnPage || []).length;
          var resTxt = '确认勾选 ' + clickedP + ' 个' + (alreadyP ? '；原本已勾选 ' + alreadyP + ' 个' : '') + (uncheckedP ? '；取消其他已勾选 ' + uncheckedP + ' 个' : '') + (failedP ? '；点了没生效 ' + failedP + ' 个' : '') + (unFailedP ? '；取消其他未生效 ' + unFailedP + ' 个' : '') + (missingP ? '；本页没找到/不可勾选 ' + missingP + ' 个' : '') + (cpNoId.length ? '；无计划ID跳过 ' + cpNoId.length + ' 个' : '');
          var detailTxt = '待删计划ID：' + cpTargets.join('、') + (missingP ? '；未找到/不可勾选：' + (audit.missingOnPage || []).join('、') : '') + '；只勾待删计划，并已取消页面上其他已勾选计划；没有点击删除 / 确认 / 提交，删除由你自己点。';
          log((failedP || unFailedP || missingP || cpNoId.length) ? 'warn' : 'ok', '按待删计划勾选当前页', cpTargets.length + ' 个待删计划', resTxt, detailTxt);
          S.rev++; saveNow(); render();
          toast('待删计划勾选完成：' + resTxt + '；请核对后自己点删除', 5600);
        }, function (err) {
          ui.checkingMaterials = null;
          log('error', '按待删计划勾选当前页', cpTargets.length + ' 个待删计划', '中断', String((err && err.message) || err || '').slice(0, 160));
          S.rev++; saveNow(); render();
          toast('勾选待删计划出错：' + String((err && err.message) || err || '').slice(0, 100), 4200);
        });
        break;
      }
      case 'mon-mark-open': {
        var mmoK = t.getAttribute('data-key') || '';
        ui.monMarkKey = (ui.monMarkKey === mmoK) ? '' : mmoK;
        if (ui.monMarkKey && !(Core.MONITOR_MARK_LABELS || {})[ui.monMarkType]) ui.monMarkType = 'bid_up';
        render();
        break;
      }
      case 'mon-mark-type': {
        ui.monMarkType = t.getAttribute('data-type') || 'other';
        ui.monMarkKey = t.getAttribute('data-key') || ui.monMarkKey;
        render();
        break;
      }
      case 'mon-mark-save': {
        var mmsK = t.getAttribute('data-key') || '';
        var mmsP = S.monitor.plans[mmsK];
        if (!mmsP) break;
        var labels = Core.MONITOR_MARK_LABELS || {};
        var mtype = ui.monMarkType || 'other';
        var mlabel = labels[mtype] || '其他动作';
        var noteEl = wrap && wrap.querySelector('#qf-mon-mark-note');
        var mnote = noteEl ? String(noteEl.value || '').trim().slice(0, 80) : '';
        var mmkNew = monPushMark(mmsP, { t: Date.now(), auto: false, type: mtype, label: mlabel, text: mlabel + (mnote ? '：' + mnote : ''), note: mnote });
        log('info', '标注动作', mmsP.name || mmsK, mmkNew.text, '手动标注；之后每次采样会对照这之后的消耗，看有没有重新开始消耗（没涨满' + monCfg().deadMin + '分钟会提示还没重新起量）');
        ui.monMarkKey = '';
        S.rev++; saveNow(); render();
        toast('已标注「' + mmkNew.text + '」，之后会显示这之后有没有重新开始消耗', 3600);
        break;
      }
      case 'mon-mark-del': {
        var mmdK = t.getAttribute('data-key') || '', mmdId = t.getAttribute('data-mid') || '';
        var mmdP = S.monitor.plans[mmdK];
        if (!mmdP) break;
        mmdP.marks = (mmdP.marks || []).filter(function (mk) { return mk.id !== mmdId; });
        S.rev++; saveNow(); render();
        toast('已删除这条动作标注');
        break;
      }
      case 'mon-cfg-open': ui.monCfgOpen = !ui.monCfgOpen; render(); break;
      case 'mon-mute': {
        var mmk = t.getAttribute('data-key');
        var mmp = mmk && S.monitor.plans[mmk];
        if (!mmp) break;
        mmp.muted = !mmp.muted;
        S.rev++; saveNow(); render();
        toast(mmp.muted ? '已忽略这条的告警（仍继续采样，只是不再提醒）' : '已恢复这条的提醒');
        break;
      }
      case 'mon-remove': {
        var mrk = t.getAttribute('data-key');
        if (mrk && S.monitor.plans[mrk]) {
          delete S.monitor.plans[mrk];
          S.rev++; saveNow(); render();
          toast('已移出监控（不影响任务记录）');
        }
        break;
      }
      case 'mon-rebuild': {
        var mbk = t.getAttribute('data-key');
        var mbp = mbk && S.monitor.plans[mbk];
        if (!mbp) break;
        var mbrid = mbp.recId || monFindRecordId(mbp.name, mbp.accountKey);
        var mbrec = mbrid ? S.records[mbrid] : null;
        if (!mbrec) { toast('没找到同名任务记录，没法自动加入队列；可到「任务记录」里手动挑一条加入', 4400); break; }
        if ((mbp.accountKey || 'unknown') !== activeAccountKey()) { toast('这个计划属于账户「' + accountDisplayName(mbp.accountKey || 'unknown', mbp.accountName || '其他账户') + '」，请切到该账户的千川页面再重建', 4400); break; }
        var mbOmit = (mbp.delMats || []).slice();
        var mbNote = '流速异常重建' + (mbOmit.length ? '（已排除待删素材 ' + mbOmit.length + ' 个）' : '');
        if (addToQueue(mbrid, 'cost', 'auto', true, { omitMats: mbOmit, note: mbNote })) {
          mbp.rebuiltAt = Date.now();
          log('warn', '流速异常 → 加入追投队列', mbp.name || mbk, '原因：' + (mbp.note || Core.monitorStatusLabel(mbp.st)) + ' · 队列第 ' + queueOfAccount().length + ' 条' + (mbOmit.length ? ' · 已排除待删素材 ' + mbOmit.length + ' 个' : ''),
            '来自「监控」页的一键重建：只加入追投队列（控成本）' + (mbOmit.length ? '，重建不带上该计划的待删素材' : '') + '，仍需在追投页逐条核对并自己点提交；扩展绝不自动提交');
          S.rev++; saveNow(); render();
          toast('已把“' + mbp.name + '”加入追投队列（控成本，第 ' + queueOfAccount().length + ' 条' + (mbOmit.length ? '，已排除待删素材 ' + mbOmit.length + ' 个' : '') + '）；去「追投」页点开始，提交仍由你点', 5400);
        }
        break;
      }
      case 'rec-invest': {
        var recMode = t.getAttribute('data-mode') === 'volume' ? 'volume' : 'cost';
        investFromRecord(t.getAttribute('data-id'), recMode, recMode === 'cost' ? (t.getAttribute('data-opt') === 'bid' ? 'bid' : 'roi') : 'volume');
        break;
      }
      case 'rec-to-invest': {
        var kid = t.getAttribute('data-id');
        var krec = kid && S.records[kid];
        if (krec && (krec.accountKey || 'unknown') !== activeAccountKey()) {
          toast('这条记录属于账户“' + accountNameOfRec(krec) + '”，请先切到该账户的千川页面再操作', 4800);
          break;
        }
        if (krec) { ui.investPlanId = kid; S.lastInvestPlanId = kid; S.rev++; saveNow(); }
        ui.tab = 'material'; render();
        break;
      }
      case 'goto-records': ui.tab = 'records'; render(); break;
      case 'copy-search-names': {
        var tok = t.getAttribute('data-token') || '';
        var one = Core.searchMaterialRecords(allRecordList(), tok).results[0];
        if (!one || !one.count) { toast('没有命中任务可复制'); break; }
        copyText(one.hits.map(function (r) { return r.name || r.id; }).join('\n'));
        toast('已复制 ' + one.count + ' 条命中任务名');
        break;
      }
      case 'export-records-json': {
        download('追投助手长期记录_' + stamp() + '.json', JSON.stringify({ exportedAt: new Date().toISOString(), manualGroups: S.manualGroups, records: allRecordList() }, null, 2), 'application/json');
        log('info', '导出长期记录', 'JSON', S.order.length + ' 条任务 / ' + S.manualGroups.length + ' 个手动分组', '');
        S.rev++; saveNow(); render();
        toast('长期记录 JSON 已开始下载');
        break;
      }
      case 'reset-all': resetAll(); break;
    }
  }

  function applyHeaderOverrides() {
    var ta = wrap.querySelector('[data-set="headerOverrides"]');
    if (!ta) return;
    var raw = ta.value.trim();
    if (!raw) { S.settings.headerOverrides = {}; }
    else {
      try {
        var obj = JSON.parse(raw);
        if (!obj || typeof obj !== 'object' || Array.isArray(obj)) throw new Error('need object');
        var clean = {};
        Object.keys(obj).forEach(function (k) { if (Core.FIELD_BY_KEY[k]) clean[k] = String(obj[k] == null ? '' : obj[k]); });
        S.settings.headerOverrides = clean;
      } catch (err) {
        toast('JSON 格式不正确：需要形如 {"planName":"任务名称,计划名称"}', 3000);
        return;
      }
    }
    log('info', '保存表头关键词', '设置', Object.keys(S.settings.headerOverrides).length + ' 个字段', JSON.stringify(S.settings.headerOverrides));
    S.rev++; saveNow(); render();
    toast('已保存；重新采集当前页后生效');
  }

  function onChange(e) {
    var t = e.target;
    if (!t || !t.getAttribute) return;
    var actTheme = t.getAttribute('data-act');
    if (actTheme === 'ask-input') {
      if (ui.askFill) {
        ui.askFill.value = String(t.value || '');
        ui.askFill.err = '';
        if (t.classList) t.classList.remove('qf-need');
        var askErrEl = wrap.querySelector('#qf-ask-err');
        if (askErrEl) askErrEl.textContent = '';
      }
      return;
    }
    if (actTheme === 'mon-del-plan') {
      var mdpK = t.getAttribute('data-key') || '';
      var mdp = S.monitor.plans[mdpK];
      if (mdp) {
        mdp.delPlan = !!t.checked;
        log('info', mdp.delPlan ? '标记待删计划' : '取消待删计划', mdp.name || mdp.id || mdpK, mdp.delPlan ? '已标为待删计划' : '已取消待删标记', '只是本机标记；去千川追投任务列表页点「按待删计划勾选当前页」勾行，删除由你自己点');
        S.rev++; saveNow(); render();
        if (mdp.delPlan) toast('已标为待删计划；去千川追投任务列表页点「按待删计划勾选当前页」', 3000);
      }
      return;
    }
    if (actTheme === 'theme-custom') {
      var cc = (Core && Core.normHex) ? Core.normHex(t.value) : '';
      if (cc) saveTheme({ accent: cc }, '主题色已切换');
      return;
    }
    if (actTheme === 'theme-hex') {
      var hx = (Core && Core.normHex) ? Core.normHex(t.value) : '';
      if (!hx) { toast('色值格式不对，用 #RRGGBB，例如 #10b981', 2600); render(); return; }
      saveTheme({ accent: hx }, '主题色已切换');
      return;
    }
    if (actTheme === 'mon-cfg') {
      var mck = t.getAttribute('data-key') || '';
      var mcv = parseFloat(t.value);
      if (!isFinite(mcv)) { toast('请输入数字（如 60）'); render(); return; }
      var mcraw = Object.assign({}, monCfg());
      mcraw[mck] = (mck === 'slowRatio' || mck === 'recoverRatio') ? (mcv / 100) : mcv;
      S.settings.monitor = Core.monitorConfig(mcraw);
      monRejudge();
      log('info', '调整监控规则', mck, JSON.stringify(S.settings.monitor), '只影响本机流速判定阈值');
      S.rev++; saveNow(); render();
      toast('监控规则已更新，已按新规则重算');
      return;
    }
    var setKey = t.getAttribute('data-set');
    if (setKey) {
      if (setKey === 'headerOverrides') return; // 由“保存关键词”按钮处理
      if (t.type === 'checkbox') S.settings[setKey] = t.checked;
      else S.settings[setKey] = t.value;
      if (setKey === 'groupMode') {
        S.rev++; recomputeGroups();
        var g = currentGroup();
        S.selectedPlanIds = g ? g.planIds.slice() : [];
        render();
      } else {
        render();
      }
      S.rev++; scheduleSave();
      return;
    }
    if (t.getAttribute('data-act') === 'log-filter') { ui.logFilter = t.value; render(); return; }
    if (t.getAttribute('data-act') === 'mat-search') { ui.searchQuery = t.value; render(); return; }
    if (t.getAttribute('data-act') === 'rec-kw') { ui.recKw = t.value; render(); return; }
    if (t.getAttribute('data-act') === 'rec-account') { ui.recAccount = t.value || 'all'; render(); return; }
    if (t.getAttribute('data-act') === 'mon-mat') {
      var mmP = S.monitor.plans[t.getAttribute('data-key') || ''] || null;
      var mmMid = String(t.getAttribute('data-mid') || '');
      if (mmP && mmMid) {
        var mmList = (mmP.delMats || []).filter(function (x) { return x !== mmMid; });
        if (t.checked) mmList.push(mmMid);
        mmP.delMats = mmList;
        S.rev++; saveNow(); render();
      }
      return;
    }
    if (t.getAttribute('data-act') === 'search-account') { ui.searchAccount = t.value || 'all'; render(); return; }
    if (t.getAttribute('data-act') === 'search-group') { ui.searchGroup = t.value || 'all'; render(); return; }
    if (t.getAttribute('data-act') === 'combo-rec') {
      var cid = t.getAttribute('data-id') || '';
      if (t.checked) { if ((ui.comboIds || []).indexOf(cid) === -1) ui.comboIds.push(cid); }
      else ui.comboIds = (ui.comboIds || []).filter(function (x) { return x !== cid; });
      S.rev++; scheduleSave(); render();
      return;
    }
    if (t.getAttribute('data-act') === 'combo-manual-ids') { ui.manualIds = String(t.value || ''); render(); return; }
    if (t.getAttribute('data-act') === 'tab-show') {
      var tabId = t.getAttribute('data-id') || '';
      if (!S.settings.tabHidden) S.settings.tabHidden = {};
      var visibleCount = TAB_DEFS.filter(function (x) { return !S.settings.tabHidden[x[0]]; }).length;
      if (!t.checked && visibleCount <= 1) { toast('至少保留 1 个显示的页签'); render(); return; }
      if (t.checked) delete S.settings.tabHidden[tabId]; else S.settings.tabHidden[tabId] = true;
      S.rev++; saveNow(); render();
      return;
    }
    if (t.getAttribute('data-act') === 'rec-manual-group') {
      var rid = t.getAttribute('data-id');
      var rec = rid && S.records[rid];
      if (rec) {
        var ng = String(t.value || '');
        rec.manualGroup = (ng && S.manualGroups.indexOf(ng) !== -1) ? ng : '';
        // 分组素材默认开启保护：放进手动分组就自动打开保护（解除分组后保护状态保持不变，仍显示「已保护」）
        var autoProt = false;
        if (rec.manualGroup && !rec.protected) { rec.protected = true; autoProt = true; }
        log('info', '调整手动分组', rec.name || rid, '→ ' + (rec.manualGroup || '未分组') + (autoProt ? '（分组素材默认开启保护）' : ''), '');
        S.rev++; saveNow(); render();
        toast('已移动到“' + (rec.manualGroup || '未分组') + '”' + (autoProt ? '，并自动开启保护' : ''));
      }
      return;
    }
    if (t.getAttribute('data-act') === 'invest-plan') {
      ui.investPlanId = t.value; ui.lastInvest = null;
      S.lastInvestPlanId = t.value; S.rev++; scheduleSave();
      render(); return;
    }
    if (t.getAttribute('data-act') === 'invest-optimize') { ui.investOptimize = t.value; ui.lastInvest = null; render(); return; }
    if (t.getAttribute('data-act') === 'invest-taskname') {
      var tnSrc = pickInvestSource(activeRecordList());
      if (!tnSrc) return;
      if (!S.settings.taskNameOverrides || typeof S.settings.taskNameOverrides !== 'object') S.settings.taskNameOverrides = {};
      var tnVal = String(t.value || '').trim().slice(0, 50);
      if (!tnVal) delete S.settings.taskNameOverrides[tnSrc.id];
      else S.settings.taskNameOverrides[tnSrc.id] = tnVal;
      ui.lastInvest = null;
      log('info', '修改本次任务名称', tnSrc.name || tnSrc.id, tnVal ? ('本次填：' + tnVal) : '恢复默认（按任务名模板）', '只影响这次追投填进弹窗的任务名称，不改任务记录本身，也不影响同名去重与流速监控对应');
      S.rev++; saveNow(); render();
      toast(tnVal ? ('本次任务名称已记住：“' + tnVal + '”') : '已恢复默认任务名称（按模板）', 2800);
      return;
    }
    if (t.getAttribute('data-act') === 'toggle-plan') {
      var id = t.getAttribute('data-id');
      if (t.checked) { if (S.selectedPlanIds.indexOf(id) === -1) S.selectedPlanIds.push(id); }
      else S.selectedPlanIds = S.selectedPlanIds.filter(function (x) { return x !== id; });
      S.rev++; scheduleSave();
      render();
      return;
    }
  }

  // 字段校准：点选模式开启时，捕获页面里对输入框的点击（只记录输入框位置特征，不读/不改值）
  function onCalibCapture(e) {
    if (!ui.calibTarget) return;
    var el = e.target;
    if (!el || !el.closest) return;
    if (el.closest('#qf-helper-host')) return;
    var inp = el.closest('input,textarea');
    e.preventDefault(); e.stopPropagation();
    if (!inp) { toast('请点击追投弹窗里的输入框（不是按钮或空白处）', 3200); return; }
    var desc = Dom.describeFieldInput(inp);
    if (!desc) { toast('没识别到这个输入框，请重试', 3000); return; }
    var t = ui.calibTarget;
    if (!S.settings.fieldCalib) S.settings.fieldCalib = {};
    if (!S.settings.fieldCalib[t.mode]) S.settings.fieldCalib[t.mode] = {};
    S.settings.fieldCalib[t.mode][t.key] = desc;
    ui.calibTarget = null;
    log('info', '字段校准', investModeLabel(t.mode, t.mode === 'cost' ? 'roi' : '') + ' · ' + t.label, '已记住对应输入框',
      '特征：' + [desc.label, desc.placeholder, desc.aria, desc.name].filter(Boolean).join(' / ').slice(0, 120) + '；输入框序号 ' + desc.index + '/' + desc.total);
    S.rev++; saveNow(); render();
    toast('已校准：' + t.label + '（下次追投按这个输入框填）', 3200);
  }

  function initDrag() {
    wrap.addEventListener('mousedown', function (e) {
      var head = e.target.closest('.qf-head');
      if (!head || e.target.closest('button')) return;
      var panel = wrap.querySelector('.qf-panel');
      var rect = panel.getBoundingClientRect();
      drag = { dx: e.clientX - rect.left, dy: e.clientY - rect.top };
      e.preventDefault();
    });
    window.addEventListener('mousemove', function (e) {
      if (!drag) return;
      var panel = wrap.querySelector('.qf-panel');
      var left = Math.min(Math.max(0, e.clientX - drag.dx), window.innerWidth - 60);
      var top = Math.min(Math.max(0, e.clientY - drag.dy), window.innerHeight - 40);
      panel.style.left = left + 'px'; panel.style.top = top + 'px';
      panel.style.right = 'auto';
    });
    window.addEventListener('mouseup', function () { drag = null; });
  }

  /* ------------------------------ 启动 ------------------------------ */
  function mount() {
    try {
      // 集成：先把上一次注入遗留的旧面板宿主清掉，避免两个悬浮面板叠在一起
      var oldHost = document.getElementById('qf-helper-host');
      if (oldHost && oldHost.parentNode) oldHost.parentNode.removeChild(oldHost);
    } catch (e) {}
    host = document.createElement('div');
    host.id = 'qf-helper-host';
    host.style.cssText = 'position:fixed;top:0;left:0;width:0;height:0;z-index:2147483647;';
    shadow = host.attachShadow({ mode: 'open' });
    shadow.innerHTML = '<style>' + (root.QFPanelCSS || '') + (root.QFSearchSelect ? root.QFSearchSelect.CSS : '') + '</style>' +
      '<div class="qf-wrap">' +
      '<div class="qf-bubble" data-act="expand" title="打开千川追投批量助手"><span>追投</span><i class="qf-bubble-badge" style="display:none">0</i></div>' +
      '<div class="qf-panel hidden">' +
      '<div class="qf-head"><div class="qf-brand"><div class="qf-logo">追</div><div><b>千川追投批量助手</b><small>按素材ID打勾 · 追投填数 · 素材搜索 · 长期记录</small></div></div>' +
      '<div class="qf-head-btns"><button class="qf-theme-dot" data-act="theme-panel" title="换主题色 / 深浅色"><i></i></button><button class="qf-icon qf-icon-wide" data-act="open-workbench" title="打开完整工作台：账户看板 / 任务记录 / 素材搜索 / 追投队列 / 日志 / 设置 / 数据备份">工作台</button><button class="qf-icon qf-icon-wide" data-act="toggle-ui-mode" title="切换界面密度：老手版隐藏说明性注释、界面更精简；小白版保留注释">老手</button><button class="qf-icon" data-act="minimize" title="收起面板">—</button></div></div>' +
      '<div class="qf-theme-pop" style="display:none"></div>' +
      '<div class="qf-tabs"></div><div class="qf-body"></div><div class="qf-foot"></div>' +
      '<div class="qf-ask-host"></div><div class="qf-toast"></div>' +
      '</div></div>';
    wrap = shadow.querySelector('.qf-wrap');
    toastEl = shadow.querySelector('.qf-toast');
    (document.body || document.documentElement).appendChild(host);

    wrap.addEventListener('click', onClick);
    wrap.addEventListener('change', onChange);
    // 清单搜索框边打字边筛（重绘后按 id 还原焦点和光标）
    wrap.addEventListener('input', function (e) {
      var t = e.target;
      if (!t || !t.getAttribute) return;
      var a = t.getAttribute('data-act');
      if (a === 'combo-kw') { ui.comboKw = t.value; render(); }
      else if (a === 'plan-kw') { ui.planKw = t.value; render(); }
      else if (a === 'ask-input') { if (ui.askFill) ui.askFill.value = String(t.value || ''); }
    });
    document.addEventListener('click', onCalibCapture, true);
    wrap.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && ui.askFill) { e.preventDefault(); ui.askFill = null; render(); return; }
      if (e.key !== 'Enter') return;
      var t = e.target;
      if (!t || !t.id) return;
      if (t.id === 'qf-mat-search') { e.preventDefault(); runSearch(); }
      else if (t.id === 'qf-new-group') { e.preventDefault(); addManualGroup(); }
      else if (t.id === 'qf-rec-kw') { e.preventDefault(); ui.recKw = t.value; render(); }
      else if (t.id === 'qf-ask-input') { e.preventDefault(); askSave(false); }
    });
    initDrag();

    // 主题：深浅“跟随系统”时监听系统切换；点面板外收起色板
    try {
      if (window.matchMedia) {
        mqDark = window.matchMedia('(prefers-color-scheme: dark)');
        var onMq = function () { if (currentTheme().mode === 'auto') applyTheme(); };
        if (mqDark.addEventListener) mqDark.addEventListener('change', onMq);
        else if (mqDark.addListener) mqDark.addListener(onMq);
      }
    } catch (eMq) {}
    try {
      document.addEventListener('click', function (e) {
        if (!ui.themePanel) return;
        var path = (e.composedPath && e.composedPath()) || [];
        if (path.indexOf(wrap) === -1) { ui.themePanel = false; render(); }
      });
    } catch (eDoc) {}

    // 离开页面 / 切到后台前立刻落盘
    window.addEventListener('pagehide', function () { try { if (manualTimer) { clearInterval(manualTimer); manualTimer = null; } if (selTimer) { clearInterval(selTimer); selTimer = null; } manual.active = false; saveNow(); } catch (e) {} });
    document.addEventListener('visibilitychange', function () { if (document.visibilityState === 'hidden') { try { saveNow(); } catch (e) {} } });

    // 跨标签页同步（另一标签页的采集/记录更新）；只接受比本页更新的版本，避免旧快照覆盖内存状态
    try {
      chrome.storage.onChanged.addListener(function (changes, area) {
        if (area !== 'local' || !changes[STORE_KEY]) return;
        var nv = changes[STORE_KEY].newValue;
        if (!nv || nv.rev == null || nv.rev <= lastLocalRev) return;
        lastLocalRev = nv.rev;
        S = normalizeState(nv);
        // 多标签页同时开不同账户时：本页继续以当前页面账户为准，取该账户自己的选中/来源状态
        if (ui.account && ui.account.key && S.activeAccountKey !== ui.account.key) {
          S.activeAccountKey = ui.account.key;
          var snap = S.accountState[ui.account.key] || {};
          S.currentGroupKey = snap.currentGroupKey || '';
          S.selectedPlanIds = Array.isArray(snap.selectedPlanIds) ? snap.selectedPlanIds.slice() : [];
          S.lastInvestPlanId = snap.lastInvestPlanId || '';
        }
        recomputeGroups();
        render();
      });
    } catch (e) {}

    try {
      chrome.runtime.onMessage.addListener(function (msg, sender, sendResponse) {
        if (!msg || !msg.type) return;
        if (msg.type === 'qf:toggle') { ui.minimized = !ui.minimized; render(); sendResponse({ ok: true, minimized: ui.minimized }); }
        else if (msg.type === 'qf:open') { ui.minimized = false; render(); sendResponse({ ok: true }); }
        else if (msg.type === 'qf:capture') { ui.minimized = false; capturePage(); sendResponse({ ok: true }); }
        else if (msg.type === 'qf:status') { sendResponse({ ok: true, minimized: ui.minimized, records: S ? S.order.length : 0, targets: S ? materialTargets().length : 0, logs: S ? S.logs.length : 0 }); }
      });
    } catch (e) {}

    render();
    monStart(); // 流速监控：每 10 秒检查一次，到间隔就只读当前列表页的「消耗」列（不会点任何按钮）
    selStart(); // v1.14.0：停在追投任务列表页时每 1.6 秒只读一次勾选框，新勾选的任务自动进待创建追投队列
  }

  function boot() {
    try {
      // 集成：扩展安装 / 重载后内容脚本可能被再次注入，同一页面只启动一套面板
      if (root.__qfBooted) return;
      root.__qfBooted = true;
    } catch (e) {}
    loadState().then(function () {
      initAccount();
      recomputeGroups();
      mount();
    });
  }

  root.QFPanel = {
    boot: boot,
    // 调试 / 自动化测试用：只读查看当前状态（不暴露任何写操作）
    getState: function () { return S; },
    ui: ui
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})(typeof globalThis !== 'undefined' ? globalThis : this);
