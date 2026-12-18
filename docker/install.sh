#!/usr/bin/env bash
#
# LMonitorServer Docker 一键安装 / 升级脚本
#
# 用法（在解压后的交付目录或仓库根目录执行）：
#   sudo bash install.sh --ip 192.168.10.20
#   sudo bash install.sh --ip 192.168.10.20 --admin-password 'YourPassw0rd'
#   sudo bash install.sh --upgrade                 # 升级：保留数据与账号，仅替换镜像
#   sudo bash install.sh --build                   # 强制从源码构建镜像
#   sudo bash install.sh --image-tar /path/lmonitorserver-0.0.9-linux-amd64.tar.gz
#
# 镜像来源优先级：
#   1) --image-tar 指定（或 images/ 目录下与本机架构匹配的离线 tar，自动 docker load）
#   2) 本机已有同名镜像
#   3) docker compose build 从源码构建（需要能拉取基础镜像 python:3.11-slim-bookworm）
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$SCRIPT_DIR/docker-compose.yml" ]; then
  ROOT="$SCRIPT_DIR"
else
  ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
fi
[ -f "$ROOT/docker-compose.yml" ] || { echo "[lmonitorserver] 错误: 未找到 docker-compose.yml（请在解压后的交付目录内执行）" >&2; exit 1; }
ENV_FILE="$ROOT/.env"

die()  { echo "[lmonitorserver] 错误: $*" >&2; exit 1; }
warn() { echo "[lmonitorserver] 警告: $*" >&2; }
info() { echo "[lmonitorserver] $*"; }

VERSION="$(cat "$ROOT/packaging/VERSION" 2>/dev/null || cat "$ROOT/VERSION" 2>/dev/null || echo 0.0.9)"
IMAGE="lmonitorserver:${VERSION}"

IP=""; IP_SET=0
HTTPS_PORT="443"; HTTPS_PORT_SET=0
HTTP_PORT="80"; HTTP_PORT_SET=0
ADMIN_USER="admin"; ADMIN_USER_SET=0
ADMIN_PASS=""; ADMIN_PASS_SET=0
STATE_DIR="./lmonitorserver"; STATE_DIR_SET=0
IMAGE_TAR=""; FORCE_BUILD=0; UPGRADE=0; MIGRATE_DB=""
RECREATE=0

usage() {
  cat <<'EOF'
用法: sudo bash install.sh [选项]

  --ip <IP或域名>            对外访问地址（证书 SAN + 探针安装命令）。
                             不填则自动探测本机出口 IPv4；升级时沿用 .env 旧值。
  --https-port <端口>        宿主机 HTTPS 映射端口，默认 443。
  --http-port <端口>         宿主机 HTTP 跳转映射端口，默认 80。
  --admin-user <用户名>      初始管理员用户名，默认 admin。
  --admin-password <密码>    初始管理员密码；不填则首次启动随机生成并打印到容器日志。
  --state-dir <目录>         数据根目录（含 data/logs/backup/ssl），默认 ./lmonitorserver。
  --migrate-db <lmonitorserver.db>    把旧裸机数据库复制到数据目录（目标库已存在则跳过）。
  --image-tar <tar|tar.gz>   离线镜像包路径；不填则自动使用 images/ 下的匹配镜像。
  --build                    强制从源码构建镜像（需要能获取 python:3.11-slim-bookworm）。
  --upgrade                  升级模式：沿用现有 .env 与数据，替换镜像并重建容器。
  -h, --help                 显示帮助。
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --ip)              IP="${2:-}"; IP_SET=1; shift 2 ;;
    --https-port)      HTTPS_PORT="${2:-}"; HTTPS_PORT_SET=1; shift 2 ;;
    --http-port)       HTTP_PORT="${2:-}"; HTTP_PORT_SET=1; shift 2 ;;
    --admin-user)      ADMIN_USER="${2:-}"; ADMIN_USER_SET=1; shift 2 ;;
    --admin-password)  ADMIN_PASS="${2:-}"; ADMIN_PASS_SET=1; shift 2 ;;
    --state-dir)       STATE_DIR="${2:-}"; STATE_DIR_SET=1; shift 2 ;;
    --image-tar)       IMAGE_TAR="${2:-}"; shift 2 ;;
    --migrate-db)      MIGRATE_DB="${2:-}"; shift 2 ;;
    --build)           FORCE_BUILD=1; shift ;;
    --upgrade)         UPGRADE=1; shift ;;
    -h|--help)         usage; exit 0 ;;
    *) die "未知参数: $1（用 -h 查看帮助）" ;;
  esac
