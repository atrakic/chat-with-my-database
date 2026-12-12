import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from fastapi.testclient import TestClient
from openapi_spec_validator import validate

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import cli, schema, utils
from src.api import app


def test_contract_and_initialization():
    validate(schema.load_contract())
    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
    with TestClient(app) as client:
        assert client.get("/openapi.json").json() == schema.load_contract()


def test_api_validates_question_against_contract(monkeypatch):
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    with TestClient(app) as client:
        response = client.post(
            "/v1/ai/query",
            headers={"Authorization": "Bearer test-token"},
            json={"question": ""},
        )
    assert response.status_code == 422


def test_api_rejects_unimplemented_contract_route(monkeypatch, tmp_path):
    contract = schema.load_contract()
    contract["paths"]["/v1/unimplemented"] = {
        "get": {"responses": {"200": {"description": "OK"}}}
    }
    spec = tmp_path / "openspec.yml"
    spec.write_text(yaml.safe_dump(contract), encoding="utf-8")
    monkeypatch.setattr(schema, "SPEC_PATH", spec)
    with pytest.raises(ValueError, match="operations do not match"), TestClient(app):
        pass


def test_schema_drives_new_tables_and_detects_drift(monkeypatch, tmp_path):
    contract = schema.load_contract()
    contract["components"]["schemas"]["Project"] = {
        "type": "object",
        "x-table": "projects",
        "required": ["name"],
        "properties": {"name": {"type": "string"}},
    }
    spec = tmp_path / "openspec.yml"
    spec.write_text(yaml.safe_dump(contract), encoding="utf-8")
    monkeypatch.setattr(schema, "SPEC_PATH", spec)

    with sqlite3.connect(":memory:") as conn:
        schema.initialize_schema(conn)
        schema.check_database_schema(conn)
        schema.insert_row(conn, "projects", {"name": "Example"})
        assert conn.execute("SELECT name FROM projects").fetchall() == [("Example",)]
        conn.execute("ALTER TABLE projects ADD COLUMN extra TEXT")
        with pytest.raises(schema.SchemaMismatchError, match="projects"):
            schema.check_database_schema(conn)


def test_initialization_creates_missing_tables_and_preserves_data(
    monkeypatch, tmp_path
):
    with sqlite3.connect(":memory:") as conn:
        utils.init_db(conn)
        schema.insert_row(
            conn,
            "employees",
            {"name": "Ada", "title": "Engineer", "department": "Tech", "salary": 100},
        )
        conn.commit()
        contract = schema.load_contract()
        contract["components"]["schemas"]["Project"] = {
            "type": "object",
            "x-table": "projects",
            "required": ["name"],
            "properties": {"name": {"type": "string"}},
        }
        spec = tmp_path / "openspec.yml"
        spec.write_text(yaml.safe_dump(contract, sort_keys=False), encoding="utf-8")
        monkeypatch.setattr(schema, "SPEC_PATH", spec)

        conn.execute("CREATE TABLE unrelated (value TEXT)")
        conn.execute("INSERT INTO unrelated VALUES ('preserved')")
        utils.init_db(conn)
        utils.init_db(conn)
        assert conn.execute("SELECT name FROM employees").fetchone()[0] == "Ada"
        assert conn.execute("SELECT value FROM unrelated").fetchone()[0] == "preserved"
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
        schema.check_database_schema(conn)


def test_initialization_rolls_back_missing_tables_on_schema_mismatch(
    monkeypatch, tmp_path
):
    with sqlite3.connect(":memory:") as conn:
        utils.init_db(conn)
        conn.execute(
            "INSERT INTO employees (name, title, department, salary) "
            "VALUES ('Ada', 'Engineer', 'Tech', 100)"
        )
        conn.commit()
        contract = schema.load_contract()
        contract["components"]["schemas"]["Employee"]["properties"]["email"] = {
            "type": "string"
        }
        contract["components"]["schemas"]["Project"] = {
            "type": "object",
            "x-table": "projects",
            "properties": {"name": {"type": "string"}},
        }
        spec = tmp_path / "openspec.yml"
        spec.write_text(yaml.safe_dump(contract, sort_keys=False), encoding="utf-8")
        monkeypatch.setattr(schema, "SPEC_PATH", spec)
        with pytest.raises(schema.SchemaMismatchError, match="employees"):
            utils.init_db(conn)
        assert conn.execute("SELECT name FROM employees").fetchone()[0] == "Ada"
        assert (
            conn.execute(
                "SELECT name FROM sqlite_schema WHERE name = 'projects'"
            ).fetchone()
            is None
        )


def test_initialization_preserves_caller_transaction():
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE unrelated (value TEXT)")
        conn.execute("INSERT INTO unrelated VALUES ('pending')")
        utils.init_db(conn)
        assert conn.in_transaction
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM unrelated").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT name FROM sqlite_schema WHERE name = 'employees'"
            ).fetchone()
            is None
        )


