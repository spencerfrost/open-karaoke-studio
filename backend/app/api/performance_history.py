"""
Performance History API endpoints for Open Karaoke Studio.

Provides read access to the persistent log of all songs performed.
"""

import logging
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Query as SAQuery
from sqlalchemy.orm import Session

from app.api.dependencies import get_db, require_host
from app.db.models import DbSong, KaraokeSession, PerformanceHistory, User

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/performance-history", tags=["performance-history"])


class PerformanceHistoryItem(BaseModel):
    id: int
    song_id: Optional[str]
    song_title: Optional[str]
    artist: Optional[str]
    singer_name: str
    session_code: Optional[str]
    performed_at: str

    model_config = ConfigDict(from_attributes=True)


class PerformanceHistoryResponse(BaseModel):
    items: List[PerformanceHistoryItem]
    total: int
    limit: int
    offset: int


class AllPerformancesResponse(BaseModel):
    items: List[PerformanceHistoryItem]


def _utc_iso(moment: datetime) -> str:
    """The column stores naive UTC; say so, or a browser reads it as local."""
    return moment.replace(tzinfo=timezone.utc).isoformat()


def _visible_performances(db: Session, current_user: User) -> SAQuery:
    """Finished performances this user may read.

    Admins see every session's; a host sees only the sessions they ran. Hosts
    include the public demo accounts, and other sessions' rows carry singer
    names and join codes.
    """
    query = db.query(PerformanceHistory).filter(
        PerformanceHistory.finished_at.isnot(None)
    )
    if not current_user.is_admin:
        query = query.join(
            KaraokeSession, KaraokeSession.session_id == PerformanceHistory.session_id
        ).filter(KaraokeSession.host_user_id == current_user.id)
    return query


@router.get("", response_model=PerformanceHistoryResponse)
def get_performance_history(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_host),
):
    """
    Get paginated list of performances, most recent first. Only songs that
    finished count (see performance_history_service), and only the ones
    `_visible_performances` lets this user read.
    """
    query = _visible_performances(db, current_user)

    total = query.count()

    rows = (
        query.order_by(PerformanceHistory.performed_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    items = []
    for row in rows:
        song: Optional[DbSong] = row.song
        items.append(
            PerformanceHistoryItem(
                id=row.id,
                song_id=row.song_id,
                song_title=song.title if song else None,
                artist=song.artist if song else None,
                singer_name=row.singer_name,
                session_code=row.session_id,
                performed_at=_utc_iso(row.performed_at),
            )
        )

    return PerformanceHistoryResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/all", response_model=AllPerformancesResponse)
def get_all_performances(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_host),
):
    """
    Every finished performance this user may read, newest first, unpaginated.

    For the History page, which groups, sorts and filters in the browser. A
    year of nights is a few thousand rows, so one response is fine. A deleted
    song keeps its row with a null title and artist.
    """
    rows = (
        _visible_performances(db, current_user)
        .outerjoin(DbSong, DbSong.id == PerformanceHistory.song_id)
        .with_entities(
            PerformanceHistory.id,
            PerformanceHistory.song_id,
            DbSong.title,
            DbSong.artist,
            PerformanceHistory.singer_name,
            PerformanceHistory.session_id,
            PerformanceHistory.performed_at,
        )
        .order_by(PerformanceHistory.performed_at.desc())
        .all()
    )
    return AllPerformancesResponse(
        items=[
            PerformanceHistoryItem(
                id=row_id,
                song_id=song_id,
                song_title=title,
                artist=artist,
                singer_name=singer_name,
                session_code=session_id,
                performed_at=_utc_iso(performed_at),
            )
            for (
                row_id,
                song_id,
                title,
                artist,
                singer_name,
                session_id,
                performed_at,
            ) in rows
        ]
    )
