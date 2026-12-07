"""Provider credentials entered in Settings (the TMDB key; security.md §6).

A credential a provider needs (``ProviderPolicy.requires_credentials``, today only
``tmdb_api_key``) comes from, in order:

1. the environment (``TMDB_API_KEY``): wins, and makes the Settings field read-only;
2. ``$DATA_DIR/secrets/<name>``: written by Settings → Metadata sources, mode 0600 in a 0700
   directory, replaced atomically.

It is **never in the database**, so it is never in an export, an audit row or an idempotency
record; full backup archives exclude ``secrets/`` and a restore never touches it (re-enter the
key after moving to a new host). It is read on every provider call, so a saved, replaced or
removed key applies from the next lookup without a restart. Nothing here logs a value.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
from pathlib import Path
from typing import Final, Literal

from pydantic import SecretStr

from accession.config import Settings
from accession.db.engine import make_private_dirs

__all__ = [
    "SECRETS_DIRNAME",
    "CredentialSource",
    "credential_shape_ok",
    "credential_source",
    "env_credential",
    "remove_credential",
    "resolve_credential",
    "secret_path",
    "stored_credential",
    "write_credential",
]

SECRETS_DIRNAME: Final = "secrets"
#: A stored credential larger than this is ignored (a key or token is far smaller).
MAX_BYTES: Final = 4096

CredentialSource = Literal["env", "settings"]

_NAME: Final = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_TMDB_V3: Final = re.compile(r"^[0-9a-fA-F]{32}$")
_JWT: Final = re.compile(r"^eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}$")
_GENERIC: Final = re.compile(r"^[\x21-\x7e]{8,2048}$")


def secret_path(settings: Settings, name: str) -> Path:
    if not _NAME.match(name):
        raise ValueError("invalid credential name")
    return settings.data_dir / SECRETS_DIRNAME / name


def env_credential(settings: Settings, name: str) -> str | None:
    value = getattr(settings, name, None)
    secret = value.get_secret_value() if isinstance(value, SecretStr) else value
    return secret if isinstance(secret, str) and secret else None


def stored_credential(settings: Settings, name: str) -> str | None:
    """The credential saved in Settings, or ``None`` (absent, empty, unreadable, oversized)."""
    path = secret_path(settings, name)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        raw = os.read(fd, MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    if len(raw) > MAX_BYTES:
        return None
    try:
        value = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    return value or None


def resolve_credential(settings: Settings, name: str) -> tuple[str | None, CredentialSource | None]:
    """The effective credential and where it came from (the environment wins)."""
    env = env_credential(settings, name)
    if env is not None:
        return env, "env"
    stored = stored_credential(settings, name)
    if stored is not None:
        return stored, "settings"
    return None, None


def credential_source(settings: Settings, name: str) -> CredentialSource | None:
    return resolve_credential(settings, name)[1]


def credential_shape_ok(name: str, value: str) -> bool:
    """A light shape check (no network): a TMDB v3 API key (32 hex characters) or a v4 API Read
    Access Token (a JWT); for any other credential, 8-2048 visible ASCII characters."""
    if name == "tmdb_api_key":
        return bool(_TMDB_V3.match(value) or (len(value) <= 2048 and _JWT.match(value)))
    return bool(_GENERIC.match(value))


def _fsync_dir(directory: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_credential(settings: Settings, name: str, value: str) -> None:
    """Atomically replace the stored credential (0600 file in a 0700 ``secrets/``)."""
    path = secret_path(settings, name)
    make_private_dirs(path.parent)
    tmp = path.with_name(f".{name}.partial-{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        try:
            os.write(fd, value.encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _fsync_dir(path.parent)


def remove_credential(settings: Settings, name: str) -> None:
    path = secret_path(settings, name)
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    _fsync_dir(path.parent)
