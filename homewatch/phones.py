"""Phones signed in to HomeWatch with the Android app.

Each phone gets its own random sign-in key. Only a SHA-256 fingerprint of the key is kept on
disk, so the file can't be used to sign in. Removing a phone in Settings, or changing the
HomeWatch password, signs that phone out.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from pathlib import Path

PREFIX = "hwp_"


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class PhoneStore:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._phones: list[dict] = self._load()
        self._dirty_at = 0.0

    def _load(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [p for p in data if isinstance(p, dict) and "id" in p and "key" in p]
        except (OSError, ValueError):
            return []

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._phones, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, name: str, cred: str) -> tuple[dict, str]:
        """New phone; returns (phone, sign-in key). The key is shown only this once."""
        token = PREFIX + secrets.token_urlsafe(32)
        name = " ".join((name or "Phone").split())[:60] or "Phone"
        phone = {"id": secrets.token_hex(6), "name": name, "key": _fingerprint(token),
                 "cred": cred, "created": time.time(), "last_seen": time.time()}
        with self._lock:
            self._phones.append(phone)
            self._save()
        return self.public(phone), token

    def check(self, token: str, cred: str) -> dict | None:
        """The phone this key belongs to, if it's still allowed in."""
        if not token or not token.startswith(PREFIX):
            return None
        fp = _fingerprint(token)
        with self._lock:
            for p in self._phones:
                if hmac.compare_digest(p["key"], fp):
                    if not hmac.compare_digest(p.get("cred", ""), cred):
                        return None          # signed in before the password changed
                    now = time.time()
                    if now - p.get("last_seen", 0) > 60:
                        p["last_seen"] = now
                        if now - self._dirty_at > 300:   # don't write the file on every request
                            self._dirty_at = now
                            self._save()
                    return self.public(p)
        return None

    def remove(self, phone_id: str) -> bool:
        with self._lock:
            before = len(self._phones)
            self._phones = [p for p in self._phones if p["id"] != phone_id]
            if len(self._phones) != before:
                self._save()
                return True
        return False

    def all(self, cred: str | None = None) -> list[dict]:
        with self._lock:
            phones = list(self._phones)
        out = [self.public(p) for p in phones]
        if cred is not None:
            for o, p in zip(out, phones):
                o["signed_out"] = not hmac.compare_digest(p.get("cred", ""), cred)
        return sorted(out, key=lambda p: -p["last_seen"])

    @staticmethod
    def public(p: dict) -> dict:
        return {"id": p["id"], "name": p["name"], "created": p["created"], "last_seen": p.get("last_seen", 0)}
