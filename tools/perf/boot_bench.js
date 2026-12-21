#!/usr/bin/env node
/* 首屏加载基准（性能专项）。
 *
 * 用 Chrome DevTools Protocol 直接驱动无头 Chrome（无第三方 npm 依赖，只用 Node 内置
 * WebSocket），在固定网络/CPU 条件下重复加载同一个页面，采集：
 *   - TTFB（navigation responseStart）
 *   - FCP（first-contentful-paint）
 *   - 首屏卡片可见时间（第一张 .scard 插入后连续两个 rAF 的时刻）
 *   - load（loadEventEnd）
 *   - 关键请求数（首屏卡片可见之前发出的网络请求数，含 HTML 文档本身）
 *   - 首屏字节数、控制台错误
 *
 * 每个样本用独立 target 且禁用 HTTP 缓存，保证是"冷首屏"。
 *
 * 用法：
 *   node tools/perf/boot_bench.js --url http://127.0.0.1:8400/ \
 *     --user admin --pass AdminPass123 --samples 15 \
 *     --throttle rtt40 --out /tmp/perf/boot-before.json --label final2
 *   可选：--shot out.png（在最后一个样本后另开一次干净加载截图，确定化注入）
 */
'use strict';

const { spawn } = require('child_process');
const fs = require('fs');
const http = require('http');
const os = require('os');
const path = require('path');

function defaultChrome() {
  if (process.env.CHROME) return process.env.CHROME;
  // 优先用真实 Chrome 二进制（部分环境的 /usr/local/bin/google-chrome 是桌面包装脚本，
  // 不接受 CDP 启动参数）；都不可用时再退回 PATH 里的 google-chrome。
  for (const p of ['/opt/google/chrome/chrome', '/usr/bin/google-chrome', '/usr/bin/chromium']) {
    if (fs.existsSync(p)) return p;
  }
  return 'google-chrome';
}

function parseArgs(argv) {
  const out = { samples: 15, throttle: 'none', user: 'admin', pass: 'AdminPass123',
                settle: 2000, timeout: 30000, chrome: defaultChrome() };
  for (let i = 2; i < argv.length; i += 2) {
    const key = argv[i].replace(/^--/, '');
    out[key] = argv[i + 1];
  }
  out.samples = Number(out.samples);
  out.settle = Number(out.settle);
  out.timeout = Number(out.timeout);
  return out;
}

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

function httpJson(port, pathname, method) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port, path: pathname, method: method || 'GET' },
      (res) => {
        let data = '';
        res.on('data', (c) => { data += c; });
        res.on('end', () => {
          try { resolve(JSON.parse(data || '{}')); } catch (e) { reject(e); }
        });
      });
    req.on('error', reject);
    req.end();
  });
}

/* 登录拿会话 Cookie（只做一次，之后注入每个样本的浏览器上下文） */
async function login(baseUrl, user, pass) {
  const res = await fetch(baseUrl.replace(/\/$/, '') + '/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Origin: baseUrl.replace(/\/$/, '') },
    body: JSON.stringify({ username: user, password: pass }),
  });
  if (!res.ok) throw new Error('login failed: ' + res.status + ' ' + (await res.text()));
  const cookies = res.headers.getSetCookie ? res.headers.getSetCookie() : [];
  const raw = cookies.find((c) => c.startsWith('lmonitorserver_session=')) || cookies[0] || '';
  const pair = raw.split(';')[0];
  if (!pair) throw new Error('no session cookie in login response');
  const idx = pair.indexOf('=');
  return { name: pair.slice(0, idx), value: pair.slice(idx + 1) };
}

class CDP {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.nextId = 1;
    this.pending = new Map();
    this.handlers = new Map();
    this.ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message || JSON.stringify(msg.error)));
        else resolve(msg.result || {});
        return;
      }
      if (msg.method) {
        const list = this.handlers.get(msg.method);
        if (list) list.forEach((fn) => { try { fn(msg.params || {}); } catch (e) { /* ignore */ } });
      }
    };
  }
  ready() {
    return new Promise((resolve, reject) => {
      this.ws.onopen = () => resolve();
      this.ws.onerror = (e) => reject(new Error('cdp socket error'));
    });
  }
  on(method, fn) {
    if (!this.handlers.has(method)) this.handlers.set(method, []);
    this.handlers.get(method).push(fn);
  }
  send(method, params) {
    const id = this.nextId++;
    const payload = JSON.stringify({ id, method, params: params || {} });
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(payload);
    });
  }
  close() { try { this.ws.close(); } catch (e) { /* ignore */ } }
}

