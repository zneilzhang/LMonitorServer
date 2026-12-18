#!/bin/sh
# LMonitorServer 容器入口脚本
# 流程：修正挂载目录属主 → 初始化数据库 → 首次创建管理员 → 生成自签证书
#       → 降权（lmonitorserver 用户）启动 Uvicorn，直接监听 HTTPS 443，80 端口 301 跳转。
set -eu

APP_DIR=/opt/lmonitorserver
DATA_DIR="${LMONITORSERVER_DATA_DIR:-$APP_DIR/data}"
LOG_DIR="${LMONITORSERVER_LOG_DIR:-$APP_DIR/logs}"
BACKUP_DIR="${LMONITORSERVER_BACKUP_DIR:-$APP_DIR/backup}"
SSL_DIR="${LMONITORSERVER_SSL_DIR:-/etc/lmonitorserver/ssl}"
CERT="${LMONITORSERVER_SSL_CERT:-$SSL_DIR/lmonitorserver.crt}"
KEY="${LMONITORSERVER_SSL_KEY:-$SSL_DIR/lmonitorserver.key}"
ADMIN_USER="${LMONITORSERVER_ADMIN_USER:-admin}"
ADMIN_PASSWORD="${LMONITORSERVER_ADMIN_PASSWORD:-}"
CERT_IP="${LMONITORSERVER_CERT_IP:-}"
PUBLIC_BASE="${LMONITORSERVER_PUBLIC_BASE:-https://localhost}"
HTTPS_PORT=443

export LMONITORSERVER_DB="${LMONITORSERVER_DB:-$DATA_DIR/lmonitorserver.db}"
export LMONITORSERVER_PROBES="${LMONITORSERVER_PROBES:-$APP_DIR/probes}"
export LMONITORSERVER_BACKUP_DIR="$BACKUP_DIR"
export LMONITORSERVER_JOBS_LOG="${LMONITORSERVER_JOBS_LOG:-$LOG_DIR/jobs.log}"
export LMONITORSERVER_PUBLIC_BASE="$PUBLIC_BASE"

log() { echo "[lmonitorserver] $*"; }
die() { echo "[lmonitorserver] 错误: $*" >&2; exit 1; }

# 以 lmonitorserver 用户执行（容器以 root 启动时可先修正 bind mount 目录属主再降权）
run_user() {
  if [ "$(id -u)" = "0" ]; then
    setpriv --reuid=lmonitorserver --regid=lmonitorserver --init-groups "$@"
  else
    "$@"
  fi
}

cd "$APP_DIR"

# ---------------------------------------------------------------- 0) 挂载目录
mkdir -p "$DATA_DIR" "$LOG_DIR" "$BACKUP_DIR" "$SSL_DIR" 2>/dev/null || true
if [ "$(id -u)" = "0" ]; then
  chown -R lmonitorserver:lmonitorserver "$DATA_DIR" "$LOG_DIR" "$BACKUP_DIR" "$SSL_DIR" 2>/dev/null || true
fi
[ -w "$DATA_DIR" ] || die "数据目录不可写：$DATA_DIR（请检查挂载目录权限，或以 root 启动容器让入口脚本自动 chown）"

# ---------------------------------------------------------------- 1) 数据库
run_user python3 -m app.cli init-db >/dev/null || die "数据库初始化失败（$LMONITORSERVER_DB）"

# ---------------------------------------------------------------- 2) 管理员（仅首次）
if run_user python3 -c "import os,sqlite3,sys; c=sqlite3.connect(os.environ['LMONITORSERVER_DB']); sys.exit(0 if c.execute('select 1 from users where username=?',(sys.argv[1],)).fetchone() else 1)" "$ADMIN_USER" 2>/dev/null; then
  log "管理员 $ADMIN_USER 已存在，沿用现有账号"
else
  if [ -n "$ADMIN_PASSWORD" ]; then
    if ! OUT="$(run_user python3 -m app.cli create-admin --username "$ADMIN_USER" --password "$ADMIN_PASSWORD" 2>&1)"; then
      echo "$OUT" >&2
      die "创建管理员失败"
    fi
    log "已创建管理员：$ADMIN_USER（初始密码取自 LMONITORSERVER_ADMIN_PASSWORD，请登录后尽快修改）"
  else
    if ! OUT="$(run_user python3 -m app.cli create-admin --username "$ADMIN_USER" 2>&1)"; then
      echo "$OUT" >&2
      die "创建管理员失败"
    fi
    log "已创建管理员 $ADMIN_USER（随机初始密码仅本次输出，请立即保存并在登录后修改）："
    echo "$OUT"
  fi
fi

# ---------------------------------------------------------------- 3) 自签证书
if [ ! -f "$CERT" ] || [ ! -f "$KEY" ]; then
  if [ -z "$CERT_IP" ]; then
    CERT_IP="$(printf '%s' "$PUBLIC_BASE" | sed -E 's#^[a-zA-Z]+://##; s#/.*$##; s#:[0-9]+$##')"
    [ -n "$CERT_IP" ] || CERT_IP="localhost"
  fi
  log "生成自签证书（SAN 含 $CERT_IP 与容器主机名）..."
  run_user python3 "$APP_DIR/tools/gen_cert.py" \
    --ip "$CERT_IP" --hostname "$(hostname)" --out "$CERT" --key "$KEY" \
    || die "证书生成失败（$CERT）"
  chmod 600 "$KEY" 2>/dev/null || true
else
  log "已存在证书，跳过生成：$CERT"
fi

# ---------------------------------------------------------------- 4) 启动应用
log "启动 LMonitorServer：$PUBLIC_BASE（容器内 HTTPS 443，HTTP 80 → 301）"
exec_run() {
  if [ "$(id -u)" = "0" ]; then
    exec setpriv --reuid=lmonitorserver --regid=lmonitorserver --init-groups "$@"
  else
    exec "$@"
  fi
}

exec_run python3 -m uvicorn app.main:app \
  --host 0.0.0.0 --port "$HTTPS_PORT" \
  --ssl-keyfile "$KEY" --ssl-certfile "$CERT" \
  --proxy-headers
