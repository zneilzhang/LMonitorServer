#!/usr/bin/env bash
# 双实例启动 + 110 条验收回归 + 停止
# 用法：bash tools/perf/run_regress.sh /tmp/perf/reg /tmp/perf/regress.md
set -eu
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
VENDOR="${VENDOR:-$ROOT/vendor}"
RUN_DIR="${1:?run dir}"
OUT="${2:?out markdown}"

start_instance() {
  local mode="$1" port="$2" dir="$3"
  # 注意：`cmd &` 与 `&&` 同处一行时 $! 是最外层子 shell，kill 它会留下占端口的孤儿进程，
  # 因此这里用 env + setsid 直接启动单进程（不带 --workers，避免多进程 supervisor），$! 即服务本身。
  ( cd "$ROOT"
    env PYTHONPATH="$VENDOR" \
      LMONITORSERVER_DB="$dir/lmonitorserver.db" \
      LMONITORSERVER_SECRET="$dir/secret.key" \
      LMONITORSERVER_FERRY_DIR="$dir/ferry" \
      LMONITORSERVER_SITE_MODE="$mode" \
      LMONITORSERVER_BACKUP_DIR="$dir/backup" \
      LMONITORSERVER_JOBS_LOG="$dir/logs/jobs.log" \
      LMONITORSERVER_PROBES="$ROOT/probes" \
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
  local url="$1"
  for _ in $(seq 1 150); do
    if curl -fsS "$url/api/health" >/dev/null 2>&1; then return 0; fi
    sleep 0.2
  done
  echo "health check failed: $url" >&2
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
wait_health http://127.0.0.1:8400
wait_health http://127.0.0.1:8401
sleep 2

set +e
python3 "$ROOT/tools/perf/regress.py" --int http://127.0.0.1:8400 --ext http://127.0.0.1:8401 \
  --packages "$RUN_DIR/pkgs" --out "$OUT"
code=$?
set -e
echo "regress exit=$code"
exit $code
