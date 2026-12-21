"""外网快照展示（FR-A27～A39）：分组数据、详情、趋势与离线判定。

离线判定（2026-12-21 确认，Q-09）：
- 服务器级：以站点 latest_seq 为基准，`latest_seq - last_seen_seq >= 20`（连续 20 个包未出现）
  或 `latest_snapshot_ts - last_seen_snapshot_ts > 48h`，二者先到者为准；
- 中间态：未触发上面任一条件但连续 1..19 个包未出现 → `missing`（快照缺失），
  不当成在线，也不立即判离线；
- 站点级：`now - last_snapshot_ts > site_stale_hours` → 整组 `data_stale`
  （外网可能已停止打包或介质未送达）。
服务器级包数与时长都按快照时间轴算，不使用内网导入时间（FR-A38）。
"""
import json
import time

from fastapi import APIRouter, HTTPException, Query, Request

from .auth import require_user
from .config import get as cfg_get
from .db import get_db, parse_roles
from .http_util import json_response

router = APIRouter(prefix="/api/external", tags=["external"])

RANGE_SECONDS = {"24h": 86400, "7d": 7 * 86400}
MAX_TREND_POINTS = 500


def offline_rules():
    return {
        "offline_pack_threshold": cfg_get("ferry.offline_pack_threshold"),
        "offline_hours": cfg_get("ferry.offline_hours"),
        "site_stale_hours": cfg_get("ferry.site_stale_hours"),
    }


def _site_rows():
    return get_db().execute(
        "SELECT * FROM ferry_sites WHERE role = 'external' AND enabled = 1 "
        "ORDER BY site_name"
    ).fetchall()


def _servers_with_metrics(site_key):
    return get_db().execute(
        "SELECT e.*, r.snapshot_ts AS m_ts, r.cpu_avg, r.cpu_max, r.mem_avg, r.mem_max, "
        "r.load1, r.load5, r.load15, r.rx_kbps, r.tx_kbps, r.uptime_s "
        "FROM ext_servers e LEFT JOIN ext_metrics_raw r "
        "  ON r.site_key = e.site_key AND r.ext_id = e.ext_id "
        " AND r.snapshot_ts = (SELECT MAX(snapshot_ts) FROM ext_metrics_raw "
        "                       WHERE site_key = e.site_key AND ext_id = e.ext_id) "
        "WHERE e.site_key = ? ORDER BY e.name",
        (site_key,),
    ).fetchall()


def _metrics(row):
    if row["m_ts"] is None:
        return None
    return {
        "ts": row["m_ts"],
        "cpu_pct": row["cpu_avg"],
        "cpu_max": row["cpu_max"],
        "mem_pct": row["mem_avg"],
        "mem_max": row["mem_max"],
        "load": [row["load1"], row["load5"], row["load15"]],
        "net_rx_kbps": row["rx_kbps"],
        "net_tx_kbps": row["tx_kbps"],
        "uptime_seconds": row["uptime_s"],
    }


def _status(site, row, now):
    """返回 (status, reason, missed_packs, hours_since)。status ∈ online/offline/missing。"""
    threshold = site["offline_pack_threshold"]
    hours_limit = site["offline_hours"]
    latest_seq = int(site["latest_seq"] or 0)
    last_seq = row["last_seen_seq"]
    missed = max(0, latest_seq - int(last_seq)) if last_seq is not None else latest_seq
    site_ts = site["last_snapshot_ts"] or 0
    seen_ts = row["last_seen_snapshot_ts"] or 0
    hours_since = max(0.0, (site_ts - seen_ts) / 3600.0) if seen_ts else None

    if last_seq is None:
        return "offline", "自首次导入以来从未出现在快照中", missed, None
    if missed >= threshold:
        return ("offline",
                "连续 %d 个包未出现（阈值 %d 个包）" % (missed, threshold),
                missed, hours_since)
    if hours_since is not None and hours_since > hours_limit:
        return ("offline",
                "距最后出现已 %.1f 小时（阈值 %d 小时）" % (hours_since, hours_limit),
                missed, hours_since)
    if missed >= 1:
        return ("missing",
                "快照缺失（%d 个包 / 距最后出现 %s 小时）"
                % (missed, "—" if hours_since is None else "%.1f" % hours_since),
                missed, hours_since)
    return (row["last_status"] or "offline", "快照内状态", missed, hours_since)


