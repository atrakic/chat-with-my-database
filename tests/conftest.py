import json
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


@pytest.fixture
def relational_spec(spec_file, tmp_path):
    contract, save = spec_file
    contract["components"]["schemas"] = {
        "Group": {
            "type": "object",
            "x-table": "groups",
            "x-sample-data-file": "sample.json",
            "x-unique": [["name"]],
            "required": ["id", "name"],
            "properties": {
                "id": {
                    "type": "integer",
                    "x-primary-key": True,
                    "x-autoincrement": True,
                },
                "name": {"type": "string"},
            },
        },
        "Record": {
            "type": "object",
            "x-table": "records",
            "x-sample-data-file": "sample.json",
            "required": ["id", "name", "group_id"],
            "properties": {
                "id": {
                    "type": "integer",
                    "x-primary-key": True,
                    "x-autoincrement": True,
                },
                "name": {"type": "string"},
                "group_id": {
                    "type": "integer",
                    "x-foreign-key": {"table": "groups", "column": "id"},
                },
            },
        },
    }
    (tmp_path / "sample.json").write_text(
        json.dumps(
            {
                "groups": [{"name": "First"}, {"name": "Second"}],
                "records": [
                    {"name": "Example", "group_id": {"$ref": {"name": "First"}}}
                ],
            }
        ),
        encoding="utf-8",
    )
    save()
    return contract, save
