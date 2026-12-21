"""错误日志采集接口（v1.7）：登录用户手动填写并保存排错记录。"""
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .auth import require_admin, require_user
from .db import get_db
from .http_util import json_response

router = APIRouter(prefix="/api/error-logs", tags=["error-logs"])

# 与前端 errorlog.js 下拉一致：常用类型子集 + 其他
ERROR_LOG_OS = ("windows", "openeuler", "ubuntu", "centos", "macos", "other")
MAX_STAGE = 300
MAX_MESSAGE = 20000


class ErrorLogBody(BaseModel):
    os_type: str
    stage: str
    message: str


def _item(row):
    return {
        "id": row["id"],
        "os_type": row["os_type"],
        "stage": row["stage"],
        "message": row["message"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
    }


@router.get("")
def list_logs(request: Request):
    require_user(request)
    db = get_db()
    rows = db.execute(
        "SELECT * FROM error_logs ORDER BY created_at DESC, id DESC LIMIT 200"
    ).fetchall()
    total = db.execute("SELECT COUNT(*) AS n FROM error_logs").fetchone()["n"]
    return json_response({"items": [_item(r) for r in rows], "total": total})



@router.post("")
def create_log(body: ErrorLogBody, request: Request):
    user = require_admin(request)
    os_type = (body.os_type or "").strip()
    stage = (body.stage or "").strip()
    message = (body.message or "").strip()
    if os_type not in ERROR_LOG_OS:
        raise HTTPException(status_code=400, detail="操作系统类型不合法")
    if not stage:
        raise HTTPException(status_code=400, detail="请填写执行阶段描述")
    if len(stage) > MAX_STAGE:
        raise HTTPException(status_code=400, detail="执行阶段描述过长（最多 %d 字）" % MAX_STAGE)
    if not message:
        raise HTTPException(status_code=400, detail="请填写错误信息")
    if len(message) > MAX_MESSAGE:
        raise HTTPException(status_code=400, detail="错误信息过长（最多 %d 字）" % MAX_MESSAGE)
    now = int(time.time())
    db = get_db()
    cur = db.execute(
        "INSERT INTO error_logs (os_type, stage, message, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (os_type, stage, message, user["username"], now),
    )
    db.commit()
    row = db.execute("SELECT * FROM error_logs WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _item(row)


@router.delete("/{log_id}")
def delete_log(log_id: int, request: Request):
    require_admin(request)
    db = get_db()
    cur = db.execute("DELETE FROM error_logs WHERE id = ?", (log_id,))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="记录不存在")
    db.commit()
    return {"ok": True}
