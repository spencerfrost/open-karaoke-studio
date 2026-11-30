"""lrc_offset_apply_min_gain

A swept LRC shift now waits to be applied only when it gains at least 0.07
(APPLY_MIN_GAIN in services/lrc_offset_layer.py, set by ear). Shifts already
waiting with less stop waiting: the pending shift is cleared and the layer
says why ("gain_below_apply"). Its scores and answers are kept.

Revision ID: 66cb55dad10f
Revises: a3d7f1c9e2b4
Create Date: 2026-11-30 18:00:00.000000

"""

import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "66cb55dad10f"
down_revision: Union[str, None] = "a3d7f1c9e2b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The value at the time of this migration, not imported: the app's may change.
APPLY_MIN_GAIN = 0.07


def upgrade() -> None:
    """Stop the waiting shifts that gain less than APPLY_MIN_GAIN."""
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, lrc_offset_sweep FROM songs "
            "WHERE lrc_offset_pending_shift IS NOT NULL"
        )
    ).fetchall()
    for song_id, raw in rows:
        try:
            layer = json.loads(raw or "null")
        except ValueError:
            continue
        if not isinstance(layer, dict) or (layer.get("gain") or 0.0) >= APPLY_MIN_GAIN:
            continue
        layer["passes"] = False
        layer["rejection"] = "gain_below_apply"
        layer.pop("shifted", None)
        conn.execute(
            sa.text(
                "UPDATE songs SET lrc_offset_sweep = :layer, "
                "lrc_offset_pending_shift = NULL WHERE id = :id"
            ),
            {"layer": json.dumps(layer), "id": song_id},
        )


def downgrade() -> None:
    """Nothing to undo: the cleared shifts come back by sweeping again."""
