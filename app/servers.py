"""服务器清单接口：CRUD、探针密钥生成、安装命令拼接。

密钥明文只在创建/轮换的响应里出现一次，库中仅保留 SHA-256 与 6 位指纹。
"""
import hashlib
import os
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from .auth import require_admin, require_user
from .db import SERVER_ROLES, SERVER_TYPES, get_db, join_roles, parse_roles
from .http_util import json_response

router = APIRouter(prefix="/api/servers", tags=["servers"])

# 类型枚举单一事实来源在 app/db.py（与 servers.type 的 CHECK 约束同源）
NOT_INSTRUMENTED_TYPES = ("harmonyos", "android")   # 仅登记，不生成密钥/安装命令
LINUX_TYPES = ("openeuler", "ubuntu", "centos")      # 共用 Linux 探针
ONLINE_WINDOW_S = 15
# 探针安装命令里使用的服务端地址：离线部署到新环境时由 systemd 单元注入 LMONITORSERVER_PUBLIC_BASE
PUBLIC_BASE = (os.environ.get("LMONITORSERVER_PUBLIC_BASE") or "https://192.0.2.10").rstrip("/")
SCRIPT_LINUX = PUBLIC_BASE + "/install/linux.sh"
SCRIPT_MACOS = PUBLIC_BASE + "/install/macos.sh"
SCRIPT_WINDOWS = PUBLIC_BASE + "/install/windows.ps1"

# 严格 IPv4：四段 0-255，不接受前导 0、简写或端口后缀
IPV4_RE = re.compile(
    r"^(?:(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9][0-9]|[0-9])\.){3}"
    r"(?:25[0-5]|2[0-4][0-9]|1[0-9][0-9]|[1-9][0-9]|[0-9])$"
)

# 状态筛选落到 SQL 条件，保证分页与 total 一致（与 11.3 状态规则同源）
_TYPE_IN = "s.type IN (%s)" % ",".join("'%s'" % t for t in NOT_INSTRUMENTED_TYPES)
_TYPE_NOT_IN = "s.type NOT IN (%s)" % ",".join("'%s'" % t for t in NOT_INSTRUMENTED_TYPES)

STATUS_FILTERS = {
    "online": (_TYPE_NOT_IN + " AND s.key_hash IS NOT NULL AND s.key_hash != '' "
               "AND s.last_seen IS NOT NULL AND s.last_seen >= ?"),
    "offline": (_TYPE_NOT_IN + " AND s.key_hash IS NOT NULL AND s.key_hash != '' "
                "AND (s.last_seen IS NULL OR s.last_seen < ?)"),
    "no_key": _TYPE_NOT_IN + " AND (s.key_hash IS NULL OR s.key_hash = '')",
    "not_instrumented": _TYPE_IN,
}


class ServerCreate(BaseModel):
    name: str
    ip: str
    type: str
    description: str = ""
    probe_port: int = 443
    roles: list[str] | None = None


class ServerUpdate(BaseModel):
    name: str | None = None
    ip: str | None = None
    type: str | None = None
    description: str | None = None
    probe_port: int | None = None
    roles: list[str] | None = None


def _clean_name(value):
    """服务器名称校验（P3-R10）：拒绝控制字符/引号/反斜杠，避免 .rdp 响应头被破坏。"""
    name = (value or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="服务器名称不能为空")
    if len(name) > 50:
        raise HTTPException(status_code=400, detail="服务器名称不能超过 50 个字符")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in name):
        raise HTTPException(status_code=400,
                            detail="服务器名称不能包含换行、制表符等控制字符")
    if any(ch in name for ch in ('"', "'", "\\")):
        raise HTTPException(status_code=400,
                            detail="服务器名称不能包含引号或反斜杠")
    return name


def _clean_ip(value):
    ip = (value or "").strip()
    if not IPV4_RE.match(ip):
        raise HTTPException(status_code=400, detail="IP 格式不正确，请填写 0-255 四段式 IPv4 地址")
    return ip


