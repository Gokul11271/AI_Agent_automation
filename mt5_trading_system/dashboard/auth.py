"""
Panel authentication (stdlib only).

* Password: PANEL_PASSWORD env var (see config/panel.env.example). Stored only as a
  scrypt hash in memory. If it is not set, every login is refused.
* Sessions: "<expiry>.<nonce>.<hmac>" in an HttpOnly, SameSite=Strict cookie, signed with
  PANEL_SECRET (set it so sessions survive restarts; otherwise a random per-process key).
* Brute force: 5 failed logins per client IP per 15 minutes -> locked out for that window.
* CSRF: state-changing requests must carry the custom header X-Panel-Request: 1, which a
  cross-site form cannot send.
"""
import base64
import hashlib
import hmac
import os
import secrets
import threading
import time

SESSION_COOKIE = "panel_session"
CSRF_HEADER = "x-panel-request"
SESSION_TTL_SEC = 12 * 3600
MAX_FAILURES = 5
FAILURE_WINDOW_SEC = 15 * 60


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


class PanelAuth:
    def __init__(self, password: str | None = None, secret: str | None = None):
        password = password if password is not None else os.environ.get("PANEL_PASSWORD", "")
        secret = secret if secret is not None else os.environ.get("PANEL_SECRET", "")
        self.enabled = bool(password)
        self._salt = secrets.token_bytes(16)
        self._hash = _scrypt(password, self._salt) if password else None
        self._key = secret.encode("utf-8") if secret else secrets.token_bytes(32)
        self._failures = {}   # ip -> [timestamps]
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- login
    def locked_out(self, ip: str) -> bool:
        now = time.time()
        with self._lock:
            recent = [t for t in self._failures.get(ip, []) if now - t < FAILURE_WINDOW_SEC]
            self._failures[ip] = recent
            return len(recent) >= MAX_FAILURES

    def check_password(self, ip: str, password: str) -> bool:
        if not self.enabled or self.locked_out(ip):
            return False
        ok = hmac.compare_digest(_scrypt(password or "", self._salt), self._hash)
        if not ok:
            with self._lock:
                self._failures.setdefault(ip, []).append(time.time())
        else:
            with self._lock:
                self._failures.pop(ip, None)
        return ok

    # ---------------------------------------------------------------- sessions
    def _sign(self, msg: str) -> str:
        mac = hmac.new(self._key, msg.encode("utf-8"), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(mac).decode("ascii").rstrip("=")

    def issue(self) -> str:
        msg = f"{int(time.time()) + SESSION_TTL_SEC}.{secrets.token_urlsafe(12)}"
        return f"{msg}.{self._sign(msg)}"

    def valid(self, token: str | None) -> bool:
        if not self.enabled or not token or token.count(".") != 2:
            return False
        expiry, nonce, sig = token.split(".")
        if not hmac.compare_digest(self._sign(f"{expiry}.{nonce}"), sig):
            return False
        try:
            return int(expiry) > time.time()
        except ValueError:
            return False


def client_ip(request) -> str:
    """Real client IP when behind Cloudflare Tunnel, else the socket peer."""
    return (request.headers.get("cf-connecting-ip")
            or (request.client.host if request.client else "unknown"))


def load_env_file(path: str = "config/panel.env"):
    """Minimal KEY=VALUE loader for the panel secrets file (does not override real env vars)."""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
