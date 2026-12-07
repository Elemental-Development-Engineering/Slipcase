"""``accession-admin clients info|export``: the agent client pieces shipped in the image.

The image carries, under ``/opt/accession/clients`` (``ACCESSION_CLIENTS_DIR`` overrides it):

* ``accessionctl-<version>-py3-none-any.whl``, built from ``clients/accessionctl`` of the same
  source tree as the server, so its version always matches;
* ``wheels/``: its locked runtime dependencies (hash-checked at build time) for the image's
  Python and CPU, so it installs with no network (``--no-index --find-links wheels``) on a host
  with that Python (Python 3.12, same architecture);
* ``agent-skill/accession/``: the agent skill (``SKILL.md``).

``info`` prints ``key=value`` lines (the wheel, its version, the dependency count, the Python
and CPU the wheels are for, the skill folder). ``export`` writes them all as one uncompressed
tar archive on stdout (``docker compose exec -T accession accession-admin clients export | tar
-x``); ``accession agent add`` in ``install.sh`` uses it to install the CLI and the skill for an
agent's account without PyPI or GitHub. Needs no settings and no database.
"""

from __future__ import annotations

import argparse
import os
import platform
import sys
import tarfile
from pathlib import Path
from typing import Any

__all__ = ["DEFAULT_DIR", "clients_dir", "register", "run_export", "run_info"]

DEFAULT_DIR = "/opt/accession/clients"
SKILL = "agent-skill/accession"


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        "clients",
        help="the accessionctl wheel and agent skill shipped in this image (info, export)",
    )
    sub = parser.add_subparsers(title="actions", metavar="ACTION")
    info = sub.add_parser("info", help="print what is shipped (key=value lines)")
    info.set_defaults(handler=run_info, needs_settings=False)
    export = sub.add_parser("export", help="write everything as a tar archive on stdout")
    export.set_defaults(handler=run_export, needs_settings=False)
    parser.set_defaults(handler=lambda args, ctx: _usage(parser), needs_settings=False)


def _usage(parser: argparse.ArgumentParser) -> int:
    parser.print_help()
    return 2


def clients_dir() -> Path:
    return Path(os.environ.get("ACCESSION_CLIENTS_DIR") or DEFAULT_DIR)


def _wheel(root: Path) -> Path | None:
    found = sorted(root.glob("accessionctl-*.whl"))
    return found[-1] if found else None


def _missing(root: Path) -> int:
    print(
        f"error: this image has no agent client bundle in {root}; update Accession to a "
        "release that ships one",
        file=sys.stderr,
    )
    return 1


def run_info(args: argparse.Namespace, ctx: object) -> int:
    root = clients_dir()
    wheel = _wheel(root) if root.is_dir() else None
    if wheel is None or not (root / SKILL / "SKILL.md").is_file():
        return _missing(root)
    version = wheel.name.split("-")[1]
    deps = sorted((root / "wheels").glob("*.whl")) if (root / "wheels").is_dir() else []
    lines = [
        f"wheel={wheel.name}",
        f"version={version}",
        f"dependencies={len(deps)}",
        f"python={sys.version_info.major}.{sys.version_info.minor}",
        f"machine={platform.machine()}",
        f"skill={SKILL}",
    ]
    print("\n".join(lines))
    return 0


def _clean(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mode = 0o755 if info.isdir() else 0o644
    return info


def run_export(args: argparse.Namespace, ctx: object) -> int:
    root = clients_dir()
    if not root.is_dir() or _wheel(root) is None:
        return _missing(root)
    if sys.stdout.isatty():
        print("error: refusing to write a tar archive to a terminal; pipe it", file=sys.stderr)
        return 2
    sys.stdout.flush()
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                continue
            tar.add(path, arcname=str(path.relative_to(root)), recursive=False, filter=_clean)
    sys.stdout.buffer.flush()
    return 0
