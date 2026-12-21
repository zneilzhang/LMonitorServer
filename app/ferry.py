"""跨物理隔离数据摆渡（需求第 4 章）：外网打包签名、内网验签导入、公钥与站点管理。

包格式（FR-A10～A15）：tar.gz，根目录仅 manifest.json / servers.json / metrics.ndjson /
signature.ed25519 四个文件。content_sha256 的算法固定为：

    sha256( canonical(manifest 去掉 content_sha256) || servers.json || metrics.ndjson )

canonical = JSON 键排序、分隔符 (",",":")、UTF-8、不转义中文；签名对象为
content_sha256 的 64 位十六进制 ASCII 字节，算法 Ed25519，签名文件为 Base64。
外网私钥只落盘 data/ferry/signing/<key_id>.key（0600），任何接口都不返回私钥。

导入校验顺序固定（FR-A18）：格式/路径安全 → 版本 → 站点 → 内容摘要 → 公钥存在 →
签名 → 重复/序号冲突 → 数据字段；任一步失败不写业务数据，包进 quarantine/。
"""
import asyncio
import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import sqlite3
import tarfile
import tempfile
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from . import audit, config
from .auth import require_admin, require_user
from .db import SERVER_TYPES, get_db, join_roles, parse_roles
from .http_util import json_response

router = APIRouter(tags=["ferry"])

FORMAT_VERSION = 1
SIGNATURE_ALG = "ed25519"
PACKAGE_SUFFIX = ".lmsnap"
PACKAGE_FILES = ("manifest.json", "servers.json", "metrics.ndjson", "signature.ed25519")
MAX_MEMBER_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_SERVERS = 5000
MAX_METRICS = 200000
ONLINE_WINDOW_S = 15
MANIFEST_REQUIRED = ("format_version", "site_key", "site_name", "seq", "snapshot_ts",
                     "window_from", "window_to", "generated_at", "server_count",
                     "metric_count", "content_sha256", "signer_key_id", "signature_alg")
SITE_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")

FERRY_DIR = os.environ.get("LMONITORSERVER_FERRY_DIR", "/opt/lmonitorserver/data/ferry")

# 错误码 -> HTTP 状态（附录 D）
ERROR_STATUS = {
    "FERRY_E_FORMAT": 400,
    "FERRY_E_VERSION": 400,
    "FERRY_E_SIZE": 413,
    "FERRY_E_CHECKSUM": 400,
    "FERRY_E_SIGNATURE": 400,
    "FERRY_E_KEY_UNKNOWN": 400,
    "FERRY_E_KEY_EXISTS": 409,
    "FERRY_E_KEY_UNBOUND": 400,
    "FERRY_E_SITE_REQUIRED": 400,
    "FERRY_E_SITE_UNKNOWN": 404,
    "FERRY_E_SITE_MISMATCH": 400,
    "FERRY_E_DUPLICATE": 200,
    "FERRY_E_SEQ_CONFLICT": 409,
    "FERRY_E_SEQ_RANGE": 400,
    "FERRY_E_DATA": 400,
    "FERRY_E_TIME_DRIFT": 400,
}

_pack_tasks = {}
_pack_running = set()


class FerryError(Exception):
    def __init__(self, code, message, detail=""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


def _dir(*parts):
    path = os.path.join(FERRY_DIR, *parts)
    os.makedirs(path, exist_ok=True)
    return path


def _safe_name(name):
    base = os.path.basename((name or "").replace("\\", "/")).strip()
    base = re.sub(r"[^A-Za-z0-9_.-]", "_", base)
    return base[:120] or ("package" + PACKAGE_SUFFIX)


CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def _clean_site_name(value):
    """站点显示名清洗（P2-R02）：去控制字符、限长，空值回退站点标识。"""
    text = CONTROL_CHARS.sub(" ", str(value or "")).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:64]


# ---------------------------------------------------------------- 签名密钥
def _setting(key, default=""):
    row = get_db().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else default


def _put_setting(key, value):
    db = get_db()
    db.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
               "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    db.commit()


def _key_ids():
    try:
        return list(json.loads(_setting("ferry.signing_keys", "[]")))
    except ValueError:
        return []


def _key_path(key_id):
    return os.path.join(FERRY_DIR, "signing", "%s.key" % key_id)


def _fingerprint(public_key):
    """公钥指纹：SHA-256(raw 32 bytes) 的 hex，每 4 位用 ':' 分隔，便于人工核对。"""
    raw = public_key.public_bytes(serialization.Encoding.Raw,
                                  serialization.PublicFormat.Raw)
    digest = hashlib.sha256(raw).hexdigest()
    return ":".join(digest[i:i + 4] for i in range(0, 32, 4))


def _key_id_for(public_key):
    """key_id 由公钥指纹导出：导出公钥给内网后，直接上传公钥即可得到同名 key_id。"""
    return "ed25519-" + _fingerprint(public_key).replace(":", "")[:16]


def _write_signing_key(key):
    _dir("signing")
    info_key_id = _key_id_for(key.public_key())
    key_id = info_key_id
    suffix = 1
    while os.path.isfile(_key_path(key_id)):
        suffix += 1
        key_id = "%s-%d" % (info_key_id, suffix)
    pem = key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    path = _key_path(key_id)
    with open(path, "wb") as fh:
        fh.write(pem)
    os.chmod(path, 0o600)
    _put_setting("ferry.signing_keys", json.dumps(_key_ids() + [key_id]))
    _put_setting("ferry.active_key_id", key_id)
    info = public_key_info(key_id)
    # 本机公钥同时登记到 ferry_public_keys，便于页面展示与导出；
    # 数据模型要求启用中的公钥必须有站点归属，未配置站点时用本地保留标识。
    try:
        local_site = (config.get_all()["ferry.site_key"] or "").strip()
    except Exception:
        local_site = ""
    _upsert_public_key(key_id, info["public_key"], info["fingerprint"], "system",
                       site_key=local_site or "__local__")
    return info


def ensure_signing_key():
    """确保存在可用签名密钥；返回 {key_id, fingerprint, public_key}。"""
    _dir("signing")
    active = _setting("ferry.active_key_id", "")
    if active and os.path.isfile(_key_path(active)):
        return public_key_info(active)
    return _write_signing_key(Ed25519PrivateKey.generate())


def public_key_info(key_id):
    path = _key_path(key_id)
    if not os.path.isfile(path):
        raise FerryError("FERRY_E_KEY_UNKNOWN", "签名密钥不存在：%s" % key_id)
    with open(path, "rb") as fh:
        key = serialization.load_pem_private_key(fh.read(), password=None)
    public = key.public_key()
    raw = public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {
        "key_id": key_id,
        "algorithm": SIGNATURE_ALG,
        "fingerprint": _fingerprint(public),
        "public_key": base64.b64encode(raw).decode(),
    }


def rotate_signing_key():
    """生成新密钥对并按 key_id 并存，旧公钥保留（内网可在 30 天后停用）。"""
    active = _setting("ferry.active_key_id", "")
    info = _write_signing_key(Ed25519PrivateKey.generate())
    return {"active": info, "previous_key_id": active or None}


def _load_private(key_id):
    with open(_key_path(key_id), "rb") as fh:
        return serialization.load_pem_private_key(fh.read(), password=None)


# ---------------------------------------------------------------- 公钥（内网验签）
def _key_site(row):
    """公钥归属站点；空串仅可能来自旧库，导入时一并拒绝，必须由管理员显式绑定。"""
    return (row["site_key"] or "").strip() if "site_key" in row.keys() else ""


def _require_site_key(site_key):
    text = (site_key or "").strip()
    if not text:
        raise FerryError(
            "FERRY_E_SITE_REQUIRED",
            "公钥必须绑定站点 site_key（FERRY_E_SITE_REQUIRED）；不再由包内容决定归属")
    if not SITE_KEY_RE.match(text):
        raise FerryError("FERRY_E_SITE_REQUIRED",
                         "site_key 只能包含字母、数字、- _ .，长度 1-32")
    return text


def _upsert_public_key(key_id, public_key, fingerprint, created_by, site_key="",
                       rotate=False, old_fingerprint=""):
    """新增/幂等重传/显式轮换公钥（红队 r2 / N-01：必须显式绑定站点）。

    返回 created / unchanged / bound / rotated；site_key 为空直接拒绝，绝不再走
    “先上传、后按包内容 TOFU 绑定”的路径。需要换钥但未走轮换流程时抛
    FERRY_E_KEY_EXISTS（409），由接口层提示管理员显式确认。
    """
    site_key = _require_site_key(site_key)
    db = get_db()
    now = int(time.time())
    row = db.execute("SELECT * FROM ferry_public_keys WHERE key_id = ?", (key_id,)).fetchone()
    if row is not None:
        old_site = _key_site(row)
        same_material = (row["public_key"] or "") == public_key
        if same_material and not old_site:
            # 旧库遗留的未绑定公钥：管理员本次上传补齐归属后重新启用
            db.execute(
                "UPDATE ferry_public_keys SET site_key = ?, enabled = 1, retired_at = NULL "
                "WHERE key_id = ?", (site_key, key_id))
            db.commit()
            return "bound"
        if same_material and site_key == old_site:
            db.execute("UPDATE ferry_public_keys SET enabled = 1, retired_at = NULL "
                       "WHERE key_id = ?", (key_id,))
            db.commit()
            return "unchanged"
        if not rotate:
            raise FerryError(
                "FERRY_E_KEY_EXISTS",
                "key_id %s 已存在且公钥或归属站点不同，已拒绝静默覆盖；如需换钥请显式轮换"
                "（confirm_rotate=1 并提供 old_fingerprint），换绑站点请改用绑定接口"
                % key_id)
        if old_fingerprint and old_fingerprint != (row["fingerprint"] or ""):
            raise FerryError("FERRY_E_KEY_EXISTS",
                             "old_fingerprint 与现有公钥指纹不一致，轮换已拒绝")
        db.execute(
            "UPDATE ferry_public_keys SET public_key = ?, fingerprint = ?, "
            "previous_fingerprint = ?, rotated_at = ?, site_key = ?, enabled = 1, "
            "retired_at = NULL, created_by = ?, created_at = ? WHERE key_id = ?",
            (public_key, fingerprint, row["fingerprint"], now, site_key,
             created_by, now, key_id),
        )
        db.commit()
        return "rotated"
    db.execute(
        "INSERT INTO ferry_public_keys (key_id, algorithm, public_key, fingerprint, "
        "enabled, created_by, created_at, site_key) VALUES (?, ?, ?, ?, 1, ?, ?, ?)",
        (key_id, SIGNATURE_ALG, public_key, fingerprint, created_by, now, site_key),
    )
    db.commit()
    return "created"


def normalize_public_key(text):
    """接受 Base64(raw 32B) 或 PEM(PUBLIC KEY)；返回 (base64_raw, fingerprint)。"""
    value = (text or "").strip()
    if not value:
        raise FerryError("FERRY_E_DATA", "公钥内容不能为空")
    if "BEGIN PUBLIC KEY" in value:
        try:
            key = serialization.load_pem_public_key(value.encode())
        except Exception:
            raise FerryError("FERRY_E_DATA", "公钥 PEM 解析失败") from None
        raw = key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    else:
        try:
            raw = base64.b64decode(value)
        except Exception:
            raise FerryError("FERRY_E_DATA", "公钥必须是 Base64 或 PEM 格式") from None
        if len(raw) != 32:
            raise FerryError("FERRY_E_DATA", "Ed25519 公钥长度必须为 32 字节")
    public = Ed25519PublicKey.from_public_bytes(raw)
    return base64.b64encode(raw).decode(), _fingerprint(public)


