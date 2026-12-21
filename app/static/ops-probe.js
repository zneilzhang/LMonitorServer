/* 探针安装 / 升级 / 卸载页（v2.0 一期）。
 * 真实接口：GET /api/servers、GET /api/servers/{id}/credential、GET /api/ops/probe/versions、
 *          POST /api/ops/probe/precheck、POST /api/ops/probe/tasks、GET /api/ops/probe/tasks/{id}、
 *          POST /api/ops/probe/tasks/{id}/cancel、GET /api/ops/probe/winrm-guide。
 * 仅管理本侧服务器；任何失败都展示服务端返回的原因，不伪造成功或日志。
 */
(function () {
  'use strict';
  var $ = LM.$, $$ = LM.$$;

  var state = {
    servers: [], selected: {}, precheck: {}, target: '', versions: [],
    task: null, taskTimer: 0, action: '', guideId: null, pollBusy: false, recent: [],
    // 只读账号调用 admin 接口会得到 403：这里显式记录，界面渲染"无权限"而不是 0/未知
    versionsForbidden: false, credForbidden: false
  };

  var ACTION_LABEL = { install: '安装探针', upgrade: '升级探针', uninstall: '卸载探针' };
  var ACTION_TITLE = { install: '安装探针', upgrade: '升级探针', uninstall: '卸载探针' };
  var TASK_STATUS = {
    pending: ['等待', 'mute'], queued: ['排队', 'mute'], running: ['执行中', 'info'],
    success: ['成功', 'success'], done: ['成功', 'success'], failed: ['失败', 'fail'],
    error: ['失败', 'fail'], canceled: ['已取消', 'warn'], cancelled: ['已取消', 'warn']
  };

  function isWindows(s) { return s.type === 'windows'; }
  function transport(s) { return isWindows(s) ? 'WinRM' : 'SSH'; }
  function unsupported(s) { return s.type === 'android' || s.type === 'harmonyos'; }
  function serverById(id) {
    for (var i = 0; i < state.servers.length; i++) if (state.servers[i].id === id) return state.servers[i];
    return null;
  }
  function curVersion(s) { return s.probe_version || ''; }

  function rowState(s) {
    if (unsupported(s)) return 'unsupported';
    if (s.cred && s.cred.configured === false) return 'nocred';
    var pc = state.precheck[s.id];
    if (pc && pc.ok === false) return 'prefail';
    if (!curVersion(s)) return 'unknown';
    if (state.target && curVersion(s) !== state.target) return 'upgrade';
    return 'ready';
  }

  function stateBadge(st) {
    if (st === 'nocred') return '<span class="badge mute">无凭据</span>';
    if (st === 'prefail') return '<span class="badge fail">未通过</span>';
    if (st === 'upgrade') return '<span class="badge info">可升级</span>';
    if (st === 'unsupported') return '<span class="badge mute">不支持</span>';
    if (st === 'unknown') return '<span class="badge warn">版本未知</span>';
    return '<span class="badge success">最新</span>';
  }

  function credBadge(s) {
    if (unsupported(s)) return '<span class="badge mute">—</span>';
    if (s.cred && s.cred.forbidden) {
      return '<span class="badge warn" title="只读账号无权查看凭据状态（GET /api/servers/{id}/credential 需要 admin）">无权限</span>';
    }
    if (!s.cred || s.cred.configured == null) return '<span class="badge mute" title="凭据状态接口不可用">未知</span>';
    if (!s.cred.configured) return '<span class="badge fail">未配置</span>';
    var who = s.cred.username ? LM.esc(s.cred.username) : '';
    return '<span class="badge success"' + (who ? ' title="' + who + '"' : '') + '>已配置</span>';
  }

  function preBadge(s) {
    var pc = state.precheck[s.id];
    if (!pc) return '<span class="badge mute">未检查</span>';
    if (pc.ok) return '<span class="badge success">通过</span>';
    return '<span class="badge fail" title="' + LM.esc(pc.message || '预检查未通过') + '">失败</span>';
  }

  function renderTable() {
    var plat = $('fPlat').value;
    var st = $('fState').value;
    var rows = state.servers.filter(function (s) {
      if (plat && String(s.type) !== plat) return false;
      if (st && rowState(s) !== st) return false;
      return true;
    });
    var tb = $('probeRows');
    if (!rows.length) {
      tb.innerHTML = '<tr><td colspan="9"><div class="emptylist">没有匹配的服务器</div></td></tr>';
    } else {
      tb.innerHTML = rows.map(function (s) {
        var disabled = unsupported(s) || (s.cred && s.cred.configured === false);
        var reason = unsupported(s) ? 'Android/鸿蒙本期不采集，不支持远程探针管理'
          : (s.cred && s.cred.configured === false ? '未配置凭据，无法远程下发' : '');
        var checked = state.selected[s.id] ? ' checked' : '';
        var cur = curVersion(s) || '—';
        var conn = transport(s);
        var targetCell = state.versionsForbidden
          ? '<span class="faint" title="只读账号无权查看目标版本（GET /api/ops/probe/versions 需要 admin）">无权限</span>'
          : LM.esc(state.target || '—');
        return '<tr' + (disabled ? ' class="dim"' : '') + ' data-id="' + s.id + '">' +
          '<td><input type="checkbox" data-pick="' + s.id + '"' + checked + (disabled ? ' disabled' : '') +
            (reason ? ' title="' + LM.esc(reason) + '"' : '') + '></td>' +
          '<td class="nm"><div class="cellflex"><span class="trunc" title="' + LM.esc(s.name || '') + '">' +
            LM.esc(s.name || '—') + '</span></div><span class="sub mono">' + LM.esc(s.ip || '') + '</span></td>' +
          '<td>' + LM.esc(platLabel(s.type)) + '</td>' +
          '<td class="mono">' + LM.esc(cur) + '</td>' +
          '<td class="mono">' + targetCell + '</td>' +
          '<td>' + conn + '</td>' +
          '<td>' + credBadge(s) + '</td>' +
          '<td>' + preBadge(s) + '</td>' +
          '<td><div class="cellflex">' +
            '<button class="btn mini ghost" data-pre="' + s.id + '" type="button"' + (disabled ? ' disabled' : '') + '>预检查</button>' +
            (isWindows(s) ? '<button class="btn mini ghost" data-winrm="' + s.id + '" type="button"' + (unsupported(s) ? ' disabled' : '') + '>WinRM</button>' : '') +
          '</div></td></tr>';
      }).join('');
      $$('#probeRows tr[data-id]').forEach(function (tr) {
        tr.addEventListener('click', function (e) {
          if (e.target.tagName === 'INPUT' || e.target.tagName === 'BUTTON') return;
          var cb = tr.querySelector('input[data-pick]');
          if (cb && !cb.disabled) { cb.checked = !cb.checked; onPick(cb); }
        });
      });
      $$('#probeRows input[data-pick]').forEach(function (cb) {
        cb.addEventListener('change', function () { onPick(cb); });
      });
      $$('#probeRows [data-pre]').forEach(function (b) {
        b.addEventListener('click', function () { precheck([Number(b.dataset.pre)]); });
      });
      $$('#probeRows [data-winrm]').forEach(function (b) {
        b.addEventListener('click', function () { openWinrm(Number(b.dataset.winrm)); });
      });
    }
    updateSelection();
    updateKpis();
  }

  function platLabel(t) {
    return ({ ubuntu: 'Ubuntu', openeuler: 'OpenEuler', centos: 'CentOS', macos: 'macOS',
      windows: 'Windows', android: 'Android', harmonyos: '鸿蒙' })[t] || (t || '—');
  }

  function onPick(cb) {
    var id = Number(cb.dataset.pick);
    if (cb.checked) state.selected[id] = true; else delete state.selected[id];
    updateSelection();
    var tr = cb.closest('tr');
    if (tr) tr.classList.toggle('sel', cb.checked);
  }

  function selectedIds() {
    return Object.keys(state.selected).map(Number).filter(function (id) {
      var s = serverById(id);
      return s && !unsupported(s);
    });
  }

  function updateSelection() {
    var ids = selectedIds();
    $('selCount').textContent = String(ids.length);
    var admin = LM.isAdmin();
    var noCred = ids.filter(function (id) {
      var s = serverById(id);
      return s && s.cred && s.cred.configured === false;
    });
    $('btnPrecheck').disabled = !ids.length || !admin;
    $('btnInstall').disabled = !ids.length || !admin;
    $('btnUpgrade').disabled = !ids.length || !admin || !state.target;
    $('btnUninstall').disabled = !ids.length || !admin;
    if (!admin) {
      $('listHint').textContent = '只读账号：可查看状态与任务，不能执行变更';
    } else if (noCred.length) {
      $('listHint').textContent = '已选 ' + noCred.length + ' 台未配置凭据，需先在服务器管理配置';
    } else {
      $('listHint').textContent = 'SSH / PowerShell Remoting · 并发 ' + ($('tmConcurrency') ? $('tmConcurrency').value : 3);
    }
    var all = $$('#probeRows input[data-pick]:not(:disabled)');
    var checked = all.filter(function (c) { return c.checked; });
    $('chkAll').checked = all.length > 0 && checked.length === all.length;
    $('chkAll').indeterminate = checked.length > 0 && checked.length < all.length;
  }

  function updateKpis() {
    var total = state.servers.length;
    var installed = state.servers.filter(function (s) { return !!curVersion(s); }).length;
    var upgradable = state.servers.filter(function (s) { return rowState(s) === 'upgrade'; }).length;
    var noCred = state.servers.filter(function (s) { return s.cred && s.cred.configured === false; }).length;
    var preFail = Object.keys(state.precheck).filter(function (k) { return state.precheck[k].ok === false; }).length;
    $('kTotal').textContent = String(total);
    $('kInstalled').textContent = String(installed);
    $('kInstalledSub').textContent = state.versionsForbidden
      ? (total ? ('共 ' + total + ' 台 · 目标版本无权限查看') : '无服务器')
      : (total ? ('共 ' + total + ' 台 · 版本未知 ' + (total - installed)) : '无服务器');
    $('kUpgradable').textContent = state.versionsForbidden ? '—' : String(upgradable);
    $('kTarget').textContent = state.versionsForbidden ? '无权限查看目标版本' : ('目标 ' + (state.target || '未获取'));
    $('kNoCred').textContent = state.credForbidden ? '—' : String(noCred);
    if ($('kNoCredSub')) {
      $('kNoCredSub').textContent = state.credForbidden ? '只读账号无权限查看' : '无法远程下发';
    }
    $('kPreFail').textContent = String(preFail);
    if (state.task) {
      var s = TASK_STATUS[String(state.task.status || '').toLowerCase()] || [state.task.status || '—'];
      $('kTask').textContent = s[0];
      $('kTaskSub').textContent = state.task.progress != null ? ('进度 ' + Math.round(state.task.progress) + '%') : (state.task.id ? ('任务 ' + state.task.id) : '—');
    } else {
      $('kTask').textContent = '空闲';
      $('kTaskSub').textContent = '最近 20 个任务可查';
    }
  }

  /* ---------------- 数据加载 ---------------- */
  function loadServers() {
    return LM.api('/api/servers?page_size=200').then(function (d) {
      var items = Array.isArray(d) ? d : (d && d.items) || [];
      state.servers = items.map(function (s) {
        return {
          id: s.id, name: s.name, ip: s.ip, type: s.type, status: s.status,
          probe_version: s.probe_version || (s.probe && s.probe.version) || '',
          cred: null
        };
      });
      var plats = {};
      state.servers.forEach(function (s) { if (s.type) plats[s.type] = 1; });
      var sel = $('fPlat');
      Object.keys(plats).forEach(function (p) {
        if (!$$('#fPlat option').some(function (o) { return o.value === p; })) {
          var o = document.createElement('option');
          o.value = p; o.textContent = platLabel(p);
          sel.appendChild(o);
        }
      });
      renderTable();
      return loadCredentials();
    }).catch(function (e) {
      if (e && e.auth) return;
      $('probeRows').innerHTML = '<tr><td colspan="9"><div class="emptylist">服务器列表读取失败：' +
        LM.esc(e.message || '未知错误') + '</div></td></tr>';
    });
  }

  function loadCredentials() {
    if (!LM.isAdmin()) {
      // 只读账号无权调用凭据接口：明确标记"无权限"，而不是把未知当成 0/未知
      state.credForbidden = true;
      state.servers.forEach(function (s) { s.cred = { configured: null, forbidden: true }; });
      renderTable();
      return Promise.resolve();
    }
    var jobs = state.servers.map(function (s) {
      return LM.api('/api/servers/' + s.id + '/credential').then(function (c) {
        s.cred = c || { configured: null };
      }).catch(function (e) {
        if (e && e.auth) return;
        if (e.status === 403) state.credForbidden = true;
        s.cred = { configured: null, forbidden: e.status === 403, error: e.status };
      });
    });
    return Promise.all(jobs).then(function () {
      renderTable();
    });
  }

  function loadVersions() {
    if (!LM.isAdmin()) {
      state.versionsForbidden = true;
      state.target = '';
      renderTable();
      return Promise.resolve();
    }
    return LM.api('/api/ops/probe/versions').then(function (d) {
      d = d || {};
      var list = d.versions || d.items || [];
      if (!Array.isArray(list)) list = [];
      state.versions = list;
      state.target = d.target_version || d.latest || d.current ||
        (list[0] && (list[0].version || list[0].tag)) || '';
      $('kTarget').textContent = '目标 ' + (state.target || '未获取');
      $('tmVersion').textContent = state.target || '—';
      renderTable();
    }).catch(function (e) {
      if (e && e.auth) return;
      state.target = '';
      if (e.status === 403) {
        state.versionsForbidden = true;
        $('kTarget').textContent = '无权限查看目标版本';
      } else {
        $('kTarget').textContent = e.status === 404 ? '版本接口未启用' : '目标版本读取失败';
      }
      renderTable();
    });
  }

  /* 最近任务（后端可选接口；不可用时安静降级，不影响当前任务面板） */
  function loadRecent() {
    return LM.api('/api/ops/probe/tasks?limit=10').then(function (d) {
      var items = Array.isArray(d) ? d : ((d && (d.items || d.tasks)) || []);
      state.recent = items.slice(0, 10);
      if (!state.task) renderRecent();
    }).catch(function (e) {
      if (e && e.auth) return;
      state.recent = [];
    });
  }

  function renderRecent() {
    var host = $('taskServers');
    if (!host || state.task || !state.recent.length) return;
    host.innerHTML = '<div class="faint" style="font-size:8.8px;padding:0 2px 3px">最近任务（点击查看逐台结果）</div>' +
      state.recent.map(function (t) {
        var id = t.task_id || t.id;
        var st = String(t.status || '').toLowerCase();
        var map = TASK_STATUS[st] || [t.status || '—', 'mute'];
        var counts = (t.success_count != null || t.failed_count != null)
          ? ('成功 ' + (t.success_count || 0) + ' · 失败 ' + (t.failed_count || 0))
          : (t.total != null ? ('共 ' + t.total + ' 台') : '');
        return '<div class="row" data-recent="' + LM.esc(String(id)) + '" style="padding:4px 7px;border-radius:7px;cursor:pointer;' +
          'border:1px solid rgba(255,255,255,.07);background:rgba(255,255,255,.025)">' +
          '<span class="badge ' + map[1] + '">' + LM.esc(map[0]) + '</span>' +
          '<span style="font-size:10.2px">' + LM.esc(ACTION_TITLE[t.action] || t.action || '探针任务') + '</span>' +
          '<span class="faint mono" style="font-size:8.6px">' + LM.esc(id || '') + '</span>' +
          '<span class="sp"></span>' +
          '<span class="faint" style="font-size:8.6px">' + LM.esc(counts) + '</span>' +
          '<span class="faint mono" style="font-size:8.4px">' + LM.esc(t.created_at ? LM.fmtShort(t.created_at) : '') + '</span></div>';
      }).join('');
  }

  function openRecent(id) {
    if (!id) return;
    stopPoll();
    state.task = { id: id, status: '', items: [], progress: null };
    $('taskServers').innerHTML = '<div class="emptylist">正在读取任务 ' + LM.esc(id) + '…</div>';
    pollTask();
  }

  /* ---------------- 预检查 ---------------- */
  function precheck(ids, action) {
    if (!LM.isAdmin()) return Promise.reject(new Error('只读账号不可执行预检查'));
    ids = ids && ids.length ? ids : selectedIds();
    if (!ids.length) return Promise.reject(new Error('请先勾选服务器'));
    var act = action || state.action || 'upgrade';
    ids.forEach(function (id) {
      var tr = document.querySelector('#probeRows tr[data-id="' + id + '"]');
      if (tr) {
        var cell = tr.children[7];
        if (cell) cell.innerHTML = '<span class="badge info">检查中</span>';
      }
    });
    return LM.api('/api/ops/probe/precheck', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ server_ids: ids, action: act })
    }).then(function (d) {
      var results = Array.isArray(d) ? d : ((d && (d.results || d.items)) || []);
      results.forEach(function (r) {
        var sid = r.server_id != null ? Number(r.server_id) : Number(r.id);
        if (!isFinite(sid)) return;
        state.precheck[sid] = {
          ok: r.ok === true || r.passed === true || String(r.status).toLowerCase() === 'ok' || r.result === 'success',
          message: r.message || r.error_message || (r.error_code ? r.error_code : ''),
          checks: r.checks || [],
          error_code: r.error_code || ''
        };
      });
      renderTable();
      return results;
    }).catch(function (e) {
      if (e && e.auth) return [];
      LM.toast('预检查失败：' + (e.message || '接口不可用'), 'bad');
      ids.forEach(function (id) { delete state.precheck[id]; });
      renderTable();
      throw e;
    });
  }

  /* ---------------- 任务 ---------------- */
  function promptAction(action) {
    if (!LM.isAdmin()) return LM.toast('只读账号不可执行探针任务', 'bad');
    var ids = selectedIds();
    if (!ids.length) return LM.toast('请先勾选服务器', 'bad');
    var badCred = ids.filter(function (id) {
      var s = serverById(id);
      return s && s.cred && s.cred.configured === false;
    });
    if (badCred.length) return LM.toast('有 ' + badCred.length + ' 台未配置凭据，无法下发', 'bad');
    if (action === 'upgrade' && !state.target) return LM.toast('未获取到目标探针版本，无法升级', 'bad');
    state.action = action;
    var list = ids.map(function (id) { var s = serverById(id); return s ? s.name : id; });
    $('tmTargets').textContent = list.join('、');
    $('tmVersion').textContent = action === 'uninstall' ? '—' : (state.target || '—');
    var ssh = ids.filter(function (id) { var s = serverById(id); return s && !isWindows(s); }).length;
    var win = ids.length - ssh;
    $('tmTransport').textContent = (ssh ? 'SSH ×' + ssh : '') + (ssh && win ? ' · ' : '') + (win ? 'WinRM ×' + win : '');
    $('tmTitle').textContent = ACTION_TITLE[action];
    $('tmSub').textContent = '将对已选 ' + ids.length + ' 台服务器执行远程下发；先预检查，再逐台执行，失败项不自动重试。';
    $('tmWarn').innerHTML = action === 'uninstall'
      ? '卸载会停止并禁用服务/计划任务、删除探针文件，但保留服务器登记与历史数据；<b>卸载后该服务器将变为离线</b>。任务日志会脱敏。'
      : '远程下发复用已存凭据；密钥通过 0600 临时文件传递，不进入命令行参数；任务日志会脱敏。';
    LM.openMask('taskMask');
  }

  function startTaskFromModal() {
    var ids = selectedIds();
    if (!ids.length) return LM.toast('请先勾选服务器', 'bad');
    var conc = parseInt($('tmConcurrency').value, 10);
    if (!isFinite(conc) || conc < 1 || conc > 10) return LM.toast('并发需在 1–10 之间', 'bad');
    $('btnTaskStart').disabled = true;
    $('btnTaskStart').textContent = '预检查中…';
    precheck(ids, state.action).then(function (results) {
      var failed = ids.filter(function (id) {
        var pc = state.precheck[id];
        return pc && pc.ok === false;
      });
      if (failed.length) {
        $('btnTaskStart').disabled = false;
        $('btnTaskStart').textContent = '开始执行';
        LM.closeMask('taskMask');
        var names = failed.map(function (id) { var s = serverById(id); return s ? s.name : id; });
        LM.toast('预检查未通过 ' + failed.length + ' 台：' + names.join('、') + '，请查看失败原因', 'bad');
        var firstFail = failed[0];
        var s = serverById(firstFail);
        if (s && isWindows(s)) openWinrm(firstFail);
        return;
      }
      $('btnTaskStart').textContent = '创建任务中…';
      var body = { action: state.action, server_ids: ids, concurrency: conc };
      if (state.action !== 'uninstall' && state.target) body.version = state.target;
      return LM.api('/api/ops/probe/tasks', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
      }).then(function (d) {
        LM.closeMask('taskMask');
        var task = d && (d.task || d);
        if (!task || !task.task_id && !task.id) {
          LM.toast('任务已提交，但接口未返回任务号，无法跟踪进度', 'bad');
          return;
        }
        state.task = { id: task.task_id || task.id, status: task.status || 'running', items: task.items || [], progress: task.progress };
        renderTask();
        pollTask();
        LM.toast('任务已创建：' + (ACTION_LABEL[state.action] || state.action), 'ok');
      }).catch(function (e) {
        if (e && e.auth) return;
        LM.toast('创建任务失败：' + (e.message || '未知错误'), 'bad');
      }).then(function () {
        $('btnTaskStart').disabled = false;
        $('btnTaskStart').textContent = '开始执行';
      });
    }).catch(function (e) {
      $('btnTaskStart').disabled = false;
      $('btnTaskStart').textContent = '开始执行';
      if (e && e.auth) return;
    });
  }

  function stopPoll() {
    if (state.taskTimer) { clearTimeout(state.taskTimer); state.taskTimer = 0; }
  }

  function pollTask() {
    var t = state.task;
    if (!t || !t.id) return;
    stopPoll();
    LM.api('/api/ops/probe/tasks/' + encodeURIComponent(t.id)).then(function (d) {
      var task = (d && d.task) || d || {};
      state.task = {
        id: t.id, status: task.status || t.status,
        progress: task.progress != null ? Number(task.progress) : t.progress,
        items: task.items || task.servers || t.items || [],
        logs: task.logs || task.log || t.logs,
        message: task.message || '',
        error_code: task.error_code || '',
        action: task.action || t.action,
        total: task.total, completed: task.completed
      };
      renderTask();
      var s = String(state.task.status || '').toLowerCase();
      if (s === 'running' || s === 'queued' || s === 'pending' || s === '') {
        state.taskTimer = setTimeout(pollTask, 1200);
      } else {
        loadServers();
        loadRecent();
      }
    }).catch(function (e) {
      if (e && e.auth) return;
      renderTask('任务进度查询失败：' + (e.message || '未知错误'));
      if (e.status === 404 || e.status === 403) { stopPoll(); return; }
      state.taskTimer = setTimeout(pollTask, 3000);
    });
  }

  function renderTask(extraErr) {
    var t = state.task;
    var host = $('taskServers');
    if (!t) return;
    var st = String(t.status || '').toLowerCase();
    $('taskTitle').textContent = '任务 ' + (t.id || '') + ' · ' + (ACTION_TITLE[t.action] || '探针任务') + (st ? '' : '');
    var items = t.items || [];
    var total = t.total != null ? Number(t.total) : (items.length || selectedIds().length);
    var doneN = t.completed != null ? Number(t.completed)
      : items.filter(function (x) { return ['success', 'done', 'failed', 'error', 'canceled', 'cancelled'].indexOf(String(x.status).toLowerCase()) >= 0; }).length;
    var pct = t.progress != null && isFinite(t.progress) ? Math.max(0, Math.min(100, Number(t.progress)))
      : (total ? Math.round(doneN / total * 100) : 0);
    $('taskHint').textContent = (TASK_STATUS[st] ? TASK_STATUS[st][0] : (t.status || '进行中')) +
      (total ? ' · ' + doneN + '/' + total : '');
    $('taskBar').style.width = pct + '%';
    $('taskPct').textContent = pct + '%';
    $('kTask').textContent = TASK_STATUS[st] ? TASK_STATUS[st][0] : (t.status || '—');
    $('kTaskSub').textContent = '进度 ' + pct + '%';
    $('btnCancel').hidden = !(st === 'running' || st === 'queued' || st === 'pending');
    $('btnCancel').disabled = !LM.isAdmin();
    var fails = items.filter(function (x) {
      return ['failed', 'error'].indexOf(String(x.status).toLowerCase()) >= 0 && x.server_id != null;
    });
    $('btnRetry').hidden = !fails.length || st === 'running' || st === 'queued' || st === 'pending';
    $('btnRetry').disabled = !LM.isAdmin();

    if (!items.length) {
      host.innerHTML = '<div class="emptylist">任务已创建，正在等待逐台结果…</div>';
    } else {
      host.innerHTML = items.map(function (it) {
        var status = String(it.status || '').toLowerCase();
        var map = TASK_STATUS[status] || [it.status || '等待', 'mute'];
        var bg = map[1] === 'success' ? 'background:rgba(61,220,132,.06);border:1px solid rgba(61,220,132,.16)'
          : map[1] === 'fail' ? 'background:rgba(255,123,123,.06);border:1px solid rgba(255,123,123,.2)'
            : 'background:rgba(255,255,255,.03);border:1px solid rgba(255,255,255,.08)';
        var dot = map[1] === 'success' ? 'online' : map[1] === 'fail' ? 'offline' : map[1] === 'info' ? 'snapshot' : 'idle';
        var tail = it.error_code ? it.error_code
          : (it.step ? it.step : (it.duration_ms != null ? (it.duration_ms / 1000).toFixed(1) + 's' : ''));
        return '<div class="row" style="padding:4px 7px;border-radius:7px;' + bg + '">' +
          '<i class="dot ' + dot + '"></i>' +
          '<span style="font-size:10.5px">' + LM.esc(it.server_name || it.name || ('#' + (it.server_id || it.id))) + '</span>' +
          '<span class="sp"></span><span class="badge ' + map[1] + '">' + LM.esc(map[0]) + '</span>' +
          '<span class="faint mono" style="font-size:8.8px" title="' + LM.esc(it.message || '') + '">' + LM.esc(tail) + '</span></div>';
      }).join('');
    }

    var err = $('taskError');
    var fail = items.filter(function (x) {
      return ['failed', 'error'].indexOf(String(x.status).toLowerCase()) >= 0;
    })[0];
    if (extraErr) {
      err.hidden = false; err.textContent = extraErr;
    } else if (fail) {
      err.hidden = false;
      err.innerHTML = LM.esc(fail.server_name || fail.name || fail.server_id) + '：<b>' +
        LM.esc(fail.error_message || fail.message || '执行失败') + '</b>' +
        (fail.error_code ? '（' + LM.esc(fail.error_code) + '）' : '') +
        '。已停止该台后续步骤，可修正后重新勾选该台重试。';
    } else {
      err.hidden = true;
    }

    var log = t.logs;
    var logBox = $('taskLog');
    if (Array.isArray(log) && log.length) {
      logBox.innerHTML = log.map(function (l) {
        var text = typeof l === 'string' ? l : (l.message || l.text || '');
        var lv = (l && l.level) || '';
        var cls = lv === 'error' ? 'warn' : lv === 'success' ? 'ok' : '';
        return '<div' + (cls ? ' class="' + cls + '"' : '') + '>' + LM.esc(text) + '</div>';
      }).join('');
    } else if (typeof log === 'string' && log) {
      logBox.textContent = log;
    } else if (items.length) {
      logBox.innerHTML = '<div class="faint">服务端未返回任务日志；失败原因见上方逐台结果。</div>';
    }
    updateKpis();
  }

  function cancelTask() {
    var t = state.task;
    if (!t || !t.id) return;
    if (!LM.isAdmin()) return LM.toast('只读账号不可取消任务', 'bad');
    if (!window.confirm('取消任务 ' + t.id + '？已开始的单台不会强制中断，但不再派发新目标。')) return;
    LM.api('/api/ops/probe/tasks/' + encodeURIComponent(t.id) + '/cancel', { method: 'POST' })
      .then(function () { LM.toast('已请求取消任务（尽力而为）', 'ok'); pollTask(); })
      .catch(function (e) {
        if (e && e.auth) return;
        LM.toast('取消失败：' + (e.message || '未知错误'), 'bad');
      });
  }

  function retryFailed() {
    var t = state.task;
    if (!t) return;
    if (!LM.isAdmin()) return LM.toast('只读账号不可执行探针任务', 'bad');
    var ids = (t.items || []).filter(function (x) {
      return ['failed', 'error'].indexOf(String(x.status).toLowerCase()) >= 0 && x.server_id != null;
    }).map(function (x) { return Number(x.server_id); });
    if (!ids.length) return LM.toast('当前任务没有可重试的失败项', 'bad');
    state.selected = {};
    var usable = 0;
    ids.forEach(function (id) {
      var s = serverById(id);
      if (!s || unsupported(s)) return;
      if (s.cred && s.cred.configured === false) return;
      state.selected[id] = true;
      usable++;
    });
    renderTable();
    if (!usable) return LM.toast('失败项均未配置凭据，请先在服务器管理中配置', 'bad');
    LM.toast('已选中 ' + usable + ' 台失败项，请确认后重新执行', 'ok');
    promptAction(t.action || state.action || 'install');
  }

  /* ---------------- WinRM 引导 ---------------- */
  function defaultWinrmCmds(ip) {
    var target = ip || '<目标IP>';
    return [
      '# 1) 启用 WinRM 与防火墙规则',
      'Enable-PSRemoting -Force',
      '',
      '# 2) 工作组环境：把监控服务器加入受信任主机（域环境不需要）',
      'Set-Item WSMan:\\localhost\\Client\\TrustedHosts -Value "<LMonitorServer-IP>" -Force',
      '',
      '# 3) 如确需 Basic（仅限受控内网，建议配合 HTTPS/来源 IP 限制）',
      'winrm set winrm/config/service/auth \'@{Basic="true"}\'',
      '',
      '# 4) 验证',
      'Test-WSMan -ComputerName ' + target
    ].join('\n');
  }

  function openWinrm(id) {
    var s = serverById(id);
    if (!s) return;
    state.guideId = id;
    $('winrmTitle').textContent = 'WinRM 引导 · ' + (s.name || s.ip);
    $('winrmHint').textContent = '检测中…';
    $('winrmHint').className = 'hint';
    $('winrmDesc').textContent = '目标机未开启 WinRM 时一键操作必然失败。请在目标 Windows 以管理员 PowerShell 执行：';
    LM.api('/api/ops/probe/winrm-guide/verify?server_id=' + encodeURIComponent(id), {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
    }).then(function (d) {
      d = d || {};
      var cmds = d.commands || d.commands_text || d.command || d.guide;
      if (Array.isArray(cmds)) cmds = cmds.join('\n');
      $('winrmCmd').textContent = cmds || defaultWinrmCmds(s.ip);
      var ok = d.reachable === true || d.ok === true || String(d.status).toLowerCase() === 'ready';
      $('winrmHint').textContent = ok ? 'WinRM 就绪' : (d.message || d.error_message || '未就绪');
      $('winrmHint').className = 'hint ' + (ok ? '' : 'bad');
      $('btnWinrmCopy').disabled = false;
      $('btnWinrmRetest').disabled = !LM.isAdmin();
    }).catch(function (e) {
      if (e && e.auth) return;
      $('winrmCmd').textContent = defaultWinrmCmds(s.ip);
      $('winrmHint').textContent = e.status === 404 ? '引导接口未启用 · 显示通用命令' : ('检测失败：' + (e.message || '未知错误'));
      $('winrmHint').className = 'hint bad';
      $('btnWinrmCopy').disabled = false;
      $('btnWinrmRetest').disabled = !LM.isAdmin();
    });
  }

  /* ---------------- 绑定 ---------------- */
  function bind() {
    $('fPlat').addEventListener('change', renderTable);
    $('fState').addEventListener('change', renderTable);
    $('chkAll').addEventListener('change', function () {
      var on = this.checked;
      $$('#probeRows input[data-pick]:not(:disabled)').forEach(function (cb) {
        cb.checked = on;
        var id = Number(cb.dataset.pick);
        if (on) state.selected[id] = true; else delete state.selected[id];
        var tr = cb.closest('tr');
        if (tr) tr.classList.toggle('sel', on);
      });
      updateSelection();
    });
    $('btnPrecheck').addEventListener('click', function () {
      var ids = selectedIds();
      if (!ids.length) return LM.toast('请先勾选服务器', 'bad');
      precheck(ids).then(function (results) {
        var failed = ids.filter(function (id) { return state.precheck[id] && state.precheck[id].ok === false; }).length;
        LM.toast(failed ? ('预检查完成：' + failed + ' 台未通过') : ('预检查通过 ' + results.length + ' 台'), failed ? 'bad' : 'ok');
        var first = ids.filter(function (id) { return state.precheck[id] && state.precheck[id].ok === false; })[0];
        var s = first && serverById(first);
        if (s && isWindows(s)) openWinrm(first);
      }).catch(function () { /* 已提示 */ });
    });
    $('btnInstall').addEventListener('click', function () { promptAction('install'); });
    $('btnUpgrade').addEventListener('click', function () { promptAction('upgrade'); });
    $('btnUninstall').addEventListener('click', function () { promptAction('uninstall'); });
    $('btnTaskStart').addEventListener('click', startTaskFromModal);
    $('btnCancel').addEventListener('click', cancelTask);
    $('btnRetry').addEventListener('click', retryFailed);
    $('taskServers').addEventListener('click', function (e) {
      var el = e.target.closest ? e.target.closest('[data-recent]') : null;
      if (el) openRecent(el.dataset.recent);
    });
    $$('[data-close-task]').forEach(function (b) {
      b.addEventListener('click', function () { LM.closeMask('taskMask'); });
    });
    $('btnWinrmCopy').addEventListener('click', function () {
      var text = $('winrmCmd').textContent || '';
      if (text) LM.copy(text, 'WinRM 开启命令已复制');
    });
    $('btnWinrmRetest').addEventListener('click', function () {
      if (state.guideId == null) return;
      openWinrm(state.guideId);
    });
  }

  bind();
  LM.initShell('probe').then(function () {
    loadVersions();
    loadServers();
    loadRecent();
    if (!LM.isAdmin()) {
      $('listHint').textContent = '只读账号：可查看状态，不能执行变更';
    }
  });
})();
