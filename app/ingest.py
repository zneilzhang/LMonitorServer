"""探针上报与安装文件下载。

/api/ingest：密钥鉴权（X-Probe-Key，SHA-256 常量时间比较）→ body 校验 → 秒级限流
→ 单事务落库（metrics_raw + procs_raw + heartbeats + server_meta + servers.last_seen）。
时间一律以服务端 int(time.time()) 为准，忽略探针 ts，避免客户端时钟漂移污染曲线。
/install/*：公开白名单下载，仅六个固定文件名，其余一律 404（无目录遍历）。
"""
import collections
import hashlib
import hmac
import ipaddress
import json
import os
import sqlite3
import threading
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from .db import get_db

router = APIRouter(tags=["ingest"])

MAX_BODY_BYTES = 1024 * 1024  # 与 nginx client_max_body_size 1m 对齐
MIN_INTERVAL_S = 1            # 同 server_id 两次成功写入的最小间隔
TOP_PROCS = 5
MAX_CONN_ITEMS = 200          # connections 上报条目上限（聚合后）
MAX_CONN_PEERS = 120          # 单机快照保留的对端 IP 上限
PROBE_DIR = os.environ.get("LMONITORSERVER_PROBES", "/opt/lmonitorserver/probes")

# 应用层按来源 IP 限流：无 nginx 的直连部署模式下替代 nginx limit_req
# （有 nginx 时两层都过一遍，阈值一致，正常探针每秒 1 次远低于上限）
RATE_BURST = 60               # 单 IP 每秒最多接受的请求数
_rate_lock = threading.Lock()
_rate_hits = {}               # ip -> deque[monotonic 时间]


def _rate_allow(ip):
    now = time.monotonic()
    with _rate_lock:
        hits = _rate_hits.get(ip)
        if hits is None:
            hits = collections.deque()
            _rate_hits[ip] = hits
        while hits and now - hits[0] > 1.0:
            hits.popleft()
        if len(hits) >= RATE_BURST:
            return False
        hits.append(now)
        if len(_rate_hits) > 4096:  # 来源 IP 过多时整体清空，防止内存膨胀
            _rate_hits.clear()
        return True

# 下载白名单：URL 文件名 -> 服务器实际路径（architecture.md 4.6）
PROBE_FILES = {
    "linux.sh": os.path.join(PROBE_DIR, "linux", "install.sh"),
    "probe-linux.py": os.path.join(PROBE_DIR, "linux", "lmonitorserver-probe.py"),
    "macos.sh": os.path.join(PROBE_DIR, "macos", "install.sh"),
    "probe-macos.py": os.path.join(PROBE_DIR, "macos", "lmonitorserver-probe.py"),
    "windows.ps1": os.path.join(PROBE_DIR, "windows", "install.ps1"),
    "probe-windows.ps1": os.path.join(PROBE_DIR, "windows", "lmonitorserver-probe.ps1"),
}


def _num(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(status_code=400, detail="上报字段 %s 必须是数字" % field)
    return float(value)


def _int(value, field):
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail="上报字段 %s 必须是整数" % field)
    return value


def _text(value, field):
    if not isinstance(value, str) or not value:
        raise HTTPException(status_code=400, detail="上报字段 %s 必须是非空字符串" % field)
    return value


def _metrics_row(server_id, now, payload):
    """校验并组装 metrics_raw 一行；任何字段问题直接 400，不落库。"""
    for section in ("cpu", "mem", "net"):
        if not isinstance(payload.get(section), dict):
            raise HTTPException(status_code=400, detail="上报字段 %s 必须是对象" % section)
    cpu, mem, net = payload["cpu"], payload["mem"], payload["net"]

    load = cpu.get("load")
    if not isinstance(load, list) or len(load) != 3:
        raise HTTPException(status_code=400, detail="上报字段 cpu.load 必须是长度为 3 的数组")
    load1, load5, load15 = (_num(v, "cpu.load") for v in load)

    return (
        server_id,
        now,
        _int(payload.get("uptime_seconds"), "uptime_seconds"),
        _num(cpu.get("percent"), "cpu.percent"),
        _int(cpu.get("cores"), "cpu.cores"),
        load1, load5, load15,
        _int(mem.get("total_kb"), "mem.total_kb"),
        _int(mem.get("used_kb"), "mem.used_kb"),
        _num(net.get("rx_kbps"), "net.rx_kbps"),
        _num(net.get("tx_kbps"), "net.tx_kbps"),
    )