def _server_item(site, row, now):
    status, reason, missed, hours_since = _status(site, row, now)
    meta = {}
    if row["meta_json"]:
        try:
            meta = json.loads(row["meta_json"])
        except ValueError:
            meta = {}
    return {
        "id": row["id"],
        "site_key": row["site_key"],
        "ext_id": row["ext_id"],
        "name": row["name"],
        "ip": row["ip"],
        "type": row["type"],
        "roles": parse_roles(row["roles"]),
        "status": status,
        "status_reason": reason,
        "snapshot_status": row["last_status"],
        "missed_packs": missed,
        "hours_since_seen": None if hours_since is None else round(hours_since, 1),
        "last_seen_seq": row["last_seen_seq"],
        "last_seen_snapshot_ts": row["last_seen_snapshot_ts"],
        "data_cutoff_ts": row["last_seen_snapshot_ts"],
        "probe_version": row["probe_version"],
        "os": meta.get("os"),
        "kernel": meta.get("kernel"),
        "cpu_arch": meta.get("cpu_arch"),
        "cpu_model": meta.get("cpu_model"),
        "metrics": _metrics(row),
        "can_operate": False,
        "operate_hint": "外网服务器与内网无网络路径，请在外网侧 LMonitorServer 操作",
    }


def _site_item(site, now):
    rows = _servers_with_metrics(site["site_key"])
    items = [_server_item(site, row, now) for row in rows]
    stale_hours = site["site_stale_hours"]
    stale = bool(site["last_snapshot_ts"] and
                 now - site["last_snapshot_ts"] > stale_hours * 3600)
    counts = {"online": 0, "offline": 0, "missing": 0}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {
        "site_key": site["site_key"],
        "site_name": site["site_name"],
        "latest_seq": site["latest_seq"],
        "last_snapshot_ts": site["last_snapshot_ts"],
        "last_import_ts": site["last_import_ts"],
        "offline_pack_threshold": site["offline_pack_threshold"],
        "offline_hours": site["offline_hours"],
        "site_stale_hours": site["site_stale_hours"],
        "data_stale": stale,
        "stale_reason": ("外网可能已停止打包或介质未送达" if stale else None),
        "server_count": len(items),
        "online_count": counts["online"],
        "offline_count": counts["offline"],
        "missing_count": counts["missing"],
        "servers": items,
    }


def external_live_payload():
    """外网分组快照 payload（/api/external/live 与首屏内联 window.__BOOT__ 共用）。"""
    now = int(time.time())
    sites = [_site_item(site, now) for site in _site_rows()]
    rules = offline_rules()
    last_import = max([s["last_import_ts"] or 0 for s in sites] or [0]) or None
    return {"ts": now, "is_snapshot": True, "offline_rules": rules,
            "offline_pack_threshold": rules["offline_pack_threshold"],
            "offline_hours": rules["offline_hours"],
            "site_stale_hours": rules["site_stale_hours"],
            "last_import_ts": last_import,
            "has_data": bool(sites), "sites": sites}


@router.get("/live")
def external_live(request: Request):
    """外网分组快照：内网看板把本接口与 /api/live 分别渲染，不做数量相加（FR-A31）。"""
    require_user(request)
    return json_response(external_live_payload())



