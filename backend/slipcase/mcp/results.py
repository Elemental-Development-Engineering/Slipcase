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
    "absolutize_ui_urls",
    "argument_error",
    "compact_json",
    "error_result",
    "normalize_mcp_input_schema",
    "output_schema",
    "success_result",
]


def compact_json(body: Any) -> str:
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def success_result(body: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=compact_json(body))], structured_content=body
    )


def error_result(error: AppError, request_id: str | None) -> CallToolResult:
    body = error_body(
        error.code, error.message, details=error.details, hint=error.hint, request_id=request_id
    )
    return CallToolResult(
        content=[TextContent(type="text", text=compact_json(body))],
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
_ALLOWED_INNER_KEYS = frozenset({"type", "enum", "const", "description", "title", "default"})
_OUTER_GUARD_KEYS = frozenset({"type", "enum", "const", "not", "allOf", "if", "then", "else"})


def normalize_mcp_input_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Normalize demonstrably equivalent nullable enum/const unions in MCP input schemas.

    Upstream JSON Schema ``anyOf: [{"type": "string", "enum": [...]}, {"type": "null"}]``
    is already spec-valid, but some MCP clients collapse ``anyOf`` + ``{"type": "null"}`` into
    ``nullable: true`` without adding ``null`` to ``enum``. Converting strictly equivalent
    two-branch unions into ``{"type": ["string", "null"], "enum": [..., None]}`` preserves
    standard JSON Schema semantics while fixing client interoperability.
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

        if in_schema_map or any(k in out for k in _OUTER_GUARD_KEYS):
            return out
        if "anyOf" in out and "oneOf" in out:
            return out

        for union_key in ("anyOf", "oneOf"):
            branches = out.get(union_key)
            if not isinstance(branches, list) or len(branches) != 2:
                continue
            null_branches = [b for b in branches if b == {"type": "null"}]
            other_branches = [b for b in branches if b != {"type": "null"}]
            if len(null_branches) != 1 or len(other_branches) != 1:
                continue
            inner = other_branches[0]
            if not isinstance(inner, dict) or not set(inner).issubset(_ALLOWED_INNER_KEYS):
                continue
            has_enum = "enum" in inner
            has_const = "const" in inner
            if has_enum == has_const or "type" not in inner:
                continue
            raw_values = list(inner["enum"]) if has_enum else [inner["const"]]
            if None in raw_values:
                continue
            inner_type = inner["type"]
            if isinstance(inner_type, str):
                if inner_type == "null":
                    continue
                merged_type: list[str] = [inner_type, "null"]
            elif isinstance(inner_type, list):
                if (
                    not inner_type
                    or "null" in inner_type
                    or not all(isinstance(t, str) for t in inner_type)
                ):
                    continue
                merged_type = list(dict.fromkeys([*inner_type, "null"]))
            else:
                continue
            merged_enum = [*raw_values, None]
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


def absolutize_ui_urls(payload: Any, base_url: str | None) -> Any:
    """Resolve root-relative ``ui_url`` values against ``base_url`` in MCP responses.

    Returns the original object unchanged when no ``ui_url`` field is modified.
    """
    if base_url is None:
        return payload

    def _walk(node: Any) -> tuple[Any, bool]:
        if isinstance(node, list):
            items: list[Any] = []
            changed = False
            for item in node:
                new_item, item_changed = _walk(item)
                items.append(new_item)
                changed = changed or item_changed
            return (items, True) if changed else (node, False)
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            changed = False
            for key, value in node.items():
                if (
                    key == "ui_url"
                    and isinstance(value, str)
                    and value.startswith("/")
                    and not value.startswith("//")
                ):
                    out[key] = f"{base_url}{value}"
                    changed = True
                else:
                    new_val, val_changed = _walk(value)
                    out[key] = new_val
                    changed = changed or val_changed
            return (out, True) if changed else (node, False)
        return node, False

    updated, _ = _walk(payload)
    return updated
