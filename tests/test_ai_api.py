import os
import runpy
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import sqlite_agent as ai_agent
from src import utils
from src.api import app
from src.cli import load_samples


def test_module_execution_starts_server(monkeypatch):
    run = MagicMock()
    monkeypatch.setattr("uvicorn.run", run)
    monkeypatch.delitem(sys.modules, "src.api", raising=False)

    namespace = runpy.run_module("src.api", run_name="__main__")

    run.assert_called_once_with(namespace["app"], host="127.0.0.1", port=8000)


@pytest.fixture
def api_setup(monkeypatch, tmp_path, spec_file):
    _, save = spec_file
    save()
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    utils.init_db()
    load_samples()
    with utils.get_db() as conn:
        conn.execute("CREATE TABLE details (record_id INTEGER, label TEXT)")
        conn.execute("INSERT INTO details VALUES (1, 'Detail')")
        conn.commit()
    with TestClient(app) as client:
        yield client


def test_ai_query_uses_all_table_schemas(api_setup, monkeypatch):
    monkeypatch.setattr(ai_agent, "OpenAIChatModel", MagicMock())
    agent = MagicMock()
    agent.return_value.run = AsyncMock(
        return_value=SimpleNamespace(
            output=ai_agent.MyModel(
                sql_query="SELECT r.name, d.label FROM records r "
                "JOIN details d ON r.id = d.record_id"
            )
        )
    )
    monkeypatch.setattr(ai_agent, "Agent", agent)

    response = api_setup.post(
        "/v1/ai/query",
        headers={"Authorization": "Bearer test-token"},
        json={"question": "Show records and details"},
    )

    assert response.status_code == 200
    assert response.json() == [{"name": "Example", "label": "Detail"}]
    prompt = agent.call_args.kwargs["system_prompt"]
    assert "CREATE TABLE details" in prompt
    assert 'CREATE TABLE "records"' in prompt


@pytest.mark.parametrize("authorization", [None, "Bearer wrong-token"])
def test_ai_query_requires_token(api_setup, authorization):
    headers = {"Authorization": authorization} if authorization else {}
    response = api_setup.post(
        "/v1/ai/query", headers=headers, json={"question": "Show records"}
    )
    assert response.status_code == 401


def test_ai_query_uses_each_request_key_without_changing_server_key(
    api_setup, monkeypatch
):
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

    for key in ("first-user-key", "second-user-key", None):
        headers = {"Authorization": "Bearer test-token"}
        if key:
            headers["X-OpenAI-Key"] = key
        response = api_setup.post(
            "/v1/ai/query", headers=headers, json={"question": "Show data"}
        )
        assert response.status_code == 200
        assert response.json() == [{"value": 1}]

    assert [call.kwargs["api_key"] for call in provider.call_args_list] == [
        "first-user-key",
        "second-user-key",
    ]
    assert "provider" not in model.call_args_list[-1].kwargs
    assert os.environ["OPENAI_API_KEY"] == "test-key"


def test_ai_query_accepts_user_key_without_server_key(api_setup, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY")
    process_agent = MagicMock(return_value=[])
    monkeypatch.setattr("src.api.process_agent", process_agent)
    response = api_setup.post(
        "/v1/ai/query",
        headers={"Authorization": "Bearer test-token", "X-OpenAI-Key": "user-key"},
        json={"question": "Show data"},
    )
    assert response.status_code == 200
    assert process_agent.call_args.kwargs["api_key"] == "user-key"


@pytest.mark.parametrize("key", ["", "   "])
def test_ai_query_rejects_blank_user_key(api_setup, key, monkeypatch):
    process_agent = MagicMock()
    monkeypatch.setattr("src.api.process_agent", process_agent)
    response = api_setup.post(
        "/v1/ai/query",
        headers={"Authorization": "Bearer test-token", "X-OpenAI-Key": key},
        json={"question": "Show data"},
    )
    assert response.status_code == 422
    process_agent.assert_not_called()


def test_openapi_documents_optional_user_key(api_setup):
    spec = api_setup.get("/openapi.json").json()
    assert spec["components"]["securitySchemes"]["openAIKey"]["name"] == "X-OpenAI-Key"
    assert spec["paths"]["/v1/ai/query"]["post"]["security"] == [
        {"bearerAuth": [], "openAIKey": []},
        {"bearerAuth": []},
    ]


def test_generated_token_is_printed_and_authenticates(
    monkeypatch, capsys, tmp_path, spec_file
):
    _, save = spec_file
    save()
    monkeypatch.delenv("API_BEARER_TOKEN", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    utils.init_db()
    monkeypatch.setattr(
        "src.api.process_agent", lambda question, conn, *, api_key=None: []
    )
    with TestClient(app) as client:
        output = capsys.readouterr().out
        token = output.strip().removeprefix("Generated API bearer token: ")
        assert output.startswith("Generated API bearer token: ")
        assert len(token) >= 32
        for _ in range(2):
            response = client.post(
                "/v1/ai/query",
                headers={"Authorization": f"Bearer {token}"},
                json={"question": "Show records"},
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
            json={"question": "Show records"},
        )
        assert response.status_code == 503
        assert response.json()["detail"] == "OpenAI API key is not configured."


def test_ai_query_reports_agent_errors(api_setup, monkeypatch):
    monkeypatch.setattr(
        "src.api.process_agent", lambda question, conn, *, api_key=None: "Agent failed"
    )
    response = api_setup.post(
        "/v1/ai/query",
        headers={"Authorization": "Bearer test-token"},
        json={"question": "Show records"},
    )
    assert response.status_code == 502
    assert response.json()["detail"] == "Agent failed"


def test_ai_query_reports_model_errors(api_setup, monkeypatch):
    monkeypatch.setattr(ai_agent, "OpenAIChatModel", MagicMock())
    agent = MagicMock()
    agent.return_value.run = AsyncMock(
        side_effect=ai_agent.AgentRunError("model failed")
    )
    monkeypatch.setattr(ai_agent, "Agent", agent)

    response = api_setup.post(
        "/v1/ai/query",
        headers={"Authorization": "Bearer test-token"},
        json={"question": "Show records"},
    )
    assert response.status_code == 502
    assert response.json()["detail"] == "Error processing input: model failed"


def test_ai_query_does_not_hide_unexpected_errors(api_setup, monkeypatch):
    monkeypatch.setattr(ai_agent, "OpenAIChatModel", MagicMock())
    agent = MagicMock()
    agent.return_value.run = AsyncMock(side_effect=ValueError("unexpected"))
    monkeypatch.setattr(ai_agent, "Agent", agent)

    with pytest.raises(ValueError, match="unexpected"):
        api_setup.post(
            "/v1/ai/query",
            headers={"Authorization": "Bearer test-token"},
            json={"question": "Show records"},
        )


def test_query_execution_blocks_writes_and_restores_connection():
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE items (value INTEGER)")

        def write_item() -> int:
            conn.execute("INSERT INTO items VALUES (1)")
            return 1

        conn.create_function("write_item", 0, write_item)
        with pytest.raises(sqlite3.OperationalError):
            ai_agent._execute_sql("SELECT write_item()", conn)
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 0
        conn.execute("INSERT INTO items VALUES (2)")