def _site_or_404(site_key):
    row = get_db().execute(
        "SELECT * FROM ferry_sites WHERE site_key = ? AND role = 'external'",
        (site_key,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="站点不存在或尚未导入快照")
    return row


def _server_row(server_id):
    """兼容前端用 ext_id（如 srv-1）或自增 id 访问详情/趋势。"""
    text = str(server_id)
    db = get_db()
    row = db.execute("SELECT * FROM ext_servers WHERE ext_id = ?", (text,)).fetchone()
    if row is None and text.isdigit():
        row = db.execute("SELECT * FROM ext_servers WHERE id = ?", (int(text),)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="外网服务器不存在")
    return row


@router.get("/servers/{server_id}")
def external_detail(server_id: str, request: Request):
    require_user(request)
    now = int(time.time())
    base_row = _server_row(server_id)
    site = _site_or_404(base_row["site_key"])
    full = get_db().execute(
        "SELECT e.*, r.snapshot_ts AS m_ts, r.cpu_avg, r.cpu_max, r.mem_avg, r.mem_max, "
        "r.load1, r.load5, r.load15, r.rx_kbps, r.tx_kbps, r.uptime_s "
        "FROM ext_servers e LEFT JOIN ext_metrics_raw r "
        "  ON r.site_key = e.site_key AND r.ext_id = e.ext_id "
        " AND r.snapshot_ts = (SELECT MAX(snapshot_ts) FROM ext_metrics_raw "
        "                       WHERE site_key = e.site_key AND ext_id = e.ext_id) "
        "WHERE e.id = ?", (base_row["id"],)
    ).fetchone()
    item = _server_item(site, full, now)
    pkg = get_db().execute(
        "SELECT * FROM ferry_packages WHERE site_key = ? AND seq = ? ORDER BY imported_at DESC "
        "LIMIT 1", (site["site_key"], item["last_seen_seq"] or 0)).fetchone()
    item["package"] = None if pkg is None else {
        "seq": pkg["seq"], "snapshot_ts": pkg["snapshot_ts"],
        "imported_at": pkg["imported_at"], "signer_key_id": pkg["signer_key_id"],
        "file_name": pkg["file_name"],
    }
    item["site"] = {"site_key": site["site_key"], "site_name": site["site_name"],
                    "last_import_ts": site["last_import_ts"],
                    "latest_seq": site["latest_seq"],
                    "data_stale": bool(site["last_snapshot_ts"] and
                                       now - site["last_snapshot_ts"]
                                       > site["site_stale_hours"] * 3600)}
    item["note"] = "外网快照只读；本侧不提供快捷登录与探针管理（无网络路径）"
    return json_response({"server": item, "metrics": item.get("metrics")})



@router.get("/servers/{server_id}/trend")
def external_trend(server_id: str, request: Request, range: str = Query("24h")):
    """快照趋势：粒度为 1 个快照包，点稀疏时不插值（FR-A30/A33）。"""
    require_user(request)
    if range not in RANGE_SECONDS:
        raise HTTPException(status_code=400, detail="range 只能是 24h 或 7d")
    server = _server_row(server_id)
    site = _site_or_404(server["site_key"])
    anchor = site["last_snapshot_ts"] or int(time.time())
    since = anchor - RANGE_SECONDS[range]
    rows = get_db().execute(
        "SELECT snapshot_ts, cpu_avg, cpu_max, mem_avg, mem_max, load1, rx_kbps, tx_kbps, "
        "uptime_s FROM ext_metrics_raw WHERE site_key = ? AND ext_id = ? AND snapshot_ts >= ? "
        "ORDER BY snapshot_ts LIMIT ?",
        (server["site_key"], server["ext_id"], since, MAX_TREND_POINTS),
    ).fetchall()
    points = [{
        "ts": row["snapshot_ts"], "snapshot_ts": row["snapshot_ts"],
        "cpu_avg": row["cpu_avg"], "cpu_max": row["cpu_max"],
        "mem_avg": row["mem_avg"], "mem_max": row["mem_max"],
        "load1": row["load1"], "rx_kbps": row["rx_kbps"], "tx_kbps": row["tx_kbps"],
        "uptime_s": row["uptime_s"],
        "metrics": {
            "ts": row["snapshot_ts"], "cpu_pct": row["cpu_avg"], "cpu_max": row["cpu_max"],
            "mem_pct": row["mem_avg"], "mem_max": row["mem_max"],
            "net_rx_kbps": row["rx_kbps"], "net_tx_kbps": row["tx_kbps"],
            "uptime_seconds": row["uptime_s"],
        },
    } for row in rows]
    return json_response({
        "site_key": server["site_key"], "ext_id": server["ext_id"],
        "server_id": server["id"], "range": range, "granularity": "snapshot",
        "anchor_ts": anchor, "from": since, "to": anchor,
        "points": points,
        "empty": not points,
        "empty_text": "该区间暂无快照点（快照粒度，不插值）" if not points else None,
    })

