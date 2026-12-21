"""快捷登录（FR-B7～B13）：Web SSH 网关与本地 `.rdp` 下载。

Web SSH：POST /api/ops/ssh/sessions 拿一次性 token + ws_url，随后连
GET /ws/ssh/{session_id}?token=...（WebSocket）。校验三件套：会话 Cookie（登录态）、
角色 admin、一次性 token（120 秒内首连、用后即失效）。终端数据帧统一为 JSON 文本：

    客户端 -> 服务端：{"type":"input","data":"..."} / {"type":"resize","cols":120,"rows":30}
                      / {"type":"ping"}
    服务端 -> 客户端：{"type":"ready"|"output"|"exit"|"error"|"pong", ...}

idle 超时默认 15 分钟（ops.ssh_idle_minutes），同服务器并发默认 3（ops.ssh_max_sessions）；
断开/超时后 token 立即失效，并回填审计时长。
"""
import asyncio
import hmac
import json
import re
import secrets
import threading
import time

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from pydantic import BaseModel

from . import audit, remote
from .auth import current_user, is_admin, require_admin
from .config import get as cfg_get
from .credentials import credential_secret
from .db import get_db

router = APIRouter(tags=["ops"])

TOKEN_TTL_S = 120
MAX_SESSIONS_HISTORY = 200      # 保留的已结束会话条数（用于审计回溯）
MAX_SESSIONS_TOTAL = 500        # 会话表硬上限（P2-R04），超出先清理再拒绝
ACTIVE_STATES = ("pending", "connecting", "active")
_sessions = {}
_rdp_tokens = {}
_lock = threading.Lock()


class SshSessionBody(BaseModel):
    server_id: int
    cols: int = 120
    rows: int = 30


class RdpBody(BaseModel):
    """.rdp 可选分辨率（P4-R21），缺省沿用 1366×768 一屏基线。"""
    resolution: str = ""


def _server_row(server_id):
    row = get_db().execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="服务器不存在或已被删除")
    return row


def _expired_pending(session, now):
    return session["state"] == "pending" and int(session.get("expires_at") or 0) < now


def _active_for(server_id):
    """只统计真正占用槽位的会话：pending 未过期 + connecting + active（P2-R04）。"""
    now = int(time.time())
    count = 0
    for item in _sessions.values():
        if item["server_id"] != server_id or item["closed"]:
            continue
        if _expired_pending(item, now):
            continue
        if item["state"] in ACTIVE_STATES:
            count += 1
    return count


def expire_stale_sessions():
    """把过期未连上的 pending 会话置为关闭（释放并发槽），并清理历史。

    由创建/列表/断开接口和后台清理任务共同调用，保证“只申请 token 不连 WS”
    不会永久占满某台服务器的并发槽。
    """
    now = int(time.time())
    expired = []
    with _lock:
        for session in _sessions.values():
            if session["closed"] or not _expired_pending(session, now):
                continue
            session["closed"] = True
            session["state"] = "expired"
            session["token"] = ""
            session["ws"] = None
            session["client"] = None
            expired.append(session)
        _prune_sessions()
    for session in expired:
        audit.finish(session["session_id"], 0, result="failed",
                     detail="会话 token 过期未建立连接，已自动释放并发槽",
                     action="web_ssh", username=session["username"],
                     source_ip=session["source_ip"],
                     server={"id": session["server_id"], "name": session["server_name"],
                             "ip": session["server_ip"]},
                     protocol="ssh")
    return len(expired)


def cleanup_ops_state():
    """后台清理：过期 SSH 会话 + 过期 RDP 令牌，避免内存无界增长（P2-R04）。"""
    expire_stale_sessions()
    now = int(time.time())
    with _lock:
        for key in [k for k, v in _rdp_tokens.items() if v["expires_at"] < now]:
            _rdp_tokens.pop(key, None)


