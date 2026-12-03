"""playback_started_and_turn_undo

A song that never starts (its audio failed to load, or it was skipped during
the count) gives its turn back. The playback state remembers whether the loaded
song has played, and the pointer before and after /play recorded its turn.

Existing rows count as played, so a song playing during the deploy keeps its
turn and its history row.

Revision ID: b81e4c2d7f05
Revises: 66cb55dad10f
Create Date: 2026-12-03 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b81e4c2d7f05"
down_revision: Union[str, None] = "66cb55dad10f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "session_playback_states",
        sa.Column("started", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "session_playback_states",
        sa.Column("turn_before_play_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "session_playback_states",
        sa.Column("turn_after_play_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_session_playback_states_turn_before_play_id",
        "session_playback_states",
        "session_performers",
        ["turn_before_play_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_session_playback_states_turn_after_play_id",
        "session_playback_states",
        "session_performers",
        ["turn_after_play_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_session_playback_states_turn_after_play_id",
        "session_playback_states",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_session_playback_states_turn_before_play_id",
        "session_playback_states",
        type_="foreignkey",
    )
    op.drop_column("session_playback_states", "turn_after_play_id")
    op.drop_column("session_playback_states", "turn_before_play_id")
    op.drop_column("session_playback_states", "started")
