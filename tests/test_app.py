import os
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import utils


def test_init_db(monkeypatch, tmp_path):
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    utils.init_db()
    with utils.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 0


@pytest.mark.skipif(
    not os.getenv("OPENAI_API_KEY"),
    reason="OPENAI_API_KEY not set",
)
def test_process_agent_returns_sql():
    result = utils.process_agent("show all employees")
    assert isinstance(result, list)
    assert result
    assert "name" in result[0]
