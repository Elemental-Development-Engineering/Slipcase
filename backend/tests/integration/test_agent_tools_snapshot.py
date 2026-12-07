"""``docs/agent-tools.json`` (M6-08): the committed ``tools/list`` must match the live server.

The generator is ``scripts/agent_tools_snapshot.py`` (``make agent-tools``); this is the same
drift check as the OpenAPI snapshot's.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

from accession.mcp import TOOL_NAMES

ROOT = Path(__file__).resolve().parents[3]


def _generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "agent_tools_snapshot", ROOT / "scripts" / "agent_tools_snapshot.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_snapshot_tool_is_deterministic_and_checkable(tmp_path: Path) -> None:
    gen = _generator()
    out = tmp_path / "agent-tools.json"
    assert gen.main(["--check", "--out", str(out)]) == 1  # a missing file is drift
    assert gen.main(["--out", str(out)]) == 0
    first = out.read_text()
    assert gen.main(["--check", "--out", str(out)]) == 0
    out.write_text(first.replace("catalog_search", "catalog_searsh", 1))
    assert gen.main(["--check", "--out", str(out)]) == 1


def test_committed_agent_tools_are_current() -> None:
    gen = _generator()
    path: Path = gen.DEFAULT_PATH
    assert path.is_file(), "run `make agent-tools`"
    assert path.read_text(encoding="utf-8") == gen.render(gen.build_tools()), (
        "docs/agent-tools.json is stale; run `make agent-tools`"
    )


def test_agent_tools_file_lists_every_tool_in_server_order() -> None:
    gen = _generator()
    tools = json.loads(Path(gen.DEFAULT_PATH).read_text(encoding="utf-8"))["tools"]
    assert [t["name"] for t in tools] == list(TOOL_NAMES)
    for tool in tools:
        assert tool["description"] and tool["inputSchema"]["type"] == "object"
