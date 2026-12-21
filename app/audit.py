"""登录/操作审计（FR-B14～B18）：只记录会话元数据，不记录命令、键盘与屏幕。

写入入口 `log()` 供 credentials / ops_ssh / probe_ops 复用；任何凭据、密码、Token
都不得进入 detail 字段。查询与导出为只读接口，admin 与 viewer 均可访问；
审计记录不提供任何修改/删除接口，只在保留期到期后由清理任务删除。
"""
import csv
import io
import ipaddress
import os
import time

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from .auth import require_user
from .db import get_db
from .http_util import json_response

router = APIRouter(prefix="/api/ops", tags=["audit"])

ACTIONS = {
    "web_ssh": "Web SSH 登录",
    "rdp_file": "远程桌面 .rdp 下载",
    "probe_install": "探针安装",
    "probe_upgrade": "探针升级",
    "probe_uninstall": "探针卸载",
    "credential_create": "凭据新增",
    "credential_update": "凭据修改",
    "credential_delete": "凭据删除",
    "session_disconnect": "会话断开",
    "public_key_upload": "摆渡公钥上传",
    "public_key_rotate": "摆渡公钥轮换",
    "public_key_disable": "摆渡公钥停用",
    "public_key_bind": "摆渡公钥绑定站点",
    "public_key_unbind": "摆渡公钥解绑",
    "ferry_seq_reset": "摆渡站点序号复位",
    "winrm_verify": "WinRM 主动检测",
}
PROTOCOLS = ("ssh", "rdp", "winrm")
RESULTS = ("success", "failed", "denied", "started", "disconnected")

MAX_PAGE_SIZE = 100

# 可信反向代理（P3-R07）：只有显式开启且来源在受信网段内才采信 X-Real-IP，
# 直连部署一律用 TCP 连接地址，避免伪造来源 IP 污染审计与绕过限流。
TRUST_PROXY = (os.environ.get("LMONITORSERVER_TRUST_PROXY") or "").strip().lower() in (
    "1", "true", "yes", "on")
TRUSTED_PROXIES = (os.environ.get("LMONITORSERVER_TRUSTED_PROXIES") or "").strip()
_trusted_nets = None


def _trusted_networks():
    global _trusted_nets
    if _trusted_nets is None:
        nets = []
        for item in TRUSTED_PROXIES.split(","):
            text = item.strip()
            if not text:
                continue
            try:
                nets.append(ipaddress.ip_network(text, strict=False))
            except ValueError:
                continue
        _trusted_nets = nets
    return _trusted_nets


def _is_trusted_proxy(host):
    if not TRUST_PROXY or not host:
        return False
    nets = _trusted_networks()
    if not nets:
        # 显式开启但未配置网段：视为本机反代（仅信任回环）
        return host in ("127.0.0.1", "::1", "localhost")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(addr in net for net in nets)


def _valid_ip(text):
    try:
        return str(ipaddress.ip_address((text or "").strip()))
    except ValueError:
        return ""


def client_ip(request):
    """来源 IP：仅可信反代才采信 X-Real-IP，否则用 TCP 连接地址（P3-R07）。"""
    client = getattr(request, "client", None)
    peer = (client.host if client else "") or ""
    if _is_trusted_proxy(peer):
        forwarded = _valid_ip(request.headers.get("x-real-ip"))
        if forwarded:
            return forwarded
    return peer or "-"


def log(action, result, username, server=None, protocol="", session_id="",
        duration_s=None, detail="", source_ip="", ts=None):
    """写一条审计。失败不影响主流程（审计不能反过来让业务 500）。"""
    if action not in ACTIONS:
        raise ValueError("未知审计动作：%s" % action)
    try:
        server_id = server["id"] if server is not None else None
        server_name = server["name"] if server is not None else None
        server_ip = server["ip"] if server is not None else None
        db = get_db()
        db.execute(
            "INSERT INTO login_audit (ts, username, source_ip, action, server_id, "
            "server_name, server_ip, protocol, result, session_id, duration_s, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (int(time.time()) if ts is None else int(ts), username, source_ip, action,
             server_id, server_name, server_ip, protocol, result, session_id or None,
             duration_s, (detail or "")[:500]),
        )
        db.commit()
    except Exception:
        pass


