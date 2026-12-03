"""
Queue broadcasting utilities for Open Karaoke Studio

Provides helper functions for broadcasting queue updates to WebSocket clients.
Queue management is handled through the unified session WebSocket endpoint.
"""

import asyncio
import logging
from typing import Optional

from app.db.database import get_db_session
from app.services.queue_state import build_queue_state

from .connection_manager import SessionConnectionManager

logger = logging.getLogger(__name__)


def load_queue_payload(session_id: str) -> Optional[dict]:
    """The `queue_updated` message for a session, or None if it can't be built.

    Blocking: it queries the database, so async code runs it in a thread
    (`asyncio.to_thread`). It returns plain data, so nothing lazy-loads back
    on the event loop. The payload is the one REST returns.
    """
    try:
        with get_db_session() as db:
            state = build_queue_state(db, session_id)
    except Exception:
        # Nothing is sent: an empty queue would blank the TV and every phone
        # until the next change, while the last good one is still right.
        logger.error(
            "Couldn't build the queue for session %s", session_id, exc_info=True
        )
        return None
    return {"type": "queue_updated", **state.model_dump()}


async def broadcast_roster_update(
    manager: SessionConnectionManager, session_id: str, performer_name: str
):
    """Broadcast a new roster entry so a picker already on screen sees it live."""
    session_room = manager.get_session_room_name(session_id)
    await manager.broadcast_to_room(
        session_room,
        {"type": "roster_updated", "name": performer_name},
    )


# Queue broadcasting functions
async def broadcast_queue_update(manager: SessionConnectionManager, session_id: str):
    """Send the session's queue to everyone in its room.

    Called with `await` from async code. A plain `def` route reaches it with
    `anyio.from_thread.run(broadcast_queue_update, manager, session_id)`.
    """
    payload = await asyncio.to_thread(load_queue_payload, session_id)
    if payload is None:
        return
    await manager.broadcast_to_room(manager.get_session_room_name(session_id), payload)


async def broadcast_queue_item_added(
    manager: SessionConnectionManager, item_data: dict
):
    """Broadcast new queue item addition to all clients."""
    await manager.broadcast_to_room(
        "karaoke_queue", {"type": "queue_item_added", "item": item_data}
    )


async def broadcast_queue_item_removed(manager: SessionConnectionManager, item_id: str):
    """Broadcast queue item removal to all clients."""
    await manager.broadcast_to_room(
        "karaoke_queue", {"type": "queue_item_removed", "itemId": item_id}
    )


async def broadcast_queue_reordered(manager: SessionConnectionManager, new_order: list):
    """Broadcast queue reorder to all clients."""
    await manager.broadcast_to_room(
        "karaoke_queue", {"type": "queue_reordered", "items": new_order}
    )
