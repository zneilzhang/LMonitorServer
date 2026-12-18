"""LMonitorServer 应用入口：会话守卫、页面路由、健康检查。"""
"""LMonitorServer 应用入口：会话守卫、页面路由、健康检查。"""
import asyncio
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from .auth import current_user
from .auth import router as auth_router
from .db import init_db
from .error_logs import router as error_logs_router
from .history import router as history_router
from .ingest import router as ingest_router
from .jobs import router as jobs_router
from .jobs import start_jobs, stop_jobs
from .live import router as live_router
from .overview import router as overview_router
from .servers import router as servers_router

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

APP_VERSION = "0.0.9"
# 冻结版本日期（当前时间，Asia/Shanghai）；与 packaging/VERSION_DATE 保持一致
VERSION_DATE = "2026-12-17 22:36:16 +0800"

PUBLIC_PATHS = {"/login", "/favicon.ico", "/api/health", "/api/auth/login", "/api/ingest"}
PAGES = {
    "/": "index.html",
    "/login": "login.html",
    "/servers": "servers.html",
    "/history": "history.html",
    "/help": "help.html",
    "/overview": "overview.html",
}

# HTML 页面禁用强缓存（architecture.md 9.1）：保证升级后浏览器拿到的总是新页面，
# 静态资源仍由 /assets 的短缓存 + ?v= 版本参数控制。
NO_CACHE = {"Cache-Control": "no-cache"}

# 无 nginx 的直连模式：把 80 端口的请求 301 到 HTTPS（由离线安装脚本按需开启）
HTTP_REDIRECT_PORT = os.environ.get("LMONITORSERVER_HTTP_REDIRECT_PORT", "")
# 直连模式对外 HTTPS 非 443 端口（如 Docker 映射 8443:443）时，301 目标需带端口；443 时不带
HTTPS_PUBLIC_PORT = os.environ.get("LMONITORSERVER_PUBLIC_HTTPS_PORT", "").strip()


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
    tasks = start_jobs()  # 分钟聚合 / 保留清理 / 每日备份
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


app = FastAPI(title="LMonitorServer", version=APP_VERSION, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
# 无 nginx 时由应用自己做 gzip（与 nginx gzip 配置等价），有 nginx 时重复压缩也无害
app.add_middleware(GZipMiddleware, minimum_size=512)
app.include_router(auth_router)
app.include_router(servers_router)
app.include_router(ingest_router)
app.include_router(live_router)
app.include_router(overview_router)
app.include_router(history_router)
app.include_router(error_logs_router)
app.include_router(jobs_router)
app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")


@app.middleware("http")
async def session_guard(request: Request, call_next):
    path = request.url.path
    if path == "/login":
        if current_user(request) is not None:
            return RedirectResponse(url="/", status_code=303)
        return await call_next(request)
    if path in PUBLIC_PATHS or path.startswith("/assets/") or path.startswith("/install/"):
        return await call_next(request)

    user = current_user(request)
    if user is None:
        if path.startswith("/api/"):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return RedirectResponse(url="/login", status_code=303)

    request.state.user = user
    return await call_next(request)


@app.get("/api/health")
def health():
    return {"ok": True, "time": int(time.time()), "version": app.version,
            "version_date": VERSION_DATE}


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers=NO_CACHE)


@app.get("/login")
def login_page():
    return FileResponse(os.path.join(STATIC_DIR, "login.html"), headers=NO_CACHE)


@app.get("/servers")
def servers_page():
    return FileResponse(os.path.join(STATIC_DIR, "servers.html"), headers=NO_CACHE)


@app.get("/history")
def history_page():
    return FileResponse(os.path.join(STATIC_DIR, "history.html"), headers=NO_CACHE)


@app.get("/help")
def help_page():
    # 需登录：不在 PUBLIC_PATHS 中，由 session_guard 统一拦截
    return FileResponse(os.path.join(STATIC_DIR, "help.html"), headers=NO_CACHE)


@app.get("/overview")
def overview_page():
    # 服务器状态总览（v1.4）：独立页面，需登录
    return FileResponse(os.path.join(STATIC_DIR, "overview.html"), headers=NO_CACHE)
