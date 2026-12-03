"""Turn service - whose turn it is, and everything that moves it.

Rotation is a fixed circle of seats and a pointer (`session.turn_performer_id`)
to whose turn it is. The pointer is stored, not derived: it is the only source
of truth for the turn, so nothing else can disagree with it.

`queue_ordering` is the read side - the circle, the holder, the play order.
This module answers the handoff screen's question (*whose turn is it, and do
they have a song?*) and owns every write that moves the pointer: a song
starting, skip, add performer, remove and undo. `compute_turn` runs on every
queue GET and broadcast, so it never writes.

"The queue is empty" is not a state. It is one reading of the same question:
it is Sarah's turn with nothing in her slot.
"""

import logging
from typing import List, NamedTuple, Optional

from sqlalchemy.orm import Session

from app.db.models import (
    KaraokeQueueItem,
    KaraokeSession,
    PerformanceHistory,
    SessionPerformer,
    SessionPlaybackState,
)
from app.services import queue_ordering

logger = logging.getLogger(__name__)

# The pointer is on someone with nothing queued: they walk up and pick.
KIND_EMPTY_SEAT = "empty_seat"
# The turn belongs to a queued item.
KIND_QUEUED = "queued"
# Nobody is up: an empty roster, or append mode with an empty queue.
KIND_OPEN = "open"


class Turn(NamedTuple):
    """Who is up next, what they are singing, and the circle behind them."""

    kind: str
    performer: Optional[SessionPerformer]
    item: Optional[KaraokeQueueItem]
    # Active performers in seat order, starting at the holder. Empty in append
    # mode, where there is no circle to draw.
    circle: List[SessionPerformer]

    @property
    def display_name(self) -> Optional[str]:
        """The name to put on screen.

        Falls back to the queue row's `singer_name` for items that predate the
        roster and never got a `performer_id` backfilled.
        """
        if self.performer is not None:
            return self.performer.name
        if self.item is not None:
            return self.item.singer_name
        return None


def _from_holder(
    circle: List[SessionPerformer], holder: Optional[SessionPerformer]
) -> List[SessionPerformer]:
    if holder is None or holder not in circle:
        return circle
    index = circle.index(holder)
    return circle[index:] + circle[:index]


def compute_turn(db: Session, session_id: str) -> Turn:
    """Whose turn it is right now.

    Rotation: a bumped song if there is one, else the pointer's performer - with
    their first song, or an empty seat if they have none. The screen names them
    and waits; nobody else's song jumps in.
    Append: the head of the queue, or open.
    """
    session = (
        db.query(KaraokeSession).filter(KaraokeSession.session_id == session_id).first()
    )
    if session is None:
        return Turn(KIND_OPEN, None, None, [])

    current_item_id = (
        db.query(SessionPlaybackState.current_queue_item_id)
        .filter(SessionPlaybackState.session_id == session_id)
        .scalar()
    )
    ordered = queue_ordering.get_ordered_queue_items(db, session_id)
    upcoming = [item for item in ordered if item.id != current_item_id]

    if session.queue_order_mode != "rotation":
        if upcoming:
            head = upcoming[0]
            return Turn(KIND_QUEUED, head.performer, head, [])
        return Turn(KIND_OPEN, None, None, [])

    circle = queue_ordering.get_circle(db, session)
    holder = queue_ordering.holder_in(db, session, circle)
    ribbon = _from_holder(circle, holder)

    # The projection already put a live bump first, and dropped one that is
    # hidden or already playing - so "first upcoming is the bumped id" is the
    # whole check.
    if (
        session.bumped_item_id is not None
        and upcoming
        and upcoming[0].id == session.bumped_item_id
    ):
        bumped = upcoming[0]
        return Turn(KIND_QUEUED, bumped.performer, bumped, ribbon)

    if holder is not None:
        theirs = next(
            (item for item in upcoming if item.performer_id == holder.id), None
        )
        if theirs is not None:
            return Turn(KIND_QUEUED, holder, theirs, ribbon)
        return Turn(KIND_EMPTY_SEAT, holder, None, ribbon)

    # No circle, but songs from rows that predate the roster.
    if upcoming:
        head = upcoming[0]
        return Turn(KIND_QUEUED, head.performer, head, ribbon)

    return Turn(KIND_OPEN, None, None, ribbon)


def serialize_turn(turn: Turn) -> dict:
    """The turn as it goes over REST and the WebSocket.

    Carries the item's *id* rather than the item, because the item body is
    already in `upcoming[0]` of the same payload. A third copy of the song
    serializer is exactly the drift that `build_queue_state` and
    `get_current_queue_state` are already known for.
    """
    return {
        "kind": turn.kind,
        "performerId": turn.performer.id if turn.performer else None,
        "performerName": turn.display_name,
        "itemId": turn.item.id if turn.item else None,
        "circle": [{"id": p.id, "name": p.name} for p in turn.circle],
    }