def _prune_sessions():
    """会话表上限：先清已结束的旧记录（保留最近 MAX_SESSIONS_HISTORY 条）。"""
    if len(_sessions) <= MAX_SESSIONS_TOTAL:
        return
    finished = [key for key, item in _sessions.items() if item["closed"]]
    for key in sorted(finished, key=lambda k: _sessions[k]["created_at"])[
            :max(0, len(finished) - MAX_SESSIONS_HISTORY)]:
        _sessions.pop(key, None)
    if len(_sessions) > MAX_SESSIONS_TOTAL:
        # 极端情况下仍超限：按创建时间淘汰最旧的已结束会话
        for key in sorted(_sessions, key=lambda k: _sessions[k]["created_at"]):
            if len(_sessions) <= MAX_SESSIONS_TOTAL:
                break
            if _sessions[key]["closed"]:
                _sessions.pop(key, None)


@router.post("/api/ops/ssh/sessions")
def create_ssh_session(body: SshSessionBody, request: Request):
    user = require_admin(request)
    server = _server_row(body.server_id)
    if server["type"] == "windows":
        raise HTTPException(status_code=400,
                            detail="Windows 服务器请使用“远程桌面”（下载 .rdp）")
    if server["type"] in ("android", "harmonyos"):
        raise HTTPException(status_code=400, detail="该类型服务器不支持远程登录")
    try:
        secret = credential_secret(server["id"])
    except ValueError as exc:
        raise HTTPException(status_code=400,
                            detail="凭据无法解密（secret.key 可能已变更）：%s" % exc) from None
    if secret is None:
        raise HTTPException(status_code=400,
                            detail="未配置凭据，请先在服务器详情中保存运维账号（OPS_E_NO_CREDENTIAL）")
    try:
        limit = cfg_get("ops.ssh_max_sessions")
    except Exception:
        limit = 3
    expire_stale_sessions()  # 过期 pending 先释放，避免“申请不连”把槽位永久占满
    if _active_for(server["id"]) >= limit:
        raise HTTPException(status_code=409,
                            detail="该服务器会话数已达上限（%d），请先关闭其它会话" % limit)
    with _lock:
        if len(_sessions) >= MAX_SESSIONS_TOTAL:
            raise HTTPException(status_code=503,
                                detail="会话总数已达上限（%d），请稍后重试" % MAX_SESSIONS_TOTAL)

    session_id = secrets.token_urlsafe(12)
    token = secrets.token_urlsafe(24)
    now = int(time.time())
    idle_s = cfg_get("ops.ssh_idle_minutes") * 60
    with _lock:
        _sessions[session_id] = {
            "session_id": session_id,
            "token": token,
            "user_id": user["id"],
            "username": user["username"],
            "source_ip": audit.client_ip(request),
            "server_id": server["id"],
            "server_name": server["name"],
            "server_ip": server["ip"],
            "created_at": now,
            "last_active": now,
            "cols": max(20, min(400, body.cols)),
            "rows": max(5, min(200, body.rows)),
            "expires_at": now + TOKEN_TTL_S,
            "idle_timeout_s": idle_s,
            "state": "pending",
            "closed": False,
            "ws": None,
            "client": None,
        }
        _prune_sessions()
    return {
        "session_id": session_id,
        "ws_url": "/ws/ssh/%s?token=%s" % (session_id, token),
        "expires_at": now + TOKEN_TTL_S,
        "idle_timeout_s": idle_s,
        "server": {"id": server["id"], "name": server["name"], "ip": server["ip"],
                   "type": server["type"]},
        "username": secret["username"],
        "audit_note": "本次会话将记录操作人、时间、目标与结果，不记录命令内容",
    }


def _session_end(session, result, detail):
    session["closed"] = True
    session["state"] = "closed"
    duration = max(0, int(time.time()) - session["created_at"])
    # P2-R04：结束即释放对 WebSocket / paramiko 的引用，长跑不再泄漏连接对象
    session["ws"] = None
    session["client"] = None
    session["token"] = ""
    audit.finish(session["session_id"], duration, result=result,
                 detail=(detail or "")[:200], action="web_ssh",
                 username=session["username"], source_ip=session["source_ip"],
                 server={"id": session["server_id"], "name": session["server_name"],
                         "ip": session["server_ip"]},
                 protocol="ssh")


