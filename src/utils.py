import os
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

from openai import OpenAI

from src.schema import initialize_schema, load_sample_data

DATABASE_URL = os.getenv("DATABASE_URL", "mydatabase.db")


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    """Get a database connection."""
    conn = sqlite3.connect(f"{Path(DATABASE_URL).resolve().as_uri()}?mode=rw", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        yield conn
    finally:
        conn.close()


def init_db(conn: sqlite3.Connection | None = None) -> None:
    """Initialize missing tables from the schema without changing existing data."""
    with (
        nullcontext(conn)
        if conn is not None
        else closing(sqlite3.connect(DATABASE_URL)) as db
    ):
        initialize_schema(db)


def init_missing_db() -> None:
    """Create and seed a database only if its path does not already exist."""
    database = Path(DATABASE_URL)
    if database.exists():
        return

    fd, temp_name = tempfile.mkstemp(prefix=f".{database.name}.", dir=database.parent)
    os.close(fd)
    try:
        with closing(sqlite3.connect(temp_name)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("BEGIN")
            initialize_schema(conn)
            load_sample_data(conn, allow_empty=True)
        try:
            os.link(temp_name, database)
        except FileExistsError:
            return
    finally:
        Path(temp_name).unlink()


# https://platform.openai.com/settings/organization/usage
def validate_api_key(api_key: str) -> None:
    """Verify that OpenAI accepts the supplied API key."""
    with OpenAI(api_key=api_key) as client:
        client.models.list()
