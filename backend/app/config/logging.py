"""
Centralized logging configuration for Open Karaoke Studio backend.
Provides file-based persistent logging with rotation and proper formatting.
"""

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from app.config import get_config

from .base import BaseConfig

try:
    import colorlog

    COLORLOG_AVAILABLE = True
except ImportError:
    COLORLOG_AVAILABLE = False


class TimezoneFormatter(logging.Formatter):
    """Custom formatter that converts timestamps to a specified timezone."""

    def __init__(self, fmt=None, datefmt=None, timezone="UTC"):
        super().__init__(fmt, datefmt)
        self.timezone = ZoneInfo(timezone)

    def formatTime(self, record, datefmt=None):
        """Convert the timestamp to the specified timezone."""
        dt = datetime.fromtimestamp(record.created, tz=self.timezone)
        if datefmt:
            return dt.strftime(datefmt)
        else:
            return dt.strftime("%Y-%m-%d %H:%M:%S %Z")


if COLORLOG_AVAILABLE:

    class PrefixedColorFormatter(colorlog.ColoredFormatter):
        """Console formatter with [API]/[JOB] prefix and shortened logger name."""

        def __init__(self, *args, timezone="UTC", **kwargs):
            super().__init__(*args, **kwargs)
            self.timezone = ZoneInfo(timezone)

        def formatTime(self, record, datefmt=None):
            dt = datetime.fromtimestamp(record.created, tz=self.timezone)
            return dt.strftime(datefmt or "%H:%M:%S")

        # Set in a Celery worker, where every line is job work (see
        # send_worker_logs_to_celery_file).
        worker_process = False

        def format(self, record):
            name = record.name or ""
            if (
                self.worker_process
                or name.startswith("celery")
                or name.startswith("app.jobs")
            ):
                record.source_tag = "[JOB]"
            else:
                record.source_tag = "[API]"
            short = name.removeprefix("app.")
            record.short_name = short[:25]
            return super().format(record)

else:
    PrefixedColorFormatter = None


