"""后台任务：分钟聚合、保留清理、每日备份、任务状态（architecture.md 第 5 节）。

离线检测不设独立任务：服务器状态由读接口（/api/live 等）按 architecture.md 11.3
实时计算（now - last_seen <= 15s），避免任务与请求两套判定不一致，故此处不实现。

调度方式：app.main.lifespan 调用 start_jobs() 用 asyncio.create_task 起三个循环，
进程关闭时 await stop_jobs(...) 取消。SQLite 操作一律 asyncio.to_thread 放线程，
事件循环里不做同步长事务；单个任务异常被独立捕获，不会影响其它任务与主进程。
异常写 /opt/lmonitorserver/logs/jobs.log（目录不存在则创建，写入失败忽略），并更新内存状态，
GET /api/jobs/status 返回 last_run/last_ok/last_error/runs（进程重启后归零，不落库）。

运维/自检：直接调用 agg_once() / cleanup_once() / backup_once()，或 run_job(name)，
不暴露 HTTP 触发接口（超出 4.7 契约）。
"""
import asyncio
import glob
import os
import sqlite3
import threading
import time
import traceback

from fastapi import APIRouter, Request

from .auth import require_user
from . import config
from .db import DB_PATH, connect, get_db
from .http_util import json_response

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

AGG_INTERVAL_S = 60              # 分钟聚合周期
CLEANUP_INTERVAL_S = 3600        # 保留清理周期
BACKUP_INTERVAL_S = 86400        # 每日备份周期
BACKUP_START_DELAY_S = 60        # 备份启动后先等 60s，不立即跑
CLEANUP_START_DELAY_S = 30       # 清理错开启动瞬间，避免与建库/首个请求争锁
FERRY_TICK_S = 60                # 外网自动打包检查周期（按分钟对齐）
OPS_CLEAN_INTERVAL_S = 60        # 会话/一次性令牌清理周期

RAW_RETENTION_S = 604800         # metrics_raw/procs_raw/heartbeats：7 天
AGG_RETENTION_S = 7776000        # metrics_agg：90 天（按 minute_ts）
DELETE_BATCH = 5000              # 分批删除，避免长事务锁库
BACKUP_KEEP = 7                  # 备份只保留最近 7 份
PROBE_TASK_RETENTION_S = 90 * 86400    # 探针任务保留 90 天（需求 5.8）
QUARANTINE_RETENTION_S = 7 * 86400     # 失败包隔离区保留 7 天（FR-A42）

BACKUP_DIR = os.environ.get("LMONITORSERVER_BACKUP_DIR", "/opt/lmonitorserver/backup")
LOG_PATH = os.environ.get("LMONITORSERVER_JOBS_LOG", "/opt/lmonitorserver/logs/jobs.log")
FERRY_DIR = os.environ.get("LMONITORSERVER_FERRY_DIR", "/opt/lmonitorserver/data/ferry")

# ---- 任务内存状态（模块级 dict + 锁，不落库） ----
JOB_NAMES = ("agg", "cleanup", "backup")
_state_lock = threading.Lock()
_state = {
    name: {"name": name, "last_run": None, "last_ok": None, "last_error": None, "runs": 0}
    for name in JOB_NAMES
}


def _mark_started(name, ts):
    with _state_lock:
        item = _state[name]
        item["runs"] += 1
        item["last_run"] = ts


def _mark_ok(name, ts):
    with _state_lock:
        item = _state[name]
        item["last_ok"] = ts
        item["last_error"] = None


def _mark_failed(name, exc):
    with _state_lock:
        _state[name]["last_error"] = "%s: %s" % (type(exc).__name__, exc)


def status_snapshot():
    """{'jobs': [{name,last_run,last_ok,last_error,runs}, ...]}，顺序固定。"""
    with _state_lock:
        return {"jobs": [dict(_state[name]) for name in JOB_NAMES]}


def _log(message):
    """写任务日志；目录缺失则创建，任何写入失败都忽略（不能因为日志挂掉任务）。"""
    line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


# ---- 分钟聚合 ----
AGG_SELECT_SQL = (
    "SELECT server_id, COUNT(*) AS samples, "
    "AVG(cpu_pct) AS cpu_avg, MAX(cpu_pct) AS cpu_max, "
    "AVG(CASE WHEN mem_total_kb > 0 THEN mem_used_kb * 100.0 / mem_total_kb END) AS mem_avg, "
    "MAX(CASE WHEN mem_total_kb > 0 THEN mem_used_kb * 100.0 / mem_total_kb END) AS mem_max, "
    "AVG(net_rx_kbps) AS rx_avg, AVG(net_tx_kbps) AS tx_avg, "
    "MAX(uptime_s) AS uptime_max "
    "FROM metrics_raw WHERE ts >= ? AND ts < ? GROUP BY server_id"
)

