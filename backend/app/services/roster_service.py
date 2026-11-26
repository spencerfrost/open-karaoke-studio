"""
Roster service - the one place a name becomes a SessionPerformer.

Every entry point that turns a typed or spoken name into a roster row (phone
join, the stage picker, a pre-seeded session) goes through
resolve_or_create_performer so matching is consistent and no two rows exist
for the same person in the same session.
"""

import logging
from datetime import datetime
from typing import List, NamedTuple, Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, subqueryload

from app.db.models import DbSong, PerformanceHistory, SessionPerformer
from app.db.models.song import in_songbook

logger = logging.getLogger(__name__)


class ResolvedPerformer(NamedTuple):
    performer: SessionPerformer
    created: bool


class SungSong(NamedTuple):
    song: DbSong
    times_sung: int
    last_sung_at: datetime


def next_seat(db: Session, session_id: str) -> int:
    """The seat after the highest one - the end of the current lap.

    Counts inactive rows too: a removed person keeps their seat so an undo can
    put them back in it, and nobody else may be handed the same number.
    """
    highest = (
        db.query(func.max(SessionPerformer.seat))
        .filter(SessionPerformer.session_id == session_id)
        .scalar()
    )
    return 0 if highest is None else highest + 1


def mark_active(db: Session, performer: SessionPerformer) -> None:
    """Bring someone back from "Remove from rotation" by joining again.

    Anything other than the handoff screen's Undo - queueing a song under their
    name, joining from a phone, the host typing it - is a rejoin, and a rejoin
    goes to the end of the circle like any other join. Undo keeps the old seat
    instead; see turn_service.restore.
    """
    if performer.is_active:
        return
    performer.is_active = True
    performer.seat = next_seat(db, performer.session_id)


def resolve_or_create_performer(
    db: Session,
    session_id: str,
    name: str,
    device_id: Optional[str] = None,
) -> SessionPerformer:
    """Find the roster entry matching `name` in this session, or create one.

    Matching is case/whitespace-insensitive (`lower(trim(name))`); the first
    casing used for a name is what displays thereafter. Callers that need to
    know whether a new row was created (e.g. to broadcast it) should use
    `resolve_or_create_performer_verbose` instead.
    """
    return resolve_or_create_performer_verbose(
        db, session_id, name, device_id=device_id
    ).performer


def resolve_or_create_performer_verbose(
    db: Session,
    session_id: str,
    name: str,
    device_id: Optional[str] = None,
) -> ResolvedPerformer:
    """Same as `resolve_or_create_performer`, but reports whether the row is new."""
    normalized = name.strip().lower()
    if not normalized:
        raise ValueError("Performer name cannot be empty")

    existing = (
        db.query(SessionPerformer)
        .filter(
            SessionPerformer.session_id == session_id,
            SessionPerformer.normalized_name == normalized,
        )
        .first()
    )
    if existing:
        mark_active(db, existing)
        if device_id and not existing.device_id:
            existing.device_id = device_id
        return ResolvedPerformer(existing, created=False)

    seat = next_seat(db, session_id)

    performer = SessionPerformer(
        session_id=session_id,
        name=name.strip(),
        normalized_name=normalized,
        seat=seat,
        device_id=device_id,
    )
    db.add(performer)
    db.flush()
    logger.info(
        "Created roster entry %r for session %s (seat %d)",
        performer.name,
        session_id,
        seat,
    )
    return ResolvedPerformer(performer, created=True)


def singer_history(
    db: Session, performer: SessionPerformer, this_session_only: bool = False
) -> List[SungSong]:
    """Every song this person has sung, across all nights, newest first.

    History rows are matched by name the same way the roster matches
    (`lower(trim(name))`), so the same name on a later night finds the earlier
    nights' songs. A row whose `user_id` is the performer's also counts, once
    roster entries are linked to accounts. Only finished songs count (see
    performance_history_service). Deleted songs (song_id SET NULL) and failed
    ones, which can't be sung again, are left out.

    `this_session_only` limits it to the performer's own session: a public demo
    session must not read the names sung at anyone's private nights.
    """
    matches = (
        func.lower(func.trim(PerformanceHistory.singer_name))
        == performer.normalized_name
    )
    if performer.user_id is not None:
        matches = or_(matches, PerformanceHistory.user_id == performer.user_id)

    if this_session_only:
        matches = and_(matches, PerformanceHistory.session_id == performer.session_id)

    last_sung = func.max(PerformanceHistory.performed_at)
    counts = (
        db.query(
            PerformanceHistory.song_id,
            func.count(PerformanceHistory.id),
            last_sung,
        )
        .filter(
            matches,
            PerformanceHistory.song_id.isnot(None),
            PerformanceHistory.finished_at.isnot(None),
        )
        .group_by(PerformanceHistory.song_id)
        .order_by(last_sung.desc())
        .all()
    )
    if not counts:
        return []

    songs = {
        song.id: song
        for song in db.query(DbSong)
        .options(subqueryload(DbSong.album_rel))
        .filter(DbSong.id.in_([song_id for song_id, _, _ in counts]), in_songbook())
        .all()
    }
    return [
        SungSong(songs[song_id], times, last)
        for song_id, times, last in counts
        if song_id in songs
    ]
