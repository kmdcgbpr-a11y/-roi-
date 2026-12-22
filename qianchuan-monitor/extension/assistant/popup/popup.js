/* 弹窗：快捷入口 + 状态概览。真正的数据都读写自 chrome.storage.local 里的 qf_state_v1。 */
(function () {
  'use strict';
  var STORE_KEY = 'qf_state_v1';
  var $ = function (id) { return document.getElementById(id); };
  var tab = null, alive = false, state = null;

  function send(msg) {
    return new Promise(function (resolve) {
      if (!tab) return resolve(null);
      try {
        chrome.tabs.sendMessage(tab.id, msg, function (res) {
          if (chrome.runtime.lastError) return resolve(null);
          resolve(res || null);
        });
      } catch (e) { resolve(null); }
    });
  }

  function setStatus(text, bad) {
    var el = $('status');
    el.textContent = text;
    el.classList.toggle('bad', !!bad);
  }

  function renderStats() {
    var s = state || {};
    $('statRecords').textContent = (s.order || []).length;
    var seen = {};
    Object.keys(s.records || {}).forEach(function (id) { ((s.records[id] || {}).materialIds || []).forEach(function (m) { seen[m] = 1; }); });
    $('statMaterials').textContent = Object.keys(seen).length;
    $('statLogs').textContent = (s.logs || []).length;
  }

  function download(filename, text, mime) {
    var blob = new Blob([text], { type: mime });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url; a.download = filename;
    document.body.appendChild(a); a.click();
    setTimeout(function () { document.body.removeChild(a); URL.revokeObjectURL(url); }, 1500);
  }

  function stamp() {
    var d = new Date(), p = function (n) { return n < 10 ? '0' + n : '' + n; };
    return d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '_' + p(d.getHours()) + p(d.getMinutes()) + p(d.getSeconds());
  }

  async function init() {
    try {
      var tabs = await chrome.tabs.query({ active: true, currentWindow: true });
      tab = tabs && tabs[0];
      var stored = await chrome.storage.local.get(STORE_KEY);
      state = stored[STORE_KEY] || null;
      renderStats();
      var res = await send({ type: 'qf:status' });
      alive = !!(res && res.ok);
      if (alive) {
        var host = '';
        try { host = new URL(tab.url).host; } catch (e) {}
        setStatus('已连接到当前页面（' + (host || '本地页面') + '）。' + (res.minimized ? '面板目前是收起状态。' : '面板已展开。'), false);
      } else {
        setStatus('当前标签页不是千川后台页面，或页面还没加载完成。请打开 qianchuan.jinritemai.com 并刷新后再点扩展图标。', true);
        $('btnToggle').disabled = true;
        $('btnCapture').disabled = true;
      }
    } catch (e) {
      setStatus('初始化失败：' + e.message, true);
    }
  }

  $('btnToggle').addEventListener('click', async function () {
    var res = await send({ type: 'qf:toggle' });
    if (res && res.ok) window.close();
  });

  $('btnCapture').addEventListener('click', async function () {
    await send({ type: 'qf:capture' });
    window.close();
  });

  $('btnWorkbench').addEventListener('click', function () {
    try { chrome.tabs.create({ url: chrome.runtime.getURL('assistant/workbench.html') }); window.close(); }
    catch (e) { setStatus('打开工作台失败：' + e.message, true); }
  });

  $('btnExport').addEventListener('click', async function () {
    var stored = await chrome.storage.local.get(STORE_KEY);
    var s = stored[STORE_KEY] || {};
    if (!s.logs || !s.logs.length) { setStatus('还没有操作日志可以导出。', true); return; }
    var csv = (window.QFCore && window.QFCore.logsToCSV) ? window.QFCore.logsToCSV(s.logs) : '';
    if (!csv) { setStatus('日志导出模块未加载。', true); return; }
    download('追投助手日志_' + stamp() + '.csv', csv, 'text/csv;charset=utf-8');
    setStatus('已导出 ' + s.logs.length + ' 条日志。', false);
  });

  init();
})();