def test_initialization_rejects_conflicting_view():
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE VIEW employees AS SELECT 'preserved' AS name")
        with pytest.raises(schema.SchemaMismatchError, match="employees"):
            utils.init_db(conn)
        assert conn.execute("SELECT name FROM employees").fetchone()[0] == "preserved"


def test_api_reports_schema_drift_without_changing_data(monkeypatch, tmp_path):
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    database = tmp_path / "existing.db"
    monkeypatch.setattr(utils, "DATABASE_URL", str(database))
    utils.init_db()
    with sqlite3.connect(database) as conn:
        conn.execute("ALTER TABLE employees ADD COLUMN extra TEXT")
    with TestClient(app) as client:
        response = client.post(
            "/v1/ai/query",
            headers={"Authorization": "Bearer test-token"},
            json={"question": "Show records"},
        )
    assert response.status_code == 503
    assert "does not match openspec.yml" in response.json()["detail"]
    with sqlite3.connect(database) as conn:
        assert conn.execute(
            "SELECT name FROM pragma_table_info('employees') WHERE name = 'extra'"
        ).fetchone()


def test_cli_without_arguments_shows_help(tmp_path):
    database = tmp_path / "test.db"
    env = {**os.environ, "DATABASE_URL": str(database)}
    command = [sys.executable, "-m", "src.cli"]
    result = subprocess.run(
        command, env=env, capture_output=True, text=True, check=True
    )
    help_result = subprocess.run(
        [*command, "--help"], env=env, capture_output=True, text=True, check=True
    )
    assert result.returncode == help_result.returncode == 0
    assert result.stdout == help_result.stdout
    assert "init-db" in result.stdout and "api" in result.stdout
    assert not result.stderr
    assert not database.exists()


