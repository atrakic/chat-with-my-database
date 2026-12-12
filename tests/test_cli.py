import os
import subprocess
import sys

import pytest

from src import cli, utils


def test_cli_without_arguments_shows_help(tmp_path):
    database = tmp_path / "test.db"
    env = {**os.environ, "DATABASE_URL": str(database)}
    command = [sys.executable, "-m", "src.cli"]
    result = subprocess.run(
        command, env=env, capture_output=True, text=True, check=True
    )
    help_result = subprocess.run(
        [*command, "--help"], env=env, capture_output=True, text=True, check=True
    )
    assert result.stdout == help_result.stdout
    assert "init-db" in result.stdout and "api" in result.stdout
    assert not result.stderr
    assert not database.exists()


def test_cli_supports_schema_defined_tables(monkeypatch, tmp_path, spec_file):
    contract, save = spec_file
    contract["components"]["schemas"] = {
        "Product": {
            "type": "object",
            "x-table": "products",
            "x-sample-data": [{"sku": "sample", "price": 5}],
            "required": ["sku", "price"],
            "properties": {"sku": {"type": "string"}, "price": {"type": "number"}},
        },
        "Catalog": {
            "type": "object",
            "x-table": "catalog",
            "required": ["price"],
            "properties": {"price": {"type": "string"}},
        },
    }
    save()
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))

    monkeypatch.setattr(sys, "argv", ["cli", "init-db"])
    cli.main()
    monkeypatch.setattr(sys, "argv", ["cli", "load-samples"])
    cli.main()
    cli.main()
    monkeypatch.setattr(
        sys, "argv", ["cli", "insert", "products", "--sku", "p1", "--price", "9.5"]
    )
    cli.main()
    monkeypatch.setattr(sys, "argv", ["cli", "insert", "catalog", "--price", "free"])
    cli.main()
    with utils.get_db() as conn:
        assert [
            tuple(row) for row in conn.execute("SELECT sku, price FROM products")
        ] == [("sample", 5.0), ("p1", 9.5)]
        assert [tuple(row) for row in conn.execute("SELECT * FROM catalog")] == [
            ("free",)
        ]

    del contract["components"]["schemas"]["Catalog"]
    save()
    monkeypatch.setattr(sys, "argv", ["cli", "insert", "--sku", "p2", "--price", "10"])
    cli.main()
    with utils.get_db() as conn:
        assert [row["sku"] for row in conn.execute("SELECT sku FROM products")] == [
            "sample",
            "p1",
            "p2",
        ]


@pytest.mark.parametrize("samples", [None, []])
def test_optional_sample_loading_skips_absent_rows(
    monkeypatch, tmp_path, capsys, samples, spec_file
):
    contract, save = spec_file
    record = contract["components"]["schemas"]["TestRecord"]
    if samples is None:
        del record["x-sample-data"]
    else:
        record["x-sample-data"] = samples
    save()
    monkeypatch.setattr(utils, "DATABASE_URL", str(tmp_path / "test.db"))
    utils.init_db()

    monkeypatch.setattr(sys, "argv", ["cli", "load-samples"])
    with pytest.raises(SystemExit):
        cli.main()
    assert "No sample data declared" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["cli", "load-samples", "--if-present"])
    cli.main()
    assert "No sample data declared; skipping." in capsys.readouterr().out
