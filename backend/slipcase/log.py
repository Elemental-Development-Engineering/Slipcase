"""Structured JSON logging with a last-line scrubber (security.md §7).

* One JSON object per line with ``ts``, ``level``, ``logger``, ``msg`` and, when known,
  ``request_id`` and ``actor_label`` (from context variables set by the request middleware).
* Extra fields come only from :data:`EXTRA_FIELDS`; anything else passed via ``extra=`` is
  dropped, so a careless call cannot dump a request body into the log.
* :func:`scrub` runs over every string that leaves the formatter, including tracebacks. Use it
  for any stored ``last_error`` too. Setup-code-shaped strings are masked unless the record sets
  ``extra={"allow_setup_code": True}`` (the one-time boot banner).
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

__all__ = [
    "EXTRA_FIELDS",
    "JsonFormatter",
    "actor_label_var",
    "configure_logging",
    "log_always",
    "request_id_var",
    "scrub",
]

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "slipcase_request_id", default=None
)
actor_label_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "slipcase_actor_label", default=None
)

EXTRA_FIELDS = (
    "event",
    "method",
    "route",
    "path_params",
    "status",
    "duration_ms",
    "error_code",
    "client_ip",
    "detail",
    "path",
    "from_revision",
    "to_revision",
    "snapshot",
)

_JSON_SECRET = re.compile(
    r'("(?:api[_-]?key|token|password|secret)"\s*:\s*)"(?:\\.|[^"\\])*"', re.I
)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_TOKEN = re.compile(r"slp_[a-z0-9]{12}_[A-Za-z0-9_-]{43}")
_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
_KV = re.compile(r"(?i)\b(api[_-]?key|token|password|secret)=\S+")
# Exactly three dash-separated groups, not embedded in a longer dash/alnum run, so the middle
# groups of a UUID (8-4-4-4-12) are never mistaken for a setup code.
_SETUP_CODE = re.compile(
    r"(?<![0-9A-Za-z-])[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}"
    r"(?![0-9A-Za-z-])",
    re.IGNORECASE,
)


def scrub(text: str, *, allow_setup_code: bool = False) -> str:
    """Mask credential-shaped substrings (security.md §7 "Scrubber")."""
    text = _JSON_SECRET.sub(r'\1"[REDACTED]"', text)
    text = _JWT.sub("[REDACTED]", text)
    text = _TOKEN.sub("slp_[REDACTED]", text)
    text = _BEARER.sub("Bearer [REDACTED]", text)
    text = _KV.sub(lambda m: f"{m.group(1)}=[REDACTED]", text)
    if not allow_setup_code:
        text = _SETUP_CODE.sub("[REDACTED-CODE]", text)
    return text


def _scrub_value(value: Any, allow_setup_code: bool) -> Any:
    if isinstance(value, str):
        return scrub(value, allow_setup_code=allow_setup_code)
    if isinstance(value, dict):
        return {
            str(k): "[REDACTED]"
            if str(k).lower() in {"password", "api_key", "secret", "token"}
            else _scrub_value(v, allow_setup_code)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [_scrub_value(v, allow_setup_code) for v in value]
    if isinstance(value, int | float | bool) or value is None:
        return value
    return scrub(str(value), allow_setup_code=allow_setup_code)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        allow = bool(getattr(record, "allow_setup_code", False))
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None) or request_id_var.get()
        if request_id:
            payload["request_id"] = request_id
        actor_label = getattr(record, "actor_label", None) or actor_label_var.get()
        if actor_label:
            payload["actor_label"] = actor_label
        for name in EXTRA_FIELDS:
            value = getattr(record, name, None)
            if value is not None:
                payload[name] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(_scrub_value(payload, allow), ensure_ascii=False, default=str)


def log_always(
    logger: logging.Logger, level: int, msg: str, *args: object, extra: dict[str, Any] | None = None
) -> None:
    """Emit a record whatever ``LOG_LEVEL`` is (R1-20, R1-11).

    For the few lines an operator must see: the setup-code banner and the fatal start-up
    error. ``Logger.handle`` skips the logger-level check; handlers, their own levels and the
    scrubber still apply.
    """
    record = logger.makeRecord(logger.name, level, "(log_always)", 0, msg, args, None, extra=extra)
    logger.handle(record)


_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}


def configure_logging(level: str = "info") -> None:
    """Install the JSON formatter on the root logger; route uvicorn's loggers through it.

    Uvicorn's own access log is disabled because it prints the raw path and query string; the
    request middleware logs the route template instead.
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(_LEVELS.get(level, logging.INFO))
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    # Alembic logs "Context impl SQLiteImpl." etc. at INFO whenever a migration context is
    # built; only migrations (slipcase.db.migrations.upgrade_to_head) let those through (I-03).
    logging.getLogger("alembic").setLevel(logging.WARNING)
    # httpx logs every request line (URL with query: ISBNs, search text) at INFO, and httpcore
    # its connection chatter at DEBUG; provider errors are logged by us, scrubbed (security.md).
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False
    access.disabled = True
