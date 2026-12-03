"""
The queue as it goes to clients, over REST and the session WebSocket alike.

Both paths send `services.queue_state.build_queue_state`, so these models are
the one shape of a queue payload.
"""

from typing import List, Optional

from pydantic import BaseModel, Field


class SongInfo(BaseModel):
    """Song information for queue items"""

    id: str
    title: str
    artist: str
    album: Optional[str] = None
    duration: Optional[float] = None
    coverArt: Optional[str] = None
    syncedLyrics: Optional[str] = None
    plainLyrics: Optional[str] = None


class QueueItemResponse(BaseModel):
    """Response model for a queue item"""

    id: int
    songId: str
    singer: str
    # The roster seat this song belongs to. A phone matches the current item's
    # against its own seat to open its controls when its song starts. Null only
    # for rows that predate the roster and never had one backfilled.
    performerId: Optional[int] = None
    position: int
    addedAt: Optional[str] = None
    song: SongInfo


class TurnPerformer(BaseModel):
    """A performer as the turn payload names them."""

    id: int
    name: str


class TurnResponse(BaseModel):
    """Whose turn it is, as the handoff screen renders it.

    `itemId` points into `upcoming` rather than repeating the item: the body is
    already in the same payload.
    """

    kind: str
    performerId: Optional[int] = None
    performerName: Optional[str] = None
    itemId: Optional[int] = None
    circle: List[TurnPerformer] = Field(default_factory=list)


class QueueStateResponse(BaseModel):
    """The whole queue: what's loaded, what's next, and whose turn it is."""

    current: Optional[QueueItemResponse] = None
    upcoming: List[QueueItemResponse]
    items: List[QueueItemResponse]
    turn: TurnResponse
