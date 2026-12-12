import os
import sys

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import utils  # noqa: E402
from src.api import app  # noqa: E402


def test_read_employees(monkeypatch, tmp_path):
    database_path = tmp_path / "api_database.db"
    monkeypatch.setattr(utils, "DATABASE_URL", str(database_path))

    utils.init_db()

    with TestClient(app) as client:
        response = client.get("/employees")

    assert response.status_code == 200
    employees = response.json()
    assert len(employees) >= 5