async def _close_ws(websocket, code, message):
    """关闭前发一行纯文本提示：前端终端按原样渲染，不解析 JSON。"""
    try:
        await websocket.send_text("\r\n[会话结束 code=%s] %s\r\n" % (code, message))
    except Exception:
        pass
    try:
        await websocket.close(code=code if 1000 <= code <= 4999 else 1000)
    except Exception:
        pass


async def _reject_ws(websocket, code, message):
    """先 accept 再带业务关闭码关闭（P3-R09）。

    握手前直接 close 只能给客户端 HTTP 403，4401/4403/4408/4409 全部不可达；
    这里完成握手后用约定的关闭码关闭，并先发一行可读原因。
    """
    try:
        await websocket.accept()
    except Exception:
        return
    await _close_ws(websocket, code, message)


@router.websocket("/ws/ssh/{session_id}")
async def ssh_websocket(websocket: WebSocket, session_id: str, token: str = ""):
    expire_stale_sessions()
    session = _sessions.get(session_id)
    user = current_user(websocket)
    if session is None or user is None or not is_admin(user):
        await _reject_ws(websocket, 4401, "未登录或无权访问该会话，请重新登录后重试")
        return
    if session["state"] == "expired" or int(time.time()) > session["expires_at"]:
        session["closed"] = True
        session["state"] = "expired"
        session["token"] = ""
        await _reject_ws(websocket, 4408, "会话 token 已过期，请重新创建会话")
        return
    if session["closed"] or session["state"] != "pending":
        await _reject_ws(websocket, 4409, "会话已被使用或已结束，请重新创建会话")
        return
    if not token or not hmac.compare_digest(token, session["token"]):
        await _reject_ws(websocket, 4403, "会话 token 无效，请重新创建会话")
        return

    await websocket.accept()
    session["state"] = "connecting"
    session["token"] = ""  # 一次性 token：用后立即失效
    session["ws"] = websocket

    server = get_db().execute("SELECT * FROM servers WHERE id = ?",
                              (session["server_id"],)).fetchone()
    try:
        secret = credential_secret(session["server_id"])
    except ValueError as exc:
        secret = None
        detail = "凭据解密失败：%s" % exc
    else:
        detail = "服务器或凭据已不存在"
    if server is None or secret is None:
        _session_end(session, "failed", detail)
        await _close_ws(websocket, 4404, detail)
        return

    try:
        client = await asyncio.to_thread(remote.ssh_open, server, secret, 10)
        channel = await asyncio.to_thread(client.invoke_shell, "xterm",
                                          session["cols"], session["rows"], 0, 0)
    except remote.OpsError as exc:
        # _session_end 在无开始记录时会补写一条 failed 结束审计，避免二次写入
        _session_end(session, "failed", "%s %s" % (exc.code, exc.message))
        await _close_ws(websocket, 4500, "%s：%s" % (exc.code, exc.message))
        return
    except Exception as exc:
        _session_end(session, "failed", "连接失败：%s" % exc)
        await _close_ws(websocket, 4500, "连接失败：%s" % exc)
        return

    session["client"] = client
    session["state"] = "active"
    audit.log("web_ssh", "success", session["username"], server, protocol="ssh",
              session_id=session_id, source_ip=session["source_ip"],
              detail="Web SSH 会话建立")
    await websocket.send_text(
        "\r\n[已连接 %s / %s] 会话已加密；本通道只审计操作人与时间，不记录命令内容。\r\n"
        % (server["name"], server["ip"]))

    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()

    def _reader():
        try:
            while True:
                data = channel.recv(8192)
                if not data:
                    break
                loop.call_soon_threadsafe(queue.put_nowait, data)
        except Exception:
            pass
        loop.call_soon_threadsafe(queue.put_nowait, None)

    threading.Thread(target=_reader, daemon=True).start()

    async def _pump_output():
        while True:
            data = await queue.get()
            if data is None:
                return
            # 前端 xterm 风格终端直接追加文本帧（不做 JSON 包装）
            await websocket.send_text(data.decode("utf-8", "replace"))

    async def _pump_input():
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                raise WebSocketDisconnect(message.get("code", 1000))
            session["last_active"] = int(time.time())
            raw = message.get("text")
            if raw is None:
                data = (message.get("bytes") or b"").decode("utf-8", "replace")
                if data:
                    await asyncio.to_thread(channel.send, data)
                continue
            kind, payload, cols, rows = None, None, None, None
            if raw.startswith("{") and raw.rstrip().endswith("}"):
                try:
                    obj = json.loads(raw)
                except ValueError:
                    obj = None
                if isinstance(obj, dict) and obj.get("type") in ("input", "resize", "ping"):
                    kind = obj.get("type")
                    payload = obj.get("data")
                    cols, rows = obj.get("cols"), obj.get("rows")
            if kind == "resize":
                try:
                    cols = max(20, min(400, int(cols or session["cols"])))
                    rows = max(5, min(200, int(rows or session["rows"])))
                except (TypeError, ValueError):
                    continue
                session["cols"], session["rows"] = cols, rows
                await asyncio.to_thread(channel.resize_pty, cols, rows)
            elif kind == "ping":
                continue
            else:
                data = payload if kind == "input" else raw
                if data:
                    await asyncio.to_thread(channel.send, data)

    output_task = asyncio.create_task(_pump_output())
    input_task = asyncio.create_task(_pump_input())
    reason = "会话结束"
    result = "success"
    try:
        while True:
            done, _ = await asyncio.wait({output_task, input_task}, timeout=5)
            if done:
                for task in done:
                    exc = None if task.cancelled() else task.exception()
                    if isinstance(exc, WebSocketDisconnect):
                        reason = "客户端关闭"
                    elif exc is not None:
                        reason = "连接异常：%s" % str(exc)[:120]
                break
            if int(time.time()) - session["last_active"] > session["idle_timeout_s"]:
                reason = "空闲超时自动断开"
                result = "success"
                await _close_ws(websocket, 4000, reason)
                break
    finally:
        for task in (output_task, input_task):
            task.cancel()
        try:
            await asyncio.gather(output_task, input_task, return_exceptions=True)
        except Exception:
            pass
        try:
            channel.close()
        except Exception:
            pass
        remote.ssh_close(client)
        _session_end(session, result, reason)


