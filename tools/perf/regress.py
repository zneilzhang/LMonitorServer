#!/usr/bin/env python3
"""双实例验收回归（110 条用例）。

对应 docs/acceptance.md 的可自动校验项，覆盖：认证会话与 CSRF、安全响应头、
服务器 CRUD 与密钥/凭据、上报契约与限流、实时与历史（raw+agg+procs）、总览
（Top5/正反链）、外网快照、摆渡（配置/打包/导入/公钥/审计）、运维（RDP/SSH/
探针管理）、错误日志/后台任务/页面。

用法：
  python3 tools/perf/regress.py --int http://127.0.0.1:8400 --ext http://127.0.0.1:8401 \
      --packages /tmp/perf/run/pkgs --out /tmp/perf/regress.md

退出码 0 表示 110 条全通过；任何一条失败返回 1，并在表格中给出备注。
"""
import argparse
import http.client
import io
import json
import os
import sys
import tarfile
import time
import urllib.parse

ADMIN = ("admin", "AdminPass123")
VIEWER = ("viewer", "ViewerPass123")
ONLINE = 30


class Api:
    def __init__(self, base):
        parsed = urllib.parse.urlparse(base)
        self.base = base.rstrip("/")
        self.host = parsed.hostname
        self.port = parsed.port or 80
        self.conn = None
        self.cookie = ""

    def request(self, method, path, body=None, headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
            headers = {"Content-Type": "application/json", **(headers or {})}
        h = {"Connection": "keep-alive"}
        if self.cookie:
            h["Cookie"] = self.cookie
        h.update(headers or {})
        if self.conn is None:
            self.conn = http.client.HTTPConnection(self.host, self.port, timeout=60)
        self.conn.request(method, path, body=body, headers=h)
        response = self.conn.getresponse()
        raw = response.read()
        head = {k.lower(): v for k, v in response.getheaders()}
        parsed = None
        if "json" in (head.get("content-type") or ""):
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
        return response.status, parsed, head, raw

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None, headers=None):
        return self.request("POST", path, body, headers)

    def put(self, path, body=None):
        return self.request("PUT", path, body)

    def delete(self, path):
        return self.request("DELETE", path)

    def login(self, username, password):
        status, _, head, _ = self.post("/api/auth/login",
                                       {"username": username, "password": password})
        raw = head.get("set-cookie") or ""
        self.cookie = raw.split(";")[0] if "lmonitorserver_session=" in raw else ""
        return status


CHECKS = []


def case(area, name):
    def wrap(fn):
        CHECKS.append((area, name, fn))
        return fn
    return wrap


def ok_response(result, status=200):
    return result[0] == status


