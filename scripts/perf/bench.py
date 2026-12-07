"""M8-06 load test: benchmark a real uvicorn server on the seeded 10k-Work catalog.

Run from ``backend/`` after ``seed.py`` (``make perf`` does both)::

    cd backend && DATA_DIR=<seeded dir>/data uv run python ../scripts/perf/bench.py \
        --workdir <dir> --json <dir>/result.json --doc ../docs/performance.md

What it measures (each against the targets of spec section 8.4 and 11):

* sequential p50/p95 of FTS title/creator/identifier search, filtered listings, the scan resolve
  route, item detail and the change feed (one client, warmed up);
* job-queue throughput (enqueue N no-op jobs, then drain them with the real ``JobRunner``) on the
  seeded database, with no server running;
* concurrent mixed load: 8 readers and 2 writers (real mutation pipeline) for ``--duration`` s,
  counting errors and ``database is locked``;
* idle memory: RSS of the server process 60 s after startup, with the dataset and with an empty
  database, and (``--image``) the container's memory from ``docker stats``.

Load discipline: before each measured phase it waits (up to ``--max-wait`` s, ``sleep 60`` steps)
for the 1-minute load average to fall to ``--max-load``; the load before and after every phase is
written next to its result, and a phase that ran loaded is flagged.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

PASSWORD = (
    "fixture-password-1234"  # tests/factory.py FIXTURE_PASSWORD (the seed loads that fixture)
)
USER = "admin_demo"
TARGET_MS = 500.0
TARGET_RSS_MB = 300.0
MAX_LOAD_DEFAULT = 4.0

# --------------------------------------------------------------------------- host and load


def load1() -> float:
    return os.getloadavg()[0]


def wait_for_load(max_load: float, max_wait: int, label: str) -> dict[str, Any]:
    """Block until the 1-minute load average is at most ``max_load`` (checks every 60 s)."""
    waited = 0
    while load1() > max_load and waited < max_wait:
        print(f"  [{label}] load {load1():.2f} > {max_load}; waiting 60 s", flush=True)
        time.sleep(60)
        waited += 60
    return {"load_start": round(load1(), 2), "waited_s": waited, "loaded": load1() > max_load}


def host_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "python": platform.python_version(),
        "cpus": os.cpu_count(),
    }
    try:
        if sys.platform == "darwin":
            info["cpu"] = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
            ).strip()
            info["ram_gb"] = round(
                int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True)) / 2**30, 1
            )
            info["os"] = (
                "macOS "
                + subprocess.check_output(["sw_vers", "-productVersion"], text=True).strip()
            )
        else:
            cpuinfo = Path("/proc/cpuinfo").read_text()
            m = re.search(r"model name\s*:\s*(.+)", cpuinfo)
            info["cpu"] = m.group(1) if m else platform.processor()
            mem = re.search(r"MemTotal:\s+(\d+) kB", Path("/proc/meminfo").read_text())
            info["ram_gb"] = round(int(mem.group(1)) / 2**20, 1) if mem else None
            os_release = Path("/etc/os-release")
            if os_release.exists():
                pretty = re.search(r'PRETTY_NAME="?([^"\n]+)', os_release.read_text())
                if pretty:
                    info["os"] = pretty.group(1)
    except Exception as exc:  # noqa: BLE001 - host description is best effort
        info["note"] = f"host probe incomplete: {exc}"
    return info


# --------------------------------------------------------------------------- statistics


def pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return float("nan")
    k = (len(ordered) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def summarize(ms: list[float]) -> dict[str, Any]:
    return {
        "n": len(ms),
        "p50_ms": round(pct(ms, 0.5), 2),
        "p95_ms": round(pct(ms, 0.95), 2),
        "p99_ms": round(pct(ms, 0.99), 2),
        "max_ms": round(max(ms), 2) if ms else None,
        "mean_ms": round(statistics.fmean(ms), 2) if ms else None,
    }


# --------------------------------------------------------------------------- server process


def rss_mb(pid: int) -> float:
    out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True).strip()
    return int(out) / 1024


class Server:
    """``python -m accession`` on a free port, with its output captured in a log file."""

    def __init__(self, data_dir: Path, workdir: Path, name: str) -> None:
        self.data_dir = data_dir
        self.log_path = workdir / f"server-{name}.log"
        with tempfile_port() as port:
            self.port = port
        self.url = f"http://127.0.0.1:{self.port}"
        env = {
            **os.environ,
            "DATA_DIR": str(data_dir),
            "BACKUP_DIR": str(workdir / "backups"),
            "PORT": str(self.port),
            "BASE_URL": self.url,
            "PROVIDERS_ENABLED": "none",  # no outbound network from the benchmark
            "LOG_LEVEL": "warning",
        }
        (workdir / "backups").mkdir(exist_ok=True)
        self.log = self.log_path.open("w")
        self.proc = subprocess.Popen(  # noqa: S603 - fixed argv
            [sys.executable, "-m", "accession"],
            env=env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            cwd=BACKEND,
        )

    def wait_ready(self, timeout: float = 90) -> float:
        started = time.perf_counter()
        while time.perf_counter() - started < timeout:
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited early; see {self.log_path}")
            try:
                if httpx.get(f"{self.url}/readyz", timeout=2).status_code == 200:
                    return time.perf_counter() - started
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise RuntimeError("server did not become ready")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.log.close()

    def log_text(self) -> str:
        return self.log_path.read_text(errors="replace")


class tempfile_port:  # noqa: N801 - tiny context manager
    def __enter__(self) -> int:
        import socket

        self.s = socket.socket()
        self.s.bind(("127.0.0.1", 0))
        return int(self.s.getsockname()[1])

    def __exit__(self, *_: object) -> None:
        self.s.close()


# --------------------------------------------------------------------------- API client


class Api:
    """One signed-in session (cookie + CSRF), as the browser app would hold."""

    def __init__(self, base: str) -> None:
        self.http = httpx.Client(base_url=base, timeout=60, headers={"Origin": base})
        r = self.http.post("/api/v1/auth/login", json={"username": USER, "password": PASSWORD})
        r.raise_for_status()
        self.csrf = self.http.get("/api/v1/auth/me").json()["csrf_token"]

    def get(self, url: str, **params: Any) -> httpx.Response:
        return self.http.get(url, params=params or None)

    def post(self, url: str, body: Any) -> httpx.Response:
        return self.http.post(
            url,
            json=body,
            headers={"X-CSRF-Token": self.csrf, "Idempotency-Key": str(uuid.uuid4())},
        )

    def patch(self, url: str, body: Any, revision: int) -> httpx.Response:
        return self.http.patch(
            url,
            json=body,
            headers={
                "X-CSRF-Token": self.csrf,
                "Idempotency-Key": str(uuid.uuid4()),
                "If-Match": f'"{revision}"',
            },
        )


# --------------------------------------------------------------------------- samples from the DB


def sample_data(db_path: Path, rng: random.Random) -> dict[str, Any]:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        one = lambda sql: con.execute(sql).fetchall()  # noqa: E731
        works = one("SELECT id, title, type FROM works ORDER BY random() LIMIT 400")
        creators = [r[0] for r in one("SELECT name FROM work_creators ORDER BY random() LIMIT 300")]
        codes = [
            r[0]
            for r in one(
                "SELECT normalized_value FROM identifiers WHERE release_id IS NOT NULL ORDER BY random() LIMIT 300"
            )
        ]
        holdings = [r[0] for r in one("SELECT id FROM holdings ORDER BY random() LIMIT 200")]
        releases = [r[0] for r in one("SELECT id FROM releases ORDER BY random() LIMIT 200")]
        locations = [
            r[0]
            for r in one("SELECT DISTINCT location_id FROM holdings WHERE location_id IS NOT NULL")
        ]
        people = [r[0] for r in one("SELECT id FROM people")]
        counts = {
            t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in (
                "works",
                "releases",
                "holdings",
                "identifiers",
                "activity_sessions",
                "audit_events",
            )
        }
        return {
            "works": works,
            "creators": creators,
            "codes": codes,
            "holdings": holdings,
            "releases": releases,
            "locations": locations,
            "people": people,
            "counts": counts,
        }
    finally:
        con.close()


def isbn13(rng: random.Random) -> str:
    """A valid ISBN-13 under the 979 prefix, which the seed never uses (978): so it is unknown to the
    catalog (the 'unknown code' scan) and a bench write never collides with a seeded barcode."""
    body = "979" +"".join(str(rng.randrange(10)) for _ in range(9))
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(body))
    return body + str((10 - total % 10) % 10)


# --------------------------------------------------------------------------- sequential metrics


def build_ops(
    s: dict[str, Any], rng: random.Random
) -> dict[str, dict[str, Callable[[Api], httpx.Response]]]:
    """Groups of named operations; each callable draws fresh sample values, so caches do not flatter it."""

    def title_words() -> str:
        return " ".join(rng.choice(s["works"])[1].split()[:2])

    def a_work() -> str:
        return rng.choice(s["works"])[0]

    return {
        "search": {
            "title (2-word FTS)": lambda a: a.get("/api/v1/search", q=title_words()),
            "title (1 common word)": lambda a: a.get(
                "/api/v1/search",
                q=rng.choice(["river", "silent", "golden", "harbor", "winter", "tower"]),
            ),
            "title, filtered (BOOK, owned)": lambda a: a.get(
                "/api/v1/search", q=title_words(), type="BOOK", owned="true"
            ),
            "creator (filter)": lambda a: a.get(
                "/api/v1/search", creator=rng.choice(s["creators"])
            ),
            "creator (as text)": lambda a: a.get("/api/v1/search", q=rng.choice(s["creators"])),
            "identifier (q)": lambda a: a.get("/api/v1/search", q=rng.choice(s["codes"])),
            "identifier (param)": lambda a: a.get(
                "/api/v1/search", identifier=rng.choice(s["codes"])
            ),
        },
        "listing": {
            "all works, page 1": lambda a: a.get("/api/v1/search"),
            "all works, deep page (offset 9000)": lambda a: a.get("/api/v1/search", offset=9000),
            "type=BOOK": lambda a: a.get("/api/v1/search", type="BOOK"),
            "type=FILM sort=-year": lambda a: a.get("/api/v1/search", type="FILM", sort="-year"),
            "format=DVD": lambda a: a.get("/api/v1/search", format="DVD"),
            "format=BLU_RAY,UHD_4K_BLURAY, owned": lambda a: a.get(
                "/api/v1/search", format="BLU_RAY,UHD_4K_BLURAY", owned="true"
            ),
            "location": lambda a: a.get("/api/v1/search", location_id=rng.choice(s["locations"])),
            "format + location": lambda a: a.get(
                "/api/v1/search", format="DVD", location_id=rng.choice(s["locations"])
            ),
            "owned=true": lambda a: a.get("/api/v1/search", owned="true"),
            "owned=false": lambda a: a.get("/api/v1/search", owned="false"),
            "ownership_kind=OWNED_FILE": lambda a: a.get(
                "/api/v1/search", ownership_kind="OWNED_FILE"
            ),
            "only on DVD (owned_formats_only)": lambda a: a.get(
                "/api/v1/search", type="FILM", owned_formats_only="DVD"
            ),
            "missing=identifiers": lambda a: a.get("/api/v1/search", missing="identifiers"),
            "missing=formats": lambda a: a.get("/api/v1/search", missing="formats"),
            "metadata_state=NEEDS_VERIFICATION": lambda a: a.get(
                "/api/v1/search", metadata_state="NEEDS_VERIFICATION"
            ),
            "reading state (person READING)": lambda a: a.get(
                "/api/v1/search", activity_person_id=s["people"][0], activity_state="READING"
            ),
            "reading state (person COMPLETED)": lambda a: a.get(
                "/api/v1/search", activity_person_id=s["people"][1], activity_state="COMPLETED"
            ),
            "year range + sort": lambda a: a.get(
                "/api/v1/search", year_from=1990, year_to=2000, sort="year"
            ),
            "GET /works (type, title sort)": lambda a: a.get(
                "/api/v1/works", type="BOOK", sort="title"
            ),
        },
        "scan": {
            "resolve: owned code": lambda a: a.post(
                "/api/v1/intake/resolve", {"raw_code": rng.choice(s["codes"])}
            ),
            "resolve: unknown code": lambda a: a.post(
                "/api/v1/intake/resolve", {"raw_code": isbn13(rng)}
            ),
            "identifier lookup": lambda a: a.get(
                "/api/v1/identifiers/lookup", value=rng.choice(s["codes"])
            ),
        },
        "detail": {
            "work": lambda a: a.get(f"/api/v1/works/{a_work()}"),
            "work's releases": lambda a: a.get(f"/api/v1/works/{a_work()}/releases"),
            "release": lambda a: a.get(f"/api/v1/releases/{rng.choice(s['releases'])}"),
            "release's holdings": lambda a: a.get(
                f"/api/v1/releases/{rng.choice(s['releases'])}/holdings"
            ),
            "holding": lambda a: a.get(f"/api/v1/holdings/{rng.choice(s['holdings'])}"),
        },
        "changes": {
            "feed, first page": lambda a: a.get("/api/v1/changes", limit=50),
            "feed, one work": lambda a: a.get("/api/v1/changes", work_id=a_work()),
            "feed, holding events only": lambda a: a.get(
                "/api/v1/changes", entity_type="holding", limit=50
            ),
            "feed, rare type (person)": lambda a: a.get(
                "/api/v1/changes", entity_type="person", limit=50
            ),
        },
    }


def run_sequential(
    api: Api, ops: dict[str, dict[str, Callable[[Api], httpx.Response]]], n: int
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for group, items in ops.items():
        for name, fn in items.items():
            bad = 0
            for _ in range(10):  # warm-up (statement cache, page cache)
                fn(api)
            times: list[float] = []
            for _ in range(n):
                t0 = time.perf_counter()
                r = fn(api)
                times.append((time.perf_counter() - t0) * 1000)
                bad += r.status_code >= 400
            res = summarize(times)
            res |= {"group": group, "errors": bad, "target_ms": TARGET_MS}
            res["status"] = "PASS" if res["p95_ms"] <= TARGET_MS and not bad else "MISS"
            out[f"{group}: {name}"] = res
            print(
                f"  {group}: {name:<44} p50 {res['p50_ms']:>8.1f}  p95 {res['p95_ms']:>8.1f} ms  {res['status']}",
                flush=True,
            )
    return out


def run_sequential_writes(api: Api, n: int) -> dict[str, dict[str, Any]]:
    """Unloaded latency of the two write shapes the UI uses most (scan commit, edit)."""
    rng = random.SystemRandom()  # never collides with an earlier run's barcodes
    create: list[float] = []
    edit: list[float] = []
    bad = 0
    for i in range(n + 5):
        body = {
            "work": {
                "mode": "new",
                "type": "BOOK",
                "title": f"Bench seq {uuid.uuid4().hex[:10]}",
                "original_year": 2001,
            },
            "release": {
                "mode": "new",
                "display_name": "Paperback",
                "release_year": 2002,
                "identifiers": [{"scheme": "ISBN_13", "value": isbn13(rng)}],
            },
            "holding": {"ownership_kind": "PHYSICAL", "condition": "GOOD"},
        }
        t0 = time.perf_counter()
        r = api.post("/api/v1/catalog-entries", body)
        c_ms = (time.perf_counter() - t0) * 1000
        bad += r.status_code >= 300
        if r.status_code >= 300:
            continue
        holding = r.json()["holding"]
        t0 = time.perf_counter()
        r2 = api.patch(
            f"/api/v1/holdings/{holding['id']}", {"notes": "bench"}, int(holding.get("revision", 1))
        )
        e_ms = (time.perf_counter() - t0) * 1000
        bad += r2.status_code >= 300
        if i >= 5:
            create.append(c_ms)
            edit.append(e_ms)
    out: dict[str, dict[str, Any]] = {}
    for name, ms in (("create Work+Release+Holding (commit)", create), ("edit a Holding", edit)):
        res = summarize(ms) | {"group": "write", "errors": bad, "target_ms": TARGET_MS}
        res["status"] = "PASS" if res["p95_ms"] <= TARGET_MS and not bad else "MISS"
        out[f"write: {name}"] = res
        print(
            f"  write: {name:<44} p50 {res['p50_ms']:>8.1f}  p95 {res['p95_ms']:>8.1f} ms  {res['status']}",
            flush=True,
        )
    return out


# --------------------------------------------------------------------------- job queue


def bench_jobs(data_dir: Path, n: int) -> dict[str, Any]:
    """Enqueue ``n`` no-op jobs (one transaction each, then one batch) and drain them in-process."""
    os.environ["DATA_DIR"] = str(data_dir)
    from sqlalchemy import select, text

    from accession.config import load_settings
    from accession.db.engine import create_db_engine
    from accession.db.models import User
    from accession.db.session import Database
    from accession.jobs import queue
    from accession.jobs.handlers import JobRegistry, JobServices
    from accession.jobs.model import JobType
    from accession.jobs.worker import JobRunner
    from accession.security.actor import Actor

    class NoopHandler:
        job_type = JobType.EXPORT_CREATE.value
        lease_seconds = 60
        reclaim_on_expiry = True
        required_scopes: tuple[str, ...] = ()

        def run(self, ctx: Any) -> dict[str, Any]:
            return {"ok": True}

    settings = load_settings()
    db = Database(create_db_engine(settings.database_path))
    try:
        with db.read() as session:
            user = session.execute(select(User).where(User.username == USER)).scalar_one()
            actor = Actor.for_user(
                user_id=user.id,
                username=user.username,
                role=user.role,
                can_review=False,
                person_access={},
                auth_method="internal",
            )
        registry = JobRegistry()
        registry.register(NoopHandler())
        runner = JobRunner(JobServices(db=db, settings=settings), registry)

        t0 = time.perf_counter()
        per_job: list[float] = []
        for i in range(n):
            t = time.perf_counter()
            with db.write() as session:
                queue.enqueue(
                    session, job_type=JobType.EXPORT_CREATE, payload={"bench": i}, actor=actor
                )
            per_job.append((time.perf_counter() - t) * 1000)
        enqueue_single_s = time.perf_counter() - t0

        t0 = time.perf_counter()
        with db.write() as session:
            for i in range(n):
                queue.enqueue(
                    session, job_type=JobType.EXPORT_CREATE, payload={"bench": n + i}, actor=actor
                )
        enqueue_batch_s = time.perf_counter() - t0

        claim: list[float] = []
        t0 = time.perf_counter()
        done = 0
        while True:
            t = time.perf_counter()
            record = runner.run_once()
            if record is None:
                break
            claim.append((time.perf_counter() - t) * 1000)
            done += record.state.value == "SUCCEEDED"
        drain_s = time.perf_counter() - t0
        with db.write() as session:  # leave the dataset as it was
            session.execute(text("DELETE FROM jobs WHERE type = 'EXPORT_CREATE'"))
        return {
            "jobs": 2 * n,
            "succeeded": done,
            "enqueue_single_per_s": round(n / enqueue_single_s, 1),
            "enqueue_single_p95_ms": round(pct(per_job, 0.95), 2),
            "enqueue_batch_per_s": round(n / enqueue_batch_s, 1),
            "drain_per_s": round(done / drain_s, 1),
            "drain_total_s": round(drain_s, 2),
            "claim_run_complete_p50_ms": round(pct(claim, 0.5), 2),
            "claim_run_complete_p95_ms": round(pct(claim, 0.95), 2),
        }
    finally:
        db.dispose()


# --------------------------------------------------------------------------- concurrency


def run_mixed(
    base: str,
    ops: dict[str, dict[str, Callable[[Api], httpx.Response]]],
    readers: int,
    writers: int,
    seconds: float,
    seed: int,
    s: dict[str, Any],
    think_s: float = 0.0,
) -> dict[str, Any]:
    stop = time.perf_counter() + seconds
    lock = threading.Lock()
    read_ms: list[float] = []
    write_ms: list[float] = []
    errors: dict[str, int] = {}
    locked = 0
    samples: list[str] = []

    def note(status: int, body: str) -> None:
        nonlocal locked
        if status >= 400 or "locked" in body.lower() or "database is busy" in body.lower():
            with lock:
                key = str(status)
                errors[key] = errors.get(key, 0) + 1
                if "locked" in body.lower() or "busy" in body.lower():
                    locked += 1
                if len(samples) < 5:
                    samples.append(f"{status}: {body[:200]}")

    def reader(idx: int) -> None:
        rng = random.Random(seed + idx)
        api = Api(base)
        local = build_ops(s, rng)
        fns = [
            fn
            for group in ("search", "listing", "scan", "detail", "changes")
            for fn in local[group].values()
        ]
        while time.perf_counter() < stop:
            fn = rng.choice(fns)
            t0 = time.perf_counter()
            try:
                r = fn(api)
                ms = (time.perf_counter() - t0) * 1000
                note(r.status_code, r.text if r.status_code >= 400 else "")
            except httpx.HTTPError as exc:
                ms = (time.perf_counter() - t0) * 1000
                note(599, repr(exc))
            with lock:
                read_ms.append(ms)
            if think_s:
                time.sleep(rng.uniform(0.5, 1.5) * think_s)

    def writer(idx: int) -> None:
        rng = random.SystemRandom()
        api = Api(base)
        while time.perf_counter() < stop:
            body = {
                "work": {
                    "mode": "new",
                    "type": "BOOK",
                    "title": f"Bench {idx} {uuid.uuid4().hex[:10]}",
                    "original_year": 2001,
                },
                "release": {
                    "mode": "new",
                    "display_name": "Paperback",
                    "release_year": 2002,
                    "identifiers": [{"scheme": "ISBN_13", "value": isbn13(rng)}],
                },
                "holding": {"ownership_kind": "PHYSICAL", "condition": "GOOD"},
            }
            t0 = time.perf_counter()
            try:
                r = api.post("/api/v1/catalog-entries", body)
                ms = (time.perf_counter() - t0) * 1000
                note(r.status_code, r.text if r.status_code >= 400 else "")
                with lock:
                    write_ms.append(ms)
                if r.status_code < 300:
                    holding = r.json()["holding"]
                    t0 = time.perf_counter()
                    r2 = api.patch(
                        f"/api/v1/holdings/{holding['id']}",
                        {"notes": "bench"},
                        int(holding.get("revision", 1)),
                    )
                    note(r2.status_code, r2.text if r2.status_code >= 400 else "")
                    with lock:
                        write_ms.append((time.perf_counter() - t0) * 1000)
            except httpx.HTTPError as exc:
                note(599, repr(exc))
            time.sleep(0.05)

    threads = [threading.Thread(target=reader, args=(i,)) for i in range(readers)] + [
        threading.Thread(target=writer, args=(i,)) for i in range(writers)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return {
        "readers": readers,
        "writers": writers,
        "seconds": seconds,
        "think_s": think_s,
        "reads": summarize(read_ms) | {"per_s": round(len(read_ms) / seconds, 1)},
        "writes": summarize(write_ms) | {"per_s": round(len(write_ms) / seconds, 1)},
        "errors_by_status": errors,
        "error_count": sum(errors.values()),
        "database_locked_count": locked,
        "error_samples": samples,
    }


# --------------------------------------------------------------------------- memory


def idle_memory(server: Server, seconds: int) -> dict[str, Any]:
    ready = server.wait_ready()
    pid = server.proc.pid
    start_rss = rss_mb(pid)
    print(f"  ready in {ready:.1f}s, RSS {start_rss:.0f} MB; idle {seconds}s ...", flush=True)
    samples = []
    for i in range(seconds):
        time.sleep(1)
        if i % 10 == 9:
            samples.append(rss_mb(pid))
    return {
        "startup_s": round(ready, 2),
        "rss_at_ready_mb": round(start_rss, 1),
        "rss_idle_mb": round(rss_mb(pid), 1),
        "rss_idle_max_mb": round(max(samples or [start_rss]), 1),
        "idle_seconds": seconds,
    }


def container_memory(image: str, data_dir: Path, seconds: int, workdir: Path) -> dict[str, Any]:
    """Idle memory of the production image (``docker stats``); no network is attached."""
    name = f"accession-perf-{os.getpid()}"
    shutil.rmtree(workdir / "cdata", ignore_errors=True)
    shutil.copytree(data_dir, workdir / "cdata", symlinks=True)
    (workdir / "cbackups").mkdir(exist_ok=True)
    uid = os.getuid()
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                name,
                "--network",
                "none",
                "--user",
                f"{uid}:{os.getgid()}",
                "-v",
                f"{workdir / 'cdata'}:/data",
                "-v",
                f"{workdir / 'cbackups'}:/backups",
                "-e",
                "DATA_DIR=/data",
                "-e",
                "BACKUP_DIR=/backups",
                "-e",
                "PROVIDERS_ENABLED=none",
                image,
            ],
            check=True,
            capture_output=True,
        )
        started = time.perf_counter()
        while time.perf_counter() - started < 90:
            health = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "python",
                    "-c",
                    "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/readyz').status==200 else 1)",
                ],
                capture_output=True,
            )
            if health.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError(
                "container did not become ready: "
                + subprocess.run(["docker", "logs", name], capture_output=True, text=True).stdout[
                    -500:
                ]
            )
        time.sleep(seconds)
        stats = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.CPUPerc}}", name],
            text=True,
        ).strip()
        arch = subprocess.check_output(
            ["docker", "image", "inspect", "-f", "{{.Architecture}}", image], text=True
        ).strip()
        return {
            "image": image,
            "image_arch": arch,
            "docker_stats": stats,
            "idle_seconds": seconds,
            "mem_usage": stats.split("|")[0],
        }
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


# --------------------------------------------------------------------------- report

FINDINGS_PATH = Path(__file__).with_name("findings.txt")


def render_doc(res: dict[str, Any]) -> str:
    h, m = res["host"], res["memory"]
    d = res["dataset"]
    lines = [
        "# Performance (M8-06)",
        "",
        "<!-- Generated by `make perf` (scripts/perf/bench.py). Do not edit by hand; the commentary",
        "     under Findings lives in scripts/perf/findings.txt. -->",
        "",
        "Targets are spec section 8.4 and 11: common indexed searches within about 500 ms at household scale",
        "(10,000 Works / 20,000 Holdings), and idle memory under about 300 MB. They are targets measured here,",
        "not guarantees; see Reference hardware below for what is still to run on `garage-agent`.",
        "",
        f"Run: {res['started']} (bench {res['bench_seconds']} s).",
        "",
        "## Machine",
        "",
        f"- CPU: {h.get('cpu')} ({h['arch']}, {h['cpus']} logical cores)",
        f"- RAM: {h.get('ram_gb')} GB",
        f"- OS: {h['os']}; Python {h['python']}",
        "- Server: `python -m accession` (one uvicorn worker, SQLite WAL), run natively on the host unless noted",
        f"- Load average (1 min) at the start of each phase: {', '.join(f'{k} {v["load_start"]}' for k, v in res['phases'].items())}",
        f"- Load average (1 min) at the end of each phase: {', '.join(f'{k} {v["load_end"]}' for k, v in res['phases'].items())} "
        "(the end figures of the sequential and mixed phases include the benchmark's own traffic)",
        f"- Load gate: wait for a 1-minute load of at most {res['max_load']} before each phase; "
        + (
            "**a phase started above the gate; its numbers are pessimistic**"
            if any(v["load_start"] > res["max_load"] for v in res["phases"].values())
            else "every phase started at or below the gate"
        ),
        "",
        "## Dataset",
        "",
        f"{d['works']:,} Works, {d['releases']:,} Releases, {d['holdings']:,} Holdings, {d['identifiers']:,} identifiers, "
        f"{d['activity_sessions']:,} activity sessions (3 people), {d['audit_events']:,} audit events; FTS index of every Work. "
        "Generated by `scripts/perf/seed.py` (seed "
        + str(res["seed"])
        + "): 45 % books, 42 % films, 13 % TV series; paperback/hardcover/DVD/Blu-ray/4K "
        "formats; ~10 % of Releases without a barcode; 18 % of Works with a second edition; 95 % of Releases owned, "
        "some in several copies; physical copies on three shelves plus NAS files and a storefront.",
        "",
        "## Request latency (one client, sequential)",
        "",
        f"{res['requests_per_metric']} requests per row after a warm-up, a fresh random sample value each time. "
        "Target: p95 at most 500 ms.",
        "",
        "| Metric | p50 ms | p95 ms | max ms | Target | Result |",
        "|---|---:|---:|---:|---|---|",
    ]
    for name, r in res["sequential"].items():
        lines.append(
            f"| {name} | {r['p50_ms']} | {r['p95_ms']} | {r['max_ms']} | p95 <= {int(r['target_ms'])} ms | {r['status']} |"
        )
    j = res["jobs"]
    base = res.get("readers_only")

    def mixed_table(c: dict[str, Any]) -> list[str]:
        return [
            "| Measure | Result |",
            "|---|---:|",
            f"| Reads | {c['reads']['n']:,} ({c['reads']['per_s']}/s); p50 {c['reads']['p50_ms']} ms, p95 {c['reads']['p95_ms']} ms, p99 {c['reads']['p99_ms']} ms, max {c['reads']['max_ms']} ms |",
            f"| Writes | {c['writes']['n']:,} ({c['writes']['per_s']}/s); p50 {c['writes']['p50_ms']} ms, p95 {c['writes']['p95_ms']} ms, p99 {c['writes']['p99_ms']} ms, max {c['writes']['max_ms']} ms |",
            f"| Errors (HTTP status >= 400 or a transport failure) | {c['error_count']} {c['errors_by_status'] or ''} |",
            f"| `database is locked` responses | {c['database_locked_count']} (target 0) |",
            f"| Read p95 within 500 ms | {'PASS' if c['reads']['p95_ms'] <= TARGET_MS else 'MISS'} |",
            f"| Write p95 within 500 ms | {'PASS' if c['writes']['p95_ms'] <= TARGET_MS else 'MISS'} |",
            "",
        ]

    c, st = res["concurrency"], res["stress"]
    lines += [
        "",
        "## Job queue",
        "",
        f"{j['jobs']:,} no-op jobs through the real queue and runner, in-process on the seeded database (no server running).",
        "",
        "| Measure | Result |",
        "|---|---:|",
        f"| Enqueue, one transaction per job | {j['enqueue_single_per_s']} jobs/s (p95 {j['enqueue_single_p95_ms']} ms) |",
        f"| Enqueue, one transaction for all | {j['enqueue_batch_per_s']} jobs/s |",
        f"| Drain (claim, run, complete) | {j['drain_per_s']} jobs/s ({j['succeeded']:,} jobs in {j['drain_total_s']} s) |",
        f"| Claim-run-complete per job | p50 {j['claim_run_complete_p50_ms']} ms, p95 {j['claim_run_complete_p95_ms']} ms |",
        "",
        "## Concurrent readers and writers",
        "",
        f"{c['readers']} reader threads (a random mix of the read operations above) and {c['writers']} writer threads "
        "(create a Work, Release and Holding through `POST /catalog-entries`, then patch the Holding), each thread with its own "
        "signed-in session, against the same server process.",
        "",
        f"**Household pace** ({c['seconds']:.0f} s; each reader pauses about {int(c['think_s'] * 1000)} ms between requests, each writer 50 ms): the realistic case.",
        "",
        *mixed_table(c),
        f"**Saturation stress** ({st['seconds']:.0f} s; readers send the next request the moment the last one returns, so one core is the limit): "
        "a deliberately unrealistic upper bound on contention.",
        "",
        *mixed_table(st),
        f"`database is locked` in the server log across all phases: {res['locked_in_log']}.",
        "",
    ]
    if base:
        lines += [
            f"Saturation baseline without writers (same {base['readers']} readers, {base['seconds']:.0f} s): reads p50 {base['reads']['p50_ms']} ms, p95 {base['reads']['p95_ms']} ms, {base['reads']['per_s']}/s.",
            "",
        ]
    lines += [
        "## Idle memory",
        "",
        f"RSS of the server process (`ps -o rss`) after startup plus {m['with_data']['idle_seconds']} s without requests. Target: under about {int(TARGET_RSS_MB)} MB.",
        "",
        "| Case | RSS at ready | RSS after idle | Startup | Target | Result |",
        "|---|---:|---:|---:|---|---|",
    ]
    for label, key in (("With the 10k dataset", "with_data"), ("Empty database", "empty")):
        if key not in m:
            continue
        x = m[key]
        lines.append(
            f"| {label} | {x['rss_at_ready_mb']} MB | {x['rss_idle_mb']} MB | {x['startup_s']} s | < {int(TARGET_RSS_MB)} MB | {'PASS' if x['rss_idle_mb'] < TARGET_RSS_MB else 'MISS'} |"
        )
    lines += [
        "",
        f"RSS after all the load above (peak working set of the same process): {m['after_load_rss_mb']} MB.",
        "",
    ]
    ct = m.get("container")
    if ct:
        lines += [
            f"Container (`{ct['image']}`, {ct['image_arch']}, `--network none`, {ct['idle_seconds']} s idle, data copied in): `docker stats` MemUsage / CPU = `{ct['docker_stats']}`. "
            "`docker stats` reports cgroup memory (it includes page cache), so it reads higher than RSS.",
            "",
        ]
    elif m.get("container_note"):
        lines += [f"Container: {m['container_note']}", ""]
    lines += [
        "## Methodology",
        "",
        "- `make perf` seeds a throwaway `DATA_DIR` (`scripts/perf/seed.py`), starts the real server (`python -m accession`, the same "
        "entry point as the image) on a free loopback port, and runs `scripts/perf/bench.py` against it. Nothing touches real data.",
        "- Requests go through the full stack: auth (session cookie, CSRF, Origin), body-limit and host middleware, routing, SQLAlchemy and SQLite.",
        "- Latency is wall-clock time in the client from send to full response body, over loopback; it includes JSON encode/decode in the server and client.",
        "- Providers are off (`PROVIDERS_ENABLED=none`), so `resolve` is local-only; with a provider on, an unknown code adds that provider's round trip.",
        "- The job-queue phase runs before the server starts, so the server's own worker cannot claim the no-op jobs; they are deleted afterwards.",
        "- Percentiles use linear interpolation. Run-to-run noise on a laptop is roughly 10-20 % for the small numbers.",
        f"- Load discipline: each phase waits for a 1-minute load average of at most {res['max_load']} (up to {res['max_wait']} s) and records the load before and after.",
        "",
        "## Reference hardware",
        "",
        "The reference host `garage-agent` (amd64 Ubuntu mini-PC) has not been measured yet; the steps are item V-17 in `docs/verification-pending.md`. "
        "The numbers above are from the arm64 host in the Machine section.",
        "",
    ]
    if FINDINGS_PATH.exists():
        lines += ["## Findings", "", FINDINGS_PATH.read_text().strip(), ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- main


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--workdir", type=Path, help="scratch dir for logs; the seeded DATA_DIR is $DATA_DIR"
    )
    ap.add_argument("--json", type=Path, required=True)
    ap.add_argument(
        "--render-only",
        action="store_true",
        help="do not run anything: re-render --doc from an existing --json",
    )
    ap.add_argument("--doc", type=Path, help="write the Markdown report here (docs/performance.md)")
    ap.add_argument("--requests", type=int, default=150, help="requests per sequential metric")
    ap.add_argument("--duration", type=float, default=60, help="seconds of mixed load")
    ap.add_argument(
        "--think",
        type=float,
        default=0.1,
        help="mean pause between a household reader's requests (s)",
    )
    ap.add_argument("--readers", type=int, default=8)
    ap.add_argument("--writers", type=int, default=2)
    ap.add_argument("--idle", type=int, default=60, help="idle seconds before reading RSS")
    ap.add_argument("--jobs", type=int, default=1000, help="jobs per enqueue pass")
    ap.add_argument("--seed", type=int, default=20261107)
    ap.add_argument("--max-load", type=float, default=MAX_LOAD_DEFAULT)
    ap.add_argument("--max-wait", type=int, default=1200)
    ap.add_argument(
        "--image", help="also measure idle memory of this container image with docker stats"
    )
    ap.add_argument("--skip-empty", action="store_true")
    args = ap.parse_args()
    if args.render_only:
        args.doc.write_text(render_doc(json.loads(args.json.read_text())))
        return 0
    if args.workdir is None:
        ap.error("--workdir is required")

    data_root = Path(os.environ["DATA_DIR"])
    args.workdir.mkdir(parents=True, exist_ok=True)
    db_path = data_root / "db" / "catalog.sqlite3"
    rng = random.Random(args.seed)
    sample = sample_data(db_path, rng)
    ops = build_ops(sample, rng)
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    t_begin = time.perf_counter()
    phases: dict[str, dict[str, Any]] = {}

    def phase(name: str) -> None:
        print(f"== {name}", flush=True)
        phases[name] = wait_for_load(args.max_load, args.max_wait, name)

    def end(name: str) -> None:
        phases[name]["load_end"] = round(load1(), 2)

    phase("jobs")
    jobs = bench_jobs(data_root, args.jobs)
    end("jobs")
    print(f"  {jobs}", flush=True)

    server = Server(data_root, args.workdir, "data")
    memory: dict[str, Any] = {}
    try:
        phase("idle memory (data)")
        memory["with_data"] = idle_memory(server, args.idle)
        end("idle memory (data)")
        phase("sequential")
        api = Api(server.url)
        sequential = run_sequential(api, ops, args.requests)
        sequential |= run_sequential_writes(api, min(args.requests, 60))
        end("sequential")
        phase("mixed")
        paced = run_mixed(
            server.url,
            ops,
            args.readers,
            args.writers,
            args.duration,
            args.seed + 7,
            sample,
            think_s=args.think,
        )
        print(
            f"  paced: reads {paced['reads']} writes {paced['writes']} errors {paced['errors_by_status']} locked {paced['database_locked_count']}",
            flush=True,
        )
        readers_only = run_mixed(
            server.url, ops, args.readers, 0, min(20.0, args.duration), args.seed, sample
        )
        print(f"  stress, readers only: {readers_only['reads']}", flush=True)
        stress = run_mixed(
            server.url, ops, args.readers, args.writers, args.duration, args.seed + 9, sample
        )
        end("mixed")
        print(
            f"  stress: reads {stress['reads']} writes {stress['writes']} errors {stress['errors_by_status']} locked {stress['database_locked_count']}",
            flush=True,
        )
        memory["after_load_rss_mb"] = round(rss_mb(server.proc.pid), 1)
    finally:
        server.stop()
    log = server.log_text()
    locked_in_log = len(re.findall(r"database is locked", log, flags=re.I))

    if not args.skip_empty:
        phase("idle memory (empty)")
        empty_root = args.workdir / "empty"
        shutil.rmtree(empty_root, ignore_errors=True)
        (empty_root / "data").mkdir(parents=True)
        env_before = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = str(empty_root / "data")
        subprocess.run(
            [str(Path(sys.executable).parent / "accession-admin"), "migrate"],
            check=True,
            cwd=BACKEND,
            env=os.environ.copy(),
            capture_output=True,
        )
        empty_server = Server(empty_root / "data", args.workdir, "empty")
        try:
            memory["empty"] = idle_memory(empty_server, args.idle)
        finally:
            empty_server.stop()
            if env_before is not None:
                os.environ["DATA_DIR"] = env_before
        end("idle memory (empty)")
    if args.image:
        phase("container")
        try:
            memory["container"] = container_memory(args.image, data_root, args.idle, args.workdir)
        except Exception as exc:  # noqa: BLE001 - report, do not fail the run
            memory["container_note"] = f"not measured ({exc})"
        end("container")
    elif "container" not in memory:
        memory["container_note"] = (
            "not measured in this run (pass `--image`; `make perf` does when `make build` produced one)"
        )

    result = {
        "started": started,
        "bench_seconds": round(time.perf_counter() - t_begin),
        "seed": args.seed,
        "host": host_info(),
        "dataset": sample["counts"],
        "max_load": args.max_load,
        "max_wait": args.max_wait,
        "phases": phases,
        "requests_per_metric": args.requests,
        "sequential": sequential,
        "jobs": jobs,
        "concurrency": paced,
        "stress": stress,
        "readers_only": readers_only,
        "locked_in_log": locked_in_log,
        "memory": memory,
    }
    args.json.write_text(json.dumps(result, indent=2))
    if args.doc:
        args.doc.write_text(render_doc(result))
    misses = [k for k, v in sequential.items() if v["status"] != "PASS"]
    print(
        f"done: {len(sequential) - len(misses)}/{len(sequential)} request metrics within {int(TARGET_MS)} ms p95; json {args.json}"
    )
    for k in misses:
        print(f"  MISS {k}: p95 {sequential[k]['p95_ms']} ms errors {sequential[k]['errors']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
