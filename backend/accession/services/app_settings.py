"""Household settings (``app_settings``; ADR-0010 §4 and "Base URL derivation").

An environment variable that is set wins over the stored value and makes that setting read-only;
``ALLOWED_HOSTS`` is the exception, merged with the stored ``allowed_hosts`` (Settings → Other
addresses) rather than replacing it. ``UpdateSettings`` is the only write path for ``base_url``,
``timezone`` and ``allowed_hosts`` (Settings PATCH and ``accession-admin set-base-url`` both run
it through the mutation pipeline, audited as ``settings.updated``). Base URL derivation at
setup/login (``settings.base_url_derived``) belongs to the auth package and should reuse
:func:`store_setting`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from accession.config import ENV_NAMES, Settings, effective_base_url
from accession.db.models import AppSetting
from accession.errors import AppError, ErrorCode, FieldError, validation_failed
from accession.security.actor import Scope
from accession.security.origins import (
    Origin,
    OriginError,
    normalize_allowed_host,
    normalize_base_url,
    parse_origin,
)
from accession.services.audit import AuditEntry
from accession.services.pipeline import Command, CommandContext, CommandResult
from accession.services.provider_credentials import (
    CredentialSource,
    credential_shape_ok,
    credential_source,
    env_credential,
    remove_credential,
    stored_credential,
    write_credential,
)

if TYPE_CHECKING:  # accession.providers imports this module (read_setting)
    from accession.providers.base import ProviderPolicy

__all__ = [
    "KNOWN_KEYS",
    "MAX_ALLOWED_HOSTS",
    "SetProviderCredential",
    "SettingsSnapshot",
    "UpdateSettings",
    "clean_allowed_hosts",
    "credentials_configured",
    "load_snapshot",
    "provider_not_found",
    "read_setting",
    "setting_changed_entry",
    "settings_view",
    "store_setting",
    "stored_allowed_hosts",
    "stored_base_url",
    "valid_timezone",
]

#: Keys that may be stored (domain-model ``app_settings``); ``providers.<name>.enabled`` too.
KNOWN_KEYS = frozenset({"base_url", "timezone", "mcp_enabled", "ai_enabled", "allowed_hosts"})
#: Most entries Settings → Other addresses keeps (``ALLOWED_HOSTS`` is not counted).
MAX_ALLOWED_HOSTS = 32


def _known(key: str) -> bool:
    return key in KNOWN_KEYS or (
        key.startswith("providers.") and key.endswith(".enabled") and key.count(".") == 2
    )


def read_setting(session: Session, key: str) -> Any:
    row = session.get(AppSetting, key)
    return None if row is None else json.loads(row.value)


def valid_timezone(value: str) -> bool:
    """True when ``value`` is an IANA time zone name this server knows (``Europe/Berlin``)."""
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


def setting_changed_entry(key: str, before: Any, after: Any) -> AuditEntry:
    """The ``settings.updated`` audit entry of one stored setting (Settings PATCH, setup)."""
    return AuditEntry(
        action="settings.updated",
        entity_type="app_setting",
        entity_id=key,
        summary=f"Setting {key} changed",
        before={"value": before},
        after={"value": after},
    )


def stored_base_url(session: Session) -> str | None:
    value = read_setting(session, "base_url")
    return value if isinstance(value, str) else None


def clean_allowed_hosts(value: Any) -> tuple[str, ...]:
    """The usable entries of a stored ``allowed_hosts`` value: valid hosts, normalised and
    de-duplicated. Anything malformed (not a list, a non-string, a wildcard) is dropped."""
    if not isinstance(value, list):
        return ()
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        try:
            out.append(normalize_allowed_host(item))
        except OriginError:
            continue
    return tuple(dict.fromkeys(out))


def stored_allowed_hosts(session: Session) -> tuple[str, ...]:
    """Settings → Other addresses (``app_settings.allowed_hosts``), merged at runtime with
    ``ALLOWED_HOSTS`` into the Host allowlist."""
    return clean_allowed_hosts(read_setting(session, "allowed_hosts"))


def store_setting(session: Session, key: str, value: Any, *, actor_label: str, now: str) -> None:
    if not _known(key):
        raise ValueError(f"unknown setting {key!r}")
    row = session.get(AppSetting, key)
    encoded = json.dumps(value)
    if row is None:
        session.add(
            AppSetting(
                key=key, value=encoded, updated_by_actor=actor_label, created_at=now, updated_at=now
            )
        )
    else:
        row.value = encoded
        row.updated_by_actor = actor_label
        row.updated_at = now
    session.flush()


@dataclass(frozen=True, slots=True)
class SettingsSnapshot:
    stored: Mapping[str, Any]

    def value(self, key: str) -> Any:
        return self.stored.get(key)


def load_snapshot(session: Session) -> SettingsSnapshot:
    rows = session.scalars(select(AppSetting)).all()
    return SettingsSnapshot({r.key: json.loads(r.value) for r in rows})


Source = Literal["env", "database", "default", "unset"]


def _entry(value: Any, source: Source, env_var: str) -> dict[str, Any]:
    return {"value": value, "source": source, "read_only": source == "env", "env_var": env_var}


PROVIDERS_ENV_VAR = "PROVIDERS_ENABLED"


def credentials_configured(settings: Settings, policy: ProviderPolicy) -> bool:
    """True when every credential the provider requires (``tmdb_api_key``) has a value, from
    the environment or saved in Settings (:mod:`~accession.services.provider_credentials`).
    Only the fact is ever reported, never the value."""
    return all(credential_source(settings, name) for name in policy.requires_credentials)


#: The outcome of trying a key against its provider (``ProviderService.check_credential``).
KeyCheckOutcome = Literal["valid", "rejected", "offline", "unreachable"]


def short_provider_name(policy: ProviderPolicy) -> str:
    """``TMDB`` for "The Movie Database (TMDB)": the abbreviation in brackets, if any."""
    name = policy.display_name
    if name.endswith(")") and "(" in name:
        return name[name.rindex("(") + 1 : -1]
    return name


def credentials_env(policy: ProviderPolicy) -> str | None:
    """The environment variable name the provider reads its (first) credential from, or None
    when it needs none. A name, never the value."""
    if not policy.requires_credentials:
        return None
    name = policy.requires_credentials[0]
    return ENV_NAMES.get(name, name.upper())


def provider_entries(
    settings: Settings,
    snapshot: SettingsSnapshot,
    policies: Sequence[ProviderPolicy],
    pending_credentials: Mapping[str, CredentialSource | None] | None = None,
) -> list[dict[str, Any]]:
    """Per registered provider: the switch (``PROVIDERS_ENABLED`` wins over the stored
    ``providers.<name>.enabled``), whether its credentials are configured and where from (never
    the value), and the attribution text and terms URL the UI must show.

    ``pending_credentials`` overrides the source of a credential whose file write is staged but
    not done yet (the body of :class:`SetProviderCredential`)."""
    listed = settings.providers_enabled
    pending = pending_credentials or {}
    out: list[dict[str, Any]] = []
    for policy in sorted(policies, key=lambda p: p.name):
        sources = [
            pending[name] if name in pending else credential_source(settings, name)
            for name in policy.requires_credentials
        ]
        stored = snapshot.value(f"providers.{policy.name}.enabled")
        source: Source
        if listed is not None:
            enabled, source = policy.name in listed, "env"
        elif isinstance(stored, bool):
            enabled, source = stored, "database"
        else:
            enabled, source = False, "default"
        configured = all(sources)
        reason = "not_enabled" if not enabled else None if configured else "missing_credentials"
        out.append(
            {
                "name": policy.name,
                "display_name": policy.display_name,
                "media_types": list(policy.media_types),
                "enabled": enabled,
                "source": source,
                "read_only": source == "env",
                "env_var": PROVIDERS_ENV_VAR,
                "credentials_required": bool(policy.requires_credentials),
                "credentials_env": credentials_env(policy),
                "credentials_configured": configured,
                "credentials_source": sources[0] if sources else None,
                "usable": reason is None,
                "reason": reason,
                "attribution": policy.attribution,
                "terms_url": policy.terms_url,
            }
        )
    return out


def settings_view(
    settings: Settings,
    snapshot: SettingsSnapshot,
    providers: Sequence[ProviderPolicy] = (),
    pending_credentials: Mapping[str, CredentialSource | None] | None = None,
) -> dict[str, Any]:
    """The ``GET /api/v1/settings`` body."""
    stored_url = snapshot.value("base_url") if isinstance(snapshot.value("base_url"), str) else None
    if settings.base_url is not None:
        base = _entry(settings.base_url, "env", "BASE_URL")
    elif stored_url is not None:
        base = _entry(effective_base_url(settings, stored_url), "database", "BASE_URL")
    else:
        base = _entry(None, "unset", "BASE_URL")

    def flag(field: str, key: str, env_var: str, default: Any) -> dict[str, Any]:
        if settings.is_env_set(field):
            return _entry(getattr(settings, field), "env", env_var)
        if snapshot.value(key) is not None:
            return _entry(snapshot.value(key), "database", env_var)
        return _entry(default, "default", env_var)

    return {
        "base_url": base,
        "timezone": flag("tz", "timezone", "TZ", settings.tz),
        "mcp_enabled": flag("mcp_enabled", "mcp_enabled", "MCP_ENABLED", settings.mcp_enabled),
        "ai_enabled": flag("ai_enabled", "ai_enabled", "AI_ENABLED", settings.ai_enabled),
        "allowed_hosts": _allowed_hosts_view(settings, snapshot),
        "ai": _ai_setting_view(settings),
        "providers": provider_entries(settings, snapshot, providers, pending_credentials),
        # The exemption ends when the instance is claimed (security.md §5); whoever can read
        # Settings is signed in, so it is over. Kept for API compatibility.
        "first_run_exemption": False,
    }


def _allowed_hosts_view(settings: Settings, snapshot: SettingsSnapshot) -> dict[str, Any]:
    raw = snapshot.value("allowed_hosts")
    return {
        "value": list(clean_allowed_hosts(raw)),
        "source": "database" if isinstance(raw, list) else "default",
        "env_value": list(settings.allowed_hosts),
        "env_var": "ALLOWED_HOSTS",
        # Accepted addresses too (security.md §5): the page lists them and needs them to tell
        # whether removing an Other addresses entry still leaves the current address working.
        "https_hosts": list(settings.https_names),
    }


def _validate_allowed_hosts(raw: Any, errors: list[FieldError], out: dict[str, Any]) -> None:
    """Settings → Other addresses: the whole list, each entry a bare host (no scheme, port,
    path or wildcard). Never read-only: ``ALLOWED_HOSTS`` is merged with it at runtime."""
    loc: tuple[str | int, ...] = ("body", "allowed_hosts")
    if not isinstance(raw, list):
        errors.append(FieldError(loc, "null_not_allowed", "Send a list of host names."))
        return
    if len(raw) > MAX_ALLOWED_HOSTS:
        errors.append(FieldError(loc, "too_many_hosts", f"At most {MAX_ALLOWED_HOSTS} addresses."))
        return
    hosts: list[str] = []
    for index, item in enumerate(raw):
        try:
            hosts.append(normalize_allowed_host(str(item)))
        except OriginError as exc:
            errors.append(FieldError((*loc, index), "invalid_host", str(exc)))
    out["allowed_hosts"] = list(dict.fromkeys(hosts))


class UpdateSettings(Command):
    """Change ``base_url``, ``timezone``, ``mcp_enabled``, ``allowed_hosts`` and/or
    ``providers.<name>.enabled`` (admin).

    ``mcp_enabled`` (M2) is stored as a JSON boolean; the effective value is ``MCP_ENABLED``
    when that is set (then the setting is read-only), else the stored value, else ``False``.
    The ``/mcp`` mount reads the effective value on every request, so a change applies from
    the next request.

    ``reference_origin`` is the request's validated ``Origin``, else the ``Referer`` origin, else
    ``None`` (non-browser client: the guard is skipped). A ``base_url`` whose origin differs from
    it needs ``confirm_origin_change`` (ADR-0010 "Base URL derivation" step 2).
    """

    name: ClassVar[str] = "UpdateSettings"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ADMIN,)

    def __init__(
        self,
        settings: Settings,
        changes: Mapping[str, Any],
        *,
        confirm_origin_change: bool = False,
        reference_origin: Origin | None = None,
        providers: Sequence[ProviderPolicy] = (),
    ) -> None:
        self.settings = settings
        self.providers = tuple(providers)
        self.changes = dict(changes)
        self.confirm_origin_change = confirm_origin_change
        self.reference_origin = reference_origin

    def load_pre_state(self, ctx: CommandContext) -> SettingsSnapshot:
        return load_snapshot(ctx.session)

    def proposal_operation(self, pre_state: Any) -> dict[str, Any]:
        return {
            "command": self.name,
            "target_entity_type": "app_settings",
            "target_id": None,
            "expected_revision": None,
            "payload": {**self.changes, "confirm_origin_change": self.confirm_origin_change},
        }

    def _validate(self) -> dict[str, Any]:
        errors: list[FieldError] = []
        reason: str | None = None
        out: dict[str, Any] = {}
        if not self.changes:
            raise validation_failed(
                [FieldError(("body",), "nothing_to_do", "No setting to change.")],
                reason="nothing_to_do",
            )
        if "base_url" in self.changes:
            raw = self.changes["base_url"]
            loc: tuple[str | int, ...] = ("body", "base_url")
            if self.settings.base_url is not None:
                errors.append(
                    FieldError(loc, "setting_read_only", "BASE_URL is set in the environment.")
                )
            elif raw is None:
                errors.append(
                    FieldError(
                        loc,
                        "base_url_required",
                        "The base URL cannot be cleared; change it instead.",
                    )
                )
            else:
                try:
                    value = normalize_base_url(str(raw))
                except OriginError as exc:
                    errors.append(FieldError(loc, "invalid_base_url", str(exc)))
                else:
                    if (
                        self.reference_origin is not None
                        and parse_origin(value) != self.reference_origin
                        and not self.confirm_origin_change
                    ):
                        reason = "base_url_origin_mismatch"
                        errors.append(
                            FieldError(
                                loc,
                                "base_url_origin_mismatch",
                                "The base URL differs from the address you are using; "
                                "send confirm_origin_change: true to save it anyway.",
                            )
                        )
                    out["base_url"] = value
        if "timezone" in self.changes:
            raw_tz = self.changes["timezone"]
            loc = ("body", "timezone")
            if self.settings.is_env_set("tz"):
                errors.append(FieldError(loc, "setting_read_only", "TZ is set in the environment."))
            elif not isinstance(raw_tz, str):
                errors.append(FieldError(loc, "invalid_timezone", "A time zone name is required."))
            elif not valid_timezone(raw_tz):
                errors.append(FieldError(loc, "invalid_timezone", f"Unknown time zone {raw_tz!r}."))
            else:
                out["timezone"] = raw_tz
        if "mcp_enabled" in self.changes:
            raw_flag = self.changes["mcp_enabled"]
            loc = ("body", "mcp_enabled")
            if self.settings.is_env_set("mcp_enabled"):
                errors.append(
                    FieldError(loc, "setting_read_only", "MCP_ENABLED is set in the environment.")
                )
            elif not isinstance(raw_flag, bool):
                errors.append(FieldError(loc, "null_not_allowed", "Send true or false."))
            else:
                out["mcp_enabled"] = raw_flag
        if "allowed_hosts" in self.changes:
            _validate_allowed_hosts(self.changes["allowed_hosts"], errors, out)
        if "providers" in self.changes:
            self._validate_providers(self.changes["providers"], errors, out)
        if errors:
            raise validation_failed(errors, reason=reason)
        return out

    def _validate_providers(self, raw: Any, errors: list[FieldError], out: dict[str, Any]) -> None:
        loc: tuple[str | int, ...] = ("body", "providers")
        if not isinstance(raw, Mapping):
            errors.append(FieldError(loc, "null_not_allowed", "Send {name: {enabled: bool}}."))
            return
        known = {p.name for p in self.providers}
        for name, patch in raw.items():
            at = (*loc, str(name), "enabled")
            if name not in known:
                errors.append(FieldError(at, "unknown_provider", f"No metadata provider {name!r}."))
            elif self.settings.providers_enabled is not None:
                errors.append(
                    FieldError(
                        at, "setting_read_only", "PROVIDERS_ENABLED is set in the environment."
                    )
                )
            else:
                out[f"providers.{name}.enabled"] = bool(patch["enabled"])

    def execute(self, ctx: CommandContext, pre_state: SettingsSnapshot) -> CommandResult:
        values = self._validate()
        for key, value in values.items():
            store_setting(ctx.session, key, value, actor_label=ctx.actor.label, now=ctx.now)
            ctx.audit(setting_changed_entry(key, pre_state.value(key), value))
        snapshot = load_snapshot(ctx.session)
        return CommandResult(
            body=settings_view(self.settings, snapshot, self.providers),
            resource_type="app_settings",
        )


class SetProviderCredential(Command):
    """Save, replace (``value``) or remove (``None``) a provider's credential in Settings (admin).

    The value goes to ``$DATA_DIR/secrets/<name>`` as a staged file write (just before the
    commit, undone if the commit fails), never to a row. ``TMDB_API_KEY`` in the environment
    makes it read-only (``422 setting_read_only``). Audited as ``settings.updated`` on
    ``providers.<provider>.credential`` with only ``{"configured": bool}`` before and after.
    Error messages never contain the value.

    ``check`` is the outcome of trying the key against the provider (done by the route before
    the pipeline runs, so no network call happens inside a transaction): ``rejected`` refuses it
    (``422 invalid_credentials``, nothing stored); ``offline`` / ``unreachable`` store it with a
    ``KEY_NOT_CHECKED`` warning. Unless ``PROVIDERS_ENABLED`` is set, the first key switches the
    provider on and removing the key switches it off, each audited like the Settings switch.
    """

    name: ClassVar[str] = "SetProviderCredential"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ADMIN,)

    def __init__(
        self,
        settings: Settings,
        policy: ProviderPolicy,
        value: str | None,
        *,
        providers: Sequence[ProviderPolicy] = (),
        check: KeyCheckOutcome | None = None,
    ) -> None:
        self.settings = settings
        self.policy = policy
        self.value = value
        self.providers = tuple(providers)
        self.check = check

    def _refuse(self, code: str, message: str) -> AppError:
        return validation_failed([FieldError(("body", "api_key"), code, message)])

    def validated(self) -> str | None:
        """The trimmed value (``None``: remove), or the ``422`` that refuses it. No network."""
        policy = self.policy
        if not policy.requires_credentials:
            raise self._refuse(
                "credentials_not_supported", f"{policy.display_name} does not need an API key."
            )
        cred = policy.requires_credentials[0]
        env_var = credentials_env(policy)
        if env_credential(self.settings, cred) is not None:
            raise self._refuse(
                "setting_read_only",
                f"{env_var} is set in the environment, so the key cannot be changed here.",
            )
        value = None if self.value is None else self.value.strip()
        short = short_provider_name(policy)
        if value is not None and not credential_shape_ok(cred, value):
            raise self._refuse(
                "invalid_api_key",
                f"This does not look like a {short} API key. Paste the API key (v3) or the API "
                f"Read Access Token (v4) from your {short} account settings.",
            )
        return value

    def _switch(self, ctx: CommandContext, on: bool) -> None:
        """The first key switches the provider on, removing it switches it off: stored and
        audited exactly like the Settings switch, and never when ``PROVIDERS_ENABLED`` rules."""
        if self.settings.providers_enabled is not None:
            return
        key = f"providers.{self.policy.name}.enabled"
        before = read_setting(ctx.session, key)
        if (before is True) == on:
            return
        store_setting(ctx.session, key, on, actor_label=ctx.actor.label, now=ctx.now)
        ctx.audit(setting_changed_entry(key, before, on))

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        policy = self.policy
        value = self.validated()
        cred = policy.requires_credentials[0]
        short = short_provider_name(policy)
        if value is not None and self.check == "rejected":
            raise self._refuse(
                "invalid_credentials",
                f"{short} refused this key. Check that you copied the whole API key (v3) or "
                f"API Read Access Token (v4) from your {short} account settings.",
            )
        if value is not None and self.check in ("offline", "unreachable"):
            ctx.warn(
                "KEY_NOT_CHECKED",
                (
                    f"The key was saved but could not be checked: online lookups are paused "
                    f"(PROVIDERS_OFFLINE). {short} uses it once lookups are back on."
                    if self.check == "offline"
                    else f"The key was saved but could not be checked, because {short} did not "
                    "answer. If lookups later say the key was refused, paste it again."
                ),
                {"provider": policy.name, "reason": self.check},
            )
        previous = stored_credential(self.settings, cred)
        settings = self.settings

        if value is not None:
            new_value = value

            def write() -> None:
                write_credential(settings, cred, new_value)
        else:

            def write() -> None:
                remove_credential(settings, cred)

        def undo() -> None:
            if previous is None:
                remove_credential(settings, cred)
            else:
                write_credential(settings, cred, previous)

        ctx.stage_file(write, undo)
        entity = f"providers.{policy.name}.credential"
        ctx.audit(
            AuditEntry(
                action="settings.updated",
                entity_type="app_setting",
                entity_id=entity,
                summary=(
                    f"{policy.display_name} API key saved in Settings"
                    if value is not None
                    else f"{policy.display_name} API key removed from Settings"
                ),
                before={"configured": previous is not None},
                after={"configured": value is not None},
            )
        )
        if value is None:
            self._switch(ctx, False)
        elif previous is None:
            self._switch(ctx, True)
        pending: dict[str, CredentialSource | None] = {
            cred: "settings" if value is not None else None
        }
        return CommandResult(
            body=settings_view(self.settings, load_snapshot(ctx.session), self.providers, pending),
            resource_type="app_settings",
        )


def provider_not_found(name: str) -> AppError:
    return AppError(404, ErrorCode.NOT_FOUND, f"No metadata provider {name!r}.")


def _ai_setting_view(settings: Settings) -> dict[str, Any]:
    # Imported here: accession.ai pulls in accession.providers, which imports this module.
    from accession.ai.config import AiConfig

    return AiConfig.from_settings(settings).setting_view()
