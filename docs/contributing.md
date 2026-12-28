# Contributing

How to run Open Karaoke Studio from source and work on it. To just run it, see
[Self-Hosting](/self-hosting).

## Setup

**You need:** Python 3.13, Node.js 20+ with pnpm, Postgres, FFmpeg and tmux. A CUDA GPU is
optional but makes separation much faster.

```bash
git clone https://github.com/spencerfrost/open-karaoke-studio.git
cd open-karaoke-studio

cp .env.example .env    # set JWT_SECRET_KEY, SECRET_KEY, ADMIN_USERNAME, ADMIN_PASSWORD, DATABASE_URL

cd backend
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt -c requirements.lock
python scripts/init_db.py
cd ../frontend && pnpm install && cd ..

./scripts/dev-tmux.sh   # API, frontend and worker, one tmux pane each
```

On an Apple silicon Mac the `pip install` line can't work: use the `uv pip install` command at the
top of `backend/requirements-mac.txt`, with `requirements-dev.txt` in place of `requirements.txt`.

On its first start the API creates an admin from `ADMIN_USERNAME` and `ADMIN_PASSWORD` (at least
8 characters). Sign in with it under **Hosting tonight? Sign in**, then add hosts on
`/admin/users`. Once an admin exists the two variables are ignored;
[`backend/scripts/manage_users.py`](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/scripts/manage_users.py)
creates accounts and resets passwords by hand.

| Service | URL |
|---------|-----|
| Frontend | http://localhost:5173 |
| API | http://localhost:5123 |
| API docs (Swagger) | http://localhost:5123/docs |

The API, frontend and worker reload when files change. The worker finishes the task it's on first.

## Tests and checks

```bash
# Backend (from backend/, with the venv active)
pytest
black app/ && isort app/

# Frontend (from frontend/)
pnpm run type-check
pnpm run lint:check
pnpm run format
pnpm test:run

# Docs (from docs/): fails on dead links
pnpm run build
```

The backend tests run on PostgreSQL. They start a temporary server with `initdb` and `pg_ctl`
(installed with PostgreSQL) and delete it afterwards. To use a running server instead, set
`TEST_DATABASE_URL` to one you can create databases on.

## API types

The backend's Pydantic models describe every response and WebSocket message once, and the
frontend's types are generated from them:

```mermaid
flowchart LR
    M["backend/app/schemas/<br/>+ route response models"] -->|export_api_schema.py| J["frontend/api-schema.json"]
    J -->|openapi-typescript| T["frontend/src/types/api.gen.ts"]
    T --> F["frontend and mobile"]
```

After changing a model or a route's response, regenerate and commit both files:

```bash
# from frontend/, with the backend venv active
pnpm run types:api
```

- Never edit `api.gen.ts` by hand. Import from it, or from the file in `src/types/` that renames
  a type.
- A new route needs a response model, and a new socket message goes in `schemas/ws.py`.
- Models the frontend reads extend `ApiModel`. A docstring under a field becomes its comment in
  TypeScript.
- Response fields are checked when they're sent, so a wrong one is a 500. For a string column that
  may hold values the app no longer writes, use `stored(...)` instead of `Literal`.
- `pytest` fails when `api-schema.json` is behind the models, and CI's `pnpm run types:check` when
  `api.gen.ts` is behind the JSON.

## Where things are

| Path | What's there |
|------|--------------|
| `backend/app/api/` | REST routers |
| `backend/app/ws/` | The two WebSocket endpoints: `/ws/jobs` and `/ws/session/{session_id}` |
| `backend/app/services/`, `repositories/` | Business logic and database access, including the separation engines |
| `backend/app/jobs/` | The task queue, the worker, and its tasks: audio, lyrics, enrichment |
| `backend/alembic/versions/` | Database migrations |
| `frontend/src/features/` | One folder per area: library, songs, lyrics, session, queue, player, stage, performance, admin, demo, tour |
| `frontend/src/stores/`, `services/` | Zustand stores and the REST and WebSocket clients |
| `mobile/` | The guests' phone app, made with Expo. It imports hooks, types and sockets from `frontend/src/` |
| `tv-app/` | The Android TV app for the NVIDIA Shield |
| `cli/` | `oks-cli`, a Go tool for running the dev services |
| `showcase/` | The showcase video, made with Remotion |
| `docs/` | This site |

[Architecture](/architecture) explains how the pieces fit, and links to one doc per area.

## The rule that matters most

Everything about a session (player state, performance controls, the queue) is stored by
`session_id`. There is no global state shared between sessions. The
[WebSocket protocol](/websocket-protocol) has the details.

## Making changes

The phone app in `mobile/` uses the web app's `types/`, `hooks/api/`, WebSocket services and
several feature hooks directly. After changing one of those, also run `pnpm type-check` and
`pnpm test` in `mobile/`. The
[README there](https://github.com/spencerfrost/open-karaoke-studio/blob/master/mobile/README.md)
explains the import rules.

When a change alters behaviour that a doc describes, update that doc in the same commit: the
area's doc in `docs/domains/`, its page in `docs/api/` for an endpoint, the
[WebSocket protocol](/websocket-protocol) for a message, and [Features](/features) for anything a
user can see.
