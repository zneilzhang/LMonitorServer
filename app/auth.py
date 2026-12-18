"""认证接口：登录、退出、当前用户、修改密码。"""
import time

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from .db import get_db
from .security import (COOKIE_NAME, LOCK_SECONDS, LOCK_THRESHOLD, SESSION_TTL,
                       hash_password, make_token, parse_token, verify_password)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginBody(BaseModel):
    username: str
    password: str


class PasswordBody(BaseModel):
    old_password: str
    new_password: str


def current_user(request: Request):
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    uid = parse_token(token)
    if not uid:
        return None
    row = get_db().execute(
        "SELECT id, username, last_login_at FROM users WHERE id = ?", (uid,)
    ).fetchone()
    return row


def require_user(request: Request):
    user = current_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="unauthorized")
    return user


@router.post("/login")
def login(body: LoginBody, response: Response):
    db = get_db()
    now = int(time.time())
    username = body.username.strip()
    row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

    if row and row["locked_until"] and row["locked_until"] > now:
        raise HTTPException(status_code=429, detail="尝试次数过多，请 10 分钟后再试")

    if row is None or not verify_password(body.password, row["password_hash"]):
        if row is not None:
            failed = row["failed_count"] + 1
            locked = now + LOCK_SECONDS if failed >= LOCK_THRESHOLD else None
            db.execute("UPDATE users SET failed_count = ?, locked_until = ? WHERE id = ?",
                       (0 if locked else failed, locked, row["id"]))
            db.commit()
        raise HTTPException(status_code=401, detail="账号或密码错误")

    db.execute("UPDATE users SET failed_count = 0, locked_until = NULL, last_login_at = ? "
               "WHERE id = ?", (now, row["id"]))
    db.commit()

    response.set_cookie(
        COOKIE_NAME, make_token(row["id"]), max_age=SESSION_TTL,
        httponly=True, secure=True, samesite="lax", path="/",
    )
    return {"ok": True, "username": row["username"]}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def me(request: Request):
    user = require_user(request)
    return {"id": user["id"], "username": user["username"],
            "last_login_at": user["last_login_at"]}


@router.post("/password")
def change_password(body: PasswordBody, request: Request):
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
    return {"ok": True}
