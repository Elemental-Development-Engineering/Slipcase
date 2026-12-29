#!/usr/bin/env python3
"""Dependency-license gate and THIRD_PARTY_NOTICES generator (plan §4.2, M1-01, R1-15).

Inputs are JSON reports produced from the lockfiles' production dependencies:

  Python: uvx pip-licenses --python <venv>/bin/python --format=json --with-urls
          (venv from `uv sync --frozen --no-dev`; run once for backend/ and once for
          clients/slipcasectl)
  Node:   pnpm licenses list --prod --json            (reads pnpm-lock.yaml)

Usage:
  licenses.py check   [--python FILE]... [--node FILE]... [--overrides FILE]
  licenses.py notices [--python FILE]... [--node FILE]... [--overrides FILE] --out FILE

Policy: an allowlist of permissive and weak-copyleft SPDX identifiers (ALLOWED). Anything not
on it fails, including unknown, proprietary, source-available (BUSL, Elastic, SSPL), non-commercial
(CC-BY-NC-*), strong copyleft (GPL, AGPL) and free-text such as "SEE LICENSE IN ...".

SPDX expressions are evaluated properly: `A OR B` passes if either side passes, `A AND B` needs
both, parentheses group, `X WITH exception` is judged on X. pip-licenses joins several trove
classifiers with ";" (all must pass). Legacy trove names ("MIT License", "BSD License") map
through ALIASES. A slash is NOT an operator: "Other/Proprietary License" is simply unknown.

A package whose metadata is not SPDX but which a human has verified goes in
scripts/license_overrides.json with the verified SPDX expression (itself allowlisted) and a
written reason; the override also replaces the license shown in the notices.

Native libraries bundled inside a wheel (``<pkg>.libs/``, ``.dylibs/``) are invisible to
pip-licenses. Each one a human has found by inspecting the wheels is listed in BUNDLED_NATIVE,
pinned to the host package's version: the libraries become their own rows (checked against the
allowlist like any other, and listed in the notices with their source), and a lock that moves the
host package to another version fails the check until the wheel is inspected again.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_OVERRIDES = HERE / "license_overrides.json"

# SPDX identifiers (lowercased) that may be shipped inside an MIT-licensed image.
ALLOWED: frozenset[str] = frozenset(
    s.lower()
    for s in [
        "MIT",
        "MIT-0",
        "MIT-CMU",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "Apache-2.0",
        "ISC",
        "PSF-2.0",
        "Python-2.0",
        "Python-2.0.1",
        "MPL-2.0",
        "LGPL-2.0-only",
        "LGPL-2.0-or-later",
        "LGPL-2.1-only",
        "LGPL-2.1-or-later",
        "LGPL-3.0-only",
        "LGPL-3.0-or-later",
        "Unlicense",
        "0BSD",
        "CC0-1.0",
        "Zlib",
        "BlueOak-1.0.0",
        "CC-BY-4.0",  # assets only, never code
        "HPND",
    ]
)

# Legacy / free-form names (lowercased) -> SPDX expression. Only unambiguous names belong here.
ALIASES: dict[str, str] = {
    "mit license": "MIT",
    "the mit license": "MIT",
    "expat": "MIT",
    "bsd license": "BSD-3-Clause",
    "bsd": "BSD-3-Clause",
    "new bsd license": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "bsd 2-clause": "BSD-2-Clause",
    "simplified bsd license": "BSD-2-Clause",
    "apache software license": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache-2": "Apache-2.0",
    "isc license": "ISC",
    "isc license (iscl)": "ISC",
    "python software foundation license": "PSF-2.0",
    "psf": "PSF-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "mozilla public license 2.0": "MPL-2.0",
    "mpl 2.0": "MPL-2.0",
    "gnu lesser general public license v2 or later (lgpl-2.0+)": "LGPL-2.0-or-later",
    "gnu lesser general public license v3 or later (lgpl-3.0+)": "LGPL-3.0-or-later",
    "gnu lesser general public license v3 (lgpl-3.0)": "LGPL-3.0-only",
    "the unlicense (unlicense)": "Unlicense",
    "public domain": "CC0-1.0",
    "zlib/libpng license": "Zlib",
}

# SPDX "deprecated" spellings of the allowlisted identifiers.
SPDX_COMPAT: dict[str, str] = {
    "lgpl-2.0": "LGPL-2.0-only",
    "lgpl-2.0+": "LGPL-2.0-or-later",
    "lgpl-2.1": "LGPL-2.1-only",
    "lgpl-2.1+": "LGPL-2.1-or-later",
    "lgpl-3.0": "LGPL-3.0-only",
    "lgpl-3.0+": "LGPL-3.0-or-later",
}

# Native libraries bundled in wheels, found by inspecting the installed/downloaded wheels for
# every platform the image ships (linux amd64 + arm64; macOS for development). Keyed by
# (ecosystem, host package lowercased); "host_version" is the version that was inspected.
# pi-heif 1.4.0 (M4 R1-10): the decode-only HEIF build. Its wheels bundle exactly libheif and
# libde265 (pi_heif.libs/ on Linux, .dylibs/ on macOS), both LGPL-3.0, dynamically linked by
# _pi_heif; unlike pillow-heif they carry no libx265 (GPL-2.0 HEVC encoder) and no AV1 codecs.
# The versions are the ones the binaries report (pi_heif.libheif_info()); the wheel's own
# LICENSES_bundled.txt still names older tags.
BUNDLED_NATIVE: dict[tuple[str, str], dict[str, object]] = {
    ("python", "pi-heif"): {
        "host_version": "1.4.0",
        "libraries": [
            {
                "name": "libheif",
                "version": "1.23.0",
                "license": "LGPL-3.0-or-later",
                "url": "https://github.com/strukturag/libheif/tree/v1.23.0",
            },
            {
                "name": "libde265",
                "version": "1.1.0",
                "license": "LGPL-3.0-or-later",
                "url": "https://github.com/strukturag/libde265/tree/v1.1.0",
            },
        ],
    },
}

_TOKEN = re.compile(r"\(|\)|[^\s()]+")


class ExprError(ValueError):
    pass


class _Parser:
    """Recursive-descent parser/evaluator for SPDX license expressions."""

    def __init__(self, text: str) -> None:
        self.tokens = _TOKEN.findall(text)
        self.i = 0

    def peek(self) -> str | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self) -> str:
        tok = self.peek()
        if tok is None:
            raise ExprError("unexpected end of expression")
        self.i += 1
        return tok

    def parse(self) -> bool:
        if not self.tokens:
            raise ExprError("empty expression")
        value = self.or_expr()
        if self.peek() is not None:
            raise ExprError(f"unexpected token {self.peek()!r}")
        return value

    def or_expr(self) -> bool:
        value = self.and_expr()
        while (self.peek() or "").upper() == "OR":
            self.take()
            rhs = self.and_expr()  # always consume the right side
            value = value or rhs
        return value

    def and_expr(self) -> bool:
        value = self.term()
        while (self.peek() or "").upper() == "AND":
            self.take()
            rhs = self.term()
            value = value and rhs
        return value

    def term(self) -> bool:
        tok = self.take()
        if tok == "(":
            value = self.or_expr()
            if self.take() != ")":
                raise ExprError("expected ')'")
            return value
        if tok == ")" or tok.upper() in {"AND", "OR", "WITH"}:
            raise ExprError(f"unexpected token {tok!r}")
        if (self.peek() or "").upper() == "WITH":
            self.take()
            self.take()  # exception id; the licence itself is what is judged
        return is_allowed_id(tok)


def is_allowed_id(ident: str) -> bool:
    key = ident.strip().lower()
    key = SPDX_COMPAT.get(key, key).lower()
    return key in ALLOWED


def license_ok(expr: str) -> bool:
    """True when every `;`-joined part of ``expr`` is an acceptable SPDX expression or alias."""
    parts = [p.strip() for p in expr.split(";")]
    if not any(parts):
        return False
    return all(_part_ok(p) for p in parts)


def _part_ok(part: str) -> bool:
    if not part:
        return False
    alias = ALIASES.get(part.lower())
    if alias is not None:
        part = alias
    try:
        return _Parser(part).parse()
    except ExprError:
        return False


def _key(eco: str, name: str) -> str:
    """A package name as a lookup key: lowercased; for Python also PEP 503-normalised, since
    pip-licenses reports the distribution's own spelling (``pi_heif`` for ``pi-heif``)."""
    if eco == "python":
        return re.sub(r"[-_.]+", "-", name).lower()
    return name.lower()