done

# ---------------------------------------------------------------- 0) 前置检查
command -v docker >/dev/null 2>&1 || die "未找到 docker，请先安装 Docker 20.10+ 与 docker compose v2"
docker info >/dev/null 2>&1 || die "Docker 守护进程未运行，或当前用户无权限（请使用 sudo 或加入 docker 组）"
if docker compose version >/dev/null 2>&1; then
  COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE=(docker-compose)
else
  die "未找到 docker compose 插件（需要 Docker Compose v2）"
fi

case "$STATE_DIR" in
  *"'"*) die "state-dir 不能包含单引号" ;;
esac
if [ "$ADMIN_PASS_SET" = 1 ] && printf '%s' "$ADMIN_PASS" | grep -q "'"; then
  die "admin-password 不能包含单引号（.env 使用单引号包裹）"
fi

env_get() {
  # 读取 .env 中某个键的值（去掉单/双引号）
  local key="$1"
  [ -f "$ENV_FILE" ] || return 0
  local line
  line="$(grep -E "^${key}=" "$ENV_FILE" | tail -1 || true)"
  [ -n "$line" ] || return 0
  local val="${line#*=}"
  val="${val%\'}"; val="${val#\'}"
  val="${val%\"}"; val="${val#\"}"
  printf '%s' "$val"
}

# ---------------------------------------------------------------- 1) 沿用已有 .env（升级/重跑）
if [ -f "$ENV_FILE" ]; then
  info "检测到已有 .env，沿用其中配置（未显式传入的参数）"
  [ "$HTTPS_PORT_SET" = 1 ] || HTTPS_PORT="$(env_get LMONITORSERVER_HTTPS_PORT)"; HTTPS_PORT="${HTTPS_PORT:-443}"
  [ "$HTTP_PORT_SET" = 1 ]  || HTTP_PORT="$(env_get LMONITORSERVER_HTTP_PORT)";   HTTP_PORT="${HTTP_PORT:-80}"
  [ "$ADMIN_USER_SET" = 1 ] || ADMIN_USER="$(env_get LMONITORSERVER_ADMIN_USER)"; ADMIN_USER="${ADMIN_USER:-admin}"
  [ "$STATE_DIR_SET" = 1 ]  || STATE_DIR="$(env_get LMONITORSERVER_STATE_DIR)";   STATE_DIR="${STATE_DIR:-./lmonitorserver}"
  if [ "$ADMIN_PASS_SET" = 0 ]; then
    ADMIN_PASS="$(env_get LMONITORSERVER_ADMIN_PASSWORD)"
  fi
  if [ "$IP_SET" = 0 ]; then
    IP="$(env_get LMONITORSERVER_CERT_IP)"
    if [ -z "$IP" ]; then
      PB="$(env_get LMONITORSERVER_PUBLIC_BASE)"
      IP="$(printf '%s' "$PB" | sed -E 's#^[a-zA-Z]+://##; s#/.*$##; s#:[0-9]+$##')"
    fi
  fi
  OLD_IMAGE="$(env_get LMONITORSERVER_IMAGE)"
  if [ -n "$OLD_IMAGE" ] && [ -z "$IMAGE_TAR" ] && [ "$FORCE_BUILD" = 0 ]; then
    IMAGE="$OLD_IMAGE"
  fi
fi

# ---------------------------------------------------------------- 2) 对外地址
if [ -z "$IP" ]; then
  IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1); exit}}' || true)"
  [ -n "$IP" ] || IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  [ -n "$IP" ] || die "无法自动探测本机 IP，请用 --ip 指定"
  info "自动探测到本机地址：$IP"
fi
case "$IP" in
  *"'"*) die "ip 不能包含单引号" ;;
esac
PUBLIC_BASE="https://${IP}"
[ "$HTTPS_PORT" = "443" ] || PUBLIC_BASE="https://${IP}:${HTTPS_PORT}"

