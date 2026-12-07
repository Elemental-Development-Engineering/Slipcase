"""Password hashing and account policy (security.md §4.1 item 5, §4.2; brief D22).

* Hashes are Argon2id PHC strings with argon2-cffi's default parameters (D22). A hash made with
  other parameters still verifies; :func:`verify_password` reports ``needs_rehash`` so login can
  upgrade it.
* :func:`dummy_verify` spends the same work for an unknown username, so login timing does not
  reveal which usernames exist.
* Policy: passwords are 12-256 characters with no composition rules and must not equal the
  username; usernames match ``^[a-z0-9][a-z0-9._-]{2,31}$`` and are stored lowercase; display
  names are 1-100 characters after trimming.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from functools import lru_cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from slipcase.errors import FieldError

__all__ = [
    "PASSWORD_MAX",
    "PASSWORD_MIN",
    "USERNAME_PATTERN",
    "Verification",
    "display_name_errors",
    "dummy_verify",
    "hash_password",
    "normalize_username",
    "password_errors",
    "username_errors",
    "verify_password",
]

PASSWORD_MIN = 12
PASSWORD_MAX = 256
DISPLAY_NAME_MAX = 100
USERNAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{2,31}")

#: argon2-cffi defaults (RFC 9106 low-memory profile): Argon2id, t=3, m=64 MiB, p=4.
ARGON2_CONCURRENCY = 4
_HASH_SLOTS = threading.BoundedSemaphore(ARGON2_CONCURRENCY)
_HASHER = PasswordHasher()


def hash_password(password: str) -> str:
    with _HASH_SLOTS:
        return _HASHER.hash(password)


@dataclass(frozen=True, slots=True)
class Verification:
    ok: bool
    needs_rehash: bool = False


def verify_password(password_hash: str, password: str) -> Verification:
    """Constant-work verification. Never raises for a wrong password or a malformed hash."""
    try:
        with _HASH_SLOTS:
            _HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return Verification(False)
    try:
        needs = _HASHER.check_needs_rehash(password_hash)
    except (InvalidHashError, ValueError):
        needs = True
    return Verification(True, needs)


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return hash_password("slipcase-dummy-password-for-timing")


def dummy_verify(password: str) -> None:
    """Burn one verification for an unknown or unusable account (the result is discarded)."""
    verify_password(_dummy_hash(), password)


def normalize_username(value: str) -> str:
    return value.strip().lower()


def username_errors(username: str, loc: tuple[str | int, ...]) -> list[FieldError]:
    if USERNAME_PATTERN.fullmatch(username):
        return []
    return [
        FieldError(
            loc,
            "invalid_username",
            "Usernames are 3-32 characters: a-z, 0-9, '.', '_' or '-', "
            "starting with a letter or digit.",
        )
    ]


def password_errors(password: str, username: str, loc: tuple[str | int, ...]) -> list[FieldError]:
    if len(password) < PASSWORD_MIN:
        return [
            FieldError(
                loc, "password_too_short", f"Passwords need at least {PASSWORD_MIN} characters."
            )
        ]
    if len(password) > PASSWORD_MAX:
        return [
            FieldError(
                loc, "password_too_long", f"Passwords are at most {PASSWORD_MAX} characters."
            )
        ]
    if password.strip().lower() == username.lower():
        return [
            FieldError(loc, "password_equals_username", "The password must not be the username.")
        ]
    return []


def display_name_errors(display_name: str, loc: tuple[str | int, ...]) -> list[FieldError]:
    if 1 <= len(display_name) <= DISPLAY_NAME_MAX:
        return []
    return [
        FieldError(
            loc,
            "invalid_display_name",
            f"Display names are 1-{DISPLAY_NAME_MAX} characters.",
        )
    ]
