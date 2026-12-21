"""探针远程管理（FR-B19～B28）：预检查、批量安装/升级/卸载、进度与取消、WinRM 引导。

Linux 走 SSH（paramiko）：上传 install.sh 与探针文件，密钥写入 0600 临时文件、
通过 `--key-file` 传入，绝不出现在命令行/日志；Windows 走 PowerShell Remoting（pywinrm）：
文件经 WinRM 分块写入临时目录，probe.conf 由安装脚本以受限 ACL 落地。

任务模型：1 个父任务 + N 个子项；并发默认 3，单台超时 120s；同一服务器同一时刻只允许
一个任务（OPS_E_BUSY）。取消为“尽力而为”：已开始的单台不强制中断，不再派发新目标。
"""
import asyncio
import hashlib
import json
import os
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from . import audit, remote
from .auth import require_admin, require_user
from .config import get as cfg_get
from .credentials import credential_secret, mark_used
from .db import get_db
from .servers import PUBLIC_BASE

router = APIRouter(prefix="/api/ops/probe", tags=["probe"])

PROBE_DIR = os.environ.get("LMONITORERSERVER_PROBES",
                           os.environ.get("LMONITORSERVER_PROBES",
                                          "/opt/lmonitorserver/probes"))
LINUX_TYPES = ("openeuler", "ubuntu", "centos")
ACTIONS = ("install", "upgrade", "uninstall", "precheck")
MIN_DISK_MB = 50
_runners = {}
RUNNER_STATUS = ("queued", "running")


class PrecheckBody(BaseModel):
    server_ids: list[int]
    action: str = "install"


class TaskBody(BaseModel):
    action: str
    server_ids: list[int]
    version: str = ""
    concurrency: int | None = None


def _method(server_type):
    if server_type == "windows":
        return "winrm"
    if server_type in LINUX_TYPES:
        return "ssh"
    return None


def _probe_file(platform):
    name = {"linux": ("linux", "lmonitorserver-probe.py"),
            "windows": ("windows", "lmonitorserver-probe.ps1"),
            "macos": ("macos", "lmonitorserver-probe.py")}[platform]
    return os.path.join(PROBE_DIR, name[0], name[1])


def _install_script(platform):
    name = {"linux": ("linux", "install.sh"),
            "windows": ("windows", "install.ps1")}[platform]
    return os.path.join(PROBE_DIR, name[0], name[1])


def target_version():
    text = _read_text(_probe_file("linux")) or _read_text(_probe_file("windows"))
    return remote.parse_probe_version(text) or "unknown"


