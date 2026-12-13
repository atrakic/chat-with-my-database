import json
import math
import re
import sqlite3
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
SPEC_PATH = ROOT / "openspec.yml"


class SchemaMismatchError(ValueError):
    """The database does not match the declared schema."""


def load_contract() -> dict[str, Any]:
    with SPEC_PATH.open(encoding="utf-8") as source:
        contract = yaml.safe_load(source)
    if not isinstance(contract, dict):
        raise ValueError("OpenAPI document must be a mapping")  # noqa: TRY004
    return contract


def _tables() -> list[tuple[str, dict[str, Any]]]:
    schemas = load_contract()["components"]["schemas"]
    tables = []
    for model in schemas.values():
        if "x-table" in model:
            if model.get("type") != "object" or not isinstance(model["x-table"], str):
                raise ValueError("Database models must be objects with a table name")
            tables.append((model["x-table"], model))
    if not tables or len({name for name, _ in tables}) != len(tables):
        raise ValueError("OpenAPI must declare unique database tables")
    return tables


def _quote(name: str) -> str:
    if not name or "\x00" in name:
        raise ValueError("Invalid SQLite identifier")
    return '"' + name.replace('"', '""') + '"'


def _columns(model: dict[str, Any]) -> list[tuple[str, str, bool, bool, bool]]:
    properties = model["properties"]
    required = set(model.get("required", []))
    if not isinstance(properties, dict) or not required.issubset(properties):
        raise ValueError("Invalid database model properties or required fields")
    types = {"integer": "INTEGER", "number": "REAL", "string": "TEXT"}
    columns = []
    for name, field in properties.items():
        if not isinstance(name, str) or not isinstance(field, dict):
            raise ValueError("Invalid database column")  # noqa: TRY004
        allowed = {"type", "description", "x-primary-key", "x-autoincrement"}
        if field.keys() - allowed or field.get("type") not in types:
            raise ValueError(f"Unsupported database column schema: {name}")
        primary = field.get("x-primary-key", False)
        auto = field.get("x-autoincrement", False)
        if not isinstance(primary, bool) or not isinstance(auto, bool):
            raise ValueError(f"Invalid primary key settings: {name}")  # noqa: TRY004
        if auto and (not primary or field["type"] != "integer"):
            raise ValueError(f"Autoincrement requires an integer primary key: {name}")
        if primary and name not in required:
            raise ValueError(f"Primary key must be required: {name}")
        columns.append((name, types[field["type"]], name in required, primary, auto))
    if not columns or sum(primary for _, _, _, primary, _ in columns) > 1:
        raise ValueError("Tables need columns and at most one primary key")
    return columns


def table_columns(table: str) -> list[tuple[str, str, bool, bool, bool]]:
    models = dict(_tables())
    if table not in models:
        raise ValueError(f"Table {table!r} is not declared in {SPEC_PATH.name}")
    return _columns(models[table])


def table_names() -> list[str]:
    return [name for name, _ in _tables()]


def operation_path(operation_id: str, method: str) -> str:
    paths = load_contract()["paths"]
    matches = [
        path
        for path, methods in paths.items()
        if method in methods and methods[method].get("operationId") == operation_id
    ]
    if len(matches) != 1:
        raise ValueError(
            f"Expected one {method.upper()} operation named {operation_id}"
        )
    return matches[0]


def _create_table(table: str, model: dict[str, Any]) -> str:
    lines = []
    for name, sql_type, required, primary, auto in _columns(model):
        column = f"    {_quote(name)} {sql_type}"
        if primary:
            column += " PRIMARY KEY"
        if auto:
            column += " AUTOINCREMENT"
        if required and not primary:
            column += " NOT NULL"
        lines.append(column)
    strict_value = model.get("x-sqlite-strict", False)
    if not isinstance(strict_value, bool):
        raise ValueError(f"Invalid strict setting for {table}")  # noqa: TRY004
    strict = " STRICT" if strict_value else ""
    return f"CREATE TABLE {_quote(table)} (\n" + ",\n".join(lines) + f"\n){strict};"


def _table_state(
    conn: sqlite3.Connection, table: str
) -> tuple[list[tuple[str, str, bool, bool]], bool | None, bool]:
    rows = conn.execute(
        'SELECT name, type, "notnull", pk FROM pragma_table_info(?)', (table,)
    ).fetchall()
    actual = [(row[0], row[1].upper(), bool(row[2]), bool(row[3])) for row in rows]
    metadata = conn.execute(
        "SELECT strict FROM pragma_table_list "
        "WHERE schema = 'main' AND name = ? AND type = 'table'",
        (table,),
    ).fetchone()
    ddl = conn.execute(
        "SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    ddl_without_quotes = re.sub(
        r"""'(?:''|[^'])*'|"(?:\"\"|[^"])*"|`(?:``|[^`])*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/""",
        "",
        ddl[0] if ddl and ddl[0] else "",
        flags=re.DOTALL,
    )
    auto = bool(re.search(r"\bAUTOINCREMENT\b", ddl_without_quotes, re.IGNORECASE))
    return actual, bool(metadata[0]) if metadata is not None else None, auto