# ---------------------------------------------------------------------------
# Moving the pointer
# ---------------------------------------------------------------------------


def advance_pointer(db: Session, session: KaraokeSession) -> None:
    """Move the turn to the next active seat, wrapping at the end of the lap."""
    circle = queue_ordering.get_circle(db, session)
    holder = queue_ordering.holder_in(db, session, circle)
    if holder is None:
        session.turn_performer_id = None
        return
    _point_after(session, circle, holder)


def _point_after(
    session: KaraokeSession,
    circle: List[SessionPerformer],
    performer: SessionPerformer,
) -> None:
    index = circle.index(performer) + 1
    session.turn_performer_id = circle[index % len(circle)].id


def _has_sung(
    db: Session, session: KaraokeSession, performer: SessionPerformer
) -> bool:
    """Whether `performer` has had a song in this session.

    Any history row counts, finished or not: a song stopped halfway was still
    their turn. A song that didn't finish is only written when the *next* song
    starts, so the caller must have added the previous song's row first; it is
    flushed here so the query sees it.
    """
    db.flush()
    return (
        db.query(PerformanceHistory.id)
        .filter(
            PerformanceHistory.session_id == session.session_id,
            PerformanceHistory.performer_id == performer.id,
        )
        .first()
        is not None
    )


def record_play(
    db: Session,
    session: KaraokeSession,
    item: KaraokeQueueItem,
    playback_state: SessionPlaybackState,
) -> None:
    """Record that `item` has started. Called by `/play`, and nowhere else.

    The turn follows whoever sings, so the circle never holds a debt that the
    screen doesn't show:

    - The holder's song (bumped or not) is their turn: the pointer moves on.
    - A bump on anyone else's song is an extra song ("Grandma's leaving, let her
      sing now"): the pointer stays on the holder.
    - Anyone else's song is their turn, taken early: the pointer moves to the
      seat after them. Whoever was between the holder and them waits a lap.
    - Except a first song of the night: a walk-up is seated at the end of the
      circle, so following them would skip everyone from the holder to the end.
      They're seated at the turn instead, just ahead of the holder, who is
      still up next.

    The pointer before and after is kept on `playback_state`, so a song that
    never starts can give the turn back (`give_back_turn`).

    Append mode has no circle, so there is nothing to record.
    """
    playback_state.turn_before_play_id = None
    playback_state.turn_after_play_id = None
    if session.queue_order_mode != "rotation":
        return

    # The holder, not the raw pointer: an unset pointer means the first seat.
    before = queue_ordering.current_holder(db, session)
    _move_pointer_for_play(db, session, item)
    playback_state.turn_before_play_id = before.id if before else None
    playback_state.turn_after_play_id = session.turn_performer_id


def _move_pointer_for_play(
    db: Session, session: KaraokeSession, item: KaraokeQueueItem
) -> None:
    """The pointer move for `item` starting; the rules are in `record_play`."""
    was_bumped = session.bumped_item_id == item.id
    if was_bumped:
        session.bumped_item_id = None

    performer = item.performer
    if performer is None or not performer.is_active:
        return

    circle = queue_ordering.get_circle(db, session)
    holder = queue_ordering.holder_in(db, session, circle)
    if holder is None or holder.id == performer.id:
        advance_pointer(db, session)
    elif was_bumped:
        return
    elif not _has_sung(db, session, performer):
        _seat_before(db, session, performer, holder)
        # Pinned: an unset pointer falls back to the first seat, which may
        # now be theirs.
        session.turn_performer_id = holder.id
    else:
        _point_after(session, circle, performer)


def give_back_turn(
    db: Session, session: KaraokeSession, playback_state: SessionPlaybackState
) -> bool:
    """The loaded song hasn't played and won't for now: undo its turn.

    Its audio failed to load, or it is leaving (skipped, removed, replaced)
    before anyone pressed play. Either way it wasn't anyone's turn, so the
    pointer goes back to where it was before `/play`: the handoff screen names
    the same singer again. Only if nothing else has moved the pointer since (a
    skip, a remove, an insert) and that singer is still in the circle;
    otherwise the newer move stands. Calling it twice changes nothing.
    Returns whether the pointer moved.

    A walk-up's first song keeps the seat it gave them. They're just ahead of
    the holder, and since nothing was logged, their next song is still their
    first and seats them at the turn again.
    """
    if playback_state.started or session.queue_order_mode != "rotation":
        return False
    before = playback_state.turn_before_play_id
    after = playback_state.turn_after_play_id
    if before is None or after is None or before == after:
        return False
    if session.turn_performer_id != after:
        return False
    holder = db.get(SessionPerformer, before)
    if holder is None or not holder.is_active:
        return False
    session.turn_performer_id = before
    logger.info(
        "Song didn't start in session %s: the turn goes back to %r",
        session.session_id,
        holder.name,
    )
    return True


