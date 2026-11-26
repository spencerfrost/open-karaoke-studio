"""Where log lines end up: API vs Celery worker, and what get_db reports."""

import logging
import logging.config

import pytest
from fastapi import HTTPException

from app.api.dependencies import get_db
from app.config import get_config
from app.config.logging import LoggingConfig, send_worker_logs_to_celery_file


def _handler_names(logger_name: str) -> set[str]:
    return {h.name for h in logging.getLogger(logger_name).handlers if h.name}


@pytest.fixture
def fresh_logging(tmp_path, monkeypatch):
    """Apply the real logging config into tmp_path; put the suite's back after."""
    config = get_config()
    monkeypatch.setattr(config, "LOG_DIR", tmp_path)
    logging.config.dictConfig(LoggingConfig(config).setup_logging("development"))
    yield tmp_path
    monkeypatch.undo()
    logging.config.dictConfig(LoggingConfig(get_config()).setup_logging("development"))


def test_the_api_writes_app_logs_to_app_log(fresh_logging):
    assert "file_info" in _handler_names("app")
    assert "file_info" in _handler_names("")


def test_uvicorn_server_errors_reach_app_log(fresh_logging):
    logging.getLogger("uvicorn.error").error("Exception in ASGI application")
    for handler in logging.getLogger("uvicorn").handlers:
        handler.flush()

    assert "Exception in ASGI application" in (fresh_logging / "app.log").read_text()


def test_uvicorn_request_lines_stay_on_the_console(fresh_logging):
    assert _handler_names("uvicorn.access") == {"uvicorn_access"}
    assert logging.getLogger("uvicorn.access").propagate is False


def test_httpx_request_lines_are_left_out(fresh_logging):
    logging.getLogger("httpx").info("HTTP Request: GET https://musicbrainz.org")

    app_log = fresh_logging / "app.log"
    assert not app_log.exists() or "musicbrainz" not in app_log.read_text()
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)


def test_a_worker_writes_app_logs_to_celery_log(fresh_logging):
    send_worker_logs_to_celery_file()

    for name in ("", "app"):
        handlers = _handler_names(name)
        assert "file_celery" in handlers
        assert "file_info" not in handlers

    logging.getLogger("app.services.example").info("separating song s1")
    for handler in logging.getLogger("app").handlers:
        handler.flush()
    assert "separating song s1" in (fresh_logging / "celery.log").read_text()
    app_log = fresh_logging / "app.log"
    assert not app_log.exists() or "separating song s1" not in app_log.read_text()


def test_the_lyrics_timing_file_keeps_its_own_route_in_a_worker(fresh_logging):
    send_worker_logs_to_celery_file()

    assert _handler_names("app.services.lyrics_timing") == {"file_lyrics_timing"}


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)


@pytest.fixture
def db_errors():
    """ERROR records from get_db's logger ("app" doesn't propagate to caplog)."""
    collect = _Collect()
    logger = logging.getLogger("app.api.dependencies")
    logger.addHandler(collect)
    yield collect.records
    logger.removeHandler(collect)


def test_get_db_does_not_report_an_http_error_the_route_chose(db_errors):
    session = get_db()
    next(session)

    with pytest.raises(HTTPException):
        session.throw(HTTPException(status_code=404, detail="no"))

    assert db_errors == []


def test_get_db_reports_an_unexpected_error_with_its_traceback(db_errors):
    session = get_db()
    next(session)

    with pytest.raises(RuntimeError):
        session.throw(RuntimeError("boom"))

    [record] = db_errors
    assert record.exc_info is not None