def _clean_type(value):
    if value not in SERVER_TYPES:
        raise HTTPException(
            status_code=400,
            detail="类型必须是 %s 之一" % " / ".join(SERVER_TYPES),
        )
    return value


def _clean_description(value):
    desc = (value or "").strip()
    if len(desc) > 500:
        raise HTTPException(status_code=400, detail="功能描述不能超过 500 个字符")
    return desc


def _clean_port(value):
    if value is None:
        return 443
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise HTTPException(status_code=400, detail="上报端口必须是 1-65535 之间的整数")
    return value


def _clean_roles(value):
    """校验角色标签列表并转为规范逗号串。"""
    if value is None:
        return None
    if not isinstance(value, list):
        raise HTTPException(status_code=400, detail="角色标签格式不正确")
    bad = [str(v) for v in value if v not in SERVER_ROLES]
    if bad:
        raise HTTPException(
            status_code=400,
            detail="角色必须是 %s 之一" % " / ".join(SERVER_ROLES),
        )
    return join_roles(value)


def _new_key():
    """返回 (明文, sha256 十六进制, 前 6 位指纹)。"""
    plain = secrets.token_hex(24)
    return plain, hashlib.sha256(plain.encode()).hexdigest(), plain[:6]


def _install_cmd(server_type, key):
    """按类型生成安装命令；android/harmonyos 无探针文件，返回 None。"""
    if not key or server_type in NOT_INSTRUMENTED_TYPES:
        return None
    if server_type == "windows":
        # 一行命令，直接粘贴进 Windows 管理员 PowerShell 执行（不外包 powershell -Command，
        # 否则外层 PowerShell 会提前展开 $ErrorActionPreference/$env:TEMP）：
        # 1) 显式启用 TLS1.2（旧版 Windows PowerShell 默认 TLS1.0 会握手失败）
        # 2) 用 Add-Type 编译纯 .NET ICertificatePolicy 信任自签证书——不能用 PowerShell 脚本块
        #    回调 {$true}，它在 .NET 线程池的 TLS 线程执行时无 Runspace，会报
        #    「此线程中没有可用于运行脚本的运行空间」导致基础连接已经关闭
        # 3) iwr 下载 install.ps1 到 %TEMP% → 以 Bypass 策略执行安装脚本注册计划任务
        #    并显式清除 ServerCertificateValidationCallback=$null：同一 PowerShell 会话里若执行过旧版命令，
        #    旧的脚本块回调仍残留在静态属性上且优先级高于 CertificatePolicy，会再次触发 Runspace 错误
        return (
            "& { $ErrorActionPreference='Stop'; "
            "try {[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12} catch {}; "
            "[Net.ServicePointManager]::ServerCertificateValidationCallback=$null; "
            "if (-not ('LMonitorServerTrustAllCerts' -as [type])) { Add-Type -TypeDefinition 'using System.Net; using System.Security.Cryptography.X509Certificates; public class LMonitorServerTrustAllCerts : ICertificatePolicy { public bool CheckValidationResult(ServicePoint s, X509Certificate c, WebRequest r, int p) { return true; } }' }; "
            "[Net.ServicePointManager]::CertificatePolicy = New-Object LMonitorServerTrustAllCerts; "
            "iwr -UseBasicParsing %s -OutFile \"$env:TEMP\\lmonitorserver-install.ps1\"; "
            "powershell -NoProfile -ExecutionPolicy Bypass -File \"$env:TEMP\\lmonitorserver-install.ps1\" -Server %s -Key %s }"
            % (SCRIPT_WINDOWS, PUBLIC_BASE, key)
        )
    script = SCRIPT_LINUX if server_type in LINUX_TYPES else SCRIPT_MACOS
    return ("curl -fsSk %s -o /tmp/lmonitorserver-probe.sh "
            "&& sudo bash /tmp/lmonitorserver-probe.sh --server %s --key %s"
            % (script, PUBLIC_BASE, key))


def _status(row, now):
    if row["type"] in NOT_INSTRUMENTED_TYPES:
        return "not_instrumented"
    if not row["key_hash"]:
        return "no_key"
    if row["last_seen"] and now - row["last_seen"] <= ONLINE_WINDOW_S:
        return "online"
    return "offline"


def _item(row, now):
    """对外结构：白名单字段，绝不包含 key_hash / credential_secret_ciphertext。"""
    probe_version = None
    try:
        probe_version = row["probe_version"]
    except (IndexError, KeyError):
        probe_version = None
    # server_credentials LEFT JOIN 可能给 None（服务器未配置凭据）
    credential_configured = bool(row["credential_id"])
    credential_auth_type = row["credential_auth_type"] if credential_configured else None
    credential_username = row["credential_username"] if credential_configured else None
    return {
        "id": row["id"],
        "name": row["name"],
        "ip": row["ip"],
        "type": row["type"],
        "description": row["description"],
        "probe_port": row["probe_port"],
        "enabled": row["enabled"],
        "last_seen": row["last_seen"],
        "key_prefix": row["key_prefix"],
        "roles": parse_roles(row["roles"]),
        "status": _status(row, now),
        "probe_version": probe_version,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        # 凭据摘要（前端 servers.html 凭据列使用；绝不回显密码/私钥）
        "credential_configured": credential_configured,
        "credential_auth_type": credential_auth_type,
        "credential_username": credential_username,
    }