/* 注入到每个新文档的最前面：采集 FCP 与首卡可见时间 */
const COLLECTOR = `(function () {
  var m = { fcp: null, lcp: null, card: null, cardInsert: null, errors: [] };
  window.__lmPerf = m;
  try {
    new PerformanceObserver(function (list) {
      list.getEntries().forEach(function (e) {
        if (e.name === 'first-contentful-paint' && m.fcp == null) m.fcp = e.startTime;
        if (e.name === 'largest-contentful-paint') m.lcp = e.startTime;
      });
    }).observe({ type: 'paint', buffered: true });
    new PerformanceObserver(function (list) {
      var es = list.getEntries();
      if (es.length) m.lcp = es[es.length - 1].startTime;
    }).observe({ type: 'largest-contentful-paint', buffered: true });
  } catch (e) {}
  var seen = false;
  function check() {
    if (seen) return;
    var card = document.querySelector('#cards .scard') || document.querySelector('.scard');
    if (!card) return;
    seen = true;
    m.cardInsert = performance.now();
    requestAnimationFrame(function () {
      requestAnimationFrame(function () { m.card = performance.now(); });
    });
  }
  try {
    new MutationObserver(check).observe(document, { childList: true, subtree: true, attributes: true });
  } catch (e) {}
  document.addEventListener('DOMContentLoaded', check);
  window.addEventListener('load', check);
  window.addEventListener('error', function (e) {
    m.errors.push('error: ' + (e.message || e.type));
  }, true);
})();`;

const THROTTLES = {
  none: null,
  // 办公/内网典型：40ms RTT + 10Mbps 下行；CPU 4x 降速模拟中低端终端
  rtt40: { latency: 40, downloadThroughput: 10 * 1024 * 1024 / 8, uploadThroughput: 5 * 1024 * 1024 / 8,
           cpu: 4 },
  // 办公内网但终端为正常性能：40ms RTT + 10Mbps，CPU 不降速（主口径）
  rtt40n: { latency: 40, downloadThroughput: 10 * 1024 * 1024 / 8,
            uploadThroughput: 5 * 1024 * 1024 / 8, cpu: 1 },
  // 弱网：150ms RTT + 1.5Mbps，验证收益在慢网下不被抹平
  slow3g: { latency: 150, downloadThroughput: 1.5 * 1024 * 1024 / 8, uploadThroughput: 750 * 1024 / 8,
            cpu: 4 },
};

async function openSession(ctx, opts) {
  const target = await httpJson(ctx.port, '/json/new?about:blank', 'PUT');
  const cdp = new CDP(target.webSocketDebuggerUrl);
  await cdp.ready();
  ctx.consoleErrors = [];
  ctx.failed = null;
  ctx.loaded = false;
  cdp.on('Network.loadingFailed', (p) => { ctx.failed = p.errorText || 'loadingFailed'; });
  cdp.on('Page.loadEventFired', () => { ctx.loaded = true; });
  cdp.on('Runtime.exceptionThrown', (p) => {
    const d = p.exceptionDetails || {};
    ctx.consoleErrors.push('exception: ' + ((d.exception && (d.exception.description || d.exception.value)) || d.text));
  });
  cdp.on('Runtime.consoleAPICalled', (p) => {
    if (p.type === 'error' || p.type === 'warning') {
      ctx.consoleErrors.push(p.type + ': ' + (p.args || []).map((a) => a.value || a.description || '').join(' '));
    }
  });
  cdp.on('Log.entryAdded', (p) => {
    const e = p.entry || {};
    if (e.level === 'error') ctx.consoleErrors.push('log: ' + (e.text || '') + ' ' + (e.url || ''));
  });

  await cdp.send('Page.enable');
  await cdp.send('Network.enable');
  await cdp.send('Runtime.enable');
  await cdp.send('Log.enable');
  await cdp.send('Page.bringToFront');
  // 无头模式下把页面当"可见前台"处理，否则 paint/timer 会被浏览器降频（FCP 缺失）
  try {
    await cdp.send('Emulation.setFocusEmulationEnabled', { enabled: true });
  } catch (e) { /* 旧版本 Chrome 无此命令 */ }
  await cdp.send('Network.setCacheDisabled', { cacheDisabled: true });
  await cdp.send('Network.setCookie', { name: ctx.cookie.name, value: ctx.cookie.value,
    domain: '127.0.0.1', path: '/' });
  const throttle = THROTTLES[opts.throttle];
  if (throttle) {
    await cdp.send('Network.emulateNetworkConditions', {
      offline: false, latency: throttle.latency,
      downloadThroughput: throttle.downloadThroughput,
      uploadThroughput: throttle.uploadThroughput, connectionType: 'wifi',
    });
    await cdp.send('Emulation.setCPUThrottlingRate', { rate: throttle.cpu });
  }
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: COLLECTOR });
  return { cdp, target };
}