case "$STATE_DIR" in
  /*) STATE_ABS="$STATE_DIR" ;;
  *)  STATE_ABS="$ROOT/$STATE_DIR" ;;
esac
info "版本：$VERSION｜对外地址：$PUBLIC_BASE｜数据目录：$STATE_ABS"

# ---------------------------------------------------------------- 3) 离线镜像 / 构建
ARCH_RAW="$(uname -m)"
case "$ARCH_RAW" in
  x86_64|amd64)  DOCKER_ARCH="amd64" ;;
  aarch64|arm64) DOCKER_ARCH="arm64" ;;
  *) die "不支持的 CPU 架构：$ARCH_RAW（仅提供 amd64 / arm64）" ;;
esac

LOAD_TAR=""
if [ -n "$IMAGE_TAR" ]; then
  [ -f "$IMAGE_TAR" ] || die "找不到指定的离线镜像：$IMAGE_TAR"
  LOAD_TAR="$IMAGE_TAR"
else
  for cand in \
    "$ROOT/images/lmonitorserver-${VERSION}-linux-${DOCKER_ARCH}.tar.gz" \
    "$ROOT/images/lmonitorserver-${VERSION}-linux-${DOCKER_ARCH}.tar" \
    "$ROOT/dist/docker/images/lmonitorserver-${VERSION}-linux-${DOCKER_ARCH}.tar.gz"; do
    if [ -f "$cand" ]; then LOAD_TAR="$cand"; break; fi
  done
  if [ -z "$LOAD_TAR" ] && [ -f "$ROOT/images/lmonitorserver-${VERSION}-linux-${DOCKER_ARCH}.tar" ]; then
    LOAD_TAR="$ROOT/images/lmonitorserver-${VERSION}-linux-${DOCKER_ARCH}.tar"
  fi
fi

if [ -n "$LOAD_TAR" ]; then
  info "加载离线镜像：$LOAD_TAR"
  LOAD_OUT="$(docker load -i "$LOAD_TAR" 2>&1)" || { echo "$LOAD_OUT" >&2; die "镜像加载失败"; }
  LOADED="$(printf '%s\n' "$LOAD_OUT" | awk '/Loaded image: /{print $3}' | tail -1 || true)"
  if [ -n "$LOADED" ]; then IMAGE="$LOADED"; fi
  info "镜像已加载：$IMAGE"
fi

# 镜像是否已在本地（离线 tar 加载后通常已存在）
HAVE_IMAGE=0
docker image inspect "$IMAGE" >/dev/null 2>&1 && HAVE_IMAGE=1

if [ "$FORCE_BUILD" = 1 ] && [ -z "$LOAD_TAR" ]; then
  NEED_BUILD=1
elif [ "$HAVE_IMAGE" = 0 ]; then
  NEED_BUILD=1
else
  NEED_BUILD=0
fi

# ---------------------------------------------------------------- 4) 写 .env
umask 077
{
  echo "# 由 install.sh 生成于 $(date '+%Y-%m-%d %H:%M:%S')；可手工修改后执行 docker compose up -d 生效"
  echo "LMONITORSERVER_IMAGE='${IMAGE}'"
  echo "LMONITORSERVER_HTTPS_PORT='${HTTPS_PORT}'"
  echo "LMONITORSERVER_HTTP_PORT='${HTTP_PORT}'"
  echo "LMONITORSERVER_PUBLIC_BASE='${PUBLIC_BASE}'"
  echo "LMONITORSERVER_CERT_IP='${IP}'"
  echo "LMONITORSERVER_ADMIN_USER='${ADMIN_USER}'"
  echo "LMONITORSERVER_ADMIN_PASSWORD='${ADMIN_PASS}'"
  echo "LMONITORSERVER_STATE_DIR='${STATE_DIR}'"
} > "$ENV_FILE"
umask 022

COMPOSE_CMD=("${COMPOSE[@]}" -f "$ROOT/docker-compose.yml" --env-file "$ENV_FILE")

if [ "$NEED_BUILD" = 1 ]; then
  info "构建镜像 ${IMAGE}（需要能访问基础镜像 python:3.11-slim-bookworm，或本机已缓存）..."
  if ! "${COMPOSE_CMD[@]}" build; then
    die "镜像构建失败：离线环境请使用交付包 images/ 下的离线镜像 tar（或 --image-tar 指定）"
  fi
  RECREATE=1
elif [ -n "$LOAD_TAR" ]; then
  RECREATE=1
fi

# ---------------------------------------------------------------- 5) 目录与旧数据迁移
mkdir -p "$STATE_ABS/data" "$STATE_ABS/logs" "$STATE_ABS/backup" "$STATE_ABS/ssl"

if [ -n "$MIGRATE_DB" ]; then
  [ -f "$MIGRATE_DB" ] || die "找不到旧数据库：$MIGRATE_DB"
  TARGET_DB="$STATE_ABS/data/lmonitorserver.db"
  if [ -f "$TARGET_DB" ]; then
    warn "目标数据库已存在，跳过迁移：$TARGET_DB"
  else
    cp -a "$MIGRATE_DB" "$TARGET_DB"
    OLD_SECRET="$(dirname "$MIGRATE_DB")/secret.key"
    if [ -f "$OLD_SECRET" ] && [ ! -f "$STATE_ABS/data/secret.key" ]; then
      cp -a "$OLD_SECRET" "$STATE_ABS/data/secret.key"
    fi
    info "已迁移旧数据库到 $TARGET_DB（建议先停止旧服务；带 WAL 的库请用 sqlite3 .backup 导出后迁移）"
  fi
fi

# ---------------------------------------------------------------- 6) 启动
if [ "$UPGRADE" = 1 ]; then
  info "升级模式：保留数据与账号，重建容器..."
  # 跨版本目录升级时（v1.4 目录 → v1.5 目录），旧容器可能属于另一个 compose 项目，
  # compose 无法直接复用固定容器名 lmonitorserver；先移除旧容器（数据均在宿主机目录，不受影响）。
  if docker ps -a --format '{{.Names}}' | grep -qx lmonitorserver; then
    info "移除已有容器 lmonitorserver（数据目录保留不动）..."
    docker rm -f lmonitorserver >/dev/null 2>&1 || warn "移除旧容器失败，将继续尝试创建"
  fi
fi
if [ "${RECREATE:-0}" = 1 ]; then
  "${COMPOSE_CMD[@]}" up -d --force-recreate --remove-orphans || die "容器启动失败"
else
  "${COMPOSE_CMD[@]}" up -d --remove-orphans || die "容器启动失败"
fi

info "等待健康检查通过..."
HEALTH="unknown"
i=0
while [ "$i" -lt 90 ]; do
  HEALTH="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' lmonitorserver 2>/dev/null || echo unknown)"
  case "$HEALTH" in
    healthy) break ;;
    exited|dead) break ;;
  esac
  sleep 1
  i=$((i + 1))
done

if [ "$HEALTH" != "healthy" ]; then
  warn "健康检查未通过（当前状态：$HEALTH），最近日志如下："
  "${COMPOSE_CMD[@]}" logs --tail 40 || true
  die "启动未成功，请根据上方日志排查（常见：宿主机 443/80 端口被占用、数据目录权限）"
fi

# ---------------------------------------------------------------- 7) 汇总输出
ADMIN_PASS_SHOWN="$(docker logs lmonitorserver 2>&1 | sed -n 's/^密码：//p' | tail -1 || true)"
if [ -n "$ADMIN_PASS_SHOWN" ]; then
  ADMIN_PASS_NOTE="$ADMIN_PASS_SHOWN"
elif [ -n "$ADMIN_PASS" ]; then
  ADMIN_PASS_NOTE="已按 --admin-password 初始化（同时写入 .env，登录后可删除该行）"
else
  ADMIN_PASS_NOTE="沿用已有账号；如忘记可执行：
              docker exec lmonitorserver python3 -m app.cli set-password --username $ADMIN_USER --password '新密码'"
fi
cat <<EOF

================================================================
LMonitorServer Docker 安装完成
================================================================
访问地址   : $PUBLIC_BASE
管理员账号 : $ADMIN_USER
管理员密码 : ${ADMIN_PASS_NOTE}

镜像       : $IMAGE
数据目录   : $STATE_ABS（data / logs / backup / ssl）
配置文件   : $ENV_FILE
容器名     : lmonitorserver

查看日志   : docker logs -f lmonitorserver          （任务日志：$STATE_ABS/logs/jobs.log）
重启服务   : docker compose -f $ROOT/docker-compose.yml restart
升级       : 用新交付包/新镜像重新执行 sudo bash install.sh --upgrade
停止       : docker compose -f $ROOT/docker-compose.yml down

下一步     : 浏览器打开 $PUBLIC_BASE（自签证书需点「继续访问」或「高级→继续」）
             →「服务器管理」新增服务器 → 复制安装命令到目标机执行
             → 各类型探针说明见页面右上角「帮助」
================================================================
EOF
