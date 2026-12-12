import asyncio
import os
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from openai import APIError, OpenAI
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.exceptions import AgentRunError
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

if __package__:
    from .schema import check_database_schema, initialize_schema, load_sample_data
else:
    from schema import check_database_schema, initialize_schema, load_sample_data

DATABASE_URL = os.getenv("DATABASE_URL", "mydatabase.db")


class MyModel(BaseModel):
    """Pydantic model for the agent response."""

    sql_query: str


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    """Get a database connection."""
    conn = sqlite3.connect(f"{Path(DATABASE_URL).resolve().as_uri()}?mode=rw", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def init_db(conn: sqlite3.Connection | None = None) -> None:
    """Initialize missing tables from the schema without changing existing data."""
    if conn is None:
        db_conn = sqlite3.connect(DATABASE_URL)
        try:
            initialize_schema(db_conn)
        finally:
            db_conn.close()
        return
    initialize_schema(conn)


def init_missing_db() -> None:
    """Create and seed a database only if its path does not already exist."""
    database = Path(DATABASE_URL)
    if database.exists():
        return

    fd, temp_name = tempfile.mkstemp(prefix=f".{database.name}.", dir=database.parent)
    os.close(fd)
    try:
        with closing(sqlite3.connect(temp_name)) as conn, conn:
            conn.execute("BEGIN")
            initialize_schema(conn)
            load_sample_data(conn, allow_empty=True)
        try:
            os.link(temp_name, database)
        except FileExistsError:
            return
    finally:
        Path(temp_name).unlink()


def _execute_sql(
    query: str, conn: sqlite3.Connection | None = None
) -> list[dict[str, object]]:
    if conn is None:
        with get_db() as db_conn:
            return _execute_sql(query, db_conn)

    query_only = conn.execute("PRAGMA query_only").fetchone()[0]
    try:
        conn.execute("PRAGMA query_only = ON")
        cursor = conn.cursor()
        cursor.row_factory = sqlite3.Row
        cursor.execute(query)
        return [dict(row) for row in cursor.fetchall()]
    finally:
        if not query_only:
            conn.execute("PRAGMA query_only = OFF")


def _database_schema(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        "SELECT sql FROM sqlite_schema "
        "WHERE type = 'table' AND name NOT GLOB 'sqlite_*' AND sql IS NOT NULL "
        "ORDER BY name"
    ).fetchall()
    return ";\n".join(row[0].rstrip(";") for row in rows)


# https://platform.openai.com/settings/organization/usage
def validate_api_key(api_key: str) -> None:
    """Verify that OpenAI accepts the supplied API key."""
    with OpenAI(api_key=api_key) as client:
        client.models.list()


def process_agent(
    user_input: str,
    conn: sqlite3.Connection | None = None,
    *,
    api_key: str | None = None,
) -> list[dict[str, object]] | str:
    """Process agent, run SQL, and return query results."""
    if conn is None:
        with get_db() as db_conn:
            return process_agent(user_input, db_conn, api_key=api_key)

    check_database_schema(conn)
    model_name = os.getenv("PYDANTIC_AI_MODEL", "gpt-4o")
    if api_key is None:
        model = OpenAIChatModel(model_name=model_name)
    else:
        model = OpenAIChatModel(
            model_name=model_name, provider=OpenAIProvider(api_key=api_key)
        )

    agent = Agent(
        model=model,
        output_type=MyModel,
        system_prompt=f"""
        You are an agent that can write SQL queries for a SQLite database.
        Based on the user input and database schema below, write a SQL query
        that would answer the user's question.

        Database schema:
        {_database_schema(conn)}
        """,
    )

    async def _run_agent() -> MyModel:
        response = await agent.run(user_input)
        return response.output

    try:
        output = asyncio.run(_run_agent())
        sql_query = output.sql_query.strip()
        if not sql_query.lower().startswith("select"):
            return "Only SELECT queries are allowed."
        if ";" in sql_query[:-1]:
            return "Only single SELECT statements are allowed."
        results = _execute_sql(sql_query, conn)
        if not results:
            return "No results found."
        return results
    except (APIError, AgentRunError, sqlite3.Error) as error:
        return f"Error processing input: {error}"
