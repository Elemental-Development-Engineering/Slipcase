"""Runtime configuration from unprefixed environment variables (ADR-0010 §4, brief D28).

Every variable has the default listed in ADR-0010. Unknown or invalid values fail at start-up
with a message naming the variable (:func:`load_settings`). An empty value (``BASE_URL=`` in an
``.env`` template) counts as unset.

A variable that is set wins over the value stored in ``app_settings`` and is shown read-only in
Settings; :meth:`Settings.is_env_set` tells the two cases apart for settings that have a default.
"""

from __future__ import annotations

import ipaddress
import os
import re
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from accession.security.origins import (
    OriginError,
    normalize_allowed_host,
    normalize_base_url,
    normalize_host,
)

__all__ = ["ConfigError", "LogLevel", "Settings", "effective_base_url", "load_settings"]

LogLevel = Literal["debug", "info", "warning", "error", "critical"]
BackupSchedule = Literal["off", "hourly", "daily", "weekly"]
AiImageTransfer = Literal["none", "confirm"]
AiResponseFormat = Literal["json_schema", "json_object"]
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

#: Settings field → environment variable name (for messages and the Settings page).
ENV_NAMES: dict[str, str] = {
    "base_url": "BASE_URL",
    "port": "PORT",
    "tz": "TZ",
    "data_dir": "DATA_DIR",
    "backup_dir": "BACKUP_DIR",
    "tls_cert_file": "TLS_CERT_FILE",
    "tls_key_file": "TLS_KEY_FILE",
    "auto_https": "AUTO_HTTPS",
    "https_port": "HTTPS_PORT",
    "https_hosts": "HTTPS_HOSTS",
    "published_https_port": "PUBLISHED_HTTPS_PORT",
    "trusted_proxies": "TRUSTED_PROXIES",
    "allowed_hosts": "ALLOWED_HOSTS",
    "mcp_enabled": "MCP_ENABLED",
    "ai_enabled": "AI_ENABLED",
    "ai_endpoint": "AI_ENDPOINT",
    "ai_model": "AI_MODEL",
    "ai_api_key": "AI_API_KEY",
    "ai_api_key_file": "AI_API_KEY_FILE",
    "ai_timeout_seconds": "AI_TIMEOUT_SECONDS",
    "ai_image_transfer": "AI_IMAGE_TRANSFER",
    "ai_max_image_bytes": "AI_MAX_IMAGE_BYTES",
    "ai_response_format": "AI_RESPONSE_FORMAT",
    "ai_allow_private_endpoint": "AI_ALLOW_PRIVATE_ENDPOINT",
    "tmdb_api_key": "TMDB_API_KEY",
    "openlibrary_contact": "OPENLIBRARY_CONTACT",
    "backup_schedule": "BACKUP_SCHEDULE",
    "backup_retention": "BACKUP_RETENTION",
    "log_level": "LOG_LEVEL",
    "auto_migrate": "AUTO_MIGRATE",
    "providers_enabled": "PROVIDERS_ENABLED",
    "providers_offline": "PROVIDERS_OFFLINE",
    "jobs_enabled": "JOBS_ENABLED",
    "image_decode_concurrency": "IMAGE_DECODE_CONCURRENCY",
    "request_threads": "REQUEST_THREADS",
}

#: A metadata provider name (``openlibrary``, ``tmdb``, ``google_books``, ``mock`` …).
PROVIDER_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class ConfigError(Exception):
    """Invalid configuration; the message is suitable for printing to an operator."""


def _split_list(value: Any) -> Any:
    if isinstance(value, str):
        return [
            item for item in (part.strip() for part in value.replace(";", ",").split(",")) if item
        ]
    return value