def _meta_row(server_id, now, payload):
    """校验并组装 server_meta 一行；ips 与 CPU 扩展信息可缺省（存 NULL）。

    cpu.model / cpu.vendor / cpu.arch 属于可选扩展字段（旧探针没有），非字符串或
    空串一律落 NULL，绝不为它们返回 400，保证向后兼容。
    """
    ips = payload.get("ips")
    if ips is not None:
        if not isinstance(ips, list) or any(not isinstance(x, str) for x in ips):
            raise HTTPException(status_code=400, detail="上报字段 ips 必须是字符串数组")
        ips_json = json.dumps(ips, ensure_ascii=False)
    else:
        ips_json = None

    cpu = payload.get("cpu")
    if not isinstance(cpu, dict):
        cpu = {}

    def cpu_text(name):
        value = cpu.get(name)
        return value if isinstance(value, str) and value else None

    return (
        server_id,
        _text(payload.get("hostname"), "hostname"),
        _text(payload.get("os"), "os"),
        _text(payload.get("kernel"), "kernel"),
        ips_json,
        cpu_text("model"),
        cpu_text("vendor"),
        cpu_text("arch"),
        now,
    )


def _proc_rows(server_id, now, payload):
    """取 procs 前 Top5 组装 procs_raw 行；pid/cpu/mem 必须有效，文本字段缺省为 NULL。"""
    procs = payload.get("procs")
    if procs is None:
        return []
    if not isinstance(procs, list):
        raise HTTPException(status_code=400, detail="上报字段 procs 必须是数组")

    rows = []
    for item in procs[:TOP_PROCS]:
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail="procs 元素必须是对象")
        texts = {k: item.get(k) for k in ("name", "cmd", "user", "state")}
        rows.append((
            server_id, now,
            _int(item.get("pid"), "procs[].pid"),
            texts["name"] if isinstance(texts["name"], str) else None,
            texts["cmd"] if isinstance(texts["cmd"], str) else None,
            texts["user"] if isinstance(texts["user"], str) else None,
            _num(item.get("cpu", 0), "procs[].cpu"),
            _num(item.get("mem", 0), "procs[].mem"),
            texts["state"] if isinstance(texts["state"], str) else None,
        ))
    return rows


def _norm_peer_ip(value):
    """校验并规范化对端 IP（v4/v6），忽略 loopback/未指定地址，非法返回 None。"""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().strip("[]")
    if "%" in text:
        text = text.split("%", 1)[0]
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
        return None
    return str(ip)


def _conn_rows(server_id, now, payload):
    """解析 connections 快照（v1.6）。key 缺省返回 None（旧探针：不动已有连接快照）。"""
    if "connections" not in payload:
        return None
    items = payload.get("connections")
    if items is None:
        return []
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="上报字段 connections 必须是数组")
    agg = collections.OrderedDict()
    for item in items[:MAX_CONN_ITEMS]:
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail="connections 元素必须是对象")
        peer = _norm_peer_ip(item.get("peer_ip"))
        if not peer:
            continue
        direction = item.get("direction")
        if direction not in ("in", "out"):
            raise HTTPException(status_code=400, detail="connections[].direction 必须为 in 或 out")
        try:
            count = int(item.get("connections", 1))
        except (TypeError, ValueError):
            count = 1
        count = max(1, min(count, 100000))
        ports = item.get("ports")
        ports = ports[:120] if isinstance(ports, str) else ""
        key = (peer, direction)
        cur = agg.get(key)
        if cur is None:
            agg[key] = [count, ports]
        else:
            cur[0] += count
            if ports and ports not in cur[1]:
                cur[1] = (cur[1] + "," + ports)[:120] if cur[1] else ports
    rows = []
    for (peer, direction), (count, ports) in list(agg.items())[:MAX_CONN_PEERS]:
        rows.append((server_id, now, peer, direction, count, ports))
    return rows


