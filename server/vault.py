"""Encryption of saved database passwords (Fernet = AES-128-CBC + HMAC-SHA256).

The key comes from the SECRET_KEY environment variable (any long random string; it is stretched with
PBKDF2). For local development, if SECRET_KEY is not set, a random key is generated once and kept in
`secret.key` next to the SQLite file. In production set SECRET_KEY and keep it stable: if it changes,
saved connection passwords can no longer be decrypted and must be re-entered.
"""
import base64
import hashlib
import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

_SALT = b"document-chat/db-credentials/v1"


class VaultError(Exception):
    """A stored secret could not be decrypted (wrong or changed SECRET_KEY)."""


@lru_cache(maxsize=8)          # PBKDF2 is deliberately slow; derive once per process
def _derive_key(secret: str) -> bytes:
    raw = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), _SALT, 200_000)
    return base64.urlsafe_b64encode(raw)


def _dev_secret(data_dir: Path) -> str:
    path = data_dir / "secret.key"
    if path.exists():
        return path.read_text(encoding="ascii").strip()
    data_dir.mkdir(parents=True, exist_ok=True)
    secret = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)      # owner-only where the OS supports it
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(secret)
    return secret


class Vault:
    def __init__(self, secret_key: str | None, data_dir: str | Path):
        secret = secret_key or _dev_secret(Path(data_dir))
        self._fernet = Fernet(_derive_key(secret))

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except InvalidToken as e:
            raise VaultError("The saved password cannot be decrypted (SECRET_KEY changed). "
                             "Delete the connection and add it again.") from e
