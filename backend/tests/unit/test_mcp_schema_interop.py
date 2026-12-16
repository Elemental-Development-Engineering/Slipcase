"""MCP input schema interoperability tests for nullable enum/const fields."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from slipcase.mcp.results import normalize_mcp_input_schema

ROOT = Path(__file__).resolve().parents[3]
_LITERAL_KEYS = frozenset({"const", "default", "enum", "example", "examples"})
_SCHEMA_MAPS = frozenset({"properties", "patternProperties", "$defs"})


def _load_tools() -> list[dict[str, Any]]:
    data = json.loads((ROOT / "docs" / "agent-tools.json").read_text(encoding="utf-8"))
    return list(data["tools"])


def _find_nullable_enum_nodes(
    node: Any, path: str = "", *, in_schema_map: bool = False
) -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    if isinstance(node, dict):
        if not in_schema_map:
            for union_key in ("anyOf", "oneOf"):
                branches = node.get(union_key)
                if isinstance(branches, list):
                    has_null = any(b == {"type": "null"} for b in branches)
                    has_enum_or_const = any(
                        isinstance(b, dict) and ("enum" in b or "const" in b) for b in branches
                    )
                    assert not (has_null and has_enum_or_const), f"unnormalized union at {path}"
            if "enum" in node and isinstance(node.get("type"), list) and "null" in node["type"]:
                found.append((path, node))
        for key, value in node.items():
            if not in_schema_map and key in _LITERAL_KEYS:
                continue
            child_is_map = (not in_schema_map) and (key in _SCHEMA_MAPS) and isinstance(value, dict)
            found.extend(
                _find_nullable_enum_nodes(
                    value,
                    f"{path}.{key}" if path else key,
                    in_schema_map=child_is_map,
                )
            )
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            found.extend(_find_nullable_enum_nodes(item, f"{path}[{idx}]"))
    return found


def test_all_mcp_nullable_enums_are_normalized_and_accept_null() -> None:
    tools = _load_tools()
    nullable_enums: list[tuple[str, dict[str, Any]]] = []
    for tool in tools:
        nullable_enums.extend(_find_nullable_enum_nodes(tool["inputSchema"], tool["name"]))

    # 18 enum fields + 6 review_fallback const fields
    assert len(nullable_enums) >= 24
    for path, prop in nullable_enums:
        assert None in prop["enum"], f"{path} enum missing null"
        validator = jsonschema.Draft202012Validator(prop)
        validator.validate(None)
        first_valid = next(v for v in prop["enum"] if v is not None)
        validator.validate(first_valid)
        with pytest.raises(jsonschema.ValidationError):
            validator.validate("__invalid_enum_value__")


def test_proposal_operation_input_accepts_null_omitted_and_valid_enum_values() -> None:
    tools = {t["name"]: t for t in _load_tools()}
    schema = tools["catalog_propose_change"]["inputSchema"]
    validator = jsonschema.Draft202012Validator(schema)

    validator.validate(
        {
            "confidence_category": None,
            "review_fallback": None,
            "operations": [
                {
                    "command": "CreateCatalogEntry",
                    "target_entity_type": None,
                    "target_id": None,
                    "expected_revision": None,
                    "payload": {},
                }
            ],
        }
    )

    validator.validate({"operations": [{"command": "CreateCatalogEntry", "payload": {}}]})

    for entity_type in ("work", "release", "holding", "identifier"):
        validator.validate(
            {
                "operations": [
                    {
                        "command": "UpdateWork",
                        "target_entity_type": entity_type,
                        "target_id": "4182ba33-efb0-4477-9a20-b4b512966a80",
                        "expected_revision": 1,
                        "payload": {},
                    }
                ]
            }
        )

    with pytest.raises(jsonschema.ValidationError):
        validator.validate(
            {
                "operations": [
                    {
                        "command": "UpdateWork",
                        "target_entity_type": "not_an_entity",
                        "payload": {},
                    }
                ]
            }
        )


def test_normalize_mcp_input_schema_edge_cases() -> None:
    raw = {
        "type": "object",
        "properties": {
            "default": {
                "oneOf": [{"type": "string", "enum": ["a", "b"]}, {"type": "null"}],
                "default": None,
            },
            "const_nullable": {
                "anyOf": [{"type": "string", "const": "proposal"}, {"type": "null"}],
            },
            "multi_branch": {
                "anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "null"}],
            },
            "overlapping_oneof_null": {
                "oneOf": [{"type": "null", "enum": [None]}, {"type": "null"}],
            },
            "both_enum_and_const": {
                "anyOf": [{"type": "string", "enum": ["a"], "const": "a"}, {"type": "null"}],
            },
            "branch_with_min_length": {
                "anyOf": [
                    {"type": "string", "enum": ["a", "bb"], "minLength": 2},
                    {"type": "null"},
                ],
            },
        },
    }
    normalized = normalize_mcp_input_schema(raw)
    assert normalized["properties"]["default"] == {
        "type": ["string", "null"],
        "enum": ["a", "b", None],
        "default": None,
    }
    assert normalized["properties"]["const_nullable"] == {
        "type": ["string", "null"],
        "enum": ["proposal", None],
    }
    assert "anyOf" in normalized["properties"]["multi_branch"]
    # Overlapping oneOf must NOT be rewritten (it rejects null in JSON Schema)
    assert "oneOf" in normalized["properties"]["overlapping_oneof_null"]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(
            normalized["properties"]["overlapping_oneof_null"]
        ).validate(None)
    # Schemas with both enum and const or branch-specific constraints are left untouched
    assert "anyOf" in normalized["properties"]["both_enum_and_const"]
    assert "anyOf" in normalized["properties"]["branch_with_min_length"]
