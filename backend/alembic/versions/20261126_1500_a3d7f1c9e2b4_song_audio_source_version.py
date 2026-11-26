"""song_audio_source_version

songs.audio_source_version: which version of the downloaded audio a song has
(services/processing_versions.py). Empty for every song so far: the "Re-download
low-quality audio" job reads each song's saved download info and fills it in, downloading
again the songs whose audio came out of a combined video file.

Revision ID: a3d7f1c9e2b4
Revises: f2c8a4d6b1e3
Create Date: 2026-11-26 15:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "a3d7f1c9e2b4"
down_revision: Union[str, None] = "f2c8a4d6b1e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("songs") as batch_op:
        batch_op.add_column(
            sa.Column("audio_source_version", sa.Integer(), nullable=True)
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("songs") as batch_op:
        batch_op.drop_column("audio_source_version")
