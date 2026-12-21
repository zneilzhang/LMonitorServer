"""认证接口：登录、退出、当前用户、修改密码。

会话可吊销（蓝队 P2-R03）：登录时把 token 的 SHA-256 写入 sessions 表，
每次鉴权都校验库内会话（未撤销、未过期、账号未停用）。登出、改密、
账号停用会立即撤销会话，不再依赖 12 小时自然过期。
"""
import time

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from .db import get_db
from .security import (COOKIE_NAME, LOCK_SECONDS, LOCK_THRESHOLD, SESSION_TTL,
                       dummy_password_hash, hash_password, login_ip_blocked,
                       login_ip_fail, login_ip_ok, make_token, parse_token,
                       token_hash, verify_password)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# 会话最近活跃时间回写间隔：避免每个请求都写库
TOUCH_INTERVAL_S = 300


class LoginBody(BaseModel):
    username: str
    password: str


class PasswordBody(BaseModel):
    old_password: str
    new_password: str


def _client_ip(request):
    from .audit import client_ip  # 延迟导入：audit 依赖 auth，避免模块级循环

    return client_ip(request)


def create_session(user, request=None):
    """登录成功时落库并返回 token（库内只存 token 哈希）。"""
    token = make_token(user["id"])
    now = int(time.time())
    db = get_db()
    db.execute(
        "INSERT INTO sessions (token_hash, user_id, username, created_at, last_seen_at, "
        "expires_at, revoked_at, source_ip) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)",
        (token_hash(token), user["id"], user["username"], now, now,
         now + SESSION_TTL, _client_ip(request) if request is not None else None),
    )
    db.commit()
    return token


def revoke_session(token):
    """登出：只撤销当前这一条会话。"""
    if not token:
        return
    db = get_db()
    db.execute("UPDATE sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
               (int(time.time()), token_hash(token)))
    db.commit()


def revoke_user_sessions(user_id, keep_token=None):
    """改密/停用：撤销该用户全部会话（可保留刚签发的新会话）。"""
    db = get_db()
    keep = token_hash(keep_token) if keep_token else None
    db.execute(
        "UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL "
        "AND token_hash != ?", (int(time.time()), user_id, keep or ""))
    db.commit()


def cleanup_sessions():
    """清理任务：删除已过期/已撤销超过 7 天的会话行，避免表无限增长。"""
    db = get_db()
    cutoff = int(time.time()) - 7 * 86400
    db.execute("DELETE FROM sessions WHERE expires_at < ? OR "
               "(revoked_at IS NOT NULL AND revoked_at < ?)", (cutoff, cutoff))
    db.commit()


def _session_of(token):
    """token -> 有效会话行（签名、有效期、未撤销三件套都通过才算）。"""
    if not token:
        return None
    uid = parse_token(token)
    if not uid:
        return None
    now = int(time.time())
    db = get_db()
    row = db.execute("SELECT * FROM sessions WHERE token_hash = ?",
                     (token_hash(token),)).fetchone()
    if row is None or row["user_id"] != uid:
        return None
    if row["revoked_at"] or row["expires_at"] < now:
        return None
    if now - int(row["last_seen_at"] or 0) > TOUCH_INTERVAL_S:
        db.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?",
                   (now, row["token_hash"]))
        db.commit()
    return row


def _session_user(token):
    """token -> (会话行, 用户行)；性能优化：会话与用户一次 JOIN 查询取回。

    语义与「先查 sessions 再查 users」完全一致：签名、过期、吊销、账号停用
    任一不通过都返回 (None, None)；唯一区别是把两次主键查询合并成一次。
    """
    if not token:
        return None, None
    uid = parse_token(token)
    if not uid:
        return None, None
    now = int(time.time())
    db = get_db()
    row = db.execute(
        "SELECT s.token_hash AS token_hash, s.user_id AS user_id, s.last_seen_at AS last_seen_at, "
        "s.revoked_at AS revoked_at, s.expires_at AS expires_at, "
        "u.id AS id, u.username AS username, u.last_login_at AS last_login_at, "
        "u.role AS role, u.enabled AS enabled "
        "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?",
        (token_hash(token),),
    ).fetchone()
    if row is None or row["user_id"] != uid:
        return None, None
    if row["revoked_at"] or row["expires_at"] < now:
        return None, None
    if now - int(row["last_seen_at"] or 0) > TOUCH_INTERVAL_S:
        db.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?",
                   (now, row["token_hash"]))
        db.commit()
    user = {"id": row["id"], "username": row["username"],
            "last_login_at": row["last_login_at"], "role": row["role"],
            "enabled": row["enabled"]}
    return row, user


