"""Idempotency records (api-contract §5, brief D17, domain-model ``idempotency_records``).

* Scope: ``(actor_kind, actor_id, operation, key_sha256)``; ``operation`` is
  ``"<METHOD> <route template>"``. Only the SHA-256 of the key is stored.
* Fingerprint: SHA-256 of canonical JSON (sorted keys, no insignificant whitespace) of
  ``{method, route, path_params, body, query}``; ``query`` holds only mutation-relevant
  parameters, never ``dry_run``.
* Only committed 2xx outcomes are stored; records live 7 days and are purged daily.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from accession.db.models import IdempotencyRecord
from accession.domain.clock import new_id, utc_now_iso
from accession.errors import FieldError, validation_failed
from accession.security.actor import Actor

__all__ = [
    "RETENTION",
    "StoredResponse",
    "canonical_json",
    "fingerprint",
    "hash_key",
    "lookup",
    "purge_expired",
    "store",
    "validate_key",
]

RETENTION = timedelta(days=7)
_KEY = re.compile(r"[\x21-\x7E]{1,200}")


def validate_key(key: str) -> str:
    if not _KEY.fullmatch(key):
        raise validation_failed(
            [
                FieldError(
                    ("header", "Idempotency-Key"),
                    "invalid_idempotency_key",
                    "Idempotency-Key must be 1-200 visible ASCII characters.",
                )
            ]
        )
    return key


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def fingerprint(
    *,
    method: str,
    route: str,
    path_params: Mapping[str, Any],
    body: Any,
    query: Mapping[str, Any],
) -> str:
    payload = {
        "method": method.upper(),
        "route": route,
        "path_params": dict(path_params),
        "body": body,
        "query": {k: v for k, v in query.items() if k != "dry_run"},
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class StoredResponse:
    status: int
    body: Any
    fingerprint: str
    request_id: str | None
    resource_type: str | None = None
    resource_id: str | None = None


def lookup(
    session: Session, actor: Actor, operation: str, key_sha256: str
) -> StoredResponse | None:
    """Find the live record for this scope. An expired, not yet purged record is deleted."""
    row = session.scalars(
        select(IdempotencyRecord).where(
            IdempotencyRecord.actor_kind == actor.kind.value,
            IdempotencyRecord.actor_id == actor.id,
            IdempotencyRecord.operation == operation,
            IdempotencyRecord.key_sha256 == key_sha256,
        )
    ).one_or_none()
    if row is None:
        return None
    if row.expires_at <= utc_now_iso():
        session.delete(row)
        session.flush()
        return None
    return StoredResponse(
        status=row.response_status,
        body=json.loads(row.response_body),
        fingerprint=row.request_fingerprint,
        request_id=row.request_id,
        resource_type=row.resource_type,
        resource_id=row.resource_id,
    )


def store(
    session: Session,
    *,
    actor: Actor,
    operation: str,
    key_sha256: str,
    request_fingerprint: str,
    status: int,
    body: Any,
    resource_type: str | None,
    resource_id: str | None,
    request_id: str | None,
) -> None:
    if not 200 <= status <= 299:
        raise ValueError("only committed 2xx outcomes are stored")
    session.add(
        IdempotencyRecord(
            id=new_id(),
            actor_kind=actor.kind.value,
            actor_id=actor.id,
            operation=operation,
            key_sha256=key_sha256,
            request_fingerprint=request_fingerprint,
            response_status=status,
            response_body=json.dumps(body, ensure_ascii=False),
            resource_type=resource_type,
            resource_id=resource_id,
            request_id=request_id,
            created_at=utc_now_iso(),
            expires_at=utc_now_iso(RETENTION),
        )
    )
    session.flush()


def purge_expired(session: Session) -> int:
    result = session.execute(
        delete(IdempotencyRecord).where(IdempotencyRecord.expires_at <= utc_now_iso())
    )
    return int(getattr(result, "rowcount", 0) or 0)