AGG_UPSERT_SQL = (
    "INSERT INTO metrics_agg (server_id, minute_ts, cpu_avg, cpu_max, mem_avg, mem_max, "
    "rx_avg, tx_avg, uptime_max, samples) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
    "ON CONFLICT(server_id, minute_ts) DO UPDATE SET "
    "cpu_avg = excluded.cpu_avg, cpu_max = excluded.cpu_max, "
    "mem_avg = excluded.mem_avg, mem_max = excluded.mem_max, "
    "rx_avg = excluded.rx_avg, tx_avg = excluded.tx_avg, "
    "uptime_max = excluded.uptime_max, samples = excluded.samples"
)


def agg_once(now=None):
    """聚合上一完整分钟 [m, m+60) 的 raw 数据；UPSERT 幂等，可重复执行。"""
    current = int(time.time()) if now is None else int(now)
    minute = current - current % 60 - 60

    conn = connect()
    try:
        rows = conn.execute(AGG_SELECT_SQL, (minute, minute + 60)).fetchall()
        payload = [
            (r["server_id"], minute, r["cpu_avg"], r["cpu_max"], r["mem_avg"], r["mem_max"],
             r["rx_avg"], r["tx_avg"], r["uptime_max"], r["samples"])
            for r in rows
        ]
        conn.executemany(AGG_UPSERT_SQL, payload)
        conn.commit()
    finally:
        conn.close()

    return {"minute_ts": minute, "servers": len(payload),
            "samples": sum(row[9] for row in payload)}


# ---- 保留清理 ----
# sqlite3 的 DELETE ... LIMIT 依赖编译选项（SQLITE_ENABLE_UPDATE_DELETE_LIMIT），
# 某些发行版未开启；首次执行时探测，不支持则回退到「主键元组 IN 子查询」写法。
_delete_limit_support = None  # None=未探测, True/False=已知


def _delete_batch(conn, table, key_columns, ts_column, cutoff):
    """分批删到干净，返回删除总行数。"""
    global _delete_limit_support
    keys = ", ".join(key_columns)
    fallback_sql = (
        "DELETE FROM %(t)s WHERE (%(k)s) IN "
        "(SELECT %(k)s FROM %(t)s WHERE %(ts)s < ? LIMIT %(n)d)"
        % {"t": table, "k": keys, "ts": ts_column, "n": DELETE_BATCH}
    )
    limit_sql = "DELETE FROM %s WHERE %s < ? LIMIT %d" % (table, ts_column, DELETE_BATCH)

    total = 0
    while True:
        deleted = None
        if _delete_limit_support is not False:
            try:
                deleted = conn.execute(limit_sql, (cutoff,)).rowcount
                _delete_limit_support = True
            except sqlite3.OperationalError as exc:
                if "LIMIT" not in str(exc):
                    raise
                _delete_limit_support = False
        if deleted is None:
            deleted = conn.execute(fallback_sql, (cutoff,)).rowcount

        conn.commit()
        total += deleted
        if deleted < DELETE_BATCH:
            return total