def retake_turn(
    db: Session, session: KaraokeSession, playback_state: SessionPlaybackState
) -> bool:
    """The loaded song has started after all (Try Again worked): redo the turn
    `give_back_turn` undid. A no-op when nothing was given back. Returns whether
    the pointer moved."""
    if session.queue_order_mode != "rotation":
        return False
    before = playback_state.turn_before_play_id
    after = playback_state.turn_after_play_id
    if before is None or after is None or before == after:
        return False
    if session.turn_performer_id != before:
        return False
    performer = db.get(SessionPerformer, after)
    if performer is None or not performer.is_active:
        return False
    session.turn_performer_id = after
    return True


def forget_turn_undo(playback_state: SessionPlaybackState) -> None:
    """Nothing is loaded any more, so there is no turn to give back or retake."""
    playback_state.started = True
    playback_state.turn_before_play_id = None
    playback_state.turn_after_play_id = None


def skip(db: Session, session: KaraokeSession, turn: Turn) -> None:
    """ "Skip my turn": the pointer moves on. Their songs don't move, so each
    one is now effectively a lap later - no back-to-back songs.

    If the turn on screen is a bumped song, skipping it cancels the bump. When
    that song was the holder's, their turn goes too; when it was someone
    else's, the turn falls back to the holder, who hasn't had theirs yet.
    """
    holder = queue_ordering.current_holder(db, session)
    if turn.item is not None and turn.item.id == session.bumped_item_id:
        session.bumped_item_id = None
        if holder is None or turn.item.performer_id != holder.id:
            return
    advance_pointer(db, session)


def insert_at_turn(
    db: Session, session: KaraokeSession, performer: SessionPerformer
) -> None:
    """Seat `performer` at the pointer: they're up now, whoever was up is next.

    The new seat is kept for the rest of the night.
    """
    circle = [p for p in queue_ordering.get_circle(db, session) if p.id != performer.id]
    holder = queue_ordering.holder_in(db, session, circle)

    performer.is_active = True
    if holder is not None:
        _seat_before(db, session, performer, holder)
    session.turn_performer_id = performer.id


def _seat_before(
    db: Session,
    session: KaraokeSession,
    performer: SessionPerformer,
    holder: SessionPerformer,
) -> None:
    """Give `performer` the seat just ahead of `holder`.

    Every seat at or after the holder's moves up one - inactive rows included,
    so a removed person's undo still lands in the right place.
    """
    seat = holder.seat
    others = (
        db.query(SessionPerformer)
        .filter(
            SessionPerformer.session_id == session.session_id,
            SessionPerformer.id != performer.id,
            SessionPerformer.seat >= seat,
        )
        .all()
    )
    for other in others:
        other.seat += 1
    performer.seat = seat


def remove(db: Session, session: KaraokeSession, performer: SessionPerformer) -> None:
    """ "Remove from rotation": out of the circle for the night.

    Their songs are hidden, not deleted, so undo is a flag flip. If the turn was
    theirs it moves to the next seat; a bump on one of their songs is dropped.
    """
    circle = queue_ordering.get_circle(db, session)
    holder = queue_ordering.holder_in(db, session, circle)

    performer.is_active = False

    if session.bumped_item_id is not None:
        bumped = db.get(KaraokeQueueItem, session.bumped_item_id)
        if bumped is not None and bumped.performer_id == performer.id:
            session.bumped_item_id = None

    if holder is None or holder.id != performer.id:
        return

    rest = [p for p in circle if p.id != performer.id]
    if not rest:
        session.turn_performer_id = None
        return
    after = next((p for p in rest if p.seat > performer.seat), rest[0])
    session.turn_performer_id = after.id


def restore(
    session: KaraokeSession, performer: SessionPerformer, point_back: bool
) -> None:
    """Undo a remove: same seat, and - if nothing has happened since - their turn.

    `point_back` is false when the turn has moved since the remove (a song
    started, someone skipped). Then they rejoin in their seat without taking a
    turn that has already gone to someone else.
    """
    performer.is_active = True
    if point_back:
        session.turn_performer_id = performer.id
