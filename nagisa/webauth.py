"""网页鉴权：密码哈希、会话签名、登录限速。纯标准库，便于单元测试。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time

SESSION_DAYS = 30
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}   # 约 16MB 内存 / 次，1G 机器可承受


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt, want = base64.b64decode(salt_b64), base64.b64decode(dk_b64)
    except (ValueError, TypeError):
        return False
    got = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return hmac.compare_digest(got, want)


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_session(secret: str, now: float | None = None) -> str:
    """无状态会话：payload + HMAC。改 WEB_SESSION_SECRET 即可让所有会话失效。"""
    payload = {"exp": int((now or time.time()) + SESSION_DAYS * 86400), "n": secrets.token_hex(8)}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def check_session(token: str | None, secret: str, now: float | None = None) -> bool:
    if not token or "." not in token or not secret:
        return False
    body, sig = token.rsplit(".", 1)
    want = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, want):
        return False
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return False
    return int(payload.get("exp", 0)) > (now or time.time())


class RateLimiter:
    """按 IP 计失败次数：window 秒内失败 max_fail 次即锁定 lock 秒。成功登录清零。"""

    def __init__(self, max_fail: int = 5, window: float = 900, lock: float = 900):
        self.max_fail, self.window, self.lock = max_fail, window, lock
        self._fails: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}

    def blocked(self, ip: str, now: float | None = None) -> float:
        """返回剩余锁定秒数，0 表示可以尝试。"""
        now = now or time.time()
        until = self._locked.get(ip, 0)
        return max(0.0, until - now)

    def fail(self, ip: str, now: float | None = None) -> None:
        now = now or time.time()
        hist = [t for t in self._fails.get(ip, []) if now - t < self.window] + [now]
        self._fails[ip] = hist
        if len(hist) >= self.max_fail:
            self._locked[ip] = now + self.lock
            self._fails[ip] = []
        if len(self._fails) > 10000:      # 防止被刷爆内存
            self._fails.clear()

    def ok(self, ip: str) -> None:
        self._fails.pop(ip, None)
        self._locked.pop(ip, None)
