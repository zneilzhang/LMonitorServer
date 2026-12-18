/* LMonitorServer 历史查询（M4）。
 * 契约见 docs/architecture.md 4.7（冻结）：
 *   GET /api/history/{id}?metric=cpu|mem|rx|tx|hb&from=&to=  → {unit,source,from,to,bucket,points}
 *   GET /api/history/{id}/procs?ts=                          → {ts,procs[]}（ts 可能为 null）
 *   GET /api/jobs/status                                     → {jobs:[{name,last_run,last_ok,last_error,runs}]}
 *   GET /api/servers?page=1&page_size=100                    → 填充服务器下拉
 * 零构建、无第三方库，纯 Canvas 2D 自绘折线/柱状与悬停读数。
 * 接口不可用/无数据时给出可重试提示，不白屏；401 统一跳 /login。
 */
(function () {
  'use strict';

  var FETCH_TIMEOUT_MS = 12000;
  var JOBS_REFRESH_MS = 60000;
  var MAX_SPAN_S = 90 * 86400;   // 契约：跨度 > 90 天 → 400

  var METRICS = {
    cpu: { label: 'CPU 使用率', pct: true },
    mem: { label: '内存使用率', pct: true },
    rx: { label: '下行速率', rate: true },
    tx: { label: '上行速率', rate: true },
    hb: { label: '心跳', bar: true }
  };

  var JOB_LABELS = {
    agg: '分钟聚合', aggregate: '分钟聚合',
    cleanup: '保留清理', retention: '保留清理',
    backup: '数据备份', offline: '离线检测'
  };

  var state = {
    servers: [],
    selectedId: null,
    metric: 'cpu',
    data: null,
    points: [],
    from: 0,
    to: 0,
    status: 'idle',   // idle | loading | ok | error
    seq: 0,           // history 请求序号（丢弃过期响应）
    procsSeq: 0,
    hover: null,      // 悬停点索引
    layout: null      // 最近一次绘制的坐标布局（供悬停命中）
  };

  var el = {};
  var jobsTimer = null;
  var resizeRaf = 0;

  function $(id) { return document.getElementById(id); }

  /* ================= fetch 封装（401 → /login） ================= */
  function api(path, opts) {
    opts = opts || {};
    opts.credentials = 'same-origin';
    var ctrl = null, timer = null;
    if (typeof AbortController === 'function') {
      ctrl = new AbortController();
      opts.signal = ctrl.signal;
      timer = setTimeout(function () { ctrl.abort(); }, FETCH_TIMEOUT_MS);
    }
    function done() { if (timer) clearTimeout(timer); }

    return fetch(path, opts).then(function (r) {
      done();
      if (r.status === 401) {
        location.replace('/login');
        var authErr = new Error('登录已失效');
        authErr.auth = true;
        throw authErr;
      }
      return r.text().then(function (t) {
        var data = {};
        try { data = t ? JSON.parse(t) : {}; } catch (e) { data = {}; }
        if (!r.ok) {
          var msg = '请求失败（HTTP ' + r.status + '）';
          if (data && typeof data.detail === 'string' && data.detail) msg = data.detail;
          else if (data && typeof data.error === 'string' && data.error) msg = data.error;
          var err = new Error(msg);
          err.status = r.status;
          throw err;
        }
        return data;
      });
    }, function () {
      done();
      var netErr = new Error('网络异常，接口暂不可达');
      netErr.network = true;
      throw netErr;
    });
  }

  function msgOf(e) {
    if (!e) return '未知错误';
    if (e.auth) return '登录已失效';
    return e.message || '未知错误';
  }

  /* ================= 时间与数值格式化 ================= */
  function pad2(n) { return n < 10 ? '0' + n : String(n); }

  function fmtDateTime(ts, withSec) {
    if (ts == null || ts === '') return '—';
    var d = new Date(Number(ts) * 1000);
    if (isNaN(d.getTime())) return '—';
    var s = d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
            pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    if (withSec) s += ':' + pad2(d.getSeconds());
    return s;
  }

  function fmtAxis(ts, span) { // X 轴刻度：跨度决定精度
    var d = new Date(Number(ts) * 1000);
    if (isNaN(d.getTime())) return '';
    if (span <= 86400) return pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    if (span <= 2 * 86400) {
      return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
             pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    }
    return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
  }

  function fmtBucket(sec) {
    sec = Number(sec) || 0;
    if (sec <= 0) return '—';
    if (sec % 3600 === 0) return (sec / 3600) + ' 小时';
    if (sec % 60 === 0) return (sec / 60) + ' 分钟';
    return sec + ' 秒';
  }

  function relTime(ts) {
    if (!ts) return '从未';
    var diff = Math.floor(Date.now() / 1000) - Number(ts);
    if (diff < 0) diff = 0;
    if (diff < 60) return diff + ' 秒前';
    if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    return Math.floor(diff / 86400) + ' 天前';
  }

  function fmtRate(v) { // kb/s 自动换算
    if (v == null || isNaN(v)) return '—';
    var n = Number(v);
    if (n >= 1048576) return (n / 1048576).toFixed(2) + ' Gb/s';
    if (n >= 1024) return (n / 1024).toFixed(1) + ' Mb/s';
    if (n >= 100) return Math.round(n) + ' kb/s';
    return (Math.round(n * 10) / 10).toFixed(1) + ' kb/s';
  }

  function fmtValue(v, metric, unit) { // 明细/悬停展示
    if (v == null || isNaN(v)) return '—';
    var n = Number(v);
    if (metric === 'hb' || unit === '次/桶') {
      var s = (Math.round(n * 10) / 10).toFixed(1);
      return s.replace(/\.0$/, '') + ' 次/桶';
    }
    if (metric === 'rx' || metric === 'tx' || unit === 'kb/s') return fmtRate(n);
    return (Math.round(n * 10) / 10).toFixed(1) + '%';
  }

  function shortNum(v) { // Y 轴短刻度
    if (v >= 1048576) return (v / 1048576).toFixed(1) + 'G';
    if (v >= 1024) return (v / 1024).toFixed(1) + 'M';
    if (v >= 10) return String(Math.round(v));
    return String(Math.round(v * 10) / 10);
  }

  function fmtAxisVal(v, metric) {
    if (metric === 'hb') return String(Math.round(v));
    if (metric === 'cpu' || metric === 'mem') return Math.round(v) + '%';
    return shortNum(v);
  }

  function fmtDec(v) {
    if (v == null || isNaN(v)) return '—';
    return String(Math.round(Number(v) * 10) / 10);
  }

  /* ================= datetime-local 互转（本地时区） ================= */
  function toInput(ts) {
    var d = new Date(Number(ts) * 1000);
    if (isNaN(d.getTime())) return '';
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + 'T' +
           pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }

  function parseLocal(v) {
    if (!v) return NaN;
    var d = new Date(v); // 'YYYY-MM-DDTHH:MM' 按本地时区解析
    if (isNaN(d.getTime())) return NaN;
    return Math.floor(d.getTime() / 1000);
  }

  function readRange() {
    if (!el.fromIn.value || !el.toIn.value) return { err: '请填写完整的开始与结束时间' };
    var from = parseLocal(el.fromIn.value);
    var to = parseLocal(el.toIn.value);
    if (!isFinite(from) || !isFinite(to)) return { err: '时间格式不正确' };
    if (from >= to) return { err: '开始时间必须早于结束时间' };
    if (to - from > MAX_SPAN_S) return { err: '查询跨度不能超过 90 天' };
    return { from: from, to: to };
  }

  /* ================= 分段按钮 ================= */
  function markSeg(box, attr, val) {
    if (!box) return;
    Array.prototype.forEach.call(box.querySelectorAll('button'), function (b) {
      b.classList.toggle('on', b.getAttribute(attr) === val);
    });
  }

  function setRange(hours) {
    var to = Math.floor(Date.now() / 1000 / 60) * 60;
    var from = to - hours * 3600;
    state.from = from;
    state.to = to;
    el.fromIn.value = toInput(from);
    el.toIn.value = toInput(to);
    markSeg(el.rangeSeg, 'data-hours', String(hours));
    showQueryErr('');
  }

  function showQueryErr(text) {
    el.qErr.textContent = text || '';
  }

  /* ================= 图表消息层 ================= */
  function setChartMsg(text, kind, action) {
    var box = el.chartMsg;
    box.textContent = '';
    if (!text) { box.hidden = true; return; }
    box.hidden = false;
    box.className = 'chartmsg' + (kind === 'bad' ? ' bad' : '');
    var line = document.createElement('div');
    line.textContent = text;
    box.appendChild(line);
    if (!action) return;
    if (action.onClick) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'primary';
      btn.textContent = action.text || '重试';
      btn.addEventListener('click', action.onClick);
      box.appendChild(btn);
    } else if (action.href) {
      var a = document.createElement('a');
      a.className = 'lnk';
      a.href = action.href;
      a.textContent = action.text || '前往';
      box.appendChild(a);
    }
  }

  /* ================= 统计摘要 ================= */
  function resetStats() {
    el.stLatest.textContent = '—';
    el.stMax.textContent = '—';
    el.stMin.textContent = '—';
    el.stAvg.textContent = '—';
    el.stCount.textContent = '—';
    el.stSource.textContent = '—';
  }

  function renderStats(points, d) {
    var metric = (d && d.metric) || state.metric;
    var unit = (d && d.unit) || '';
    var srcText = (d && d.source === 'agg' ? '聚合' : '原始') +
                  (d && d.bucket ? ' · ' + fmtBucket(d.bucket) : '');
    el.stSource.textContent = srcText;
    if (!points.length) {
      el.stLatest.textContent = '—';
      el.stMax.textContent = '—';
      el.stMin.textContent = '—';
      el.stAvg.textContent = '—';
      el.stCount.textContent = '0';
      return;
    }
    var sum = 0, mx = -Infinity, mn = Infinity;
    for (var i = 0; i < points.length; i++) {
      var v = points[i][1];
      sum += v;
      if (v > mx) mx = v;
      if (v < mn) mn = v;
    }
    el.stLatest.textContent = fmtValue(points[points.length - 1][1], metric, unit);
    el.stMax.textContent = fmtValue(mx, metric, unit);
    el.stMin.textContent = fmtValue(mn, metric, unit);
    el.stAvg.textContent = fmtValue(sum / points.length, metric, unit);
    el.stCount.textContent = String(points.length);
  }

  /* ================= Canvas 绘制 ================= */
  function fitCanvas(c) { // DPR 适配
    var dpr = window.devicePixelRatio || 1;
    var w = Math.max(10, Math.round(c.clientWidth));
    var h = Math.max(10, Math.round(c.clientHeight));
    var pw = Math.round(w * dpr), ph = Math.round(h * dpr);
    if (c.width !== pw || c.height !== ph) { c.width = pw; c.height = ph; }
    var ctx = c.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return ctx;
  }

  function clearCanvas() {
    state.layout = null;
    var c = el.chart;
    if (!c || !c.clientWidth) return;
    var ctx = fitCanvas(c);
    ctx.clearRect(0, 0, c.clientWidth, c.clientHeight);
  }

  function drawChart() {
    var c = el.chart;
    if (!c || !c.clientWidth || !c.clientHeight) return;
    var w = c.clientWidth, h = c.clientHeight;
    var ctx = fitCanvas(c);
    ctx.clearRect(0, 0, w, h);
    state.layout = null;

    var d = state.data;
    var points = state.points || [];
    var from = state.from || 0;
    var to = state.to || 0;
    if (d) {
      if (isFinite(Number(d.from))) from = Number(d.from);
      if (isFinite(Number(d.to))) to = Number(d.to);
    }
    if (!from || !to || to <= from) return;

    var padL = 52, padR = 14, padT = 14, padB = 24;
    var pw = w - padL - padR;
    var ph = h - padT - padB;
    if (pw < 40 || ph < 40) return;

    var metric = (d && d.metric) || state.metric;
    var isBar = metric === 'hb';
    var span = to - from;
    var bottom = padT + ph;
    var i, ts, val, x, y;

    var ymax = 0;
    if (metric === 'cpu' || metric === 'mem') {
      ymax = 100;
    } else {
      var rawMax = 0;
      for (i = 0; i < points.length; i++) {
        val = points[i][1];
        if (val != null && val > rawMax) rawMax = val;
      }
      if (isBar) ymax = Math.max(4, Math.ceil(rawMax / 4) * 4); // 4 等分后仍是整数
      else ymax = rawMax > 0 ? rawMax * 1.18 : 1;
    }

    // 横向网格 + Y 轴刻度
    ctx.lineWidth = 1;
    ctx.font = '10.5px -apple-system,"Segoe UI","PingFang SC",sans-serif';
    for (i = 0; i <= 4; i++) {
      y = bottom - ph * i / 4;
      ctx.strokeStyle = i === 0 ? 'rgba(255,255,255,.16)' : 'rgba(125,165,225,.09)';
      ctx.beginPath();
      ctx.moveTo(padL, Math.round(y) + 0.5);
      ctx.lineTo(padL + pw, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.fillStyle = 'rgba(143,166,196,.72)';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'middle';
      ctx.fillText(fmtAxisVal(ymax * i / 4, metric), padL - 7, y);
    }
    // 纵向网格 + X 轴时间刻度
    for (i = 0; i <= 4; i++) {
      x = padL + pw * i / 4;
      if (i > 0) {
        ctx.strokeStyle = 'rgba(125,165,225,.06)';
        ctx.beginPath();
        ctx.moveTo(Math.round(x) + 0.5, padT);
        ctx.lineTo(Math.round(x) + 0.5, bottom);
        ctx.stroke();
      }
      ctx.fillStyle = 'rgba(143,166,196,.62)';
      ctx.textAlign = i === 0 ? 'left' : (i === 4 ? 'right' : 'center');
      ctx.textBaseline = 'top';
      ctx.fillText(fmtAxis(from + span * i / 4, span), x, bottom + 6);
    }

    if (!points.length) return;

    // 点位坐标
    var xs = new Array(points.length);
    var ys = new Array(points.length);
    for (i = 0; i < points.length; i++) {
      ts = points[i][0];
      val = points[i][1];
      x = padL + (ts - from) / span * pw;
      if (x < padL) x = padL; else if (x > padL + pw) x = padL + pw;
      xs[i] = x;
      ys[i] = bottom - (val / ymax) * ph;
    }

    if (isBar) {
      // 心跳：次/桶 柱状；0 值画红色短柱表示该桶无上报
      var bw = Math.max(2, Math.min(22, pw / Math.max(1, points.length) * 0.72));
      var barGrad = ctx.createLinearGradient(0, padT, 0, bottom);
      barGrad.addColorStop(0, 'rgba(99,198,255,.95)');
      barGrad.addColorStop(1, 'rgba(47,126,224,.5)');
      for (i = 0; i < points.length; i++) {
        x = xs[i] - bw / 2;
        val = points[i][1];
        if (!(val > 0)) {
          // 0 → 红色短柱，明确标出该桶无上报（离线）
          ctx.fillStyle = 'rgba(255,96,96,.95)';
          ctx.fillRect(Math.round(x), bottom - 4, Math.max(2, Math.round(bw)), 4);
          continue;
        }
        var bh = Math.max(1.5, (val / ymax) * ph);
        ctx.fillStyle = barGrad;
        ctx.fillRect(Math.round(x), Math.round(bottom - bh),
                     Math.max(2, Math.round(bw)), Math.max(1, Math.round(bh)));
      }
    } else {
      // 折线：按 bucket 断点分段，避免把离线空洞连成直线
      var bucket = (d && Number(d.bucket)) || 0;
      var gapLimit = bucket > 0 ? bucket * 3 : span / 80;
      var segs = [];
      var cur = [];
      var prev = null;
      for (i = 0; i < points.length; i++) {
        ts = points[i][0];
        if (prev !== null && cur.length && ts - prev > gapLimit) {
          segs.push(cur);
          cur = [];
        }
        cur.push(i);
        prev = ts;
      }
      if (cur.length) segs.push(cur);

      var area = ctx.createLinearGradient(0, padT, 0, bottom);
      area.addColorStop(0, 'rgba(79,156,249,.26)');
      area.addColorStop(1, 'rgba(79,156,249,.015)');

      segs.forEach(function (seg) {
        if (seg.length < 2) return;
        ctx.beginPath();
        ctx.moveTo(xs[seg[0]], bottom);
        for (var k = 0; k < seg.length; k++) ctx.lineTo(xs[seg[k]], ys[seg[k]]);
        ctx.lineTo(xs[seg[seg.length - 1]], bottom);
        ctx.closePath();
        ctx.fillStyle = area;
        ctx.fill();
      });

      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';
      [['rgba(79,156,249,.18)', 5], ['#4f9cf9', 1.8]].forEach(function (st) {
        ctx.strokeStyle = st[0];
        ctx.lineWidth = st[1];
        segs.forEach(function (seg) {
          if (!seg.length) return;
          if (seg.length === 1) { // 孤立采样点画圆
            ctx.fillStyle = st[0];
            ctx.beginPath();
            ctx.arc(xs[seg[0]], ys[seg[0]], st[1] / 2 + 0.6, 0, Math.PI * 2);
            ctx.fill();
            return;
          }
          ctx.beginPath();
          for (var k = 0; k < seg.length; k++) {
            if (k === 0) ctx.moveTo(xs[seg[k]], ys[seg[k]]);
            else ctx.lineTo(xs[seg[k]], ys[seg[k]]);
          }
          ctx.stroke();
        });
      });

      if (points.length <= 160) {
        ctx.fillStyle = '#7fc0ff';
        for (i = 0; i < points.length; i++) {
          ctx.beginPath();
          ctx.arc(xs[i], ys[i], 1.8, 0, Math.PI * 2);
          ctx.fill();
        }
      }
    }

    // 悬停辅助线 + 高亮点
    var hi = state.hover;
    if (hi != null && hi >= 0 && hi < points.length) {
      x = xs[hi];
      y = ys[hi];
      ctx.save();
      ctx.strokeStyle = 'rgba(230,237,247,.4)';
      ctx.setLineDash([3, 3]);
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(Math.round(x) + 0.5, padT);
      ctx.lineTo(Math.round(x) + 0.5, bottom);
      ctx.stroke();
      ctx.restore();

      if (isBar) {
        var bw2 = Math.max(2, Math.min(22, pw / Math.max(1, points.length) * 0.72));
        ctx.strokeStyle = 'rgba(255,255,255,.55)';
        ctx.lineWidth = 1;
        ctx.strokeRect(Math.round(x - bw2 / 2) - 0.5, Math.round(y) - 0.5,
                       Math.max(2, Math.round(bw2)) + 1, Math.max(1, bottom - y) + 1);
      }
      ctx.fillStyle = '#0b1220';
      ctx.strokeStyle = '#8fd0ff';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(x, y, 3.6, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }

    state.layout = {
      padL: padL, padT: padT, pw: pw, ph: ph, bottom: bottom,
      from: from, to: to, xs: xs, ys: ys
    };
  }

  /* ================= 悬停读数 ================= */
  function hideTip() {
    if (el.tip && !el.tip.hidden) el.tip.hidden = true;
    if (state.hover !== null) {
      state.hover = null;
      drawChart();
    }
  }

  function showTip(idx, mx, my) {
    var p = state.points[idx];
    if (!p) { hideTip(); return; }
    var metric = (state.data && state.data.metric) || state.metric;
    var unit = (state.data && state.data.unit) || '';

    el.tip.textContent = '';
    var t1 = document.createElement('div');
    t1.className = 'tk';
    t1.textContent = fmtDateTime(p[0], true);
    var t2 = document.createElement('div');
    t2.className = 'tv';
    t2.textContent = fmtValue(p[1], metric, unit);
    el.tip.appendChild(t1);
    el.tip.appendChild(t2);
    if (metric === 'hb' && !(p[1] > 0)) {
      var t3 = document.createElement('div');
      t3.className = 'toff';
      t3.textContent = '该时段无上报（离线）';
      el.tip.appendChild(t3);
    }
    el.tip.hidden = false;

    var wrapW = el.chartWrap.clientWidth;
    var wrapH = el.chartWrap.clientHeight;
    var tw = el.tip.offsetWidth || 150;
    var th = el.tip.offsetHeight || 52;
    var left = mx + 14;
    if (left + tw > wrapW - 6) left = mx - tw - 14;
    if (left < 6) left = 6;
    var top = my - th - 10;
    if (top < 6) top = my + 16;
    if (top + th > wrapH - 6) top = wrapH - th - 6;
    el.tip.style.left = Math.round(left) + 'px';
    el.tip.style.top = Math.round(top) + 'px';
  }

  function onChartMove(ev) {
    var L = state.layout;
    var pts = state.points || [];
    if (!L || !pts.length || !L.xs) { hideTip(); return; }
    var rect = el.chart.getBoundingClientRect();
    var mx = ev.clientX - rect.left;
    var my = ev.clientY - rect.top;
    if (mx < L.padL - 8 || mx > L.padL + L.pw + 8) { hideTip(); return; }

    var best = -1, bd = Infinity;
    for (var i = 0; i < L.xs.length; i++) {
      var dx = Math.abs(L.xs[i] - mx);
      if (dx < bd) { bd = dx; best = i; }
    }
    if (best < 0 || bd > 30) { hideTip(); return; }

    if (state.hover !== best) {
      state.hover = best;
      drawChart();
    }
    showTip(best, mx, my);
  }

  /* ================= 历史数据 ================= */
  function resetChartState() {
    state.data = null;
    state.points = [];
    state.hover = null;
    state.status = 'idle';
    if (el.tip) el.tip.hidden = true;
    el.srcBadge.hidden = true;
    el.bucketInfo.textContent = '';
    el.rangeInfo.textContent = '';
    clearCanvas();
    resetStats();
  }

  function renderHistory(d) {
    d = d || {};
    var metric = d.metric || state.metric;
    state.data = d;
    if (isFinite(Number(d.from))) state.from = Number(d.from);
    if (isFinite(Number(d.to))) state.to = Number(d.to);
    var bucket = Number(d.bucket) || 0;

    var points = [];
    Array.prototype.forEach.call(d.points || [], function (p) {
      if (!p || p.length < 2) return;
      var ts = Number(p[0]), v = Number(p[1]);
      if (!isFinite(ts) || !isFinite(v)) return;
      points.push([ts, v]);
    });
    points.sort(function (a, b) { return a[0] - b[0]; });
    state.points = points;

    el.chartTitle.textContent = METRICS[metric] ? METRICS[metric].label : metric;

    var src = d.source === 'agg' ? 'agg' : 'raw';
    el.srcBadge.hidden = false;
    el.srcBadge.className = 'badge ' + src;
    el.srcBadge.textContent = src === 'agg' ? '聚合数据' : '原始数据';

    el.bucketInfo.textContent = (bucket ? '粒度 ' + fmtBucket(bucket) : '') +
      (d.unit ? ' · 单位 ' + d.unit : '');
    el.rangeInfo.textContent = fmtDateTime(state.from) + ' → ' + fmtDateTime(state.to) +
      ' · ' + points.length + ' 点';

    renderStats(points, d);

    if (!points.length) {
      var hint = '该时间段无数据（探针可能未上报）';
      if (metric === 'hb' && state.to - state.from > 7 * 86400) {
        hint = '心跳仅保留最近 7 天原始数据且无聚合，该时间段无数据';
      }
      setChartMsg(hint, 'hint');
    } else {
      setChartMsg('');
    }
    state.hover = null;
    hideTip();
    drawChart();
  }

  function runQuery() {
    showQueryErr('');
    if (state.selectedId === null) {
      setChartMsg('请先选择服务器', 'hint');
      return;
    }
    var r = readRange();
    if (r.err) { showQueryErr(r.err); return; }

    state.from = r.from;
    state.to = r.to;
    state.status = 'loading';
    state.hover = null;
    hideTip();
    el.btnQuery.disabled = true;
    setChartMsg('正在查询历史数据…', 'hint');

    var seq = ++state.seq;
    var url = '/api/history/' + encodeURIComponent(state.selectedId) +
              '?metric=' + encodeURIComponent(state.metric) +
              '&from=' + r.from + '&to=' + r.to;

    api(url).then(function (d) {
      if (seq !== state.seq) return;
      state.status = 'ok';
      renderHistory(d);
      loadProcs(r.to); // 进程回溯默认取结束时刻
    }).catch(function (e) {
      if (seq !== state.seq) return;
      if (e && e.auth) return; // 已在跳转 /login
      state.status = 'error';
      state.data = null;
      state.points = [];
      state.hover = null;
      el.srcBadge.hidden = true;
      el.bucketInfo.textContent = '';
      el.rangeInfo.textContent = '';
      clearCanvas();
      resetStats();
      setChartMsg('历史数据加载失败：' + msgOf(e), 'bad', { text: '重试', onClick: runQuery });
    }).then(function () {
      if (seq === state.seq) el.btnQuery.disabled = false;
    });
  }

  /* ================= 进程回溯 ================= */
  function procRowsClear() {
    el.procTbody.innerHTML = '';
  }

  function procHint(text) {
    el.procEmpty.hidden = !text;
    if (text) {
      el.procEmpty.textContent = text;
      el.procEmpty.style.color = '';
    }
  }

  function procErr(text) {
    el.procEmpty.hidden = false;
    el.procEmpty.textContent = '加载失败';
    el.procEmpty.style.color = '#ff8f8f';
    el.procSub.textContent = text;
    el.procSub.className = 'psub bad';
  }

  function resetProcs() {
    state.procsSeq++;
    procRowsClear();
    procHint('查询历史数据后显示该时刻 Top5 进程');
    el.procSub.className = 'psub';
    el.procSub.textContent = '选择时间点查看该时刻 Top5 进程';
  }

  function loadProcs(ts) {
    if (state.selectedId === null) {
      procHint('请先选择服务器');
      return;
    }
    if (ts == null) {
      ts = parseLocal(el.procTime.value);
      if (!isFinite(ts)) {
        el.procSub.className = 'psub bad';
        el.procSub.textContent = '请先选择有效的回溯时间点';
        return;
      }
    }
    ts = Math.floor(Number(ts));
    el.procTime.value = toInput(ts);

    var seq = ++state.procsSeq;
    procRowsClear();
    procHint('正在加载进程快照…');
    el.procSub.className = 'psub';
    el.procSub.textContent = '快照时间 ' + fmtDateTime(ts, true);

    api('/api/history/' + encodeURIComponent(state.selectedId) + '/procs?ts=' + ts)
      .then(function (d) {
        if (seq !== state.procsSeq) return;
        renderProcs(d);
      }).catch(function (e) {
        if (seq !== state.procsSeq) return;
        if (e && e.auth) return;
        procRowsClear();
        procErr('进程快照加载失败：' + msgOf(e) + '，可点「查看」重试');
      });
  }

  function renderProcs(d) {
    procRowsClear();
    var procs = (d && d.procs) || [];
    var snapTs = d ? d.ts : null;

    if (snapTs == null) {
      procHint('该时刻无进程快照');
      el.procSub.className = 'psub';
      el.procSub.textContent = '该时刻前后 60 秒内无进程上报';
      return;
    }
    el.procSub.className = 'psub';
    el.procSub.textContent = '快照时间 ' + fmtDateTime(snapTs, true);

    if (!procs.length) {
      procHint('该时刻无进程快照');
      return;
    }
    procHint('');

    procs.slice().sort(function (a, b) {
      return (Number(b.cpu) || 0) - (Number(a.cpu) || 0);
    }).slice(0, 5).forEach(function (p) {
      var tr = document.createElement('tr');
      tr.appendChild(cell(p.pid != null ? String(p.pid) : '—', 'pid'));

      var nm = cell(p.name || '—', 'nm');
      var tips = [];
      if (p.cmd) tips.push(p.cmd);
      if (p.state) tips.push('状态 ' + p.state);
      nm.title = tips.join('\n');
      tr.appendChild(nm);

      tr.appendChild(cell(fmtDec(p.cpu), 'num'));
      tr.appendChild(cell(fmtDec(p.mem), 'num'));
      tr.appendChild(cell(p.user || '—', 'user'));
      el.procTbody.appendChild(tr);
    });
  }

  function cell(text, cls) {
    var td = document.createElement('td');
    if (cls) td.className = cls;
    td.textContent = text;
    return td;
  }

  /* ================= 任务健康 ================= */
  function renderJobs(jobs) {
    el.jobList.textContent = '';
    if (!jobs.length) {
      var empty = document.createElement('div');
      empty.className = 'jobempty';
      empty.textContent = '暂无后台任务状态';
      el.jobList.appendChild(empty);
      el.jobsInfo.textContent = '';
      return;
    }

    var bad = 0;
    jobs.forEach(function (j) {
      j = j || {};
      var errText = (j.last_error == null) ? '' : String(j.last_error).trim();
      var isBad = !!errText;
      if (isBad) bad++;

      var card = document.createElement('div');
      card.className = 'job' + (isBad ? ' bad' : '');
      card.title = '上次运行 ' + (j.last_run ? fmtDateTime(j.last_run, true) : '—');

      var top = document.createElement('div');
      top.className = 'jn';
      var dot = document.createElement('i');
      dot.className = 'dot';
      var nm = document.createElement('span');
      nm.className = 'jname';
      nm.textContent = JOB_LABELS[j.name] || j.name || '未知任务';
      var runs = document.createElement('span');
      runs.className = 'jruns';
      runs.textContent = (j.runs != null) ? '运行 ' + j.runs + ' 次' : '';
      top.appendChild(dot);
      top.appendChild(nm);
      top.appendChild(runs);
      card.appendChild(top);

      var ok = document.createElement('div');
      ok.className = 'jd';
      ok.textContent = '上次成功 ' + (j.last_ok ? relTime(j.last_ok) : '从未');
      if (j.last_ok) ok.title = fmtDateTime(j.last_ok, true);
      card.appendChild(ok);

      if (isBad) {
        var er = document.createElement('div');
        er.className = 'je';
        er.textContent = '异常：' + errText;
        er.title = errText;
        card.appendChild(er);
      }

      el.jobList.appendChild(card);
    });

    el.jobsInfo.textContent = '共 ' + jobs.length + ' 个任务' +
      (bad ? ' · 异常 ' + bad : ' · 全部正常');
  }

  function renderJobsErr(text) {
    el.jobList.textContent = '';
    var box = document.createElement('div');
    box.className = 'jobempty bad';
    box.textContent = '任务状态加载失败：' + text + '（可点「刷新」重试）';
    el.jobList.appendChild(box);
    el.jobsInfo.textContent = '';
  }

  function loadJobs() {
    api('/api/jobs/status').then(function (d) {
      renderJobs((d && d.jobs) || []);
    }).catch(function (e) {
      if (e && e.auth) return;
      renderJobsErr(msgOf(e));
    });
  }

  /* ================= 服务器下拉 ================= */
  function fillServerSelect() {
    var keep = state.selectedId;
    el.srvSel.textContent = '';
    var ph = document.createElement('option');
    ph.value = '';
    ph.textContent = state.servers.length ? '请选择服务器' : '暂无服务器';
    el.srvSel.appendChild(ph);
    state.servers.forEach(function (s) {
      var o = document.createElement('option');
      o.value = String(s.id);
      o.textContent = (s.name || '—') + '（' + (s.ip || '—') + '）';
      el.srvSel.appendChild(o);
    });
    var exists = false;
    state.servers.forEach(function (s) { if (s.id === keep) exists = true; });
    if (!exists) keep = null;
    el.srvSel.value = keep === null ? '' : String(keep);
  }

  function loadServers() {
    return api('/api/servers?page=1&page_size=100').then(function (d) {
      state.servers = (d && d.items) || [];

      if (!state.servers.length) {
        fillServerSelect();
        resetChartState();
        setChartMsg('暂无服务器，请先在「服务器管理」中登记服务器', 'hint',
          { href: '/servers', text: '前往服务器管理' });
        resetProcs();
        return;
      }

      var exists = false;
      state.servers.forEach(function (s) { if (s.id === state.selectedId) exists = true; });
      if (!exists) state.selectedId = state.servers[0].id;
      fillServerSelect();
      runQuery(); // 首次进入自动查询第一台；重试加载后也刷新当前选中
    }).catch(function (e) {
      if (e && e.auth) return;
      state.servers = [];
      fillServerSelect();
      resetChartState();
      setChartMsg('服务器列表加载失败：' + msgOf(e), 'bad',
        { text: '重试', onClick: loadServers });
      resetProcs();
    });
  }

  /* ================= 交互 ================= */
  function onServerChange() {
    var v = el.srvSel.value;
    var id = v === '' ? null : Number(v);
    if (id !== null && !isFinite(id)) id = null;
    state.selectedId = id;
    state.seq++; // 使在途响应失效
    resetChartState();
    resetProcs();
    hideTip();
    if (id === null) {
      setChartMsg('请先选择服务器', 'hint');
      return;
    }
    runQuery();
  }

  function onMetricChange(m) {
    if (!METRICS[m] || state.metric === m) return;
    state.metric = m;
    state.seq++;
    markSeg(el.metricSeg, 'data-metric', m);
    el.chartTitle.textContent = METRICS[m].label;
    if (state.selectedId !== null) runQuery();
  }

  function doLogout() {
    el.btnLogout.disabled = true;
    api('/api/auth/logout', { method: 'POST' }).then(function () {
      location.replace('/login');
    }).catch(function () {
      location.replace('/login');
    });
  }

  function onResize() {
    hideTip();
    if (resizeRaf) return;
    resizeRaf = requestAnimationFrame(function () {
      resizeRaf = 0;
      drawChart();
    });
  }

  function bindEvents() {
    el.btnLogout.addEventListener('click', doLogout);
    el.srvSel.addEventListener('change', onServerChange);

    el.metricSeg.addEventListener('click', function (e) {
      var b = e.target && e.target.closest ? e.target.closest('button[data-metric]') : null;
      if (b) onMetricChange(b.getAttribute('data-metric'));
    });

    el.rangeSeg.addEventListener('click', function (e) {
      var b = e.target && e.target.closest ? e.target.closest('button[data-hours]') : null;
      if (!b) return;
      setRange(Number(b.getAttribute('data-hours')));
      if (state.selectedId !== null) runQuery();
    });

    [el.fromIn, el.toIn].forEach(function (inp) {
      inp.addEventListener('change', function () {
        markSeg(el.rangeSeg, 'data-hours', ''); // 自定义时间 → 取消快捷选中
        showQueryErr('');
      });
      inp.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') runQuery();
      });
    });

    el.btnQuery.addEventListener('click', runQuery);
    el.btnProcs.addEventListener('click', function () { loadProcs(); });
    el.procTime.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') loadProcs();
    });
    el.btnJobs.addEventListener('click', loadJobs);

    el.chart.addEventListener('mousemove', onChartMove);
    el.chart.addEventListener('mouseleave', hideTip);
    window.addEventListener('resize', onResize);

    if (window.ResizeObserver) {
      var ro = new ResizeObserver(function () {
        if (resizeRaf) return;
        resizeRaf = requestAnimationFrame(function () {
          resizeRaf = 0;
          drawChart();
        });
      });
      ro.observe(el.chartWrap);
    }
  }

  /* ================= 初始化 ================= */
  function init() {
    el = {
      who: $('who'), btnLogout: $('btnLogout'),
      srvSel: $('srvSel'), metricSeg: $('metricSeg'), rangeSeg: $('rangeSeg'),
      fromIn: $('fromIn'), toIn: $('toIn'), btnQuery: $('btnQuery'), qErr: $('qErr'),
      chartTitle: $('chartTitle'), srcBadge: $('srcBadge'), bucketInfo: $('bucketInfo'),
      rangeInfo: $('rangeInfo'), chartWrap: $('chartWrap'), chart: $('chart'),
      chartMsg: $('chartMsg'), tip: $('tip'),
      stLatest: $('stLatest'), stMax: $('stMax'), stMin: $('stMin'),
      stAvg: $('stAvg'), stCount: $('stCount'), stSource: $('stSource'),
      procTime: $('procTime'), btnProcs: $('btnProcs'), procSub: $('procSub'),
      procTbody: $('procTbody'), procEmpty: $('procEmpty'), procFoot: $('procFoot'),
      jobsInfo: $('jobsInfo'), jobList: $('jobList'), btnJobs: $('btnJobs')
    };

    bindEvents();
    setRange(1);          // 默认最近 1 小时
    resetStats();
    resetProcs();
    el.chartTitle.textContent = METRICS[state.metric].label;

    api('/api/auth/me').then(function (d) { // 失败可忽略
      if (d && d.username) el.who.textContent = d.username;
    }).catch(function (e) { if (e && e.auth) return; });

    loadServers();        // 拉取后自动选中第一台并查询
    loadJobs();
    jobsTimer = setInterval(loadJobs, JOBS_REFRESH_MS);
    window.addEventListener('beforeunload', function () {
      if (jobsTimer) clearInterval(jobsTimer);
    });
  }

  init();
})();
