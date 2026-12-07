"""``accession-admin`` (M1-07 set-base-url/doctor/migrate, M1-10 snapshot/restore-snapshot)."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import pytest
from sqlalchemy import text

from accession.admin import cli
from accession.config import Settings
from accession.db.engine import create_db_engine
from accession.db.session import Database
from accession.security.auto_tls import ensure_certificate
from accession.services import search_index
from tests.factory import count, insert_work


@pytest.fixture
def env(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    return settings


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_help_and_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(capsys)[0] == 2
    parser = cli.build_parser()
    names = set(parser._subparsers._group_actions[0].choices)  # type: ignore[union-attr]
    assert {"migrate", "set-base-url", "doctor", "snapshot", "restore-snapshot"} <= names


def test_config_error_exits_2(
    env: Settings, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TZ", "Not/AZone")
    code, _, err = _run(capsys, "doctor")
    assert code == 2 and "TZ" in err


# --------------------------------------------------------------------------- migrate


def test_migrate_fresh_then_idempotent(env: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(capsys, "migrate")
    assert code == 0 and "migrated: (empty) -> db006_proposals" in out
    assert "snapshot:" not in out  # nothing to protect on an empty database
    code, out, _ = _run(capsys, "migrate")
    assert code == 0 and "already at head: db006_proposals" in out
    assert oct(env.data_dir.stat().st_mode & 0o777) == oct(0o700)


# --------------------------------------------------------------------------- set-base-url


def test_set_base_url_audited_as_admin_cli(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _run(capsys, "set-base-url", "HTTPS://Catalog.LAN")
    assert code == 0 and out.strip() == "base_url = https://catalog.lan"
    with db.read() as s:
        stored = s.execute(text("SELECT value FROM app_settings WHERE key='base_url'")).scalar()
        audit = s.execute(
            text("SELECT action, actor_kind, actor_label, entity_id FROM audit_events")
        ).all()
    assert stored == '"https://catalog.lan"'
    assert [tuple(a) for a in audit] == [
        ("settings.updated", "system", "system:admin-cli", "base_url")
    ]


def test_set_base_url_rejects_invalid(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _run(capsys, "set-base-url", "ftp://x")
    assert code == 1 and "error:" in err and "base_url" in err
    assert count(db, "audit_events") == 0


def test_set_base_url_refuses_when_env_set(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BASE_URL", "https://env.lan")
    code, _, err = _run(capsys, "set-base-url", "https://catalog.lan")
    assert code == 1 and "BASE_URL is set in the environment" in err
    assert count(db, "app_settings") == 0


# --------------------------------------------------------------------------- hosts


def _hosts_audit(db: Database) -> list[tuple[str, ...]]:
    with db.read() as s:
        rows = s.execute(
            text("SELECT action, actor_label, entity_id FROM audit_events ORDER BY rowid")
        ).all()
    return [tuple(r) for r in rows]


def test_hosts_add_list_remove_like_settings_other_addresses(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALLOWED_HOSTS", "env.lan")
    code, out, _ = _run(capsys, "hosts", "add", "Box.Tail1234.TS.net.", "nas.lan")
    assert code == 0
    assert out.splitlines() == [
        "box.tail1234.ts.net",
        "nas.lan",
        "(also from ALLOWED_HOSTS: env.lan)",
    ]
    # Idempotent: adding again changes nothing and audits nothing.
    assert _run(capsys, "hosts", "add", "nas.lan")[0] == 0
    code, out, _ = _run(capsys, "hosts", "remove", "box.tail1234.ts.net", "absent.lan")
    assert code == 0 and out.splitlines()[0] == "nas.lan"
    assert _run(capsys, "hosts", "remove", "box.tail1234.ts.net")[0] == 0
    code, out, _ = _run(capsys, "hosts", "list")
    assert out.splitlines() == ["nas.lan", "(also from ALLOWED_HOSTS: env.lan)"]
    with db.read() as s:
        stored = s.execute(text("SELECT value FROM app_settings WHERE key='allowed_hosts'"))
        assert json.loads(stored.scalar()) == ["nas.lan"]
    audit = _hosts_audit(db)
    assert [a[:3] for a in audit] == [
        ("settings.updated", "system:admin-cli", "allowed_hosts"),
        ("settings.updated", "system:admin-cli", "allowed_hosts"),
    ]


@pytest.mark.parametrize("bad", ["https://nas.lan", "nas.lan:8443", "*.lan", "bad_name"])
def test_hosts_add_rejects_what_settings_rejects(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str], bad: str
) -> None:
    code, _, err = _run(capsys, "hosts", "add", "ok.lan", bad)
    assert code == 1 and "error:" in err
    assert count(db, "audit_events") == 0 and count(db, "app_settings") == 0


# --------------------------------------------------------------------------- doctor


def test_doctor_base_url_wording_follows_the_claim(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.factory import insert_user

    _, out, _ = _run(capsys, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    assert checks["base_url"]["status"] == "warn"
    assert "first-run exemption" in checks["base_url"]["message"]
    insert_user(db, "ada")  # claimed, e.g. on http://localhost: no base URL derived
    _, out, _ = _run(capsys, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    assert checks["base_url"]["status"] == "ok"
    assert "not enforced" not in checks["base_url"]["message"]
    assert "localhost and private IP addresses" in checks["allowed_hosts"]["message"]


def test_doctor_shows_https_hosts_as_allowed_and_warns_on_refused_certificate_names(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.factory import insert_user

    insert_user(db, "ada")
    monkeypatch.setenv("HTTPS_HOSTS", "192.168.0.163,Harrison-Personal-MBP.local,bad_name")
    ensure_certificate(env.data_dir, ("192.168.0.163", "harrison-personal-mbp.local", "old.lan"))
    _, out, _ = _run(capsys, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    assert "harrison-personal-mbp.local" in checks["allowed_hosts"]["message"]
    assert "bad_name" not in checks["allowed_hosts"]["message"]
    # old.lan is still in the certificate (from an earlier HTTPS_HOSTS) but no longer allowed.
    assert checks["https_names"]["status"] == "warn"
    assert "old.lan" in checks["https_names"]["message"]
    assert "harrison-personal-mbp" not in checks["https_names"]["message"]
    monkeypatch.setenv("HTTPS_HOSTS", "192.168.0.163,Harrison-Personal-MBP.local,old.lan")
    _, out, _ = _run(capsys, "doctor", "--json")
    assert "https_names" not in {c["name"] for c in json.loads(out)}


def test_doctor_reports_checks(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _run(capsys, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    assert code == 0, out
    for name in ("data_dir", "database", "schema", "sqlite_fts5", "search_index"):
        assert checks[name]["status"] == "ok", checks[name]
    assert checks["base_url"]["status"] == "warn"  # first-run exemption still open
    assert "allowed_hosts" not in checks
    code, out, _ = _run(capsys, "doctor")
    assert "[  OK] data_dir" in out


def test_doctor_checks_secrets_modes_without_changing_or_reading_them(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    from accession.services.provider_credentials import write_credential

    def secrets_checks() -> list[dict[str, str]]:
        code, out, _ = _run(capsys, "doctor", "--json")
        assert code == 0, out  # warnings never fail doctor
        return [c for c in json.loads(out) if c["name"] == "secrets_permissions"]

    # No secrets/ yet: nothing to check.
    (only,) = secrets_checks()
    assert only["status"] == "ok"

    key = "0123456789abcdef0123456789abcdef"
    write_credential(env, "tmdb_api_key", key)
    secrets = env.data_dir / "secrets"
    (only,) = secrets_checks()
    assert only["status"] == "ok", only

    secrets.chmod(0o755)
    (secrets / "tmdb_api_key").chmod(0o644)
    checks = secrets_checks()
    assert all(c["status"] == "warn" for c in checks) and len(checks) == 2
    text = " ".join(c["message"] for c in checks)
    assert "0755" in text and "chmod 700" in text
    assert "tmdb_api_key" in text and "0644" in text and "chmod 600" in text
    assert key not in text
    # doctor only reports: the modes are left as they were.
    assert secrets.stat().st_mode & 0o777 == 0o755
    assert (secrets / "tmdb_api_key").stat().st_mode & 0o777 == 0o644


def test_doctor_describes_the_host_allowlist(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from accession.services.app_settings import store_setting

    monkeypatch.setenv("ALLOWED_HOSTS", "nas.lan")
    with db.write() as s:
        store_setting(s, "base_url", "http://192.168.0.9:8090", actor_label="a", now="x")
        store_setting(s, "allowed_hosts", ["books.lan"], actor_label="a", now="x")
    _, out, _ = _run(capsys, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    message = checks["allowed_hosts"]["message"]
    assert checks["allowed_hosts"]["status"] == "ok"
    assert "private IP addresses" in message and "nas.lan, books.lan" in message
    assert "Settings → Other addresses" in message
    assert checks["base_url_https"]["status"] == "ok"
    assert "https://192.168.0.9:8443" in checks["base_url_https"]["message"]


def test_doctor_warns_on_a_plain_http_base_url_without_automatic_https(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from accession.services.app_settings import store_setting

    monkeypatch.setenv("AUTO_HTTPS", "false")
    with db.write() as s:
        store_setting(s, "base_url", "http://192.168.0.9:8090", actor_label="a", now="x")
    _, out, _ = _run(capsys, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    assert checks["base_url_https"]["status"] == "warn"
    assert "photo-capture" in checks["base_url_https"]["message"]


def test_doctor_warns_when_the_data_dir_is_readable_by_others(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    """security.md T6: an agent account on the host must not read ``/data``; doctor says so."""
    env.data_dir.chmod(0o755)
    try:
        _, out, _ = _run(capsys, "doctor", "--json")
    finally:
        env.data_dir.chmod(0o700)
    check = {c["name"]: c for c in json.loads(out)}["data_dir_permissions"]
    assert (
        check["status"] == "warn" and "0755" in check["message"] and "chmod 700" in check["message"]
    )
    _, out, _ = _run(capsys, "doctor", "--json")
    assert {c["name"]: c for c in json.loads(out)}["data_dir_permissions"]["status"] == "ok"


def test_doctor_fails_without_data_dir(env: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(capsys, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    assert code == 1 and checks["data_dir"]["status"] == "fail"


def _tls_check(capsys: pytest.CaptureFixture[str]) -> dict[str, str]:
    _, out, _ = _run(capsys, "doctor", "--json")
    check: dict[str, str] = {c["name"]: c for c in json.loads(out)}["tls"]
    return check


def test_doctor_reports_automatic_https(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-0014: port, fingerprint, expiry and names; never creates the certificate itself."""
    check = _tls_check(capsys)
    assert check["status"] == "ok" and "automatic HTTPS on port 8443" in check["message"]
    assert "no certificate yet" in check["message"]
    assert not (env.data_dir / "tls").exists()

    cert = ensure_certificate(env.data_dir, ("nas.lan",), hostname="box")
    monkeypatch.setenv("HTTPS_HOSTS", "nas.lan")
    monkeypatch.setenv("PUBLISHED_HTTPS_PORT", "18443")
    check = _tls_check(capsys)
    assert check["status"] == "ok", check
    message = check["message"]
    assert "port 8443 (published as 18443)" in message
    assert cert.fingerprint_sha256 in message
    assert cert.not_after.date().isoformat() in message
    assert "localhost, box, nas.lan, 127.0.0.1, ::1" in message

    monkeypatch.setenv("HTTPS_HOSTS", "nas.lan,10.0.0.7")  # the next start must replace it
    check = _tls_check(capsys)
    assert check["status"] == "warn" and "HTTPS_HOSTS" in check["message"]
    assert "warning once more" in check["message"]

    monkeypatch.setenv("HTTPS_HOSTS", "nas.lan,bad_name.lan")  # left out, never fatal
    _, out, _ = _run(capsys, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    assert checks["tls"]["status"] == "ok", checks["tls"]
    assert checks["https_hosts"]["status"] == "warn"
    assert "'bad_name.lan'" in checks["https_hosts"]["message"]


def test_doctor_tls_with_auto_https_off_and_operator_files(
    env: Settings,
    db: Database,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("AUTO_HTTPS", "false")
    check = _tls_check(capsys)
    assert check["status"] == "ok" and "AUTO_HTTPS=false" in check["message"]
    monkeypatch.delenv("AUTO_HTTPS")
    (tmp_path / "own").mkdir()
    own = ensure_certificate(tmp_path / "own", ())
    monkeypatch.setenv("TLS_CERT_FILE", str(own.cert_path))
    monkeypatch.setenv("TLS_KEY_FILE", str(own.key_path))
    assert _tls_check(capsys) == {"name": "tls", "status": "ok", "message": "built-in TLS on"}


def test_doctor_detects_search_drift_and_reindex_repairs(
    env: Settings, db: Database, capsys: pytest.CaptureFixture[str]
) -> None:
    insert_work(db, "Drifted")
    with db.write() as s:
        s.execute(text("DELETE FROM search_index"))
    code, out, _ = _run(capsys, "doctor", "--json")
    checks = {c["name"]: c for c in json.loads(out)}
    assert code == 0 and checks["search_index"]["status"] == "warn"  # derived; repairable
    assert _run(capsys, "reindex")[0] == 0
    out = _run(capsys, "doctor", "--json")[1]
    assert {c["name"]: c for c in json.loads(out)}["search_index"]["status"] == "ok"


def test_doctor_filesystem_detection(tmp_path: Path) -> None:
    from accession.admin.commands.doctor import filesystem_type

    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        "22 1 0:21 / / rw - overlay overlay rw\n"
        "40 22 0:50 / /data rw,relatime - nfs4 nas:/export rw\n"
    )
    assert filesystem_type(Path("/data/db"), mountinfo) == "nfs4"
    assert filesystem_type(Path("/srv"), mountinfo) == "overlay"
    assert filesystem_type(Path("/srv"), tmp_path / "missing") is None


# --------------------------------------------------------------------------- snapshot / restore


def test_snapshot_while_writing_then_restore_into_fresh_dir(
    env: Settings, catalog_db: Database, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stop = threading.Event()
    written: list[str] = []

    def writer() -> None:
        while not stop.is_set():
            written.append(insert_work(catalog_db, f"Concurrent {len(written)}"))

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        out_path = tmp_path / "snaps" / "catalog.snapshot.sqlite3"
        code, out, err = _run(capsys, "snapshot", "--out", str(out_path), "--json")
    finally:
        stop.set()
        thread.join()
    assert code == 0, err
    summary = json.loads(out)
    assert summary["integrity_check"] == "ok" and summary["schema_revision"] == "db006_proposals"
    assert oct(out_path.stat().st_mode & 0o777) == oct(0o600)
    assert written, "writer thread made no progress"

    with sqlite3.connect(out_path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert conn.execute("SELECT count(*) FROM user_sessions").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM idempotency_records").fetchone()[0] == 0

    target_dir = tmp_path / "restored"
    code, out, err = _run(capsys, "restore-snapshot", str(out_path), "--data-dir", str(target_dir))
    assert code == 0, err
    assert "search index rebuilt" in out

    restored = target_dir / "db" / "catalog.sqlite3"
    with sqlite3.connect(restored) as conn:
        for table, expected in summary["counts"].items():
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == expected, table
        assert conn.execute("SELECT count(*) FROM holdings").fetchone()[0] > 0
        assert conn.execute("SELECT count(*) FROM releases").fetchone()[0] > 0
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert summary["counts"]["works"] >= count(catalog_db, "works") - len(written)
    rdb = Database(create_db_engine(restored))
    try:
        with rdb.read() as s:
            assert search_index.find_drift(s) == []
    finally:
        rdb.dispose()


def test_restore_refuses_existing_database_without_force(
    env: Settings, db: Database, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    snap = tmp_path / "s.sqlite3"
    assert _run(capsys, "snapshot", "--out", str(snap))[0] == 0
    code, _, err = _run(capsys, "snapshot", "--out", str(snap))
    assert code == 1 and "exists" in err
    assert _run(capsys, "snapshot", "--out", str(snap), "--force")[0] == 0

    target = tmp_path / "t"
    assert _run(capsys, "restore-snapshot", str(snap), "--data-dir", str(target))[0] == 0
    code, _, err = _run(capsys, "restore-snapshot", str(snap), "--data-dir", str(target))
    assert code == 76 and "--force" in err  # refused, nothing changed
    assert _run(capsys, "restore-snapshot", str(snap), "--data-dir", str(target), "--force")[0] == 0


def test_restore_rejects_corrupt_snapshot(
    env: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad = tmp_path / "bad.sqlite3"
    bad.write_bytes(b"not a database" * 100)
    code, _, err = _run(capsys, "restore-snapshot", str(bad), "--data-dir", str(tmp_path / "x"))
    assert code == 76 and "error:" in err  # refused, nothing changed
    assert not (tmp_path / "x" / "db" / "catalog.sqlite3").exists()
