"""Database access for the Herbarium Workflow API (Neon PostgreSQL).

Use Neon's *pooled* connection string (host contains "-pooler") in DATABASE_URL.
Neon pools with PgBouncer in transaction mode, so server-side prepared
statements must stay off (prepare_threshold=None below).
"""
import os
from contextlib import contextmanager

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_pool = None


def database_configured() -> bool:
    return bool(os.environ.get("DATABASE_URL"))


def _get_pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL is not set")
        _pool = ConnectionPool(
            url,
            min_size=0,          # Neon scales to zero; do not hold idle connections
            max_size=5,
            max_idle=60,
            open=True,
            kwargs={"row_factory": dict_row, "prepare_threshold": None},
        )
    return _pool


@contextmanager
def get_conn():
    """Yield a connection inside a transaction: commit on success, roll back on error."""
    with _get_pool().connection() as conn:
        yield conn


def db_ping() -> bool:
    """True if the database answers a trivial query."""
    try:
        with get_conn() as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False

# db.py — add this at the bottom

def close_pool():
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None   
