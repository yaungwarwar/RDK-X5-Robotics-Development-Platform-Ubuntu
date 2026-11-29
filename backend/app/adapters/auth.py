"""Single-operator password login for write paths (v0.3.0).

The password hash (scrypt) is created by ``scripts/set_password.py`` in the
state directory with mode 0600. Sessions are random tokens held only in memory:
a backend restart logs everyone out. There is no account database, no password
reset over the network and no token in URLs.
"""

import hashlib
import hmac
import secrets
import threading
import time

PASSWORD_FILE = "auth.json"
COOKIE = "rdk_session"
SCRYPT = {"n": 2**14, "r": 8, "p": 1}
MIN_PASSWORD = 8
MAX_PASSWORD = 256
MAX_SESSIONS = 16
FAILURE_WINDOW = 300.0
MAX_FAILURES = 5
LOCKOUT_SECONDS = 60.0


class AuthError(RuntimeError):
    def __init__(self, message, status=401):
        super().__init__(message)
        self.status = status


def hash_password(password: str, salt: bytes | None = None) -> dict:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise ValueError(f"password must be {MIN_PASSWORD}-{MAX_PASSWORD} characters")
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **SCRYPT)
    return {"scheme": "scrypt", **SCRYPT, "salt": salt.hex(), "hash": digest.hex()}


def verify_password(password: str, record: dict) -> bool:
    try:
        if record.get("scheme") != "scrypt" or len(password) > MAX_PASSWORD:
            return False
        params = {k: int(record[k]) for k in ("n", "r", "p")}
        if params != SCRYPT:
            return False
        digest = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(record["salt"]), dklen=32, **params
        )
        return hmac.compare_digest(digest.hex(), record["hash"])
    except (KeyError, TypeError, ValueError):
        return False


class Auth:
    def __init__(self, enabled, state, session_hours=12.0, clock=time.monotonic):
        self.enabled = bool(enabled)
        self.state = state
        self.lifetime = session_hours * 3600.0
        self.clock = clock
        self.sessions: dict[str, float] = {}
        self.failures: list[float] = []
        self.locked_until = 0.0
        self.lock = threading.Lock()

    def configured(self) -> bool:
        try:
            record = self.state.read_json(PASSWORD_FILE)
        except Exception:
            return False
        return isinstance(record, dict) and record.get("scheme") == "scrypt"

    def status(self, token: str | None) -> dict:
        return {
            "enabled": self.enabled,
            "configured": self.enabled and self.configured(),
            "authenticated": (not self.enabled) or self.valid(token),
        }

    def login(self, password: str) -> str:
        if not self.enabled:
            raise AuthError("Authentication is disabled in configuration", 404)
        with self.lock:
            now = self.clock()
            if now < self.locked_until:
                raise AuthError("Too many failed attempts; wait and retry", 429)
            self.failures = [t for t in self.failures if now - t < FAILURE_WINDOW]
        try:
            record = self.state.read_json(PASSWORD_FILE)
        except Exception:
            record = None
        if not isinstance(record, dict):
            raise AuthError("No operator password is set; run scripts/set_password.py", 503)
        ok = verify_password(password, record)
        with self.lock:
            now = self.clock()
            if not ok:
                self.failures.append(now)
                if len(self.failures) >= MAX_FAILURES:
                    self.locked_until = now + LOCKOUT_SECONDS
                    self.failures.clear()
                raise AuthError("Incorrect password", 401)
            self.failures.clear()
            self._expire(now)
            while len(self.sessions) >= MAX_SESSIONS:
                self.sessions.pop(min(self.sessions, key=self.sessions.get))
            token = secrets.token_urlsafe(32)
            self.sessions[token] = now + self.lifetime
            return token

    def logout(self, token: str | None):
        with self.lock:
            if token:
                self.sessions.pop(token, None)

    def valid(self, token: str | None) -> bool:
        if not token:
            return False
        with self.lock:
            self._expire(self.clock())
            return token in self.sessions

    def _expire(self, now):
        for token in [t for t, expiry in self.sessions.items() if expiry <= now]:
            del self.sessions[token]
