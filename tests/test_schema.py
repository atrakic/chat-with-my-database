import json
import sqlite3

import pytest
from openapi_spec_validator import validate

from src import schema


def test_contract_and_initialization():
    validate(schema.load_contract())
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        schema.check_database_schema(conn)


def test_schema_drives_new_tables_and_detects_drift(spec_file):
    contract, save = spec_file
    contract["components"]["schemas"]["Project"] = {
        "type": "object",
        "x-table": "projects",
        "required": ["name"],
        "properties": {"name": {"type": "string"}},
    }
    save()

    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        schema.insert_row(conn, "projects", {"name": "Example"})
        assert conn.execute("SELECT name FROM projects").fetchall() == [("Example",)]
        conn.execute("ALTER TABLE projects ADD COLUMN extra TEXT")
        with pytest.raises(schema.SchemaMismatchError, match="projects"):
            schema.check_database_schema(conn)


def test_initialization_creates_missing_tables_and_preserves_data(spec_file):
    contract, save = spec_file
    save()
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        schema.insert_row(
            conn,
            "records",
            {"name": "Example"},
        )
        conn.commit()
        contract["components"]["schemas"]["Project"] = {
            "type": "object",
            "x-table": "projects",
            "required": ["name"],
            "properties": {"name": {"type": "string"}},
        }
        save()
        conn.execute("CREATE TABLE unrelated (value TEXT)")
        conn.execute("INSERT INTO unrelated VALUES ('preserved')")
        schema.initialize_schema(conn)
        schema.initialize_schema(conn)
        assert conn.execute("SELECT name FROM records").fetchone()[0] == "Example"
        assert conn.execute("SELECT value FROM unrelated").fetchone()[0] == "preserved"
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
        schema.check_database_schema(conn)


def test_initialization_rolls_back_missing_tables_on_schema_mismatch(spec_file):
    contract, save = spec_file
    save()
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        conn.execute("INSERT INTO records (name) VALUES ('Example')")
        conn.commit()
        contract["components"]["schemas"]["TestRecord"]["properties"]["extra"] = {
            "type": "string"
        }
        contract["components"]["schemas"]["Project"] = {
            "type": "object",
            "x-table": "projects",
            "properties": {"name": {"type": "string"}},
        }
        save()
        with pytest.raises(schema.SchemaMismatchError, match="records"):
            schema.initialize_schema(conn)
        assert conn.execute("SELECT name FROM records").fetchone()[0] == "Example"
        assert (
            conn.execute(
                "SELECT name FROM sqlite_schema WHERE name = 'projects'"
            ).fetchone()
            is None
        )


def test_initialization_preserves_caller_transaction(spec_file):
    _, save = spec_file
    save()
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE unrelated (value TEXT)")
        conn.execute("INSERT INTO unrelated VALUES ('pending')")
        schema.initialize_schema(conn)
        assert conn.in_transaction
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM unrelated").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT name FROM sqlite_schema WHERE name = 'records'"
            ).fetchone()
            is None
        )


def test_initialization_rejects_conflicting_view(spec_file):
    _, save = spec_file
    save()
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE VIEW records AS SELECT 'preserved' AS name")
        with pytest.raises(schema.SchemaMismatchError, match="records"):
            schema.initialize_schema(conn)
        assert conn.execute("SELECT name FROM records").fetchone()[0] == "preserved"


def test_sample_loading_rolls_back_invalid_data(spec_file):
    contract, save = spec_file
    contract["components"]["schemas"]["TestRecord"]["x-sample-data"].append({})
    save()
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        with pytest.raises(ValueError, match="Missing required column"), conn:
            schema.load_sample_data(conn, allow_empty=True)
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0


def test_sample_loading_rolls_back_conflicting_ids(spec_file):
    contract, save = spec_file
    contract["components"]["schemas"]["TestRecord"]["x-sample-data"] = [
        {"name": "New"},
        {"id": 1, "name": "Conflict"},
    ]
    save()
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        conn.execute("INSERT INTO records (id, name) VALUES (1, 'Existing')")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError), conn:
            schema.load_sample_data(conn, allow_empty=True)
        assert conn.execute("SELECT name FROM records").fetchall() == [("Existing",)]


def test_sample_loading_reads_external_json(spec_file, tmp_path):
    contract, save = spec_file
    record = contract["components"]["schemas"]["TestRecord"]
    del record["x-sample-data"]
    record["x-sample-data-file"] = "data/records.json"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "records.json").write_text(
        json.dumps([{"name": "External"}]),
        encoding="utf-8",
    )
    save()

    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        assert schema.load_sample_data(conn)
        assert conn.execute("SELECT name FROM records").fetchone() == ("External",)


def test_sample_loading_rejects_missing_table_in_external_json(spec_file, tmp_path):
    contract, save = spec_file
    record = contract["components"]["schemas"]["TestRecord"]
    del record["x-sample-data"]
    record["x-sample-data-file"] = "records.json"
    tmp_path.joinpath("records.json").write_text(
        json.dumps({"name": "Not a list"}),
        encoding="utf-8",
    )
    save()

    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        with pytest.raises(ValueError, match="no table 'records'"):
            schema.load_sample_data(conn)


def test_shared_samples_and_relations_are_idempotent(relational_spec):
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        with conn:
            schema.load_sample_data(conn)
            schema.load_sample_data(conn)
        assert conn.execute("SELECT COUNT(*) FROM groups").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
        assert conn.execute(
            "SELECT g.name FROM records r JOIN groups g ON r.group_id=g.id "
            "WHERE r.name='Example'"
        ).fetchone() == ("First",)
        with pytest.raises(sqlite3.IntegrityError), conn:
            conn.execute("INSERT INTO groups (name) VALUES ('First')")


def test_foreign_keys_reject_invalid_relationships(relational_spec):
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        with conn:
            schema.load_sample_data(conn)
        with pytest.raises(sqlite3.IntegrityError), conn:
            conn.execute("INSERT INTO records (name, group_id) VALUES ('X', 9999)")


def test_schema_detects_missing_foreign_keys(relational_spec):
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        conn.execute("DROP TABLE records")
        conn.execute(
            "CREATE TABLE records (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "name TEXT NOT NULL, group_id INTEGER NOT NULL)"
        )
        with pytest.raises(schema.SchemaMismatchError, match="records"):
            schema.check_database_schema(conn)


@pytest.fixture
def test_sample_reference_requires_unambiguous_match(relational_spec):
    contract, save = relational_spec
    del contract["components"]["schemas"]["Group"]["x-unique"]
    save()
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        with conn:
            conn.execute("INSERT INTO groups (name) VALUES ('First'), ('First')")
        with pytest.raises(ValueError, match="match exactly one"), conn:
            schema.load_sample_data(conn)
        assert conn.execute("SELECT COUNT(*) FROM groups").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
