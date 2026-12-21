#!/usr/bin/env bash
#
# LMonitorServer 多服务器监控系统 —— OpenEuler / Ubuntu 完全离线安装脚本
#
# 设计目标：支持的发行版只要求自带 python3（3.11-3.14，含 sqlite3/ssl）：
#           - OpenEuler 24.03 LTS（默认 Python 3.11）
#           - Ubuntu 24.04 LTS 及以上（默认 Python 3.12/3.13/3.14）
#           不需要联网，也不需要预装 nginx / pip / venv / openssl / sudo
#           （优先使用系统自带 runuser，缺失时回退 sudo）。
#           所有 Python 依赖以多版本 wheel 形式内置，安装时按当前 Python 版本筛选解包到
#           /opt/lmonitorserver/vendor（不调用 pip），证书由 Python 生成。
#           nginx 配置自动适配 OpenEuler(nginx) / Ubuntu(www-data)，防火墙自动适配 firewalld/ufw。
#
# 用法（root）：
#   sudo bash install.sh --ip 192.168.10.20
#   sudo bash install.sh --ip 192.168.10.20 --admin-password 'YourPassw0rd'
#   sudo bash install.sh --upgrade                 # 已装环境升级（保留数据与账号）
#   sudo bash install.sh --ip 1.2.3.4 --mode direct # 强制直连 TLS（不用 nginx）
#
set -euo pipefail

APP_DIR="/opt/lmonitorserver"
SERVICE_USER="lmonitorserver"
SERVICE_NAME="lmonitorserver"
APP_PORT="8080"                 # nginx 模式下的后端端口（仅 127.0.0.1）
HTTPS_PORT="443"
PKG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

IP=""
ADMIN_USER="admin"
ADMIN_PASS=""
UPGRADE=0
FORCE_MODE="auto"               # auto | nginx | direct

usage() {
  cat <<'EOF'
用法: sudo bash install.sh [选项]

  --ip <IP或域名>          对外访问地址（写入证书 SAN 与探针安装命令）。
                           不填则自动探测本机出口 IPv4。
  --admin-password <密码>   初始管理员密码；不填则随机生成并打印。
  --admin-user <用户名>     初始管理员用户名，默认 admin。
  --mode auto|nginx|direct  部署模式。auto（默认）优先用 nginx，没有则用
                           应用自身 TLS 直连 443。
  --https-port <端口>       HTTPS 端口，默认 443。
  --upgrade                升级模式：保留数据库与账号，只更新代码与依赖。
  -h, --help               显示帮助。
EOF
}

die()  { echo "[lmonitorserver] 错误: $*" >&2; exit 1; }
info() { echo "[lmonitorserver] $*"; }
warn() { echo "[lmonitorserver] 警告: $*" >&2; }

# 以服务用户执行（全新最小化 OpenEuler 可能未安装 sudo，优先使用 util-linux 自带 runuser）
as_service() {
  if command -v runuser >/dev/null 2>&1; then
    runuser -u "$SERVICE_USER" -- "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo -u "$SERVICE_USER" -- "$@"
  else
    die "系统缺少 runuser/sudo，无法以 $SERVICE_USER 身份执行"
  fi
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ip)              IP="${2:-}"; shift 2 ;;
    --admin-password)  ADMIN_PASS="${2:-}"; shift 2 ;;
    --admin-user)      ADMIN_USER="${2:-}"; shift 2 ;;
    --mode)            FORCE_MODE="${2:-auto}"; shift 2 ;;
    --https-port)      HTTPS_PORT="${2:-443}"; shift 2 ;;
    --upgrade)         UPGRADE=1; shift ;;
    -h|--help)         usage; exit 0 ;;
    *) die "未知参数: $1（用 -h 查看帮助）" ;;
  esac
done

# ---------------------------------------------------------------- 0) 前置检查
[ "$(id -u)" -eq 0 ] || die "请以 root 运行：sudo bash install.sh --ip <IP>"
[ -f "$PKG_DIR/app/main.py" ] || die "包不完整：缺少 app/main.py（请在解压后的目录内执行）"

DISTRO_ID="unknown"
DISTRO_NAME="unknown"
if [ -r /etc/os-release ]; then
  # shellcheck disable=SC1091
  . /etc/os-release
  DISTRO_ID="${ID:-unknown}"
  DISTRO_NAME="${PRETTY_NAME:-$DISTRO_ID}"