def load_overrides(path: Path | None) -> dict[tuple[str, str], dict[str, str]]:
    if path is None or not path.exists():
        return {}
    out: dict[tuple[str, str], dict[str, str]] = {}
    for entry in json.loads(path.read_text()):
        for key in ("ecosystem", "name", "license", "reason"):
            if not str(entry.get(key, "")).strip():
                raise SystemExit(f"{path}: override entry missing {key!r}: {entry}")
        if not license_ok(entry["license"]):
            raise SystemExit(
                f"{path}: override for {entry['name']} names a license that is not allowlisted: "
                f"{entry['license']}"
            )
        out[(entry["ecosystem"], _key(entry["ecosystem"], entry["name"]))] = entry
    return out


def load_python(path: Path) -> list[dict[str, str]]:
    rows = []
    for e in json.loads(path.read_text()):
        rows.append(
            {
                "eco": "python",
                "name": e["Name"],
                "version": e["Version"],
                "license": (e.get("License") or "UNKNOWN").strip(),
                "url": e.get("URL", "") if e.get("URL") != "UNKNOWN" else "",
            }
        )
    return rows


def load_node(path: Path) -> list[dict[str, str]]:
    rows = []
    for lic, pkgs in json.loads(path.read_text()).items():
        for p in pkgs:
            for ver in p.get("versions") or [""]:
                rows.append(
                    {
                        "eco": "node",
                        "name": p["name"],
                        "version": ver,
                        "license": (lic or "UNKNOWN").strip(),
                        "url": p.get("homepage", "") or "",
                    }
                )
    return rows


