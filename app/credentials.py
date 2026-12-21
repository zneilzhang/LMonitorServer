"""运维凭据（FR-B1～B6）：AES-GCM 加密存储，接口永不回显密码/私钥。

密文格式：b"LMCRED1" + nonce(12) + AESGCM(ciphertext||tag)
密钥派生（与实现一致，P4-R23 文档对齐）：AESGCM key = SHA-256(secret.key ‖
b"|lmonitorserver/credential/v1")；secret.key 为 32 字节随机，`LMCRED1` 魔数即
KDF 版本标识，后续换算法以新魔数区分，老密文仍可直接解密。
"""
import hashlib
import json
import os
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import audit
from .auth import require_admin
from .db import get_db
from .security import secret_key

router = APIRouter(prefix="/api/servers", tags=["credentials"])

MAGIC = b"LMCRED1"
NOT_INSTRUMENTED_TYPES = ("harmonyos", "android")
MAX_USERNAME = 64
MAX_SECRET = 64 * 1024
MAX_HOST_KEY = 512

# 与需求 5.2 一致：Linux/macOS 支持密码或 SSH 私钥，Windows 只支持密码（WinRM）
WINDOWS_TYPES = ("windows",)


def _aead():
    key = hashlib.sha256(secret_key() + b"|lmonitorserver/credential/v1").digest()
    return AESGCM(key)


def encrypt_secret(data):
    nonce = os.urandom(12)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return MAGIC + nonce + _aead().encrypt(nonce, payload, MAGIC)


def decrypt_secret(blob):
    if not isinstance(blob, (bytes, bytearray)) or not bytes(blob).startswith(MAGIC):
        raise ValueError("凭据密文格式不正确")
    raw = bytes(blob)
    nonce, ciphertext = raw[len(MAGIC):len(MAGIC) + 12], raw[len(MAGIC) + 12:]
    try:
        payload = _aead().decrypt(nonce, ciphertext, MAGIC)
    except InvalidTag:
        raise ValueError("凭据解密失败（secret.key 可能已变更）") from None
    return json.loads(payload)


class CredentialBody(BaseModel):
    username: str
    auth_type: str
    password: str | None = None
    private_key: str | None = None
    passphrase: str | None = None
    ssh_host_key: str | None = None


def _server(server_id):
    row = get_db().execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="服务器不存在或已被删除")
    return row


def credential_row(server_id):
    return get_db().execute("SELECT * FROM server_credentials WHERE server_id = ?",
                            (server_id,)).fetchone()


def credential_secret(server_id):
    """内部使用：返回解密后的 {"password"|"private_key","passphrase"}；无凭据返回 None。"""
    row = credential_row(server_id)
    if row is None:
        return None
    data = decrypt_secret(row["secret_ciphertext"])
    data["username"] = row["username"]
    data["auth_type"] = row["auth_type"]
    data["ssh_host_key"] = row["ssh_host_key"]
    return data


def _status(row):
    if row is None:
        return {"configured": False, "username": None, "auth_type": None,
                "updated_at": None, "updated_by": None, "last_used_at": None,
                "last_result": None, "ssh_host_key": None, "has_passphrase": False}
    try:
        data = decrypt_secret(row["secret_ciphertext"])
        has_passphrase = bool(data.get("passphrase"))
    except ValueError:
        has_passphrase = False
    return {
        "configured": True,
        "username": row["username"],
        "auth_type": row["auth_type"],
        "updated_at": row["updated_at"],
        "updated_by": row["updated_by"],
        "last_used_at": row["last_used_at"],
        "last_result": row["last_result"],
        "ssh_host_key": row["ssh_host_key"],
        "has_passphrase": has_passphrase,
    }


def mark_used(server_id, result):
    """连接/任务结束后记录最后使用时间与结果（不含任何凭据内容）。"""
    db = get_db()
    db.execute("UPDATE server_credentials SET last_used_at = ?, last_result = ? "
               "WHERE server_id = ?", (int(time.time()), (result or "")[:200], server_id))
    db.commit()


@router.get("/{server_id}/credential")
def get_credential(server_id: int, request: Request):
    require_admin(request)
    _server(server_id)
    return _status(credential_row(server_id))


