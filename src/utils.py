import asyncio
import os
import sqlite3
from typing import Protocol

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
try:
    from pydantic_ai.models.openai import OpenAIProvider
except Exception:  # pragma: no cover - optional for older versions
    OpenAIProvider = None


DB_SCHEMA = """
    CREATE TABLE IF NOT EXISTS employees (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        title TEXT NOT NULL,
        department TEXT NOT NULL,
        salary REAL NOT NULL
    );
"""


class MyModel(BaseModel):
    """Pydantic model for the agent response."""

    sql_query: Annotated[str, MinLen(1)]
        explanation: str = Field(
        '', description='Explanation of the SQL query, as markdown'
    )
    
    sql_query: str


class InvalidRequest(BaseModel):
    """Response the user input didn't include enough information to generate SQL."""
    error_message: str

def init_db() -> None:
    """Initialize the database with sample data."""
    with sqlite3.connect("mydatabase.db") as conn:
        cursor = conn.cursor()
        cursor.execute(DB_SCHEMA)

        cursor.execute("SELECT COUNT(*) FROM employees")
        if cursor.fetchone()[0] == 0:
            sample_data = [
                (1, "John Smith", "Software Engineer", "Engineering", 85000),
                (2, "Emily Johnson", "Product Manager", "Product", 95000),
                (3, "Michael Wong", "Data Scientist", "Analytics", 92000),
                (4, "Sarah Davis", "UX Designer", "Design", 80000),
                (5, "Robert Taylor", "Marketing Specialist", "Marketing", 75000),
            ]
            cursor.executemany("INSERT INTO employees VALUES (?, ?, ?, ?, ?)", sample_data)


def _execute_sql(query: str) -> list[dict[str, object]]:
    with sqlite3.connect("mydatabase.db") as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute(query)
        rows = cursor.fetchall()
    return [dict(row) for row in rows]


# https://platform.openai.com/settings/organization/usage
def _strip_sql_fences(content: str) -> str:
    sql = content.strip()
    if sql.startswith("```"):
        sql = sql.strip("`")
        lines = sql.splitlines()
        if lines and lines[0].strip().lower() == "sql":
            lines = lines[1:]
        sql = "\n".join(lines).strip()
    return sql


def _build_system_prompt() -> str:
    return f"""
    You are an agent that can write SQL queries for a SQLite database.
    Based on the user input and database schema below, write a SQL query
    that would answer the user's question.

    Database schema:
    {DB_SCHEMA}

    Return ONLY the SQL query, no explanation.
    """


class SqlQueryGenerator(Protocol):
    def generate(self, user_input: str) -> str:
        ...


class PydanticAIQueryGenerator:
    def __init__(self, model_name: str, api_key: str) -> None:
        self._model_name = model_name
        self._api_key = api_key

    def _build_agent(self) -> Agent:
        try:
            model = OpenAIChatModel(
                model_name=self._model_name, 
                api_key=self._api_key)
        except TypeError:
            if OpenAIProvider is None:
                raise
            model = OpenAIChatModel(
                model_name=self._model_name,
                provider=OpenAIProvider(
                    api_key=self._api_key),
            )
        return Agent(
            model=model,
            output_type=MyModel,
            system_prompt=_build_system_prompt(),
        )

    def generate(self, user_input: str) -> str:
        agent = self._build_agent()

        async def _run_agent() -> MyModel:
            response = await agent.run(user_input)
            return response.output

        output = asyncio.run(_run_agent())
        return output.sql_query.strip()


class OpenAIClientQueryGenerator:
    def __init__(self, model_name: str, api_key: str) -> None:
        self._model_name = model_name
        self._api_key = api_key

    def generate(self, user_input: str) -> str:
        try:
            from openai import OpenAI
        except Exception:
            return ""

        client = OpenAI(api_key=self._api_key)
        response = client.chat.completions.create(
            model=self._model_name,
            messages=[
                {"role": "system", "content": _build_system_prompt()},
                {"role": "user", "content": user_input},
            ],
            temperature=0,
        )
        content = response.choices[0].message.content or ""
        return _strip_sql_fences(content)


def _generate_sql_with_openai(user_input: str, model_name: str, api_key: str) -> str:
    generator = OpenAIClientQueryGenerator(model_name=model_name, api_key=api_key)
    return generator.generate(user_input)


def validate_api_key(api_key: str) -> tuple[bool, str]:
    try:
        from openai import OpenAI
    except Exception:
        return True, ""

    try:
        client = OpenAI(api_key=api_key)
        client.models.list()
        return True, ""
    except Exception as e:
        return False, str(e)


def process_agent(user_input: str, api_key: str) -> list[dict[str, object]] | str:
    """Process agent, run SQL, and return query results."""
    if not api_key:
        return "OpenAI API key is required."
    model_name = os.getenv("PYDANTIC_AI_MODEL", "gpt-4o")
    sql_query = ""
    generators: list[SqlQueryGenerator] = [
        PydanticAIQueryGenerator(model_name=model_name, api_key=api_key),
        OpenAIClientQueryGenerator(model_name=model_name, api_key=api_key),
    ]
    for generator in generators:
        try:
            sql_query = generator.generate(user_input)
        except TypeError:
            sql_query = ""
        if sql_query:
            break

    try:
        if not sql_query:
            return "No SQL query generated."
        if not sql_query.lower().startswith("select"):
            return "Only SELECT queries are allowed."
        if ";" in sql_query[:-1]:
            return "Only single SELECT statements are allowed."
        results = _execute_sql(sql_query)
        if not results:
            return "No results found."
        return results
    except Exception as e:
        return f"Error processing input: {str(e)}"
