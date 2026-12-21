/* 远程操作审计与活跃会话页（v2.0 一期；不含控制台账号登录）。
 * 真实接口：GET /api/ops/audit、GET /api/ops/audit/{id}、GET /api/ops/sessions、
 *          POST /api/ops/sessions/{id}/disconnect。
 * 仅元数据审计；页面不展示命令、键盘、屏幕或文件内容。
 */
(function () {
  'use strict';
  var $ = LM.$, $$ = LM.$$;

  var state = { page: 1, pageSize: 20, total: 0, rows: [], sessions: [], mode: 'standalone' };

  var PROTO_LABEL = {
    ssh: 'Web SSH', web_ssh: 'Web SSH', 'web ssh': 'Web SSH',
    rdp: '远程桌面', '远程桌面': '远程桌面',
    probe: '探针任务', probe_task: '探针任务', '探针任务': '探针任务',
    credential: '凭据变更', credential_change: '凭据变更', '凭据变更': '凭据变更',
    disconnect: '断开会话', session_disconnect: '断开会话'
  };
  var RESULT_LABEL = { success: ['成功', 'success'], fail: ['失败', 'fail'], failed: ['失败', 'fail'], running: ['进行中', 'info'], pending: ['进行中', 'info'] };

  function pick() {
    for (var i = 0; i < arguments.length; i++) if (arguments[i] != null && arguments[i] !== '') return arguments[i];
    return '';
  }

  function normRow(r) {
    var target = r.target || r.server || {};
    var name = pick(r.server_name, r.target_name, target.name, r.target_label);
    var ip = pick(r.server_ip, r.target_ip, target.ip, r.ip);
    var targetText = name && ip ? (name + ' / ' + ip) : (name || ip || r.target_label || '—');
    var proto = pick(r.protocol, r.proto, r.action_type, r.action);
    var ts = LM.num(pick(r.created_at, r.ts, r.started_at, r.time));
    var durMs = LM.num(pick(r.duration_ms, r.elapsed_ms));
    var durS = LM.num(pick(r.duration_s, r.duration_seconds));
    var dur = durMs != null ? (durMs / 1000).toFixed(durMs >= 10000 ? 0 : 1) + 's'
      : durS != null ? LM.fmtDur(durS) : '—';
    return {
      id: r.id,
      ts: ts || null,
      user: pick(r.operator, r.user, r.username, '—'),
      ip: pick(r.source_ip, r.client_ip, '—'),
      target: targetText,
      proto: proto || '—',
      protoLabel: PROTO_LABEL[String(proto || '').toLowerCase()] || proto || '—',
      result: String(pick(r.result, r.status, 'success')).toLowerCase(),
      dur: dur,
      detail: pick(r.detail, r.message, ''),
      error_code: r.error_code || '',
      raw: r
    };
  }

  function qs(obj) {
    return Object.keys(obj).filter(function (k) { return obj[k] != null && obj[k] !== ''; })
      .map(function (k) { return encodeURIComponent(k) + '=' + encodeURIComponent(obj[k]); }).join('&');
  }

  function rangeParams() {
    var v = $('fRange').value;
    var now = LM.now();
    var out = {};
    if (v === 'today') {
      var d = new Date();
      d.setHours(0, 0, 0, 0);
      out.from = Math.floor(d.getTime() / 1000);
      out.to = now;
    } else if (v === '7d') { out.from = now - 7 * 86400; out.to = now; }
    else if (v === '30d') { out.from = now - 30 * 86400; out.to = now; }
    return out;
  }

  function loadAudit() {
    var p = rangeParams();
    p.page = state.page;
    p.page_size = state.pageSize;
    p.user = $('fUser').value.trim();
    p.server = $('fServer').value.trim();
    p.protocol = $('fProto').value;
    p.result = $('fResult').value;
    var q = qs(p);
    return LM.api('/api/ops/audit?' + q).then(function (d) {
      var items = Array.isArray(d) ? d : (d && (d.items || d.records)) || [];
      state.rows = items.map(normRow);
      state.total = (d && d.total != null) ? Number(d.total) : state.rows.length;
      renderRows();
      renderKpis();
      drawHours();
      return state.rows;
    }).catch(function (e) {
      if (e && e.auth) return [];
      var msg = e.status === 403 ? '只读账号可查看审计（若为 403 请确认角色配置）'
        : e.status === 404 ? '服务端未提供审计接口（/api/ops/audit）'
        : ('审计记录读取失败：' + (e.message || '未知错误'));
      $('auditRows').innerHTML = '<tr><td colspan="8"><div class="emptylist">' + LM.esc(msg) + '</div></td></tr>';
      $('pgInfo').textContent = '—';
      return [];
    });
  }

  function renderRows() {
    var tb = $('auditRows');
    if (!state.rows.length) {
      tb.innerHTML = '<tr><td colspan="8"><div class="emptylist">没有匹配的审计记录</div></td></tr>';
    } else {
      tb.innerHTML = state.rows.map(function (r, i) {
        var res = RESULT_LABEL[r.result] || [r.result || '—', 'mute'];
        var detail = r.detail || (r.error_code ? r.error_code : '—');
        if (r.result === 'running' && !r.detail) detail = '会话进行中';
        return '<tr class="clickable" data-i="' + i + '">' +
          '<td class="mono" title="' + LM.esc(LM.fmtTime(r.ts)) + '">' + LM.fmtShort(r.ts) + '</td>' +
          '<td>' + LM.esc(r.user) + '</td>' +
          '<td class="mono faint">' + LM.esc(r.ip) + '</td>' +
          '<td class="trunc" title="' + LM.esc(r.target) + '">' + LM.esc(r.target) + '</td>' +
          '<td>' + LM.esc(r.protoLabel) + '</td>' +
          '<td><span class="badge ' + res[1] + '">' + LM.esc(res[0]) + '</span></td>' +
          '<td class="mono">' + LM.esc(r.dur) + '</td>' +
          '<td class="trunc faint" title="' + LM.esc(detail) + '">' + LM.esc(detail) + '</td></tr>';
      }).join('');
      $$('#auditRows tr.clickable').forEach(function (tr) {
        tr.addEventListener('click', function () {
          var r = state.rows[Number(tr.dataset.i)];
          if (r) openDetail(r);
        });
      });
    }
    var totalPages = Math.max(1, Math.ceil(state.total / state.pageSize));
    if (state.page > totalPages) state.page = totalPages;
    $('pgInfo').textContent = '共 ' + state.total + ' 条 · 第 ' + state.page + ' / ' + totalPages + ' 页';
    $('pgPrev').disabled = state.page <= 1;
    $('pgNext').disabled = state.page >= totalPages;
  }

  function renderKpis() {
    var ssh = 0, rdp = 0, fail = 0;
    state.rows.forEach(function (r) {
      var p = String(r.proto).toLowerCase();
      if (p === 'ssh' || p === 'web_ssh') ssh++;
      if (p === 'rdp') rdp++;
      if (r.result === 'fail' || r.result === 'failed') fail++;
    });
    $('kTotal').textContent = String(state.total);
    $('kTotalSub').textContent = state.rows.length < state.total ? ('当前页 ' + state.rows.length + ' 条') : '符合当前筛选';
    $('kSsh').textContent = String(ssh);
    $('kRdp').textContent = String(rdp);
    $('kFail').textContent = String(fail);
    // 分页场景下逐条统计只覆盖当前页，副标题明确口径，避免与"总数"混淆
    $('kSshSub').textContent = '本页 ' + state.rows.length + ' 条中';
    $('kRdpSub').textContent = '本页 ' + state.rows.length + ' 条中 · 本地下载';
    $('kFailSub').textContent = '本页 ' + state.rows.length + ' 条中';
  }

  function drawHours() {
    var bins = new Array(24);
    for (var i = 0; i < 24; i++) bins[i] = 0;
    state.rows.forEach(function (r) {
      if (!r.ts) return;
      var h = new Date(r.ts * 1000).getHours();
      bins[h]++;
    });
    var labels = bins.map(function (v, h) { return h % 3 === 0 ? LM.pad2(h) : ''; });
    $('hourHint').textContent = '本页 ' + state.rows.length + ' 条 · 每小时';
    LM.barChart($('hourChart'), {
      values: bins, labels: labels, colors: '#4f9cf9', emptyText: '暂无数据',
      yFmt: function (v) { return Math.round(v); }
    });
  }

  function openDetail(r) {
    var raw = r.raw || {};
    var pairs = [
      ['时间', LM.fmtTime(r.ts)],
      ['操作人', r.user],
      ['来源 IP', r.ip],
      ['目标服务器', r.target],
      ['协议/动作', r.protoLabel],
      ['结果', (RESULT_LABEL[r.result] || [r.result || '—'])[0]],
      ['时长', r.dur],
      ['错误码', r.error_code || raw.error_code || '—'],
      ['会话 ID', raw.session_id || raw.session || '—'],
      ['账号', raw.username || raw.account || '—'],
      ['动作', raw.action || '—'],
      ['详情', r.detail || '—']
    ];
    $('auditDetail').innerHTML = pairs.map(function (p) {
      return '<div class="kv"><span class="k">' + LM.esc(p[0]) + '</span><span class="v" title="' +
        LM.esc(p[1]) + '">' + LM.esc(p[1]) + '</span></div>';
    }).join('');
    LM.openMask('auditMask');
    if (r.id != null) {
      LM.api('/api/ops/audit/' + r.id).then(function (d) {
        var rec = (d && (d.item || d.audit)) || d || {};
        var extra = [
          ['操作端', rec.user_agent || '—'],
          ['错误信息', rec.error_message || '—'],
          ['目标 IP', rec.target_ip || rec.server_ip || '—']
        ].filter(function (p) { return p[1] !== '—'; });
        if (extra.length) {
          $('auditDetail').innerHTML += extra.map(function (p) {
            return '<div class="kv"><span class="k">' + LM.esc(p[0]) + '</span><span class="v" title="' +
              LM.esc(p[1]) + '">' + LM.esc(p[1]) + '</span></div>';
          }).join('');
        }
      }).catch(function () { /* 详情增强失败不影响已有元数据 */ });
    }
  }

  function exportCsv() {
    if (!state.rows.length) return LM.toast('当前没有可导出的记录', 'bad');
    var head = ['时间', '操作人', '来源 IP', '目标服务器', '协议/动作', '结果', '时长', '详情'];
    function cell(v) {
      var s = String(v == null ? '' : v);
      return /[",\n]/.test(s) ? ('"' + s.replace(/"/g, '""') + '"') : s;
    }
    var lines = [head.map(cell).join(',')].concat(state.rows.map(function (r) {
      return [LM.fmtTime(r.ts), r.user, r.ip, r.target, r.protoLabel,
        (RESULT_LABEL[r.result] || [r.result || ''])[0], r.dur, r.detail || r.error_code || ''].map(cell).join(',');
    }));
    var d = new Date();
    var name = 'lmonitorserver-audit-' + d.getFullYear() + LM.pad2(d.getMonth() + 1) + LM.pad2(d.getDate()) +
      '-' + LM.pad2(d.getHours()) + LM.pad2(d.getMinutes()) + '.csv';
    LM.downloadText(name, '\ufeff' + lines.join('\r\n'), 'text/csv;charset=utf-8');
    LM.toast('已导出当前页 ' + state.rows.length + ' 条审计记录', 'ok');
  }

  /* ---------------- 活跃会话 ---------------- */
  function loadSessions() {
    return LM.api('/api/ops/sessions').then(function (d) {
      var items = Array.isArray(d) ? d : (d && (d.items || d.sessions)) || [];
      state.sessions = items;
      renderSessions(items);
    }).catch(function (e) {
      if (e && e.auth) return;
      $('sessionList').innerHTML = '<div class="emptylist">' +
        LM.esc(e.status === 404 ? '服务端未提供活跃会话接口（/api/ops/sessions）' : ('会话读取失败：' + (e.message || '未知错误'))) +
        '</div>';
      $('kActive').textContent = '—';
    });
  }

  function renderSessions(items) {
    $('kActive').textContent = String(items.length);
    var ssh = 0, rdp = 0;
    items.forEach(function (s) {
      var p = String(s.protocol || s.proto || '').toLowerCase();
      if (p === 'ssh' || p === 'web_ssh') ssh++;
      if (p === 'rdp') rdp++;
    });
    $('kActiveSub').textContent = items.length ? ('Web SSH ' + ssh + ' · RDP ' + rdp) : '当前无会话';
    var host = $('sessionList');
    if (!items.length) {
      host.innerHTML = '<div class="emptylist">当前没有活跃会话</div>' +
        '<div class="note-box" style="padding:5px 7px;font-size:9.1px">会话策略：空闲 15 分钟自动断开 · 单机并发上限 3 · token 一次性，断开即失效。</div>';
      return;
    }
    host.innerHTML = items.map(function (s) {
      var id = s.id || s.session_id || '';
      var proto = String(s.protocol || s.proto || '').toLowerCase();
      var ptag = (proto === 'rdp') ? 'ext' : 'info';
      var plabel = PROTO_LABEL[proto] || (s.protocol || '会话');
      var target = pick(s.server_name, s.target_name, s.server_id, '—');
      var ip = pick(s.server_ip, s.target_ip, '');
      var idle = LM.num(s.idle_seconds != null ? s.idle_seconds : s.idle);
      var started = LM.num(pick(s.started_at, s.created_at));
      var meta = [pick(s.operator, s.user, '—'), pick(s.username, s.account, ''), pick(s.source_ip, '')]
        .filter(function (x) { return x; }).join(' · ');
      return '<div class="session" style="padding:6px 8px;border-radius:8px;border:1px solid rgba(255,255,255,.09);background:rgba(0,0,0,.16)">' +
        '<div class="row"><i class="dot ' + (proto === 'rdp' ? 'online' : 'online pulse-dot') + '"></i>' +
        '<span style="font-size:10.8px;font-weight:600">' + LM.esc(target) + '</span>' +
        '<span class="badge ' + ptag + '">' + LM.esc(plabel) + '</span><span class="sp"></span>' +
        '<span class="mono faint" style="font-size:8.8px">' + LM.esc(ip) + '</span></div>' +
        '<div class="row" style="margin-top:3px"><span class="faint" style="font-size:8.8px">' + LM.esc(meta) +
        (started ? ' · 开始 ' + LM.fmtClock(started) : '') +
        (idle != null ? ' · 空闲 ' + LM.fmtDur(idle) : '') + '</span><span class="sp"></span>' +
        '<button class="btn mini ghost" data-kill="' + LM.esc(String(id)) + '" type="button">断开</button></div></div>';
    }).join('') +
      '<div class="note-box" style="padding:5px 7px;font-size:9.1px">会话策略：空闲 15 分钟自动断开 · 单机并发上限 3 · token 一次性，断开即失效。</div>' +
      '<div class="note-box" style="padding:5px 7px;font-size:9.1px">断开动作本身也会写入审计（action=session_disconnect），并记录操作人与时间。</div>';
    $$('#sessionList [data-kill]').forEach(function (b) {
      b.addEventListener('click', function () { killSession(b.dataset.kill, b); });
    });
  }

  function killSession(id, btn) {
    if (!LM.isAdmin()) return LM.toast('只读账号不可断开会话', 'bad');
    if (!id) return LM.toast('会话标识缺失，无法断开', 'bad');
    if (!window.confirm('断开会话 ' + id + '？断开后 token 立即失效，该动作会写入审计。')) return;
    btn.disabled = true;
    LM.api('/api/ops/sessions/' + encodeURIComponent(id) + '/disconnect', { method: 'POST' })
      .then(function () {
        LM.toast('会话已断开：' + id, 'ok');
        loadSessions();
        loadAudit();
      }).catch(function (e) {
        if (e && e.auth) return;
        btn.disabled = false;
        LM.toast('断开失败：' + (e.message || '未知错误'), 'bad');
      });
  }

  /* ---------------- 绑定 ---------------- */
  function bind() {
    $('btnQuery').addEventListener('click', function () { state.page = 1; loadAudit(); });
    $('fRange').addEventListener('change', function () { state.page = 1; loadAudit(); });
    $('fProto').addEventListener('change', function () { state.page = 1; loadAudit(); });
    $('fResult').addEventListener('change', function () { state.page = 1; loadAudit(); });
    $('fUser').addEventListener('keydown', function (e) { if (e.key === 'Enter') { state.page = 1; loadAudit(); } });
    $('fServer').addEventListener('keydown', function (e) { if (e.key === 'Enter') { state.page = 1; loadAudit(); } });
    $('pgPrev').addEventListener('click', function () { if (state.page > 1) { state.page--; loadAudit(); } });
    $('pgNext').addEventListener('click', function () {
      var totalPages = Math.max(1, Math.ceil(state.total / state.pageSize));
      if (state.page < totalPages) { state.page++; loadAudit(); }
    });
    $('btnExport').addEventListener('click', exportCsv);
    $$('[data-close-audit]').forEach(function (b) {
      b.addEventListener('click', function () { LM.closeMask('auditMask'); });
    });
    LM.onResize(drawHours);
  }

  bind();
  LM.initShell('audit').then(function () {
    $('meLine').textContent = '当前登录账号：' + (LM.site.username || '—') +
      (LM.site.role === 'viewer' ? '（只读）' : '（管理员）');
    $('qHint').textContent = LM.isAdmin() ? '按需求不记录命令内容与屏幕' : '只读账号：可查看，不可断开';
    loadAudit();
    loadSessions();
    setInterval(loadSessions, 5000);
  });
})();