@router.put("/{server_id}/credential")
def put_credential(server_id: int, body: CredentialBody, request: Request):
    user = require_admin(request)
    server = _server(server_id)
    if server["type"] in NOT_INSTRUMENTED_TYPES:
        raise HTTPException(status_code=400, detail="该类型服务器暂不支持远程运维凭据")

    username = (body.username or "").strip()
    if not username:
        raise HTTPException(status_code=400, detail="用户名不能为空")
    if len(username) > MAX_USERNAME:
        raise HTTPException(status_code=400, detail="用户名不能超过 %d 个字符" % MAX_USERNAME)

    auth_type = body.auth_type
    if auth_type not in ("password", "ssh_key"):
        raise HTTPException(status_code=400, detail="认证方式只能是 password 或 ssh_key")
    if server["type"] in WINDOWS_TYPES and auth_type != "password":
        raise HTTPException(status_code=400, detail="Windows 服务器仅支持密码认证（WinRM）")

    host_key = (body.ssh_host_key or "").strip() or None
    if host_key and len(host_key) > MAX_HOST_KEY:
        raise HTTPException(status_code=400, detail="SSH 主机指纹格式不正确")

    existing = credential_row(server_id)
    old_secret = None
    if existing is not None:
        try:
            old_secret = decrypt_secret(existing["secret_ciphertext"])
        except ValueError:
            old_secret = None

    secret = {}
    if auth_type == "password":
        if body.password:
            if len(body.password) > MAX_SECRET:
                raise HTTPException(status_code=400, detail="密码内容过长")
            secret["password"] = body.password
        elif old_secret and old_secret.get("password"):
            secret["password"] = old_secret["password"]
        else:
            raise HTTPException(status_code=400, detail="密码认证必须填写密码")
    else:
        if body.private_key:
            if len(body.private_key) > MAX_SECRET:
                raise HTTPException(status_code=400, detail="私钥内容过长")
            if "PRIVATE KEY" not in body.private_key:
                raise HTTPException(status_code=400, detail="私钥格式不正确（需 PEM 内容）")
            secret["private_key"] = body.private_key
        elif old_secret and old_secret.get("private_key"):
            secret["private_key"] = old_secret["private_key"]
        else:
            raise HTTPException(status_code=400, detail="私钥认证必须上传私钥内容")
        if body.passphrase:
            secret["passphrase"] = body.passphrase
        elif old_secret and old_secret.get("passphrase") and body.passphrase is None:
            secret["passphrase"] = old_secret["passphrase"]

    now = int(time.time())
    ciphertext = encrypt_secret(secret)
    # ssh_host_key 语义：未传（None）保留原值（TOFU 已保存的指纹不被覆盖）；传空串清除
    if body.ssh_host_key is None:
        host_key = existing["ssh_host_key"] if existing is not None else None
    db = get_db()
    db.execute(
        "INSERT INTO server_credentials (server_id, username, auth_type, secret_ciphertext, "
        "ssh_host_key, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(server_id) DO UPDATE SET username = excluded.username, "
        "auth_type = excluded.auth_type, secret_ciphertext = excluded.secret_ciphertext, "
        "ssh_host_key = excluded.ssh_host_key, updated_by = excluded.updated_by, "
        "updated_at = excluded.updated_at",
        (server_id, username, auth_type, ciphertext, host_key, user["username"], now),
    )
    db.commit()
    audit.log("credential_update" if existing else "credential_create", "success",
              user["username"], server,
              protocol="winrm" if server["type"] in WINDOWS_TYPES else "ssh",
              source_ip=audit.client_ip(request),
              detail="认证方式=%s，用户名=%s" % (auth_type, username))
    return _status(credential_row(server_id))


@router.delete("/{server_id}/credential")
def delete_credential(server_id: int, request: Request):
    user = require_admin(request)
    server = _server(server_id)
    if credential_row(server_id) is None:
        raise HTTPException(status_code=404, detail="该服务器尚未配置凭据")
    db = get_db()
    db.execute("DELETE FROM server_credentials WHERE server_id = ?", (server_id,))
    db.commit()
    audit.log("credential_delete", "success", user["username"], server,
              source_ip=audit.client_ip(request), detail="凭据已删除")
    return {"ok": True}


@router.post("/{server_id}/credential/test")
def test_credential(server_id: int, request: Request):
    """测试连接（FR-B3）：只读探测，失败不改服务器状态、不写服务器表。"""
    user = require_admin(request)
    server = _server(server_id)
    secret = credential_secret(server_id)
    if secret is None:
        raise HTTPException(status_code=400,
                            detail="未配置凭据，请先保存该服务器的运维账号")
    from . import remote  # 延迟导入：remote 依赖本模块的解密函数

    result = remote.probe(server, secret, timeout=8)
    mark_used(server_id, "ok" if result.get("ok") else result.get("code") or "failed")
    return {"ok": bool(result.get("ok")), "code": result.get("code"),
            "message": result.get("message"), "elapsed_ms": result.get("elapsed_ms"),
            "reachable": result.get("reachable"), "authenticated": result.get("authenticated"),
            "detail": result.get("detail") or "", "tested_by": user["username"]}
