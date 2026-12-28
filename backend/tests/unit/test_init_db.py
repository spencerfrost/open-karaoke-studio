"""scripts/init_db.py builds an empty database and migrates any other."""

import importlib.util
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, inspect, text

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "init_db.py"


@pytest.fixture
def init_db():
    spec = importlib.util.spec_from_file_location("init_db", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(init_db, *existing_tables):
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        for table in existing_tables:
            connection.execute(text(f"create table {table} (id integer)"))
    with (
        patch.object(init_db, "engine", engine),
        patch.object(init_db, "command") as alembic,
    ):
        init_db.main()
    return inspect(engine).get_table_names(), alembic


@pytest.mark.parametrize("left_behind", [(), ("jobs",)])
def test_an_empty_database_is_built_and_marked_current(init_db, left_behind):
    tables, alembic = _run(init_db, *left_behind)

    assert {"songs", "users", "jobs"} <= set(tables)
    assert alembic.stamp.call_args.args[1] == "head"
    alembic.upgrade.assert_not_called()


def test_a_database_in_use_is_migrated(init_db):
    tables, alembic = _run(init_db, "songs", "alembic_version")

    assert set(tables) == {"songs", "alembic_version"}
    assert alembic.upgrade.call_args.args[1] == "head"
    alembic.stamp.assert_not_called()