def apply_overrides(
    rows: list[dict[str, str]], overrides: dict[tuple[str, str], dict[str, str]]
) -> list[dict[str, str]]:
    out = []
    for r in rows:
        o = overrides.get((r["eco"], _key(r["eco"], r["name"])))
        out.append({**r, "license": o["license"]} if o else r)
    return out


def add_bundled(
    rows: list[dict[str, str]],
    bundled: dict[tuple[str, str], dict[str, object]] | None = None,
) -> list[dict[str, str]]:
    """Add a row per bundled native library of a host package present in ``rows``. A host at a
    version other than the inspected one gets a failing row (the wheel must be re-inspected)."""
    bundled = BUNDLED_NATIVE if bundled is None else bundled
    out = list(rows)
    for r in rows:
        entry = bundled.get((r["eco"], _key(r["eco"], r["name"])))
        if entry is None:
            continue
        host = f"{r['name']} {r['version']}"
        if r["version"] != entry["host_version"]:
            out.append(
                {
                    "eco": "native",
                    "name": f"(bundled in {host})",
                    "version": "",
                    "license": f"UNINSPECTED: BUNDLED_NATIVE lists {entry['host_version']}",
                    "url": "",
                }
            )
            continue
        for lib in entry["libraries"]:  # type: ignore[attr-defined]
            out.append(
                {
                    "eco": "native",
                    "name": f"{lib['name']} (bundled in {host})",
                    "version": lib["version"],
                    "license": lib["license"],
                    "url": lib["url"],
                }
            )
    return out


