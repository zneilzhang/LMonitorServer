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

  /* ---------- 状态 ---------- */
  var state = {
    servers: [],            // /api/live 最新快照
    map: {},                // id -> server
    selectedId: null,       // 当前选中服务器
    hasData: false,         // 是否成功拿到过 /api/live
    liveErr: false,         // 最近一次全量请求是否失败
    pulse: null,            // 最近一次 pulse 响应
    detailLoaded: false     // 当前选中是否已收到 /api/live/{id} 响应
  };
  var hb = { beats: [], online: false, running: false, raf: 0 }; // beats：每次在线 pulse 的时刻（ms）
  var net = { id: null, rx: [], tx: [], loading: false, timer: 0, raf: 0 }; // rx/tx：[[ts, kb/s], ...] 按 ts 升序
  var dotRec = {};        // id -> { lastSeen, interval, phase, timer }：心跳灯实测间隔与相位

  var el = {};          // 静态骨架引用
  var refs = {};        // 详情面板内部引用
  var cardMap = {};     // id -> 卡片内部引用（增量更新，避免整格重建闪烁）
  var detailBuilt = false;
  var pollers = { live: null, links: null, detail: null, pulse: null };
  var linkGraph = null;       // v1.6 服务器 IP 正/反链图组件
  var splitW = SPLIT_DEFAULT; // 逻辑左栏宽度（窄屏切换后仍能恢复）

  function $(id) { return document.getElementById(id); }

  /* ================= fetch 封装 =================
   * 401 → 跳 /login；超时/网络异常转可读错误；业务错误带 status。 */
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

  /* ================= 轮询器 =================
   * 上一次完成后隔 interval 再排下一次，避免请求堆叠；stop() 可撤销。 */
  function makePoller(fn, interval) {
    var stopped = false, timer = null, running = false;
    function tick() {
      if (stopped) return;
      if (running) { timer = setTimeout(tick, interval); return; }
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

  /* ================= 通用小组件 ================= */
  function setStatusBadge(badge, status) {
    var known = !!STATUS_LABELS[status];
    badge.className = 'badge' + (known ? ' ' + status : '');
    badge.textContent = known ? STATUS_LABELS[status] : (status || '未知');
  }
  function setBar(bar, pct) { // CPU/内存 进度条
    var v = (pct == null || isNaN(pct)) ? 0 : Math.max(0, Math.min(100, pct));
    bar.style.width = v.toFixed(1) + '%';
    bar.className = (v >= 85) ? 'hot' : '';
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
      r.dot.className = 'hb-dot ' + (rec.phase ? 'on-w' : 'on-g');
      r.dot.title = '心跳正常：实测上报间隔约 ' + rec.interval + ' 秒，指示灯按该间隔交替绿/白';
      return;
    }
    r.dot.className = 'hb-dot off';
    var hint = DOT_HINTS[srv.status] || '状态未知';
    if (srv.status === 'offline' && srv.last_seen) hint += '（最后上报 ' + relTime(srv.last_seen) + '）';
    r.dot.title = hint;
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

  function cardRefs(srv) {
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
    root.addEventListener('click', function () { select(id); });
    el.cards.appendChild(root);
    return { root: root, stripe: stripe, nm: nm, badge: badge, ip: ip, typb: typb,
             dot: dot, hbtxt: hbtxt };
  }

  function updateCard(r, srv) {
    r.nm.textContent = srv.name || '—';
    r.root.title = (srv.name || '—') + '（' + (srv.ip || '') + '）';
    r.ip.textContent = srv.ip || '—';
    r.typb.textContent = TYPE_LABELS[srv.type] || srv.type || '—';
    setStatusBadge(r.badge, srv.status);
    r.stripe.style.background = STATUS_COLORS[srv.status] || '#9fb0c9';

    syncDot(srv);
    paintDot(r, srv);
    r.hbtxt.className = 'hbtxt';
    if (srv.status === 'online') {
      var iv = dotRecOf(srv.id).interval;
      r.hbtxt.className = 'hbtxt on';
      // 契约 11.6：在线但 metrics 为 null（刚创建/尚未采样）时给出"等待数据"
      r.hbtxt.textContent = (srv.metrics ? '心跳正常 · 约每 ' + iv + ' 秒' : '心跳正常 · 等待数据');
    } else if (srv.status === 'offline') {
      r.hbtxt.textContent = srv.last_seen ? ('无心跳 · 最后上报 ' + relTime(srv.last_seen)) : '无心跳 · 从未上报';
    } else if (srv.status === 'no_key') {
      r.hbtxt.textContent = '密钥未配置 · 不产生心跳';
    } else if (srv.status === 'not_instrumented') {
      r.hbtxt.textContent = '未接入探针';
    } else {
      r.hbtxt.textContent = srv.status || '状态未知';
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

    if (!state.hasData) {
      showCardsMsg(state.liveErr ? 'err' : 'loading');
    } else if (!list.length) {
      showCardsMsg('empty');
    } else {
      el.cardsMsg.hidden = true;
      el.cards.hidden = false;
      var seen = {};
      list.forEach(function (s) {
        seen[s.id] = true;
        var r = cardMap[s.id];
        if (!r) r = cardMap[s.id] = cardRefs(s); // 列表按 id 升序，新服务器追加在尾部
        updateCard(r, s);
      });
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
    el.srvSummary.textContent = list.length ? ('共 ' + list.length + ' 台 · 在线 ' + online) : '';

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
      dProcs: $('dProcs'), dProcsEmpty: $('dProcsEmpty')
    };
    refs.dClose.addEventListener('click', deselect);
  }

  function applyHeader(s) {
    refs.dName.textContent = s.name || '—';
    refs.dName.title = s.name || '';
    refs.dIp.textContent = s.ip || '';
    refs.dTyp.textContent = TYPE_LABELS[s.type] || s.type || '';
    setStatusBadge(refs.dBadge, s.status);
    refs.stripe.style.background = STATUS_COLORS[s.status] || '#9fb0c9';
  }

  function applyMeta(s) {
    var parts = [];
    if (s.hostname) parts.push(s.hostname);
    if (s.os) parts.push(s.os);
    if (s.kernel) parts.push('内核 ' + s.kernel);
    var txt = parts.length ? parts.join(' · ') : '探针静态信息尚未上报';
    refs.dMeta.textContent = txt;
    refs.dMeta.title = txt;
  }

  /* 扩展信息：主机名/操作系统/内核/CPU 架构·型号·厂家；null 或空串显示 — */
  function setExtField(node, v) {
    if (!node) return;
    var ok = (v != null && String(v) !== '');
    node.textContent = ok ? String(v) : '—';
    node.title = ok ? String(v) : '';
    node.className = node.className.replace(/\s*miss\b/g, '') + (ok ? '' : ' miss');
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
      refs.tCpu.textContent = fmtPct(m.cpu_pct);
      refs.tMem.textContent = fmtMemPair(m.mem_used_kb, m.mem_total_kb);
      refs.tRx.textContent = fmtNet(m.net_rx_kbps);
      refs.tTx.textContent = fmtNet(m.net_tx_kbps);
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
      refs.dInfo.textContent = info.join(' · ');
      netAppendLive(m); // 以 metrics.ts 为去重键追加网络点
    } else {
      refs.tCpu.textContent = '—';
      refs.tMem.textContent = '—';
      refs.tRx.textContent = '—';
      refs.tTx.textContent = '—';
      setBar(refs.bCpu, null);
      setBar(refs.bMem, null);
      refs.dInfo.textContent = '等待数据：探针尚未上报指标样本';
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
    tb.innerHTML = '';
    if (!procs) {
      refs.dProcsEmpty.hidden = false;
      refs.dProcsEmpty.textContent = '进程数据载入中…';
      return;
    }
    if (!procs.length) {
      refs.dProcsEmpty.hidden = false;
      refs.dProcsEmpty.textContent = '暂无进程数据（探针未上报）';
      return;
    }
    refs.dProcsEmpty.hidden = true;
    procs.slice(0, 5).forEach(function (p) {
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
      tb.appendChild(tr);
    });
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
    if (!p) { refs.dPulse.textContent = ''; return; }
    if (p.online) {
      refs.dPulse.className = 'pulse ok';
      refs.dPulse.textContent = '在线 · 最后上报 ' + relTime(p.last_seen);
    } else {
      refs.dPulse.className = 'pulse bad';
      refs.dPulse.textContent = '离线 · ' + (p.last_seen ? ('最后上报 ' + relTime(p.last_seen)) : '从未上报');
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

  function fitCanvas(c) { // DPR 适配，返回 2D 上下文
    var dpr = window.devicePixelRatio || 1;
    var w = Math.max(10, Math.round(c.clientWidth));
    var h = Math.max(10, Math.round(c.clientHeight));
    var pw = Math.round(w * dpr), ph = Math.round(h * dpr);
    if (c.width !== pw || c.height !== ph) { c.width = pw; c.height = ph; }
    var ctx = c.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return ctx;
  }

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

  function drawHb() {
    var c = refs.hb;
    if (!c || !c.clientWidth) return;
    var ctx = fitCanvas(c);
    var w = c.clientWidth, h = c.clientHeight;
    var now = Date.now();
    pruneBeats(now);
    ctx.clearRect(0, 0, w, h);
    drawGrid(ctx, w, h);

    var msPerPx = (HB_WIN_S * 1000) / w;
    var base = h * 0.60;
    var amp = Math.min(h * 0.46, 46);
    var beats = hb.beats;
    var color = hb.online ? '#3de08f' : '#ff8f8f';
    var glow = hb.online ? 'rgba(61,224,143,.22)' : 'rgba(255,143,143,.2)';

    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.beginPath();
    var bi = -1, yLast = base;
    for (var x = 0; x <= w; x++) {
      var t = now - (w - x) * msPerPx; // 列 x 对应的时刻（右侧为当前）
      while (bi + 1 < beats.length && beats[bi + 1] <= t) bi++;
      var y = base;
      if (bi >= 0) {
        var ph = t - beats[bi];
        if (ph >= 0 && ph <= HB_BEAT_MS) y = base - ecgY(ph / HB_BEAT_MS) * amp;
      }
      if (x === 0) ctx.moveTo(0.5, y); else ctx.lineTo(x + 0.5, y);
      if (x === w) yLast = y;
    }
    ctx.strokeStyle = glow; ctx.lineWidth = 4.5; ctx.stroke(); // 底层辉光
    ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.stroke(); // 主线

    // 前沿亮点（扫描笔）
    ctx.fillStyle = glow;
    ctx.beginPath(); ctx.arc(w - 1.5, yLast, 5.5, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = color;
    ctx.beginPath(); ctx.arc(w - 1.5, yLast, 2.3, 0, Math.PI * 2); ctx.fill();

    ctx.fillStyle = 'rgba(143,166,196,.5)';
    ctx.font = '10px -apple-system,"Segoe UI","PingFang SC",sans-serif';
    ctx.textAlign = 'right';
    ctx.fillText('1 秒/格', w - 6, h - 6);
  }

  function hbFrame() {
    if (!hb.running) return;
    drawHb();
    hb.raf = requestAnimationFrame(hbFrame);
  }
  function hbStart() {
    if (hb.running) return;
    hb.running = true;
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

  function drawNet() {
    var c = refs.netChart;
    if (!c || !c.clientWidth || !c.clientHeight) return;
    var ctx = fitCanvas(c); // 内含 DPR 与像素尺寸重设，分栏拖拽/resize 后不模糊
    var w = c.clientWidth, h = c.clientHeight;
    ctx.clearRect(0, 0, w, h);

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

    // 轻量网格：横向 4 格（数值刻度）、纵向 5 格（每分钟）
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
        var v = p[1] < 0 ? 0 : p[1];
        var y = y0 - Math.min(v, yMax) / yMax * plotH;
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

    // 左上角 Y 上限刻度 + 左下角时间窗说明
    ctx.fillStyle = 'rgba(143,166,196,.45)';
    ctx.textAlign = 'left';
    ctx.fillText(fmtNet(yMax), 4, padT + 9);
    ctx.fillText('5 分钟前', 4, h - 4);
    ctx.textAlign = 'right';
    ctx.fillText('现在', plotW - 2, h - 4);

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
    return api('/api/live').then(function (d) {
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

  function loadLinks() {
    return api('/api/overview/links').then(function (d) {
      if (linkGraph) linkGraph.setData(d);
    }).catch(function (e) {
      if (e && e.auth) return; // 401 已跳登录页；链路图失败不影响主看板
    });
  }

  function loadDetail(id) {
    if (state.selectedId !== id) return Promise.resolve(); // 已切换目标，丢弃过期响应
    return api('/api/live/' + id).then(function (d) {
      if (state.selectedId !== id) return;
      state.detailLoaded = true;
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
    if (state.selectedId === id) return;
    state.selectedId = id;
    state.pulse = null;
    state.detailLoaded = false;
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

  function deselect() {
    if (state.selectedId === null) return;
    state.selectedId = null;
    state.pulse = null;
    state.detailLoaded = false;
    stopPoller('detail');
    stopPoller('pulse');
    hbStop();
    hb.beats = [];
    netStop();
    netReset(null);
    if (refs.body) refs.body.hidden = true;
    el.detailPh.hidden = false;
    markSelected();
    if (linkGraph) linkGraph.setSelected(null);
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
      detailPh: $('detailPh')
    };

    el.btnLogout.addEventListener('click', doLogout);
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && state.selectedId !== null) deselect();
    });

    initSplitter();
    if (window.LMonitorServerLinkGraph && $('linkGraph')) {
      linkGraph = window.LMonitorServerLinkGraph.create({
        wrap: $('linkGraph'),
        onSelect: function (id) { select(id); }
      });
    }
    // 心跳指示灯不再统一定时翻转：每台在线服务器按各自实测上报间隔起摆（syncDot）

    api('/api/auth/me').then(function (d) { // 顶部展示当前用户（失败可忽略）
      if (d && d.username) el.who.textContent = d.username;
    }).catch(function (e) { if (e && e.auth) return; });

    pollers.live = makePoller(loadLive, POLL_LIVE_MS); // 全量 2s 轮询即刻启动
    if (linkGraph) pollers.links = makePoller(loadLinks, POLL_LINKS_MS); // 正/反链图 2s 轮询
  }

  init();
})();