@router.post("/api/ingest")
async def ingest(request: Request):
    # 0) 来源 IP 限流（无 nginx 直连模式下的兜底；有 nginx 时同样生效）
    client_ip = (request.headers.get("x-real-ip")
                 or (request.client.host if request.client else "") or "-")
    if not _rate_allow(client_ip):
        raise HTTPException(status_code=429, detail="上报过于频繁，请稍后再试")

    # 1) 密钥鉴权：缺失或错误一律 401，不区分两种情况
    key = request.headers.get("x-probe-key")
    if not key:
        raise HTTPException(status_code=401, detail="探针密钥缺失或错误")

    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
    db = get_db()
    candidates = db.execute(
        "SELECT id, key_hash, last_seen FROM servers "
        "WHERE key_hash IS NOT NULL AND key_hash != ''"
    ).fetchall()
    server = None
    for row in candidates:
        if hmac.compare_digest(key_hash, row["key_hash"]):
            server = row
            break
    if server is None:
        raise HTTPException(status_code=401, detail="探针密钥缺失或错误")

    # 2) 体积预检（Content-Length 可伪造/缺失，读取后再兜底校验）
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="上报体超过 1MB")
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="上报体超过 1MB")

    # 3) JSON 与字段校验，全部通过才进入写库
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="上报体不是合法 JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="上报体必须是 JSON 对象")

    now = int(time.time())  # 服务端时间，探针 ts 被忽略
    metrics = _metrics_row(server["id"], now, payload)
    meta = _meta_row(server["id"], now, payload)
    procs = _proc_rows(server["id"], now, payload)
    conns = _conn_rows(server["id"], now, payload)

    # 4) 秒级限流：距上次成功写入 <1s 拒绝（探针周期 5s，正常不触发）
    last_seen = server["last_seen"]
    if last_seen is not None and now - last_seen < MIN_INTERVAL_S:
        raise HTTPException(status_code=429, detail="上报过于频繁，请稍后再试")

    # 5) 单事务写入：任何一步失败整体回滚，绝不留半份数据
    try:
        db.execute(
            "INSERT INTO metrics_raw (server_id, ts, uptime_s, cpu_pct, cpu_cores, "
            "load1, load5, load15, mem_total_kb, mem_used_kb, net_rx_kbps, net_tx_kbps) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            metrics,
        )
        db.executemany(
            "INSERT INTO procs_raw (server_id, ts, pid, name, cmd, user, cpu, mem, state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            procs,
        )
        db.execute(
            "INSERT INTO heartbeats (server_id, ts, ok) VALUES (?, ?, 1)", (server["id"], now)
        )
        db.execute(
            "INSERT INTO server_meta (server_id, hostname, os, kernel, ips, "
            "cpu_model, cpu_vendor, cpu_arch, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(server_id) DO UPDATE SET "
            "hostname = COALESCE(excluded.hostname, server_meta.hostname), "
            "os = COALESCE(excluded.os, server_meta.os), "
            "kernel = COALESCE(excluded.kernel, server_meta.kernel), "
            "ips = COALESCE(excluded.ips, server_meta.ips), "
            "cpu_model = COALESCE(excluded.cpu_model, server_meta.cpu_model), "
            "cpu_vendor = COALESCE(excluded.cpu_vendor, server_meta.cpu_vendor), "
            "cpu_arch = COALESCE(excluded.cpu_arch, server_meta.cpu_arch), "
            "updated_at = excluded.updated_at",
            meta,
        )
        if conns is not None:
            # 连接快照按最新一轮整体替换（单机仅保留当前快照，避免历史无限增长）
            db.execute("DELETE FROM conns WHERE server_id = ?", (server["id"],))
            db.executemany(
                "INSERT INTO conns (server_id, ts, peer_ip, direction, connections, ports) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                conns,
            )
        db.execute("UPDATE servers SET last_seen = ? WHERE id = ?", (now, server["id"]))
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        # 同秒并发重复（429 检查存在窗口）导致主键冲突，按限流语义返回
        raise HTTPException(status_code=429, detail="上报过于频繁，请稍后再试") from None
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="写入失败，请稍后重试") from None

    return {"ok": True, "server_id": server["id"], "ts": now}


@router.get("/install/{filename}")
def download_probe(filename: str):
    path = PROBE_FILES.get(filename)
    if path is None or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(path)
