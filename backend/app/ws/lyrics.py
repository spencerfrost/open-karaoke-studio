"""
Lyrics messages for a session: the lyrics of a song changed, so every device
showing it reloads them.
"""

import logging
from typing import Optional

from .connection_manager import SessionConnectionManager

logger = logging.getLogger(__name__)


async def broadcast_lyrics_changed(
    manager: Optional[SessionConnectionManager], session_id: str, song_id: str
) -> None:
    """Tell the session's devices that `song_id` shows other lyrics now.

    Called with `anyio.from_thread.run` from the plain `def` route that made
    the change. A failed send is logged: the change itself is saved.
    """
    if manager is None:
        return
    try:
        await manager.broadcast_to_room(
            manager.get_session_room_name(session_id),
            {"type": "lyrics_changed", "song_id": song_id},
        )
    except Exception:
        logger.warning(
            "Couldn't tell session %s that song %s's lyrics changed",
            session_id,
            song_id,
            exc_info=True,
        )
