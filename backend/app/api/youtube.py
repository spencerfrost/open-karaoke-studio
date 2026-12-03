"""
FastAPI router for YouTube search and download endpoints.
"""

import logging
from typing import Optional

from anyio import from_thread
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.api.dependencies import (
    RequesterContext,
    get_db,
    require_host_or_session_member,
)
from app.exceptions import NetworkError, ServiceError, ValidationError
from app.limiter import limiter
from app.services.demo_service import enforce_demo_download_quota
from app.services.song_intake_service import (
    attach_library_entries,
    job_created_event,
    queue_youtube_download,
)
from app.services.youtube_service import YouTubeService
from app.ws.connection_manager import SessionConnectionManager
from app.ws.jobs import broadcast_job_created

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/youtube", tags=["youtube"])


def get_session_manager(request: Request) -> SessionConnectionManager:
    return request.app.state.session_manager


class YouTubeDownloadRequest(BaseModel):
    """Request model for YouTube download."""

    video_id: str = Field(
        ..., min_length=1, max_length=100, description="YouTube video ID"
    )
    song_id: str = Field(
        ..., min_length=1, max_length=100, description="Song ID to associate with"
    )
    title: Optional[str] = Field(
        None, max_length=200, description="Custom title override"
    )
    artist: Optional[str] = Field(
        None, max_length=200, description="Custom artist override"
    )
    album: Optional[str] = Field(None, max_length=200, description="Album name")
    searchThumbnailUrl: Optional[str] = Field(
        None, max_length=500, description="Original search result thumbnail URL"
    )
    engine_type: str = Field(
        "three_track",
        description=(
            "Separation engine to use (demucs, roformer, hybrid, clean_backing, "
            "three_track, three_track_duality_v2, three_track_mel1143)"
        ),
    )

    @field_validator("video_id", "song_id")
    @classmethod
    def validate_required_ids(cls, v: str) -> str:
        if not v or v.strip() == "":
            raise ValueError("Field cannot be empty")
        return v.strip()

    @field_validator("title", "artist", "album")
    @classmethod
    def validate_optional_strings(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and isinstance(v, str):
            stripped = v.strip()
            if stripped == "":
                return None
            return stripped
        return v

    @field_validator("engine_type")
    @classmethod
    def validate_engine_type(cls, v: str) -> str:
        valid_engines = {
            "demucs",
            "roformer",
            "hybrid",
            "clean_backing",
            "three_track",
            "three_track_duality_v2",
            "three_track_mel1143",
        }
        if v not in valid_engines:
            raise ValueError(
                f"Invalid engine_type. Must be one of: {', '.join(valid_engines)}"
            )
        return v


class YouTubeSearchResponse(BaseModel):
    """Response model for YouTube search results."""

    success: bool
    message: str
    data: list


class YouTubeDownloadResponse(BaseModel):
    """Response model for YouTube download initiation."""

    success: bool
    message: str
    data: dict


def _attach_library(db: Session, results: list[dict]) -> None:
    """Set each video's `library` field; the channel stands in for the artist."""
    candidates = [
        {
            "videoId": r.get("id"),
            "title": r.get("title"),
            "artists": [{"name": r["channel"]}] if r.get("channel") else [],
        }
        for r in results
    ]
    attach_library_entries(db, candidates)
    for result, candidate in zip(results, candidates):
        result["library"] = candidate["library"]


@router.get(
    "/search",
    response_model=YouTubeSearchResponse,
    dependencies=[Depends(require_host_or_session_member)],
)
@limiter.limit("30/minute")
def search_youtube(
    request: Request,
    query: str = Query(..., min_length=1, description="Search query"),
    maxResults: int = Query(10, ge=1, le=50, description="Maximum number of results"),
    db: Session = Depends(get_db),
):
    """
    Search YouTube for videos.

    Returns a list of video results matching the query, each with its library
    copy's state (`library`, as on YouTube Music results).
    """
    try:
        youtube_service = YouTubeService()
        results = youtube_service.search_videos(query, maxResults)
        _attach_library(db, results)

        return YouTubeSearchResponse(
            success=True,
            message=f"Found {len(results)} videos matching '{query}'",
            data=results,
        )

    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except NetworkError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except ServiceError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except ConnectionError as e:
        logger.error("YouTube connection error: %s", e)
        raise HTTPException(
            status_code=503, detail=f"Failed to connect to YouTube API: {str(e)}"
        )
    except TimeoutError as e:
        logger.error("YouTube timeout error: %s", e)
        raise HTTPException(
            status_code=504, detail=f"YouTube API request timed out: {str(e)}"
        )
    except Exception as e:
        logger.error("Unexpected YouTube search error: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500, detail=f"Unexpected error during YouTube search: {str(e)}"
        )


@router.get("/preview/{video_id}")
@limiter.limit("30/minute")
def preview_youtube(request: Request, video_id: str):
    """
    Get a redirect to a direct audio stream URL for previewing a YouTube video.

    Extracts the best audio-only stream URL via yt-dlp and issues a 302 redirect,
    allowing the browser to stream audio directly from YouTube's CDN without downloading.
    """
    try:
        youtube_service = YouTubeService()
        stream_url = youtube_service.get_audio_preview_url(video_id)
        return RedirectResponse(url=stream_url, status_code=302)
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ServiceError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        logger.error(
            "Unexpected error getting preview URL for %s: %s",
            video_id,
            e,
            exc_info=True,
        )
        raise HTTPException(status_code=500, detail=f"Failed to get preview: {str(e)}")


@router.post("/download", response_model=YouTubeDownloadResponse, status_code=202)
def download_youtube(
    body: YouTubeDownloadRequest,
    request: Request,
    manager: SessionConnectionManager = Depends(get_session_manager),
    requester: RequesterContext = Depends(require_host_or_session_member),
    db: Session = Depends(get_db),
):
    """
    Download and process a YouTube video.

    Creates a background job to download the video and process the audio.
    Returns immediately with a job ID for tracking progress.
    Requires a logged-in account or active session membership.
    Demo sessions are subject to download quotas (429 when exceeded).
    """
    # Outside the try: the 429/403 quota errors must not be swallowed
    # by the generic exception handler below.
    session_id, user_id = enforce_demo_download_quota(db, requester)

    try:
        job_id = queue_youtube_download(
            song_id=body.song_id,
            video_id=body.video_id,
            artist=body.artist or "",
            title=body.title or "",
            engine_type=body.engine_type,
            session_id=session_id,
            user_id=user_id,
        )

        from_thread.run(
            broadcast_job_created,
            manager,
            job_created_event(
                job_id=job_id,
                song_id=body.song_id,
                artist=body.artist,
                title=body.title,
                session_id=session_id,
            ),
        )

        return YouTubeDownloadResponse(
            success=True,
            message="YouTube processing started",
            data={
                "jobId": job_id,
                "status": "pending",
                "message": "YouTube processing job created",
            },
        )

    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ServiceError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        logger.error("Unexpected YouTube download error: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Unexpected error starting YouTube download: {str(e)}",
        )
