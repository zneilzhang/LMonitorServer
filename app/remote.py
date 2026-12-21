"""远程连接底座：SSH（paramiko）与 WinRM（pywinrm）传输、文件下发、错误分类。

两套依赖都是可选导入：离线包缺少对应 wheel 时，相关能力返回 OPS_E_UNSUPPORTED 的
中文提示，不影响其它接口与既有监控链路。所有异常统一翻译成 OpsError(code, message)，
由上层接口转成 `{ok:false, code, message}`（需求附录 D 错误码）。
"""
import base64
import hashlib
import io
import os
import shlex
import socket
import time

from .db import get_db

SSH_PORT = 22
WINRM_HTTP = 5985
WINRM_HTTPS = 5986
PROBE_LINUX_PATH = "/opt/lmonitorserver-probe/lmonitorserver-probe.py"
PROBE_UNIT = "/etc/systemd/system/lmonitorserver-probe.service"

# WinRM TLS 策略（P3-R16）：默认 ignore 保持与现场自签证书环境的兼容，
# 可用 LMONITORSERVER_WINRM_TLS=validate 强制校验证书；HTTPS_ONLY=1 禁用 5985 回退。
WINRM_TLS = (os.environ.get("LMONITORSERVER_WINRM_TLS") or "ignore").strip().lower()
WINRM_HTTPS_ONLY = (os.environ.get("LMONITORSERVER_WINRM_HTTPS_ONLY") or "").strip().lower() in (
    "1", "true", "yes", "on")


