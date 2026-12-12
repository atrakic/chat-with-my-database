import os
import runpy
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import utils
from src.api import app
from src.cli import load_samples


def test_direct_execution_starts_server(monkeypatch):
    api_path = Path(__file__).resolve().parents[1] / "src" / "api.py"
    monkeypatch.syspath_prepend(str(api_path.parent))
    run = MagicMock()
    monkeypatch.setattr("uvicorn.run", run)

    namespace = runpy.run_path(str(api_path), run_name="__main__")

    run.assert_called_once_with(namespace["app"], host="127.0.0.1", port=8000)


@pytest.fixture
def api_setup(monkeypatch, tmp_path):
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    utils.init_db()
    load_samples()
    with utils.get_db() as conn:
        conn.execute("CREATE TABLE departments (name TEXT, location TEXT)")
        conn.execute("INSERT INTO departments VALUES ('Engineering', 'Sarajevo')")
        conn.commit()
    with TestClient(app) as client:
        yield client


def test_ai_query_uses_all_table_schemas(api_setup, monkeypatch):
    monkeypatch.setattr(utils, "OpenAIChatModel", MagicMock())
    agent = MagicMock()
    agent.return_value.run = AsyncMock(
        return_value=SimpleNamespace(
            output=utils.MyModel(
                sql_query="SELECT e.name, d.location FROM employees e "
                "JOIN departments d ON e.department = d.name"
            )
        )
    )
    monkeypatch.setattr(utils, "Agent", agent)

    response = api_setup.post(
        "/v1/ai/query",
        headers={"Authorization": "Bearer test-token"},
        json={"question": "Where do employees work?"},
    )

    assert response.status_code == 200
    assert response.json() == [{"name": "John Smith", "location": "Sarajevo"}]
    prompt = agent.call_args.kwargs["system_prompt"]
    assert "CREATE TABLE departments" in prompt
    assert 'CREATE TABLE "employees"' in prompt


@pytest.mark.parametrize("authorization", [None, "Bearer wrong-token"])
def test_ai_query_requires_token(api_setup, authorization):
    headers = {"Authorization": authorization} if authorization else {}
    response = api_setup.post(
        "/v1/ai/query", headers=headers, json={"question": "Show employees"}
    )
    assert response.status_code == 401


def test_generated_token_is_printed_and_authenticates(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("API_BEARER_TOKEN", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    utils.init_db()
    monkeypatch.setattr("src.api.process_agent", lambda question, conn: [])
    with TestClient(app) as client:
        output = capsys.readouterr().out
        token = output.strip().removeprefix("Generated API bearer token: ")
        assert output.startswith("Generated API bearer token: ")
        assert len(token) >= 32
        for _ in range(2):
            response = client.post(
                "/v1/ai/query",
                headers={"Authorization": f"Bearer {token}"},
                json={"question": "Show employees"},
            )
            assert response.status_code == 200
        assert capsys.readouterr().out == ""


def test_configured_token_is_not_printed(monkeypatch, capsys):
    monkeypatch.setenv("API_BEARER_TOKEN", "configured-token")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with TestClient(app) as client:
        assert capsys.readouterr().out == ""
        response = client.post(
            "/v1/ai/query",
            headers={"Authorization": "Bearer configured-token"},
            json={"question": "Show employees"},
        )
        assert response.status_code == 503
        assert response.json()["detail"] == "OpenAI API key is not configured."


def test_ai_query_reports_agent_errors(api_setup, monkeypatch):
    monkeypatch.setattr("src.api.process_agent", lambda question, conn: "Agent failed")
    response = api_setup.post(
        "/v1/ai/query",
        headers={"Authorization": "Bearer test-token"},
        json={"question": "Show employees"},
    )
    assert response.status_code == 502
    assert response.json()["detail"] == "Agent failed"


def test_ai_query_reports_model_errors(api_setup, monkeypatch):
    monkeypatch.setattr(utils, "OpenAIChatModel", MagicMock())
    agent = MagicMock()
    agent.return_value.run = AsyncMock(side_effect=utils.AgentRunError("model failed"))
    monkeypatch.setattr(utils, "Agent", agent)

    response = api_setup.post(
        "/v1/ai/query",
        headers={"Authorization": "Bearer test-token"},
        json={"question": "Show employees"},
    )
    assert response.status_code == 502
    assert response.json()["detail"] == "Error processing input: model failed"


def test_ai_query_does_not_hide_unexpected_errors(api_setup, monkeypatch):
    monkeypatch.setattr(utils, "OpenAIChatModel", MagicMock())
    agent = MagicMock()
    agent.return_value.run = AsyncMock(side_effect=ValueError("unexpected"))
    monkeypatch.setattr(utils, "Agent", agent)

    with pytest.raises(ValueError, match="unexpected"):
        api_setup.post(
            "/v1/ai/query",
            headers={"Authorization": "Bearer test-token"},
            json={"question": "Show employees"},
        )


def test_query_execution_blocks_writes_and_restores_connection():
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE items (value INTEGER)")

        def write_item() -> int:
            conn.execute("INSERT INTO items VALUES (1)")
            return 1

        conn.create_function("write_item", 0, write_item)
        with pytest.raises(sqlite3.OperationalError):
            utils._execute_sql("SELECT write_item()", conn)
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 0
        conn.execute("INSERT INTO items VALUES (2)")
