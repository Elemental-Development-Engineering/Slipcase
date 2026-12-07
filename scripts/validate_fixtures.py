#!/usr/bin/env python3
"""Validate tests/fixtures/catalog/catalog.json against the storage contract.

The table and column names, enums, CHECK rules and invariants below mirror
``docs/domain-model.md`` (section numbers are cited next to each constant). The fixture rows are
meant to be inserted into the real schema by the M1 test-DB factory without any mapping, so this
script rejects unknown or missing columns, wrong enum values and every rule that can be checked
on static data: FKs, identifier canonical form (via ``accession.domain.identifiers``),
holding/format rules, TV coverage rules, activity states, uniqueness constraints and the
``_scenarios`` index.

Fixture conventions (see the catalog ``_comment``): booleans are 0/1, JSON columns hold native
JSON values, ``users.password_hash`` is null.

Usage (from the repository root)::

    uv run --project backend python scripts/validate_fixtures.py [path/to/catalog.json]

Exit status is 0 when the catalog is valid, 1 otherwise.
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG = ROOT / "tests" / "fixtures" / "catalog" / "catalog.json"

try:
    from accession.domain.identifiers import ValidationState, classify
except ImportError:  # running without the backend installed
    sys.path.insert(0, str(ROOT / "backend"))
    from accession.domain.identifiers import ValidationState, classify

Row = dict[str, Any]

# --------------------------------------------------------------------------- enums (section 3)

WORK_TYPES = {"BOOK": "READ", "FILM": "WATCH", "TV_SERIES": "WATCH"}  # work_types.activity_type
METADATA_STATES = {"VERIFIED", "PROVISIONAL", "NEEDS_VERIFICATION"}
CREATOR_ROLES = {
    "AUTHOR", "EDITOR", "TRANSLATOR", "ILLUSTRATOR", "NARRATOR", "DIRECTOR", "WRITER",
    "CREATOR", "PRODUCER", "OTHER",
}  # fmt: skip
CONTENT_ROLES = {"MAIN", "BONUS", "OTHER"}
CUTS = {"THEATRICAL", "EXTENDED", "DIRECTORS_CUT", "UNRATED", "OTHER", "UNKNOWN"}
COVERAGE_STATUSES = {"COMPLETE", "PARTIAL", "UNKNOWN"}
FORMAT_KINDS = {
    "HARDCOVER": "PHYSICAL", "PAPERBACK": "PHYSICAL", "MASS_MARKET_PAPERBACK": "PHYSICAL",
    "OTHER_PRINT": "PHYSICAL", "DVD": "PHYSICAL", "BLU_RAY": "PHYSICAL",
    "UHD_4K_BLURAY": "PHYSICAL", "CD": "PHYSICAL", "OTHER_PHYSICAL": "PHYSICAL",
    "EBOOK": "DIGITAL", "AUDIOBOOK": "DIGITAL", "DIGITAL_VIDEO_FILE": "DIGITAL",
    "DIGITAL_VIDEO_LICENSE": "DIGITAL", "OTHER_DIGITAL": "DIGITAL",
}  # fmt: skip  # built-in media_formats rows (custom codes need a media_formats row; none here)
OWNERSHIP_KINDS = {"PHYSICAL", "OWNED_FILE", "STOREFRONT_ENTITLEMENT"}
HOLDING_STATUSES = {"OWNED", "NO_LONGER_OWNED", "LOST"}
CONDITIONS = {"NEW", "LIKE_NEW", "GOOD", "FAIR", "POOR", "DAMAGED"}
PROVIDER_KINDS = {"STOREFRONT", "LOCAL_STORAGE", "OTHER"}
STORED_SCHEMES = {
    "ISBN_13", "UPC_A", "EAN_13", "EAN_8", "GTIN_14", "OPEN_LIBRARY_WORK",
    "OPEN_LIBRARY_EDITION", "GOOGLE_BOOKS_VOLUME", "TMDB_MOVIE", "TMDB_TV", "CUSTOM",
}  # fmt: skip
INPUT_SCHEMES = STORED_SCHEMES | {"ISBN_10", "UPC_E"}
BARCODE_SCHEMES = {"ISBN_13", "UPC_A", "EAN_13", "EAN_8", "GTIN_14"}
SCHEME_LENGTH = {"ISBN_13": 13, "UPC_A": 12, "EAN_13": 13, "EAN_8": 8, "GTIN_14": 14}
RELEASE_OWNED_SCHEMES = BARCODE_SCHEMES | {"OPEN_LIBRARY_EDITION", "GOOGLE_BOOKS_VOLUME"}
WORK_OWNED_SCHEMES = {"OPEN_LIBRARY_WORK", "TMDB_MOVIE", "TMDB_TV"}
PROVIDER_PATTERNS = {
    "OPEN_LIBRARY_WORK": r"OL\d+W",
    "OPEN_LIBRARY_EDITION": r"OL\d+M",
    "GOOGLE_BOOKS_VOLUME": r"[A-Za-z0-9_-]{6,}",
    "TMDB_MOVIE": r"\d+",
    "TMDB_TV": r"\d+",
}
SYMBOLOGIES = {"EAN_13", "EAN_8", "UPC_A", "UPC_E", "ITF_14", "CODE_128", "OTHER"}
ADDON_SYMBOLOGIES = {"EAN_2": 2, "EAN_5": 5}  # only ever inside identifiers.evidence
IDENTIFIER_SOURCES = {"OPTICAL_SCAN", "MANUAL_ENTRY", "PROVIDER", "AI_INFERRED", "IMPORT"}
VALIDATION_STATES = {"VALID", "UNCHECKED", "INVALID_CHECKSUM"}
ACTIVITY_STATES = {
    "READ": {"WANT_TO_READ", "READING", "PAUSED", "COMPLETED", "DID_NOT_FINISH"},
    "WATCH": {"PLAN_TO_WATCH", "WATCHING", "COMPLETED", "STOPPED"},
}
TERMINAL_STATES = {"COMPLETED", "DID_NOT_FINISH", "STOPPED"}
USER_ROLES = {"admin", "editor", "viewer"}
PERMISSIONS = {"view", "edit"}
SCOPES = {
    "catalog:read", "catalog:write", "activity:read", "activity:write", "images:write",
    "proposals:write", "proposals:approve", "admin",
}  # fmt: skip
NOT_GRANTABLE_SCOPES = {"admin", "proposals:approve"}  # security.md section 3

# --------------------------------------------------------------------------- tables (section 4)
# table -> (columns that must be present, columns that may be omitted because they are NULL or
# have a default). Anything else is an error.
ACTORS = ("created_by_actor", "modified_by_actor")
TABLE_COLUMNS: dict[str, tuple[set[str], set[str]]] = {
    "people": (
        {"id", "display_name", "created_at", "updated_at"},
        {"notes", "is_active"},
    ),
    "users": (
        {
            "id", "username", "display_name", "password_hash", "role", "created_at", "updated_at",
        },
        {"can_review", "person_id", "is_active", "password_changed_at", "last_login_at"},
    ),
    "user_person_access": (
        {"user_id", "person_id", "permission", "granted_by_actor", "created_at"},
        set(),
    ),
    "locations": (
        {"id", "name", "created_at", "updated_at"},
        {"parent_id", "sort_order", "notes", "revision"},
    ),
    "digital_providers": (
        {"id", "label", "kind", "created_at", "updated_at"},
        {"website_url", "notes", "revision"},
    ),
    "works": (
        {"id", "type", "title", "created_at", "updated_at", *ACTORS},
        {
            "sort_title", "description", "original_year", "primary_language", "metadata_state",
            "field_provenance", "revision",
        },
    ),
    "work_creators": (
        {"id", "work_id", "name", "role", "position", "created_at"},
        {"role_detail"},
    ),
    "releases": (
        {"id", "created_at", "updated_at", *ACTORS},
        {
            "display_name", "edition_name", "publisher_or_studio", "release_year", "release_date",
            "region_code", "language", "packaging", "cut", "metadata_state", "notes",
            "field_provenance", "revision",
        },
    ),
    "release_contents": (
        {"id", "release_id", "work_id", "sequence", "created_at"},
        {"content_role", "notes", "all_seasons_known"},
    ),
    "release_formats": (
        {"id", "release_id", "format_code", "position", "created_at"},
        {"quantity", "description", "technical_notes"},
    ),
    "release_season_coverage": (
        {"id", "release_content_id", "season_number", "coverage_status", "created_at"},
        {"verified", "episode_subset", "notes"},
    ),
    "identifiers": (
        {
            "id", "scheme", "raw_value", "normalized_value", "source", "validation_state",
            "created_by_actor", "created_at",
        },
        {
            "work_id", "release_id", "input_scheme", "match_key", "symbology", "source_detail",
            "custom_label", "evidence",
        },
    ),
    "holdings": (
        {
            "id", "release_id", "ownership_kind", "created_at", "updated_at", *ACTORS,
        },
        {
            "owner_person_id", "location_id", "digital_provider_id", "status", "condition",
            "acquired_on", "purchase_amount_minor", "currency_code", "notes", "revision",
        },
    ),
    "activity_sessions": (
        {
            "id", "person_id", "work_id", "activity_type", "state", "created_at", "updated_at",
            *ACTORS,
        },
        {
            "started_on", "completed_on", "release_id", "holding_id", "external_reference_url",
            "revision",
        },
    ),
    "agent_tokens": (
        {
            "id", "public_id", "secret_sha256", "name", "sponsor_user_id", "scopes",
            "created_by_user_id", "created_at", "updated_at",
        },
        {
            "description", "default_person_id", "expires_at", "last_used_at", "revoked_at",
            "revoked_by_user_id", "rotated_at",
        },
    ),
    "agent_token_person_access": (
        {"token_id", "person_id", "permission", "created_at"},
        set(),
    ),
}  # fmt: skip
TABLES = list(TABLE_COLUMNS)
BOOL_COLUMNS = {
    "people": {"is_active"},
    "users": {"can_review", "is_active"},
    "release_season_coverage": {"verified"},
    "release_contents": {"all_seasons_known"},
}
# Brief D21: role capability sets (agent token scopes must be a subset of the sponsor's).
_VIEWER_CAPS = {"catalog:read", "activity:read", "activity:write"}
_EDITOR_CAPS = _VIEWER_CAPS | {"catalog:write", "images:write", "proposals:write"}
ROLE_CAPABILITIES: dict[str, set[str]] = {
    "viewer": _VIEWER_CAPS,
    "editor": _EDITOR_CAPS,
    "admin": _EDITOR_CAPS | {"proposals:approve", "admin"},
}
# max text length (section 4); lower bound 1 where the doc says "1-n"
TEXT_BOUNDS: dict[tuple[str, str], tuple[int, int]] = {
    ("people", "display_name"): (1, 100),
    ("users", "display_name"): (1, 100),
    ("works", "title"): (1, 500),
    ("works", "sort_title"): (0, 500),
    ("work_creators", "name"): (1, 300),
    ("releases", "display_name"): (0, 300),
    ("locations", "name"): (1, 100),
    ("digital_providers", "label"): (1, 100),
    ("identifiers", "raw_value"): (1, 64),
    ("identifiers", "normalized_value"): (1, 64),
    ("identifiers", "source_detail"): (0, 100),
    ("identifiers", "custom_label"): (0, 100),
}
# `_scenarios` id-list key -> table (or "scan_inputs")
SCENARIO_KEYS = {
    "work_ids": "works",
    "release_ids": "releases",
    "holding_ids": "holdings",
    "person_ids": "people",
    "user_ids": "users",
    "activity_session_ids": "activity_sessions",
    "release_season_coverage_ids": "release_season_coverage",
    "identifier_ids": "identifiers",
    "agent_token_ids": "agent_tokens",
    "location_ids": "locations",
    "digital_provider_ids": "digital_providers",
    "scan_input_ids": "scan_inputs",
}
SCAN_EXPECT_KEYS = {
    "input_scheme", "validation_state", "canonical_scheme", "canonical_value", "match_key",
    "addon", "release_ids",
}  # fmt: skip

UUID4_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
DATE_RE = re.compile(r"^\d{4}-[0-1]\d-[0-3]\d$")
ACTOR_RE = re.compile(r"^(user|agent|system):\S+$")
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
TOKEN_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
PUBLIC_ID_RE = re.compile(r"^[a-z0-9]{12}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
URL_RE = re.compile(r"^https?://\S+$")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_date(value: Any) -> bool:
    if not isinstance(value, str) or not DATE_RE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _is_ts(value: Any) -> bool:
    if not isinstance(value, str) or not value.endswith("Z"):
        return False
    try:
        datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return False
    return True


class _Checker:
    def __init__(self, catalog: Row) -> None:
        self.c = catalog
        self.errors: list[str] = []
        self.t: dict[str, list[Row]] = {n: list(catalog.get(n) or []) for n in TABLES}
        self.t["scan_inputs"] = list(catalog.get("scan_inputs") or [])
        self.by_id: dict[str, dict[str, Row]] = {}

    def err(self, msg: str) -> None:
        self.errors.append(msg)

    def label(self, row: Row) -> Any:
        return row.get("id") or (row.get("user_id") or row.get("token_id"))

    def ref(self, table: str, row: Row, key: str, target: str, *, nullable: bool = False) -> None:
        value = row.get(key)
        if value is None:
            if not nullable:
                self.err(f"{table} {self.label(row)}: {key} is required")
            return
        if value not in self.by_id[target]:
            self.err(f"{table} {self.label(row)}: {key}={value} not found in {target}")

    def enum(
        self, table: str, row: Row, key: str, allowed: set[str], *, nullable: bool = False
    ) -> None:
        value = row.get(key)
        if value is None and nullable:
            return
        if value not in allowed:
            self.err(f"{table} {self.label(row)}: {key}={value!r} not in {sorted(allowed)}")

    def unique(self, table: str, label: str, keys: list[tuple[Any, ...]]) -> None:
        if len(set(keys)) != len(keys):
            self.err(f"{table}: duplicate {label}")

    # ------------------------------------------------------------------ run

    def run(self) -> list[str]:
        if self.c.get("_fixture_note") != "synthetic":
            self.err('catalog.json must carry "_fixture_note": "synthetic"')
        for name in TABLES:
            if not isinstance(self.c.get(name), list):
                self.err(f"missing top-level array: {name}")
        for key in self.c:
            if not key.startswith("_") and key not in TABLES and key != "scan_inputs":
                self.err(f"unknown top-level key: {key}")
        if self.errors:
            return self.errors
        self._ids()
        self._columns()
        if self.errors:
            return self.errors
        self._people_users()
        self._locations_providers()
        self._works_releases()
        self._identifiers()
        self._holdings()
        self._activity()
        self._tokens()
        self._scan_inputs()
        self._scenarios()
        return self.errors

    def _ids(self) -> None:
        for name in [*TABLES, "scan_inputs"]:
            index: dict[str, Row] = {}
            if name in ("user_person_access", "agent_token_person_access"):
                self.by_id[name] = index
                continue
            for row in self.t[name]:
                rid = row.get("id")
                if not isinstance(rid, str) or not UUID4_RE.match(rid):
                    self.err(f"{name}: id {rid!r} is not a lowercase UUIDv4")
                    continue
                if rid in index:
                    self.err(f"{name}: duplicate id {rid}")
                index[rid] = row
            self.by_id[name] = index

    def _columns(self) -> None:
        """Column set, boolean/date/timestamp/JSON/actor/revision/text-bound rules (section 1)."""
        for name, (required, optional) in TABLE_COLUMNS.items():
            allowed = required | optional
            for row in self.t[name]:
                lab = self.label(row)
                for col in sorted(set(row) - allowed):
                    self.err(f"{name} {lab}: unknown column {col}")
                for col in sorted(required - set(row)):
                    self.err(f"{name} {lab}: missing column {col}")
                for col, value in row.items():
                    if col not in allowed:
                        continue
                    if col in BOOL_COLUMNS.get(name, set()):
                        if value is not None and (not _is_int(value) or value not in (0, 1)):
                            self.err(f"{name} {lab}: {col} must be 0 or 1, got {value!r}")
                    elif col.endswith("_at"):
                        if not _is_ts(value) and not (value is None and col in optional):
                            self.err(f"{name} {lab}: {col} must be ISO 8601 UTC with Z")
                    elif col.endswith("_on"):
                        if value is not None and not _is_date(value):
                            self.err(f"{name} {lab}: {col} must be a real YYYY-MM-DD date")
                    elif col in ACTORS or col == "granted_by_actor":
                        if not isinstance(value, str) or not ACTOR_RE.match(value):
                            self.err(f"{name} {lab}: {col}={value!r} is not an actor label")
                    elif col == "revision" and (not _is_int(value) or value < 1):
                        self.err(f"{name} {lab}: revision must be an integer >= 1")
                    bounds = TEXT_BOUNDS.get((name, col))
                    if (
                        bounds
                        and value is not None
                        and (not isinstance(value, str) or not bounds[0] <= len(value) <= bounds[1])
                    ):
                        self.err(f"{name} {lab}: {col} length must be {bounds[0]}-{bounds[1]}")

    # ------------------------------------------------------------------ identity and access

    def _people_users(self) -> None:
        for p in self.t["people"]:
            if p.get("notes") is not None and len(p["notes"]) > 1000:
                self.err(f"people {p['id']}: notes longer than 1000")
        self.unique(
            "people",
            "display_name (case-insensitive)",
            [(p["display_name"].lower(),) for p in self.t["people"]],
        )
        access = {(a["user_id"], a["person_id"]): a for a in self.t["user_person_access"]}
        self.unique(
            "user_person_access",
            "(user_id, person_id)",
            [(a["user_id"], a["person_id"]) for a in self.t["user_person_access"]],
        )
        for a in self.t["user_person_access"]:
            self.ref("user_person_access", a, "user_id", "users")
            self.ref("user_person_access", a, "person_id", "people")
            self.enum("user_person_access", a, "permission", PERMISSIONS)
        for u in self.t["users"]:
            uid = u["id"]
            self.enum("users", u, "role", USER_ROLES)
            if not USERNAME_RE.match(str(u["username"])):
                self.err(f"users {uid}: username {u['username']!r} does not match the pattern")
            if u["password_hash"] is not None:
                self.err(f"users {uid}: password_hash must be null in fixtures")
            if u.get("can_review") and u["role"] != "editor":
                self.err(f"users {uid}: can_review is only allowed for editors")
            self.ref("users", u, "person_id", "people", nullable=True)
            if u.get("person_id") is not None:
                row = access.get((uid, u["person_id"]))
                if row is None or row["permission"] != "edit":
                    self.err(f"users {uid}: linked person needs an edit user_person_access row")
        self.unique("users", "username", [(u["username"],) for u in self.t["users"]])
        self.unique(
            "users",
            "person_id",
            [(u["person_id"],) for u in self.t["users"] if u.get("person_id") is not None],
        )

    def _locations_providers(self) -> None:
        for loc in self.t["locations"]:
            self.ref("locations", loc, "parent_id", "locations", nullable=True)
            if loc.get("parent_id") == loc["id"]:
                self.err(f"locations {loc['id']}: a location cannot be its own parent")
        for loc in self.t["locations"]:
            seen: set[str] = set()
            depth = 0
            cur: Row | None = loc
            while cur is not None:
                if cur["id"] in seen:
                    self.err(f"locations {loc['id']}: parent cycle")
                    break
                seen.add(cur["id"])
                depth += 1
                cur = self.by_id["locations"].get(cur.get("parent_id") or "")
            if depth > 8:
                self.err(f"locations {loc['id']}: depth {depth} exceeds 8")
        self.unique(
            "locations",
            "sibling name (case-insensitive)",
            [(loc.get("parent_id") or "", loc["name"].lower()) for loc in self.t["locations"]],
        )
        for dp in self.t["digital_providers"]:
            self.enum("digital_providers", dp, "kind", PROVIDER_KINDS)
            url = dp.get("website_url")
            if url is not None and (not URL_RE.match(url) or len(url) > 500):
                self.err(f"digital_providers {dp['id']}: website_url must be http(s)://, <= 500")
        self.unique(
            "digital_providers",
            "label",
            [(d["label"].lower(),) for d in self.t["digital_providers"]],
        )

    # ------------------------------------------------------------------ catalog core

    def _works_releases(self) -> None:
        for w in self.t["works"]:
            if w["type"] not in WORK_TYPES:
                self.err(f"works {w['id']}: type={w['type']!r} not in {sorted(WORK_TYPES)}")
            self.enum("works", w, "metadata_state", METADATA_STATES, nullable=True)
            year = w.get("original_year")
            if year is not None and (not _is_int(year) or not 1 <= year <= 9999):
                self.err(f"works {w['id']}: original_year must be 1-9999")
        for wc in self.t["work_creators"]:
            self.ref("work_creators", wc, "work_id", "works")
            self.enum("work_creators", wc, "role", CREATOR_ROLES)
            if not _is_int(wc["position"]) or wc["position"] < 0:
                self.err(f"work_creators {wc['id']}: position must be an integer >= 0")
        self.unique(
            "work_creators",
            "(work_id, position)",
            [(wc["work_id"], wc["position"]) for wc in self.t["work_creators"]],
        )

        for r in self.t["releases"]:
            rid = r["id"]
            self.enum("releases", r, "metadata_state", METADATA_STATES, nullable=True)
            self.enum("releases", r, "cut", CUTS, nullable=True)
            year, full = r.get("release_year"), r.get("release_date")
            if year is not None and (not _is_int(year) or not 1 <= year <= 9999):
                self.err(f"releases {rid}: release_year must be an integer 1-9999")
            if full is not None:
                if not _is_date(full):
                    self.err(f"releases {rid}: release_date must be a full YYYY-MM-DD date")
                elif year is None or year != int(full[:4]):
                    self.err(f"releases {rid}: release_date requires a matching release_year")

        content_count: dict[str, int] = defaultdict(int)
        for rc in self.t["release_contents"]:
            self.ref("release_contents", rc, "release_id", "releases")
            self.ref("release_contents", rc, "work_id", "works")
            self.enum("release_contents", rc, "content_role", CONTENT_ROLES, nullable=True)
            if not _is_int(rc["sequence"]) or rc["sequence"] < 1:
                self.err(f"release_contents {rc['id']}: sequence must be an integer >= 1")
            content_count[rc["release_id"]] += 1
            work = self.by_id["works"].get(rc["work_id"])
            is_tv = work is not None and work["type"] == "TV_SERIES"
            if rc.get("all_seasons_known") is not None and not is_tv:
                self.err(f"release_contents {rc['id']}: all_seasons_known is only for TV_SERIES")
        self.unique(
            "release_contents",
            "(release_id, work_id)",
            [(rc["release_id"], rc["work_id"]) for rc in self.t["release_contents"]],
        )
        self.unique(
            "release_contents",
            "(release_id, sequence)",
            [(rc["release_id"], rc["sequence"]) for rc in self.t["release_contents"]],
        )
        for r in self.t["releases"]:
            if content_count[r["id"]] < 1:
                self.err(f"releases {r['id']}: has no release_contents")  # INV-01

        formats: dict[str, int] = defaultdict(int)
        for rf in self.t["release_formats"]:
            self.ref("release_formats", rf, "release_id", "releases")
            self.enum("release_formats", rf, "format_code", set(FORMAT_KINDS))
            q = rf.get("quantity")
            if q is not None and (not _is_int(q) or q < 1):
                self.err(f"release_formats {rf['id']}: quantity must be NULL or an integer >= 1")
            if not _is_int(rf["position"]):
                self.err(f"release_formats {rf['id']}: position must be an integer")
            formats[rf["release_id"]] += 1
        self.unique(
            "release_formats",
            "(release_id, format_code)",
            [(rf["release_id"], rf["format_code"]) for rf in self.t["release_formats"]],
        )
        for r in self.t["releases"]:
            if r.get("metadata_state") == "VERIFIED" and formats[r["id"]] < 1:
                self.err(f"releases {r['id']}: VERIFIED release has no release_formats")  # INV-08

        for cv in self.t["release_season_coverage"]:
            self.ref("release_season_coverage", cv, "release_content_id", "release_contents")
            self.enum("release_season_coverage", cv, "coverage_status", COVERAGE_STATUSES)
            sn = cv["season_number"]
            if not _is_int(sn) or sn < 0:
                self.err(f"release_season_coverage {cv['id']}: season_number must be int >= 0")
            if cv["coverage_status"] == "UNKNOWN" and cv.get("verified") == 1:
                self.err(f"release_season_coverage {cv['id']}: UNKNOWN coverage cannot be verified")
            rc = self.by_id["release_contents"].get(cv["release_content_id"])
            if rc and self.by_id["works"].get(rc["work_id"], {}).get("type") != "TV_SERIES":
                self.err(f"release_season_coverage {cv['id']}: content is not a TV_SERIES Work")
        self.unique(
            "release_season_coverage",
            "(release_content_id, season_number)",
            [
                (cv["release_content_id"], cv["season_number"])
                for cv in self.t["release_season_coverage"]
            ],
        )

    # ------------------------------------------------------------------ identifiers (4.4, 6)

    def _identifiers(self) -> None:
        owner_keys: list[tuple[Any, ...]] = []
        for i in self.t["identifiers"]:
            iid = i["id"]
            owners = [k for k in ("work_id", "release_id") if i.get(k) is not None]
            if len(owners) != 1:
                self.err(f"identifiers {iid}: exactly one of work_id/release_id required")
                continue
            self.ref("identifiers", i, owners[0], "works" if owners[0] == "work_id" else "releases")
            scheme = i["scheme"]
            if scheme in ("ISBN_10", "UPC_E"):
                self.err(f"identifiers {iid}: {scheme} is never stored; store its canonical form")
            else:
                self.enum("identifiers", i, "scheme", STORED_SCHEMES)
            self.enum("identifiers", i, "input_scheme", INPUT_SCHEMES, nullable=True)
            self.enum("identifiers", i, "symbology", SYMBOLOGIES, nullable=True)
            self.enum("identifiers", i, "source", IDENTIFIER_SOURCES)
            self.enum("identifiers", i, "validation_state", VALIDATION_STATES)
            owner_ok = (
                (scheme in RELEASE_OWNED_SCHEMES and owners[0] == "release_id")
                or (scheme in WORK_OWNED_SCHEMES and owners[0] == "work_id")
                or scheme == "CUSTOM"
            )
            if not owner_ok:
                self.err(f"identifiers {iid}: scheme {scheme} cannot belong to a {owners[0]} owner")
            if i.get("custom_label") is not None and scheme != "CUSTOM":
                self.err(f"identifiers {iid}: custom_label only applies to CUSTOM")
            if i["validation_state"] == "INVALID_CHECKSUM" and scheme != "CUSTOM":
                self.err(f"identifiers {iid}: INVALID_CHECKSUM is only stored as CUSTOM")
            if i.get("match_key") is not None and scheme not in BARCODE_SCHEMES:
                self.err(f"identifiers {iid}: match_key must be null for {scheme}")
            owner_keys.append(
                (i.get("work_id"), i.get("release_id"), scheme, i["normalized_value"])
            )
            self._identifier_form(i)
        self.unique("identifiers", "(owner, scheme, normalized_value)", owner_keys)
        self.unique(
            "identifiers",
            "(release_id, match_key)",
            [
                (i["release_id"], i["match_key"])
                for i in self.t["identifiers"]
                if i.get("release_id") is not None and i.get("match_key") is not None
            ],
        )

    def _identifier_form(self, i: Row) -> None:
        iid, scheme, state = i["id"], i["scheme"], i["validation_state"]
        raw, norm, symb = i["raw_value"], i["normalized_value"], i.get("symbology")
        evidence = i.get("evidence")
        if evidence is not None and not isinstance(evidence, dict | list):
            self.err(f"identifiers {iid}: evidence must be JSON")
        addon = evidence.get("addon") if isinstance(evidence, dict) else None
        if addon is not None:
            ok = (
                isinstance(addon, dict)
                and set(addon) == {"symbology", "value"}
                and addon["symbology"] in ADDON_SYMBOLOGIES
                and isinstance(addon["value"], str)
                and addon["value"].isdigit()
                and len(addon["value"]) == ADDON_SYMBOLOGIES[addon["symbology"]]
            )
            if not ok:
                self.err(
                    f"identifiers {iid}: evidence.addon must be "
                    '{"symbology": "EAN_2|EAN_5", "value": "<digits>"}'
                )
        if scheme in BARCODE_SCHEMES or (scheme == "CUSTOM" and state == "INVALID_CHECKSUM"):
            res = classify(raw, symb, None)
            if res.addon is not None:
                self.err(f"identifiers {iid}: add-on digits must not be in raw_value")
            if scheme in SCHEME_LENGTH and (
                len(norm) != SCHEME_LENGTH[scheme] or not str(norm).isdigit()
            ):
                self.err(f"identifiers {iid}: normalized_value {norm!r} is not a {scheme} value")
            if res.scheme is None:
                self.err(f"identifiers {iid}: raw_value {raw!r} is not a recognisable code")
                return
            if i.get("input_scheme") != res.scheme.value:
                self.err(
                    f"identifiers {iid}: input_scheme {i.get('input_scheme')!r} != "
                    f"classify scheme {res.scheme.value!r}"
                )
        if scheme in BARCODE_SCHEMES:
            if state != "VALID":
                self.err(f"identifiers {iid}: {scheme} rows are VALID, got {state}")
            canon = res.canonical()
            if res.validation_state is not ValidationState.VALID or canon is None:
                self.err(f"identifiers {iid}: raw_value fails classify ({res.validation_state})")
                return
            if (canon[0].value, canon[1]) != (scheme, norm):
                self.err(
                    f"identifiers {iid}: stored ({scheme}, {norm!r}) != canonical "
                    f"({canon[0].value}, {canon[1]!r})"
                )
            if i.get("match_key") != res.match_keys[0]:
                self.err(
                    f"identifiers {iid}: match_key {i.get('match_key')!r} != {res.match_keys[0]!r}"
                )
        elif scheme == "CUSTOM":
            if i.get("match_key") is not None:
                self.err(f"identifiers {iid}: CUSTOM identifiers have no match_key")
            if state == "INVALID_CHECKSUM":
                if res.validation_state is not ValidationState.INVALID_CHECKSUM:
                    self.err(
                        f"identifiers {iid}: marked INVALID_CHECKSUM but classify -> "
                        f"{res.validation_state}"
                    )
                elif res.normalized_value != norm:
                    self.err(f"identifiers {iid}: invalid value must be stored unrepaired")
            elif state != "UNCHECKED":
                self.err(f"identifiers {iid}: CUSTOM rows are UNCHECKED or INVALID_CHECKSUM")
        elif scheme in PROVIDER_PATTERNS:
            if not re.fullmatch(PROVIDER_PATTERNS[scheme], str(norm)):
                self.err(f"identifiers {iid}: {scheme} value {norm!r} malformed")
            if state != "UNCHECKED":
                self.err(f"identifiers {iid}: provider ids are UNCHECKED")

    # ------------------------------------------------------------------ holdings/activity

    def _holdings(self) -> None:
        kinds: dict[str, set[str]] = defaultdict(set)
        for rf in self.t["release_formats"]:
            if rf["format_code"] in FORMAT_KINDS:
                kinds[rf["release_id"]].add(FORMAT_KINDS[rf["format_code"]])
        for h in self.t["holdings"]:
            hid = h["id"]
            self.ref("holdings", h, "release_id", "releases")
            self.ref("holdings", h, "owner_person_id", "people", nullable=True)
            self.ref("holdings", h, "location_id", "locations", nullable=True)
            self.ref("holdings", h, "digital_provider_id", "digital_providers", nullable=True)
            self.enum("holdings", h, "ownership_kind", OWNERSHIP_KINDS)
            self.enum("holdings", h, "status", HOLDING_STATUSES, nullable=True)
            self.enum("holdings", h, "condition", CONDITIONS, nullable=True)
            kind = h["ownership_kind"]
            if kind == "PHYSICAL" and h.get("digital_provider_id") is not None:
                self.err(f"holdings {hid}: PHYSICAL holding must not have a digital provider")
            if kind in ("OWNED_FILE", "STOREFRONT_ENTITLEMENT") and h.get("location_id"):
                self.err(f"holdings {hid}: {kind} must not have a physical location")
            if h.get("condition") is not None and kind != "PHYSICAL":
                self.err(f"holdings {hid}: condition applies only to PHYSICAL holdings")
            have = kinds.get(h["release_id"], set())
            if have and kind == "PHYSICAL" and "PHYSICAL" not in have:
                self.err(f"holdings {hid}: PHYSICAL holding on a release with no PHYSICAL format")
            if have and kind == "STOREFRONT_ENTITLEMENT" and "DIGITAL" not in have:
                self.err(f"holdings {hid}: STOREFRONT_ENTITLEMENT needs a DIGITAL format")
            amount, cur = h.get("purchase_amount_minor"), h.get("currency_code")
            if (amount is None) != (cur is None):
                self.err(f"holdings {hid}: purchase_amount_minor and currency_code go together")
            if amount is not None and (not _is_int(amount) or amount < 0):
                self.err(f"holdings {hid}: purchase_amount_minor must be int >= 0")
            if cur is not None and not CURRENCY_RE.match(str(cur)):
                self.err(f"holdings {hid}: currency_code must be ISO 4217 alpha-3")

    def _activity(self) -> None:
        pairs = {(rc["release_id"], rc["work_id"]) for rc in self.t["release_contents"]}
        for s in self.t["activity_sessions"]:
            sid = s["id"]
            self.ref("activity_sessions", s, "person_id", "people")
            self.ref("activity_sessions", s, "work_id", "works")
            self.ref("activity_sessions", s, "release_id", "releases", nullable=True)
            self.ref("activity_sessions", s, "holding_id", "holdings", nullable=True)
            atype = s["activity_type"]
            if atype not in ACTIVITY_STATES:
                self.err(f"activity_sessions {sid}: bad activity_type {atype!r}")
                continue
            if s["state"] not in ACTIVITY_STATES[atype]:
                self.err(f"activity_sessions {sid}: state {s['state']!r} invalid for {atype}")
            work = self.by_id["works"].get(s["work_id"])
            if work and WORK_TYPES.get(work["type"]) != atype:
                self.err(f"activity_sessions {sid}: {atype} on a {work['type']} Work")
            done, started = s.get("completed_on"), s.get("started_on")
            if done is not None and s["state"] not in TERMINAL_STATES:
                self.err(f"activity_sessions {sid}: completed_on only for terminal states")
            if started and done and done < started:
                self.err(f"activity_sessions {sid}: completed_on before started_on")
            if s.get("release_id") and (s["release_id"], s["work_id"]) not in pairs:
                self.err(f"activity_sessions {sid}: release does not contain the Work")
            h = self.by_id["holdings"].get(s.get("holding_id") or "")
            if h and s.get("release_id") != h["release_id"]:
                self.err(f"activity_sessions {sid}: release_id must be the holding's release")
            url = s.get("external_reference_url")
            if url is not None and (not URL_RE.match(url) or len(url) > 500):
                self.err(f"activity_sessions {sid}: external_reference_url must be http(s)://")

    def _tokens(self) -> None:
        sponsor_access: dict[str, dict[str, str]] = defaultdict(dict)
        for a in self.t["user_person_access"]:
            sponsor_access[a["user_id"]][a["person_id"]] = a["permission"]
        grants: dict[str, dict[str, str]] = defaultdict(dict)
        for g in self.t["agent_token_person_access"]:
            self.ref("agent_token_person_access", g, "token_id", "agent_tokens")
            self.ref("agent_token_person_access", g, "person_id", "people")
            self.enum("agent_token_person_access", g, "permission", PERMISSIONS)
            grants[g["token_id"]][g["person_id"]] = g["permission"]
        self.unique(
            "agent_token_person_access",
            "(token_id, person_id)",
            [(g["token_id"], g["person_id"]) for g in self.t["agent_token_person_access"]],
        )
        for t in self.t["agent_tokens"]:
            tid = t["id"]
            self.ref("agent_tokens", t, "sponsor_user_id", "users")
            self.ref("agent_tokens", t, "created_by_user_id", "users")
            self.ref("agent_tokens", t, "revoked_by_user_id", "users", nullable=True)
            self.ref("agent_tokens", t, "default_person_id", "people", nullable=True)
            if not SHA256_RE.match(str(t["secret_sha256"])):
                self.err(f"agent_tokens {tid}: secret_sha256 must be a 64-character hex digest")
            if not PUBLIC_ID_RE.match(str(t["public_id"])):
                self.err(f"agent_tokens {tid}: public_id must be 12 characters [a-z0-9]")
            if not TOKEN_NAME_RE.match(str(t["name"])):
                self.err(f"agent_tokens {tid}: name does not match the pattern")
            if (t.get("revoked_at") is None) != (t.get("revoked_by_user_id") is None):
                self.err(f"agent_tokens {tid}: revoked_at and revoked_by_user_id go together")
            scopes = t["scopes"]
            if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
                self.err(f"agent_tokens {tid}: scopes must be a JSON array of strings")
                scopes = []
            bad = set(scopes) - SCOPES
            if bad:
                self.err(f"agent_tokens {tid}: unknown scopes {sorted(bad)}")
            if set(scopes) & NOT_GRANTABLE_SCOPES:
                self.err(f"agent_tokens {tid}: scopes {sorted(NOT_GRANTABLE_SCOPES)} not grantable")
            sponsor = self.by_id["users"].get(t["sponsor_user_id"])
            if sponsor is not None:
                caps = set(ROLE_CAPABILITIES.get(sponsor["role"], set()))
                if sponsor["role"] == "editor" and sponsor.get("can_review"):
                    caps.add("proposals:approve")
                excess = set(scopes) - caps
                if excess:
                    self.err(
                        f"agent_tokens {tid}: scopes {sorted(excess)} exceed sponsor role (INV-25)"
                    )
            allowed = sponsor_access[t["sponsor_user_id"]]
            for pid, perm in grants[tid].items():
                is_admin = sponsor is not None and sponsor["role"] == "admin"
                have = "edit" if is_admin else allowed.get(pid)
                if have is None or (perm == "edit" and have != "edit"):
                    self.err(f"agent_tokens {tid}: grant on {pid} exceeds the sponsor's access")
            dp = t.get("default_person_id")
            if dp is not None and dp not in grants[tid]:
                self.err(f"agent_tokens {tid}: default_person_id must be within the token's grants")
        self.unique(
            "agent_tokens", "public_id", [(t["public_id"],) for t in self.t["agent_tokens"]]
        )
        self.unique(
            "agent_tokens",
            "name among non-revoked tokens",
            [(t["name"],) for t in self.t["agent_tokens"] if t.get("revoked_at") is None],
        )

    # ------------------------------------------------------------------ scans / scenarios

    def _scan_inputs(self) -> None:
        """scan_inputs hold input-form cases; their expectations are checked against classify()
        and against the stored ``match_key`` column."""
        index: dict[str, set[str]] = defaultdict(set)
        for i in self.t["identifiers"]:
            if i.get("release_id") is not None and i.get("match_key"):
                index[i["match_key"]].add(i["release_id"])
        for s in self.t["scan_inputs"]:
            sid, exp = s["id"], s.get("expect") or {}
            if set(exp) != SCAN_EXPECT_KEYS:
                self.err(f"scan_inputs {sid}: expect keys must be {sorted(SCAN_EXPECT_KEYS)}")
                continue
            r = classify(s["raw"], s.get("symbology"), s.get("hint"))
            canon = r.canonical()
            got = {
                "input_scheme": r.scheme.value if r.scheme else None,
                "validation_state": r.validation_state.value,
                "canonical_scheme": canon[0].value if canon else None,
                "canonical_value": canon[1] if canon else None,
                "match_key": r.match_keys[0] if r.match_keys else None,
                "addon": r.addon,
            }
            for k, v in got.items():
                if exp.get(k) != v:
                    self.err(f"scan_inputs {sid}: expected {k}={exp.get(k)!r}, got {v!r}")
            hits: set[str] = set()
            if got["match_key"] is not None:
                hits = index.get(got["match_key"], set())
            if sorted(hits) != sorted(exp["release_ids"]):
                self.err(
                    f"scan_inputs {sid}: expected releases {exp['release_ids']}, got {sorted(hits)}"
                )
            for rid in exp["release_ids"]:
                if rid not in self.by_id["releases"]:
                    self.err(f"scan_inputs {sid}: unknown release {rid}")

    def _scenarios(self) -> None:
        scenarios = self.c.get("_scenarios")
        if not isinstance(scenarios, dict) or not scenarios:
            self.err("_scenarios missing or empty")
            return
        for name, body in scenarios.items():
            if not body.get("description"):
                self.err(f"_scenarios.{name}: description required")
            found = 0
            for key, value in body.items():
                if key == "description":
                    continue
                table = SCENARIO_KEYS.get(key)
                if table is None:
                    self.err(f"_scenarios.{name}: unknown key {key}")
                    continue
                for ident in value:
                    found += 1
                    if ident not in self.by_id[table]:
                        self.err(f"_scenarios.{name}.{key}: {ident} not found in {table}")
            if found == 0:
                self.err(f"_scenarios.{name}: no ids")


def validate(catalog: Row) -> list[str]:
    """Return a list of human-readable problems; empty means the catalog is valid."""
    return _Checker(catalog).run()


def load(path: Path = DEFAULT_CATALOG) -> Row:
    data: Row = json.loads(path.read_text(encoding="utf-8"))
    return data


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = Path(args[0]) if args else DEFAULT_CATALOG
    errors = validate(load(path))
    if errors:
        for e in errors:
            print(f"ERROR: {e}", file=sys.stderr)
        print(f"{len(errors)} problem(s) in {path}", file=sys.stderr)
        return 1
    print(f"OK: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
