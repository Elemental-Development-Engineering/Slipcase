"""The M8-02 maintenance gate and the M8-03 instance lock (``flock`` on ``$DATA_DIR/locks``)."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from slipcase.catalog_lock import CatalogInUse, CatalogLock
from slipcase.errors import AppError
from slipcase.services.portability.gate import (
    GateTimeout,
    MaintenanceGate,
)


def test_mutations_share_the_gate(tmp_path: Path) -> None:
    gate = MaintenanceGate(tmp_path)
    with gate.mutation(), gate.mutation():
        assert not gate.is_held()
    assert (tmp_path / "locks").stat().st_mode & 0o777 == 0o700


def test_a_held_gate_refuses_mutations_with_retry_after(tmp_path: Path) -> None:
    gate = MaintenanceGate(tmp_path, retry_after=7)
    with gate.hold(timeout=1):
        assert gate.is_held()
        with pytest.raises(AppError) as caught, gate.mutation():
            pass
    error = caught.value
    assert error.status == 503 and error.code == "MAINTENANCE_IN_PROGRESS"
    assert error.headers["Retry-After"] == "7" and error.details == {"retry_after_seconds": 7}
    with gate.mutation():  # released
        pass


def test_hold_waits_for_running_mutations_and_refuses_new_ones(tmp_path: Path) -> None:
    gate = MaintenanceGate(tmp_path)
    started, release = threading.Event(), threading.Event()
    held_at: list[float] = []

    def writer() -> None:
        with gate.mutation():
            started.set()
            release.wait(5)

    def backup() -> None:
        with gate.hold(timeout=5):
            held_at.append(time.monotonic())

    t1 = threading.Thread(target=writer)
    t1.start()
    started.wait(5)
    t2 = threading.Thread(target=backup)
    t2.start()
    time.sleep(0.2)
    assert not held_at  # still waiting for the running mutation
    with pytest.raises(AppError), gate.mutation():  # intent taken: new writes refused
        pass
    finished = time.monotonic()
    release.set()
    t1.join(5)
    t2.join(5)
    assert held_at and held_at[0] >= finished


def test_hold_times_out_when_a_mutation_does_not_finish(tmp_path: Path) -> None:
    gate = MaintenanceGate(tmp_path)
    with gate.mutation(), pytest.raises(GateTimeout), gate.hold(timeout=0.2):
        pass
    assert not gate.is_held()  # the failed hold released its intent lock


def test_one_maintenance_task_at_a_time(tmp_path: Path) -> None:
    gate = MaintenanceGate(tmp_path)
    with gate.hold(timeout=1), pytest.raises(GateTimeout), gate.hold(timeout=0.1):
        pass


def test_the_gate_works_across_processes(tmp_path: Path) -> None:
    script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from slipcase.services.portability.gate import MaintenanceGate\n"
        "with MaintenanceGate(Path(sys.argv[1])).hold(timeout=5):\n"
        "    print('held', flush=True)\n"
        "    sys.stdin.readline()\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None and child.stdout.readline().strip() == "held"
        with pytest.raises(AppError), MaintenanceGate(tmp_path).mutation():
            pass
    finally:
        assert child.stdin is not None
        child.stdin.write("\n")
        child.stdin.close()
        child.wait(10)
    with MaintenanceGate(tmp_path).mutation():
        pass


def test_shared_catalog_lock(tmp_path: Path) -> None:
    server = CatalogLock(tmp_path, shared=True)
    server.acquire()
    other = CatalogLock(tmp_path, shared=True)
    other.acquire()  # two app processes may share a data dir's lock (tests do)
    # The same words as the catalog lock's (slipcase.catalog_lock.in_use_message).
    in_use = "another Slipcase server or a restore is using"
    with pytest.raises(CatalogInUse, match=in_use), CatalogLock(tmp_path):
        pass
    server.release()
    other.release()
    with (
        CatalogLock(tmp_path),
        pytest.raises(CatalogInUse, match="Stop the other one first"),
    ):
        CatalogLock(tmp_path, shared=True).acquire()


def test_unsupported_locks_warn_once_across_gate_and_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import errno
    import fcntl

    def unsupported(fd: int, mode: int) -> None:
        raise OSError(errno.EOPNOTSUPP, "locking unsupported")

    monkeypatch.setattr(fcntl, "flock", unsupported)
    gate = MaintenanceGate(tmp_path)
    with CatalogLock(tmp_path), gate.hold(), gate.mutation():
        assert not gate.is_held()
    assert sum("cannot lock" in record.getMessage() for record in caplog.records) == 1
