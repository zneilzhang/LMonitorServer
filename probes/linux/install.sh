#!/usr/bin/env bash
#
# LMonitorServer Linux 探针安装脚本（OpenEuler / Ubuntu 通用）
#
# 用法（与服务端页面上生成的安装命令一致）：
#   sudo bash install.sh --server https://192.0.2.10 --key <PROBE_KEY>
#
# 动作（幂等，可重复执行）：
#   1. 停止旧的 lmonitorserver-probe 服务（若在运行）
#   2. 探针安装到 /opt/lmonitorserver-probe/lmonitorserver-probe.py
#      - 优先使用脚本同目录的 lmonitorserver-probe.py（离线安装）
#      - 否则从 ${SERVER}/install/probe-linux.py 下载（curl -fsSk，自签证书必须 -k）
#   3. 写 /etc/lmonitorserver-probe.conf（chmod 600，root:root）
#   4. 生成 /etc/systemd/system/lmonitorserver-probe.service（Type=simple，Restart=always，RestartSec=5）
#   5. systemctl daemon-reload && enable && start
#
# 自检（语法检查，无需 root）：
#   bash -n install.sh
#   bash install.sh --help
#
set -euo pipefail

SERVICE_NAME="lmonitorserver-probe"
INSTALL_DIR="/opt/lmonitorserver-probe"
PROBE_FILE="lmonitorserver-probe.py"
CONF_FILE="/etc/lmonitorserver-probe.conf"
UNIT_FILE="/etc/systemd/system/lmonitorserver-probe.service"
PROBE_URL_PATH="/install/probe-linux.py"

SERVER=""
KEY=""
PYTHON_BIN=""
TMP_PY=""

usage() {
  cat <<'EOF'
用法: sudo bash install.sh --server <URL> --key <PROBE_KEY>
      sudo bash install.sh --server <URL> --key-file <KEY_FILE>   # 密钥不出现在命令行

参数:
  --server    LMonitorServer 服务端地址，如 https://192.0.2.10（必填）
  --key       探针密钥，服务器新增/轮换时仅展示一次（必填，二选一）
  --key-file  含探针密钥的文件（权限 0600，供远程下发使用，二选一）
  -h, --help  显示本帮助
EOF
}

die()  { echo "[lmonitorserver-install] 错误: $*" >&2; exit 1; }
info() { echo "[lmonitorserver-install] $*"; }

# ---------------------------------------------------------------- 参数解析
while [ $# -gt 0 ]; do
  case "$1" in
    --server)
      [ $# -ge 2 ] || die "--server 需要一个值"
      SERVER="${2%/}"
      shift 2
      ;;
    --key)
      [ $# -ge 2 ] || die "--key 需要一个值"
      KEY="$2"
      shift 2
      ;;
    --key-file)
      # v2.0：从 0600 文件读取密钥，避免密钥出现在命令行（远程下发必须走这种方式）
      [ $# -ge 2 ] || die "--key-file 需要一个值"
      [ -r "$2" ] || die "无法读取 --key-file 指定的文件: $2"
      KEY="$(tr -d '\r\n' < "$2")"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      die "未知参数: $1（用 -h 查看帮助）"
      ;;
  esac
done

[ -n "$SERVER" ] || { usage >&2; die "缺少 --server 参数"; }
[ -n "$KEY" ] || die "缺少 --key 或 --key-file 参数"
case "$SERVER" in
  http://*|https://*) : ;;
  *) die "--server 必须以 http:// 或 https:// 开头" ;;
esac
case "$KEY" in
  *[!A-Za-z0-9._:-]*) die "--key 含非法字符（仅允许字母数字与 . _ : -）" ;;
  "") die "--key 不能为空" ;;
esac

[ "$(id -u)" -eq 0 ] || die "请以 root 运行: sudo bash $0 --server <URL> --key <KEY>"

# ---------------------------------------------------------------- python3 探测
for candidate in /usr/bin/python3 /usr/local/bin/python3; do
  if [ -x "$candidate" ]; then
    PYTHON_BIN="$candidate"
    break
  fi