@router.get("/api/ops/sessions")
def list_sessions(request: Request):
    from .auth import require_user
    require_user(request)
    expire_stale_sessions()  # 过期的 pending 不再显示为“活跃会话”
    now = int(time.time())
    items = []
    for session in _sessions.values():
        if session["closed"]:
            continue
        items.append({
            "id": session["session_id"],
            "session_id": session["session_id"],
            "username": session["username"],
            "operator": session["username"],
            "source_ip": session["source_ip"],
            "server_id": session["server_id"],
            "server_name": session["server_name"],
            "server_ip": session["server_ip"],
            "protocol": "ssh",
            "state": session["state"],
            "started_at": session["created_at"],
            "idle_s": now - session["last_active"],
            "idle_seconds": now - session["last_active"],
            "idle_timeout_s": session["idle_timeout_s"],
        })
    return {"items": items, "total": len(items),
            "max_per_server": cfg_get("ops.ssh_max_sessions")}


@router.post("/api/ops/sessions/{session_id}/disconnect")
async def disconnect_session(session_id: str, request: Request):
    user = require_admin(request)
    session = _sessions.get(session_id)
    if session is None or session["closed"]:
        raise HTTPException(status_code=404, detail="会话不存在或已断开")
    ws = session.get("ws")
    if ws is not None:
        try:
            await ws.close(code=4001)
        except Exception:
            pass
    _session_end(session, "success", "管理员主动断开")
    audit.log("session_disconnect", "success", user["username"],
              {"id": session["server_id"], "name": session["server_name"],
               "ip": session["server_ip"]}, protocol="ssh", session_id=session_id,
              source_ip=audit.client_ip(request),
              detail="管理员断开会话（操作人 %s）" % session["username"])
    return {"ok": True, "session_id": session_id}