def build(args):
    internal = Api(args.int)
    external = Api(args.ext)
    viewer = Api(args.int)
    state = {"packages": []}
    if args.packages:
        manifest = os.path.join(os.path.dirname(args.packages.rstrip("/")), "manifest.json")
        if os.path.isfile(manifest):
            with open(manifest, encoding="utf-8") as fh:
                state["packages"] = json.load(fh)["packages"]
    now = int(time.time())

    def warm_online():
        """给 30 台种子服务器各上报一次，保证在线/离线状态与真实运行一致。"""
        payload = {
            "hostname": "reg-host", "os": "Ubuntu 24.04", "kernel": "6.8.0",
            "ips": ["10.20.0.1"], "probe_version": "2.1.0", "uptime_seconds": 3600,
            "cpu": {"percent": 12.5, "cores": 4, "load": [0.5, 0.4, 0.3],
                    "model": "Xeon", "vendor": "Intel", "arch": "x86_64"},
            "mem": {"total_kb": 8000000, "used_kb": 4000000},
            "net": {"rx_kbps": 12.5, "tx_kbps": 6.5},
            "procs": [{"pid": 100 + i, "name": "p%d" % i, "cmd": "/bin/p%d" % i,
                       "user": "root", "cpu": 1.0 + i, "mem": 0.5, "state": "S"}
                      for i in range(5)],
            "connections": [{"peer_ip": "10.21.0.%d" % (i + 1), "direction": "out",
                             "connections": i + 1, "ports": "443"} for i in range(6)],
        }
        for server_id in range(1, ONLINE + 1):
            Api(args.int).post("/api/ingest", payload,
                               {"X-Probe-Key": "perf-probe-key-%03d" % server_id})

    warm_online()

    # ================= 认证与会话（14） =================
    @case("认证", "未登录访问 API 返回 401")
    def auth_01():
        return Api(args.int).get("/api/auth/me")[0] == 401

    @case("认证", "错误密码登录被拒")
    def auth_02():
        return Api(args.int).login("admin", "wrong-password") == 401

    @case("认证", "管理员登录并返回自身信息")
    def auth_03():
        if internal.login(*ADMIN) != 200 or not internal.cookie:
            return False
        status, data, _, _ = internal.get("/api/auth/me")
        return status == 200 and data.get("username") == "admin" and data.get("role") == "admin"

    @case("认证", "只读账号登录且角色为 viewer")
    def auth_04():
        if viewer.login(*VIEWER) != 200:
            return False
        status, data, _, _ = viewer.get("/api/auth/me")
        return status == 200 and data.get("role") == "viewer"

    @case("认证", "页面未登录跳转 /login，登录页公开")
    def auth_05():
        anon = Api(args.int)
        dashboard = anon.get("/")
        help_page = anon.get("/help")
        return (dashboard[0] in (302, 303) and "/login" in (dashboard[2].get("location") or "")
                and help_page[0] in (302, 303) and anon.get("/login")[0] == 200)

    @case("认证", "健康检查/静态资源免登录")
    def auth_06():
        anon = Api(args.int)
        return anon.get("/api/health")[0] == 200 and anon.get("/assets/dashboard.js")[0] == 200

    @case("认证", "跨站 Origin 写操作被 403 拒绝")
    def auth_07():
        return internal.post("/api/servers",
                             {"name": "csrf", "ip": "10.9.9.9", "type": "ubuntu"},
                             {"Origin": "http://evil.example"})[0] == 403

    @case("认证", "同源 Origin 写操作放行")
    def auth_08():
        return internal.post("/api/servers",
                             {"name": "same-origin", "ip": "10.9.9.8", "type": "ubuntu"},
                             {"Origin": args.int})[0] == 200

    @case("认证", "退出登录并使旧会话失效")
    def auth_09():
        c = Api(args.int)
        c.login(*VIEWER)
        token = c.cookie
        if c.post("/api/auth/logout")[0] != 200:
            return False
        c.cookie = token
        return c.get("/api/auth/me")[0] == 401

    @case("认证", "修改密码校验旧密码")
    def auth_10():
        return viewer.post("/api/auth/password",
                           {"old_password": "nope", "new_password": "ViewerPass1234"})[0] == 400

    @case("认证", "只读账号写操作 403")
    def auth_11():
        create = viewer.post("/api/servers",
                             {"name": "v", "ip": "10.9.9.7", "type": "ubuntu"})
        delete = viewer.delete("/api/servers/41")
        return create[0] == 403 and delete[0] == 403

    @case("认证", "只读账号可读实时数据")
    def auth_12():
        return viewer.get("/api/live")[0] == 200

    @case("认证", "API 响应 Cache-Control=no-store")
    def auth_13():
        _, _, head, _ = internal.get("/api/live")
        return "no-store" in (head.get("cache-control") or "")

    @case("认证", "未知路由 404")
    def auth_14():
        return internal.get("/api/nope")[0] == 404

    # ================= 安全响应头与脱敏（5） =================
    @case("安全", "CSP / nosniff / Referrer-Policy / Frame 选项齐全")
    def sec_01():
        _, _, head, _ = internal.get("/")
        return ("script-src 'self'" in (head.get("content-security-policy") or "")
                and head.get("x-content-type-options") == "nosniff"
                and bool(head.get("referrer-policy"))
                and (head.get("x-frame-options") or "").upper() in ("DENY", "SAMEORIGIN"))

    @case("安全", "实时/列表响应不泄露 key_hash")
    def sec_02():
        live = internal.get("/api/live")[3]
        servers = internal.get("/api/servers?page_size=100")[3]
        return b"key_hash" not in live and b"key_hash" not in servers

    @case("安全", "上报无密钥/错密钥一律 401")
    def sec_03():
        anon = Api(args.int)
        payload = {"hostname": "x"}
        return (anon.post("/api/ingest", payload)[0] == 401
                and anon.post("/api/ingest", payload, {"X-Probe-Key": "x" * 40})[0] == 401)

    @case("安全", "页面带弱 ETag，条件请求返回 304")
    def sec_04():
        status, _, head, _ = internal.get("/")
        etag = head.get("etag")
        if status != 200 or not etag:
            return False
        status2, _, _, body = internal.request("GET", "/", headers={"If-None-Match": etag})
        return status2 == 304 and body == b""

    @case("安全", "API 响应按 Accept-Encoding 压缩")
    def sec_05():
        status, _, head, _ = internal.request("GET", "/api/live",
                                              headers={"Accept-Encoding": "gzip"})
        return status == 200 and head.get("content-encoding") == "gzip"

    # ================= 服务器 CRUD（14） =================
    @case("服务器", "创建服务器返回一次性密钥")
    def srv_01():
        status, data, _, _ = internal.post(
            "/api/servers", {"name": "reg-node", "ip": "10.99.0.1", "type": "ubuntu",
                             "description": "回归", "probe_port": 443, "roles": ["web"]})
        state["server_id"] = (data or {}).get("server", {}).get("id")
        state["server_key"] = (data or {}).get("key")
        return status == 200 and bool(state["server_key"]) and data["server"]["status"] != "deleted"

    @case("服务器", "重复 IP 创建 409")
    def srv_02():
        return internal.post("/api/servers",
                             {"name": "dup", "ip": "10.99.0.1", "type": "ubuntu"})[0] == 409

    @case("服务器", "非法 IP/类型/空名称均 400")
    def srv_03():
        bad_ip = internal.post("/api/servers",
                               {"name": "b", "ip": "999.1.1.1", "type": "ubuntu"})
        bad_type = internal.post("/api/servers",
                                 {"name": "b", "ip": "10.99.0.2", "type": "plan9"})
        empty = internal.post("/api/servers", {"name": "", "ip": "10.99.0.3", "type": "ubuntu"})
        return bad_ip[0] == 400 and bad_type[0] == 400 and empty[0] == 400

    @case("服务器", "不可纳管类型不签发密钥")
    def srv_04():
        status, data, _, _ = internal.post(
            "/api/servers", {"name": "android", "ip": "10.99.0.4", "type": "android"})
        state["android_id"] = (data or {}).get("server", {}).get("id")
        return status == 200 and data.get("key") is None

    @case("服务器", "列表分页与总数")
    def srv_05():
        full = internal.get("/api/servers?page_size=20")
        one = internal.get("/api/servers?page_size=1")
        return (full[0] == 200 and len(full[1]["items"]) == 20 and full[1]["total"] >= 40
                and len(one[1]["items"]) == 1)

    @case("服务器", "列表搜索与状态过滤")
    def srv_06():
        search = internal.get("/api/servers?q=reg-node")
        online = internal.get("/api/servers?status=online&page_size=100")
        return (any(item["name"] == "reg-node" for item in search[1]["items"])
                and all(item["status"] == "online" for item in online[1]["items"]))

    @case("服务器", "更新名称成功")
    def srv_07():
        status, data, _, _ = internal.put("/api/servers/%d" % state["server_id"],
                                          {"name": "reg-node-2"})
        return status == 200 and data["server"]["name"] == "reg-node-2"

    @case("服务器", "非法角色更新 400，不存在服务器 404")
    def srv_08():
        return (internal.put("/api/servers/%d" % state["server_id"],
                             {"roles": ["not-a-role"]})[0] == 400
                and internal.put("/api/servers/99999", {"name": "x"})[0] == 404)

    @case("服务器", "轮换密钥后旧密钥失效")
    def srv_09():
        status, data, _, _ = internal.post("/api/servers/%d/rotate-key" % state["server_id"])
        state["ingest_key"] = (data or {}).get("key")
        if status != 200 or not state["ingest_key"]:
            return False
        old = Api(args.int).post("/api/ingest", {"hostname": "x"},
                                 {"X-Probe-Key": state["server_key"]})
        return state["ingest_key"] != state["server_key"] and old[0] == 401

    @case("服务器", "保存运维凭据成功")
    def srv_10():
        state["cred_server"] = 1
        not_supported = internal.put(
            "/api/servers/%d/credential" % state["android_id"],
            {"username": "ops", "auth_type": "password", "password": "Passw0rd!x"})
        saved = internal.put(
            "/api/servers/%d/credential" % state["cred_server"],
            {"username": "ops", "auth_type": "password", "password": "Passw0rd!x"})
        return not_supported[0] == 400 and saved[0] == 200

    @case("服务器", "读取凭据不回显明文密码")
    def srv_11():
        status, _, _, raw = internal.get("/api/servers/%d/credential" % state["cred_server"])
        return status == 200 and b"Passw0rd" not in raw

    @case("服务器", "删除凭据成功")
    def srv_12():
        return internal.delete("/api/servers/%d/credential" % state["cred_server"])[0] == 200

    @case("服务器", "删除服务器成功")
    def srv_13():
        return internal.delete("/api/servers/%d" % state["server_id"])[0] == 200

    @case("服务器", "重复删除 404 且从实时列表移除")
    def srv_14():
        again = internal.delete("/api/servers/%d" % state["server_id"])
        _, data, _, _ = internal.get("/api/live")
        return (again[0] == 404
                and all(item["id"] != state["server_id"] for item in data["servers"]))

    # ================= 上报契约（11） =================
    def ingest_payload(**overrides):
        payload = {
            "hostname": "reg-host", "os": "Ubuntu 24.04", "kernel": "6.8.0",
            "ips": ["10.99.0.1"], "probe_version": "2.1.0", "uptime_seconds": 3600,
            "cpu": {"percent": 12.5, "cores": 4, "load": [0.5, 0.4, 0.3],
                    "model": "Xeon", "vendor": "Intel", "arch": "x86_64"},
            "mem": {"total_kb": 8000000, "used_kb": 4000000},
            "net": {"rx_kbps": 12.5, "tx_kbps": 6.5},
            "procs": [{"pid": 100 + i, "name": "p%d" % i, "cmd": "/bin/p%d" % i,
                       "user": "root", "cpu": 1.0 + i, "mem": 0.5, "state": "S"}
                      for i in range(5)],
            "connections": [{"peer_ip": "10.99.1.%d" % (i + 1), "direction": "out",
                             "connections": i + 1, "ports": "443"} for i in range(6)],
        }
        payload.update(overrides)
        return payload

    @case("上报", "合法上报写入成功")
    def ing_01():
        created = internal.post("/api/servers",
                                {"name": "ingest-node", "ip": "10.99.0.20", "type": "ubuntu"})
        state["ingest_id"] = created[1]["server"]["id"]
        state["ingest_key"] = created[1]["key"]
        status, data, _, _ = Api(args.int).post("/api/ingest", ingest_payload(),
                                                {"X-Probe-Key": state["ingest_key"]})
        return status == 200 and data.get("ok") is True

    @case("上报", "同秒重复上报 429")
    def ing_02():
        return Api(args.int).post("/api/ingest", ingest_payload(),
                                  {"X-Probe-Key": state["ingest_key"]})[0] == 429

    @case("上报", "非法 JSON / 非对象 400")
    def ing_03():
        key = {"X-Probe-Key": state["ingest_key"], "Content-Type": "application/json"}
        return (Api(args.int).post("/api/ingest", b"{not-json", key)[0] == 400
                and Api(args.int).post("/api/ingest", [1, 2, 3], key)[0] == 400)

    @case("上报", "缺少 cpu 段 400")
    def ing_04():
        payload = ingest_payload()
        payload.pop("cpu")
        return Api(args.int).post("/api/ingest", payload,
                                  {"X-Probe-Key": state["ingest_key"]})[0] == 400

    @case("上报", "load 数组长度非法 400")
    def ing_05():
        payload = ingest_payload()
        payload["cpu"]["load"] = [1.0, 2.0]
        return Api(args.int).post("/api/ingest", payload,
                                  {"X-Probe-Key": state["ingest_key"]})[0] == 400

    @case("上报", "uptime 非整数 400")
    def ing_06():
        return Api(args.int).post("/api/ingest", ingest_payload(uptime_seconds="3600"),
                                  {"X-Probe-Key": state["ingest_key"]})[0] == 400

    @case("上报", "超过 1MB 上报体 413")
    def ing_07():
        payload = ingest_payload()
        payload["padding"] = "x" * (1024 * 1024 + 16)
        return Api(args.int).post("/api/ingest", payload,
                                  {"X-Probe-Key": state["ingest_key"]})[0] == 413

    @case("上报", "探针脚本下载白名单")
    def ing_08():
        return (Api(args.int).get("/install/probe-linux.py")[0] == 200
                and Api(args.int).get("/install/nope.sh")[0] == 404)

    @case("上报", "上报数据可在历史 raw 中查到")
    def ing_09():
        _, data, _, _ = internal.get("/api/history/%d?metric=cpu&from=%d&to=%d"
                                     % (state["ingest_id"], now - 3600, now + 5))
        return data is not None and len(data.get("points") or []) >= 1

    @case("上报", "上报后服务器变为 online")
    def ing_10():
        status, data, _, _ = internal.post(
            "/api/servers", {"name": "fresh", "ip": "10.99.0.10", "type": "ubuntu"})
        server_id = data["server"]["id"]
        key = data["key"]
        posted = Api(args.int).post("/api/ingest", ingest_payload(),
                                    {"X-Probe-Key": key})
        _, live, _, _ = internal.get("/api/live")
        item = next((s for s in live["servers"] if s["id"] == server_id), None)
        state["fresh_id"] = server_id
        return posted[0] == 200 and item is not None and item["status"] == "online"

    @case("上报", "上报写入进程快照")
    def ing_11():
        _, data, _, _ = internal.get("/api/history/%d/procs" % state["ingest_id"])
        return data is not None and len(data.get("procs") or []) == 5

    # ================= 实时（6） =================
    @case("实时", "实时列表结构与在线台数")
    def live_01():
        status, data, _, _ = internal.get("/api/live")
        online = [s for s in data["servers"] if s["status"] == "online"]
        return status == 200 and data.get("ts") and len(online) >= ONLINE

    @case("实时", "实时详情返回指标与进程")
    def live_02():
        status, data, _, _ = internal.get("/api/live/1")
        return status == 200 and data["server"]["id"] == 1 and "metrics" in data

    @case("实时", "实时详情不存在 404")
    def live_03():
        return internal.get("/api/live/99999")[0] == 404

    @case("实时", "在线脉冲与不存在机器 404")
    def live_04():
        online = internal.get("/api/live/1/pulse")
        missing = internal.get("/api/live/99999/pulse")
        return (online[0] == 200 and online[1].get("online") is True
                and missing[0] == 404)

    @case("实时", "不可纳管类型状态为 not_instrumented")
    def live_05():
        _, data, _, _ = internal.get("/api/live")
        item = next(s for s in data["servers"] if s["id"] == state["android_id"])
        return item["status"] == "not_instrumented"

    @case("实时", "无密钥服务器状态为 no_key")
    def live_06():
        _, data, _, _ = internal.get("/api/live")
        item = next(s for s in data["servers"] if s["id"] == 36)
        return item["status"] == "no_key"

    # ================= 历史（11） =================
    @case("历史", "CPU raw 24h")
    def hist_01():
        status, data, _, _ = internal.get("/api/history/1?metric=cpu&from=%d&to=%d"
                                          % (now - 86400, now))
        return status == 200 and data["source"] == "raw" and data["unit"] == "%" and data["points"]

    @case("历史", "内存 raw 24h")
    def hist_02():
        _, data, _, _ = internal.get("/api/history/1?metric=mem&from=%d&to=%d" % (now - 86400, now))
        return data["source"] == "raw" and data["unit"] == "%"

    @case("历史", "网络收发 raw")
    def hist_03():
        rx = internal.get("/api/history/1?metric=rx&from=%d&to=%d" % (now - 3600, now))
        tx = internal.get("/api/history/1?metric=tx&from=%d&to=%d" % (now - 3600, now))
        return rx[1]["unit"] == "kb/s" and tx[1]["unit"] == "kb/s"

    @case("历史", "心跳 raw")
    def hist_04():
        _, data, _, _ = internal.get("/api/history/1?metric=hb&from=%d&to=%d" % (now - 3600, now))
        return data["unit"] == "次/桶" and data["source"] == "raw"

    @case("历史", "超过 7 天自动切聚合源")
    def hist_05():
        # 源判定看 to：to 早于 raw 保留期（7 天）才走 metrics_agg
        _, data, _, _ = internal.get("/api/history/1?metric=cpu&from=%d&to=%d"
                                     % (now - 30 * 86400, now - 10 * 86400))
        return data["source"] == "agg" and data["bucket"] >= 60 and len(data["points"]) > 0

    @case("历史", "桶宽不小于 5 秒且点数不超过 1200")
    def hist_06():
        day = internal.get("/api/history/1?metric=cpu&from=%d&to=%d" % (now - 86400, now))
        quarter = internal.get("/api/history/1?metric=cpu&from=%d&to=%d"
                               % (now - 90 * 86400, now))
        return day[1]["bucket"] >= 5 and len(quarter[1]["points"]) <= 1200

    @case("历史", "非法指标 400")
    def hist_07():
        return internal.get("/api/history/1?metric=disk&from=%d&to=%d"
                            % (now - 3600, now))[0] == 400

    @case("历史", "from>=to 与跨度超 90 天均 400")
    def hist_08():
        return (internal.get("/api/history/1?metric=cpu&from=%d&to=%d"
                             % (now, now - 10))[0] == 400
                and internal.get("/api/history/1?metric=cpu&from=%d&to=%d"
                                 % (now - 91 * 86400, now))[0] == 400)

    @case("历史", "不存在的服务器 404")
    def hist_09():
        return internal.get("/api/history/99999?metric=cpu&from=%d&to=%d"
                            % (now - 3600, now))[0] == 404

    @case("历史", "进程快照接口与 404")
    def hist_10():
        status, data, _, _ = internal.get("/api/history/1/procs")
        return (status == 200 and isinstance(data.get("procs"), list)
                and internal.get("/api/history/99999/procs")[0] == 404)

    @case("历史", "缺省区间可用")
    def hist_11():
        return internal.get("/api/history/1?metric=cpu")[0] == 200

    # ================= 总览（4） =================
    @case("总览", "Top5 每台不超过 5 条且覆盖在线机器")
    def ov_01():
        status, data, _, _ = internal.get("/api/overview/top-procs")
        return (status == 200 and len(data["items"]) >= ONLINE
                and all(len(item["procs"]) <= 5 for item in data["items"]))

    @case("总览", "正反链返回节点与边")
    def ov_02():
        status, data, _, _ = internal.get("/api/overview/links")
        return status == 200 and isinstance(data["nodes"], list) and isinstance(data["edges"], list)

    @case("总览", "链路对端上限与去自环")
    def ov_03():
        _, data, _, _ = internal.get("/api/overview/links")
        return (data["peer_limit"] >= 5
                and all(edge["source"] != edge["target"] for edge in data["edges"]))

    @case("总览", "外网站点参与总览节点（快照只读）")
    def ov_04():
        _, data, _, _ = internal.get("/api/overview/links")
        return all(node.get("site") in (None, "local", "external") for node in data["nodes"])

    # ================= 外网快照（5） =================
    @case("外网", "快照列表结构与站点字段")
    def ext_01():
        status, data, _, _ = internal.get("/api/external/live")
        site = (data or {}).get("sites", [{}])[0]
        return (status == 200 and data.get("is_snapshot") is True
                and {"site_key", "servers", "server_count", "online_count",
                     "offline_count"} <= set(site.keys())
                and site["server_count"] == len(site["servers"]))

    @case("外网", "外网服务器详情")
    def ext_02():
        status, data, _, _ = internal.get("/api/external/servers/srv-1")
        return status == 200 and data["server"]["ext_id"] == "srv-1"

    @case("外网", "外网服务器不存在 404")
    def ext_03():
        return internal.get("/api/external/servers/nope")[0] == 404

    @case("外网", "外网趋势为快照粒度")
    def ext_04():
        status, data, _, _ = internal.get("/api/external/servers/srv-1/trend?range=24h")
        return status == 200 and data["granularity"] == "snapshot" and len(data["points"]) > 0

    @case("外网", "趋势区间非法 400 且离线机器标 offline")
    def ext_05():
        bad = internal.get("/api/external/servers/srv-1/trend?range=9y")
        _, data, _, _ = internal.get("/api/external/live")
        return bad[0] == 400 and any(s["status"] == "offline" for s in data["sites"][0]["servers"])

    # ================= 摆渡（20） =================
    @case("摆渡", "两侧站点模式与配置读取")
    def ferry_01():
        external.login(*ADMIN)
        inner = internal.get("/api/ferry/config")
        outer = external.get("/api/ferry/config")
        return (inner[0] == 200 and inner[1]["site_mode"] == "internal"
                and outer[0] == 200 and outer[1]["site_mode"] == "external")

    @case("摆渡", "非法 window 与未知配置项 400")
    def ferry_02():
        return (internal.put("/api/ferry/config", {"window": "3d"})[0] == 400
                and internal.put("/api/ferry/config", {"nope": 1})[0] == 400)

    @case("摆渡", "保存配置并立即生效")
    def ferry_03():
        status, data, _, _ = internal.put("/api/ferry/config",
                                          {"window": "24h", "pack_interval": "day"})
        _, again, _, _ = internal.get("/api/ferry/config")
        return (status == 200 and data["config"]["window"] == "24h"
                and again["config"]["pack_interval"] == "day")

    @case("摆渡", "包列表倒序分页")
    def ferry_04():
        status, data, _, _ = internal.get("/api/ferry/packages?limit=20")
        seqs = [item["seq"] for item in (data or {}).get("items", [])]
        return (status == 200 and data["total"] >= 700
                and seqs == sorted(seqs, reverse=True))

    @case("摆渡", "导入记录列表与结果过滤")
    def ferry_05():
        listing = internal.get("/api/ferry/imports?page_size=20")
        rejected = internal.get("/api/ferry/imports?result=rejected")
        return (listing[0] == 200 and listing[1]["total"] >= 400
                and all(item["result"] == "rejected" for item in rejected[1]["items"]))

    @case("摆渡", "导入记录详情与不存在 404")
    def ferry_06():
        _, listing, _, _ = internal.get("/api/ferry/imports?page_size=1")
        import_id = listing["items"][0]["id"]
        detail = internal.get("/api/ferry/imports/%d" % import_id)
        return (detail[0] == 200 and detail[1]["item"]["id"] == import_id
                and internal.get("/api/ferry/imports/999999")[0] == 404)

    @case("摆渡", "站点列表与签名密钥信息可读")
    def ferry_07():
        sites = internal.get("/api/ferry/sites")
        signing = external.get("/api/ferry/signing-key")
        return sites[0] == 200 and sites[1]["items"] and signing[0] == 200

    @case("摆渡", "公钥列表可读、非法公钥 400")
    def ferry_08():
        listing = internal.get("/api/ferry/public-keys")
        bad = internal.post("/api/ferry/public-keys", {"public_key": "not-a-key"})
        return (listing[0] == 200 and listing[1]["items"] and bad[0] == 400)

    @case("摆渡", "只读账号导入 403")
    def ferry_09():
        return viewer.post("/api/ferry/import?file_name=x.lmsnap", b"x")[0] == 403

    @case("摆渡", "打包页/接口仅外网可用")
    def ferry_10():
        return (internal.get("/ferry/pack")[0] == 403
                and internal.post("/api/ferry/pack", {})[0] in (400, 403)
                and external.get("/ferry/pack")[0] == 200)

    @case("摆渡", "导入页仅内网可用")
    def ferry_11():
        return internal.get("/ferry/import")[0] == 200 and external.get("/ferry/import")[0] == 403

    @case("摆渡", "外网打包任务完成")
    def ferry_12():
        status, data, _, _ = external.post("/api/ferry/pack", {})
        state["task_id"] = (data or {}).get("task_id")
        if status != 200 or not state["task_id"]:
            return False
        deadline = time.time() + 90
        while time.time() < deadline:
            _, result, _, _ = external.get("/api/ferry/pack/status?task_id=" + state["task_id"])
            if result.get("status") in ("success", "failed"):
                state["pack"] = result
                if result["status"] != "success":
                    raise AssertionError("pack failed: %s" % (result.get("message")))
                return True
            time.sleep(0.05)
        return False

    @case("摆渡", "包内含服务器与指标点")
    def ferry_13():
        pack = (state.get("pack") or {}).get("package") or {}
        return pack.get("server_count", 0) > 0 and pack.get("metric_count", 0) > 0

    @case("摆渡", "包下载为 gzip 且文件名正确")
    def ferry_14():
        _, listing, _, _ = external.get("/api/ferry/packages?limit=1")
        uid = listing["items"][0]["package_uid"]
        status, _, _, body = external.get("/api/ferry/packages/%s/download" % uid)
        return status == 200 and body[:2] == b"\x1f\x8b" and listing["items"][0]["file_name"]

    @case("摆渡", "导入缺少文件名/非包体被拒")
    def ferry_15():
        no_name = internal.post("/api/ferry/import", b"x")
        not_pkg = internal.post("/api/ferry/import?file_name=bad.lmsnap", b"not-a-package")
        rejected = (not_pkg[1] or {})
        return (no_name[0] == 400 and not_pkg[0] in (200, 400, 422)
                and rejected.get("result") == "rejected"
                and str(rejected.get("code") or "").startswith("FERRY_E_"))

    @case("摆渡", "内容篡改包被摘要校验拒绝")
    def ferry_16():
        item = state["packages"][0]
        raw = open(item["path"], "rb").read()
        src = tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz")
        members = {m.name: (m, src.extractfile(m).read())
                   for m in src.getmembers() if m.isfile()}
        lines = [line for line in members["metrics.ndjson"][1].split(b"\n") if line.strip()]
        tampered = []
        for line in lines:
            record = json.loads(line)
            record["cpu_avg"] = (record.get("cpu_avg") or 0) + 1
            tampered.append(json.dumps(record, separators=(",", ":")).encode())
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as out:
            for name, (member, data) in members.items():
                payload = (b"\n".join(tampered) + b"\n") if name == "metrics.ndjson" else data
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                info.mtime = member.mtime
                out.addfile(info, io.BytesIO(payload))
        status, body, _, _ = internal.post(
            "/api/ferry/import?file_name=tampered.lmsnap", buffer.getvalue(),
            {"Content-Type": "application/octet-stream"})
        body = body or {}
        transport = bytearray(raw)
        transport[len(transport) // 2] ^= 0xFF
        status2, body2, _, _ = internal.post(
            "/api/ferry/import?file_name=corrupted.lmsnap", bytes(transport),
            {"Content-Type": "application/octet-stream"})
        body2 = body2 or {}
        return (status == 400 and body.get("result") == "rejected"
                and body.get("code") in ("FERRY_E_CHECKSUM", "FERRY_E_SIGNATURE")
                and status2 == 400 and body2.get("result") == "rejected"
                and str(body2.get("code") or "").startswith("FERRY_E_"))

    @case("摆渡", "合法包导入成功")
    def ferry_17():
        item = state["packages"][1]
        status, data, _, _ = internal.post("/api/ferry/import?file_name=" + item["file_name"],
                                           open(item["path"], "rb").read(),
                                           {"Content-Type": "application/octet-stream"})
        state["import"] = data or {}
        return status == 200 and data.get("result") == "success"

    @case("摆渡", "重复导入识别为 duplicate")
    def ferry_18():
        item = state["packages"][1]
        status, data, _, _ = internal.post("/api/ferry/import?file_name=" + item["file_name"],
                                           open(item["path"], "rb").read(),
                                           {"Content-Type": "application/octet-stream"})
        return status == 200 and data.get("result") == "duplicate"

    @case("摆渡", "导入后内网快照刷新")
    def ferry_19():
        _, data, _, _ = internal.get("/api/external/live")
        return data["sites"][0]["last_import_ts"] is not None

    @case("摆渡", "导入详情含步骤记录")
    def ferry_20():
        import_id = state["import"].get("import_id")
        if not import_id:
            _, listing, _, _ = internal.get("/api/ferry/imports?page_size=1")
            import_id = listing["items"][0]["id"]
        status, data, _, _ = internal.get("/api/ferry/imports/%d" % import_id)
        return status == 200 and isinstance(data["item"].get("steps", []), list)

    # ================= 运维（12） =================
    @case("运维", "审计列表与过滤")
    def ops_01():
        listing = internal.get("/api/ops/audit?page_size=20")
        filtered = internal.get("/api/ops/audit?result=success&action=rdp_file")
        return (listing[0] == 200 and listing[1]["total"] >= 300 and filtered[0] == 200)

    @case("运维", "审计导出 CSV（附件下载）")
    def ops_02():
        export = internal.get("/api/ops/audit/export")
        return (export[0] == 200
                and "text/csv" in (export[2].get("content-type") or "")
                and "attachment" in (export[2].get("content-disposition") or "")
                and b"\xe6\x93\x8d\xe4\xbd\x9c\xe4\xba\xba" in export[3])

    @case("运维", "审计详情与不存在 404")
    def ops_03():
        _, listing, _, _ = internal.get("/api/ops/audit?page_size=1")
        audit_id = listing["items"][0]["id"]
        return (internal.get("/api/ops/audit/%d" % audit_id)[0] == 200
                and internal.get("/api/ops/audit/999999")[0] == 404)

    @case("运维", "非 Windows 服务器不提供 RDP 文件")
    def ops_04():
        return internal.post("/api/ops/rdp/1", {})[0] == 400

    @case("运维", "未配置凭据的 Windows 机器 RDP 400")
    def ops_05():
        _, data, _, _ = internal.post("/api/servers",
                                      {"name": "win", "ip": "10.99.0.5", "type": "windows"})
        state["win_id"] = data["server"]["id"]
        return internal.post("/api/ops/rdp/%d" % state["win_id"], {})[0] == 400

    @case("运维", "RDP 文件仅可下载一次")
    def ops_06():
        internal.put("/api/servers/%d/credential" % state["win_id"],
                     {"username": "Administrator", "auth_type": "password",
                      "password": "Passw0rd!x"})
        status, data, _, _ = internal.post("/api/ops/rdp/%d" % state["win_id"], {})
        if status != 200:
            return False
        token = data["token"]
        first = internal.get("/api/ops/rdp/%s/file" % token)
        second = internal.get("/api/ops/rdp/%s/file" % token)
        return (first[0] == 200 and second[0] == 404
                and b"full address" in first[3] and b"password" not in first[3].lower())

    @case("运维", "只读账号 RDP/SSH 均 403")
    def ops_07():
        return (viewer.post("/api/ops/rdp/1", {})[0] == 403
                and viewer.post("/api/ops/ssh/sessions", {"server_id": 1})[0] == 403)

    @case("运维", "无凭据服务器 SSH 建连失败但不 500")
    def ops_08():
        status, data, _, _ = internal.post("/api/ops/ssh/sessions", {"server_id": 2})
        return status in (400, 409, 502) and data is not None

    @case("运维", "会话列表可读")
    def ops_09():
        status, data, _, _ = internal.get("/api/ops/sessions")
        return status == 200 and "items" in data

    @case("运维", "探针版本与 WinRM 引导")
    def ops_10():
        versions = internal.get("/api/ops/probe/versions")
        non_windows = internal.get("/api/ops/probe/winrm-guide?server_id=1")
        guide = internal.get("/api/ops/probe/winrm-guide?server_id=%d" % state["win_id"])
        return (versions[0] == 200 and "target_version" in versions[1]
                and non_windows[0] == 400
                and guide[0] == 200 and isinstance(guide[1].get("tcp"), dict)
                and bool(guide[1].get("commands")))

    @case("运维", "预检查参数校验")
    def ops_11():
        return (internal.post("/api/ops/probe/precheck",
                              {"action": "destroy", "server_ids": [1]})[0] == 400
                and internal.post("/api/ops/probe/precheck",
                                  {"action": "install", "server_ids": []})[0] == 400)

    @case("运维", "预检查与任务列表")
    def ops_12():
        precheck = internal.post("/api/ops/probe/precheck",
                                 {"action": "install", "server_ids": [state["fresh_id"]]})
        tasks = internal.get("/api/ops/probe/tasks")
        return (precheck[0] == 200 and isinstance(precheck[1].get("items"), list)
                and tasks[0] == 200 and "items" in tasks[1])

    # ================= 其它（8） =================
    @case("其它", "错误日志列表与非法阶段")
    def misc_01():
        listing = internal.get("/api/error-logs")
        bad = internal.post("/api/error-logs",
                            {"os_type": "linux", "stage": "nope", "message": "x"})
        bad_os = internal.post("/api/error-logs",
                               {"os_type": "plan9", "stage": "install", "message": "x"})
        return (listing[0] == 200 and listing[1]["total"] >= 60
                and bad[0] == 400 and bad_os[0] == 400)

    @case("其它", "错误日志新增与删除")
    def misc_02():
        created = internal.post("/api/error-logs",
                                {"os_type": "ubuntu", "stage": "install",
                                 "message": "回归用例写入"})
        log_id = (created[1] or {}).get("id")
        removed = internal.delete("/api/error-logs/%s" % log_id) if log_id else (0,)
        return created[0] == 200 and bool(log_id) and removed[0] == 200

    @case("其它", "后台任务状态可读")
    def misc_03():
        status, data, _, _ = internal.get("/api/jobs/status")
        jobs = (data or {}).get("jobs")
        names = {job.get("name") for job in (jobs if isinstance(jobs, list) else (jobs or {}).values())}
        return status == 200 and bool(names)

    @case("其它", "看板页可访问")
    def misc_04():
        return internal.get("/")[0] == 200

    @case("其它", "服务器/历史/总览/帮助页可访问")
    def misc_05():
        return all(internal.get(path)[0] == 200
                   for path in ("/servers", "/history", "/overview", "/help"))

    @case("其它", "页面压缩与静态缓存头")
    def misc_06():
        page = internal.request("GET", "/", headers={"Accept-Encoding": "gzip"})
        asset = Api(args.int).get("/assets/dashboard.js")
        return (page[0] == 200 and page[2].get("content-encoding") == "gzip"
                and asset[0] == 200 and bool(asset[2].get("etag")))

    @case("其它", "新建服务器出现在列表且状态正确")
    def misc_07():
        _, data, _, _ = internal.get("/api/servers?page_size=100")
        item = next((s for s in data["items"] if s["id"] == state["fresh_id"]), None)
        return item is not None and item["status"] == "online"

    @case("其它", "整体快照一致：实时/总览/外网均可并发读取")
    def misc_08():
        live = internal.get("/api/live")
        overview = internal.get("/api/overview/links")
        external_live = internal.get("/api/external/live")
        return live[0] == overview[0] == external_live[0] == 200

    return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--int", default="http://127.0.0.1:8400")
    parser.add_argument("--ext", default="http://127.0.0.1:8401")
    parser.add_argument("--packages", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    build(args)
    rows, passed = [], 0
    for index, (area, name, fn) in enumerate(CHECKS, 1):
        started = time.perf_counter()
        try:
            ok = bool(fn())
            note = ""
        except Exception as exc:  # noqa: BLE001
            ok = False
            note = "%s: %s" % (type(exc).__name__, exc)
        elapsed = (time.perf_counter() - started) * 1000
        passed += 1 if ok else 0
        rows.append((index, area, name, ok, elapsed, note))
        print("%3d %-4s %-40s %s %7.1fms %s" % (
            index, area, name, "PASS" if ok else "FAIL", elapsed, note))
    total = len(rows)
    print("\n合计 %d 条，通过 %d，失败 %d" % (total, passed, total - passed))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write("| # | 领域 | 用例 | 结果 | 耗时(ms) | 备注 |\n|---|---|---|---|---|---|\n")
            for index, area, name, ok, elapsed, note in rows:
                fh.write("| %d | %s | %s | %s | %.1f | %s |\n" % (
                    index, area, name, "PASS" if ok else "FAIL", elapsed, note))
            fh.write("\n合计 %d 条，通过 %d，失败 %d\n" % (total, passed, total - passed))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
