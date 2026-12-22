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
  function accInfo() {
    try {
      var a = D().detectAccount() || {};
      return { name: String(a.name || ''), id: String(a.id || ''), key: String(a.key || a.id || a.name || '') };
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
    // 只读 + 逐行悬停素材列读素材浮层：采集当前页并把指定行的素材ID读出来
    'scanWithMaterials': async function (args) {
      args = args || {};
      var r = D().scanPage(args.settings || {});
      var out = stripScan(r) || { ok: false, error: '页面没有响应' };
      out.account = accInfo();
      out.page = pageMeta();
      out.materials = [];
      if (!r || !r.ok) return out;
      var plans = (Array.isArray(args.targets) ? args.targets : []).filter(function (p) { return p && p.id; });
      if (!plans.length || !r.matCells) return out;
      var results = [];
      try {
        results = await D().readPageMaterials(plans, r.matCells, { timeout: args.timeout || 3200 });
      } catch (e) { results = []; }
      out.materials = (results || []).map(function (x) {
        return {
          id: String(x.id || ''), planId: String(x.planId || ''), name: String(x.name || ''),
          ok: !!x.ok, ids: Array.isArray(x.ids) ? x.ids : [],
          error: String(x.error || '').slice(0, 120)
        };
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
        calib: args.calib || null
      });
      return { audit: audit, res: res };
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
