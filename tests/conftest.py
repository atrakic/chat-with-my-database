import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src import schema


@pytest.fixture
def spec_file(monkeypatch, tmp_path):
    contract = schema.load_contract()
    schemas = contract["components"]["schemas"]
    contract["components"]["schemas"] = {
        name: model for name, model in schemas.items() if "x-table" not in model
    }
    contract["components"]["schemas"]["TestRecord"] = {
        "type": "object",
        "x-table": "records",
        "required": ["id", "name"],
        "properties": {
            "id": {
                "type": "integer",
                "x-primary-key": True,
                "x-autoincrement": True,
            },
            "name": {"type": "string"},
        },
        "x-sample-data": [{"id": 1, "name": "Example"}],
    }
    path = tmp_path / "openspec.yml"
    monkeypatch.setattr(schema, "SPEC_PATH", path)

    def save():
        path.write_text(yaml.safe_dump(contract, sort_keys=False), encoding="utf-8")

    return contract, save
