"""命令行工具：初始化数据库、创建/重置管理员、角色设置、凭据重新加密。"""
import argparse
import hashlib
import json
import secrets
import string
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .db import get_db, init_db
from .security import hash_password 


def cmd_init(_args):
    init_db()
    print("数据库已初始化")


def cmd_create_admin(args):
    init_db()
    username = args.username.strip()
    if not username:
        raise SystemExit("用户名不能为空")
    password = args.password or "".join(
        secrets.choice(string.ascii_letters + string.digits) for _ in range(16)
    )
    role = getattr(args, "role", "admin") or "admin"
    db = get_db()
    exists = db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    if exists:
        raise SystemExit("用户已存在：%s" % username)
    db.execute(
        "INSERT INTO users(username, password_hash, created_at, role) VALUES(?,?,?,?)",
        (username, hash_password(password), int(time.time()), role),
    )
    db.commit()
    print("用户已创建")
    print("用户名：%s" % username)
    print("密码：%s" % password)
    print("角色：%s" % role)


def cmd_set_role(args):
    init_db()
    if args.role not in ("admin", "viewer"):
        raise SystemExit("角色只能是 admin 或 viewer")
    db = get_db()
    row = db.execute("SELECT id FROM users WHERE username = ?", (args.username,)).fetchone()
    if not row:
        raise SystemExit("用户不存在：%s" % args.username)
    db.execute("UPDATE users SET role = ? WHERE id = ?", (args.role, row["id"]))
    db.commit()
    print("角色已更新：%s -> %s" % (args.username, args.role))


def cmd_rekey_credentials(args):
    """用新 secret.key 重新加密所有凭据（FR-B6）：旧密钥从文件读取，失败整体不落库。"""
    init_db()
    try:
        with open(args.old_secret_file, "rb") as fh:
            old_secret = fh.read().strip()
    except OSError as exc:
        raise SystemExit("读取旧密钥失败：%s" % exc)
    from .credentials import MAGIC, encrypt_secret

    old_aead = AESGCM(hashlib.sha256(old_secret + b"|lmonitorserver/credential/v1").digest())
    db = get_db()
    rows = db.execute("SELECT server_id, secret_ciphertext FROM server_credentials").fetchall()
    prepared = []
    for row in rows:
        raw = bytes(row["secret_ciphertext"] or b"")
        if not raw.startswith(MAGIC):
            raise SystemExit("服务器 %s 的凭据密文格式不支持" % row["server_id"])
        nonce, ciphertext = raw[len(MAGIC):len(MAGIC) + 12], raw[len(MAGIC) + 12:]
        try:
            payload = old_aead.decrypt(nonce, ciphertext, MAGIC)
        except Exception:
            raise SystemExit("服务器 %s 的凭据无法用旧密钥解密，已中止" % row["server_id"])
        prepared.append((encrypt_secret(json.loads(payload)), row["server_id"]))
    for ciphertext, server_id in prepared:
        db.execute("UPDATE server_credentials SET secret_ciphertext = ? WHERE server_id = ?",
                   (ciphertext, server_id))
    db.commit()
    print("已重新加密凭据：%d 条" % len(prepared))


def cmd_set_password(args):
    init_db()
    db = get_db()
    row = db.execute("SELECT id FROM users WHERE username = ?", (args.username,)).fetchone()
    if not row:
        raise SystemExit("用户不存在：%s" % args.username)
    db.execute("UPDATE users SET password_hash = ?, failed_count = 0, locked_until = NULL "
               "WHERE id = ?", (hash_password(args.password), row["id"]))
    # 重置密码后现有 token 立即失效（P2-R03）
    db.execute("UPDATE sessions SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
               (int(time.time()), row["id"]))
    db.commit()
    print("密码已重置：%s（原有会话已全部失效）" % args.username)


def cmd_reset_site_seq(args):
    """重置摆渡站点 latest_seq（红队 r2 / N-02）：下调序号并写审计，用于污染后止血。"""
    init_db()
    from .ferry import FerryError, reset_site_seq

    try:
        result = reset_site_seq(args.site_key, args.latest_seq, args.reason,
                                args.operator, source_ip="cli")
    except FerryError as exc:
        raise SystemExit(exc.message) from None
    print("站点序号已复位：%s %d -> %d（操作人 %s，已写审计）"
          % (result["site_key"], result["previous_latest_seq"], result["latest_seq"],
             result["operator"]))


def cmd_set_status(args):
    """停用/启用账号（P2-R03）：停用会立即撤销该用户全部会话。"""
    init_db()
    db = get_db()
    row = db.execute("SELECT id FROM users WHERE username = ?", (args.username,)).fetchone()
    if not row:
        raise SystemExit("用户不存在：%s" % args.username)
    enabled = 0 if args.disabled else 1
    db.execute("UPDATE users SET enabled = ? WHERE id = ?", (enabled, row["id"]))
    if not enabled:
        db.execute("UPDATE sessions SET revoked_at = ? WHERE user_id = ? "
                   "AND revoked_at IS NULL", (int(time.time()), row["id"]))
    db.commit()
    print("账号已%s：%s" % ("停用" if not enabled else "启用", args.username))


def main():
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="初始化数据库")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("create-admin", help="创建用户（管理员或只读）")
    p.add_argument("--username", default="admin")
    p.add_argument("--password", default="")
    p.add_argument("--role", default="admin", choices=("admin", "viewer"))
    p.set_defaults(func=cmd_create_admin)

    p = sub.add_parser("set-role", help="设置用户角色（admin/viewer）")
    p.add_argument("--username", required=True)
    p.add_argument("--role", required=True, choices=("admin", "viewer"))
    p.set_defaults(func=cmd_set_role)

    p = sub.add_parser("rekey-credentials", help="用当前 secret.key 重新加密全部运维凭据")
    p.add_argument("--old-secret-file", required=True)
    p.set_defaults(func=cmd_rekey_credentials)

    p = sub.add_parser("set-password", help="重置密码")
    p.add_argument("--username", required=True)
    p.add_argument("--password", required=True)
    p.set_defaults(func=cmd_set_password)

    p = sub.add_parser("reset-site-seq", help="重置摆渡站点 latest_seq（污染后止血）")
    p.add_argument("--site-key", required=True, help="外网站点标识（ferry_sites.site_key）")
    p.add_argument("--latest-seq", required=True, type=int, help="复位后的序号，必须小于当前值")
    p.add_argument("--reason", required=True, help="复位原因（至少 4 个字符，写入审计）")
    p.add_argument("--operator", default="cli", help="操作人标识，默认 cli")
    p.set_defaults(func=cmd_reset_site_seq)

    p = sub.add_parser("set-status", help="停用/启用账号（停用即撤销全部会话）")
    p.add_argument("--username", required=True)
    p.add_argument("--disabled", type=int, default=1, choices=(0, 1),
                   help="1=停用，0=启用")
    p.set_defaults(func=cmd_set_status)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
