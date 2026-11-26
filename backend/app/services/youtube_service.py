# backend/app/services/youtube_service.py
import logging
import os
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import yt_dlp
from yt_dlp.utils import DownloadError

from app.exceptions import ServiceError, ValidationError

from .file_service import FileService
from .interfaces.file_service import FileServiceInterface
from .interfaces.youtube_service import YouTubeServiceInterface

logger = logging.getLogger(__name__)

# How YouTube opens the description of an album track it made from a label's
# delivery (the "Artist - Topic" channels).
_ALBUM_TRACK_DESCRIPTION = "Provided to YouTube by"


def is_audio_only_download(info: dict[str, Any]) -> bool:
    """Whether yt-dlp's info is for an audio-only stream (251 Opus, 140 AAC).

    A combined video file (format 18, 360p) carries ~96 kbps AAC with nothing
    above 16 kHz, and separation then runs on that. Info saved without a
    vcodec can't say, so it counts as not audio-only.
    """
    return info.get("vcodec") == "none"


def is_album_art_upload(info: dict[str, Any]) -> bool:
    """Whether yt-dlp's info is for an album track upload.

    Those videos are the album cover held still over the audio, so their
    thumbnail is the cover. yt-dlp drops " - Topic" from most of their channel
    names, so the description's opening line is the reliable sign; the channel
    name catches the rest.
    """
    description = (info.get("description") or "").lstrip()
    if description.startswith(_ALBUM_TRACK_DESCRIPTION):
        return True
    return any(
        (info.get(key) or "").endswith(" - Topic") for key in ("channel", "uploader")
    )


