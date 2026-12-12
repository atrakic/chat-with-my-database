import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import utils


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
