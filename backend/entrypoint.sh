#!/bin/bash
set -e

# Wait for Postgres to be ready
echo "Waiting for postgres..."
while ! pg_isready -h postgres -p 5432 -U ${POSTGRES_USER:-karaoke_user} > /dev/null 2> /dev/null; do
  sleep 1
done

echo "PostgreSQL started"

# Build an empty database or run the alembic migrations, unless the database is ahead of this code: a rollback
# to an older image after a newer one migrated. Upgrading would fail on the
# revision this image doesn't know, so start on the newer schema instead.
set +e
python scripts/db_ahead_of_code.py
revision_check=$?
set -e
case $revision_check in
  0)
    echo "Running database migrations..."
    python scripts/init_db.py
    echo "Migrations complete"
    ;;
  3)
    echo "Rolled back to older code; starting without migrating"
    ;;
  *)
    exit $revision_check
    ;;
esac

# Start the application
exec "$@"