def _expected_columns(model: dict[str, Any]) -> list[tuple[str, str, bool, bool]]:
    return [
        (name, sql_type, required and not primary, primary)
        for name, sql_type, required, primary, _ in _columns(model)
    ]


def check_database_schema(conn: sqlite3.Connection) -> None:
    for table, model in _tables():
        actual, strict, auto = _table_state(conn, table)
        expected_auto = any(auto for _, _, _, _, auto in _columns(model))
        if (
            {name: details for name, *details in actual}
            != {name: details for name, *details in _expected_columns(model)}
            or strict is None
            or strict != model.get("x-sqlite-strict", False)
            or auto != expected_auto
        ):
            raise SchemaMismatchError(
                f"Table {table!r} does not match {SPEC_PATH.name}; update it manually."
            )


def initialize_schema(conn: sqlite3.Connection) -> None:
    """Create missing tables atomically, leaving existing tables unchanged."""
    tables = _tables()
    conn.execute("SAVEPOINT initialize_schema")
    success = False
    try:
        for table, model in tables:
            if not conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = ? COLLATE NOCASE", (table,)
            ).fetchone():
                conn.execute(_create_table(table, model))
        check_database_schema(conn)
        success = True
    finally:
        if not success:
            conn.execute("ROLLBACK TO initialize_schema")
        conn.execute("RELEASE initialize_schema")


def _validate_row(table: str, values: dict[str, Any]) -> None:
    columns = table_columns(table)
    fields = {
        name: (sql_type, required, auto)
        for name, sql_type, required, _, auto in columns
    }
    if not all(isinstance(name, str) for name in values):
        raise ValueError("Column names must be strings")
    if unknown := values.keys() - fields.keys():
        raise ValueError(f"Unknown columns: {', '.join(sorted(unknown))}")
    for name, (sql_type, required, auto) in fields.items():
        if name not in values:
            if required and not auto:
                raise ValueError(f"Missing required column: {name}")
            continue
        value = values[name]
        if value is None and not required:
            continue
        valid = (
            (sql_type == "TEXT" and isinstance(value, str))
            or (sql_type == "INTEGER" and type(value) is int)
            or (
                sql_type == "REAL"
                and type(value) in (int, float)
                and math.isfinite(value)
            )
        )
        if not valid:
            raise ValueError(f"Invalid value for column: {name}")


def insert_row(conn: sqlite3.Connection, table: str, values: dict[str, Any]) -> None:
    check_database_schema(conn)
    _validate_row(table, values)
    if values:
        names = ", ".join(_quote(name) for name in values)
        placeholders = ", ".join("?" for _ in values)
        conn.execute(
            f"INSERT INTO {_quote(table)} ({names}) VALUES ({placeholders})",
            tuple(values.values()),
        )
    else:
        conn.execute(f"INSERT INTO {_quote(table)} DEFAULT VALUES")


def load_sample_data(conn: sqlite3.Connection, *, allow_empty: bool = False) -> bool:
    """Insert missing sample rows without changing existing records."""
    check_database_schema(conn)
    samples = []
    for table, model in _tables():
        inline = "x-sample-data" in model
        external = "x-sample-data-file" in model
        if inline and external:
            raise ValueError(
                f"Sample data for {table!r} cannot use both inline and file declarations."
            )
        if external:
            filename = model["x-sample-data-file"]
            if not isinstance(filename, str) or not filename:
                raise ValueError(
                    f"Sample data file for {table!r} must be a non-empty string."
                )
            path = (SPEC_PATH.resolve().parent / filename).resolve()
            with path.open(encoding="utf-8") as source:
                rows = json.load(source)
            samples.append((table, rows))
        elif inline:
            samples.append((table, model["x-sample-data"]))
    for table, rows in samples:
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"Sample data for {table!r} must be a list of objects.")
    if not samples or not any(rows for _, rows in samples):
        if allow_empty:
            return False
        raise ValueError("No sample data declared in the specification.")
    for table, rows in samples:
        for row in rows:
            _validate_row(table, row)
            where = " AND ".join(f"{_quote(name)} IS ?" for name in row) or "1"
            if not conn.execute(
                f"SELECT 1 FROM {_quote(table)} WHERE {where} LIMIT 1",
                tuple(row.values()),
            ).fetchone():
                insert_row(conn, table, row)
    return True
