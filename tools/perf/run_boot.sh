#!/usr/bin/env bash
# 首屏加载基准：从同一种子模板复制双实例库 -> 启动双实例 -> 无头 Chrome 采样 -> 停止
# 用法：bash tools/perf/run_boot.sh <repo-root> <run-dir> <label> <out.json> [throttle] [samples] [shot.png]
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC="${1:?repo root}"
RUN_DIR="${2:?run dir}"
LABEL="${3:-run}"
OUT="${4:?out json}"
THROTTLE="${5:-rtt40}"
SAMPLES="${6:-15}"
SHOT="${7:-}"
VENDOR="${VENDOR:-$ROOT/vendor}"

start_instance() {
  local mode="$1" port="$2" dir="$3"
  # 注意：`cmd &` 若与 `&&` 同处一行，$! 会是包住整条列表的子 shell；
  # 这里用 setenv + setsid 直接启动，$! 即 uvicorn 自身，停止时按进程组回收。
  ( cd "$SRC"
    env PYTHONPATH="$VENDOR" \
      LMONITORSERVER_DB="$dir/lmonitorserver.db" \
      LMONITORSERVER_SECRET="$dir/secret.key" \
      LMONITORSERVER_FERRY_DIR="$dir/ferry" \
      LMONITORSERVER_SITE_MODE="$mode" \
      LMONITORSERVER_BACKUP_DIR="$dir/backup" \
      LMONITORSERVER_JOBS_LOG="$dir/logs/jobs.log" \
      LMONITORSERVER_PROBES="$SRC/probes" \
      setsid python3 -m uvicorn app.main:app --host 127.0.0.1 --port "$port" \
        --log-level warning > "$dir/server.log" 2>&1 < /dev/null &
    echo $! > "$dir/server.pid" )
  sleep 0.8
  if ! kill -0 "$(cat "$dir/server.pid")" 2>/dev/null; then
    echo "instance failed to start: $dir" >&2
    tail -5 "$dir/server.log" >&2 || true
    return 1
  fi
}

wait_health() {
  local url="$1" name="$2"
  for _ in $(seq 1 150); do
    if curl -fsS "$url/api/health" >/dev/null 2>&1; then return 0; fi
    sleep 0.2
  done
  echo "health check failed: $name" >&2
  tail -20 "$RUN_DIR/$name/server.log" >&2 || true
  return 1
}

stop_instance() {
  local dir="$1" port="$2"
  if [ -f "$dir/server.pid" ]; then
    local pid
    pid="$(cat "$dir/server.pid")"
    kill -TERM "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 80); do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.1
    done
    kill -9 "-$pid" 2>/dev/null || kill -9 "$pid" 2>/dev/null || true
    rm -f "$dir/server.pid"
  fi
  # 等端口真正释放，避免下一个实例绑不上而误测旧进程（历史踩坑）
  for _ in $(seq 1 60); do
    if ! curl -fsS -m 1 "http://127.0.0.1:$port/api/health" >/dev/null 2>&1; then return 0; fi
    sleep 0.2
  done
  echo "port $port still busy after stop" >&2
  return 1
}

mkdir -p "$RUN_DIR/int" "$RUN_DIR/ext"
start_instance internal 8400 "$RUN_DIR/int"
start_instance external 8401 "$RUN_DIR/ext"
trap 'stop_instance "$RUN_DIR/int" 8400; stop_instance "$RUN_DIR/ext" 8401' EXIT
wait_health http://127.0.0.1:8400 int
wait_health http://127.0.0.1:8401 ext

# 等首个每日备份跑完，避免备份 I/O 干扰采样（两次运行同一条件）；--quick 用于截图对齐
if [ "${QUICK:-0}" != "1" ]; then
  for _ in $(seq 1 150); do
    ls "$RUN_DIR/int/backup"/lmonitorserver-*.db >/dev/null 2>&1 && break
    sleep 1
  done
  sleep 2
fi

ARGS=(--url "${URL_OVERRIDE:-http://127.0.0.1:8400/}" --base http://127.0.0.1:8400/
      --samples "$SAMPLES" --throttle "$THROTTLE" --out "$OUT" --label "$LABEL")
if [ -n "${WAITCARD:-}" ]; then ARGS+=(--waitcard "$WAITCARD"); fi
if [ -n "$SHOT" ]; then ARGS+=(--shot "$SHOT"); fi
node "$ROOT/tools/perf/boot_bench.js" "${ARGS[@]}"
