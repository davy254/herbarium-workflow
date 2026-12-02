"""Apply the numbered SQL files in ./migrations to the database, once each.

    python migrate.py

Reads DATABASE_URL from the environment (or a local .env file). Safe to run
repeatedly: files that were already applied are skipped. Each file runs in its
own transaction, so a failing file leaves nothing half-applied.
"""
import os
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

import psycopg

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def main() -> int:
    url = os.environ.get("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set. Put it in .env or the environment.")
        return 1

    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not files:
        print("No migration files found.")
        return 0

    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_migrations (
                   filename   text PRIMARY KEY,
                   applied_at timestamptz NOT NULL DEFAULT now()
               )"""
        )
        applied = {r[0] for r in conn.execute("SELECT filename FROM schema_migrations")}

        for f in files:
            if f.name in applied:
                print(f"skip   {f.name}")
                continue
            print(f"apply  {f.name} ...", end=" ", flush=True)
            with conn.transaction():
                conn.execute(f.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", (f.name,))
            print("done")

    print("Database is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
