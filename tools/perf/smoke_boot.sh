#!/usr/bin/env bash
# 本地烟雾测试：起一个内网实例（端口 8402），curl 检查内联/缓存头，然后停掉
set -eu
cd /workspace/LMonitorServer-uteq2xc8
DIR=/tmp/perf/smoke
rm -rf "$DIR"; mkdir -p "$DIR"
PYTHONPATH=vendor LMONITORSERVER_DB="$DIR/lmonitorserver.db" \
  LMONITORSERVER_SECRET="$DIR/secret.key" LMONITORSERVER_FERRY_DIR="$DIR/ferry" \
  LMONITORSERVER_SITE_MODE=internal LMONITORSERVER_BACKUP_DIR="$DIR/backup" \
  LMONITORSERVER_JOBS_LOG="$DIR/logs/jobs.log" \
  python3 tools/perf/seed.py --mode internal >/dev/null
env PYTHONPATH=vendor LMONITORSERVER_DB="$DIR/lmonitorserver.db" \
  LMONITORSERVER_SECRET="$DIR/secret.key" LMONITORSERVER_FERRY_DIR="$DIR/ferry" \
  LMONITORSERVER_SITE_MODE=internal LMONITORSERVER_BACKUP_DIR="$DIR/backup" \
  LMONITORSERVER_JOBS_LOG="$DIR/logs/jobs.log" \
  setsid python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8402 --log-level warning \
  > "$DIR/server.log" 2>&1 < /dev/null &
PID=$!
echo "$PID" > "$DIR/server.pid"
trap 'kill -9 "-$PID" 2>/dev/null || kill -9 "$PID" 2>/dev/null || true' EXIT
for _ in $(seq 1 100); do curl -fsS http://127.0.0.1:8402/api/health >/dev/null 2>&1 && break; sleep 0.2; done
curl -fsS -c "$DIR/cookies.txt" -H 'Content-Type: application/json' -H 'Origin: http://127.0.0.1:8402' \
  -d '{"username":"admin","password":"AdminPass123"}' http://127.0.0.1:8402/api/auth/login >/dev/null
echo "=== timing (5x) ==="
for i in 1 2 3 4 5; do
  curl -s -o /dev/null -b "$DIR/cookies.txt" -H 'Accept-Encoding: gzip' \
    -w "ttfb=%{time_starttransfer} total=%{time_total} size=%{size_download}\n" http://127.0.0.1:8402/
done
curl -s -b "$DIR/cookies.txt" -H 'Accept-Encoding: gzip' --output "$DIR/page.html.gz" -D "$DIR/page.headers" http://127.0.0.1:8402/
gunzip -c "$DIR/page.html.gz" > "$DIR/page.html" 2>/dev/null || cp "$DIR/page.html.gz" "$DIR/page.html"
echo "=== page headers ==="; grep -iE "cache-control|etag|content-encoding|vary" "$DIR/page.headers"
echo "=== page checks ==="
grep -c 'window.__BOOT__=' "$DIR/page.html" || true
grep -c 'data-inline="critical"' "$DIR/page.html" || true
grep -c 'rel="stylesheet"' "$DIR/page.html" || true
grep -o 'window.__BOOT__={"live":{"ts":[0-9]*' "$DIR/page.html" | head -1
echo "=== asset headers (versioned) ==="
curl -s -o /dev/null -D - -H 'Accept-Encoding: gzip' 'http://127.0.0.1:8402/assets/dashboard.js?v=20261222a' | grep -iE "HTTP/|cache-control|etag|content-encoding|content-length"
echo "=== asset headers (unversioned) ==="
curl -s -o /dev/null -D - 'http://127.0.0.1:8402/assets/app.css' | grep -iE "HTTP/|cache-control|etag|content-length"
echo "=== 304 check ==="
ETAG=$(curl -s -o /dev/null -D - 'http://127.0.0.1:8402/assets/app.css?v=1' | grep -i etag | tr -d '\r' | cut -d' ' -f2)
curl -s -o /dev/null -w "conditional=%{http_code}\n" -H "If-None-Match: $ETAG" 'http://127.0.0.1:8402/assets/app.css?v=1'
echo "=== traversal ==="
curl -s -o /dev/null -w "traversal=%{http_code}\n" 'http://127.0.0.1:8402/assets/../app/main.py'
curl -s -o /dev/null -w "missing=%{http_code}\n" 'http://127.0.0.1:8402/assets/nope.js'
echo "=== api unchanged ==="
curl -s -b "$DIR/cookies.txt" -o /dev/null -w "live=%{http_code} " http://127.0.0.1:8402/api/live
curl -s -b "$DIR/cookies.txt" -o /dev/null -w "me=%{http_code} " http://127.0.0.1:8402/api/auth/me
curl -s -b "$DIR/cookies.txt" -o /dev/null -w "ext=%{http_code}\n" http://127.0.0.1:8402/api/external/live
curl -s -I -b "$DIR/cookies.txt" http://127.0.0.1:8402/ | grep -iE "content-encoding|etag" | head -3
