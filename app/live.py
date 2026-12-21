"""实时看板接口：全量快照、单机详情、轻量心跳。

status 为实时计算值不落库（architecture.md 11.3）：
type IN ('harmonyos','android') -> not_instrumented；key_hash 为空 -> no_key；
now - last_seen <= 15s -> online；其余（含 last_seen 为空）-> offline。
响应字段为白名单，绝不含 key_hash / key_prefix 等密钥信息。
"""
import time

from fastapi import APIRouter, HTTPException, Request

from .auth import require_user
from .db import get_db, parse_roles
from .http_util import json_response

router = APIRouter(prefix="/api/live", tags=["live"])

ONLINE_WINDOW_S = 15
NOT_INSTRUMENTED_TYPES = ("harmonyos", "android")  # 本期仅登记，不采集指标

METRIC_COLUMNS = (
    "ts", "uptime_s", "cpu_pct", "cpu_cores",
    "load1", "load5", "load15",
    "mem_total_kb", "mem_used_kb", "net_rx_kbps", "net_tx_kbps",
)

LIVE_JOIN = (
    "FROM servers s "
    "LEFT JOIN server_meta sm ON sm.server_id = s.id "
    "LEFT JOIN metrics_raw m ON m.server_id = s.id "
    "  AND m.ts = (SELECT MAX(ts) FROM metrics_raw WHERE server_id = s.id) "
)


def _status(row_type, key_hash, last_seen, now):
    if row_type in NOT_INSTRUMENTED_TYPES:
        return "not_instrumented"
    if not key_hash:
        return "no_key"
    if last_seen is not None and now - last_seen <= ONLINE_WINDOW_S:
        return "online"
    return "offline"


def _metrics(row, prefix=""):
    """metrics_raw 行 -> 前端结构；无采样返回 None（前端渲染"等待数据"）。"""
    def col(name):
        return row[prefix + name]
    if col("ts") is None:
        return None
    return {
        "ts": col("ts"),
        "uptime_seconds": col("uptime_s"),
        "cpu_pct": col("cpu_pct"),
        "cpu_cores": col("cpu_cores"),
        "load": [col("load1"), col("load5"), col("load15")],
        "mem_total_kb": col("mem_total_kb"),
        "mem_used_kb": col("mem_used_kb"),
        "net_rx_kbps": col("net_rx_kbps"),
        "net_tx_kbps": col("net_tx_kbps"),
    }


def _card(row, now):
    """看板卡片结构：白名单字段。"""
    return {
        "id": row["id"],
        "name": row["name"],
        "ip": row["ip"],
        "type": row["type"],
        "status": _status(row["type"], row["key_hash"], row["last_seen"], now),
        "last_seen": row["last_seen"],
        "roles": parse_roles(row["roles"]),
        "hostname": row["hostname"],
        "os": row["os"],
        "kernel": row["kernel"],
        "cpu_arch": row["cpu_arch"],
        "cpu_model": row["cpu_model"],
        "cpu_vendor": row["cpu_vendor"],
        "probe_version": row["probe_version"],
        "metrics": _metrics(row, "m_"),
    }


def _fetch_live(server_id):
    row = get_db().execute(
        "SELECT " + LIVE_COLUMNS + " " + LIVE_JOIN + "WHERE s.id = ?",
        (server_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="服务器不存在或已被删除")
    return row


LIVE_COLUMNS = (
    "s.id, s.name, s.ip, s.type, s.key_hash, s.last_seen, s.roles, "
    "sm.hostname, sm.os, sm.kernel, "
    "sm.cpu_model, sm.cpu_vendor, sm.cpu_arch, sm.probe_version, "
    + ", ".join("m.%s AS m_%s" % (c, c) for c in METRIC_COLUMNS)
)


def live_payload():
    """全量快照payload（/api/live 与首屏内联 window.__BOOT__ 共用同一实现）。"""
    now = int(time.time())
    rows = get_db().execute(
        "SELECT " + LIVE_COLUMNS + " " + LIVE_JOIN + "ORDER BY s.id"
    ).fetchall()
    return {"ts": now, "servers": [_card(row, now) for row in rows]}


@router.get("")
def live(request: Request):
    require_user(request)
    return json_response(live_payload())



@router.get("/{server_id}")
def live_detail(server_id: int, request: Request):
    require_user(request)
    now = int(time.time())
    row = _fetch_live(server_id)
    card = _card(row, now)

    db = get_db()
    latest = db.execute(
        "SELECT MAX(ts) AS t FROM procs_raw WHERE server_id = ?", (server_id,)
    ).fetchone()["t"]
    procs = []
    if latest is not None:
        procs = [
            {"pid": p["pid"], "name": p["name"], "cmd": p["cmd"], "user": p["user"],
             "cpu": p["cpu"], "mem": p["mem"], "state": p["state"]}
            for p in db.execute(
                "SELECT pid, name, cmd, user, cpu, mem, state FROM procs_raw "
                "WHERE server_id = ? AND ts = ? ORDER BY cpu DESC",
                (server_id, latest),
            ).fetchall()
        ]

    return json_response({"server": card, "metrics": card.pop("metrics"), "procs": procs})



@router.get("/{server_id}/pulse")
def pulse(server_id: int, request: Request):
    require_user(request)
    row = get_db().execute(
        "SELECT last_seen FROM servers WHERE id = ?", (server_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="服务器不存在或已被删除")

    now = int(time.time())
    last_seen = row["last_seen"]
    online = last_seen is not None and now - last_seen <= ONLINE_WINDOW_S
    return json_response({"ts": now, "last_seen": last_seen, "online": online})