def cleanup_once(now=None):
    """raw/procs/heartbeats 删 7 天前，agg 删 90 天前；每批 5000 行。

    v2.0 扩展（FR-A40/A41/A43、FR-B18）：
    - ext_metrics_raw 按 snapshot_ts 保留 7 天，ext_metrics_agg 按 day_ts 保留 90 天；
    - ferry_imports 与 login_audit 按配置保留（导入记录最少保留最近 30 天成功记录）；
    - probe_tasks/probe_task_items 保留 90 天；隔离区文件保留 7 天。
    """
    current = int(time.time()) if now is None else int(now)
    raw_cutoff = current - RAW_RETENTION_S
    agg_cutoff = current - AGG_RETENTION_S
    cfg = config.get_all()
    import_cutoff = current - max(cfg["ferry.import_retain_days"], 30) * 86400
    audit_cutoff = current - cfg["ops.audit_retain_days"] * 86400
    task_cutoff = current - PROBE_TASK_RETENTION_S

    conn = connect()
    try:
        removed = {
            "metrics_raw": _delete_batch(conn, "metrics_raw", ("server_id", "ts"), "ts", raw_cutoff),
            "procs_raw": _delete_batch(conn, "procs_raw", ("server_id", "ts", "pid"), "ts", raw_cutoff),
            "heartbeats": _delete_batch(conn, "heartbeats", ("server_id", "ts"), "ts", raw_cutoff),
            "metrics_agg": _delete_batch(conn, "metrics_agg", ("server_id", "minute_ts"),
                                         "minute_ts", agg_cutoff),
            "ext_metrics_raw": _delete_batch(conn, "ext_metrics_raw",
                                             ("site_key", "ext_id", "snapshot_ts"),
                                             "snapshot_ts", raw_cutoff),
            "ext_metrics_agg": _delete_batch(conn, "ext_metrics_agg",
                                             ("site_key", "ext_id", "day_ts"),
                                             "day_ts", agg_cutoff),
            "ferry_imports": _delete_rows(conn, "ferry_imports", "created_at", import_cutoff),
            "login_audit": _delete_rows(conn, "login_audit", "ts", audit_cutoff),
        }
        old_tasks = conn.execute(
            "SELECT id FROM probe_tasks WHERE created_at < ?", (task_cutoff,)
        ).fetchall()
        for row in old_tasks:
            conn.execute("DELETE FROM probe_task_items WHERE task_id = ?", (row["id"],))
            conn.execute("DELETE FROM probe_tasks WHERE id = ?", (row["id"],))
        conn.commit()
        removed["probe_tasks"] = len(old_tasks)
    finally:
        conn.close()
    removed["quarantine_files"] = _prune_dir(os.path.join(FERRY_DIR, "quarantine"),
                                             QUARANTINE_RETENTION_S, current)
    _prune_outbox_files(cfg, current)
    return removed


def _delete_rows(conn, table, ts_column, cutoff):
    """按时间列直接删（这些表行数有限，单条 DELETE 即可，不需要分批）。"""
    cur = conn.execute("DELETE FROM %s WHERE %s < ?" % (table, ts_column), (cutoff,))
    conn.commit()
    return cur.rowcount


def _prune_dir(path, max_age_s, now):
    """删除目录下 mtime 早于 max_age_s 的文件，返回删除个数。"""
    removed = 0
    if not os.path.isdir(path):
        return removed
    for name in os.listdir(path):
        full = os.path.join(path, name)
        try:
            if os.path.isfile(full) and now - os.path.getmtime(full) > max_age_s:
                os.remove(full)
                removed += 1
        except OSError:
            pass
    return removed


def _prune_outbox_files(cfg, now):
    """外网 outbox 兜底清理：数量或天数先到即删（正常在打包后已清理）。"""
    from . import ferry  # 延迟导入，避免模块加载顺序问题

    if config.site_mode() != "external":
        return
    try:
        ferry._prune_outbox(cfg)
    except Exception:
        pass


# ---- 每日备份 ----
def _prune_backups():
    """只保留最近 BACKUP_KEEP 份 lmonitorserver-*.db（文件名按日期排序即时间序）。"""
    files = sorted(glob.glob(os.path.join(BACKUP_DIR, "lmonitorserver-*.db")))
    removed = []
    for path in files[:-BACKUP_KEEP]:
        try:
            os.remove(path)
            removed.append(os.path.basename(path))
        except OSError:
            pass
    return removed


def backup_once(now=None):
    """用 sqlite3 连接对象的 backup() 做在线备份，不阻塞写库、不需要停服务。"""
    current = int(time.time()) if now is None else int(now)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d", time.localtime(current))
    target = os.path.join(BACKUP_DIR, "lmonitorserver-%s.db" % stamp)

    source = sqlite3.connect(DB_PATH, timeout=15)
    try:
        dest = sqlite3.connect(target, timeout=15)
        try:
            source.backup(dest)
        finally:
            dest.close()
    finally:
        source.close()

    removed = _prune_backups()
    return {"path": target, "removed": removed}


# ---- 任务执行与调度 ----
JOB_FUNCS = {"agg": agg_once, "cleanup": cleanup_once, "backup": backup_once}


def _execute(name, func):
    """同步执行一次并记录状态；异常写日志后继续上抛给调用方。"""
    started = int(time.time())
    _mark_started(name, started)
    try:
        result = func()
    except Exception as exc:  # 单任务失败不影响其它任务
        _mark_failed(name, exc)
        _log("%s ERROR\n%s" % (name, traceback.format_exc().strip()))
        raise
    _mark_ok(name, int(time.time()))
    return result


