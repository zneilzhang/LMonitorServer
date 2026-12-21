#!/usr/bin/env python3
"""固定种子数据生成（性能基线专用）。

用法：
  LMONITORSERVER_DB=/tmp/perf/int/lmonitorserver.db python3 tools/perf/seed.py --mode internal
  LMONITORSERVER_DB=/tmp/perf/ext/lmonitorserver.db python3 tools/perf/seed.py --mode external

数据规模固定、随机数种子固定（42），同一脚本可在优化前后生成完全一致的库与业务数据。
不写入任何真实密钥：探针密钥为固定测试串的 SHA-256。
"""
import argparse
import hashlib
import json
import os
import random
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from app import db as appdb  # noqa: E402
from app.security import hash_password  # noqa: E402

SERVER_COUNT = 40
ONLINE_COUNT = 30
RAW_STEP = 5                    # metrics_raw 采样间隔（秒），与探针一致
HEARTBEAT_STEP = 15
PROC_RECENT_STEP = 5            # 最近 2 小时逐 5 秒
PROC_RECENT_SPAN = 2 * 3600
PROC_OLD_STEP = 60              # 2-24 小时逐分钟
AGG_DAYS = 14
EXT_SERVERS = 30
EXT_PACKAGES = 720
EXT_IMPORTS = 400
RNG = random.Random(42)

TYPES = ("openeuler", "ubuntu", "centos", "macos", "windows")


def state_dir():
    path = os.path.dirname(appdb.DB_PATH)
    os.makedirs(path, exist_ok=True)
    return path


def seed_users(conn, now):
    rows = [
        ("admin", "AdminPass123", "admin", 1),
        ("viewer", "ViewerPass123", "viewer", 1),
    ]
    for username, password, role, enabled in rows:
        conn.execute(
            "INSERT INTO users (username, password_hash, created_at, last_login_at, "
            "failed_count, locked_until, role, enabled) VALUES (?, ?, ?, NULL, 0, NULL, ?, ?)",
            (username, hash_password(password), now - 86400, role, enabled))


def probe_key(server_id):
    return "perf-probe-key-%03d" % server_id


