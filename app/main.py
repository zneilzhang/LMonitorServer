"""LMonitorServer 应用入口：会话守卫、页面路由、健康检查。"""
import asyncio
import gzip
import hashlib
import html
import json
import mimetypes
import os
import threading
import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.datastructures import MutableHeaders
from starlette.middleware.gzip import GZipMiddleware

from .auth import current_user, is_admin
from .auth import me_payload
from .auth import router as auth_router
from .audit import router as audit_router
from .credentials import router as credentials_router
from .db import init_db
from .error_logs import router as error_logs_router
from .external import external_live_payload
from .external import router as external_router
from .ferry import router as ferry_router
from .history import router as history_router
from .ingest import router as ingest_router
from .jobs import router as jobs_router
from .jobs import start_jobs, stop_jobs
from .live import live_payload
from .live import router as live_router
from .ops_ssh import router as ops_router
from .overview import router as overview_router
from . import probe_ops
from .probe_ops import router as probe_router
from .servers import router as servers_router

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

APP_VERSION = "2.1.0"
# 冻结版本日期（当前时间，Asia/Shanghai）；与 packaging/VERSION_DATE 保持一致
VERSION_DATE = "2026-12-22 00:42:01 +0800"

PUBLIC_PATHS = {"/login", "/favicon.ico", "/api/health", "/api/auth/login", "/api/ingest"}
PAGES = {
    "/": "index.html",
    "/login": "login.html",
    "/servers": "servers.html",
    "/history": "history.html",
    "/help": "help.html",
    "/overview": "overview.html",
    # v2.0 新增页面（前端并行开发，文件不存在时返回 404 JSON，不影响其它路由）
    "/ferry/pack": "ferry-pack.html",
    "/ferry/import": "ferry-import.html",
    "/ops/probe": "ops-probe.html",
    "/ops/audit": "ops-audit.html",
}

# HTML 页面缓存策略：页面本身仍是 no-cache（保证升级后立即拿到新页面），
# 静态资源在 /assets 下按「是否带 ?v= 版本号」区分长缓存/短缓存（见 StaticAssets）。
NO_CACHE = {"Cache-Control": "no-cache"}

GZIP_MIN_BYTES = 512

# brotli 为可选加速：离线仓库的 wheels 里没有 brotli，运行环境若自带该模块则自动启用，
# 否则只下发 gzip（不新增依赖、不影响功能）。
try:  # pragma: no cover - 取决于运行环境是否装了 brotli
    import brotli as _brotli
except ImportError:  # pragma: no cover
    _brotli = None

# 首屏内联占位符（index.html 中保留原样也能正常工作：没有替换就走常规请求/外链样式）
BOOT_MARKER = b"<!--__LM_BOOT__-->"
CARDS_MARKER = b"<!--__LM_CARDS__-->"
INLINE_CSS_MARKER = b"<!--__LM_INLINE_CSS__-->"
# 首屏内联关键 CSS 的资源顺序（与 index.html 里原 <link> 顺序一致，保证层叠顺序不变）
INLINE_CSS_FILES = ("app.css", "v2.css")

# 服务端首屏卡片渲染：与 dashboard.js 的 cardRefs/updateCard 保持同一份 DOM 结构与文案，
# 这样卡片在 HTML 解析完成时就可绘制（无需等脚本下载执行），dashboard.js 到位后接管同一批节点。
TYPE_LABELS = {"openeuler": "OpenEuler", "ubuntu": "Ubuntu", "centos": "CentOS",
               "macos": "macOS", "windows": "Windows", "android": "Android",
               "harmonyos": "鸿蒙"}
STATUS_LABELS = {"online": "在线", "offline": "离线", "no_key": "密钥未配置",
                 "not_instrumented": "未接入探针"}
STATUS_COLORS = {"online": "#4be08b", "offline": "#ff8f8f", "no_key": "#9fb0c9",
                 "not_instrumented": "#9fb0c9"}
DOT_HINTS = {"offline": "离线：超过 15 秒未上报",
             "no_key": "密钥未配置：请在「服务器管理」新增服务器或轮换密钥",
             "not_instrumented": "未接入探针：该类型本期仅登记，暂不采集"}
DOT_DEFAULT_S = 5