async function sample(ctx, opts) {
  const cdp = ctx.cdp;
  ctx.consoleErrors = [];
  ctx.failed = null;
  ctx.loaded = false;
  try {
    // 先回空白页，确保每次采样都是完整冷启动（缓存已禁用）
    await cdp.send('Page.navigate', { url: 'about:blank' });
    await sleep(60);
    ctx.loaded = false;
    await cdp.send('Page.navigate', { url: opts.url });

    const started = Date.now();
    let perf = null;
    // 轮询时顺带从 paint 条目补齐 FCP（无头模式下 PerformanceObserver 偶发不派发 paint 回调）
    const PROBE = `(function () {
      var m = window.__lmPerf || null;
      if (!m) return null;
      if (m.fcp == null) {
        var paints = performance.getEntriesByType('paint') || [];
        for (var i = 0; i < paints.length; i++) {
          if (paints[i].name === 'first-contentful-paint') { m.fcp = paints[i].startTime; break; }
        }
      }
      return JSON.stringify(m);
    })()`;
    while (Date.now() - started < opts.timeout) {
      await sleep(25);
      const res = await cdp.send('Runtime.evaluate', { expression: PROBE, returnByValue: true });
      const value = res.result && res.result.value;
      if (value && value !== 'null') {
        const parsed = JSON.parse(value);
        if (ctx.loaded && (parsed.card != null || opts.waitcard === '0')) { perf = parsed; break; }
      }
    }
    if (!perf) {
      const res = await cdp.send('Runtime.evaluate', { expression: PROBE, returnByValue: true });
      perf = JSON.parse((res.result && res.result.value) || 'null') || {};
    }
    if (perf.fcp == null) {
      // 无头模式偶发不派发 paint 条目：强制合成一帧后再读（1x1 截图开销可忽略）
      try {
        await cdp.send('Page.captureScreenshot', { format: 'jpeg', quality: 1,
          clip: { x: 0, y: 0, width: 1, height: 1, scale: 1 } });
        await sleep(40);
        const res = await cdp.send('Runtime.evaluate', { expression: PROBE, returnByValue: true });
        perf = JSON.parse((res.result && res.result.value) || 'null') || perf;
      } catch (e) { /* 忽略：FCP 缺失时按 null 统计 */ }
    }
    const navRes = await cdp.send('Runtime.evaluate', {
      expression: `(function () {
        var n = performance.getEntriesByType('navigation')[0] || {};
        var res = performance.getEntriesByType('resource').map(function (e) {
          return { url: e.name, start: e.startTime, type: e.initiatorType,
                   bytes: e.transferSize || 0 };
        });
        return JSON.stringify({ timeOrigin: performance.timeOrigin,
          ttfb: n.responseStart, requestStart: n.requestStart, dom: n.domContentLoadedEventEnd,
          load: n.loadEventEnd, transfer: n.transferSize, encoded: n.encodedBodySize,
          decoded: n.decodedBodySize, readyState: document.readyState, resources: res });
      })()`,
      returnByValue: true,
    });
    const nav = JSON.parse(navRes.result.value);

    // 关键请求 = HTML 文档 + 首卡插入前就已发起（startTime 早于 cardInsert）的资源请求，
    // 用 Resource Timing（导航起点为 0）统计，避免 CDP 时间戳与 performance 时钟域不一致。
    const card = perf.cardInsert != null ? perf.cardInsert : perf.card;
    const resources = nav.resources || [];
    const criticalRes = resources.filter((r) => (card == null ? true : r.start <= card));
    const critical = [{
      type: 'document', url: opts.url.replace(/\/$/, '') + '/',
      start: 0, bytes: nav.transfer || 0,
    }].concat(criticalRes);
    const bytes = critical.reduce((sum, r) => sum + (r.bytes || 0), 0);
    return {
      ttfb: nav.ttfb,
      fcp: perf.fcp,
      card: perf.card,
      cardInsert: perf.cardInsert,
      load: nav.load,
      dom: nav.dom,
      criticalRequests: critical.length,
      criticalBytes: bytes,
      criticalUrls: critical.map((r) => r.type + ' +' + Math.round(r.start) + 'ms ' +
        r.url.replace(opts.url.replace(/\/$/, ''), '')),
      requests: resources.length + 1,
      resources: resources,
      htmlEncoded: nav.encoded,
      htmlDecoded: nav.decoded,
      consoleErrors: ctx.consoleErrors.concat(perf.errors || []),
      error: ctx.failed,
    };
  } finally {
    // 复用同一个 target：不关闭，保证页面始终是"前台可见"标签页（见 openSession）
  }
}

