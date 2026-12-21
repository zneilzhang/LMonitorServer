"""认证：密码哈希、会话签名、登录限流。"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

COOKIE_NAME = "lmonitorserver_session"
SESSION_TTL = 12 * 3600
SECRET_FILE = os.environ.get("LMONITORSERVER_SECRET", "/opt/lmonitorserver/data/secret.key")
LOCK_THRESHOLD = 5
LOCK_SECONDS = 600

_secret_cache = None


def secret_key():
    global _secret_cache
    if _secret_cache:
        return _secret_cache
    if os.path.exists(SECRET_FILE):
        with open(SECRET_FILE, "rb") as f:
            _secret_cache = f.read().strip()
    else:
        os.makedirs(os.path.dirname(SECRET_FILE), exist_ok=True)
        _secret_cache = secrets.token_hex(32).encode()
        with open(SECRET_FILE, "wb") as f:
            f.write(_secret_cache)
        os.chmod(SECRET_FILE, 0o600)
    return _secret_cache


def hash_password(password):
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=32)
    return "scrypt$16384$8$1$%s$%s" % (salt.hex(), dk.hex())


def verify_password(password, stored):
    try:
        algo, n, r, p, salt_hex, hash_hex = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex),
                            n=int(n), r=int(r), p=int(p), dklen=len(bytes.fromhex(hash_hex)))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def _b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def token_hash(token):
    """会话表只存 token 的 SHA-256，库泄露也无法直接重放（P2-R03）。"""
    return hashlib.sha256((token or "").encode()).hexdigest()


def make_token(user_id):
    payload = _b64(json.dumps({"uid": user_id, "exp": int(time.time()) + SESSION_TTL,
                              "jti": secrets.token_hex(8)}).encode())
    sig = hmac.new(secret_key(), payload.encode(), hashlib.sha256).hexdigest()
    return payload + "." + sig


def parse_token(token):
    """校验签名与有效期；返回 uid（会话是否被吊销由 app.auth 查库判定）。"""
    try:
        payload, sig = token.rsplit(".", 1)
        expect = hmac.new(secret_key(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expect):
            return None
        data = json.loads(_unb64(payload))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return int(data.get("uid"))
    except Exception:
        return None


# ---------------------------------------------------------------- 登录限流（P4-R19）
# 按来源 IP 计数失败次数：只影响登录接口，不写库（进程重启即清零，够用且无状态）。
LOGIN_IP_MAX_FAILS = 20
LOGIN_IP_WINDOW_S = 600
_login_fails = {}
_login_lock = threading.Lock()

# 不存在的用户也跑一次等价代价的 scrypt，避免用响应时长枚举账号
_DUMMY_HASH = None


def dummy_password_hash():
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_hex(16))
    return _DUMMY_HASH


def login_ip_blocked(ip):
    now = int(time.time())
    with _login_lock:
        item = _login_fails.get(ip)
        if item is None:
            return False
        start, count = item
        if now - start > LOGIN_IP_WINDOW_S:
            _login_fails.pop(ip, None)
            return False
        return count >= LOGIN_IP_MAX_FAILS


def login_ip_fail(ip):
    now = int(time.time())
    with _login_lock:
        start, count = _login_fails.get(ip, (now, 0))
        if now - start > LOGIN_IP_WINDOW_S:
            start, count = now, 0
        _login_fails[ip] = (start, count + 1)
        if len(_login_fails) > 10000:
            for key, (ts, _count) in list(_login_fails.items()):
                if now - ts > LOGIN_IP_WINDOW_S:
                    _login_fails.pop(key, None)


def login_ip_ok(ip):
    with _login_lock:
        _login_fails.pop(ip, None)
