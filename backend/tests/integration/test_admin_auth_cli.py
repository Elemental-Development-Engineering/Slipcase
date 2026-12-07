"""``accession-admin create-admin`` and ``tokens create|list|revoke`` (M1-04/M1-05)."""

from __future__ import annotations

import io
import json
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from accession.admin import cli
from accession.config import Settings
from accession.db.session import Database
from accession.security.actor import Role
from tests.auth_helpers import (
    LOCAL,
    ME,
    SETUP,
    SETUP_PASSWORD,
    audit_rows,
    bearer,
    execute,
    fresh_code,
    login,
    scalar,
    setup_body,
    stored_base_url,
)
from tests.factory import count, insert_person, insert_user

TOKEN_RE = re.compile(r"^acc_[a-z0-9]{12}_[A-Za-z0-9_-]{43}$", re.MULTILINE)


@pytest.fixture
def env(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    return settings


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def _stdin(monkeypatch: pytest.MonkeyPatch, text: str, *, tty: bool = False) -> None:
    stream = io.StringIO(text)
    stream.isatty = lambda: tty  # type: ignore[method-assign]
    monkeypatch.setattr("sys.stdin", stream)


# --------------------------------------------------------------------------- create-admin


def test_create_admin_from_stdin_then_login(
    env: Settings,
    db: Database,
    app: FastAPI,
    client: TestClient,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stdin(monkeypatch, SETUP_PASSWORD + "\n")
    code, out, _ = _run(
        capsys, "create-admin", "--username", "Ada", "--display-name", "Ada", "--password-stdin"
    )
    assert code == 0 and "created admin ada" in out and "no base URL configured yet" in out
    assert SETUP_PASSWORD not in out
    assert scalar(db, "SELECT role FROM users WHERE username = 'ada'") == "admin"
    assert count(db, "people") == 1 and count(db, "user_person_access") == 1
    assert stored_base_url(db) is None  # the first-run Host exemption continues
    actions = [r["action"] for r in audit_rows(db)]
    assert actions == ["user.created", "setup.completed"]
    assert all(r["actor_label"] == "system:admin-cli" for r in audit_rows(db))
    assert SETUP_PASSWORD not in json.dumps(audit_rows(db))
    r = login(client, "ada", SETUP_PASSWORD)
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
    r = client.post(SETUP, json=setup_body(fresh_code(app)), headers={"Origin": LOCAL})
    assert r.status_code == 409 and r.json()["error"]["code"] == "SETUP_ALREADY_COMPLETE"


def test_create_admin_with_base_url(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stdin(monkeypatch, SETUP_PASSWORD + "\n")
    code, out, _ = _run(
        capsys,
        "create-admin",
        "--username=ada",
        "--display-name=Ada",
        "--password-stdin",
        "--base-url",
        "HTTPS://Catalog.LAN/",
    )
    assert code == 0 and "base_url = https://catalog.lan" in out
    assert stored_base_url(db) == "https://catalog.lan"
    assert [r["action"] for r in audit_rows(db)] == [
        "user.created",
        "setup.completed",
        "settings.updated",
    ]


def test_create_admin_never_takes_the_password_as_an_argument(
    env: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["create-admin", "--username", "ada", "--password", SETUP_PASSWORD])
    assert exc.value.code == 2


def test_create_admin_without_a_terminal_or_stdin(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stdin(monkeypatch, "")
    code, _, err = _run(capsys, "create-admin", "--username", "ada", "--display-name", "Ada")
    assert code == 1 and "--password-stdin" in err
    code, _, err = _run(capsys, "create-admin", "--display-name", "Ada", "--password-stdin")
    assert code == 1 and "--username is required" in err
    code, _, err = _run(
        capsys, "create-admin", "--username", "ada", "--display-name", "Ada", "--password-stdin"
    )
    assert code == 1 and "no password" in err
    assert count(db, "users") == 0


def test_create_admin_interactive_prompts(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stdin(monkeypatch, "", tty=True)
    answers = iter(["ada", "Ada"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    passwords = iter([SETUP_PASSWORD, "different password"])
    monkeypatch.setattr("getpass.getpass", lambda prompt: next(passwords))
    code, _, err = _run(capsys, "create-admin")
    assert code == 1 and "do not match" in err
    answers = iter(["ada", "Ada"])
    passwords = iter([SETUP_PASSWORD, SETUP_PASSWORD])
    code, out, _ = _run(capsys, "create-admin")
    assert code == 0 and "created admin ada" in out


@pytest.mark.parametrize(
    ("argv", "stdin", "message"),
    [
        (["--username", "a"], SETUP_PASSWORD, "Usernames are 3-32"),
        (["--username", "ada"], "short", "at least 12 characters"),
        (["--username", "ada"], "ada", "at least 12 characters"),
        (["--username", "adalovelace1"], "ADALOVELACE1", "must not be the username"),
        (["--username", "ada", "--base-url", "ftp://x"], SETUP_PASSWORD, "--base-url"),
    ],
)
def test_create_admin_validation(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    stdin: str,
    message: str,
) -> None:
    _stdin(monkeypatch, stdin + "\n")
    code, _, err = _run(capsys, "create-admin", "--display-name", "Ada", "--password-stdin", *argv)
    assert code == 1 and message in err
    assert count(db, "users") == 0


def test_create_admin_rejects_a_taken_username(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    insert_user(db, "ada", Role.ADMIN)
    _stdin(monkeypatch, SETUP_PASSWORD + "\n")
    code, _, err = _run(
        capsys, "create-admin", "--username", "ada", "--display-name", "Ada 2", "--password-stdin"
    )
    assert code == 1 and "username is taken" in err
    _stdin(monkeypatch, SETUP_PASSWORD + "\n")
    code, _, _ = _run(
        capsys, "create-admin", "--username", "bob", "--display-name", "Bob", "--password-stdin"
    )
    assert code == 0  # recovery: a second admin may be created while users exist
    assert [r["action"] for r in audit_rows(db)] == ["user.created"]  # not setup.completed


# --------------------------------------------------------------------------- tokens


@pytest.fixture
def people(db: Database) -> dict[str, str]:
    ben_person = insert_person(db, "Ben")
    insert_person(db, "Kid")
    ada = insert_user(db, "ada", Role.ADMIN)
    ben = insert_user(db, "ben", Role.EDITOR, person_id=ben_person)
    execute(
        db,
        "INSERT INTO user_person_access (user_id, person_id, permission, granted_by_actor) "
        "VALUES (:u, :p, 'edit', 'user:ada')",
        u=ben,
        p=ben_person,
    )
    return {"ada": ada, "ben": ben, "ben_person": ben_person}


def test_tokens_create_list_revoke(
    env: Settings,
    db: Database,
    people: dict[str, str],
    app: FastAPI,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, _ = _run(
        capsys,
        "tokens",
        "create",
        "--name",
        "malcador",
        "--sponsor",
        "ben",
        "--scope",
        "catalog:read",
        "--scope",
        "proposals:write",
        "--grant",
        "Ben:edit",
        "--default-person",
        "ben",
        "--expires-in-days",
        "30",
    )
    assert code == 0 and "shown once" in out
    tokens = TOKEN_RE.findall(out)
    assert len(tokens) == 1
    token = tokens[0]
    assert scalar(db, "SELECT created_by_user_id FROM agent_tokens") == people["ada"]
    created = audit_rows(db, "agent_token.created")
    assert created[0]["actor_label"] == "system:admin-cli"
    assert token[17:] not in json.dumps(created)

    with TestClient(app, base_url=LOCAL) as agent:
        me = agent.get(ME, headers=bearer(token)).json()
        assert me["profiles"][0]["permission"] == "edit"

    code, out, _ = _run(capsys, "tokens", "list")
    assert code == 0 and "agent:malcador  ACTIVE  sponsor=ben" in out and token not in out
    assert token[17:] not in out
    code, out, _ = _run(capsys, "tokens", "list", "--json")
    listed = json.loads(out)
    assert listed["total"] == 1 and listed["items"][0]["status"] == "ACTIVE"

    code, out, _ = _run(capsys, "tokens", "revoke", "malcador", "--reason", "rotated")
    assert code == 0 and "REVOKED" in out
    code, out, _ = _run(capsys, "tokens", "revoke", token[4:16])  # by public id, repeat
    assert code == 0 and "REVOKED" in out
    assert len(audit_rows(db, "agent_token.revoked")) == 1
    assert scalar(db, "SELECT revoked_by_user_id FROM agent_tokens") == people["ada"]
    with TestClient(app, base_url=LOCAL) as agent:
        r = agent.get(ME, headers=bearer(token))
        assert r.status_code == 401 and r.json()["error"]["details"]["reason"] == "revoked"
    code, out, _ = _run(capsys, "tokens", "list", "--status", "ACTIVE")
    assert code == 0 and "no agent tokens" in out


def test_tokens_create_dry_run_and_json(
    env: Settings, db: Database, people: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    base = ["tokens", "create", "--name", "bot", "--sponsor", "ben", "--scope", "catalog:read"]
    code, out, _ = _run(capsys, *base, "--dry-run")
    assert code == 0 and "dry run" in out and not TOKEN_RE.search(out)
    assert count(db, "agent_tokens") == 0
    code, out, _ = _run(capsys, *base, "--json")
    body = json.loads(out)
    assert TOKEN_RE.fullmatch(body["token"]) and body["agent_token"]["name"] == "bot"


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--scope", "admin"], "admin cannot be granted"),
        (["--scope", "proposals:approve"], "proposals:approve cannot be granted"),
        (["--scope", "catalog:read", "--grant", "Kid"], "does not have this access"),
        (["--scope", "catalog:read", "--grant", "Nobody"], "no person"),
        (["--scope", "catalog:read", "--expires-in-days", "0"], "--expires-in-days"),
        (["--scope", "catalog:read", "--expires-at", "2030-01-01T00:00:00"], "time zone"),
        (["--scope", "catalog:read", "--admin", "ben"], "not an active admin"),
    ],
)
def test_tokens_create_errors(
    env: Settings,
    db: Database,
    people: dict[str, str],
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
    message: str,
) -> None:
    code, _, err = _run(capsys, "tokens", "create", "--name", "bot", "--sponsor", "ben", *extra)
    assert code == 1 and message in err
    assert count(db, "agent_tokens") == 0


def test_tokens_admin_must_be_named_when_ambiguous(
    env: Settings, db: Database, people: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    insert_user(db, "zoe", Role.ADMIN)
    base = ["tokens", "create", "--name", "bot", "--sponsor", "ben", "--scope", "catalog:read"]
    code, _, err = _run(capsys, *base)
    assert code == 1 and "--admin" in err
    code, _, _ = _run(capsys, *base, "--admin", "zoe")
    assert code == 0


def test_tokens_without_an_action_prints_help(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _run(capsys, "tokens")
    assert code == 2 and "create" in out and "revoke" in out
    code, _, _ = _run(capsys, "tokens", "revoke", "nope", "--admin", "nobody")
    assert code == 1
