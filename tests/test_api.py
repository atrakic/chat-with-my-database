import os
import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import schema, utils
from src.api import app
from src.cli import load_samples


def test_api_serves_contract():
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


def test_api_rejects_unimplemented_contract_route(spec_file):
    contract, save = spec_file
    contract["paths"]["/v1/unimplemented"] = {
        "get": {"responses": {"200": {"description": "OK"}}}
    }
    save()
    with pytest.raises(ValueError, match="operations do not match"), TestClient(app):
        pass


def test_api_reports_schema_drift_without_changing_data(
    monkeypatch, tmp_path, spec_file
):
    _, save = spec_file
    save()
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    database = tmp_path / "existing.db"
    monkeypatch.setattr(utils, "DATABASE_URL", str(database))
    utils.init_db()
    with sqlite3.connect(database) as conn:
        conn.execute("ALTER TABLE records ADD COLUMN extra TEXT")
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
            "SELECT name FROM pragma_table_info('records') WHERE name = 'extra'"
        ).fetchone()


def test_ai_query(monkeypatch, tmp_path, spec_file):
    _, save = spec_file
    save()
    database_path = tmp_path / "api_database.db"
    monkeypatch.setattr(utils, "DATABASE_URL", str(database_path))
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        "src.api.process_agent",
        lambda question, conn, *, api_key=None: [
            dict(row) for row in conn.execute("SELECT * FROM records")
        ],
    )

    utils.init_db()
    load_samples()

    with TestClient(app) as client:
        response = client.post(
            "/v1/ai/query",
            headers={"Authorization": "Bearer test-token"},
            json={"question": "Show the records"},
        )

    assert response.status_code == 200
    assert response.json() == [{"id": 1, "name": "Example"}]
