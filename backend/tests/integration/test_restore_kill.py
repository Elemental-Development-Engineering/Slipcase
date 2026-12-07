"""A restore killed with SIGKILL, with real processes (the restore journal, the contract's 77).

A real ``accession-admin restore`` process is stopped at a named point
(:func:`accession.services.portability.restore._pause_point`, replaced in the child only) and
killed there with SIGKILL. Before the journal says ``started`` nothing has changed and a server
starts; after it, ``restore --status`` says ``started``, a server refuses with 77 (after the
catalog lock: while the restore still runs it is 75), ``backup`` refuses with 76, and the same
restore again (same ``--op``) completes, after which the server starts and nothing is left over.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from accession.catalog_lock import CONTENDED_PAUSE_SECONDS, EXIT_CATALOG_IN_USE
from accession.config import Settings
from accession.services.portability.journal import (
    EXIT_RESTORE_INCOMPLETE,
    EXIT_RESTORE_REFUSED,
    unfinished_message,
)
from tests.factory import make_settings
from tests.integration.test_catalog_lock_processes import (
    BACKEND,
    Server,
    _admin,
    _env,
)
from tests.integration.test_catalog_lock_processes import archive as archive

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

#: Runs accession-admin with restore._pause_point replaced: at each point in RC_PAUSE_AT (comma
#: separated) it touches RC_MARKER-<point> and waits until it is killed, or until a new signal
#: arrives (a handled one either raises out of the wait, or, deferred or second, is seen in the
#: restore's count of them, and the restore goes on).
_RUNNER = """
import os, sys, time
from accession.services.portability import restore
def _pause(name):
    if name in os.environ["RC_PAUSE_AT"].split(","):
        seen = restore._SIGNALS.count
        open(os.environ["RC_MARKER"] + "-" + name, "w").close()
        for _ in range(12000):
            if restore._SIGNALS.count > seen:
                return
            time.sleep(0.05)
