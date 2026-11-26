"""
Performance history - the one place a performance_history row is written.

A song counts as sung once it reaches FINISHED_FRACTION of its length. The TV
reports its position every few hundred milliseconds; the first report past the
mark writes the row with finished_at set and links it from the queue item. If
the next song replaces it before then, `/play` writes an unfinished row
instead, which the rotation still counts as a turn taken.
"""

import logging
from typing import Optional

from sqlalchemy.orm import Session

from app.db.models import KaraokeQueueItem, PerformanceHistory, SessionPlaybackState
from app.utils.clock import utc_now

logger = logging.getLogger(__name__)

FINISHED_FRACTION = 0.9


def _history_row(item: KaraokeQueueItem, finished: bool) -> PerformanceHistory:
    now = utc_now()
    return PerformanceHistory(
        song_id=item.song_id,
        singer_name=item.singer_name,
        session_id=item.session_id,
        performer_id=item.performer_id,
        user_id=item.performer.user_id if item.performer else None,
        performed_at=now,
        finished_at=now if finished else None,
    )


def record_replaced(db: Session, item: KaraokeQueueItem) -> None:
    """The next song is replacing `item`: log it unless it already finished."""
    if item.performance_history_id is not None:
        return
    db.add(_history_row(item, finished=False))


def record_finished_if_due(
    db: Session, playback_state: SessionPlaybackState
) -> Optional[PerformanceHistory]:
    """Log the loaded song as sung if it has reached FINISHED_FRACTION.

    Called on every position report; returns the new row, or None when it isn't
    due or was already logged. The caller commits.
    """
    item_id = playback_state.current_queue_item_id
    duration = playback_state.duration or 0
    current_time = playback_state.current_time or 0
    # /play clears is_ready until the new song reports ready, so a late
    # position report from the song it replaced can't log the new one.
    if item_id is None or duration <= 0 or not playback_state.is_ready:
        return None
    if current_time < duration * FINISHED_FRACTION:
        return None

    item = (
        db.query(KaraokeQueueItem)
        .filter(
            KaraokeQueueItem.id == item_id,
            KaraokeQueueItem.session_id == playback_state.session_id,
        )
        .first()
    )
    if item is None or item.performance_history_id is not None:
        return None

    row = _history_row(item, finished=True)
    db.add(row)
    db.flush()
    item.performance_history_id = row.id
    logger.info(
        "Logged %r by %r as sung in session %s",
        item.song_id,
        item.singer_name,
        item.session_id,
    )
    return row
