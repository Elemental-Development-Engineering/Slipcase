"""``accession-admin reset-password`` and ``tokens rotate|scopes|snippet`` (M8 operator ops)."""

from __future__ import annotations

import io
import json
import os
import re
import stat
from pathlib import Path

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
    TOKENS,
    audit_rows,
    bearer,
    execute,
    login,
    scalar,
)
from tests.factory import FIXTURE_PASSWORD, count, insert_person, insert_user

TOKEN_RE = re.compile(r"acc_[a-z0-9]{12}_[A-Za-z0-9_-]{43}")
NEW_PASSWORD = "a brand new passphrase"


@pytest.fixture
def env(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    return settings


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def _password_file(tmp_path: Path, text: str, name: str = "pw") -> str:
    path = tmp_path / name
    path.write_text(text)
    path.chmod(0o600)
    return str(path)


def _sessions(db: Database, username: str) -> int:
    return int(
        scalar(
            db,
            "SELECT count(*) FROM user_sessions WHERE user_id = "
            "(SELECT id FROM users WHERE username = :u)",
            u=username,
        )
    )


# --------------------------------------------------------------------------- reset-password


def test_reset_password_changes_it_and_revokes_sessions(
    env: Settings,
    db: Database,
    app: FastAPI,
    client: TestClient,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    insert_user(db, "ada", Role.ADMIN)
    assert login(client, "ada").status_code == 200
    other = TestClient(app, base_url=LOCAL)
    assert login(other, "ada").status_code == 200
    assert _sessions(db, "ada") == 2
    before = scalar(db, "SELECT password_hash FROM users WHERE username = 'ada'")

    code, out, err = _run(
        capsys,
        "reset-password",
        "Ada",
        "--password-file",
        _password_file(tmp_path, NEW_PASSWORD + "\n"),
    )
    assert code == 0, err
    assert "2 session(s) revoked" in out
    assert NEW_PASSWORD not in out + err
    assert scalar(db, "SELECT password_hash FROM users WHERE username = 'ada'") != before
    assert _sessions(db, "ada") == 0
    assert client.get(ME).status_code == 401  # the old session is gone
    assert other.get(ME).status_code == 401

    assert login(client, "ada", FIXTURE_PASSWORD).status_code == 401  # the old password fails
    assert login(client, "ada", NEW_PASSWORD).status_code == 200

    (row,) = audit_rows(db, "user.password_reset")
    assert row["actor_label"] == "system:admin-cli" and row["entity_type"] == "user"
    assert NEW_PASSWORD not in json.dumps(row) and "argon" not in json.dumps(row)
    other.close()


def test_reset_password_works_for_any_role_and_the_prompt(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    insert_user(db, "kim", Role.VIEWER)
    stream = io.StringIO("")
    stream.isatty = lambda: True  # type: ignore[method-assign]
    monkeypatch.setattr("sys.stdin", stream)
    shown: list[str] = []
    answers = iter([NEW_PASSWORD, "something different"])

    def fake_getpass(prompt: str) -> str:
        shown.append(prompt)
        return next(answers)

    monkeypatch.setattr("getpass.getpass", fake_getpass)
    code, _, err = _run(capsys, "reset-password", "kim")
    assert code == 1 and "do not match" in err
    answers = iter([NEW_PASSWORD, NEW_PASSWORD])
    code, out, _ = _run(capsys, "reset-password", "kim")
    assert code == 0 and NEW_PASSWORD not in out
    assert len(audit_rows(db, "user.password_reset")) == 1  # only the confirmed one ran


def test_reset_password_without_a_terminal_or_file(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    insert_user(db, "ada", Role.ADMIN)
    monkeypatch.setattr("sys.stdin", io.StringIO(NEW_PASSWORD + "\n"))  # stdin is not read
    code, _, err = _run(capsys, "reset-password", "ada")
    assert code == 1 and "--password-file" in err
    code, _, err = _run(capsys, "reset-password", "ada", "--password-file", str(tmp_path / "nope"))
    assert code == 1 and "cannot read" in err
    code, _, err = _run(
        capsys, "reset-password", "ada", "--password-file", _password_file(tmp_path, "\n")
    )
    assert code == 1 and "empty" in err
    assert audit_rows(db, "user.password_reset") == []


def test_reset_password_from_stdin(
    env: Settings,
    db: Database,
    client: TestClient,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``docker compose exec -T accession accession-admin reset-password ada --password-stdin
    < newpw``: the container is read-only, so the password comes in on stdin (R1A-07)."""
    insert_user(db, "ada", Role.ADMIN)
    pw_file = _password_file(tmp_path, NEW_PASSWORD)
    monkeypatch.setattr("sys.stdin", io.StringIO(NEW_PASSWORD + "\n"))
    with pytest.raises(SystemExit) as exit_info:  # argparse: the two sources exclude each other
        cli.main(["reset-password", "ada", "--password-stdin", "--password-file", pw_file])
    assert exit_info.value.code == 2
    out, err = capsys.readouterr()
    assert "not allowed with argument" in err and NEW_PASSWORD not in out + err
    assert audit_rows(db, "user.password_reset") == []

    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    code, _, err = _run(capsys, "reset-password", "ada", "--password-stdin")
    assert code == 1 and "no password on standard input" in err
    monkeypatch.setattr("sys.stdin", io.StringIO("Zq9xW\n"))
    code, out, err = _run(capsys, "reset-password", "ada", "--password-stdin")
    assert code == 1 and "Zq9xW" not in out + err  # policy-checked, never echoed

    monkeypatch.setattr("sys.stdin", io.StringIO(NEW_PASSWORD + "\r\n" + "second line\n"))
    code, out, err = _run(capsys, "reset-password", "ada", "--password-stdin")
    assert code == 0, err
    assert NEW_PASSWORD not in out + err
    assert login(client, "ada", NEW_PASSWORD).status_code == 200  # newline stripped, one line
    assert len(audit_rows(db, "user.password_reset")) == 1


def test_reset_password_unknown_user_exits_non_zero(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code, _, err = _run(
        capsys, "reset-password", "ghost", "--password-file", _password_file(tmp_path, NEW_PASSWORD)
    )
    assert code == 1 and "no user" in err
    assert audit_rows(db, "user.password_reset") == []


@pytest.mark.parametrize(
    ("password", "message"),
    [("short", "at least 12 characters"), ("ADALOVELACE1", "must not be the username")],
)
def test_reset_password_enforces_the_policy(
    env: Settings,
    db: Database,
    client: TestClient,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    password: str,
    message: str,
) -> None:
    insert_user(db, "adalovelace1", Role.EDITOR)
    assert login(client, "adalovelace1").status_code == 200
    code, out, err = _run(
        capsys,
        "reset-password",
        "adalovelace1",
        "--password-file",
        _password_file(tmp_path, password),
    )
    assert code == 1 and message in err
    assert password not in out + err  # never echoed back
    assert _sessions(db, "adalovelace1") == 1  # nothing changed
    assert login(client, "adalovelace1", FIXTURE_PASSWORD).status_code == 200
    assert audit_rows(db, "user.password_reset") == []


def test_reset_password_never_takes_the_password_as_an_argument(env: Settings) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["reset-password", "ada", "--password", NEW_PASSWORD])
    assert exc.value.code == 2


# --------------------------------------------------------------------------- tokens


@pytest.fixture
def people(db: Database) -> dict[str, str]:
    ben_person = insert_person(db, "Ben")
    ada = insert_user(db, "ada", Role.ADMIN)
    ben = insert_user(db, "ben", Role.EDITOR, person_id=ben_person)
    execute(
        db,
        "INSERT INTO user_person_access (user_id, person_id, permission, granted_by_actor) "
        "VALUES (:u, :p, 'edit', 'user:ada')",
        u=ben,
        p=ben_person,
    )
    return {"ada": ada, "ben": ben}


def _create(capsys: pytest.CaptureFixture[str], name: str = "malcador", *scopes: str) -> str:
    code, out, err = _run(
        capsys,
        "tokens",
        "create",
        "--name",
        name,
        "--sponsor",
        "ben",
        *[a for s in (scopes or ("catalog:read",)) for a in ("--scope", s)],
        "--grant",
        "Ben:edit",
    )
    assert code == 0, err
    (token,) = TOKEN_RE.findall(out)
    return token


def test_rotate_kills_the_old_secret_and_prints_the_new_one_once(
    env: Settings,
    db: Database,
    people: dict[str, str],
    app: FastAPI,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old = _create(capsys)
    code, out, err = _run(capsys, "tokens", "rotate", "malcador")
    assert code == 0, err
    (new,) = TOKEN_RE.findall(out)
    assert new != old and "shown once" in out
    assert scalar(db, "SELECT rotated_at FROM agent_tokens") is not None
    with TestClient(app, base_url=LOCAL) as agent:
        gone = agent.get(ME, headers=bearer(old))
        assert gone.status_code == 401
        assert agent.get(ME, headers=bearer(new)).status_code == 200
    (row,) = audit_rows(db, "agent_token.rotated")
    assert row["actor_label"] == "system:admin-cli"
    assert new[17:] not in json.dumps(row)
    code, out, _ = _run(capsys, "tokens", "list")
    assert new not in out and new[17:] not in out


def test_rotate_out_writes_a_0600_file_and_prints_no_secret(
    env: Settings,
    db: Database,
    people: dict[str, str],
    app: FastAPI,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _create(capsys)
    target = tmp_path / "malcador.token"
    code, out, _ = _run(capsys, "tokens", "rotate", "malcador", "--out", str(target))
    assert code == 0 and not TOKEN_RE.search(out) and str(target) in out
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600
    new = target.read_text().strip()
    assert TOKEN_RE.fullmatch(new)
    with TestClient(app, base_url=LOCAL) as agent:
        assert agent.get(ME, headers=bearer(new)).status_code == 200
    code, out, err = _run(capsys, "tokens", "rotate", "malcador", "--out", str(target))
    assert code == 1 and "already exists" in err  # never overwrites
    assert not TOKEN_RE.search(out + err)
    assert target.read_text().strip() == new  # the file is untouched
    assert len(audit_rows(db, "agent_token.rotated")) == 2


def test_rotate_json_and_refusals(
    env: Settings, db: Database, people: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    _create(capsys)
    code, out, _ = _run(capsys, "tokens", "rotate", "malcador", "--json")
    body = json.loads(out)
    assert code == 0 and TOKEN_RE.fullmatch(body["token"])
    _run(capsys, "tokens", "revoke", "malcador")
    code, _, err = _run(capsys, "tokens", "rotate", "malcador")
    assert code == 1 and "no token" in err
    code, _, err = _run(capsys, "tokens", "rotate", body["agent_token"]["id"])
    assert code == 1 and "revoked" in err.lower()


def test_scopes_set_add_remove_and_validation(
    env: Settings,
    db: Database,
    people: dict[str, str],
    app: FastAPI,
    capsys: pytest.CaptureFixture[str],
) -> None:
    token = _create(capsys, "malcador", "catalog:read")
    code, out, _ = _run(capsys, "tokens", "scopes", "malcador")
    assert code == 0 and "scopes=catalog:read" in out
    code, out, err = _run(capsys, "tokens", "scopes", "malcador", "--add", "proposals:write")
    assert code == 0, err
    assert "catalog:read,proposals:write" in out
    code, out, _ = _run(capsys, "tokens", "scopes", "malcador", "--remove", "catalog:read")
    assert code == 0 and "scopes=proposals:write" in out
    code, out, _ = _run(
        capsys, "tokens", "scopes", "malcador", "--set", "catalog:read, catalog:write"
    )
    assert code == 0 and "scopes=catalog:read,catalog:write" in out
    updated = audit_rows(db, "agent_token.updated")
    assert len(updated) == 3 and updated[0]["actor_label"] == "system:admin-cli"
    with TestClient(app, base_url=LOCAL) as agent:
        assert agent.get(ME, headers=bearer(token)).status_code == 200  # same secret

    for bad, message in (
        ("admin", "admin cannot be granted"),
        ("proposals:approve", "proposals:approve cannot be granted"),
        ("nonsense:scope", "Unknown scope"),
    ):
        code, _, err = _run(capsys, "tokens", "scopes", "malcador", "--add", bad)
        assert code == 1 and message in err, bad
    code, _, err = _run(capsys, "tokens", "scopes", "malcador", "--set", "settings:write,admin")
    assert code == 1
    code, _, err = _run(
        capsys, "tokens", "scopes", "malcador", "--remove", "catalog:read,catalog:write"
    )
    assert code == 1 and "at least one scope" in err
    assert len(audit_rows(db, "agent_token.updated")) == 3  # refusals changed nothing


def test_scopes_cannot_exceed_the_sponsor(
    env: Settings, db: Database, people: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    viewer_person = insert_person(db, "Vi")
    insert_user(db, "vera", Role.VIEWER, person_id=viewer_person)
    code, _, err = _run(
        capsys, "tokens", "create", "--name", "vbot", "--sponsor", "vera", "--scope", "catalog:read"
    )
    assert code == 0, err
    code, _, err = _run(capsys, "tokens", "scopes", "vbot", "--add", "catalog:write")
    assert code == 1 and "sponsor does not hold catalog:write" in err
    assert scalar(db, "SELECT scopes FROM agent_tokens WHERE name = 'vbot'") == '["catalog:read"]'


def test_snippet_equals_the_endpoint_and_has_no_secret(
    env: Settings,
    db: Database,
    people: dict[str, str],
    app: FastAPI,
    client: TestClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    token = _create(capsys, "malcador", "catalog:read", "proposals:write")
    code, _, err = _run(capsys, "set-base-url", LOCAL)
    assert code == 0, err
    token_id = scalar(db, "SELECT id FROM agent_tokens")
    assert login(client, "ada").status_code == 200
    endpoint = client.get(f"{TOKENS}/{token_id}/snippets")
    assert endpoint.status_code == 200, endpoint.text

    code, out, err = _run(capsys, "tokens", "snippet", "malcador", "--format", "json")
    assert code == 0, err
    assert json.loads(out) == endpoint.json()
    assert token not in out and token[17:] not in out
    assert "${ACCESSION_TOKEN}" in out

    code, text, _ = _run(capsys, "tokens", "snippet", token_id)  # hermes is the default
    assert code == 0
    for item in endpoint.json()["snippets"]:
        if item["kind"] in ("hermes_http", "hermes_stdio"):
            assert item["text"].rstrip("\n") in text
    assert "include: [" in text and "${ACCESSION_TOKEN}" in text
    assert token not in text and token[17:] not in text


def test_snippet_needs_a_base_url(
    env: Settings, db: Database, people: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    _create(capsys)
    code, _, err = _run(capsys, "tokens", "snippet", "malcador")
    assert code == 1 and "--base-url" in err
    code, out, _ = _run(
        capsys, "tokens", "snippet", "malcador", "--base-url", "http://192.168.1.5:8080/"
    )
    assert code == 0 and "http://192.168.1.5:8080/mcp" in out
    assert count(db, "agent_tokens") == 1
