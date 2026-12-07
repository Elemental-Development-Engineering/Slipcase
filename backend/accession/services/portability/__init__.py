"""Data portability (M8-01…M8-04; plan §13.4, ADR-0007 "Backups", api-contract §15).

* :mod:`.gate` — the maintenance gate (cross-process file locks) and the instance lock;
* :mod:`.export` — the complete JSON / CSV export (``GET /api/v1/export``, ``accession-admin
  export``);
* :mod:`.archive` — the full backup archive: write, verify, list, prune;
* :mod:`.restore` — ``accession-admin restore`` into a stopped or clean instance;
* :mod:`.backups` — the ``BACKUP_CREATE`` job, its schedule and the ``/admin/backups`` views.

This ``__init__`` imports nothing: the mutation pipeline imports :mod:`.gate`, and the other
modules import the pipeline.
"""
