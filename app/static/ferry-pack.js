/* 外网快照打包配置页（v2.0 一期）。
 * 真实接口：GET/PUT /api/ferry/config、GET /api/ferry/packages、POST /api/ferry/pack、
 *          GET /api/ferry/pack/status?task_id=。
 * 无接口或权限不足时给出可读错误并禁用写操作；不伪造打包结果。
 */
(function () {
  'use strict';
  var $ = LM.$, $$ = LM.$$;

  var state = { raw: null, conf: null, stats: null, key: null, items: [], freq: 'hour',
    retain: 'count', busy: false, taskId: null, taskTimer: 0, taskStart: 0, mode: 'standalone' };

  var PKG_STATUS = {
    generated: ['待摆渡', 'info'], pending: ['待摆渡', 'info'], exported: ['已导出', 'mute'],
    expired: ['已过期', 'warn'], failed: ['生成失败', 'fail'], error: ['生成失败', 'fail'],
    imported: ['已导入', 'success'], duplicate: ['重复', 'warn'], rejected: ['已拒绝', 'fail']
  };

  function pickNum() {
    for (var i = 0; i < arguments.length; i++) {
      var v = arguments[i];
      if (v != null && v !== '' && isFinite(Number(v))) return Number(v);
    }
    return null;
  }

  function normConfig(raw) {
    var conf = raw.config || raw.conf || raw;
    var stats = raw.stats || conf.stats || {};
    var site = raw.site || raw.site_info || {};
    var key = raw.signing_key || conf.signing_key || raw.sign_key || {};
    return {
      conf: conf, stats: stats, site: site, key: key,
      site_key: conf.site_key || site.site_key || '',
      site_name: conf.site_name || site.site_name || '',
      pack_interval: conf.pack_interval || (String(conf.pack_enabled) === '0' ? 'off' : 'hour'),
      pack_minute: pickNum(conf.pack_minute, 0),
      pack_hour: pickNum(conf.pack_hour, 2),
      retain_mode: conf.retain_mode === 'days' ? 'days' : 'count',
      retain_packages: pickNum(conf.retain_packages, 30),
      retain_days: pickNum(conf.retain_days, 30),
      window: conf.window === '1p' ? '1p' : '24h',
      include_top_procs: !!(conf.include_top_procs === 1 || conf.include_top_procs === true || conf.include_top_procs === '1'),
      include_connections: !!(conf.include_connections === 1 || conf.include_connections === true || conf.include_connections === '1'),
      max_package_mb: pickNum(conf.max_package_mb, 32)
    };
  }

  function setFreq(f) {
    state.freq = f;
    $$('#segFreq button').forEach(function (b) { b.classList.toggle('active', b.dataset.freq === f); });
    $('freqHour').hidden = f !== 'hour';
    $('freqDay').hidden = f !== 'day';
  }
  function setRetain(m) {
    state.retain = m;
    $$('#segRetain button').forEach(function (b) { b.classList.toggle('active', b.dataset.retain === m); });
    $('retainUnit').textContent = m === 'count' ? '个包' : '天';
    $('kRetain').textContent = ($('fRetain').value || '—') + (m === 'count' ? ' 个包' : ' 天');
  }

  function applyConfig(c) {
    $('fSiteKey').value = c.site_key || '';
    $('fSiteName').value = c.site_name || '';
    setFreq(['hour', 'day', 'off'].indexOf(c.pack_interval) >= 0 ? c.pack_interval : 'hour');
    $('fMinute').value = String(c.pack_minute == null ? 0 : c.pack_minute);
    $('fHour').value = LM.pad2(Math.max(0, Math.min(23, c.pack_hour == null ? 2 : c.pack_hour)));
    $('fDayMinute').value = LM.pad2(c.pack_minute == null ? 0 : c.pack_minute);
    setRetain(c.retain_mode);
    $('fRetain').value = String(c.retain_mode === 'days' ? c.retain_days : c.retain_packages);
    $('fWindow').value = c.window;
    $('cTop5').checked = c.include_top_procs;
    $('cConns').checked = c.include_connections;
    $('fMaxMb').value = String(c.max_package_mb);

    $('kSite').textContent = c.site_key || '—';
    $('kSiteName').textContent = c.site_name || (c.site_key ? '' : '尚未配置站点');
    $('kNextSub').textContent = c.pack_interval === 'off' ? '已关闭自动打包'
      : c.pack_interval === 'day' ? ('每天 ' + LM.pad2(c.pack_hour) + ':' + LM.pad2(c.pack_minute))
      : ('每 1 小时 · 第 ' + c.pack_minute + ' 分');
    setRetain(c.retain_mode);
    $('retainUnit').textContent = c.retain_mode === 'count' ? '个包' : '天';
    $('kRetainSub').textContent = '包大小上限 ' + c.max_package_mb + ' MB';

    var k = state.key || {};
    $('keyAlg').textContent = k.algorithm || 'Ed25519';
    $('keyId').textContent = k.key_id ? ('key_id: ' + k.key_id) : '未配置签名密钥';
    $('keyFpr').textContent = k.fingerprint ? ('SHA256:' + k.fingerprint) : '—';
    $('btnExportKey').disabled = !k.public_key && !k.key_id;
    $('btnExportKey').title = k.public_key ? '导出 PEM 公钥，带到内网导入' : (k.key_id ? '接口未返回公钥内容' : '尚未生成签名密钥');

    var st = state.stats || {};
    $('kSeq').textContent = st.latest_seq != null ? LM.pad4(st.latest_seq) : '—';
    $('kLast').textContent = st.last_pack_at ? LM.fmtClock(st.last_pack_at) : '—';
    $('kLastSub').textContent = st.last_pack_at
      ? (LM.fmtShort(st.last_pack_at) + (st.package_count != null ? ' · 共 ' + st.package_count + ' 个包' : ''))
      : '尚未生成过快照包';
    $('kNext').textContent = st.next_pack_at ? LM.fmtClock(st.next_pack_at) : (c.pack_interval === 'off' ? '手动' : '—');
    $('kRetain').textContent = (c.retain_mode === 'count' ? c.retain_packages + ' 个包' : c.retain_days + ' 天');
    $('pkgCount').textContent = st.package_count != null ? String(st.package_count) : '—';
    $('outboxBytes').textContent = LM.fmtBytes(pickNum(st.outbox_bytes, st.outbox_size));
    $('pkgSeq').textContent = st.latest_seq != null ? LM.pad4(st.latest_seq) : '—';
    $('pkgLast').textContent = st.last_pack_at ? LM.fmtShort(st.last_pack_at) : '—';
    $('kKey').textContent = k.key_id || '—';
    $('kKeySub').textContent = k.fingerprint ? ('指纹 ' + String(k.fingerprint).slice(0, 14) + '…') : '未配置签名密钥';

    $('schedSteps').innerHTML =
      '<div class="step done"><span class="sdot">✓</span><span class="st">' +
        (c.pack_interval === 'off' ? '自动打包已关闭，仅手动触发' :
          (c.pack_interval === 'day' ? '每天 ' + LM.pad2(c.pack_hour) + ':' + LM.pad2(c.pack_minute) + ' 自动执行' :
            '每小时第 ' + c.pack_minute + ' 分自动执行')) + '，失败不静默</div>' +
      '<div class="step done"><span class="sdot">✓</span><span class="st">' +
        (c.retain_mode === 'count' ? '保留 ' + c.retain_packages + ' 个包' : '保留 ' + c.retain_days + ' 天') +
        '，超出删最旧文件</div>' +
      '<div class="step done"><span class="sdot">✓</span><span class="st">介质拷贝后由内网验签导入</span></div>';

    var note = $('saveHint');
    note.textContent = LM.isAdmin()
      ? '修改配置后需保存才生效；保存不会触发立即打包。'
      : '只读账号仅可查看配置，保存与打包已禁用。';
  }

  function mapPkgStatus(s) {
    var k = String(s || '').toLowerCase();
    return PKG_STATUS[k] || [s || '未知', 'mute'];
  }

  function renderPackages(items) {
    state.items = items || [];
    var tb = $('pkgRows');
    if (!state.items.length) {
      tb.innerHTML = '<tr><td colspan="6"><div class="emptylist">尚无快照包。到达打包时间或点击“立即打包”后出现在这里。</div></td></tr>';
      drawChart();
      return;
    }
    tb.innerHTML = state.items.map(function (p) {
      var name = p.file_name || p.name || ('#' + (p.seq != null ? p.seq : ''));
      var seq = p.seq != null ? LM.pad4(p.seq) : '—';
      var st = mapPkgStatus(p.status);
      var short = name.length > 30 ? (name.slice(0, 27) + '…') : name;
      var size = p.size_bytes != null ? LM.fmtBytes(p.size_bytes) : (p.size != null ? LM.fmtBytes(p.size) : '—');
      var ts = p.snapshot_ts || p.created_at || p.generated_at;
      var servers = p.server_count != null ? p.server_count : '—';
      return '<tr' + (p.error_code || st[1] === 'fail' ? ' class="dim"' : '') + '>' +
        '<td class="mono trunc" title="' + LM.esc(name) + '">' + LM.esc(short) + '</td>' +
        '<td class="mono">' + seq + '</td>' +
        '<td class="mono">' + LM.fmtShort(ts) + '</td>' +
        '<td class="mono">' + size + '</td>' +
        '<td class="mono">' + servers + '</td>' +
        '<td><span class="badge ' + st[1] + '">' + LM.esc(st[0]) + '</span></td></tr>';
    }).join('');

    var fail = state.items.filter(function (p) { return p.error_code || String(p.status).toLowerCase() === 'failed'; })[0];
    var err = $('pkgErr');
    if (fail) {
      err.hidden = false;
      err.innerHTML = LM.pad4(fail.seq) + ' 生成失败：<span class="mono">' +
        LM.esc(fail.error_message || fail.error_code || '未知错误') + '</span>，已写入任务日志；下次定时任务仍会照常尝试。';
    } else {
      err.hidden = true;
    }
    drawChart();
  }

  function drawChart() {
    var arr = state.items.slice(0, 12).filter(function (p) { return p.size_bytes != null; }).reverse();
    LM.barChart($('sizeChart'), {
      values: arr.map(function (p) { return p.size_bytes / 1024; }),
      labels: arr.map(function (p) { return LM.pad4(p.seq); }),
      colors: '#38dbe8', showValues: false,
      emptyText: '暂无包体积数据',
      yFmt: function (v) { return Math.round(v); }
    });
  }

  function loadConfig() {
    return LM.api('/api/ferry/config').then(function (raw) {
      state.raw = raw || {};
      var c = normConfig(state.raw);
      state.conf = c;
      state.stats = c.stats || {};
      state.key = c.key || {};
      $('saveHint').textContent = '修改配置后需保存才生效；保存不会触发立即打包。';
      applyConfig(c);
      return c;
    }).catch(function (e) {
      if (e && e.auth) return null;
      var msg = e.status === 403
        ? '只读账号或非管理员无权查看摆渡配置（GET /api/ferry/config 需要 admin）。'
        : e.status === 404
          ? '当前服务端未启用摆渡接口（/api/ferry/config 不存在），请确认部署版本与 site_mode。'
          : ('读取摆渡配置失败：' + (e.message || '未知错误'));
      var hint = $('saveHint');
      hint.textContent = msg;
      hint.style.color = '#ffb4b4';
      $$('#btnSave, #btnPack, #btnReset, #btnExportKey').forEach(function (b) { b.disabled = true; });
      $('kSite').textContent = '—';
      $('kSiteName').textContent = msg;
      return null;
    });
  }

  function loadPackages() {
    return LM.api('/api/ferry/packages?limit=20').then(function (d) {
      var items = Array.isArray(d) ? d : (d && (d.items || d.packages)) || [];
      renderPackages(items);
    }).catch(function (e) {
      if (e && e.auth) return;
      if (e.status === 404) {
        $('pkgRows').innerHTML = '<tr><td colspan="6"><div class="emptylist">服务端未提供包列表接口（/api/ferry/packages）。</div></td></tr>';
        return;
      }
      $('pkgRows').innerHTML = '<tr><td colspan="6"><div class="emptylist">包列表读取失败：' +
        LM.esc(e.message || '未知错误') + '</div></td></tr>';
    });
  }

  /* ---------------- 保存 ---------------- */
  function collect() {
    var interval = state.freq;
    var minute = parseInt($('fMinute').value, 10);
    var hour = parseInt($('fHour').value, 10);
    var dayMin = parseInt($('fDayMinute').value, 10);
    if (!isFinite(minute) || minute < 0 || minute > 59) { LM.toast('分钟需在 0–59 之间', 'bad'); return null; }
    if (interval === 'day' && (!isFinite(hour) || hour < 0 || hour > 23)) { LM.toast('小时需在 0–23 之间', 'bad'); return null; }
    if (interval === 'day' && (!isFinite(dayMin) || dayMin < 0 || dayMin > 59)) { LM.toast('分钟需在 0–59 之间', 'bad'); return null; }
    var retain = parseInt($('fRetain').value, 10);
    if (!isFinite(retain) || retain < 3 || retain > 365) { LM.toast('保留数量/天数需在 3–365 之间', 'bad'); return null; }
    var mb = parseInt($('fMaxMb').value, 10);
    if (!isFinite(mb) || mb < 1 || mb > 128) { LM.toast('包大小上限需在 1–128 MB 之间', 'bad'); return null; }
    return {
      site_name: $('fSiteName').value.trim(),
      pack_enabled: interval === 'off' ? 0 : 1,
      pack_interval: interval,
      pack_minute: interval === 'day' ? dayMin : minute,
      pack_hour: interval === 'day' ? hour : 2,
      retain_mode: state.retain,
      retain_packages: state.retain === 'count' ? retain : (state.conf ? state.conf.retain_packages : 30),
      retain_days: state.retain === 'days' ? retain : (state.conf ? state.conf.retain_days : 30),
      window: $('fWindow').value,
      include_top_procs: $('cTop5').checked ? 1 : 0,
      include_connections: $('cConns').checked ? 1 : 0,
      max_package_mb: mb
    };
  }

  function save() {
    if (!LM.isAdmin()) return LM.toast('只读账号不可修改配置', 'bad');
    var body = collect();
    if (!body) return;
    $('btnSave').disabled = true;
    LM.api('/api/ferry/config', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    }).then(function () {
      LM.toast('配置已保存：' + (body.pack_interval === 'off' ? '仅手动打包' :
        body.pack_interval === 'day' ? '每天 ' + LM.pad2(body.pack_hour) + ':' + LM.pad2(body.pack_minute) :
        '每小时第 ' + body.pack_minute + ' 分') + '；保留 ' +
        (body.retain_mode === 'count' ? body.retain_packages + ' 个包' : body.retain_days + ' 天'), 'ok');
      return loadConfig();
    }).catch(function (e) {
      if (e && e.auth) return;
      LM.toast('保存失败：' + (e.message || '未知错误'), 'bad');
    }).then(function () {
      $('btnSave').disabled = !LM.isAdmin();
    });
  }

  /* ---------------- 立即打包 ---------------- */
  function resetSteps() {
    $$('#packSteps .step').forEach(function (s, i) {
      s.className = 'step';
      s.querySelector('.sdot').textContent = String(i + 1);
      s.querySelector('.sx').textContent = '待执行';
    });
    var res = $('packResult');
    res.hidden = true;
    res.className = 'note-box';
    $('btnPackDone').disabled = true;
    $('btnPackCancel').disabled = false;
  }

  function markStep(i, status, note) {
    var s = $$('#packSteps .step')[i];
    if (!s) return;
    s.className = 'step ' + (status === 'done' ? 'done' : status === 'running' ? 'run' : status === 'failed' ? 'fail' : '');
    s.querySelector('.sdot').textContent = status === 'done' ? '✓' : status === 'failed' ? '!' : String(i + 1);
    if (note != null) s.querySelector('.sx').textContent = note;
  }

  function applyTask(t) {
    var steps = t.steps || t.detail || [];
    if (Array.isArray(steps) && steps.length) {
      steps.forEach(function (st, i) {
        var s = String(st.status || st.state || '').toLowerCase();
        var cls = (s === 'done' || s === 'success' || s === 'ok') ? 'done'
          : (s === 'running' || s === 'doing') ? 'running'
            : (s === 'failed' || s === 'error') ? 'failed' : 'pending';
        markStep(i, cls, st.duration_ms != null ? (st.duration_ms / 1000).toFixed(1) + 's' : (st.message || undefined));
      });
    } else if (t.progress != null && isFinite(t.progress)) {
      var doneN = Math.floor((Number(t.progress) / 100) * 4);
      for (var i = 0; i < 4; i++) markStep(i, i < doneN ? 'done' : (i === doneN ? 'running' : 'pending'));
    }
  }

  function finishPack(ok, t) {
    var res = $('packResult');
    res.hidden = false;
    if (ok) {
      var p = (t && (t.package || t.pkg)) || {};
      var name = p.file_name || p.name || (t && t.file_name) || '快照包';
      var seq = p.seq != null ? LM.pad4(p.seq) : (t && t.seq != null ? LM.pad4(t.seq) : '');
      res.className = 'note-box';
      res.innerHTML = '<b>打包成功</b> · ' + LM.esc(name) + (seq ? ' · 序号 ' + seq : '') +
        (p.size_bytes != null ? ' · ' + LM.fmtBytes(p.size_bytes) : '') +
        '<br>状态已置为“待摆渡”，请拷贝到内网后导入。';
      $('btnPackDone').disabled = false;
      $('btnPackCancel').disabled = true;
      LM.toast('新包已生成，等待人工摆渡', 'ok');
      loadConfig();
      loadPackages();
    } else {
      var code = (t && (t.error_code || t.code)) || '';
      res.className = 'note-box bad';
      res.innerHTML = '<b>打包失败' + (code ? '（' + LM.esc(code) + '）' : '') + '</b> · ' +
        LM.esc((t && (t.message || t.error_message)) || '服务端未返回详细原因，请查看任务日志。');
      $('btnPackDone').disabled = false;
      $('btnPackCancel').disabled = true;
      LM.toast('打包失败：' + ((t && (t.message || t.error_code)) || '未知错误'), 'bad');
    }
  }

  function pollTask() {
    if (!state.taskId) return;
    if (Date.now() - state.taskStart > 120000) {
      stopTaskPoll();
      var res = $('packResult');
      res.hidden = false;
      res.className = 'note-box warn';
      res.textContent = '打包任务超过 120 秒未返回结果，已停止轮询；请刷新包列表确认是否已生成。';
      $('btnPackDone').disabled = false;
      return;
    }
    LM.api('/api/ferry/pack/status?task_id=' + encodeURIComponent(state.taskId)).then(function (t) {
      t = t || {};
      applyTask(t);
      var s = String(t.status || t.state || '').toLowerCase();
      if (s === 'success' || s === 'done' || s === 'finished' || s === 'ok') {
        stopTaskPoll();
        $$('#packSteps .step').forEach(function (el, i) { markStep(i, 'done', '完成'); });
        finishPack(true, t);
      } else if (s === 'failed' || s === 'error') {
        stopTaskPoll();
        finishPack(false, t);
      } else {
        state.taskTimer = setTimeout(pollTask, 800);
      }
    }).catch(function (e) {
      if (e && e.auth) return;
      stopTaskPoll();
      var res = $('packResult');
      res.hidden = false;
      res.className = 'note-box bad';
      res.textContent = '打包状态查询失败：' + (e.message || '未知错误');
      $('btnPackDone').disabled = false;
    });
  }

  function stopTaskPoll() {
    if (state.taskTimer) { clearTimeout(state.taskTimer); state.taskTimer = 0; }
  }

  function openPack() {
    if (!LM.isAdmin()) return LM.toast('只读账号不可执行打包', 'bad');
    resetSteps();
    $('packSub').textContent = '站点 ' + ($('fSiteKey').value || '—') + ' · 使用已保存配置生成快照包；生成后写入 outbox，需人工拷贝到内网导入。';
    LM.openMask('packMask');
    state.busy = true;
    markStep(0, 'running', '提交中…');
    LM.api('/api/ferry/pack', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
      .then(function (d) {
        d = d || {};
        if (d.task_id) {
          state.taskId = d.task_id;
          state.taskStart = Date.now();
          markStep(0, 'done', '已提交');
          markStep(1, 'running', '执行中…');
          state.taskTimer = setTimeout(pollTask, 700);
        } else if (d.package || d.seq != null || d.file_name) {
          $$('#packSteps .step').forEach(function (el, i) { markStep(i, 'done'); });
          finishPack(true, d);
        } else {
          finishPack(true, d);
        }
      }).catch(function (e) {
        if (e && e.auth) return;
        markStep(0, 'failed', '失败');
        finishPack(false, { error_code: e.code, message: e.message });
      });
  }

  function exportKey() {
    var k = state.key || {};
    if (k.public_key) {
      var text = String(k.public_key);
      var fname = 'lmonitorserver-ferry-' + (k.key_id || 'public') + '.pub';
      LM.downloadText(fname, text.indexOf('BEGIN') >= 0 ? text : ('-----BEGIN PUBLIC KEY-----\n' + text + '\n-----END PUBLIC KEY-----\n'));
      LM.toast('公钥已导出，请带到内网“数据导入 → 公钥管理”导入', 'ok');
      return;
    }
    if (k.key_id) {
      LM.api('/api/ferry/public-keys').then(function (d) {
        var list = Array.isArray(d) ? d : (d && d.items) || [];
        var hit = list.filter(function (x) { return x.key_id === k.key_id; })[0];
        if (hit && hit.public_key) {
          LM.downloadText('lmonitorserver-ferry-' + k.key_id + '.pub', hit.public_key);
          LM.toast('公钥已导出', 'ok');
        } else {
          LM.toast('接口未返回公钥内容，请在服务端导出', 'bad');
        }
      }).catch(function (e) {
        if (e && e.auth) return;
        LM.toast('导出失败：' + (e.message || '接口不可用'), 'bad');
      });
    }
  }

  function bind() {
    $$('#segFreq button').forEach(function (b) { b.addEventListener('click', function () { setFreq(b.dataset.freq); }); });
    $$('#segRetain button').forEach(function (b) { b.addEventListener('click', function () { setRetain(b.dataset.retain); }); });
    $('fRetain').addEventListener('input', function () { setRetain(state.retain); });
    $('btnReset').addEventListener('click', function () {
      if (state.conf) { applyConfig(state.conf); LM.toast('已恢复为上次保存的配置'); }
      else LM.toast('尚未读取到配置', 'bad');
    });
    $('btnSave').addEventListener('click', save);
    $('btnPack').addEventListener('click', openPack);
    $('btnExportKey').addEventListener('click', exportKey);
    $$('[data-close-pack]').forEach(function (b) {
      b.addEventListener('click', function () {
        if (state.busy && !$('btnPackCancel').disabled) {
          stopTaskPoll();
          state.busy = false;
        }
        LM.closeMask('packMask');
      });
    });
    $('btnPackDone').addEventListener('click', function () { LM.closeMask('packMask'); state.busy = false; });
    LM.onResize(drawChart);
  }

  bind();
  setFreq('hour');
  setRetain('count');
  LM.initShell('pack').then(function () {
    if (!LM.isAdmin()) {
      // /api/ferry/config 与 /api/ferry/packages 都需要 admin：只读账号直接呈现无权限态
      $('saveHint').style.color = '#ffd9a3';
      $('saveHint').textContent = '只读账号无权限查看打包配置与包列表（相关接口需要管理员）。';
      $$('#btnSave, #btnPack, #btnReset, #btnExportKey').forEach(function (b) { b.disabled = true; });
      $('btnPack').hidden = true;
      $('kSite').textContent = '—';
      $('kSiteName').textContent = '无权限查看';
      $('pkgListHint').textContent = '只读账号无权限查看';
      $('pkgRows').innerHTML = '<tr><td colspan="6"><div class="emptylist">只读账号无权限查看包列表</div></td></tr>';
      return;
    }
    if (LM.site.mode !== 'external') {
      var hint = $('saveHint');
      hint.style.color = '#ffd9a3';
      hint.textContent = LM.site.mode === 'standalone'
        ? '当前为单机模式（site_mode=standalone），未启用跨隔离摆渡；配置与打包不可用。'
        : '当前为内网模式，打包配置仅在外网侧（site_mode=external）可用；本页仅展示导入记录。';
      $$('#btnSave, #btnPack, #btnReset').forEach(function (b) { b.disabled = true; });
      // 内网侧不存在"生成包"：隐藏立即打包按钮，列表语义改为"导入记录"
      $('btnPack').hidden = true;
      if (LM.site.mode === 'internal') {
        $('pkgListTitle').textContent = '最近导入的包';
        $('pkgListHint').textContent = '内网侧仅展示导入记录；打包请在外网侧操作';
      }
    }
    loadConfig().then(function () {
      // 配置读取会回填站点 KPI 与提示文案：非外网侧再落回明确语义
      if (LM.site.mode !== 'external') {
        $('saveHint').style.color = '#ffd9a3';
        $('saveHint').textContent = LM.site.mode === 'internal'
          ? '当前为内网模式，打包配置仅在外网侧（site_mode=external）可用；本页仅展示导入记录。'
          : '当前为单机模式（site_mode=standalone），未启用跨隔离摆渡；配置与打包不可用。';
      }
      if (LM.site.mode === 'internal') {
        $('kSite').textContent = '—';
        $('kSiteName').textContent = '内网侧不生成包';
      }
    });
    loadPackages();
    setInterval(loadPackages, 30000);
  });
})();
