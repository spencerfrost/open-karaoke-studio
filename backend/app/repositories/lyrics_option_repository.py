"""
Lyrics option repository: every copy of a song's lyrics we found, and the
switches people made between them.
"""

from typing import Optional

from sqlalchemy.orm import Session, undefer

from app.db.models import LyricsOption, LyricsOptionPick


class LyricsOptionRepository:
    def __init__(self, db: Session):
        self.db = db

    def for_song(
        self, song_id: str, *, with_timing: bool = False
    ) -> list[LyricsOption]:
        """The song's options, most confident first."""
        query = self.db.query(LyricsOption).filter(LyricsOption.song_id == song_id)
        if with_timing:
            query = query.options(undefer(LyricsOption.timing))
        return query.order_by(
            LyricsOption.confidence.desc(), LyricsOption.id.asc()
        ).all()

    def get(
        self, song_id: str, option_id: int, *, with_timing: bool = False
    ) -> Optional[LyricsOption]:
        query = self.db.query(LyricsOption).filter(
            LyricsOption.song_id == song_id, LyricsOption.id == option_id
        )
        if with_timing:
            query = query.options(undefer(LyricsOption.timing))
        return query.one_or_none()

    def add(self, option: LyricsOption) -> LyricsOption:
        self.db.add(option)
        self.db.flush()
        return option

    def delete(self, option: LyricsOption) -> None:
        self.db.delete(option)

    def record_pick(
        self,
        *,
        song_id: str,
        from_option_id: Optional[int],
        to_option_id: int,
        via: str,
        timing: str,
        user_id: Optional[int],
        session_id: Optional[str],
    ) -> LyricsOptionPick:
        pick = LyricsOptionPick(
            song_id=song_id,
            from_option_id=from_option_id,
            to_option_id=to_option_id,
            via=via,
            timing=timing,
            user_id=user_id,
            session_id=session_id,
        )
        self.db.add(pick)
        return pick
