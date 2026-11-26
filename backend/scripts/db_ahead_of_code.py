"""Exit 3 if the database is at a migration revision this code doesn't know.

After a rollback, the older image starts against a database that a newer image
already migrated. `alembic upgrade head` would fail on the unknown revision and
the container would never start, so entrypoint.sh skips migrating on exit 3.
Migrations only add nullable or defaulted columns, so the older code runs fine on
the newer schema.

Exit 0: the database is one this code knows (at or behind its head). The answer
is the exit code, not output: app logging writes to stdout.
"""

import sys
from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from app.config import get_config

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"
DATABASE_AHEAD = 3


def main() -> int:
    script = ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))
    known = {revision.revision for revision in script.walk_revisions()}

    engine = create_engine(get_config().DATABASE_URL)
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_heads()
    finally:
        engine.dispose()

    unknown = [rev for rev in current if rev not in known]
    if unknown:
        print(
            f"Database is at {' '.join(unknown)}, newer than this code",
            file=sys.stderr,
        )
        return DATABASE_AHEAD
    return 0


if __name__ == "__main__":
    sys.exit(main())
