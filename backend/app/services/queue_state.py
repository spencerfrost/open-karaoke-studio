"""
The queue payload - one builder for REST and the session WebSocket.

`GET /api/karaoke-queue` returns it, and every `queue_updated` broadcast sends
it, so the TV sees the same queue whichever path delivered it. Its own module
because it needs both `queue_ordering` (the order) and `turn_service` (the
turn), and `turn_service` already builds on `queue_ordering`.
"""

from typing import Optional

from sqlalchemy.orm import Session

from app.db.models import DbSong, KaraokeQueueItem, SessionPlaybackState
from app.schemas.queue import (
    QueueItemResponse,
    QueueStateResponse,
    SongInfo,
    TurnResponse,
)
from app.services.queue_ordering import get_ordered_queue_items
from app.services.turn_service import compute_turn, serialize_turn


def song_to_info(song: DbSong) -> SongInfo:
    """Convert database song to SongInfo"""
    if song.album_id and song.album_rel and song.album_rel.cover_path:
        cover_art = f"/api/albums/{song.album_id}/cover"
    elif song.thumbnail_path:
        cover_art = f"/api/songs/{song.id}/thumbnail"
    else:
        cover_art = None
    return SongInfo(
        id=song.id,
        title=song.title,
        artist=song.artist,
        album=song.album,
        duration=song.duration,
        coverArt=cover_art,
        syncedLyrics=song.synced_lyrics,
        plainLyrics=song.plain_lyrics,
    )


def queue_item_to_response(
    item: KaraokeQueueItem,
    position_override: Optional[int] = None,
) -> QueueItemResponse:
    """Convert queue item to response model"""
    return QueueItemResponse(
        id=item.id,
        songId=item.song_id,
        singer=item.singer_name,
        performerId=item.performer_id,
        position=position_override if position_override is not None else item.position,
        addedAt=item.created_at.isoformat() if item.created_at else None,
        song=song_to_info(item.song),
    )


def build_queue_state(db: Session, session_code: str) -> QueueStateResponse:
    """Build explicit queue state (current + upcoming)."""
    playback_state = (
        db.query(SessionPlaybackState)
        .filter(SessionPlaybackState.session_id == session_code)
        .first()
    )

    queue_items = get_ordered_queue_items(db, session_code)

    queue_items_by_id = {item.id: item for item in queue_items}

    current_item: Optional[KaraokeQueueItem] = None
    if playback_state and playback_state.current_queue_item_id:
        candidate = queue_items_by_id.get(playback_state.current_queue_item_id)
        if candidate and candidate.song:
            current_item = candidate

    upcoming_items = [
        item
        for item in queue_items
        if item.song and (current_item is None or item.id != current_item.id)
    ]

    upcoming_responses = [
        queue_item_to_response(item, position_override=idx)
        for idx, item in enumerate(upcoming_items, start=1)
    ]
    current_response = (
        queue_item_to_response(current_item, position_override=0)
        if current_item
        else None
    )

    items = [current_response] if current_response else []
    items.extend(upcoming_responses)

    return QueueStateResponse(
        current=current_response,
        upcoming=upcoming_responses,
        items=items,
        turn=TurnResponse(**serialize_turn(compute_turn(db, session_code))),
    )
