"""Base URL derivation at setup and login (ADR-0010 "Base URL derivation", normative).

When no base URL is configured (no ``BASE_URL`` env and no ``app_settings.base_url``):

1. setup stores it from the validated ``Origin`` — never from a loopback Origin;
2. an explicit ``base_url`` (setup body) overrides derivation; its origin must equal the
   request's reference origin (validated ``Origin``, else ``Referer``; skipped when neither is
   present) unless ``confirm_origin_change`` — else ``422 base_url_origin_mismatch``;
3. otherwise the first successful admin browser login from a non-loopback validated Origin
   stores it, written only if ``base_url`` is still unset when re-checked inside the login's
   ``BEGIN IMMEDIATE`` transaction;
4. every derivation is audited as ``settings.base_url_derived`` (an explicit value as
   ``settings.updated``).

The functions here run inside the caller's write transaction.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from accession.config import Settings
from accession.errors import FieldError, validation_failed
from accession.security.origins import (
    Origin,
    OriginError,
    is_loopback_origin_host,
    normalize_base_url,
    parse_origin,
)
from accession.services.app_settings import store_setting, stored_base_url
from accession.services.audit import AuditEntry

__all__ = [
    "base_url_configured",
    "derivable_base_url",
    "derived_audit_entry",
    "explicit_audit_entry",
    "store_derived_base_url",
    "validate_explicit_base_url",
]


def base_url_configured(session: Session, settings: Settings) -> bool:
    return settings.base_url is not None or stored_base_url(session) is not None


def derivable_base_url(origin: Origin | None) -> str | None:
    """The base URL an Origin would yield (scheme + host + port), or ``None`` for loopback."""
    if origin is None or is_loopback_origin_host(origin.host):
        return None
    return origin.serialize()


def store_derived_base_url(
    session: Session,
    settings: Settings,
    origin: Origin | None,
    *,
    actor_label: str,
    now: str,
) -> str | None:
    """Store the Origin-derived base URL if none is configured; returns the stored value."""
    value = derivable_base_url(origin)
    if value is None or base_url_configured(session, settings):
        return None
    store_setting(session, "base_url", value, actor_label=actor_label, now=now)
    return value


def validate_explicit_base_url(
    raw: str,
    *,
    reference_origin: Origin | None,
    confirm_origin_change: bool,
    loc: tuple[str | int, ...] = ("body", "base_url"),
) -> str:
    """Normalise an explicit base URL and apply the origin guard (step 2). Raises ``422``."""
    try:
        value = normalize_base_url(raw)
    except OriginError as exc:
        raise validation_failed([FieldError(loc, "invalid_base_url", str(exc))]) from exc
    if (
        reference_origin is not None
        and parse_origin(value) != reference_origin
        and not confirm_origin_change
    ):
        raise validation_failed(
            [
                FieldError(
                    loc,
                    "base_url_origin_mismatch",
                    "The base URL differs from the address you are using; send "
                    "confirm_origin_change: true to save it anyway.",
                )
            ],
            reason="base_url_origin_mismatch",
        )
    return value


def derived_audit_entry(value: str, *, source: str) -> AuditEntry:
    return AuditEntry(
        action="settings.base_url_derived",
        entity_type="app_setting",
        entity_id="base_url",
        summary=f"Base URL derived from the {source} request origin {value}",
        before={"value": None},
        after={"value": value, "source_origin": value, "source": source},
    )


def explicit_audit_entry(value: str, *, source: str) -> AuditEntry:
    return AuditEntry(
        action="settings.updated",
        entity_type="app_setting",
        entity_id="base_url",
        summary=f"Setting base_url set during {source}",
        before={"value": None},
        after={"value": value},
    )
