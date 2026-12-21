#!/usr/bin/env python3
"""后端性能基准（标准库实现，可对同一环境重复执行）。

用法：
  python3 tools/perf/bench.py --int http://127.0.0.1:8400 --ext http://127.0.0.1:8401 \
      --packages /tmp/perf/run1/pkgs --out /tmp/perf/run1/before.json --samples 60

测量口径：
  - 顺序请求、单连接 keep-alive；记录 TTFB（收到响应头）与 total（读完响应体）；
  - 每项先预热 5 次再采样，P50/P95 为分位数（nearest-rank）；
  - ingest 用 30 台在线服务器的真实密钥，每台 1 次/秒（产品真实上报节奏），
    统计成功率与请求延迟；吞吐受产品限流（60/s/密钥、600/s/IP）约束，如实记录；
  - pack 在外部实例触发 POST /api/ferry/pack 并轮询到完成；import 用预生成的签名包。
"""
import argparse
import http.client
import json
import os
import statistics
import threading
import time
import urllib.parse

ADMIN = ("admin", "AdminPass123")
VIEWER = ("viewer", "ViewerPass123")
ONLINE_SERVERS = 30


def percentile(values, ratio):
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    index = max(0, min(len(ordered) - 1, int(round(ratio * (len(ordered) - 1)))))
    return ordered[index]


class Client:
    def __init__(self, base, timeout=60):
        parsed = urllib.parse.urlparse(base)
        self.host = parsed.hostname
        self.port = parsed.port or 80
        self.base = base.rstrip("/")
        self.timeout = timeout
        self.conn = None
        self.cookie = ""

    def _connect(self):
        if self.conn is None:
            self.conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        return self.conn

    def request(self, method, path, body=None, headers=None, read=True):
        all_headers = {"Connection": "keep-alive"}
        if self.cookie:
            all_headers["Cookie"] = self.cookie
        if headers:
            all_headers.update(headers)
        for attempt in (0, 1):
            conn = self._connect()
            started = time.perf_counter()
            try:
                conn.request(method, path, body=body, headers=all_headers)
                response = conn.getresponse()
                ttfb = (time.perf_counter() - started) * 1000
                payload = response.read() if read else b""
                total = (time.perf_counter() - started) * 1000
                return {"status": response.status, "body": payload, "ttfb": ttfb,
                        "total": total, "headers": dict(response.getheaders())}
            except (http.client.HTTPException, OSError):
                try:
                    conn.close()
                except Exception:
                    pass
                self.conn = None
                if attempt:
                    raise

    def login(self, username, password):
        body = json.dumps({"username": username, "password": password})
        result = self.request("POST", "/api/auth/login", body,
                              {"Content-Type": "application/json"})
        raw = result["headers"].get("set-cookie") or result["headers"].get("Set-Cookie") or ""
        token = ""
        for part in raw.split(";"):
            if part.strip().startswith("lmonitorserver_session="):
                token = part.strip()
        self.cookie = token
        return result["status"], token


def warm_online(client):
    """给 30 台在线服务器各上报一次，保证 /api/live 处于 online、Top5 有数据。

    两台实例、优化前后用同一动作，状态一致；仅影响 last_seen 与最新快照。
    """
    body = json.dumps({
        "hostname": "host-01", "os": "openEuler 24.03 LTS", "kernel": "5.10.0-1",
        "ips": ["10.20.0.1"], "probe_version": "2.1.0", "uptime_seconds": 2592000,
        "cpu": {"percent": 37.5, "cores": 8, "load": [1.2, 1.1, 0.9],
                "model": "Intel(R) Xeon(R) Silver 4310", "vendor": "Intel", "arch": "x86_64"},
        "mem": {"total_kb": 16777216, "used_kb": 8388608},
        "net": {"rx_kbps": 1234.5, "tx_kbps": 234.5},
        "procs": [{"pid": 1000 + i, "name": "python3", "cmd": "/usr/bin/python3", "user": "root",
                   "cpu": 5.5 + i, "mem": 1.2, "state": "S"} for i in range(5)],
        "connections": [{"peer_ip": "10.21.0.%d" % (i + 1), "direction": "out" if i % 2 == 0 else "in",
                         "connections": i + 1, "ports": "443"} for i in range(20)],
    }).encode()
    ok = 0
    for server_id in range(1, ONLINE_SERVERS + 1):
        result = client.request("POST", "/api/ingest", body,
                                {"Content-Type": "application/json",
                                 "X-Probe-Key": "perf-probe-key-%03d" % server_id})
        if result["status"] == 200:
            ok += 1
    return ok