def _rel_time(ts, now):
    if not ts:
        return "从未上报"
    diff = max(0, int(now) - int(ts))
    if diff < 60:
        return "%d 秒前" % diff
    if diff < 3600:
        return "%d 分钟前" % (diff // 60)
    if diff < 86400:
        return "%d 小时前" % (diff // 3600)
    return "%d 天前" % (diff // 86400)


def _card_html(srv, now):
    """单张服务器卡片（与 dashboard.js cardRefs+updateCard 的输出逐字对齐）。"""
    def esc(value):
        return html.escape(str(value), quote=True)

    name = srv.get("name") or "—"
    ip = srv.get("ip") or "—"
    status = srv.get("status") or ""
    stripe = STATUS_COLORS.get(status, "#9fb0c9")
    badge_cls = "badge " + status if status in STATUS_LABELS else "badge"
    badge_txt = STATUS_LABELS.get(status, status or "未知")
    typ = TYPE_LABELS.get(srv.get("type"), srv.get("type") or "—")
    dot_cls = "hb-dot on-g"
    if status == "online":
        hb_cls = "hbtxt on"
        hb_txt = ("心跳正常 · 约每 %d 秒" % DOT_DEFAULT_S) if srv.get("metrics") else "心跳正常 · 等待数据"
        dot_hint = "心跳正常：实测上报间隔约 %d 秒，指示灯按该间隔交替绿/白" % DOT_DEFAULT_S
    else:
        dot_cls = "hb-dot off"
        hb_cls = "hbtxt"
        dot_hint = DOT_HINTS.get(status, "状态未知")
        if status == "offline":
            if srv.get("last_seen"):
                rel = _rel_time(srv.get("last_seen"), now)
                hb_txt = "最近心跳 %s · 已超阈值" % rel
                dot_hint += "（最后上报 %s）" % rel
            else:
                hb_txt = "无心跳 · 从未上报"
        elif status == "no_key":
            hb_txt = "密钥未配置 · 不产生心跳"
        elif status == "not_instrumented":
            hb_txt = "未接入探针"
        else:
            hb_txt = status or "状态未知"
    return (
        '<div class="scard" data-sid="%d" title="%s（%s）">'
        '<i class="ststripe" style="background:%s"></i>'
        '<div class="top"><span class="nm">%s</span><span class="%s">%s</span></div>'
        '<div class="r2"><span class="ip mono">%s</span><span class="typb">%s</span></div>'
        '<div class="r3"><span class="%s" title="%s"></span>'
        '<span class="%s">%s</span></div>'
        '</div>'
    ) % (int(srv.get("id") or 0), esc(name), esc(ip), stripe, esc(name), badge_cls,
         esc(badge_txt), esc(ip), esc(typ), dot_cls, esc(dot_hint), hb_cls, esc(hb_txt))


def _cards_html(live):
    """首屏内网卡片列表（只输出卡片；空态占位 #intEmpty 仍由模板保留，脚本接管后按需显隐）。"""
    servers = (live or {}).get("servers") or []
    now = (live or {}).get("ts") or int(time.time())
    return "".join(_card_html(srv, now) for srv in servers)


def _content_type(file_name):
    ctype, _ = mimetypes.guess_type(file_name)
    if not ctype:
        return "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json",
                                              "image/svg+xml"):
        return ctype + "; charset=utf-8"
    return ctype


# 静态资源缓存：路径 -> (mtime/size 戳, {body, gzip, br, etag, type})
_asset_cache = {}
_asset_lock = threading.Lock()


def _asset_entry(file_name):
    """读盘并缓存静态资源本体与预压缩副本；文件升级（mtime/size 变化）后自动失效。"""
    path = os.path.join(STATIC_DIR, file_name)
    try:
        stat = os.stat(path)
    except OSError:
        return None
    stamp = (stat.st_mtime_ns, stat.st_size)
    with _asset_lock:
        cached = _asset_cache.get(file_name)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    try:
        with open(path, "rb") as fh:
            body = fh.read()
    except OSError:
        return None
    compressible = len(body) >= GZIP_MIN_BYTES
    entry = {
        "body": body,
        "gzip": gzip.compress(body, 5) if compressible else None,
        "br": (_brotli.compress(body, quality=5)
               if compressible and _brotli is not None else None),
        "etag": '"%s"' % hashlib.sha256(body).hexdigest()[:32],
        "type": _content_type(file_name),
    }
    with _asset_lock:
        _asset_cache[file_name] = (stamp, entry)
    return entry


def _inline_css():
    """把首屏外链 CSS 打成一个内联 <style>（顺序与原 <link> 一致）。"""
    chunks = []
    for name in INLINE_CSS_FILES:
        entry = _asset_entry(name)
        if entry is not None:
            chunks.append(entry["body"].decode("utf-8"))
    return "<style data-inline=\"critical\">\n%s\n</style>" % "\n".join(chunks)


# 页面模板缓存：file_name -> (mtime/size 戳, 页面条目)
_page_cache = {}
_page_lock = threading.Lock()


def _page_asset(file_name):
    """页面条目或 None；mtime/size 变化即重读。

    index.html 额外做一次"关键 CSS 内联"预处理（只在文件变更时做一次），并把
    模板按首屏数据占位符切成 head/tail 两段、各自预压缩：请求时只需压缩动态的
    __BOOT__ 数据，再按 gzip 多成员流直接拼接下发（免掉每次压缩 ~96KB 页面）。
    """
    path = os.path.join(STATIC_DIR, file_name)
    try:
        stat = os.stat(path)
    except OSError:
        return None
    stamp = (stat.st_mtime_ns, stat.st_size)
    with _page_lock:
        cached = _page_cache.get(file_name)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    with open(path, "rb") as fh:
        body = fh.read()
    if file_name == "index.html" and INLINE_CSS_MARKER in body:
        body = body.replace(INLINE_CSS_MARKER, _inline_css().encode("utf-8"))
    etag = 'W/"%s"' % hashlib.sha256(body).hexdigest()[:32]
    if file_name == "index.html" and BOOT_MARKER in body:
        item = {"kind": "boot", "etag": etag, "body": body}
    else:
        item = {"kind": "whole", "etag": etag, "body": body,
                "gzip": gzip.compress(body, 4) if len(body) >= GZIP_MIN_BYTES else None}
    with _page_lock:
        _page_cache[file_name] = (stamp, item)
    return item


def _render_page(request, file_name, boot=None):
    """渲染页面；boot 非空时把首屏数据内联进 HTML（省掉首屏的 /api/live 等请求）。"""
    item = _page_asset(file_name)
    if item is None:
        return JSONResponse({"error": "page_not_deployed",
                             "detail": "页面 %s 尚未部署" % file_name}, status_code=404)
    headers = dict(NO_CACHE)
    wants_gzip = "gzip" in (request.headers.get("accept-encoding") or "").lower()

    if item["kind"] == "boot" and boot is not None:
        # 内联 JSON：把 "</" 转义，避免提前闭合 <script>
        payload = json.dumps(boot, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).replace("</", "<\\/")
        script = ("<script>window.__BOOT__=%s;</script>" % payload).encode("utf-8")
        body = item["body"].replace(BOOT_MARKER, script)
        if CARDS_MARKER in body:
            body = body.replace(CARDS_MARKER, _cards_html(boot.get("/api/live")).encode("utf-8"))
        etag = 'W/"%s-%s"' % (item["etag"][3:-1][:16], hashlib.sha256(script).hexdigest()[:16])
        headers["ETag"] = etag
        headers["Vary"] = "Accept-Encoding"
        if_none_match = request.headers.get("if-none-match") or ""
        if if_none_match:
            tags = {tag.strip() for tag in if_none_match.split(",")}
            if etag in tags or etag[2:] in tags or "*" in tags:
                return Response(status_code=304, headers=headers)
        if wants_gzip:
            # 单成员 gzip：实测 Chrome 不支持多成员 gzip（只解第一段，页面会缺尾部），
            # 因此每次请求整体压缩一次（~110KB → ~21KB，level 4 约 1.1ms）。
            headers["Content-Encoding"] = "gzip"
            return Response(content=gzip.compress(body, 4), media_type="text/html; charset=utf-8",
                            headers=headers)
        return Response(content=body, media_type="text/html; charset=utf-8", headers=headers)

    etag, body, gz = item["etag"], item["body"], item.get("gzip")
    headers["ETag"] = etag
    if gz is not None:
        headers["Vary"] = "Accept-Encoding"
    if_none_match = request.headers.get("if-none-match") or ""
    if if_none_match:
        tags = {tag.strip() for tag in if_none_match.split(",")}
        if etag in tags or etag[2:] in tags or "*" in tags:
            return Response(status_code=304, headers=headers)
    if gz is not None and wants_gzip:
        headers["Content-Encoding"] = "gzip"
        return Response(content=gz, media_type="text/html; charset=utf-8", headers=headers)
    return Response(content=body, media_type="text/html; charset=utf-8", headers=headers)


class StaticAssets:
    """静态资源服务（替代 StaticFiles）：内存驻留 + 预压缩 + 长缓存。

    - 首次读盘后常驻内存，按 mtime/size 失效，升级文件立即生效；
    - 预生成 gzip（运行环境有 brotli 时再预生成 br），按 Accept-Encoding 直接下发；
    - 带 ?v= 版本号 → `public, max-age=31536000, immutable`；不带版本号 → 300 秒短缓存，
      避免升级后浏览器仍用旧文件（前端引用一律带 ?v=，见 index.html/各页面）；
    - 弱化的条件请求：ETag + If-None-Match → 304。
    """

    def __init__(self, directory):
        self.directory = os.path.abspath(directory)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await JSONResponse({"detail": "Not Found"}, status_code=404)(scope, receive, send)
            return
        # 挂载点信息在 root_path 里（新版 Starlette 不再改写子应用 scope["path"]）
        path = scope.get("path") or "/"
        root = scope.get("root_path") or ""
        if root and path.startswith(root):
            path = path[len(root):] or "/"
        rel = path.lstrip("/")
        parts = [p for p in rel.split("/") if p]
        entry = None
        if parts and all(p not in ("", ".", "..") for p in parts):
            entry = _asset_entry("/".join(parts))
        if entry is None:
            await Response(status_code=404)(scope, receive, send)
            return
        if scope.get("method") not in ("GET", "HEAD"):
            await Response(status_code=405, headers={"Allow": "GET, HEAD"})(scope, receive, send)
            return

        request = Request(scope, receive)
        versioned = b"v=" in (scope.get("query_string") or b"")
        headers = {
            "ETag": entry["etag"],
            "Vary": "Accept-Encoding",
            "Cache-Control": ("public, max-age=31536000, immutable" if versioned
                              else "public, max-age=300"),
        }
        if_none_match = request.headers.get("if-none-match") or ""
        if if_none_match:
            tags = {tag.strip() for tag in if_none_match.split(",")}
            if entry["etag"] in tags or "*" in tags:
                await Response(status_code=304, headers=headers)(scope, receive, send)
                return
        accept = (request.headers.get("accept-encoding") or "").lower()
        body = entry["body"]
        if entry["br"] is not None and "br" in accept:
            body = entry["br"]
            headers["Content-Encoding"] = "br"
        elif entry["gzip"] is not None and "gzip" in accept:
            body = entry["gzip"]
            headers["Content-Encoding"] = "gzip"
        await Response(content=body, media_type=entry["type"],
                       headers=headers)(scope, receive, send)


# 无 nginx 的直连模式：把 80 端口的请求 301 到 HTTPS（由离线安装脚本按需开启）
HTTP_REDIRECT_PORT = os.environ.get("LMONITORSERVER_HTTP_REDIRECT_PORT", "")
# 直连模式对外 HTTPS 非 443 端口（如 Docker 映射 8443:443）时，301 目标需带端口；443 时不带
HTTPS_PUBLIC_PORT = os.environ.get("LMONITORSERVER_PUBLIC_HTTPS_PORT", "").strip()
# 对外访问基址（反代/域名场景）：同时作为同源校验的允许来源（P3-R06）
PUBLIC_BASE = (os.environ.get("LMONITORSERVER_PUBLIC_BASE") or "").strip()

# 只读账号仍可执行的写接口（登出与改密是自己账号的会话操作）
VIEWER_WRITE_ALLOWED = {"/api/auth/logout", "/api/auth/password"}

# 安全响应头（P4-R23）：点击劫持/嗅探/Referrer 泄露的纵深防护；
# 前端为原生 JS + 内联样式，故 script/style 允许 unsafe-inline，其余收敛到本站。
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; connect-src 'self' ws: wss:; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
}


async def _http_redirect_server(port):
    """极简 HTTP 服务：任何请求都 301 到同主机的 HTTPS，替代 nginx 的跳转职责。"""

    async def handle(reader, writer):
        try:
            data = await reader.read(2048)
            line = data.split(b"\r\n", 1)[0].decode("latin-1") if data else ""
            parts = line.split(" ")
            path = parts[1] if len(parts) >= 2 else "/"
            host = "localhost"
            for raw in data.split(b"\r\n")[1:]:
                if raw.lower().startswith(b"host:"):
                    host = raw.split(b":", 1)[1].strip().decode("latin-1")
                    break
            body = b"Moved Permanently"
            # Host 头可能带 HTTP 映射端口（如 :8080），仅保留主机部分，再按对外 HTTPS 端口拼目标
            host_only = host.rsplit(":", 1)[0] if (":" in host and not host.endswith("]")) else host
            if HTTPS_PUBLIC_PORT and HTTPS_PUBLIC_PORT != "443":
                target = "https://%s:%s%s" % (host_only, HTTPS_PUBLIC_PORT, path)
            else:
                target = "https://%s%s" % (host_only, path)
            writer.write(
                ("HTTP/1.1 301 Moved Permanently\r\nLocation: %s\r\n"
                 "Content-Length: %d\r\nConnection: close\r\n\r\n" % (target, len(body))).encode("latin-1")
                + body
            )
            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    return await asyncio.start_server(handle, "0.0.0.0", int(port))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    # 上次进程退出时未完成的探针任务落成失败，避免永久占用目标服务器（OPS_E_BUSY）
    try:
        probe_ops.recover_interrupted_tasks()
    except Exception:
        pass
    tasks = start_jobs()  # 分钟聚合 / 保留清理 / 每日备份 / 外网自动打包
    redirect_server = None
    if HTTP_REDIRECT_PORT:
        try:
            redirect_server = await _http_redirect_server(HTTP_REDIRECT_PORT)
            _app.state.redirect_server = redirect_server
        except Exception:
            redirect_server = None  # 端口被占用（例如已有 nginx）时忽略，不影响主服务
    try:
        yield
    finally:
        if redirect_server is not None:
            redirect_server.close()
        await stop_jobs(tasks)


class GuardHeadersMiddleware:
    """会话守卫 + 安全响应头，合并为一层纯 ASGI 中间件（性能优化）。

    原先用两个 @app.middleware("http")（Starlette BaseHTTPMiddleware）实现：每个请求
    都会额外建立 anyio 任务组、把请求/响应体包进内存流，纯中间件开销约 0.1~0.2ms，
    在本机 0.5ms 的请求底噪里占比很大。改成纯 ASGI 后语义完全等价：
    - /login 已登录 -> 303 跳首页；公开路径（登录页/健康检查/上报/静态资源）直接放行；
    - 写请求做同源校验；未登录 API 401、页面 303；只读账号写 API 403；
    - 统一补安全响应头与 API no-store（不覆盖处理函数自己设置的值）。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        method = scope.get("method", "GET")
        request = Request(scope, receive)

        deny = None
        if path == "/login":
            if current_user(request) is not None:
                deny = RedirectResponse(url="/", status_code=303)
        elif not (path in PUBLIC_PATHS or path.startswith("/assets/")
                  or path.startswith("/install/")):
            write = method in ("POST", "PUT", "DELETE", "PATCH")
            if write and not _same_origin(request):
                if path.startswith("/api/"):
                    deny = JSONResponse({"error": "forbidden",
                                         "detail": "请求来源与本站不一致"}, status_code=403)
                else:
                    deny = JSONResponse({"detail": "请求来源与本站不一致"}, status_code=403)
            else:
                user = current_user(request)
                if user is None:
                    if path.startswith("/api/"):
                        deny = JSONResponse({"error": "unauthorized"}, status_code=401)
                    else:
                        deny = RedirectResponse(url="/login", status_code=303)
                elif (write and path.startswith("/api/")
                      and path not in VIEWER_WRITE_ALLOWED and not is_admin(user)):
                    # 只读账号的写请求在进入路由/字段校验之前就 403（P4-R18）
                    deny = JSONResponse({"error": "forbidden",
                                         "detail": "只读账号无权限执行该操作"}, status_code=403)
                else:
                    scope.setdefault("state", {})["user"] = user

        is_api = path.startswith("/api/")

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    if name not in headers:
                        headers[name] = value
                if is_api and "cache-control" not in headers:
                    headers["cache-control"] = "no-store"
            await send(message)

        if deny is not None:
            await deny(scope, receive, send_with_headers)
            return
        await self.app(scope, receive, send_with_headers)


app = FastAPI(title="LMonitorServer", version=APP_VERSION, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
# 无 nginx 时由应用自己做 gzip（与 nginx gzip 配置等价），有 nginx 时重复压缩也无害
app.add_middleware(GZipMiddleware, minimum_size=512)
# 后添加者在外层：会话守卫/安全头 -> gzip -> 路由（与原先两个 BaseHTTPMiddleware 顺序一致）
app.add_middleware(GuardHeadersMiddleware)

app.include_router(auth_router)
app.include_router(servers_router)
app.include_router(ingest_router)
app.include_router(live_router)
app.include_router(overview_router)
app.include_router(history_router)
app.include_router(error_logs_router)
app.include_router(jobs_router)
# v2.0：摆渡、外网快照、凭据、审计、Web SSH/RDP、探针远程管理
app.include_router(ferry_router)
app.include_router(external_router)
app.include_router(credentials_router)
app.include_router(audit_router)
app.include_router(ops_router)
app.include_router(probe_router)
app.mount("/assets", StaticAssets(STATIC_DIR), name="assets")


def _same_origin(request: Request):
    """写操作同源校验（NFR-12/P3-R06）：Origin 的 scheme+host+port 全量比对。

    允许的来源 = 本站 Host（http/https 两种协议、带 Host 端口）+ 显式配置的
    LMONITORSERVER_PUBLIC_BASE（反代/域名场景）。命令行与探针不带来源头，
    仍按通过处理：非浏览器客户端无法被 CSRF 利用（已在验收文档中注明）。
    """
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return True
    try:
        parsed = urlparse(source)
        source_port = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    source_key = (parsed.scheme, parsed.hostname.lower(),
                  source_port or (443 if parsed.scheme == "https" else 80))

    allowed = set()
    host_header = (request.headers.get("host") or "").strip()
    host_name, _, host_port = host_header.partition(":")
    if host_name:
        port = int(host_port) if host_port.isdigit() else None
        if port is None:
            allowed.add(("http", host_name.lower(), 80))
            allowed.add(("https", host_name.lower(), 443))
        else:
            allowed.add(("http", host_name.lower(), port))
            allowed.add(("https", host_name.lower(), port))
    public_base = PUBLIC_BASE.rstrip("/")
    if public_base:
        base = urlparse(public_base)
        if base.hostname:
            allowed.add((base.scheme or "https", base.hostname.lower(),
                         base.port or (443 if (base.scheme or "https") == "https" else 80)))
    return source_key in allowed


@app.get("/api/health")
def health():
    return {"ok": True, "time": int(time.time()), "version": app.version,
            "version_date": VERSION_DATE}


@app.get("/favicon.ico")
def favicon():
    """内置空图标（P4-R17）：避免全站 favicon 404 噪声；页面已声明 data: 图标。"""
    return Response(content=b"", media_type="image/x-icon",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/")
def index(request: Request):
    # 首屏数据内联（window.__BOOT__）：/api/live、/api/auth/me、/api/external/live
    # 三个首屏必需响应直接写进 HTML，首屏不再发这三个请求（前端消费后照常按 2s/5s 轮询）。
    user = getattr(request.state, "user", None) or current_user(request)
    if user is None:  # 未登录：由中间件先行 303，这里只做防御
        return RedirectResponse(url="/login", status_code=303)
    # 键就是接口路径：前端 api(path,{boot:true}) 直接按键取用，避免额外映射表
    boot = {"/api/live": live_payload(), "/api/auth/me": me_payload(user),
            "/api/external/live": external_live_payload()}
    return _render_page(request, "index.html", boot=boot)


@app.get("/login")
def login_page(request: Request):
    return _page_response(request, "login.html")


@app.get("/servers")
def servers_page(request: Request):
    return _page_response(request, "servers.html")


@app.get("/history")
def history_page(request: Request):
    return _page_response(request, "history.html")


@app.get("/help")
def help_page(request: Request):
    # 需登录：不在 PUBLIC_PATHS 中，由 session_guard 统一拦截
    return _page_response(request, "help.html")


@app.get("/overview")
def overview_page(request: Request):
    # 服务器状态总览（v1.4）：独立页面，需登录
    return _page_response(request, "overview.html")


def _page_response(request, file_name):
    return _render_page(request, file_name)


def _v2_page(file_name, request):
    """v2.0 页面：前端并行开发，文件未部署时返回 404 而不是 500。"""
    path = os.path.join(STATIC_DIR, file_name)
    if not os.path.isfile(path):
        return JSONResponse({"error": "page_not_deployed",
                             "detail": "页面 %s 尚未部署" % file_name}, status_code=404)
    return _render_page(request, file_name)


@app.get("/ferry/pack")
def ferry_pack_page(request: Request):
    """打包页仅外网可用（P3-R14）：内网侧引导到 /ferry/import。"""
    from .config import site_mode

    if site_mode() != "external":
        return _ferry_redirect_page("当前部署为内网侧（site_mode=internal），没有任何包可生成。",
                                    "请使用", "/ferry/import",
                                    "摆渡导入页（内网验签 + 合并）",
                                    "外网侧（site_mode=external）才能生成签名单包。当前部署：",
                                    site_mode())
    return _v2_page("ferry-pack.html", request)


@app.get("/ferry/import")
def ferry_import_page(request: Request):
    """导入页仅内网可用（与外网侧打包页对称）。"""
    from .config import site_mode

    if site_mode() == "external":
        return _ferry_redirect_page("当前部署为外网侧（site_mode=external），不支持导入。",
                                    "请使用", "/ferry/pack",
                                    "摆渡打包页（生成 Ed25519 签名的 .lmsnap）",
                                    "内网侧（site_mode=internal）才能验签导入。当前部署：",
                                    site_mode())
    return _v2_page("ferry-import.html", request)


def _ferry_redirect_page(why: str, verb: str, target: str, target_label: str, tip_prefix: str, current_mode: str):
    """摆渡入口 site_mode 不匹配时返回友好引导页，替代裸 403 JSON。"""
    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LMonitorServer · 摆渡入口</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;background:radial-gradient(800px 500px at 20% 0%,#1e3a5f 0%,#0b1220 55%,#070b12 100%);color:#e6edf7;font-family:-apple-system,"Segoe UI","PingFang SC","Noto Sans CJK SC",sans-serif;display:flex;align-items:center;justify-content:center;padding:24px}}
.card{{max-width:560px;background:#0f1a2b;border:1px solid rgba(255,255,255,.14);border-radius:14px;padding:28px 30px;box-shadow:0 24px 60px rgba(0,0,0,.55)}}
.card h1{{margin:0 0 6px;font-size:18px;font-weight:600}}
.card .sub{{color:#8fa6c4;font-size:12.5px;line-height:1.7;margin-bottom:18px}}
.card .msg{{background:rgba(255,210,125,.08);border:1px solid rgba(255,210,125,.3);color:#ffd27d;padding:10px 12px;border-radius:8px;font-size:13px;margin-bottom:16px}}
.card .tip{{color:#9db4d3;font-size:12px;margin-bottom:18px}}
.card .tip code{{color:#e6edf7;background:rgba(0,0,0,.28);padding:1px 6px;border-radius:4px}}
.card .btns{{display:flex;gap:10px}}
.card a.primary{{display:inline-block;background:linear-gradient(180deg,#4f9cf9,#2f7ee0);border-radius:8px;padding:8px 18px;color:#fff;text-decoration:none;font-weight:600}}
.card a.ghost{{display:inline-block;border:1px solid rgba(255,255,255,.16);border-radius:8px;padding:8px 18px;color:#c4d3e7;text-decoration:none}}
.card a:hover{{color:#fff;border-color:rgba(255,255,255,.32)}}
.card .mode{{color:#8fa6c4;font-size:11.5px;margin-top:14px}}
.card .mode code{{color:#9fb0c9;background:rgba(255,255,255,.06);padding:1px 6px;border-radius:4px}}
</style></head><body>
<div class="card">
<h1>摆渡入口不对位</h1>
<p class="sub">这个 URL 只支持特定的部署侧，当前 site_mode 不匹配。</p>
<div class="msg">{why}</div>
<div class="tip">{tip_prefix}<code>{current_mode}</code>。</div>
<div class="btns">
<a class="primary" href="{target}">{verb} {target_label}</a>
<a class="ghost" href="/help">查看帮助</a>
</div>
<div class="mode">当前 site_mode = <code>{current_mode}</code></div>
</div></body></html>"""
    return HTMLResponse(html, status_code=200)


@app.get("/ops/probe")
def ops_probe_page(request: Request):
    return _v2_page("ops-probe.html", request)


@app.get("/ops/audit")
def ops_audit_page(request: Request):
    return _v2_page("ops-audit.html", request)