@pytest.mark.parametrize("configured", [False, True])
def test_make_clean_removes_only_selected_database(tmp_path, configured):
    docker = tmp_path / "docker-compose"
    docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$DOCKER_LOG"\n')
    docker.chmod(0o755)
    default_db = tmp_path / "mydatabase.db"
    custom_db = tmp_path / "custom db.sqlite"
    default_db.touch()
    custom_db.touch()
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "DOCKER_LOG": str(tmp_path / "docker.log"),
    }
    env.pop("DATABASE_URL", None)
    if configured:
        env["DATABASE_URL"] = str(custom_db)

    subprocess.run(
        ["make", "-f", str(schema.ROOT / "Makefile"), "clean"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["make", "-f", str(schema.ROOT / "Makefile"), "clean"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    assert default_db.exists() is configured
    assert custom_db.exists() is not configured
    assert (tmp_path / "docker.log").read_text().splitlines() == [
        "down",
        "--remove-orphans",
        "-v",
        "--rmi",
        "local",
    ]


def test_make_clean_preserves_database_if_docker_cleanup_fails(tmp_path):
    docker = tmp_path / "docker-compose"
    docker.write_text("#!/bin/sh\nexit 1\n")
    docker.chmod(0o755)
    database = tmp_path / "test.db"
    database.touch()
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "DATABASE_URL": str(database),
    }

    result = subprocess.run(
        ["make", "-f", str(schema.ROOT / "Makefile"), "clean"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert database.exists()


def test_cli_initialization_and_schema_driven_insert(tmp_path):
    database = tmp_path / "test.db"
    env = {**os.environ, "DATABASE_URL": str(database)}
    for args in (
        ["init-db"],
        [
            "insert-row",
            "employees",
            '{"name":"Ada","title":"Engineer","department":"Tech","salary":100}',
        ],
        [
            "insert",
            "--name",
            "Grace",
            "--title",
            "Engineer",
            "--department",
            "Tech",
            "--salary",
            "110",
        ],
        [
            "insert",
            "employees",
            "--name",
            "Lin",
            "--title",
            "Engineer",
            "--department",
            "Tech",
            "--salary",
            "120",
        ],
    ):
        subprocess.run(
            [sys.executable, "-m", "src.cli", *args],
            cwd=schema.ROOT,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
    with sqlite3.connect(database) as conn:
        assert [row[0] for row in conn.execute("SELECT name FROM employees")] == [
            "Ada",
            "Grace",
            "Lin",
        ]
        with pytest.raises(ValueError, match="Unknown columns"):
            schema.insert_row(conn, "employees", {"unexpected": "value"})


def test_cli_supports_replacing_employee_schema(monkeypatch, tmp_path):
    contract = schema.load_contract()
    contract["components"]["schemas"] = {
        "Product": {
            "type": "object",
            "x-table": "products",
            "x-sample-data": [{"sku": "sample", "price": 5}],
            "required": ["sku", "price"],
            "properties": {
                "sku": {"type": "string"},
                "price": {"type": "number"},
            },
        },
        "Catalog": {
            "type": "object",
            "x-table": "catalog",
            "required": ["price"],
            "properties": {"price": {"type": "string"}},
        },
    }
    spec = tmp_path / "openspec.yml"
    spec.write_text(yaml.safe_dump(contract), encoding="utf-8")
    monkeypatch.setattr(schema, "SPEC_PATH", spec)
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))

    monkeypatch.setattr(sys, "argv", ["cli", "init-db"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["cli", "load-samples"])
    cli.main()
    cli.main()
    monkeypatch.setattr(
        sys, "argv", ["cli", "insert", "products", "--sku", "p1", "--price", "9.5"]
    )
    cli.main()
    monkeypatch.setattr(sys, "argv", ["cli", "insert", "catalog", "--price", "free"])
    cli.main()
    with utils.get_db() as conn:
        assert [
            tuple(row) for row in conn.execute("SELECT sku, price FROM products")
        ] == [
            ("sample", 5.0),
            ("p1", 9.5),
        ]
        assert [tuple(row) for row in conn.execute("SELECT * FROM catalog")] == [
            ("free",)
        ]

    del contract["components"]["schemas"]["Catalog"]
    spec.write_text(yaml.safe_dump(contract), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["cli", "insert", "--sku", "p2", "--price", "10"])
    cli.main()
    with utils.get_db() as conn:
        assert [row["sku"] for row in conn.execute("SELECT sku FROM products")] == [
            "sample",
            "p1",
            "p2",
        ]


def test_sample_loading_rolls_back_invalid_data(monkeypatch, tmp_path):
    contract = schema.load_contract()
    employee = contract["components"]["schemas"]["Employee"]
    employee["x-sample-data"].append({"name": "Incomplete"})
    spec = tmp_path / "openspec.yml"
    spec.write_text(yaml.safe_dump(contract), encoding="utf-8")
    monkeypatch.setattr(schema, "SPEC_PATH", spec)
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    utils.init_db()

    with pytest.raises(ValueError, match="Missing required column"):
        cli.load_samples()
    with utils.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 0


def test_alternate_schema_works_with_api_and_ui(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest

    contract = schema.load_contract()
    del contract["components"]["schemas"]["Employee"]
    contract["components"]["schemas"]["Product"] = {
        "type": "object",
        "x-table": "products",
        "x-sample-data": [{"sku": "p1", "price": 9.5}],
        "required": ["sku", "price"],
        "properties": {"sku": {"type": "string"}, "price": {"type": "number"}},
    }
    spec = tmp_path / "openspec.yml"
    spec.write_text(yaml.safe_dump(contract), encoding="utf-8")
    monkeypatch.setattr(schema, "SPEC_PATH", spec)
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(utils, "OpenAIChatModel", MagicMock())
    monkeypatch.setattr(utils, "OpenAIProvider", MagicMock())
    agent = MagicMock()
    agent.return_value.run = AsyncMock(
        return_value=SimpleNamespace(
            output=utils.MyModel(sql_query="SELECT sku, price FROM products")
        )
    )
    monkeypatch.setattr(utils, "Agent", agent)

    for command in ("init-db", "load-samples"):
        monkeypatch.setattr(sys, "argv", ["cli", command])
        cli.main()

    with TestClient(app) as client:
        response = client.post(
            "/v1/ai/query",
            headers={"Authorization": "Bearer test-token"},
            json={"question": "List products"},
        )
        assert response.status_code == 200
        assert response.json() == [{"sku": "p1", "price": 9.5}]
        assert client.get("/v1/employees").status_code == 404

    monkeypatch.setitem(sys.modules, "utils", utils)
    monkeypatch.setitem(sys.modules, "schema", schema)
    monkeypatch.setattr("dotenv.load_dotenv", lambda: False)
    ui = Path(__file__).resolve().parents[1] / "src" / "ui.py"
    app_test = AppTest.from_file(str(ui)).run()
    app_test.text_input[0].set_value("List products").run()
    assert not app_test.exception
    assert app_test.dataframe[0].value.to_dict("records") == [
        {"sku": "p1", "price": 9.5}
    ]
    assert 'CREATE TABLE "products"' in agent.call_args.kwargs["system_prompt"]


def test_ui_does_not_create_database(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest

    database = tmp_path / "missing.db"
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(utils, "DATABASE_URL", str(database))
    monkeypatch.setitem(sys.modules, "utils", utils)
    monkeypatch.setitem(sys.modules, "schema", schema)
    monkeypatch.setattr("dotenv.load_dotenv", lambda: False)
    ui = Path(__file__).resolve().parents[1] / "src" / "ui.py"

    app_test = AppTest.from_file(str(ui)).run()

    assert "Database unavailable" in app_test.error[0].value
    assert not database.exists()