restore._pause_point = _pause
from accession.admin.cli import main
sys.exit(main(sys.argv[1:]))
"""


class Paused:
    """A real restore process, stopped at ``point``."""

    def __init__(self, settings: Settings, tmp: Path, point: str, *argv: str) -> None:
        self.base = tmp / "paused"
        env = _env(settings, RC_PAUSE_AT=point, RC_MARKER=str(self.base))
        self.proc = subprocess.Popen(
            [sys.executable, "-c", _RUNNER, *argv],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=BACKEND,
        )
        self.wait_for(point.split(",")[0])

    def wait_for(self, point: str) -> None:
        marker = Path(f"{self.base}-{point}")
        deadline = time.monotonic() + 120
        while not marker.exists():
            if self.proc.poll() is not None:
                out, err = self.proc.communicate()
                raise AssertionError(f"restore ended {self.proc.returncode} first: {out!r} {err!r}")
            assert time.monotonic() < deadline, f"the restore never reached {point}"
            time.sleep(0.02)

    def signal(self, signum: int) -> tuple[int, str, str]:
        self.proc.send_signal(signum)
        out, err = self.proc.communicate(timeout=120)
        return self.proc.returncode, out.decode(), err.decode()

    def kill(self) -> None:
        self.proc.send_signal(signal.SIGKILL)
        assert self.proc.wait(timeout=30) == -signal.SIGKILL
        self.proc.communicate()

    def close(self) -> None:
        if self.proc.poll() is None:
            self.kill()


@pytest.fixture
def paused() -> Iterator[list[Paused]]:
    made: list[Paused] = []
    yield made
    for p in made:
        p.close()


@pytest.fixture
def started_servers() -> Iterator[list[Server]]:
    made: list[Server] = []
    yield made
    for s in made:
        s.stop()


def _status(target: Settings) -> dict[str, object]:
    done = _admin(target, "restore", "--status", "--json")
    assert done.returncode == 0, done.stderr
    return dict(json.loads(done.stdout))


def _leftovers(data_dir: Path) -> list[str]:
    return sorted(p.name for p in data_dir.iterdir() if p.name.startswith(".restore"))


@pytest.mark.parametrize("point", ["started", "aside", "swapped"])
def test_a_restore_killed_after_started_is_refused_until_it_is_run_again(
    archive: Path,
    tmp_path: Path,
    paused: list[Paused],
    started_servers: list[Server],
    point: str,
) -> None:
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    argv = ("restore", str(archive), "--op", "op-kill", "--json")
    run = Paused(target, tmp_path, point, *argv)
    paused.append(run)

    if point == "started":  # still running: the catalog lock answers first (75)
        server = Server(target, tmp_path / "running.log")
        started_servers.append(server)
        assert server.wait() == EXIT_CATALOG_IN_USE
    run.kill()

    status = _status(target)
    assert status["state"] == "started" and status["op"] == "op-kill"
    assert status["archive"] == str(archive)

    server = Server(target, tmp_path / "refused.log")
    started_servers.append(server)
    began = time.monotonic()
    assert server.wait() == EXIT_RESTORE_INCOMPLETE
    took = time.monotonic() - began
    err = server.stderr()
    assert err.count("\n") == 1 and err.startswith("Accession did not start: ")
    assert unfinished_message(target.data_dir).split(" (")[0] in err
    for named in ("rollback --finish", "--undo", "restore NAME", "accession-admin restore"):
        assert named in err
    assert "Traceback" not in server.output()
    assert took >= CONTENDED_PAUSE_SECONDS - 0.5

    refused = _admin(target, "backup")
    assert refused.returncode == EXIT_RESTORE_REFUSED, refused.stderr
    assert "did not finish" in refused.stderr and "Traceback" not in refused.stderr

    again = _admin(target, *argv)  # the same op continues it: no --force needed
    assert again.returncode == 0, again.stderr
    result = json.loads(again.stdout)
    assert result["result"] == "completed" and result["touched"] is True
    assert _status(target)["state"] == "completed"
    assert _leftovers(target.data_dir) == []  # the killed run's directories went too

    assert result["counts_match_manifest"] is True and target.database_path.is_file()
    server = Server(target, tmp_path / "ok.log")
    started_servers.append(server)
    server.wait_healthy()


def test_a_restore_killed_before_started_changed_nothing(
    archive: Path,
    tmp_path: Path,
    paused: list[Paused],
    started_servers: list[Server],
) -> None:
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    run = Paused(target, tmp_path, "staged", "restore", str(archive), "--op", "op-early")
    paused.append(run)
    run.kill()
    assert _status(target)["state"] == "none"
    assert not target.database_path.exists()
    server = Server(target, tmp_path / "ok.log")
    started_servers.append(server)
    server.wait_healthy()
    assert server.get_json("/api/v1/setup") == {"setup_required": True}


def test_a_server_stopped_during_the_refusal_pause_exits_promptly(
    archive: Path, tmp_path: Path, paused: list[Paused], started_servers: list[Server]
) -> None:
    """``docker stop`` sends SIGTERM to the refusing server: it ends the pause at once."""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    run = Paused(target, tmp_path, "swapped", "restore", str(archive))
    paused.append(run)
    run.kill()
    server = Server(target, tmp_path / "refused.log")
    started_servers.append(server)
    deadline = time.monotonic() + 30
    while "did not start" not in server.stderr():
        assert time.monotonic() < deadline
        time.sleep(0.02)
    began = time.monotonic()
    os.kill(server.proc.pid, signal.SIGTERM)
    assert server.wait() == EXIT_RESTORE_INCOMPLETE
    assert time.monotonic() - began < CONTENDED_PAUSE_SECONDS - 2


# ---------------------------------------------------------------- SIGINT, SIGTERM, SIGHUP


@pytest.mark.parametrize(
    ("point", "signum"),
    [
        ("copied", signal.SIGINT),
        ("copied", signal.SIGTERM),
        ("staged", signal.SIGINT),
        ("staged", signal.SIGTERM),
        ("staged", signal.SIGHUP),
        ("started", signal.SIGINT),
        ("started", signal.SIGTERM),
        ("aside", signal.SIGINT),
        ("aside", signal.SIGTERM),
        ("swapped", signal.SIGINT),
        ("swapped", signal.SIGTERM),
        ("swapped", signal.SIGHUP),
        ("completed", signal.SIGINT),
        ("completed", signal.SIGTERM),
    ],
    ids=lambda v: v if isinstance(v, str) else signal.Signals(v).name,
)
def test_a_signal_during_a_restore_is_76_untouched_or_0_completed_never_77(
    archive: Path, tmp_path: Path, paused: list[Paused], point: str, signum: int
) -> None:
    """Ctrl-C (SIGINT, what `docker compose run` passes on), SIGTERM and SIGHUP: before the
    journal says "started" the restore stops, removes its staging directory and is refused
    (76, cancelled, nothing changed); from then on the signal waits until the restore has
    completed (0). Only SIGKILL or a power cut can leave it incomplete (77)."""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    run = Paused(target, tmp_path, point, "restore", str(archive), "--op", "op-sig", "--json")
    paused.append(run)
    code, out, err = run.signal(signum)
    assert "Traceback" not in err, err
    result = json.loads(out)
    status = _status(target)
    if point in ("copied", "staged"):
        assert code == EXIT_RESTORE_REFUSED, err
        assert result["result"] == "refused" and result["code"] == "cancelled"
        assert result["touched"] is False and signal.Signals(signum).name in result["reason"]
        assert status["state"] == "none"
        assert not target.database_path.exists()
    else:
        assert code == 0, err
        assert result["result"] == "completed" and result["touched"] is True
        assert result["interrupted"] == signal.Signals(signum).name
        assert status["state"] == "completed" and status["op"] == "op-sig"
        assert target.database_path.is_file()
    assert _leftovers(target.data_dir) == []  # no staging, nothing set aside


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_during_verify_only_is_76_and_removes_the_copy(
    archive: Path, tmp_path: Path, paused: list[Paused], signum: int
) -> None:
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    run = Paused(target, tmp_path, "copied", "restore", str(archive), "--verify-only", "--json")
    paused.append(run)
    code, out, err = run.signal(signum)
    assert code == EXIT_RESTORE_REFUSED and "Traceback" not in err, err
    view = json.loads(out)
    assert view["code"] == "cancelled" and view["verified"] is False
    assert _leftovers(target.data_dir) == []


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_second_signal_during_the_clean_up_does_not_cut_it_short(
    archive: Path, tmp_path: Path, paused: list[Paused], signum: int
) -> None:
    """The first signal cancels; another one while the staging area is removed is only noted."""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    run = Paused(target, tmp_path, "copied,cleaning", "restore", str(archive), "--json")
    paused.append(run)
    run.proc.send_signal(signum)
    run.wait_for("cleaning")
    code, out, err = run.signal(signum)
    assert code == EXIT_RESTORE_REFUSED and "Traceback" not in err, err
    assert json.loads(out)["code"] == "cancelled"
    assert _leftovers(target.data_dir) == []


# ----------------------------------------------------- signals before the restore's own handling

#: The real entry point with its early handlers in place, waiting (as during the heavy imports
#: that follow them) until it is signalled.
_EARLY = """
import os, sys, time
from accession.admin import entry
entry.install_early_handlers(sys.argv[1:])
open(os.environ["RC_MARKER"] + "-early", "w").close()
time.sleep(60)
sys.exit(3)
"""


def _early(target: Settings, tmp_path: Path, *argv: str) -> subprocess.Popen[bytes]:
    marker = Path(f"{tmp_path / 'paused'}-early")
    proc = subprocess.Popen(
        [sys.executable, "-c", _EARLY, *argv],
        env=_env(target, RC_MARKER=str(tmp_path / "paused")),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=BACKEND,
    )
    deadline = time.monotonic() + 60
    while not marker.exists():
        assert proc.poll() is None, proc.communicate()
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return proc


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_a_signal_before_the_restore_has_loaded_is_76_cancelled_at_once(
    archive: Path, tmp_path: Path, signum: int
) -> None:
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    proc = _early(target, tmp_path, "restore", str(archive), "--op", "op-e", "--json")
    began = time.monotonic()
    proc.send_signal(signum)
    out, err = proc.communicate(timeout=30)
    assert time.monotonic() - began < 5
    assert proc.returncode == EXIT_RESTORE_REFUSED, err
    assert err.decode().count("\n") == 1 and b"Traceback" not in err
    view = json.loads(out)
    assert view["result"] == "refused" and view["code"] == "cancelled"
    assert view["touched"] is False and signal.Signals(signum).name in view["reason"]
    assert view["op"] == "op-e" and view["archive"] == str(archive)
    assert _leftovers(target.data_dir) == [] and _status(target)["state"] == "none"


def test_a_signal_before_another_command_has_loaded_exits_with_the_signals_status(
    tmp_path: Path,
) -> None:
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    proc = _early(target, tmp_path, "doctor")
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=30)
    assert proc.returncode == 128 + signal.SIGTERM and out == b""
    assert err.decode().count("\n") == 1 and b"Traceback" not in err


#: The CLI stopped while it reads its settings: after the entry point, before the restore runs.
_LOADING = """
import os, sys, time
from accession.admin import cli
real = cli.load_settings
def slow():
    open(os.environ["RC_MARKER"] + "-early", "w").close()
    time.sleep(60)
    return real()
