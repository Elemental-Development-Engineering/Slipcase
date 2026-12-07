# ADR-0004: SQLite and FTS5

Status: Accepted, 2026-11-07

## Context

Household scale is 1–10 users, about 10,000 Works and 20,000 Holdings (spec §11). The app must run
in one container with no external services (ADR-0001), survive restarts, and back up consistently.
Search must stay generally under 500 ms on modest hardware. The M0-10 spike confirmed that the
runtime image ships SQLite 3.46.1 with FTS5 on both amd64 and arm64.

## Decision

1. **Location.** SQLite lives at `$DATA_DIR/db/catalog.sqlite3` (D11) on local disk only.
   `accession-admin doctor` warns when `/data` is on NFS, SMB or FUSE.
2. **Connection setup.** Every connection sets `foreign_keys=ON`, `journal_mode=WAL`,
   `busy_timeout=5000` and `synchronous=NORMAL`. SQLAlchemy connect/begin hooks enforce these.
3. **Transactions.** Write transactions use `BEGIN IMMEDIATE`, so a writer takes the lock up front
   instead of failing on upgrade. Transactions are short. No provider or network call happens
   inside a transaction (D11).
4. **Concurrency.** There is one Uvicorn worker and one in-process job runner.
5. **Migrations.**
   - Alembic owns the schema (D12).
   - `/readyz` returns `503 SCHEMA_NOT_READY` unless the DB is at head.
   - With `AUTO_MIGRATE=true` (the default), startup migrates after taking a pre-migration
     snapshot with the SQLite online backup API when the DB is non-empty.
   - Migrations are forward-only. Rollback means restoring a backup.
   - The DB-001…DB-008 sequence is mapped to tables in docs/domain-model.md.
   - Alembic batch mode (table rebuild) is used where SQLite cannot `ALTER` a CHECK or FK.
6. **Search index.**
   - One FTS5 table, `search_index`, holds one document per Work: titles, creators, series,
     release names and identifier normalized values (D10).
   - It is created in DB-001 so M1 search uses it from day one. DB-002 extends the indexed
     columns and rebuilds the index.
   - The service layer maintains the index inside the same write transaction. SQL triggers are
     not used.
   - `accession-admin reindex` rebuilds the index from canonical rows. It is derived data and is
     never backed up as truth.
   - User query text is tokenized and quoted before it reaches FTS5. Raw FTS query syntax is never
     passed through.
7. **Structured filters run in plain SQL.** Examples are type, format, ownership kind, location and
   "owned only in format X". Indexes are listed in docs/domain-model.md.
8. **Value conventions.**
   - Integer `revision` provides optimistic concurrency (D5).
   - Timestamps are UTC (D4).
   - Money is stored as integer minor units plus a currency code (D6).
9. **Pagination.** Offset/limit for lists (D14) is an API concern. The change feed (M6) uses the
   monotonic `audit_events.seq` integer as its opaque cursor.

## Alternatives considered

| Alternative | Why rejected |
|---|---|
| PostgreSQL (separate container) | Second container, heavier backup/restore and operator burden. Unneeded at household scale. |
| Embedded Postgres / DuckDB | DuckDB is OLAP and weak at many small transactional writes. Embedded Postgres is complex to ship. |
| Meilisearch / Elastic | Extra service. FTS5 covers title, creator and identifier search. |
| FTS5 maintained by SQL triggers | Triggers cannot easily compose a cross-table Work document. Service-side updates in the same transaction are explicit and testable. |
| Default deferred `BEGIN` | Read-then-write upgrades produce `SQLITE_BUSY` under concurrency. `IMMEDIATE` also serializes idempotency checks (D17). |
| Down-migrations | Fragile for destructive SQLite changes. A pre-migration snapshot plus restore is safer. |

## Consequences

- Throughput is bounded by a single writer. This is acceptable at household scale, and the
  busy_timeout absorbs short contention.
- Any code path that forgets to update `search_index` makes search drift. Two safeguards cover
  this: an integration test compares the index against a rebuild, and `reindex` repairs it.
- Backups must use the online backup API, never a file copy of a live WAL database (ADR-0007).
- The DB must not be shared between container instances. Single-instance operation is part of the
  contract.

## Tests/evidence that would cause reconsideration

- M8-06 load test: common filtered searches over 10k/20k fixtures exceed 500 ms on the reference
  hardware or an arm64 host, with no index or query fix.
- Measured `SQLITE_BUSY` failures beyond busy_timeout under realistic mixed human, agent and job
  load.
- Any reported corruption traced to a supported deployment, as opposed to `/data` on a network
  filesystem.
- A real requirement for multiple concurrent app instances.