def _check_https_hosts(
    hosts: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    valid: list[str] = []
    ignored: list[tuple[str, str]] = []
    for item in hosts:
        try:
            valid.append(normalize_allowed_host(item))
        except OriginError as exc:
            ignored.append((item, str(exc)))
    return tuple(dict.fromkeys(valid)), tuple(ignored)


class Settings(BaseSettings):
    """Process configuration. Construct with keyword arguments in tests."""

    model_config = SettingsConfigDict(
        env_prefix="",
        case_sensitive=False,
        env_ignore_empty=True,
        extra="ignore",
        frozen=True,
    )

    base_url: str | None = None
    port: int = Field(default=8080, ge=1, le=65535)
    tz: str = "UTC"
    data_dir: Path = Path("/data")
    backup_dir: Path = Path("/backups")
    tls_cert_file: Path | None = None
    tls_key_file: Path | None = None
    #: Automatic HTTPS (ADR-0014): unless the operator supplies ``TLS_CERT_FILE``/``TLS_KEY_FILE``,
    #: the same process also serves HTTPS on ``HTTPS_PORT`` with a self-signed certificate it
    #: keeps in ``$DATA_DIR/tls/``.
    auto_https: bool = True
    https_port: int = Field(default=8443, ge=1, le=65535)
    #: Extra DNS names and IP addresses for the certificate's subjectAltName, as given (split
    #: on commas). Unlike other variables, a bad entry does not stop start-up: automatic HTTPS
    #: must never block the app, and the installer fills this in from the host's own name.
    #: :attr:`https_names` holds the valid entries, :attr:`https_hosts_ignored` the rest.
    https_hosts: Annotated[tuple[str, ...], NoDecode] = ()
    #: The host port mapped to ``HTTPS_PORT`` (compose), used to build the secure address.
    published_https_port: int | None = Field(default=None, ge=1, le=65535)
    trusted_proxies: Annotated[tuple[IPNetwork, ...], NoDecode] = ()
    allowed_hosts: Annotated[tuple[str, ...], NoDecode] = ()
    mcp_enabled: bool = False
    ai_enabled: bool = False
    #: M7 (ADR-0013): base URL of an OpenAI-compatible API (``…/v1``); requests go to
    #: ``<base>/chat/completions``. ``https`` (port 443, public address) unless
    #: ``AI_ALLOW_PRIVATE_ENDPOINT`` admits a LAN/loopback model server (any port, and ``http``).
    ai_endpoint: str | None = Field(default=None, max_length=500)
    ai_model: str | None = Field(default=None, min_length=1, max_length=200)
    ai_api_key: SecretStr | None = None
    ai_api_key_file: Path | None = None
    ai_timeout_seconds: float = Field(default=60.0, ge=5.0, le=300.0)
    ai_image_transfer: AiImageTransfer = "confirm"
    ai_max_image_bytes: int = Field(default=4 * 1024 * 1024, ge=64 * 1024, le=15 * 1024 * 1024)
    ai_response_format: AiResponseFormat = "json_schema"
    ai_allow_private_endpoint: bool = False
    tmdb_api_key: SecretStr | None = None
    openlibrary_contact: str | None = Field(default=None, max_length=200)
    backup_schedule: BackupSchedule = "daily"
    backup_retention: int = Field(default=7, ge=1, le=1000)
    log_level: LogLevel = "info"
    auto_migrate: bool = True
    #: M4 metadata providers (spec §1.1 principle 10: outbound only to enabled providers).
    #: ``None`` (unset) = per-provider ``app_settings`` ``providers.<name>.enabled`` (default
    #: off); a list = exactly these (env wins, Settings read-only); ``none`` = no provider.
    providers_enabled: Annotated[tuple[str, ...] | None, NoDecode] = None
    #: Kill switch: no provider makes any outbound request (cached results are still used).
    providers_offline: bool = False
    #: Run the in-process background job worker (plan §3.4). ``false`` leaves jobs PENDING.
    jobs_enabled: bool = True
    #: At most this many image decodes (uploads, provider artwork, variant jobs) run at once in
    #: the process; each can hold a few hundred MB while it runs (ADR-0007, M4 R1-09).
    image_decode_concurrency: int = Field(default=2, ge=1, le=16)
    #: Worker threads for synchronous endpoints (anyio's default is 40). Fewer threads keep a
    #: burst of readers from starving the one writer of CPU and the SQLite write lock.
    request_threads: int = Field(default=16, ge=4, le=200)

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return normalize_base_url(value)
        except OriginError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("ai_endpoint")
    @classmethod
    def _check_ai_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value.strip())
        if parts.scheme not in ("https", "http"):
            raise ValueError("must be an http(s) URL such as https://api.example.com/v1")
        if not parts.hostname:
            raise ValueError("must name a host")
        if parts.username or parts.password:
            raise ValueError("must not carry credentials; use AI_API_KEY or AI_API_KEY_FILE")
        if parts.query or parts.fragment:
            raise ValueError("must not have a query string or fragment")
        try:
            parts.port  # noqa: B018 - raises on a malformed port
        except ValueError as exc:
            raise ValueError("has an invalid port") from exc
        return value.strip().rstrip("/")

    @field_validator("ai_image_transfer", "ai_response_format", mode="before")
    @classmethod
    def _lower_ai(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("tz")
    @classmethod
    def _check_tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown IANA time zone {value!r}") from exc
        return value

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _parse_proxies(cls, value: Any) -> Any:
        items = _split_list(value)
        if isinstance(items, list | tuple):
            out: list[IPNetwork] = []
            for item in items:
                if isinstance(item, ipaddress.IPv4Network | ipaddress.IPv6Network):
                    out.append(item)
                    continue
                try:
                    out.append(ipaddress.ip_network(str(item).strip("[]"), strict=False))
                except ValueError as exc:
                    raise ValueError(f"{item!r} is not an IP address or CIDR range") from exc
            return tuple(out)
        return value

    @field_validator("allowed_hosts", mode="before")
    @classmethod
    def _parse_hosts(cls, value: Any) -> Any:
        items = _split_list(value)
        if isinstance(items, list | tuple):
            out: list[str] = []
            for item in items:
                text = str(item)
                if "://" in text or "/" in text:
                    raise ValueError(f"{text!r} must be a bare host name, not a URL")
                try:
                    out.append(normalize_host(text))
                except OriginError as exc:
                    raise ValueError(str(exc)) from exc
            return tuple(dict.fromkeys(out))
        return value

    @field_validator("https_hosts", mode="before")
    @classmethod
    def _parse_https_hosts(cls, value: Any) -> Any:
        items = _split_list(value)
        if isinstance(items, list | tuple):
            return tuple(dict.fromkeys(str(item).strip() for item in items if str(item).strip()))
        return value

    @field_validator("providers_enabled", mode="before")
    @classmethod
    def _parse_providers(cls, value: Any) -> Any:
        items = _split_list(value)
        if isinstance(items, list | tuple):
            names = [str(item).strip().lower() for item in items]
            if names == ["none"]:
                return ()
            for name in names:
                if name == "none" or not PROVIDER_NAME.match(name):
                    raise ValueError(
                        f"{name!r} is not a provider name (lowercase letters, digits, _); "
                        "use 'none' to disable every provider"
                    )
            return tuple(dict.fromkeys(names))
        return value

    @field_validator("log_level", "backup_schedule", mode="before")
    @classmethod
    def _lower(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _check_tls_pair(self) -> Settings:
        if (self.tls_cert_file is None) != (self.tls_key_file is None):
            raise ValueError("TLS_CERT_FILE and TLS_KEY_FILE must be set together")
        if self.auto_https_active and self.https_port == self.port:
            raise ValueError(
                f"HTTPS_PORT ({self.https_port}) must differ from PORT: automatic HTTPS needs "
                "its own port (or set AUTO_HTTPS=false)"
            )
        return self

    @model_validator(mode="after")
    def _check_ai(self) -> Settings:
        if self.ai_api_key is not None and self.ai_api_key_file is not None:
            raise ValueError("set AI_API_KEY or AI_API_KEY_FILE, not both")
        if self.ai_endpoint is not None:
            scheme = urlsplit(self.ai_endpoint).scheme
            if scheme == "http" and not self.ai_allow_private_endpoint:
                raise ValueError(
                    "AI_ENDPOINT uses plain http, which is allowed only for a model server on "
                    "your own network: set AI_ALLOW_PRIVATE_ENDPOINT=true, or use https"
                )
        return self

    # ------------------------------------------------------------------ derived values

    @property
    def tls_enabled(self) -> bool:
        return self.tls_cert_file is not None and self.tls_key_file is not None

    @property
    def auto_https_active(self) -> bool:
        """The automatic HTTPS listener is wanted: ``AUTO_HTTPS`` on and no operator certificate."""
        return self.auto_https and not self.tls_enabled

    @property
    def effective_published_https_port(self) -> int:
        """The port a browser uses for the secure address: ``PUBLISHED_HTTPS_PORT`` or
        ``HTTPS_PORT``."""
        return self.published_https_port or self.https_port

    @property
    def https_names(self) -> tuple[str, ...]:
        """The valid ``HTTPS_HOSTS`` entries, normalized like Settings → Other addresses
        (lower case, IPv6 in brackets), without duplicates: these go into the certificate."""
        return _check_https_hosts(self.https_hosts)[0]

    @property
    def https_hosts_ignored(self) -> tuple[tuple[str, str], ...]:
        """``HTTPS_HOSTS`` entries left out of the certificate, each with the reason."""
        return _check_https_hosts(self.https_hosts)[1]

    @cached_property
    def database_path(self) -> Path:
        return self.data_dir / "db" / "catalog.sqlite3"

    def backup_destination(self) -> Path:
        """``$BACKUP_DIR`` if mounted and writable, else ``$DATA_DIR/backups`` (ADR-0007 §3)."""
        if self.backup_dir.is_dir() and os.access(self.backup_dir, os.W_OK | os.X_OK):
            return self.backup_dir
        return self.data_dir / "backups"

    def is_env_set(self, field: str) -> bool:
        """True when ``field`` came from the environment (or an explicit constructor value)."""
        return field in self.model_fields_set

    def check_runtime_files(self) -> None:
        """Checks that need the filesystem; run by ``python -m accession`` before serving."""
        for name in ("tls_cert_file", "tls_key_file"):
            path: Path | None = getattr(self, name)
            if path is not None and not path.is_file():
                raise ConfigError(f"{ENV_NAMES[name]}: file not found or not readable: {path}")


def effective_base_url(settings: Settings, stored: str | None) -> str | None:
    """The effective base URL: ``BASE_URL`` env wins over ``app_settings.base_url``."""
    if settings.base_url is not None:
        return settings.base_url
    if stored is None:
        return None
    try:
        return normalize_base_url(stored)
    except OriginError:
        return None


def load_settings(**overrides: Any) -> Settings:
    """Load settings from the environment, converting validation errors to :class:`ConfigError`."""
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        lines = ["Invalid configuration:"]
        for err in exc.errors(include_url=False, include_input=False):
            field = str(err["loc"][0]) if err["loc"] else ""
            name = ENV_NAMES.get(field, field.upper() or "(settings)")
            message = str(err["msg"]).removeprefix("Value error, ")
            lines.append(f"  {name}: {message}")
        raise ConfigError("\n".join(lines)) from None
