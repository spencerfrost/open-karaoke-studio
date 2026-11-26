"""
Performance History API endpoints for Open Karaoke Studio.

Provides read access to the persistent log of all songs performed.
"""

import logging
from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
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


@router.get("", response_model=PerformanceHistoryResponse)
def get_performance_history(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_host),
):
    """
    Get paginated list of performances, most recent first. Only songs that
    finished count (see performance_history_service).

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
                performed_at=row.performed_at.isoformat(),
            )
        )

    return PerformanceHistoryResponse(
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )
