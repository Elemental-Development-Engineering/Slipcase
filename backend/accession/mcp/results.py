"""Tool results: REST bodies as ``structured_content``, errors as the REST ``error`` object.

* **Success.** ``structured_content`` is exactly the JSON body the mirrored REST route returns
  (ADR-0003 DTOs, ``ui_url`` included); the text block is the same JSON for clients that read
  only text. Raw provider payloads never appear because the REST bodies never contain them.
* **Error.** ``is_error: true`` with ``structured_content = {"error": {...}}``, the envelope of
  api-contract §3 (same ``code``, ``details`` and ``hint`` as REST; ``request_id`` is the HTTP
  request's). Clients skip output-schema validation for error results.
* **Output schemas** are the REST response models' JSON schemas (serialization mode).
"""

from __future__ import annotations

import copy
import json
from typing import Any

from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel

from accession.errors import AppError, ErrorCode, FieldError, error_body, validation_failed

__all__ = [
    "argument_error",
    "error_result",
    "output_schema",
    "success_result",
]


def _dumps(body: Any) -> str:
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def success_result(body: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=_dumps(body))], structured_content=body
    )


def error_result(error: AppError, request_id: str | None) -> CallToolResult:
    body = error_body(
        error.code, error.message, details=error.details, hint=error.hint, request_id=request_id
    )
    return CallToolResult(
        content=[TextContent(type="text", text=_dumps(body))],
        structured_content=body,
        is_error=True,
    )


def argument_error(errors: list[dict[str, Any]]) -> AppError:
    """``422 VALIDATION_FAILED`` for arguments the tool's input schema rejects.

    ``errors`` are Pydantic error dicts; each becomes ``{"loc": ["arguments", ...], "code",
    "message"}`` (the argument layer has no REST equivalent; rules shared with REST, such as the
    §8.23 filter checks, keep the REST ``loc``).
    """
    if not errors:  # pragma: no cover - Pydantic always reports at least one error
        return AppError(422, ErrorCode.VALIDATION_FAILED, "The arguments are not valid.")
    fields = [
        FieldError(
            ("arguments", *(p if isinstance(p, int) else str(p) for p in e.get("loc", ()))),
            str(e.get("type", "invalid")),
            str(e.get("msg", "")),
        )
        for e in errors
    ]
    return validation_failed(
        fields,
        message="The arguments are not valid.",
        hint="Fix the arguments listed in details.errors (see the tool's input schema).",
    )


def output_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The JSON schema of a REST response model."""
    return copy.deepcopy(model.model_json_schema(mode="serialization"))
