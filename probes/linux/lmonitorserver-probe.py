#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LMonitorServer Linux 探针（OpenEuler / Ubuntu 等主流发行版通用）。

每 5 秒采集一次本机指标并 POST 到 LMonitorServer 服务端 /api/ingest（X-Probe-Key 头鉴权）。
上报 payload 严格遵守 docs/architecture.md 第 4.4 节冻结契约，字段名一字不差。

数据来源：
  CPU%    /proc/stat 两次采样差分（total tick - idle tick，窗口为真实耗时）
  load    /proc/loadavg
  内存    /proc/meminfo（used = MemTotal - MemAvailable）
  网速    /proc/net/dev 字节差分 -> kbps（kilobits/s = delta_bytes * 8 / elapsed / 1000）
  uptime  /proc/uptime
  进程    ps aux 按 %CPU 排序取 Top5
  CPU 厂家 /proc/cpuinfo 的 vendor_id（x86）或 CPU implementer（ARM）
  CPU 架构 platform.machine()（x86_64 / aarch64）
  静态    hostname / /etc/os-release PRETTY_NAME / uname kernel / `ip -o -4 addr`

仅用 Python 标准库（urllib/ssl/subprocess 等），无第三方依赖；
服务端为自签 HTTPS 证书，必须跳过校验（ssl._create_unverified_context）。

用法：
  lmonitorserver-probe.py                          # 读取 /etc/lmonitorserver-probe.conf，循环上报
  lmonitorserver-probe.py --server URL --key KEY   # 命令行覆盖配置
  lmonitorserver-probe.py --once --dry-run         # 采一轮并打印 payload（自检，不发送）

自检（macOS 开发机上语法检查即可）：
  python3 -m py_compile lmonitorserver-probe.py
