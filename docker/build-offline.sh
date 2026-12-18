#!/usr/bin/env bash
#
# 在带 Docker 的构建机上制作 LMonitorServer Docker 交付物：
#   1) 构建镜像（默认仅本机架构；可指定 --platform，多架构逐个构建并逐个导出）
#   2) docker save | gzip 导出离线镜像 tar.gz（目标机 docker load -i 即可导入）
#   3) 组装离线交付目录 dist/lmonitorserver-<版本>-docker-offline/ 并打包为 tar.gz
#
# 用法：
#   bash docker/build-offline.sh                                # 本机架构，构建+导出+打包
#   bash docker/build-offline.sh --platform linux/amd64         # 指定单架构
#   bash docker/build-offline.sh --platform linux/amd64,linux/arm64
#   bash docker/build-offline.sh --skip-build                   # 复用 dist/docker/images 已有镜像 tar，仅组装交付包
#   bash docker/build-offline.sh --skip-package                 # 只构建并导出镜像 tar
#
# 说明：
#   - 构建 arm64 镜像在 x86 机器上需要 QEMU binfmt（docker run --privileged --rm tonistiigi/binfmt --install arm64），
#     或直接在 arm64 构建机上执行本脚本（目标 euler-pc 为 aarch64）。
#   - 交付包内不依赖外网：目标机只需执行 install.sh 加载 images/ 下的镜像并启动。
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
VERSION="$(cat "$ROOT/packaging/VERSION" 2>/dev/null || echo 0.0.9)"
IMAGE="lmonitorserver:${VERSION}"

die()  { echo "[build] 错误: $*" >&2; exit 1; }
info() { echo "[build] $*"; }

host_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo "amd64" ;;
    aarch64|arm64) echo "arm64" ;;
    *) die "不支持的构建机架构：$(uname -m)" ;;
  esac
}

PLATFORMS=""
SKIP_BUILD=0
SKIP_PACKAGE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --platform)     PLATFORMS="${2:-}"; shift 2 ;;
    --skip-build)   SKIP_BUILD=1; shift ;;
    --skip-package) SKIP_PACKAGE=1; shift ;;
    -h|--help)      sed -n '2,22p' "$0"; exit 0 ;;
    *) die "未知参数: $1" ;;
  esac
done

if [ -z "$PLATFORMS" ]; then
  PLATFORMS="linux/$(host_arch)"
fi

# platform 列表 -> 去重后的 arch 列表（amd64 / arm64）
ARCHES=()
ARCH_SEEN=" "
for p in ${PLATFORMS//,/ }; do
  case "$p" in
    linux/amd64|amd64) a="amd64" ;;
    linux/arm64|linux/arm64/v8|arm64) a="arm64" ;;
    *) die "不支持的平台：$p（仅支持 linux/amd64、linux/arm64）" ;;
  esac
  case "$ARCH_SEEN" in
    *" $a "*) continue ;;
  esac
  ARCH_SEEN="${ARCH_SEEN}${a} "
  ARCHES+=("$a")