cli.load_settings = slow
sys.exit(cli.main(sys.argv[1:]))
"""


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_while_the_cli_reads_its_settings_is_76_cancelled_for_a_restore(
    archive: Path, tmp_path: Path, signum: int
) -> None:
    """The restore's own handling covers the whole command, from before its settings are read."""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    marker = Path(f"{tmp_path / 'paused'}-early")
    proc = subprocess.Popen(
        [sys.executable, "-c", _LOADING, "restore", str(archive), "--json"],
        env=_env(target, RC_MARKER=str(tmp_path / "paused")),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=BACKEND,
    )
    deadline = time.monotonic() + 60
    while not marker.exists():
        assert proc.poll() is None and time.monotonic() < deadline, proc.communicate()
        time.sleep(0.02)
    proc.send_signal(signum)
    out, err = proc.communicate(timeout=30)
    assert proc.returncode == EXIT_RESTORE_REFUSED, err
    assert b"Traceback" not in err and err.count(b"\n") == 1
    view = json.loads(out)
    assert view["code"] == "cancelled" and view["archive"] == str(archive)


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_the_real_entry_point_signalled_while_it_starts_is_76_without_a_traceback(
    archive: Path, tmp_path: Path, signum: int
) -> None:
    """Python start-up and the imports take a second or two; a signal in them is 76."""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    proc = subprocess.Popen(
        [sys.executable, "-m", "accession.admin.entry", "restore", str(archive), "--json"],
        env=_env(target),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=BACKEND,
    )
    time.sleep(0.4)
    proc.send_signal(signum)
    out, err = proc.communicate(timeout=60)
    assert proc.returncode == EXIT_RESTORE_REFUSED, err
    assert b"Traceback" not in err and json.loads(out)["code"] == "cancelled"
    assert _leftovers(target.data_dir) == []


