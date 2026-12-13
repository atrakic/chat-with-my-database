import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import cli, schema, utils
from src import sqlite_agent as ai_agent
from src.api import app


@pytest.fixture
def ui_setup(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "utils", utils)
    monkeypatch.setitem(sys.modules, "schema", schema)
    monkeypatch.setattr("dotenv.load_dotenv", lambda: False)
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    return Path(__file__).resolve().parents[1] / "src" / "ui.py"


def test_process_agent_uses_explicit_session_key(monkeypatch, spec_file):
    _, save = spec_file
    save()
    provider = MagicMock()
    model = MagicMock()
    agent = MagicMock()
    agent.return_value.run = AsyncMock(
        return_value=SimpleNamespace(
            output=ai_agent.MyModel(sql_query="SELECT 1 AS value")
        )
    )
    monkeypatch.setattr(ai_agent, "OpenAIProvider", provider)
    monkeypatch.setattr(ai_agent, "OpenAIChatModel", model)
    monkeypatch.setattr(ai_agent, "Agent", agent)

    with sqlite3.connect(":memory:") as conn:
        utils.init_db(conn)
        result = ai_agent.process_agent("one", conn, api_key="session-key")

    provider.assert_called_once_with(api_key="session-key")
    assert model.call_args.kwargs["provider"] is provider.return_value
    assert result == [{"value": 1}]


def test_alternate_schema_works_with_api_and_ui(monkeypatch, tmp_path, spec_file):
    from streamlit.testing.v1 import AppTest

    contract, save = spec_file
    del contract["components"]["schemas"]["TestRecord"]
    contract["components"]["schemas"]["Product"] = {
        "type": "object",
        "x-table": "products",
        "x-sample-data": [{"sku": "p1", "price": 9.5}],
        "required": ["sku", "price"],
        "properties": {"sku": {"type": "string"}, "price": {"type": "number"}},
    }
    save()
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(ai_agent, "OpenAIChatModel", MagicMock())
    monkeypatch.setattr(ai_agent, "OpenAIProvider", MagicMock())
    agent = MagicMock()
    agent.return_value.run = AsyncMock(
        return_value=SimpleNamespace(
            output=ai_agent.MyModel(sql_query="SELECT sku, price FROM products")
        )
    )
    monkeypatch.setattr(ai_agent, "Agent", agent)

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


@pytest.mark.parametrize("with_samples", [True, False])
def test_ui_creates_missing_database_once(ui_setup, tmp_path, spec_file, with_samples):
    from streamlit.testing.v1 import AppTest

    contract, save = spec_file
    if not with_samples:
        del contract["components"]["schemas"]["TestRecord"]["x-sample-data"]
    save()

    app_test = AppTest.from_file(str(ui_setup)).run()
    assert not app_test.exception and not app_test.error
    with sqlite3.connect(tmp_path / "test.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == int(
            with_samples
        )
        conn.execute("DELETE FROM records")
    app_test.run()
    with sqlite3.connect(tmp_path / "test.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0


def test_ui_does_not_modify_existing_incompatible_database(
    ui_setup, tmp_path, spec_file
):
    from streamlit.testing.v1 import AppTest

    _, save = spec_file
    save()
    with sqlite3.connect(tmp_path / "test.db") as conn:
        conn.execute("CREATE TABLE existing (value TEXT)")
        conn.execute("INSERT INTO existing VALUES ('preserved')")

    app_test = AppTest.from_file(str(ui_setup)).run()
    assert "Database initialization or validation failed" in app_test.error[0].value
    with sqlite3.connect(tmp_path / "test.db") as conn:
        assert conn.execute("SELECT value FROM existing").fetchone()[0] == "preserved"
        assert (
            conn.execute(
                "SELECT name FROM sqlite_schema WHERE name = 'records'"
            ).fetchone()
            is None
        )


def test_ui_failed_seed_can_be_retried(ui_setup, tmp_path, spec_file):
    from streamlit.testing.v1 import AppTest

    contract, save = spec_file
    samples = contract["components"]["schemas"]["TestRecord"]["x-sample-data"]
    samples.append({})
    save()
    app_test = AppTest.from_file(str(ui_setup)).run()
    assert "Missing required column" in app_test.error[0].value
    assert not (tmp_path / "test.db").exists()
    assert not list(tmp_path.glob(".test.db.*"))

    samples.pop()
    save()
    app_test.run()
    assert not app_test.error
    with sqlite3.connect(tmp_path / "test.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1


def test_initialization_does_not_overwrite_concurrent_database(
    monkeypatch, tmp_path, spec_file
):
    _, save = spec_file
    save()
    database = tmp_path / "test.db"
    monkeypatch.setattr(utils, "DATABASE_URL", str(database))

    def create_concurrent_database(source, destination):
        with sqlite3.connect(destination) as conn:
            schema.initialize_schema(conn)
            conn.execute("INSERT INTO records (name) VALUES ('Concurrent')")
        raise FileExistsError

    monkeypatch.setattr(utils.os, "link", create_concurrent_database)
    utils.init_missing_db()
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT name FROM records").fetchall() == [("Concurrent",)]
    assert not list(tmp_path.glob(".test.db.*"))
