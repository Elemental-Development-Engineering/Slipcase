"""MCP input schema interoperability tests for nullable enum fields."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load_tools() -> list[dict[str, Any]]:
    data = json.loads((ROOT / "docs" / "agent-tools.json").read_text(encoding="utf-8"))
    return list(data["tools"])


def _find_nullable_enum_nodes(node: Any, path: str = "") -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    if isinstance(node, dict):
        if "anyOf" in node or "oneOf" in node:
            for union_key in ("anyOf", "oneOf"):
                branches = node.get(union_key)
                if isinstance(branches, list):
                    has_null = any(b == {"type": "null"} for b in branches)
                    has_enum = any(isinstance(b, dict) and "enum" in b for b in branches)
                    assert not (has_null and has_enum), f"unnormalized nullable enum at {path}"
        if "enum" in node and isinstance(node.get("type"), list) and "null" in node["type"]:
            found.append((path, node))
        for key, value in node.items():
            if key in {"enum", "const", "default", "example", "examples"}:
                continue
            found.extend(_find_nullable_enum_nodes(value, f"{path}.{key}" if path else key))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            found.extend(_find_nullable_enum_nodes(item, f"{path}[{idx}]"))
    return found


def _simulate_client_nullable_roundtrip(node: Any) -> Any:
    """Simulate MCP clients that flatten ``type: [T, "null"]`` into ``nullable: true``."""
    if isinstance(node, list):
        return [_simulate_client_nullable_roundtrip(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in {"enum", "const", "default", "example", "examples"}:
            out[key] = value
        else:
            out[key] = _simulate_client_nullable_roundtrip(value)
    schema_type = out.get("type")
    if isinstance(schema_type, list) and "null" in schema_type:
        non_null = [t for t in schema_type if t != "null"]
        if len(non_null) == 1:
            out["type"] = [*non_null, "null"]
    return out


def test_all_mcp_nullable_enums_are_normalized_and_accept_null() -> None:
    tools = _load_tools()
    nullable_enums: list[tuple[str, dict[str, Any]]] = []
    for tool in tools:
        nullable_enums.extend(_find_nullable_enum_nodes(tool["inputSchema"], tool["name"]))

    assert len(nullable_enums) >= 18
    for path, prop in nullable_enums:
        assert None in prop["enum"], f"{path} enum missing null"
        roundtripped = _simulate_client_nullable_roundtrip(prop)
        validator = jsonschema.Draft202012Validator(roundtripped)
        validator.validate(None)
        first_valid = next(v for v in prop["enum"] if v is not None)
        validator.validate(first_valid)
        with pytest.raises(jsonschema.ValidationError):
            validator.validate("__invalid_enum_value__")


def test_proposal_operation_input_accepts_null_omitted_and_valid_enum_values() -> None:
    tools = {t["name"]: t for t in _load_tools()}
    schema = tools["catalog_propose_change"]["inputSchema"]
    validator = jsonschema.Draft202012Validator(schema)

    # Explicit null on create (as documented in tool description)
    validator.validate(
        {
            "confidence_category": None,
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

    # Omitted optional fields
    validator.validate(
        {
            "operations": [
                {
                    "command": "CreateCatalogEntry",
                    "payload": {},
                }
            ]
        }
    )

    # Valid enum value on update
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

    # Invalid enum value must still be rejected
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