done
[ ${#ARCHES[@]} -gt 0 ] || die "未解析到有效平台"
ARCH_LIST="$(IFS=,; echo "${ARCHES[*]}")"

# 依赖 wheels/（Dockerfile 需要），若仓库里没有则从既有离线包目录补一份
if [ ! -d "$ROOT/wheels" ]; then
  SRC_WHEELS="$ROOT/dist/lmonitorserver-${VERSION}-offline/wheels"
  [ -d "$SRC_WHEELS" ] || die "缺少 wheels/ 目录（可从 dist/lmonitorserver-${VERSION}-offline/wheels 复制，或从离线包解压）"
  info "从 $SRC_WHEELS 补充 wheels/"
  cp -a "$SRC_WHEELS" "$ROOT/wheels"
fi

IMG_DIR="$ROOT/dist/docker/images"
mkdir -p "$IMG_DIR"

# ---------------------------------------------------------------- 1) 构建并导出镜像
if [ "$SKIP_BUILD" = 0 ]; then
  command -v docker >/dev/null 2>&1 || die "未找到 docker，本脚本需在带 Docker 的构建机上执行"
  docker info >/dev/null 2>&1 || die "Docker 守护进程未运行或当前用户无权限"

  USE_BUILDX=0
  docker buildx version >/dev/null 2>&1 && USE_BUILDX=1

  for a in "${ARCHES[@]}"; do
    p="linux/$a"
    info "构建镜像 $IMAGE（$p）..."
    if [ "$USE_BUILDX" = 1 ]; then
      docker buildx build --platform "$p" -t "$IMAGE" --load -f "$ROOT/Dockerfile" "$ROOT" \
        || die "镜像构建失败（$p）。若为跨架构构建，请确认已安装 QEMU binfmt 或在原生架构机器上构建"
    else
      DOCKER_BUILDKIT=1 docker build --platform "$p" -t "$IMAGE" -f "$ROOT/Dockerfile" "$ROOT" \
        || die "镜像构建失败（$p）"
    fi
    TAR_GZ="$IMG_DIR/lmonitorserver-${VERSION}-linux-${a}.tar.gz"
    info "导出离线镜像：$TAR_GZ"
    docker save "$IMAGE" | gzip -9 > "$TAR_GZ"
    ( cd "$IMG_DIR" && shasum -a 256 "lmonitorserver-${VERSION}-linux-${a}.tar.gz" > "lmonitorserver-${VERSION}-linux-${a}.tar.gz.sha256" 2>/dev/null \
      || sha256sum "lmonitorserver-${VERSION}-linux-${a}.tar.gz" > "lmonitorserver-${VERSION}-linux-${a}.tar.gz.sha256" )
  done
else
  info "跳过构建（--skip-build），复用 $IMG_DIR 下已有镜像 tar"
  for a in "${ARCHES[@]}"; do
    [ -f "$IMG_DIR/lmonitorserver-${VERSION}-linux-${a}.tar.gz" ] || die "缺少已有镜像包：$IMG_DIR/lmonitorserver-${VERSION}-linux-${a}.tar.gz"
  done
fi

if [ "$SKIP_PACKAGE" = 1 ]; then
  info "跳过交付包组装（--skip-package），产物：$IMG_DIR"
  exit 0
fi

# ---------------------------------------------------------------- 2) 组装离线交付目录
PKG_NAME="lmonitorserver-${VERSION}-docker-offline"
PKG="$ROOT/dist/$PKG_NAME"
info "组装离线交付目录：$PKG"
rm -rf "$PKG"
mkdir -p "$PKG/docker" "$PKG/packaging/tools" "$PKG/images"

cp -a "$ROOT/docker/install.sh" "$PKG/install.sh"
cp -a "$ROOT/docker/README.md" "$PKG/README.md"
cp -a "$ROOT/docker-compose.yml" "$ROOT/Dockerfile" "$ROOT/.dockerignore" "$ROOT/.env.example" "$PKG/"
cp -a "$ROOT/docker/entrypoint.sh" "$PKG/docker/entrypoint.sh"
cp -a "$ROOT/app" "$PKG/app"
cp -a "$ROOT/probes" "$PKG/probes"
cp -a "$ROOT/wheels" "$PKG/wheels"
cp -a "$ROOT/packaging/requirements.txt" "$PKG/packaging/requirements.txt"
cp -a "$ROOT/packaging/tools/gen_cert.py" "$PKG/packaging/tools/gen_cert.py"
echo "$VERSION" > "$PKG/VERSION"
[ -f "$ROOT/packaging/VERSION_DATE" ] && cp -a "$ROOT/packaging/VERSION_DATE" "$PKG/VERSION_DATE"

# 清理缓存与系统垃圾文件
find "$PKG" \( -name '__pycache__' -o -name '.DS_Store' \) -prune -exec rm -rf {} + 2>/dev/null || true

for a in "${ARCHES[@]}"; do
  cp -a "$IMG_DIR/lmonitorserver-${VERSION}-linux-${a}.tar.gz" "$PKG/images/"
done

( cd "$PKG/images" && { shasum -a 256 ./*.tar.gz > sha256sums.txt 2>/dev/null || sha256sum ./*.tar.gz > sha256sums.txt; } )

# ---------------------------------------------------------------- 3) 打包交付包
TAR_OUT="$ROOT/dist/${PKG_NAME}.tar.gz"
info "打包交付物：$TAR_OUT"
COPYFILE_DISABLE=1 tar -C "$ROOT/dist" --exclude='.DS_Store' --exclude='._*' -czf "$TAR_OUT" "$PKG_NAME"
( cd "$ROOT/dist" && { shasum -a 256 "${PKG_NAME}.tar.gz" > "${PKG_NAME}.tar.gz.sha256" 2>/dev/null \
  || sha256sum "${PKG_NAME}.tar.gz" > "${PKG_NAME}.tar.gz.sha256"; } )

INFO_SUMMARY="$(cat <<EOF
================================================================
LMonitorServer Docker 离线交付物已生成
================================================================
镜像包      : $IMG_DIR/lmonitorserver-${VERSION}-linux-{${ARCH_LIST}}.tar.gz
交付目录    : $PKG
交付压缩包  : $TAR_OUT
目标机用法  :
  tar xzf ${PKG_NAME}.tar.gz && cd ${PKG_NAME}
  sudo bash install.sh --ip <目标机对外IP>
================================================================
EOF
)"
info "$INFO_SUMMARY"