@pytest.mark.parametrize("json_flag", [True, False])
def test_a_reader_that_went_away_does_not_turn_a_completed_restore_into_a_failure(
    archive: Path, tmp_path: Path, json_flag: bool
) -> None:
    """stdout's reader is gone (SIGPIPE, EPIPE): quiet, and the status is the restore's own (0);
    the journal is the record of what happened."""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    argv = ["restore", str(archive), "--op", "op-pipe", *(["--json"] if json_flag else [])]
    proc = subprocess.Popen(
        [sys.executable, "-m", "accession.admin.entry", *argv],
        env=_env(target),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=BACKEND,
    )
    assert proc.stdout is not None and proc.stderr is not None
    proc.stdout.close()  # the reader has gone before anything is written
    err = proc.stderr.read()
    assert proc.wait(timeout=120) == 0, err
    assert b"Traceback" not in err and b"BrokenPipe" not in err, err
    assert _status(target)["state"] == "completed"


def test_a_restore_killed_at_aside_gets_only_the_journals_way_out_and_no_catalog_is_made(
    archive: Path, tmp_path: Path, paused: list[Paused]
) -> None:
    """The review's reproduction with real processes: a restore by hand (--force) over a
    catalog, killed when the originals are aside and nothing is placed. doctor gives only the
    journal's way out; migrate and restore-snapshot refuse and make no empty catalog; the way
    out (the same restore again) completes."""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    assert _admin(target, "restore", str(archive)).returncode == 0
    argv = ("restore", str(archive), "--force", "--op", "op-hand", "--json")
    run = Paused(target, tmp_path, "aside", *argv)
    paused.append(run)
    run.kill()
    assert not target.database_path.exists()
    (aside,) = [p for p in target.data_dir.iterdir() if p.name.startswith(".restore-previous-")]

    doctor = _admin(target, "doctor", "--json")
    assert doctor.returncode == 1, doctor.stderr
    checks = {c["name"]: c for c in json.loads(doctor.stdout)}
    leftover = checks["restore_leftover"]["message"]
    for banned in ("rm -rf", "mv ", "now sees", "Keep the restored", "migrate"):
        assert banned not in doctor.stdout, banned
    commands = doctor.stdout.split("--entrypoint sh accession -c ")[1:]  # only the copy out
    commands = [c for c in commands if not c.startswith("'ls /backups'")]  # and the listing
    assert commands and all(c.startswith("'mkdir -m 700 /backups/") for c in commands)
    assert all(f" && cp -a /data/{aside.name}/. /backups/" in c for c in commands)
    assert aside.name in leftover and "Do not delete" in leftover
    assert "accession-admin restore" in checks["restore_journal"]["message"]  # said once
    assert checks["restore_journal"]["status"] == "fail"
    for command in (["migrate"], ["restore-snapshot", str(tmp_path / "x.sqlite3")]):
        refused = _admin(target, *command)
        assert refused.returncode == EXIT_RESTORE_REFUSED, refused.stderr
        assert "did not finish" in refused.stderr and "Traceback" not in refused.stderr
    assert not target.database_path.exists()  # nothing made an empty catalog

    again = _admin(target, *argv)
    assert again.returncode == 0, again.stderr
    assert _status(target)["state"] == "completed" and _leftovers(target.data_dir) == []