def collect(args: argparse.Namespace) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for f in args.python:
        rows += load_python(Path(f))
    for f in args.node:
        rows += load_node(Path(f))
    if not rows:
        sys.exit("no inputs given (--python / --node)")
    rows = add_bundled(apply_overrides(rows, load_overrides(Path(args.overrides))))
    # The same dependency often appears in several lockfiles (backend and CLI).
    unique = {(r["eco"], r["name"].lower(), r["version"]): r for r in rows}
    return sorted(unique.values(), key=lambda r: (r["eco"], r["name"].lower(), r["version"]))


def violations(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    return [r for r in rows if not license_ok(r["license"])]


def cmd_check(rows: list[dict[str, str]]) -> int:
    bad = violations(rows)
    for r in bad:
        print(f"DISALLOWED: {r['eco']}:{r['name']} {r['version']}: {r['license']}", file=sys.stderr)
    print(f"{len(rows)} packages checked, {len(bad)} disallowed")
    return 1 if bad else 0


# The project's own packages are covered by LICENSE, not by the notices.
SELF = {("python", "slipcase"), ("python", "slipcasectl")}


def cmd_notices(rows: list[dict[str, str]], out: Path) -> int:
    rows = [r for r in rows if (r["eco"], r["name"].lower()) not in SELF]
    lines = [
        "# Third-party notices",
        "",
        "Slipcase is MIT licensed. The published image and the source distribution include the",
        "third-party components below, each under its own license. Generated by",
        "`scripts/licenses.py notices` from `backend/uv.lock`, `clients/slipcasectl/uv.lock` and",
        "`frontend/pnpm-lock.yaml` (production dependencies only); regenerate it when a lockfile",
        "changes (`make notices`). Do not edit by hand.",
        "",
        "The Slipcase wheel also bundles elemental-joinery 0.1.0rc2 under the",
        "[MIT license](licenses/Joinery-MIT.txt). See joinery.sha256 for the package digest.",
        "",
        "| Ecosystem | Package | Version | License | Homepage |",
        "|---|---|---|---|---|",
    ]
    for r in rows:
        lic = r["license"].replace("|", "/")
        lines.append(f"| {r['eco']} | {r['name']} | {r['version']} | {lic} | {r['url']} |")
    native = [r for r in rows if r["eco"] == "native" and "LGPL" in r["license"]]
    if native:
        lines += [
            "",
            "## LGPL-licensed native libraries",
            "",
            "The `native` rows above are shared libraries bundled inside a Python wheel, not",
            "separate packages. Slipcase only links them dynamically: they ship as separate",
            "`.so` files in the wheel's `<package>.libs/` directory of the image's virtualenv",
            "(`/opt/venv/lib/python3.12/site-packages/`), loaded at run time, unmodified. You may",
            "replace them with your own build of the same interface (LGPL-3.0 §4). Their",
            "corresponding source is the upstream release named in each row's link. The licence",
            "texts ship with the image in `/usr/share/doc/slipcase/licenses/` (`LGPL-3.0.txt`,",
            "and the `GPL-3.0.txt` it extends) and in this repository's `licenses/` directory.",
            "Slipcase itself only decodes HEIC/HEIF; no HEVC encoder is shipped.",
        ]
    lines += [
        "",
        "## Trademarks and attribution assets",
        "",
        "The TMDB logo (`frontend/public/attribution/tmdb-alt-short-blue.svg`) is the trademark of",
        "The Movie Database (TMDB). It is included unmodified, only to give the attribution TMDB's",
        "API terms require, and is not covered by Slipcase's MIT license.",
    ]
    out.write_text("\n".join(lines) + "\n")
    print(f"wrote {out} ({len(rows)} packages)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("command", choices=["check", "notices"])
    ap.add_argument("--python", action="append", default=[], metavar="FILE")
    ap.add_argument("--node", action="append", default=[], metavar="FILE")
    ap.add_argument("--overrides", default=str(DEFAULT_OVERRIDES), metavar="FILE")
    ap.add_argument("--out", default="THIRD_PARTY_NOTICES.md")
    args = ap.parse_args()
    rows = collect(args)
    if args.command == "check":
        return cmd_check(rows)
    return cmd_notices(rows, Path(args.out))


if __name__ == "__main__":
    sys.exit(main())
