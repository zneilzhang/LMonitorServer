/* LMonitorServer 服务器状态总览（v0.1）
 * - 顶部 KPI：总数/在线/离线/未配置密钥/未接入探针/平均下行/平均上行/最高占用进程（平局取第一个）
 * - 左：状态分布、角色服务器清单（数据库 / Nginx）、离线/异常（含自上次离线至今时长）
 * - 中：服务器清单行式表格（名称|IP/类型|CPU|内存|上传|下载|运行时长|负载）+ 可滚动正反链图
 * - 右：服务器详情（标题带「已选中 名称 IP」+ CPU/内存/网速 + 心跳折线 + 网络速率折线）
 * - 底部通栏：各服务器 Top 5 进程 CPU 饼图（一服务器一饼图，3–5 个/屏，10s/20s 可切换轮播）
 * 数据全部实时：/api/live + /api/overview/top-procs + /api/overview/links 每 2 秒；pulse/折线每 1 秒；
 * 任一请求失败不阻塞其它区域刷新，连接中断时停止在线动画并弱化数据区；离线时长每秒刷新。 */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  function mk(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function setText(id, text) { var n = $(id); if (n) n.textContent = text == null ? '—' : text; }

  var STATUS = {
    online: { label: '在线', color: '#3ddc84' },
    offline: { label: '离线', color: '#ff7b7b' },
    no_key: { label: '未配置密钥', color: '#f5c451' },
    not_instrumented: { label: '未接入探针', color: '#9fb0c9' }
  };
  var STATUS_ORDER = ['online', 'offline', 'no_key', 'not_instrumented'];
  var ALERT_ORDER = { offline: 0, no_key: 1, not_instrumented: 2 };
  var HB_WINDOW_S = 60;
  var HB_BUCKET_S = 5;
  var NET_WINDOW_S = 600;

  function emptyHb() { return { buckets: {}, queryTo: 0, liveBeats: [], added: {}, loaded: false }; }

  var linkGraph = null;
  var modalGraph = null;

  var PIE_COLORS = ['#38dbe8', '#4f9cf9', '#b98cff', '#f5c451', '#ff8f8f'];
  var PIE_INTERVAL_KEY = 'lm_overview_pie_interval';
  var PIE_INTERVAL_DEFAULT = 10;

  var state = {
    servers: [],
    topProcs: [],
    rows: {},
    alertEls: {},
    selectedId: null,
    hasAutoSelected: false,
    detail: null,
    pulseOnline: null,
    pulseError: false,
    lastPulseSeen: null,
    lastRecordedSeen: null,
    hb: emptyHb(),
    net: { map: {}, loaded: false },
    inFlight: { live: false, detail: false, pulse: false },
    detailTimer: null,
    pulseTimer: null,
    chartTimer: null,
    piePage: 0,
    piePageSize: 4,
    pieIntervalS: PIE_INTERVAL_DEFAULT,
    pieTimer: null,
    pieTimerKey: '',
    connectionLost: false,
    linksData: null
  };

  /* ======================= 网络请求 ======================= */
  function api(path, opts) {
    opts = opts || {};
    var ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, opts.timeout || 6000) : null;
    var init = { credentials: 'same-origin', method: opts.method || 'GET' };
    if (opts.body != null) {
      init.headers = { 'Content-Type': 'application/json' };
      init.body = JSON.stringify(opts.body);
    }
    if (ctrl) init.signal = ctrl.signal;
    return fetch(path, init).then(function (res) {
      if (timer) clearTimeout(timer);
      if (res.status === 401) {
        location.href = '/login';
        throw new Error('unauth');
      }
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    }, function (err) {
      if (timer) clearTimeout(timer);
      throw err;
    });
  }

  /* ======================= 格式化 ======================= */
  function pad2(n) { return n < 10 ? '0' + n : '' + n; }
  function fmtPct(v) {
    return (v == null || !isFinite(v)) ? '--' : Number(v).toFixed(1) + '%';
  }
  function fmtDec1(v) {
    return (v == null || !isFinite(v)) ? '--' : Number(v).toFixed(1);
  }
  function fmtDec2(v) {
    return (v == null || !isFinite(v)) ? '--' : Number(v).toFixed(2);
  }
  // 速率（入参单位 KB/s）：完整显示（详情/提示）
  function fmtNet(v) {
    if (v == null || !isFinite(v)) return '--';
    v = Math.max(0, Number(v));
    if (v >= 1048576) return (v / 1048576).toFixed(2) + ' GB/s';
    if (v >= 1024) return (v / 1024).toFixed(2) + ' MB/s';
    if (v >= 1) return v.toFixed(1) + ' KB/s';
    return '0 KB/s';
  }
  // 紧凑显示（KPI/表格）：321K/s、1.2M/s
  function fmtNetCompact(v) {
    if (v == null || !isFinite(v)) return '--';
    v = Math.max(0, Number(v));
    if (v >= 1048576) return (v / 1048576).toFixed(2) + 'G/s';
    if (v >= 1024) return (v / 1024).toFixed(1) + 'M/s';
    if (v >= 100) return Math.round(v) + 'K/s';
    if (v > 0) return v.toFixed(1) + 'K/s';
    return '0K/s';
  }
  function fmtKB(kb) {
    if (kb == null || !isFinite(kb)) return '--';
    kb = Math.max(0, Number(kb));
    if (kb >= 1048576) return (kb / 1048576).toFixed(1) + ' GB';
    if (kb >= 1024) return (kb / 1024).toFixed(0) + ' MB';
    return Math.round(kb) + ' KB';
  }
  // 运行时长（表格紧凑）
  function fmtUptimeShort(sec) {
    if (sec == null || !isFinite(sec)) return '--';
    sec = Math.max(0, Math.floor(Number(sec)));
    var d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600);
    var m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (d > 0) return d + '天' + h + '时';
    if (h > 0) return h + '时' + m + '分';
    if (m > 0) return m + '分' + s + '秒';
    return s + '秒';
  }
  function fmtUptime(sec) {
    if (sec == null || !isFinite(sec)) return '--';
    sec = Math.max(0, Math.floor(Number(sec)));
    var d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600);
    var m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (d > 0) return d + ' 天 ' + h + ' 小时 ' + m + ' 分';
    if (h > 0) return h + ' 小时 ' + m + ' 分 ' + s + ' 秒';
    if (m > 0) return m + ' 分 ' + s + ' 秒';
    return s + ' 秒';
  }
  // 离线时长等持续时间
  function fmtDuration(sec) {
    if (sec == null || !isFinite(sec)) return '--';
    sec = Math.max(0, Math.floor(Number(sec)));
    if (sec < 60) return sec + ' 秒';
    if (sec < 3600) return Math.floor(sec / 60) + ' 分 ' + (sec % 60) + ' 秒';
    if (sec < 86400) {
      var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
      return m > 0 ? (h + ' 小时 ' + m + ' 分') : (h + ' 小时');
    }
    var d = Math.floor(sec / 86400), hh = Math.floor((sec % 86400) / 3600);
    return hh > 0 ? (d + ' 天 ' + hh + ' 小时') : (d + ' 天');
  }
  function mean(arr) {
    var vals = arr.filter(function (v) { return v != null && isFinite(v); });
    if (!vals.length) return null;
    var sum = 0;
    vals.forEach(function (v) { sum += Number(v); });
    return sum / vals.length;
  }

  /* ======================= Canvas 工具 ======================= */
  function prepCanvas(canvas) {
    if (!canvas) return null;
    var rect = canvas.getBoundingClientRect();
    var w = Math.round(rect.width), h = Math.round(rect.height);
    if (w < 8 || h < 8) return null;
    var dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    var ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    return { ctx: ctx, w: w, h: h };
  }

  /* ======================= 状态统计 / 顶部 KPI ======================= */
  function countServers(servers) {
    var c = { online: 0, offline: 0, no_key: 0, not_instrumented: 0 };
    servers.forEach(function (s) { if (c[s.status] != null) c[s.status] += 1; });
    return c;
  }

  function computeTopProc() {
    // 在线服务器按 servers.id 顺序；每台取 Top1 进程，严格大于才替换 → 平局显示第一个
    var best = null;
    (state.topProcs || []).forEach(function (it) {
      var list = it.procs || [];
      if (!list.length) return;
      var p = list[0];
      var cpu = Number(p.cpu);
      if (!isFinite(cpu)) return;
      if (best === null || cpu > best.cpu) {
        best = { cpu: cpu, name: p.name || ('pid ' + p.pid), server: it.name, ip: it.ip, pid: p.pid };
      }
    });
    return best;
  }

  function renderKpis(servers) {
    var c = countServers(servers);
    $('kTotal').textContent = servers.length;
    $('kOnline').textContent = c.online;
    $('kOffline').textContent = c.offline;
    $('kNoKey').textContent = c.no_key;
    $('kNotInst').textContent = c.not_instrumented;
    var rate = servers.length ? (Math.round(c.online / servers.length * 1000) / 10) : 0;
    $('kOnlineRate').textContent = servers.length ? ('在线率 ' + rate + '%') : '';

    var online = servers.filter(function (s) { return s.status === 'online' && s.metrics; });
    var avgRx = mean(online.map(function (s) { return s.metrics.net_rx_kbps; }));
    var avgTx = mean(online.map(function (s) { return s.metrics.net_tx_kbps; }));
    $('kNetDown').textContent = avgRx == null ? '--' : fmtNetCompact(avgRx);
    $('kNetDown').title = avgRx == null ? '' : ('平均下行速率 ' + fmtNet(avgRx));
    $('kNetUp').textContent = avgTx == null ? '--' : fmtNetCompact(avgTx);
    $('kNetUp').title = avgTx == null ? '' : ('平均上行速率 ' + fmtNet(avgTx));

    var best = computeTopProc();
    $('kTopProc').textContent = best ? (best.name + ' ' + fmtPct(best.cpu)) : '--';
    $('kTopProc').title = best ? (best.name + ' · ' + fmtPct(best.cpu) + ' @ ' + best.server + ' (' + best.ip + ')') : '';
    $('kTopProcSrv').textContent = best ? best.server : '';
    $('kTopProcSrv').title = best ? (best.server + ' · ' + best.ip) : '';
  }

  /* ======================= 状态分布环形图 ======================= */
  function drawDonut(counts, total) {
    var c = prepCanvas($('donut'));
    if (!c) return;
    var ctx = c.ctx, w = c.w, h = c.h;
    var cx = w / 2, cy = h / 2, r = Math.min(w, h) / 2 - 7, lw = 11;
    ctx.lineWidth = lw;
    ctx.strokeStyle = 'rgba(255,255,255,.08)';
    ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.stroke();
    if (total > 0) {
      var start = -Math.PI / 2;
      STATUS_ORDER.forEach(function (k) {
        var n = counts[k] || 0;
        if (!n) return;
        var ang = n / total * Math.PI * 2;
        if (ang > 0.04) {
          ctx.beginPath();
          ctx.strokeStyle = STATUS[k].color;
          ctx.lineCap = 'butt';
          ctx.arc(cx, cy, r, start + 0.02, start + ang - 0.02);
          ctx.stroke();
        } else {
          ctx.beginPath();
          ctx.strokeStyle = STATUS[k].color;
          ctx.lineWidth = lw;
          ctx.arc(cx, cy, r, start, start + ang);
          ctx.stroke();
        }
        start += ang;
      });
    }
    ctx.beginPath();
    ctx.lineWidth = 1;
    ctx.strokeStyle = 'rgba(255,255,255,.06)';
    ctx.arc(cx, cy, Math.max(2, r - lw / 2 - 3), 0, Math.PI * 2);
    ctx.stroke();
  }

  function renderStatusPanel(servers) {
    var counts = countServers(servers);
    var total = servers.length;
    var rate = total ? (Math.round(counts.online / total * 1000) / 10) : null;
    $('donutRate').textContent = rate == null ? '--' : rate + '%';
    $('statusHint').textContent = total ? ('共 ' + total + ' 台') : '';
    drawDonut(counts, total);
    var box = $('statusLegend');
    box.innerHTML = '';
    STATUS_ORDER.forEach(function (k) {
      var n = counts[k] || 0;
      var li = mk('div', 'li');
      var dot = mk('i');
      dot.style.background = STATUS[k].color;
      li.appendChild(dot);
      li.appendChild(mk('span', '', STATUS[k].label));
      li.appendChild(mk('b', '', String(n)));
      li.appendChild(mk('span', 'pct', total ? Math.round(n / total * 100) + '%' : '0%'));
      box.appendChild(li);
    });
  }

  /* ======================= 角色服务器清单（数据库 / Nginx） ======================= */
  function renderRoles(servers) {
    var groups = [
      { role: 'db', label: '数据库', countId: 'roleDbCount', listId: 'roleDbList' },
      { role: 'nginx', label: 'Nginx', countId: 'roleNginxCount', listId: 'roleNginxList' }
    ];
    var counts = {};
    groups.forEach(function (g) {
      var items = servers.filter(function (s) { return (s.roles || []).indexOf(g.role) >= 0; });
      counts[g.role] = items.length;
      $(g.countId).textContent = items.length;
      var list = $(g.listId);
      list.innerHTML = '';
      if (!items.length) {
        list.appendChild(mk('div', 'roleempty', '暂无标记为' + g.label + '的服务器'));
        return;
      }
      items.forEach(function (s) {
        var st = STATUS[s.status] ? s.status : 'offline';
        var row = mk('div', 'rrow' + (state.selectedId === s.id ? ' sel' : ''));
        row.dataset.id = s.id;
        row.title = s.name + ' · ' + s.ip + ' · ' + STATUS[st].label;
        row.addEventListener('click', function () { selectServer(s.id); });
        row.appendChild(mk('i', 'hb-dot ' + st));
        row.appendChild(mk('span', 'rnm', s.name));
        row.appendChild(mk('span', 'rip', s.ip));
        list.appendChild(row);
      });
    });
    $('rolesHint').textContent = '数据库 ' + counts.db + ' · Nginx ' + counts.nginx;
  }

  /* ======================= 离线 / 异常（紧凑表格，含离线时长） ======================= */
  function renderAlerts(servers) {
    var box = $('alertList');
    var wrap = $('alertWrap');
    var empty = $('alertEmpty');
    box.innerHTML = '';
    state.alertEls = {};
    var bad = servers.filter(function (s) { return s.status && s.status !== 'online'; });
    bad.sort(function (a, b) {
      var oa = ALERT_ORDER[a.status] != null ? ALERT_ORDER[a.status] : 9;
      var ob = ALERT_ORDER[b.status] != null ? ALERT_ORDER[b.status] : 9;
      return (oa - ob) || (a.id - b.id);
    });
    $('alertHint').textContent = bad.length ? (bad.length + ' 台需关注') : '全部在线';
    if (!bad.length) {
      if (wrap) wrap.hidden = true;
      if (empty) empty.hidden = false;
      return;
    }
    if (wrap) wrap.hidden = false;
    if (empty) empty.hidden = true;
    bad.forEach(function (s) {
      var st = STATUS[s.status] ? s.status : 'offline';
      var row = mk('tr', 'arow ' + st + (state.selectedId === s.id ? ' sel' : ''));
      row.dataset.id = s.id;
      row.title = s.name + ' · ' + s.ip + ' · ' + STATUS[st].label;
      row.addEventListener('click', function () { selectServer(s.id); });
      var tdName = mk('td');
      var nm = mk('span', 'an', s.name);
      tdName.appendChild(nm);
      var tdIp = mk('td');
      tdIp.appendChild(mk('span', 'aip', s.ip));
      var tdSt = mk('td', 'ast');
      tdSt.appendChild(mk('span', 'badge ' + st, STATUS[st].label));
      var tdDur = mk('td');
      var dur = mk('span', 'adur', '');
      tdDur.appendChild(dur);
      row.appendChild(tdName); row.appendChild(tdIp); row.appendChild(tdSt); row.appendChild(tdDur);
      box.appendChild(row);
      state.alertEls[s.id] = { el: row, dur: dur, lastSeen: s.last_seen, status: st };
    });
    updateAlertDurations();
  }

  function updateAlertDurations() {
    var now = Math.floor(Date.now() / 1000);
    Object.keys(state.alertEls).forEach(function (id) {
      var r = state.alertEls[id];
      if (!r) return;
      var age = (r.lastSeen != null) ? Math.max(0, now - r.lastSeen) : null;
      r.dur.textContent = age == null ? '从未上报' : fmtDuration(age);
      r.dur.title = age == null ? '尚未收到该服务器心跳' : ('已离线 ' + fmtDuration(age));
    });
  }

  /* ======================= 服务器清单表格 ======================= */
  function buildRow(s) {
    var tr = mk('tr');
    var tdName = mk('td');
    var nc = mk('div', 'namecell');
    var dot = mk('i', 'hb-dot');
    var nm = mk('span', 'nm', s.name);
    var badge = mk('span', 'badge', '');
    nc.appendChild(dot); nc.appendChild(nm); nc.appendChild(badge);
    tdName.appendChild(nc);

    var tdIp = mk('td');
    var ic = mk('div', 'ipcell');
    var ip = mk('span', 'ip', s.ip);
    var ty = mk('span', 'ty', s.type);
    ic.appendChild(ip); ic.appendChild(ty);
    tdIp.appendChild(ic);

    var tdCpu = mk('td');
    var cc = mk('div', 'mc');
    var cpuVal = mk('span', 'mv', '--');
    var cpuBarWrap = mk('div', 'mbar');
    var cpuBar = mk('i');
    cpuBarWrap.appendChild(cpuBar);
    cc.appendChild(cpuVal); cc.appendChild(cpuBarWrap);
    tdCpu.appendChild(cc);

    var tdMem = mk('td');
    var mc = mk('div', 'mc');
    var memVal = mk('span', 'mv', '--');
    var memBarWrap = mk('div', 'mbar');
    var memBar = mk('i');
    memBarWrap.appendChild(memBar);
    mc.appendChild(memVal); mc.appendChild(memBarWrap);
    tdMem.appendChild(mc);

    var tdUp = mk('td');
    var up = mk('span', 'netv up', '--');
    tdUp.appendChild(up);

    var tdDown = mk('td');
    var down = mk('span', 'netv down', '--');
    tdDown.appendChild(down);

    var tdUptime = mk('td');
    var uptime = mk('span', 'upv', '--');
    tdUptime.appendChild(uptime);

    var tdLoad = mk('td');
    var load = mk('span', 'loadv', '--');
    tdLoad.appendChild(load);

    [tdName, tdIp, tdCpu, tdMem, tdUp, tdDown, tdUptime, tdLoad].forEach(function (td) { tr.appendChild(td); });
    tr.addEventListener('click', function () { selectServer(s.id); });
    return {
      tr: tr, dot: dot, nm: nm, badge: badge, ip: ip, ty: ty,
      cpuVal: cpuVal, cpuBar: cpuBar, memVal: memVal, memBar: memBar,
      up: up, down: down, uptime: uptime, load: load
    };
  }

  function setBar(barEl, v, hotAt) {
    if (v == null || !isFinite(v)) { barEl.style.width = '0'; barEl.classList.remove('hot'); return; }
    var w = Math.max(0, Math.min(100, Number(v)));
    barEl.style.width = w + '%';
    barEl.classList.toggle('hot', w >= (hotAt || 85));
  }

  function syncTable(servers) {
    var tbody = $('srvRows');
    var seen = {};
    servers.forEach(function (s) {
      seen[s.id] = true;
      var rec = state.rows[s.id];
      if (!rec) {
        rec = buildRow(s);
        state.rows[s.id] = rec;
        tbody.appendChild(rec.tr);
      }
      var st = STATUS[s.status] ? s.status : 'offline';
      rec.tr.className = (st === 'online' ? 'online' : 'dim') + (state.selectedId === s.id ? ' sel' : '');
      rec.dot.className = 'hb-dot ' + st;
      rec.nm.textContent = s.name;
      rec.nm.title = s.name;
      rec.badge.className = 'badge ' + st;
      rec.badge.textContent = STATUS[st].label;
      rec.ip.textContent = s.ip;
      rec.ty.textContent = s.type;
      var m = s.metrics || null;
      rec.cpuVal.textContent = m ? fmtPct(m.cpu_pct) : '--';
      setBar(rec.cpuBar, m ? m.cpu_pct : null, 85);
      var memPct = null;
      if (m && m.mem_total_kb > 0) memPct = m.mem_used_kb / m.mem_total_kb * 100;
      rec.memVal.textContent = memPct == null ? '--' : fmtPct(memPct);
      setBar(rec.memBar, memPct, 90);
      rec.up.textContent = m ? fmtNetCompact(m.net_tx_kbps) : '--';
      rec.up.title = m ? ('上传速率 ' + fmtNet(m.net_tx_kbps)) : '';
      rec.down.textContent = m ? fmtNetCompact(m.net_rx_kbps) : '--';
      rec.down.title = m ? ('下载速率 ' + fmtNet(m.net_rx_kbps)) : '';
      rec.uptime.textContent = m ? fmtUptimeShort(m.uptime_seconds) : '--';
      rec.uptime.title = m ? ('自上次开机至今：' + fmtUptime(m.uptime_seconds)) : '';
      var loads = m && m.load ? m.load : null;
      rec.load.textContent = loads ? fmtDec2(loads[0]) : '--';
      rec.load.title = loads
        ? ('负载（1/5/15 分钟）：' + fmtDec2(loads[0]) + ' / ' + fmtDec2(loads[1]) + ' / ' + fmtDec2(loads[2]))
        : '';
    });
    Object.keys(state.rows).forEach(function (id) {
      if (!seen[id]) {
        var rec = state.rows[id];
        if (rec && rec.tr && rec.tr.parentNode) rec.tr.parentNode.removeChild(rec.tr);
        delete state.rows[id];
      }
    });
    $('listEmpty').hidden = servers.length > 0;
    $('tblWrap').hidden = servers.length === 0;
    $('listHint').textContent = servers.length
      ? ('共 ' + servers.length + ' 台 · 在线 ' + countServers(servers).online + ' · 点击行查看详情')
      : '';
  }

  /* ======================= 底部：各服务器 Top 5 CPU 饼图轮播 ======================= */
  function computePiePageSize() {
    var grid = $('pieGrid');
    var w = grid ? grid.clientWidth : 0;
    if (!w || w < 10) return 4;
    var gap = 8, minW = 200;  // 每屏最少 3 个、最多 5 个；1366 宽约 4 个，1600 宽约 5 个
    var n = Math.floor((w + gap) / (minW + gap));
    return Math.max(3, Math.min(5, n));
  }

  function drawPie(canvas, procs) {
    var c = prepCanvas(canvas);
    if (!c) return;
    var ctx = c.ctx, w = c.w, h = c.h;
    var cx = w / 2, cy = h / 2, r = Math.min(w, h) / 2 - 2;
    var slices = [];
    var sum = 0;
    (procs || []).forEach(function (p, i) {
      var cv = Number(p.cpu);
      if (!isFinite(cv) || cv <= 0) return;
      sum += cv;
      slices.push({ cpu: cv, color: PIE_COLORS[i] || PIE_COLORS[PIE_COLORS.length - 1] });
    });
    if (sum <= 0) {
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(255,255,255,.08)';
      ctx.fill();
      ctx.lineWidth = 1;
      ctx.strokeStyle = 'rgba(255,255,255,.14)';
      ctx.stroke();
      return;
    }
    var start = -Math.PI / 2;
    slices.forEach(function (s) {
      var ang = (s.cpu / sum) * Math.PI * 2;
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.arc(cx, cy, r, start, start + ang);
      ctx.closePath();
      ctx.fillStyle = s.color;
      ctx.fill();
      ctx.lineWidth = 1;
      ctx.strokeStyle = 'rgba(5,9,16,.85)';
      ctx.stroke();
      start += ang;
    });
    // 顶部高光描边
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.lineWidth = 1;
    ctx.strokeStyle = 'rgba(255,255,255,.16)';
    ctx.stroke();
  }

  function updatePieRotation() {
    var total = (state.topProcs || []).length;
    var pages = Math.max(1, Math.ceil(total / state.piePageSize));
    var key = state.pieIntervalS + ':' + pages;
    if (state.pieTimerKey === key && state.pieTimer) return;
    if (state.pieTimer) { clearInterval(state.pieTimer); state.pieTimer = null; }
    state.pieTimerKey = key;
    if (pages <= 1) return;
    state.pieTimer = setInterval(function () {
      var n = Math.max(1, Math.ceil((state.topProcs || []).length / state.piePageSize));
      if (n <= 1) return;
      state.piePage = (state.piePage + 1) % n;
      renderPies(state.topProcs);
    }, state.pieIntervalS * 1000);
  }

  function renderPies(items) {
    var grid = $('pieGrid');
    var empty = $('pieEmpty');
    if (!grid) return;
    items = items || [];
    var size = computePiePageSize();
    state.piePageSize = size;
    grid.style.setProperty('--cols', String(size));
    var total = items.length;
    var pages = Math.max(1, Math.ceil(total / size));
    if (state.piePage >= pages) state.piePage = 0;
    if (state.piePage < 0) state.piePage = 0;
    var pageItems = items.slice(state.piePage * size, state.piePage * size + size);
    grid.innerHTML = '';
    if (!total) {
      empty.hidden = false;
      grid.hidden = true;
    } else {
      empty.hidden = true;
      grid.hidden = false;
    }
    var pageEl = $('piePage');
    if (pageEl) {
      if (!total) pageEl.textContent = '';
      else if (pages > 1) pageEl.textContent = '第 ' + (state.piePage + 1) + '/' + pages + ' 页 · ' + state.pieIntervalS + ' 秒轮播';
      else pageEl.textContent = total + ' 台在线';
    }
    pageItems.forEach(function (it) {
      var procs = (it.procs || []).slice(0, 5);
      var card = mk('div', 'pie-card' + (String(state.selectedId) === String(it.server_id) ? ' sel' : ''));
      card.dataset.id = it.server_id;
      var tips = [it.name + ' (' + it.ip + ')'];
      if (!procs.length) tips.push('暂无进程快照');
      procs.forEach(function (p, i) {
        tips.push('Top' + (i + 1) + ' ' + (p.name || ('pid ' + p.pid)) + '  ' + fmtPct(p.cpu));
      });
      card.title = tips.join('\n');
      card.addEventListener('click', function () { selectServer(it.server_id); });

      var head = mk('div', 'pie-head');
      head.appendChild(mk('span', 'pie-name', it.name));
      head.appendChild(mk('span', 'pie-ip', it.ip));
      if (procs.length) head.appendChild(mk('span', 'pie-top1', 'Top1 ' + fmtPct(procs[0].cpu)));
      card.appendChild(head);

      var body = mk('div', 'pie-body');
      var wrap = mk('div', 'pie-wrap');
      var canvas = mk('canvas');
      wrap.appendChild(canvas);
      var hasCpu = procs.some(function (p) { var cv = Number(p.cpu); return isFinite(cv) && cv > 0; });
      if (!hasCpu) wrap.appendChild(mk('div', 'pie-empty', procs.length ? 'CPU 0%' : '无快照'));
      body.appendChild(wrap);

      var legend = mk('div', 'pie-legend');
      procs.forEach(function (p, i) {
        var row = mk('div', 'pl');
        var dot = mk('i');
        dot.style.background = PIE_COLORS[i] || PIE_COLORS[PIE_COLORS.length - 1];
        row.appendChild(dot);
        row.appendChild(mk('em', null, p.name || ('pid ' + p.pid)));
        row.appendChild(mk('b', null, fmtPct(p.cpu)));
        legend.appendChild(row);
      });
      if (!procs.length) legend.appendChild(mk('div', 'pl', '暂无进程快照'));
      body.appendChild(legend);
      card.appendChild(body);
      grid.appendChild(card);
      drawPie(canvas, procs);
    });
    updatePieRotation();
  }

  /* ======================= 选中态同步 ======================= */
  function findServer(id) {
    for (var i = 0; i < state.servers.length; i++) {
      if (state.servers[i].id === id) return state.servers[i];
    }
    return null;
  }

  function syncSelection() {
    var id = state.selectedId;
    Object.keys(state.rows).forEach(function (rid) {
      var tr = state.rows[rid].tr;
      var isSel = (String(id) === String(rid));
      if (isSel) tr.classList.add('sel'); else tr.classList.remove('sel');
    });
    Array.prototype.forEach.call(document.querySelectorAll('.rrow,.arow,.pie-card'), function (el) {
      el.classList.toggle('sel', String(el.dataset.id) === String(id));
    });
  }

  /* ======================= 详情：心跳折线 ======================= */
  function recordBeat(ts) {
    if (ts == null || state.selectedId == null) return;
    if (state.hb.added[ts]) return;
    state.hb.liveBeats.push(ts);
    if (state.hb.liveBeats.length > 120) state.hb.liveBeats.shift();
    if (state.hb.loaded && ts > state.hb.queryTo) {
      state.hb.added[ts] = true;
      var b = Math.floor(ts / HB_BUCKET_S) * HB_BUCKET_S;
      state.hb.buckets[b] = (state.hb.buckets[b] || 0) + 1;
    }
  }

  function loadHbHistory(id) {
    var now = Math.floor(Date.now() / 1000);
    var from = now - HB_WINDOW_S;
    api('/api/history/' + id + '?metric=hb&from=' + from + '&to=' + now, { timeout: 7000 }).then(function (d) {
      if (state.selectedId !== id) return;
      var buckets = {};
      ((d && d.points) || []).forEach(function (p) {
        if (p && p[0] != null && p[1] != null) buckets[Number(p[0])] = Number(p[1]);
      });
      var to = now;
      state.hb.queryTo = to;
      // 合并预载请求返回前已收到的实时心跳（晚于查询上界的才不在历史结果中）
      (state.hb.liveBeats || []).forEach(function (ts) {
        if (ts > to && !state.hb.added[ts]) {
          state.hb.added[ts] = true;
          var b = Math.floor(ts / HB_BUCKET_S) * HB_BUCKET_S;
          buckets[b] = (buckets[b] || 0) + 1;
        }
      });
      state.hb.buckets = buckets;
      state.hb.loaded = true;
      drawHb();
    }).catch(function () {
      if (state.selectedId !== id) return;
      state.hb.queryTo = now;
      state.hb.loaded = true;
      drawHb();
    });
  }

  function selectedStatus() {
    var s = findServer(state.selectedId);
    var st = s && STATUS[s.status] ? s.status : 'offline';
    if (st === 'no_key' || st === 'not_instrumented') return st;
    if (state.pulseError) return st;
    if (state.pulseOnline === true) return 'online';
    if (state.pulseOnline === false) return st === 'no_key' || st === 'not_instrumented' ? st : 'offline';
    return st;
  }

  function syncDetailStatus() {
    if (state.selectedId == null) return;
    if ($('detailBody').hidden) return;
    setDetailStatus(selectedStatus());
  }

  function drawHb() {
    var c = prepCanvas($('hbMini'));
    if (!c) return;
    var ctx = c.ctx, w = c.w, h = c.h;
    var msg = $('hbMsg');
    var st = selectedStatus();
    if (st === 'no_key' || st === 'not_instrumented') {
      msg.className = 'cmsg';
      msg.textContent = st === 'no_key' ? '未配置密钥，无心跳数据' : '未接入探针，无心跳数据';
      msg.hidden = false;
      return;
    }
    var now = Math.floor(Date.now() / 1000);
    var from = now - HB_WINDOW_S;
    var to = now + HB_BUCKET_S;
    var buckets = state.hb.buckets || {};
    var startB = Math.floor(from / HB_BUCKET_S) * HB_BUCKET_S;
    var endB = Math.floor(now / HB_BUCKET_S) * HB_BUCKET_S;
    var pts = [], maxV = 0;
    for (var b = startB; b <= endB; b += HB_BUCKET_S) {
      var v = Number(buckets[b] || 0);
      var center = b + HB_BUCKET_S / 2;
      var xr = (center - from) / (to - from);
      if (xr < 0) xr = 0;
      if (xr > 1) xr = 1;
      pts.push({ xr: xr, v: v });
      if (v > maxV) maxV = v;
    }
    var padL = 18, padR = 6, padT = 7, padB = 6;
    var iw = w - padL - padR, ih = h - padT - padB;
    var yMax = Math.max(1, maxV) * 1.25;
    // 网格
    ctx.lineWidth = 1;
    ctx.strokeStyle = 'rgba(255,255,255,.07)';
    for (var g = 0; g <= 2; g++) {
      var gy = padT + ih * g / 2;
      ctx.beginPath(); ctx.moveTo(padL, gy); ctx.lineTo(w - padR, gy); ctx.stroke();
    }
    ctx.fillStyle = '#5d7292';
    ctx.font = '8px monospace';
    ctx.textAlign = 'right';
    ctx.fillText(String(Math.round(Math.max(1, maxV))), padL - 3, padT + 7);
    ctx.fillText('0', padL - 3, padT + ih + 2);
    ctx.textAlign = 'left';
    ctx.fillText('60s 前', padL + 1, h - 1);
    ctx.textAlign = 'right';
    ctx.fillText('现在', w - padR, h - 1);

    function px(p) { return padL + p.xr * iw; }
    function py(p) { return padT + ih - (p.v / yMax) * ih; }

    if (maxV === 0 && state.hb.loaded) {
      msg.className = 'cmsg';
      msg.textContent = st === 'offline' ? '近 60 秒无心跳（服务器离线）' : '近 60 秒暂无心跳记录';
      msg.hidden = false;
      return;
    }
    msg.hidden = true;

    // 面积填充
    if (pts.length > 1) {
      var grad = ctx.createLinearGradient(0, padT, 0, padT + ih);
      grad.addColorStop(0, 'rgba(75,224,139,.26)');
      grad.addColorStop(1, 'rgba(75,224,139,0)');
      ctx.beginPath();
      ctx.moveTo(px(pts[0]), padT + ih);
      pts.forEach(function (p) { ctx.lineTo(px(p), py(p)); });
      ctx.lineTo(px(pts[pts.length - 1]), padT + ih);
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();
    }
    // 折线
    ctx.beginPath();
    pts.forEach(function (p, i) {
      if (i === 0) ctx.moveTo(px(p), py(p));
      else ctx.lineTo(px(p), py(p));
    });
    ctx.strokeStyle = '#4be08b';
    ctx.lineWidth = 1.8;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.shadowColor = 'rgba(75,224,139,.65)';
    ctx.shadowBlur = 5;
    ctx.stroke();
    ctx.shadowBlur = 0;
    // 数据点
    pts.forEach(function (p) {
      if (p.v <= 0) return;
      ctx.beginPath();
      ctx.arc(px(p), py(p), 2, 0, Math.PI * 2);
      ctx.fillStyle = '#0b1526';
      ctx.fill();
      ctx.strokeStyle = '#4be08b';
      ctx.lineWidth = 1.2;
      ctx.stroke();
    });
  }

  /* ======================= 详情：网络折线 ======================= */
  function pruneNet() {
    var cutoff = Math.floor(Date.now() / 1000) - NET_WINDOW_S - 30;
    Object.keys(state.net.map).forEach(function (k) {
      if (Number(k) < cutoff) delete state.net.map[k];
    });
  }

  function loadNetHistory(id) {
    var now = Math.floor(Date.now() / 1000);
    var from = now - NET_WINDOW_S;
    Promise.all([
      api('/api/history/' + id + '?metric=rx&from=' + from + '&to=' + now, { timeout: 8000 }).catch(function () { return null; }),
      api('/api/history/' + id + '?metric=tx&from=' + from + '&to=' + now, { timeout: 8000 }).catch(function () { return null; })
    ]).then(function (res) {
      if (state.selectedId !== id) return;
      var rx = (res[0] && res[0].points) || [];
      var tx = (res[1] && res[1].points) || [];
      var map = {};
      rx.forEach(function (p) {
        var t = Number(p[0]);
        if (!map[t]) map[t] = { rx: 0, tx: 0 };
        map[t].rx = Number(p[1]) || 0;
      });
      tx.forEach(function (p) {
        var t = Number(p[0]);
        if (!map[t]) map[t] = { rx: 0, tx: 0 };
        map[t].tx = Number(p[1]) || 0;
      });
      // 保留预载期间由实时详情写入的更新点
      Object.keys(state.net.map).forEach(function (k) {
        if (!map[k]) map[k] = state.net.map[k];
      });
      state.net.map = map;
      state.net.loaded = true;
      pruneNet();
      drawNet();
    });
  }

  function addLiveNet(m) {
    if (!m || m.ts == null) return;
    state.net.map[Number(m.ts)] = {
      rx: Number(m.net_rx_kbps) || 0,
      tx: Number(m.net_tx_kbps) || 0
    };
    pruneNet();
  }

  function drawNet() {
    var c = prepCanvas($('netMini'));
    if (!c) return;
    var ctx = c.ctx, w = c.w, h = c.h;
    var msg = $('netMsg');
    var st = selectedStatus();
    if (st === 'no_key' || st === 'not_instrumented') {
      msg.className = 'cmsg';
      msg.textContent = st === 'no_key' ? '未配置密钥，无网络数据' : '未接入探针，无网络数据';
      msg.hidden = false;
      return;
    }
    var now = Math.floor(Date.now() / 1000);
    var from = now - NET_WINDOW_S;
    var tsList = Object.keys(state.net.map).map(Number).filter(function (t) {
      return t >= from - 5 && t <= now + 5;
    }).sort(function (a, b) { return a - b; });
    if (!tsList.length) {
      msg.className = 'cmsg';
      msg.textContent = st === 'offline' ? '近 10 分钟无网络采样' : '等待网络采样数据…';
      msg.hidden = false;
      setText('netRxLatest', '--');
      setText('netTxLatest', '--');
      return;
    }
    msg.hidden = true;
    var series = tsList.map(function (t) { return { t: t, rx: state.net.map[t].rx, tx: state.net.map[t].tx }; });
    var last = series[series.length - 1];
    setText('netRxLatest', fmtNet(last.rx));
    setText('netTxLatest', fmtNet(last.tx));
    var maxV = 0;
    series.forEach(function (pt) {
      if (pt.rx > maxV) maxV = pt.rx;
      if (pt.tx > maxV) maxV = pt.tx;
    });
    if (maxV <= 0) {
      msg.className = 'cmsg';
      msg.textContent = '近 10 分钟网络速率为 0';
      msg.hidden = false;
    }
    var padL = 42, padR = 8, padT = 8, padB = 14;
    var iw = w - padL - padR, ih = h - padT - padB;
    var yMax = Math.max(1, maxV) * 1.2;
    ctx.lineWidth = 1;
    ctx.strokeStyle = 'rgba(255,255,255,.07)';
    for (var g = 0; g <= 2; g++) {
      var gy = padT + ih * g / 2;
      ctx.beginPath(); ctx.moveTo(padL, gy); ctx.lineTo(w - padR, gy); ctx.stroke();
    }
    ctx.fillStyle = '#5d7292';
    ctx.font = '9px monospace';
    ctx.textAlign = 'right';
    ctx.fillText(fmtNetCompact(yMax), padL - 4, padT + 8);
    ctx.fillText(fmtNetCompact(yMax / 2), padL - 4, padT + ih / 2 + 3);
    ctx.fillText('0', padL - 4, padT + ih + 3);
    ctx.textAlign = 'left';
    ctx.fillText('10 分钟前', padL + 2, h - 2);
    ctx.textAlign = 'right';
    ctx.fillText('现在', w - padR, h - 2);

    function px(pt) { return padL + Math.max(0, Math.min(1, (pt.t - from) / NET_WINDOW_S)) * iw; }
    function py(v) { return padT + ih - (Math.max(0, v) / yMax) * ih; }

    function drawLine(key, color, fill) {
      ctx.beginPath();
      series.forEach(function (pt, i) {
        var x = px(pt), y = py(pt[key]);
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.6;
      ctx.lineJoin = 'round';
      ctx.shadowColor = color;
      ctx.shadowBlur = 4;
      ctx.stroke();
      ctx.shadowBlur = 0;
      if (fill && series.length > 1) {
        ctx.beginPath();
        ctx.moveTo(px(series[0]), padT + ih);
        series.forEach(function (pt) { ctx.lineTo(px(pt), py(pt[key])); });
        ctx.lineTo(px(series[series.length - 1]), padT + ih);
        ctx.closePath();
        ctx.fillStyle = fill;
        ctx.fill();
      }
      // 最新点
      var lp = series[series.length - 1];
      ctx.beginPath();
      ctx.arc(px(lp), py(lp[key]), 2.2, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
    }
    drawLine('rx', '#38dbe8', 'rgba(56,219,232,.10)');
    drawLine('tx', '#b98cff', null);
  }

  /* ======================= 详情：头部/指标/扩展信息 ======================= */
  function setDetailStatus(st) {
    if (!STATUS[st]) st = 'offline';
    $('dStripe').className = 'stripe ' + st;
    $('dDot').className = 'hb-dot ' + st;
    $('dBadge').className = 'badge ' + st;
    $('dBadge').textContent = STATUS[st].label;
  }

  function setExt(id, val) {
    var n = $(id);
    if (!n) return;
    if (val == null || val === '') { n.textContent = '—'; n.classList.add('miss'); }
    else { n.textContent = val; n.classList.remove('miss'); }
  }

  function refreshLastSeenText() {
    var el = $('dLast');
    if (!el) return;
    var ts = null;
    var d = state.detail;
    if (d && d.server && d.server.last_seen != null) ts = d.server.last_seen;
    else if (state.lastPulseSeen != null) ts = state.lastPulseSeen;
    if (ts == null) { el.textContent = '从未上报'; return; }
    var age = Math.max(0, Math.floor(Date.now() / 1000) - ts);
    el.textContent = '最近上报 ' + fmtDuration(age) + ' 前';
  }

  function updatePulseUi() {
    var el = $('dPulse');
    if (!el) return;
    var online = state.pulseOnline;
    if (state.pulseError) {
      el.className = 'pulse bad';
      el.textContent = '监测连接中断，正在重试…';
      return;
    }
    if (online === true) {
      var age = state.lastPulseSeen != null ? Math.max(0, Math.floor(Date.now() / 1000) - state.lastPulseSeen) : 0;
      el.className = 'pulse ok';
      el.textContent = '心跳正常 · ' + age + ' 秒前';
    } else if (state.lastPulseSeen != null) {
      var age2 = Math.max(0, Math.floor(Date.now() / 1000) - state.lastPulseSeen);
      el.className = 'pulse bad';
      el.textContent = '心跳中断 · 已 ' + fmtDuration(age2);
    } else {
      el.className = 'pulse bad';
      el.textContent = '尚未收到心跳';
    }
  }

  function applyDetail(d) {
    state.detail = d;
    var s = d.server || {};
    var m = d.metrics || null;
    $('dName').textContent = s.name || '--';
    $('dIp').textContent = s.ip || '--';
    $('dType').textContent = s.type || '--';
    setDetailStatus(selectedStatus());
    setExt('xHost', s.hostname);
    setExt('xOs', s.os);
    setExt('xKernel', s.kernel);
    setExt('xArch', s.cpu_arch);
    setExt('xModel', s.cpu_model);
    setExt('xVendor', s.cpu_vendor);
    refreshLastSeenText();

    if (!m) {
      setText('dCpu', '--'); setText('dMem', '--');
      setBar($('dCpuBar'), null); setBar($('dMemBar'), null);
      setText('dMemSub', '');
      setText('dRx', '--'); setText('dTx', '--');
      setText('dInfo', '等待探针上报采样数据…');
      drawHb();
      drawNet();
      return;
    }
    setText('dCpu', fmtPct(m.cpu_pct));
    setBar($('dCpuBar'), m.cpu_pct, 85);
    var memPct = m.mem_total_kb > 0 ? m.mem_used_kb / m.mem_total_kb * 100 : null;
    setText('dMem', memPct == null ? '--' : fmtPct(memPct));
    setBar($('dMemBar'), memPct, 90);
    setText('dMemSub', m.mem_total_kb > 0 ? (fmtKB(m.mem_used_kb) + ' / ' + fmtKB(m.mem_total_kb)) : '');
    setText('dRx', fmtNet(m.net_rx_kbps));
    setText('dTx', fmtNet(m.net_tx_kbps));
    var loads = m.load || [];
    $('dInfo').textContent =
      (m.cpu_cores != null ? m.cpu_cores + ' 核' : '-- 核') +
      ' · 负载 ' + fmtDec2(loads[0]) + ' / ' + fmtDec2(loads[1]) + ' / ' + fmtDec2(loads[2]) +
      ' · 运行时长 ' + fmtUptime(m.uptime_seconds);
    addLiveNet(m);
    drawHb();
    drawNet();
  }

  function applyServerHeader(s) {
    if (!s) return;
    var txt = '服务器详情（已选中 ' + s.name + ' ' + s.ip + '）';
    $('detailTitle').textContent = txt;
    $('detailTitle').title = txt;
  }

  /* ======================= 选中 / 取消选中 ======================= */
  function detailTick() {
    var id = state.selectedId;
    if (id == null) return;
    if (state.inFlight.detail) return;
    state.inFlight.detail = true;
    api('/api/live/' + id, { timeout: 5000 }).then(function (d) {
      if (state.selectedId !== id) return;
      applyDetail(d);
    }).catch(function (err) {
      if (err && err.message === 'unauth') return;
    }).then(function () {
      state.inFlight.detail = false;
    });
  }

  function pulseTick() {
    var id = state.selectedId;
    if (id == null) return;
    if (state.inFlight.pulse) return;
    state.inFlight.pulse = true;
    api('/api/live/' + id + '/pulse', { timeout: 3000 }).then(function (d) {
      if (state.selectedId !== id) return;
      var prev = state.pulseOnline;
      var wasErr = state.pulseError;
      state.pulseError = false;
      state.pulseOnline = !!d.online;
      state.lastPulseSeen = d.last_seen;
      if (d.last_seen != null && d.last_seen !== state.lastRecordedSeen) {
        state.lastRecordedSeen = d.last_seen;
        recordBeat(d.last_seen);
        drawHb();
      }
      updatePulseUi();
      refreshLastSeenText();
      syncDetailStatus();
      // 心跳状态变化（在线↔离线）时立即触发一次全量刷新，联动表格/顶部 KPI/链路/Top5
      if (prev !== state.pulseOnline || wasErr) liveTick();
    }).catch(function (err) {
      if (state.selectedId !== id) return;
      if (err && err.message === 'unauth') return;
      state.pulseError = true;
      updatePulseUi();
      syncDetailStatus();
    }).then(function () {
      state.inFlight.pulse = false;
    });
  }

  function stopDetailTimers() {
    if (state.detailTimer) { clearInterval(state.detailTimer); state.detailTimer = null; }
    if (state.pulseTimer) { clearInterval(state.pulseTimer); state.pulseTimer = null; }
    if (state.chartTimer) { clearInterval(state.chartTimer); state.chartTimer = null; }
  }

  function selectServer(id) {
    var s = findServer(id);
    if (!s) return;
    state.selectedId = s.id;
    state.detail = null;
    state.hb = emptyHb();
    state.net = { map: {}, loaded: false };
    state.pulseOnline = null;
    state.pulseError = false;
    state.lastPulseSeen = s.last_seen != null ? s.last_seen : null;
    state.lastRecordedSeen = null;

    $('detailPh').hidden = true;
    $('detailBody').hidden = false;
    applyServerHeader(s);
    // 先重置展示，等待详情返回
    $('dName').textContent = s.name;
    $('dIp').textContent = s.ip;
    $('dType').textContent = s.type;
    setDetailStatus(s.status);
    setText('dCpu', '--'); setText('dMem', '--'); setText('dRx', '--'); setText('dTx', '--');
    setText('dPulse', '--'); $('dPulse').className = 'pulse';
    setText('dMemSub', ''); $('dInfo').textContent = '加载中…';
    setBar($('dCpuBar'), null); setBar($('dMemBar'), null);
    setExt('xHost', s.hostname); setExt('xOs', s.os); setExt('xKernel', s.kernel);
    setExt('xArch', s.cpu_arch); setExt('xModel', s.cpu_model); setExt('xVendor', s.cpu_vendor);
    $('netRxLatest').textContent = '--'; $('netTxLatest').textContent = '--';
    $('hbMsg').hidden = true; $('netMsg').hidden = true;
    refreshLastSeenText();

    syncSelection();
    if (linkGraph) linkGraph.setSelected(s.ip);
    if (modalGraph) modalGraph.setSelected(s.ip);

    stopDetailTimers();
    detailTick();
    pulseTick();
    state.detailTimer = setInterval(detailTick, 2000);
    state.pulseTimer = setInterval(pulseTick, 1000);
    state.chartTimer = setInterval(function () { drawHb(); drawNet(); }, 1000);
    loadHbHistory(s.id);
    loadNetHistory(s.id);
  }

  function deselect() {
    state.selectedId = null;
    state.detail = null;
    stopDetailTimers();
    $('detailTitle').textContent = '服务器详情';
    $('detailTitle').title = '';
    $('detailBody').hidden = true;
    $('detailPh').hidden = false;
    syncSelection();
    if (linkGraph) linkGraph.setSelected(null);
    if (modalGraph) modalGraph.setSelected(null);
  }

  /* ======================= 总渲染与实时轮询 ======================= */
  function renderAll() {
    var servers = state.servers;
    renderKpis(servers);
    renderStatusPanel(servers);
    renderRoles(servers);
    renderAlerts(servers);
    syncTable(servers);
    renderPies(state.topProcs);
    if (state.selectedId != null) {
      var sel = findServer(state.selectedId);
      if (sel) applyServerHeader(sel);
    }
    syncDetailStatus();
    syncSelection();
  }

  function setConnectionError(on, err) {
    state.connectionLost = !!on;
    document.body.classList.toggle('stale', state.connectionLost);
    $('connErr').hidden = !on;
    if (on) {
      $('connErrText').textContent =
        '实时数据连接中断（' + (err && err.message ? err.message : '网络异常') + '），页面显示可能已过期，正在自动重试…';
    }
  }

  function liveTick() {
    if (state.inFlight.live) return;
    state.inFlight.live = true;
    Promise.all([
      api('/api/live', { timeout: 5000 }).then(
        function (d) { return { ok: true, data: d }; },
        function (err) { return { ok: false, error: err }; }),
      api('/api/overview/top-procs', { timeout: 5000 }).then(
        function (d) { return d; }, function () { return null; }),
      api('/api/overview/links', { timeout: 5000 }).then(
        function (d) { return d; }, function () { return null; })
    ]).then(function (res) {
      var live = res[0];
      if (!live.ok) {
        if (live.error && live.error.message === 'unauth') return;
        setConnectionError(true, live.error);
        return;
      }
      var d = live.data;
      state.servers = (d && d.servers) || [];
      if (res[1] && Array.isArray(res[1].items)) state.topProcs = res[1].items;
      setConnectionError(false);
      var now = new Date();
      $('updTime').textContent = pad2(now.getHours()) + ':' + pad2(now.getMinutes()) + ':' + pad2(now.getSeconds());
      if (state.selectedId != null && !findServer(state.selectedId)) deselect();
      renderAll();
      // 链路图更新放在其它区域渲染之后并单独容错：图异常绝不影响实时状态刷新
      if (res[2]) {
        state.linksData = res[2];
        if (linkGraph) {
          try { linkGraph.setData(res[2]); } catch (e) { /* ignore graph render error */ }
        }
        var lgm = $('lgModal');
        if (modalGraph && lgm && !lgm.hidden) {
          try { modalGraph.setData(res[2]); } catch (e) { /* ignore modal graph error */ }
        }
      }
      if (!state.hasAutoSelected && state.servers.length) {
        state.hasAutoSelected = true;
        var online = state.servers.filter(function (s) { return s.status === 'online'; });
        var pick = online.length ? online[0] : state.servers[0];
        selectServer(pick.id);
      }
    }).catch(function (err) {
      if (err && err.message === 'unauth') return;
      setConnectionError(true, err);
    }).then(function () {
      state.inFlight.live = false;
    });
  }

  /* ======================= 正反链图放大弹窗 ======================= */
  function currentSelectedIp() {
    var s = findServer(state.selectedId);
    return s ? s.ip : null;
  }

  function openLinkModal() {
    var modal = $('lgModal');
    if (!modal) return;
    if (!modalGraph && window.LMonitorServerLinkGraph && $('linkGraphModal')) {
      modalGraph = window.LMonitorServerLinkGraph.create({
        wrap: $('linkGraphModal'),
        onSelect: function (id) { selectServer(id); }
      });
    }
    if (modalGraph) {
      try {
        if (linkGraph && linkGraph.getFilter && modalGraph.setFilter) modalGraph.setFilter(linkGraph.getFilter());
        if (state.linksData) modalGraph.setData(state.linksData);
        modalGraph.setSelected(currentSelectedIp());
      } catch (e) { /* ignore graph error */ }
    }
    modal.hidden = false;
    requestAnimationFrame(function () { if (modalGraph) modalGraph.resize(); });
  }

  function closeLinkModal() {
    var modal = $('lgModal');
    if (modal) modal.hidden = true;
  }

  function initLinkModal() {
    var modal = $('lgModal');
    var box = $('lgModalBox');
    var handle = $('lgModalResize');
    if (!modal || !box || !handle) return;
    if ($('lgModalClose')) $('lgModalClose').addEventListener('click', closeLinkModal);
    // 仅允许点击右上角 ✕ 关闭弹窗：点击遮罩、按 Esc 均不关闭，避免拖拽调整大小时误触关闭
    // 拖动右下角改变弹窗大小，图会随容器尺寸自动重排（ResizeObserver）
    handle.addEventListener('mousedown', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      var rect = box.getBoundingClientRect();
      var drag = { x: ev.clientX, y: ev.clientY, w: rect.width, h: rect.height };
      document.body.style.userSelect = 'none';
      function onMove(e) {
        var maxW = window.innerWidth * 0.96, maxH = window.innerHeight * 0.94;
        var minW = Math.min(620, window.innerWidth * 0.94), minH = Math.min(420, window.innerHeight * 0.88);
        var nw = Math.max(minW, Math.min(maxW, drag.w + (e.clientX - drag.x)));
        var nh = Math.max(minH, Math.min(maxH, drag.h + (e.clientY - drag.y)));
        box.style.width = Math.round(nw) + 'px';
        box.style.height = Math.round(nh) + 'px';
      }
      function onUp() {
        document.body.style.userSelect = '';
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
      }
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });
  }

  /* ======================= 初始化 ======================= */
  function init() {
    $('btnLogout').addEventListener('click', function () {
      $('btnLogout').disabled = true;
      api('/api/auth/logout', { method: 'POST', timeout: 4000 }).catch(function () {}).then(function () {
        location.href = '/login';
      });
    });
    api('/api/auth/me', { timeout: 4000 }).then(function (me) {
      if (me && me.user) $('who').textContent = '当前用户：' + (me.user.display_name || me.user.username);
    }).catch(function () {});

    // 饼图轮播间隔（10/20 秒可切换，记忆在 localStorage）
    function syncPieButtons() {
      Array.prototype.forEach.call(document.querySelectorAll('.pie-ctrl [data-pie-sec]'), function (btn) {
        btn.classList.toggle('active', Number(btn.getAttribute('data-pie-sec')) === state.pieIntervalS);
      });
    }
    try {
      var savedSec = parseInt(localStorage.getItem(PIE_INTERVAL_KEY), 10);
      if (savedSec === 10 || savedSec === 20) state.pieIntervalS = savedSec;
    } catch (e) {}
    Array.prototype.forEach.call(document.querySelectorAll('.pie-ctrl [data-pie-sec]'), function (btn) {
      btn.addEventListener('click', function () {
        var sec = Number(btn.getAttribute('data-pie-sec'));
        if (sec !== 10 && sec !== 20) return;
        state.pieIntervalS = sec;
        try { localStorage.setItem(PIE_INTERVAL_KEY, String(sec)); } catch (e) {}
        state.pieTimerKey = '';
        syncPieButtons();
        renderPies(state.topProcs);
      });
    });
    syncPieButtons();

    initLinkModal();
    if ($('btnLinkExpand')) $('btnLinkExpand').addEventListener('click', openLinkModal);
    if (window.LMonitorServerLinkGraph && $('linkGraph')) {
      linkGraph = window.LMonitorServerLinkGraph.create({
        wrap: $('linkGraph'),
        onSelect: function (id) { selectServer(id); },
        onOpen: openLinkModal
      });
    }

    window.addEventListener('resize', function () {
      renderStatusPanel(state.servers);
      renderPies(state.topProcs);
      drawHb();
      drawNet();
      if (linkGraph) linkGraph.resize();
    });

    liveTick();
    setInterval(liveTick, 2000);
    // 每秒刷新离线时长、最近上报时长等相对时间（离线时长实时递增）
    setInterval(function () {
      updateAlertDurations();
      refreshLastSeenText();
      if (state.selectedId != null) updatePulseUi();
    }, 1000);
  }

  init();
})();
