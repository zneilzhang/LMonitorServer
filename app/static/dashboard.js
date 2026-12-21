/* LMonitorServer 实时看板（M3 / v1.2）。
 * 数据节奏（architecture.md 11.6，冻结）：
 *   /api/live          全量快照，2s 轮询；
 *   /api/live/{id}     单机详情 + Top5 进程，选中时 2s；
 *   /api/live/{id}/pulse  轻量心跳，选中时 1s，驱动 Canvas 心电图（横向滚动）；
 *   /api/history/{id}  选中时按 rx/tx 各拉一次最近 10 分钟，填充网络双折线初始数据。
 * 无第三方依赖，纯 Canvas 2D。接口不可达时降级提示，不白屏。
 */
(function () {
  'use strict';

  /* ---------- 常量 ---------- */
  var TYPE_LABELS = {
    openeuler: 'OpenEuler', ubuntu: 'Ubuntu', centos: 'CentOS', macos: 'macOS',
    windows: 'Windows', android: 'Android', harmonyos: '鸿蒙'
  };
  var STATUS_LABELS = { online: '在线', offline: '离线', no_key: '密钥未配置', not_instrumented: '未接入探针' };
  /* 卡片/详情状态色：online 绿、offline 红、no_key 灰、not_instrumented 灰 */
  var STATUS_COLORS = { online: '#4be08b', offline: '#ff8f8f', no_key: '#9fb0c9', not_instrumented: '#9fb0c9' };
  /* 心跳指示灯原因说明（title）：online 的说明按实测间隔动态生成 */
  var DOT_HINTS = {
    offline: '离线：超过 15 秒未上报',
    no_key: '密钥未配置：请在「服务器管理」新增服务器或轮换密钥',
    not_instrumented: '未接入探针：该类型本期仅登记，暂不采集'
  };

  var POLL_LIVE_MS = 2000;      // /api/live
  var POLL_LINKS_MS = 2000;     // /api/overview/links（v1.6 正/反链图）
  var POLL_DETAIL_MS = 2000;    // /api/live/{id}
  var POLL_PULSE_MS = 1000;      // /api/live/{id}/pulse
  var FETCH_TIMEOUT_MS = 8000;  // 单次请求超时

  /* 心跳指示灯：翻转间隔 = 该服务器实测上报间隔（连续两次 last_seen 差值），夹在 1–10 秒 */
  var DOT_DEFAULT_S = 5;        // 未知（首次上线/仅一次 last_seen）时默认 5 秒
  var DOT_MIN_S = 1;
  var DOT_MAX_S = 10;

  /* 左右分栏拖拽：宽度约束与 localStorage 键 */
  var SPLIT_KEY = 'lmonitorserver.split';
  var SPLIT_DEFAULT = 340;
  var SPLIT_MIN = 200;
  var SPLIT_MAX = 480;
  var RIGHT_MIN = 360;

  var HB_WIN_S = 12;            // 心跳画布可视秒数
  var HB_BEAT_MS = 900;         // 一次搏动波形时长

  /* 网络双折线（rx 青 / tx 紫） */
  var NET_WIN_S = 300;          // 横向滚动窗口：最近 5 分钟
  var NET_HISTORY_S = 600;      // 初始历史：最近 10 分钟
  var NET_KEEP_S = 1800;        // 内存中保留 30 分钟，超出丢弃
  var NET_COLOR_RX = '#38dbe8';
  var NET_COLOR_TX = '#b98cff';

  /* v2.0：分组看板 / 外网快照 / 快捷登录 */
  var POLL_EXTERNAL_MS = 5000;   // /api/external/live 外网快照轮询
  var SCOPE_KEY = 'lmonitorserver.scope';
  var EXT_TREND_H = 112;

  /* ---------- 状态 ---------- */
  var state = {
    servers: [],            // /api/live 最新快照
    map: {},                // id -> server
    selectedId: null,       // 当前选中的内网服务器
    hasData: false,         // 是否成功拿到过 /api/live
    liveErr: false,         // 最近一次全量请求是否失败
    pulse: null,            // 最近一次 pulse 响应
    detailLoaded: false,    // 当前选中是否已收到 /api/live/{id} 响应
    detailTs: null,         // 最近一次详情的 metrics.ts（用于跳过重复详情请求）
    role: 'admin',          // /api/auth/me 角色；缺省按 admin
    username: '',
    scope: 'all',           // all | internal | external（localStorage 记忆）
    collapsed: {},          // groupKey -> true 折叠
    cred: null,             // 当前内网服务器的凭据状态
    credErr: '',
    ext: { sites: [], hasData: false, err: false, supported: true },
    extSel: null,           // { siteKey, id } 当前选中的外网服务器
    extDetail: null,
    extRange: '24h',
    extTrendSeq: 0,
    rdp: null
  };
  var hb = { beats: [], online: false, running: false, raf: 0 }; // beats：每次在线 pulse 的时刻（ms）
  var net = { id: null, rx: [], tx: [], loading: false, timer: 0, raf: 0 }; // rx/tx：[[ts, kb/s], ...] 按 ts 升序
  var dotRec = {};        // id -> { lastSeen, interval, phase, timer }：心跳灯实测间隔与相位

  var el = {};          // 静态骨架引用
  var refs = {};        // 详情面板内部引用
  var extRefs = {};     // 外网快照详情内部引用
  var cardMap = {};     // id -> 卡片内部引用（增量更新，避免整格重建闪烁）
  var detailBuilt = false;
  var extBuilt = false;
  var extSig = '';      // 外网分组渲染签名，避免每 5s 重建 DOM
  var pollers = { live: null, links: null, detail: null, pulse: null, external: null };
  var linkGraph = null;       // v1.6 服务器 IP 正/反链图组件
  var splitW = SPLIT_DEFAULT; // 逻辑左栏宽度（窄屏切换后仍能恢复）
  var term = null;            // 当前 Web SSH 终端会话

  function $(id) { return document.getElementById(id); }

  /* ================= fetch 封装 =================
   * 401 → 跳 /login；超时/网络异常转可读错误；业务错误带 status。
   * opts.boot：消费服务端内联在 HTML 里的同一 URL 数据（window.__BOOT__），
   * 首屏因此不再为此发请求；没有内联数据（如直接打开静态文件）时自动回落到常规 fetch。 */
  function api(path, opts) {
    opts = opts || {};
    opts.credentials = 'same-origin';
    var ctrl = null, timer = null, timedOut = false;
    if (opts.boot && window.__BOOT__ &&
        Object.prototype.hasOwnProperty.call(window.__BOOT__, path)) {
      var inlined = window.__BOOT__[path];
      delete window.__BOOT__[path]; // 内联数据只消费一次，之后一律走真实接口（含 2s/5s 轮询）
      return Promise.resolve(inlined);
    }
    if (typeof AbortController === 'function') {
      ctrl = new AbortController();
      opts.signal = ctrl.signal;
      timer = setTimeout(function () { timedOut = true; ctrl.abort(); }, opts.timeout || FETCH_TIMEOUT_MS);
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
      var netErr = new Error(timedOut ? '请求超时，接口未在预期时间内返回' : '网络异常，接口暂不可达');
      netErr.network = true;
      netErr.timeout = timedOut;
      throw netErr;
    });
  }

  /* 按需加载静态脚本：只请求一次，失败不阻塞主看板 */
  var scriptPending = {};
  function loadScript(src) {
    if (scriptPending[src]) return scriptPending[src];
    scriptPending[src] = new Promise(function (resolve, reject) {
      var s = document.createElement('script');
      s.src = src;
      s.async = true;
      s.onload = function () { resolve(); };
      s.onerror = function () { reject(new Error('脚本加载失败：' + src)); };
      document.head.appendChild(s);
    });
    return scriptPending[src];
  }

  /* 空闲调度：首屏渲染完成后再做非关键工作，避免和首屏抢主线程 */
  var idle = window.requestIdleCallback || function (fn) {
    return setTimeout(function () { fn({ timeRemaining: function () { return 8; } }); }, 1);
  };

  /* 首屏卡片已经渲染完成 → 才允许加载链路图/错误日志采集等非关键脚本。
   * 这些脚本原先和首屏同时抢一张连接与主线程，还会把 load 事件拖后；改为「首屏出卡 +
   * load 之后再空闲加载」，视觉结果不变，首屏关键路径上只剩 HTML 与 dashboard.js。 */
  var firstCardsDone = false;
  var firstCardsQueue = [];
  function afterFirstCards(fn) {
    if (firstCardsDone) { fn(); return; }
    firstCardsQueue.push(fn);
  }
  function markFirstCards() {
    if (firstCardsDone) return;
    firstCardsDone = true;
    var queue = firstCardsQueue;
    firstCardsQueue = [];
    function run() { queue.forEach(function (fn) { fn(); }); }
    if (document.readyState === 'complete') run();
    else window.addEventListener('load', run);
  }

  /* ================= 轮询器 =================
   * 上一次完成后隔 interval 再排下一次，避免请求堆叠；stop() 可撤销。 */
  function makePoller(fn, interval) {
    var stopped = false, timer = null, running = false, first = true;
    function tick() {
      if (stopped) return;
      if (running) { timer = setTimeout(tick, interval); return; }
      // 后台标签页跳过轮询（首轮照常执行，避免后台标签页一直空着）
      if (document.hidden && !first) { timer = setTimeout(tick, interval); return; }
      first = false;
      running = true;
      Promise.resolve().then(fn).catch(function () { /* 各 loader 自行消化 */ })
        .then(function () {
          running = false;
          if (!stopped) timer = setTimeout(tick, interval);
        });
    }
    tick();
    return {
      stop: function () {
        stopped = true;
        if (timer) clearTimeout(timer);
      }
    };
  }

  function stopPoller(key) {
    if (pollers[key]) { pollers[key].stop(); pollers[key] = null; }
  }

  /* ================= 格式化 ================= */
  function fmtPct(v) {
    if (v == null || isNaN(v)) return '—';
    return (Math.round(v * 10) / 10).toFixed(1) + '%';
  }
  function fmtKb(kb) { // 内存 KB → 自动 G/M
    if (kb == null || isNaN(kb)) return '—';
    if (kb >= 1048576) return (kb / 1048576).toFixed(1) + 'G';
    if (kb >= 1024) return (kb / 1024).toFixed(0) + 'M';
    return Math.round(kb) + 'K';
  }
  function fmtMemPair(used, total) { // used / total
    var u = fmtKb(used), t = fmtKb(total);
    if (u === '—' && t === '—') return '—';
    return u + ' / ' + t;
  }
  function fmtNet(kbps) { // 网速 kb/s 自动换算 Mb/Gb
    if (kbps == null || isNaN(kbps)) return '—';
    if (kbps >= 1048576) return (kbps / 1048576).toFixed(2) + 'Gb/s';
    if (kbps >= 1024) return (kbps / 1024).toFixed(1) + 'Mb/s';
    if (kbps >= 100) return Math.round(kbps) + 'kb/s';
    return (Math.round(kbps * 10) / 10).toFixed(1) + 'kb/s';
  }
  function fmtUptime(s) { // 天 时 分
    if (s == null || isNaN(s)) return '—';
    s = Math.floor(s);
    if (s < 60) return s + ' 秒';
    var d = Math.floor(s / 86400);
    var h = Math.floor((s % 86400) / 3600);
    var m = Math.floor((s % 3600) / 60);
    if (d > 0) return d + ' 天 ' + h + ' 小时 ' + m + ' 分';
    if (h > 0) return h + ' 小时 ' + m + ' 分';
    return m + ' 分钟';
  }
  function fmtDec(v) {
    if (v == null || isNaN(v)) return '—';
    return String(Math.round(v * 10) / 10);
  }
  function relTime(ts) {
    if (!ts) return '从未上报';
    var diff = Math.floor(Date.now() / 1000) - ts;
    if (diff < 0) diff = 0;
    if (diff < 60) return diff + ' 秒前';
    if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前';
    if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前';
    return Math.floor(diff / 86400) + ' 天前';
  }

  /* v2.0：外网快照时间展示（快照是历史数据，用绝对时间避免“刚刚”的实时误导） */
  function fmtTime(ts) {
    if (!ts) return '—';
    var d = new Date(ts * 1000);
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }
  function fmtShort(ts) {
    if (!ts) return '—';
    var d = new Date(ts * 1000);
    return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  function fmtClock(ts) {
    if (!ts) return '—';
    var d = new Date(ts * 1000);
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  function pad2(n) { return n < 10 ? '0' + n : '' + n; }
  /* 外网快照行内紧凑格式：侧栏仅约 300px，避免关键数值被省略号截断 */
  function fmtPctC(v) {
    return (v == null || isNaN(v)) ? '—' : (Math.round(v) + '%');
  }
  function fmtNetC(v) {
    if (v == null || isNaN(v)) return '—';
    v = Math.max(0, Number(v));
    if (v >= 1048576) return (v / 1048576).toFixed(1) + 'G/s';
    if (v >= 1024) return (v / 1024).toFixed(1) + 'M/s';
    if (v >= 100) return Math.round(v) + 'K/s';
    if (v > 0) return v.toFixed(0) + 'K/s';
    return '0K/s';
  }
  function fmtUptimeC(s) {
    if (s == null || isNaN(s)) return '—';
    s = Math.max(0, Math.floor(s));
    var d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600);
    var m = Math.floor((s % 3600) / 60);
    if (d > 0) return d + '天' + h + '时';
    if (h > 0) return h + '时' + m + '分';
    return m + '分';
  }

  /* ================= 通用小组件 ================= */
  /* ---- 增量写 DOM 小工具 ----
   * 轮询每 2 秒把整屏数据重新算一遍，若不做值比较，即使内容没变也会触发
   * 节点重建/样式重算/重排。这里统一"值变了才写"，稳态下几乎不产生 DOM 变更。 */
  function setText(node, v) {
    if (node && node.textContent !== v) node.textContent = v;
  }
  function setAttr(node, name, v) {
    if (node && node.getAttribute(name) !== v) node.setAttribute(name, v);
  }
  function setClass(node, v) {
    if (node && node.className !== v) node.className = v;
  }
  function setWidth(node, v) { // 百分比宽度（CPU/内存进度条）
    if (node && node.style.width !== v) node.style.width = v;
  }

  function setStatusBadge(badge, status) {
    var known = !!STATUS_LABELS[status];
    var cls = 'badge' + (known ? ' ' + status : '');
    var txt = known ? STATUS_LABELS[status] : (status || '未知');
    setClass(badge, cls);
    setText(badge, txt);
  }
  function setBar(bar, pct) { // CPU/内存 进度条
    var v = (pct == null || isNaN(pct)) ? 0 : Math.max(0, Math.min(100, pct));
    setWidth(bar, v.toFixed(1) + '%');
    setClass(bar, (v >= 85) ? 'hot' : '');
  }

  /* ================= 服务器卡片（增量更新） =================
   * v1.1：卡片只展示 名称/状态、IP/类型、心跳指示灯；指标仅在右侧详情区展示。
   * v1.2：心跳灯翻转间隔 = 该服务器实测上报间隔（last_seen 差值，夹在 1–10 秒）。 */

  function dotRecOf(id) {
    var r = dotRec[id];
    if (!r) r = dotRec[id] = { lastSeen: null, interval: DOT_DEFAULT_S, phase: false, timer: 0 };
    return r;
  }

  function dotDisarm(id) { // 撤销该服务器的翻转计时器（离线/删除时）
    var r = dotRec[id];
    if (r && r.timer) { clearTimeout(r.timer); r.timer = 0; }
  }

  function dotArm(id) { // 以实测间隔重排下一次翻转
    var r = dotRecOf(id);
    if (r.timer) clearTimeout(r.timer);
    r.timer = setTimeout(function () {
      r.timer = 0;
      var s = state.map[id], ref = cardMap[id];
      if (!s || s.status !== 'online' || !ref) return; // 已离线/已移除：停摆
      r.phase = !r.phase;
      paintDot(ref, s);
      dotArm(id);
    }, Math.max(DOT_MIN_S, r.interval) * 1000);
  }

  function dotForget(id) {
    dotDisarm(id);
    delete dotRec[id];
  }

  /* 依据最新 last_seen 同步相位/间隔：
   *   - 非在线：常亮灰，停摆；
   *   - 在线且 last_seen 变化：delta 合法则更新间隔，立即翻转一次（心跳脉冲），重置计时器；
   *   - 在线且计时器未启动（首次上线）：按当前间隔起摆。 */
  function syncDot(srv) {
    var id = srv.id, r = dotRecOf(id);
    if (srv.status !== 'online') {
      dotDisarm(id);
      r.phase = false;
      if (srv.last_seen != null) r.lastSeen = srv.last_seen;
      return r;
    }
    var ls = (srv.last_seen != null) ? srv.last_seen : null;
    if (ls != null && r.lastSeen != null && ls !== r.lastSeen) {
      var delta = ls - r.lastSeen;
      if (delta >= DOT_MIN_S && delta <= DOT_MAX_S) r.interval = Math.round(delta);
      r.lastSeen = ls;
      r.phase = !r.phase; // 新心跳到达 → 立即翻转一次
      dotArm(id);
    } else {
      if (ls != null) r.lastSeen = ls;
      if (!r.timer) dotArm(id);
    }
    return r;
  }

  function paintDot(r, srv) {
    if (!r || !r.dot) return;
    var rec = dotRecOf(srv.id);
    if (srv.status === 'online') {
      setClass(r.dot, 'hb-dot ' + (rec.phase ? 'on-w' : 'on-g'));
      setAttr(r.dot, 'title', '心跳正常：实测上报间隔约 ' + rec.interval + ' 秒，指示灯按该间隔交替绿/白');
      return;
    }
    setClass(r.dot, 'hb-dot off');
    var hint = DOT_HINTS[srv.status] || '状态未知';
    if (srv.status === 'offline' && srv.last_seen) hint += '（最后上报 ' + relTime(srv.last_seen) + '）';
    setAttr(r.dot, 'title', hint);
  }

  /* 1s pulse 响应同样携带 last_seen：用它更快捕捉"新心跳到达"，让圆点翻转不依赖 2s 全量轮询 */
  function syncDotFromPulse(id, d) {
    var s = state.map[id];
    if (!s || s.status !== 'online' || !d || d.last_seen == null) return;
    if (s.last_seen === d.last_seen) return;
    s.last_seen = d.last_seen;
    syncDot(s);
    if (cardMap[id]) paintDot(cardMap[id], s);
  }

  function cardRefs(srv, parent) {
    var root = document.createElement('div');
    root.className = 'scard';

    var stripe = document.createElement('i');
    stripe.className = 'ststripe';
    root.appendChild(stripe);

    var top = document.createElement('div');
    top.className = 'top';
    var nm = document.createElement('span');
    nm.className = 'nm';
    var badge = document.createElement('span');
    badge.className = 'badge';
    top.appendChild(nm);
    top.appendChild(badge);
    root.appendChild(top);

    var r2 = document.createElement('div');
    r2.className = 'r2';
    var ip = document.createElement('span');
    ip.className = 'ip mono';
    var typb = document.createElement('span');
    typb.className = 'typb';
    r2.appendChild(ip);
    r2.appendChild(typb);
    root.appendChild(r2);

    var r3 = document.createElement('div');
    r3.className = 'r3';
    var dot = document.createElement('span');
    dot.className = 'hb-dot off';
    var hbtxt = document.createElement('span');
    hbtxt.className = 'hbtxt';
    r3.appendChild(dot);
    r3.appendChild(hbtxt);
    root.appendChild(r3);

    var id = srv.id;
    root.setAttribute('data-sid', String(id)); // 供首屏服务端渲染的节点接管（adoptCards）
    root.addEventListener('click', function () { select(id); });
    (parent || el.intCards).appendChild(root);
    return { root: root, stripe: stripe, nm: nm, badge: badge, ip: ip, typb: typb,
             dot: dot, hbtxt: hbtxt };
  }

  function updateCard(r, srv) {
    setText(r.nm, srv.name || '—');
    setAttr(r.root, 'title', (srv.name || '—') + '（' + (srv.ip || '') + '）');
    setText(r.ip, srv.ip || '—');
    setText(r.typb, TYPE_LABELS[srv.type] || srv.type || '—');
    setStatusBadge(r.badge, srv.status);
    var stripe = STATUS_COLORS[srv.status] || '#9fb0c9';
    if (r.stripe.style.background !== stripe) r.stripe.style.background = stripe;

    syncDot(srv);
    paintDot(r, srv);
    setClass(r.hbtxt, 'hbtxt');
    if (srv.status === 'online') {
      var iv = dotRecOf(srv.id).interval;
      setClass(r.hbtxt, 'hbtxt on');
      // 契约 11.6：在线但 metrics 为 null（刚创建/尚未采样）时给出"等待数据"
      setText(r.hbtxt, (srv.metrics ? '心跳正常 · 约每 ' + iv + ' 秒' : '心跳正常 · 等待数据'));
    } else if (srv.status === 'offline') {
      setText(r.hbtxt, srv.last_seen ? ('最近心跳 ' + relTime(srv.last_seen) + ' · 已超阈值') : '无心跳 · 从未上报');
    } else if (srv.status === 'no_key') {
      setText(r.hbtxt, '密钥未配置 · 不产生心跳');
    } else if (srv.status === 'not_instrumented') {
      setText(r.hbtxt, '未接入探针');
    } else {
      setText(r.hbtxt, srv.status || '状态未知');
    }
  }

  function showCardsMsg(mode) {
    el.cards.hidden = true;
    el.cardsMsg.hidden = false;
    el.cardsMsg.className = 'cardsmsg' + (mode === 'err' ? ' err' : '');
    el.cardsMsg.textContent = '';
    if (mode === 'loading') {
      el.cardsMsg.textContent = '正在加载实时数据…';
    } else if (mode === 'err') {
      el.cardsMsg.textContent = '实时接口连接失败，正在自动重试…';
    } else if (mode === 'empty') {
      var l1 = document.createElement('div');
      l1.textContent = '暂无服务器';
      var l2 = document.createElement('div');
      l2.className = 'sub';
      l2.textContent = '先在「服务器管理」中登记服务器并部署探针';
      var a = document.createElement('a');
      a.href = '/servers';
      a.target = '_blank';
      a.rel = 'noopener';
      a.className = 'lnk';
      a.textContent = '前往添加服务器';
      el.cardsMsg.appendChild(l1);
      el.cardsMsg.appendChild(l2);
      el.cardsMsg.appendChild(a);
    }
  }

  function renderCards() {
    var list = state.servers || [];
    state.map = {};
    list.forEach(function (s) { state.map[s.id] = s; });

    // 内网接口失败但外网快照已到达时，仍展示外网分组，不让整栏空白
    var hasAny = state.hasData || state.ext.hasData;
    if (!hasAny) {
      showCardsMsg(state.liveErr ? 'err' : 'loading');
    } else {
      el.cardsMsg.hidden = true;
      el.cards.hidden = false;
      el.intEmpty.hidden = !!list.length;
      var seen = {};
      // 新卡片先挂进 DocumentFragment，一次性插入：首屏 24 张卡片只产生 1 次布局
      var frag = document.createDocumentFragment();
      list.forEach(function (s) {
        seen[s.id] = true;
        var r = cardMap[s.id];
        if (!r) r = cardMap[s.id] = cardRefs(s, frag); // 列表按 id 升序，新服务器追加在尾部
        updateCard(r, s);
      });
      if (frag.childNodes.length) el.intCards.appendChild(frag);
      Object.keys(cardMap).forEach(function (k) {
        if (!seen[k]) {
          cardMap[k].root.remove();
          delete cardMap[k];
          dotForget(k); // 服务器已删除：停止心跳灯计时器
        }
      });
    }

    var online = 0;
    list.forEach(function (s) { if (s.status === 'online') online++; });
    setText(el.intCnt, online + '/' + list.length);
    setClass(el.intCnt, 'gcnt' + (list.length && online === list.length ? ' on' : ''));
    if (state.liveErr) {
      setText(el.intMeta, '实时接口异常 · 正在重试');
      setClass(el.intMeta, 'gmeta');
    } else {
      setText(el.intMeta, '实时 · 2 秒刷新');
      setClass(el.intMeta, 'gmeta');
    }
    setText(el.srvSummary, list.length ? ('本侧 ' + list.length + ' 台') : '');

    // 选中服务器已被删除 → 自动取消选中
    if (state.selectedId !== null && !state.map[state.selectedId]) {
      deselect();
      return;
    }
    // 全量数据到达时，同步刷新详情头部（状态徽标等）
    if (state.selectedId !== null && detailBuilt) {
      var s = state.map[state.selectedId];
      if (s) {
        applyHeader(s);
        applyMeta(s);
        applyExt(s); // 全量快照中的静态字段（可能后到）同步到扩展信息
        if (!state.detailLoaded) updateDetail(null); // 尚无详情响应时先用卡片数据补齐
      }
    }
    renderKpis();
    applyScope();
    if (hasAny) markFirstCards(); // 首屏出卡后再放行非关键脚本
  }

  /* ================= 单机详情面板 ================= */
  var DETAIL_TMPL =
    '<div class="dhead">' +
      '<i class="stripe" id="dStripe"></i>' +
      '<span class="dname" id="dName">—</span>' +
      '<span class="dip mono" id="dIp"></span>' +
      '<span class="typb" id="dTyp"></span>' +
      '<span class="badge" id="dBadge"></span>' +
      '<span class="sp"></span>' +
      '<button class="dclose" id="dClose" type="button" title="关闭详情（Esc）">✕</button>' +
    '</div>' +
    '<div class="dmeta mono" id="dMeta"></div>' +
    '<div class="derr" id="dErr" hidden></div>' +
    '<div class="dtiles">' +
      '<div class="tile"><div class="tl">CPU 使用率</div><div class="tv" id="tCpu">—</div>' +
        '<div class="tbar"><i id="bCpu"></i></div></div>' +
      '<div class="tile"><div class="tl">内存 used / total</div><div class="tv" id="tMem">—</div>' +
        '<div class="tbar"><i id="bMem"></i></div></div>' +
      '<div class="tile"><div class="tl">接收 ↓</div><div class="tv" id="tRx">—</div></div>' +
      '<div class="tile"><div class="tl">发送 ↑</div><div class="tv" id="tTx">—</div></div>' +
    '</div>' +
    '<div class="dinfo" id="dInfo"></div>' +
    '<div class="loginbox">' +
      '<div class="lb-title"><b>快捷登录</b><span class="badge" id="credBadge">读取中</span>' +
        '<span class="cred mono" id="credInfo">—</span><span class="sp"></span>' +
        '<span class="cred" id="credLast"></span></div>' +
      '<div class="lb-acts">' +
        '<button class="btn primary" id="btnSsh" type="button" disabled>Web SSH</button>' +
        '<button class="btn ghost" id="btnRdp" type="button" disabled>远程桌面</button>' +
        '<button class="btn ghost mini" id="btnCred" type="button">配置凭据</button>' +
        '<span class="sp"></span><span class="badge plain" style="font-size:8.5px">会话已审计</span>' +
      '</div>' +
      '<div class="lb-note" id="loginNote">审计仅记录操作人、时间、目标与结果，不记录命令内容。</div>' +
    '</div>' +
    '<div class="dsec"><span>实时心跳</span><span class="hint">每 1 秒探测</span>' +
      '<span class="sp"></span><span class="pulse" id="dPulse"></span></div>' +
    '<div class="hbwrap"><canvas id="hb"></canvas><div class="hbmsg" id="hbMsg">等待心跳数据…</div></div>' +
    '<div class="dsec"><span>网络吞吐（上行/下行）</span><span class="hint">最近 5 分钟</span>' +
      '<span class="sp"></span>' +
      '<span class="netlegend"><span class="rx"><i></i>下行 ↓</span><span class="tx"><i></i>上行 ↑</span></span>' +
    '</div>' +
    '<div class="netwrap"><canvas id="netChart"></canvas></div>' +
    '<div class="dsec"><span>扩展信息</span><span class="hint">探针上报的静态信息</span></div>' +
    '<div class="dext" id="dExt">' +
      '<div><span class="xl">主机名</span><span class="xv mono" id="xHost">—</span></div>' +
      '<div><span class="xl">操作系统</span><span class="xv" id="xOs">—</span></div>' +
      '<div><span class="xl">内核</span><span class="xv mono" id="xKernel">—</span></div>' +
      '<div><span class="xl">CPU 架构</span><span class="xv mono" id="xArch">—</span></div>' +
      '<div><span class="xl">CPU 型号</span><span class="xv" id="xModel">—</span></div>' +
      '<div><span class="xl">CPU 厂家</span><span class="xv" id="xVendor">—</span></div>' +
    '</div>' +
    '<div class="dsec"><span>Top 5 进程</span><span class="hint">按 CPU 排序</span></div>' +
    '<div class="tablebox"><table class="procs">' +
      '<thead><tr><th>PID</th><th>名称</th><th class="num">CPU%</th>' +
      '<th class="num">MEM%</th><th>用户</th></tr></thead>' +
      '<tbody id="dProcs"></tbody></table>' +
      '<div class="pempty" id="dProcsEmpty">进程数据载入中…</div>' +
    '</div>';

  function buildDetail() {
    if (detailBuilt) return;
    detailBuilt = true;
    var box = document.createElement('div');
    box.className = 'dbody';
    box.innerHTML = DETAIL_TMPL; // 纯静态模板；动态数据一律 textContent 注入
    el.detailPanel.appendChild(box);
    refs = {
      body: box,
      stripe: $('dStripe'), dName: $('dName'), dIp: $('dIp'), dTyp: $('dTyp'),
      dBadge: $('dBadge'), dClose: $('dClose'), dMeta: $('dMeta'), dErr: $('dErr'),
      tCpu: $('tCpu'), bCpu: $('bCpu'), tMem: $('tMem'), bMem: $('bMem'),
      tRx: $('tRx'), tTx: $('tTx'), dInfo: $('dInfo'), dPulse: $('dPulse'),
      hb: $('hb'), hbMsg: $('hbMsg'), netChart: $('netChart'),
      xHost: $('xHost'), xOs: $('xOs'), xKernel: $('xKernel'),
      xArch: $('xArch'), xModel: $('xModel'), xVendor: $('xVendor'),
      dProcs: $('dProcs'), dProcsEmpty: $('dProcsEmpty'),
      credBadge: $('credBadge'), credInfo: $('credInfo'), credLast: $('credLast'),
      btnSsh: $('btnSsh'), btnRdp: $('btnRdp'), btnCred: $('btnCred'), loginNote: $('loginNote')
    };
    refs.dClose.addEventListener('click', deselect);
    refs.btnSsh.addEventListener('click', openSshConfirm);
    refs.btnRdp.addEventListener('click', openRdp);
    refs.btnCred.addEventListener('click', function () {
      if (!state.selectedId) { toast('请先点击左侧一台服务器卡片'); return; }
      window.open('/servers?cred=' + state.selectedId, '_blank', 'noopener');
    });
    applyCred();
  }

  function applyHeader(s) {
    setText(refs.dName, s.name || '—');
    setAttr(refs.dName, 'title', s.name || '');
    setText(refs.dIp, s.ip || '');
    setText(refs.dTyp, TYPE_LABELS[s.type] || s.type || '');
    setStatusBadge(refs.dBadge, s.status);
    var stripe = STATUS_COLORS[s.status] || '#9fb0c9';
    if (refs.stripe.style.background !== stripe) refs.stripe.style.background = stripe;
  }

  function applyMeta(s) {
    var parts = [];
    if (s.hostname) parts.push(s.hostname);
    if (s.os) parts.push(s.os);
    if (s.kernel) parts.push('内核 ' + s.kernel);
    var txt = parts.length ? parts.join(' · ') : '探针静态信息尚未上报';
    setText(refs.dMeta, txt);
    setAttr(refs.dMeta, 'title', txt);
  }

  /* 扩展信息：主机名/操作系统/内核/CPU 架构·型号·厂家；null 或空串显示 — */
  function setExtField(node, v) {
    if (!node) return;
    var ok = (v != null && String(v) !== '');
    var txt = ok ? String(v) : '—';
    setText(node, txt);
    setAttr(node, 'title', ok ? txt : '');
    var cls = node.className.replace(/\s*miss\b/g, '') + (ok ? '' : ' miss');
    setClass(node, cls);
  }
  function applyExt(s) {
    s = s || {};
    setExtField(refs.xHost, s.hostname);
    setExtField(refs.xOs, s.os);
    setExtField(refs.xKernel, s.kernel);
    setExtField(refs.xArch, s.cpu_arch);   // 后端新增字段，未返回时为 undefined
    setExtField(refs.xModel, s.cpu_model);
    setExtField(refs.xVendor, s.cpu_vendor);
  }

  function updateDetail(d) {
    if (!detailBuilt) return;
    var s = (d && d.server) ? d.server : (state.map[state.selectedId] || {});
    var m = d ? d.metrics : (s ? s.metrics : null); // 契约：metrics 可为 null
    applyHeader(s);
    applyMeta(s);
    applyExt(s);

    if (m) {
      setText(refs.tCpu, fmtPct(m.cpu_pct));
      setText(refs.tMem, fmtMemPair(m.mem_used_kb, m.mem_total_kb));
      setText(refs.tRx, fmtNet(m.net_rx_kbps));
      setText(refs.tTx, fmtNet(m.net_tx_kbps));
      setBar(refs.bCpu, m.cpu_pct);
      var memPct = (m.mem_total_kb > 0 && m.mem_used_kb != null) ? (m.mem_used_kb / m.mem_total_kb * 100) : null;
      setBar(refs.bMem, memPct);

      var info = [];
      if (m.cpu_cores != null && m.cpu_cores > 0) info.push(m.cpu_cores + ' 核');
      if (m.load && m.load.length === 3) {
        info.push('负载 ' + fmtDec(m.load[0]) + ' / ' + fmtDec(m.load[1]) + ' / ' + fmtDec(m.load[2]));
      }
      if (m.uptime_seconds != null) info.push('已运行 ' + fmtUptime(m.uptime_seconds));
      if (s.last_seen) info.push('最后上报 ' + relTime(s.last_seen));
      setText(refs.dInfo, info.join(' · '));
      netAppendLive(m); // 以 metrics.ts 为去重键追加网络点
    } else {
      setText(refs.tCpu, '—');
      setText(refs.tMem, '—');
      setText(refs.tRx, '—');
      setText(refs.tTx, '—');
      setBar(refs.bCpu, null);
      setBar(refs.bMem, null);
      setText(refs.dInfo, '等待数据：探针尚未上报指标样本');
    }
    renderProcs(d ? d.procs : null);
  }

  function td(text, cls) {
    var td = document.createElement('td');
    if (cls) td.className = cls;
    td.textContent = text;
    return td;
  }

  function renderProcs(procs) {
    var tb = refs.dProcs;
    if (!procs) {
      if (renderProcs.sig !== 'null') {
        renderProcs.sig = 'null';
        tb.innerHTML = '';
      }
      refs.dProcsEmpty.hidden = false;
      setText(refs.dProcsEmpty, '进程数据载入中…');
      return;
    }
    // 进程表按内容签名去重：数据没变就不重建 5 行 × 5 列 DOM
    var top = procs.slice(0, 5);
    var sig = top.map(function (p) {
      return [p.pid, p.name, p.cpu, p.mem, p.user].join('\u0001');
    }).join('\u0002');
    if (renderProcs.sig === sig) return;
    renderProcs.sig = sig;
    tb.innerHTML = '';
    if (!top.length) {
      refs.dProcsEmpty.hidden = false;
      setText(refs.dProcsEmpty, '暂无进程数据（探针未上报）');
      return;
    }
    refs.dProcsEmpty.hidden = true;
    var frag = document.createDocumentFragment();
    top.forEach(function (p) {
      var tr = document.createElement('tr');
      tr.appendChild(td(p.pid != null ? String(p.pid) : '—', 'pid'));
      var nm = td(p.name || '—', 'nm');
      var tip = [];
      if (p.cmd) tip.push(p.cmd);
      if (p.state) tip.push('状态 ' + p.state);
      nm.title = tip.join('\n');
      tr.appendChild(nm);
      tr.appendChild(td(fmtDec(p.cpu), 'num'));
      tr.appendChild(td(fmtDec(p.mem), 'num'));
      tr.appendChild(td(p.user || '—', 'user'));
      frag.appendChild(tr);
    });
    tb.appendChild(frag);
  }

  function setDetailErr(msg) {
    if (!detailBuilt) return;
    refs.dErr.textContent = msg || '';
    refs.dErr.hidden = !msg;
  }

  function setHbMsg(text, bad) {
    if (!detailBuilt) return;
    refs.hbMsg.textContent = text || '';
    refs.hbMsg.className = 'hbmsg' + (bad ? ' bad' : '');
    refs.hbMsg.hidden = !text;
  }

  function updatePulseText() {
    if (!detailBuilt) return;
    var p = state.pulse;
    if (!p) { setText(refs.dPulse, ''); return; }
    if (p.online) {
      setClass(refs.dPulse, 'pulse ok');
      setText(refs.dPulse, '在线 · 最后上报 ' + relTime(p.last_seen));
    } else {
      setClass(refs.dPulse, 'pulse bad');
      setText(refs.dPulse, '离线 · ' + (p.last_seen ? ('最后上报 ' + relTime(p.last_seen)) : '从未上报'));
    }
  }

  /* ================= 心跳 Canvas（纯 2D，横向滚动心电效果） =================
   * 每 1s 一次 pulse：online 记一次"搏动"；rAF 逐帧绘制最近 HB_WIN_S 秒波形，
   * 波形随时间自右向左滚动，类似心电监护仪。 */

  function pruneBeats(now) {
    var cutoff = now - (HB_WIN_S * 1000 + 4000);
    var i = 0;
    while (i < hb.beats.length && hb.beats[i] < cutoff) i++;
    if (i > 0) hb.beats.splice(0, i);
  }

  function ecgY(p) { // p ∈ [0,1)：P-QRS-T 归一化波形（-0.26 ~ 1.0）
    if (p < 0.10) return 0.16 * Math.sin(Math.PI * p / 0.10);           // P 波
    if (p < 0.15) return 0;
    if (p < 0.18) return -0.06 * (p - 0.15) / 0.03;                    // Q 下探
    if (p < 0.24) { var k1 = (p - 0.18) / 0.06; return -0.06 + 1.06 * k1; } // R 上升至 1.0
    if (p < 0.28) { var k2 = (p - 0.24) / 0.04; return 1.0 - 1.26 * k2; }  // R 下落至 -0.26
    if (p < 0.34) { var k3 = (p - 0.28) / 0.06; return -0.26 + 0.26 * k3; } // S 回到基线
    if (p < 0.52) return 0;
    if (p < 0.68) return 0.26 * Math.sin(Math.PI * (p - 0.52) / 0.16); // T 波
    return 0;
  }

  /* 画布尺寸/上下文缓存：避免每帧读 clientWidth 触发强制布局，也避免重复 setTransform */
  function canvasCtx(c) {
    if (!c) return null;
    var dpr = window.devicePixelRatio || 1;
    var w = Math.round(c.clientWidth), h = Math.round(c.clientHeight);
    if (w < 10 || h < 10) return null;
    var pw = Math.round(w * dpr), ph = Math.round(h * dpr);
    if (c.width !== pw || c.height !== ph) { c.width = pw; c.height = ph; }
    var ctx = c.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx: ctx, w: w, h: h, dpr: dpr };
  }

  /* 静态图层：网格/刻度/固定标注只画一次，之后每帧 drawImage 贴回（离屏 + 分层） */
  function layer(key, w, h, paint) {
    var dpr = window.devicePixelRatio || 1;
    var hit = layer.cache[key];
    if (hit && hit.w === w && hit.h === h && hit.dpr === dpr) return hit.canvas;
    var cv = document.createElement('canvas');
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
    var ctx = cv.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    paint(ctx, w, h);
    layer.cache[key] = { w: w, h: h, dpr: dpr, canvas: cv };
    return cv;
  }
  layer.cache = {};

  function drawGrid(ctx, w, h) { // 心电"纸"网格：纵向 1 秒/格，横向 4 等分
    var pxPerSec = w / HB_WIN_S;
    ctx.lineWidth = 1;
    ctx.strokeStyle = 'rgba(125,165,225,.07)';
    ctx.beginPath();
    var s;
    for (s = 0; s <= HB_WIN_S; s++) {
      var x = Math.round(w - s * pxPerSec) + 0.5;
      ctx.moveTo(x, 0); ctx.lineTo(x, h);
    }
    var r;
    for (r = 1; r < 4; r++) {
      var y = Math.round(h * r / 4) + 0.5;
      ctx.moveTo(0, y); ctx.lineTo(w, y);
    }
    ctx.stroke();
    ctx.strokeStyle = 'rgba(125,165,225,.12)';
    ctx.beginPath();
    var by = Math.round(h * 0.60) + 0.5;
    ctx.moveTo(0, by); ctx.lineTo(w, by);
    ctx.stroke();
  }

  function hbGridLayer(w, h) {
    return layer('hb', w, h, function (ctx, lw, lh) {
      drawGrid(ctx, lw, lh);
      ctx.fillStyle = 'rgba(143,166,196,.5)';
      ctx.font = '10px -apple-system,"Segoe UI","PingFang SC",sans-serif';
      ctx.textAlign = 'right';
      ctx.fillText('1 秒/格', lw - 6, lh - 6);
    });
  }

  function drawHb() {
    var v = canvasCtx(refs.hb);
    if (!v) return;
    var ctx = v.ctx, w = v.w, h = v.h;
    var now = Date.now();
    pruneBeats(now);
    ctx.clearRect(0, 0, w, h);
    ctx.drawImage(hbGridLayer(w, h), 0, 0, w, h); // 网格层直接贴回，不再逐帧描边

    var msPerPx = (HB_WIN_S * 1000) / w;
    var base = h * 0.60;
    var amp = Math.min(h * 0.46, 46);
    var beats = hb.beats;
    var color = hb.online ? '#3de08f' : '#ff8f8f';
    var glow = hb.online ? 'rgba(61,224,143,.22)' : 'rgba(255,143,143,.2)';

    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.beginPath();
    var bi = -1, yLast = base, first = true;
    // 波形是连续曲线：2 CSS px 采样已足够平滑，点数比逐像素少一半
    var step = w > 480 ? 2 : 1;
    for (var x = 0; ; x += step) {
      var xx = x > w ? w : x;
      var t = now - (w - xx) * msPerPx; // 列 xx 对应的时刻（右侧为当前）
      while (bi + 1 < beats.length && beats[bi + 1] <= t) bi++;
      var y = base;
      if (bi >= 0) {
        var ph = t - beats[bi];
        if (ph >= 0 && ph <= HB_BEAT_MS) y = base - ecgY(ph / HB_BEAT_MS) * amp;
      }
      if (first) { ctx.moveTo(xx + 0.5, y); first = false; } else ctx.lineTo(xx + 0.5, y);
      yLast = y;
      if (xx >= w) break;
    }
    ctx.strokeStyle = glow; ctx.lineWidth = 4.5; ctx.stroke(); // 底层辉光
    ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.stroke(); // 主线

    // 前沿亮点（扫描笔）
    ctx.fillStyle = glow;
    ctx.beginPath(); ctx.arc(w - 1.5, yLast, 5.5, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = color;
    ctx.beginPath(); ctx.arc(w - 1.5, yLast, 2.3, 0, Math.PI * 2); ctx.fill();
  }

  var HB_MIN_FRAME_MS = 33; // 30fps：心电滚动观感不变，绘制调用减半
  function hbFrame(ts) {
    if (!hb.running) return;
    var now = ts || performance.now();
    if (!hb.last || now - hb.last >= HB_MIN_FRAME_MS) {
      if (!document.hidden) drawHb();
      hb.last = now;
    }
    hb.raf = requestAnimationFrame(hbFrame);
  }
  function hbStart() {
    if (hb.running) return;
    hb.running = true;
    hb.last = 0;
    hb.raf = requestAnimationFrame(hbFrame);
  }
  function hbStop() {
    hb.running = false;
    if (hb.raf) cancelAnimationFrame(hb.raf);
    hb.raf = 0;
  }

  /* ================= 网络吞吐双折线（同 Canvas 两条线，横向滚动 5 分钟） =================
   * 数据结构：net.rx / net.tx = [[ts(秒), kb/s], ...] 按 ts 升序，同 ts 只保留一个点。
   * 初始：选中服务器时并行拉 rx/tx 最近 10 分钟历史；之后每次详情轮询用 metrics.ts 去重追加。 */

  function num(v) { // null/''/NaN 统一转 null，避免 Number(null)===0 造成假 0 点
    if (v == null || v === '') return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }

  /* 写入一个点：ts 已存在则更新最后一点的值，不重复追加；乱序时按 ts 插入。返回是否变更 */
  function seriesPut(arr, ts, v) {
    ts = num(ts); v = num(v);
    if (ts == null || v == null) return false;
    var n = arr.length;
    if (n && arr[n - 1][0] === ts) {
      if (arr[n - 1][1] === v) return false;
      arr[n - 1][1] = v;
      return true;
    }
    if (!n || ts > arr[n - 1][0]) { arr.push([ts, v]); return true; }
    var i = n - 1;
    while (i >= 0 && arr[i][0] > ts) i--;
    if (i >= 0 && arr[i][0] === ts) {
      if (arr[i][1] === v) return false;
      arr[i][1] = v;
      return true;
    }
    arr.splice(i + 1, 0, [ts, v]);
    return true;
  }

  function pruneSeries(arr, nowS) {
    var cutoff = nowS - NET_KEEP_S;
    var i = 0;
    while (i < arr.length && arr[i][0] < cutoff) i++;
    if (i > 0) arr.splice(0, i);
  }

  /* 把接口返回的 points 规范化：[[ts,value],...]，过滤非法值并升序 */
  function normalizePoints(points) {
    var out = [];
    if (!points || !points.length) return out;
    for (var i = 0; i < points.length; i++) {
      var p = points[i];
      if (!p || p.length < 2) continue;
      var ts = num(p[0]), v = num(p[1]);
      if (ts == null || v == null) continue;
      out.push([ts, v]);
    }
    out.sort(function (a, b) { return a[0] - b[0]; });
    var dedup = [];
    for (var j = 0; j < out.length; j++) {
      if (dedup.length && dedup[dedup.length - 1][0] === out[j][0]) dedup[dedup.length - 1][1] = out[j][1];
      else dedup.push(out[j]);
    }
    return dedup;
  }

  function mergeSeries(a, b) { // 合并两组序列（同 ts 保留后者的值），结果升序
    var all = a.concat(b);
    all.sort(function (p, q) { return p[0] - q[0]; });
    var out = [];
    for (var i = 0; i < all.length; i++) {
      if (out.length && out[out.length - 1][0] === all[i][0]) out[out.length - 1][1] = all[i][1];
      else out.push(all[i]);
    }
    return out;
  }

  function niceMax(v) { // Y 轴上限：向上取整到 1/2/2.5/5×10^n，至少 1
    if (!(v > 0)) return 1;
    var exp = Math.pow(10, Math.floor(Math.log(v) / Math.LN10));
    var f = v / exp;
    var m = f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10;
    return Math.max(1, m * exp);
  }

  function seriesLatest(arr, fromS) { // 窗口内最新的值（无则 null）
    for (var i = arr.length - 1; i >= 0; i--) {
      if (arr[i][0] < fromS) return null;
      return arr[i][1];
    }
    return null;
  }

  function netGridLayer(w, h, yMax, padT, padB, plotW, plotH, y0) {
    // 网格/刻度/时间窗标注与数据无关，按 尺寸+上限 缓存
    return layer('net:' + w + 'x' + h + ':' + yMax, w, h, function (ctx) {
      var i;
      ctx.lineWidth = 1;
      ctx.strokeStyle = 'rgba(125,165,225,.07)';
      ctx.beginPath();
      for (i = 0; i <= 4; i++) {
        var gy = Math.round(padT + plotH * i / 4) + 0.5;
        ctx.moveTo(0, gy); ctx.lineTo(plotW, gy);
      }
      for (i = 1; i <= 5; i++) {
        var gx = Math.round(plotW * i / 5) + 0.5;
        ctx.moveTo(gx, padT); ctx.lineTo(gx, y0);
      }
      ctx.stroke();
      ctx.strokeStyle = 'rgba(125,165,225,.13)';
      ctx.beginPath();
      ctx.moveTo(0, Math.round(y0) + 0.5); ctx.lineTo(plotW, Math.round(y0) + 0.5);
      ctx.stroke();

      ctx.font = '11px -apple-system,"Segoe UI","PingFang SC",sans-serif';
      ctx.fillStyle = 'rgba(143,166,196,.45)';
      ctx.textAlign = 'left';
      ctx.fillText(fmtNet(yMax), 4, padT + 9);
      ctx.fillText('5 分钟前', 4, h - 4);
      ctx.textAlign = 'right';
      ctx.fillText('现在', plotW - 2, h - 4);
    });
  }

  function drawNet() {
    var v = canvasCtx(refs.netChart);
    if (!v) return;
    var ctx = v.ctx, w = v.w, h = v.h;

    var nowS = Date.now() / 1000;
    var fromS = nowS - NET_WIN_S;
    var padT = 8, padB = 13, padR = 84; // 右侧留白放最新值标签
    var plotW = Math.max(10, w - padR);
    var plotH = Math.max(10, h - padT - padB);
    var y0 = padT + plotH;

    // Y 轴上限 = 窗口内两组数据最大值（含 15% 余量）向上取整，至少 1
    var maxV = 0, i;
    [net.rx, net.tx].forEach(function (arr) {
      for (var k = arr.length - 1; k >= 0; k--) {
        if (arr[k][0] < fromS) break;
        if (arr[k][1] > maxV) maxV = arr[k][1];
      }
    });
    var yMax = niceMax(maxV * 1.15);

    ctx.clearRect(0, 0, w, h);
    ctx.drawImage(netGridLayer(w, h, yMax, padT, padB, plotW, plotH, y0), 0, 0, w, h);

    // 两条折线（先辉光后主线，风格与心跳图一致）
    function line(arr, color, glow) {
      var started = false;
      ctx.beginPath();
      for (var k = 0; k < arr.length; k++) {
        var p = arr[k];
        if (p[0] < fromS) continue;
        var x = plotW - (nowS - p[0]) / NET_WIN_S * plotW;
        if (x < -2) continue;
        if (x > plotW) x = plotW;
        var val = p[1] < 0 ? 0 : p[1];
        var y = y0 - Math.min(val, yMax) / yMax * plotH;
        if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
      }
      if (!started) return false;
      ctx.lineJoin = 'round'; ctx.lineCap = 'round';
      ctx.strokeStyle = glow; ctx.lineWidth = 4; ctx.stroke();
      ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.stroke();
      return true;
    }
    line(net.tx, NET_COLOR_TX, 'rgba(185,140,255,.18)');
    line(net.rx, NET_COLOR_RX, 'rgba(56,219,232,.18)');

    // 右侧最新值标签：↓ rx / ↑ tx
    var lrx = seriesLatest(net.rx, fromS), ltx = seriesLatest(net.tx, fromS);
    ctx.font = '11px -apple-system,"Segoe UI","PingFang SC",sans-serif';
    ctx.textAlign = 'left';
    ctx.fillStyle = NET_COLOR_RX;
    ctx.fillText('↓ ' + (lrx == null ? '—' : fmtNet(lrx)), plotW + 8, padT + 12);
    ctx.fillStyle = NET_COLOR_TX;
    ctx.fillText('↑ ' + (ltx == null ? '—' : fmtNet(ltx)), plotW + 8, padT + 30);

    if (lrx == null && ltx == null) {
      ctx.textAlign = 'center';
      ctx.fillStyle = 'rgba(143,166,196,.5)';
      ctx.fillText(net.loading ? '正在载入历史数据…' : '暂无网络数据…', plotW / 2, padT + plotH / 2);
    }
  }

  function drawNetSoon() { // 合并同一帧内的多次调用（拖拽分栏时高频触发）
    if (net.raf) return;
    net.raf = requestAnimationFrame(function () {
      net.raf = 0;
      drawNet();
    });
  }

  function netRedrawTick() { // 1s 重绘：让窗口随时间自右向左滚动
    var nowS = Date.now() / 1000;
    pruneSeries(net.rx, nowS);
    pruneSeries(net.tx, nowS);
    drawNet();
  }

  function netReset(id) { // 切换服务器：清空并重建序列
    net.id = id;
    net.rx = [];
    net.tx = [];
    net.loading = (id != null); // 随后 loadNetHistory 拉初始数据
    drawNet();
  }

  function netStart() {
    netStop();
    net.timer = setInterval(netRedrawTick, 1000);
    drawNetSoon();
  }

  function netStop() {
    if (net.timer) { clearInterval(net.timer); net.timer = 0; }
  }

  /* 打开详情：并行拉取 rx/tx 最近 10 分钟历史，合并为初始数据 */
  function loadNetHistory(id) {
    var nowS = Math.floor(Date.now() / 1000);
    var q = '?from=' + (nowS - NET_HISTORY_S) + '&to=' + nowS + '&metric=';
    function one(metric) {
      return api('/api/history/' + id + q + metric).catch(function (e) {
        if (e && e.auth) throw e; // 401 已在 api() 内跳转
        return null;              // 历史接口异常不影响实时轮询
      });
    }
    net.loading = true;
    return Promise.all([one('rx'), one('tx')]).then(function (res) {
      if (net.id !== id || state.selectedId !== id) return; // 已切换，丢弃
      net.loading = false;
      var rx = normalizePoints(res[0] && res[0].points);
      var tx = normalizePoints(res[1] && res[1].points);
      // 与轮询期间已追加的实时点合并（同 ts 用历史值覆盖）
      if (net.rx.length) rx = mergeSeries(net.rx, rx);
      if (net.tx.length) tx = mergeSeries(net.tx, tx);
      net.rx = rx;
      net.tx = tx;
      drawNet();
    }).catch(function (e) {
      if (net.id === id) net.loading = false;
      if (e && e.auth) return;
      drawNet(); // 历史拉取失败也保持空态绘制，不报错
    });
  }

  /* 详情轮询增量：metrics.ts 作为去重键 */
  function netAppendLive(m) {
    if (!m || net.id == null || net.id !== state.selectedId) return;
    var ts = num(m.ts);
    if (ts == null) return; // 无 ts（如全量快照里的 metrics）不追加，等详情轮询按 ts 落点
    var changed = seriesPut(net.rx, ts, m.net_rx_kbps);
    changed = seriesPut(net.tx, ts, m.net_tx_kbps) || changed;
    if (changed) drawNetSoon();
  }

  /* ================= 数据加载 ================= */
  function setLiveErr(on, msg) {
    el.connErr.hidden = !on;
    if (on) el.connErrText.textContent = msg || '实时数据连接失败，正在重试…';
  }

  function loadLive() {
    return api('/api/live', { boot: !state.hasData }).then(function (d) { // 首轮消费页面预取的响应
      state.hasData = true;
      state.liveErr = false;
      setLiveErr(false);
      state.servers = (d && d.servers) ? d.servers : [];
      renderCards();
    }).catch(function (e) {
      if (e && e.auth) return; // 已在跳转 /login
      state.liveErr = true;
      setLiveErr(true, e && e.message ? ('实时数据获取失败：' + e.message + '，正在重试…') : '实时数据连接失败，正在重试…');
      renderCards();
    });
  }

  var linksData = null;   // 最近一次链路数据：链路图懒加载完成后立即补绘

  function loadLinks() {
    if (!linkGraph) return Promise.resolve(); // 链路图尚未就绪时不产生无关请求
    return api('/api/overview/links').then(function (d) {
      linksData = d;
      linkGraph.setData(d);
    }).catch(function (e) {
      if (e && e.auth) return; // 401 已跳登录页；链路图失败不影响主看板
    });
  }

  /* 链路图（34KB 脚本 + 力导布局 + 大画布）不进首屏关键路径：
   * 首屏渲染完成后的空闲时段再加载并补绘，视觉结果与原先一致。 */
  function ensureLinkGraph() {
    if (linkGraph || !$('linkGraph')) return;
    loadScript('/assets/linkgraph.js?v=20261221c').then(function () {
      if (linkGraph || !window.LMonitorServerLinkGraph) return;
      linkGraph = window.LMonitorServerLinkGraph.create({
        wrap: $('linkGraph'),
        onSelect: function (id) { select(id); }
      });
      var s = state.selectedId != null ? state.map[state.selectedId] : null;
      linkGraph.setSelected(s ? s.ip : null);
      if (linksData) linkGraph.setData(linksData);
      if (!pollers.links) pollers.links = makePoller(loadLinks, POLL_LINKS_MS);
    }).catch(function () { /* 懒加载失败：主看板照常工作，链路区保持空态 */ });
  }

  function loadDetail(id) {
    if (state.selectedId !== id) return Promise.resolve(); // 已切换目标，丢弃过期响应
    // 去重：全量快照里该机指标未变化且进程已加载过，本次详情轮询可以直接跳过
    var srv = state.map[id];
    var ts = srv && srv.metrics ? srv.metrics.ts : null;
    if (ts != null && ts === state.detailTs && state.detailLoaded) return Promise.resolve();
    return api('/api/live/' + id).then(function (d) {
      if (state.selectedId !== id) return;
      state.detailLoaded = true;
      state.detailTs = (d && d.metrics) ? d.metrics.ts : null;
      setDetailErr('');
      updateDetail(d);
    }).catch(function (e) {
      if (e && e.auth) return;
      if (state.selectedId !== id) return;
      if (e && e.status === 404) { deselect(); return; } // 服务器已被删除
      setDetailErr('指标刷新失败：' + (e && e.message ? e.message : '未知错误'));
    });
  }

  function loadPulse(id) {
    if (state.selectedId !== id) return Promise.resolve();
    return api('/api/live/' + id + '/pulse').then(function (d) {
      if (state.selectedId !== id) return;
      state.pulse = d;
      hb.online = !!(d && d.online);
      if (hb.online) hb.beats.push(Date.now()); // 每秒一个点：在线即一次搏动
      syncDotFromPulse(id, d); // 1s pulse 的最新 last_seen 也可驱动心跳灯翻转
      setHbMsg('');
      updatePulseText();
    }).catch(function (e) {
      if (e && e.auth) return;
      if (state.selectedId !== id) return;
      if (e && e.status === 404) { deselect(); return; }
      setHbMsg('心跳探测失败：' + (e && e.message ? e.message : '未知错误'), true);
    });
  }

  /* ================= 选择 / 取消选择 ================= */
  function markSelected() {
    Object.keys(cardMap).forEach(function (k) {
      var on = (state.selectedId !== null) && (Number(k) === state.selectedId);
      cardMap[k].root.classList.toggle('sel', on);
    });
  }

  function startDetailPollers(id) {
    stopPoller('detail');
    stopPoller('pulse');
    pollers.detail = makePoller(function () { return loadDetail(id); }, POLL_DETAIL_MS);
    pollers.pulse = makePoller(function () { return loadPulse(id); }, POLL_PULSE_MS);
  }

  function select(id) {
    if (state.selectedId === id && !state.extSel) return;
    if (state.extSel) deselectExternal();
    state.selectedId = id;
    state.pulse = null;
    state.detailLoaded = false;
    state.detailTs = null;
    state.cred = null;
    state.credErr = '';
    hb.beats = [];
    hb.online = false;
    buildDetail();
    el.detailPh.hidden = true;
    refs.body.hidden = false;
    setDetailErr('');
    setHbMsg('等待心跳数据…');
    updatePulseText();
    netReset(id);       // 切换服务器：清空网络双折线，先画空态
    updateDetail(null); // 先用 /api/live 的卡片数据即时渲染，避免空白
    applyCred();
    loadCredential(id);
    markSelected();
    if (linkGraph) {
      var srv = state.map[id];
      linkGraph.setSelected(srv ? srv.ip : null);
    }
    startDetailPollers(id);
    hbStart();
    netStart();
    loadNetHistory(id); // 并行拉 rx/tx 最近 10 分钟作为初始数据
  }

  function deselectInternal() {
    if (state.selectedId === null) return;
    state.selectedId = null;
    state.pulse = null;
    state.detailLoaded = false;
    state.detailTs = null;
    state.cred = null;
    stopPoller('detail');
    stopPoller('pulse');
    hbStop();
    hb.beats = [];
    netStop();
    netReset(null);
    if (refs.body) refs.body.hidden = true;
    if (!state.extSel) el.detailPh.hidden = false;
    markSelected();
    if (linkGraph) linkGraph.setSelected(null);
  }

  function deselect() {
    deselectInternal();
    if (state.extSel) deselectExternal();
    if (state.selectedId === null && !state.extSel) el.detailPh.hidden = false;
  }

  /* ================= v2.0 快捷登录 / Web SSH / RDP ================= */
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function escHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  var toastTimer = 0;
  function toast(msg, bad) {
    var t = $('toast');
    if (!t) { t = document.createElement('div'); t.id = 'toast'; t.hidden = true; document.body.appendChild(t); }
    t.textContent = msg;
    t.className = bad ? 'bad' : 'ok';
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.hidden = true; }, 2800);
  }
  function openMask(id) { var m = $(id); if (m) m.hidden = false; }
  function closeMask(id) { var m = $(id); if (m) m.hidden = true; }
  function saveText(filename, text, mime) {
    var a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: mime || 'text/plain;charset=utf-8' }));
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 800);
  }
  function saveBlob(blob, filename) {
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 800);
  }

  function isWindowType(t) { return t === 'windows'; }
  function sshCapable(t) {
    return t === 'ubuntu' || t === 'openeuler' || t === 'centos' || t === 'macos';
  }
  function authLabel(a) {
    var s = String(a || '').toLowerCase();
    if (s === 'password' || s === 'pass' || s === 'pwd') return '密码认证';
    if (s.indexOf('key') >= 0 || s === 'private_key' || s === 'ssh') return 'SSH 私钥';
    return a || '—';
  }

  /* 依据凭据状态与角色刷新快捷登录区；viewer 看到禁用按钮与原因。 */
  function applyCred() {
    if (!refs.credBadge) return;
    var s = state.map[state.selectedId] || {};
    var c = state.cred;
    var admin = state.role !== 'viewer';
    var win = isWindowType(s.type);
    var linux = sshCapable(s.type);
    var configured = !!(c && c.configured === true);
    var unknown = !c || c.configured == null;
    var reason = '';

    if (!admin) reason = '只读账号不可发起远程会话';
    else if (!linux && !win) reason = '该类型服务器未登记远程运维通道';
    else if (unknown) reason = state.credErr || '凭据状态接口不可用，暂不可发起会话';
    else if (!configured) reason = '未配置凭据：请先在「服务器管理」中配置';

    refs.credBadge.className = 'badge ' + (!admin ? 'mute' : unknown ? 'mute' : configured ? 'success' : 'fail');
    refs.credBadge.textContent = !admin ? '只读' : unknown ? '凭据未知' : configured ? '已配置凭据' : '未配置凭据';
    refs.credInfo.textContent = configured
      ? ((c.username || '—') + ' · ' + authLabel(c.auth_type || c.auth))
      : (unknown ? (state.credErr || '读取中…') : '未保存运维凭据');
    refs.credLast.textContent = configured && c.last_used_at
      ? ('最后使用 ' + relTime(c.last_used_at)) : '';

    var sshOk = linux && configured && admin;
    var rdpOk = win && configured && admin;
    refs.btnSsh.disabled = !sshOk;
    refs.btnRdp.disabled = !rdpOk;
    refs.btnSsh.title = sshOk ? '使用已保存凭据打开 Web SSH 终端'
      : (!linux ? '仅 Linux（Ubuntu/OpenEuler/CentOS）支持 Web SSH' : reason);
    refs.btnRdp.title = rdpOk ? '生成一次性 .rdp 文件，由本机 mstsc 打开'
      : (!win ? '仅 Windows 服务器提供远程桌面' : reason);
    refs.btnCred.disabled = !admin || (!linux && !win);
    refs.btnCred.textContent = configured ? '编辑凭据' : '配置凭据';
    refs.btnCred.title = admin ? '前往服务器管理维护凭据（接口不回显密码/私钥）' : '只读账号不可修改凭据';

    if (reason) {
      refs.loginNote.textContent = reason;
      refs.loginNote.className = 'lb-note warn';
    } else {
      refs.loginNote.textContent = '审计仅记录操作人、时间、目标与结果，不记录命令内容。';
      refs.loginNote.className = 'lb-note';
    }
  }

  function loadCredential(id) {
    return api('/api/servers/' + id + '/credential').then(function (c) {
      if (state.selectedId !== id) return;
      state.cred = c || {};
      state.credErr = '';
      applyCred();
    }).catch(function (e) {
      if (e && e.auth) return;
      if (state.selectedId !== id) return;
      state.cred = { configured: null };
      state.credErr = e.status === 403 ? '无权限读取凭据（需要管理员）'
        : e.status === 404 ? '凭据接口不可用' : ('凭据读取失败：' + (e.message || '未知错误'));
      applyCred();
    });
  }

  function openSshConfirm() {
    var s = state.map[state.selectedId];
    if (!s || refs.btnSsh.disabled) return;
    state.loginKind = 'ssh';
    $('loginTitle').textContent = '快捷登录 · ' + (s.name || s.ip);
    $('loginSub').textContent = '将使用系统保存的凭据登录；本次会话会写入审计，仅记录操作人、时间、目标与结果。';
    $('lgTarget').textContent = (s.ip || '—') + (s.name ? '（' + s.name + '）' : '');
    $('lgProto').textContent = 'Web SSH';
    $('lgUser').textContent = (state.cred && state.cred.username) || '—';
    $('lgAuth').textContent = authLabel(state.cred && (state.cred.auth_type || state.cred.auth));
    $('lgSource').textContent = '本侧实时探针';
    $('lgAudit').textContent = '已开启（仅元数据）';
    var w = $('lgWarn');
    w.className = 'note-box warn';
    w.textContent = '凭据由服务端解密后仅用于本次会话，不会返回浏览器；会话空闲 15 分钟自动断开。';
    $('btnLoginGo').disabled = false;
    $('btnLoginGo').textContent = '打开会话';
    openMask('loginMask');
  }

  function startSsh() {
    var s = state.map[state.selectedId];
    if (!s) return;
    var btn = $('btnLoginGo');
    btn.disabled = true;
    btn.textContent = '建立会话中…';
    api('/api/ops/ssh/sessions', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_id: s.id })
    }).then(function (d) {
      closeMask('loginMask');
      openTerminal(s, d || {});
    }).catch(function (e) {
      if (e && e.auth) return;
      var w = $('lgWarn');
      w.className = 'note-box bad';
      w.textContent = '会话建立失败：' + (e.message || '未知错误') +
        (e.status === 403 ? '（只读账号不可发起会话）' : e.status === 404 ? '（服务端未提供 /api/ops/ssh/sessions）' : '');
    }).then(function () {
      btn.disabled = false;
      btn.textContent = '打开会话';
    });
  }

  /* ---------- 原生 DOM 终端：ANSI SGR / CR LF / 退格 / 按键 / 粘贴 / 尺寸 ---------- */
  function termReset() {
    var body = $('termBody');
    if (!body) return;
    body.innerHTML = '';
    term = { ws: null, lineEl: null, color: '', bold: false, closed: false };
    body.onkeydown = termKey;
    body.onpaste = function (e) {
      if (!term || !term.ws || term.ws.readyState !== 1) return;
      var text = (e.clipboardData && e.clipboardData.getData('text')) || '';
      if (text) { e.preventDefault(); term.ws.send(text); }
    };
  }

  function termLine(force) {
    var body = $('termBody');
    if (!body) return null;
    if (!term.lineEl || force) {
      var d = document.createElement('div');
      d.className = 'term-line';
      body.appendChild(d);
      term.lineEl = d;
      while (body.childElementCount > 3000) body.removeChild(body.firstChild);
    }
    return term.lineEl;
  }

  function termFlush(text) {
    if (!text) return;
    var line = termLine(false);
    if (!line) return;
    var span = document.createElement('span');
    span.textContent = text;
    if (term.color) span.style.color = term.color;
    if (term.bold) span.style.fontWeight = '600';
    line.appendChild(span);
  }

  function applySgr(params) {
    var codes = String(params || '').split(';').map(function (x) { return parseInt(x, 10) || 0; });
    var pal = { 30: '#5d7292', 31: '#ff8f8f', 32: '#4be08b', 33: '#f5c451', 34: '#4f9cf9',
      35: '#b98cff', 36: '#38dbe8', 37: '#e6edf7',
      90: '#7f93b0', 91: '#ffb4b4', 92: '#9fe8c0', 93: '#ffe0a0', 94: '#7fb6ff', 95: '#d3b8ff', 96: '#8fe9f2', 97: '#ffffff' };
    codes.forEach(function (c) {
      if (c === 0) { term.color = ''; term.bold = false; }
      else if (c === 1) term.bold = true;
      else if (c === 22) term.bold = false;
      else if (c === 39) term.color = '';
      else if (pal[c]) term.color = pal[c];
    });
  }

  function termWrite(text) {
    if (!term) return;
    var body = $('termBody');
    var i = 0, buf = '';
    while (i < text.length) {
      var ch = text.charAt(i);
      if (ch === '\x1b') {
        var rest = text.slice(i);
        var m = /^\x1b\[([0-9;?]*)([A-Za-z])/.exec(rest);
        if (m) {
          i += m[0].length;
          if (m[2] === 'm') applySgr(m[1]);
          else if (m[2] === 'J' && (m[1] === '2' || m[1] === '')) { body.innerHTML = ''; term.lineEl = null; }
          else if (m[2] === 'K') { var l = termLine(false); if (l) l.textContent = ''; }
          continue;
        }
        i++;
        continue;
      }
      if (ch === '\r') { i++; continue; }           // CR：不做行内回退，避免与 UTF-8 字符交错
      if (ch === '\n') { termFlush(buf); buf = ''; termLine(true); i++; continue; }
      if (ch === '\b') {
        termFlush(buf); buf = '';
        var line = termLine(false);
        if (line && line.lastChild) {
          var t = line.lastChild.textContent || '';
          if (t.length > 1) line.lastChild.textContent = t.slice(0, -1);
          else line.removeChild(line.lastChild);
        }
        i++;
        continue;
      }
      buf += ch;
      i++;
    }
    termFlush(buf);
    body.scrollTop = body.scrollHeight;
  }

  function termSendResize() {
    var body = $('termBody');
    if (!term || !term.ws || term.ws.readyState !== 1 || !body) return;
    var cols = Math.max(20, Math.floor(body.clientWidth / 7.2));
    var rows = Math.max(10, Math.floor(body.clientHeight / 20));
    try {
      term.ws.send(JSON.stringify({ type: 'resize', cols: cols, rows: rows }));
    } catch (e) { /* 通道已关闭 */ }
  }

  function termKey(e) {
    if (!term || !term.ws || term.ws.readyState !== 1) return;
    var k = e.key, seq = null;
    if (e.ctrlKey && !e.altKey && !e.metaKey && k.length === 1) {
      var c = k.toUpperCase().charCodeAt(0);
      if (c >= 64 && c <= 95) seq = String.fromCharCode(c - 64);
    }
    if (seq == null) {
      switch (k) {
        case 'Enter': seq = '\r'; break;
        case 'Backspace': seq = '\x7f'; break;
        case 'Tab': seq = '\t'; break;
        case 'Escape': seq = '\x1b'; break;
        case 'ArrowUp': seq = '\x1b[A'; break;
        case 'ArrowDown': seq = '\x1b[B'; break;
        case 'ArrowRight': seq = '\x1b[C'; break;
        case 'ArrowLeft': seq = '\x1b[D'; break;
        case 'Home': seq = '\x1b[H'; break;
        case 'End': seq = '\x1b[F'; break;
        case 'Delete': seq = '\x1b[3~'; break;
        case 'PageUp': seq = '\x1b[5~'; break;
        case 'PageDown': seq = '\x1b[6~'; break;
        default:
          if (k.length === 1 && !e.ctrlKey && !e.metaKey) seq = k;
      }
    }
    if (seq != null) {
      e.preventDefault();
      e.stopPropagation();
      try { term.ws.send(seq); } catch (err) { /* 忽略发送失败 */ }
    }
  }

  function termBadge(text, cls) {
    var b = $('termBadge');
    if (!b) return;
    b.className = 'badge ' + (cls || 'mute');
    b.textContent = text;
  }

  function openTerminal(s, d) {
    termReset();
    $('termTitle').textContent = 'Web SSH · ' + (s.name || s.ip || '');
    $('termMeta').textContent = (s.ip || '') + ' · ' +
      ((state.cred && state.cred.username) || '—') + ' · 空闲 15 分钟断开';
    termBadge('连接中', 'warn');
    $('termHint').textContent = '正在建立 WebSocket 通道…';
    openMask('termMask');
    var body = $('termBody');
    setTimeout(function () { if (body) body.focus(); }, 30);

    var wsUrl = d.ws_url || d.websocket_url || d.url || '';
    var token = d.token || d.ws_token || d.access_token || '';
    if (!wsUrl) {
      termBadge('失败', 'fail');
      termWrite('\x1b[31m[无法连接] 服务端未返回 ws_url，Web SSH 通道不可用。\x1b[0m\n');
      $('termHint').textContent = '会话已创建，但缺少 WebSocket 地址；请检查服务端 SSH 网关配置。';
      return;
    }
    if (wsUrl.charAt(0) === '/') {
      wsUrl = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + wsUrl;
    } else if (/^http/.test(wsUrl)) {
      wsUrl = wsUrl.replace(/^http/, 'ws');
    }
    if (token && wsUrl.indexOf('token=') < 0) {
      wsUrl += (wsUrl.indexOf('?') >= 0 ? '&' : '?') + 'token=' + encodeURIComponent(token);
    }
    var ws;
    try {
      ws = d.protocols ? new WebSocket(wsUrl, d.protocols) : new WebSocket(wsUrl);
    } catch (err) {
      termBadge('失败', 'fail');
      termWrite('\x1b[31m[无法连接] WebSocket 地址非法：' + escHtml(err && err.message) + '\x1b[0m\n');
      return;
    }
    term.ws = ws;
    ws.binaryType = 'arraybuffer';
    ws.onopen = function () {
      termBadge('已连接', 'success');
      $('termHint').textContent = '会话已建立 · 关闭窗口即断开 · 空闲 15 分钟自动断开（仅审计元数据）';
      termWrite('\x1b[90m[已连接 ' + (s.name || s.ip) + '，输入内容将发送到目标服务器]\x1b[0m\n');
      termSendResize();
      if (body) body.focus();
    };
    ws.onmessage = function (ev) {
      var data = ev.data;
      if (typeof data === 'string') { termWrite(data); return; }
      if (data instanceof ArrayBuffer) {
        termWrite(new TextDecoder('utf-8').decode(new Uint8Array(data)));
        return;
      }
      if (data && typeof data.text === 'function') {
        data.text().then(function (t) { termWrite(t); });
      }
    };
    ws.onerror = function () {
      // 握手阶段被拒（viewer/未登录/会话不匹配）也走这里，不能一律说成网络故障
      termBadge('连接失败', 'fail');
      termWrite('\n\x1b[31m[连接失败] WebSocket 未建立：可能是权限/会话校验未通过或网络中断，关闭原因见下一行。\x1b[0m\n');
    };
    ws.onclose = function (ev) {
      var code = ev && ev.code;
      // 服务端先 accept 再按业务码关闭（P3-R09）；这里的文案必须点明"无权限/会话"，
      // 不能误导用户去排查网络或目标机可达性。
      var CLOSE_REASON = {
        1006: '握手被服务端拒绝（HTTP 403）：多为未登录、只读账号或会话不匹配，请重新登录后重试',
        4401: '无权限：未登录、登录已失效，或只读账号（viewer）无权使用 Web SSH；请用管理员账号重新登录',
        4403: '无权限：会话 token 无效或不匹配（一次性 token），请重新申请 Web SSH 会话',
        4408: '无权限：会话 token 已过期（创建后 120 秒内未连接），请重新申请 Web SSH 会话',
        4409: '无权限：会话 token 已被使用或会话已结束，请重新申请 Web SSH 会话'
      };
      var AUTH_CODES = { 4401: 1, 4403: 1, 4408: 1, 4409: 1 };
      var reason = CLOSE_REASON[code] || '';
      termBadge(AUTH_CODES[code] ? '无权限' : '已断开', AUTH_CODES[code] ? 'fail' : 'mute');
      $('termHint').textContent = reason
        ? '未连接：' + reason
        : '会话已断开（关闭窗口或服务端超时）。';
      termWrite('\n\x1b[90m[会话已断开' + (code ? '，code=' + code : '') +
        (reason ? ' · ' + reason : '') + ']\x1b[0m\n');
    };
  }

  function closeTerminal() {
    if (term && term.ws) {
      try { term.ws.close(); } catch (e) { /* ignore */ }
      term.ws = null;
    }
    closeMask('termMask');
  }

  /* ---------- 本地 .rdp ---------- */
  function openRdp() {
    var s = state.map[state.selectedId];
    if (!s || refs.btnRdp.disabled) return;
    var btn = refs.btnRdp;
    btn.disabled = true;
    api('/api/ops/rdp/' + s.id, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ resolution: '1366x768' })
    }).then(function (d) {
      d = d || {};
      if (!d.token && !d.content && !d.rdp) {
        throw new Error('服务端未返回 .rdp token 或内容');
      }
      state.rdp = {
        server: s, token: d.token || '', file_name: d.file_name || (s.name + '.rdp'),
        username: d.username || (state.cred && state.cred.username) || '',
        content: d.content || d.rdp || '', blob: null
      };
      $('rdpTitle').textContent = '远程桌面 · ' + (s.name || s.ip);
      $('rdpPreview').textContent = state.rdp.content || '正在读取一次性 .rdp 文件…';
      openMask('rdpMask');
      if (!state.rdp.content && state.rdp.token) fetchRdpFile(state.rdp.token);
    }).catch(function (e) {
      if (e && e.auth) return;
      toast('远程桌面不可用：' + (e.message || '未知错误') +
        (e.status === 404 ? '（服务端未提供 /api/ops/rdp）' : ''), true);
    }).then(function () {
      btn.disabled = false;
      applyCred();
    });
  }

  function fetchRdpFile(token) {
    fetch('/api/ops/rdp/' + encodeURIComponent(token) + '/file', { credentials: 'same-origin' })
      .then(function (r) {
        if (!r.ok) throw new Error('下载 .rdp 失败（HTTP ' + r.status + '）');
        return r.blob();
      }).then(function (blob) {
        state.rdp.blob = blob;
        blob.text().then(function (t) {
          state.rdp.content = t;
          $('rdpPreview').textContent = t;
        });
      }).catch(function (e) {
        $('rdpPreview').textContent = '读取 .rdp 失败：' + (e.message || '未知错误');
      });
  }

  function downloadRdp() {
    if (!state.rdp) return;
    if (state.rdp.blob) saveBlob(state.rdp.blob, state.rdp.file_name);
    else if (state.rdp.content) saveText(state.rdp.file_name, state.rdp.content, 'application/x-rdp');
    else return toast('尚未取到 .rdp 文件内容，请重试', true);
    toast('已下载 ' + state.rdp.file_name, false);
  }

  /* ================= v2.0 分组看板 / 外网快照 ================= */
  function firstNum() {
    for (var i = 0; i < arguments.length; i++) {
      var n = num(arguments[i]);
      if (n != null) return n;
    }
    return null;
  }

  function readScope() {
    try {
      var v = localStorage.getItem(SCOPE_KEY);
      if (v === 'all' || v === 'internal' || v === 'external') return v;
    } catch (e) { /* 隐私模式忽略 */ }
    return 'all';
  }

  function setScope(v) {
    state.scope = v;
    if (v === 'external' && state.selectedId !== null) deselectInternal();
    if (v === 'internal' && state.extSel) deselectExternal();
    try { localStorage.setItem(SCOPE_KEY, v); } catch (e) { /* 忽略 */ }
    applyScope();
  }

  function applyScope() {
    $$('#segScope button').forEach(function (b) {
      b.classList.toggle('active', b.dataset.scope === state.scope);
    });
    if (el.grpInternal) el.grpInternal.hidden = state.scope === 'external';
    if (el.extGroups) el.extGroups.hidden = state.scope === 'internal';
  }

  function kpiCard(cls, ico, label, value, sub) {
    return '<div class="kpi ' + cls + '"><div class="ico">' + ico + '</div><div class="kbox">' +
      '<div class="kl">' + escHtml(label) + '</div><div class="kv" title="' + escHtml(value) + '">' +
      escHtml(value) + '</div><div class="ks" title="' + escHtml(sub) + '">' + escHtml(sub) + '</div></div></div>';
  }

  /* KPI 分组统计：内网与外网分别展示，绝不把两组数量相加 */
  function renderKpis() {
    if (!el.kpiStrip) return;
    var list = state.servers || [];
    var online = 0;
    list.forEach(function (s) { if (s.status === 'online') online++; });
    var cards = [kpiCard('ok', '●', '内网在线', online + ' / ' + list.length,
      state.liveErr ? '实时接口异常 · 正在重试' : '实时探针 · 2 秒刷新')];
    var sites = state.ext.sites || [];
    if (sites.length) {
      sites.slice(0, 4).forEach(function (site) {
        var on = site.servers.filter(function (s) { return s.status === 'online'; }).length;
        var cls = site.stale ? 'bad' : (site.servers.length && on === site.servers.length ? 'ok' : 'info');
        var sub = (site.lastTs ? ('截止 ' + fmtShort(site.lastTs)) : '无快照时间') +
          (site.latestSeq != null ? (' · 第 ' + pad4(site.latestSeq) + ' 包') : '');
        cards.push(kpiCard(cls, '◈', '外网 · ' + site.name, on + ' / ' + site.servers.length, sub));
      });
    } else {
      cards.push(kpiCard('mute', '◈', '外网快照', '尚无',
        state.ext.supported ? '请在内网导入 .lmsnap 包' : '服务端未启用 /api/external/live'));
    }
    el.kpiStrip.style.setProperty('--n', String(cards.length));
    var html = cards.join('');
    // KPI 每 2s 重算一次；内容不变时跳过整段 innerHTML 重建（原来每次都会重建卡片 DOM）
    if (el.kpiStrip.__sig !== html) {
      el.kpiStrip.__sig = html;
      el.kpiStrip.innerHTML = html;
    }
  }
  function pad4(n) { return ('0000' + n).slice(-4); }

  function normExtServer(x) {
    x = x || {};
    var m = x.metrics || x.metric || x;
    return {
      id: x.ext_id != null ? x.ext_id : (x.id != null ? x.id : x.name),
      name: x.name || x.hostname || x.ext_id || '—',
      ip: x.ip || '—',
      type: x.type || '',
      lastSeenSeq: firstNum(x.last_seen_seq, x.seq),
      lastSeenTs: firstNum(x.last_seen_snapshot_ts, x.snapshot_ts, x.last_seen_ts, x.ts),
      rawStatus: String(x.status || x.last_status || '').toLowerCase(),
      metrics: {
        cpu: firstNum(m.cpu_pct, m.cpu_avg, m.cpu, x.cpu_pct, x.cpu),
        mem: firstNum(m.mem_pct, m.mem_avg, m.mem, x.mem_pct, x.mem),
        memUsed: firstNum(m.mem_used_kb, x.mem_used_kb),
        memTotal: firstNum(m.mem_total_kb, x.mem_total_kb),
        rx: firstNum(m.net_rx_kbps, m.rx_kbps, m.rx, x.net_rx_kbps),
        tx: firstNum(m.net_tx_kbps, m.tx_kbps, m.tx, x.net_tx_kbps),
        uptime: firstNum(m.uptime_seconds, m.uptime_s, m.uptime, x.uptime_seconds),
        load: m.load || x.load
      },
      raw: x
    };
  }

  function extServerState(x, latestSeq, latestTs, packThreshold, hourThreshold) {
    var gap = (latestSeq != null && x.lastSeenSeq != null) ? (latestSeq - x.lastSeenSeq) : null;
    var hours = (latestTs != null && x.lastSeenTs != null) ? ((latestTs - x.lastSeenTs) / 3600) : null;
    var packTh = packThreshold || 20;
    var hourTh = hourThreshold || 48;
    if ((gap != null && gap >= packTh) || (hours != null && hours > hourTh)) return 'offline';
    if (gap != null && gap >= 1) return 'missing';
    if (hours != null && hours > hourTh) return 'offline';
    if (x.rawStatus === 'offline') return 'offline';
    if (x.rawStatus === 'stale') return 'stale';
    return 'online';
  }

  function makeSite(s, servers, d) {
    s = s || {};
    var latestSeq = firstNum(s.latest_seq, s.seq);
    var latestTs = firstNum(s.last_snapshot_ts, s.snapshot_ts, s.last_seen_ts);
    if (latestSeq == null) {
      servers.forEach(function (x) {
        if (x.lastSeenSeq != null && (latestSeq == null || x.lastSeenSeq > latestSeq)) latestSeq = x.lastSeenSeq;
      });
    }
    if (latestTs == null) {
      servers.forEach(function (x) {
        if (x.lastSeenTs != null && (latestTs == null || x.lastSeenTs > latestTs)) latestTs = x.lastSeenTs;
      });
    }
    var staleHours = firstNum(s.site_stale_hours, d && d.site_stale_hours) || 48;
    var packThreshold = firstNum(s.offline_pack_threshold, d && d.offline_pack_threshold) || 20;
    var hourThreshold = firstNum(s.offline_hours, d && d.offline_hours) || 48;
    var stale = s.stale === true || s.offline === true ||
      !!(latestTs != null && (LMNow() - latestTs) > staleHours * 3600);
    servers.forEach(function (x) {
      x.status = extServerState(x, latestSeq, latestTs, packThreshold, hourThreshold);
      x.missing = (latestSeq != null && x.lastSeenSeq != null) ? Math.max(0, latestSeq - x.lastSeenSeq) : null;
      if (stale && x.status === 'online') x.status = 'stale';
    });
    return {
      key: s.site_key || s.key || s.name || 'external',
      name: s.site_name || s.name || s.site_key || '外网站点',
      latestSeq: latestSeq,
      lastTs: latestTs,
      importTs: firstNum(s.last_import_ts, s.imported_at, d && d.last_import_ts),
      stale: stale, servers: servers, raw: s
    };
  }
  function LMNow() { return Math.floor(Date.now() / 1000); }

  function normExternal(d) {
    d = d || {};
    var rawSites = d.sites || d.groups;
    var sites = [];
    if (Array.isArray(rawSites) && rawSites.length) {
      rawSites.forEach(function (s) {
        var srvs = (s.servers || s.items || []).map(normExtServer);
        sites.push(makeSite(s, srvs, d));
      });
      return sites;
    }
    var flat = d.servers || d.items || [];
    if (!Array.isArray(flat) || !flat.length) return sites;
    var group = {};
    flat.forEach(function (x) {
      var k = x.site_key || x.site || 'external';
      if (!group[k]) group[k] = { site_key: k, site_name: x.site_name || k, servers: [] };
      group[k].servers.push(x);
    });
    Object.keys(group).forEach(function (k) {
      sites.push(makeSite(group[k], group[k].servers.map(normExtServer), d));
    });
    return sites;
  }

  function findExt(siteKey, id) {
    var sites = state.ext.sites || [];
    for (var i = 0; i < sites.length; i++) {
      if (sites[i].key !== siteKey) continue;
      for (var j = 0; j < sites[i].servers.length; j++) {
        if (String(sites[i].servers[j].id) === String(id)) return { site: sites[i], srv: sites[i].servers[j] };
      }
    }
    return null;
  }

  function extStatusMeta(s) {
    if (s.status === 'offline') return ['离线', 'offline'];
    if (s.status === 'missing') return [s.missing ? ('快照缺失(' + s.missing + ')') : '快照缺失', 'warn'];
    if (s.status === 'stale') return ['数据陈旧', 'warn'];
    return ['在线', 'success'];
  }
  function extDot(s) {
    return s.status === 'offline' ? 'offline' : (s.status === 'online' ? 'snapshot' : 'stale');
  }

  function renderExternal(force) {
    if (!el.extGroups) return;
    var sites = state.ext.sites || [];
    var sig = JSON.stringify(sites.map(function (g) {
      return [g.key, g.name, g.latestSeq, g.lastTs, g.stale,
        g.servers.map(function (s) { return [s.id, s.status, s.missing]; })];
    })) + '|' + state.ext.supported + '|' + state.ext.err + '|' + JSON.stringify(state.collapsed);
    if (!force && sig === extSig) return;
    extSig = sig;

    if (!sites.length) {
      var msg = !state.ext.supported
        ? '服务端未启用外网快照接口（/api/external/live）；外网数据在内网侧以只读快照展示。'
        : state.ext.err ? '外网快照读取失败，正在自动重试…'
          : '尚无外网快照，请在内网导入 .lmsnap 包；导入后自动出现，无需重启服务。';
      el.extGroups.innerHTML = '<div class="group">' +
        '<div class="ghead"><span class="caret">▾</span><i class="dot snapshot"></i>' +
        '<span class="gname">外网 · 快照</span><span class="gcnt">0/0</span>' +
        '<span class="gright"><span class="badge snapshot" style="font-size:8px">快照</span></span>' +
        '<span class="gmeta">外网服务器与内网无网络路径，仅展示快照</span></div>' +
        '<div class="gbody"><div class="gender' + (state.ext.err ? ' err' : '') + '">' + escHtml(msg) + '</div></div></div>';
      if (state.extSel) deselectExternal();
      return;
    }

    el.extGroups.innerHTML = sites.map(function (g) {
      var on = g.servers.filter(function (s) { return s.status === 'online'; }).length;
      var collapsed = !!state.collapsed['ext:' + g.key];
      var meta = (g.lastTs ? ('截止 ' + fmtShort(g.lastTs)) : '无快照时间') +
        (g.latestSeq != null ? (' · 最新包 #' + pad4(g.latestSeq)) : '') +
        (g.importTs ? (' · 导入 ' + fmtShort(g.importTs)) : '') +
        (g.stale ? ' · 数据陈旧，外网可能已停止打包或介质未送达' : '');
      var rows = g.servers.map(function (s) {
        var st = extStatusMeta(s);
        var m = s.metrics || {};
        var met1 = 'CPU' + fmtPctC(m.cpu) + ' · 内存' + fmtPctC(m.mem) +
          ' · ↓' + fmtNetC(m.rx) + ' ↑' + fmtNetC(m.tx) +
          (m.uptime != null ? (' · 运行' + fmtUptimeC(m.uptime)) : '');
        var met2 = (s.lastSeenTs ? ('截止 ' + fmtClock(s.lastSeenTs)) : '无快照时间') +
          (s.lastSeenSeq != null ? (' · 包 #' + pad4(s.lastSeenSeq)) : '') +
          (s.missing ? (' · 缺 ' + s.missing + ' 包') : '');
        return '<div class="srow xrow" data-ext-site="' + escHtml(g.key) + '" data-ext-id="' + escHtml(String(s.id)) + '" title="' +
          escHtml(s.name + ' / ' + s.ip + ' · ' + st[0] + ' · ' + met1 + ' · ' + met2) + '">' +
          '<div class="xline"><i class="dot ' + extDot(s) + '"></i>' +
          '<span class="snm">' + escHtml(s.name) + '</span>' +
          '<span class="typb" style="font-size:8.4px;padding:0 4px">' + escHtml(TYPE_LABELS[s.type] || s.type || '—') + '</span>' +
          '<span class="sip">' + escHtml(s.ip) + '</span>' +
          '<span class="sbadge"><span class="badge ' + st[1] + '">' + escHtml(st[0]) + '</span></span></div>' +
          '<div class="xmet">' + escHtml(met1) + '</div>' +
          '<div class="xmet">' + escHtml(met2) + '</div></div>';
      }).join('');
      if (!g.servers.length) {
        // R-13：有站点与快照包、但包内 0 台服务器时给出明确空态，避免展开后一片空白
        rows = '<div class="gender">该站点最新包内无服务器记录（' +
          (g.latestSeq != null ? ('第 ' + pad4(g.latestSeq) + ' 包') : '包号未知') +
          (g.lastTs ? (' · 截止 ' + fmtShort(g.lastTs)) : '') +
          '）；可能外网侧尚未登记服务器，或该包内容为空。</div>';
      }
      return '<div class="group" data-gkey="ext:' + escHtml(g.key) + '">' +
        '<div class="ghead" data-ext-toggle="' + escHtml(g.key) + '">' +
        '<span class="caret">' + (collapsed ? '▸' : '▾') + '</span>' +
        '<i class="dot ' + (g.stale ? 'stale' : 'snapshot') + '"></i>' +
        '<span class="gname">外网 · ' + escHtml(g.name) + '</span>' +
        '<span class="gcnt">' + on + '/' + g.servers.length + '</span>' +
        '<span class="gright"><span class="badge snapshot" style="font-size:8px">快照</span>' +
        (g.stale ? '<span class="badge warn" style="font-size:8px">陈旧</span>' : '') + '</span>' +
        '<span class="gmeta">' + escHtml(meta) + '</span></div>' +
        '<div class="gbody"' + (collapsed ? ' hidden' : '') + '>' + rows + '</div></div>';
    }).join('');

    if (state.extSel && !findExt(state.extSel.siteKey, state.extSel.id)) deselectExternal();
    else if (state.extSel) {
      var cur = findExt(state.extSel.siteKey, state.extSel.id);
      if (cur) renderExtHeader(cur.site, cur.srv); // 快照更新后同步状态/截止时间
    }
    markExtSelected();
    applyScope();
  }

  function markExtSelected() {
    $$('#extGroups .srow').forEach(function (r) {
      var on = !!(state.extSel && String(r.dataset.extId) === String(state.extSel.id) &&
        r.dataset.extSite === state.extSel.siteKey);
      r.classList.toggle('sel', on);
    });
  }

  /* ---------- 外网快照详情 ---------- */
  var EXT_TMPL =
    '<div class="dhead">' +
      '<i class="stripe" id="eStripe"></i>' +
      '<span class="dname" id="eName">—</span>' +
      '<span class="dip mono" id="eIp"></span>' +
      '<span class="typb" id="eTyp"></span>' +
      '<span class="badge" id="eBadge"></span>' +
      '<span class="sp"></span>' +
      '<button class="dclose" id="eClose" type="button" title="关闭详情（Esc）">✕</button>' +
    '</div>' +
    '<div class="dmeta mono" id="eMeta"></div>' +
    '<div class="derr" id="eErr" hidden></div>' +
    '<div class="note-box warn" id="eNoOps">外网服务器与内网无网络路径：不支持快捷登录与探针下发，请在外网侧 LMonitorServer 操作。</div>' +
    '<div class="dtiles">' +
      '<div class="tile"><div class="tl">CPU（快照）</div><div class="tv" id="eCpu">—</div>' +
        '<div class="tbar"><i id="eCpuBar"></i></div></div>' +
      '<div class="tile"><div class="tl">内存（快照）</div><div class="tv" id="eMem">—</div>' +
        '<div class="tbar"><i id="eMemBar"></i></div></div>' +
      '<div class="tile"><div class="tl">下行 ↓</div><div class="tv" id="eRx">—</div></div>' +
      '<div class="tile"><div class="tl">上行 ↑</div><div class="tv" id="eTx">—</div></div>' +
    '</div>' +
    '<div class="dinfo" id="eInfo"></div>' +
    '<div class="dsec"><span>快照趋势</span><span class="hint" id="eTrendHint">按包粒度 · 不插值</span>' +
      '<span class="sp"></span>' +
      '<span class="netlegend"><span class="rx"><i></i>CPU</span><span class="tx"><i></i>内存</span></span>' +
      '<div class="seg" id="segExtRange">' +
        '<button type="button" data-range="24h" class="active">24 小时</button>' +
        '<button type="button" data-range="7d">7 天</button></div>' +
    '</div>' +
    '<div class="chartbox" style="height:112px"><canvas id="eTrend"></canvas>' +
      '<div class="cmsg" id="eTrendMsg">载入快照趋势…</div></div>' +
    '<div class="dsec"><span>扩展信息</span><span class="hint">快照内静态信息</span></div>' +
    '<div class="dext" id="eExt">' +
      '<div><span class="xl">主机名</span><span class="xv mono" id="exHost">—</span></div>' +
      '<div><span class="xl">操作系统</span><span class="xv" id="exOs">—</span></div>' +
      '<div><span class="xl">内核</span><span class="xv mono" id="exKernel">—</span></div>' +
      '<div><span class="xl">CPU 架构</span><span class="xv mono" id="exArch">—</span></div>' +
      '<div><span class="xl">CPU 型号</span><span class="xv" id="exModel">—</span></div>' +
      '<div><span class="xl">探针版本</span><span class="xv mono" id="exProbe">—</span></div>' +
    '</div>' +
    '<div class="note-box" id="eSource">—</div>';

  function buildExtDetail() {
    if (extBuilt) return;
    extBuilt = true;
    var box = document.createElement('div');
    box.className = 'dbody';
    box.id = 'extBody';
    box.hidden = true;
    box.innerHTML = EXT_TMPL;
    el.detailPanel.appendChild(box);
    extRefs = {
      body: box, close: $('eClose'), stripe: $('eStripe'), name: $('eName'), ip: $('eIp'),
      typ: $('eTyp'), badge: $('eBadge'), meta: $('eMeta'), err: $('eErr'),
      cpu: $('eCpu'), cpuBar: $('eCpuBar'), mem: $('eMem'), memBar: $('eMemBar'),
      rx: $('eRx'), tx: $('eTx'), info: $('eInfo'), trendHint: $('eTrendHint'),
      trend: $('eTrend'), trendMsg: $('eTrendMsg'), range: $('segExtRange'),
      xHost: $('exHost'), xOs: $('exOs'), xKernel: $('exKernel'),
      xArch: $('exArch'), xModel: $('exModel'), xProbe: $('exProbe'),
      source: $('eSource')
    };
    extRefs.close.addEventListener('click', deselectExternal);
    $$('#segExtRange button').forEach(function (b) {
      b.addEventListener('click', function () {
        state.extRange = b.dataset.range === '7d' ? '7d' : '24h';
        $$('#segExtRange button').forEach(function (x) { x.classList.toggle('active', x === b); });
        loadExtTrend();
      });
    });
  }

  function setExtText(node, v) {
    if (!node) return;
    var ok = v != null && String(v) !== '';
    node.textContent = ok ? String(v) : '—';
    node.className = node.className.replace(/\s*miss\b/g, '') + (ok ? '' : ' miss');
  }

  function extMetricSet(m) {
    m = m || {};
    var cpu = firstNum(m.cpu_pct, m.cpu_avg, m.cpu, m.cpu_usage);
    var mem = firstNum(m.mem_pct, m.mem_avg, m.mem, m.mem_usage);
    if (mem == null) {
      var used = firstNum(m.mem_used_kb, m.mem_used);
      var total = firstNum(m.mem_total_kb, m.mem_total);
      if (used != null && total) mem = used / total * 100;
    }
    return {
      cpu: cpu, mem: mem,
      rx: firstNum(m.net_rx_kbps, m.rx_kbps, m.rx),
      tx: firstNum(m.net_tx_kbps, m.tx_kbps, m.tx),
      uptime: firstNum(m.uptime_seconds, m.uptime_s, m.uptime),
      cores: firstNum(m.cpu_cores, m.cores),
      load: m.load
    };
  }

  function extBar(node, pct) {
    if (!node) return;
    var v = (pct == null || isNaN(pct)) ? 0 : Math.max(0, Math.min(100, pct));
    node.style.width = v.toFixed(1) + '%';
    node.className = v >= 85 ? 'hot' : '';
  }

  function renderExtHeader(site, srv) {
    if (!extRefs.name) return;
    var st = extStatusMeta(srv);
    extRefs.name.textContent = srv.name || '—';
    extRefs.name.title = srv.name || '';
    extRefs.ip.textContent = srv.ip || '';
    extRefs.typ.textContent = TYPE_LABELS[srv.type] || srv.type || '';
    extRefs.badge.className = 'badge ' + st[1];
    extRefs.badge.textContent = st[0];
    extRefs.stripe.style.background = srv.status === 'online' ? '#38dbe8'
      : srv.status === 'offline' ? '#ff8f8f' : '#f5c451';
    var meta = ['来源：外网快照', '站点 ' + site.name,
      site.lastTs ? ('数据截止 ' + fmtShort(site.lastTs)) : '无快照时间'];
    if (site.latestSeq != null) meta.push('最新包 #' + pad4(site.latestSeq));
    extRefs.meta.textContent = meta.join(' · ');
    extRefs.meta.title = extRefs.meta.textContent;
  }

  function renderExtData(site, srv, raw, envelope) {
    var m = extMetricSet((envelope && envelope.metrics) || raw.metrics || raw);
    if (m.cpu == null && m.mem == null && srv.metrics) {
      var fallback = extMetricSet(srv.metrics);
      if (fallback.cpu != null) m.cpu = fallback.cpu;
      if (fallback.mem != null) m.mem = fallback.mem;
      if (fallback.rx != null) m.rx = fallback.rx;
      if (fallback.tx != null) m.tx = fallback.tx;
      if (fallback.uptime != null) m.uptime = fallback.uptime;
    }
    if (m.rx == null && srv.metrics) m.rx = srv.metrics.rx;
    if (m.tx == null && srv.metrics) m.tx = srv.metrics.tx;
    if (m.mem == null && srv.metrics) m.mem = srv.metrics.mem;
    if (m.cpu == null && srv.metrics) m.cpu = srv.metrics.cpu;
    if (m.uptime == null && srv.metrics) m.uptime = srv.metrics.uptime;

    extRefs.cpu.textContent = m.cpu == null ? '—' : fmtPct(m.cpu);
    extRefs.mem.textContent = m.mem == null ? '—' : fmtPct(m.mem);
    extRefs.rx.textContent = m.rx == null ? '—' : fmtNet(m.rx);
    extRefs.tx.textContent = m.tx == null ? '—' : fmtNet(m.tx);
    extBar(extRefs.cpuBar, m.cpu);
    extBar(extRefs.memBar, m.mem);

    var info = [];
    if (m.uptime != null) info.push('已运行 ' + fmtUptime(m.uptime));
    if (m.cores != null) info.push(m.cores + ' 核');
    if (m.load && m.load.length === 3) {
      info.push('负载 ' + fmtDec(m.load[0]) + ' / ' + fmtDec(m.load[1]) + ' / ' + fmtDec(m.load[2]));
    }
    if (srv.missing) info.push('连续 ' + srv.missing + ' 个包未出现');
    if (srv.lastSeenTs) info.push('最后出现 ' + fmtShort(srv.lastSeenTs));
    extRefs.info.textContent = info.length ? info.join(' · ') : '快照中无更多运行信息';

    setExtText(extRefs.xHost, raw.hostname || srv.raw.hostname);
    setExtText(extRefs.xOs, raw.os || srv.raw.os);
    setExtText(extRefs.xKernel, raw.kernel || srv.raw.kernel);
    setExtText(extRefs.xArch, raw.cpu_arch || srv.raw.cpu_arch);
    setExtText(extRefs.xModel, raw.cpu_model || srv.raw.cpu_model);
    setExtText(extRefs.xProbe, raw.probe_version || srv.raw.probe_version);

    var parts = ['来源站点 ' + site.name];
    if (site.latestSeq != null) parts.push('最新包 #' + pad4(site.latestSeq));
    if (site.lastTs) parts.push('快照 ' + fmtTime(site.lastTs));
    if (site.importTs) parts.push('导入 ' + fmtShort(site.importTs));
    if (raw.seq != null) parts.push('本机最后出现包 #' + pad4(raw.seq));
    extRefs.source.textContent = parts.join(' · ');
    extRefs.trendHint.textContent = state.extRange === '7d' ? '最近 7 天 · 每包一个点' : '最近 24 小时 · 每包一个点';
  }

  function selectExternal(siteKey, id) {
    var found = findExt(siteKey, id);
    if (!found) return;
    if (state.selectedId !== null) deselectInternal();
    state.extSel = { siteKey: siteKey, id: found.srv.id };
    state.extDetail = null;
    buildExtDetail();
    el.detailPh.hidden = true;
    if (refs.body) refs.body.hidden = true;
    extRefs.body.hidden = false;
    renderExtHeader(found.site, found.srv);
    renderExtData(found.site, found.srv, found.srv.raw || {}, null);
    markExtSelected();
    if (linkGraph) linkGraph.setSelected(null);
    loadExtDetail();
    loadExtTrend();
  }

  function deselectExternal() {
    if (!state.extSel) return;
    state.extSel = null;
    state.extDetail = null;
    state.extTrendSeq++;
    if (extRefs.body) extRefs.body.hidden = true;
    if (state.selectedId === null) el.detailPh.hidden = false;
    markExtSelected();
  }

  function loadExtDetail() {
    if (!state.extSel) return;
    var sel = { siteKey: state.extSel.siteKey, id: state.extSel.id };
    api('/api/external/servers/' + encodeURIComponent(sel.id), { timeout: 15000 }).then(function (d) {
      if (!state.extSel || String(state.extSel.id) !== String(sel.id)) return;
      var raw = (d && (d.server || d.item)) || d || {};
      var found = findExt(sel.siteKey, sel.id);
      if (!found) return;
      state.extDetail = raw;
      if (extRefs.err) extRefs.err.hidden = true;
      renderExtHeader(found.site, found.srv);
      renderExtData(found.site, found.srv, raw, d);
    }).catch(function (e) {
      if (e && e.auth) return;
      if (extRefs.err && state.extSel) {
        extRefs.err.hidden = false;
        extRefs.err.textContent = e.status === 404
          ? '服务端未提供外网服务器详情接口（/api/external/servers/{id}），已展示列表快照字段。'
          : ('详情读取失败：' + (e.message || '未知错误'));
      }
    });
  }

  function loadExtTrend() {
    if (!state.extSel) return;
    var sel = { siteKey: state.extSel.siteKey, id: state.extSel.id };
    var seq = ++state.extTrendSeq;
    if (extRefs.trendMsg) {
      extRefs.trendMsg.hidden = false;
      extRefs.trendMsg.textContent = '载入快照趋势…';
    }
    api('/api/external/servers/' + encodeURIComponent(sel.id) + '/trend?range=' + encodeURIComponent(state.extRange),
      { timeout: 15000 })
      .then(function (d) {
        if (seq !== state.extTrendSeq || !state.extSel || String(state.extSel.id) !== String(sel.id)) return;
        var pts = Array.isArray(d) ? d : ((d && (d.points || d.items || d.series)) || []);
        if (!pts.length) {
          if (extRefs.trendMsg) {
            extRefs.trendMsg.hidden = false;
            extRefs.trendMsg.textContent = '该范围暂无快照点（按包粒度，不插值伪造趋势）';
          }
          drawExtTrend([], [], []);
          return;
        }
        var labels = [], cpu = [], mem = [];
        pts.forEach(function (p) {
          labels.push(fmtShort(p.snapshot_ts || p.ts));
          var mm = extMetricSet(p);
          cpu.push(mm.cpu);
          mem.push(mm.mem);
        });
        if (extRefs.trendMsg) extRefs.trendMsg.hidden = true;
        drawExtTrend(labels, cpu, mem);
      }).catch(function (e) {
        if (e && e.auth) return;
        if (seq !== state.extTrendSeq) return;
        if (extRefs.trendMsg) {
          extRefs.trendMsg.hidden = false;
          extRefs.trendMsg.textContent = e.status === 404
            ? '趋势接口未启用（/api/external/servers/{id}/trend）'
            : ('趋势读取失败：' + (e.message || '未知错误'));
        }
        drawExtTrend([], [], []);
      });
  }

  function drawExtTrend(labels, cpu, mem) {
    var view = canvasCtx(extRefs.trend);
    if (!view) return;
    var ctx = view.ctx, w = view.w, h = view.h;
    ctx.clearRect(0, 0, w, h);
    var pad = { l: 26, r: 8, t: 6, b: 14 };
    var pw = Math.max(1, w - pad.l - pad.r), ph = Math.max(1, h - pad.t - pad.b);
    ctx.strokeStyle = 'rgba(255,255,255,.07)';
    ctx.lineWidth = 1;
    ctx.fillStyle = '#6f86a4';
    ctx.font = '8.5px ' + getComputedStyle(document.body).fontFamily;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    [0, 50, 100].forEach(function (v) {
      var y = pad.t + ph - (v / 100) * ph;
      ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
      ctx.fillText(String(v), pad.l - 3, y);
    });
    var n = labels.length;
    if (!n) return;
    function xAt(i) { return pad.l + (n <= 1 ? pw / 2 : (pw * i) / (n - 1)); }
    function yAt(v) { return pad.t + ph - (Math.max(0, Math.min(100, v)) / 100) * ph; }
    var seen = {};
    for (var t = 0; t < 4; t++) {
      var idx = Math.round((n - 1) * t / 3);
      if (seen[idx]) continue;
      seen[idx] = 1;
      var x = xAt(idx);
      ctx.strokeStyle = 'rgba(255,255,255,.035)';
      ctx.beginPath(); ctx.moveTo(x, pad.t); ctx.lineTo(x, h - pad.b); ctx.stroke();
      if (labels[idx]) {
        ctx.fillStyle = '#6f86a4';
        ctx.textAlign = idx === 0 ? 'left' : (idx === n - 1 ? 'right' : 'center');
        ctx.textBaseline = 'top';
        ctx.fillText(labels[idx], x, h - pad.b + 3);
      }
    }
    function line(data, color, fill) {
      ctx.beginPath();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.6;
      ctx.lineJoin = 'round';
      var started = false, firstX = null, lastX = null, minY = Infinity, maxY = -Infinity;
      for (var i = 0; i < n; i++) {
        if (data[i] == null) { started = false; continue; }
        var px = xAt(i), py = yAt(data[i]);
        if (!started) { ctx.moveTo(px, py); started = true; }
        else ctx.lineTo(px, py);
        if (firstX == null) firstX = px;
        lastX = px;
        if (py < minY) minY = py;
        if (py > maxY) maxY = py;
      }
      ctx.stroke();
      if (fill && firstX != null) {
        var grad = ctx.createLinearGradient(0, pad.t, 0, h - pad.b);
        grad.addColorStop(0, 'rgba(56,219,232,.22)');
        grad.addColorStop(1, 'rgba(56,219,232,0)');
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.moveTo(firstX, h - pad.b);
        for (var j = 0; j < n; j++) {
          if (data[j] == null) continue;
          ctx.lineTo(xAt(j), yAt(data[j]));
        }
        ctx.lineTo(lastX, h - pad.b);
        ctx.closePath();
        ctx.fill();
      }
      // 稀疏点：每个快照点画小圆，强调“每包一个点”
      if (n <= 40) {
        for (var k = 0; k < n; k++) {
          if (data[k] == null) continue;
          ctx.beginPath();
          ctx.arc(xAt(k), yAt(data[k]), 1.8, 0, Math.PI * 2);
          ctx.fillStyle = color;
          ctx.fill();
        }
      }
    }
    line(cpu, '#38dbe8', true);
    line(mem, '#b98cff', false);
  }

  function loadExternal() {
    return api('/api/external/live', { boot: !state.ext.hasData }).then(function (d) { // 首轮消费内联数据
      state.ext.hasData = true;
      state.ext.err = false;
      state.ext.supported = true;
      state.ext.sites = normExternal(d || {});
      if (!state.hasData) {
        el.cardsMsg.hidden = true;
        el.cards.hidden = false;
      }
      renderExternal(false);
      renderKpis();
      applyScope();
    }).catch(function (e) {
      if (e && e.auth) return;
      if (e.status === 404) {
        state.ext.supported = false;
        state.ext.hasData = false;
        state.ext.sites = [];
      } else {
        state.ext.err = true;
      }
      renderExternal(false);
      renderKpis();
      if (!state.hasData) renderCards();
    });
  }

  /* ================= 左右分栏拖拽调宽 =================
   * 左栏 200–480px，右栏至少 360px；拖拽过程实时生效，mouseup 落盘 localStorage['lmonitorserver.split']。 */
  function splitBounds() {
    var cs = window.getComputedStyle(el.main);
    var avail = el.main.clientWidth - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0);
    var splitW = el.splitter ? el.splitter.offsetWidth : 8;
    var max = Math.max(SPLIT_MIN, Math.min(SPLIT_MAX, avail - RIGHT_MIN - splitW));
    return { min: SPLIT_MIN, max: max };
  }

  function applySplit(w, persist) {
    var b = splitBounds();
    var width = Math.round(Math.max(b.min, Math.min(b.max, w)));
    splitW = width;
    el.side.style.width = width + 'px';
    el.splitter.setAttribute('aria-valuenow', String(width));
    if (persist) {
      try { localStorage.setItem(SPLIT_KEY, String(width)); } catch (e) { /* 隐私模式忽略 */ }
    }
    drawNetSoon(); // 分栏变化 → 网络图按新宽度重设像素尺寸重绘，避免模糊
    return width;
  }

  function readSplit() {
    try {
      var v = parseFloat(localStorage.getItem(SPLIT_KEY));
      if (isFinite(v) && v > 0) return v;
    } catch (e) { /* 读取失败用默认值 */ }
    return SPLIT_DEFAULT;
  }

  function initSplitter() {
    if (!el.splitter || !el.side) return;
    splitW = readSplit();
    if (window.innerWidth > 1020) applySplit(splitW, false);

    el.splitter.addEventListener('mousedown', function (e) {
      if (e.button !== 0 || window.innerWidth <= 1020) return;
      e.preventDefault();
      var startX = e.clientX;
      var startW = el.side.offsetWidth;
      document.body.classList.add('dragging');
      el.splitter.classList.add('dragging');
      function onMove(ev) { applySplit(startW + (ev.clientX - startX), false); }
      function onUp() {
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
        document.body.classList.remove('dragging');
        el.splitter.classList.remove('dragging');
        applySplit(el.side.offsetWidth, true); // 仅 mouseup 时记忆宽度
      }
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });

    el.splitter.addEventListener('dblclick', function () { applySplit(SPLIT_DEFAULT, true); });

    el.splitter.addEventListener('keydown', function (e) { // 键盘微调（无障碍）
      var step = e.shiftKey ? 32 : 12;
      if (e.key === 'ArrowLeft') { applySplit(splitW - step, true); e.preventDefault(); }
      else if (e.key === 'ArrowRight') { applySplit(splitW + step, true); e.preventDefault(); }
    });

    window.addEventListener('resize', function () { // 窗口缩放时夹紧，避免布局溢出
      drawNetSoon(); // 窄屏/宽屏都需按新宽度重绘网络图
      if (window.innerWidth <= 1020) return; // 窄屏为上下堆叠，宽度交给 CSS
      applySplit(splitW, false);
    });
  }

  /* ================= 退出登录 ================= */
  function doLogout() {
    el.btnLogout.disabled = true;
    api('/api/auth/logout', { method: 'POST' }).then(function () {
      location.replace('/login');
    }).catch(function () {
      location.replace('/login'); // 登出接口异常也强制回登录页，避免卡死
    });
  }

  /* ================= 初始化 ================= */
  function init() {
    el = {
      who: $('who'),
      btnLogout: $('btnLogout'),
      connErr: $('connErr'),
      connErrText: $('connErrText'),
      main: $('main'),
      side: $('side'),
      splitter: $('splitter'),
      cards: $('cards'),
      cardsMsg: $('cardsMsg'),
      srvSummary: $('srvSummary'),
      detailPanel: $('detailPanel'),
      detailPh: $('detailPh'),
      kpiStrip: $('kpiStrip'),
      segScope: $('segScope'),
      grpInternal: $('grpInternal'),
      intHead: $('intHead'),
      intCards: $('intCards'),
      intEmpty: $('intEmpty'),
      intCnt: $('intCnt'),
      intMeta: $('intMeta'),
      extGroups: $('extGroups')
    };

    el.btnLogout.addEventListener('click', doLogout);

    /* 接管首屏服务端渲染好的卡片（/ 路由把 /api/live 的同一份数据直接写进 HTML）：
     * 复用现有节点而不是重建，避免首屏出现"闪一下又重排"；节点结构由 cardRefs 与
     * 服务端 _card_html 共用同一套 class 约定。 */
    function adoptCards() {
      if (!el.intCards) return;
      var nodes = el.intCards.querySelectorAll('.scard[data-sid]');
      Array.prototype.forEach.call(nodes, function (root) {
        var sid = Number(root.getAttribute('data-sid'));
        if (!sid || cardMap[sid]) return;
        var refs = {
          root: root,
          stripe: root.querySelector('.ststripe'),
          nm: root.querySelector('.nm'),
          badge: root.querySelector('.badge'),
          ip: root.querySelector('.ip'),
          typb: root.querySelector('.typb'),
          dot: root.querySelector('.hb-dot'),
          hbtxt: root.querySelector('.hbtxt')
        };
        if (!refs.stripe || !refs.nm || !refs.badge || !refs.hbtxt) return;
        root.addEventListener('click', function () { select(sid); });
        cardMap[sid] = refs;
      });
    }
    adoptCards();

    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      var open = $$('.mask').filter(function (m) { return !m.hidden; });
      if (open.length) {
        var top = open[open.length - 1];
        if (top.id === 'termMask') closeTerminal();
        else top.hidden = true;
        return;
      }
      if (state.selectedId !== null || state.extSel) deselect();
    });

    state.scope = readScope();
    if (el.segScope) {
      $$('#segScope button').forEach(function (b) {
        b.addEventListener('click', function () { setScope(b.dataset.scope); });
      });
    }
    applyScope();

    if (el.intHead) {
      el.intHead.addEventListener('click', function () {
        var collapsed = !el.intCards.hidden;
        el.intCards.hidden = collapsed;
        el.intHead.querySelector('.caret').textContent = collapsed ? '▸' : '▾';
      });
    }
    if (el.extGroups) {
      el.extGroups.addEventListener('click', function (e) {
        var head = e.target.closest ? e.target.closest('.ghead') : null;
        if (head && head.dataset.extToggle) {
          var key = head.dataset.extToggle;
          state.collapsed['ext:' + key] = !state.collapsed['ext:' + key];
          var body = head.nextElementSibling;
          if (body) body.hidden = !!state.collapsed['ext:' + key];
          var caret = head.querySelector('.caret');
          if (caret) caret.textContent = body && body.hidden ? '▸' : '▾';
          return;
        }
        var row = e.target.closest ? e.target.closest('.srow') : null;
        if (row && row.dataset.extSite) selectExternal(row.dataset.extSite, row.dataset.extId);
      });
    }

    // 快捷登录 / 终端 / RDP 弹层
    $$('[data-close-login]').forEach(function (b) {
      b.addEventListener('click', function () { closeMask('loginMask'); });
    });
    if ($('btnLoginGo')) $('btnLoginGo').addEventListener('click', startSsh);
    if ($('btnTermClose')) $('btnTermClose').addEventListener('click', closeTerminal);
    if ($('btnTermClose2')) $('btnTermClose2').addEventListener('click', closeTerminal);
    $$('[data-close-rdp]').forEach(function (b) {
      b.addEventListener('click', function () { closeMask('rdpMask'); });
    });
    if ($('btnRdpDownload')) $('btnRdpDownload').addEventListener('click', downloadRdp);
    if ($('btnRdpCopy')) {
      $('btnRdpCopy').addEventListener('click', function () {
        var u = (state.rdp && state.rdp.username) || '';
        if (!u) return toast('服务端未返回用户名', true);
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(u).then(function () { toast('用户名已复制：' + u, false); },
            function () { toast('复制失败，请手动记下：' + u, true); });
        } else {
          toast('用户名：' + u, false);
        }
      });
    }
    ['loginMask', 'rdpMask'].forEach(function (id) {
      var mask = $(id);
      if (mask) mask.addEventListener('click', function (e) { if (e.target === mask) mask.hidden = true; });
    });

    window.addEventListener('resize', function () {
      clearTimeout(state.extResizeTimer);
      state.extResizeTimer = setTimeout(function () {
        if (state.extSel) loadExtTrend();
        termSendResize();
      }, 160);
    });

    initSplitter();
    // 心跳指示灯不再统一定时翻转：每台在线服务器按各自实测上报间隔起摆（syncDot）

    api('/api/auth/me', { boot: true }).then(function (d) { // 顶部展示当前用户（失败可忽略）
      if (d && d.username) el.who.textContent = d.username;
      if (d && (d.role === 'viewer' || d.role === 'admin')) state.role = d.role;
      if (d && d.role === 'viewer' && state.selectedId !== null) applyCred();
    }).catch(function (e) { if (e && e.auth) return; });

    pollers.live = makePoller(loadLive, POLL_LIVE_MS); // 全量 2s 轮询即刻启动（首轮用内联数据）
    pollers.external = makePoller(loadExternal, POLL_EXTERNAL_MS); // 外网快照 5s 轮询（只读）

    // 非关键渲染推迟到首屏出卡 + load 之后的空闲时段：链路图、错误日志采集框
    afterFirstCards(function () {
      idle(function () { ensureLinkGraph(); }, { timeout: 1200 });
      idle(function () { loadScript('/assets/errorlog.js?v=20261221a').catch(function () {}); },
           { timeout: 2500 });
    });

    // 页面隐藏时暂停全部轮询与动画，回到前台立即补一次数据（省电、省服务端压力）
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        if (hb.running) { hb.running = false; if (hb.raf) cancelAnimationFrame(hb.raf); hb.raf = 0; }
        if (net.timer) { clearInterval(net.timer); net.timer = 0; }
      } else {
        loadLive();
        if (state.selectedId !== null) {
          state.detailTs = null; // 回前台立即补一次详情
          loadDetail(state.selectedId);
          loadPulse(state.selectedId);
          hbStart();
          netStart();
        }
        if (linkGraph) loadLinks();
      }
    });
  }

  // 脚本在 body 末尾以 async 加载：骨架（#cards）解析完即可初始化，不必再等 DOMContentLoaded
  // 的一个事件循环轮次，首屏卡片可见时间因此提前。
  if (document.getElementById('cards') || document.readyState !== 'loading') {
    init();
  } else {
    document.addEventListener('DOMContentLoaded', init);
  }
})();
