"""First-run setup and ``create-admin`` (D26, security.md §4.1, ADR-0010 §5).

:class:`CompleteSetup` is what ``POST /api/v1/setup`` runs through the mutation pipeline after
the route has checked the Origin (middleware), the per-IP throttle and the setup code. Inside the
pipeline's single ``BEGIN IMMEDIATE`` transaction it:

1. re-checks that ``users`` is empty (``409 SETUP_ALREADY_COMPLETE``), so concurrent claims
   cannot both succeed;
2. creates the admin, the linked person and its ``edit`` grant;
3. stores ``base_url`` when none is configured: the explicit body value (``settings.updated``)
   or the validated non-loopback Origin (``settings.base_url_derived``);
4. stores the browser's ``timezone`` unless ``TZ`` sets it, and, when asked, switches on Open
   Library (``providers.openlibrary.enabled``) unless ``PROVIDERS_ENABLED`` locks the list; both
   exactly as Settings stores them (``settings.updated``);
5. creates the session (cookie + CSRF token) and audits ``setup.completed``.

:class:`CreateAdmin` is the shell alternative (``slipcase-admin create-admin``): the host
operator is trusted, so it also works when users already exist (recovery), and it stores an
explicit ``--base-url`` as ``settings.updated``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

from slipcase.config import Settings
from slipcase.domain.clock import parse_timestamp
from slipcase.errors import AppError, ErrorCode
from slipcase.security.actor import Scope
from slipcase.security.host_origin import invalidate_hosts_cache
from slipcase.security.origins import Origin
from slipcase.services.accounts import Account, insert_admin, users_exist
from slipcase.services.app_settings import read_setting, setting_changed_entry, store_setting
from slipcase.services.audit import AuditEntry
from slipcase.services.base_url_derivation import (
    base_url_configured,
    derived_audit_entry,
    explicit_audit_entry,
    store_derived_base_url,
)
from slipcase.services.pipeline import Command, CommandContext, CommandResult
from slipcase.services.sessions import IssuedSession, create_session

__all__ = [
    "BOOK_LOOKUP_PROVIDER",
    "CompleteSetup",
    "CreateAdmin",
    "auth_body",
    "setup_already_complete",
]

#: The provider ``enable_book_lookups`` switches on.
BOOK_LOOKUP_PROVIDER = "openlibrary"


def setup_already_complete() -> AppError:
    return AppError(
        409,
        ErrorCode.SETUP_ALREADY_COMPLETE,
        "Setup is already complete.",
        hint="Log in with an existing account, or ask the operator to run slipcase-admin.",
    )


def auth_body(
    account: Account, issued: IssuedSession, *, derived_base_url: str | None
) -> dict[str, Any]:
    """The body of ``POST /setup`` (201) and ``POST /auth/login`` (200), api-contract §8.4."""
    return {
        "user": account.body(),
        "csrf_token": issued.csrf_token,
        "session": issued.expiry_body(),
        "notice": (
            {"code": "BASE_URL_DERIVED", "base_url": derived_base_url}
            if derived_base_url is not None
            else None
        ),
    }


class CompleteSetup(Command):
    name: ClassVar[str] = "CompleteSetup"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = ()

    def __init__(
        self,
        settings: Settings,
        *,
        user_id: str,
        person_id: str,
        username: str,
        display_name: str,
        password_hash: str,
        consume_code: Callable[[], None],
        explicit_base_url: str | None,
        origin: Origin | None,
        client_ip: str | None,
        user_agent: str | None,
        timezone: str | None = None,
        enable_book_lookups: bool = False,
        book_lookup_available: bool = True,
    ) -> None:
        self.settings = settings
        self.user_id = user_id
        self.person_id = person_id
        self.username = username
        self.display_name = display_name
        self.password_hash = password_hash
        self.consume_code = consume_code
        self.explicit_base_url = explicit_base_url
        self.origin = origin
        self.client_ip = client_ip
        self.user_agent = user_agent
        #: Already validated by the route; ``None`` when absent or ``TZ`` sets it.
        self.timezone = timezone
        self.enable_book_lookups = enable_book_lookups
        #: Whether the Open Library adapter is registered in this app.
        self.book_lookup_available = book_lookup_available
        #: Set by :meth:`execute`; the route turns it into the session cookie.
        self.issued: IssuedSession | None = None
        self.base_url_stored: str | None = None

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        session = ctx.session
        ctx.after_commit(invalidate_hosts_cache)
        if users_exist(session):
            self.consume_code()
            raise setup_already_complete()
        ctx.after_commit(self.consume_code)
        label = ctx.actor.label
        insert_admin(
            session,
            user_id=self.user_id,
            person_id=self.person_id,
            username=self.username,
            display_name=self.display_name,
            password_hash=self.password_hash,
            actor_label=label,
            now=ctx.now,
        )
        derived: str | None = None
        if self.explicit_base_url is not None and not base_url_configured(session, self.settings):
            store_setting(
                session, "base_url", self.explicit_base_url, actor_label=label, now=ctx.now
            )
            self.base_url_stored = self.explicit_base_url
            ctx.audit(explicit_audit_entry(self.explicit_base_url, source="setup"))
        elif self.explicit_base_url is None:
            derived = store_derived_base_url(
                session, self.settings, self.origin, actor_label=label, now=ctx.now
            )
            if derived is not None:
                self.base_url_stored = derived
                ctx.audit(derived_audit_entry(derived, source="setup"))
        if self.timezone is not None and not self.settings.is_env_set("tz"):
            self._store(ctx, "timezone", self.timezone)
        book_lookups = self._book_lookups(ctx)
        now = parse_timestamp(ctx.now)
        self.issued = create_session(
            session,
            user_id=self.user_id,
            now=now,
            client_ip=self.client_ip,
            user_agent=self.user_agent,
        )
        account = Account(
            id=self.user_id,
            username=self.username,
            display_name=self.display_name,
            password_hash=self.password_hash,
            role="admin",
            can_review=False,
            person_id=self.person_id,
            is_active=True,
        )
        ctx.audit(
            AuditEntry(
                action="setup.completed",
                entity_type="user",
                entity_id=self.user_id,
                summary=f"First-run setup created admin {self.username}",
                after={
                    "username": self.username,
                    "display_name": self.display_name,
                    "role": "admin",
                    "person_id": self.person_id,
                    "base_url": self.base_url_stored,
                },
                person_id=self.person_id,
            )
        )
        body = auth_body(account, self.issued, derived_base_url=derived)
        body["book_lookups"] = book_lookups
        return CommandResult(
            body=body,
            status=201,
            resource_type="user",
            resource_id=self.user_id,
            headers={"Location": f"/api/v1/users/{self.user_id}"},
        )

    def _store(self, ctx: CommandContext, key: str, value: Any) -> None:
        """Store one setting the way Settings → PATCH does (same row, same audit entry)."""
        before = read_setting(ctx.session, key)
        store_setting(ctx.session, key, value, actor_label=ctx.actor.label, now=ctx.now)
        ctx.audit(setting_changed_entry(key, before, value))

    def _book_lookups(self, ctx: CommandContext) -> dict[str, Any]:
        key = f"providers.{BOOK_LOOKUP_PROVIDER}.enabled"
        listed = self.settings.providers_enabled
        if listed is not None:
            enabled = BOOK_LOOKUP_PROVIDER in listed
        else:
            if self.enable_book_lookups and self.book_lookup_available:
                self._store(ctx, key, True)
            enabled = self.book_lookup_available and read_setting(ctx.session, key) is True
        return {
            "requested": self.enable_book_lookups,
            "enabled": enabled,
            "read_only": listed is not None,
            "offline": self.settings.providers_offline,
        }


class CreateAdmin(Command):
    """``slipcase-admin create-admin`` (run as ``system:admin-cli``)."""

    name: ClassVar[str] = "CreateAdmin"
    required_scopes: ClassVar[tuple[Scope | str, ...]] = (Scope.ADMIN,)

    def __init__(
        self,
        settings: Settings,
        *,
        user_id: str,
        person_id: str,
        username: str,
        display_name: str,
        password_hash: str,
        base_url: str | None,
    ) -> None:
        self.settings = settings
        self.user_id = user_id
        self.person_id = person_id
        self.username = username
        self.display_name = display_name
        self.password_hash = password_hash
        self.base_url = base_url
        self.first_user = False

    def execute(self, ctx: CommandContext, pre_state: Any) -> CommandResult:
        session = ctx.session
        ctx.after_commit(invalidate_hosts_cache)
        self.first_user = not users_exist(session)
        insert_admin(
            session,
            user_id=self.user_id,
            person_id=self.person_id,
            username=self.username,
            display_name=self.display_name,
            password_hash=self.password_hash,
            actor_label=ctx.actor.label,
            now=ctx.now,
            loc_prefix=("args",),
        )
        after = {
            "username": self.username,
            "display_name": self.display_name,
            "role": "admin",
            "person_id": self.person_id,
        }
        ctx.audit(
            AuditEntry(
                action="user.created",
                entity_type="user",
                entity_id=self.user_id,
                summary=f"Admin {self.username} created by slipcase-admin",
                after=after,
                person_id=self.person_id,
            )
        )
        if self.first_user:
            ctx.audit(
                AuditEntry(
                    action="setup.completed",
                    entity_type="user",
                    entity_id=self.user_id,
                    summary=f"First-run setup completed by slipcase-admin ({self.username})",
                    after=after,
                    person_id=self.person_id,
                )
            )
        if self.base_url is not None and self.settings.base_url is None:
            before = read_setting(session, "base_url")
            store_setting(
                session, "base_url", self.base_url, actor_label=ctx.actor.label, now=ctx.now
            )
            ctx.audit(
                AuditEntry(
                    action="settings.updated",
                    entity_type="app_setting",
                    entity_id="base_url",
                    summary="Setting base_url set by slipcase-admin create-admin",
                    before={"value": before},
                    after={"value": self.base_url},
                )
            )
        return CommandResult(
            body={"user_id": self.user_id, "person_id": self.person_id},
            status=201,
            resource_type="user",
            resource_id=self.user_id,
        )
