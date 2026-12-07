"""The ``accession-admin`` pieces ``accession agent add`` (install.sh) scripts against:
``tokens create`` without ``--sponsor``, ``--token-only`` (create and rotate), ``tokens snippet
--agent-url`` / ``--format hermes-http``, ``mcp status|on|off`` and ``clients info|export``."""

from __future__ import annotations

import io
import json
import re
import tarfile
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.admin import cli
from accession.config import Settings
from accession.db.session import Database
from accession.security.actor import Role
from tests.auth_helpers import LOCAL, ME, audit_rows, bearer, scalar
from tests.factory import insert_user

TOKEN_RE = re.compile(r"acc_[a-z0-9]{12}_[A-Za-z0-9_-]{43}")


@pytest.fixture
def env(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    return settings


@pytest.fixture
def ada(db: Database) -> str:
    return insert_user(db, "ada", Role.ADMIN)


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


# ------------------------------------------------------------------ create, token-only


def test_create_without_sponsor_uses_the_only_admin_and_token_only_prints_just_the_secret(
    env: Settings, db: Database, ada: str, app: FastAPI, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run(
        capsys,
        "tokens",
        "create",
        "--name",
        "malcador",
        "--scope",
        "catalog:read",
        "--scope",
        "proposals:write",
        "--token-only",
    )
    assert code == 0, err
    assert out.count("\n") == 1 and TOKEN_RE.fullmatch(out.strip())
    token = out.strip()
    assert "agent:malcador" in err and token not in err and token[17:] not in err
    assert scalar(db, "SELECT sponsor_user_id FROM agent_tokens") == ada
    with TestClient(app, base_url=LOCAL) as agent:
        assert agent.get(ME, headers=bearer(token)).status_code == 200

    code, out, err = _run(capsys, "tokens", "rotate", "malcador", "--token-only")
    assert code == 0, err
    new = out.strip()
    assert TOKEN_RE.fullmatch(new) and new != token and new not in err
    with TestClient(app, base_url=LOCAL) as agent:
        assert agent.get(ME, headers=bearer(token)).status_code == 401
        assert agent.get(ME, headers=bearer(new)).status_code == 200


def test_token_only_dry_run_prints_nothing_on_stdout(
    env: Settings, db: Database, ada: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run(
        capsys, "tokens", "create", "--name", "bot", "--scope", "catalog:read", "--token-only",
        "--dry-run",
    )  # fmt: skip
    assert code == 0 and out == "" and "dry run" in err
    assert scalar(db, "SELECT count(*) FROM agent_tokens") == 0


def test_token_only_excludes_json_and_out(
    env: Settings, ada: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["tokens", "create", "--name", "b", "--scope", "catalog:read", "--json",
                  "--token-only"])  # fmt: skip
    assert exc.value.code == 2


def test_create_without_sponsor_needs_exactly_one_admin(
    env: Settings, db: Database, ada: str, capsys: pytest.CaptureFixture[str]
) -> None:
    insert_user(db, "zoe", Role.ADMIN)
    code, _, err = _run(
        capsys, "tokens", "create", "--name", "bot", "--scope", "catalog:read", "--admin", "ada"
    )
    assert code == 1 and "--sponsor" in err
    code, _, err = _run(
        capsys, "tokens", "create", "--name", "bot", "--scope", "catalog:read", "--admin", "ada",
        "--sponsor", "zoe", "--token-only",
    )  # fmt: skip
    assert code == 0, err


# ---------------------------------------------------------------------------- snippet


def test_snippet_agent_url_wins_over_the_base_url_and_hermes_http_is_one_entry(
    env: Settings, db: Database, ada: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, token, _ = _run(
        capsys, "tokens", "create", "--name", "malcador", "--scope", "catalog:read", "--token-only"
    )
    assert code == 0
    assert _run(capsys, "set-base-url", "https://catalog.example.lan")[0] == 0
    code, out, err = _run(
        capsys, "tokens", "snippet", "malcador", "--agent-url", "http://127.0.0.1:8090/",
        "--format", "hermes-http",
    )  # fmt: skip
    assert code == 0, err
    assert out.startswith("mcp_servers:\n  accession:\n")
    assert 'url: "http://127.0.0.1:8090/mcp"' in out
    assert "catalog.example.lan" not in out and "command:" not in out
    assert "${ACCESSION_TOKEN}" in out and token.strip() not in out
    code, out, _ = _run(capsys, "tokens", "snippet", "malcador")
    assert code == 0 and "https://catalog.example.lan/mcp" in out


@pytest.mark.parametrize("bad", ["127.0.0.1:8080", "ftp://x", "http://h/path", "http://"])
def test_snippet_agent_url_must_be_an_origin(
    env: Settings, db: Database, ada: str, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    _run(capsys, "tokens", "create", "--name", "malcador", "--scope", "catalog:read")
    code, _, err = _run(capsys, "tokens", "snippet", "malcador", "--agent-url", bad)
    assert code == 1 and "--agent-url" in err


# -------------------------------------------------------------------------------- mcp


def test_mcp_status_on_off_is_audited_and_applies_at_once(
    env: Settings,
    db: Database,
    ada: str,
    app: FastAPI,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, _ = _run(capsys, "mcp")
    assert code == 0 and out.strip() == "mcp_enabled = false (default)"
    code, out, _ = _run(capsys, "mcp", "on")
    assert code == 0 and out.strip() == "mcp_enabled = true (setting)"
    (row,) = audit_rows(db, "settings.updated")
    assert row["actor_label"] == "system:admin-cli" and row["entity_id"] == "mcp_enabled"
    code, out, _ = _run(capsys, "mcp", "on")  # already on: no second audit entry
    assert code == 0 and len(audit_rows(db, "settings.updated")) == 1
    code, out, _ = _run(capsys, "mcp", "status")
    assert out.strip() == "mcp_enabled = true (setting)"
    with TestClient(app, base_url=LOCAL) as http:  # the running app sees it on the next request
        assert http.post("/mcp", json={}).status_code == 401  # on: asks for a token
        assert _run(capsys, "mcp", "off")[0] == 0
        assert http.post("/mcp", json={}).status_code == 404  # off: MCP_DISABLED


def test_mcp_env_lock(
    env: Settings,
    db: Database,
    ada: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("MCP_ENABLED", "false")
    code, out, _ = _run(capsys, "mcp")
    assert code == 0 and out.strip() == "mcp_enabled = false (environment)"
    code, _, err = _run(capsys, "mcp", "on")
    assert code == 1 and "MCP_ENABLED=false is set in the environment" in err
    assert _run(capsys, "mcp", "off")[0] == 0  # already what the environment says
    assert audit_rows(db, "settings.updated") == []


# ---------------------------------------------------------------------------- clients


def _bundle(root: Path) -> None:
    (root / "wheels").mkdir(parents=True)
    (root / "accessionctl-1.0.0rc1-py3-none-any.whl").write_bytes(b"wheel")
    (root / "wheels" / "httpx-0.28.1-py3-none-any.whl").write_bytes(b"dep")
    (root / "agent-skill" / "accession").mkdir(parents=True)
    (root / "agent-skill" / "accession" / "SKILL.md").write_text("# skill\n")


class _Pipe(io.TextIOWrapper):
    def isatty(self) -> bool:
        return False


def test_clients_info_and_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "clients"
    _bundle(root)
    monkeypatch.setenv("ACCESSION_CLIENTS_DIR", str(root))
    code, out, _ = _run(capsys, "clients", "info")
    info = dict(line.split("=", 1) for line in out.splitlines())
    assert code == 0 and info["wheel"] == "accessionctl-1.0.0rc1-py3-none-any.whl"
    assert info["version"] == "1.0.0rc1" and info["dependencies"] == "1"
    assert info["skill"] == "agent-skill/accession" and info["python"].startswith("3.")

    raw = io.BytesIO()
    monkeypatch.setattr("sys.stdout", _Pipe(raw, encoding="utf-8"))
    assert cli.main(["clients", "export"]) == 0
    with tarfile.open(fileobj=io.BytesIO(raw.getvalue())) as tar:
        names = tar.getnames()
        members = {m.name: m for m in tar.getmembers()}
        skill = tar.extractfile("agent-skill/accession/SKILL.md")
        assert skill is not None and skill.read() == b"# skill\n"
    assert "accessionctl-1.0.0rc1-py3-none-any.whl" in names
    assert "wheels/httpx-0.28.1-py3-none-any.whl" in names
    assert all(m.uid == 0 and m.uname == "" for m in members.values())


def test_clients_missing_bundle_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ACCESSION_CLIENTS_DIR", str(tmp_path / "none"))
    code, _, err = _run(capsys, "clients", "info")
    assert code == 1 and "no agent client bundle" in err
    code, _, err = _run(capsys, "clients", "export")
    assert code == 1 and "no agent client bundle" in err
    code, out, _ = _run(capsys, "clients")
    assert code == 2 and "export" in out


def test_clients_export_refuses_a_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _bundle(tmp_path / "c")
    monkeypatch.setenv("ACCESSION_CLIENTS_DIR", str(tmp_path / "c"))
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    code, _, err = _run(capsys, "clients", "export")
    assert code == 2 and "terminal" in err
    assert json.dumps(err)  # printed, not raised