class YouTubeService(YouTubeServiceInterface):
    """Handle YouTube video operations"""

    def __init__(self, file_service: FileServiceInterface = FileService()):
        self.file_service = file_service

    def _cookie_opts(self) -> "tuple[dict[str, str], Optional[str]]":
        """Return yt-dlp opts for a configured cookie file, plus the temp
        copy's path (to be unlinked by the caller) if one was made.

        We copy the configured cookie file to a fresh temp file per call
        rather than pointing yt-dlp at it directly: yt-dlp writes the
        cookiejar back to `cookiefile` on `__exit__` from every call, so a
        shared file would be a concurrent-write hazard across the API and
        Celery worker processes (and would fail outright if the source is
        mounted read-only). The trade-off is that cookies never auto-refresh
        — re-export the source file when it expires.
        """
        cookie_path = os.environ.get("YTDLP_COOKIES_FILE")
        if not cookie_path:
            return {}, None
        source = Path(cookie_path)
        if not source.is_file() or not os.access(source, os.R_OK):
            logger.warning(
                "YTDLP_COOKIES_FILE is set but not a readable file; "
                "continuing without cookies."
            )
            return {}, None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".txt") as tmp:
                tmp_path = tmp.name
            shutil.copy2(source, tmp_path)
        except OSError as e:
            logger.warning("Failed to stage cookie file, continuing without: %s", e)
            return {}, None
        logger.debug("Using configured cookie file for yt-dlp request")
        return {"cookiefile": tmp_path}, tmp_path

    def search_videos(self, query: str, max_results: int = 10) -> list[dict[str, Any]]:
        """Search YouTube for videos matching the query"""
        try:
            ydl_opts = {
                "format": "bestaudio/best",
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "default_search": "ytsearch",
                "noplaylist": True,
                # yt-dlp's own choice of player clients: forcing android/web
                # returns no audio-only formats.
            }

            search_term = f"ytsearch{max_results}:{query}"
            results = []

            logger.info("Starting YouTube search with term: %s", search_term)
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(search_term, download=False)

                if info is not None and "entries" in info:
                    for entry in info["entries"]:
                        results.append(self._build_search_result_entry(entry))
                    logger.info("Found %s search results", len(results))
                else:
                    logger.warning("YouTube search returned no entries")

            return results

        except Exception as e:
            logger.error("YouTube search failed: %s", e)
            raise ServiceError(f"Failed to search YouTube: {e}")

    def _build_search_result_entry(self, entry: dict) -> dict:
        """Helper to build a search result entry dict from yt-dlp entry"""
        thumbnails = entry.get("thumbnails")
        return {
            "id": entry.get("id"),
            "title": entry.get("title"),
            "url": f"https://www.youtube.com/watch?v={entry.get('id')}",
            "channel": entry.get("channel") or entry.get("uploader"),
            "channelId": entry.get("channel_id") or entry.get("uploader_id"),
            "thumbnail": (
                thumbnails[0]["url"] if thumbnails and len(thumbnails) > 0 else None
            ),
            "duration": entry.get("duration"),
        }

    @staticmethod
    def _download_with(ydl_opts: dict[str, Any], url: str) -> dict[str, Any]:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:  # type: ignore[arg-type]
            logger.debug("yt_dlp options: %s", ydl_opts)
            logger.debug("Downloading URL: %s", url)
            info = ydl.extract_info(url, download=True)
        if info is None:
            raise ServiceError(f"Could not download video info from {url}")
        return dict(info)

    def download_video(
        self,
        video_id_or_url: str,
        song_id: Optional[str] = None,
        artist: Optional[str] = None,
        title: Optional[str] = None,
        into: Optional[Path] = None,
    ) -> "tuple[str, dict[str, Any]]":
        """Download video and extract metadata, return (song_id, metadata_dict)

        The audio lands in the song's folder as original.mp3, and what the
        download says about the video is saved on the song. With `into` it
        lands in that folder instead and the song is left alone: the caller
        moves the files in and saves what it needs (jobs/audio_source_tasks).
        `metadata_dict["audio_only"]` says whether YouTube gave an audio-only
        stream.
        """
        try:
            # Validate URL and extract video ID
            if not self.validate_video_url(video_id_or_url):
                # Assume it's already a video ID
                video_id = video_id_or_url
                url = f"https://www.youtube.com/watch?v={video_id}"
            else:
                url = video_id_or_url
                video_id = self.get_video_id_from_url(url)
                if not video_id:
                    raise ValidationError(f"Could not extract video ID from URL: {url}")

            # Generate or use provided song ID
            if not song_id:
                song_id = str(uuid.uuid4())

            logger.info("Downloading YouTube video %s to song %s", video_id, song_id)

            # Setup download directory
            song_dir = into or self.file_service.get_song_directory(song_id)
            outtmpl = str(song_dir / "original.%(ext)s")

            cookie_opts, cookie_tmp_path = self._cookie_opts()
            ydl_opts = {
                # Audio-only streams (251 Opus, 140 AAC) carry the real audio.
                # Combined audio+video files top out at 360p with ~96 kbps AAC.
                "format": "bestaudio/best",
                "outtmpl": outtmpl,
                "postprocessors": [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "320",
                    }
                ],
                "quiet": False,
                "no_warnings": True,
                "writeinfojson": True,
                "noplaylist": True,
                # yt-dlp's own choice of player clients: forcing android/web
                # returns no audio-only formats.
                **cookie_opts,
            }

            # Download video. YouTube sometimes lists an audio-only stream and
            # then refuses it (HTTP 403) while the combined file still works,
            # so a failed audio-only download tries that before giving up.
            try:
                try:
                    info = self._download_with(ydl_opts, url)
                except DownloadError as e:
                    logger.warning(
                        "Audio-only download of %s failed (%s); trying the "
                        "combined video file",
                        video_id,
                        e,
                    )
                    for partial in song_dir.glob("original.*.part"):
                        partial.unlink(missing_ok=True)
                    info = self._download_with({**ydl_opts, "format": "best"}, url)
            finally:
                if cookie_tmp_path:
                    Path(cookie_tmp_path).unlink(missing_ok=True)

            # Verify download completed
            # Check for the actual file path created by yt-dlp first
            expected_file_path = song_dir / "original.mp3"
            if expected_file_path.exists():
                original_file = expected_file_path
            else:
                # Try the configured path as fallback
                original_file = self.file_service.get_original_path(song_id, ".mp3")
                if not original_file.exists():
                    raise ServiceError(
                        f"Download completed but file not found: {original_file}"
                    )

            # Extract and create metadata dict
            metadata_dict = self._extract_metadata_from_youtube_info(info)
            metadata_dict["audio_only"] = is_audio_only_download(info)
            if not metadata_dict["audio_only"]:
                logger.warning(
                    "YouTube gave no audio-only stream for %s (format %s): the "
                    "audio comes from a combined video file",
                    video_id,
                    info.get("format_id"),
                )

            # Extract duration from downloaded audio file if not available from YouTube
            if not metadata_dict.get("duration"):
                try:
                    duration = self._extract_audio_duration(original_file)
                    if duration:
                        metadata_dict["duration"] = duration  # Store in seconds
                        logger.info(
                            "Extracted duration %ss from audio file for song %s",
                            duration,
                            song_id,
                        )
                except Exception as e:
                    logger.warning(
                        "Failed to extract duration from audio file for song %s: %s",
                        song_id,
                        e,
                    )
            # Duration is already in seconds, no conversion needed
            # Ensure source_url is set correctly
            if not metadata_dict.get("source_url"):
                metadata_dict["source_url"] = url

            # Override with provided metadata if available
            if title:
                metadata_dict["title"] = title
            if artist:
                metadata_dict["artist"] = artist

            logger.info(
                "Successfully downloaded YouTube video %s as song %s", video_id, song_id
            )
            if into is not None:
                return song_id, metadata_dict
            try:
                from app.db.database import get_db_session
                from app.repositories.song_repository import SongRepository
                from app.services.processing_versions import AUDIO_SOURCE_VERSION

                updates: dict[str, Any] = {
                    "video_is_album_art": is_album_art_upload(info),
                    "audio_source_version": (
                        AUDIO_SOURCE_VERSION if metadata_dict["audio_only"] else None
                    ),
                }
                if metadata_dict.get("duration"):
                    updates["duration"] = metadata_dict["duration"]
                with get_db_session() as session:
                    SongRepository(session).update(song_id, **updates)
            except Exception as e:
                logger.warning(
                    "Failed to save video details for song %s: %s", song_id, e
                )
            return song_id, metadata_dict

        except Exception as e:
            logger.error("Failed to download YouTube video %s: %s", video_id_or_url, e)
            logger.error(
                f"[YTDLP DEBUG] Exception occurred during yt-dlp download: {e}"
            )
            raise ServiceError(f"Failed to download YouTube video: {e}")

    def extract_video_info(self, video_id_or_url: str) -> dict[str, Any]:
        """Extract video information without downloading"""
        try:
            if not self.validate_video_url(video_id_or_url):
                url = f"https://www.youtube.com/watch?v={video_id_or_url}"
            else:
                url = video_id_or_url

            cookie_opts, cookie_tmp_path = self._cookie_opts()
            ydl_opts = {
                "quiet": True,
                "no_warnings": True,
                **cookie_opts,
            }

            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    return info
            finally:
                if cookie_tmp_path:
                    Path(cookie_tmp_path).unlink(missing_ok=True)

        except Exception as e:
            logger.error("Failed to extract video info for %s: %s", video_id_or_url, e)
            raise ServiceError(f"Failed to extract video information: {e}")

    def get_audio_preview_url(self, video_id: str) -> str:
        """Extract a direct audio stream URL for preview (no download)."""
        try:
            url = f"https://www.youtube.com/watch?v={video_id}"
            ydl_opts = {
                "format": "bestaudio[ext=webm]/bestaudio[ext=m4a]/bestaudio",
                "quiet": True,
                "no_warnings": True,
                # yt-dlp's own choice of player clients: forcing android/web
                # stopped returning any audio-only formats (2026-10).
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                stream_url = info.get("url")
                if not stream_url:
                    raise ServiceError(
                        f"No audio stream URL found for video {video_id}"
                    )
                return stream_url
        except ServiceError:
            raise
        except Exception as e:
            logger.error("Failed to get audio preview URL for %s: %s", video_id, e)
            raise ServiceError(f"Failed to get audio preview URL: {e}")

    def validate_video_url(self, url: str) -> bool:
        """Validate if URL is a valid YouTube video URL"""
        if not url or not isinstance(url, str):
            return False

        youtube_regex = re.compile(
            r"(https?://)?(www\.|m\.)?(youtube|youtu|youtube-nocookie)\.(com|be)/"
            r"(watch\?v=|embed/|v/|.+\?v=)?([^&=%\?]{11})"
        )
        return bool(youtube_regex.match(url))

    def get_video_id_from_url(self, url: str) -> Optional[str]:
        """Extract video ID from YouTube URL"""
        if not url or not isinstance(url, str):
            return None

        youtube_regex = re.compile(
            r"(https?://)?(www\.|m\.)?(youtube|youtu|youtube-nocookie)\.(com|be)/"
            r"(watch\?v=|embed/|v/|.+\?v=)?([^&=%\?]{11})"
        )
        match = youtube_regex.match(url)
        return match.group(6) if match else None

    def download_and_process_async(
        self,
        video_id_or_url: str,
        artist: str = None,
        title: str = None,
        song_id: str = None,
        engine_type: str = "three_track",
        session_id: Optional[str] = None,
        user_id: Optional[int] = None,
    ) -> str:
        """Download video and queue for unified YouTube processing, return job ID"""
        try:
            # Extract video ID using same logic as download_video
            if not self.validate_video_url(video_id_or_url):
                # Assume it's already a video ID
                video_id = video_id_or_url
            else:
                video_id = self.get_video_id_from_url(video_id_or_url)
                if not video_id:
                    raise ValidationError(
                        f"Could not extract video ID from URL: {video_id_or_url}"
                    )

            # Validate song_id is provided
            if not song_id:
                raise ValidationError("song_id is required for YouTube processing")

            # Ensure song exists in database before creating job
            from app.db.database import get_db_session
            from app.repositories.song_repository import SongRepository

            with get_db_session() as session:
                repo = SongRepository(session)
                existing_song = repo.fetch(song_id)
                if not existing_song:
                    # Create song record with basic metadata using direct parameters
                    song_data = {
                        "id": song_id,
                        "title": title or "Unknown Title",
                        "artist": artist or "Unknown Artist",
                        "source": "youtube",
                        "video_id": video_id,
                        # Duration will be updated after download if possible
                        "duration": None,
                    }
                    created_song = repo.create(song_data)
                    if created_song:
                        from app.services.song_artist_service import (
                            set_song_credits,
                        )

                        set_song_credits(session, created_song, None)
                        session.commit()
                        logger.info("Created song record %s in database", song_id)
                    else:
                        raise ServiceError(f"Failed to create song record {song_id}")

            # Generate unique job ID
            job_id = str(uuid.uuid4())

            # Create and save job to database FIRST, before queuing Celery task
            from app.db.models import Job, JobStatus, JobStep
            from app.repositories import JobRepository

            job = Job(
                id=job_id,
                filename="original.mp3",
                status=JobStatus.PENDING,
                step=JobStep.DOWNLOAD,
                status_message="Queued for YouTube processing",
                progress=0,
                song_id=song_id,
                title=title or "Unknown Title",
                artist=artist or "Unknown Artist",
                created_at=datetime.now(timezone.utc),
                session_id=session_id,
                user_id=user_id,
            )

            # Save job to database using repository
            job_repository = JobRepository()
            job_repository.create(job)

            # Verify job was actually saved before proceeding
            saved_job = job_repository.get_by_id(job_id)
            if not saved_job:
                raise ServiceError(f"Failed to save job {job_id} to database")

            logger.debug("Job %s successfully saved to database", job_id)

            # Note: Thumbnail download is now handled by the Celery job to avoid
            # interfering with frontend stepper state due to database updates

            # Queue the Celery task for both audio processing and thumbnail download
            metadata_dict = {
                "artist": artist or "Unknown Artist",
                "title": title or "Unknown Title",
            }

            logger.info(
                "Submitting unified YouTube processing job %s for video %s",
                job_id,
                video_id,
            )

            # Use Celery app directly to avoid circular import
            from app.jobs.celery_app import celery

            task = celery.send_task(
                "process_youtube_job",
                args=[job_id, video_id, metadata_dict, engine_type],
            )

            # Update job with task ID
            job.task_id = task.id
            job_repository.update(job)

            logger.info(
                "Unified YouTube processing job %s queued successfully with task %s",
                job_id,
                task.id,
            )

            return job_id

        except Exception as e:
            logger.error(
                "Failed to queue YouTube processing for %s: %s", video_id_or_url, e
            )
            raise ServiceError(f"Failed to queue YouTube processing: {e}")

    def _extract_metadata_from_youtube_info(
        self, video_info: "dict[str, Any]"
    ) -> "dict[str, Any]":
        """Extract metadata from YouTube video info and return as dict for SongRepository.create or SongRepository.update()"""
        from app.utils.metadata import filter_youtube_metadata_for_storage

        # Extract channel ID with fallback to uploader_id
        channel_id = video_info.get("channel_id") or video_info.get("uploader_id")

        # Helper function to extract selected thumbnails
        def _extract_selected_thumbnails(video_info):
            thumbnails = video_info.get("thumbnails", [])
            if not thumbnails:
                return None

            # Select a few key thumbnail URLs
            selected = []
            for thumb in thumbnails:
                url = thumb.get("url")
                if url and any(
                    res in str(thumb.get("height", 0)) for res in ["120", "320", "640"]
                ):
                    selected.append(url)

            return selected[:3] if selected else None  # Limit to 3 thumbnails

        # Return dict that matches our SongRepository.create or SongRepository.update() parameters
        return {
            "title": video_info.get("title", "Unknown Title"),
            "artist": video_info.get("uploader", "Unknown Artist"),
            "duration": video_info.get("duration"),
            "source": "youtube",
            "source_url": video_info.get("webpage_url"),
            "video_id": video_info.get("id"),
            "uploader": video_info.get("uploader"),
            "uploader_id": video_info.get("uploader_id"),
            "channel": video_info.get("channel"),
            "channel_id": channel_id,
            "description": video_info.get("description"),
            "upload_date": (
                self._parse_upload_date(video_info.get("upload_date"))
                if video_info.get("upload_date")
                else None
            ),
        }

    def _parse_upload_date(self, upload_date_str: str) -> Optional[datetime]:
        """Parse upload date string to datetime object"""
        if not upload_date_str:
            return None

        try:
            # yt-dlp typically provides dates in YYYYMMDD format
            if len(upload_date_str) == 8:
                return datetime.strptime(upload_date_str, "%Y%m%d").replace(
                    tzinfo=timezone.utc
                )
        except (ValueError, TypeError):
            pass

        return None

    def _get_best_thumbnail_url(self, video_info: dict[str, Any]) -> Optional[str]:
        """Get the best quality thumbnail URL from video info"""
        thumbnails = video_info.get("thumbnails", [])

        if thumbnails:
            # Sort by preference (higher = better) and take the best
            best_thumb = max(thumbnails, key=lambda t: t.get("preference", -9999))
            if best_thumb.get("url"):
                return best_thumb.get("url")

        # First fallback: Check for single thumbnail field
        if video_info.get("thumbnail"):
            return video_info.get("thumbnail")

        # Final fallback: construct maxresdefault URL
        if video_info.get("id"):
            return (
                f"https://i.ytimg.com/vi_webp/{video_info.get('id')}/maxresdefault.webp"
            )

        return None

    def fetch_and_save_thumbnail(self, video_id: str, song_id: str) -> Optional[str]:
        """Fetch and save thumbnail for a video, returns best thumbnail URL on success"""
        try:
            # Extract video info without downloading
            video_info = self.extract_video_info(video_id)

            # Try multiple thumbnail sources with fallback
            successful_url = self._download_thumbnail_with_fallback(video_info, song_id)

            if not successful_url:
                logger.warning("All thumbnail sources failed for video %s", video_id)
                raise ServiceError("No valid thumbnail found")

            return successful_url

        except ServiceError:
            raise
        except Exception as e:
            logger.error(
                "Failed to fetch and save thumbnail for video %s: %s", video_id, e
            )
            raise ServiceError(f"Failed to fetch thumbnail: {e}")

    def _download_thumbnail_with_fallback(
        self, video_info: dict[str, Any], song_id: str
    ) -> Optional[str]:
        """Try multiple thumbnail sources with fallback, returns successful URL or None"""
        video_id = video_info.get("id")
        if not video_id:
            return None

        # Strategy 1: Try yt-dlp thumbnail URLs first
        thumbnails = video_info.get("thumbnails", [])
        if thumbnails:
            logger.info("Trying yt-dlp provided thumbnails for video %s", video_id)
            # Sort by preference and resolution for best quality first
            sorted_thumbnails = sorted(
                thumbnails,
                key=lambda t: (
                    t.get("preference", -9999),
                    t.get("width", 0) * t.get("height", 0),
                ),
                reverse=True,
            )

            for thumb in sorted_thumbnails[:3]:  # Try top 3 best thumbnails
                url = thumb.get("url")
                if url:
                    logger.info("Trying yt-dlp thumbnail: %s", url)
                    success, thumbnail_filename = self._download_and_save_thumbnail(
                        song_id, url
                    )
                    if success:
                        logger.info(
                            "✅ Successfully downloaded yt-dlp thumbnail: %s", url
                        )
                        self._update_song_thumbnail_in_db(song_id, thumbnail_filename)
                        return url
                    else:
                        logger.warning(
                            "❌ Failed to download yt-dlp thumbnail: %s", url
                        )

        # Strategy 2: Systematic URL construction fallback
        logger.info(
            "Falling back to systematic URL construction for video %s", video_id
        )
        formats_to_try = [
            ("maxresdefault", "webp"),  # 1920x1080 WebP
            ("maxresdefault", "jpg"),  # 1920x1080 JPG
            ("hqdefault", "webp"),  # 480x360 WebP
            ("hqdefault", "jpg"),  # 480x360 JPG
            ("mqdefault", "webp"),  # 320x180 WebP
            ("mqdefault", "jpg"),  # 320x180 JPG
            ("sddefault", "jpg"),  # 640x480 JPG
            ("default", "jpg"),  # 120x90 JPG
        ]

        for format_name, format_ext in formats_to_try:
            if format_ext == "webp":
                url = (
                    f"https://i.ytimg.com/vi_webp/{video_id}/{format_name}.{format_ext}"
                )
            else:
                url = f"https://i.ytimg.com/vi/{video_id}/{format_name}.{format_ext}"

            success, thumbnail_filename = self._download_and_save_thumbnail(
                song_id, url
            )
            if success:
                logger.info("Downloaded thumbnail: %s (%s)", format_name, format_ext)
                self._update_song_thumbnail_in_db(song_id, thumbnail_filename)
                return url

        logger.warning("All thumbnail download attempts failed for video %s", video_id)
        return None

    def _get_best_quality_thumbnail(self, video_info: dict[str, Any]) -> Optional[str]:
        """Get best quality thumbnail using systematic fallback chain"""
        video_id = video_info.get("id")
        if not video_id:
            return None

        # Fallback chain as described in architecture
        formats_to_try = [
            ("maxresdefault", "webp"),  # 1920x1080 WebP
            ("maxresdefault", "jpg"),  # 1920x1080 JPG
            ("hqdefault", "webp"),  # 480x360 WebP
            ("hqdefault", "jpg"),  # 480x360 JPG
            ("mqdefault", "webp"),  # 320x180 WebP
            ("mqdefault", "jpg"),  # 320x180 JPG
            ("sddefault", "jpg"),  # 640x480 JPG
            ("default", "jpg"),  # 120x90 JPG
        ]

        # First, try to use yt-dlp's preference system
        thumbnails = video_info.get("thumbnails", [])
        if thumbnails:
            # Sort by preference (higher = better) and resolution
            best_thumb = max(
                thumbnails,
                key=lambda t: (
                    t.get("preference", -9999),
                    t.get("width", 0) * t.get("height", 0),
                ),
            )
            if best_thumb.get("url"):
                return best_thumb.get("url")

        # Fallback to systematic URL construction
        for format_name, format_ext in formats_to_try:
            if format_ext == "webp":
                url = (
                    f"https://i.ytimg.com/vi_webp/{video_id}/{format_name}.{format_ext}"
                )
            else:
                url = f"https://i.ytimg.com/vi/{video_id}/{format_name}.{format_ext}"

            # Quick check if this format exists (optional, can be removed for performance)
            if self._check_thumbnail_exists(url):
                logger.info(
                    "Selected thumbnail format %s.%s for video %s",
                    format_name,
                    format_ext,
                    video_id,
                )
                return url

        logger.warning("No valid thumbnail found for video %s", video_id)
        return None

    def _check_thumbnail_exists(self, url: str) -> bool:
        """Quick HTTP HEAD request to check if thumbnail exists"""
        try:
            import requests

            response = requests.head(url, timeout=5)
            return response.status_code == 200
        except Exception:
            return False  # Return False if we can't check

    def _download_and_save_thumbnail(
        self, song_id: str, thumbnail_url: str
    ) -> tuple[bool, str]:
        """Download and save thumbnail to file system, returns (success, filename)"""
        try:
            # Determine file extension from URL (prefer WebP, fallback to JPG)
            from urllib.parse import urlparse

            parsed_url = urlparse(thumbnail_url)
            url_path = parsed_url.path.lower()

            if ".webp" in url_path:
                extension = "webp"
            elif ".png" in url_path:
                extension = "png"
            else:
                extension = "jpg"  # Default fallback

            # Get song directory and create proper thumbnail path
            song_dir = self.file_service.get_song_directory(song_id)
            thumbnail_filename = f"thumbnail.{extension}"
            thumbnail_path = song_dir / thumbnail_filename

            # Use existing thumbnail download function
            from .file_management import download_image

            success = download_image(thumbnail_url, thumbnail_path)

            if success:
                return True, thumbnail_filename
            else:
                return False, ""

        except Exception as e:
            logger.error("Error downloading thumbnail for song %s: %s", song_id, e)
            return False, ""

    def _update_song_thumbnail_in_db(
        self, song_id: str, thumbnail_filename: str
    ) -> None:
        """Update database with thumbnail information"""
        try:
            from app.db.database import get_db_session
            from app.repositories.song_repository import SongRepository

            thumbnail_path = f"{song_id}/{thumbnail_filename}"
            with get_db_session() as session:
                repo = SongRepository(session)
                updated_song = repo.update(song_id, thumbnail_path=thumbnail_path)
            if not updated_song:
                logger.warning(
                    "Failed to update thumbnail in database for song %s", song_id
                )
        except Exception as e:
            logger.error(
                "Failed to update database thumbnail for song %s: %s", song_id, e
            )

    def _extract_audio_duration(self, audio_path) -> Optional[float]:
        """Extract duration from audio file using librosa"""
        try:
            import librosa

            duration = librosa.get_duration(path=str(audio_path))
            return float(duration)
        except Exception as e:
            logger.warning(
                "Failed to extract duration from audio file %s: %s", audio_path, e
            )
            return None