# ---------------------------------------------------------------- 本地 RDP
def _rdp_content(server, username, resolution=None):
    """生成 .rdp：只带地址/用户名，绝不写密码；剪贴板与驱动器重定向默认关闭（FR-B9）。"""
    width, height = _parse_resolution(resolution)
    lines = [
        "full address:s:%s:3389" % server["ip"],
        "username:s:%s" % username,
        "prompt for credentials:i:1",
        "authentication level:i:0",
        "screen mode id:i:1",
        "desktopwidth:i:%d" % width,
        "desktopheight:i:%d" % height,
        "session bpp:i:32",
        "compression:i:1",
        "keyboardhook:i:2",
        "audiomode:i:2",
        "redirectclipboard:i:0",
        "redirectprinters:i:0",
        "redirectcomports:i:0",
        "redirectsmartcards:i:0",
        "drivestoredirect:s:",
        "autoreconnection enabled:i:1",
        "bandwidthautodetect:i:1",
        "networkautodetect:i:1",
        "connection type:i:7",
        "displayconnectionbar:i:1",
        "smart sizing:i:1",
        "administrative session:i:1",
    ]
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def _parse_resolution(value):
    """`1920x1080` -> (1920, 1080)（P4-R21）；非法或缺省回退 1366×768 基线。"""
    text = str(value or "").strip().lower()
    match = re.match(r"^(\d{3,4})x(\d{3,4})$", text)
    if not match:
        return 1366, 768
    width, height = int(match.group(1)), int(match.group(2))
    if not (640 <= width <= 3840 and 480 <= height <= 2160):
        return 1366, 768
    return width, height


@router.post("/api/ops/rdp/{server_id}")
def create_rdp_token(server_id: int, request: Request, body: RdpBody | None = None):
    require_admin(request)
    resolution = (body.resolution if body is not None else "") or ""
    server = _server_row(server_id)
    if server["type"] != "windows":
        raise HTTPException(status_code=400, detail="仅 Windows 服务器提供远程桌面文件")
    secret = credential_secret(server["id"])
    if secret is None:
        raise HTTPException(status_code=400,
                            detail="未配置凭据，请先在服务器详情中保存运维账号")
    token = secrets.token_urlsafe(24)
    now = int(time.time())
    with _lock:
        if len(_rdp_tokens) > 200:
            for key in [k for k, v in _rdp_tokens.items() if v["expires_at"] < now]:
                _rdp_tokens.pop(key, None)
        _rdp_tokens[token] = {
            "server_id": server["id"],
            "server": {"id": server["id"], "name": server["name"], "ip": server["ip"]},
            "username": secret["username"],
            "resolution": resolution,
            "created_at": now,
            "expires_at": now + TOKEN_TTL_S,
            "used": False,
        }
    file_name = "lmonitorserver-%s.rdp" % secrets.token_hex(4)
    return {"token": token, "file_name": file_name,
            "download_url": "/api/ops/rdp/%s/file" % token,
            "expires_at": now + TOKEN_TTL_S,
            "server": {"id": server["id"], "name": server["name"], "ip": server["ip"]},
            "username": secret["username"],
            "howto": "下载后用本机 mstsc 打开；密码由 Windows 客户端提示输入，不写入文件"}


def _rdp_filename(name):
    """响应头文件名只用安全字符（P3-R10），避免引号/CRLF 破坏 Content-Disposition。"""
    base = re.sub(r"[^A-Za-z0-9._-]", "_", (name or "").strip()) or "server"
    return "lmonitorserver-%s.rdp" % base[:60]


@router.get("/api/ops/rdp/{token}/file")
def download_rdp(token: str, request: Request):
    user = require_admin(request)
    item = _rdp_tokens.get(token)
    now = int(time.time())
    if item is None or item["used"] or item["expires_at"] < now:
        raise HTTPException(status_code=404, detail="下载令牌不存在、已使用或已过期")
    item["used"] = True
    content = _rdp_content(item["server"], item["username"], item.get("resolution"))
    filename = _rdp_filename(item["server"]["name"])
    response = Response(
        content=content,
        media_type="application/x-rdp",
        headers={"Content-Disposition": 'attachment; filename="%s"' % filename},
    )
    # 先构造响应再记审计：审计结果与实际发送结果一致（P3-R10）
    audit.log("rdp_file", "success", user["username"], item["server"], protocol="rdp",
              source_ip=audit.client_ip(request),
              detail="下载 .rdp（用户名 %s，不含密码，文件 %s）" % (item["username"], filename))
    return response
