#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LMonitorServer macOS 探针（launchd 常驻，macOS 12+ 通用）。

每 5 秒采集一次本机指标并 POST 到 LMonitorServer 服务端 /api/ingest（X-Probe-Key 头鉴权）。
上报 payload 严格遵守 docs/architecture.md 第 4.4 节冻结契约，字段名一字不差。

数据来源（macOS 没有 /proc，全部走 sysctl / ps / netstat / vm_stat）：
  CPU%    ps -A -o %cpu 求和后除以核数（瞬时快照，macOS 无累计 tick 可差分）
  load    os.getloadavg()（macOS 支持 getloadavg(3)），sysctl vm.loadavg 兜底
  核数    sysctl -n hw.ncpu          型号 sysctl -n machdep.cpu.brand_string
  CPU 厂家 sysctl -n machdep.cpu.vendor（Intel 为 GenuineIntel），Apple Silicon 兜底 Apple
  CPU 架构 platform.machine()（Intel 为 x86_64，Apple Silicon 为 arm64，保留原值）
  内存    sysctl -n hw.memsize 得总字节 -> KB；
          vm_stat 解析 page size 与 free/inactive 页 -> avail_kb；
          used = total - avail（ps -A -o rss 之和仅作 vm_stat 失效时的兜底）
  网速    netstat -ib 各接口 <Link#> 行字节差分 -> kbps（kilobits/s）
  uptime  sysctl -n kern.boottime 换算
  进程    ps aux 按 %CPU 降序取 Top5
  静态    hostname / sw_vers -productName + -productVersion / uname -r / ifconfig 各接口 IPv4

仅用 Python 标准库（urllib/ssl/subprocess 等），无第三方依赖；
服务端为自签 HTTPS 证书，必须跳过校验（ssl._create_unverified_context）。

用法：
  lmonitorserver-probe.py                          # 读取 /etc/lmonitorserver-probe.conf，循环上报
  lmonitorserver-probe.py --server URL --key KEY   # 命令行覆盖配置
  lmonitorserver-probe.py --once --dry-run         # 采一轮并打印 payload（自检，不发送）

自检（任意 macOS 机器，无需 root）：
  python3 -m py_compile lmonitorserver-probe.py
  python3 lmonitorserver-probe.py --server https://127.0.0.1 --key test --once