class LoggingConfig:
    """Centralized logging configuration"""

    def __init__(self, config: BaseConfig):
        self.config = config
        self.log_dir = Path(config.LOG_DIR)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.timezone = config.TIMEZONE

    def setup_logging(self, environment: str = "development") -> dict[str, Any]:
        """Setup logging configuration based on environment"""

        # Base log configuration
        log_config = {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "detailed": {
                    "()": TimezoneFormatter,
                    "format": (
                        "%(asctime)s - %(name)s - %(levelname)s - "
                        "%(filename)s:%(lineno)d - %(funcName)s - %(message)s"
                    ),
                    "datefmt": "%Y-%m-%d %H:%M:%S %Z",
                    "timezone": self.timezone,
                },
                "simple": (
                    {
                        "()": PrefixedColorFormatter,
                        "fmt": (
                            "%(asctime)s %(source_tag)s %(log_color)s%(levelname)-8s%(reset)s "
                            "%(white)s%(short_name)-25s%(reset)s %(message)s"
                        ),
                        "datefmt": "%H:%M:%S",
                        "timezone": self.timezone,
                        "log_colors": {
                            "DEBUG": "cyan",
                            "INFO": "green",
                            "WARNING": "yellow",
                            "ERROR": "red",
                            "CRITICAL": "bold_red,bg_white",
                        },
                        "secondary_log_colors": {},
                        "style": "%",
                    }
                    if COLORLOG_AVAILABLE
                    else {
                        "()": TimezoneFormatter,
                        "format": "%(asctime)s [%(name)s] %(levelname)-8s %(message)s",
                        "datefmt": "%H:%M:%S",
                        "timezone": self.timezone,
                    }
                ),
                "uvicorn_access": {
                    "()": "uvicorn.logging.AccessFormatter",
                    "fmt": '%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
                },
                "json": {
                    "()": "pythonjsonlogger.json.JsonFormatter",
                    "format": (
                        "%(asctime)s %(name)s %(levelname)s %(filename)s "
                        "%(lineno)d %(funcName)s %(message)s"
                    ),
                },
            },
            # The API and every Celery worker write these files at once (in prod
            # from two containers sharing the logs volume). A plain rotating
            # handler in each process rotates on its own and keeps writing to the
            # renamed file; this one locks so all of them rotate together.
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "level": "INFO",
                    "formatter": "simple",
                    "stream": "ext://sys.stdout",
                },
                "uvicorn_access": {
                    "class": "logging.StreamHandler",
                    "formatter": "uvicorn_access",
                    "stream": "ext://sys.stdout",
                },
                "file_info": {
                    "class": "concurrent_log_handler.ConcurrentRotatingFileHandler",
                    "level": "INFO",
                    "formatter": "detailed",
                    "filename": str(self.log_dir / "app.log"),
                    "maxBytes": 10485760,
                    "backupCount": 5,
                    "encoding": "utf8",
                },
                "file_celery": {
                    "class": "concurrent_log_handler.ConcurrentRotatingFileHandler",
                    "level": "INFO",
                    "formatter": "detailed",
                    "filename": str(self.log_dir / "celery.log"),
                    "maxBytes": 10485760,
                    "backupCount": 5,
                    "encoding": "utf8",
                },
                "file_lyrics_timing": {
                    "class": "concurrent_log_handler.ConcurrentRotatingFileHandler",
                    "level": "INFO",
                    "formatter": "json",
                    "filename": str(self.log_dir / "lyrics_timing.jsonl"),
                    "maxBytes": 10485760,
                    "backupCount": 5,
                    "encoding": "utf8",
                },
            },
            "loggers": {
                # Root logger
                "": {
                    "level": "INFO",
                    "handlers": [
                        "console",
                        "file_info",
                    ],
                    "propagate": False,
                },
                # App-specific loggers
                "app": {
                    "level": "INFO",
                    "handlers": [
                        "console",
                        "file_info",
                    ],
                    "propagate": False,
                },
                # Celery loggers
                "celery": {
                    "level": "INFO",
                    "handlers": [
                        "console",
                        "file_celery",
                    ],
                    "propagate": False,
                },
                "celery.task": {
                    "level": "INFO",
                    "handlers": [
                        "console",
                        "file_celery",
                    ],
                    "propagate": False,
                },
                "app.services.lyrics_timing": {
                    "level": "INFO",
                    "handlers": ["file_lyrics_timing"],
                    "propagate": False,
                },
                # uvicorn sets up its own loggers before it imports the app,
                # and they write to the console only. Taking over "uvicorn" puts
                # its startup lines, server errors and "Exception in ASGI
                # application" tracebacks (uvicorn.error, which passes up to
                # it) in app.log too. Configuring "uvicorn" resets its child
                # loggers, so "uvicorn.access" is set again here: one line per
                # request, console only, in uvicorn's own format.
                "uvicorn": {
                    "level": "INFO",
                    "handlers": ["console", "file_info"],
                    "propagate": False,
                },
                "uvicorn.access": {
                    "level": "INFO",
                    "handlers": ["uvicorn_access"],
                    "propagate": False,
                },
                # Third-party loggers (reduce noise)
                # httpx logs every request at INFO (MusicBrainz, lyrics sources)
                "httpx": {
                    "level": "WARNING",
                    "handlers": ["console"],
                    "propagate": False,
                },
                "urllib3": {
                    "level": "WARNING",
                    "handlers": ["console"],
                    "propagate": False,
                },
                "requests": {
                    "level": "WARNING",
                    "handlers": ["console"],
                    "propagate": False,
                },
                "werkzeug": {
                    "level": "WARNING",
                    "handlers": ["console"],
                    "propagate": False,
                },
                "yt_dlp": {
                    "level": "WARNING",
                    "handlers": ["console"],
                    "propagate": False,
                },
                "multiprocessing": {
                    "level": "WARNING",
                    "handlers": ["console"],
                    "propagate": False,
                },
            },
        }

        # Environment-specific adjustments
        if environment == "production":
            # Add JSON logging for production monitoring
            log_config["handlers"]["file_json"] = {
                "class": "concurrent_log_handler.ConcurrentRotatingFileHandler",
                "level": "INFO",
                "formatter": "json",
                "filename": str(self.log_dir / "app.json"),
                "maxBytes": 10485760,
                "backupCount": 10,
                "encoding": "utf8",
            }
            log_config["loggers"]["app"]["handlers"].append("file_json")

        elif environment == "testing":
            # Testing: Minimal logging
            log_config["loggers"][""]["level"] = "WARNING"

        # The console shows LOG_LEVEL and up; the files keep INFO either way.
        default_console_level = "INFO" if environment == "development" else "WARNING"
        log_config["handlers"]["console"]["level"] = (
            self.config.LOG_LEVEL or default_console_level
        )

        return log_config

    def configure_celery_logging(self) -> dict[str, Any]:
        """Configure Celery-specific logging"""
        # Set timezone for Celery logging
        os.environ.setdefault("TZ", self.timezone)

        return {
            "task_always_eager": False,
            "worker_log_format": (
                "%(asctime)s [JOB] %(levelname)-8s %(name)s - %(message)s"
            ),
            "worker_task_log_format": (
                "%(asctime)s [JOB] %(levelname)-8s %(task_name)s[%(task_id)s] - %(message)s"
            ),
            "worker_log_color": False,  # Disable color in files
            "worker_redirect_stdouts": True,
            "worker_redirect_stdouts_level": "INFO",
            "task_track_started": True,
            "task_send_sent_event": True,
            "worker_send_task_events": True,
            "worker_hijack_root_logger": False,  # Don't override our config
        }


