/*
 * 千川追投批量助手 - 页面层只读旁路（MAIN world，document_start）
 * 只做一件事：旁听千川页面自己发起的同源 XHR / fetch 响应，把 JSON 留在页面内存里供内容脚本按需读取。
 * 不修改请求、不拦截/回放响应、不主动发任何网络请求、不保存任何数据到磁盘或上传。
 */
(function () {
  'use strict';
  if (window.__qfPageHook) return;
  window.__qfPageHook = true;

  var MAX_ITEMS = 10;
  var MAX_LEN = 1500000;
  var buf = [];

  function keep(url, text) {
    try {
      if (!text || text.length > MAX_LEN) return;
      var u = String(url || '');
      var path = '';
      try {
        var abs = new URL(u, location.href);
        if (abs.host !== location.host) return; // 只旁听同源请求
        path = abs.pathname;                   // 只留路径，不保存查询参数（避免带出敏感参数）
      } catch (e) { path = u.slice(0, 100); }
      if (/\.(js|css|png|jpe?g|gif|webp|svg|woff2?|ico|map)(\?|$)/i.test(path)) return;
      var data = JSON.parse(text);
      if (!data || typeof data !== 'object') return;
      buf.unshift({ url: path, at: Date.now(), data: data });
      if (buf.length > MAX_ITEMS) buf.length = MAX_ITEMS;
    } catch (e) {}
  }

  // XHR
  try {
    var OrigOpen = XMLHttpRequest.prototype.open;
    var OrigSend = XMLHttpRequest.prototype.send;
    XMLHttpRequest.prototype.open = function (method, url) {
      try { this.__qfUrl = url; } catch (e) {}
      return OrigOpen.apply(this, arguments);
    };
    XMLHttpRequest.prototype.send = function () {
      var xhr = this;
      var url = xhr.__qfUrl;
      try {
        xhr.addEventListener('load', function () {
          try {
            if (xhr.status < 200 || xhr.status >= 300) return;
            var rt = xhr.responseType;
            if (rt === 'json') { keep(url, JSON.stringify(xhr.response)); return; }
            if (rt && rt !== 'text') return;
            var ct = (xhr.getResponseHeader && xhr.getResponseHeader('content-type')) || '';
            var txt = xhr.responseText;
            if (!txt) return;
            if (!/json/i.test(ct) && !/^[\s]*[\[{]/.test(txt.slice(0, 60))) return;
            keep(url, txt);
          } catch (e) {}
        });
      } catch (e) {}
      return OrigSend.apply(this, arguments);
    };
  } catch (e) {}

  // fetch
  try {
    var origFetch = window.fetch;
    if (typeof origFetch === 'function') {
      window.fetch = function (input, init) {
        var url = '';
        try { url = typeof input === 'string' ? input : (input && input.url) || ''; } catch (e) {}
        return origFetch.apply(this, arguments).then(function (res) {
          try {
            var ct = (res.headers && res.headers.get && res.headers.get('content-type')) || '';
            if (res && res.ok && /json/i.test(ct)) {
              res.clone().text().then(function (txt) { keep(url, txt); }).catch(function () {});
            }
          } catch (e) {}
          return res;
        });
      };
    }
  } catch (e) {}

  window.addEventListener('message', function (ev) {
    if (!ev || ev.source !== window || !ev.data || ev.data.__qf !== 'api-req') return;
    var reqId = ev.data.id;
    try { window.postMessage({ __qf: 'api-res', id: reqId, items: buf }, '*'); } catch (e) {}
  });
})();