fi
info "操作系统：$DISTRO_NAME（$DISTRO_ID）"

NOLOGIN="/sbin/nologin"
[ -x /usr/sbin/nologin ] && NOLOGIN="/usr/sbin/nologin"

# 选择可用的 Python（依赖要求 Python 3.11+，随包提供 cp311/312/313/314 + abi3 wheel）
PYTHON_BIN=""
PYVER=""
for cand in python3 python3.14 python3.13 python3.12 python3.11; do
  if command -v "$cand" >/dev/null 2>&1; then
    cand_path="$(command -v "$cand")"
    ver="$("$cand_path" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || true)"
    major="${ver%%.*}"
    minor="${ver#*.}"
    if [ "$major" = "3" ] && [ "$minor" -ge 11 ] 2>/dev/null && [ "$minor" -le 14 ] && \
       "$cand_path" -c 'import sqlite3, ssl' >/dev/null 2>&1; then
      PYTHON_BIN="$cand_path"
      PYVER="$ver"
      break
    fi
  fi
done
if [ -z "$PYTHON_BIN" ]; then
  FOUND="$(command -v python3 >/dev/null 2>&1 && python3 -V 2>&1 || echo '未找到 python3')"
  die "需要 Python 3.11-3.14（含 sqlite3、ssl），当前：$FOUND。OpenEuler 24.03/Ubuntu 24.04 自带版本即可；Ubuntu 22.04 请先安装 python3.11+ 或使用 Docker 交付包"
fi
PY_TAG="cp${PYVER/./}"
PY_MM="${PYVER/./}"
info "Python：$PYVER（$PYTHON_BIN）"

ARCH_RAW="$(uname -m)"
case "$ARCH_RAW" in
  x86_64|amd64)  ARCH="x86_64" ;;
  aarch64|arm64) ARCH="aarch64" ;;
  *) die "不支持的 CPU 架构：$ARCH_RAW（仅提供 x86_64 / aarch64）" ;;
esac
[ -d "$PKG_DIR/wheels/$ARCH" ] || die "包内缺少 wheels/$ARCH"

# ---------------------------------------------------------------- 1) 对外地址
if [ -z "$IP" ]; then
  IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}' || true)"
  [ -n "$IP" ] || IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
  [ -n "$IP" ] || die "无法自动探测本机 IP，请用 --ip 指定"
  info "自动探测到本机地址：$IP"
fi
PUBLIC_BASE="https://${IP}"
[ "$HTTPS_PORT" = "443" ] || PUBLIC_BASE="https://${IP}:${HTTPS_PORT}"

info "目标目录：$APP_DIR｜架构：$ARCH｜Python：$PYVER｜对外地址：$PUBLIC_BASE"

# ---------------------------------------------------------------- 2) 用户与目录
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd -r -U -s "$NOLOGIN" -d "$APP_DIR" "$SERVICE_USER" || die "创建用户失败"
  info "已创建系统用户 $SERVICE_USER"
fi
mkdir -p "$APP_DIR"/{app,probes,data,logs,backup,bin,vendor} /etc/lmonitorserver/ssl
chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/data" "$APP_DIR/logs" "$APP_DIR/backup"
chmod 750 "$APP_DIR/data"

