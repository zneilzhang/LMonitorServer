#!/usr/bin/env bash
#
# LMonitorServer macOS 探针安装脚本（launchd LaunchDaemon 常驻）
#
# 用法（与服务端页面上生成的安装命令一致）：
#   sudo bash install.sh --server https://192.0.2.10 --key <PROBE_KEY>
#
# 动作（幂等，可重复执行）：
#   1. 停掉旧守护进程：launchctl bootout system/com.lmonitorserver.probe（失败忽略）
#   2. 探针安装到 /usr/local/bin/lmonitorserver-probe/lmonitorserver-probe.py
#      - 优先使用脚本同目录的 lmonitorserver-probe.py（离线安装）
#      - 否则从 ${SERVER}/install/probe-macos.py 下载（curl -fsSk，自签证书必须 -k）
#   3. 写 /etc/lmonitorserver-probe.conf（chmod 600，root:wheel）
#   4. 生成 /Library/LaunchDaemons/com.lmonitorserver.probe.plist
#      （Label=com.lmonitorserver.probe，ProgramArguments=/usr/bin/python3 + 探针脚本，
#        RunAtLoad=true，KeepAlive=true，StandardOut/ErrorPath=/var/log/lmonitorserver-probe.log）
#   5. launchctl bootstrap system <plist>（旧版 macOS 退回 launchctl load -w）
#
# 自检（语法检查，无需 root）：
#   bash -n install.sh
#   bash install.sh --help
#
set -euo pipefail

LABEL="com.lmonitorserver.probe"
INSTALL_DIR="/usr/local/bin/lmonitorserver-probe"
PROBE_FILE="lmonitorserver-probe.py"
CONF_FILE="/etc/lmonitorserver-probe.conf"
PLIST_FILE="/Library/LaunchDaemons/${LABEL}.plist"
LOG_FILE="/var/log/lmonitorserver-probe.log"
PROBE_URL_PATH="/install/probe-macos.py"
# 守护进程固定用系统自带的 Python 3（随 Command Line Tools 安装，与任何 venv 无关）
PYTHON_BIN="/usr/bin/python3"

SERVER=""
KEY=""
TMP_PY=""

usage() {
  cat <<'EOF'
用法: sudo bash install.sh --server <URL> --key <PROBE_KEY>

参数:
  --server    LMonitorServer 服务端地址，如 https://192.0.2.10（必填）
  --key       探针密钥，服务器新增/轮换时仅展示一次（必填）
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
      # v2.0：从 0600 文件读取密钥，避免密钥出现在命令行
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

# launchd 的 LaunchDaemon 必须由 root 安装与加载
if [ "$(id -u)" -ne 0 ]; then
  die "请以 root 运行: sudo bash $0 --server <URL> --key <KEY>"
fi

# ---------------------------------------------------------------- python3 探测
if [ ! -x "$PYTHON_BIN" ]; then
  die "未找到 $PYTHON_BIN，请先安装命令行工具: xcode-select --install"
fi
info "使用 Python: $PYTHON_BIN ($("$PYTHON_BIN" -V 2>&1))"

# ---------------------------------------------------------------- 幂等：先停旧守护进程
launchctl bootout system/"$LABEL" >/dev/null 2>&1 || true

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
  else
    rm -f "$TMP_PY"
    die "未找到 curl，无法下载探针（macOS 自带 /usr/bin/curl）"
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
chown root:wheel "$INSTALL_DIR" "$INSTALL_DIR/$PROBE_FILE"
info "探针已安装: $INSTALL_DIR/$PROBE_FILE"

# ---------------------------------------------------------------- 写配置（600 root:wheel）
OLD_UMASK="$(umask)"
umask 077
cat > "$CONF_FILE" <<EOF
# LMonitorServer 探针配置（由 install.sh 生成，可手工修改后重启守护进程生效）
SERVER='${SERVER}'
KEY='${KEY}'
INTERVAL='5'
EOF
umask "$OLD_UMASK"
chown root:wheel "$CONF_FILE"
chmod 600 "$CONF_FILE"
info "配置已写入: $CONF_FILE (600 root:wheel)"

# ---------------------------------------------------------------- launchd plist
cat > "$PLIST_FILE" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${INSTALL_DIR}/${PROBE_FILE}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>LC_ALL</key>
    <string>C</string>
  </dict>
  <key>WorkingDirectory</key>
  <string>/var/tmp</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>5</integer>
  <key>StandardOutPath</key>
  <string>${LOG_FILE}</string>
  <key>StandardErrorPath</key>
  <string>${LOG_FILE}</string>
</dict>
</plist>
EOF
chown root:wheel "$PLIST_FILE"
chmod 644 "$PLIST_FILE"
if command -v plutil >/dev/null 2>&1; then
  plutil -lint "$PLIST_FILE" >/dev/null || die "plist 校验失败: $PLIST_FILE"
fi
info "守护进程配置已写入: $PLIST_FILE"

# 日志文件先建好，避免 launchd 以非预期权限创建
touch "$LOG_FILE"
chown root:wheel "$LOG_FILE"
chmod 640 "$LOG_FILE"

# ---------------------------------------------------------------- 加载守护进程
if launchctl bootstrap system "$PLIST_FILE" 2>/dev/null; then
  info "已通过 launchctl bootstrap 加载 system/$LABEL"
else
  info "bootstrap 不可用（旧版 macOS？），退回 launchctl load -w"
  launchctl load -w "$PLIST_FILE" || die "守护进程加载失败，请检查 $PLIST_FILE 与 $LOG_FILE"
fi

echo ""
if launchctl print system/"$LABEL" >/dev/null 2>&1; then
  info "安装完成！守护进程 $LABEL 已加载（RunAtLoad=true，KeepAlive=true，退出即自动拉起）"
else
  info "安装完成！plist 已就位，若未运行请执行: sudo launchctl bootstrap system $PLIST_FILE"
fi
echo ""
info "  跟踪日志:  tail -f ${LOG_FILE}"
info "  查看状态:  sudo launchctl print system/${LABEL}"
info "  重启探针:  sudo launchctl kickstart -k system/${LABEL}"
info "  停止探针:  sudo launchctl bootout system/${LABEL}"
info "  卸载:      sudo launchctl bootout system/${LABEL}; rm -f '${PLIST_FILE}' '${CONF_FILE}' '${LOG_FILE}'; rm -rf '${INSTALL_DIR}'"
echo ""
info "提示: 若日志出现 HTTP 401，说明密钥未在服务端登记或已轮换，重新执行本脚本换新 --key 即可。"
