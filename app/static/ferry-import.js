/* 内网数据导入页（v2.0 一期）。
 * 真实接口：GET /api/ferry/config、GET /api/ferry/imports、GET /api/ferry/imports/{id}、
 *          POST /api/ferry/import（multipart，先尝试 ?dry_run=1 预检）、GET/POST/DELETE /api/ferry/public-keys。
 * 预检接口不可用时只做本地摘要提示，签名/去重仍由服务端在导入时校验；不伪造校验结果。
 */
(function () {
  'use strict';
  var $ = LM.$, $$ = LM.$$;

  var state = {
    file: null, sha: '', maxMb: 32, page: 1, pageSize: 15, total: 0,
    keys: [], activeKey: null, preview: null, importing: false, mode: 'standalone',
    stats: {}, records: [], pendingKeyFile: null
  };

  var CHECK_KEYS = ['format', 'version', 'digest', 'signature', 'duplicate', 'data', 'site_seq', 'summary'];
  var RESULT = {
    success: ['成功', 'success'], duplicate: ['重复跳过', 'warn'], rejected: ['拒绝', 'fail']
  };

  function qs(obj) {
    return Object.keys(obj).filter(function (k) { return obj[k] != null && obj[k] !== ''; })
      .map(function (k) { return encodeURIComponent(k) + '=' + encodeURIComponent(obj[k]); }).join('&');
  }

  function setStep(i, cls, note) {
    var s = $$('#checkSteps .step, #preflight .steps .step').filter(function (x) {
      return Number(x.dataset.c) === i;
    })[0];
    if (!s) return;
    s.className = 'step' + (cls ? ' ' + cls : '');
    s.querySelector('.sdot').textContent = cls === 'done' ? '✓' : cls === 'fail' ? '!' : String(i + 1);
    if (note != null) s.querySelector('.sx').textContent = note;
  }

  function resetChecks() {
    for (var i = 0; i < 8; i++) setStep(i, '', '待校验');
  }

  function showMsg(html, cls) {
    var m = $('preflightMsg');
    m.hidden = false;
    m.className = 'note-box' + (cls ? ' ' + cls : '');
    m.innerHTML = html;
  }

  /* ---------------- 文件与预检 ---------------- */
  function sha256Hex(file) {
    if (!(window.crypto && crypto.subtle && crypto.subtle.digest)) return Promise.resolve('');
    return file.arrayBuffer().then(function (buf) {
      return crypto.subtle.digest('SHA-256', buf);
    }).then(function (h) {
      return Array.prototype.map.call(new Uint8Array(h), function (b) {
        return ('0' + b.toString(16)).slice(-2);
      }).join('');
    }).catch(function () { return ''; });
  }

  function acceptFile(f) {
    if (!f) return;
    if (!LM.isAdmin()) { LM.toast('只读账号不可导入数据', 'bad'); return; }
    var name = f.name || '';
    if (!/\.lmsnap$/i.test(name)) {
      LM.toast('仅接受外网导出的 .lmsnap 快照包', 'bad');
      return;
    }
    if (f.size > state.maxMb * 1024 * 1024) {
      LM.toast('文件超过上限 ' + state.maxMb + ' MB，已拒绝', 'bad');
      return;
    }
    state.file = f;
    state.preview = null;
    state.sha = '';
    $('emptyState').hidden = true;
    $('preflight').hidden = false;
    $('fileName').textContent = name;
    $('fileMeta').textContent = LM.fmtBytes(f.size) + ' · 计算 SHA-256…';
    $('btnImport').disabled = true;
    $('btnImport').textContent = '确认导入';
    resetChecks();
    showMsg('正在计算文件摘要并请求服务端预检…');
    $('preflightMsg').className = 'note-box';

    sha256Hex(f).then(function (hex) {
      state.sha = hex;
      $('fileMeta').textContent = LM.fmtBytes(f.size) + ' · SHA-256 ' +
        (hex ? (hex.slice(0, 8) + '…' + hex.slice(-4)) : '未计算（非安全上下文）');
      return preflight(hex);
    });
  }

  function preflight(sha) {
    var fd = new FormData();
    fd.append('file', state.file, state.file.name);
    if (sha) fd.append('sha256', sha);
    return LM.api('/api/ferry/import?dry_run=1', { method: 'POST', body: fd }).then(function (d) {
      state.preview = d || {};
      applyPreflight(state.preview);
    }).catch(function (e) {
      if (e && e.auth) return;
      if (e.status === 404 || e.status === 405 || e.status === 400 || e.status === 422) {
        // 服务端未实现 dry_run：不伪造校验，明确说明由导入接口统一校验
        resetChecks();
        for (var i = 0; i < 8; i++) setStep(i, '', '导入时校验');
        showMsg('<b>服务端未提供预检接口</b> · 已计算本地文件摘要；签名、重复与字段校验将在“确认导入”时由服务端执行，任一步失败不写业务数据。', 'warn');
        $('btnImport').disabled = false;
        $('btnImport').textContent = '确认导入';
        return;
      }
      showMsg('<b>预检失败</b> · ' + LM.esc(e.message || '未知错误'), 'bad');
      $('btnImport').disabled = true;
    });
  }

  function applyPreflight(d) {
    var checks = d.checks || d.steps || [];
    var pkg = d.package || d.pkg || d.manifest || {};
    var result = String(d.result || d.status || '').toLowerCase();
    var dup = d.duplicate || (result === 'duplicate' ? d : null);

    if (Array.isArray(checks) && checks.length) {
      checks.slice(0, 8).forEach(function (c, i) {
        var ok = c.ok === true || c.ok === 1 || String(c.status).toLowerCase() === 'ok' ||
          String(c.status).toLowerCase() === 'done' || c.passed === true;
        var cls = ok ? 'done' : 'fail';
        var note = c.duration_ms != null ? (c.duration_ms / 1000).toFixed(1) + 's' : (c.message || (ok ? '通过' : '失败'));
        setStep(i, cls, note);
      });
      for (var i = checks.length; i < 8; i++) setStep(i, '', '—');
    } else {
      for (var j = 0; j < 8; j++) setStep(j, '', '服务端未返回');
    }

    var meta = [];
    if (pkg.size_bytes != null) meta.push(LM.fmtBytes(pkg.size_bytes));
    if (pkg.content_sha256 || pkg.sha256) meta.push('content ' + String(pkg.content_sha256 || pkg.sha256).slice(0, 12) + '…');
    if (pkg.site_key) meta.push('站点 ' + pkg.site_key);
    if (pkg.seq != null) meta.push('序号 ' + LM.pad4(pkg.seq));
    if (pkg.snapshot_ts) meta.push('快照 ' + LM.fmtShort(pkg.snapshot_ts));
    if (pkg.server_count != null) meta.push(pkg.server_count + ' 台');
    if (pkg.metric_count != null) meta.push(pkg.metric_count + ' 点');
    if (meta.length) $('fileMeta').textContent = meta.join(' · ');

    if (result === 'duplicate' || dup) {
      var when = (dup && dup.imported_at) ? LM.fmtTime(dup.imported_at) : (d.imported_at ? LM.fmtTime(d.imported_at) : '此前');
      showMsg('<b>重复包</b> · 该包已于 ' + LM.esc(when) + ' 导入，本次不会重复写入指标；可“记录并跳过”保留审计。', 'warn');
      $('btnImport').disabled = false;
      $('btnImport').textContent = '记录并跳过';
      return;
    }
    if (result === 'rejected' || result === 'failed' || result === 'error' || d.ok === false) {
      var code = d.code || d.error_code || '';
      showMsg('<b>预检未通过' + (code ? '（' + LM.esc(code) + '）' : '') + '</b> · ' +
        LM.esc(d.message || d.error_message || '请根据上方失败步骤修正后重试') + '，已拒绝导入。', 'bad');
      $('btnImport').disabled = true;
      return;
    }
    var sum = [];
    if (pkg.server_count != null) sum.push(pkg.server_count + ' 台服务器');
    if (pkg.metric_count != null) sum.push(pkg.metric_count + ' 个指标点');
    if (pkg.snapshot_ts) sum.push('快照 ' + LM.fmtTime(pkg.snapshot_ts));
    showMsg('<b>校验通过</b>' + (sum.length ? ' · ' + LM.esc(sum.join(' / ')) : '') +
      '；点击“确认导入”将在单事务内写入。', '');
    $('btnImport').disabled = false;
    $('btnImport').textContent = '确认导入';
  }

  function clearFile() {
    state.file = null;
    state.sha = '';
    state.preview = null;
    $('fileInput').value = '';
    $('preflight').hidden = true;
    $('emptyState').hidden = false;
    $('btnImport').disabled = true;
    $('btnImport').textContent = '确认导入';
    $('preflightMsg').hidden = true;
    resetChecks();
  }

  function doImport() {
    if (!state.file || state.importing) return;
    if (!LM.isAdmin()) return LM.toast('只读账号不可导入数据', 'bad');
    state.importing = true;
    var btn = $('btnImport');
    btn.disabled = true;
    btn.textContent = '导入中…';
    var fd = new FormData();
    fd.append('file', state.file, state.file.name);
    LM.api('/api/ferry/import', { method: 'POST', body: fd, timeout: 120000 }).then(function (d) {
      d = d || {};
      var res = d.result || d.status || 'success';
      if (res === 'duplicate') {
        showMsg('<b>重复包，已跳过</b> · ' + LM.esc(d.message || '该包此前已导入，本次只写入导入记录，未重复写指标。'), 'warn');
        LM.toast('已记录：重复包，未重复写入数据', 'ok');
      } else {
        var parts = [];
        if (d.server_count != null) parts.push(d.server_count + ' 台服务器');
        if (d.metric_count != null) parts.push(d.metric_count + ' 个指标点');
        if (d.duration_ms != null) parts.push('耗时 ' + (d.duration_ms / 1000).toFixed(1) + 's');
        showMsg('<b>导入成功</b>' + (parts.length ? '：' + LM.esc(parts.join('，')) : '') +
          (d.package && d.package.seq != null ? ' · 序号 ' + LM.pad4(d.package.seq) : ''), '');
        LM.toast('导入成功' + (d.server_count != null ? '：' + d.server_count + ' 台服务器' : ''), 'ok');
      }
      btn.textContent = '已完成';
      btn.disabled = true;
      loadStats();
      loadRecords();
      loadKeys();
    }).catch(function (e) {
      if (e && e.auth) return;
      var code = e.code || '';
      var d = e.data || {};
      var msg = e.message || '未知错误';
      if (d && d.code === 'FERRY_E_DUPLICATE') {
        showMsg('<b>重复包，已跳过</b> · ' + LM.esc(msg), 'warn');
      } else {
        showMsg('<b>导入失败' + (code ? '（' + LM.esc(code) + '）' : '') + '</b> · ' + LM.esc(msg) + '；未写入业务数据。', 'bad');
        LM.toast('导入失败：' + msg, 'bad');
      }
      btn.textContent = '重新导入';
      btn.disabled = false;
    }).then(function () {
      state.importing = false;
    });
  }

  /* ---------------- 概览 KPI ---------------- */
  function loadStats() {
    if (!LM.isAdmin()) {
      // /api/ferry/config 需要 admin：只读账号不发起请求，直接标为"无权限查看"
      $('kSeqSub').textContent = '只读账号无权限查看摆渡配置';
      $('kCountSub').textContent = '只读账号无权限查看';
      $('kDup').textContent = '—';
      $('kBad').textContent = '—';
      $('uploadHint').textContent = '只读账号：仅可查看导入记录，不能上传或导入';
      return Promise.resolve(null);
    }
    return LM.api('/api/ferry/config').then(function (raw) {
      var conf = (raw && (raw.config || raw.conf)) || raw || {};
      var st = (raw && raw.stats) || conf.stats || {};
      state.stats = st;
      state.maxMb = Number(conf.max_package_mb) > 0 ? Number(conf.max_package_mb) : 32;
      $('uploadHint').textContent = '仅接受 .lmsnap；单文件上限 ' + state.maxMb + ' MB';
      $('kSeq').textContent = st.latest_seq != null ? LM.pad4(st.latest_seq) : '—';
      $('kSeqSub').textContent = st.last_snapshot_ts ? ('最新快照 ' + LM.fmtShort(st.last_snapshot_ts)) : '尚未导入过快照';
      var last = st.last_import_at || st.last_import_ts;
      $('kLastImport').textContent = last ? LM.fmtClock(last) : '—';
      $('kLastPkg').textContent = (st.last_seq != null ? LM.pad4(st.last_seq) : (st.latest_seq != null ? LM.pad4(st.latest_seq) : '—')) +
        ((st.last_site_key || conf.site_key) ? ' · ' + (st.last_site_key || conf.site_key) : '');
      $('kCount').textContent = st.imported_count != null ? String(st.imported_count) : '—';
      $('kCountSub').textContent = st.imported_7d != null ? ('最近 7 天 ' + st.imported_7d + ' 个') : '累计成功导入';
      $('kDup').textContent = st.duplicate_count != null ? String(st.duplicate_count) : '—';
      $('kBad').textContent = st.rejected_count != null ? String(st.rejected_count) : '—';
      return conf;
    }).catch(function (e) {
      if (e && e.auth) return null;
      $('kSeqSub').textContent = e.status === 403 ? '无权限查看摆渡配置' : (e.status === 404 ? '摆渡接口未启用' : '配置读取失败');
      return null;
    });
  }

  /* ---------------- 导入记录 ---------------- */
  function loadRecords() {
    var p = { site: $('fSite').value, result: $('fResult').value, page: state.page, page_size: state.pageSize };
    var tf = $('fTime').value;
    if (tf) {
      var now = LM.now();
      var from = tf === 'today' ? (function () {
        var d = new Date(); d.setHours(0, 0, 0, 0); return Math.floor(d.getTime() / 1000);
      })() : tf === '7d' ? now - 7 * 86400 : now - 30 * 86400;
      p.from = from;
      p.to = now;
    }
    var q = qs(p);
    return LM.api('/api/ferry/imports?' + q).then(function (d) {
      var items = Array.isArray(d) ? d : (d && (d.items || d.records)) || [];
      state.records = items;
      state.total = (d && d.total != null) ? Number(d.total) : items.length;
      renderRecords(items, d);
    }).catch(function (e) {
      if (e && e.auth) return;
      $('recordRows').innerHTML = '<tr><td colspan="9"><div class="emptylist">导入记录读取失败：' +
        LM.esc(e.status === 404 ? '服务端未提供 /api/ferry/imports' : (e.message || '未知错误')) + '</div></td></tr>';
      $('pgInfo').textContent = '—';
    });
  }

  function renderRecords(items, d) {
    var tb = $('recordRows');
    if (!items.length) {
      tb.innerHTML = '<tr><td colspan="9"><div class="emptylist">没有匹配的导入记录</div></td></tr>';
    } else {
      tb.innerHTML = items.map(function (r, idx) {
        var res = RESULT[r.result] || [r.result || '未知', 'mute'];
        var sigOk = r.signature_ok === 1 || r.signature_ok === true || r.signature === 'ok' || r.signature_ok === 'ok';
        var sigBadge = (r.signature_ok == null && r.signature == null) ? '<span class="badge mute">—</span>'
          : (sigOk ? '<span class="badge success">通过</span>' : '<span class="badge fail">失败</span>');
        var pkg = (r.seq != null ? LM.pad4(r.seq) + ' · ' : '') + (r.file_name || r.package_uid || '—');
        var data = (r.server_count != null || r.metric_count != null)
          ? ((r.server_count != null ? r.server_count + ' 台' : '—') + ' / ' +
             (r.metric_count != null ? r.metric_count + ' 点' : '—')) : '—';
        var dur = r.duration_ms != null ? (r.duration_ms / 1000).toFixed(1) + 's' : '—';
        var ts = r.created_at || r.imported_at;
        return '<tr class="clickable" data-i="' + idx + '">' +
          '<td class="mono" title="' + LM.esc(LM.fmtTime(ts)) + '">' + LM.fmtShort(ts) + '</td>' +
          '<td class="mono trunc" title="' + LM.esc(pkg) + '">' + LM.esc(pkg) + '</td>' +
          '<td class="mono">' + LM.esc(r.site_key || r.site || '—') + '</td>' +
          '<td>' + data + '</td><td>' + sigBadge + '</td>' +
          '<td><span class="badge ' + res[1] + '">' + LM.esc(res[0]) + '</span></td>' +
          '<td>' + LM.esc(r.operator || r.imported_by || '—') + '</td>' +
          '<td class="mono">' + dur + '</td>' +
          '<td class="mono faint">' + LM.esc(r.source_ip || '—') + '</td></tr>';
      }).join('');
      $$('#recordRows tr.clickable').forEach(function (tr) {
        tr.addEventListener('click', function () {
          var r = items[Number(tr.dataset.i)];
          if (r) openDetail(r);
        });
      });
    }
    var totalPages = Math.max(1, Math.ceil(state.total / state.pageSize));
    if (state.page > totalPages) state.page = totalPages;
    $('pgInfo').textContent = '共 ' + state.total + ' 条 · 第 ' + state.page + ' / ' + totalPages + ' 页';
    $('pgPrev').disabled = state.page <= 1;
    $('pgNext').disabled = state.page >= totalPages;

    var sites = {};
    items.forEach(function (r) { if (r.site_key) sites[r.site_key] = 1; });
    var sel = $('fSite');
    Object.keys(sites).forEach(function (s) {
      if (!$$('#fSite option').some(function (o) { return o.value === s; })) {
        var o = document.createElement('option');
        o.value = s; o.textContent = s;
        sel.appendChild(o);
      }
    });
    void d;
  }

  function openDetail(r) {
    var body = $('detailBody');
    var pairs = [
      ['导入时间', LM.fmtTime(r.created_at || r.imported_at)],
      ['操作人', r.operator || r.imported_by || '—'],
      ['来源 IP', r.source_ip || '—'],
      ['结果', (RESULT[r.result] || [r.result || '—'])[0]],
      ['包标识', r.package_uid || '—'],
      ['站点 / 序号', (r.site_key || '—') + ' / ' + (r.seq != null ? LM.pad4(r.seq) : '—')],
      ['快照时间', r.snapshot_ts ? LM.fmtTime(r.snapshot_ts) : '—'],
      ['数据量', (r.server_count != null ? r.server_count + ' 台' : '—') + ' / ' +
        (r.metric_count != null ? r.metric_count + ' 点' : '—')],
      ['文件', r.file_name || '—'],
      ['文件 SHA-256', r.file_sha256 || '—'],
      ['签名校验', r.signature_ok == null ? '—' : (r.signature_ok ? '通过' : '失败')],
      ['错误码', r.error_code || '—']
    ];
    body.innerHTML = pairs.map(function (p) {
      return '<div class="kv"><span class="k">' + LM.esc(p[0]) + '</span><span class="v" title="' +
        LM.esc(p[1]) + '">' + LM.esc(p[1]) + '</span></div>';
    }).join('');
    var err = $('detailErr');
    if (r.error_message) {
      err.hidden = false;
      err.innerHTML = '<b>' + LM.esc(r.error_code || '错误') + '</b> · ' + LM.esc(r.error_message);
    } else {
      err.hidden = true;
    }
    LM.openMask('detailMask');
    if (r.id != null) {
      LM.api('/api/ferry/imports/' + r.id).then(function (d) {
        if (d && (d.checks || d.detail)) {
          var extra = d.detail || d;
          var html = body.innerHTML;
          if (Array.isArray(extra.checks)) {
            html += extra.checks.map(function (c) {
              return '<div class="kv"><span class="k">' + LM.esc(c.label || c.key || '校验') +
                '</span><span class="v">' + LM.esc(c.message || (c.ok ? '通过' : '失败')) + '</span></div>';
            }).join('');
            body.innerHTML = html;
          }
        }
      }).catch(function () { /* 详情增强失败不影响已有摘要 */ });
    }
  }

  /* ---------------- 公钥 ---------------- */
  function loadKeys() {
    if (!LM.isAdmin()) {
      // /api/ferry/public-keys 需要 admin：只读账号显示明确的无权限状态
      $('keyRows').innerHTML = '<tr><td colspan="4"><div class="emptylist">只读账号无权限查看公钥列表</div></td></tr>';
      $('keyName').textContent = '无权限查看';
      $('keyFpr').textContent = '公钥管理仅管理员可见';
      $('keySiteBind').textContent = '站点绑定：无权限查看';
      $('keyCreated').textContent = '';
      $('kKey').textContent = '—';
      $('kKeySub').textContent = '无权限查看';
      $('btnUploadKey').disabled = true;
      $('btnRetireKey').disabled = true;
      return Promise.resolve();
    }
    return LM.api('/api/ferry/public-keys').then(function (d) {
      var list = Array.isArray(d) ? d : (d && (d.items || d.keys)) || [];
      state.keys = list;
      var active = list.filter(function (k) { return k.enabled === 1 || k.enabled === true || k.enabled == null; })[0] || null;
      state.activeKey = active;
      if (active) {
        $('keyName').textContent = active.key_id || '—';
        $('keyFpr').textContent = active.fingerprint ? ('SHA256:' + active.fingerprint) : '—';
        $('keyCreated').textContent = active.created_at ? (LM.fmtShort(active.created_at) + ' 创建') : '';
        $('keySiteBind').textContent = '站点绑定：' + (active.site_key || '未绑定（服务端会拒绝导入，请重新上传并绑定站点）');
        $('kKey').textContent = active.key_id || '—';
        $('kKeySub').textContent = active.fingerprint ? ('指纹 ' + String(active.fingerprint).slice(0, 14) + '…') : '—';
        $('btnRetireKey').disabled = !LM.isAdmin();
      } else {
        $('keyName').textContent = '未导入公钥';
        $('keyFpr').textContent = '请先把外网公钥带到内网并上传，否则任何包都无法验签';
        $('keyCreated').textContent = '';
        $('keySiteBind').textContent = '站点绑定：—';
        $('kKey').textContent = '—';
        $('kKeySub').textContent = '尚未导入公钥';
        $('btnRetireKey').disabled = true;
      }
      var rows = list.map(function (k) {
        var on = k.enabled === 1 || k.enabled === true || k.enabled == null;
        var fpr = k.fingerprint ? (String(k.fingerprint).slice(0, 10) + '…' + String(k.fingerprint).slice(-4)) : '—';
        return '<tr><td class="mono trunc" title="' + LM.esc(k.key_id) + '">' + LM.esc(k.key_id || '—') +
          '</td><td class="mono trunc" title="' + LM.esc(k.site_key || '未绑定') + '">' +
          LM.esc(k.site_key || '未绑定') + '</td>' +
          '<td class="mono faint">' + LM.esc(fpr) + '</td>' +
          '<td><span class="badge ' + (on ? 'success' : 'mute') + '">' + (on ? '启用' : '已停用') + '</span></td></tr>';
      }).join('');
      $('keyRows').innerHTML = rows || '<tr><td colspan="4"><div class="emptylist">尚无公钥记录</div></td></tr>';
      $('btnUploadKey').disabled = !LM.isAdmin();
    }).catch(function (e) {
      if (e && e.auth) return;
      $('keyRows').innerHTML = '<tr><td colspan="4"><div class="emptylist">' +
        LM.esc(e.status === 404 ? '服务端未提供公钥接口' : ('公钥读取失败：' + (e.message || '未知错误'))) +
        '</div></td></tr>';
      $('kKeySub').textContent = '公钥接口不可用';
    });
  }

  /* ---------------- 公钥上传（站点必填） ---------------- */
  var MANUAL_SITE = '__manual__';
  var SITE_RE = /^[A-Za-z0-9._-]{1,32}$/;

  function currentKeySite() {
    var v = $('keySite').value;
    if (v === MANUAL_SITE) return ($('keySiteManual').value || '').trim();
    return v || '';
  }

  function keyRotationTarget() {
    var site = currentKeySite();
    if (!site) return null;
    return (state.keys || []).filter(function (k) {
      var on = k.enabled === 1 || k.enabled === true || k.enabled == null;
      return on && k.site_key === site;
    })[0] || null;
  }

  function addKeySiteOption(key, name) {
    if (!key || key === MANUAL_SITE) return;
    var sel = $('keySite');
    if ($$('#keySite option').some(function (o) { return o.value === key; })) return;
    var o = document.createElement('option');
    o.value = key;
    o.textContent = name && name !== key ? (key + ' · ' + name) : key;
    sel.appendChild(o);
  }

  function fillKeySites() {
    $('keySite').innerHTML = '<option value="">请选择站点…</option>' +
      '<option value="' + MANUAL_SITE + '">手动输入站点标识…</option>';
    (state.keys || []).forEach(function (k) { addKeySiteOption(k.site_key, ''); });
    return LM.api('/api/ferry/sites').then(function (d) {
      ((d && d.items) || []).forEach(function (s) { addKeySiteOption(s.site_key, s.site_name); });
    }).catch(function () { /* 站点接口不可用时仍可手动输入 */ }).then(function () {
      var hasKnown = $$('#keySite option').some(function (o) {
        return o.value && o.value !== MANUAL_SITE;
      });
      if (!hasKnown) {
        $('keySite').value = MANUAL_SITE;
        $('keySiteTip').textContent = '尚未发现已导入站点：请向外网确认 site_key 后手动输入。';
      }
      updateKeyForm();
    });
  }

  function showKeyErr(msg) {
    var el = $('keyUploadErr');
    el.hidden = false;
    el.textContent = msg;
  }

  function updateKeyForm() {
    var manual = $('keySite').value === MANUAL_SITE;
    $('keySiteManualWrap').hidden = !manual;
    var site = currentKeySite();
    var target = keyRotationTarget();
    $('keyRotateWrap').hidden = !target;
    if (target) {
      $('keyRotateInfo').innerHTML = '站点 <b>' + LM.esc(site) + '</b> 已绑定启用公钥 <span class="mono">' +
        LM.esc(target.key_id || '') + '</span>（旧指纹 SHA256:' +
        LM.esc(String(target.fingerprint || '').slice(0, 16)) + '…）；继续上传需勾选确认，' +
        '成功后请在新包验签通过后手动停用旧公钥。';
    } else {
      $('keyRotateConfirm').checked = false;
    }
    var okSite = !!site && SITE_RE.test(site);
    $('btnSubmitKey').disabled = !(okSite && state.pendingKeyFile &&
      (!target || $('keyRotateConfirm').checked));
  }

  function openKeyUpload() {
    if (!LM.isAdmin()) return LM.toast('只读账号不可上传公钥', 'bad');
    state.pendingKeyFile = null;
    $('keyFile').value = '';
    $('keyFileName').textContent = '尚未选择文件';
    $('keySiteManual').value = '';
    $('keyRotateConfirm').checked = false;
    $('keyUploadErr').hidden = true;
    $('keySiteTip').textContent = '站点来自已导入记录与摆渡配置；尚无站点时请选择“手动输入站点标识”。';
    $('btnSubmitKey').disabled = true;
    $('btnSubmitKey').textContent = '上传并绑定站点';
    fillKeySites();
    LM.openMask('keyUploadMask');
  }

  function readKeyFile(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () { resolve(String(reader.result || '').trim()); };
      reader.onerror = function () { reject(new Error('公钥文件读取失败')); };
      reader.readAsText(file);
    });
  }

  function submitKeyUpload() {
    var site = currentKeySite();
    if (!site) return showKeyErr('请选择所属站点（必填）');
    if (!SITE_RE.test(site)) return showKeyErr('站点标识 site_key 只能包含字母、数字、- _ .，长度 1-32');
    var file = state.pendingKeyFile;
    if (!file) return showKeyErr('请选择公钥文件');
    var target = keyRotationTarget();
    if (target && !$('keyRotateConfirm').checked) {
      return showKeyErr('该站点已有启用公钥，轮换必须勾选确认');
    }
    var btn = $('btnSubmitKey');
    btn.disabled = true;
    btn.textContent = '上传中…';
    $('keyUploadErr').hidden = true;
    readKeyFile(file).then(function (text) {
      if (!text) throw new Error('公钥文件为空');
      var payload = { public_key: text, algorithm: 'ed25519', site_key: site };
      if (target) {
        payload.confirm_rotate = 1;
        payload.old_fingerprint = target.fingerprint || '';
      }
      return LM.api('/api/ferry/public-keys', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }).catch(function (e) {
        if (e && e.auth) throw e;
        // 仅当服务端不接受 JSON 时才回退 multipart；409/403 等业务拒绝直接透出，避免重复提交
        if (!e || e.status !== 415) throw e;
        var fd = new FormData();
        fd.append('file', file, file.name);
        fd.append('site_key', site);
        if (target) {
          fd.append('confirm_rotate', '1');
          fd.append('old_fingerprint', target.fingerprint || '');
        }
        return LM.api('/api/ferry/public-keys', { method: 'POST', body: fd });
      });
    }).then(function (d) {
      d = d || {};
      var act = String(d.action || '');
      var verb = act === 'rotated' ? '公钥已轮换并绑定站点 '
        : act === 'unchanged' ? '公钥已存在且材料一致，已绑定站点 '
          : '公钥已上传并绑定站点 ';
      LM.closeMask('keyUploadMask');
      LM.toast(verb + (d.site_key || site), 'ok');
      loadKeys();
    }).catch(function (e) {
      if (e && e.auth) return;
      var msg = (e && e.message) ? e.message : '公钥上传失败';
      if (e && e.status === 403) msg = '无权限：仅管理员可上传公钥';
      else if (e && (e.status === 409 || e.code === 'FERRY_E_KEY_EXISTS')) {
        msg += '；如需更换请勾选轮换确认并核对旧指纹';
      }
      showKeyErr(msg);
      btn.disabled = false;
      btn.textContent = '上传并绑定站点';
    });
  }

  function retireKey() {
    var k = state.activeKey;
    if (!k) return;
    if (!LM.isAdmin()) return LM.toast('只读账号不可停用公钥', 'bad');
    if (!window.confirm('停用公钥 ' + (k.key_id || '') + '？停用后使用该 key_id 的包将无法导入。')) return;
    LM.api('/api/ferry/public-keys/' + encodeURIComponent(k.key_id), { method: 'DELETE' }).then(function () {
      LM.toast('公钥已停用：' + k.key_id, 'ok');
      loadKeys();
    }).catch(function (e) {
      if (e && e.auth) return;
      LM.toast('停用失败：' + (e.message || '未知错误'), 'bad');
    });
  }

  /* ---------------- 事件绑定 ---------------- */
  function bind() {
    var dz = $('dropZone');
    dz.addEventListener('click', function () { $('fileInput').click(); });
    dz.addEventListener('dragover', function (e) {
      e.preventDefault();
      dz.style.borderColor = 'rgba(79,156,249,.8)';
      dz.style.background = 'rgba(79,156,249,.08)';
    });
    dz.addEventListener('dragleave', function () {
      dz.style.borderColor = 'rgba(120,160,220,.42)';
      dz.style.background = 'rgba(56,219,232,.035)';
    });
    dz.addEventListener('drop', function (e) {
      e.preventDefault();
      dz.style.borderColor = 'rgba(120,160,220,.42)';
      dz.style.background = 'rgba(56,219,232,.035)';
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]) acceptFile(e.dataTransfer.files[0]);
    });
    $('fileInput').addEventListener('change', function () {
      if (this.files && this.files[0]) acceptFile(this.files[0]);
    });
    $('btnClear').addEventListener('click', clearFile);
    $('btnImport').addEventListener('click', doImport);

    $('fSite').addEventListener('change', function () { state.page = 1; loadRecords(); });
    $('fTime').addEventListener('change', function () { state.page = 1; loadRecords(); });
    $('fResult').addEventListener('change', function () { state.page = 1; loadRecords(); });
    $('btnRefresh').addEventListener('click', function () { loadRecords(); LM.toast('导入记录已刷新'); });
    $('pgPrev').addEventListener('click', function () { if (state.page > 1) { state.page--; loadRecords(); } });
    $('pgNext').addEventListener('click', function () {
      var totalPages = Math.max(1, Math.ceil(state.total / state.pageSize));
      if (state.page < totalPages) { state.page++; loadRecords(); }
    });

    $('btnUploadKey').addEventListener('click', openKeyUpload);
    $('btnPickKeyFile').addEventListener('click', function () { $('keyFile').click(); });
    $('keyFile').addEventListener('change', function () {
      var f = this.files && this.files[0];
      state.pendingKeyFile = f || null;
      $('keyFileName').textContent = f ? (f.name + ' · ' + LM.fmtBytes(f.size)) : '尚未选择文件';
      updateKeyForm();
    });
    $('keySite').addEventListener('change', updateKeyForm);
    $('keySiteManual').addEventListener('input', updateKeyForm);
    $('keyRotateConfirm').addEventListener('change', updateKeyForm);
    $('btnSubmitKey').addEventListener('click', submitKeyUpload);
    $('btnRetireKey').addEventListener('click', retireKey);
    $('btnCopyFpr').addEventListener('click', function () {
      var k = state.activeKey;
      if (!k || !k.fingerprint) return LM.toast('暂无指纹可复制', 'bad');
      LM.copy('SHA256:' + k.fingerprint, '公钥指纹已复制');
    });
    $$('[data-close-key]').forEach(function (b) {
      b.addEventListener('click', function () { LM.closeMask('keyUploadMask'); });
    });
    $$('[data-close-detail]').forEach(function (b) {
      b.addEventListener('click', function () { LM.closeMask('detailMask'); });
    });
  }

  bind();
  LM.initShell('import').then(function () {
    if (LM.site.mode === 'external') {
      $('uploadHint').textContent = '当前为外网模式，导入仅在内网侧（site_mode=internal）可用';
      $('btnImport').disabled = true;
      $('dropZone').style.opacity = '.5';
      $('dropZone').style.cursor = 'not-allowed';
    } else if (!LM.isAdmin()) {
      $('uploadHint').textContent = '只读账号仅可查看导入记录与公钥，不能导入';
    }
    loadStats();
    loadRecords();
    loadKeys();
  });
})();
