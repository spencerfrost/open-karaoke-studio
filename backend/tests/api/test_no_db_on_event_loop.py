"""
Nothing on the event loop touches the database.

The API serves every request and WebSocket from one event loop. A blocking
database call inside an `async def` stops all of them until it returns: that
froze prod on 2026-10-27. Routes and dependencies that use `get_db` are plain
`def`, which FastAPI runs in its thread pool.

This catches an `async def` endpoint, or an `async def` dependency anywhere
under a route, that depends on `get_db`. It can't see an `async def` that opens
`get_db_session()` itself; for those, the rule in `.claude/rules/backend.md`
is the guard.
"""

import inspect

from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from app.api.dependencies import get_db
from app.main import app

# Today's offenders, removed as each is fixed. Don't add to it.
ALLOWED = {
    "app.api.artists.search_artist_images",
    "app.api.artists.set_artist_image",
    "app.api.karaoke_queue.add_to_queue",
    "app.api.karaoke_queue.bump_queue_item",
    "app.api.karaoke_queue.play_queue_item",
    "app.api.karaoke_queue.remove_from_queue",
    "app.api.karaoke_queue.reorder_queue",
    "app.api.karaoke_queue.skip_current_song",
    "app.api.sessions.add_performer",
    "app.api.sessions.end_session",
    "app.api.sessions.get_or_create_my_session",
    "app.api.sessions.insert_performer_at_turn",
    "app.api.sessions.remove_performer",
    "app.api.sessions.restore_performer",
    "app.api.sessions.skip_turn",
    "app.api.songs.add_song_from_youtube_route",
    "app.api.songs.replace_song_upload",
    "app.api.songs.retry_failed_song",
    "app.api.songs.validate_upload_replacement",
    "app.api.youtube.download_youtube",
}


def _uses_db(dependant: Dependant) -> bool:
    return any(d.call is get_db or _uses_db(d) for d in dependant.dependencies)


def _name(call) -> str:
    return f"{call.__module__}.{call.__qualname__}"


def _async_db_users(dependant: Dependant) -> set:
    found = set()
    for dep in dependant.dependencies:
        if inspect.iscoroutinefunction(dep.call) and _uses_db(dep):
            found.add(_name(dep.call))
        found |= _async_db_users(dep)
    return found


def _offenders() -> set:
    found = set()
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if inspect.iscoroutinefunction(route.endpoint) and _uses_db(route.dependant):
            found.add(_name(route.endpoint))
        found |= _async_db_users(route.dependant)
    return found


def test_no_async_route_or_dependency_uses_the_database():
    new = _offenders() - ALLOWED
    assert not new, (
        "These run on the event loop and use the database; make them plain "
        f"`def` (FastAPI runs those in a thread): {sorted(new)}"
    )


def test_the_allowlist_only_holds_real_offenders():
    """A fixed route comes off the list, so it can't quietly regress."""
    fixed = ALLOWED - _offenders()
    assert not fixed, f"Fixed - remove from ALLOWED: {sorted(fixed)}"