def seed_servers(conn, now):
    rows, metas = [], []
    for server_id in range(1, SERVER_COUNT + 1):
        if server_id <= ONLINE_COUNT:
            kind = TYPES[server_id % len(TYPES)]
            key_hash = hashlib.sha256(probe_key(server_id).encode()).hexdigest()
            key_prefix = probe_key(server_id)[:6]
            last_seen = now - 2
            enabled = 1
        elif server_id <= ONLINE_COUNT + 4:
            kind = TYPES[server_id % len(TYPES)]
            key_hash = hashlib.sha256(probe_key(server_id).encode()).hexdigest()
            key_prefix = probe_key(server_id)[:6]
            last_seen = now - 7200
            enabled = 1
        elif server_id <= ONLINE_COUNT + 6:
            kind = "ubuntu"
            key_hash = None
            key_prefix = None
            last_seen = None
            enabled = 1
        else:
            kind = "android" if server_id % 2 else "harmonyos"
            key_hash = None
            key_prefix = None
            last_seen = None
            enabled = 1
        roles = "db,nginx" if server_id % 5 == 0 else ("web" if server_id % 7 == 0 else "")
        rows.append((
            server_id, "node-%02d" % server_id, "10.20.%d.%d" % (server_id // 200, server_id % 200 + 1),
            kind, "种子服务器 %02d" % server_id, key_hash, key_prefix, 443, enabled,
            last_seen, now - 30 * 86400, now - 3600, roles))
        metas.append((
            server_id, "host-%02d" % server_id, "openEuler 24.03 LTS" if kind != "windows" else "Windows Server 2022",
            "5.10.0-%d" % server_id, json.dumps(["10.20.0.%d" % server_id]),
            "Intel(R) Xeon(R) Silver 4310", "Intel", "x86_64", "2.1.%d" % (server_id % 9),
            now - 2))
    conn.executemany(
        "INSERT INTO servers (id, name, ip, type, description, key_hash, key_prefix, probe_port, "
        "enabled, last_seen, created_at, updated_at, roles) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows)
    conn.executemany(
        "INSERT INTO server_meta (server_id, hostname, os, kernel, ips, cpu_model, cpu_vendor, "
        "cpu_arch, probe_version, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", metas)
    return rows


def metric_value(index, server_id):
    return (
        round(20 + (index * 7 + server_id * 3) % 55 + RNG.random(), 2),
        round(1000 + 900 * (index % 37) / 37.0, 2),
        round(50 + 8 * (index % 11), 2),
    )


def seed_metrics(conn, now):
    raw = []
    for server_id in range(1, ONLINE_COUNT + 1):
        start = now - 86400
        ts = start - start % RAW_STEP
        index = 0
        while ts <= now - 2:
            cpu, rx, tx = metric_value(index, server_id)
            mem_total = 16777216
            mem_used = int(mem_total * (30 + (index * 13 + server_id) % 55) / 100.0)
            raw.append((server_id, ts, 86400 * 30 + index * 5, cpu, 8,
                        round(cpu / 25.0, 2), round(cpu / 30.0, 2), round(cpu / 40.0, 2),
                        mem_total, mem_used, rx, tx))
            ts += RAW_STEP
            index += 1
    conn.executemany(
        "INSERT INTO metrics_raw (server_id, ts, uptime_s, cpu_pct, cpu_cores, load1, load5, "
        "load15, mem_total_kb, mem_used_kb, net_rx_kbps, net_tx_kbps) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", raw)

    hb = []
    for server_id in range(1, ONLINE_COUNT + 1):
        start = now - 86400
        ts = start - start % HEARTBEAT_STEP
        while ts <= now - 2:
            hb.append((server_id, ts, 1))
            ts += HEARTBEAT_STEP
    conn.executemany("INSERT INTO heartbeats (server_id, ts, ok) VALUES (?, ?, ?)", hb)

    proc_names = ("python3", "nginx", "postgres", "java", "node", "sshd", "systemd", "docker")
    procs = []
    for server_id in range(1, ONLINE_COUNT + 1):
        # 最近 2 小时逐 5 秒
        start = now - PROC_RECENT_SPAN
        ts = start - start % PROC_RECENT_STEP
        index = 0
        while ts <= now - 2:
            for slot in range(5):
                procs.append((
                    server_id, ts, 1000 + slot * 37 + server_id,
                    proc_names[(index + slot + server_id) % len(proc_names)],
                    "/usr/bin/%s --slot=%d" % (proc_names[(index + slot) % len(proc_names)], slot),
                    "root" if slot % 2 == 0 else "app",
                    round((slot + 1) * 3.5 + (index % 17), 2),
                    round(1.2 + slot * 0.7, 2), "S"))
            ts += PROC_RECENT_STEP
            index += 1
        # 2-24 小时逐分钟
        start = now - 86400
        ts = start - start % PROC_OLD_STEP
        index = 0
        while ts < now - PROC_RECENT_SPAN:
            for slot in range(5):
                procs.append((
                    server_id, ts, 1000 + slot * 37 + server_id,
                    proc_names[(index + slot + server_id) % len(proc_names)],
                    "/usr/bin/%s --slot=%d" % (proc_names[(index + slot) % len(proc_names)], slot),
                    "root", round((slot + 1) * 3.0 + (index % 13), 2),
                    round(1.0 + slot * 0.6, 2), "S"))
            ts += PROC_OLD_STEP
            index += 1
    conn.executemany(
        "INSERT INTO procs_raw (server_id, ts, pid, name, cmd, user, cpu, mem, state) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", procs)

    agg = []
    minute_now = (now - 60) - (now - 60) % 60
    for server_id in range(1, ONLINE_COUNT + 1):
        for day in range(AGG_DAYS):
            base = minute_now - day * 86400
            for minute in range(0, 86400, 60):
                ts = base - minute
                cpu, rx, tx = metric_value(minute // 60 + day, server_id)
                agg.append((server_id, ts, cpu, round(cpu + 5, 2), 55.0, 60.0, rx, tx,
                            864000, 12))
    conn.executemany(
        "INSERT INTO metrics_agg (server_id, minute_ts, cpu_avg, cpu_max, mem_avg, mem_max, "
        "rx_avg, tx_avg, uptime_max, samples) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", agg)


def seed_conns(conn, now):
    rows = []
    for server_id in range(1, ONLINE_COUNT + 1):
        for index in range(40):
            direction = "out" if index % 2 == 0 else "in"
            peer = "10.21.%d.%d" % (index // 200, index % 200 + 1)
            rows.append((server_id, now - 2, peer, direction, 1 + (index + server_id) % 9,
                         "443,%d" % (3306 + index)))
    conn.executemany(
        "INSERT INTO conns (server_id, ts, peer_ip, direction, connections, ports) "
        "VALUES (?, ?, ?, ?, ?, ?)", rows)


def seed_logs(conn, now):
    conn.executemany(
        "INSERT INTO error_logs (os_type, stage, message, created_by, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [("windows", "install", "TLS 握手失败（种子 %d）" % i, "admin", now - i * 600)
         for i in range(60)])
    actions = ("web_ssh", "rdp_file", "probe_install", "credential_create", "public_key_upload")
    conn.executemany(
        "INSERT INTO login_audit (ts, username, source_ip, action, server_id, server_name, "
        "server_ip, protocol, result, session_id, duration_s, detail) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(now - i * 300, "admin" if i % 3 else "viewer", "10.0.0.%d" % (i % 250),
          actions[i % len(actions)], 1 + i % 30, "node-%02d" % (1 + i % 30),
          "10.20.0.%d" % (1 + i % 30), "ssh", "success", "sess-%04d" % i, 12, "seed")
         for i in range(300)])


def seed_ferry_side(conn, now, mode):
    """外网侧：站点 + 包记录 + 导入记录；内网侧：已导入的外网站点快照。"""
    # 外网侧站点标识 dmz-ext；内网侧自身标识 int-site，快照来自 dmz-ext（导入后同一站点）
    site_key = "dmz-ext"
    site_name = "DMZ 外网区"
    local_site_key = "int-site" if mode == "internal" else "dmz-ext"
    latest_seq = EXT_PACKAGES
    last_snapshot = now - 600
    conn.execute(
        "INSERT INTO ferry_sites (site_key, site_name, role, latest_seq, last_snapshot_ts, "
        "last_import_ts, pack_interval_s, offline_pack_threshold, offline_hours, "
        "site_stale_hours, enabled, updated_at) VALUES (?, ?, 'external', ?, ?, ?, 3600, 20, 48, 48, 1, ?)",
        (site_key, site_name, latest_seq, last_snapshot,
         now - 600 if mode == "internal" else None, now))

    ext_servers = []
    for server_id in range(1, EXT_SERVERS + 1):
        ext_id = "srv-%d" % server_id
        missed = 0 if server_id <= 24 else (5 if server_id <= 28 else 30)
        last_seq = latest_seq - missed
        ext_servers.append((
            site_key, ext_id, "ext-node-%02d" % server_id, "172.16.%d.%d" % (server_id // 200, server_id % 200 + 1),
            TYPES[server_id % len(TYPES)], "db" if server_id % 4 == 0 else "",
            "online" if missed == 0 else "offline", last_seq,
            last_snapshot - missed * 3600, "2.1.%d" % (server_id % 9),
            json.dumps({"os": "openEuler 24.03 LTS", "kernel": "5.10.0-%d" % server_id,
                        "cpu_arch": "x86_64", "cpu_model": "Intel(R) Xeon(R) Silver 4310",
                        "cpu_cores": 8, "uptime_s": 864000 + server_id * 60,
                        "last_seen_ts": last_snapshot - 30}, sort_keys=True),
            now - 30 * 86400, now - 600))
    conn.executemany(
        "INSERT INTO ext_servers (site_key, ext_id, name, ip, type, roles, last_status, "
        "last_seen_seq, last_seen_snapshot_ts, probe_version, meta_json, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", ext_servers)

    raw = []
    for server_id in range(1, EXT_SERVERS + 1):
        for hour in range(168):
            ts = last_snapshot - hour * 3600
            cpu, rx, tx = metric_value(hour, server_id)
            raw.append((site_key, "srv-%d" % server_id, ts, cpu, round(cpu + 6, 2), 55.0, 61.0,
                        1.1, 1.0, 0.9, rx, tx, 864000))
    conn.executemany(
        "INSERT INTO ext_metrics_raw (site_key, ext_id, snapshot_ts, cpu_avg, cpu_max, mem_avg, "
        "mem_max, load1, load5, load15, rx_kbps, tx_kbps, uptime_s) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", raw)

    agg = []
    for server_id in range(1, EXT_SERVERS + 1):
        for day in range(90):
            day_ts = (last_snapshot // 86400 - day) * 86400
            cpu, rx, tx = metric_value(day, server_id)
            agg.append((site_key, "srv-%d" % server_id, day_ts, cpu, cpu + 5, 55.0, 60.0, rx, tx, 24))
    conn.executemany(
        "INSERT INTO ext_metrics_agg (site_key, ext_id, day_ts, cpu_avg, cpu_max, mem_avg, "
        "mem_max, rx_avg, tx_avg, samples) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", agg)

    packages = []
    for seq in range(1, EXT_PACKAGES + 1):
        snapshot = last_snapshot - (EXT_PACKAGES - seq) * 3600
        packages.append((
            "uid-%s-%06d" % (site_key, seq), site_key, seq, snapshot, 1,
            "lmsnap-%s-%06d-%s.lmsnap" % (site_key, seq, time.strftime("%Y%m%d%H%M", time.localtime(snapshot))),
            hashlib.sha256(b"file-%d" % seq).hexdigest(), hashlib.sha256(b"content-%d" % seq).hexdigest(),
            "key-%s-01" % site_key, EXT_SERVERS, EXT_SERVERS * 24, 48 * 1024,
            "generated" if mode == "external" else "imported",
            None, snapshot, None if mode == "external" else snapshot + 300,
            None if mode == "external" else "admin", 180, None))
    conn.executemany(
        "INSERT INTO ferry_packages (package_uid, site_key, seq, snapshot_ts, format_version, "
        "file_name, file_sha256, content_sha256, signer_key_id, server_count, metric_count, "
        "size_bytes, status, error_code, generated_at, imported_at, imported_by, duration_ms, dir_path) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", packages)

    results = ("success", "success", "success", "duplicate", "rejected")
    imports = []
    for index in range(EXT_IMPORTS):
        result = results[index % len(results)]
        seq = EXT_PACKAGES - index
        imports.append((
            "uid-%s-%06d" % (site_key, max(seq, 1)), site_key, max(seq, 1),
            last_snapshot - index * 3600, "lmsnap-import-%04d.lmsnap" % index,
            hashlib.sha256(b"import-%d" % index).hexdigest(), EXT_SERVERS, EXT_SERVERS * 24,
            1, result, None if result != "rejected" else "FERRY_E_CHECKSUM",
            None if result != "rejected" else "包内容摘要不一致",
            "admin", "10.0.0.8", 150 + index % 90, None, now - index * 1800))
    conn.executemany(
        "INSERT INTO ferry_imports (package_uid, site_key, seq, snapshot_ts, file_name, "
        "file_sha256, server_count, metric_count, signature_ok, result, error_code, "
        "error_message, operator, source_ip, duration_ms, file_path, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", imports)

    conn.execute(
        "INSERT INTO settings (key, value) VALUES ('ferry.site_key', ?), ('ferry.site_name', ?), "
        "('ferry.site_mode', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (local_site_key, site_name if mode == "external" else "内网站点",
         "external" if mode == "external" else "internal"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("internal", "external"), required=True)
    parser.add_argument("--db", default="")
    args = parser.parse_args()
    if args.db:
        appdb.DB_PATH = args.db
    if os.path.exists(appdb.DB_PATH):
        os.remove(appdb.DB_PATH)
    for suffix in ("-wal", "-shm"):
        try:
            os.remove(appdb.DB_PATH + suffix)
        except OSError:
            pass

    started = time.time()
    conn = appdb.get_db()
    appdb.init_db()
    now = int(time.time())
    seed_users(conn, now)
    seed_servers(conn, now)
    seed_metrics(conn, now)
    seed_conns(conn, now)
    seed_logs(conn, now)
    seed_ferry_side(conn, now, args.mode)
    conn.commit()
    conn.execute("ANALYZE")
    conn.commit()
    counts = {}
    for table in ("users", "servers", "server_meta", "metrics_raw", "metrics_agg", "procs_raw",
                  "heartbeats", "conns", "ferry_sites", "ferry_packages", "ferry_imports",
                  "ext_servers", "ext_metrics_raw", "ext_metrics_agg", "login_audit", "error_logs"):
        counts[table] = conn.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
    print(json.dumps({"db": appdb.DB_PATH, "mode": args.mode, "seconds": round(time.time() - started, 2),
                      "counts": counts, "size_bytes": os.path.getsize(appdb.DB_PATH)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
