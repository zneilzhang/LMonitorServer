"""命令行工具：初始化数据库、创建/重置管理员。"""
import argparse
import secrets
import string
import time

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
    db = get_db()
    exists = db.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
    if exists:
        raise SystemExit("用户已存在：%s" % username)
    db.execute(
        "INSERT INTO users(username, password_hash, created_at) VALUES(?,?,?)",
        (username, hash_password(password), int(time.time())),
    )
    db.commit()
    print("管理员已创建")
    print("用户名：%s" % username)
    print("密码：%s" % password)


def cmd_set_password(args):
    init_db()
    db = get_db()
    row = db.execute("SELECT id FROM users WHERE username = ?", (args.username,)).fetchone()
    if not row:
        raise SystemExit("用户不存在：%s" % args.username)
    db.execute("UPDATE users SET password_hash = ?, failed_count = 0, locked_until = NULL "
               "WHERE id = ?", (hash_password(args.password), row["id"]))
    db.commit()
    print("密码已重置：%s" % args.username)


def main():
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="初始化数据库")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("create-admin", help="创建管理员")
    p.add_argument("--username", default="admin")
    p.add_argument("--password", default="")
    p.set_defaults(func=cmd_create_admin)

    p = sub.add_parser("set-password", help="重置密码")
    p.add_argument("--username", required=True)
    p.add_argument("--password", required=True)
    p.set_defaults(func=cmd_set_password)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