done
if [ -z "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v python3 2>/dev/null || true)"
fi
[ -n "$PYTHON_BIN" ] || die "未找到 python3，请先安装（openEuler: yum install python3 / Ubuntu: apt install python3）"
info "使用 Python: $PYTHON_BIN"

# ---------------------------------------------------------------- 幂等：先停旧服务
if command -v systemctl >/dev/null 2>&1; then
  systemctl stop "$SERVICE_NAME" >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------- 获取探针文件
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SRC=""
if [ -f "$SCRIPT_DIR/$PROBE_FILE" ]; then
  SRC="$SCRIPT_DIR/$PROBE_FILE"
  info "使用本地探针文件: $SRC"
else
  info "下载探针: curl -fsSk ${SERVER}${PROBE_URL_PATH}"
  TMP_PY="$(mktemp /tmp/lmonitorserver-probe.XXXXXX)"
  if command -v curl >/dev/null 2>&1; then
    curl -fsSk "${SERVER}${PROBE_URL_PATH}" -o "$TMP_PY" \
      || { rm -f "$TMP_PY"; die "探针下载失败，请检查网络与服务端地址（自签证书需 -k，已带）"; }
  elif command -v wget >/dev/null 2>&1; then
    wget --no-check-certificate -q -O "$TMP_PY" "${SERVER}${PROBE_URL_PATH}" \
      || { rm -f "$TMP_PY"; die "探针下载失败，请检查网络与服务端地址"; }
  else
    rm -f "$TMP_PY"
    die "未找到 curl 或 wget，无法下载探针"
  fi
  SRC="$TMP_PY"
fi

# 完整性校验：必须是语法合法的 Python 且为 LMonitorServer 探针
"$PYTHON_BIN" -c "import sys; compile(open(sys.argv[1], 'rb').read(), sys.argv[1], 'exec')" "$SRC" \
  || { [ -n "$TMP_PY" ] && rm -f "$TMP_PY"; die "探针文件不是合法的 Python 代码"; }
grep -q "api/ingest" "$SRC" \
  || { [ -n "$TMP_PY" ] && rm -f "$TMP_PY"; die "文件校验失败：不是 LMonitorServer 探针（缺少 /api/ingest 标记）"; }

# ---------------------------------------------------------------- 安装文件
mkdir -p "$INSTALL_DIR"
install -m 0755 "$SRC" "$INSTALL_DIR/$PROBE_FILE"
if [ -n "$TMP_PY" ]; then
  rm -f "$TMP_PY"
fi
info "探针已安装: $INSTALL_DIR/$PROBE_FILE"

# ---------------------------------------------------------------- 写配置（600 root:root）
OLD_UMASK="$(umask)"
umask 077
cat > "$CONF_FILE" <<EOF
# LMonitorServer 探针配置（由 install.sh 生成，可手工修改后重启服务生效）
SERVER='${SERVER}'
KEY='${KEY}'
INTERVAL='5'
EOF
umask "$OLD_UMASK"
chown root:root "$CONF_FILE"
chmod 600 "$CONF_FILE"
info "配置已写入: $CONF_FILE (600 root:root)"

# ---------------------------------------------------------------- systemd 单元
cat > "$UNIT_FILE" <<EOF
[Unit]
Description=LMonitorServer metrics probe (collect and push every 5s)
Documentation=${SERVER}
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=${PYTHON_BIN} ${INSTALL_DIR}/${PROBE_FILE}
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectHome=true
ProtectSystem=full

[Install]
WantedBy=multi-user.target
EOF
info "服务单元已写入: $UNIT_FILE"

# ---------------------------------------------------------------- 启动服务
if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload
  systemctl enable "$SERVICE_NAME" >/dev/null
  systemctl start "$SERVICE_NAME"
  echo ""
  info "安装完成！服务 lmonitorserver-probe 已 enable + start（开机自启，异常退出 5 秒后自动拉起）"
  echo ""
  info "  查看状态:  systemctl status lmonitorserver-probe"
  info "  跟踪日志:  journalctl -u lmonitorserver-probe -f"
  info "  停止服务:  systemctl stop lmonitorserver-probe"
  info "  卸载:      systemctl disable --now lmonitorserver-probe && rm -f '$UNIT_FILE' '$CONF_FILE' && rm -rf '$INSTALL_DIR'"
  echo ""
  info "提示: 若日志出现 HTTP 401，说明密钥未在服务端登记或已轮换，重新执行本脚本换新 --key 即可。"
else
  info "未检测到 systemd（容器/WSL 环境？），跳过服务注册，可手动前台运行："
  info "  ${PYTHON_BIN} ${INSTALL_DIR}/${PROBE_FILE}"
fi
