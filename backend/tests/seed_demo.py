"""``make seed-demo``: load the fictional test catalog into the dev database.

Run from ``backend/`` as ``uv run python -m tests.seed_demo`` after ``accession-admin migrate``.
The data is obviously non-production (fictional titles, check-digit-valid but unassigned
codes, users ``admin_demo``/``editor_demo``). Refuses to touch a database that already has Works.

Since DB-005 (M5) it also loads the fixture's reading/viewing history: two people who read the
same book, a reread, an open READING and a WATCHING session, a want-to-read and a STOPPED
viewing, so the profile switcher, "currently reading" and the Work timeline have data.
"""

from __future__ import annotations

import sys

from sqlalchemy import text

from accession.config import load_settings
from accession.db.engine import create_db_engine
from accession.db.session import Database
from tests.factory import load_catalog_fixture


def main() -> int:
    db = Database(create_db_engine(load_settings().database_path))
    try:
        with db.read() as session:
            existing = session.execute(text("SELECT count(*) FROM works")).scalar_one()
        if existing:
            print(
                f"seed-demo: refusing, the database already has {existing} works", file=sys.stderr
            )
            return 1
        loaded = load_catalog_fixture(db)
        print(
            f"seed-demo: loaded {loaded.counts.get('works', 0)} works and "
            f"{loaded.counts.get('activity_sessions', 0)} activity sessions (fictional demo data)"
        )
        print(
            "seed-demo: the demo users have no password; sign in with your own admin:\n"
            "  cd backend && uv run accession-admin create-admin --username you "
            "--display-name You --password-stdin"
        )
        return 0
    finally:
        db.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