def finish(session_id, duration_s, result=None, detail=None, *, action="web_ssh",
           username="", source_ip="", server=None, protocol=""):
    """会话结束回填时长与结果；若从未写过开始记录则补一条结束记录（红队 r2 / N-04）。

    Web SSH 允许“只申请 token 不连接”：这类会话在建立阶段不会写审计，过期释放时
    只有 finish(UPDATE) 会匹配 0 行。为满足“100% 快捷登录产生审计记录”，无行可更新
    时按传入的会话上下文 INSERT 一条最终记录（不产生 running 残留）。
    """
    try:
        db = get_db()
        cur = db.execute(
            "UPDATE login_audit SET duration_s = ?, result = COALESCE(?, result), "
            "detail = COALESCE(?, detail) WHERE session_id = ?",
            (int(duration_s), result, detail, session_id),
        )
        if cur.rowcount == 0 and username:
            start_ts = int(time.time()) - max(0, int(duration_s))
            server_id = server["id"] if server is not None else None
            server_name = server["name"] if server is not None else None
            server_ip = server["ip"] if server is not None else None
            db.execute(
                "INSERT INTO login_audit (ts, username, source_ip, action, server_id, "
                "server_name, server_ip, protocol, result, session_id, duration_s, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (start_ts, username, source_ip or "-",
                 action if action in ACTIONS else "web_ssh", server_id, server_name,
                 server_ip, protocol or None, result or "failed", session_id or None,
                 int(duration_s), (detail or "")[:500]),
            )
        db.commit()
    except Exception:
        pass


RESULT_ALIAS = {"fail": "failed", "failed": "failed", "running": "started",
                "started": "started", "success": "success", "denied": "denied",
                "disconnected": "disconnected"}


def _result_out(value):
    """前端枚举 success/fail/running 与库内 success/failed/started 对齐。"""
    return {"failed": "fail", "started": "running", "denied": "fail"}.get(value, value)


def _category(action):
    """前端“协议/动作”列按业务类别展示：ssh/rdp/probe/credential/public_key/..."""
    if action == "web_ssh":
        return "ssh"
    if action == "rdp_file":
        return "rdp"
    if action.startswith("probe_"):
        return "probe"
    if action.startswith("credential_"):
        return "credential"
    if action.startswith("public_key_"):
        return "public_key"
    if action == "winrm_verify":
        return "winrm"
    if action == "ferry_seq_reset":
        return "ferry"
    if action == "session_disconnect":
        return "disconnect"
    return action


def _row(r):
    duration_ms = None if r["duration_s"] is None else int(r["duration_s"]) * 1000
    return {
        "id": r["id"],
        "ts": r["ts"],
        "created_at": r["ts"],
        "username": r["username"],
        "operator": r["username"],
        "source_ip": r["source_ip"],
        "action": r["action"],
        "action_label": ACTIONS.get(r["action"], r["action"]),
        "protocol": _category(r["action"]),
        "transport": r["protocol"],
        "server_id": r["server_id"],
        "server_name": r["server_name"],
        "server_ip": r["server_ip"],
        "result": _result_out(r["result"]),
        "result_raw": r["result"],
        "session_id": r["session_id"],
        "duration_s": r["duration_s"],
        "duration_ms": duration_ms,
        "error_code": None,
        "detail": r["detail"],
        "message": r["detail"],
    }


def _build_filter(from_ts, to_ts, user, server, protocol, result):
    where, params = [], []
    if from_ts:
        where.append("ts >= ?")
        params.append(int(from_ts))
    if to_ts:
        where.append("ts <= ?")
        params.append(int(to_ts))
    if user:
        where.append("username LIKE ?")
        params.append("%%%s%%" % user.strip())
    if server:
        text = str(server).strip()
        if text.isdigit():
            where.append("server_id = ?")
            params.append(int(text))
        else:
            where.append("(server_name LIKE ? OR server_ip LIKE ?)")
            params.extend(["%%%s%%" % text, "%%%s%%" % text])
    if protocol == "probe":
        where.append("action LIKE 'probe_%'")
    elif protocol == "credential":
        where.append("action LIKE 'credential_%'")
    elif protocol == "public_key":
        where.append("action LIKE 'public_key_%'")
    elif protocol == "ssh":
        where.append("action = 'web_ssh'")
    elif protocol == "rdp":
        where.append("action = 'rdp_file'")
    elif protocol == "disconnect":
        where.append("action = 'session_disconnect'")
    elif protocol == "ferry":
        where.append("action = 'ferry_seq_reset'")
    elif protocol:
        where.append("protocol = ?")
        params.append(protocol)
    if result:
        mapped = RESULT_ALIAS.get(result, result)
        if mapped == "failed":
            where.append("result IN ('failed','denied')")
        else:
            where.append("result = ?")
            params.append(mapped)
    return ("WHERE " + " AND ".join(where)) if where else "", params


