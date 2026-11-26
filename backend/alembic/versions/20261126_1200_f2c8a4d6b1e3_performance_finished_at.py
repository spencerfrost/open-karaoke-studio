"""performance_finished_at

A song counts as sung once it reaches 90% of its length. finished_at marks
the rows that did; karaoke_queue.performance_history_id stops the next
song's load from writing a second row for it. Rows from before this can't be
told apart, so they count as finished.

Revision ID: f2c8a4d6b1e3
Revises: e5b1c7d9a3f6
Create Date: 2026-11-26 12:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "f2c8a4d6b1e3"
down_revision: Union[str, None] = "e5b1c7d9a3f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("performance_history") as batch_op:
        batch_op.add_column(sa.Column("finished_at", sa.DateTime(), nullable=True))
    op.execute("UPDATE performance_history SET finished_at = performed_at")

    with op.batch_alter_table("karaoke_queue") as batch_op:
        batch_op.add_column(
            sa.Column("performance_history_id", sa.Integer(), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_karaoke_queue_performance_history_id",
            "performance_history",
            ["performance_history_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("karaoke_queue") as batch_op:
        batch_op.drop_constraint(
            "fk_karaoke_queue_performance_history_id", type_="foreignkey"
        )
        batch_op.drop_column("performance_history_id")
    with op.batch_alter_table("performance_history") as batch_op:
        batch_op.drop_column("finished_at")