def run_job(name):
    """运维/自检手动触发一次（同步，带状态记录）；不暴露 HTTP 接口。"""
    return _execute(name, JOB_FUNCS[name])


async def _run_loop(name, func, interval_s, startup_delay_s=0):
    """周期循环：先等 startup_delay_s，之后「跑一次 + 睡 interval_s」，异常永不退出。"""
    if startup_delay_s > 0:
        await asyncio.sleep(startup_delay_s)
    while True:
        try:
            await asyncio.to_thread(_execute, name, func)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass  # 已在 _execute 中写日志并记录 last_error
        await asyncio.sleep(interval_s)


# ---- 外网自动打包（FR-A1/A6/A8） ----
def _set_setting(key, value):
    # 复用线程内连接（原先每次新建连接并重发 4 条 PRAGMA），任务循环每分钟调用多次
    conn = get_db()
    conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    conn.commit()


def _get_setting(key, default=""):
    row = get_db().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else default


def ferry_pack_tick(now=None):
    """每分钟检查是否到打包时点；失败写 jobs.log 并记录到最后一次错误（页面可见）。"""
    from . import ferry  # 延迟导入：ferry 依赖 config/db，不与 jobs 形成环

    if config.site_mode() != "external":
        return None
    cfg = config.get_all()
    if not cfg["ferry.pack_enabled"] or cfg["ferry.pack_interval"] == "off":
        return None
    if not cfg["ferry.site_key"]:
        return None
    current = int(time.time()) if now is None else int(now)
    lt = time.localtime(current)
    if cfg["ferry.pack_interval"] == "hour":
        if lt.tm_min != cfg["ferry.pack_minute"]:
            return None
        slot = time.strftime("%Y%m%d%H", lt)
    else:
        if lt.tm_hour != cfg["ferry.pack_hour"] or lt.tm_min != cfg["ferry.pack_minute"]:
            return None
        slot = time.strftime("%Y%m%d", lt)
    if _get_setting("ferry.last_pack_slot") == slot:
        return None
    _set_setting("ferry.last_pack_slot", slot)  # 先占位，避免同一时点重复打包
    _set_setting("ferry.last_pack_attempt", str(current))
    try:
        result = ferry.build_package()
        _set_setting("ferry.last_pack_error", "")
        _set_setting("ferry.last_pack_ok", str(current))
        return result
    except Exception as exc:
        message = "%s: %s" % (type(exc).__name__, exc)
        _set_setting("ferry.last_pack_error", message[:300])
        _log("ferry_pack ERROR %s" % message)
        return None


async def _ferry_loop():
    while True:
        try:
            await asyncio.to_thread(ferry_pack_tick)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(FERRY_TICK_S)


async def _ops_loop():
    """内存态清理：过期 Web SSH pending 会话、RDP 一次性令牌、过期会话行（P2-R04）。"""
    while True:
        try:
            from . import ops_ssh
            from .auth import cleanup_sessions

            ops_ssh.cleanup_ops_state()
            cleanup_sessions()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(OPS_CLEAN_INTERVAL_S)


def start_jobs():
    """在运行中的事件循环里启动后台任务，返回任务列表（交给 stop_jobs）。"""
    return [
        # 聚合立即跑一次：补上进程启动前那一分钟（UPSERT 幂等，重复跑无副作用）
        asyncio.create_task(_run_loop("agg", agg_once, AGG_INTERVAL_S), name="lmonitorserver-agg"),
        asyncio.create_task(
            _run_loop("cleanup", cleanup_once, CLEANUP_INTERVAL_S, CLEANUP_START_DELAY_S),
            name="lmonitorserver-cleanup",
        ),
        asyncio.create_task(
            _run_loop("backup", backup_once, BACKUP_INTERVAL_S, BACKUP_START_DELAY_S),
            name="lmonitorserver-backup",
        ),
        # 外网自动打包：standalone/internal 模式下函数直接返回，不产生副作用
        asyncio.create_task(_ferry_loop(), name="lmonitorserver-ferry"),
        # 会话/令牌清理：60 秒一轮，释放过期 pending 槽位
        asyncio.create_task(_ops_loop(), name="lmonitorserver-ops-clean"),
    ]


async def stop_jobs(tasks):
    """取消全部任务并等待退出；gather(return_exceptions) 吃掉取消异常。"""
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


@router.get("/status")
def jobs_status(request: Request):
    require_user(request)
    return json_response(status_snapshot())

