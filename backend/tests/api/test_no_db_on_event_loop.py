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
    offenders = _offenders()
    assert not offenders, (
        "These run on the event loop and use the database; make them plain "
        f"`def` (FastAPI runs those in a thread): {sorted(offenders)}"
    )


# Routes that send a file. A request-scoped `get_db` closes only after the
# file is sent, holding a pooled connection for the whole download; a burst of
# them (150 covers as the wheel spins, three stems per song over the internet)
# drained the pool and made every other request wait out its 30 s timeout.
FILE_ROUTES = {
    "/api/albums/{album_id}/cover",
    "/api/songs/{song_id}/thumbnail",
    "/api/songs/{song_id}/download/{track_type}",
}


def test_file_routes_close_their_session_before_sending():
    routes = {
        route.path: route
        for route in app.routes
        if isinstance(route, APIRoute) and route.path in FILE_ROUTES
    }
    assert set(routes) == FILE_ROUTES
    for path, route in routes.items():
        scopes = [d.scope for d in route.dependant.dependencies if d.call is get_db]
        assert scopes == ["function"], path