def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def _read_bytes(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return b""


def _sanitize(text, secret=None):
    """日志脱敏：48 位十六进制密钥、password/token 赋值一律打码（NFR-5/FR-B28）。"""
    value = text or ""
    value = re.sub(r"[0-9a-fA-F]{48}", "****", value)
    value = re.sub(r"(?i)(password|passwd|token|secret)\s*[:=]\s*\S+", r"\1=****", value)
    if secret:
        for key in ("password", "private_key", "passphrase"):
            raw = secret.get(key)
            if raw and len(raw) >= 4:
                value = value.replace(raw, "****")
    return value[:4000]


def _server(server_id):
    row = get_db().execute("SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="服务器 %s 不存在" % server_id)
    return row


def _server_dict(row):
    return {"id": row["id"], "name": row["name"], "ip": row["ip"]}


def _fail_task(task_id, message):
    db = get_db()
    now = int(time.time())
    row = db.execute("SELECT created_at FROM probe_tasks WHERE id = ?", (task_id,)).fetchone()
    db.execute("UPDATE probe_tasks SET status = 'failed', finished_at = ? WHERE id = ?",
               (now, task_id))
    db.execute("UPDATE probe_task_items SET status = 'failed', step = 'error', "
               "error_code = 'OPS_E_PRECHECK', finished_at = ? WHERE task_id = ? "
               "AND status IN ('queued','running')", (now, task_id))
    db.execute("UPDATE probe_task_items SET log = COALESCE(log, '') || ? WHERE task_id = ?",
               (message + "\n", task_id))
    db.commit()
    # 任务级审计回填，避免 started 永久停留在“进行中”（P3-R08）
    audit.finish(task_id, max(0, now - int(row["created_at"] or now)), result="failed",
                 detail="任务结束：failed（%s）" % (message or "")[:180])


def _finish_task_audit(task_id, status, success, total):
    """任务结束时回填创建时写入的那条 started 审计（P3-R08）。"""
    db = get_db()
    row = db.execute("SELECT created_at, finished_at FROM probe_tasks WHERE id = ?",
                     (task_id,)).fetchone()
    if row is None:
        return
    end = int(row["finished_at"] or time.time())
    duration = max(0, end - int(row["created_at"] or end))
    result = "success" if status == "success" else "failed"
    audit.finish(task_id, duration, result=result,
                 detail="任务结束：%s（成功 %d/%d）" % (status, success, total))


def recover_interrupted_tasks():
    """进程重启后把中断的任务落成失败：内存中的协程已丢失，不能留在 running 卡住目标机。"""
    db = get_db()
    rows = db.execute("SELECT id FROM probe_tasks WHERE status IN ('queued','running')"
                      ).fetchall()
    now = int(time.time())
    for row in rows:
        db.execute("UPDATE probe_tasks SET status = 'failed', finished_at = ? WHERE id = ?",
                   (now, row["id"]))
        db.execute("UPDATE probe_task_items SET status = 'failed', step = 'error', "
                   "error_code = 'OPS_E_PRECHECK', finished_at = ? WHERE task_id = ? "
                   "AND status IN ('queued','running')", (now, row["id"]))
        db.execute("UPDATE probe_task_items SET log = COALESCE(log, '') || ? WHERE task_id = ?",
                   ("服务重启导致任务中断，请重新发起\n", row["id"]))
    db.commit()
    # 中断任务的 started 审计也要落结果，避免审计页长期显示“进行中”（P3-R08）
    for row in rows:
        _finish_task_audit(row["id"], "failed", 0, 0)
    return len(rows)


@router.get("/versions")
def versions(request: Request):
    require_admin(request)
    target = target_version()
    platforms = []
    for platform in ("linux", "windows"):
        probe_path = _probe_file(platform)
        platforms.append({
            "platform": platform,
            "version": remote.parse_probe_version(_read_text(probe_path)) or "unknown",
            "available": os.path.isfile(probe_path),
            "size_bytes": os.path.getsize(probe_path) if os.path.isfile(probe_path) else 0,
            "installer": os.path.basename(_install_script(platform)),
        })
    return {"target_version": target,
            "versions": [{"version": target, "latest": True}],
            "platforms": platforms,
            "methods": {"linux": "ssh", "windows": "winrm"},
            "public_base": PUBLIC_BASE}


# ---------------------------------------------------------------- 预检查
def _check(name, ok, message, warn=False):
    return {"name": name, "status": "ok" if ok else ("warn" if warn else "failed"),
            "message": message}


def _precheck_linux(server, secret, action):
    checks = []
    ok, elapsed, error = remote.tcp_check(server["ip"], remote.SSH_PORT, timeout=4)
    checks.append(_check("tcp", ok, "SSH 22 端口可达（%dms）" % elapsed if ok else
                         "SSH 端口不可达：%s" % error))
    if not ok:
        return checks, None, None, "OPS_E_UNREACHABLE"
    try:
        client = remote.ssh_open(server, secret, timeout=10)
    except remote.OpsError as exc:
        checks.append(_check("auth", False, exc.message))
        return checks, None, None, exc.code
    checks.append(_check("auth", True, "SSH 认证成功（%s）" % secret["username"]))
    try:
        code, out, _ = remote.ssh_exec(client, "sudo -n true", timeout=10)
        if code == 0:
            checks.append(_check("privilege", True, "sudo 免密可用"))
        elif secret.get("password"):
            checks.append(_check("privilege", True, "sudo 需要密码，已保存密码可用于提权"))
        else:
            checks.append(_check("privilege", False, "无 sudo 权限且未保存密码，无法安装"))
        code, out, _ = remote.ssh_exec(
            client, "df -Pm /opt 2>/dev/null | awk 'NR==2{print $4}'", timeout=10)
        free_mb = int(out.strip() or 0) if out.strip().isdigit() else -1
        checks.append(_check("disk", free_mb < 0 or free_mb >= MIN_DISK_MB,
                             "可用空间 %s MB（要求 ≥ %dMB）" % (free_mb, MIN_DISK_MB)))
        code, out, _ = remote.ssh_exec(client, "uname -m", timeout=10)
        arch = out.strip() or "unknown"
        checks.append(_check("arch", True, "CPU 架构 %s" % arch))
        code, out, _ = remote.ssh_exec(client, "cat /etc/os-release 2>/dev/null | head -2",
                                       timeout=10)
        os_text = out.strip().replace("\n", " ")
        expected = {"ubuntu": "ubuntu", "openeuler": "openeuler", "centos": "centos"}
        matched = expected.get(server["type"], "") in os_text.lower()
        checks.append(_check("os", bool(os_text.strip()), "系统信息：%s" % (os_text or "未知"),
                             warn=not matched))
        if os_text and not matched:
            checks[-1]["message"] += "（与登记类型 %s 不一致，请确认）" % server["type"]
        installed_version = remote.parse_probe_version(
            remote.ssh_read_text(client, remote.PROBE_LINUX_PATH))
        checks.append(_check("probe", True,
                             ("已安装探针版本 %s" % installed_version) if installed_version
                             else "未安装探针"))
        failed = [c for c in checks if c["status"] == "failed"]
        return checks, client, installed_version, (failed[0]["name"].upper()
                                                   if failed else None)
    except Exception as exc:
        checks.append(_check("check", False, "预检查失败：%s" % str(exc)[:160]))
        remote.ssh_close(client)
        return checks, None, None, "OPS_E_PRECHECK"


def _precheck_windows(server, secret, action):
    checks = []
    for port in (remote.WINRM_HTTPS, remote.WINRM_HTTP):
        ok, elapsed, error = remote.tcp_check(server["ip"], port, timeout=3)
        checks.append(_check("tcp_%d" % port, ok,
                             "%d 端口可达（%dms）" % (port, elapsed) if ok
                             else "%d 端口不可达：%s" % (port, error), warn=(port == 5986)))
    try:
        session, scheme = remote.winrm_open(server, secret, timeout=15)
    except remote.OpsError as exc:
        checks.append(_check("winrm", False, exc.message))
        return checks, None, None, exc.code
    checks.append(_check("winrm", True, "WinRM 可用（%s）" % scheme))
    try:
        code, out, _ = remote.winrm_ps(session, (
            "@(($([Security.Principal.WindowsPrincipal]"
            "[Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole("
            "[Security.Principal.WindowsBuiltInRole]::Administrator)),"
            "(Get-PSDrive C).Free,"
            "((Get-CimInstance Win32_OperatingSystem).Caption),"
            "($env:PROCESSOR_ARCHITECTURE)) | ForEach-Object { \"$_\" }"))
        values = [line.strip() for line in out.splitlines() if line.strip()]
        is_admin = values[0].lower().startswith("true") if values else False
        checks.append(_check("privilege", is_admin, "远程账号具有管理员权限" if is_admin
                             else "远程账号不是管理员，无法安装计划任务"))
        free_mb = int(values[1]) // (1024 * 1024) if len(values) > 1 and values[1].isdigit() else -1
        checks.append(_check("disk", free_mb < 0 or free_mb >= MIN_DISK_MB,
                             "C 盘可用 %s MB（要求 ≥ %dMB）" % (free_mb, MIN_DISK_MB)))
        checks.append(_check("os", len(values) > 2, "系统：%s" % (values[2] if len(values) > 2
                                                                 else "未知")))
        if len(values) > 3:
            checks.append(_check("arch", True, "架构 %s" % values[3]))
        installed_version = remote.parse_probe_version(remote.winrm_get_text(
            session, r"C:\ProgramData\LMonitorServer\lmonitorserver-probe.ps1"))
        checks.append(_check("probe", True,
                             ("已安装探针版本 %s" % installed_version) if installed_version
                             else "未安装探针"))
        failed = [c for c in checks if c["status"] == "failed"]
        return checks, session, installed_version, (failed[0]["name"].upper()
                                                    if failed else None)
    except Exception as exc:
        checks.append(_check("check", False, "预检查失败：%s" % str(exc)[:160]))
        return checks, None, None, "OPS_E_PRECHECK"


def _precheck_one(server, action):
    method = _method(server["type"])
    item = {"server_id": server["id"], "name": server["name"], "ip": server["ip"],
            "type": server["type"], "method": method, "action": action}
    if method is None:
        item.update({"ok": False, "code": "OPS_E_PRECHECK", "current_version": None,
                     "target_version": target_version(),
                     "checks": [_check("type", False, "该类型服务器不支持探针远程管理")]})
        return item
    try:
        secret = credential_secret(server["id"])
    except ValueError as exc:
        secret = None
        decrypt_error = "凭据无法解密（secret.key 可能已变更）：%s" % exc
    else:
        decrypt_error = None
    if secret is None:
        item.update({"ok": False, "code": "OPS_E_NO_CREDENTIAL", "current_version": None,
                     "target_version": target_version(),
                     "checks": [_check("credential", False,
                                       decrypt_error or
                                       "未配置凭据，请先在服务器详情中保存运维账号")]})
        return item
    try:
        if method == "ssh":
            checks, client, current, failed = _precheck_linux(server, secret, action)
            if client is not None:
                remote.ssh_close(client)
        else:
            checks, session, current, failed = _precheck_windows(server, secret, action)
        failed_checks = [c for c in checks if c["status"] == "failed"]
        item.update({
            "ok": not failed_checks,
            "passed": not failed_checks,
            "code": None if not failed_checks else
                    (failed if failed and failed.startswith("OPS_") else "OPS_E_PRECHECK"),
            "error_code": None if not failed_checks else
                    (failed if failed and failed.startswith("OPS_") else "OPS_E_PRECHECK"),
            "message": "预检查通过" if not failed_checks else
                       next((c["message"] for c in checks if c["status"] == "failed"), "预检查未通过"),
            "current_version": current,
            "target_version": target_version(),
            "checks": checks,
        })
        mark_used(server["id"], "ok" if not failed_checks else "precheck_failed")
        return item
    except remote.OpsError as exc:
        item.update({"ok": False, "code": exc.code, "current_version": None,
                     "target_version": target_version(),
                     "checks": [_check("connect", False, exc.message)]})
        return item
    except Exception as exc:
        item.update({"ok": False, "code": "OPS_E_PRECHECK", "current_version": None,
                     "target_version": target_version(),
                     "checks": [_check("connect", False, "预检查异常：%s" % str(exc)[:160])]})
        return item


@router.post("/precheck")
async def precheck(body: PrecheckBody, request: Request):
    require_admin(request)
    if body.action not in ACTIONS:
        raise HTTPException(status_code=400, detail="action 只能是 install/upgrade/uninstall")
    if not body.server_ids:
        raise HTTPException(status_code=400, detail="请至少选择一台服务器")
    servers = [_server(server_id) for server_id in body.server_ids[:100]]
    semaphore = asyncio.Semaphore(5)

    async def run(server):
        async with semaphore:
            return await asyncio.to_thread(_precheck_one, server, body.action)

    items = await asyncio.gather(*[run(server) for server in servers])
    for item in items:
        item.setdefault("passed", bool(item.get("ok")))
        item.setdefault("error_code", item.get("code"))
        if not item.get("message"):
            item["message"] = ("预检查通过" if item.get("ok")
                               else next((c.get("message") for c in item.get("checks") or []
                                          if c.get("status") == "failed"), "预检查未通过"))
    return {"items": list(items), "results": list(items),
            "target_version": target_version(),
            "all_ok": all(item["ok"] for item in items)}


# ---------------------------------------------------------------- WinRM 引导
GUIDE_COMMANDS = [
    "# 1) 启用 WinRM 与防火墙规则（管理员 PowerShell）",
    "Enable-PSRemoting -Force",
    "",
    "# 2) 工作组环境：把监控服务器加入受信任主机（域环境不需要）",
    'Set-Item WSMan:\\localhost\\Client\\TrustedHosts -Value "<LMonitorServer-IP>" -Force',
    "",
    "# 3) 如确需 Basic（仅限受控内网，建议配合 HTTPS/来源 IP 限制）",
    'winrm set winrm/config/service/auth \'@{Basic="true"}\'',
    "",
    "# 4) 验证",
    "Test-WSMan -ComputerName <目标IP>",
    "",
    "# 排查：服务与监听",
    "Get-Service WinRM",
    "winrm enumerate winrm/config/listener",
]


def _guide_out(result):
    """补前端需要的 reachable/message 顶层字段（reachable 仅代表“WinRM 已就绪”）。"""
    message = (result.get("wsman") or {}).get("message") or ""
    if result.get("ready"):
        message = message or "WinRM 已就绪，可使用密码凭据远程下发探针"
    result["reachable"] = bool(result.get("ready"))
    result["ok"] = bool(result.get("ready"))
    result["message"] = message or "WinRM 未就绪，请按引导命令在目标机开启"
    return result


def _winrm_passive(server):
    """只做 TCP 探测与引导（无凭据、不认证），GET 无副作用（P4-R22）。"""
    tcp = {}
    for port in (remote.WINRM_HTTP, remote.WINRM_HTTPS):
        ok, elapsed, error = remote.tcp_check(server["ip"], port, timeout=3)
        tcp[str(port)] = {"ok": ok, "elapsed_ms": elapsed, "error": error}
    result = {"server_id": server["id"], "server": _server_dict(server), "tcp": tcp,
              "wsman": {"ok": False, "message": None, "scheme": None},
              "authenticated": False, "admin": False, "ready": False,
              "commands": GUIDE_COMMANDS,
              "notes": ["检测失败时不会回退到 SMB/WMI 等未审计通道",
                        "域环境推荐 Negotiate/Kerberos，不建议 Basic over HTTP"]}
    return result


@router.get("/winrm-guide")
def winrm_guide(request: Request, server_id: int):
    """被动引导：仅 TCP 探测，不使用已存凭据发起连接（P4-R22）。"""
    require_admin(request)
    server = _server(server_id)
    if server["type"] != "windows":
        raise HTTPException(status_code=400, detail="仅 Windows 服务器需要 WinRM 引导")
    result = _winrm_passive(server)
    ports = [str(remote.WINRM_HTTPS), str(remote.WINRM_HTTP)]
    open_ports = [p for p in ports if result["tcp"].get(p, {}).get("ok")]
    result["wsman"]["message"] = ("端口 %s 可达；如需验证认证请点击“重新检测”（会写入审计）"
                                 % "/".join(open_ports)) if open_ports else "WinRM 端口不可达"
    return _guide_out(result)


@router.post("/winrm-guide/verify")
def winrm_verify(request: Request, server_id: int):
    """主动验证：用已存凭据连目标机并写审计（明确的一次显式操作，P4-R22）。"""
    user = require_admin(request)
    server = _server(server_id)
    if server["type"] != "windows":
        raise HTTPException(status_code=400, detail="仅 Windows 服务器需要 WinRM 引导")
    result = _winrm_passive(server)
    note = ""
    try:
        secret = credential_secret(server["id"])
    except ValueError as exc:
        result["wsman"]["message"] = "凭据无法解密：%s" % exc
        note = "凭据解密失败"
        secret = None
    if secret is None:
        if not note:
            result["wsman"]["message"] = "未配置凭据，无法验证 WinRM 认证"
            note = "未配置凭据"
        audit.log("winrm_verify", "failed", user["username"], server, protocol="winrm",
                  source_ip=audit.client_ip(request), detail=note)
        return _guide_out(result)
    try:
        session, scheme = remote.winrm_open(server, secret, timeout=12)
        code, out, _ = remote.winrm_ps(session, (
            "@(($([Security.Principal.WindowsPrincipal]"
            "[Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole("
            "[Security.Principal.WindowsBuiltInRole]::Administrator)),"
            "(Test-WSMan -ComputerName localhost | Out-String)) | ForEach-Object { \"$_\" }"))
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        is_admin = bool(lines) and lines[0].lower().startswith("true")
        result.update({"authenticated": True, "admin": is_admin,
                       "wsman": {"ok": True, "scheme": scheme,
                                 "message": "Test-WSMan 通过（%s）" % scheme},
                       "ready": is_admin})
        audit.log("winrm_verify", "success", user["username"], server, protocol="winrm",
                  source_ip=audit.client_ip(request),
                  detail="WinRM 认证通过（%s，管理员=%s）" % (scheme, is_admin))
    except remote.OpsError as exc:
        result["wsman"]["message"] = exc.message
        if exc.code == "OPS_E_AUTH":
            result["notes"].insert(0, "凭据无效或无远程管理权限：检查账号是否在 Administrators")
        else:
            result["notes"].insert(0, "WinRM 未启用或端口不通：按下方命令在目标机开启后重新检测")
        audit.log("winrm_verify", "failed", user["username"], server, protocol="winrm",
                  source_ip=audit.client_ip(request),
                  detail=("%s %s" % (exc.code, exc.message))[:200])
    return _guide_out(result)


# ---------------------------------------------------------------- 任务
def _task_row(task_id):
    row = get_db().execute("SELECT * FROM probe_tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return row


def _task_payload(task_id):
    task = _task_row(task_id)
    items = get_db().execute(
        "SELECT i.*, s.name AS server_name, s.ip AS server_ip, s.type AS server_type "
        "FROM probe_task_items i LEFT JOIN servers s ON s.id = i.server_id "
        "WHERE i.task_id = ? ORDER BY i.rowid", (task_id,),
    ).fetchall()
    out_items = []
    for item in items:
        logs = (item["log"] or "").splitlines()
        duration_ms = None
        if item["started_at"] and item["finished_at"]:
            duration_ms = int((item["finished_at"] - item["started_at"]) * 1000)
        out_items.append({
            "server_id": item["server_id"], "server_name": item["server_name"],
            "server_ip": item["server_ip"], "server_type": item["server_type"],
            "status": item["status"], "step": item["step"], "progress": item["progress"],
            "from_version": item["from_version"], "to_version": item["to_version"],
            "error_code": item["error_code"],
            "message": (logs[-1] if logs else (item["error_code"] or "")),
            "duration_ms": duration_ms,
            "log": logs,
            "started_at": item["started_at"], "finished_at": item["finished_at"],
        })
    total = len(out_items)
    completed = len([i for i in out_items
                     if i["status"] in ("success", "failed", "canceled")])
    failed = [i for i in out_items if i["status"] == "failed"]
    progress = 100 if task["status"] in ("success", "failed", "canceled") else (
        int(completed * 100 / total) if total else 0)
    payload = {
        "task_id": task["id"], "id": task["id"],
        "action": task["action"], "operator": task["operator"],
        "target_count": task["target_count"], "concurrency": task["concurrency"],
        "status": task["status"], "created_at": task["created_at"],
        "started_at": task["started_at"], "finished_at": task["finished_at"],
        "cancel_requested": bool(task["cancel_requested"]),
        "total": total, "completed": completed,
        "success_count": len([i for i in out_items if i["status"] == "success"]),
        "failed_count": len(failed), "progress": progress,
        "error_code": failed[0]["error_code"] if failed else None,
        "message": failed[0]["message"] if failed else None,
    }
    payload["items"] = out_items
    payload["logs"] = [{"level": "error" if i["status"] == "failed" else "info",
                        "message": "%s: %s" % (i["server_name"] or i["server_id"],
                                               i["message"] or i["status"]),
                        "ts": i["finished_at"] or i["started_at"]}
                       for i in out_items if i["message"]]
    return {"task": payload, **payload}


@router.get("/tasks")
def list_tasks(request: Request, limit: int = 20):
    require_user(request)
    limit = min(50, max(1, limit))
    db = get_db()
    rows = db.execute(
        "SELECT * FROM probe_tasks ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
    ).fetchall()
    counts = {row["task_id"]: row for row in db.execute(
        "SELECT task_id, COUNT(*) AS total, "
        "SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS success_count, "
        "SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed_count, "
        "SUM(CASE WHEN status IN ('success','failed','canceled') THEN 1 ELSE 0 END) AS done "
        "FROM probe_task_items GROUP BY task_id").fetchall()}
    items = []
    for row in rows:
        stat = counts.get(row["id"])
        total = int(stat["total"]) if stat else int(row["target_count"] or 0)
        done = int(stat["done"]) if stat else 0
        items.append({
            "task_id": row["id"], "id": row["id"],
            "action": row["action"], "operator": row["operator"],
            "target_count": row["target_count"], "status": row["status"],
            "total": total,
            "success_count": int(stat["success_count"] or 0) if stat else 0,
            "failed_count": int(stat["failed_count"] or 0) if stat else 0,
            "completed": done,
            "progress": (100 if row["status"] in ("success", "failed", "canceled")
                         else (int(done * 100 / total) if total else 0)),
            "created_at": row["created_at"], "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "cancel_requested": bool(row["cancel_requested"]),
        })
    return {"items": items}


@router.post("/tasks")
async def create_task(body: TaskBody, request: Request):
    user = require_admin(request)
    if body.action not in ("install", "upgrade", "uninstall"):
        raise HTTPException(status_code=400, detail="action 只能是 install/upgrade/uninstall")
    if not body.server_ids:
        raise HTTPException(status_code=400, detail="请至少选择一台服务器")
    servers = [_server(server_id) for server_id in body.server_ids[:100]]
    concurrency = body.concurrency or cfg_get("ops.probe_concurrency")
    if not 1 <= concurrency <= 10:
        raise HTTPException(status_code=400, detail="并发数必须是 1-10")

    db = get_db()
    placeholders = ",".join("?" * len(servers))
    busy = db.execute(
        "SELECT DISTINCT i.server_id FROM probe_task_items i "
        "JOIN probe_tasks t ON t.id = i.task_id "
        "WHERE t.status IN ('queued','running') AND i.server_id IN (%s)" % placeholders,
        [server["id"] for server in servers],
    ).fetchall()
    if busy:
        raise HTTPException(status_code=409,
                            detail="以下服务器已有任务进行中（OPS_E_BUSY）：%s"
                                   % "、".join(str(row["server_id"]) for row in busy))

    task_id = "pt-%s-%s" % (time.strftime("%Y%m%d%H%M%S"), secrets.token_hex(3))
    now = int(time.time())
    db.execute(
        "INSERT INTO probe_tasks (id, action, operator, target_count, concurrency, status, "
        "created_at) VALUES (?, ?, ?, ?, ?, 'queued', ?)",
        (task_id, body.action, user["username"], len(servers), concurrency, now),
    )
    version = body.version or target_version()
    for server in servers:
        meta = db.execute("SELECT probe_version FROM server_meta WHERE server_id = ?",
                          (server["id"],)).fetchone()
        db.execute(
            "INSERT INTO probe_task_items (task_id, server_id, status, step, progress, "
            "from_version, to_version) VALUES (?, ?, 'queued', 'queued', 0, ?, ?)",
            (task_id, server["id"], (meta["probe_version"] if meta else None), version),
        )
    db.commit()
    # P3-R08：创建时只写一条任务级 started 审计（不再按服务器逐条写），
    # 结束时用同一 session_id 回填结果与时长，一次操作对应一条记录。
    audit.log("probe_%s" % body.action, "started", user["username"], protocol="",
              session_id=task_id, source_ip=audit.client_ip(request),
              detail="任务 %s 已创建：目标 %d 台，并发 %d"
                     % (task_id, len(servers), concurrency))
    task = asyncio.get_running_loop().create_task(
        _run_task(task_id, body.action, version, concurrency))
    _runners[task_id] = task

    def _done(finished):
        _runners.pop(task_id, None)
        try:
            exc = finished.exception()
        except asyncio.CancelledError:
            exc = None
        if exc is not None:
            # 后台任务异常不能留下 running/queued 僵尸状态
            _fail_task(task_id, "任务执行异常：%s" % exc)

    task.add_done_callback(_done)
    return {"ok": True, "task_id": task_id, "target_count": len(servers),
            "concurrency": concurrency}


@router.get("/tasks/{task_id}")
def task_detail(task_id: str, request: Request):
    require_user(request)
    return _task_payload(task_id)


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str, request: Request):
    user = require_admin(request)
    row = _task_row(task_id)
    if row["status"] not in RUNNER_STATUS:
        raise HTTPException(status_code=400, detail="任务已结束，无需取消")
    db = get_db()
    db.execute("UPDATE probe_tasks SET cancel_requested = 1 WHERE id = ?", (task_id,))
    db.execute("UPDATE probe_task_items SET status = 'canceled' WHERE task_id = ? "
               "AND status = 'queued'", (task_id,))
    db.commit()
    return {"ok": True, "task_id": task_id, "canceled_by": user["username"],
            "note": "已停止派发新目标；已开始的单台会执行到结束"}


def _item_update(task_id, server_id, **fields):
    if not fields:
        return
    columns = ", ".join("%s = ?" % key for key in fields)
    db = get_db()
    db.execute("UPDATE probe_task_items SET %s WHERE task_id = ? AND server_id = ?" % columns,
               list(fields.values()) + [task_id, server_id])
    db.commit()


def _append_log(task_id, server_id, line):
    db = get_db()
    row = db.execute("SELECT log FROM probe_task_items WHERE task_id = ? AND server_id = ?",
                     (task_id, server_id)).fetchone()
    text = (row["log"] or "") if row else ""
    text = (text + line.strip() + "\n")[-8000:]
    db.execute("UPDATE probe_task_items SET log = ? WHERE task_id = ? AND server_id = ?",
               (text, task_id, server_id))
    db.commit()


class _StepFail(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _step(task_id, server_id, step, progress, message):
    _item_update(task_id, server_id, step=step, progress=progress)
    _append_log(task_id, server_id, "[%s] %s" % (step, message))


def _wait_report(server_id, since, timeout=30):
    """升级/安装后等待探针首次上报（服务端时间戳变化），最多 timeout 秒。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        row = get_db().execute("SELECT last_seen FROM servers WHERE id = ?",
                               (server_id,)).fetchone()
        if row and row["last_seen"] and row["last_seen"] >= since:
            return True
        time.sleep(2)
    return False


def _run_linux(task_id, server, secret, action, version):
    client = remote.ssh_open(server, secret, timeout=15)
    try:
        sftp = client.open_sftp()
        remote_dir = "/tmp/lmonitorserver-ops-%s" % secrets.token_hex(4)
        code, _, _ = remote.ssh_exec(client, "mkdir -p %s && chmod 700 %s"
                                     % (remote_dir, remote_dir), timeout=15)
        if code != 0:
            raise _StepFail("OPS_E_PRECHECK", "无法创建远程临时目录")
        try:
            if action == "uninstall":
                _step(task_id, server["id"], "uninstall", 70, "停止并禁用探针服务")
                script = (
                    "systemctl stop lmonitorserver-probe >/dev/null 2>&1;"
                    "systemctl disable lmonitorserver-probe >/dev/null 2>&1;"
                    "rm -f /etc/systemd/system/lmonitorserver-probe.service "
                    "/etc/lmonitorserver-probe.conf "
                    "/opt/lmonitorserver-probe/lmonitorserver-probe.py;"
                    "systemctl daemon-reload; echo UNINSTALLED"
                )
                code, out, err = remote.ssh_exec_sudo(client, script, secret, timeout=90)
                _append_log(task_id, server["id"],
                            _sanitize((out or "") + (err or ""), secret))
                if code != 0 or "UNINSTALLED" not in out:
                    raise _StepFail("OPS_E_PRECHECK", "卸载失败：%s" % err.strip()[:200])
                _step(task_id, server["id"], "verify", 90, "已删除探针文件与配置（保留登记与历史）")
                return True, "探针已卸载"
            key = server.get("key_plain")
            if not key:
                raise _StepFail("OPS_E_PRECHECK", "本次任务未生成可用探针密钥，请重试")
            install_path = os.path.join(remote_dir, "install.sh")
            # 与 install.sh 同目录同名，安装脚本才会优先用本地上传的探针（不依赖回源下载）
            probe_path = os.path.join(remote_dir, "lmonitorserver-probe.py")
            key_path = os.path.join(remote_dir, "probe.key")
            _step(task_id, server["id"], "upload", 40, "上传安装脚本、探针与密钥文件（0600）")
            remote.ssh_put(sftp, _read_bytes(_install_script("linux")), install_path, 0o700)
            remote.ssh_put(sftp, _read_bytes(_probe_file("linux")), probe_path, 0o600)
            remote.ssh_put(sftp, (key + "\n").encode(), key_path, 0o600)
            _step(task_id, server["id"], action, 60,
                  "执行 %s（密钥经 --key-file 传递，不落在命令行）" % action)
            command = ("cd %s && bash install.sh --server %s --key-file %s"
                       % (remote_dir, PUBLIC_BASE, key_path))
            code, out, err = remote.ssh_exec_sudo(client, command, secret, timeout=180)
            log = _sanitize((out or "") + "\n" + (err or ""), secret)
            _append_log(task_id, server["id"], log)
            if code != 0:
                raise _StepFail("OPS_E_PRECHECK" if code != 1 else "OPS_E_PRECHECK",
                                "安装脚本执行失败（退出码 %d）" % code)
            _step(task_id, server["id"], "verify", 90, "校验服务状态与首次上报")
            code, out, _ = remote.ssh_exec(client,
                                           "systemctl is-active lmonitorserver-probe", timeout=20)
            if "active" not in out:
                raise _StepFail("OPS_E_PRECHECK", "服务未处于 active 状态：%s" % out.strip())
            if not _wait_report(server["id"], int(time.time()) - 10, timeout=35):
                raise _StepFail("OPS_E_PRECHECK", "30 秒内未收到探针上报，请查看目标机日志")
            return True, "探针已%s" % ("升级" if action == "upgrade" else "安装")
        finally:
            remote.ssh_exec(client, "rm -rf %s" % remote_dir, timeout=15)
            try:
                sftp.close()
            except Exception:
                pass
    finally:
        remote.ssh_close(client)


def _run_windows(task_id, server, secret, action, version):
    session, scheme = remote.winrm_open(server, secret, timeout=20)
    remote_dir = r"C:\Windows\Temp\lmonitorserver-ops-%s" % secrets.token_hex(4)
    remote.winrm_ps(session, "New-Item -ItemType Directory -Force -Path '%s' | Out-Null"
                    % remote_dir)
    if action == "uninstall":
        _step(task_id, server["id"], "uninstall", 70, "停止并删除计划任务与探针目录")
        script = (
            "schtasks /End /TN LMonitorServerProbe 2>$null | Out-Null;"
            "schtasks /Delete /TN LMonitorServerProbe /F 2>$null | Out-Null;"
            "Start-Sleep -Seconds 1;"
            "if (Test-Path 'C:\\ProgramData\\LMonitorServer') "
            "{ Remove-Item -LiteralPath 'C:\\ProgramData\\LMonitorServer' -Recurse -Force };"
            "'UNINSTALLED'"
        )
        code, out, err = remote.winrm_ps(session, script, timeout=120)
        _append_log(task_id, server["id"], _sanitize((out or "") + (err or ""), secret))
        if "UNINSTALLED" not in (out or ""):
            raise _StepFail("OPS_E_PRECHECK", "卸载失败：%s" % _sanitize(err)[:200])
        _step(task_id, server["id"], "verify", 90, "已删除计划任务与探针文件（保留登记与历史）")
        return True, "探针已卸载"

    key = server.get("key_plain")
    if not key:
        raise _StepFail("OPS_E_PRECHECK", "本次任务未生成可用探针密钥，请重试")
    install_path = remote_dir + r"\install.ps1"
    probe_path = remote_dir + r"\lmonitorserver-probe.ps1"
    key_path = remote_dir + r"\probe.key"
    _step(task_id, server["id"], "upload", 40, "通过 WinRM 上传安装脚本、探针与密钥文件")
    remote.winrm_put(session, install_path, _read_bytes(_install_script("windows")))
    remote.winrm_put(session, probe_path, _read_bytes(_probe_file("windows")))
    remote.winrm_put(session, key_path, (key + "\r\n").encode(), restricted=True)
    _step(task_id, server["id"], action, 60,
          "执行 %s（密钥经 -KeyFile 传递，不落在命令行）" % action)
    command = ("& '%s' -Server %s -KeyFile '%s'"
               % (install_path, PUBLIC_BASE, key_path))
    code, out, err = remote.winrm_ps(session, command, timeout=180)
    _append_log(task_id, server["id"], _sanitize((out or "") + (err or ""), secret))
    if code != 0:
        raise _StepFail("OPS_E_PRECHECK", "安装脚本执行失败（退出码 %d）" % code)
    _step(task_id, server["id"], "verify", 90, "校验计划任务与首次上报")
    code, out, _ = remote.winrm_ps(
        session, "schtasks /Query /TN LMonitorServerProbe /FO LIST", timeout=30)
    if code != 0:
        raise _StepFail("OPS_E_PRECHECK", "计划任务未注册成功")
    if not _wait_report(server["id"], int(time.time()) - 10, timeout=35):
        raise _StepFail("OPS_E_PRECHECK", "30 秒内未收到探针上报，请查看目标机 probe.log")
    remote.winrm_ps(session, "Remove-Item -LiteralPath '%s' -Recurse -Force" % remote_dir)
    return True, "探针已%s" % ("升级" if action == "upgrade" else "安装")


def _new_probe_key():
    plain = secrets.token_hex(24)
    return plain, hashlib.sha256(plain.encode()).hexdigest(), plain[:6]


def _restore_key(server_id, new_hash, old_key):
    """任务失败时回滚探针密钥，避免旧探针因密钥被提前轮换而失联。"""
    if not old_key:
        return
    db = get_db()
    db.execute("UPDATE servers SET key_hash = ?, key_prefix = ? WHERE id = ? AND key_hash = ?",
               (old_key[0], old_key[1], server_id, new_hash))
    db.commit()


def _run_item(task_id, server, action, version):
    server_id = server["id"]
    _item_update(task_id, server_id, status="running", step="precheck", progress=10,
                 started_at=int(time.time()))
    try:
        secret = credential_secret(server_id)
    except ValueError as exc:
        secret = None
        decrypt_error = "凭据无法解密（secret.key 可能已变更）：%s" % exc
    else:
        decrypt_error = None
    if secret is None:
        _item_update(task_id, server_id, status="failed", step="precheck",
                     error_code="OPS_E_NO_CREDENTIAL", finished_at=int(time.time()))
        _append_log(task_id, server_id, decrypt_error or "未配置凭据")
        return "failed", "OPS_E_NO_CREDENTIAL", decrypt_error or "未配置凭据"
    method = _method(server["type"])
    if method is None:
        _item_update(task_id, server_id, status="failed", step="precheck",
                     error_code="OPS_E_PRECHECK", finished_at=int(time.time()))
        return "failed", "OPS_E_PRECHECK", "该类型服务器不支持探针远程管理"
    old_key = (server.get("key_hash"), server.get("key_prefix"), server.get("last_seen"))
    new_hash = None
    if action != "uninstall":
        # 探针密钥明文不落库：安装/升级时现场生成并只写入目标机 0600 临时文件
        plain, new_hash, new_prefix = _new_probe_key()
        db = get_db()
        db.execute("UPDATE servers SET key_hash = ?, key_prefix = ?, updated_at = ? WHERE id = ?",
                   (new_hash, new_prefix, int(time.time()), server_id))
        db.commit()
        server = dict(server)
        server["key_plain"] = plain
    try:
        if method == "ssh":
            ok, message = _run_linux(task_id, server, secret, action, version)
        else:
            ok, message = _run_windows(task_id, server, secret, action, version)
        _item_update(task_id, server_id, status="success", step="done", progress=100,
                     finished_at=int(time.time()), error_code=None)
        _append_log(task_id, server_id, message)
        mark_used(server_id, "ok")
        return "success", None, message
    except _StepFail as exc:
        _item_update(task_id, server_id, status="failed", step="error",
                     error_code=exc.code, finished_at=int(time.time()))
        _append_log(task_id, server_id, "失败：%s" % exc.message)
        mark_used(server_id, "failed")
        _restore_key(server_id, new_hash, old_key)
        return "failed", exc.code, exc.message
    except remote.OpsError as exc:
        _item_update(task_id, server_id, status="failed", step="error",
                     error_code=exc.code, finished_at=int(time.time()))
        _append_log(task_id, server_id, "失败：%s" % exc.message)
        mark_used(server_id, "failed")
        _restore_key(server_id, new_hash, old_key)
        return "failed", exc.code, exc.message
    except Exception as exc:
        _item_update(task_id, server_id, status="failed", step="error",
                     error_code="OPS_E_PRECHECK", finished_at=int(time.time()))
        _append_log(task_id, server_id, "失败：%s" % _sanitize(str(exc), secret))
        _restore_key(server_id, new_hash, old_key)
        return "failed", "OPS_E_PRECHECK", str(exc)[:200]


async def _run_task(task_id, action, version, concurrency):
    db = get_db()
    db.execute("UPDATE probe_tasks SET status = 'running', started_at = ? WHERE id = ?",
               (int(time.time()), task_id))
    db.commit()
    rows = db.execute(
        "SELECT i.server_id, t.operator AS username FROM probe_task_items i "
        "JOIN probe_tasks t ON t.id = i.task_id WHERE i.task_id = ?", (task_id,)
    ).fetchall()
    operator = rows[0]["username"] if rows else ""
    semaphore = asyncio.Semaphore(concurrency)
    results = []

    async def run_one(server_id):
        async with semaphore:
            task = get_db().execute(
                "SELECT cancel_requested FROM probe_tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if task is not None and task["cancel_requested"]:
                _item_update(task_id, server_id, status="canceled", step="canceled")
                return
            target = get_db().execute(
                "SELECT * FROM servers WHERE id = ?", (server_id,)).fetchone()
            if target is None:
                _item_update(task_id, server_id, status="failed", step="error",
                             error_code="OPS_E_PRECHECK", finished_at=int(time.time()))
                return
            server_dict = {key: target[key] for key in target.keys()}
            status, code, message = await asyncio.to_thread(
                _run_item, task_id, server_dict, action, version)
            results.append(status)
            audit.log("probe_%s" % action, "success" if status == "success" else "failed",
                      operator, target, protocol=_method(target["type"]) or "",
                      detail=(message or code or "")[:200])

    await asyncio.gather(*[run_one(row["server_id"]) for row in rows])
    task = get_db().execute("SELECT cancel_requested FROM probe_tasks WHERE id = ?",
                            (task_id,)).fetchone()
    canceled = bool(task["cancel_requested"])
    success = results.count("success")
    total = len(rows)
    if canceled and success < total:
        status = "canceled"
    elif success == total:
        status = "success"
    elif success == 0:
        status = "failed"
    else:
        status = "partial"
    db = get_db()
    db.execute("UPDATE probe_tasks SET status = ?, finished_at = ? WHERE id = ?",
               (status, int(time.time()), task_id))
    db.commit()
    _finish_task_audit(task_id, status, success, total)
