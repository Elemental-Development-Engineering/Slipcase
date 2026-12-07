"""Every ``accession`` module imports cleanly as the first import of a fresh interpreter.

A circular import only fails for some entry points (whichever module of the cycle is imported
first), so a test process that already imported the app hides it. Each module gets its own
interpreter, in parallel to keep this short.
"""

from __future__ import annotations

import pkgutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import accession

_SCRIPT = (
    "import importlib, sys\n"
    "try:\n"
    "    importlib.import_module(sys.argv[1])\n"
    "except BaseException as exc:\n"
    "    print(f'{type(exc).__name__}: {exc}')\n"
    "    sys.exit(1)\n"
)


def _modules() -> list[str]:
    return sorted(m.name for m in pkgutil.walk_packages(accession.__path__, "accession."))


def _import(name: str) -> tuple[str, str | None]:
    done = subprocess.run(
        [sys.executable, "-I", "-c", _SCRIPT, name], capture_output=True, text=True, timeout=60
    )
    return name, None if done.returncode == 0 else (done.stdout + done.stderr).strip()


def test_every_module_imports_in_a_fresh_interpreter() -> None:
    names = _modules()
    assert "accession.images.views" in names and "accession.services.images" in names
    with ThreadPoolExecutor(max_workers=8) as pool:
        failures = {n: err for n, err in pool.map(_import, names) if err}
    assert not failures, failures
