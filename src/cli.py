import argparse
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

if __package__:
    from .schema import (
        insert_row,
        load_sample_data,
        table_columns,
        table_names,
    )
    from .utils import get_db, init_db
else:
    from schema import (
        insert_row,
        load_sample_data,
        table_columns,
        table_names,
    )
    from utils import get_db, init_db


def load_samples(*, allow_empty: bool = False) -> bool:
    """Load sample rows declared in the specification."""
    with get_db() as conn, conn:
        return load_sample_data(conn, allow_empty=allow_empty)


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage the SQLite database")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init-db", help="Create missing tables from the specification")
    samples = commands.add_parser(
        "load-samples", aliases=["seed-demo"], help="Load sample data"
    )
    samples.add_argument(
        "--if-present", action="store_true", help="Skip if no sample rows are declared"
    )
    commands.add_parser("api", help="Start the AI API")
    commands.add_parser("ui", help="Start the AI user interface")

    insert = commands.add_parser("insert", help="Insert a schema-defined row")
    tables = table_names()
    table_commands = insert.add_subparsers(
        dest="_table", required=True, metavar="TABLE"
    )
    types = {"TEXT": str, "INTEGER": int, "REAL": float}
    for table in tables:
        columns = table_columns(table)
        has_help_column = any(
            name == "help" and not auto for name, _, _, _, auto in columns
        )
        table_parser = table_commands.add_parser(table, add_help=not has_help_column)
        if has_help_column:
            table_parser.add_argument("-h", action="help")
        for index, (name, sql_type, required, _, auto) in enumerate(columns):
            if not auto:
                table_parser.add_argument(
                    f"--{name}",
                    dest=f"_field_{index}",
                    metavar=name.upper(),
                    type=types[sql_type],
                    required=required,
                )

    generic = commands.add_parser("insert-row", help="Insert a schema-defined row")
    generic.add_argument("table")
    generic.add_argument("data", help="JSON object containing column values")

    argv = sys.argv[1:]
    if (
        len(argv) > 1
        and argv[0] == "insert"
        and argv[1].startswith("-")
        and argv[1] not in {"-h", "--help"}
        and len(tables) == 1
    ):
        argv = ["insert", tables[0], *argv[1:]]
    args = parser.parse_args(argv or ["--help"])
    try:
        if args.command == "init-db":
            init_db()
            print("Database initialized.")
        elif args.command in {"load-samples", "seed-demo"}:
            if load_samples(allow_empty=args.if_present):
                print("Sample data loaded.")
            else:
                print("No sample data declared; skipping.")
        elif args.command == "api":
            import uvicorn

            if __package__:
                from .api import app
            else:
                from api import app
            uvicorn.run(app, host="127.0.0.1", port=8000)
        elif args.command == "ui":
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "streamlit",
                    "run",
                    str(Path(__file__).resolve().parent / "ui.py"),
                ],
                check=True,
            )
        elif args.command == "insert":
            values = {
                name: value
                for index, (name, _, _, _, auto) in enumerate(
                    table_columns(args._table)
                )
                if not auto and (value := getattr(args, f"_field_{index}")) is not None
            }
            with get_db() as conn, conn:
                insert_row(conn, args._table, values)
            print("Record inserted.")
        elif args.command == "insert-row":
            values = json.loads(args.data)
            if not isinstance(values, dict):
                raise ValueError("Row data must be a JSON object")
            with get_db() as conn, conn:
                insert_row(conn, args.table, values)
            print("Record inserted.")
    except (OSError, sqlite3.Error, subprocess.CalledProcessError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
