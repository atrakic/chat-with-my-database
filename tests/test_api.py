import os
import sys

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import utils
from src.api import app
from src.cli import load_samples


def test_ai_query(monkeypatch, tmp_path):
    database_path = tmp_path / "api_database.db"
    monkeypatch.setattr(utils, "DATABASE_URL", str(database_path))
    monkeypatch.setenv("API_BEARER_TOKEN", "test-token")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(
        "src.api.process_agent",
        lambda question, conn, *, api_key=None: [
            dict(row) for row in conn.execute("SELECT * FROM employees")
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
    assert len(response.json()) == 5
