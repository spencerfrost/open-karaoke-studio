"""
Bring the database to the current schema: `python scripts/init_db.py`.

An empty database is built from the models and stamped as up to date, because
the oldest migrations assume tables that existed before Alembic did and can't
run from nothing. Any other database gets `alembic upgrade head`.
"""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import inspect  # noqa: E402

from app.db.database import engine  # noqa: E402
from app.db.models import Base  # noqa: E402


def main() -> None:
    alembic_config = Config(str(BACKEND_DIR / "alembic.ini"))
    tables = inspect(engine).get_table_names()
    # A set-up that failed before this script existed can have left "jobs" behind.
    if set(tables) - {"jobs"}:
        command.upgrade(alembic_config, "head")
        return
    Base.metadata.create_all(engine)
    command.stamp(alembic_config, "head")
    print("Empty database: created the current schema.")


if __name__ == "__main__":
    main()