def _fetch(server_id):
    row = get_db().execute(
        "SELECT s.*, sm.probe_version AS probe_version, "
        "sc.server_id AS credential_id, sc.auth_type AS credential_auth_type, sc.username AS credential_username "
        "FROM servers s LEFT JOIN server_meta sm ON sm.server_id = s.id "
        "LEFT JOIN server_credentials sc ON sc.server_id = s.id "
        "WHERE s.id = ?",
        (server_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="服务器不存在或已被删除")
    return row


@router.get("")
def list_servers(
    request: Request,
    q: str = "",
    type_: str = Query("", alias="type"),
    status: str = "",
    page: int = 1,
    page_size: int = 20,
):
    require_user(request)
    now = int(time.time())

    if type_ and type_ not in SERVER_TYPES:
        raise HTTPException(status_code=400, detail="类型筛选值不合法")
    if status and status not in STATUS_FILTERS:
        raise HTTPException(status_code=400, detail="状态筛选值不合法")

    page = max(1, page)
    page_size = min(100, max(1, page_size))

    where, params = [], []
    keyword = (q or "").strip()
    if keyword:
        where.append("(s.name LIKE ? OR s.ip LIKE ?)")
        params.extend(["%%%s%%" % keyword, "%%%s%%" % keyword])
    if type_:
        where.append("s.type = ?")
        params.append(type_)
    if status:
        where.append(STATUS_FILTERS[status])
        if status in ("online", "offline"):
            params.append(now - ONLINE_WINDOW_S)

    clause = ("WHERE " + " AND ".join(where)) if where else ""
    db = get_db()
    total = db.execute("SELECT COUNT(*) AS c FROM servers s %s" % clause, params).fetchone()["c"]
    rows = db.execute(
        "SELECT s.*, sm.probe_version AS probe_version, "
        "sc.server_id AS credential_id, sc.auth_type AS credential_auth_type, sc.username AS credential_username "
        "FROM servers s "
        "LEFT JOIN server_meta sm ON sm.server_id = s.id "
        "LEFT JOIN server_credentials sc ON sc.server_id = s.id "
        "%s "
        "ORDER BY s.id DESC LIMIT ? OFFSET ?" % clause,
        params + [page_size, (page - 1) * page_size],
    ).fetchall()

    return json_response({
        "items": [_item(row, now) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    })



@router.post("")
def create_server(body: ServerCreate, request: Request):
    require_admin(request)
    name = _clean_name(body.name)
    ip = _clean_ip(body.ip)
    server_type = _clean_type(body.type)
    description = _clean_description(body.description)
    probe_port = _clean_port(body.probe_port)
    roles = _clean_roles(body.roles) or ""

    db = get_db()
    if db.execute("SELECT id FROM servers WHERE ip = ?", (ip,)).fetchone():
        raise HTTPException(status_code=409, detail="该 IP 已存在，请勿重复登记")

    now = int(time.time())
    plain = key_hash = key_prefix = None
    if server_type not in NOT_INSTRUMENTED_TYPES:
        plain, key_hash, key_prefix = _new_key()

    cur = db.execute(
        "INSERT INTO servers (name, ip, type, description, key_hash, key_prefix, "
        "probe_port, enabled, last_seen, created_at, updated_at, roles) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 1, NULL, ?, ?, ?)",
        (name, ip, server_type, description, key_hash, key_prefix, probe_port, now, now, roles),
    )
    db.commit()
    row = _fetch(cur.lastrowid)

    return json_response({
        "server": _item(row, now),
        "key": plain,
        "install_cmd": _install_cmd(server_type, plain),
    })



@router.put("/{server_id}")
def update_server(server_id: int, body: ServerUpdate, request: Request):
    require_admin(request)
    row = _fetch(server_id)
    db = get_db()

    name = row["name"] if body.name is None else _clean_name(body.name)
    ip = row["ip"] if body.ip is None else _clean_ip(body.ip)
    server_type = row["type"] if body.type is None else _clean_type(body.type)
    description = row["description"] if body.description is None else _clean_description(body.description)
    probe_port = row["probe_port"] if body.probe_port is None else _clean_port(body.probe_port)
    roles = row["roles"] if body.roles is None else (_clean_roles(body.roles) or "")

    if ip != row["ip"]:
        dup = db.execute("SELECT id FROM servers WHERE ip = ? AND id != ?", (ip, server_id)).fetchone()
        if dup:
            raise HTTPException(status_code=409, detail="该 IP 已被其他服务器占用")

    now = int(time.time())
    db.execute(
        "UPDATE servers SET name = ?, ip = ?, type = ?, description = ?, probe_port = ?, "
        "roles = ?, updated_at = ? WHERE id = ?",
        (name, ip, server_type, description, probe_port, roles, now, server_id),
    )
    db.commit()
    return json_response({"server": _item(_fetch(server_id), now)})



@router.delete("/{server_id}")
def delete_server(server_id: int, request: Request):
    require_admin(request)
    _fetch(server_id)
    db = get_db()
    try:
        for table in ("metrics_raw", "metrics_agg", "procs_raw", "heartbeats", "server_meta", "conns"):
            db.execute("DELETE FROM %s WHERE server_id = ?" % table, (server_id,))
        db.execute("DELETE FROM servers WHERE id = ?", (server_id,))
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(status_code=500, detail="删除失败，请稍后重试") from None
    return {"ok": True}


@router.post("/{server_id}/rotate-key")
def rotate_key(server_id: int, request: Request):
    require_admin(request)
    row = _fetch(server_id)
    if row["type"] in NOT_INSTRUMENTED_TYPES:
        raise HTTPException(
            status_code=400, detail="该类型服务器暂不接入探针（Android / 鸿蒙），无需生成密钥"
        )

    plain, key_hash, key_prefix = _new_key()
    now = int(time.time())
    db = get_db()
    db.execute(
        "UPDATE servers SET key_hash = ?, key_prefix = ?, updated_at = ? WHERE id = ?",
        (key_hash, key_prefix, now, server_id),
    )
    db.commit()
    return json_response({"key": plain, "install_cmd": _install_cmd(row["type"], plain)})

