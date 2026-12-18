/* LMonitorServer 错误日志采集框（v1.7）。
 * 在所有登录页面顶部（.bar 下方）自动注入折叠条，展开后可填写
 * 操作系统类型 / 执行阶段描述 / 错误信息，保存到服务器数据库并展示历史记录。
 * 纯原生 JS、无第三方依赖；仅登录用户可见可写（接口由后端 require_user 校验）。
 */
(function () {
  'use strict';

  if (document.getElementById('mselRoot')) return;
  var bar = document.querySelector('.bar');
  if (!bar) return;

  var API = '/api/error-logs';
  var STYLE_ID = 'msel-style';
  var OS_LIST = [
    { v: 'windows', l: 'Windows' },
    { v: 'openeuler', l: 'OpenEuler' },
    { v: 'ubuntu', l: 'Ubuntu' },
    { v: 'centos', l: 'CentOS' },
    { v: 'macos', l: 'macOS' },
    { v: 'other', l: '其他' }
  ];
  var OS_LABEL = {};
  OS_LIST.forEach(function (o) { OS_LABEL[o.v] = o.l; });

  function mk(tag, cls, text) {
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text != null) el.textContent = text;
    return el;
  }

  if (!document.getElementById(STYLE_ID)) {
    var style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = [
      '.msel-root,.msel-root *{box-sizing:border-box}',
      '.msel-root{flex:0 0 auto;position:relative;z-index:60;font-size:12.5px;color:#c4d3e7;font-family:-apple-system,"Segoe UI","PingFang SC","Noto Sans CJK SC",sans-serif}',
      '.msel-head{display:flex;align-items:center;gap:8px;padding:4px 16px;min-height:28px;background:rgba(255,123,123,.07);border-bottom:1px solid rgba(255,123,123,.22);cursor:pointer;user-select:none}',
      '.msel-head:hover{background:rgba(255,123,123,.12)}',
      '.msel-dot{width:8px;height:8px;border-radius:50%;background:#f0a35e;box-shadow:0 0 6px rgba(240,163,94,.6);flex:0 0 auto}',
      '.msel-title{font-weight:600;color:#ffd2a8;font-size:12.5px;white-space:nowrap}',
      '.msel-meta{color:#8fa6c4;font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '.msel-sp{flex:1}',
      '.msel-count{color:#8fa6c4;font-size:11.5px;white-space:nowrap}',
      '.msel-count b{color:#38dbe8;font-family:"SFMono-Regular",Menlo,Consolas,monospace}',
      '.msel-caret{color:#9db4d3;font-size:12px;transition:transform .15s}',
      '.msel-root.open .msel-caret{transform:rotate(180deg)}',
      '.msel-panel{position:absolute;top:100%;left:0;right:0;z-index:61;padding:12px 16px 14px;background:#0d1829;border-bottom:1px solid rgba(255,255,255,.14);box-shadow:0 18px 40px rgba(0,0,0,.55);max-height:min(86vh,720px);overflow:auto}',
      '.msel-panel[hidden]{display:none!important}',
      '.msel-row{display:flex;gap:12px;flex-wrap:wrap}',
      '.msel-fld{display:flex;flex-direction:column;gap:4px;margin-bottom:8px;min-width:0}',
      '.msel-fld>span{color:#8fa6c4;font-size:11.5px}',
      '.msel-os{flex:0 0 180px}',
      '.msel-stage{flex:1;min-width:200px}',
      '.msel-time-fld{flex:0 0 210px}',
      '.msel-root select,.msel-root input,.msel-root textarea{display:block;width:100%;margin:0;background:rgba(0,0,0,.3);color:#e6edf7;border:1px solid rgba(255,255,255,.16);border-radius:8px;padding:7px 10px;font-size:12.5px;font-family:inherit;outline:none}',
      '.msel-root input[readonly]{color:#9db4d3;background:rgba(0,0,0,.18);font-family:"SFMono-Regular",Menlo,Consolas,monospace}',
      '.msel-root select option{background:#0f1a2b}',
      '.msel-root textarea{resize:vertical;min-height:320px;font-family:"SFMono-Regular",Menlo,Consolas,monospace;line-height:1.5}',
      '.msel-root select:focus,.msel-root input:focus,.msel-root textarea:focus{border-color:#4f9cf9;box-shadow:0 0 0 3px rgba(79,156,249,.16)}',
      '.msel-acts{display:flex;align-items:center;gap:8px;flex-wrap:wrap}',
      '.msel-root button{width:auto;margin:0;padding:6px 14px;border-radius:8px;border:1px solid rgba(255,255,255,.16);background:rgba(255,255,255,.05);color:#c4d3e7;font-size:12.5px;font-weight:400;cursor:pointer;font-family:inherit;line-height:1.3}',
      '.msel-root button:hover:not(:disabled){color:#e6edf7;border-color:rgba(255,255,255,.32)}',
      '.msel-root button:disabled{opacity:.45;cursor:default}',
      '.msel-root button.msel-primary{background:linear-gradient(180deg,#4f9cf9,#2f7ee0);border-color:transparent;color:#fff;font-weight:600}',
      '.msel-root button.msel-danger{color:#ff9b9b;border-color:rgba(255,123,123,.35)}',
      '.msel-root button.msel-mini{padding:3px 9px;font-size:11.5px;border-radius:6px}',
      '.msel-tip{font-size:12px;color:#8fa6c4}',
      '.msel-tip.ok{color:#4be08b}',
      '.msel-tip.err{color:#ff8f8f}',
      '.msel-hist{margin-top:8px;border-top:1px solid rgba(255,255,255,.1);padding-top:8px}',
      '.msel-hhead{display:flex;align-items:center;gap:8px;color:#9db4d3;font-size:12px;margin-bottom:6px}',
      '.msel-hcount{color:#6f86a4;font-size:11.5px}',
      '.msel-list{display:flex;flex-direction:column;gap:8px;max-height:260px;overflow:auto}',
      '.msel-item{border:1px solid rgba(255,255,255,.1);border-radius:10px;background:rgba(255,255,255,.03);padding:8px 10px}',
      '.msel-ihead{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:5px}',
      '.msel-time{color:#6f86a4;font-size:11px;font-family:"SFMono-Regular",Menlo,Consolas,monospace}',
      '.msel-osbadge{color:#7fb6ff;background:rgba(79,156,249,.14);border:1px solid rgba(79,156,249,.3);border-radius:6px;padding:1px 6px;font-size:11px}',
      '.msel-stage-txt{color:#e6edf7;font-size:12px;font-weight:600;word-break:break-word}',
      '.msel-item pre{margin:5px 0 7px;padding:7px 8px;background:rgba(0,0,0,.3);border-radius:7px;color:#cbd7e8;font-size:11.5px;font-family:"SFMono-Regular",Menlo,Consolas,monospace;white-space:pre-wrap;word-break:break-word;max-height:92px;overflow:auto}',
      '.msel-iacts{display:flex;gap:6px;flex-wrap:wrap}',
      '.msel-empty{color:#6f86a4;font-size:12px;padding:8px 2px}',
      '@media (max-width:720px){.msel-meta{display:none}.msel-os{flex:1 1 100%}.msel-panel{padding:10px 12px}}'
    ].join('\n');
    document.head.appendChild(style);
  }

  /* ---------- 构建 DOM ---------- */
  var root = mk('div', 'msel-root');
  root.id = 'mselRoot';

  var head = mk('div', 'msel-head');
  head.id = 'mselHead';
  head.tabIndex = 0;
  head.setAttribute('role', 'button');
  head.setAttribute('aria-expanded', 'false');
  head.appendChild(mk('span', 'msel-dot'));
  head.appendChild(mk('span', 'msel-title', '错误日志采集'));
  head.appendChild(mk('span', 'msel-meta', '点击展开填写 · 保存至服务器并管理历史记录'));
  head.appendChild(mk('span', 'msel-sp'));
  var countWrap = mk('span', 'msel-count');
  countWrap.appendChild(document.createTextNode('已保存 '));
  var countEl = mk('b', null, '0');
  countEl.id = 'mselCount';
  countWrap.appendChild(countEl);
  countWrap.appendChild(document.createTextNode(' 条'));
  head.appendChild(countWrap);
  var caret = mk('span', 'msel-caret', '▾');
  head.appendChild(caret);

  var panel = mk('div', 'msel-panel');
  panel.id = 'mselPanel';
  panel.hidden = true;

  var row = mk('div', 'msel-row');
  var osFld = mk('div', 'msel-fld msel-os');
  osFld.appendChild(mk('span', null, '操作系统类型'));
  var osSel = mk('select');
  osSel.id = 'mselOs';
  var ph = mk('option', null, '请选择操作系统类型');
  ph.value = '';
  osSel.appendChild(ph);
  OS_LIST.forEach(function (o) {
    var opt = mk('option', null, o.l);
    opt.value = o.v;
    osSel.appendChild(opt);
  });
  osFld.appendChild(osSel);
  row.appendChild(osFld);

  var stageFld = mk('div', 'msel-fld msel-stage');
  stageFld.appendChild(mk('span', null, '执行阶段描述'));
  var stageIn = mk('input');
  stageIn.id = 'mselStage';
  stageIn.type = 'text';
  stageIn.maxLength = 300;
  stageIn.placeholder = '例如：Windows 安装命令执行 / 探针下载 / 探针上报';
  stageFld.appendChild(stageIn);
  row.appendChild(stageFld);

  var timeFld = mk('div', 'msel-fld msel-time-fld');
  timeFld.appendChild(mk('span', null, '错误时间（保存时自动记录）'));
  var timeIn = mk('input');
  timeIn.id = 'mselTime';
  timeIn.type = 'text';
  timeIn.readOnly = true;
  timeIn.value = fmtTime(Math.floor(Date.now() / 1000));
  timeFld.appendChild(timeIn);
  row.appendChild(timeFld);

  var msgFld = mk('div', 'msel-fld');
  msgFld.style.width = '100%';
  msgFld.appendChild(mk('span', null, '错误信息（支持 20000 字）'));
  var msgTa = mk('textarea');
  msgTa.id = 'mselMsg';
  msgTa.rows = 12;
  msgTa.maxLength = 20000;
  msgTa.placeholder = '手动粘贴或填写完整错误信息…';
  msgFld.appendChild(msgTa);

  var acts = mk('div', 'msel-acts');
  var saveBtn = mk('button', 'msel-primary', '保存');
  saveBtn.id = 'mselSave';
  saveBtn.type = 'button';
  var copyBtn = mk('button', null, '复制全部信息');
  copyBtn.id = 'mselCopy';
  copyBtn.type = 'button';
  var tip = mk('span', 'msel-tip');
  tip.id = 'mselTip';
  acts.appendChild(saveBtn);
  acts.appendChild(copyBtn);
  acts.appendChild(tip);

  var form = mk('div', 'msel-form');
  form.appendChild(row);
  form.appendChild(msgFld);
  form.appendChild(acts);

  var hist = mk('div', 'msel-hist');
  var hhead = mk('div', 'msel-hhead');
  hhead.appendChild(mk('span', null, '历史错误记录'));
  var hCount = mk('span', 'msel-hcount');
  hhead.appendChild(hCount);
  var listEl = mk('div', 'msel-list');
  listEl.id = 'mselList';
  hist.appendChild(hhead);
  hist.appendChild(listEl);

  panel.appendChild(form);
  panel.appendChild(hist);
  root.appendChild(head);
  root.appendChild(panel);
  bar.insertAdjacentElement('afterend', root);

  /* ---------- 辅助 ---------- */
  var tipTimer = null;
  function setTip(msg, cls) {
    tip.textContent = msg || '';
    tip.className = 'msel-tip' + (cls ? ' ' + cls : '');
    if (tipTimer) clearTimeout(tipTimer);
    if (msg) {
      tipTimer = setTimeout(function () {
        if (tip.textContent === msg) { tip.textContent = ''; tip.className = 'msel-tip'; }
      }, 3500);
    }
  }

  function pad2(n) { return n < 10 ? '0' + n : '' + n; }
  function fmtTime(ts) {
    var d = new Date((ts || 0) * 1000);
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function legacyCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    return ok;
  }

  function copyText(text, onDone) {
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(function () { onDone(true); }, function () {
        onDone(legacyCopy(text));
      });
    } else {
      onDone(legacyCopy(text));
    }
  }

  /* 复制内容 = 全部信息：错误时间 + 操作系统类型 + 执行阶段描述 + 错误信息 */
  function formatAll(rec) {
    return '错误时间：' + (rec.time || '') + '\n' +
      '操作系统类型：' + (rec.osLabel || '') + '\n' +
      '执行阶段描述：' + (rec.stage || '') + '\n' +
      '错误信息：\n' + (rec.message || '');
  }

  /* ---------- 状态与接口 ---------- */
  var state = { open: false, items: [], total: 0 };

  function loadLogs() {
    return fetch(API, { credentials: 'same-origin' }).then(function (r) {
      if (r.status === 401) {
        root.hidden = true;
        throw new Error('未登录');
      }
      if (!r.ok) throw new Error('历史记录加载失败');
      return r.json();
    }).then(function (d) {
      state.items = Array.isArray(d.items) ? d.items : [];
      state.total = typeof d.total === 'number' ? d.total : state.items.length;
      countEl.textContent = String(state.total);
      renderHistory();
    }).catch(function (e) {
      if (state.open && e.message !== '未登录') setTip(e.message || '历史记录加载失败', 'err');
    });
  }

  function renderHistory() {
    listEl.textContent = '';
    hCount.textContent = state.total ? '共 ' + state.total + ' 条' : '';
    if (!state.items.length) {
      listEl.appendChild(mk('div', 'msel-empty', '暂无已保存的错误日志'));
      return;
    }
    state.items.forEach(function (it) {
      var item = mk('div', 'msel-item');
      var ih = mk('div', 'msel-ihead');
      ih.appendChild(mk('span', 'msel-time', '错误时间：' + fmtTime(it.created_at)));
      ih.appendChild(mk('span', 'msel-osbadge', OS_LABEL[it.os_type] || it.os_type || '未知'));
      ih.appendChild(mk('span', 'msel-stage-txt', it.stage || ''));
      item.appendChild(ih);
      var pre = mk('pre', null, it.message || '');
      item.appendChild(pre);

      var iacts = mk('div', 'msel-iacts');
      var icopy = mk('button', 'msel-mini', '复制全部信息');
      icopy.type = 'button';
      icopy.addEventListener('click', function () {
        copyText(formatAll({
          time: fmtTime(it.created_at),
          osLabel: OS_LABEL[it.os_type] || it.os_type || '未知',
          stage: it.stage || '',
          message: it.message || ''
        }), function (ok) {
          if (ok) setTip('已复制全部信息', 'ok');
          else setTip('复制失败，请手动选中内容复制', 'err');
        });
      });
      var idel = mk('button', 'msel-mini msel-danger', '删除');
      idel.type = 'button';
      idel.addEventListener('click', function () {
        if (!window.confirm('确认删除这条错误日志？')) return;
        idel.disabled = true;
        fetch(API + '/' + encodeURIComponent(it.id), {
          method: 'DELETE', credentials: 'same-origin'
        }).then(function (r) {
          if (!r.ok) {
            return r.json().catch(function () { return {}; }).then(function (d) {
              throw new Error(d.detail || '删除失败');
            });
          }
          return r.json();
        }).then(function () {
          setTip('已删除', 'ok');
          return loadLogs();
        }).catch(function (e) {
          idel.disabled = false;
          setTip(e.message || '删除失败', 'err');
        });
      });
      iacts.appendChild(icopy);
      iacts.appendChild(idel);
      item.appendChild(iacts);
      listEl.appendChild(item);
    });
  }

  var clockTimer = null;
  function refreshTime() {
    timeIn.value = fmtTime(Math.floor(Date.now() / 1000));
  }

  function setOpen(v) {
    state.open = !!v;
    root.classList.toggle('open', state.open);
    panel.hidden = !state.open;
    head.setAttribute('aria-expanded', state.open ? 'true' : 'false');
    if (state.open) {
      setTip('', '');
      refreshTime();
      if (!clockTimer) {
        clockTimer = setInterval(function () { if (state.open) refreshTime(); }, 1000);
      }
      loadLogs();
    } else if (clockTimer) {
      clearInterval(clockTimer);
      clockTimer = null;
    }
  }

  head.addEventListener('click', function () { setOpen(!state.open); });
  head.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      setOpen(!state.open);
    }
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && state.open) setOpen(false);
  });

  saveBtn.addEventListener('click', function () {
    var osType = osSel.value;
    var stage = stageIn.value.trim();
    var msg = msgTa.value.trim();
    if (!osType) { setTip('请选择操作系统类型', 'err'); osSel.focus(); return; }
    if (!stage) { setTip('请填写执行阶段描述', 'err'); stageIn.focus(); return; }
    if (!msg) { setTip('请填写错误信息', 'err'); msgTa.focus(); return; }
    saveBtn.disabled = true;
    setTip('正在保存…', '');
    fetch(API, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ os_type: osType, stage: stage, message: msg })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error(d.detail || '保存失败');
        return d;
      });
    }).then(function () {
      saveBtn.disabled = false;
      stageIn.value = '';
      msgTa.value = '';
      setTip('已保存', 'ok');
      return loadLogs();
    }).catch(function (e) {
      saveBtn.disabled = false;
      setTip(e.message || '保存失败', 'err');
    });
  });

  copyBtn.addEventListener('click', function () {
    if (!msgTa.value.trim()) { setTip('请先填写错误信息', 'err'); msgTa.focus(); return; }
    refreshTime();
    copyText(formatAll({
      time: timeIn.value,
      osLabel: osSel.value ? (OS_LABEL[osSel.value] || osSel.value) : '（未选择）',
      stage: stageIn.value.trim(),
      message: msgTa.value
    }), function (ok) {
      if (ok) setTip('已复制全部信息', 'ok');
      else setTip('复制失败，请手动选中内容复制', 'err');
    });
  });

  // 初始拉取一次，折叠条显示已保存数量
  loadLogs();
})();