class OpsError(Exception):
    def __init__(self, code, message, detail=""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


def _parse_private_key(pk_text, passphrase):
    """解析 SSH 私钥文本，容错 paramiko 3.5.x 的 PKey.from_private_key 内部 bug。

    通用入口 PKey.from_private_key 在 paramiko 3.5.x 上 dispatch 到子类时，
    Ed25519Key/RSAKey 等子类 __init__ 不认 file_obj 关键字——直接抛 TypeError。
    降级：根据 BEGIN 行选具体子类直接调其 from_private_key，全部子类签名一致。
    """
    import paramiko  # 模块级延迟导入，允许无 vendor 环境

    pk_text = pk_text or ""
    try:
        return paramiko.PKey.from_private_key(io.StringIO(pk_text), password=passphrase)
    except TypeError as exc:
        first_line = pk_text.lstrip().splitlines()[0] if pk_text else ""
        if "OPENSSH PRIVATE KEY" in first_line or "BEGIN ED25519" in first_line:
            cls = paramiko.Ed25519Key
        elif "RSA PRIVATE" in first_line:
            cls = paramiko.RSAKey
        elif "ECDSA PRIVATE" in first_line:
            cls = paramiko.ECDSAKey
        elif "DSA PRIVATE" in first_line:
            cls = paramiko.DSSKey
        elif "OPENSSH" in first_line:
            # OpenSSH 新版单格式：Ed25519 / RSA / ECDSA 都可能，逐个试
            for candidate in (paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey):
                try:
                    return candidate.from_private_key(io.StringIO(pk_text), password=passphrase)
                except Exception:
                    continue
            raise OpsError("OPS_E_AUTH", "SSH 私钥解析失败（不支持的 OpenSSH 类型）",
                           detail=str(exc)) from None
        else:
            raise OpsError("OPS_E_AUTH", "SSH 私钥解析失败（口令是否正确？）",
                           detail=str(exc)) from None
        return cls.from_private_key(io.StringIO(pk_text), password=passphrase)


def _paramiko():
    try:
        import paramiko
        return paramiko
    except Exception:  # ImportError / 依赖缺失
        return None


def _winrm():
    try:
        import winrm
        return winrm
    except Exception:
        return None


def tcp_check(ip, port, timeout=3):
    """TCP 连通性探测，返回 (ok, 耗时毫秒, 错误描述)。"""
    started = time.time()
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True, int((time.time() - started) * 1000), ""
    except OSError as exc:
        return False, int((time.time() - started) * 1000), str(exc)


class _HostKeyPolicy:
    """TOFU 策略：首次连接记录指纹，已保存指纹不一致时拒绝（防中间人，FR-B5）。"""

    def __init__(self, expected):
        self.expected = (expected or "").strip()
        self.seen = None

    def missing_host_key(self, client, hostname, key):  # paramiko 接口签名
        seen = "%s %s" % (key.get_name(), key.get_base64())
        self.seen = seen
        if self.expected and self.expected != seen:
            raise OpsError(
                "OPS_E_HOSTKEY",
                "SSH 主机指纹与已保存记录不一致，已拒绝连接；确认目标未被替换后可清除指纹重试",
                detail="已保存=%s 当前=%s" % (self.expected, seen),
            )


def host_key_fingerprint(host_key):
    """`ssh-ed25519 AAAA...` -> `SHA256:...`（展示用；不参与校验）。"""
    try:
        raw = base64.b64decode(host_key.split(" ", 1)[1])
        return "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("=")
    except Exception:
        return ""


def _ssh_connect(server, secret, timeout):
    paramiko = _paramiko()
    if paramiko is None:
        raise OpsError("OPS_E_UNSUPPORTED", "服务端未安装 SSH 组件（paramiko），无法发起远程连接")
    ok, elapsed, error = tcp_check(server["ip"], SSH_PORT, timeout=min(timeout, 5))
    if not ok:
        raise OpsError("OPS_E_UNREACHABLE", "目标 SSH 端口不可达：%s" % error,
                       detail="tcp/%d 连接失败" % SSH_PORT)

    policy = _HostKeyPolicy(secret.get("ssh_host_key"))
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(policy)
    kwargs = {
        "hostname": server["ip"],
        "port": SSH_PORT,
        "username": secret["username"],
        "timeout": timeout,
        "banner_timeout": timeout,
        "auth_timeout": timeout,
        "look_for_keys": False,
        "allow_agent": False,
    }
    if secret.get("auth_type") == "ssh_key":
        try:
            pk_text = secret.get("private_key") or ""
            pw = secret.get("passphrase") or None
            kwargs["pkey"] = _parse_private_key(pk_text, pw)
        except OpsError:
            raise
        except Exception as exc:
            raise OpsError("OPS_E_AUTH", "SSH 私钥解析失败（口令是否正确？）",
                           detail=str(exc)) from None
    else:
        kwargs["password"] = secret.get("password") or ""
    try:
        client.connect(**kwargs)
    except OpsError:
        client.close()
        raise
    except paramiko.AuthenticationException:
        client.close()
        raise OpsError("OPS_E_AUTH", "SSH 认证失败：账号或密码/私钥不正确") from None
    except (socket.timeout, TimeoutError):
        client.close()
        raise OpsError("OPS_E_UNREACHABLE", "SSH 连接超时，请检查网络与防火墙") from None
    except Exception as exc:
        client.close()
        message = str(exc)
        if "timed out" in message.lower():
            raise OpsError("OPS_E_UNREACHABLE", "SSH 连接超时，请检查网络与防火墙",
                           detail=message) from None
        raise OpsError("OPS_E_UNREACHABLE", "SSH 连接失败：%s" % message) from None

    # TOFU：首次连接落库指纹（后续连接用保存值校验）；失败不影响本次连接
    if policy.seen and not (secret.get("ssh_host_key") or "").strip():
        try:
            db = get_db()
            db.execute("UPDATE server_credentials SET ssh_host_key = ? WHERE server_id = ?",
                       (policy.seen, server["id"]))
            db.commit()
        except Exception:
            pass
    return client


def ssh_open(server, secret, timeout=10):
    """建立 SSH 连接，返回 paramiko client（调用方负责 close）。"""
    return _ssh_connect(server, secret, timeout)


def ssh_exec(client, command, timeout=60, stdin_text=None):
    """执行命令，返回 (exit_status, stdout, stderr)。"""
    stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    if stdin_text:
        try:
            stdin.write(stdin_text)
            stdin.flush()
        except Exception:
            pass
    try:
        stdin.channel.shutdown_write()
    except Exception:
        pass
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    return code, out, err


def ssh_exec_sudo(client, command, secret, timeout=120):
    """以 root 执行：优先 sudo -n，不可用时回退 sudo -S 从 stdin 喂密码（不落 argv）。"""
    code, _, _ = ssh_exec(client, "sudo -n true", timeout=min(timeout, 15))
    if code == 0:
        return ssh_exec(client, "sudo -n bash -lc %s" % shlex.quote(command), timeout=timeout)
    password = secret.get("password")
    if not password:
        raise OpsError("OPS_E_PRECHECK",
                       "该账号无 sudo 免密权限，且凭据未保存密码，无法执行需要 root 的安装操作")
    return ssh_exec(client, "sudo -S -p '' bash -lc %s" % shlex.quote(command),
                    timeout=timeout, stdin_text=password + "\n")


def ssh_put(sftp, data, remote_path, mode=0o600):
    sftp.putfo(io.BytesIO(data), remote_path)
    try:
        sftp.chmod(remote_path, mode)
    except Exception:
        pass


def ssh_read_text(client, path, timeout=20):
    code, out, _ = ssh_exec(client, "cat %s 2>/dev/null" % shlex.quote(path), timeout=timeout)
    return out if code == 0 else ""


def ssh_close(client):
    try:
        client.close()
    except Exception:
        pass


# ---------------------------------------------------------------- WinRM
def winrm_open(server, secret, timeout=15):
    """优先 HTTPS 5986，失败回退 HTTP 5985；返回 (session, scheme)。

    P3-R16：证书校验策略可配置（LMONITORSERVER_WINRM_TLS=validate 时不再 ignore），
    LMONITORSERVER_WINRM_HTTPS_ONLY=1 时不做 5985 明文回退。
    """
    winrm = _winrm()
    if winrm is None:
        raise OpsError("OPS_E_UNSUPPORTED",
                       "服务端未安装 WinRM 组件（pywinrm），无法远程管理 Windows 服务器")
    user = secret.get("username") or ""
    password = secret.get("password") or ""
    errors = []
    schemes = [("https", WINRM_HTTPS,
                "validate" if WINRM_TLS == "validate" else "ignore")]
    if not WINRM_HTTPS_ONLY:
        schemes.append(("http", WINRM_HTTP, "ignore"))
    for scheme, port, ssl_validation in schemes:
        try:
            session = winrm.Session(
                "%s://%s:%d/wsman" % (scheme, server["ip"], port),
                auth=(user, password),
                transport="ntlm",
                server_cert_validation=ssl_validation,
                read_timeout=timeout,
                operation_timeout=max(5, timeout - 5),
            )
            session.run_ps("$null = 1")
            return session, scheme
        except Exception as exc:
            text = str(exc)
            low = text.lower()
            if "401" in text or "unauthorized" in low or "authentication" in low:
                raise OpsError("OPS_E_AUTH", "WinRM 认证失败：凭据无效或无远程管理权限",
                               detail=text) from None
            errors.append("%s/%d: %s" % (scheme, port, text[:160]))
    raise OpsError("OPS_E_WINRM", "WinRM 端口不可达或未启用（5985/5986）",
                   detail="；".join(errors))


def winrm_ps(session, script, timeout=120):
    """执行 PowerShell，返回 (exit_code, stdout, stderr)。"""
    result = session.run_ps(script)
    out = result.std_out.decode("utf-8", "replace") if result.std_out else ""
    err = result.std_err.decode("utf-8", "replace") if result.std_err else ""
    return result.status_code, out, err


def winrm_put(session, remote_path, data, restricted=False):
    """分块写文件（Base64 解码追加），可选 icacls 收紧 ACL（FR-B21）。"""
    chunk_size = 48000
    encoded = base64.b64encode(data).decode()
    chunks = [encoded[i:i + chunk_size] for i in range(0, len(encoded), chunk_size)] or [""]
    quoted = remote_path.replace("'", "''")
    for index, chunk in enumerate(chunks):
        mode = "Create" if index == 0 else "Append"
        script = (
            "$ErrorActionPreference='Stop';"
            "$b=[Convert]::FromBase64String('%s');"
            "$fs=[IO.File]::Open('%s',[IO.FileMode]::%s,[IO.FileAccess]::Write);"
            "$fs.Write($b,0,$b.Length);$fs.Close();"
            % (chunk, quoted, mode)
        )
        code, _, err = winrm_ps(session, script)
        if code != 0:
            raise OpsError("OPS_E_UNREACHABLE", "远程写入文件失败：%s" % remote_path,
                           detail=err[:300])
    if restricted:
        # 用 SID 而不是本地化组名：不同语言版本的 Windows 上 Administrators 显示名不同
        script = ("icacls '%s' /inheritance:r /grant:r "
                  "\"*S-1-5-18:F\" \"*S-1-5-32-544:F\" | Out-Null" % quoted)
        winrm_ps(session, script)


def winrm_get_text(session, remote_path):
    script = ("if (Test-Path '%s') { Get-Content -LiteralPath '%s' -Raw } else { '' }"
              % (remote_path.replace("'", "''"), remote_path.replace("'", "''")))
    code, out, _ = winrm_ps(session, script)
    return out if code == 0 else ""


# ---------------------------------------------------------------- 统一探测
def probe(server, secret, timeout=8):
    """测试连接（FR-B3）：只读，返回结构化结果，不修改服务器状态。"""
    started = time.time()
    reachable = False
    try:
        if server["type"] == "windows":
            reachable, _, _ = tcp_check(server["ip"], WINRM_HTTPS, timeout=min(timeout, 4))
            if not reachable:
                reachable, _, _ = tcp_check(server["ip"], WINRM_HTTP, timeout=min(timeout, 4))
            session, scheme = winrm_open(server, secret, timeout=timeout)
            code, out, _ = winrm_ps(session, "$env:COMPUTERNAME")
            return {"ok": True, "code": None, "reachable": True, "authenticated": True,
                    "elapsed_ms": int((time.time() - started) * 1000),
                    "message": "连接成功（WinRM %s，主机 %s）" % (scheme, out.strip())}
        reachable, _, _ = tcp_check(server["ip"], SSH_PORT, timeout=min(timeout, 4))
        client = ssh_open(server, secret, timeout=timeout)
        try:
            code, out, _ = ssh_exec(client, "uname -s", timeout=timeout)
            return {"ok": True, "code": None, "reachable": True, "authenticated": True,
                    "elapsed_ms": int((time.time() - started) * 1000),
                    "message": "连接成功（SSH，系统 %s）" % (out.strip() or "unknown")}
        finally:
            ssh_close(client)
    except OpsError as exc:
        return {"ok": False, "code": exc.code, "reachable": reachable,
                "authenticated": False,
                "elapsed_ms": int((time.time() - started) * 1000),
                "message": exc.message, "detail": exc.detail}
    except Exception as exc:
        return {"ok": False, "code": "OPS_E_UNREACHABLE", "reachable": reachable,
                "authenticated": False,
                "elapsed_ms": int((time.time() - started) * 1000),
                "message": "连接失败：%s" % exc}


def parse_probe_version(text):
    """从探针文件读取 PROBE_VERSION / VERSION 常量（Python 与 PowerShell 两种写法）。"""
    import re
    patterns = (
        r'PROBE_VERSION\s*=\s*["\']([^"\']+)["\']',
        r'\$ProbeVersion\s*=\s*["\']([^"\']+)["\']',
        r'^\s*VERSION\s*=\s*["\']([^"\']+)["\']',
    )
    for pattern in patterns:
        match = re.search(pattern, text or "", re.MULTILINE)
        if match:
            return match.group(1)
    return None
