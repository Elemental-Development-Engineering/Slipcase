"""The catalog lock (``$DATA_DIR/locks/catalog.lock``): one server, restore or migration per
catalog at a time. Contention is tested with real processes, never a mock; the errno branches
(which a local test filesystem cannot produce) with a patched ``flock``."""

from __future__ import annotations

import errno
import io
import logging
import os
import signal
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr
from pathlib import Path
from typing import Any

import pytest

import slipcase.__main__ as entry
from slipcase import catalog_lock as cl
from slipcase.admin import cli
from slipcase.catalog_lock import (
    EXIT_CATALOG_IN_USE,
    CatalogInUse,
    CatalogLock,
    catalog_lock_path,
    hold_catalog,
    in_use_message,
)
from tests.factory import make_settings

BACKEND = Path(__file__).resolve().parents[2]
not_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")

_HOLDER = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    from slipcase.catalog_lock import CatalogLock
    lock = CatalogLock(Path(sys.argv[1]))
    print("held" if lock.acquire() else "unsupported", flush=True)
    time.sleep(600)
    """
)


@contextmanager
def held_by_other_process(data_dir: Path) -> Iterator[subprocess.Popen[str]]:
    """A real second process holding the catalog lock until the block ends (or it is killed)."""
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(data_dir)],
        stdout=subprocess.PIPE,
        text=True,
        cwd=BACKEND,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "held"
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
        if proc.stdout is not None:
            proc.stdout.close()


def test_the_message_names_the_directory_and_what_to_do(tmp_path: Path) -> None:
    text = in_use_message(tmp_path / "data")
    assert text == (
        f"another Slipcase server or a restore is using the catalog in {tmp_path / 'data'}. "
        "Stop the other one first (find it with `docker ps`), then try again."
    )
    assert str(CatalogInUse(tmp_path / "data")) == text
    assert EXIT_CATALOG_IN_USE == 75


def test_acquire_creates_a_private_lock_file_and_never_deletes_it(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    lock = CatalogLock(data_dir)
    assert lock.acquire() is True
    path = catalog_lock_path(data_dir)
    assert path == data_dir / "locks" / "catalog.lock"
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert f"pid {os.getpid()}" in path.read_text()  # diagnostics only; nothing reads it
    lock.release()
    assert path.exists()  # released, not removed
    assert CatalogLock(data_dir).acquire() is True


def test_the_file_is_0600_whatever_the_umask(tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        with hold_catalog(tmp_path):
            pass
    finally:
        os.umask(old)
    assert catalog_lock_path(tmp_path).stat().st_mode & 0o777 == 0o600


def test_a_second_process_is_refused(tmp_path: Path) -> None:
    with held_by_other_process(tmp_path):
        with pytest.raises(CatalogInUse) as err:
            CatalogLock(tmp_path).acquire()
        assert err.value.data_dir == tmp_path
        with pytest.raises(CatalogInUse), hold_catalog(tmp_path):
            raise AssertionError("must not run while the catalog is in use")
    with hold_catalog(tmp_path):  # free again once the holder is gone
        pass


def test_a_second_lock_in_the_same_process_is_refused(tmp_path: Path) -> None:
    with hold_catalog(tmp_path), pytest.raises(CatalogInUse):
        CatalogLock(tmp_path).acquire()


def test_the_kernel_releases_the_lock_when_the_holder_is_killed(tmp_path: Path) -> None:
    with held_by_other_process(tmp_path) as proc:
        with pytest.raises(CatalogInUse):
            CatalogLock(tmp_path).acquire()
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=10)
        lock = CatalogLock(tmp_path)
        assert lock.acquire() is True  # no stale lock to clear by hand
        lock.release()


def test_release_and_reacquire(tmp_path: Path) -> None:
    lock = CatalogLock(tmp_path)
    assert lock.acquire() is True
    assert lock.acquire() is True  # idempotent while held
    lock.release()
    lock.release()  # and so is release
    with hold_catalog(tmp_path):
        pass


def _flock_failing(code: int) -> Any:
    def flock(fd: int, operation: int) -> None:
        raise OSError(code, os.strerror(code))

    return flock


@pytest.mark.parametrize(
    "code", sorted({errno.EWOULDBLOCK, errno.EAGAIN}), ids=lambda c: errno.errorcode[c]
)
def test_contention_errnos_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    monkeypatch.setattr(cl.fcntl, "flock", _flock_failing(code))
    with pytest.raises(CatalogInUse):
        CatalogLock(tmp_path).acquire()


UNSUPPORTED = sorted({errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS})


@pytest.mark.parametrize("code", UNSUPPORTED, ids=lambda c: errno.errorcode[c])
def test_a_filesystem_that_cannot_lock_fails_open_with_one_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, code: int
) -> None:
    monkeypatch.setattr(cl.fcntl, "flock", _flock_failing(code))
    with caplog.at_level(logging.WARNING, logger="slipcase.catalog_lock"):
        lock = CatalogLock(tmp_path)
        assert lock.acquire() is False
        with hold_catalog(tmp_path):  # an admin command carries on too
            pass
    warnings = [r for r in caplog.records if r.name == "slipcase.catalog_lock"]
    assert len(warnings) == 1  # once per filesystem location
    assert all(r.levelno == logging.WARNING for r in warnings)
    assert str(tmp_path) in warnings[0].getMessage()
    assert "cannot lock" in warnings[0].getMessage()
    lock.release()


@pytest.mark.parametrize("code", [errno.EIO, errno.EBADF], ids=lambda c: errno.errorcode[c])
def test_any_other_lock_error_is_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    monkeypatch.setattr(cl.fcntl, "flock", _flock_failing(code))
    with pytest.raises(OSError) as err:
        CatalogLock(tmp_path).acquire()
    assert not isinstance(err.value, CatalogInUse)
    assert err.value.errno == code


@not_root
def test_an_unwritable_data_directory_is_not_mistaken_for_contention(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(mode=0o500)
    try:
        with pytest.raises(PermissionError):
            CatalogLock(data_dir).acquire()
    finally:
        data_dir.chmod(0o700)


# --------------------------------------------------------------------------- python -m slipcase


def _no_serve(*_args: Any, **_kwargs: Any) -> None:
    raise AssertionError("must not serve")


def _server_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    settings = make_settings(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("BACKUP_DIR", str(settings.backup_dir))
    return settings.data_dir


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)


def test_the_server_refuses_a_catalog_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restore_logging: None
) -> None:
    data_dir = _server_env(monkeypatch, tmp_path)
    pauses: list[float] = []
    monkeypatch.setattr(cl, "pause_before_exit", lambda: pauses.append(1.0))
    monkeypatch.setattr(entry.uvicorn, "run", _no_serve)
    monkeypatch.setattr(entry, "create_app", _no_serve, raising=False)
    stderr = io.StringIO()
    with held_by_other_process(data_dir), redirect_stderr(stderr):
        assert entry.main() == EXIT_CATALOG_IN_USE
    assert stderr.getvalue() == f"Slipcase did not start: {in_use_message(data_dir)}\n"
    assert pauses == [1.0]  # a restart loop does not spin hot


def test_the_server_holds_the_lock_while_it_serves_and_only_then(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restore_logging: None
) -> None:
    data_dir = _server_env(monkeypatch, tmp_path)
    seen: list[str] = []

    def fake_run(app: Any, **_kwargs: Any) -> None:
        try:
            CatalogLock(data_dir).acquire()
        except CatalogInUse:
            seen.append("held")

    monkeypatch.setattr(entry.uvicorn, "run", fake_run)
    assert entry.main() == 0
    assert seen == ["held"]
    with hold_catalog(data_dir):  # released when main returns (the process then exits)
        pass


def test_the_server_starts_on_a_filesystem_that_cannot_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    restore_logging: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _server_env(monkeypatch, tmp_path)
    monkeypatch.setattr(cl.fcntl, "flock", _flock_failing(errno.ENOLCK))
    served: list[Any] = []
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **_k: served.append(app))
    # A shared warning covers catalog ownership and maintenance gate acquisition.
    monkeypatch.setattr(entry, "_serve", lambda settings: served.append(settings) or 0)
    assert entry.main() == 0
    assert served
    out = capsys.readouterr().out
    assert len([line for line in out.splitlines() if "cannot lock" in line]) == 1


# --------------------------------------------------------------------------- slipcase-admin


@pytest.mark.parametrize(
    "argv",
    [
        ["migrate"],
        ["restore-snapshot", "missing.sqlite3", "--force"],
        ["restore", "missing.zip", "--force"],
    ],
    ids=["migrate", "restore-snapshot", "restore"],
)
def test_admin_commands_that_replace_the_catalog_refuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    data_dir = _server_env(monkeypatch, tmp_path)
    (data_dir / "db").mkdir(parents=True)
    snapshot = tmp_path / "missing.sqlite3"
    snapshot.write_bytes(b"")
    archive = tmp_path / "missing.zip"
    archive.write_bytes(b"")
    argv = [str(tmp_path / a) if a.startswith("missing") else a for a in argv]
    with held_by_other_process(data_dir):
        assert cli.main(argv) == EXIT_CATALOG_IN_USE
    err = capsys.readouterr().err
    assert err == f"error: {in_use_message(data_dir)}\n"


@pytest.mark.parametrize(
    "argv",
    [["hosts", "list"], ["backup", "--list-kept"], ["tokens", "list"]],
    ids=["hosts", "list-kept", "tokens"],
)
def test_commands_meant_for_a_live_server_take_no_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    migrated_template: Path,
    argv: list[str],
) -> None:
    data_dir = _server_env(monkeypatch, tmp_path)
    (data_dir / "db").mkdir(parents=True)
    (data_dir / "db" / "catalog.sqlite3").write_bytes(migrated_template.read_bytes())
    from slipcase.catalog_layout import ensure_catalog_layout

    ensure_catalog_layout(data_dir)
    with held_by_other_process(data_dir):
        assert cli.main(argv) == 0


# --------------------------------------------------------------------------- guards a mutant drops


def test_a_refused_process_never_overwrites_the_holders_note(tmp_path: Path) -> None:
    """The note (pid, host, time) is written only once the lock is held: a refused process must
    not truncate and rewrite the holder's."""
    with held_by_other_process(tmp_path) as holder:
        note = catalog_lock_path(tmp_path).read_text()
        assert note.startswith(f"pid {holder.pid} ")
        with pytest.raises(CatalogInUse):
            CatalogLock(tmp_path).acquire()
        assert catalog_lock_path(tmp_path).read_text() == note