function median(values) {
  const list = values.filter((v) => typeof v === 'number' && !Number.isNaN(v)).sort((a, b) => a - b);
  if (!list.length) return null;
  const mid = Math.floor(list.length / 2);
  return list.length % 2 ? list[mid] : (list[mid - 1] + list[mid]) / 2;
}

function p90(values) {
  const list = values.filter((v) => typeof v === 'number' && !Number.isNaN(v)).sort((a, b) => a - b);
  if (!list.length) return null;
  return list[Math.min(list.length - 1, Math.ceil(list.length * 0.9) - 1)];
}

async function screenshot(ctx, opts) {
  if (!opts.shot) return null;
  const target = await httpJson(ctx.port, '/json/new?about:blank', 'PUT');
  const cdp = new CDP(target.webSocketDebuggerUrl);
  await cdp.ready();
  try {
    const throttle = THROTTLES[opts.throttle];
    await cdp.send('Page.enable');
    await cdp.send('Network.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Network.setCacheDisabled', { cacheDisabled: true });
    await cdp.send('Network.setCookie', { name: ctx.cookie.name, value: ctx.cookie.value,
      domain: '127.0.0.1', path: '/' });
    if (throttle) {
      await cdp.send('Network.emulateNetworkConditions', {
        offline: false, latency: throttle.latency,
        downloadThroughput: throttle.downloadThroughput,
        uploadThroughput: throttle.uploadThroughput, connectionType: 'wifi',
      });
      await cdp.send('Emulation.setCPUThrottlingRate', { rate: throttle.cpu });
    }
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: 1366, height: 768, deviceScaleFactor: 1, mobile: false,
    });
    // 确定化：冻结动效与心跳灯闪烁（两版注入完全相同，只影响"运动"层）。
    // 不断言固定时钟：相对时间文案按真实时钟计算，两版截图在同一分钟内完成即可逐像素对比。
    await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
      source: `(function () {
        var css = document.createElement('style');
        css.textContent = '*,*::before,*::after{animation:none!important;transition:none!important;' +
          'caret-color:transparent!important}.hb-dot{background:#5b6b82!important;box-shadow:none!important}';
        (document.head || document.documentElement).appendChild(css);
      })();`,
    });
    await cdp.send('Page.navigate', { url: opts.url });
    const started = Date.now();
    while (Date.now() - started < opts.timeout) {
      await sleep(50);
      const res = await cdp.send('Runtime.evaluate', {
        expression: `(function () {
          var m = window.__lmPerf;
          return JSON.stringify({ ready: document.readyState,
            card: m ? m.card : null });
        })()`, returnByValue: true,
      });
      const v = JSON.parse(res.result.value);
      if (v.ready === 'complete' && v.card != null) break;
    }
    await sleep(opts.settle);
    // 强制一次整页重排/重绘：两次运行的绘制历史不同（优化版首屏由服务端渲染、脚本后接管），
    // 复合成层的抗锯齿细节可能差一档；重新 layout 一次后两边都从"最终 DOM"重绘，像素才可比。
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: 1365, height: 768, deviceScaleFactor: 1, mobile: false,
    });
    await sleep(250);
    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: 1366, height: 768, deviceScaleFactor: 1, mobile: false,
    });
    await sleep(400);
    const shot = await cdp.send('Page.captureScreenshot', { format: 'png', fromSurface: true,
      clip: { x: 0, y: 0, width: 1366, height: 768, scale: 1 } });
    fs.writeFileSync(opts.shot, Buffer.from(shot.data, 'base64'));
    return opts.shot;
  } finally {
    cdp.close();
    try { await httpJson(ctx.port, '/json/close/' + target.id); } catch (e) { /* ignore */ }
  }
}

