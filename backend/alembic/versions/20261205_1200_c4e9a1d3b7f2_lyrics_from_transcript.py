"""lyrics_from_transcript

Songs remember that their lyrics are an AI transcript of the recording, so
guests can be told the words may be wrong. Reports remember it too, so undoing
a report puts it back with the lyrics.

Songs whose word timing still says it came from ASR are flagged. Transcripts
that were already re-timed can't be told apart and stay unflagged.

Revision ID: c4e9a1d3b7f2
Revises: b81e4c2d7f05
Create Date: 2026-12-05 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e9a1d3b7f2"
down_revision: Union[str, None] = "b81e4c2d7f05"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "songs",
        sa.Column(
            "lyrics_from_transcript",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "lyrics_reports",
        sa.Column("reported_lyrics_from_transcript", sa.Boolean(), nullable=True),
    )
    op.execute(
        sa.text(
            "UPDATE songs SET lyrics_from_transcript = true "
            "WHERE word_synced_lyrics LIKE :pattern"
        ).bindparams(pattern='%"lyrics_source": "asr:%')
    )


def downgrade() -> None:
    op.drop_column("lyrics_reports", "reported_lyrics_from_transcript")
    op.drop_column("songs", "lyrics_from_transcript")
