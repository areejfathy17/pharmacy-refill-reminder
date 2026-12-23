"""
Shared staff PIN login.

* The PIN itself is never stored, only a salted hash of it.
* Private settings live in instance/settings.json on this PC (never in the
  workbook, never sent to the browser):
    secret_key     - signs the login cookie
    n8n_api_token  - lets n8n call the two reminder endpoints
    pin_hash       - hash of the shared staff PIN
    pin_version    - goes up on every PIN change, which logs everyone out
* Browsers log in once per shift (session cookie, see config.SESSION_HOURS).
* n8n has no browser, so it sends the token in an "X-API-Key" header. The
  token works ONLY on /api/reminders/due and /api/reminders/mark-notified.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

PIN_PATTERN = re.compile(r"^\d{4,12}$")


class SettingsFile:
    """Reads instance/settings.json, creating it with fresh secrets if missing."""

    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._cache = None
        self._mtime = None

    def get(self) -> dict:
        with self._lock:
            if not self.path.exists():
                self._write({
                    "secret_key": secrets.token_hex(32),
                    "n8n_api_token": secrets.token_urlsafe(32),
                    "pin_hash": None,
                    "pin_version": 0,
                })
            mtime = self.path.stat().st_mtime_ns
            if self._cache is None or mtime != self._mtime:   # re-read after set_pin.py
                self._cache = json.loads(self.path.read_text(encoding="utf-8"))
                self._mtime = mtime
            return dict(self._cache)

    def update(self, **changes) -> dict:
        current = self.get()
        current.update(changes)
        with self._lock:
            self._write(current)
            self._cache = None
        return current

    def _write(self, data: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(temp, self.path)


def validate_pin_format(pin: str) -> str | None:
    """Returns an error message, or None if the PIN format is acceptable."""
    if not PIN_PATTERN.match(pin or ""):
        return "The PIN must be 4 to 12 digits."
    if len(set(pin)) == 1 or pin in "0123456789012" or pin in "9876543210":
        return "Choose a less obvious PIN (not 1111 or 1234)."
    return None


def set_pin(settings: SettingsFile, pin: str) -> None:
    error = validate_pin_format(pin)
    if error:
        raise ValueError(error)
    current = settings.get()
    settings.update(pin_hash=generate_password_hash(pin),
                    pin_version=int(current.get("pin_version", 0)) + 1)


def check_pin(settings: SettingsFile, pin: str) -> bool:
    pin_hash = settings.get().get("pin_hash")
    return bool(pin_hash) and check_password_hash(pin_hash, pin or "")


def check_api_token(settings: SettingsFile, supplied: str | None) -> bool:
    expected = settings.get().get("n8n_api_token") or ""
    return bool(supplied) and bool(expected) and hmac.compare_digest(supplied, expected)


class LoginThrottle:
    """After N wrong PINs from one device (IP address), refuse logins for a while."""

    def __init__(self, max_failures: int, lockout_seconds: int, clock=time.monotonic):
        self.max_failures = max_failures
        self.lockout_seconds = lockout_seconds
        self._clock = clock
        self._failures: dict[str, list] = {}   # ip -> [count, locked_until]
        self._lock = threading.Lock()

    def seconds_locked(self, ip: str) -> int:
        with self._lock:
            entry = self._failures.get(ip)
            if not entry or entry[1] <= self._clock():
                return 0
            return int(entry[1] - self._clock()) + 1

    def record_failure(self, ip: str) -> None:
        with self._lock:
            entry = self._failures.setdefault(ip, [0, 0.0])
            if entry[1] and entry[1] <= self._clock():     # previous lockout expired
                entry[0], entry[1] = 0, 0.0
            entry[0] += 1
            if entry[0] >= self.max_failures:
                entry[1] = self._clock() + self.lockout_seconds

    def record_success(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)