# ---------------------------------------------------------------- 包内容规范化
def canonical_manifest(manifest):
    data = {k: v for k, v in manifest.items() if k != "content_sha256"}
    return json.dumps(data, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def content_digest(manifest, servers_bytes, metrics_bytes):
    digest = hashlib.sha256()
    digest.update(canonical_manifest(manifest))
    digest.update(servers_bytes)
    digest.update(metrics_bytes)
    return digest.hexdigest()


def package_uid(site_key, seq, snapshot_ts, content_sha256):
    return "%s|%d|%d|%s" % (site_key, int(seq), int(snapshot_ts), content_sha256)


# ---------------------------------------------------------------- 打包
def _local_site():
    cfg = config.get_all()
    site_key = cfg["ferry.site_key"]
    site_name = cfg["ferry.site_name"] or site_key
    return site_key, site_name


def _window_seconds(cfg):
    interval = cfg["ferry.pack_interval"]
    if interval == "day":
        return 86400
    return 3600


def _collect_servers(snapshot_ts, cfg):
    """服务器清单 + 快照状态；ext_id 用登记 ID（不可变），IP 仅展示（Q-10）。"""
    db = get_db()
    rows = db.execute(
        "SELECT s.id, s.name, s.ip, s.type, s.roles, s.last_seen, "
        "sm.os, sm.kernel, sm.cpu_arch, sm.cpu_model, sm.probe_version, "
        "m.uptime_s AS uptime_s, m.cpu_cores AS cpu_cores "
        "FROM servers s LEFT JOIN server_meta sm ON sm.server_id = s.id "
        "LEFT JOIN metrics_raw m ON m.server_id = s.id "
        "  AND m.ts = (SELECT MAX(ts) FROM metrics_raw WHERE server_id = s.id) "
        "ORDER BY s.id"
    ).fetchall()
    servers, extras = [], {}
    for row in rows:
        ext_id = "srv-%d" % row["id"]
        status = "online" if (row["last_seen"] and snapshot_ts - row["last_seen"] <= ONLINE_WINDOW_S) \
            else "offline"
        servers.append({
            "ext_id": ext_id,
            "name": row["name"],
            "ip": row["ip"],
            "type": row["type"],
            "roles": parse_roles(row["roles"]),
            "status": status,
            "last_seen_ts": int(row["last_seen"] or 0),
            "uptime_s": row["uptime_s"],
            "os": row["os"],
            "kernel": row["kernel"],
            "cpu_arch": row["cpu_arch"],
            "cpu_model": row["cpu_model"],
            "cpu_cores": row["cpu_cores"],
            "probe_version": row["probe_version"],
        })
        extras[ext_id] = row["id"]
    return servers, extras


def _collect_metrics(window_from, window_to, bucket_s, server_ids=None):
    """按桶聚合 metrics_raw：均值/最大值/最新值，避免把 5s 原始点搬过去（FR-A4）。

    性能优化：逐台聚合而不是一条 `GROUP BY server_id, bucket_ts`。
    多机一次性聚合会让 SQLite 建立覆盖全部原始点的临时 B 树（本机 30 台 × 24h
    ≈ 51 万点，实测 1.3s）；按服务器循环时每台只排序 1.7 万点，且聚合结果与
    一次性分组完全一致（输出顺序仍按 server_id、bucket_ts 升序）。
    """
    db = get_db()
    sql = (
        "SELECT server_id, (ts / ?) * ? AS bucket_ts, "
        "AVG(cpu_pct) AS cpu_avg, MAX(cpu_pct) AS cpu_max, "
        "AVG(CASE WHEN mem_total_kb > 0 THEN mem_used_kb * 100.0 / mem_total_kb END) AS mem_avg, "
        "MAX(CASE WHEN mem_total_kb > 0 THEN mem_used_kb * 100.0 / mem_total_kb END) AS mem_max, "
        "AVG(load1) AS load1, AVG(load5) AS load5, AVG(load15) AS load15, "
        "AVG(net_rx_kbps) AS rx_kbps, AVG(net_tx_kbps) AS tx_kbps, "
        "MAX(uptime_s) AS uptime_s, COUNT(*) AS samples "
        "FROM metrics_raw WHERE ts >= ? AND ts < ? "
    )
    lines = []
    for server_id in (server_ids or [None]):
        if server_id is None:
            rows = db.execute(sql + "GROUP BY server_id, bucket_ts ORDER BY server_id, bucket_ts",
                              (bucket_s, bucket_s, window_from, window_to)).fetchall()
        else:
            rows = db.execute(sql + "AND server_id = ? GROUP BY bucket_ts ORDER BY bucket_ts",
                              (bucket_s, bucket_s, window_from, window_to, server_id)).fetchall()
        for row in rows:
            if row["samples"] <= 0:
                continue
            lines.append({
                "ext_id": "srv-%d" % row["server_id"],
                "ts": int(row["bucket_ts"]),
                "cpu_avg": _round(row["cpu_avg"]), "cpu_max": _round(row["cpu_max"]),
                "mem_avg": _round(row["mem_avg"]), "mem_max": _round(row["mem_max"]),
                "load1": _round(row["load1"]), "load5": _round(row["load5"]),
                "load15": _round(row["load15"]),
                "rx_kbps": _round(row["rx_kbps"]), "tx_kbps": _round(row["tx_kbps"]),
                "uptime_s": row["uptime_s"],
            })
    return lines


def _round(value, digits=2):
    return None if value is None else round(float(value), digits)


def _collect_extras(extras, cfg):
    """可选内容：Top5 进程（不含命令行）与连接关系（默认关闭，FR-A3）。"""
    db = get_db()
    output = {}
    if cfg["ferry.include_top_procs"]:
        for ext_id, server_id in extras.items():
            latest = db.execute("SELECT MAX(ts) AS t FROM procs_raw WHERE server_id = ?",
                                (server_id,)).fetchone()["t"]
            if latest is None:
                continue
            rows = db.execute(
                "SELECT pid, name, user, cpu, mem, state FROM procs_raw "
                "WHERE server_id = ? AND ts = ? ORDER BY cpu DESC, pid ASC LIMIT 5",
                (server_id, latest),
            ).fetchall()
            output.setdefault(ext_id, {})["top_procs"] = [dict(r) for r in rows]
    if cfg["ferry.include_connections"]:
        for ext_id, server_id in extras.items():
            rows = db.execute(
                "SELECT peer_ip, direction, connections, ports FROM conns "
                "WHERE server_id = ? ORDER BY connections DESC LIMIT 50", (server_id,)
            ).fetchall()
            output.setdefault(ext_id, {})["connections"] = [dict(r) for r in rows]
    return output


def build_package(task_id=None):
    """生成一个快照包并落盘 outbox；任何一步失败都不留半成品（FR-A5/FR-A8）。"""
    cfg = config.get_all()
    steps = _task_steps(task_id)
    site_key, site_name = _local_site()
    if not site_key:
        raise FerryError("FERRY_E_DATA", "请先在摆渡配置中填写站点标识（site_key）")

    _step(steps, "collect", "running", "采集服务器清单与状态")
    snapshot_ts = int(time.time())
    servers, extras = _collect_servers(snapshot_ts, cfg)
    window_s = _window_seconds(cfg)
    if cfg["ferry.window"] == "1period":
        window_from = snapshot_ts - window_s
    else:
        window_from = snapshot_ts - 86400
    servers_bytes = json.dumps(servers, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")).encode("utf-8")
    _step(steps, "collect", "ok", "服务器 %d 台" % len(servers))

    _step(steps, "aggregate", "running", "汇总窗口内指标")
    bucket_s = max(window_s, 3600) if cfg["ferry.window"] == "1period" else 3600
    metrics = _collect_metrics(window_from, snapshot_ts, bucket_s, sorted(extras.values()))

    extras_data = _collect_extras(extras, cfg)
    for item in servers:
        extra = extras_data.get(item["ext_id"])
        if extra:
            item["extra"] = extra
    servers_bytes = json.dumps(servers, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")).encode("utf-8")
    metrics_bytes = "".join(
        json.dumps(line, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for line in metrics
    ).encode("utf-8")
    _step(steps, "aggregate", "ok", "指标点 %d 个" % len(metrics))

    _step(steps, "sign", "running", "计算摘要并签名")
    signing = ensure_signing_key()
    seq = _next_seq(site_key)
    manifest = {
        "format_version": FORMAT_VERSION,
        "site_key": site_key,
        "site_name": site_name,
        "seq": seq,
        "snapshot_ts": snapshot_ts,
        "window_from": window_from,
        "window_to": snapshot_ts,
        "generated_at": int(time.time()),
        "server_count": len(servers),
        "metric_count": len(metrics),
        "content_sha256": "",
        "signer_key_id": signing["key_id"],
        "signature_alg": SIGNATURE_ALG,
    }
    content_sha256 = content_digest(manifest, servers_bytes, metrics_bytes)
    manifest["content_sha256"] = content_sha256
    signature = _load_private(signing["key_id"]).sign(content_sha256.encode("ascii"))
    _step(steps, "sign", "ok", "签名算法 Ed25519，公钥指纹 %s" % signing["fingerprint"])

    _step(steps, "write", "running", "打包装箱并写入 outbox")
    file_name = "lmsnap-%s-%06d-%s%s" % (
        site_key, seq, time.strftime("%Y%m%d%H%M", time.localtime(snapshot_ts)), PACKAGE_SUFFIX)
    tmp_dir = tempfile.mkdtemp(prefix="pack-", dir=_dir("tmp"))
    try:
        with open(os.path.join(tmp_dir, "servers.json"), "wb") as fh:
            fh.write(servers_bytes)
        with open(os.path.join(tmp_dir, "metrics.ndjson"), "wb") as fh:
            fh.write(metrics_bytes)
        with open(os.path.join(tmp_dir, "signature.ed25519"), "wb") as fh:
            fh.write(base64.b64encode(signature))
        with open(os.path.join(tmp_dir, "manifest.json"), "wb") as fh:
            fh.write(json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")).encode("utf-8"))
        tmp_package = os.path.join(tmp_dir, file_name)
        with tarfile.open(tmp_package, "w:gz") as tar:
            for name in PACKAGE_FILES:
                path = os.path.join(tmp_dir, name)
                info = tar.gettarinfo(path, arcname=name)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with open(path, "rb") as fh:
                    tar.addfile(info, fh)
        out_path = os.path.join(_dir("outbox"), file_name)
        shutil.move(tmp_package, out_path)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    with open(out_path, "rb") as fh:
        file_sha256 = hashlib.sha256(fh.read()).hexdigest()
    size_bytes = os.path.getsize(out_path)
    uid = package_uid(site_key, seq, snapshot_ts, content_sha256)
    db = get_db()
    try:
        db.execute(
            "INSERT INTO ferry_packages (package_uid, site_key, seq, snapshot_ts, format_version, "
            "file_name, file_sha256, content_sha256, signer_key_id, server_count, metric_count, "
            "size_bytes, status, generated_at, dir_path) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
            "'generated', ?, ?)",
            (uid, site_key, seq, snapshot_ts, FORMAT_VERSION, file_name, file_sha256,
             content_sha256, signing["key_id"], len(servers), len(metrics), size_bytes,
             int(time.time()), out_path),
        )
        db.execute(
            "INSERT INTO ferry_sites (site_key, site_name, role, latest_seq, last_snapshot_ts, "
            "pack_interval_s, updated_at) VALUES (?, ?, 'external', ?, ?, ?, ?) "
            "ON CONFLICT(site_key) DO UPDATE SET site_name = excluded.site_name, "
            "latest_seq = MAX(ferry_sites.latest_seq, excluded.latest_seq), "
            "last_snapshot_ts = MAX(COALESCE(ferry_sites.last_snapshot_ts, 0), "
            "excluded.last_snapshot_ts), updated_at = excluded.updated_at",
            (site_key, site_name, seq, snapshot_ts, window_s, int(time.time())),
        )
        db.commit()
    except Exception:
        db.rollback()
        # 元数据没落库就不留包文件，避免出现「有文件无记录」的半成品
        try:
            os.remove(out_path)
        except OSError:
            pass
        raise
    _prune_outbox(cfg)
    _step(steps, "write", "ok", "%s（%.1f KB）" % (file_name, size_bytes / 1024.0), done=True)
    return {"package_uid": uid, "file_name": file_name, "seq": seq,
            "snapshot_ts": snapshot_ts, "size_bytes": size_bytes,
            "server_count": len(servers), "metric_count": len(metrics),
            "content_sha256": content_sha256, "signer_key_id": signing["key_id"],
            "signer_fingerprint": signing["fingerprint"]}


def _next_seq(site_key):
    row = get_db().execute(
        "SELECT MAX(seq) AS s FROM ferry_packages WHERE site_key = ?", (site_key,)
    ).fetchone()
    return int(row["s"] or 0) + 1


def _prune_outbox(cfg):
    """按数量或天数取先到删除 outbox 旧包；只删文件，保留包元数据记录（FR-A2）。"""
    db = get_db()
    rows = db.execute(
        "SELECT package_uid, dir_path, generated_at FROM ferry_packages "
        "WHERE status = 'generated' AND dir_path IS NOT NULL ORDER BY seq DESC"
    ).fetchall()
    cutoff = int(time.time()) - cfg["ferry.retain_days"] * 86400
    keep = cfg["ferry.retain_packages"]
    for index, row in enumerate(rows):
        old_by_count = index >= keep
        old_by_days = (row["generated_at"] or 0) < cutoff
        if not (old_by_count or old_by_days):
            continue
        path = row["dir_path"] or ""
        if path and os.path.isfile(path) and os.path.realpath(path).startswith(
                os.path.realpath(FERRY_DIR) + os.sep):
            try:
                os.remove(path)
            except OSError:
                pass


def outbox_stats(cfg):
    db = get_db()
    rows = db.execute(
        "SELECT dir_path FROM ferry_packages WHERE status = 'generated' AND dir_path IS NOT NULL"
    ).fetchall()
    total = 0
    count = 0
    for row in rows:
        if row["dir_path"] and os.path.isfile(row["dir_path"]):
            count += 1
            total += os.path.getsize(row["dir_path"])
    last = db.execute(
        "SELECT MAX(generated_at) AS t FROM ferry_packages WHERE status = 'generated'"
    ).fetchone()["t"]
    return {"package_count": count, "size_bytes": total, "last_pack_at": last,
            "next_pack_at": next_pack_time(cfg)}


def next_pack_time(cfg, now=None):
    """按配置计算下一次自动打包时间（仅用于页面展示，不参与调度判断）。"""
    current = int(time.time()) if now is None else int(now)
    if not cfg["ferry.pack_enabled"] or cfg["ferry.pack_interval"] == "off":
        return None
    lt = time.localtime(current)
    if cfg["ferry.pack_interval"] == "hour":
        target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, lt.tm_hour,
                              cfg["ferry.pack_minute"], 0, 0, 0, -1))
        if target <= current:
            target += 3600
        return int(target)
    target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, cfg["ferry.pack_hour"],
                          cfg["ferry.pack_minute"], 0, 0, 0, -1))
    if target <= current:
        target += 86400
    return int(target)


# ---------------------------------------------------------------- 包任务状态（内存）
def _task_steps(task_id):
    if not task_id:
        return []
    task = _pack_tasks.setdefault(task_id, {"task_id": task_id, "status": "running",
                                            "steps": [], "started_at": int(time.time()),
                                            "finished_at": None, "error": None,
                                            "result": None})
    return task["steps"]


def _step(steps, name, status, message, done=False):
    if not steps and not isinstance(steps, list):
        return
    for item in steps:
        if item["name"] == name:
            item.update({"status": status, "message": message})
            break
    else:
        steps.append({"name": name, "status": status, "message": message})
    if done:
        for item in steps:
            if item["name"] == name:
                item["status"] = "ok"


def _run_pack_task(task_id):
    task = _pack_tasks[task_id]
    try:
        result = build_package(task_id)
        task.update({"status": "success", "result": result, "finished_at": int(time.time())})
    except FerryError as exc:
        task.update({"status": "failed", "error": {"code": exc.code, "message": exc.message},
                     "finished_at": int(time.time())})
    except Exception as exc:
        task.update({"status": "failed",
                     "error": {"code": "FERRY_E_FORMAT", "message": "打包失败：%s" % exc},
                     "finished_at": int(time.time())})
        for step in task["steps"]:
            if step["status"] == "running":
                step.update({"status": "failed", "message": task["error"]["message"]})
    task["steps"] = task["steps"]


# ---------------------------------------------------------------- 导入校验
class _Checked(object):
    def __init__(self, raw, file_name, operator, source_ip):
        self.raw = raw
        self.file_name = _safe_name(file_name)
        self.operator = operator
        self.source_ip = source_ip
        self.file_sha256 = hashlib.sha256(raw).hexdigest()
        self.manifest = None
        self.servers = None
        self.metrics = None
        self.uid = None
        self.key_id = ""
        self.signature_ok = 0
        self.steps = []
        self.tmp_dir = None


def _record_step(checked, name, status, message):
    checked.steps.append({"name": name, "status": status, "message": message})


def _read_package(checked):
    """解包并校验路径安全，返回四个文件的字节。"""
    try:
        tar = tarfile.open(fileobj=io.BytesIO(checked.raw), mode="r:gz")
    except (tarfile.TarError, OSError):
        raise FerryError("FERRY_E_FORMAT", "包格式不正确或已损坏（FERRY_E_FORMAT），请重新从外网导出")
    files = {}
    total_bytes = 0
    try:
        for member in tar.getmembers():
            name = member.name
            if member.isdir():
                continue
            if member.issym() or member.islnk() or not member.isfile():
                raise FerryError("FERRY_E_FORMAT", "包内含非普通文件，已拒绝导入")
            if name not in PACKAGE_FILES or "/" in name or "\\" in name or name.startswith("."):
                raise FerryError("FERRY_E_FORMAT", "包内出现不允许的文件：%s" % name[:80])
            if member.size > MAX_MEMBER_BYTES:
                raise FerryError("FERRY_E_SIZE", "包内文件过大：%s" % name)
            total_bytes += member.size
            if total_bytes > MAX_TOTAL_BYTES:
                raise FerryError("FERRY_E_SIZE", "包解压后总大小超过上限（防解压炸弹）")
            extracted = tar.extractfile(member)
            files[name] = extracted.read() if extracted else b""
    except FerryError:
        raise
    except (tarfile.TarError, OSError, EOFError, ValueError):
        raise FerryError("FERRY_E_FORMAT",
                         "包格式不正确或已损坏（FERRY_E_FORMAT），请重新从外网导出") from None
    finally:
        tar.close()
    missing = [name for name in PACKAGE_FILES if name not in files]
    if missing:
        raise FerryError("FERRY_E_FORMAT", "包缺少必需文件：%s" % "、".join(missing))
    return files


def _validate_servers(servers):
    if not isinstance(servers, list):
        raise FerryError("FERRY_E_DATA", "servers.json 必须是数组")
    if len(servers) > MAX_SERVERS:
        raise FerryError("FERRY_E_DATA", "服务器数量超过上限 %d" % MAX_SERVERS)
    result, seen = [], set()
    for index, item in enumerate(servers):
        if not isinstance(item, dict):
            raise FerryError("FERRY_E_DATA", "第 %d 条服务器记录格式不正确" % (index + 1))
        ext_id = item.get("ext_id")
        if not isinstance(ext_id, str) or not ext_id.strip() or len(ext_id) > 64:
            raise FerryError("FERRY_E_DATA", "第 %d 条服务器记录 ext_id 非法" % (index + 1))
        if ext_id in seen:
            raise FerryError("FERRY_E_DATA", "服务器 ext_id 重复：%s" % ext_id)
        seen.add(ext_id)
        name = item.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            raise FerryError("FERRY_E_DATA", "第 %d 条服务器记录名称非法" % (index + 1))
        ip = item.get("ip")
        try:
            ipaddress.ip_address(str(ip))
        except ValueError:
            raise FerryError("FERRY_E_DATA",
                             "第 %d 条服务器记录 IP 非法：%s" % (index + 1, str(ip)[:40])) from None
        server_type = item.get("type")
        if server_type not in SERVER_TYPES:
            raise FerryError("FERRY_E_DATA",
                             "第 %d 条服务器记录类型非法：%s" % (index + 1, str(server_type)[:20]))
        roles = item.get("roles") or []
        if not isinstance(roles, list) or any(not isinstance(r, str) for r in roles):
            raise FerryError("FERRY_E_DATA", "第 %d 条服务器记录 roles 非法" % (index + 1))
        cleaned = dict(item)
        cleaned["roles"] = join_roles(roles)
        result.append(cleaned)
    return result


def _validate_metrics(lines, snapshot_ts, window_from):
    metrics = []
    if len(lines) > MAX_METRICS:
        raise FerryError("FERRY_E_DATA", "指标点数量超过上限 %d" % MAX_METRICS)
    numeric = (float, int)
    for index, line in enumerate(lines, 1):
        try:
            item = json.loads(line)
        except ValueError:
            raise FerryError("FERRY_E_DATA", "第 %d 行指标记录不是合法 JSON" % index) from None
        if not isinstance(item, dict):
            raise FerryError("FERRY_E_DATA", "第 %d 行指标记录格式不正确" % index)
        ext_id = item.get("ext_id")
        if not isinstance(ext_id, str) or not ext_id:
            raise FerryError("FERRY_E_DATA", "第 %d 行指标记录缺少 ext_id" % index)
        ts = item.get("ts")
        # type() 精确判定：bool 是 int 子类，必须排除（与 isinstance 版本行为一致但更快）
        if type(ts) is not int:
            raise FerryError("FERRY_E_DATA", "第 %d 行指标记录 ts 必须是整数" % index)
        if ts > snapshot_ts + 3600 or ts < window_from - 86400:
            raise FerryError("FERRY_E_DATA",
                             "第 %d 行指标时间超出包快照窗口（FERRY_E_DATA）" % index)
        for field in ("cpu_avg", "cpu_max", "mem_avg", "mem_max", "load1", "load5",
                      "load15", "rx_kbps", "tx_kbps"):
            value = item.get(field)
            if value is not None and type(value) not in numeric:
                raise FerryError("FERRY_E_DATA",
                                 "第 %d 行指标字段 %s 必须是数值" % (index, field))
        metrics.append(item)
    return metrics


def _parse_and_verify(checked, apply):
    cfg = config.get_all()
    files = _read_package(checked)
    _record_step(checked, "format", "ok", "包结构与路径安全校验通过")

    try:
        manifest = json.loads(files["manifest.json"].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise FerryError("FERRY_E_FORMAT", "manifest.json 不是合法 JSON")
    if not isinstance(manifest, dict):
        raise FerryError("FERRY_E_FORMAT", "manifest.json 必须是对象")
    missing = [key for key in MANIFEST_REQUIRED if key not in manifest]
    if missing:
        raise FerryError("FERRY_E_FORMAT", "manifest.json 缺少字段：%s" % "、".join(missing))
    checked.manifest = manifest

    version = manifest.get("format_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise FerryError("FERRY_E_FORMAT", "manifest.format_version 必须是整数")
    if version > FORMAT_VERSION:
        raise FerryError("FERRY_E_VERSION",
                         "包格式版本 %d 高于当前支持的 %d，请升级内网系统（FERRY_E_VERSION）"
                         % (version, FORMAT_VERSION))
    if version < 1:
        raise FerryError("FERRY_E_FORMAT", "包格式版本非法")
    _record_step(checked, "version", "ok", "格式版本 %d 兼容" % version)

    site_key = manifest.get("site_key")
    if not isinstance(site_key, str) or not SITE_KEY_RE.match(site_key):
        raise FerryError("FERRY_E_FORMAT", "manifest.site_key 非法")
    if site_key == cfg["ferry.site_key"]:
        raise FerryError("FERRY_E_SITE_MISMATCH",
                         "包站点标识与本侧站点相同，无法导入本机生成的包（FERRY_E_SITE_MISMATCH）")
    _record_step(checked, "site", "ok", "站点 %s（%s）" % (site_key, manifest.get("site_name") or ""))

    content_sha256 = manifest.get("content_sha256")
    if not isinstance(content_sha256, str) or len(content_sha256) != 64:
        raise FerryError("FERRY_E_FORMAT", "manifest.content_sha256 非法")
    digest = content_digest(manifest, files["servers.json"], files["metrics.ndjson"])
    if digest != content_sha256:
        raise FerryError("FERRY_E_CHECKSUM",
                         "包内容摘要不一致，可能已被修改（FERRY_E_CHECKSUM）")
    _record_step(checked, "checksum", "ok", "内容摘要一致 %s…" % content_sha256[:12])

    key_id = manifest.get("signer_key_id")
    if manifest.get("signature_alg") != SIGNATURE_ALG:
        raise FerryError("FERRY_E_FORMAT", "不支持的签名算法：%s" % manifest.get("signature_alg"))
    if not isinstance(key_id, str) or not SITE_KEY_RE.match(key_id or ""):
        raise FerryError("FERRY_E_FORMAT", "manifest.signer_key_id 非法")
    db = get_db()
    # P2-R01：只按 manifest.signer_key_id 精确取公钥验签；未知/已停用 key_id 一律拒绝，
    # 绝不再回退到“全部启用公钥逐一尝试”，否则任意一把钥匙都能为任意站点签名。
    key_row = db.execute(
        "SELECT * FROM ferry_public_keys WHERE key_id = ? AND enabled = 1", (key_id,)
    ).fetchone()
    if key_row is None:
        raise FerryError(
            "FERRY_E_KEY_UNKNOWN",
            "未找到签名公钥 key_id=%s，请先在“公钥管理”中导入该 key_id 对应的公钥"
            "（FERRY_E_KEY_UNKNOWN）" % key_id[:64])
    bound_site = _key_site(key_row)
    if not bound_site:
        # 红队 r2 / N-01：未绑定公钥一律拒绝，不再按包内容首次导入即 TOFU 绑定
        raise FerryError(
            "FERRY_E_KEY_UNBOUND",
            "公钥 %s 尚未绑定站点，请管理员先在公钥管理中绑定 site_key 后再导入"
            "（FERRY_E_KEY_UNBOUND）" % key_id)
    if bound_site != site_key:
        raise FerryError(
            "FERRY_E_SITE_MISMATCH",
            "公钥 %s 归属站点 %s，不能为站点 %s 的包验签（FERRY_E_SITE_MISMATCH）"
            % (key_id, bound_site, site_key))

    try:
        signature = base64.b64decode(files["signature.ed25519"].strip())
    except (ValueError, TypeError):
        raise FerryError("FERRY_E_FORMAT", "签名文件不是合法的 Base64") from None
    try:
        public_key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(key_row["public_key"]))
        public_key.verify(signature, content_sha256.encode("ascii"))
    except (InvalidSignature, ValueError, TypeError):
        raise FerryError("FERRY_E_SIGNATURE",
                         "签名校验失败：包内容可能被修改，已拒绝导入（FERRY_E_SIGNATURE）") from None
    checked.key_id = key_id
    _record_step(checked, "key", "ok",
                 "公钥 %s 已启用（归属站点 %s）" % (key_id, bound_site))
    checked.signature_ok = 1
    _record_step(checked, "signature", "ok",
                 "Ed25519 验签通过（%s）" % (key_row["fingerprint"] or "")[:23])

    seq = manifest.get("seq")
    snapshot_ts = manifest.get("snapshot_ts")
    window_from = manifest.get("window_from")
    for name, value in (("seq", seq), ("snapshot_ts", snapshot_ts), ("window_from", window_from)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise FerryError("FERRY_E_FORMAT", "manifest.%s 必须是整数" % name)
    if seq <= 0:
        raise FerryError("FERRY_E_FORMAT", "manifest.seq 必须大于 0")
    checked.uid = package_uid(site_key, seq, snapshot_ts, content_sha256)

    db = get_db()
    existing = db.execute("SELECT * FROM ferry_packages WHERE package_uid = ?",
                          (checked.uid,)).fetchone()
    if existing is not None:
        _record_step(checked, "duplicate", "ok", "重复包，已跳过")
        manifest["_duplicate_at"] = existing["imported_at"] or 0
        return checked
    conflict = db.execute(
        "SELECT package_uid, snapshot_ts FROM ferry_packages WHERE site_key = ? AND seq = ?",
        (site_key, seq),
    ).fetchone()
    if conflict is not None:
        raise FerryError("FERRY_E_SEQ_CONFLICT",
                         "包序号 %06d 已存在但内容不同，已拒绝；请联系外网管理员确认"
                         "（FERRY_E_SEQ_CONFLICT）" % seq)

    # P2-R02：序号单调 + 跨度上限 + 快照时间新鲜度。序号回退/跳跃过大/时间漂移
    # 都会让 latest_seq 被污染、真实服务器被误判离线，这里一律拒绝。
    site_row = db.execute("SELECT * FROM ferry_sites WHERE site_key = ?",
                          (site_key,)).fetchone()
    latest_seq = int(site_row["latest_seq"] or 0) if site_row is not None else 0
    if seq <= latest_seq:
        raise FerryError(
            "FERRY_E_SEQ_RANGE",
            "包序号 %06d 早于或等于本侧已导入的最新序号 %06d，疑似旧包重放，已拒绝"
            "（FERRY_E_SEQ_RANGE）" % (seq, latest_seq))
    max_jump = cfg["ferry.max_seq_jump"]
    if seq - latest_seq > max_jump:
        raise FerryError(
            "FERRY_E_SEQ_RANGE",
            "包序号 %06d 比本侧最新序号 %06d 超出允许跨度 %d，疑似伪造序号，已拒绝"
            "（FERRY_E_SEQ_RANGE）" % (seq, latest_seq, max_jump))
    now = int(time.time())
    skew = cfg["ferry.max_snapshot_skew_hours"] * 3600
    max_age = cfg["ferry.max_package_age_days"] * 86400
    if snapshot_ts > now + skew:
        raise FerryError("FERRY_E_TIME_DRIFT",
                         "快照时间比本机时间超前超过 %d 小时，已拒绝（FERRY_E_TIME_DRIFT）"
                         % cfg["ferry.max_snapshot_skew_hours"])
    if now - snapshot_ts > max_age:
        raise FerryError("FERRY_E_TIME_DRIFT",
                         "快照时间早于 %d 天前，疑似旧介质重放，已拒绝（FERRY_E_TIME_DRIFT）"
                         % cfg["ferry.max_package_age_days"])
    last_ts = int(site_row["last_snapshot_ts"] or 0) if site_row is not None else 0
    if last_ts and snapshot_ts < last_ts:
        raise FerryError("FERRY_E_TIME_DRIFT",
                         "快照时间早于本侧已导入的最新快照，已拒绝（FERRY_E_TIME_DRIFT）")
    _record_step(checked, "duplicate", "ok", "非重复包")
    _record_step(checked, "seq", "ok", "序号 %06d（本侧最新 %06d，允许跨度 %d）"
                 % (seq, latest_seq, max_jump))

    try:
        servers = json.loads(files["servers.json"].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise FerryError("FERRY_E_FORMAT", "servers.json 不是合法 JSON")
    checked.servers = _validate_servers(servers)
    metrics_text = files["metrics.ndjson"].decode("utf-8")
    checked.metrics = _validate_metrics(
        [line for line in metrics_text.splitlines() if line.strip()], snapshot_ts, window_from)
    if manifest.get("server_count") != len(checked.servers):
        raise FerryError("FERRY_E_DATA", "manifest.server_count 与实际服务器数不一致")
    if manifest.get("metric_count") != len(checked.metrics):
        raise FerryError("FERRY_E_DATA", "manifest.metric_count 与实际指标点数不一致")
    known = {item["ext_id"] for item in checked.servers}
    for index, item in enumerate(checked.metrics, 1):
        if item["ext_id"] not in known:
            raise FerryError("FERRY_E_DATA",
                             "第 %d 行指标的 ext_id 未出现在服务器清单中" % index)
    _record_step(checked, "data", "ok", "服务器 %d 台，指标点 %d 个"
                 % (len(checked.servers), len(checked.metrics)))
    return checked


def _write_import_record(checked, result, error_code, error_message, duration_ms,
                         signature_ok=None, commit=True, file_path=None):
    manifest = checked.manifest or {}
    db = get_db()
    cur = db.execute(
        "INSERT INTO ferry_imports (package_uid, site_key, seq, snapshot_ts, file_name, "
        "file_sha256, server_count, metric_count, signature_ok, result, error_code, "
        "error_message, operator, source_ip, duration_ms, file_path, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (checked.uid,
         manifest.get("site_key"), manifest.get("seq"), manifest.get("snapshot_ts"),
         checked.file_name, checked.file_sha256,
         len(checked.servers) if checked.servers is not None else manifest.get("server_count"),
         len(checked.metrics) if checked.metrics is not None else manifest.get("metric_count"),
         checked.signature_ok if signature_ok is None else signature_ok,
         result, error_code, (error_message or "")[:500], checked.operator,
         checked.source_ip, duration_ms, file_path, int(time.time())),
    )
    if commit:
        db.commit()
    return cur.lastrowid


def _set_import_file(import_id, path):
    try:
        db = get_db()
        db.execute("UPDATE ferry_imports SET file_path = ? WHERE id = ?", (path, import_id))
        db.commit()
    except Exception:
        pass


def _archive(checked, success):
    """成功包进 archive/，失败包进 quarantine/（FR-A21/A42）。"""
    sub = "archive" if success else "quarantine"
    target_dir = _dir(sub)
    name = checked.file_name
    if os.path.exists(os.path.join(target_dir, name)):
        name = "%s-%s%s" % (os.path.splitext(name)[0], secrets.token_hex(3), PACKAGE_SUFFIX)
    target = os.path.join(target_dir, name)
    with open(target, "wb") as fh:
        fh.write(checked.raw)
    return target


def _prune_archive(cfg):
    files = []
    archive_dir = os.path.join(FERRY_DIR, "archive")
    if os.path.isdir(archive_dir):
        for name in os.listdir(archive_dir):
            path = os.path.join(archive_dir, name)
            if os.path.isfile(path):
                files.append((os.path.getmtime(path), path))
    files.sort(reverse=True)
    cutoff = time.time() - cfg["ferry.retain_days"] * 86400
    for index, (mtime, path) in enumerate(files):
        if index >= cfg["ferry.retain_packages"] or mtime < cutoff:
            try:
                os.remove(path)
            except OSError:
                pass


def _remove_quiet(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _apply_import(checked, duration_ms):
    """单事务写入：包元数据、外网服务器、指标、站点状态、导入记录一起成功或回滚。"""
    cfg = config.get_all()
    manifest = checked.manifest
    site_key = manifest["site_key"]
    seq = manifest["seq"]
    snapshot_ts = manifest["snapshot_ts"]
    site_name = _clean_site_name(manifest.get("site_name")) or site_key
    now = int(time.time())
    # 性能优化：先把包落到 archive/，把 dir_path 一并写进元数据事务，
    # 省掉导入成功后再 UPDATE + 第二次 commit（每次约 2-4ms）；
    # 事务失败时回滚并删掉刚落盘的包，保持「无记录不留文件」。
    archive_path = _archive(checked, True)
    db = get_db()
    try:
        # P2-R02：site_name 只在首次建站点时落库，后续包不覆盖（防社工/钓鱼改名）
        db.execute(
            "INSERT INTO ferry_sites (site_key, site_name, role, latest_seq, last_snapshot_ts, "
            "last_import_ts, pack_interval_s, offline_pack_threshold, offline_hours, "
            "site_stale_hours, enabled, updated_at) VALUES (?, ?, 'external', ?, ?, ?, 3600, ?, ?, ?, 1, ?) "
            "ON CONFLICT(site_key) DO UPDATE SET "
            "latest_seq = MAX(ferry_sites.latest_seq, excluded.latest_seq), "
            "last_snapshot_ts = MAX(COALESCE(ferry_sites.last_snapshot_ts, 0), "
            "excluded.last_snapshot_ts), last_import_ts = excluded.last_import_ts, "
            "updated_at = excluded.updated_at",
            (site_key, site_name, seq, snapshot_ts, now,
             cfg["ferry.offline_pack_threshold"], cfg["ferry.offline_hours"],
             cfg["ferry.site_stale_hours"], now),
        )

        server_rows = []
        for item in checked.servers:
            meta = {key: item.get(key) for key in
                    ("os", "kernel", "cpu_arch", "cpu_model", "cpu_cores", "uptime_s",
                     "last_seen_ts", "extra") if item.get(key) is not None}
            server_rows.append(
                (site_key, item["ext_id"], item["name"], item["ip"], item["type"],
                 item.get("roles") or "", item.get("status"), seq, snapshot_ts,
                 item.get("probe_version"),
                 json.dumps(meta, ensure_ascii=False, sort_keys=True), now, now))
        db.executemany(
            "INSERT INTO ext_servers (site_key, ext_id, name, ip, type, roles, last_status, "
            "last_seen_seq, last_seen_snapshot_ts, probe_version, meta_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(site_key, ext_id) DO UPDATE SET "
            "name = excluded.name, ip = excluded.ip, type = excluded.type, "
            "roles = excluded.roles, "
            "last_status = CASE WHEN COALESCE(ext_servers.last_seen_seq, 0) <= excluded.last_seen_seq "
            "THEN excluded.last_status ELSE ext_servers.last_status END, "
            "last_seen_seq = MAX(COALESCE(ext_servers.last_seen_seq, 0), excluded.last_seen_seq), "
            "last_seen_snapshot_ts = MAX(COALESCE(ext_servers.last_seen_snapshot_ts, 0), "
            "excluded.last_seen_snapshot_ts), "
            "probe_version = COALESCE(excluded.probe_version, ext_servers.probe_version), "
            "meta_json = excluded.meta_json, updated_at = excluded.updated_at",
            server_rows,
        )

        if checked.metrics:
            # 性能优化：按主键 (site_key, ext_id, snapshot_ts) 顺序写入。包内顺序是按数字
            # server_id 排列的（srv-1, srv-2 … srv-10），与主键的字符串序不一致，直接写
            # 会造成 B 树页来回分裂；排序后写入是顺序追加，脏页与提交耗时都更小。
            ordered = sorted(checked.metrics, key=lambda item: (item["ext_id"], int(item["ts"])))
            db.executemany(
                "INSERT OR REPLACE INTO ext_metrics_raw (site_key, ext_id, snapshot_ts, cpu_avg, "
                "cpu_max, mem_avg, mem_max, load1, load5, load15, rx_kbps, tx_kbps, uptime_s) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(site_key, item["ext_id"], int(item["ts"]), item.get("cpu_avg"),
                  item.get("cpu_max"), item.get("mem_avg"), item.get("mem_max"),
                  item.get("load1"), item.get("load5"), item.get("load15"),
                  item.get("rx_kbps"), item.get("tx_kbps"), item.get("uptime_s"))
                 for item in ordered],
            )
            # 当天聚合（90 天保留）：只重算本包覆盖的日期区间
            ts_values = [int(item["ts"]) for item in checked.metrics]
            day_from = min(ts_values) // 86400 * 86400
            day_to = max(ts_values) // 86400 * 86400 + 86400
            db.execute(
                "INSERT INTO ext_metrics_agg (site_key, ext_id, day_ts, cpu_avg, cpu_max, "
                "mem_avg, mem_max, rx_avg, tx_avg, samples) "
                "SELECT site_key, ext_id, (snapshot_ts / 86400) * 86400 AS day_ts, "
                "AVG(cpu_avg), MAX(cpu_max), AVG(mem_avg), MAX(mem_max), "
                "AVG(rx_kbps), AVG(tx_kbps), COUNT(*) FROM ext_metrics_raw "
                "WHERE site_key = ? AND snapshot_ts >= ? AND snapshot_ts < ? "
                "GROUP BY site_key, ext_id, day_ts "
                "ON CONFLICT(site_key, ext_id, day_ts) DO UPDATE SET "
                "cpu_avg = excluded.cpu_avg, cpu_max = excluded.cpu_max, "
                "mem_avg = excluded.mem_avg, mem_max = excluded.mem_max, "
                "rx_avg = excluded.rx_avg, tx_avg = excluded.tx_avg, samples = excluded.samples",
                (site_key, day_from, day_to),
            )

        db.execute(
            "INSERT INTO ferry_packages (package_uid, site_key, seq, snapshot_ts, format_version, "
            "file_name, file_sha256, content_sha256, signer_key_id, server_count, metric_count, "
            "size_bytes, status, generated_at, imported_at, imported_by, duration_ms, dir_path) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'imported', ?, ?, ?, ?, ?)",
            (checked.uid, site_key, seq, snapshot_ts, manifest["format_version"],
             checked.file_name, checked.file_sha256, manifest["content_sha256"],
             manifest["signer_key_id"], len(checked.servers), len(checked.metrics),
             len(checked.raw), manifest.get("generated_at"), now, checked.operator,
             duration_ms, archive_path),
        )
        import_id = _write_import_record(checked, "success", None, None, duration_ms,
                                         commit=False, file_path=archive_path)
        # 红队 r2 / N-01：验签前已强制校验公钥站点归属，这里只更新使用时间，绝不回写绑定
        if checked.key_id:
            db.execute("UPDATE ferry_public_keys SET last_used_at = ? WHERE key_id = ?",
                       (now, checked.key_id))
        db.commit()
    except sqlite3.IntegrityError as exc:
        db.rollback()
        _remove_quiet(archive_path)
        raise FerryError("FERRY_E_SEQ_CONFLICT",
                         "该包序号已存在（并发导入），已拒绝（FERRY_E_SEQ_CONFLICT）",
                         detail=str(exc)) from None
    except Exception as exc:
        db.rollback()
        _remove_quiet(archive_path)
        raise FerryError("FERRY_E_DATA", "导入写库失败，已整体回滚（%s）" % exc) from None

    _prune_archive(cfg)
    return import_id, archive_path


def size_rejection(file_name, operator, source_ip, cfg, record=True):
    """包体积超限的早期拒绝（不读入内容），保持与 run_import 一致的响应与留痕。"""
    checked = _Checked(b"", file_name, operator, source_ip)
    payload = {"ok": False, "result": "rejected", "code": "FERRY_E_SIZE",
               "error_code": "FERRY_E_SIZE",
               "message": "包大小超过上限 %d MB，已拒绝" % cfg["ferry.max_package_mb"],
               "steps": [{"name": "size", "status": "failed"}],
               "checks": [{"name": "format", "ok": False, "passed": False,
                           "status": "failed", "message": "包大小超限，未读取内容"}]}
    if record:
        try:
            _write_import_record(checked, "rejected", "FERRY_E_SIZE", payload["message"], 0,
                                 signature_ok=0)
        except Exception:
            pass
    return JSONResponse(payload, status_code=413)


def run_import(raw, file_name, operator, source_ip, apply=True, max_mb=None):
    """完整导入流程；返回 (http_status, payload)。apply=False 只做预检不写业务数据。"""
    started = time.time()
    checked = _Checked(raw, file_name, operator, source_ip)
    cfg = config.get_all()
    limit = (max_mb or cfg["ferry.max_package_mb"]) * 1024 * 1024
    if len(raw) > limit:
        checked.manifest = {}
        checked.uid = None
        payload = {"ok": False, "result": "rejected", "code": "FERRY_E_SIZE",
                   "error_code": "FERRY_E_SIZE",
                   "message": "包大小超过上限 %d MB，已拒绝" % cfg["ferry.max_package_mb"],
                   "steps": [{"name": "size", "status": "failed"}],
                   "checks": [{"name": "format", "ok": False, "passed": False,
                               "status": "failed", "message": "包大小超限，未读取内容"}]}
        if apply:
            _write_import_record(checked, "rejected", "FERRY_E_SIZE", payload["message"],
                                 int((time.time() - started) * 1000), signature_ok=0)
        return 413, payload

    try:
        checked = _parse_and_verify(checked, apply)
    except (FerryError, sqlite3.Error) as exc:
        if isinstance(exc, sqlite3.Error):
            # 数据库异常（如表结构/连接问题）一律兜底成格式错误，绝不冒成 500
            exc = FerryError("FERRY_E_FORMAT",
                             "导入校验时数据库异常，已拒绝（FERRY_E_FORMAT）",
                             detail=str(exc))
        duration = int((time.time() - started) * 1000)
        checked.steps.append({"name": "error", "status": "failed", "message": exc.message})
        payload = {"ok": False, "result": "rejected", "code": exc.code,
                   "error_code": exc.code, "message": exc.message, "detail": exc.detail,
                   "duration_ms": duration,
                   "checks": _ui_checks(checked, False, exc.message, 0, 0),
                   "steps": checked.steps}
        if apply:
            try:
                import_id = _write_import_record(checked, "rejected", exc.code, exc.message,
                                                 duration)
                _set_import_file(import_id, _archive(checked, False))
            except Exception:
                pass
        return ERROR_STATUS.get(exc.code, 400), payload

    manifest = checked.manifest
    server_count = (len(checked.servers) if checked.servers is not None
                    else manifest.get("server_count") or 0)
    metric_count = (len(checked.metrics) if checked.metrics is not None
                    else manifest.get("metric_count") or 0)
    package = {
        "site_key": manifest.get("site_key"), "seq": manifest.get("seq"),
        "snapshot_ts": manifest.get("snapshot_ts"),
        "server_count": server_count, "metric_count": metric_count,
        "size_bytes": len(checked.raw), "file_name": checked.file_name,
        "format_version": manifest.get("format_version"),
        "content_sha256": manifest.get("content_sha256"),
    }
    duplicate = manifest.get("_duplicate_at")
    if "_duplicate_at" in manifest:
        duration = int((time.time() - started) * 1000)
        message = "该包已于 %s 导入，本次已跳过，未重复写入" % (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(duplicate)) if duplicate
            else "此前")
        if not apply:
            return 200, {"ok": True, "result": "duplicate", "duplicate": True,
                         "duplicate_info": {"imported_at": duplicate},
                         "checks": _ui_checks(checked, True, message,
                                              server_count, metric_count),
                         "steps": checked.steps, "package_uid": checked.uid,
                         "package": package, "duration_ms": duration,
                         "imported_at": duplicate,
                         "message": message}
        import_id = _write_import_record(checked, "duplicate", "FERRY_E_DUPLICATE",
                                         message, duration)
        existing_pkg = get_db().execute(
            "SELECT dir_path FROM ferry_packages WHERE package_uid = ?", (checked.uid,)
        ).fetchone()
        if existing_pkg is not None:
            _set_import_file(import_id, existing_pkg["dir_path"])
        return 200, {"ok": True, "result": "duplicate", "code": "FERRY_E_DUPLICATE",
                     "error_code": "FERRY_E_DUPLICATE", "message": message,
                     "import_id": import_id, "duration_ms": duration,
                     "imported_at": duplicate, "package": package,
                     "steps": checked.steps, "package_uid": checked.uid}

    if not apply:
        return 200, {"ok": True, "result": "ready", "duplicate": False,
                     "checks": _ui_checks(checked, True, None, server_count, metric_count),
                     "steps": checked.steps, "package_uid": checked.uid,
                     "duration_ms": int((time.time() - started) * 1000),
                     "package": package,
                     "precheck": dict(package, file_sha256=checked.file_sha256,
                                      site_name=manifest.get("site_name"),
                                      signer_key_id=manifest.get("signer_key_id"))}

    duration = int((time.time() - started) * 1000)
    try:
        import_id, path = _apply_import(checked, duration)
    except FerryError as exc:
        payload = {"ok": False, "result": "rejected", "code": exc.code,
                   "error_code": exc.code, "message": exc.message, "duration_ms": duration,
                   "checks": _ui_checks(checked, False, exc.message,
                                        server_count, metric_count),
                   "steps": checked.steps}
        try:
            import_id = _write_import_record(checked, "rejected", exc.code, exc.message,
                                             duration)
            _set_import_file(import_id, _archive(checked, False))
        except Exception:
            pass
        return ERROR_STATUS.get(exc.code, 400), payload

    return 200, {"ok": True, "result": "success",
                 "message": "导入成功：%d 台服务器，%d 个指标点，耗时 %.1fs"
                            % (len(checked.servers), len(checked.metrics), duration / 1000.0),
                 "import_id": import_id, "package_uid": checked.uid,
                 "archive_path": path, "steps": checked.steps,
                 "checks": _ui_checks(checked, True, None, server_count, metric_count),
                 "duration_ms": duration, "imported_at": int(time.time()),
                 "package": package,
                 "server_count": len(checked.servers),
                 "metric_count": len(checked.metrics)}


# ---------------------------------------------------------------- 接口
class PublicKeyBody(BaseModel):
    key_id: str
    public_key: str
    enabled: int = 1


def _ui_checks(checked, ok, error_message, server_count, metric_count):
    """把内部校验步骤映射成前端 8 步顺序（选择包/摘要/验签/站点序号/版本/去重/字段/汇总）。

    失败时只返回已执行到的步骤 + 失败步骤，后续步骤留给前端显示“—”，不伪造通过。
    """
    order = ["format", "digest", "signature", "site_seq", "version",
             "duplicate", "data", "summary"]
    step_map = {"format": "format", "checksum": "digest", "key": "signature",
                "signature": "signature", "site": "site_seq", "version": "version",
                "duplicate": "duplicate", "data": "data"}
    by_name = {}
    for step in checked.steps or []:
        key = step_map.get(step.get("name"))
        if key and key not in by_name:
            by_name[key] = step
    checks = []
    for name in order:
        if name == "summary":
            if not ok and len(checks) < 7:
                break
            checks.append({"name": name, "ok": ok,
                           "status": "ok" if ok else "failed",
                           "passed": ok,
                           "message": "服务器 %d 台 / 指标点 %d 个"
                                      % (server_count, metric_count)})
            continue
        step = by_name.get(name)
        if step is None:
            break
        passed = step.get("status") == "ok"
        checks.append({"name": name, "ok": passed, "passed": passed,
                       "status": step.get("status"), "message": step.get("message", "")})
        if not passed:
            return checks
    if not ok and len(checks) < len(order):
        checks.append({"name": order[len(checks)], "ok": False, "passed": False,
                       "status": "failed", "message": error_message})
    return checks


def _stats(mode, cfg):
    """页面 KPI 统计：外网看打包/outbox，内网看导入记录。"""
    db = get_db()
    if mode == "external":
        outbox = outbox_stats(cfg)
        latest = db.execute(
            "SELECT MAX(seq) AS s FROM ferry_packages WHERE site_key = ?",
            (cfg["ferry.site_key"],)).fetchone()["s"]
        return {"latest_seq": latest, "last_pack_at": outbox["last_pack_at"],
                "next_pack_at": outbox["next_pack_at"],
                "package_count": outbox["package_count"],
                "outbox_bytes": outbox["size_bytes"]}
    latest = db.execute(
        "SELECT MAX(seq) AS s, MAX(snapshot_ts) AS ts FROM ferry_packages "
        "WHERE status = 'imported'").fetchone()
    last = db.execute(
        "SELECT seq, site_key, created_at FROM ferry_imports WHERE result = 'success' "
        "ORDER BY created_at DESC, id DESC LIMIT 1").fetchone()
    counts = {row["result"]: row["c"] for row in db.execute(
        "SELECT result, COUNT(*) AS c FROM ferry_imports GROUP BY result").fetchall()}
    week = int(time.time()) - 7 * 86400
    imported_7d = db.execute(
        "SELECT COUNT(*) AS c FROM ferry_imports WHERE result = 'success' AND created_at >= ?",
        (week,)).fetchone()["c"]
    return {
        "latest_seq": latest["s"], "last_snapshot_ts": latest["ts"],
        "last_import_at": last["created_at"] if last else None,
        "last_seq": last["seq"] if last else None,
        "last_site_key": last["site_key"] if last else None,
        "imported_count": counts.get("success", 0),
        "imported_7d": imported_7d,
        "duplicate_count": counts.get("duplicate", 0),
        "rejected_count": counts.get("rejected", 0),
    }


@router.get("/api/ferry/config")
def get_config(request: Request):
    require_admin(request)
    all_cfg = config.get_all()
    # 对前端暴露不带前缀的键（与需求文档 5.1 的 {site_key, site_name, ...} 一致）
    ferry_cfg = {key[len("ferry."):]: value for key, value in all_cfg.items()
                 if key.startswith("ferry.")}
    if ferry_cfg.get("window") == "1period":
        ferry_cfg["window"] = "1p"          # 前端 select 使用 1p
    ferry_cfg["window_std"] = all_cfg["ferry.window"]
    mode = config.site_mode()
    active = _setting("ferry.active_key_id", "")
    signing = None
    if active and os.path.isfile(_key_path(active)):
        try:
            signing = public_key_info(active)
        except Exception:
            signing = None
    return json_response({
        "config": ferry_cfg,
        "site_mode": mode,
        "site_key": ferry_cfg.get("site_key"),
        "site_name": ferry_cfg.get("site_name"),
        "signing_key": signing,
        "signing_keys": [{"key_id": key} for key in _key_ids()],
        "stats": _stats(mode, all_cfg),
        "outbox": outbox_stats(all_cfg) if mode == "external" else None,
        "last_pack_error": _setting("ferry.last_pack_error", "") or None,
        "last_pack_attempt": int(_setting("ferry.last_pack_attempt", "0") or 0) or None,
        "public_key_count": get_db().execute(
            "SELECT COUNT(*) AS c FROM ferry_public_keys WHERE enabled = 1").fetchone()["c"],
    })



@router.put("/api/ferry/config")
def put_config(request: Request, body: dict):
    user = require_admin(request)
    # 兼容两种写法：{"site_key":...}（需求文档）与 {"ferry.site_key":...}（内部命名）
    data, unknown = {}, []
    for key, value in body.items():
        name = key if key.startswith("ferry.") else "ferry." + key
        if name == "ferry.window" and value == "1p":
            value = "1period"       # 前端 select 的 1p 对齐需求文档 1period
        if name in config.SPEC:
            data[name] = value
        else:
            unknown.append(key)
    if not data:
        raise HTTPException(status_code=400, detail="没有可保存的摆渡配置项")
    if unknown:
        raise HTTPException(status_code=400, detail="不支持的配置项：%s" % "、".join(unknown))
    try:
        config.update(data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    saved = {key[len("ferry."):]: value
             for key, value in config.get_all().items() if key.startswith("ferry.")}
    if saved.get("window") == "1period":
        saved["window"] = "1p"
    return {"ok": True, "config": saved, "saved_by": user["username"]}


@router.post("/api/ferry/pack")
async def pack_now(request: Request):
    require_admin(request)
    mode = config.site_mode()
    if mode != "external":
        raise HTTPException(status_code=400, detail="仅外网侧（site_mode=external）支持打包")
    cfg = config.get_all()
    if not cfg["ferry.site_key"]:
        raise HTTPException(status_code=400, detail="请先在摆渡配置中填写站点标识（site_key）")
    task_id = secrets.token_hex(8)
    _pack_tasks[task_id] = {"task_id": task_id, "status": "running", "steps": [],
                            "started_at": int(time.time()), "finished_at": None,
                            "error": None, "result": None}
    if len(_pack_tasks) > 20:
        for key in sorted(_pack_tasks, key=lambda k: _pack_tasks[k]["started_at"])[:-20]:
            _pack_tasks.pop(key, None)
    task = asyncio.get_running_loop().create_task(asyncio.to_thread(_run_pack_task, task_id))
    _pack_running.add(task)  # 持有引用，防止任务在运行中被回收
    task.add_done_callback(_pack_running.discard)
    return {"ok": True, "task_id": task_id}

@router.get("/api/ferry/pack/status")
def pack_status(request: Request, task_id: str = ""):
    require_admin(request)
    task = _pack_tasks.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="打包任务不存在或已过期")
    steps = task.get("steps") or []
    done = len([s for s in steps if s.get("status") == "ok"])
    payload = dict(task)
    payload["task_id"] = task_id
    payload["progress"] = 100 if task.get("status") == "success" else int(done * 100 / 4)
    if task.get("result"):
        payload["package"] = task["result"]
    error = task.get("error") or {}
    payload["error_code"] = error.get("code")
    payload["message"] = error.get("message")
    return json_response(payload)



@router.get("/api/ferry/packages")
def list_packages(request: Request, limit: int = 20, before: int = 0):
    require_admin(request)
    limit = min(100, max(1, limit))
    db = get_db()
    where, params = "", []
    if before:
        where, params = "WHERE seq < ?", [before]
    rows = db.execute(
        "SELECT * FROM ferry_packages %s ORDER BY seq DESC LIMIT ?" % where,
        params + [limit],
    ).fetchall()
    items = []
    for row in rows:
        file_exists = bool(row["dir_path"] and os.path.isfile(row["dir_path"]))
        items.append({
            "package_uid": row["package_uid"],
            "site_key": row["site_key"],
            "seq": row["seq"],
            "snapshot_ts": row["snapshot_ts"],
            "format_version": row["format_version"],
            "file_name": row["file_name"],
            "file_sha256": row["file_sha256"],
            "content_sha256": row["content_sha256"],
            "signer_key_id": row["signer_key_id"],
            "server_count": row["server_count"],
            "metric_count": row["metric_count"],
            "size_bytes": row["size_bytes"],
            "status": row["status"],
            "error_code": row["error_code"],
            "error_message": None,
            "generated_at": row["generated_at"],
            "imported_at": row["imported_at"],
            "imported_by": row["imported_by"],
            "duration_ms": row["duration_ms"],
            "file_exists": file_exists,
        })
    total = db.execute("SELECT COUNT(*) AS c FROM ferry_packages").fetchone()["c"]
    return json_response({"items": items, "total": total})



@router.get("/api/ferry/packages/{package_uid}/download")
def download_package(package_uid: str, request: Request):
    require_admin(request)
    row = get_db().execute("SELECT * FROM ferry_packages WHERE package_uid = ?",
                           (package_uid,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="包不存在")
    path = row["dir_path"] or ""
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="包文件已被清理（仅保留最近若干个包）")
    root = os.path.realpath(FERRY_DIR) + os.sep
    if not os.path.realpath(path).startswith(root):
        raise HTTPException(status_code=404, detail="包文件路径非法")
    return FileResponse(path, media_type="application/gzip", filename=row["file_name"])


class _BodyTooLarge(Exception):
    pass


async def _read_body_limited(request, limit):
    """流式读取请求体，超过上限立即中断（P3-R15），避免先落盘/占满内存再 413。"""
    chunks = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise _BodyTooLarge()
        chunks.append(chunk)
    return b"".join(chunks)


def _limit_receive(request, limit):
    """给 multipart 解析器套一层字节计数：超出上限时中断解析，而不是读完再判。"""
    received = 0
    original = request._receive

    async def limited():
        nonlocal received
        message = await original()
        if message.get("type") == "http.request":
            received += len(message.get("body", b"") or b"")
            if received > limit:
                raise _BodyTooLarge()
        return message

    request._receive = limited


@router.post("/api/ferry/import")
async def import_package(request: Request, precheck: int = 0, file_name: str = "",
                         mode: str = "", dry_run: int = 0):
    user = require_admin(request)
    current_mode = config.site_mode()
    if current_mode == "external":
        raise HTTPException(status_code=400, detail="外网侧不支持导入，请在内网侧操作")
    if mode in ("precheck", "dry_run") or dry_run:
        precheck = 1
    cfg = config.get_all()
    limit = cfg["ferry.max_package_mb"] * 1024 * 1024
    content_type = (request.headers.get("content-type") or "").lower()
    name = file_name or request.headers.get("x-file-name") or "upload.lmsnap"
    # P3-R15：先看 Content-Length 硬拒绝，再看流式字节数，避免整包读入后才 413
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > limit + 1024 * 1024:
        return size_rejection(name, user["username"], audit.client_ip(request), cfg,
                              record=not bool(precheck))

    if content_type.startswith("multipart/form-data"):
        _limit_receive(request, limit + 1024 * 1024)
        try:
            form = await request.form(max_part_size=limit + 1024 * 1024)
        except _BodyTooLarge:
            return size_rejection(name, user["username"], audit.client_ip(request), cfg,
                                  record=not bool(precheck))
        except Exception:
            raise HTTPException(status_code=400,
                                detail="表单解析失败，请使用 multipart/form-data 上传文件") from None
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(status_code=400, detail="请上传 .lmsnap 文件（字段名 file）")
        name = getattr(upload, "filename", "") or name
        raw = await upload.read()
        if precheck == 0 and str(form.get("precheck") or "") in ("1", "true"):
            precheck = 1
    else:
        try:
            raw = await _read_body_limited(request, limit)
        except _BodyTooLarge:
            return size_rejection(name, user["username"], audit.client_ip(request), cfg,
                                  record=not bool(precheck))

    if len(raw) > limit:
        return size_rejection(name, user["username"], audit.client_ip(request), cfg,
                              record=not bool(precheck))

    try:
        status, payload = await asyncio.to_thread(
            run_import, raw, name, user["username"], audit.client_ip(request), not bool(precheck))
    except sqlite3.Error as exc:
        # 兜底：导入链路上任何数据库异常都返回 400 FERRY_E_FORMAT，不冒成 500
        payload = {"ok": False, "result": "rejected", "code": "FERRY_E_FORMAT",
                   "error_code": "FERRY_E_FORMAT",
                   "message": "导入校验时数据库异常，已拒绝（FERRY_E_FORMAT）",
                   "detail": str(exc), "steps": [{"name": "error", "status": "failed",
                                                  "message": str(exc)}]}
        status = ERROR_STATUS["FERRY_E_FORMAT"]
    return JSONResponse(payload, status_code=status)


@router.get("/api/ferry/imports")
def list_imports(request: Request, site: str = "", result: str = "",
                 page: int = 1, page_size: int = 20,
                 from_ts: int = Query(0, alias="from"), to_ts: int = Query(0, alias="to")):
    require_user(request)
    if result and result not in ("success", "duplicate", "rejected"):
        raise HTTPException(status_code=400, detail="结果筛选值不合法")
    page = max(1, page)
    page_size = min(100, max(1, page_size))
    where, params = [], []
    if site:
        where.append("site_key = ?")
        params.append(site)
    if result:
        where.append("result = ?")
        params.append(result)
    if from_ts:
        where.append("created_at >= ?")
        params.append(from_ts)
    if to_ts:
        where.append("created_at <= ?")
        params.append(to_ts)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    db = get_db()
    total = db.execute("SELECT COUNT(*) AS c FROM ferry_imports %s" % clause,
                       params).fetchone()["c"]
    rows = db.execute(
        "SELECT * FROM ferry_imports %s ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
        % clause, params + [page_size, (page - 1) * page_size],
    ).fetchall()
    return json_response({"items": [_import_row(row) for row in rows], "total": total,
                          "page": page, "page_size": page_size})



def _import_row(row):
    path = row["file_path"] or ""
    has_file = bool(path and os.path.isfile(path))
    return {
        "id": row["id"],
        "package_uid": row["package_uid"],
        "site_key": row["site_key"],
        "seq": row["seq"],
        "snapshot_ts": row["snapshot_ts"],
        "file_name": row["file_name"],
        "file_sha256": row["file_sha256"],
        "server_count": row["server_count"],
        "metric_count": row["metric_count"],
        "signature_ok": bool(row["signature_ok"]),
        "result": row["result"],
        "error_code": row["error_code"],
        "error_message": row["error_message"],
        "operator": row["operator"],
        "source_ip": row["source_ip"],
        "duration_ms": row["duration_ms"],
        "created_at": row["created_at"],
        "file_exists": has_file,
        "download_url": ("/api/ferry/imports/%d/download" % row["id"]) if has_file else None,
    }


@router.get("/api/ferry/imports/{import_id}/download")
def download_import_file(import_id: int, request: Request):
    """管理员下载导入记录对应的包文件：成功包在 archive/，失败包在 quarantine/（FR-A21）。"""
    require_admin(request)
    row = get_db().execute("SELECT * FROM ferry_imports WHERE id = ?", (import_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="导入记录不存在")
    path = row["file_path"] or ""
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="包文件已被清理或未落盘")
    root = os.path.realpath(FERRY_DIR) + os.sep
    if not os.path.realpath(path).startswith(root):
        raise HTTPException(status_code=404, detail="包文件路径非法")
    return FileResponse(path, media_type="application/gzip", filename=row["file_name"])


@router.get("/api/ferry/imports/{import_id}")
def import_detail(import_id: int, request: Request):
    user = require_user(request)
    row = get_db().execute("SELECT * FROM ferry_imports WHERE id = ?", (import_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="导入记录不存在")
    item = _import_row(row)
    # viewer 不展示包内服务器清单预览，只给统计与错误详情（FR-A24）
    from .auth import is_admin
    if is_admin(user) and row["package_uid"]:
        pkg = get_db().execute("SELECT * FROM ferry_packages WHERE package_uid = ?",
                               (row["package_uid"],)).fetchone()
        if pkg is not None:
            servers = get_db().execute(
                "SELECT ext_id, name, ip, type FROM ext_servers WHERE site_key = ? "
                "ORDER BY id LIMIT 50", (pkg["site_key"],)).fetchall()
            item["package"] = {
                "format_version": pkg["format_version"],
                "signer_key_id": pkg["signer_key_id"],
                "content_sha256": pkg["content_sha256"],
                "file_sha256": pkg["file_sha256"],
                "status": pkg["status"],
                "servers_preview": [dict(r) for r in servers],
            }
    return json_response({"item": item})



@router.get("/api/ferry/public-keys")
def list_public_keys(request: Request):
    require_admin(request)
    rows = get_db().execute(
        "SELECT * FROM ferry_public_keys ORDER BY created_at DESC").fetchall()
    return json_response({"items": [{
        "key_id": row["key_id"], "algorithm": row["algorithm"],
        "public_key": row["public_key"], "fingerprint": row["fingerprint"],
        "enabled": bool(row["enabled"]), "created_by": row["created_by"],
        "created_at": row["created_at"], "retired_at": row["retired_at"],
        "site_key": _key_site(row) or None,
        "previous_fingerprint": (row["previous_fingerprint"]
                                 if "previous_fingerprint" in row.keys() else None),
        "rotated_at": row["rotated_at"] if "rotated_at" in row.keys() else None,
        "last_used_at": row["last_used_at"] if "last_used_at" in row.keys() else None,
    } for row in rows]})




@router.post("/api/ferry/public-keys")
async def upload_public_key(request: Request):
    """导入外网公钥：JSON {public_key, key_id?, site_key?, confirm_rotate?, old_fingerprint?}
    或 multipart file（.pub）。

    P2-R05：同一 key_id 覆盖不同公钥必须显式轮换（confirm_rotate=1 + old_fingerprint
    匹配），否则 409 拒绝；上传/轮换/停用全部写登录审计。
    """
    user = require_admin(request)
    key_id = ""
    algorithm = "ed25519"
    text = ""
    site_key = ""
    confirm_rotate = False
    old_fingerprint = ""
    content_type = (request.headers.get("content-type") or "").lower()
    if content_type.startswith("multipart/form-data"):
        try:
            form = await request.form()
        except Exception:
            raise HTTPException(status_code=400, detail="表单解析失败") from None
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            raise HTTPException(status_code=400, detail="请上传公钥文件（字段名 file）")
        text = (await upload.read()).decode("utf-8", "replace")
        key_id = str(form.get("key_id") or "").strip()
        site_key = str(form.get("site_key") or "").strip()
        confirm_rotate = str(form.get("confirm_rotate") or "") in ("1", "true", "True")
        old_fingerprint = str(form.get("old_fingerprint") or "").strip()
    else:
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 或 multipart 表单") from None
        if not isinstance(body, dict):
            raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
        text = str(body.get("public_key") or "")
        key_id = str(body.get("key_id") or "").strip()
        site_key = str(body.get("site_key") or "").strip()
        algorithm = str(body.get("algorithm") or "ed25519").strip().lower()
        confirm_rotate = bool(body.get("confirm_rotate")) or bool(body.get("rotate"))
        old_fingerprint = str(body.get("old_fingerprint") or "").strip()
    if algorithm not in ("ed25519", ""):
        raise HTTPException(status_code=400, detail="一期仅支持 Ed25519 公钥")
    try:
        site_key = _require_site_key(site_key)
    except FerryError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from None
    try:
        public_key, fingerprint = normalize_public_key(text)
    except FerryError as exc:
        raise HTTPException(status_code=400, detail=exc.message) from None
    if not key_id:
        key_id = "ed25519-" + fingerprint.replace(":", "")[:16]
    if not SITE_KEY_RE.match(key_id):
        raise HTTPException(status_code=400, detail="key_id 只能包含字母、数字、- _ .，长度 1-32")
    try:
        action = _upsert_public_key(key_id, public_key, fingerprint, user["username"], site_key,
                                    rotate=confirm_rotate, old_fingerprint=old_fingerprint)
    except FerryError as exc:
        raise HTTPException(status_code=ERROR_STATUS.get(exc.code, 400),
                            detail=exc.message) from None
    if action != "unchanged":
        action_name = {"rotated": "public_key_rotate", "bound": "public_key_bind"}.get(
            action, "public_key_upload")
        audit.log(action_name, "success", user["username"], protocol="ferry",
                  source_ip=audit.client_ip(request),
                  detail="%s key_id=%s 指纹=%s 归属站点=%s"
                         % ({"rotated": "轮换", "bound": "补齐站点绑定"}.get(action, "上传"),
                            key_id, fingerprint[:23], site_key))
    note = {
        "rotated": "已完成显式轮换，旧指纹 %s 已停用" % old_fingerprint[:23],
        "bound": "旧公钥未绑定站点，本次上传已补齐绑定并启用",
        "unchanged": "公钥已存在且材料一致，已启用",
    }.get(action, "公钥已上传并启用（已绑定站点 %s）" % site_key)
    return {"ok": True, "key_id": key_id, "fingerprint": fingerprint,
            "site_key": site_key, "action": action, "note": note}


@router.put("/api/ferry/public-keys/{key_id}")
def update_public_key(key_id: str, body: dict, request: Request):
    """已绑定公钥的换绑/解绑（红队 r2 / N-01）。

    - `{"action":"bind","site_key":"dmz-int","confirm":true}`：改绑到另一个站点；
      原站点非空且不同必须 `confirm=true`，否则 409。
    - `{"action":"unbind","confirm":true}`：解绑并停用，之后该 key_id 的包无法导入。

    解绑/换绑都写审计（public_key_bind / public_key_unbind），记录操作人与前后站点。
    """
    user = require_admin(request)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    action = str(body.get("action") or "").strip().lower()
    confirm = bool(body.get("confirm"))
    db = get_db()
    row = db.execute("SELECT * FROM ferry_public_keys WHERE key_id = ?", (key_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="公钥不存在")
    old_site = _key_site(row)
    if action == "bind":
        try:
            site_key = _require_site_key(body.get("site_key"))
        except FerryError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from None
        if old_site and old_site != site_key and not confirm:
            raise HTTPException(
                status_code=409,
                detail="公钥当前归属站点 %s，换绑到 %s 需 confirm=true" % (old_site, site_key))
        db.execute("UPDATE ferry_public_keys SET site_key = ?, enabled = 1, retired_at = NULL "
                   "WHERE key_id = ?", (site_key, key_id))
        db.commit()
        audit.log("public_key_bind", "success", user["username"], protocol="ferry",
                  source_ip=audit.client_ip(request),
                  detail="绑定公钥 key_id=%s 站点 %s -> %s（操作人 %s）"
                         % (key_id, old_site or "未绑定", site_key, user["username"]))
        return {"ok": True, "key_id": key_id, "action": "bound",
                "previous_site_key": old_site or None, "site_key": site_key}
    if action == "unbind":
        if not confirm:
            raise HTTPException(status_code=400, detail="解绑公钥需 confirm=true")
        db.execute("UPDATE ferry_public_keys SET site_key = '', enabled = 0, retired_at = ? "
                   "WHERE key_id = ?", (int(time.time()), key_id))
        db.commit()
        audit.log("public_key_unbind", "success", user["username"], protocol="ferry",
                  source_ip=audit.client_ip(request),
                  detail="解绑并停用公钥 key_id=%s（原站点 %s，操作人 %s）"
                         % (key_id, old_site or "未绑定", user["username"]))
        return {"ok": True, "key_id": key_id, "action": "unbound",
                "previous_site_key": old_site or None, "site_key": None}
    raise HTTPException(status_code=400, detail="action 只能是 bind 或 unbind；换钥请使用上传接口的显式轮换")


@router.delete("/api/ferry/public-keys/{key_id}")
def disable_public_key(key_id: str, request: Request):
    user = require_admin(request)
    row = get_db().execute("SELECT * FROM ferry_public_keys WHERE key_id = ?",
                           (key_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="公钥不存在")
    db = get_db()
    db.execute("UPDATE ferry_public_keys SET enabled = 0, retired_at = ? WHERE key_id = ?",
               (int(time.time()), key_id))
    db.commit()
    audit.log("public_key_disable", "success", user["username"], protocol="ferry",
              source_ip=audit.client_ip(request),
              detail="停用公钥 key_id=%s 指纹=%s" % (key_id, (row["fingerprint"] or "")[:23]))
    return {"ok": True, "key_id": key_id,
            "note": "停用后对应 key_id 的包将无法导入"}


@router.get("/api/ferry/signing-key")
def signing_key(request: Request):
    require_admin(request)
    active = _setting("ferry.active_key_id", "")
    if not active or not os.path.isfile(_key_path(active)):
        return {"exists": False, "key_id": None, "fingerprint": None, "public_key": None}
    info = public_key_info(active)
    info["exists"] = True
    return info


@router.post("/api/ferry/signing-key")
def create_signing_key(request: Request):
    user = require_admin(request)
    if config.site_mode() != "external":
        raise HTTPException(status_code=400, detail="仅外网侧可生成签名密钥")
    result = rotate_signing_key()
    return result


@router.get("/api/ferry/signing-key/export")
def export_signing_key(request: Request):
    require_admin(request)
    active = _setting("ferry.active_key_id", "")
    if not active or not os.path.isfile(_key_path(active)):
        raise HTTPException(status_code=404, detail="尚未生成签名密钥")
    with open(_key_path(active), "rb") as fh:
        key = serialization.load_pem_private_key(fh.read(), password=None)
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return JSONResponse({"key_id": active, "public_key_pem": pem.decode()})


def reset_site_seq(site_key, latest_seq, reason, operator, source_ip="cli"):
    """重置站点序号基线（红队 r2 / N-02）：管理员止血通道，全程审计。

    仅允许把 latest_seq 下调（`0 <= 新值 < 当前值`），同时清理站点 last_snapshot_ts
    与 ext_servers 中超前污染痕迹，使合法外网包可以重新导入。原因与操作人写审计。
    """
    text = (reason or "").strip()
    if len(text) < 4:
        raise FerryError("FERRY_E_DATA", "复位原因必填，至少 4 个字符")
    if len(text) > 200:
        raise FerryError("FERRY_E_DATA", "复位原因不能超过 200 个字符")
    if isinstance(latest_seq, bool):
        raise FerryError("FERRY_E_DATA", "latest_seq 必须是整数")
    try:
        new_seq = int(latest_seq)
    except (TypeError, ValueError):
        raise FerryError("FERRY_E_DATA", "latest_seq 必须是整数") from None
    if new_seq < 0:
        raise FerryError("FERRY_E_DATA", "latest_seq 不能为负数")
    db = get_db()
    row = db.execute("SELECT * FROM ferry_sites WHERE site_key = ?", (site_key,)).fetchone()
    if row is None:
        raise FerryError("FERRY_E_SITE_UNKNOWN", "站点不存在：%s" % site_key)
    old_seq = int(row["latest_seq"] or 0)
    if new_seq >= old_seq:
        raise FerryError("FERRY_E_DATA",
                         "复位后的序号 %d 必须小于当前 latest_seq %d" % (new_seq, old_seq))
    now = int(time.time())
    db.execute("UPDATE ferry_sites SET latest_seq = ?, last_snapshot_ts = 0, updated_at = ? "
               "WHERE site_key = ?", (new_seq, now, site_key))
    # 清理单包跳变留下的超前痕迹：任何服务器的 last_seen 不得高于新基线
    db.execute("UPDATE ext_servers SET last_seen_seq = MIN(COALESCE(last_seen_seq, 0), ?), "
               "last_seen_snapshot_ts = MIN(COALESCE(last_seen_snapshot_ts, 0), 0) "
               "WHERE site_key = ?", (new_seq, site_key))
    db.commit()
    audit.log("ferry_seq_reset", "success", operator, protocol="ferry",
              source_ip=source_ip,
              detail="站点 %s 序号复位 %d -> %d；操作人 %s；原因：%s"
                     % (site_key, old_seq, new_seq, operator, text))
    return {"ok": True, "site_key": site_key, "previous_latest_seq": old_seq,
            "latest_seq": new_seq, "operator": operator, "reason": text,
            "audited": True}


@router.post("/api/ferry/sites/{site_key}/reset-seq")
def reset_site_sequence(site_key: str, body: dict, request: Request):
    """管理员复位站点 latest_seq（需二次确认 + 原因），用于污染/长停机后的止血。"""
    user = require_admin(request)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    if not body.get("confirm"):
        raise HTTPException(status_code=400, detail="复位站点序号需 confirm=true")
    try:
        return reset_site_seq(site_key, body.get("latest_seq"), body.get("reason"),
                              user["username"], audit.client_ip(request))
    except FerryError as exc:
        raise HTTPException(status_code=ERROR_STATUS.get(exc.code, 400),
                            detail=exc.message) from None


@router.get("/api/ferry/sites")
def list_sites(request: Request):
    require_user(request)
    now = int(time.time())
    rows = get_db().execute("SELECT * FROM ferry_sites ORDER BY updated_at DESC").fetchall()
    items = []
    for row in rows:
        stale = bool(row["last_snapshot_ts"] and
                     now - row["last_snapshot_ts"] > row["site_stale_hours"] * 3600)
        items.append({
            "site_key": row["site_key"], "site_name": row["site_name"],
            "role": row["role"], "latest_seq": row["latest_seq"],
            "last_snapshot_ts": row["last_snapshot_ts"],
            "last_import_ts": row["last_import_ts"],
            "offline_pack_threshold": row["offline_pack_threshold"],
            "offline_hours": row["offline_hours"],
            "site_stale_hours": row["site_stale_hours"],
            "data_stale": stale,
            "stale_reason": ("外网可能已停止打包或介质未送达" if stale else None),
        })
    return json_response({"items": items})

