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
        allowed = {
            "type",
            "description",
            "x-primary-key",
            "x-autoincrement",
            "x-foreign-key",
        }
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


def _foreign_keys(model: dict[str, Any]) -> list[tuple[str, str, str]]:
    keys = []
    for name, field in model["properties"].items():
        if "x-foreign-key" not in field:
            continue
        reference = field["x-foreign-key"]
        if (
            not isinstance(reference, dict)
            or set(reference) != {"table", "column"}
            or not all(isinstance(value, str) and value for value in reference.values())
        ):
            raise ValueError(f"Invalid foreign key for column: {name}")
        keys.append((name, reference["table"], reference["column"]))
    return keys


def _unique_constraints(model: dict[str, Any]) -> list[tuple[str, ...]]:
    constraints = model.get("x-unique", [])
    if not isinstance(constraints, list):
        raise ValueError("Unique constraints must be a list")  # noqa: TRY004
    result = []
    for columns in constraints:
        if (
            not isinstance(columns, list)
            or not columns
            or not all(
                isinstance(name, str) and name in model["properties"]
                for name in columns
            )
            or len(set(columns)) != len(columns)
        ):
            raise ValueError("Invalid unique constraint")
        result.append(tuple(columns))
    if len(set(result)) != len(result):
        raise ValueError("Duplicate unique constraints")
    return result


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
    for column, target_table, target_column in _foreign_keys(model):
        lines.append(
            f"    FOREIGN KEY ({_quote(column)}) "
            f"REFERENCES {_quote(target_table)} ({_quote(target_column)})"
        )
    for columns in _unique_constraints(model):
        lines.append(f"    UNIQUE ({', '.join(_quote(name) for name in columns)})")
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


def _check_table(conn: sqlite3.Connection, table: str, model: dict[str, Any]) -> None:
    actual, strict, auto = _table_state(conn, table)
    expected_auto = any(auto for _, _, _, _, auto in _columns(model))
    key_rows = conn.execute(
        "SELECT * FROM pragma_foreign_key_list(?)", (table,)
    ).fetchall()
    foreign_keys = {
        (row[3], row[2], row[4], row[5], row[6], row[7]) for row in key_rows
    }
    expected_keys = {
        (name, target, column, "NO ACTION", "NO ACTION", "NONE")
        for name, target, column in _foreign_keys(model)
    }
    unique = {
        tuple(
            row[2]
            for row in conn.execute("SELECT * FROM pragma_index_info(?)", (index[1],))
        )
        for index in conn.execute("SELECT * FROM pragma_index_list(?)", (table,))
        if index[3] == "u"
    }
    if (
        {name: details for name, *details in actual}
        != {name: details for name, *details in _expected_columns(model)}
        or strict is None
        or strict != model.get("x-sqlite-strict", False)
        or auto != expected_auto
        or foreign_keys != expected_keys
        or len(key_rows) != len(expected_keys)
        or any(row[1] != 0 for row in key_rows)
        or unique != set(_unique_constraints(model))
    ):
        raise SchemaMismatchError(
            f"Table {table!r} does not match {SPEC_PATH.name}; update it manually."
        )


def check_database_schema(conn: sqlite3.Connection) -> None:
    for table, model in _tables():
        _check_table(conn, table, model)


def _enable_foreign_keys(
    conn: sqlite3.Connection, tables: list[tuple[str, dict[str, Any]]]
) -> None:
    if not any(_foreign_keys(model) for _, model in tables):
        return
    conn.execute("PRAGMA foreign_keys = ON")
    if not conn.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise ValueError("Foreign keys must be enabled before starting a transaction.")