# Module-level variable to track logging initialization
_logging_initialized = False


def setup_logging(config: BaseConfig):
    """Initialize logging configuration"""
    global _logging_initialized

    # Prevent duplicate logging setup
    if _logging_initialized:
        return LoggingConfig(config or get_config())

    if config is None:
        config = get_config()

    environment = os.getenv("ENVIRONMENT", "development").lower()
    logging_config = LoggingConfig(config)
    log_dict_config = logging_config.setup_logging(environment=environment)

    # Apply the logging configuration
    import logging.config as logging_config_module

    logging_config_module.dictConfig(log_dict_config)

    # Mark logging as initialized
    _logging_initialized = True

    # Minimal logging initialization message
    log = logging.getLogger(__name__)
    log.debug("Logging configured for %s", environment)

    return logging_config


def send_worker_logs_to_celery_file() -> None:
    """Make a Celery worker write all of its logs to celery.log.

    A job logs through its own module and through every service it calls
    (separation engines, lyrics, MusicBrainz), and those use ``app.*`` loggers
    that write to app.log. Run once at worker start, before any task, so one
    song's processing reads top to bottom in one file. The API process never
    calls this and keeps writing app.log.
    """
    # dictConfig names each handler after its key in the "handlers" section.
    handlers = {
        handler.name: handler
        for name in ("", "app", "celery")
        for handler in logging.getLogger(name).handlers
    }
    app_file = handlers.get("file_info")
    celery_file = handlers.get("file_celery")
    if app_file is None or celery_file is None:
        return
    for name in ("", "app"):
        logger = logging.getLogger(name)
        if app_file in logger.handlers:
            logger.removeHandler(app_file)
            logger.addHandler(celery_file)
    app_file.close()

    console = handlers.get("console")
    if console is not None and PrefixedColorFormatter is not None:
        if isinstance(console.formatter, PrefixedColorFormatter):
            console.formatter.worker_process = True


def get_structured_logger(name: str, extra_fields: Optional[dict[str, Any]] = None):
    """Get a logger with structured logging support"""
    logger = logging.getLogger(name)

    if extra_fields:
        # Create a LoggerAdapter to add extra fields
        return logging.LoggerAdapter(logger, extra_fields)

    return logger
