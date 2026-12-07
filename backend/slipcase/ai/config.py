"""The effective AI-assist configuration (M7-01, ADR-0013, api-contract §14.1 I1-I3).

:class:`AiConfig` is computed from :class:`~slipcase.config.Settings` only (AI is configured by
environment variables, never in the database). It answers "may anything be sent?" without
touching the network: :meth:`AiConfig.usable` needs ``AI_ENABLED``, an endpoint and a model, and
a readable key file when one is named. The API key is read at the moment of a request
(:meth:`AiConfig.api_key`) and never kept, logged or returned; views say only whether one is set.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal
from urllib.parse import urlsplit

from slipcase.config import Settings

__all__ = ["ADAPTER", "PLAIN_HTTP_WARNING", "AiConfig", "UnusableReason"]

#: The candidate ``provider`` of every AI candidate (``ai:<adapter>``, DB-004 CHECK).
ADAPTER: Final = "ai:openai_compatible"
PLAIN_HTTP_WARNING: Final = "AI_PLAIN_HTTP_ENDPOINT"
#: An API key file larger than this is not a key (refused, never read whole).
_KEY_FILE_MAX: Final = 8 * 1024

UnusableReason = Literal["disabled", "not_configured", "key_file_unreadable"]


def _read_key_file(path: Path) -> str | None:
    try:
        with path.open("rb") as handle:
            data = handle.read(_KEY_FILE_MAX + 1)
    except OSError:
        return None
    if len(data) > _KEY_FILE_MAX:
        return None
    try:
        text = data.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    return text or None


@dataclass(frozen=True, slots=True)
class AiConfig:
    enabled: bool
    endpoint: str | None
    model: str | None
    settings: Settings

    @classmethod
    def from_settings(cls, settings: Settings) -> AiConfig:
        return cls(
            enabled=settings.ai_enabled,
            endpoint=settings.ai_endpoint,
            model=settings.ai_model,
            settings=settings,
        )

    # ------------------------------------------------------------------ endpoint facts

    @property
    def scheme(self) -> Literal["https", "http"] | None:
        if self.endpoint is None:
            return None
        return "http" if urlsplit(self.endpoint).scheme == "http" else "https"

    @property
    def host(self) -> str | None:
        if self.endpoint is None:
            return None
        return (urlsplit(self.endpoint).hostname or "").lower().rstrip(".") or None

    @property
    def port(self) -> int | None:
        if self.endpoint is None:
            return None
        parts = urlsplit(self.endpoint)
        return parts.port if parts.port is not None else (80 if parts.scheme == "http" else 443)

    @property
    def chat_url(self) -> str:
        assert self.endpoint is not None
        return f"{self.endpoint}/chat/completions"

    @property
    def plain_http(self) -> bool:
        return self.scheme == "http"

    @property
    def allow_private(self) -> bool:
        return self.settings.ai_allow_private_endpoint

    @property
    def private_literal(self) -> bool:
        """The endpoint host is a private or loopback IP literal (or ``localhost``)."""
        host = self.host
        if host is None:
            return False
        if host == "localhost":
            return True
        try:
            ip = ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            return False
        return ip.is_private or ip.is_loopback

    # ------------------------------------------------------------------ key

    @property
    def key_source(self) -> Literal["AI_API_KEY", "AI_API_KEY_FILE"] | None:
        if self.settings.ai_api_key is not None:
            return "AI_API_KEY"
        if self.settings.ai_api_key_file is not None:
            return "AI_API_KEY_FILE"
        return None

    def api_key(self) -> str | None:
        """The key for this request (read now; never cached, logged or returned)."""
        if self.settings.ai_api_key is not None:
            return self.settings.ai_api_key.get_secret_value() or None
        if self.settings.ai_api_key_file is not None:
            return _read_key_file(self.settings.ai_api_key_file)
        return None

    # ------------------------------------------------------------------ usability

    def reason(self, *, key_configured: bool | None = None) -> UnusableReason | None:
        if not self.enabled:
            return "disabled"
        if self.endpoint is None or self.model is None:
            return "not_configured"
        if self.settings.ai_api_key_file is not None and not (
            self.api_key() is not None if key_configured is None else key_configured
        ):
            return "key_file_unreadable"
        return None

    @property
    def usable(self) -> bool:
        return self.reason() is None

    def warnings(self) -> list[dict[str, Any]]:
        if not self.plain_http:
            return []
        return [
            {
                "code": PLAIN_HTTP_WARNING,
                "message": "The AI endpoint uses plain HTTP: photos and text cross your network "
                "unencrypted.",
                "details": {"host": self.host},
            }
        ]

    def notice(self) -> str:
        if not self.usable or self.host is None:
            return "AI-assisted entry is not available on this server."
        where = f"{self.host} (model {self.model})"
        if self.plain_http:
            return (
                f"The photo or text you choose is sent to {where} over plain HTTP. "
                "Nothing is sent until you press Send to AI."
            )
        if self.private_literal:
            return (
                f"The photo or text you choose is sent to {where} on your network. "
                "Nothing is sent until you press Send to AI."
            )
        return (
            f"The photo or text you choose is sent to {where}. If that is not a machine you "
            "run, it leaves your home network. Nothing is sent until you press Send to AI."
        )

    # ------------------------------------------------------------------ views

    def status_view(self) -> dict[str, Any]:
        """``AiStatusView`` (api-contract §14.2)."""
        return {
            "enabled": self.enabled,
            "usable": self.usable,
            "reason": self.reason(),
            "endpoint_host": self.host,
            "model": self.model,
            "image_transfer": self.settings.ai_image_transfer,
            "max_image_bytes": self.settings.ai_max_image_bytes,
            "plain_http": self.plain_http,
            "notice": self.notice(),
        }

    def setting_view(self) -> dict[str, Any]:
        """``AiSettingView`` (the ``ai`` block of ``GET /settings``, §14.6)."""
        key_configured = self.api_key() is not None
        reason = self.reason(key_configured=key_configured)
        return {
            "enabled": self.enabled,
            "usable": reason is None,
            "reason": reason,
            "endpoint_host": self.host,
            "endpoint_scheme": self.scheme,
            "endpoint_port": self.port,
            "model": self.model,
            "api_key_configured": key_configured,
            "api_key_env": self.key_source,
            "image_transfer": self.settings.ai_image_transfer,
            "max_image_bytes": self.settings.ai_max_image_bytes,
            "timeout_seconds": float(self.settings.ai_timeout_seconds),
            "allow_private_endpoint": self.allow_private,
            "response_format": self.settings.ai_response_format,
            "read_only": True,
            "warnings": self.warnings(),
        }