def test_chained_takeovers_killed_for_real_keep_the_first_catalog_and_leave_no_staging(
    archive: Path, tmp_path: Path, paused: list[Paused]
) -> None:
    """The review's chain with real kills: a rollback killed at aside (A), a forced restore by
    hand killed at aside (B), then the rollback again: it completes, A (the catalog from before
    it all) is kept and reported, and no staging directory or set-aside catalog is left over."""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    assert _admin(target, "restore", str(archive)).returncode == 0
    rollback = ("restore", str(archive), "--force", "--op", "op-rollback", "--json")
    first = Paused(target, tmp_path, "aside", *rollback)
    paused.append(first)
    first.kill()
    (aside,) = [p for p in target.data_dir.iterdir() if p.name.startswith(".restore-previous-")]
    (tmp_path / "second").mkdir()
    second = Paused(
        target, tmp_path / "second", "aside", "restore", str(archive), "--force", "--json"
    )
    paused.append(second)
    second.kill()
    assert len([n for n in _leftovers(target.data_dir) if "-previous-" in n]) == 2

    done = _admin(target, *rollback)
    assert done.returncode == 0, done.stderr
    kept = target.data_dir / aside.name.replace(".restore-previous-", ".restore-kept-")
    view = json.loads(done.stdout)
    assert [k["path"] for k in view["kept_aside"]] == [str(kept)]
    assert view["kept_aside"][0]["holds"] == "full"
    assert _leftovers(target.data_dir) == [kept.name]
    doctor = _admin(target, "doctor", "--json")
    names = [c["name"] for c in json.loads(doctor.stdout) if c["name"].startswith("restore")]
    assert names == ["restore_kept"]


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def test_a_takeover_killed_for_real_between_two_renames_keeps_all_of_the_catalog_when_continued(
    archive: Path, tmp_path: Path, paused: list[Paused]
) -> None:
    """Restore contract 5: a takeover (over a damaged journal) SIGKILLed after it moved the
    database aside and before the images; its own --op again keeps that aside and the one it
    moves the images into: together, every file of the catalog that was in place."""
    target = make_settings(tmp_path / "target")
    target.data_dir.mkdir(parents=True)
    assert _admin(target, "restore", str(archive)).returncode == 0
    data = target.data_dir
    before = sorted(
        [f"db/{n}" for n in _files(data / "db")] + [f"images/{n}" for n in _files(data / "images")]
    )
    (data / "locks" / "restore-journal.json").write_bytes(b"\x00")
    mine = ("restore", str(archive), "--force", "--op", "op-mine", "--json")
    run = Paused(target, tmp_path, "aside:catalog.sqlite3", *mine)
    paused.append(run)
    run.kill()
    assert (data / "images").is_dir()
    done = _admin(target, "restore", str(archive), "--op", "op-mine", "--json")
    assert done.returncode == 0, done.stderr
    kept = [Path(k["path"]) for k in json.loads(done.stdout)["kept_aside"]]
    assert len(kept) == 2
    held = sorted(
        [f"db/{n}" for k in kept for n in _files(k) if n.startswith("catalog.sqlite3")]
        + [f"images/{n}" for k in kept if (k / "images").is_dir() for n in _files(k / "images")]
    )
    assert held == before
    assert _leftovers(data) == sorted(k.name for k in kept)
