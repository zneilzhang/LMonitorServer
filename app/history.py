"""历史查询接口（architecture.md 4.7，M4 冻结契约）。

GET /api/history/{id}?metric=cpu|mem|rx|tx|hb&from=&to=
GET /api/history/{id}/procs?ts=

数据源选择（4.7）：`to` 落在最近 7 天内走 metrics_raw（source=raw），
否则走 metrics_agg（source=agg）；hb 无聚合表，超过 7 天返回空 points。
降采样：bucket = max(5, ceil(span/600))，raw 按 ts/bucket 分组取均值，
agg 按 minute_ts/bucket 分组再对预聚合列取均值；点数上限 1200，超出则 bucket 翻倍重算。
mem 的 raw 值用 mem_used_kb/mem_total_kb*100（mem_total_kb 为 0 的行参与不了均值，
聚合结果为 NULL 的点直接跳过，避免除零）；agg 直接用 mem_avg。
区间语义统一为闭区间 [from, to]，与 procs 快照接口的 ts <= 目标一致。

聚合结果缓存（性能优化）：
- 桶化聚合（17k 原始点 -> 601 个桶）是纯 CPU 的重复计算，同一 (server_id, metric,
  source, from, to, bucket) 反复查询（页面切指标/重试/多人查看同一区间）都会重算；
- 缓存键带上该服务器对应表的「数据版本」= MAX(ts)：新样本落库后版本变化，自动换键，
  因此缓存命中时结果与直接查询完全一致（不会返回旧数据）；
- LRU 上限 96 条、TTL 60 秒，只保留最近活跃区间，内存有界。
"""
import collections
import threading
import time
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

from .auth import require_user
from .db import get_db
from .http_util import json_response

router = APIRouter(prefix="/api/history", tags=["history"])

RAW_RETENTION_S = 604800      # metrics_raw/procs_raw/heartbeats 保留 7 天
MAX_SPAN_S = 7776000          # 单次查询最大跨度 90 天（同时是 metrics_agg 保留期）
DEFAULT_SPAN_S = 3600         # from/to 缺省：最近 1 小时
MIN_BUCKET_S = 5              # 桶宽下限，与探针 5s 周期一致
BUCKET_TARGET_S = 600         # 期望一张图约 600 个桶
MAX_POINTS = 1200             # 点数硬上限，超出加倍 bucket 重算
PROC_WINDOW_S = 60            # 进程快照容差：目标时刻前 60 秒内
PROC_LIMIT = 5                # 与 ingest 的 Top5 对齐

UNITS = {"cpu": "%", "mem": "%", "rx": "kb/s", "tx": "kb/s", "hb": "次/桶"}

# metrics_raw 原始列 -> 桶内均值表达式
RAW_EXPR = {
    "cpu": "AVG(cpu_pct)",
    "mem": "AVG(CASE WHEN mem_total_kb > 0 THEN mem_used_kb * 100.0 / mem_total_kb END)",
    "rx": "AVG(net_rx_kbps)",
    "tx": "AVG(net_tx_kbps)",
}

# metrics_agg 预聚合列 -> 桶内均值表达式（mem_avg 已是百分比）
AGG_EXPR = {
    "cpu": "AVG(cpu_avg)",
    "mem": "AVG(mem_avg)",
    "rx": "AVG(rx_avg)",
    "tx": "AVG(tx_avg)",
}

RAW_SQL = (
    "SELECT (ts / ?) * ? AS b, {expr} AS v FROM metrics_raw "
    "WHERE server_id = ? AND ts >= ? AND ts <= ? GROUP BY b ORDER BY b"
)
AGG_SQL = (
    "SELECT (minute_ts / ?) * ? AS b, {expr} AS v FROM metrics_agg "
    "WHERE server_id = ? AND minute_ts >= ? AND minute_ts <= ? GROUP BY b ORDER BY b"
)
HB_SQL = (
    "SELECT (ts / ?) * ? AS b, COUNT(*) AS v FROM heartbeats "
    "WHERE server_id = ? AND ts >= ? AND ts <= ? GROUP BY b ORDER BY b"
)


def _fetch_points(db, server_id, metric, source, from_ts, to_ts, bucket):
    """按当前 bucket 取一个指标的全部桶；NULL 值（如 mem 分母为 0）跳过。"""
    if metric == "hb":
        sql, expr = HB_SQL, None
    elif source == "raw":
        sql, expr = RAW_SQL, RAW_EXPR[metric]
    else:
        sql, expr = AGG_SQL, AGG_EXPR[metric]

    sql = sql.format(expr=expr) if expr else sql
    rows = db.execute(sql, (bucket, bucket, server_id, from_ts, to_ts)).fetchall()

    points = []
    for row in rows:
        value = row[1]
        if value is None:
            continue
        points.append([int(row[0]), int(value) if metric == "hb" else round(float(value), 2)])
    return points


def _resolve_range(from_ts, to_ts):
    """补缺省值并校验 from < to、跨度 <= 90 天。"""
    now = int(time.time())
    to_ts = now if to_ts is None else to_ts
    from_ts = (to_ts - DEFAULT_SPAN_S) if from_ts is None else from_ts
    if from_ts >= to_ts:
        raise HTTPException(status_code=400, detail="from 必须小于 to")
    if to_ts - from_ts > MAX_SPAN_S:
        raise HTTPException(status_code=400, detail="查询跨度不能超过 90 天")
    return from_ts, to_ts, now


