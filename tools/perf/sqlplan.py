#!/usr/bin/env python3
"""关键 SQL 执行计划与耗时（直接连库，绕过 HTTP，定位数据库侧成本）。

用法：python3 tools/perf/sqlplan.py --db /tmp/perf/dev/int/lmonitorserver.db [--runs 20]
"""
import argparse
import json
import sqlite3
import statistics
import time

LIVE_METRIC_COLUMNS = ("ts", "uptime_s", "cpu_pct", "cpu_cores", "load1", "load5", "load15",
                       "mem_total_kb", "mem_used_kb", "net_rx_kbps", "net_tx_kbps")

QUERIES = {
    "live_list": (
        "SELECT s.id, s.name, s.ip, s.type, s.key_hash, s.last_seen, s.roles, sm.hostname, "
        "sm.os, sm.kernel, sm.cpu_model, sm.cpu_vendor, sm.cpu_arch, sm.probe_version, "
        + ", ".join("m.%s AS m_%s" % (c, c) for c in LIVE_METRIC_COLUMNS)
        + " FROM servers s LEFT JOIN server_meta sm ON sm.server_id = s.id "
        "LEFT JOIN metrics_raw m ON m.server_id = s.id "
        "  AND m.ts = (SELECT MAX(ts) FROM metrics_raw WHERE server_id = s.id) ORDER BY s.id",
        ()),
    "live_detail": (
        "SELECT s.id, s.name FROM servers s WHERE s.id = ?", (1,)),
    "history_raw_cpu_24h": (
        "SELECT (ts / ?) * ? AS b, AVG(cpu_pct) AS v FROM metrics_raw "
        "WHERE server_id = ? AND ts >= ? AND ts <= ? GROUP BY b ORDER BY b",
        None),
    "history_raw_mem_24h": (
        "SELECT (ts / ?) * ? AS b, AVG(CASE WHEN mem_total_kb > 0 "
        "THEN mem_used_kb * 100.0 / mem_total_kb END) AS v FROM metrics_raw "
        "WHERE server_id = ? AND ts >= ? AND ts <= ? GROUP BY b ORDER BY b", None),
    "history_agg_30d": (
        "SELECT (minute_ts / ?) * ? AS b, AVG(cpu_avg) AS v FROM metrics_agg "
        "WHERE server_id = ? AND minute_ts >= ? AND minute_ts <= ? GROUP BY b ORDER BY b", None),
    "history_procs_latest": (
        "SELECT MAX(ts) AS t FROM procs_raw WHERE server_id = ?", (1,)),
    "history_procs_rows": (
        "SELECT pid, name, cmd, user, cpu, mem, state FROM procs_raw "
        "WHERE server_id = ? AND ts = ? ORDER BY cpu DESC LIMIT 5", None),
    "top_procs_max_ts": ("SELECT MAX(ts) AS t FROM procs_raw WHERE server_id = ?", (1,)),
    "links_conns": ("SELECT peer_ip, direction, connections, ports FROM conns WHERE server_id = ?", (1,)),
    "ingest_key_scan": (
        "SELECT id, key_hash, last_seen FROM servers "
        "WHERE key_hash IS NOT NULL AND key_hash != ''", ()),
    "ingest_key_index": ("SELECT id, key_hash, last_seen FROM servers WHERE key_hash = ?", ("x",)),
    "external_servers": (
        "SELECT e.*, r.snapshot_ts AS m_ts FROM ext_servers e LEFT JOIN ext_metrics_raw r "
        "  ON r.site_key = e.site_key AND r.ext_id = e.ext_id "
        " AND r.snapshot_ts = (SELECT MAX(snapshot_ts) FROM ext_metrics_raw "
        "                       WHERE site_key = e.site_key AND ext_id = e.ext_id) "
        "WHERE e.site_key = ? ORDER BY e.name", None),
    "external_trend": (
        "SELECT snapshot_ts, cpu_avg FROM ext_metrics_raw WHERE site_key = ? AND ext_id = ? "
        "AND snapshot_ts >= ? ORDER BY snapshot_ts LIMIT 500", None),
    "servers_list": (
        "SELECT s.*, sm.probe_version AS probe_version FROM servers s "
        "LEFT JOIN server_meta sm ON sm.server_id = s.id ORDER BY s.id DESC LIMIT 100", ()),
    "ferry_packages": ("SELECT * FROM ferry_packages ORDER BY seq DESC LIMIT 20", ()),
    "ferry_imports": ("SELECT * FROM ferry_imports ORDER BY created_at DESC, id DESC LIMIT 20", ()),
    "settings": ("SELECT key, value FROM settings WHERE key LIKE 'ferry.%' OR key LIKE 'ops.%'", ()),
}


def build(name, now):
    sql, params = QUERIES[name]
    if name in ("history_raw_cpu_24h", "history_raw_mem_24h"):
        span = 86400
        bucket = max(5, (span + 599) // 600)
        return sql, (bucket, bucket, 1, now - span, now)
    if name == "history_agg_30d":
        span = 30 * 86400
        bucket = max(5, (span + 599) // 600)
        return sql, (bucket, bucket, 1, now - span, now)
    if name == "history_procs_rows":
        return sql, (1, now - 120)
    if name == "external_servers":
        return sql, ("dmz-ext",)
    if name == "external_trend":
        return sql, ("dmz-ext", "srv-1", now - 7 * 86400)
    return sql, params


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row
    now = int(time.time())
    report = {}
    for name in QUERIES:
        sql, params = build(name, now)
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]
        times = []
        for _ in range(args.runs):
            started = time.perf_counter()
            conn.execute(sql, params).fetchall()
            times.append((time.perf_counter() - started) * 1000)
        report[name] = {"ms_p50": round(statistics.median(times), 3),
                        "ms_min": round(min(times), 3), "plan": plan}
        print("%-24s p50=%7.3fms  %s" % (name, report[name]["ms_p50"], " | ".join(plan)))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    conn.close()


if __name__ == "__main__":
    main()