@router.get("/audit")
def list_audit(request: Request, from_ts: int = Query(0, alias="from"),
               to_ts: int = Query(0, alias="to"), user: str = "",
               server: str = "", protocol: str = "", result: str = "",
               page: int = 1, page_size: int = 20):
    """审计列表：时间范围/操作人/服务器/协议/结果筛选 + 分页（FR-B16）。"""
    require_user(request)
    if protocol and protocol not in PROTOCOLS + ("probe", "credential", "disconnect",
                                                "public_key", "ferry"):
        raise HTTPException(status_code=400, detail="协议筛选值不合法")
    if result and result not in RESULT_ALIAS:
        raise HTTPException(status_code=400, detail="结果筛选值不合法")
    page = max(1, page)
    page_size = min(MAX_PAGE_SIZE, max(1, page_size))

    clause, params = _build_filter(from_ts, to_ts, user, server, protocol, result)
    db = get_db()
    total = db.execute("SELECT COUNT(*) AS c FROM login_audit %s" % clause,
                       params).fetchone()["c"]
    rows = db.execute(
        "SELECT * FROM login_audit %s ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?" % clause,
        params + [page_size, (page - 1) * page_size],
    ).fetchall()
    return json_response({"items": [_row(r) for r in rows], "total": total, "page": page,
                          "page_size": page_size,
                          "note": "按需求不做录屏与命令级审计"})



def _csv_safe(value):
    """CSV 公式注入中和（FR-B16）：文本以 = + - @ TAB CR 开头时前置单引号。

    数值保持原样，避免把时长等数字列变成文本；服务器名/详情等用户可控字段
    不再被 Excel 当成公式执行。
    """
    if value is None or isinstance(value, (int, float)):
        return value
    text = str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


@router.get("/audit/export")
def export_audit(request: Request, from_ts: int = Query(0, alias="from"),
                 to_ts: int = Query(0, alias="to"), user: str = "",
                 server: str = "", protocol: str = "", result: str = ""):
    """导出 CSV（FR-B16）：只有人/时间/目标/结果等元数据，默认脱敏不含任何凭据。"""
    require_user(request)
    clause, params = _build_filter(from_ts, to_ts, user, server, protocol, result)
    rows = get_db().execute(
        "SELECT * FROM login_audit %s ORDER BY ts DESC, id DESC LIMIT 50000" % clause,
        params,
    ).fetchall()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["时间(UTC秒)", "时间", "操作人", "来源IP", "动作", "服务器", "服务器IP",
                     "协议", "结果", "会话ID", "时长(秒)", "详情"])
    for r in rows:
        item = _row(r)
        writer.writerow([_csv_safe(cell) for cell in (
            item["ts"], time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(item["ts"])),
            item["username"], item["source_ip"], item["action_label"],
            item["server_name"] or "", item["server_ip"] or "", item["protocol"] or "",
            item["result"], item["session_id"] or "",
            "" if item["duration_s"] is None else item["duration_s"],
            item["detail"] or "",
        )])
    filename = "audit-%s.csv" % time.strftime("%Y%m%d%H%M%S")
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="%s"' % filename},
    )


@router.get("/audit/{audit_id}")
def audit_detail(audit_id: int, request: Request):
    require_user(request)
    row = get_db().execute("SELECT * FROM login_audit WHERE id = ?", (audit_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="审计记录不存在")
    return {"item": _row(row), "note": "按需求不做录屏与命令级审计"}
