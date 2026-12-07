"""Resolve server URL and token from flags and environment.

The token is never accepted as a flag value (it would land in shell history and process lists).
Sources: ``ACCESSION_TOKEN`` or ``--token-file``.
"""

from __future__ import annotations

import ipaddress
import os
import re
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from accessionctl import exit_codes

# Exact server format (backend/accession/security/tokens.py): acc_<12 [a-z0-9]>_<43 base64url>.
EXPECTED_SHAPE = "acc_<12 lowercase letters/digits>_<43 characters of A-Z a-z 0-9 _ ->"
_TOKEN_RE = re.compile(r"acc_[a-z0-9]{12}_[A-Za-z0-9_-]{43}", re.ASCII)


class ConfigError(Exception):
    def __init__(self, message: str, exit_code: int = exit_codes.USAGE) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class Settings:
    base_url: str
    token: str = field(repr=False)
    warnings: tuple[str, ...] = ()


def is_loopback_host(host: str) -> bool:
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def normalize_base_url(raw: str) -> str:
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("server URL must look like http(s)://host[:port]")
    if parts.username or parts.password:
        raise ConfigError("server URL must not contain credentials")
    if parts.query or parts.fragment:
        raise ConfigError("server URL must not contain a query or fragment")
    return raw.strip().rstrip("/")


def _read_token_file(path: str) -> tuple[str, list[str]]:
    if path == "-":
        raise ConfigError("--token-file does not accept '-' (stdin is reserved for --file -)")
    p = Path(path)
    warnings: list[str] = []
    try:
        mode = p.stat().st_mode
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read token file: {exc.strerror or 'error'}") from exc
    if sys.platform != "win32" and mode & (stat.S_IRWXG | stat.S_IRWXO):
        warnings.append(f"token file {path} is accessible by other users; run: chmod 600 {path}")
    # The docs define no comment syntax for token files, so require exactly one token line.
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ConfigError(
            f"token file {path} must contain exactly one token line "
            f"(found {len(lines)}; comments are not supported); expected {EXPECTED_SHAPE}",
            exit_codes.AUTH,
        )
    return lines[0], warnings


def validate_token(token: str, source: str) -> str:
    """Reject anything that is not a well-formed token; never echo the value."""
    if not _TOKEN_RE.fullmatch(token):
        raise ConfigError(
            f"the token from {source} is not a valid Accession agent token "
            f"(expected {EXPECTED_SHAPE}; check for stray whitespace or extra text)",
            exit_codes.AUTH,
        )
    return token


def resolve_settings(
    url_flag: str | None,
    token_file: str | None,
    env: Mapping[str, str] | None = None,
) -> Settings:
    env = os.environ if env is None else env
    raw_url = url_flag or env.get("ACCESSION_URL", "")
    if not raw_url.strip():
        raise ConfigError("no server URL: set ACCESSION_URL or pass --api-url")
    base_url = normalize_base_url(raw_url)

    warnings: list[str] = []
    token = ""
    if token_file:
        token, file_warnings = _read_token_file(token_file)
        warnings.extend(file_warnings)
        source = f"--token-file {token_file}"
    else:
        token = env.get("ACCESSION_TOKEN", "").strip()
        source = "ACCESSION_TOKEN"
    if not token:
        raise ConfigError(
            "no token: set ACCESSION_TOKEN or pass --token-file PATH",
            exit_codes.AUTH,
        )
    validate_token(token, source)

    parts = urlsplit(base_url)
    if parts.scheme == "http" and not is_loopback_host(parts.hostname or ""):
        warnings.append(
            f"sending the bearer token over plain http to non-loopback host "
            f"{parts.hostname!r}; use https unless this network is trusted"
        )
    return Settings(base_url=base_url, token=token, warnings=tuple(warnings))
