"""The M8 data-portability contract (api-contract §7 rows, §15) agrees with the schemas, the route
index and the code.

Every ``example:`` block is checked against its model by ``test_m2_contract`` (exact keys,
recursively). This module checks the M8 index against the §7 route table and the §15 headings,
the numbered decisions, the documented warning codes and the archive vocabulary.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, get_args

from accession.errors import ErrorCode
from accession.main import create_app
from accession.schemas.portability import BackupProblem
from accession.schemas.registry import M8_ROUTES, ROUTES, SERVED_ROUTES, route
from accession.services.portability import archive, backups
from accession.services.portability.export import EXPORT_TABLES
from tests.contract.test_m2_contract import _examples_of, _route_table, _text
from tests.contract.test_m6_contract import _section

API = "/api/v1"
DOCS = Path(__file__).resolve().parents[3] / "docs"


def _portability() -> str:
    text = _text()
    return text[text.index("## 15. Data portability") :]


def test_m8_examples_are_present() -> None:
    for name in ("BackupQueued", "BackupStatus", "BackupResultView"):
        assert _examples_of(name), name
    queued = _examples_of("BackupQueued")
    assert {q["dry_run"] is True for q in queued if "dry_run" in q} == {True}
    assert len(queued) == 2  # queued and dry run
    (status,) = _examples_of("BackupStatus")
    assert status["last_success"]["result"]["name"] == status["archives"][0]["name"]
    assert re.fullmatch(archive.NAME_PATTERN, status["archives"][0]["name"])


def test_m8_rows_are_indexed_and_vice_versa() -> None:
    table = _route_table()
    rows = {key for key, ms in table.items() if ms == "M8"}
    indexed = {(r.method, r.path) for r in M8_ROUTES}
    assert rows - indexed == {("GET", f"{API}/admin/diagnostics")}  # not in M8 (B14)
    assert indexed <= rows
    assert set(M8_ROUTES) <= set(ROUTES)


def test_m8_index_entries() -> None:
    headings = set(re.findall(r"^### (15\.\d+) ", _text(), re.MULTILINE))
    assert headings == {"15.1", "15.2", "15.3", "15.4", "15.5"}
    for entry in M8_ROUTES:
        assert entry.section in headings, entry.operation
        assert entry.scope == "admin", entry.operation
    post = route("POST", f"{API}/admin/backups")
    assert post.status == 202 and post.idempotent and post.dry_run


def test_m8_routes_are_served_and_in_openapi(tmp_path: Any) -> None:
    from tests.factory import make_settings

    schema = create_app(make_settings(tmp_path), web_dir=tmp_path / "web").openapi()
    paths = schema["paths"]
    for entry in M8_ROUTES:
        assert entry in SERVED_ROUTES, entry.operation
        operation = paths[entry.path][entry.method.lower()]
        assert str(entry.status) in operation["responses"], entry.operation
        assert operation["tags"] == ["portability"], entry.operation
    params = {p["name"] for p in paths[f"{API}/export"]["get"]["parameters"]}
    assert params == {"format"}


def test_decisions_are_numbered_and_cover_the_brief() -> None:
    text = _portability()
    decisions = text[: text.index("### 15.1 ")]
    numbers = re.findall(r"^\| (B\d+) \|", decisions, re.MULTILINE)
    assert numbers == [f"B{i}" for i in range(1, len(numbers) + 1)]
    assert len(numbers) >= 14
    for needle in (
        "maintenance.lock",
        "instance.lock",
        archive.REDACTED_SECRET,
        "BACKUP_SCHEDULE",
        "BACKUP_RETENTION",
        "rotate",
        "Amends ADR-0007",
        "test-only",
        "diagnostics",
    ):
        assert needle in decisions, needle


def test_warning_and_error_codes_are_documented() -> None:
    errors = _text()[_text().index("## 3. Errors") : _text().index("### 3.1 Warnings")]
    assert f"`{ErrorCode.MAINTENANCE_IN_PROGRESS.value}`" in errors
    source = Path(backups.__file__).read_text(encoding="utf-8")
    codes = set(re.findall(r'"code": "(BACKUP_[A-Z_]+)"', source))
    assert codes  # the status warnings
    documented = _section("15.1")
    for code in codes:
        assert f"| `{code}` |" in documented, code


def test_archive_vocabulary() -> None:
    contract = _section("15.3")
    for member in (archive.MANIFEST, archive.DB_MEMBER, archive.JSON_MEMBER):
        assert f"`{member}`" in contract, member
    assert f'`format: "{archive.ARCHIVE_FORMAT}"`' in contract
    for problem in get_args(BackupProblem.model_fields["problem"].annotation):
        assert f"`{problem}`" in _portability(), problem
    export = _section("15.2")
    for spec in EXPORT_TABLES:
        assert f"`{spec.name}`" in export, spec.name


def test_restore_cli_flags_are_documented() -> None:
    from accession.admin.cli import build_parser

    parser = build_parser()
    (sub,) = [a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction"]
    restore = sub.choices["restore"]  # type: ignore[attr-defined]
    flags = {o for a in restore._actions for o in a.option_strings if o.startswith("--")}
    contract = _section("15.4")
    for flag in flags - {"--help"}:
        assert flag in contract, flag


def test_the_drill_has_a_verification_item() -> None:
    pending = (DOCS / "verification-pending.md").read_text(encoding="utf-8")
    assert re.search(r"^\| V-16 \| M8-03", pending, re.MULTILINE)
    assert "V-16" in _section("15.5")
