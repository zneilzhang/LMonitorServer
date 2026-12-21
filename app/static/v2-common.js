/* LMonitorServer v2.0 前端公共脚本（原生 JS，零构建，无第三方依赖）。
 * 提供：请求封装、格式化、Toast、弹层、剪贴板/下载、Canvas 折线/柱状/环形图、站点与角色外壳。
 * 与后端契约：错误统一 {detail} 或 {ok:false,code,message}，401 跳登录。
 */
(function () {
  'use strict';

  var LM = window.LM = window.LM || {};
  var $ = LM.$ = function (id) { return document.getElementById(id); };
  var $$ = LM.$$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };
  LM.el = function (tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  };
  LM.esc = function (s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  };

  /* ---------------- 请求 ---------------- */
  var TIMEOUT_MS = 12000;
  LM.api = function (path, opts) {
    opts = opts || {};
    opts.credentials = 'same-origin';
    var ctrl = null, timer = null;
    if (typeof AbortController === 'function') {
      ctrl = new AbortController();
      opts.signal = ctrl.signal;
      timer = setTimeout(function () { ctrl.abort(); }, opts.timeout || TIMEOUT_MS);
    }
    function done() { if (timer) clearTimeout(timer); }
    return fetch(path, opts).then(function (r) {
      done();
      if (r.status === 401) {
        location.replace('/login');
        var ae = new Error('登录已失效');
        ae.auth = true;
        throw ae;
      }
      return r.text().then(function (t) {
        var data = {};
        try { data = t ? JSON.parse(t) : {}; } catch (e) { data = {}; }
        if (!r.ok) {
          var msg = '请求失败（HTTP ' + r.status + '）';
          if (data && typeof data.detail === 'string' && data.detail) msg = data.detail;
          else if (data && typeof data.message === 'string' && data.message) msg = data.message;
          else if (data && typeof data.error === 'string' && data.error) msg = data.error;
          var err = new Error(msg);
          err.status = r.status;
          err.code = (data && (data.code || data.error_code)) || '';
          err.data = data;
          throw err;
        }
        return data;
      });
    }, function () {
      done();
      var ne = new Error('网络异常，接口暂不可达');
      ne.network = true;
      throw ne;
    });
  };

  /* ---------------- 格式化 ---------------- */
  function pad2(n) { return n < 10 ? '0' + n : '' + n; }
  LM.pad2 = pad2;
  LM.now = function () { return Math.floor(Date.now() / 1000); };
  LM.fmtTime = function (ts) {
    if (!ts) return '—';
    var d = new Date(ts * 1000);
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  };
  LM.fmtShort = function (ts) {
    if (!ts) return '—';
    var d = new Date(ts * 1000);
    return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  };
  LM.fmtClock = function (ts) {
    if (!ts) return '—';
    var d = new Date(ts * 1000);
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  };
  LM.fmtPct = function (v, digits) {
    if (v == null || v === '' || !isFinite(v)) return '—';
    return Number(v).toFixed(digits == null ? 1 : digits) + '%';
  };
  LM.fmtKB = function (v) {
    if (v == null || !isFinite(v)) return '—';
    v = Math.max(0, Number(v));
    if (v >= 1048576) return (v / 1048576).toFixed(2) + ' GB';
    if (v >= 1024) return (v / 1024).toFixed(1) + ' MB';
    return Math.round(v) + ' KB';
  };
  LM.fmtNet = function (v) {
    if (v == null || !isFinite(v)) return '—';
    v = Math.max(0, Number(v));
    if (v >= 1048576) return (v / 1048576).toFixed(2) + ' GB/s';
    if (v >= 1024) return (v / 1024).toFixed(1) + ' MB/s';
    if (v >= 1) return v.toFixed(1) + ' KB/s';
    return '0 KB/s';
  };
  LM.fmtNetShort = function (v) {
    if (v == null || !isFinite(v)) return '—';
    v = Math.max(0, Number(v));
    if (v >= 1048576) return (v / 1048576).toFixed(2) + 'G/s';
    if (v >= 1024) return (v / 1024).toFixed(1) + 'M/s';
    if (v >= 100) return Math.round(v) + 'K/s';
    if (v > 0) return v.toFixed(1) + 'K/s';
    return '0K/s';
  };
  LM.fmtDur = function (sec) {
    if (sec == null || !isFinite(sec)) return '—';
    sec = Math.max(0, Math.floor(Number(sec)));
    var d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600);
    var m = Math.floor((sec % 3600) / 60);
    if (d > 0) return d + ' 天 ' + h + ' 时';
    if (h > 0) return h + ' 时 ' + m + ' 分';
    if (m > 0) return m + ' 分';
    return sec + ' 秒';
  };
  LM.fmtBytes = function (n) {
    if (n == null || !isFinite(n)) return '—';
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + ' GB';
    if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
    if (n >= 1024) return (n / 1024).toFixed(0) + ' KB';
    return n + ' B';
  };
  LM.relTime = function (ts) {
    if (!ts) return '从未';
    var diff = LM.now() - ts;
    if (diff < 0) diff = 0;
    if (diff < 60) return diff + ' 秒前';
    if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    return Math.floor(diff / 86400) + ' 天前';
  };
  LM.hoursAgo = function (ts) {
    if (!ts) return null;
    return Math.max(0, Math.round((LM.now() - ts) / 3600 * 10) / 10);
  };
  LM.pad4 = function (n) { return ('0000' + n).slice(-4); };
  LM.num = function (v) { // null/''/NaN → null，避免假 0
    if (v == null || v === '') return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  };

  /* ---------------- Toast ---------------- */
  var toastTimer = null;
  LM.toast = function (msg, type) {
    var t = $('toast');
    if (!t) {
      t = LM.el('div'); t.id = 'toast'; t.hidden = true; document.body.appendChild(t);
    }
    t.textContent = msg;
    t.className = type || '';
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.hidden = true; }, 2800);
  };

  /* ---------------- 弹层 ---------------- */
  LM.openMask = function (id) {
    var m = typeof id === 'string' ? $(id) : id;
    if (m) m.hidden = false;
  };
  LM.closeMask = function (id) {
    var m = typeof id === 'string' ? $(id) : id;
    if (m) m.hidden = true;
  };
  LM.bindMaskClose = function () {
    $$('.mask').forEach(function (mask) {
      if (mask.dataset.static === '1') return;
      mask.addEventListener('click', function (e) {
        if (e.target === mask) mask.hidden = true;
      });
    });
    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      var open = $$('.mask').filter(function (m) { return !m.hidden; });
      if (open.length) open[open.length - 1].hidden = true;
    });
  };

  /* ---------------- 剪贴板 / 下载 ---------------- */
  LM.copy = function (text, okMsg) {
    function fallback() {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); } catch (e) { /* ignore */ }
      ta.remove();
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        LM.toast(okMsg || '已复制到剪贴板', 'ok');
      }, function () { fallback(); LM.toast(okMsg || '已复制到剪贴板', 'ok'); });
    } else {
      fallback();
      LM.toast(okMsg || '已复制到剪贴板', 'ok');
    }
  };
  LM.downloadBlob = function (blob, filename) {
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename || 'download.bin';
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 800);
  };
  LM.downloadText = function (filename, text, mime) {
    LM.downloadBlob(new Blob([text], { type: mime || 'text/plain;charset=utf-8' }), filename);
  };

  /* ---------------- Canvas ---------------- */
  function setupCanvas(canvas) {
    var dpr = window.devicePixelRatio || 1;
    var rect = canvas.getBoundingClientRect();
    var w = Math.max(20, Math.round(rect.width));
    var h = Math.max(20, Math.round(rect.height));
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    var ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx: ctx, w: w, h: h };
  }
  LM.setupCanvas = setupCanvas;

  function hexA(hex, a) {
    var h = String(hex || '#4f9cf9').replace('#', '');
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    var r = parseInt(h.slice(0, 2), 16), g = parseInt(h.slice(2, 4), 16), b = parseInt(h.slice(4, 6), 16);
    return 'rgba(' + r + ',' + g + ',' + b + ',' + a + ')';
  }
  LM.hexA = hexA;

  function getTip() {
    var tip = $('chartTip');
    if (!tip) {
      tip = LM.el('div');
      tip.id = 'chartTip';
      tip.hidden = true;
      document.body.appendChild(tip);
    }
    return tip;
  }
  function hideTip() {
    var tip = $('chartTip');
    if (tip) tip.hidden = true;
  }

  /* 折线图：series=[{name,data,color,width,fill}]；labels 与 data 等长；空值断线不插值。 */
  LM.lineChart = function (canvas, opts) {
    if (!canvas) return;
    opts = opts || {};
    var series = (opts.series || []).filter(function (s) { return s && s.data && s.data.length; });
    var n = 0;
    series.forEach(function (s) { n = Math.max(n, s.data.length); });
    if (!n) {
      var b = setupCanvas(canvas);
      b.ctx.fillStyle = '#6f86a4';
      b.ctx.font = '10px -apple-system, sans-serif';
      b.ctx.textAlign = 'center';
      b.ctx.fillText(opts.emptyText || '暂无数据', b.w / 2, b.h / 2);
      return;
    }
    var pad = { l: opts.padLeft == null ? 30 : opts.padLeft, r: 8, t: 8, b: 17 };
    var values = [];
    series.forEach(function (s) {
      s.data.forEach(function (v) { if (v != null && isFinite(v)) values.push(Number(v)); });
    });
    if (!values.length) {
      var b2 = setupCanvas(canvas);
      b2.ctx.fillStyle = '#6f86a4';
      b2.ctx.font = '10px -apple-system, sans-serif';
      b2.ctx.textAlign = 'center';
      b2.ctx.fillText(opts.emptyText || '暂无数据', b2.w / 2, b2.h / 2);
      return;
    }
    var min = opts.min, max = opts.max;
    if (min == null) min = Math.min.apply(null, values);
    if (max == null) max = Math.max.apply(null, values);
    if (min === max) { min = Math.max(0, min - 1); max = max + 1; }
    if (opts.autoPad !== false && opts.min == null) {
      var span = max - min;
      min = Math.max(0, min - span * 0.12);
      max = max + span * 0.12;
    }
    var labels = opts.labels || [];

    function render(hoverIdx) {
      var base = setupCanvas(canvas);
      var ctx = base.ctx, w = base.w, h = base.h;
      var pw = Math.max(1, w - pad.l - pad.r);
      var ph = Math.max(1, h - pad.t - pad.b);
      function xAt(i) { return pad.l + (n <= 1 ? pw / 2 : (pw * i) / (n - 1)); }
      function yAt(v) { return pad.t + ph - ((v - min) / (max - min)) * ph; }

      ctx.strokeStyle = 'rgba(255,255,255,.07)';
      ctx.lineWidth = 1;
      ctx.fillStyle = '#6f86a4';
      ctx.font = '8.5px ' + getComputedStyle(document.body).fontFamily;
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      var ticks = opts.yTicks || 3;
      for (var t = 0; t <= ticks; t++) {
        var val = min + ((max - min) * t) / ticks;
        var y = yAt(val);
        ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
        var txt = opts.yFmt ? opts.yFmt(val) : (Math.abs(val) >= 100 ? Math.round(val) : val.toFixed(1));
        ctx.fillText(txt, pad.l - 4, y);
      }
      ctx.strokeStyle = 'rgba(255,255,255,.035)';
      var xTicks = opts.xTicks || 5;
      var seen = {};
      for (var x = 0; x < xTicks; x++) {
        var idx = Math.round((n - 1) * x / Math.max(1, xTicks - 1));
        if (seen[idx]) continue;
        seen[idx] = 1;
        var xx = xAt(idx);
        ctx.beginPath(); ctx.moveTo(xx, pad.t); ctx.lineTo(xx, h - pad.b); ctx.stroke();
        if (labels[idx] != null) {
          ctx.fillStyle = '#6f86a4';
          ctx.textAlign = idx === 0 ? 'left' : (idx === n - 1 ? 'right' : 'center');
          ctx.textBaseline = 'top';
          ctx.fillText(labels[idx], xx, h - pad.b + 4);
        }
      }

      series.forEach(function (s, si) {
        var data = s.data;
        if (opts.fill !== false && s.fill !== false && si === 0) {
          var grad = ctx.createLinearGradient(0, pad.t, 0, h - pad.b);
          grad.addColorStop(0, hexA(s.color, 0.25));
          grad.addColorStop(1, hexA(s.color, 0));
          ctx.beginPath();
          var started = false;
          for (var i = 0; i < data.length; i++) {
            if (data[i] == null) continue;
            var px = xAt(i), py = yAt(data[i]);
            if (!started) { ctx.moveTo(px, py); started = true; }
            else ctx.lineTo(px, py);
          }
          if (started) {
            ctx.lineTo(xAt(data.length - 1), h - pad.b);
            ctx.lineTo(xAt(0), h - pad.b);
            ctx.closePath();
            ctx.fillStyle = grad;
            ctx.fill();
          }
        }
        ctx.beginPath();
        ctx.strokeStyle = s.color;
        ctx.lineWidth = s.width || 1.6;
        ctx.lineJoin = 'round';
        ctx.shadowColor = hexA(s.color, 0.55);
        ctx.shadowBlur = 4;
        var started2 = false;
        for (var j = 0; j < data.length; j++) {
          if (data[j] == null) { started2 = false; continue; }
          var px2 = xAt(j), py2 = yAt(data[j]);
          if (!started2) { ctx.moveTo(px2, py2); started2 = true; }
          else ctx.lineTo(px2, py2);
        }
        ctx.stroke();
        ctx.shadowBlur = 0;

        var last = -1;
        for (var k = data.length - 1; k >= 0; k--) { if (data[k] != null) { last = k; break; } }
        if (last >= 0 && opts.showLast !== false) {
          ctx.beginPath();
          ctx.arc(xAt(last), yAt(data[last]), 2.2, 0, Math.PI * 2);
          ctx.fillStyle = s.color;
          ctx.fill();
          ctx.beginPath();
          ctx.arc(xAt(last), yAt(data[last]), 4.2, 0, Math.PI * 2);
          ctx.strokeStyle = hexA(s.color, 0.35);
          ctx.lineWidth = 1;
          ctx.stroke();
        }
      });

      if (hoverIdx != null && hoverIdx >= 0 && hoverIdx < n) {
        var hx = xAt(hoverIdx);
        ctx.beginPath();
        ctx.strokeStyle = 'rgba(255,255,255,.28)';
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.moveTo(hx, pad.t); ctx.lineTo(hx, h - pad.b); ctx.stroke();
        ctx.setLineDash([]);
        series.forEach(function (s) {
          var v = s.data[hoverIdx];
          if (v == null) return;
          ctx.beginPath();
          ctx.arc(hx, yAt(v), 2.4, 0, Math.PI * 2);
          ctx.fillStyle = s.color; ctx.fill();
        });
      }
      canvas._lmBounds = { pad: pad, w: w, h: h, n: n, xAt: xAt };
    }

    canvas._lmRender = render;
    render(null);

    if (!canvas._lmBound) {
      canvas._lmBound = true;
      canvas.addEventListener('mousemove', function (e) {
        var b = canvas._lmBounds;
        if (!b) return;
        var rect = canvas.getBoundingClientRect();
        var mx = e.clientX - rect.left;
        if (mx < b.pad.l - 2 || mx > b.w - b.pad.r + 2) { canvas._lmRender(null); hideTip(); return; }
        var ratio = (mx - b.pad.l) / Math.max(1, b.w - b.pad.l - b.pad.r);
        var idx = Math.round(ratio * (b.n - 1));
        idx = Math.max(0, Math.min(b.n - 1, idx));
        canvas._lmRender(idx);
        var tip = getTip();
        var html = '<b>' + LM.esc((opts.labels && opts.labels[idx]) || ('#' + (idx + 1))) + '</b>';
        series.forEach(function (s) {
          var v = s.data[idx];
          html += '<div class="tiprow"><i style="background:' + s.color + '"></i>' +
            LM.esc(s.name) + ' <b>' + (v == null ? '—' : (opts.valueFmt ? opts.valueFmt(v) : v)) + '</b></div>';
        });
        tip.innerHTML = html;
        tip.hidden = false;
        var tr = tip.getBoundingClientRect();
        var left = rect.left + b.xAt(idx) + 12;
        var top = rect.top + 8;
        if (left + tr.width > window.innerWidth - 8) left = rect.left + b.xAt(idx) - tr.width - 12;
        tip.style.left = Math.max(6, left) + 'px';
        tip.style.top = Math.max(6, top) + 'px';
      });
      canvas.addEventListener('mouseleave', function () {
        if (canvas._lmRender) canvas._lmRender(null);
        hideTip();
      });
    }
  };

  /* 柱状图 */
  LM.barChart = function (canvas, opts) {
    if (!canvas) return;
    opts = opts || {};
    var base = setupCanvas(canvas);
    var ctx = base.ctx, w = base.w, h = base.h;
    var values = opts.values || [];
    var labels = opts.labels || [];
    if (!values.length) {
      ctx.fillStyle = '#6f86a4';
      ctx.font = '10px -apple-system, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(opts.emptyText || '暂无数据', w / 2, h / 2);
      return;
    }
    var pad = { l: opts.padLeft == null ? 30 : opts.padLeft, r: 8, t: 8, b: 17 };
    var pw = Math.max(1, w - pad.l - pad.r), ph = Math.max(1, h - pad.t - pad.b);
    var max = opts.max == null ? Math.max.apply(null, values) * 1.15 : opts.max;
    if (max <= 0) max = 1;
    ctx.strokeStyle = 'rgba(255,255,255,.07)';
    ctx.fillStyle = '#6f86a4';
    ctx.font = '8.5px ' + getComputedStyle(document.body).fontFamily;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    var ticks = opts.yTicks || 3;
    for (var t = 0; t <= ticks; t++) {
      var val = (max * t) / ticks;
      var y = pad.t + ph - (val / max) * ph;
      ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
      ctx.fillText(opts.yFmt ? opts.yFmt(val) : Math.round(val), pad.l - 4, y);
    }
    var step = pw / values.length;
    var bw = Math.max(3, Math.min(opts.barMax || 18, step * 0.55));
    values.forEach(function (v, i) {
      var bh = Math.max(1, (Math.max(0, v) / max) * ph);
      var x = pad.l + step * i + (step - bw) / 2;
      var y = pad.t + ph - bh;
      var color = '#4f9cf9';
      if (opts.colors) {
        if (typeof opts.colors === 'function') color = opts.colors(v, i);
        else if (Array.isArray(opts.colors)) color = opts.colors[i % opts.colors.length];
        else color = opts.colors;
      }
      var grad = ctx.createLinearGradient(0, y, 0, pad.t + ph);
      grad.addColorStop(0, color);
      grad.addColorStop(1, hexA(color, 0.38));
      ctx.fillStyle = grad;
      ctx.beginPath();
      if (ctx.roundRect) { ctx.roundRect(x, y, bw, bh, [2, 2, 0, 0]); ctx.fill(); }
      else { ctx.fillRect(x, y, bw, bh); }
      if (opts.showValues && values.length <= 16) {
        ctx.fillStyle = '#9db4d3';
        ctx.font = '8px ' + getComputedStyle(document.body).fontFamily;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'bottom';
        ctx.fillText(Math.round(v), x + bw / 2, y - 2);
      }
      if (labels[i] != null && labels[i] !== '') {
        ctx.fillStyle = '#6f86a4';
        ctx.font = '8.5px ' + getComputedStyle(document.body).fontFamily;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'top';
        ctx.fillText(labels[i], x + bw / 2, h - pad.b + 4);
      }
    });
  };

  /* 环形图 */
  LM.donut = function (canvas, opts) {
    if (!canvas) return;
    opts = opts || {};
    var base = setupCanvas(canvas);
    var ctx = base.ctx, w = base.w, h = base.h;
    var cx = w / 2, cy = h / 2;
    var r = Math.min(w, h) / 2 - 9;
    var lw = opts.lineWidth || 10;
    var segs = opts.segments || [];
    var total = segs.reduce(function (a, s) { return a + (s.value || 0); }, 0);
    ctx.lineWidth = lw;
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.strokeStyle = 'rgba(255,255,255,.07)';
    ctx.stroke();
    if (!total) {
      ctx.fillStyle = '#6f86a4';
      ctx.font = '10px -apple-system, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('暂无数据', cx, cy);
      return;
    }
    var start = -Math.PI / 2;
    segs.forEach(function (s) {
      if (!s.value) return;
      var ang = (s.value / total) * Math.PI * 2;
      ctx.beginPath();
      ctx.arc(cx, cy, r, start, start + ang - 0.02);
      ctx.strokeStyle = s.color;
      ctx.lineCap = 'butt';
      ctx.stroke();
      start += ang;
    });
    if (opts.center != null) {
      ctx.fillStyle = opts.centerColor || '#38dbe8';
      ctx.font = '600 16px ' + getComputedStyle(document.body).fontFamily;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(opts.center, cx, cy - 4);
      if (opts.sub) {
        ctx.fillStyle = '#8fa6c4';
        ctx.font = '9px ' + getComputedStyle(document.body).fontFamily;
        ctx.fillText(opts.sub, cx, cy + 12);
      }
    }
  };

  LM.onResize = function (fn) {
    var timer = null;
    window.addEventListener('resize', function () {
      clearTimeout(timer);
      timer = setTimeout(fn, 120);
    });
  };

  /* ---------------- 站点 / 角色外壳 ---------------- */
  var site = LM.site = { mode: 'standalone', role: 'admin', username: '', loaded: false };
  var NAV = [
    { href: '/', label: '实时看板', key: 'dashboard' },
    { href: '/overview', label: '状态总览', key: 'overview' },
    { href: '/ferry/pack', label: '打包配置', key: 'pack', only: 'external' },
    { href: '/ferry/import', label: '数据导入', key: 'import', only: 'internal' },
    { href: '/ops/probe', label: '探针管理', key: 'probe' },
    { href: '/ops/audit', label: '操作审计', key: 'audit' }
  ];

  LM.isAdmin = function () { return site.role !== 'viewer'; };
  LM.adminReason = function () { return LM.isAdmin() ? '' : '只读账号不可执行该操作'; };
  LM.siteLabel = function () {
    if (site.mode === 'external') return '外网';
    if (site.mode === 'internal') return '内网';
    return '单机';
  };

  /* 解析站点模式与角色：先取 /api/auth/me（所有角色可读，含 site_mode）；
   * /api/ferry/config 需要 admin，只读账号不再请求，避免每个页面产生 403 噪声与"未知"态。 */
  LM.initShell = function (active) {
    return LM.api('/api/auth/me').then(function (me) {
      me = me || {};
      site.role = (me.role === 'viewer' || me.role === 'admin') ? me.role : 'admin';
      site.username = me.username || '';
      var mode = me.site_mode || '';
      if (mode !== 'external' && mode !== 'internal' && mode !== 'standalone') mode = 'standalone';
      site.mode = mode;
      site.loaded = true;
      if (!LM.isAdmin()) {
        site.keyName = '';
        renderNav(active);
        return site;
      }
      return LM.api('/api/ferry/config').catch(function () { return null; }).then(function (cfg) {
        cfg = cfg || {};
        var cfgSite = cfg.site || cfg.site_info || {};
        site.keyName = cfg.site_key || cfgSite.site_key || cfg.site_name || cfgSite.site_name || '';
        renderNav(active);
        return site;
      });
    }).catch(function () {
      site.loaded = true;
      renderNav(active);
      return site;
    });
  };

  function renderNav(active) {
    var bar = document.querySelector('.bar');
    if (!bar) return;
    var holder = bar.querySelector('.navlinks');
    if (!holder) {
      holder = LM.el('span', 'navlinks');
      holder.style.cssText = 'display:inline-flex;align-items:center;gap:6px;flex-wrap:nowrap';
      var anchor = bar.querySelector('.sp') || bar.lastChild;
      bar.insertBefore(holder, anchor);
    }
    holder.innerHTML = '';
    NAV.forEach(function (n) {
      if (n.only && site.mode !== n.only) return;
      var a = document.createElement('a');
      a.href = n.href;
      a.textContent = n.label;
      if (n.key === active) a.className = 'active';
      holder.appendChild(a);
    });
    var who = bar.querySelector('.who');
    if (!who) {
      who = LM.el('span', 'who faint');
      who.style.cssText = 'font-size:10px;margin:0 4px';
      var sp = bar.querySelector('.sp');
      if (sp) bar.insertBefore(who, sp);
    }
    who.textContent = site.username ? (site.username + (site.role === 'viewer' ? '（只读）' : '')) : '';
    var tag = bar.querySelector('.sitetag');
    if (tag) {
      tag.textContent = LM.siteLabel() + (site.keyName ? ' · ' + site.keyName : '');
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    LM.bindMaskClose();
  });
})();
