# Performance and concurrency

Accession is one process with one SQLite database in WAL mode. Readers never block each other or
the writer, but there is only one writer at a time: a write transaction starts with
`BEGIN IMMEDIATE` and waits up to `busy_timeout` (5 s) for the lock.

## Request threads (`REQUEST_THREADS`)

Synchronous endpoints run on a thread pool. The library default is 40 threads. The M8 benchmark
(8 readers with no think time against 2 writers) showed that with that many threads the readers
take the CPU and the interpreter lock from the thread that holds the write lock, so it holds the
lock longer and a waiting writer sometimes exceeded 5 s (1 to 3 failures per 60 s run).

Accession therefore caps the pool at **`REQUEST_THREADS`, default 16** (4 to 200), set at
start-up. The cap bounds the pool; it did **not** change write latency under that saturating
load (`docs/performance.md`: a write takes about 1 s, p95 about 3 s, with 16 threads as with 40, and the same few
requests per run lose the race, now as a clean `503`). What protects writers is
the busy handling below, not the cap. A household instance never needs more concurrent requests
than 16; extra requests queue briefly instead of competing. Raise it only if requests visibly queue while the host is
idle (`docker stats`), and lower it on a very small host. It applies to every sync request,
including MCP tool calls; it does not limit the background job worker (its own thread) or the
image decode limit (`IMAGE_DECODE_CONCURRENCY`).

## When a write still waits too long

A writer that cannot get the lock within `busy_timeout` answers
`503 STORAGE_UNAVAILABLE` (`details.reason: database_busy`, `Retry-After: 1`). Nothing was stored,
so retrying with the same `Idempotency-Key` is safe (docs/resilience.md). The job worker treats
the same condition as "try again at the next poll": one warning line, no traceback, and a heartbeat
that finds the lock held keeps its lease and beats again.
