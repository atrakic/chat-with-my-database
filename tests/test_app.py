import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import utils


def test_init_db(monkeypatch, tmp_path, spec_file):
    _, save = spec_file
    save()
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    utils.init_db()
    with utils.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
