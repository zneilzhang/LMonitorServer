/* LMonitorServer 帮助页（v1.1）。
 * 职责：渲染按服务器类型分组的下载入口与安装命令模板、提供复制（含 <PROBE_KEY> 提示）、退出登录。
 * 纯静态、无第三方依赖；下载链接直接指向 /install/* 公开白名单，文件缺失时只是 404，不影响本页。
 */
(function () {
  'use strict';

  var BASE = /^https?:$/.test(location.protocol) ? location.origin : 'https://<LMONITORSERVER_HOST>';

  /* 类型清单（与 architecture.md 4.6 / 10 / 11.3 对齐）：
   *   state: ready 已交付 / dev 开发中 / reg 仅登记
   *   files: 下载白名单，每类独立入口；tools 仅补充同目录下的探针主体文件 */
  var TYPES = [
    {
      key: 'windows', name: 'Windows', state: 'ready', stateLabel: '已交付',
      os: 'Windows 7 / 10 / 11 · Windows Server 2016 及以上',
      mode: '计划任务（开机自启，管理员权限）',
      files: [
        { href: '/install/windows.ps1', label: 'windows.ps1' },
        { href: '/install/probe-windows.ps1', label: 'probe-windows.ps1' }
      ],
      shell: 'PowerShell（管理员）',
      cmd: "& { $ErrorActionPreference='Stop'; " +
           'try {[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12} catch {}; ' +
           '[Net.ServicePointManager]::ServerCertificateValidationCallback=$null; ' +
           "if (-not ('LMonitorServerTrustAllCerts' -as [type])) { Add-Type -TypeDefinition 'using System.Net; using System.Security.Cryptography.X509Certificates; public class LMonitorServerTrustAllCerts : ICertificatePolicy { public bool CheckValidationResult(ServicePoint s, X509Certificate c, WebRequest r, int p) { return true; } }' }; " +
           '[Net.ServicePointManager]::CertificatePolicy = New-Object LMonitorServerTrustAllCerts; ' +
           'iwr -UseBasicParsing ' + BASE + '/install/windows.ps1 -OutFile "$env:TEMP\\lmonitorserver-install.ps1"; ' +
           'powershell -NoProfile -ExecutionPolicy Bypass -File "$env:TEMP\\lmonitorserver-install.ps1" -Server ' + BASE + ' -Key <PROBE_KEY> }',
      note: '需以「管理员身份」打开 PowerShell 后执行；命令已显式启用 TLS1.2，清除旧会话残留的证书脚本块回调，并用 .NET 证书策略忽略自签证书（避免 PowerShell 脚本块回调无线程运行空间报错），安装完成后注册计划任务 LMonitorServerProbe。'
    },
    {
      key: 'ubuntu', name: 'Ubuntu', state: 'ready', stateLabel: '已交付',
      os: 'Ubuntu 18.04 及以上（x86_64 / arm64）',
      mode: 'systemd（lmonitorserver-probe.service）',
      files: [
        { href: '/install/linux.sh', label: 'linux.sh' },
        { href: '/install/probe-linux.py', label: 'probe-linux.py' }
      ],
      shell: 'bash',
      cmd: 'curl -fsSk ' + BASE + '/install/linux.sh -o /tmp/lmonitorserver-probe.sh \\\n' +
           '  && sudo bash /tmp/lmonitorserver-probe.sh --server ' + BASE + ' --key <PROBE_KEY>',
      note: 'Linux 系通用安装脚本；安装后用 systemctl status lmonitorserver-probe 查看运行状态。'
    },
    {
      key: 'centos', name: 'CentOS', state: 'ready', stateLabel: '已交付',
      os: 'CentOS 7 / 8 及兼容发行版（RHEL 系）',
      mode: 'systemd（lmonitorserver-probe.service）',
      files: [
        { href: '/install/linux.sh', label: 'linux.sh' },
        { href: '/install/probe-linux.py', label: 'probe-linux.py' }
      ],
      shell: 'bash',
      cmd: 'curl -fsSk ' + BASE + '/install/linux.sh -o /tmp/lmonitorserver-probe.sh \\\n' +
           '  && sudo bash /tmp/lmonitorserver-probe.sh --server ' + BASE + ' --key <PROBE_KEY>',
      note: '与 OpenEuler / Ubuntu 共用 Linux 探针；CentOS 7 需保证 python3 可用（脚本会提示）。'
    },
    {
      key: 'openeuler', name: 'OpenEuler', state: 'ready', stateLabel: '已交付',
      os: 'openEuler 20.03 / 22.03 / 24.03（含 arm64）',
      mode: 'systemd（lmonitorserver-probe.service）',
      files: [
        { href: '/install/linux.sh', label: 'linux.sh' },
        { href: '/install/probe-linux.py', label: 'probe-linux.py' }
      ],
      shell: 'bash',
      cmd: 'curl -fsSk ' + BASE + '/install/linux.sh -o /tmp/lmonitorserver-probe.sh \\\n' +
           '  && sudo bash /tmp/lmonitorserver-probe.sh --server ' + BASE + ' --key <PROBE_KEY>',
      note: '与 Ubuntu / CentOS 共用 Linux 探针；采集来自 /proc、lscpu、/proc/net/dev、ps。'
    },
    {
      key: 'macos', name: 'macOS', state: 'ready', stateLabel: '已交付',
      os: 'macOS 12 及以上（Intel / Apple Silicon）',
      mode: 'launchd（system/com.lmonitorserver.probe）',
      files: [
        { href: '/install/macos.sh', label: 'macos.sh' },
        { href: '/install/probe-macos.py', label: 'probe-macos.py' }
      ],
      shell: 'bash',
      cmd: 'curl -fsSk ' + BASE + '/install/macos.sh -o /tmp/lmonitorserver-probe.sh \\\n' +
           '  && sudo bash /tmp/lmonitorserver-probe.sh --server ' + BASE + ' --key <PROBE_KEY>',
      note: '采集来自 sysctl、vm_stat、netstat、ps；首次运行可能需要在「系统设置 → 隐私与安全性」中放行。'
    },
    {
      key: 'android', name: 'Android', state: 'dev', stateLabel: '开发中',
      os: 'Android 手机 / 平板（本期未接入）',
      mode: '暂无（开发中）',
      files: [],
      shell: '',
      cmd: null,
      note: '开发中：本期可在服务器管理中登记该类型，但不提供探针与下载；看板显示「未接入探针」。'
    },
    {
      key: 'harmonyos', name: '鸿蒙', state: 'reg', stateLabel: '仅登记',
      os: 'HarmonyOS / OpenHarmony 设备（本期未接入）',
      mode: '暂无（仅登记）',
      files: [],
      shell: '',
      cmd: null,
      note: '仅登记：本期不采集任何指标，也不生成密钥与安装命令；看板显示「未接入探针」。'
    }
  ];

  function $(id) { return document.getElementById(id); }

  function mk(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  /* ---------- 类型卡片渲染 ---------- */
  function buildTypeCard(t) {
    var card = mk('article', 'tcard');
    card.setAttribute('data-type', t.key);

    var head = mk('div', 'tchead');
    head.appendChild(mk('span', 'tname', t.name));
    head.appendChild(mk('span', 'tstate ' + t.state, t.stateLabel));
    head.appendChild(mk('span', 'sp'));
    head.appendChild(mk('span', 'tmode', '安装方式：' + t.mode));
    card.appendChild(head);

    var osRow = mk('div', 'trow');
    osRow.appendChild(mk('span', 'k', '适用系统：'));
    osRow.appendChild(document.createTextNode(t.os));
    card.appendChild(osRow);

    var dlRow = mk('div', 'trow');
    dlRow.appendChild(mk('span', 'k', '下载：'));
    if (t.files.length) {
      t.files.forEach(function (f) {
        var a = mk('a', 'dl');
        a.href = f.href;
        a.target = '_blank';
        a.rel = 'noopener';
        a.title = '下载 ' + f.label + '（公开链接，无需登录）';
        a.appendChild(mk('span', 'ico', '↓'));
        a.appendChild(document.createTextNode(f.label));
        dlRow.appendChild(a);
      });
    } else {
      dlRow.appendChild(mk('span', 'nodl', '开发中，暂不提供探针文件与下载'));
    }
    card.appendChild(dlRow);

    if (t.cmd) {
      var box = mk('div', 'cmdbox');
      var chead = mk('div', 'cmdhead');
      var ttl = mk('span', null, '安装命令模板（' + t.shell + '，');
      var code = mk('code', 'mono', '<PROBE_KEY>');
      ttl.appendChild(code);
      ttl.appendChild(document.createTextNode(' 为占位符）'));
      chead.appendChild(ttl);
      chead.appendChild(mk('span', 'sp'));
      var btn = mk('button', 'copy', '复制');
      btn.type = 'button';
      chead.appendChild(btn);
      box.appendChild(chead);

      var pre = mk('pre', 'mono', t.cmd);
      box.appendChild(pre);

      var hint = mk('div', 'copyhint');
      hint.hidden = true;
      box.appendChild(hint);

      btn.addEventListener('click', function () { copyText(t.cmd, hint); });
      card.appendChild(box);
    }

    if (t.note) card.appendChild(mk('div', 'trow', t.note));
    return card;
  }

  function renderTypes() {
    var box = $('typeList');
    if (!box) return;
    box.textContent = '';
    TYPES.forEach(function (t) { box.appendChild(buildTypeCard(t)); });
  }

  /* ---------- 复制（clipboard + execCommand 降级） ---------- */
  function copyText(text, hintEl) {
    function done(ok) {
      if (!hintEl) return;
      hintEl.hidden = false;
      hintEl.className = 'copyhint' + (ok ? ' ok' : '');
      if (!ok) {
        hintEl.textContent = '复制失败：请手动选中命令后复制。';
        return;
      }
      hintEl.textContent = text.indexOf('<PROBE_KEY>') >= 0
        ? '已复制。请把 <PROBE_KEY> 替换为真实密钥：完整命令请在「服务器管理」新增/轮换密钥时复制，密钥只显示一次。'
        : '已复制到剪贴板。';
    }
    function fallback() {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', 'readonly');
      ta.style.position = 'fixed';
      ta.style.top = '-1000px';
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      done(ok);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { done(true); }, fallback);
    } else {
      fallback();
    }
  }

  /* ---------- 退出登录 ---------- */
  function doLogout() {
    var btn = $('btnLogout');
    if (btn) btn.disabled = true;
    function go() { location.replace('/login'); }
    if (typeof fetch !== 'function') { go(); return; }
    fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin' }).then(go, go);
  }

  /* ---------- 初始化 ---------- */
  function init() {
    renderTypes();
    var btn = $('btnLogout');
    if (btn) btn.addEventListener('click', doLogout);

    if (typeof fetch === 'function') {
      fetch('/api/auth/me', { credentials: 'same-origin' }).then(function (r) {
        return r.ok ? r.json() : null;
      }).then(function (d) {
        var who = $('who');
        if (who && d && d.username) who.textContent = d.username;
      }).catch(function () { /* 帮助页不依赖登录态展示 */ });
    }
  }

  init();
})();
