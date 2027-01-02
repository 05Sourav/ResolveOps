from collections.abc import Generator
from contextlib import contextmanager

import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.rows import dict_row


def _libpq_url(url: str) -> str:
    """Convert SQLAlchemy psycopg dialect URL back to plain postgresql:// for psycopg."""
    if url.startswith("postgresql+psycopg://"):
        return url.replace("postgresql+psycopg://", "postgresql://", 1)
    return url


@contextmanager
def postgres_checkpointer(database_url: str) -> Generator[PostgresSaver, None, None]:
    """Yield a ready PostgresSaver bound to database_url (tables created if missing)."""
    conn = psycopg.connect(_libpq_url(database_url), autocommit=True, row_factory=dict_row)
    try:
        saver = PostgresSaver(conn)
        saver.setup()
        yield saver
    finally:
        conn.close()