"""

import argparse
import ipaddress
import json
import os
import platform
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PROBE_NAME = "lmonitorserver-probe-macos"
VERSION = "1.0"
# 探针版本（v2.0 可选上报字段 probe_version）
PROBE_VERSION = "2.0.0"
DEFAULT_CONF = "/etc/lmonitorserver-probe.conf"
DEFAULT_INTERVAL = 5
INGEST_PATH = "/api/ingest"
HTTP_TIMEOUT = 10
# vm_stat 首行：Mach Virtual Memory Statistics: (page size of 4096 bytes)
VM_STAT_PAGE_RE = re.compile(r"page size of (\d+) bytes")
# vm_stat 正文：Pages free:  17532.
VM_STAT_PAGES_RE = re.compile(r"^Pages ([a-z ]+):\s+(\d+)\.")
# sysctl kern.boottime: { sec = 1795841677, usec = 783317 } Sat Nov 28 ...
BOOTTIME_RE = re.compile(r"sec\s*=\s*(\d+)")
# ifconfig：\tinet 192.168.1.5 netmask 0xffffff00 broadcast ...
INET_RE = re.compile(r"^\s+inet\s+(\d+\.\d+\.\d+\.\d+)\s+netmask\s+(\S+)")
# ifconfig 的 netmask 是十六进制 0xffffff00
NETMASK_HEX_RE = re.compile(r"^0x([0-9a-fA-F]{8})$")


def log(msg):
    """单行日志输出到 stderr（launchd 的 StandardErrorPath 会收进日志文件）。"""
    print("%s [%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), PROBE_NAME, msg),
          file=sys.stderr, flush=True)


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
        description="LMonitorServer macOS 探针：每 5 秒采集指标并推送到服务端 /api/ingest")
    parser.add_argument("--conf", default=DEFAULT_CONF,
                        help="配置文件路径（默认 %(default)s）")
    parser.add_argument("--server", help="服务端地址，如 https://192.0.2.10（覆盖配置文件）")
    parser.add_argument("--key", help="探针密钥（覆盖配置文件）")
    parser.add_argument("--interval", type=int, help="采集间隔秒（默认 5）")
    parser.add_argument("--once", action="store_true",
                        help="只采集上报一轮后退出（自检/联调用，同时把 payload 打印到 stdout）")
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


def sysctl(name, timeout=10):
    """sysctl -n <name>，返回去空白文本。"""
    return run_cmd(["sysctl", "-n", name], timeout=timeout).strip()


def read_cores():
    """核心数：sysctl -n hw.ncpu，失败退回 os.cpu_count()。"""
    try:
        cores = int(sysctl("hw.ncpu"))
        if cores > 0:
            return cores
    except Exception:
        pass
    return os.cpu_count() or 1


def read_cpu_model():
    """CPU 型号：sysctl -n machdep.cpu.brand_string（Intel/Apple Silicon 均有）。"""
    try:
        model = sysctl("machdep.cpu.brand_string")
        if model:
            return model[:80]
    except Exception:
        pass
    return "unknown"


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
    """CPU 厂家：sysctl machdep.cpu.vendor（Intel 得 GenuineIntel）；
    取不到时若 machine 为 arm64 判为 Apple Silicon；仍取不到返回空串（不输出 vendor 键）。
    """
    try:
        vendor = normalize_cpu_vendor(sysctl("machdep.cpu.vendor"))
        if vendor:
            return vendor
    except Exception:
        pass
    try:
        if (platform.machine() or "").lower() == "arm64":
            return "Apple"
    except Exception:
        pass
    return ""


def read_cpu_arch():
    """CPU 架构：platform.machine()；Apple Silicon 返回 arm64 时保留原值（不改写为 aarch64）。"""
    try:
        return (platform.machine() or "").strip()[:32]
    except Exception:
        return ""


def read_cpu_percent(cores):
    """整机 CPU 使用率百分比。

    macOS 没有 /proc/stat 的累计 tick，做差分得自己维护跨轮采样状态；
    这里用 `ps -A -o %cpu` 把所有进程的 %CPU 相加再除以核数——ps 的 %CPU
    以单核为 100%，全进程求和即"忙碌核数"，除以核数得到整机占用率。
    每轮都是独立瞬时快照，无跨轮状态，单次失败也不影响下一轮；求和理论上限
    为 cores*100，先钳位再折算，避免个别进程读数异常把整体拉爆。
    """
    total = 0.0
    for line in run_cmd(["ps", "-A", "-o", "%cpu"]).splitlines()[1:]:  # 跳过表头
        line = line.strip()
        if not line:
            continue
        try:
            total += float(line)
        except ValueError:
            continue
    if total < 0:
        total = 0.0
    total = min(total, cores * 100.0)
    return round(total / cores, 1)


def read_loadavg():
    """load -> [load1, load5, load15]，os.getloadavg() 优先，sysctl vm.loadavg 兜底。"""
    try:
        return [round(float(x), 2) for x in os.getloadavg()]
    except (OSError, AttributeError):
        pass
    try:
        values = [float(x) for x in sysctl("vm.loadavg").strip("{} \t").split()[:3]]
        if len(values) == 3:
            return [round(v, 2) for v in values]
    except Exception:
        pass
    return [0.0, 0.0, 0.0]


def read_meminfo():
    """-> (total_kb, avail_kb)。

    total: sysctl -n hw.memsize（字节）/ 1024。
    avail: vm_stat 的 Pages free + Pages inactive，乘以 vm_stat 首行的 page size；
           与 Activity Monitor 的"可用内存"口径一致（free + 可回收的 inactive）。
    used 在组装 payload 时取 total - avail（架构约定）。`ps -A -o rss` 求和会漏算
    共享页、也不含内核/压缩内存，与 vm_stat 口径不同，因此只在 vm_stat 解析
    失败时用它兜底，两者不叠加。
    """
    total_kb = 0
    try:
        total_kb = int(sysctl("hw.memsize")) // 1024
    except Exception:
        total_kb = 0

    avail_kb = 0
    page_size = 0
    free_pages = 0
    inactive_pages = 0
    try:
        lines = run_cmd(["vm_stat"]).splitlines()
        if lines:
            match = VM_STAT_PAGE_RE.search(lines[0])
            if match:
                page_size = int(match.group(1))
        for line in lines[1:]:
            match = VM_STAT_PAGES_RE.match(line.strip())
            if not match:
                continue
            label, pages = match.group(1), int(match.group(2))
            if label == "free":
                free_pages = pages
            elif label == "inactive":
                inactive_pages = pages
        if page_size > 0:
            avail_kb = (free_pages + inactive_pages) * page_size // 1024
    except Exception:
        avail_kb = 0

    if avail_kb <= 0 and total_kb > 0:
        # vm_stat 不可用时的兜底：ps rss 总和近似已用内存
        try:
            rss_kb = 0
            for line in run_cmd(["ps", "-A", "-o", "rss"]).splitlines()[1:]:
                line = line.strip()
                if not line:
                    continue
                try:
                    rss_kb += int(line)
                except ValueError:
                    continue
            avail_kb = max(0, total_kb - rss_kb)
        except Exception:
            avail_kb = 0

    if total_kb > 0:
        avail_kb = max(0, min(avail_kb, total_kb))
    return total_kb, avail_kb


def read_net_bytes():
    """`netstat -ib` -> (rx_bytes, tx_bytes)，排除回环 lo0。

    每张网卡会出现多行（<Link#> 行 + 各协议地址行），只有 <Link#> 行带完整
    收发计数，其它行的计数列可能是 "-"，所以只累加 Network 列以 "<Link" 开头的行，
    避免同一网卡被重复计数。
    列顺序：Name Mtu Network [Address] Ipkts Ierrs Ibytes Opkts Oerrs Obytes Coll
    Address 列可能为空（如 gif0/lo0 这类无 MAC 的接口），但 Ibytes 恒为从行尾
    数第 5 列、Obytes 恒为从行尾数第 2 列（最后 1 列是 Coll），两种行都适用。
    """
    rx = tx = 0
    for line in run_cmd(["netstat", "-ib"]).splitlines()[1:]:
        fields = line.split()
        if len(fields) < 10 or not fields[2].startswith("<Link"):
            continue
        if fields[0].rstrip("*") == "lo0":  # 关机态接口名带 "*" 后缀
            continue
        try:
            rx += int(fields[-5])  # Ibytes
            tx += int(fields[-2])  # Obytes
        except ValueError:
            continue
    return rx, tx


def read_uptime():
    """sysctl -n kern.boottime -> 运行秒数。"""
    try:
        match = BOOTTIME_RE.search(sysctl("kern.boottime"))
        if match:
            return max(0, int(time.time() - int(match.group(1))))
    except Exception:
        pass
    return 0


def read_hostname():
    try:
        name = socket.gethostname()
        if name:
            return name
    except OSError:
        pass
    return "unknown"


def read_os_pretty():
    """sw_vers -> "macOS 26.7.3"（取不到时退回 Darwin 内核版本）。"""
    try:
        name = run_cmd(["sw_vers", "-productName"]).strip()
        version = run_cmd(["sw_vers", "-productVersion"]).strip()
        if name:
            return ("%s %s" % (name, version)).strip()[:80]
    except Exception:
        pass
    return "macOS"


def netmask_to_prefix(mask):
    """netmask -> 前缀长度。macOS 给 0xffffff00，兼容 24 与 255.255.255.0。"""
    if mask.isdigit():
        return max(0, min(32, int(mask)))
    match = NETMASK_HEX_RE.match(mask)
    if match:
        return bin(int(match.group(1), 16)).count("1")
    if "." in mask:
        try:
            return sum(bin(int(part)).count("1") for part in mask.split("."))
        except ValueError:
            pass
    return 32


def list_ips(server_host):
    """IPv4 地址列表，元素格式如 "en0 (192.168.1.5/24)"（跳过 lo0）。

    `ifconfig` 每个接口一个无缩进的 "ifname: flags=..." 头行，随后是缩进的
    "inet <ip> netmask <hex> broadcast <ip>" 明细行（一个接口可能有多个别名地址）。
    解析失败时退化为 UDP connect 探测出接口地址（无网卡名，仅保底）。
    """
    ips = []
    try:
        ifname = ""
        for line in run_cmd(["ifconfig"]).splitlines():
            if line and not line[0].isspace():  # 接口头行
                ifname = line.split(":", 1)[0].strip()
                continue
            match = INET_RE.match(line)
            if not match or not ifname or ifname == "lo0":
                continue
            item = "%s (%s/%d)" % (ifname, match.group(1),
                                   netmask_to_prefix(match.group(2)))
            if item not in ips:
                ips.append(item)
    except Exception:
        pass
    if ips:
        return ips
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
    """ps aux 按 %CPU 降序取 Top5（契约 4.4 procs 字段）。

    macOS 的 ps aux 列序与 Linux 一致：
      USER PID %CPU %MEM VSZ RSS TT STAT STARTED TIME COMMAND
    STAT 形如 "Rs"/"S+"，取首字母作为契约里的 state。
    """
    procs = []
    for line in run_cmd(["ps", "aux"]).splitlines()[1:]:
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
    """差分基准采样 -> (mono_ts, rx_bytes, tx_bytes)。

    CPU 用 ps 瞬时快照，不需要基准；只有网速依赖字节差分的采样窗口。
    """
    rx, tx = read_net_bytes()
    return (time.monotonic(), rx, tx)


def delta_rate_kbps(prev_bytes, cur_bytes, elapsed_s):
    """字节差分 -> kbps（kilobits/s）= delta_bytes * 8 / elapsed / 1000。"""
    if elapsed_s <= 0:
        return 0.0
    delta = cur_bytes - prev_bytes
    if delta < 0:  # 计数器清零（网卡重置/接口 enum 变化）不产生负速率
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


# ---------------------------------------------------------------- 组装与主循环

# ---------------------------------------------------------------- 连接采集（v1.6 正/反链图）

def _split_ep(token, sep="."):
    tok = (token or "").strip()
    if not tok:
        return "", None
    if tok.startswith("["):
        i = tok.rfind("]")
        if i > 0:
            addr = tok[1:i]
            rest = tok[i + 1:]
            port = rest[1:] if rest[:1] in (".", ":") else rest
            return addr, port
    i = tok.rfind(sep)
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
    """macOS：netstat -an -p tcp 采集 ESTABLISHED 连接并按 (对端IP, 方向) 聚合；失败返回 []。"""
    own = set(own_ips or [])
    try:
        text = subprocess.run(
            ["netstat", "-an", "-p", "tcp"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=6
        ).stdout.decode("utf-8", "ignore")
    except Exception:
        return []
    pairs = []
    listen_ports = set()
    for line in text.splitlines():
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
    return _aggregate_connections(pairs, listen_ports, own, limit)


def build_payload(static, prev, cur, meminfo, load, uptime, procs, ips, cpu_percent):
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
    cpu["percent"] = cpu_percent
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
            "rx_kbps": delta_rate_kbps(prev[1], cur[1], elapsed),
            "tx_kbps": delta_rate_kbps(prev[2], cur[2], elapsed),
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
        "cores": read_cores(),
    }
    server_host = urllib.parse.urlsplit(server).hostname or ""
    ctx = make_ssl_context()
    log("探针启动：server=%s interval=%ss python=%s" % (server, interval, platform.python_version()))
    log("本机信息：hostname=%s os=%s kernel=%s cores=%d cpu=%s"
        % (static["hostname"], static["os"], static["kernel"], static["cores"], static["cpu_model"]))

    try:
        prev = snapshot()
    except Exception as exc:
        log("初始采集失败：%s: %s（本探针仅支持 macOS，需可执行 sysctl/ps/netstat）"
            % (type(exc).__name__, exc))
        return 1

    ok_log_ts = 0.0  # 常规成功日志节流：最多每 300 秒一行
    while True:
        time.sleep(0.5 if args.once else interval)  # 先睡再采，保证网速差分窗口有效
        try:
            cur = snapshot()
            payload = build_payload(
                static, prev, cur,
                read_meminfo(), read_loadavg(), read_uptime(),
                top_procs(), list_ips(server_host), read_cpu_percent(static["cores"]))
            prev = cur
            # --dry-run 只打印不发送；--once 也打印 payload，便于本机自检看采集结果
            if args.dry_run or args.once:
                print(json.dumps(payload, indent=2, ensure_ascii=False))
            if not args.dry_run:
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
