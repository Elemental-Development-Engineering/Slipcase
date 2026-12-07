from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from slipcase.db.models import AgentToken, User
from slipcase.domain.clock import parse_timestamp
from slipcase.domain.state_machine import StateMachine

REDACTED_SECRET = "redacted-by-backup"  # noqa: S105 - archive sentinel


class TokenStatus(StrEnum):
    ACTIVE = "ACTIVE"
    NEEDS_ROTATION = "NEEDS_ROTATION"
    SPONSOR_DISABLED = "SPONSOR_DISABLED"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"


TOKEN_STATE_MACHINE = StateMachine(
    "token",
    {
        TokenStatus.ACTIVE: frozenset(
            {
                TokenStatus.REVOKED,
                TokenStatus.EXPIRED,
                TokenStatus.SPONSOR_DISABLED,
                TokenStatus.NEEDS_ROTATION,
            }
        ),
        TokenStatus.NEEDS_ROTATION: frozenset(
            {
                TokenStatus.ACTIVE,
                TokenStatus.REVOKED,
                TokenStatus.EXPIRED,
                TokenStatus.SPONSOR_DISABLED,
            }
        ),
        TokenStatus.SPONSOR_DISABLED: frozenset(
            {TokenStatus.ACTIVE, TokenStatus.REVOKED, TokenStatus.EXPIRED}
        ),
        TokenStatus.EXPIRED: frozenset({TokenStatus.REVOKED}),
        TokenStatus.REVOKED: frozenset(),
    },
)


def evaluate_token_status(token: AgentToken, sponsor: User, now: datetime) -> TokenStatus:
    if token.revoked_at is not None:
        return TokenStatus.REVOKED
    if token.expires_at is not None and parse_timestamp(token.expires_at) <= now:
        return TokenStatus.EXPIRED
    if not sponsor.is_active:
        return TokenStatus.SPONSOR_DISABLED
    if token.secret_sha256 == REDACTED_SECRET:
        return TokenStatus.NEEDS_ROTATION
    return TokenStatus.ACTIVE
