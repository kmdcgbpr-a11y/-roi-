/*
 * 千川追投助手 · 页面执行桥（合并在监控扩展内，不再带任何自己的界面）
 * 只做一件事：接收后台转来的指令（来自桌面软件「🛠 追投助手」），调用同事写的页面适配层 QFDom / 逻辑层 QFCore，
 * 把结果以 JSON 返回给软件。所有勾选 / 追投 / 填数都由软件里用户点击触发；绝不点提交 / 下一步 / 发布。
 */
(function () {
  'use strict';
  var root = typeof globalThis !== 'undefined' ? globalThis : this;
  if (root.__qfBridgeReady) return;
  root.__qfBridgeReady = true;
  // v1.13.0：旧版助手的悬浮面板宿主若还残留在页面上（扩展刚升级 / 重载），清掉它（界面已全部搬到软件内）
  try { var oldHost = document.getElementById('qf-helper-host'); if (oldHost && oldHost.parentNode) oldHost.parentNode.removeChild(oldHost); } catch (e) {}

  function D() { return root.QFDom; }
  function C() { return root.QFCore; }
  var ACC_NOISE = { '任务名称': 1, '计划名称': 1, '素材': 1, '素材名称': 1, '状态': 1, '操作': 1, '账户': 1, '计划ID': 1, '任务ID': 1, '调控状态': 1, '投放管理': 1, '追投方式': 1 };
  function accInfo() {
    try {
      var a = D().detectAccount() || {};
      var nm = String(a.name || '').replace(/\s+/g, ' ').trim();
      // v1.15.0：列表页表头（如「任务名称」）可能被误当成店铺名，当作噪声丢弃，由软件按页面上报的户ID对应回主页直播间名称
      if (ACC_NOISE[nm] || /^(任务名称|计划名称|素材|素材名称|状态|操作|账户|计划ID|任务ID)$/.test(nm)) nm = '';
      return { name: nm, id: String(a.id || ''), key: String(a.key || a.id || a.name || '') };
    } catch (e) { return { name: '', id: '', key: '' }; }
  }
  function pageMeta(extra) {
    var o = { url: String(location.href || '').slice(0, 400), title: String(document.title || '').slice(0, 80) };
    if (extra) for (var k in extra) o[k] = extra[k];
    return o;
  }
  function stripScan(r) {
    if (!r || typeof r !== 'object') return r;
    var out = {};
    for (var k in r) { if (k === 'matCells') continue; out[k] = r[k]; }
    return out;
  }

  var handlers = {
    'ping': function () {
      return { ok: true, bridge: true, ver: (chrome.runtime.getManifest && chrome.runtime.getManifest().version) || '' };
    },
    // 只读：采集当前页（追投任务 / 追投计划 / 调控计划列表）→ 记录 + 表头 + 账户
    'scanPage': function (args) {
      args = args || {};
      var r = D().scanPage(args.settings || {});
      var out = stripScan(r) || { ok: false, error: '页面没有响应' };
      out.account = accInfo();
      out.page = pageMeta();
      return out;
    },
    // 只读 + 读素材ID：采集当前页 → 先读接口只读旁路快速补素材ID → 仍缺的行才逐行悬停素材列读浮层
    'scanWithMaterials': async function (args) {
      args = args || {};
      var r = D().scanPage(args.settings || {});
      var out = stripScan(r) || { ok: false, error: '页面没有响应' };
      out.account = accInfo();
      out.page = pageMeta();
      out.materials = [];
      if (!r || !r.ok) return out;
      var targets = (Array.isArray(args.targets) ? args.targets : []).filter(function (p) { return p && p.id; });
      // v1.16.0：一键扫描没有预先的目标清单时，自动对当前页扫描到的全部计划读取素材（含计划内详细素材）
      if (!targets.length && args.all === true) {
        targets = (r.records || []).map(function (rec) { return { id: rec.id, planId: rec.planId || '', name: rec.name || '', materialCount: rec.materialCount || 0 }; });
      }
      if (!targets.length) return out;
      var wantDetail = args.detail === true;   // 手动一键扫描：即使接口旁路已给 ID，也悬停素材列读取素材明细（名称 / 列表）
      // ① 接口只读旁路（快，一般几十毫秒）：旁听到的「任务 + 素材ID」直接补全
      var nk = function (s) { return String(s == null ? '' : s).replace(/\s+/g, ' ').trim().toLowerCase(); };
      try {
        var api = await D().fetchApiHints(args.apiMs || 120);
        var hints = (api && api.tasks) || [];
        (r.records || []).forEach(function (rec) {
          var have = (rec.materialIds || []).length, exp = rec.materialCount || 0;
          if (have && (!exp || have >= exp)) return;
          var hint = null;
          for (var hi = 0; hi < hints.length; hi++) {
            var h = hints[hi];
            if (h.taskId && (String(h.taskId) === String(rec.planId || '') || String(h.taskId) === String(rec.id || ''))) { hint = h; break; }
            if (h.name && rec.name && nk(h.name) === nk(rec.name)) { hint = h; break; }
          }
          if (hint && (hint.materialIds || []).length > have) {
            rec.materialIds = hint.materialIds.slice();
            rec.materialItems = hint.materialIds.map(function (id) { return { id: String(id), name: '' }; });
            rec.materialsSource = 'api';
            if (!rec.materialCount) rec.materialCount = hint.materialIds.length;
          }
        });
        out.apiHints = { captured: (api && api.captured) || 0, hints: hints.length };
      } catch (e) {}
      var recById = {};
      (r.records || []).forEach(function (x) { recById[String(x.id)] = x; });
      var plans = [];
      targets.forEach(function (p) {
        var rec = recById[String(p.id)];
        var have = rec ? (rec.materialIds || []).length : 0;
        var exp = rec ? (rec.materialCount || 0) : 0;
        // detail=true 时，接口旁路只有 ID 没有素材明细名称 → 仍悬停素材列读浮层（得到 items 名称/列表）
        if (have && (!exp || have >= exp) && !wantDetail) {
          var apiItems = (rec.materialItems && rec.materialItems.length ? rec.materialItems : rec.materialIds.map(function (id) { return { id: String(id), name: '' }; }));
          out.materials.push({ id: String(p.id), planId: String(p.planId || ''), name: String(p.name || ''),
                               ok: true, ids: rec.materialIds.slice(), items: apiItems, error: '', source: 'api' });
        } else {
          plans.push(p);
        }
      });
      // ② 仍缺的才逐行悬停素材列（超时默认 1400ms，原来 3200ms 太久）；只会在页面已打开时读取，不点任何按钮
      if (!plans.length || !r.matCells) return out;
      var results = [];
      try {
        results = await D().readPageMaterials(plans, r.matCells, { timeout: args.timeout || 1400 });
      } catch (e) { results = []; }
      (results || []).forEach(function (x) {
        var its = [];
        try { its = (x.items || []).filter(function (it) { return it && it.id; }).map(function (it) { return { id: String(it.id), name: String(it.name || '').slice(0, 120) }; }); } catch (e) { its = []; }
        out.materials.push({
          id: String(x.id || ''), planId: String(x.planId || ''), name: String(x.name || ''),
          ok: !!x.ok, ids: Array.isArray(x.ids) ? x.ids : [], items: its,
          error: String(x.error || '').slice(0, 120), source: 'hover'
        });
      });
      return out;
    },
    // 只读：按监控需要的列读当前列表页（消耗 / 展示 / 点击 / 预算 / 出价 / ROI / 状态 / 创建时间 …）
    'monitorSample': function (args) {
      args = args || {};
      var r = D().scanPage(args.settings || {});
      if (!r || !r.ok) return { ok: false, error: (r && r.error) || '当前页面没有识别到可监控的列表', headers: (r && r.headers) || [], page: pageMeta(), account: accInfo() };
      var read = C().monitorReadings(r.records, r.headers);
      return {
        ok: true, headers: r.headers, col: read.col, rows: read.rows,
        account: accInfo(), page: pageMeta()
      };
    },
    // 只读：扫当前追投任务列表页每一行的勾选状态（不含点击）
    'scanCheckedPlans': function (args) {
      args = args || {};
      var r = D().scanCheckedPlans(args.settings || {});
      r.account = accInfo();
      r.page = pageMeta();
      return r;
    },
    // 页面操作：在素材列表 / 素材选择页按素材ID逐个勾选（可选同时取消非目标已勾选）；不点提交
    'checkMaterials': async function (args) {
      args = args || {};
      var audit = await D().checkMaterials(args.targetIds || [], !!args.dryRun, { uncheckExtra: args.uncheckExtra !== false });
      audit.page = pageMeta();
      return audit;
    },
    // 页面操作：先按素材ID勾选素材，再点页面「追投」并在弹窗里填预算 / ROI / 出价 / 时长 / 任务名（绝不点提交）
    'invest': async function (args) {
      args = args || {};
      var audit = null;
      if (Array.isArray(args.targetIds) && args.targetIds.length) {
        audit = await D().checkMaterials(args.targetIds, false, { uncheckExtra: args.uncheckExtra !== false });
        var failed = (audit.clickFailed || []).length, missing = (audit.missingOnPage || []).length, unfailed = (audit.uncheckFailed || []).length;
        if (failed || missing || unfailed) {
          return {
            audit: audit, res: null, aborted: 'check-before-invest',
            reason: '素材勾选未全部生效（点了没生效 ' + failed + ' 个 / 没找到 ' + missing + ' 个 / 取消非目标未生效 ' + unfailed + ' 个），已停在当前页，没有点「追投」'
          };
        }
      }
      var res = await D().autoInvestAndFill({
        mode: args.mode === 'volume' ? 'volume' : 'cost',
        optimize: args.optimize || 'roi',
        values: args.values || {},
        calib: args.calib || null,
        submit: !!args.submit   // v1.16.0：重建计划时=true（自动提交创建新计划）；旧追投队列不传，绝不点提交
      });
      return { audit: audit, res: res };
    },
    // v1.16.0：在追投任务列表页暂停指定计划（按计划名 / 计划ID 找行内“暂停”按钮或开关，找不到就回报失败，不误点）
    'pausePlans': async function (args) {
      args = args || {};
      var res = await D().pausePlans(args.targets || []);
      res.page = pageMeta();
      return res;
    },
    'pageInfo': function () {
      var p = {};
      try { p = D().pageInfo() || {}; } catch (e) {}
      p.account = accInfo();
      p.page = pageMeta();
      return p;
    }
  };

  chrome.runtime.onMessage.addListener(function (msg, sender, sendResponse) {
    if (!msg || msg.type !== 'qf_run' || !msg.fn) return;
    var h = handlers[msg.fn];
    if (!h) { sendResponse({ ok: false, error: 'unknown fn: ' + msg.fn }); return; }
    var run = function () { return h(msg.args || {}); };
    Promise.resolve().then(run).then(function (result) {
      sendResponse({ ok: true, result: result });
    }, function (err) {
      sendResponse({ ok: false, error: String((err && err.message) || err).slice(0, 300) });
    });
    return true;
  });
})();
