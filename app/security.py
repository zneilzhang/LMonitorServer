"""认证：密码哈希、会话签名、登录限流。"""
import base64
import hashlib
import hmac
import json
import os
import secrets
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


def make_token(user_id):
    payload = _b64(json.dumps({"uid": user_id, "exp": int(time.time()) + SESSION_TTL}).encode())
    sig = hmac.new(secret_key(), payload.encode(), hashlib.sha256).hexdigest()
    return payload + "." + sig


def parse_token(token):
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