"""

import argparse
import ipaddress
import json
import os
import platform
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PROBE_NAME = "lmonitorserver-probe-linux"
VERSION = "1.0"
# 探针版本（v2.0 可选上报字段 probe_version，服务端用于探针远程管理的版本对比）
PROBE_VERSION = "2.0.0"
DEFAULT_CONF = "/etc/lmonitorserver-probe.conf"
DEFAULT_INTERVAL = 5
INGEST_PATH = "/api/ingest"
HTTP_TIMEOUT = 10
PROC_FILE_CPU = "/proc/stat"
PROC_FILE_LOAD = "/proc/loadavg"
PROC_FILE_MEM = "/proc/meminfo"
PROC_FILE_NET = "/proc/net/dev"
PROC_FILE_UPTIME = "/proc/uptime"


def log(msg):
    """单行日志输出到 stdout（systemd 收进 journal）。"""
    print("%s [%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), PROBE_NAME, msg), flush=True)


# ---------------------------------------------------------------- 配置与参数

def load_conf(path):
    """解析 KEY=VALUE 配置（install.sh 生成，兼容 shell 单/双引号）。"""
    conf = {}
    try:
        with open(path, "r") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip().upper()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key:
                    conf[key] = value
    except OSError:
        pass
    return conf


def parse_args():
    parser = argparse.ArgumentParser(
        description="LMonitorServer Linux 探针：每 5 秒采集指标并推送到服务端 /api/ingest")
    parser.add_argument("--conf", default=DEFAULT_CONF,
                        help="配置文件路径（默认 %(default)s）")
    parser.add_argument("--server", help="服务端地址，如 https://192.0.2.10（覆盖配置文件）")
    parser.add_argument("--key", help="探针密钥（覆盖配置文件）")
    parser.add_argument("--interval", type=int, help="采集间隔秒（默认 5）")
    parser.add_argument("--once", action="store_true",
                        help="只采集上报一轮后退出（自检/联调用）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印 payload 不发送（常与 --once 连用）")
    return parser.parse_args()


# ---------------------------------------------------------------- 基础采集

def run_cmd(cmd, timeout=10):
    """执行外部命令并返回 stdout（LC_ALL=C 保证输出格式稳定）。"""
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=timeout, env=env)
    if result.returncode != 0:
        raise RuntimeError("%s 退出码 %d" % (cmd[0], result.returncode))
    return result.stdout.decode("utf-8", "replace")


def read_proc_stat():
    """读 /proc/stat 首行 -> (总 tick, 空闲 tick)。"""
    with open(PROC_FILE_CPU, "r") as f:
        parts = f.readline().split()
    # cpu user nice system idle iowait irq softirq steal [guest ...]
    values = [float(x) for x in parts[1:9]]
    idle = values[3] + (values[4] if len(values) > 4 else 0.0)  # idle + iowait
    return sum(values), idle


def read_loadavg():
    """读 /proc/loadavg -> [load1, load5, load15]。"""
    with open(PROC_FILE_LOAD, "r") as f:
        parts = f.read().split()
    return [round(float(parts[0]), 2), round(float(parts[1]), 2), round(float(parts[2]), 2)]


def read_meminfo():
    """读 /proc/meminfo -> (total_kb, avail_kb)。

    used 在组装 payload 时取 total - avail（架构约定）。
    MemAvailable 缺失（老内核）时用 MemFree + Buffers + Cached 近似。
    """
    total_kb = 0
    free_kb = buffers_kb = cached_kb = avail_kb = 0
    with open(PROC_FILE_MEM, "r") as f:
        for line in f:
            key, _, rest = line.partition(":")
            fields = rest.split()
            if not fields:
                continue
            kb = int(fields[0])
            if key == "MemTotal":
                total_kb = kb
            elif key == "MemAvailable":
                avail_kb = kb
            elif key == "MemFree":
                free_kb = kb
            elif key == "Buffers":
                buffers_kb = kb
            elif key == "Cached":
                cached_kb = kb
    if avail_kb <= 0:
        avail_kb = free_kb + buffers_kb + cached_kb
    return total_kb, avail_kb


def read_net_bytes():
    """读 /proc/net/dev -> (rx_bytes, tx_bytes)，排除回环 lo。"""
    rx = tx = 0
    with open(PROC_FILE_NET, "r") as f:
        lines = f.readlines()[2:]  # 跳过两行表头
    for line in lines:
        ifname, sep, rest = line.partition(":")
        if not sep:
            continue
        if ifname.strip() == "lo":
            continue
        fields = rest.split()
        if len(fields) < 9:
            continue
        rx += int(fields[0])  # Receive bytes
        tx += int(fields[8])  # Transmit bytes
    return rx, tx


def read_uptime():
    """读 /proc/uptime -> 整秒。"""
    with open(PROC_FILE_UPTIME, "r") as f:
        return int(float(f.read().split()[0]))


def read_hostname():
    try:
        name = socket.gethostname()
        if name:
            return name
    except OSError:
        pass
    try:
        with open("/proc/sys/kernel/hostname", "r") as f:
            return f.read().strip() or "unknown"
    except OSError:
        return "unknown"


def read_os_pretty():
    """取 /etc/os-release 的 PRETTY_NAME，如 "openEuler 24.03 (LTS-SP3)"。"""
    for path in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            with open(path, "r") as f:
                for line in f:
                    if line.startswith("PRETTY_NAME="):
                        value = line.split("=", 1)[1].strip().strip('"')
                        if value:
                            return value
        except OSError:
            continue
    return "Linux"


def read_cpu_model():
    """CPU 型号：优先 /proc/cpuinfo，其次 Hardware、CPU part 映射、lscpu。"""
    wanted = ("model name", "Model", "Processor", "cpu model")
    try:
        with open("/proc/cpuinfo", "r") as f:
            lines = f.readlines()
        for line in lines:
            key, _, value = line.partition(":")
            key = key.strip()
            if key in wanted and value.strip():
                return value.strip()[:80]
        # ARM 平台常见只有 Hardware / CPU part，没有 model name
        # （放在第二遍，x86 不受影响；Hardware 是人类可读的 SoC 名）
        for fallback_key in ("Hardware",):
            for line in lines:
                key, _, value = line.partition(":")
                if key.strip() == fallback_key and value.strip():
                    return value.strip()[:80]
        # CPU part 是 ARM 内核 ID（如 0xd03），直接展示十六进制无意义，先映射为内核名
        for line in lines:
            key, _, value = line.partition(":")
            if key.strip() == "CPU part" and value.strip():
                part = value.strip().lower()
                if part in CPU_PART_MAP:
                    return CPU_PART_MAP[part]
                break
    except OSError:
        pass
    try:
        for line in run_cmd(["lscpu"]).splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "Model name" and value.strip():
                return value.strip()[:80]
    except Exception:
        pass
    return "unknown"


# ARM /proc/cpuinfo 的 "CPU part" 十六进制值 -> 内核名（只收录常见内核）
CPU_PART_MAP = {
    "0xd03": "Cortex-A53",
    "0xd04": "Cortex-A35",
    "0xd05": "Cortex-A55",
    "0xd07": "Cortex-A57",
    "0xd08": "Cortex-A72",
    "0xd09": "Cortex-A73",
    "0xd0a": "Cortex-A75",
    "0xd0b": "Cortex-A76",
    "0xd0c": "Neoverse-N1",
    "0xd0d": "Cortex-A77",
    "0xd40": "Neoverse-V1",
    "0xd41": "Cortex-A78",
    "0xd44": "Cortex-X1",
    "0xd46": "Cortex-A510",
    "0xd47": "Cortex-A710",
    "0xd48": "Cortex-X2",
    "0xd49": "Neoverse-N2",
    "0xd4d": "Cortex-A715",
    "0xd4e": "Cortex-X3",
}


# ARM /proc/cpuinfo 的 "CPU implementer" 十六进制值 -> 人类可读厂家（只收录常见实现商）
CPU_IMPLEMENTER_MAP = {
    "0x41": "ARM",
    "0x42": "Broadcom",
    "0x43": "Cavium",
    "0x44": "DEC",
    "0x46": "FUJITSU",
    "0x48": "HiSilicon",
    "0x49": "Infineon",
    "0x4e": "NVIDIA",
    "0x50": "APM",
    "0x51": "Qualcomm",
    "0x53": "Samsung",
    "0x61": "Apple",
    "0xc0": "Ampere",
}


def normalize_cpu_vendor(raw):
    """厂家归一化为人类可读名称：GenuineIntel->Intel、AuthenticAMD->AMD、Apple Silicon->Apple、ARM->ARM。

    返回空串表示取不到厂家，调用方据此不输出 vendor 键（服务端存 NULL）。
    """
    text = (raw or "").strip()
    if not text:
        return ""
    lower = text.lower()
    if "intel" in lower:
        return "Intel"
    if "amd" in lower:
        return "AMD"
    if "apple" in lower:
        return "Apple"
    if "arm" in lower or "aarch64" in lower or "arm64" in lower:
        return "ARM"
    return text[:32]


def read_cpu_vendor():
    """CPU 厂家（人类可读）：/proc/cpuinfo vendor_id（x86）-> CPU implementer（ARM）-> machine 推断。"""
    vendor_id = ""
    implementer = ""
    try:
        with open("/proc/cpuinfo", "r") as f:
            for line in f:
                key, _, value = line.partition(":")
                key = key.strip()
                value = value.strip()
                if not value:
                    continue
                if key == "vendor_id" and not vendor_id:
                    vendor_id = value
                elif key == "CPU implementer" and not implementer:
                    implementer = value
                if vendor_id and implementer:
                    break
    except OSError:
        pass
    if vendor_id:
        return normalize_cpu_vendor(vendor_id)
    if implementer:
        mapped = CPU_IMPLEMENTER_MAP.get(implementer.lower())
        if mapped:
            return mapped
        # 未收录的 implementer 是 "0x??" 这类非人类可读值，继续往下按架构推断
    machine = platform.machine().lower()
    if machine in ("aarch64", "arm64") or machine.startswith("arm"):
        return "ARM"
    return ""


def read_cpu_arch():
    """CPU 架构：platform.machine()，如 x86_64 / aarch64；取不到返回空串（不输出 arch 键）。"""
    try:
        return (platform.machine() or "").strip()[:32]
    except Exception:
        return ""


def list_ips(server_host):
    """IPv4 地址列表，元素格式如 "eth0 (192.0.2.10/24)"。

    优先 `ip -o -4 addr`（iproute2，OpenEuler/Ubuntu 均内置）；
    不可用时退化为 UDP connect 探测出接口地址（无网卡名，仅保底）。
    """
    try:
        ips = []
        for line in run_cmd(["ip", "-o", "-4", "addr", "show"]).splitlines():
            # "2: eth0    inet 192.0.2.10/24 brd ... scope ..."
            fields = line.split()
            if len(fields) < 4 or fields[2] != "inet":
                continue
            ifname = fields[1].split("@", 1)[0]  # 去掉 veth 对的 "@ifN" 后缀
            if ifname == "lo":
                continue
            cidr = fields[3]
            if "/" not in cidr:
                continue
            item = "%s (%s)" % (ifname, cidr)
            if item not in ips:
                ips.append(item)
        if ips:
            return ips
    except Exception:
        pass
    try:
        host = server_host or "8.8.8.8"
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(2)
        sock.connect((host, 443))
        ip = sock.getsockname()[0]
        sock.close()
        if ip and not ip.startswith("127."):
            return [ip]
    except OSError:
        pass
    return []


def top_procs(limit=5):
    """ps aux 按 %CPU 降序取 Top5（契约 4.4 procs 字段）。"""
    procs = []
    for line in run_cmd(["ps", "aux"]).splitlines()[1:]:
        # USER PID %CPU %MEM VSZ RSS TTY STAT START TIME COMMAND
        fields = line.split(None, 10)
        if len(fields) < 11:
            continue
        user, pid, pcpu, pmem, _vsz, _rss, _tty, stat, _start, _time, cmd = fields
        try:
            pid = int(pid)
            cpu = float(pcpu)
            mem = float(pmem)
        except ValueError:
            continue
        argv0 = cmd.split()[0] if cmd.split() else ""
        procs.append({
            "pid": pid,
            "name": (os.path.basename(argv0) or argv0)[:64],
            "cmd": cmd[:200],
            "user": user[:32],
            "cpu": round(cpu, 1),
            "mem": round(mem, 1),
            "state": stat[:1] or "?",
        })
    procs.sort(key=lambda p: p["cpu"], reverse=True)
    return procs[:limit]


# ---------------------------------------------------------------- 差分计算

def snapshot():
    """差分基准采样 -> (mono_ts, cpu_total, cpu_idle, rx_bytes, tx_bytes)。"""
    cpu_total, cpu_idle = read_proc_stat()
    rx, tx = read_net_bytes()
    return (time.monotonic(), cpu_total, cpu_idle, rx, tx)


def cpu_percent(prev, cur):
    """(total, idle) tick 差分 -> 使用率百分比，钳位 0-100。"""
    d_total = cur[0] - prev[0]
    d_idle = cur[1] - prev[1]
    if d_total <= 0:
        return 0.0
    percent = (d_total - d_idle) * 100.0 / d_total
    return round(max(0.0, min(100.0, percent)), 1)


def delta_rate_kbps(prev_bytes, cur_bytes, elapsed_s):
    """字节差分 -> kbps（kilobits/s）= delta_bytes * 8 / elapsed / 1000。"""
    if elapsed_s <= 0:
        return 0.0
    delta = cur_bytes - prev_bytes
    if delta < 0:  # 计数器清零（网卡重置等）不产生负速率
        return 0.0
    return round(delta * 8.0 / elapsed_s / 1000.0, 1)


# ---------------------------------------------------------------- 上报

def make_ssl_context():
    # 服务端为自签证书，按架构约定必须跳过校验
    return ssl._create_unverified_context()


def trim_body(body):
    try:
        data = json.loads(body)
        return "ok=%s server_id=%s ts=%s" % (data.get("ok"), data.get("server_id"), data.get("ts"))
    except Exception:
        return (body or "").strip()[:120]


def post_payload(server, key, payload, ctx):
    """POST /api/ingest，返回 (是否成功, 摘要文本)。异常不上抛，由调用方继续循环。"""
    url = server.rstrip("/") + INGEST_PATH
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Probe-Key": key,
            "User-Agent": "%s/%s" % (PROBE_NAME, VERSION),
        })
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT, context=ctx) as resp:
            return True, trim_body(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        return False, "HTTP %d %s" % (exc.code, detail.strip()[:160])
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, "%s: %s" % (type(exc).__name__, exc)


# ---------------------------------------------------------------- 连接采集（v1.6 正/反链图）

def _split_ep(token, sep=":"):
    tok = (token or "").strip()
    if not tok:
        return "", None
    if sep == ":":
        if tok.startswith("["):
            i = tok.rfind("]")
            if i > 0:
                addr = tok[1:i]
                rest = tok[i + 1:]
                port = rest[1:] if rest.startswith(":") else ""
                return addr, port
        i = tok.rfind(":")
        if i > 0 and (tok[i + 1:].isdigit() or tok[i + 1:] == "*"):
            return tok[:i], tok[i + 1:]
        return tok, None
    # macOS netstat 点分端口：198.51.100.77.52344 / fe80::1%lo0.49152
    i = tok.rfind(".")
    if i > 0 and (tok[i + 1:].isdigit() or tok[i + 1:] == "*"):
        return tok[:i], tok[i + 1:]
    i = tok.rfind(":")
    if i > 0 and (tok[i + 1:].isdigit() or tok[i + 1:] == "*"):
        return tok[:i], tok[i + 1:]
    return tok, None


def _norm_peer(addr, own_ips):
    text = (addr or "").strip().strip("[]")
    if "%" in text:
        text = text.split("%", 1)[0]
    if not text or text in ("*", "0.0.0.0", "::"):
        return ""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return ""
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        return ""
    s = str(ip)
    if s in own_ips:
        return ""
    return s


def _aggregate_connections(pairs, listen_ports, own_ips, limit=100):
    agg = {}
    for local_tok, peer_tok in pairs:
        local_addr, local_port_s = _split_ep(local_tok)
        peer_addr, peer_port_s = _split_ep(peer_tok)
        peer = _norm_peer(peer_addr, own_ips)
        if not peer or not local_port_s or not local_port_s.isdigit():
            continue
        local_port = int(local_port_s)
        direction = "in" if local_port in listen_ports else "out"
        peer_port = int(peer_port_s) if peer_port_s and peer_port_s.isdigit() else 0
        key = (peer, direction)
        rec = agg.get(key)
        if rec is None:
            rec = {"count": 0, "ports": []}
            agg[key] = rec
        rec["count"] += 1
        pair = "%d→%s" % (local_port, peer_port or "*")
        if pair not in rec["ports"] and len(rec["ports"]) < 3:
            rec["ports"].append(pair)
    out = []
    for (peer, direction), rec in sorted(agg.items(), key=lambda kv: (-kv[1]["count"], kv[0][0], kv[0][1])):
        out.append({
            "peer_ip": peer,
            "direction": direction,
            "connections": rec["count"],
            "ports": ",".join(rec["ports"]),
        })
        if len(out) >= limit:
            break
    return out


def collect_connections(own_ips=None, limit=100):
    """采集当前 ESTABLISHED TCP 连接并按 (对端IP, 方向) 聚合；失败返回 [] 不影响主指标。

    方向：本地端口在监听端口集合内 → in（对端主动入站，即反向链），否则 out（本机主动出站，即正向链）。
    """
    own = set(own_ips or [])
    try:
        text = subprocess.run(
            ["ss", "-Htn"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=6
        ).stdout.decode("utf-8", "ignore")
    except Exception:
        text = ""
    pairs = []
    listen_ports = set()
    if text.strip():
        for line in text.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            state = parts[0].upper()
            if state == "ESTAB" and len(parts) >= 5:
                pairs.append((parts[3], parts[4]))
            elif state == "LISTEN" and len(parts) >= 5:
                _, port = _split_ep(parts[3])
                if port and port.isdigit():
                    listen_ports.add(int(port))
        if not listen_ports:
            try:
                ltext = subprocess.run(
                    ["ss", "-Htln"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=6
                ).stdout.decode("utf-8", "ignore")
                for line in ltext.splitlines():
                    parts = line.split()
                    if len(parts) >= 4:
                        _, port = _split_ep(parts[3])
                        if port and port.isdigit():
                            listen_ports.add(int(port))
            except Exception:
                pass
    else:
        # 回退 netstat（极简发行版无 iproute2 时）
        try:
            ntext = subprocess.run(
                ["netstat", "-an"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=6
            ).stdout.decode("utf-8", "ignore")
            for line in ntext.splitlines():
                parts = line.split()
                if len(parts) < 5 or not parts[0].lower().startswith("tcp"):
                    continue
                state = parts[-1].upper()
                if state == "ESTABLISHED":
                    pairs.append((parts[-3], parts[-2]))
                elif state == "LISTEN":
                    _, port = _split_ep(parts[-3])
                    if port and port.isdigit():
                        listen_ports.add(int(port))
        except Exception:
            return []
    return _aggregate_connections(pairs, listen_ports, own, limit)


# ---------------------------------------------------------------- 组装与主循环

def build_payload(static, prev, cur, meminfo, load, uptime, procs, ips):
    total_kb, avail_kb = meminfo
    if total_kb > 0:
        avail_kb = max(0, min(avail_kb, total_kb))
        used_kb = total_kb - avail_kb
        mem_percent = round(used_kb * 100.0 / total_kb, 1)
    else:
        used_kb = 0
        mem_percent = 0.0
    elapsed = cur[0] - prev[0]
    # cpu 段：model/vendor/arch 同级；vendor/arch 取不到时整个键不输出（服务端存 NULL）
    cpu = {"model": static["cpu_model"]}
    if static.get("cpu_vendor"):
        cpu["vendor"] = static["cpu_vendor"]
    if static.get("cpu_arch"):
        cpu["arch"] = static["cpu_arch"]
    cpu["cores"] = static["cores"]
    cpu["percent"] = cpu_percent((prev[1], prev[2]), (cur[1], cur[2]))
    cpu["load"] = load
    return {
        "hostname": static["hostname"],
        "os": static["os"],
        "kernel": static["kernel"],
        "ips": ips,
        "uptime_seconds": uptime,
        "ts": int(time.time()),
        "cpu": cpu,
        "mem": {
            "total_kb": total_kb,
            "used_kb": used_kb,
            "avail_kb": avail_kb,
            "percent": mem_percent,
        },
        "net": {
            "rx_kbps": delta_rate_kbps(prev[3], cur[3], elapsed),
            "tx_kbps": delta_rate_kbps(prev[4], cur[4], elapsed),
        },
        "procs": procs,
        "connections": collect_connections(ips),
        "probe_version": PROBE_VERSION,
    }


def main():
    args = parse_args()
    conf = load_conf(args.conf)
    server = (args.server or conf.get("SERVER") or "").strip().rstrip("/")
    key = (args.key or conf.get("KEY") or "").strip()
    try:
        interval = args.interval if args.interval else int(conf.get("INTERVAL") or DEFAULT_INTERVAL)
    except ValueError:
        interval = DEFAULT_INTERVAL
    if interval < 1:
        interval = 1

    if not server:
        log("缺少服务端地址：请传 --server 或在 %s 中配置 SERVER" % args.conf)
        return 2
    if not key:
        log("缺少探针密钥：请传 --key 或在 %s 中配置 KEY" % args.conf)
        return 2

    static = {
        "hostname": read_hostname(),
        "os": read_os_pretty(),
        "kernel": platform.release(),  # uname -r
        "cpu_model": read_cpu_model(),
        "cpu_vendor": read_cpu_vendor(),
        "cpu_arch": read_cpu_arch(),
        "cores": os.cpu_count() or 1,
    }
    server_host = urllib.parse.urlsplit(server).hostname or ""
    ctx = make_ssl_context()
    log("探针启动：server=%s interval=%ss python=%s" % (server, interval, platform.python_version()))
    log("本机信息：hostname=%s os=%s kernel=%s cores=%d cpu=%s"
        % (static["hostname"], static["os"], static["kernel"], static["cores"], static["cpu_model"]))

    try:
        prev = snapshot()
    except Exception as exc:
        log("初始采集失败：%s: %s（本探针仅支持 Linux，需可读 /proc）" % (type(exc).__name__, exc))
        return 1

    ok_log_ts = 0.0  # 常规成功日志节流：最多每 300 秒一行
    while True:
        time.sleep(0.5 if args.once else interval)  # 先睡再采，保证差分窗口有效
        try:
            cur = snapshot()
            payload = build_payload(
                static, prev, cur,
                read_meminfo(), read_loadavg(), read_uptime(),
                top_procs(), list_ips(server_host))
            prev = cur
            if args.dry_run:
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            else:
                ok, detail = post_payload(server, key, payload, ctx)
                if ok:
                    if time.monotonic() - ok_log_ts >= 300:
                        log("上报成功：%s" % detail)
                        ok_log_ts = time.monotonic()
                else:
                    log("上报失败：%s" % detail)
        except Exception as exc:  # 单次失败仅跳过本轮，绝不中断主循环
            log("采集异常（跳过本轮）：%s: %s" % (type(exc).__name__, exc))
        if args.once:
            break
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("收到中断信号，退出")
        sys.exit(0)
