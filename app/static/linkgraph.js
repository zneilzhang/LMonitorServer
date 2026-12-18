/* LMonitorServer 服务器 IP 正/反链图（v1.6）
 * 数据：GET /api/overview/links
 *   正向链 forward：服务器主动出站（服务器IP → 对端IP）
 *   反向链 reverse：对端主动入站（对端IP → 服务器IP）
 * 同一对 IP 双向观测合并为一条有向边，forward / reverse 分别计数。
 * 复用组件：LMonitorServerLinkGraph.create({ wrap, onSelect, onHover }) -> { setData, resize, setSelected } */
(function () {
  'use strict';

  var STYLE_ID = 'lmonitorserver-lg-style';
  var STATUS_COLORS = { online: '#3ddc84', offline: '#ff7b7b', no_key: '#f5c451', not_instrumented: '#9fb0c9' };
  var STATUS_LABELS = { online: '在线', offline: '离线', no_key: '未配置密钥', not_instrumented: '未接入探针' };
  var ROLE_LABELS = { db: '数据库', nginx: 'Nginx', web: 'Web', other: '其他' };

  function injectStyle() {
    if (document.getElementById(STYLE_ID)) return;
    var css = [
      '.lg-root{flex:1;min-height:0;display:flex;flex-direction:column;gap:4px}',
      '.lg-bar{flex:0 0 auto;display:flex;align-items:center;gap:8px;flex-wrap:nowrap;font-size:9.5px;color:#8fa6c4;min-width:0}',
      '.lg-legend{display:inline-flex;align-items:center;gap:7px;white-space:nowrap;flex:0 0 auto}',
      '.lg-legend span{display:inline-flex;align-items:center;gap:3px}',
      '.lg-legend i{width:11px;height:2px;border-radius:1px;display:inline-block}',
      '.lg-legend .fwd i{background:#38dbe8}.lg-legend .rev i{background:#b98cff}.lg-legend .both i{background:#4be08b}',
      '.lg-filters{display:inline-flex;gap:3px;flex:0 0 auto}',
      '.lg-filters button{width:auto;margin:0;padding:0 6px;font-size:9px;line-height:16px;border-radius:6px;' +
        'border:1px solid rgba(255,255,255,.14);background:none;color:#9db4d3;cursor:pointer;font-family:inherit;font-weight:400}',
      '.lg-filters button:hover{color:#e6edf7;border-color:rgba(255,255,255,.32)}',
      '.lg-filters button.active{color:#e6edf7;background:rgba(79,156,249,.22);border-color:rgba(79,156,249,.65)}',
      '.lg-meta{margin-left:auto;min-width:0;color:#6f86a4;font-size:9px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '.lg-stage{position:relative;flex:1;min-height:0;background:#050910;border:1px solid rgba(255,255,255,.1);border-radius:8px;overflow:hidden}',
      '.lg-scroll{position:absolute;inset:0;overflow:auto;scrollbar-width:thin;scrollbar-color:rgba(255,255,255,.18) transparent}',
      '.lg-scroll::-webkit-scrollbar{width:7px;height:7px}.lg-scroll::-webkit-scrollbar-thumb{background:rgba(255,255,255,.14);border-radius:4px}',
      '.lg-canvas{display:block}',
      '.lg-tip{position:absolute;z-index:6;pointer-events:none;background:rgba(10,18,32,.97);border:1px solid rgba(120,160,220,.45);' +
        'border-radius:7px;padding:5px 7px;font-size:10px;line-height:1.55;color:#c4d3e7;box-shadow:0 4px 14px rgba(0,0,0,.45);' +
        'max-width:250px;white-space:nowrap;display:none}',
      '.lg-tip b{color:#e6edf7}.lg-tip .dim{color:#7f93b0}',
      '.lg-tip .fwd{color:#38dbe8}.lg-tip .rev{color:#b98cff}.lg-tip .both{color:#4be08b}',
      '.lg-empty{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:#6f86a4;' +
        'font-size:10.5px;text-align:center;padding:0 16px;pointer-events:none;background:rgba(5,9,16,.22);line-height:1.7}'
    ].join('');
    var st = document.createElement('style');
    st.id = STYLE_ID;
    st.textContent = css;
    document.head.appendChild(st);
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function create(opts) {
    injectStyle();
    var wrap = opts.wrap;
    wrap.classList.add('lg-root');
    wrap.innerHTML = '';

    var bar = document.createElement('div');
    bar.className = 'lg-bar';
    bar.innerHTML =
      '<span class="lg-legend">' +
        '<span class="fwd"><i></i>正向（出站）</span>' +
        '<span class="rev"><i></i>反向（入站）</span>' +
        '<span class="both"><i></i>双向确认</span>' +
      '</span>' +
      '<span class="lg-filters">' +
        '<button type="button" data-lfilter="all" class="active">全部</button>' +
        '<button type="button" data-lfilter="forward">正向</button>' +
        '<button type="button" data-lfilter="reverse">反向</button>' +
      '</span>' +
      '<span class="lg-meta"></span>';
    var stage = document.createElement('div');
    stage.className = 'lg-stage';
    var scroll = document.createElement('div');
    scroll.className = 'lg-scroll';
    var canvas = document.createElement('canvas');
    canvas.className = 'lg-canvas';
    var tip = document.createElement('div');
    tip.className = 'lg-tip';
    var empty = document.createElement('div');
    empty.className = 'lg-empty';
    empty.hidden = true;
    scroll.appendChild(canvas);
    stage.appendChild(scroll);
    stage.appendChild(tip);
    stage.appendChild(empty);
    wrap.appendChild(bar);
    wrap.appendChild(stage);

    var meta = bar.querySelector('.lg-meta');
    var filterButtons = bar.querySelectorAll('[data-lfilter]');
    var state = {
      data: { nodes: [], edges: [], hidden_peers: 0, peer_limit: 16 },
      filter: 'all',
      selectedIp: null,
      hover: null,      // { type:'node'|'edge', id }
      layout: { sig: '', pos: {} },
      nodeMap: {},
      nodePoints: [],
      edgeGeoms: [],
      w: 0, h: 0
    };

    Array.prototype.forEach.call(filterButtons, function (btn) {
      btn.addEventListener('click', function () {
        state.filter = btn.getAttribute('data-lfilter');
        Array.prototype.forEach.call(filterButtons, function (b) {
          b.classList.toggle('active', b === btn);
        });
        draw();
      });
    });

    function currentEdges() {
      return state.data.edges.filter(function (e) {
        if (state.filter === 'forward') return e.forward > 0;
        if (state.filter === 'reverse') return e.reverse > 0;
        return e.forward > 0 || e.reverse > 0;
      });
    }

    function edgeColor(e) {
      if (state.filter === 'forward') return '#38dbe8';
      if (state.filter === 'reverse') return '#b98cff';
      if (e.forward > 0 && e.reverse > 0) return '#4be08b';
      return e.forward > 0 ? '#38dbe8' : '#b98cff';
    }

    function computeLayout(nodes, edges, mode, cols) {
      var sig = (mode || 'ellipse') + ':' + (cols || 0) + ':' +
        nodes.map(function (n) { return n.id; }).join('|') + '#' +
        edges.map(function (e) { return e.source + '>' + e.target; }).sort().join('|');
      if (state.layout.sig === sig) return state.layout.pos;
      var pos = {};
      var servers = nodes.filter(function (n) { return n.kind === 'server'; });
      var peers = nodes.filter(function (n) { return n.kind !== 'server'; });
      // 服务器较多时：
      //  - 矮面板（overview 内）采用单行「胶片」布局，画布横向扩展，横向滚动查看全部服务器；
      //  - 高面板（放大弹窗）采用多行网格布局，尽量一屏看清全部节点，必要时纵向滚动。
      // 少量节点时保持原椭圆力导布局。
      if (mode === 'film') {
        var ordered = servers.concat(peers);
        ordered.forEach(function (n, i) {
          pos[n.id] = { x: 0.06 + 0.88 * (i + 0.5) / ordered.length, y: 0.40 };
        });
        state.layout.sig = sig;
        state.layout.pos = pos;
        return pos;
      }
      if (mode === 'grid') {
        var all = servers.concat(peers);
        var c = Math.max(1, cols || 1), r = Math.max(1, Math.ceil(all.length / c));
        all.forEach(function (n, i) {
          var col = i % c, row = Math.floor(i / c);
          pos[n.id] = { x: (col + 0.5) / c, y: (row + 0.5) / r };
        });
        state.layout.sig = sig;
        state.layout.pos = pos;
        return pos;
      }
      servers.forEach(function (n, i) {
        if (servers.length === 1) {
          pos[n.id] = { x: 0.5, y: 0.42 };
        } else {
          var ang = -Math.PI / 2 + i * Math.PI * 2 / servers.length;
          pos[n.id] = { x: 0.5 + 0.30 * Math.cos(ang), y: 0.44 + 0.24 * Math.sin(ang) };
        }
      });
      var pr = servers.length <= 1 ? 0.38 : 0.43;
      peers.forEach(function (n, i) {
        var ang = -Math.PI / 2 + (i + 0.5) * Math.PI * 2 / Math.max(1, peers.length);
        pos[n.id] = { x: 0.5 + pr * Math.cos(ang), y: 0.44 + pr * 0.52 * Math.sin(ang) };
      });
      var ids = Object.keys(pos), N = ids.length;
      function clampPos(p) {
        p.x = Math.max(0.06, Math.min(0.94, p.x));
        p.y = Math.max(0.14, Math.min(0.76, p.y));
      }
      ids.forEach(function (id) { clampPos(pos[id]); });
      var iters = N <= 2 ? 20 : 150;
      for (var it = 0; it < iters; it++) {
        var fx = {}, fy = {};
        ids.forEach(function (id) { fx[id] = 0; fy[id] = 0; });
        for (var i = 0; i < N; i++) {
          for (var j = i + 1; j < N; j++) {
            var a = pos[ids[i]], b = pos[ids[j]];
            var dx = a.x - b.x, dy = a.y - b.y;
            var d2 = dx * dx + dy * dy;
            if (d2 < 0.0004) { d2 = 0.0004; dx += (i % 2 ? 0.01 : -0.01); }
            var d = Math.sqrt(d2);
            var rep = 0.028 / d2;
            fx[ids[i]] += dx / d * rep; fy[ids[i]] += dy / d * rep;
            fx[ids[j]] -= dx / d * rep; fy[ids[j]] -= dy / d * rep;
          }
        }
        edges.forEach(function (e) {
          if (pos[e.source] == null || pos[e.target] == null) return;
          var a = pos[e.source], b = pos[e.target];
          var dx = b.x - a.x, dy = b.y - a.y;
          var d = Math.sqrt(dx * dx + dy * dy) || 0.001;
          var force = (d - 0.30) * 0.055;
          fx[e.source] += dx / d * force; fy[e.source] += dy / d * force;
          fx[e.target] -= dx / d * force; fy[e.target] -= dy / d * force;
        });
        ids.forEach(function (id) {
          fx[id] += (0.5 - pos[id].x) * 0.012;
          fy[id] += (0.44 - pos[id].y) * 0.014;
          pos[id].x += Math.max(-0.04, Math.min(0.04, fx[id]));
          pos[id].y += Math.max(-0.04, Math.min(0.04, fy[id]));
          clampPos(pos[id]);
        });
      }
      state.layout.sig = sig;
      state.layout.pos = pos;
      return pos;
    }

    function prepCanvas(vw, vh) {
      var w = Math.round(vw), h = Math.round(vh);
      if (w < 8 || h < 8) return null;
      var dpr = window.devicePixelRatio || 1;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      canvas.style.width = w + 'px';
      canvas.style.height = h + 'px';
      var ctx = canvas.getContext('2d');
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      state.w = w; state.h = h;
      return { ctx: ctx, w: w, h: h };
    }

    function drawArrow(ctx, x0, y0, x1, y1, color) {
      var ang = Math.atan2(y1 - y0, x1 - x0);
      var len = 7;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x1 - len * Math.cos(ang - 0.42), y1 - len * Math.sin(ang - 0.42));
      ctx.lineTo(x1 - len * Math.cos(ang + 0.42), y1 - len * Math.sin(ang + 0.42));
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();
    }

    function truncateText(ctx, text, maxW) {
      if (ctx.measureText(text).width <= maxW) return text;
      var t = text;
      while (t.length > 2 && ctx.measureText(t + '…').width > maxW) t = t.slice(0, -1);
      return t + '…';
    }

    function draw() {
      state.nodePoints = [];
      state.edgeGeoms = [];
      var nodes = state.data.nodes || [];
      var allEdges = state.data.edges || [];
      var viewW = scroll.clientWidth || Math.round(stage.getBoundingClientRect().width);
      var viewH = scroll.clientHeight || Math.round(stage.getBoundingClientRect().height);
      if (viewW < 8 || viewH < 8) return;
      var serverN = 0;
      nodes.forEach(function (n) { if (n.kind === 'server') serverN++; });
      var largeMode = (serverN > 6 || nodes.length > 12);
      var layoutMode = 'ellipse', layoutCols = 0;
      var vw = viewW, vh = viewH;
      if (largeMode) {
        if (viewH >= 210) {
          // 高面板（放大弹窗）：多行网格，尽量一屏展示全部节点；列数随宽度变化，必要时纵向滚动
          layoutMode = 'grid';
          layoutCols = Math.max(2, Math.floor((Math.max(viewW, 480) - 100) / 150));
          layoutCols = Math.min(layoutCols, nodes.length);
          var rows = Math.max(1, Math.ceil(nodes.length / layoutCols));
          vw = Math.max(viewW, layoutCols * 150 + 100);
          vh = Math.max(viewH, rows * 96 + 60);
        } else {
          // 矮面板（总览内）：单行胶片 + 横向滚动
          layoutMode = 'film';
          vw = Math.max(viewW, nodes.length * 140 + 100);
          vh = viewH;
        }
      }
      var pc = prepCanvas(vw, vh);
      if (!pc) return;
      var ctx = pc.ctx, w = pc.w, h = pc.h;
      var edges = currentEdges();
      var visibleEdgeCount = edges.length;

      if (!nodes.length) {
        empty.textContent = '暂无服务器节点';
        empty.hidden = false;
        meta.textContent = '';
        return;
      }
      if (!visibleEdgeCount) {
        if (state.filter === 'all') {
          empty.textContent = allEdges.length ? '' : '暂无连接链路数据（探针需升级到 v1.6 并上报 connections）';
        } else {
          empty.textContent = '当前筛选下无链路';
        }
        empty.hidden = !empty.textContent;
      } else {
        empty.hidden = true;
      }

      var pos = computeLayout(nodes, allEdges, layoutMode, layoutCols);
      var padL = 40, padR = 40, padT = 16, padB = 34;
      var iw = Math.max(20, w - padL - padR), ih = Math.max(20, h - padT - padB);
      var nodeMap = {};
      nodes.forEach(function (n) {
        var p = pos[n.id] || { x: 0.5, y: 0.44 };
        nodeMap[n.id] = {
          node: n,
          x: padL + p.x * iw,
          y: padT + p.y * ih,
          r: n.kind === 'server' ? 8.5 : 5.5
        };
      });
      state.nodeMap = nodeMap;
      var edgeSet = {};
      edges.forEach(function (e) { edgeSet[e.source + '>' + e.target] = true; });

      var hover = state.hover;
      var hoverNodeId = hover && hover.type === 'node' ? hover.id : null;
      var hoverEdgeKey = hover && hover.type === 'edge' ? hover.id : null;

      // 1) 边（含箭头与曲线）
      edges.forEach(function (e) {
        var a = nodeMap[e.source], b = nodeMap[e.target];
        if (!a || !b) return;
        var color = edgeColor(e);
        var dim = false;
        if (hoverNodeId) dim = (e.source !== hoverNodeId && e.target !== hoverNodeId);
        if (hoverEdgeKey) dim = (e.source + '>' + e.target) !== hoverEdgeKey;
        var weight = Math.max(1, e.forward || 0, e.reverse || 0);
        var lw = 1.1 + Math.min(2.1, Math.log2(1 + weight) * 0.55);

        var dx = b.x - a.x, dy = b.y - a.y;
        var dist = Math.sqrt(dx * dx + dy * dy) || 1;
        var ux = dx / dist, uy = dy / dist;
        var sx = a.x + ux * (a.r + 2), sy = a.y + uy * (a.r + 2);
        var ex = b.x - ux * (b.r + 3), ey = b.y - uy * (b.r + 3);
        var revExists = edgeSet[e.target + '>' + e.source];
        var cx, cy, mx, my;
        if (revExists) {
          var sign = e.source < e.target ? 1 : -1;
          var bend = 14 * sign;
          cx = (sx + ex) / 2 + (-uy) * bend;
          cy = (sy + ey) / 2 + (ux) * bend;
          // 箭头方向取终点处切线（控制点→终点）
          mx = cx; my = cy;
        } else {
          cx = null;
        }
        ctx.save();
        ctx.globalAlpha = dim ? 0.18 : 0.95;
        ctx.strokeStyle = color;
        ctx.lineWidth = lw + (hoverEdgeKey === e.source + '>' + e.target ? 1.2 : 0);
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(sx, sy);
        if (cx != null) ctx.quadraticCurveTo(cx, cy, ex - ux * 2, ey - uy * 2);
        else ctx.lineTo(ex - ux * 2, ey - uy * 2);
        ctx.stroke();
        if (cx != null) {
          var tdx = ex - cx, tdy = ey - cy;
          var tl = Math.sqrt(tdx * tdx + tdy * tdy) || 1;
          drawArrow(ctx, ex - tdx / tl * 5, ey - tdy / tl * 5, ex, ey, color);
        } else {
          drawArrow(ctx, sx, sy, ex, ey, color);
        }
        ctx.restore();

        var samples = [];
        for (var t = 0; t <= 8; t++) {
          var tt = t / 8;
          var px, py;
          if (cx != null) {
            px = (1 - tt) * (1 - tt) * sx + 2 * (1 - tt) * tt * cx + tt * tt * ex;
            py = (1 - tt) * (1 - tt) * sy + 2 * (1 - tt) * tt * cy + tt * tt * ey;
          } else {
            px = sx + (ex - sx) * tt;
            py = sy + (ey - sy) * tt;
          }
          samples.push({ x: px, y: py });
        }
        state.edgeGeoms.push({ key: e.source + '>' + e.target, edge: e, samples: samples });
      });

      // 2) 节点
      var nameFont = '600 10px -apple-system, "PingFang SC", "Noto Sans CJK SC", sans-serif';
      var ipFont = '8.5px "SFMono-Regular", Menlo, Consolas, monospace';
      nodes.forEach(function (n) {
        var np = nodeMap[n.id];
        if (!np) return;
        var dimNode = false;
        if (hoverNodeId) dimNode = n.id !== hoverNodeId && !edges.some(function (e) {
          return (e.source === hoverNodeId && e.target === n.id) || (e.target === hoverNodeId && e.source === n.id);
        });
        var selected = state.selectedIp && n.id === state.selectedIp;
        ctx.save();
        ctx.globalAlpha = dimNode ? 0.35 : 1;
        if (n.kind === 'server') {
          var color = STATUS_COLORS[n.status] || '#9fb0c9';
          ctx.beginPath();
          ctx.arc(np.x, np.y, np.r + 3, 0, Math.PI * 2);
          ctx.fillStyle = 'rgba(5,9,16,.9)';
          ctx.fill();
          ctx.beginPath();
          ctx.arc(np.x, np.y, np.r, 0, Math.PI * 2);
          ctx.fillStyle = color;
          ctx.shadowColor = color;
          ctx.shadowBlur = n.status === 'online' ? 8 : 2;
          ctx.fill();
          ctx.shadowBlur = 0;
          ctx.lineWidth = 1.2;
          ctx.strokeStyle = 'rgba(5,9,16,.85)';
          ctx.stroke();
          if (selected || hoverNodeId === n.id) {
            ctx.beginPath();
            ctx.arc(np.x, np.y, np.r + 4.5, 0, Math.PI * 2);
            ctx.strokeStyle = '#4f9cf9';
            ctx.lineWidth = 1.6;
            ctx.stroke();
          }
          ctx.textAlign = 'center';
          ctx.textBaseline = 'top';
          ctx.font = nameFont;
          ctx.fillStyle = '#e6edf7';
          var nameMax = layoutMode === 'grid' ? 128 : (layoutMode === 'film' ? 104 : Math.min(120, Math.max(70, w / 4)));
          ctx.fillText(truncateText(ctx, n.name || n.ip, nameMax), np.x, np.y + np.r + 5);
          ctx.font = ipFont;
          ctx.fillStyle = '#7f93b0';
          ctx.fillText(truncateText(ctx, n.ip, nameMax), np.x, np.y + np.r + 17);
        } else {
          ctx.beginPath();
          ctx.arc(np.x, np.y, np.r, 0, Math.PI * 2);
          ctx.fillStyle = '#0b1526';
          ctx.fill();
          ctx.lineWidth = 1.5;
          ctx.strokeStyle = hoverNodeId === n.id ? '#4f9cf9' : '#8fa6c4';
          ctx.stroke();
          ctx.textAlign = 'center';
          ctx.textBaseline = 'top';
          ctx.font = ipFont;
          ctx.fillStyle = '#8fa6c4';
          ctx.fillText(truncateText(ctx, n.ip, 110), np.x, np.y + np.r + 5);
        }
        ctx.restore();
        state.nodePoints.push(np);
      });

      var visibleNodes = nodes.length;
      var hiddenPeers = state.data.hidden_peers || 0;
      var scrollable = (vw > viewW + 1) || (vh > viewH + 1);
      meta.textContent = '节点 ' + visibleNodes + ' · 链路 ' + visibleEdgeCount +
        (hiddenPeers ? (' · 外部隐藏 ' + hiddenPeers) : '') +
        (scrollable ? ' · 可滚动查看全部节点' : '');
      meta.title = '节点含全部纳管服务器与链路涉及的外部对端 IP' +
        (hiddenPeers ? ('；外部对端按连接数仅保留前 ' + (state.data.peer_limit || 16) + ' 个，隐藏 ' + hiddenPeers + ' 个') : '') +
        (scrollable ? '；节点较多时画布已放大，滚动可查看全部服务器节点' : '');
    }

    function pointSegDist(px, py, ax, ay, bx, by) {
      var dx = bx - ax, dy = by - ay;
      var len2 = dx * dx + dy * dy;
      var t = len2 ? ((px - ax) * dx + (py - ay) * dy) / len2 : 0;
      t = Math.max(0, Math.min(1, t));
      var x = ax + dx * t, y = ay + dy * t;
      return Math.sqrt((px - x) * (px - x) + (py - y) * (py - y));
    }

    function hitTest(x, y) {
      var best = null, bestD = 17;
      state.nodePoints.forEach(function (np) {
        var d = Math.sqrt((x - np.x) * (x - np.x) + (y - np.y) * (y - np.y));
        if (d <= Math.max(bestD, np.r + 7) && d < (best ? best.d : 1e9)) {
          best = { type: 'node', id: np.node.id, np: np, d: d };
        }
      });
      if (best) return best;
      var bestE = null, bestED = 9;
      state.edgeGeoms.forEach(function (eg) {
        for (var i = 0; i < eg.samples.length - 1; i++) {
          var a = eg.samples[i], b = eg.samples[i + 1];
          var d = pointSegDist(x, y, a.x, a.y, b.x, b.y);
          if (d < bestED) { bestED = d; bestE = { type: 'edge', id: eg.key, edge: eg.edge, d: d }; }
        }
      });
      return bestE;
    }

    function edgeTipHtml(e) {
      var sm = state.nodeMap[e.source], tm = state.nodeMap[e.target];
      var sn = sm && sm.node.kind === 'server' ? (sm.node.name + ' (' + sm.node.ip + ')') : e.source;
      var tn = tm && tm.node.kind === 'server' ? (tm.node.name + ' (' + tm.node.ip + ')') : e.target;
      var cls = e.forward > 0 && e.reverse > 0 ? 'both' : (e.forward > 0 ? 'fwd' : 'rev');
      var label = e.forward > 0 && e.reverse > 0 ? '双向确认' : (e.forward > 0 ? '正向（出站）' : '反向（入站）');
      return '<b>' + esc(sn) + ' → ' + esc(tn) + '</b><br>' +
        '<span class="' + cls + '">' + label + '</span><br>' +
        '<span class="fwd">正向(出站)观测：' + esc(e.forward || 0) + ' 条</span><br>' +
        '<span class="rev">反向(入站)观测：' + esc(e.reverse || 0) + ' 条</span>' +
        (e.ports ? '<br><span class="dim">端口：' + esc(e.ports) + '</span>' : '');
    }

    function nodeTipHtml(n) {
      if (n.kind === 'server') {
        var lines = '<b>' + esc(n.name) + '</b> <span class="dim">' + esc(n.ip) + '</span><br>' +
          '状态：' + esc(STATUS_LABELS[n.status] || n.status || '--') +
          ' · 类型：' + esc(n.type || '--');
        if (n.roles && n.roles.length) {
          lines += '<br><span class="dim">角色：' + esc(n.roles.map(function (r) { return ROLE_LABELS[r] || r; }).join(' / ')) + '</span>';
        }
        lines += '<br><span class="dim">点击选中该服务器</span>';
        return lines;
      }
      return '<b>外部节点</b> <span class="dim">' + esc(n.ip) + '</span><br>' +
        '<span class="dim">与纳管服务器的连接观测数：</span>' + esc(n.connections || 0);
    }

    function showTip(hit, x, y) {
      if (!hit) { tip.style.display = 'none'; return; }
      var html;
      if (hit.type === 'node') {
        var np = state.nodeMap[hit.id];
        if (!np) { tip.style.display = 'none'; return; }
        html = nodeTipHtml(np.node);
      } else {
        html = edgeTipHtml(hit.edge);
      }
      tip.innerHTML = html;
      tip.style.display = 'block';
      var tw = tip.offsetWidth, th = tip.offsetHeight;
      var sw = stage.clientWidth, sh = stage.clientHeight;
      var left = x + 12, top = y + 10;
      if (left + tw > sw - 4) left = Math.max(4, x - tw - 10);
      if (top + th > sh - 4) top = Math.max(4, y - th - 6);
      if (left + tw > sw - 4) left = Math.max(4, sw - tw - 4);
      if (top + th > sh - 4) top = Math.max(4, sh - th - 4);
      tip.style.left = left + 'px';
      tip.style.top = top + 'px';
    }

    function canvasPos(ev) {
      var rect = canvas.getBoundingClientRect();
      return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
    }

    canvas.addEventListener('mousemove', function (ev) {
      var p = canvasPos(ev);
      var hit = hitTest(p.x, p.y);
      var sr = stage.getBoundingClientRect();
      showTip(hit, ev.clientX - sr.left, ev.clientY - sr.top);
      canvas.style.cursor = (hit && hit.type === 'node' && hit.np.node.kind === 'server' && opts.onSelect) ? 'pointer' : 'default';
      var nh = hit ? { type: hit.type, id: hit.id } : null;
      var key = nh ? (nh.type + ':' + nh.id) : null;
      var oldKey = state.hover ? (state.hover.type + ':' + state.hover.id) : null;
      if (key !== oldKey) {
        state.hover = nh;
        draw();
      }
    });
    canvas.addEventListener('mouseleave', function () {
      tip.style.display = 'none';
      if (state.hover) { state.hover = null; draw(); }
    });
    canvas.addEventListener('click', function (ev) {
      var p = canvasPos(ev);
      var hit = hitTest(p.x, p.y);
      if (hit && hit.type === 'node') {
        var np = state.nodeMap[hit.id];
        if (np && np.node.kind === 'server' && np.node.server_id != null && opts.onSelect) {
          opts.onSelect(np.node.server_id, np.node);
        }
      }
      if (opts.onOpen) opts.onOpen(hit);
    });

    function resize() { draw(); }
    if (typeof ResizeObserver !== 'undefined') {
      try { new ResizeObserver(function () { draw(); }).observe(stage); } catch (e) {}
    }
    window.addEventListener('resize', resize);

    return {
      setData: function (data) {
        if (!data || !Array.isArray(data.nodes)) return;
        state.data = {
          nodes: data.nodes,
          edges: Array.isArray(data.edges) ? data.edges : [],
          hidden_peers: data.hidden_peers || 0,
          peer_limit: data.peer_limit || 16
        };
        draw();
      },
      setSelected: function (ip) {
        state.selectedIp = ip || null;
        draw();
      },
      setFilter: function (f) {
        if (f !== 'all' && f !== 'forward' && f !== 'reverse') return;
        state.filter = f;
        Array.prototype.forEach.call(filterButtons, function (b) {
          b.classList.toggle('active', b.getAttribute('data-lfilter') === f);
        });
        draw();
      },
      getFilter: function () { return state.filter; },
      resize: resize
    };
  }

  window.LMonitorServerLinkGraph = { create: create };
})();
