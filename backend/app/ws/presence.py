"""
Presence for Open Karaoke Studio - whose phone is open right now.

Each device on `/ws/session/{session_id}` reports whether its page is on screen.
The stage uses that to tell the current singer to take their phone out, and the
phone uses the turn to open its own controls when it comes back.

What goes out is keyed by **performer**, not device. Session device ids are the
credential behind the `X-Device-ID` header, so a room-wide broadcast must never
carry them; the stage only needs to ask "is this singer's phone open?", and the
singer is what the queue and turn already name.
"""

import asyncio
import logging
from typing import List, Optional, Tuple

from app.db.database import get_db_session
from app.db.models import SessionPerformer

from .connection_manager import SessionConnectionManager

logger = logging.getLogger(__name__)


def find_linked_performer_id(session_id: str, device_id: str) -> Optional[int]:
    """The roster seat this device is linked to, or None.

    None for a device that never gave a name - the stage, usually. Membership
    itself is already settled: the socket proved it with its opening
    `authenticate` message. Blocking: async code runs it with
    `asyncio.to_thread`.
    """
    with get_db_session() as db:
        return (
            db.query(SessionPerformer.id)
            .filter(
                SessionPerformer.session_id == session_id,
                SessionPerformer.device_id == device_id,
            )
            .order_by(SessionPerformer.id)
            .limit(1)
            .scalar()
        )


def find_linked_devices(session_id: str) -> List[Tuple[int, str]]:
    """(performer id, device id) for every roster seat with a phone linked.

    A seat with no `device_id` (a walk-up the host typed in) is left out: there
    is no phone to ask them to open, so the stage has nothing to prompt.
    Blocking: async code runs it with `asyncio.to_thread`.
    """
    with get_db_session() as db:
        return [
            (performer_id, device_id)
            for performer_id, device_id in db.query(
                SessionPerformer.id, SessionPerformer.device_id
            )
            .filter(
                SessionPerformer.session_id == session_id,
                SessionPerformer.device_id.isnot(None),
            )
            .order_by(SessionPerformer.id)
            .all()
        ]


async def build_performer_presence(
    manager: SessionConnectionManager, session_id: str
) -> List[dict]:
    """Presence for every roster seat that has a phone linked to it.

    The roster comes from the database in a thread; whose phone is open comes
    from the connection manager, which belongs to the event loop, so it's read
    here.
    """
    linked = await asyncio.to_thread(find_linked_devices, session_id)

    performers = []
    for performer_id, device_id in linked:
        presence = manager.get_device_presence(session_id, device_id)
        performers.append(
            {
                "performerId": performer_id,
                "connected": presence.connected,
                "visible": presence.visible,
                "onControls": presence.on_controls,
            }
        )
    return performers


async def broadcast_presence_update(
    manager: SessionConnectionManager, session_id: str
) -> None:
    """Tell the whole session whose phones are open."""
    try:
        performers = await build_performer_presence(manager, session_id)
    except Exception as e:
        logger.error(
            "Failed to build presence for session %s: %s", session_id, e, exc_info=True
        )
        return

    await manager.broadcast_to_room(
        manager.get_session_room_name(session_id),
        {"type": "presence_updated", "performers": performers},
    )