# ---------------------------------------------------------------- 3) 离线依赖（解包 wheel，不用 pip）
info "解包内置依赖到 $APP_DIR/vendor（不访问网络、不调用 pip）..."
rm -rf "$APP_DIR/vendor"
mkdir -p "$APP_DIR/vendor"
# 按当前 Python ABI 筛选 wheel：纯 Python(py3-none-any) + 兼容 abi3 + 当前 cpXX-cpXX
wheel_ok() {
  local base="$1" rest tag1 tag2
  case "$base" in
    *-none-any.whl) return 0 ;;
    *-cp*) rest="${base#*-cp}" ;;
    *) return 1 ;;
  esac
  tag1="${rest%%-*}"      # 例如 311 / 39 / 310
  rest="${rest#*-}"
  tag2="${rest%%-*}"      # 例如 cp311 / abi3
  if [ "$tag2" = "abi3" ]; then
    [ "$tag1" -le "$PY_MM" ] 2>/dev/null
    return $?
  fi
  case "$tag2" in
    cp*)
      [ "cp$tag1" = "$PY_TAG" ] && [ "$tag2" = "$PY_TAG" ]
      return $?
      ;;
  esac
  return 1
}
WHEELS=()
shopt -s nullglob
for w in "$PKG_DIR/wheels/$ARCH"/*.whl; do
  wheel_ok "$(basename "$w")" && WHEELS+=("$w")
done
shopt -u nullglob
[ ${#WHEELS[@]} -gt 0 ] || die "wheels/$ARCH 为空或没有适配 Python $PYVER（$PY_TAG）的依赖"
for whl in "${WHEELS[@]}"; do
  "$PYTHON_BIN" -m zipfile -e "$whl" "$APP_DIR/vendor" >/dev/null || die "解包失败：$whl"
done
chmod -R a+rX "$APP_DIR/vendor"
PYTHONPATH="$APP_DIR/vendor" "$PYTHON_BIN" -c "import fastapi, uvicorn, cryptography" \
  || die "依赖自检失败：vendor 不完整或 Python 版本不匹配"
# v2.0 可选能力：SSH（Web SSH / Linux 探针下发）与 WinRM（Windows 探针下发）
if ! PYTHONPATH="$APP_DIR/vendor" "$PYTHON_BIN" -c "import paramiko, winrm" >/dev/null 2>&1; then
  warn "未找到 paramiko/pywinrm，Web SSH 与 Windows 探针远程管理将不可用；请确认 wheels 含对应架构的 v2.0 依赖"
fi

# ---------------------------------------------------------------- 4) 代码与探针
info "复制应用代码、探针与工具..."
if [ "$UPGRADE" -eq 1 ] && [ -d "$APP_DIR/app" ]; then
  cp -a "$APP_DIR/app" "$APP_DIR/app.bak.$(date +%Y%m%d-%H%M%S)"
fi
cp -a "$PKG_DIR/app/." "$APP_DIR/app/"
mkdir -p "$APP_DIR/probes" "$APP_DIR/tools"
cp -a "$PKG_DIR/probes/." "$APP_DIR/probes/"
[ -d "$PKG_DIR/tools" ] && cp -a "$PKG_DIR/tools/." "$APP_DIR/tools/"
find "$APP_DIR/app" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
chown -R root:root "$APP_DIR/app" "$APP_DIR/probes" "$APP_DIR/tools"
chmod -R a+rX "$APP_DIR/app" "$APP_DIR/probes" "$APP_DIR/tools"

# 运维包装脚本（无需 venv/pip 即可执行 CLI）
cat > "$APP_DIR/bin/lmonitorserver-cli" <<EOF
#!/bin/sh
APP_DIR="$APP_DIR"
cd "\$APP_DIR" || exit 1
PYTHONPATH="\$APP_DIR/vendor" exec "$PYTHON_BIN" -m app.cli "\$@"
EOF
chmod 755 "$APP_DIR/bin/lmonitorserver-cli"

# ---------------------------------------------------------------- 5) 数据库与管理员
# 注意：CLI 必须以服务用户执行，否则 SQLite 文件属主会变成 root，
#       服务以 lmonitorserver 身份运行时写库会报 "attempt to write a readonly database"。
info "初始化数据库..."
as_service "$APP_DIR/bin/lmonitorserver-cli" init-db

ADMIN_PASS_PRINTED=""
if [ "$UPGRADE" -eq 1 ]; then
  info "升级模式：跳过管理员创建（沿用现有账号）"
else
  USER_EXISTS="$("$PYTHON_BIN" - "$APP_DIR/data/lmonitorserver.db" "$ADMIN_USER" <<'PY'
import sqlite3, sys
try:
    conn = sqlite3.connect(sys.argv[1])
    print(conn.execute("select count(*) from users where username = ?", (sys.argv[2],)).fetchone()[0])
except Exception:
    print(0)
PY
)"
  if [ "$USER_EXISTS" -gt 0 ] 2>/dev/null; then
    warn "管理员 $ADMIN_USER 已存在，跳过创建（如需重置密码：$APP_DIR/bin/lmonitorserver-cli set-password --username $ADMIN_USER --password 新密码）"
  elif [ -n "$ADMIN_PASS" ]; then
    as_service "$APP_DIR/bin/lmonitorserver-cli" create-admin --username "$ADMIN_USER" --password "$ADMIN_PASS" \
      || die "创建管理员失败"
    ADMIN_PASS_PRINTED="$ADMIN_PASS"
  else
    OUT="$(as_service "$APP_DIR/bin/lmonitorserver-cli" create-admin --username "$ADMIN_USER")" \
      || die "创建管理员失败"
    echo "$OUT"
    ADMIN_PASS_PRINTED="$(echo "$OUT" | awk -F'：' '/^密码：/{print $2}')"
  fi
fi

# 兜底修正数据目录属主（含 WAL/SHM 文件），避免只读库问题
chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR/data"
chmod 750 "$APP_DIR/data"

# ---------------------------------------------------------------- 6) 自签证书（Python 生成，不依赖 openssl）
CERT="/etc/lmonitorserver/ssl/lmonitorserver.crt"
KEY="/etc/lmonitorserver/ssl/lmonitorserver.key"
if [ ! -f "$CERT" ] || [ ! -f "$KEY" ]; then
  info "生成自签证书（SAN 含 $IP 与主机名）..."
  PYTHONPATH="$APP_DIR/vendor" "$PYTHON_BIN" "$APP_DIR/tools/gen_cert.py" \
    --ip "$IP" --hostname "$(hostname)" --out "$CERT" --key "$KEY" \
    || die "证书生成失败"
  chown root:"$SERVICE_USER" "$KEY"
  chmod 640 "$KEY"
else
  info "已存在证书，跳过生成：$CERT"
fi

# ---------------------------------------------------------------- 7) 选择部署模式
HAVE_NGINX=0
command -v nginx >/dev/null 2>&1 && HAVE_NGINX=1
MODE="$FORCE_MODE"
if [ "$MODE" = "auto" ]; then
  if [ "$HAVE_NGINX" -eq 1 ]; then MODE="nginx"; else MODE="direct"; fi
fi
[ "$MODE" = "nginx" ] && [ "$HAVE_NGINX" -eq 0 ] && die "指定了 --mode nginx，但系统未安装 nginx"
info "部署模式：$MODE（$( [ "$MODE" = nginx ] && echo 'nginx 反代' || echo '应用直连 TLS，无 nginx 依赖' )）"

# ---------------------------------------------------------------- 8) systemd 单元
if [ "$MODE" = "nginx" ]; then
  UVICORN_ARGS="--host 127.0.0.1 --port $APP_PORT --proxy-headers --forwarded-allow-ips=127.0.0.1"
  CAP_LINES=""
  # 反代固定只信任本机 nginx，审计/限流才采信 X-Real-IP（红队 r2 / N-09）
  ENV_EXTRA="Environment=LMONITORSERVER_TRUST_PROXY=1
Environment=LMONITORSERVER_TRUSTED_PROXIES=127.0.0.1/32,::1/128"
else
  UVICORN_ARGS="--host 0.0.0.0 --port $HTTPS_PORT --ssl-keyfile $KEY --ssl-certfile $CERT --proxy-headers"
  CAP_LINES=$'AmbientCapabilities=CAP_NET_BIND_SERVICE\nCapabilityBoundingSet=CAP_NET_BIND_SERVICE'
  ENV_EXTRA="Environment=LMONITORSERVER_HTTP_REDIRECT_PORT=80
Environment=LMONITORSERVER_PUBLIC_HTTPS_PORT=$HTTPS_PORT
Environment=LMONITORSERVER_TRUST_PROXY=0"
fi

info "写入 systemd 单元 $SERVICE_NAME.service..."
cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=LMonitorServer multi-server monitor (FastAPI)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_USER
WorkingDirectory=$APP_DIR
Environment=PYTHONPATH=$APP_DIR/vendor
Environment=PYTHONUNBUFFERED=1
Environment=LMONITORSERVER_DB=$APP_DIR/data/lmonitorserver.db
Environment=LMONITORSERVER_PROBES=$APP_DIR/probes
Environment=LMONITORSERVER_BACKUP_DIR=$APP_DIR/backup
Environment=LMONITORSERVER_JOBS_LOG=$APP_DIR/logs/jobs.log
Environment=LMONITORSERVER_PUBLIC_BASE=$PUBLIC_BASE
# 安全默认值（红队 r2 部署清单强制项）：WinRM 校验证书 + 禁用 5985 明文
Environment=LMONITORSERVER_WINRM_TLS=validate
Environment=LMONITORSERVER_WINRM_HTTPS_ONLY=1
$ENV_EXTRA
ExecStart=$PYTHON_BIN -m uvicorn app.main:app $UVICORN_ARGS
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
$CAP_LINES

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null 2>&1 || true

# ---------------------------------------------------------------- 9) nginx（仅 nginx 模式）
if [ "$MODE" = "nginx" ]; then
  NGINX_CONF="/etc/nginx/nginx.conf"
  if [ -f "$NGINX_CONF" ] && [ "$UPGRADE" -eq 0 ]; then
    cp -a "$NGINX_CONF" "$APP_DIR/backup/nginx.conf.orig.$(date +%Y%m%d-%H%M%S)"
  fi
  # OpenEuler 默认 nginx 用户为 nginx；Ubuntu/Debian 为 www-data
  NGINX_USER="root"
  if id -u www-data >/dev/null 2>&1; then
    NGINX_USER="www-data"
  elif id -u nginx >/dev/null 2>&1; then
    NGINX_USER="nginx"
  fi
  NGINX_MODULES_INCLUDE=""
  if [ -d /usr/share/nginx/modules ] && ls /usr/share/nginx/modules/*.conf >/dev/null 2>&1; then
    NGINX_MODULES_INCLUDE="include /usr/share/nginx/modules/*.conf;"
  fi
  info "写入 nginx 站点（HTTP→HTTPS，反代 127.0.0.1:$APP_PORT，运行用户 $NGINX_USER）..."
  cat > "$NGINX_CONF" <<EOF
user $NGINX_USER;
worker_processes auto;
error_log /var/log/nginx/error.log notice;
pid /run/nginx.pid;

$NGINX_MODULES_INCLUDE

events { worker_connections 1024; }

http {
    log_format  main  '\$remote_addr - \$remote_user [\$time_local] "\$request" '
                      '\$status \$body_bytes_sent "\$http_referer" "\$http_user_agent"';
    access_log  /var/log/nginx/access.log  main;

    sendfile on;
    tcp_nopush on;
    keepalive_timeout 65;
    server_tokens off;
    include /etc/nginx/mime.types;
    default_type application/octet-stream;

    gzip on;
    gzip_min_length 512;
    gzip_comp_level 5;
    gzip_types text/plain text/css application/javascript application/json image/svg+xml;

    # 按探针密钥分桶：反代后所有探针同源 IP 时不再全站共享一个限流桶
    limit_req_zone \$http_x_probe_key zone=ingest:10m rate=30r/s;

    server {
        listen 80 default_server;
        listen [::]:80 default_server;
        server_name _;
        return 301 https://\$host\$request_uri;
    }

    server {
        listen $HTTPS_PORT ssl http2 default_server;
        listen [::]:$HTTPS_PORT ssl http2 default_server;
        server_name _;

        client_max_body_size 1m;

        ssl_certificate     $CERT;
        ssl_certificate_key $KEY;
        ssl_protocols       TLSv1.2 TLSv1.3;
        ssl_session_cache   shared:SSL:1m;
        ssl_session_timeout 10m;
        ssl_ciphers         HIGH:!aNULL:!MD5;
        ssl_prefer_server_ciphers on;

        add_header X-Content-Type-Options nosniff always;
        add_header X-Frame-Options SAMEORIGIN always;
        add_header Referrer-Policy no-referrer always;

        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 30s;

        location = /api/ingest {
            limit_req zone=ingest burst=60 nodelay;
            limit_req_status 429;
            proxy_pass http://127.0.0.1:$APP_PORT;
        }

        location /assets/ {
            proxy_pass http://127.0.0.1:$APP_PORT;
            add_header Cache-Control "public, max-age=300" always;
            add_header X-Content-Type-Options nosniff always;
        }

        location / {
            proxy_pass http://127.0.0.1:$APP_PORT;
        }
    }
}
EOF
  if ! nginx -t >/tmp/lmonitorserver-nginx-test.log 2>&1; then
    cat /tmp/lmonitorserver-nginx-test.log >&2
    die "nginx 配置校验失败"
  fi
  systemctl enable nginx >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------- 10) 防火墙
if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
  firewall-cmd --permanent --add-port="${HTTPS_PORT}/tcp" >/dev/null 2>&1 || true
  [ "$HTTPS_PORT" != "80" ] && firewall-cmd --permanent --add-port=80/tcp >/dev/null 2>&1 || true
  command -v nginx >/dev/null 2>&1 && firewall-cmd --permanent --add-service=https >/dev/null 2>&1 || true
  firewall-cmd --reload >/dev/null 2>&1 || true
  info "firewalld 已放行 ${HTTPS_PORT}/tcp$( [ "$HTTPS_PORT" != 80 ] && echo ' 与 80/tcp' )"
fi
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep "^Status: active" >/dev/null 2>&1; then
  ufw allow "${HTTPS_PORT}/tcp" >/dev/null 2>&1 || true
  [ "$HTTPS_PORT" != "80" ] && ufw allow 80/tcp >/dev/null 2>&1 || true
  info "ufw 已放行 ${HTTPS_PORT}/tcp$( [ "$HTTPS_PORT" != 80 ] && echo ' 与 80/tcp' )"
fi

# ---------------------------------------------------------------- 11) 启动与自检
info "启动服务..."
systemctl restart "$SERVICE_NAME"
[ "$MODE" = "nginx" ] && systemctl restart nginx
sleep 3

systemctl is-active --quiet "$SERVICE_NAME" || die "服务启动失败，请查看：journalctl -u $SERVICE_NAME -n 50"
HEALTH="$("$PYTHON_BIN" - "$HTTPS_PORT" <<'PY'
import ssl, sys, urllib.request
ctx = ssl._create_unverified_context()
try:
    print(urllib.request.urlopen("https://127.0.0.1:%s/api/health" % sys.argv[1], context=ctx, timeout=6).read().decode())
except Exception as exc:
    print("ERR: %s" % exc)
PY
)"
case "$HEALTH" in
  *'"ok":true'*) info "健康检查通过：$HEALTH" ;;
  *) warn "健康检查未通过：$HEALTH（可查看 journalctl -u $SERVICE_NAME -n 50）" ;;
esac

cat <<EOF

================================================================
LMonitorServer 离线安装完成（模式：$MODE）
================================================================
访问地址   : $PUBLIC_BASE
管理员账号 : $ADMIN_USER
管理员密码 : ${ADMIN_PASS_PRINTED:-（升级模式未修改，沿用原密码）}

目录       : $APP_DIR（app / probes / vendor / data / logs / backup / bin）
数据库     : $APP_DIR/data/lmonitorserver.db
命令行工具 : $APP_DIR/bin/lmonitorserver-cli（init-db / create-admin / set-password / reset-site-seq）
服务单元   : $SERVICE_NAME.service（systemd，已开机自启）
日志       : journalctl -u $SERVICE_NAME -f   任务日志：$APP_DIR/logs/jobs.log
证书       : $CERT（自签，SAN 含 $IP）

安全默认值 : WINRM_TLS=validate / WINRM_HTTPS_ONLY=1（Windows 自签证书须把 CA 配到
             服务端 vendor/certifi/cacert.pem 或 REQUESTS_CA_BUNDLE，见 docs/deploy.md §8.1；
             确需放宽才改 systemd 单元，属已记录风险）
             TRUST_PROXY=$( [ "$MODE" = nginx ] && echo '1（仅信任 127.0.0.1/32）' || echo '0' )
             nginx 上报限流按 X-Probe-Key 分桶，不再全站共享 30r/s

下一步     : 浏览器打开 $PUBLIC_BASE（自签证书需点「继续访问」）
             →「服务器管理」新增服务器 → 复制安装命令到目标机执行
             → 各类型探针说明见页面右上角「帮助」
             → 摆渡公钥必须绑定 site_key 后上传；序号异常可用
               python -m app.cli reset-site-seq --site-key <站点> --latest-seq <序号> --reason <原因>

提示       : 更换 IP/域名后重跑本脚本（或改 systemd 的 LMONITORSERVER_PUBLIC_BASE
             并重生成证书），详见 README 第 4 节。
================================================================
EOF
