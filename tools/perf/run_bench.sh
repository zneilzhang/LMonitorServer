#!/usr/bin/env bash
# 双实例启动 + 基准执行 + 停止（同一脚本保证优化前后环境一致）
# 用法：bash tools/perf/run_bench.sh /tmp/perf/run-base base /tmp/perf/before.json
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC="${SRC:-$ROOT}"     # 被测代码目录（A/B 时指向 final2 工作树），工具脚本始终用 ROOT 下的
VENDOR="${VENDOR:-$ROOT/vendor}"
RUN_DIR="${1:?run dir}"
LABEL="${2:-run}"
OUT="${3:?out json}"
SAMPLES="${SAMPLES:-60}"
PACKAGES="${PACKAGES:-}"

start_instance() {
  local mode="$1" port="$2" dir="$3"
  # `cmd &` 与 `&&` 同行时 $! 是最外层子 shell（kill 它会留下占端口的孤儿进程），
  # 这里改为 env + setsid 直接启动单进程，$! 即服务本身，停止时按进程组回收。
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
  for _ in $(seq 1 100); do
    if curl -fsS "$url/api/health" >/dev/null 2>&1; then return 0; fi
    sleep 0.2
  done
  echo "health check failed: $name" >&2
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
wait_health http://127.0.0.1:8400 internal
wait_health http://127.0.0.1:8401 external

# 等首个每日备份跑完（BACKUP_START_DELAY_S=60），避免备份 I/O 干扰采样；两次运行同一条件
for _ in $(seq 1 150); do
  ls "$RUN_DIR/int/backup"/lmonitorserver-*.db >/dev/null 2>&1 && break
  sleep 1
done
sleep 2

ARGS=(--int http://127.0.0.1:8400 --ext http://127.0.0.1:8401 --samples "$SAMPLES"
      --out "$OUT" --label "$LABEL")
if [ -n "$PACKAGES" ]; then ARGS+=(--packages "$PACKAGES"); fi
python3 "$ROOT/tools/perf/bench.py" "${ARGS[@]}"