async function main() {
  const opts = parseArgs(process.argv);
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'lm-boot-'));
  const chrome = spawn(opts.chrome, [
    '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-dev-shm-usage',
    '--no-first-run', '--no-default-browser-check', '--disable-extensions',
    '--disable-background-networking', '--disable-sync', '--metrics-recording-only',
    '--disable-background-timer-throttling', '--disable-backgrounding-occluded-windows',
    '--disable-renderer-backgrounding', '--disable-ipc-flooding-protection',
    // 截图确定化：统一灰度抗锯齿/子像素定位与色彩配置，避免不同绘制时序导致的
    // LCD 子像素抗锯齿差异（只在边缘像素上体现，属渲染路径差异而非布局差异）
    '--disable-lcd-text', '--disable-font-subpixel-positioning', '--force-color-profile=srgb',
    '--window-size=1366,768', '--force-device-scale-factor=1', '--hide-scrollbars',
    '--remote-debugging-port=0', '--user-data-dir=' + profile, 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'] });
  chrome.stderr.on('data', () => {});
  const portFile = path.join(profile, 'DevToolsActivePort');
  for (let i = 0; i < 200; i++) {
    if (fs.existsSync(portFile)) {
      const lines = fs.readFileSync(portFile, 'utf8').split('\n');
      if (lines[0]) { opts.port = Number(lines[0]); break; }
    }
    await sleep(50);
  }
  if (!opts.port) throw new Error('chrome devtools port not found');
  const cookie = await login(opts.base || opts.url, opts.user, opts.pass);
  const ctx = { port: opts.port, cookie };

  const samples = [];
  let session = null;
  try {
    session = await openSession(ctx, opts);
    ctx.cdp = session.cdp;
    for (let i = 0; i < opts.samples; i++) {
      const s = await sample(ctx, opts);
      samples.push(s);
      process.stderr.write(`sample ${i + 1}/${opts.samples}: ttfb=${fmt(s.ttfb)} fcp=${fmt(s.fcp)} ` +
        `card=${fmt(s.card)} load=${fmt(s.load)} req=${s.criticalRequests}\n`);
    }
  } finally {
    if (session) {
      try { session.cdp.close(); } catch (e) { /* ignore */ }
      try { await httpJson(ctx.port, '/json/close/' + session.target.id); } catch (e) { /* ignore */ }
    }
  }
  let shotPath = null;
  if (opts.shot) shotPath = await screenshot(ctx, opts);

  const summary = {};
  for (const key of ['ttfb', 'fcp', 'card', 'cardInsert', 'load', 'criticalRequests',
                     'criticalBytes', 'htmlEncoded', 'requests']) {
    const values = samples.map((s) => s[key]);
    summary[key] = { median: median(values), p90: p90(values) };
  }
  const result = {
    label: opts.label || 'run',
    url: opts.url,
    throttle: opts.throttle,
    samples: opts.samples,
    summary,
    consoleErrors: samples.reduce((acc, s) => acc.concat(s.consoleErrors || []), []),
    criticalUrls: samples.length ? samples[0].criticalUrls : [],
    shot: shotPath,
    raw: samples,
  };
  if (opts.out) fs.writeFileSync(opts.out, JSON.stringify(result, null, 2));
  console.log(JSON.stringify({ label: result.label, throttle: result.throttle, summary,
    criticalUrls: result.criticalUrls, consoleErrors: result.consoleErrors.length }, null, 2));

  chrome.kill('SIGKILL');
  try { fs.rmSync(profile, { recursive: true, force: true }); } catch (e) { /* ignore */ }
}

function fmt(v) { return v == null ? '-' : Number(v).toFixed(1); }

main().catch((e) => { console.error(e && e.stack || e); process.exit(1); });