def _require_server(db, server_id):
    row = db.execute("SELECT 1 FROM servers WHERE id = ?", (server_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="服务器不存在或已被删除")


# ---- 聚合结果缓存（数据版本感知，LRU + TTL） ----
CACHE_MAX = 96
CACHE_TTL_S = 60
_cache_lock = threading.Lock()
_cache = collections.OrderedDict()   # key -> (expire_at, points)

# 数据版本来源：与该指标实际读取的表一致，新数据落库即换键
VERSION_SQL = {
    ("raw", "cpu"): "SELECT MAX(ts) AS v FROM metrics_raw WHERE server_id = ?",
    ("raw", "mem"): "SELECT MAX(ts) AS v FROM metrics_raw WHERE server_id = ?",
    ("raw", "rx"): "SELECT MAX(ts) AS v FROM metrics_raw WHERE server_id = ?",
    ("raw", "tx"): "SELECT MAX(ts) AS v FROM metrics_raw WHERE server_id = ?",
    ("raw", "hb"): "SELECT MAX(ts) AS v FROM heartbeats WHERE server_id = ?",
    ("agg", "cpu"): "SELECT MAX(minute_ts) AS v FROM metrics_agg WHERE server_id = ?",
    ("agg", "mem"): "SELECT MAX(minute_ts) AS v FROM metrics_agg WHERE server_id = ?",
    ("agg", "rx"): "SELECT MAX(minute_ts) AS v FROM metrics_agg WHERE server_id = ?",
    ("agg", "tx"): "SELECT MAX(minute_ts) AS v FROM metrics_agg WHERE server_id = ?",
}


def _data_version(db, server_id, source, metric):
    sql = VERSION_SQL.get((source, metric))
    if sql is None:
        return 0
    row = db.execute(sql, (server_id,)).fetchone()
    return int(row["v"] or 0)


def _cached_points(db, server_id, metric, source, from_ts, to_ts, bucket):
    """命中缓存直接返回同一批点；未命中则计算并写入（键含数据版本，语义不变）。"""
    version = _data_version(db, server_id, source, metric)
    key = (server_id, metric, source, from_ts, to_ts, bucket, version)
    now = time.monotonic()
    with _cache_lock:
        item = _cache.get(key)
        if item is not None and item[0] > now:
            _cache.move_to_end(key)
            return item[1]
        if item is not None:
            _cache.pop(key, None)
    points = _fetch_points(db, server_id, metric, source, from_ts, to_ts, bucket)
    with _cache_lock:
        _cache[key] = (now + CACHE_TTL_S, points)
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)
    return points



@router.get("/{server_id}")
def history(
    server_id: int,
    request: Request,
    metric: str = "cpu",
    from_ts: Optional[int] = Query(None, alias="from"),
    to_ts: Optional[int] = Query(None, alias="to"),
):
    require_user(request)
    if metric not in UNITS:
        raise HTTPException(status_code=400, detail="metric 仅支持 cpu|mem|rx|tx|hb")

    from_ts, to_ts, now = _resolve_range(from_ts, to_ts)
    db = get_db()
    _require_server(db, server_id)

    source = "raw" if to_ts >= now - RAW_RETENTION_S else "agg"
    span = to_ts - from_ts
    bucket = max(MIN_BUCKET_S, (span + BUCKET_TARGET_S - 1) // BUCKET_TARGET_S)

    if source == "agg" and metric == "hb":
        points = []  # hb 无聚合表：raw 已过保留期，历史无可查数据
    else:
        points = _cached_points(db, server_id, metric, source, from_ts, to_ts, bucket)
        while len(points) > MAX_POINTS:
            bucket *= 2
            points = _cached_points(db, server_id, metric, source, from_ts, to_ts, bucket)

    return json_response({
        "server_id": server_id,
        "metric": metric,
        "unit": UNITS[metric],
        "source": source,
        "from": from_ts,
        "to": to_ts,
        "bucket": bucket,
        "points": points,
    })



@router.get("/{server_id}/procs")
def history_procs(
    server_id: int,
    request: Request,
    ts: Optional[int] = Query(None),
):
    """取 procs_raw 中 ts <= 目标时刻的最近一批（同 ts 全量，最多 5 条）。"""
    require_user(request)
    db = get_db()
    _require_server(db, server_id)

    target = int(time.time()) if ts is None else ts
    latest = db.execute(
        "SELECT MAX(ts) AS t FROM procs_raw WHERE server_id = ? AND ts <= ?",
        (server_id, target),
    ).fetchone()["t"]
    if latest is None or target - latest > PROC_WINDOW_S:
        return {"ts": None, "procs": []}

    rows = db.execute(
        "SELECT pid, name, cmd, user, cpu, mem, state FROM procs_raw "
        "WHERE server_id = ? AND ts = ? ORDER BY cpu DESC LIMIT ?",
        (server_id, latest, PROC_LIMIT),
    ).fetchall()
    return json_response({
        "ts": latest,
        "procs": [
            {"pid": r["pid"], "name": r["name"], "cmd": r["cmd"], "user": r["user"],
             "cpu": r["cpu"], "mem": r["mem"], "state": r["state"]}
            for r in rows
        ],
    })

