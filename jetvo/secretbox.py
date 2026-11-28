"""Encryption at rest for secrets Jetvo must be able to use later (Flagsmith admin tokens, webhook URLs).

Fernet (AES-128-CBC + HMAC-SHA256, from `cryptography`). The key comes from JETVO_SECRET_KEY (any long random
string; it is stretched with SHA-256). Without it, a key is generated once into JETVO_SECRET_KEY_FILE
(default: next to the SQLite database) so a local install still never stores secrets in plain text.

Secrets are decrypted only inside the server process when they are used. API responses only ever carry a
masked hint ("…a1b2"), never the value, so they cannot reach the browser.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

PREFIX = "enc:v1:"


def _key_material() -> str:
    env = os.environ.get("JETVO_SECRET_KEY", "").strip()
    if env:
        return env
    path = Path(os.environ.get("JETVO_SECRET_KEY_FILE")
                or Path(os.environ.get("JETVO_DB", "reports/jetvo.db")).parent / "jetvo-secret.key")
    if path.exists():
        return path.read_text().strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    k = secrets.token_urlsafe(48)
    path.write_text(k)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return k


class SecretBox:
    def __init__(self, material: str | None = None) -> None:
        raw = hashlib.sha256((material or _key_material()).encode()).digest()
        self.f = Fernet(base64.urlsafe_b64encode(raw))

    def seal(self, value: str) -> str:
        return PREFIX + self.f.encrypt(value.encode()).decode()

    def open(self, sealed: str | None) -> str | None:
        if not sealed:
            return None
        if not sealed.startswith(PREFIX):
            raise ValueError("not an encrypted Jetvo secret")
        try:
            return self.f.decrypt(sealed[len(PREFIX):].encode()).decode()
        except InvalidToken as exc:
            raise ValueError("cannot decrypt: JETVO_SECRET_KEY changed or the value was tampered with") from exc


def hint(value: str | None) -> str | None:
    """What the dashboard may show about a secret: its length class and last 4 characters."""
    if not value:
        return None
    return f"set (…{value[-4:]})" if len(value) >= 12 else "set"
