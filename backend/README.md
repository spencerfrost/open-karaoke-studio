# Open Karaoke Studio - Backend

This directory contains the FastAPI-powered backend for Open Karaoke Studio, responsible for audio processing, song management, and real-time synchronization.

## Project Description

The backend of Open Karaoke Studio is a **FastAPI** RESTful API that orchestrates the core logic of the application. It's designed for high performance and real-time responsiveness.

### Key Responsibilities:
- **Audio Processing:** Orchestrating AI vocal separation using Demucs/Roformer in a background worker.
- **Song Management:** Managing the library of songs, including metadata and file storage.
- **Real-time Sync:** Synchronizing performance state across multiple devices using WebSockets.
- **YouTube Integration:** Downloading and processing content from YouTube via yt-dlp.

## Technologies

- **Python 3.13+**
- **FastAPI** (REST API & WebSockets)
- **PostgreSQL** (Data, and the background task queue)
- **SQLAlchemy & Alembic** (Database ORM and migrations)
- **Demucs / PyTorch** (AI audio separation)
- **yt-dlp** (Media downloading)

## Directory Structure

```
backend/
├── alembic/                # Database migration scripts
├── app/                    # Main application package
│   ├── api/                # REST API routers (FastAPI APIRouter)
│   │   ├── songs.py        # Song CRUD and library management
│   │   ├── sessions.py     # Karaoke session management
│   │   └── ...             # Other domain-specific routers
│   ├── config/             # Configuration management (Pydantic-based)
│   ├── db/                 # Database layer (Models, Repositories, Sessions)
│   ├── jobs/               # Background tasks and the worker that runs them
│   │   ├── audio_tasks.py  # Separation and processing tasks
│   │   ├── task_queue.py   # The queue: sending, claiming and cancelling tasks
│   │   └── worker.py       # The worker
│   ├── services/           # Business logic layer
│   │   ├── audio.py        # Audio processing orchestration
│   │   ├── separation_engines/ # Specific AI engine implementations
│   │   └── youtube_service.py  # YouTube integration
│   ├── utils/              # Shared utility functions
│   ├── ws/                 # WebSocket layer (ConnectionManager, handlers)
│   └── main.py             # FastAPI entry point
├── tests/                  # Pytest suite
├── run_api.sh              # Start the FastAPI server
├── run_worker.sh           # Start the background worker
├── requirements-ml.txt     # Heavy ML stack (own Docker layer)
├── requirements.txt        # Runtime dependencies (includes the ML file)
├── requirements-dev.txt    # Runtime + test and lint tools
├── requirements-mac.txt    # What an Apple silicon Mac needs instead (scripts/mac.sh)
└── requirements.lock       # The exact version of every package
```

## Getting Started

### Prerequisites
- Python 3.13+
- PostgreSQL
- FFmpeg

### Installation
1. Navigate to the `backend/` directory:
   ```bash
   cd backend
   ```
2. Create and activate a virtual environment:
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   ```
3. Install dependencies:
   ```bash
   pip install -r requirements-dev.txt -c requirements.lock
   ```

### Running the Backend
1. **API Server:**
   ```bash
   ./run_api.sh
   ```
   The server runs on `http://localhost:5123` by default. API docs are available at `/docs`.

2. **Background worker:**
   ```bash
   ./run_worker.sh
   ```

## API Documentation
Once the server is running, you can explore the interactive API documentation:
- **Swagger UI:** `http://localhost:5123/docs`
- **ReDoc:** `http://localhost:5123/redoc`

## Development Conventions
- **Logging:** Use `logger = logging.getLogger(__name__)`. Avoid `print()`.
- **Typing:** Use Python type hints for all function parameters and return values.
- **Errors:** Use standardized exceptions from `app.exceptions`.
- **Migrations:** Use Alembic for any database schema changes.

## Testing
Run the test suite using `pytest`:
```bash
pytest
```
The backend tests run on PostgreSQL. They start a temporary server with `initdb` and `pg_ctl`
(installed with PostgreSQL) and delete it afterwards. To use a running server instead, set
`TEST_DATABASE_URL` to one you can create databases on.
Tests are organized into `unit`, `integration`, and `jobs` categories.
