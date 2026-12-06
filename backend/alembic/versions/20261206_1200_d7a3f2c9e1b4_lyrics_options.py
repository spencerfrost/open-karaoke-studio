"""lyrics_options

Every copy of a song's lyrics a search finds is kept as an option, with its
confidence and timing, so the best can be shown and people can switch to
another while the song plays. songs.lyrics_option_id names the one on screen.
Each switch is recorded in lyrics_option_picks.

Existing songs get options the next time their lyrics are looked up.

Revision ID: d7a3f2c9e1b4
Revises: c4e9a1d3b7f2
Create Date: 2026-12-06 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d7a3f2c9e1b4"
down_revision: Union[str, None] = "c4e9a1d3b7f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "song_lyrics_options",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "song_id",
            sa.String(),
            sa.ForeignKey("songs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("words_key", sa.String(), nullable=True),
        sa.Column("listed_duration", sa.Float(), nullable=True),
        sa.Column(
            "matched_video", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("status", sa.String(), nullable=False, server_default="found"),
        sa.Column("drop_reason", sa.String(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0"),
        sa.Column("signals", sa.Text(), nullable=True),
        sa.Column("timing", sa.Text(), nullable=True),
        sa.Column("found_at", sa.DateTime(), nullable=False),
        sa.Column("timed_at", sa.DateTime(), nullable=True),
    )
    op.create_index(
        "ix_song_lyrics_options_song_id", "song_lyrics_options", ["song_id"]
    )
    op.create_index(
        "ix_song_lyrics_options_words_key", "song_lyrics_options", ["words_key"]
    )

    op.create_table(
        "lyrics_option_picks",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "song_id",
            sa.String(),
            sa.ForeignKey("songs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("from_option_id", sa.Integer(), nullable=True),
        sa.Column("to_option_id", sa.Integer(), nullable=False),
        sa.Column("via", sa.String(), nullable=False),
        sa.Column("timing", sa.String(), nullable=False, server_default="found"),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("session_id", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_lyrics_option_picks_song_id", "lyrics_option_picks", ["song_id"]
    )

    op.add_column("songs", sa.Column("lyrics_option_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("songs", "lyrics_option_id")
    op.drop_index("ix_lyrics_option_picks_song_id", table_name="lyrics_option_picks")
    op.drop_table("lyrics_option_picks")
    op.drop_index("ix_song_lyrics_options_words_key", table_name="song_lyrics_options")
    op.drop_index("ix_song_lyrics_options_song_id", table_name="song_lyrics_options")
    op.drop_table("song_lyrics_options")
