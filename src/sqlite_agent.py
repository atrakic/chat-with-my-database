import asyncio
import os
import sqlite3
from contextlib import nullcontext

from openai import APIError
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.exceptions import AgentRunError
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from src.schema import check_database_schema
from src.utils import get_db


class MyModel(BaseModel):
    """Pydantic model for the agent response."""

    sql_query: str


def _execute_sql(query: str, conn: sqlite3.Connection) -> list[dict[str, object]]:
    query_only = conn.execute("PRAGMA query_only").fetchone()[0]
    try:
        conn.execute("PRAGMA query_only = ON")
        cursor = conn.cursor()
        cursor.row_factory = sqlite3.Row
        return [dict(row) for row in cursor.execute(query).fetchall()]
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


def build_agent(
    conn: sqlite3.Connection, api_key: str | None = None
) -> Agent[None, MyModel]:
    """Create the SQL-writing agent for the database schema."""
    model_name = os.getenv("PYDANTIC_AI_MODEL", "gpt-4o")
    model = (
        OpenAIChatModel(model_name=model_name)
        if api_key is None
        else OpenAIChatModel(
            model_name=model_name, provider=OpenAIProvider(api_key=api_key)
        )
    )
    return Agent(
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


def process_agent(
    user_input: str,
    conn: sqlite3.Connection | None = None,
    *,
    api_key: str | None = None,
) -> list[dict[str, object]] | str:
    """Process agent, run SQL, and return query results."""
    with nullcontext(conn) if conn is not None else get_db() as db:
        check_database_schema(db)
        agent = build_agent(db, api_key)
        try:
            sql_query = asyncio.run(agent.run(user_input)).output.sql_query.strip()
            if not sql_query.lower().startswith("select"):
                return "Only SELECT queries are allowed."
            if ";" in sql_query[:-1]:
                return "Only single SELECT statements are allowed."
            return _execute_sql(sql_query, db) or "No results found."
        except (APIError, AgentRunError, sqlite3.Error) as error:
            return f"Error processing input: {error}"
