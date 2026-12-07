"""Agent token format (D24, ADR-0011 §2).

``acc_<public_id>_<secret>``: ``public_id`` is 12 characters ``[a-z0-9]`` (no ``_``, so the token
parses by position), ``secret`` is 43 base64url characters encoding 32 random bytes; 60
characters in total. Only ``public_id`` and the hex SHA-256 of the secret are stored. A fast hash
is fine because the secret is high-entropy; comparisons are constant-time.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import string
from typing import NamedTuple

__all__ = [
    "TOKEN_LENGTH",
    "IssuedToken",
    "ParsedToken",
    "generate_token",
    "hash_secret",
    "parse_token",
    "secret_matches",
]

PREFIX = "acc_"
PUBLIC_ID_LENGTH = 12
SECRET_LENGTH = 43
TOKEN_LENGTH = len(PREFIX) + PUBLIC_ID_LENGTH + 1 + SECRET_LENGTH  # 60
_PUBLIC_ALPHABET = string.ascii_lowercase + string.digits
_PUBLIC = re.compile(r"[a-z0-9]{12}")
_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
#: Compared against when the public id is unknown, so the work done does not depend on it.
_DUMMY_DIGEST = hashlib.sha256(b"accession-unknown-token").hexdigest()


class ParsedToken(NamedTuple):
    public_id: str
    secret: str


class IssuedToken(NamedTuple):
    token: str
    public_id: str
    secret_sha256: str


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def generate_token() -> IssuedToken:
    public_id = "".join(secrets.choice(_PUBLIC_ALPHABET) for _ in range(PUBLIC_ID_LENGTH))
    secret = secrets.token_urlsafe(32)
    assert len(secret) == SECRET_LENGTH
    return IssuedToken(f"{PREFIX}{public_id}_{secret}", public_id, hash_secret(secret))


def parse_token(value: str) -> ParsedToken | None:
    """Parse by position; ``None`` for anything that is not a well-formed token."""
    if len(value) != TOKEN_LENGTH or not value.startswith(PREFIX):
        return None
    public_id = value[len(PREFIX) : len(PREFIX) + PUBLIC_ID_LENGTH]
    separator = value[len(PREFIX) + PUBLIC_ID_LENGTH]
    secret = value[len(PREFIX) + PUBLIC_ID_LENGTH + 1 :]
    if separator != "_" or not _PUBLIC.fullmatch(public_id) or not _SECRET.fullmatch(secret):
        return None
    return ParsedToken(public_id, secret)


def secret_matches(stored_sha256: str | None, secret: str) -> bool:
    """Constant-time comparison; ``stored_sha256=None`` (unknown token) still does the work."""
    digest = hash_secret(secret)
    expected = stored_sha256 if stored_sha256 is not None else _DUMMY_DIGEST
    return hmac.compare_digest(digest, expected) and stored_sha256 is not None