def _migrate_legacy_employees(
    conn: sqlite3.Connection, model: dict[str, Any], models: dict[str, dict[str, Any]]
) -> None:
    legacy = {
        "x-sqlite-strict": True,
        "required": ["id", "name", "title", "department", "salary"],
        "properties": {
            "id": {"type": "integer", "x-primary-key": True, "x-autoincrement": True},
            "name": {"type": "string"},
            "title": {"type": "string"},
            "department": {"type": "string"},
            "salary": {"type": "number"},
        },
    }
    ddl = conn.execute(
        "SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = 'employees'"
    ).fetchone()
    if not ddl or ddl[0].rstrip(";") != _create_table("employees", legacy).rstrip(";"):
        return
    expected = [
        ("id", "INTEGER", True, True, True),
        ("name", "TEXT", True, False, False),
        ("title", "TEXT", True, False, False),
        ("department_id", "INTEGER", True, False, False),
        ("salary", "REAL", True, False, False),
    ]
    if (
        _columns(model) != expected
        or model.get("x-sqlite-strict") is not True
        or _foreign_keys(model) != [("department_id", "departments", "id")]
        or _unique_constraints(model)
        or "departments" not in models
    ):
        return
    _check_table(conn, "departments", models["departments"])
    dependent = conn.execute(
        "SELECT name FROM sqlite_schema WHERE "
        "(tbl_name = 'employees' AND type = 'index') OR type IN ('view', 'trigger')"
    ).fetchone()
    tables = conn.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    has_inbound_keys = any(
        row[2].lower() == "employees"
        for (table,) in tables
        for row in conn.execute("SELECT * FROM pragma_foreign_key_list(?)", (table,))
    )
    if dependent or has_inbound_keys:
        raise SchemaMismatchError(
            "Cannot migrate employees automatically with dependent views, indexes, "
            "triggers, or foreign keys; migrate the database manually."
        )
    sequence = conn.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'employees'"
    ).fetchone()
    conn.execute(
        "INSERT INTO departments (name) SELECT DISTINCT department FROM employees "
        "WHERE NOT EXISTS (SELECT 1 FROM departments WHERE name = employees.department)"
    )
    temporary = "_employees_migration"
    conn.execute(_create_table(temporary, model))
    conn.execute(
        f"INSERT INTO {_quote(temporary)} (id, name, title, department_id, salary) "
        "SELECT e.id, e.name, e.title, d.id, e.salary "
        "FROM employees e JOIN departments d ON d.name = e.department"
    )
    conn.execute("DROP TABLE employees")
    conn.execute(f"ALTER TABLE {_quote(temporary)} RENAME TO employees")
    if sequence:
        conn.execute(
            "UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'employees'",
            (sequence[0],),
        )
        if not conn.execute(
            "SELECT 1 FROM sqlite_sequence WHERE name = 'employees'"
        ).fetchone():
            conn.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES ('employees', ?)",
                (sequence[0],),
            )


def initialize_schema(conn: sqlite3.Connection) -> None:
    """Create tables and migrate the legacy employee schema atomically."""
    tables = _tables()
    models = dict(tables)
    _enable_foreign_keys(conn, tables)
    conn.execute("SAVEPOINT initialize_schema")
    success = False
    try:
        for table, model in tables:
            if not conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = ? COLLATE NOCASE", (table,)
            ).fetchone():
                conn.execute(_create_table(table, model))
            elif table == "employees":
                _migrate_legacy_employees(conn, model, models)
        check_database_schema(conn)
        for table, _ in tables:
            if conn.execute(
                "SELECT 1 FROM pragma_foreign_key_check(?) LIMIT 1", (table,)
            ).fetchone():
                raise SchemaMismatchError(
                    f"Table {table!r} contains foreign key violations."
                )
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
    _enable_foreign_keys(conn, _tables())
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


def _resolve_sample_references(
    conn: sqlite3.Connection, model: dict[str, Any], row: dict[str, Any]
) -> dict[str, Any]:
    resolved = dict(row)
    foreign_keys = {
        name: (table, column) for name, table, column in _foreign_keys(model)
    }
    for name, value in row.items():
        if not isinstance(value, dict):
            continue
        if (
            name not in foreign_keys
            or set(value) != {"$ref"}
            or not isinstance(value["$ref"], dict)
            or not value["$ref"]
        ):
            raise ValueError(f"Invalid sample reference for column: {name}")
        criteria = value["$ref"]
        target, column = foreign_keys[name]
        valid_columns = {item[0] for item in table_columns(target)}
        if not all(
            isinstance(key, str)
            and key in valid_columns
            and (item is None or type(item) in (str, int, float))
            for key, item in criteria.items()
        ):
            raise ValueError(f"Invalid sample reference for column: {name}")
        where = " AND ".join(f"{_quote(key)} IS ?" for key in criteria)
        matches = conn.execute(
            f"SELECT {_quote(column)} FROM {_quote(target)} WHERE {where} LIMIT 2",
            tuple(criteria.values()),
        ).fetchall()
        if len(matches) != 1:
            raise ValueError(
                f"Sample reference for {name!r} must match exactly one {target!r} row."
            )
        resolved[name] = matches[0][0]
    return resolved


def load_sample_data(conn: sqlite3.Connection, *, allow_empty: bool = False) -> bool:
    """Insert missing sample rows without changing existing records."""
    tables = _tables()
    _enable_foreign_keys(conn, tables)
    check_database_schema(conn)
    samples = []
    files: dict[Path, Any] = {}
    models = dict(tables)
    for table, model in tables:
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
            if path not in files:
                with path.open(encoding="utf-8") as source:
                    files[path] = json.load(source)
            rows = files[path]
            if isinstance(rows, dict):
                if table not in rows:
                    raise ValueError(f"Sample data file {path} has no table {table!r}.")
                rows = rows[table]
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
            row = _resolve_sample_references(conn, models[table], row)
            _validate_row(table, row)
            where = " AND ".join(f"{_quote(name)} IS ?" for name in row) or "1"
            if not conn.execute(
                f"SELECT 1 FROM {_quote(table)} WHERE {where} LIMIT 1",
                tuple(row.values()),
            ).fetchone():
                insert_row(conn, table, row)
    return True
