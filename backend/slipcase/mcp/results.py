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

from slipcase.errors import AppError, ErrorCode, FieldError, error_body, validation_failed

__all__ = [
    "argument_error",
    "error_result",
    "normalize_mcp_input_schema",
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


_LITERAL_SCHEMA_KEYS = frozenset({"const", "default", "enum", "example", "examples"})
_SCHEMA_MAP_KEYS = frozenset({"properties", "patternProperties", "$defs"})


def normalize_mcp_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize nullable enum/const unions in MCP input schemas for client interoperability.

    Converts ``{"anyOf": [{"type": "string", "enum": [...]}, {"type": "null"}]}`` (and
    ``const`` / ``oneOf`` equivalents) into ``{"type": ["string", "null"], "enum": [..., None]}``
    so strict JSON Schema validators and clients that collapse ``anyOf`` into ``nullable: true``
    both accept ``null`` while rejecting invalid values.
    """

    def _walk(node: Any, *, in_schema_map: bool = False) -> Any:
        if isinstance(node, list):
            return [_walk(item) for item in node]
        if not isinstance(node, dict):
            return node

        out: dict[str, Any] = {}
        for key, value in node.items():
            if not in_schema_map and key in _LITERAL_SCHEMA_KEYS:
                out[key] = copy.deepcopy(value)
            elif not in_schema_map and key in _SCHEMA_MAP_KEYS and isinstance(value, dict):
                out[key] = _walk(value, in_schema_map=True)
            else:
                out[key] = _walk(value, in_schema_map=False)

        if in_schema_map or "type" in out or "enum" in out or "const" in out:
            return out

        for union_key in ("anyOf", "oneOf"):
            branches = out.get(union_key)
            if not isinstance(branches, list) or len(branches) < 2:
                continue
            null_branches = [b for b in branches if b == {"type": "null"}]
            other_branches = [b for b in branches if b != {"type": "null"}]
            if len(null_branches) != 1 or len(other_branches) != 1:
                continue
            inner = other_branches[0]
            if not isinstance(inner, dict) or "type" not in inner:
                continue
            if "enum" in inner:
                raw_values = list(inner["enum"])
            elif "const" in inner:
                raw_values = [inner["const"]]
            else:
                continue
            inner_type = inner["type"]
            if isinstance(inner_type, str):
                merged_type: list[str] = (
                    [inner_type] if inner_type == "null" else [inner_type, "null"]
                )
            elif isinstance(inner_type, list):
                merged_type = list(dict.fromkeys([*inner_type, "null"]))
            else:
                continue
            merged_enum = list(raw_values)
            if None not in merged_enum:
                merged_enum.append(None)
            replaced = {k: v for k, v in out.items() if k != union_key}
            for k, v in inner.items():
                if k not in ("type", "enum", "const"):
                    replaced.setdefault(k, v)
            replaced["type"] = merged_type
            replaced["enum"] = merged_enum
            return replaced

        return out

    result = _walk(schema)
    assert isinstance(result, dict)
    return result
