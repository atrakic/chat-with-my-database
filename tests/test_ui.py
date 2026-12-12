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
from src.api import app


@pytest.fixture
def ui_setup(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setitem(sys.modules, "utils", utils)
    monkeypatch.setattr("dotenv.load_dotenv", lambda: False)
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    return Path(__file__).resolve().parents[1] / "src" / "ui.py"


def test_process_agent_uses_explicit_session_key(monkeypatch):
    provider = MagicMock()
    model = MagicMock()
    agent = MagicMock()
    agent.return_value.run = AsyncMock(
        return_value=SimpleNamespace(
            output=utils.MyModel(sql_query="SELECT 1 AS value")
        )
    )
    monkeypatch.setattr(utils, "OpenAIProvider", provider)
    monkeypatch.setattr(utils, "OpenAIChatModel", model)
    monkeypatch.setattr(utils, "Agent", agent)

    with sqlite3.connect(":memory:") as conn:
        utils.init_db(conn)
        result = utils.process_agent("one", conn, api_key="session-key")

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