def current_user(request: Request):
    token = request.cookies.get(COOKIE_NAME)
    session, user = _session_user(token)
    if session is None:
        return None
    # 账号停用后即使是已签发 token 也立即失效（P2-R03）
    if not user["enabled"]:
        revoke_session(token)
        return None
    return user



def require_user(request: Request):
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    return user


def is_admin(user):
    """role 列缺省视为 admin（旧库迁移后默认值），只有显式 viewer 才降级。"""
    role = user["role"] if "role" in user.keys() else "admin"
    return (role or "admin") == "admin"


def require_admin(request: Request):
    """写接口统一入口（需求 3.2）：未登录 401，viewer 403。"""
    user = require_user(request)
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="只读账号无权限执行该操作")
    return user


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response):
    db = get_db()
    now = int(time.time())
    username = body.username.strip()
    ip = _client_ip(request)
    if login_ip_blocked(ip):
        raise HTTPException(status_code=429, detail="该来源登录失败次数过多，请稍后再试")
    row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

    if row and row["locked_until"] and row["locked_until"] > now:
        raise HTTPException(status_code=429, detail="尝试次数过多，请 10 分钟后再试")

    if row is None:
        # 不存在用户也做一次等价代价的哈希校验，响应时长不泄露账号是否存在（P4-R19）
        verify_password(body.password, dummy_password_hash())
        login_ip_fail(ip)
        raise HTTPException(status_code=401, detail="账号或密码错误")

    if not verify_password(body.password, row["password_hash"]):
        failed = row["failed_count"] + 1
        locked = now + LOCK_SECONDS if failed >= LOCK_THRESHOLD else None
        db.execute("UPDATE users SET failed_count = ?, locked_until = ? WHERE id = ?",
                   (0 if locked else failed, locked, row["id"]))
        db.commit()
        login_ip_fail(ip)
        raise HTTPException(status_code=401, detail="账号或密码错误")

    if "enabled" in row.keys() and not row["enabled"]:
        login_ip_fail(ip)
        raise HTTPException(status_code=403, detail="该账号已停用，请联系管理员")

    login_ip_ok(ip)
    db.execute("UPDATE users SET failed_count = 0, locked_until = NULL, last_login_at = ? "
               "WHERE id = ?", (now, row["id"]))
    db.commit()

    token = create_session(row, request)
    response.set_cookie(
        COOKIE_NAME, token, max_age=SESSION_TTL,
        httponly=True, secure=True, samesite="lax", path="/",
    )
    return {"ok": True, "username": row["username"]}


@router.post("/logout")
def logout(request: Request, response: Response):
    """登出：撤销服务端会话后再删 Cookie，token 立即失效（P2-R03）。"""
    revoke_session(request.cookies.get(COOKIE_NAME))
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


def me_payload(user):
    """当前用户信息（/api/auth/me 与首屏内联 window.__BOOT__ 共用）。"""
    from .config import site_mode  # 避免模块级循环依赖（config 依赖 db -> security）

    return {"id": user["id"], "username": user["username"],
            "role": (user["role"] or "admin") if "role" in user.keys() else "admin",
            "can_write": is_admin(user),
            "site_mode": site_mode(),
            "last_login_at": user["last_login_at"]}


@router.get("/me")
def me(request: Request):
    return me_payload(require_user(request))


@router.post("/password")
def change_password(body: PasswordBody, request: Request, response: Response):
    user = require_user(request)
    db = get_db()
    row = db.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    if not verify_password(body.old_password, row["password_hash"]):
        raise HTTPException(status_code=400, detail="原密码不正确")
    if len(body.new_password) < 8:
        raise HTTPException(status_code=400, detail="新密码至少 8 位")
    db.execute("UPDATE users SET password_hash = ? WHERE id = ?",
               (hash_password(body.new_password), row["id"]))
    db.commit()
    # 改密后旧 token 立即失效；当前浏览器换发一张新会话，避免把自己踢下线
    old_token = request.cookies.get(COOKIE_NAME)
    token = create_session(row, request)
    revoke_user_sessions(row["id"], keep_token=token)
    revoke_session(old_token)
    response.set_cookie(
        COOKIE_NAME, token, max_age=SESSION_TTL,
        httponly=True, secure=True, samesite="lax", path="/",
    )
    return {"ok": True, "note": "其它已登录会话已全部失效"}