def measure(client, method, path, samples, warmup=5, body=None, headers=None):
    for _ in range(warmup):
        client.request(method, path, body=body, headers=headers)
    ttfb, total, sizes = [], [], []
    statuses = {}
    for _ in range(samples):
        result = client.request(method, path, body=body, headers=headers)
        statuses[result["status"]] = statuses.get(result["status"], 0) + 1
        ttfb.append(result["ttfb"])
        total.append(result["total"])
        sizes.append(len(result["body"]))
    return {
        "path": path,
        "method": method,
        "samples": samples,
        "status": statuses,
        "ttfb_p50": round(percentile(ttfb, 0.50), 3),
        "ttfb_p95": round(percentile(ttfb, 0.95), 3),
        "total_p50": round(percentile(total, 0.50), 3),
        "total_p95": round(percentile(total, 0.95), 3),
        "bytes": int(statistics.mean(sizes)) if sizes else 0,
    }


def ingest_bench(client, samples_seconds=20):
    """30 台在线服务器 × 1 次/秒，跑 samples_seconds 秒，统计成功率与延迟。"""
    now = int(time.time())
    payload = json.dumps({
        "hostname": "host-01", "os": "openEuler 24.03 LTS", "kernel": "5.10.0-1",
        "ips": ["10.20.0.1"], "probe_version": "2.1.0",
        "uptime_seconds": 2592000, "ts": now,
        "cpu": {"percent": 37.5, "cores": 8, "load": [1.2, 1.1, 0.9],
                "model": "Intel(R) Xeon(R) Silver 4310", "vendor": "Intel", "arch": "x86_64"},
        "mem": {"total_kb": 16777216, "used_kb": 8388608},
        "net": {"rx_kbps": 1234.5, "tx_kbps": 234.5},
        "procs": [{"pid": 1000 + i, "name": "python3", "cmd": "/usr/bin/python3", "user": "root",
                   "cpu": 5.5 + i, "mem": 1.2, "state": "S"} for i in range(5)],
        "connections": [{"peer_ip": "10.21.0.%d" % (i + 1), "direction": "out" if i % 2 == 0 else "in",
                         "connections": i + 1, "ports": "443"} for i in range(20)],
    }).encode()
    latencies, statuses = [], {}
    lock = threading.Lock()
    stop_at = time.time() + samples_seconds

    def worker(server_id):
        local = Client(client.base)
        local.cookie = client.cookie
        key = "perf-probe-key-%03d" % server_id
        while time.time() < stop_at:
            started = time.perf_counter()
            try:
                result = local.request("POST", "/api/ingest", payload,
                                       {"Content-Type": "application/json", "X-Probe-Key": key})
                elapsed = (time.perf_counter() - started) * 1000
            except Exception:
                with lock:
                    statuses["error"] = statuses.get("error", 0) + 1
                continue
            with lock:
                statuses[result["status"]] = statuses.get(result["status"], 0) + 1
                if result["status"] == 200:
                    latencies.append(elapsed)
            time.sleep(1.0)
        local.conn and local.conn.close()

    started = time.time()
    threads = [threading.Thread(target=worker, args=(i,), daemon=True)
               for i in range(1, ONLINE_SERVERS + 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    duration = time.time() - started
    ok = statuses.get(200, 0)
    return {
        "path": "POST /api/ingest",
        "samples": len(latencies),
        "status": statuses,
        "duration_s": round(duration, 2),
        "rps": round(ok / duration, 1),
        "latency_p50": round(percentile(latencies, 0.50), 3) if latencies else None,
        "latency_p95": round(percentile(latencies, 0.95), 3) if latencies else None,
        "ttfb_p50": round(percentile(latencies, 0.50), 3) if latencies else None,
        "ttfb_p95": round(percentile(latencies, 0.95), 3) if latencies else None,
        "total_p50": round(percentile(latencies, 0.50), 3) if latencies else None,
        "total_p95": round(percentile(latencies, 0.95), 3) if latencies else None,
    }


def pack_bench(client, rounds=6):
    totals = []
    for _ in range(rounds):
        started = time.perf_counter()
        result = client.request("POST", "/api/ferry/pack", b"{}",
                                {"Content-Type": "application/json"})
        if result["status"] != 200:
            totals.append(None)
            continue
        task_id = json.loads(result["body"])["task_id"]
        deadline = time.time() + 120
        while time.time() < deadline:
            status = client.request("GET", "/api/ferry/pack/status?task_id=" + task_id)
            data = json.loads(status["body"])
            if data.get("status") in ("success", "failed"):
                break
            time.sleep(0.01)
        totals.append((time.perf_counter() - started) * 1000)
    values = [value for value in totals if value is not None]
    return {"path": "POST /api/ferry/pack+status", "samples": len(values),
            "status": {200: len(values)}, "bytes": 0,
            "ttfb_p50": round(percentile(values, 0.50), 3),
            "ttfb_p95": round(percentile(values, 0.95), 3),
            "total_p50": round(percentile(values, 0.50), 3),
            "total_p95": round(percentile(values, 0.95), 3)}


def import_bench(client, packages, rounds=24):
    totals, statuses = [], {}
    for item in packages[:rounds]:
        with open(item["path"], "rb") as fh:
            raw = fh.read()
        started = time.perf_counter()
        result = client.request("POST", "/api/ferry/import?file_name=" + item["file_name"], raw,
                                {"Content-Type": "application/octet-stream"})
        totals.append((time.perf_counter() - started) * 1000)
        statuses[result["status"]] = statuses.get(result["status"], 0) + 1
    return {"path": "POST /api/ferry/import", "samples": len(totals), "status": statuses,
            "bytes": 0,
            "ttfb_p50": round(percentile(totals, 0.50), 3),
            "ttfb_p95": round(percentile(totals, 0.95), 3),
            "total_p50": round(percentile(totals, 0.50), 3),
            "total_p95": round(percentile(totals, 0.95), 3)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--int", default="http://127.0.0.1:8400")
    parser.add_argument("--ext", default="http://127.0.0.1:8401")
    parser.add_argument("--samples", type=int, default=60)
    parser.add_argument("--packages", default="")
    parser.add_argument("--out", required=True)
    parser.add_argument("--label", default="run")
    parser.add_argument("--skip-ingest", action="store_true")
    args = parser.parse_args()

    now = int(time.time())
    internal = Client(args.int)
    external = Client(args.ext)
    results = {"label": args.label, "ts": now, "samples": args.samples, "items": [],
               "notes": {}}

    status, cookie = internal.login(*ADMIN)
    results["notes"]["internal_login"] = status
    results["notes"]["warm_ingest_ok"] = warm_online(internal)

    endpoints = [
        ("page", "GET", "/"),
        ("page", "GET", "/servers"),
        ("page", "GET", "/history"),
        ("page", "GET", "/overview"),
        ("page", "GET", "/ferry/import"),
        ("assets", "GET", "/assets/dashboard.js?v=20261221a"),
        ("api", "GET", "/api/live"),
        ("api", "GET", "/api/live/1"),
        ("api", "GET", "/api/servers?page_size=20"),
        ("api", "GET", "/api/servers?page_size=100"),
        ("api", "GET", "/api/history/1?metric=cpu&from=%d&to=%d" % (now - 86400, now)),
        ("api", "GET", "/api/history/1?metric=mem&from=%d&to=%d" % (now - 86400, now)),
        ("api", "GET", "/api/history/1?metric=cpu&from=%d&to=%d" % (now - 30 * 86400, now)),
        ("api", "GET", "/api/history/1/procs"),
        ("api", "GET", "/api/overview/top-procs"),
        ("api", "GET", "/api/overview/links"),
        ("api", "GET", "/api/external/live"),
        ("api", "GET", "/api/external/servers/srv-1/trend?range=24h"),
        ("api", "GET", "/api/ferry/config"),
        ("api", "GET", "/api/ferry/imports?page_size=20"),
        ("api", "GET", "/api/ferry/packages?limit=20"),
        ("api", "GET", "/api/ops/audit?page_size=20"),
        ("api", "GET", "/api/jobs/status"),
    ]
    for kind, method, path in endpoints:
        item = measure(internal, method, path, args.samples)
        item["kind"] = kind
        results["items"].append(item)
        print("%-8s %-70s p50=%7.2f p95=%7.2f" % (kind, path, item["total_p50"], item["total_p95"]))

    # 冷启动历史查询（缓存未命中的单次耗时，单独 5 次取中位数）
    cold = []
    for index in range(5):
        path = "/api/history/1?metric=cpu&from=%d&to=%d" % (now - 86400 * (index + 1), now - index)
        item = measure(internal, "GET", path, 1, warmup=0)
        cold.append(item["total_p50"])
    results["cold_history_ms"] = round(statistics.median(cold), 3)

    # 外部实例（打包页与包列表）
    status, _ = external.login(*ADMIN)
    results["notes"]["external_login"] = status
    for kind, method, path in (("page", "GET", "/ferry/pack"),
                               ("api", "GET", "/api/ferry/config"),
                               ("api", "GET", "/api/ferry/packages?limit=20")):
        item = measure(external, method, path, args.samples)
        item["kind"] = kind
        results["items"].append(item)
        print("%-8s %-70s p50=%7.2f p95=%7.2f" % (kind, path, item["total_p50"], item["total_p95"]))

    if not args.skip_ingest:
        ingest = ingest_bench(internal)
        results["ingest"] = ingest
        print("ingest rps=%s p50=%s p95=%s status=%s" % (
            ingest["rps"], ingest["latency_p50"], ingest["latency_p95"], ingest["status"]))

    if args.packages:
        with open(os.path.join(os.path.dirname(args.packages.rstrip("/")), "manifest.json"),
                  encoding="utf-8") as fh:
            manifest = json.load(fh)
        pack = pack_bench(external)
        results["pack"] = pack
        print("pack p50=%.2f p95=%.2f" % (pack["total_p50"], pack["total_p95"]))
        imp = import_bench(internal, manifest["packages"])
        results["import"] = imp
        print("import p50=%.2f p95=%.2f status=%s" % (
            imp["total_p50"], imp["total_p95"], imp["status"]))

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2)
    print("written", args.out)


if __name__ == "__main__":
    main()
