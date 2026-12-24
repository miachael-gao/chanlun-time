/* 六方周期前端公共工具（2026-12-04）
   以 window.SFUI 暴露，三个静态页共用；页面内同名实现可逐步迁移到这里。
   约束：不依赖框架、不发任何请求（除 fetchJSON / loadEngineVersion 显式调用）。 */
(function (global) {
  'use strict';

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
    });
  }
  function num(v) {
    return (typeof v === 'number' && isFinite(v)) ? v : null;
  }
  function fmtPrice(v) {
    var n = num(Number(v));
    return n === null ? '-' : n.toFixed(2);
  }
  /* 2024-08-23 → 24/08/23；非法输入原样返回 */
  function fmtDate(v) {
    if (!v) return '-';
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(v));
    return m ? m[1].slice(2) + '/' + m[2] + '/' + m[3] : String(v);
  }
  function clamp(v, min, max) {
    var n = parseInt(v, 10);
    if (isNaN(n)) n = min;
    return Math.max(min, Math.min(max, n));
  }
  function parse409(body) {
    var d = (body && (body.detail !== undefined ? body.detail : body)) || null;
    var tid = null, running = null;
    if (typeof d === 'string') {
      tid = d;
    } else if (d) {
      if (d.running) {
        running = (typeof d.running === 'string') ? {task_id: d.running} : d.running;
        tid = running.task_id || null;
      } else if (d.task_id) {
        tid = d.task_id;
      }
    }
    return {tid: tid, running: running, detail: d};
  }
  /* 带超时的 JSON 请求；非 2xx 抛 Error 并附带 status */
  function fetchJSON(url, options, timeoutMs) {
    var controller = new AbortController();
    var timer = setTimeout(function () { controller.abort(); }, timeoutMs || 30000);
    var init = options || {};
    init.signal = init.signal || controller.signal;
    return fetch(url, init).then(function (res) {
      var ct = res.headers.get('content-type') || '';
      var parse = ct.indexOf('json') >= 0 ? res.json() : res.text();
      return parse.then(function (body) {
        if (!res.ok) {
          var detail = body && typeof body === 'object' && 'detail' in body ? body.detail : body;
          var err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
          err.status = res.status;
          throw err;
        }
        return body;
      });
    }).finally(function () { clearTimeout(timer); });
  }
  /* 统一读取引擎版本：只认 engine_version（/api/health.version 是包版本，不能用） */
  function loadEngineVersion(pillId) {
    return fetchJSON('/api/screen/ranking-pool/latest', undefined, 10000)
      .then(function (d) {
        var v = d && d.engine_version ? String(d.engine_version).trim() : '';
        var pill = document.getElementById(pillId || 'pillVer');
        if (pill && v) pill.textContent = 'LF6 · ' + v;
        return v || null;
      })
      .catch(function () { return null; });
  }
  function showToast(el, html, ms) {
    if (!el) return;
    el.innerHTML = html;
    el.classList.add('show');
    clearTimeout(el.__sfuiTimer);
    el.__sfuiTimer = setTimeout(function () { el.classList.remove('show'); }, ms || 2600);
  }

  global.SFUI = {
    esc: esc,
    num: num,
    fmtPrice: fmtPrice,
    fmtDate: fmtDate,
    clamp: clamp,
    parse409: parse409,
    fetchJSON: fetchJSON,
    loadEngineVersion: loadEngineVersion,
    showToast: showToast,
  };
})(window);