def test_the_lock_descriptor_is_opened_close_on_exec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child the server starts must not inherit the lock and keep it after the server exits.
    CPython already makes ``os.open`` descriptors non-inheritable (PEP 446), so dropping the
    flag changes no behaviour here: the flag is checked as passed, and the descriptor as
    non-inheritable."""
    seen: list[int] = []
    real_open = os.open

    def recording_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if Path(path) == catalog_lock_path(tmp_path):
            seen.append(flags)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(cl.os, "open", recording_open)
    lock = CatalogLock(tmp_path)
    assert lock.acquire()
    try:
        assert seen and all(flags & os.O_CLOEXEC for flags in seen)
        assert lock._fd is not None and os.get_inheritable(lock._fd) is False
    finally:
        lock.release()


_PAUSER = textwrap.dedent(
    """
    from slipcase.catalog_lock import pause_before_exit
    print("pausing", flush=True)
    pause_before_exit()
    print("ended", flush=True)
    """
)


def test_sigterm_ends_the_pause_and_the_process_carries_on_to_its_exit() -> None:
    """``docker stop`` during the 5-second pause: the pause ends at once and the process exits
    with its own status (as PID 1 it would otherwise ignore SIGTERM until the pause is over)."""
    proc = subprocess.Popen(
        [sys.executable, "-c", _PAUSER], stdout=subprocess.PIPE, text=True, cwd=BACKEND
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "pausing"
    time.sleep(0.5)  # into the pause (the handler is installed right after the print)
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=cl.CONTENDED_PAUSE_SECONDS - 1)
    assert proc.returncode == 0, proc.returncode  # ended by the handler, not by the signal
    assert out.strip() == "ended"
