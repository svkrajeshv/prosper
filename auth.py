"""Single-user dashboard login: hashed password file, Telegram password-reset codes and login throttling."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from app_logs import logger

DEFAULT_USERNAME = "admin"
DEFAULT_PASSWORD = "Prosper@123"
MIN_PASSWORD_LENGTH = 8
SESSION_HOURS = 10
RESET_CODE_SECONDS = 600
RESET_CODE_ATTEMPTS = 5
RESET_RESEND_SECONDS = 60
LOGIN_FAILURES = 5
LOGIN_LOCK_SECONDS = 300


class Auth:
    def __init__(self, path: Path, is_azure: bool = False):
        self.path = Path(path)
        self.is_azure = is_azure
        self._lock = threading.RLock()
        self._user: dict | None = None
        self._mtime = None
        self._failures: dict[str, list[float]] = {}
        self._reset: dict | None = None
        self._reset_sent = 0.0

    # ---------- stored account ----------
    def _initial_account(self) -> dict:
        username = os.getenv("PROSPER_ADMIN_USERNAME", "").strip() or DEFAULT_USERNAME
        password = os.getenv("PROSPER_ADMIN_PASSWORD") or os.getenv("PROSPER_DASHBOARD_PASSWORD") or ""
        if not password:
            if self.is_azure:       # never expose a published default password on the internet
                raise RuntimeError("Set PROSPER_ADMIN_PASSWORD before starting the dashboard on Azure.")
            password = DEFAULT_PASSWORD
        return {"username": username, "hash": generate_password_hash(password), "version": 1,
                "must_change": password == DEFAULT_PASSWORD}

    def _write(self, user: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(user, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)
        self._user, self._mtime = dict(user), self.path.stat().st_mtime_ns

    def user(self) -> dict:
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime_ns
            except FileNotFoundError:
                self._write(self._initial_account())
                logger.info("Login account created for user %r", self._user["username"])
                return dict(self._user)
            if self._user is None or mtime != self._mtime:
                user = json.loads(self.path.read_text(encoding="utf-8"))
                if not {"username", "hash", "version"} <= user.keys():
                    raise RuntimeError(f"{self.path} is not a valid login file")
                self._user, self._mtime = user, mtime
            return dict(self._user)

    # ---------- login ----------
    def locked(self, client: str) -> int:
        """Seconds until this client may try again (0 = not locked)."""
        with self._lock:
            now = time.monotonic()
            recent = [t for t in self._failures.get(client, []) if now - t < LOGIN_LOCK_SECONDS]
            self._failures[client] = recent
            return int(LOGIN_LOCK_SECONDS - (now - recent[0])) + 1 if len(recent) >= LOGIN_FAILURES else 0

    def login(self, username: str, password: str, client: str) -> dict | None:
        """Session data on success, None on a wrong username / password (or while throttled)."""
        if self.locked(client):
            return None
        user = self.user()
        ok = hmac.compare_digest(username.strip().lower().encode(), user["username"].lower().encode())
        ok = check_password_hash(user["hash"], password) and ok
        with self._lock:
            if not ok:
                self._failures.setdefault(client, []).append(time.monotonic())
                logger.warning("Login failed for user %r", username[:40])
                return None
            self._failures.pop(client, None)
        logger.info("User %r signed in", user["username"])
        return self.session_data(user)

    def session_data(self, user: dict | None = None) -> dict:
        user = user or self.user()
        return {"u": user["username"], "v": user["version"], "at": int(time.time())}

    def valid(self, data) -> dict | None:
        """The account for a signed session payload, or None when it is expired or was revoked."""
        if not isinstance(data, dict):
            return None
        user = self.user()
        at = data.get("at")
        if data.get("u") != user["username"] or data.get("v") != user["version"] or not isinstance(at, int) \
                or not 0 <= time.time() - at <= SESSION_HOURS * 3600:
            return None
        return user

    # ---------- passwords ----------
    @staticmethod
    def password_problem(password: str, confirm: str) -> str:
        if password != confirm:
            return "The new passwords do not match."
        if len(password) < MIN_PASSWORD_LENGTH:
            return f"Use at least {MIN_PASSWORD_LENGTH} characters."
        if password == DEFAULT_PASSWORD:
            return "Choose a password other than the default one."
        return ""

    def set_password(self, password: str) -> dict:
        """Store a new password and sign out every existing session. Returns the new session data."""
        with self._lock:
            user = self.user()
            user.update(hash=generate_password_hash(password), version=user["version"] + 1, must_change=False)
            self._write(user)
            self._reset = None
        logger.info("Password changed for user %r; other sessions signed out", user["username"])
        return self.session_data(user)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.user()["hash"], password)

    # ---------- Telegram reset ----------
    def request_reset(self, username: str, send) -> str:
        """send(text) -> True when Telegram accepted it, None when Telegram is not configured.
        Returns '' or a reason; the username is never confirmed to the caller."""
        user = self.user()
        if not hmac.compare_digest(username.strip().lower().encode(), user["username"].lower().encode()):
            logger.warning("Password reset requested for unknown user %r", username[:40])
            return ""
        with self._lock:
            if time.monotonic() - self._reset_sent < RESET_RESEND_SECONDS:
                return f"A code was sent recently. Wait {RESET_RESEND_SECONDS} seconds before asking again."
            code = f"{secrets.randbelow(10 ** 6):06d}"
            sent = send(f"Prosper password reset code: {code}\nValid for {RESET_CODE_SECONDS // 60} minutes. "
                        "If you did not request this, ignore this message.")
            if sent is None:
                return "Telegram bot is not configured (TG_BOT_TOKEN / TG_CHAT_ID), so a reset code cannot be sent."
            if not sent:
                return "Telegram did not accept the message. Try again shortly."
            self._reset = {"hash": hashlib.sha256(code.encode()).hexdigest(), "attempts": 0,
                           "expires": time.monotonic() + RESET_CODE_SECONDS}
            self._reset_sent = time.monotonic()
        logger.info("Password reset code sent to Telegram for user %r", user["username"])
        return ""

    def reset_with_code(self, code: str) -> bool:
        with self._lock:
            r = self._reset
            if not r or time.monotonic() > r["expires"] or r["attempts"] >= RESET_CODE_ATTEMPTS:
                self._reset = None
                return False
            r["attempts"] += 1
            if not hmac.compare_digest(hashlib.sha256(code.strip().encode()).hexdigest(), r["hash"]):
                logger.warning("Wrong password reset code (attempt %d of %d)", r["attempts"], RESET_CODE_ATTEMPTS)
                return False
            self._reset = None
            return True


def secret_key(directory: Path) -> bytes:
    """Session signing key: PROSPER_SECRET_KEY, or a random key kept in the data directory."""
    if os.getenv("PROSPER_SECRET_KEY"):
        return os.environ["PROSPER_SECRET_KEY"].encode()
    path = Path(directory) / ".prosper_secret"
    try:
        key = path.read_bytes().strip()
        if len(key) >= 32:
            return key
    except FileNotFoundError:
        pass
    key = secrets.token_hex(32).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(key)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key
