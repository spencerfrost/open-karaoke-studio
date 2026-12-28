"""Tests for the supervisor and its lanes, with real processes: a lane that
segfaults, one killed mid-task, one asked to stop."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from app.db.database import engine
from app.db.models import DbJob, Job, JobStatus, JobStep, QueuedTask
from app.jobs import worker
from app.jobs.task_queue import LANES, task_queue
from app.repositories.job_repository import JobRepository
from app.utils.cleanup_jobs import recover_tasks

AUDIO = LANES[0]
LANE_SCRIPT = str(Path(__file__).with_name("lane_with_test_tasks.py"))


def _wait_for(condition, what, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := condition():
            return value
        time.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {what}")


def _is_alive(pid):
    # ps, not /proc, which a Mac doesn't have
    ps = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    )
    state = ps.stdout.strip()
    return bool(state) and not state.startswith("Z")


@pytest.fixture
def supervisor(monkeypatch):
    """A supervisor with one real lane, ticked by the test."""
    monkeypatch.setattr(worker, "RESTART_DELAY_SECONDS", 0.1)
    supervisor = worker.Supervisor()
    lane = worker.LaneProcess(AUDIO, [sys.executable, LANE_SCRIPT, AUDIO.name])
    supervisor.lanes = [lane]
    yield supervisor
    lane.kill()


@pytest.fixture
def notes(tmp_path):
    path = tmp_path / "notes"
    path.touch()
    return path


def _until(supervisor, condition, what):
    def check():
        supervisor.tick()
        return condition()

    return _wait_for(check, what)


def _status(task_id):
    return task_queue.outcome(task_id).status


def test_runs_tasks_and_reports_the_lane(supervisor, notes):
    for text in ("one", "two"):
        last = task_queue.send_task("note", args=[str(notes), text], queue="audio")

    _until(supervisor, lambda: _status(last) == "done", "both tasks")

    assert notes.read_text().split() == ["one", "two"]
    assert task_queue.lanes_up() == [AUDIO]


def test_a_segfault_is_tried_once_more(supervisor, notes):
    task_id = task_queue.send_task("segfault", args=[str(notes), 1], queue="audio")
    after = task_queue.send_task("note", args=[str(notes), "next"], queue="audio")

    _until(supervisor, lambda: _status(task_id) == "done", "the second try")

    assert task_queue.outcome(task_id).result == "survived"
    # The second try waits behind what was already in the queue.
    assert _status(after) == "done"
    assert notes.read_text().splitlines() == ["crashes 0", "next", "crashes 1"]


def test_a_song_that_always_crashes_fails_and_the_rest_go_on(supervisor, notes):
    task_id = task_queue.send_task("segfault", args=[str(notes), 9], queue="audio")
    task_queue.send_task("note", args=[str(notes), "next"], queue="audio")

    _until(supervisor, lambda: _status(task_id) == "failed", "it to be given up on")

    assert notes.read_text().splitlines() == ["crashes 0", "next", "crashes 1"]
    after = task_queue.send_task("note", args=[str(notes), "later"], queue="audio")
    _until(supervisor, lambda: _status(after) == "done", "the lane to carry on")


def test_cancelling_a_running_job_stops_the_work(supervisor, notes, add_song, db):
    from app.services.jobs_service import JobsService

    add_song("song-1", status="processing")
    task_id = task_queue.send_task("sleep", args=[str(notes), 60], queue="audio")
    JobRepository().create(
        Job(
            id="job-1",
            filename="original.mp3",
            status=JobStatus.PROCESSING,
            step=JobStep.SEPARATE,
            song_id="song-1",
            task_id=task_id,
        )
    )
    _until(supervisor, lambda: "child" in notes.read_text(), "the task to start")
    child = int(notes.read_text().split()[-1])
    assert _is_alive(child)

    assert JobsService().cancel_job("job-1") is True
    # The worker's last progress save can land after the cancel.
    db.query(DbJob).update({"status": "processing"})
    db.commit()
    supervisor.tick()

    assert _status(task_id) == "cancelled"
    assert not _is_alive(child)
    assert JobRepository().get_job("job-1").status == JobStatus.CANCELLED
    from app.db.models import DbSong

    db.expire_all()
    assert db.get(DbSong, "song-1").status == "error"

    # And the lane comes straight back for the next one.
    after = task_queue.send_task("note", args=[str(notes), "next"], queue="audio")
    _until(supervisor, lambda: _status(after) == "done", "the next task")
    assert "finished" not in notes.read_text()


def test_stopping_waits_for_the_running_task(supervisor, notes):
    running = task_queue.send_task("sleep", args=[str(notes), 2], queue="audio")
    waiting = task_queue.send_task("note", args=[str(notes), "later"], queue="audio")
    _until(supervisor, lambda: "child" in notes.read_text(), "the task to start")
    lane = supervisor.lanes[0]

    lane.stop()
    _wait_for(lambda: not lane.is_up, "the lane to exit")

    assert lane.process.returncode == 0
    assert (_status(running), _status(waiting)) == ("done", "queued")


def test_a_lane_ends_with_its_supervisor(notes):
    """A killed supervisor closes the pipe; nothing may be left on the GPU."""
    task_id = task_queue.send_task("sleep", args=[str(notes), 60], queue="audio")
    lane = subprocess.Popen(
        [sys.executable, LANE_SCRIPT, AUDIO.name],
        stdin=subprocess.PIPE,
        start_new_session=True,
    )
    _wait_for(lambda: "child" in notes.read_text(), "the task to start")
    child = int(notes.read_text().split()[-1])

    lane.stdin.close()
    lane.wait(timeout=10)

    _wait_for(lambda: not _is_alive(child), "the task's own process to end")
    assert _status(task_id) == "running"  # Until the next start settles it.


class TestOnlyWorker:
    @pytest.fixture
    def workers(self):
        made = [worker.OnlyWorker(), worker.OnlyWorker()]
        yield made
        for one in made:
            one.release()

    @staticmethod
    def _drop_connection(only_worker):
        """What a PostgreSQL restart does to the connection holding the lock."""
        pid = only_worker._connection.execute(text("SELECT pg_backend_pid()")).scalar()
        with engine.connect() as connection:
            connection.execute(text(f"SELECT pg_terminate_backend({pid}, 5000)"))

    def test_a_second_one_waits_for_the_first(self, workers, monkeypatch):
        first, second = workers
        waits = []

        def wait(seconds):
            waits.append(seconds)
            first.release()

        monkeypatch.setattr(worker.time, "sleep", wait)
        first.wait()
        second.wait()

        assert len(waits) == 1
        assert second.still_is()

    def test_takes_the_lock_back_after_losing_its_connection(self, workers):
        first, second = workers
        first.wait()
        self._drop_connection(first)

        assert first.still_is()
        assert not second.still_is()

    def test_stops_at_once_when_another_worker_took_over(self, workers):
        first, second = workers
        first.wait()
        supervisor = worker.Supervisor(first)
        supervisor.lanes = []
        self._drop_connection(first)
        second.wait()

        supervisor.tick()

        assert supervisor.stopping.is_set()
        assert supervisor._kill_now.is_set()


class TestRecoverTasks:
    def _running(self, name, queue, **kwargs):
        task_id = task_queue.send_task(name, queue=queue, kwargs=kwargs)
        task_queue.claim((queue,))
        return task_id

    def test_a_job_goes_back_to_waiting(self):
        task_id = self._running("align_song_lyrics", "lyrics")
        JobRepository().create(
            Job(
                id="lyrics-align:s",
                filename="f",
                status=JobStatus.PROCESSING,
                step=JobStep.ALIGN,
                task_id=task_id,
            )
        )

        assert recover_tasks(["lyrics", "lyrics_backfill"]) == 1

        assert _status(task_id) == "queued"
        assert JobRepository().get_job("lyrics-align:s").status == JobStatus.PENDING

    def test_a_batch_runs_task_isnt_repeated(self):
        """The run is resumed with a task of its own (resume_interrupted_runs)."""
        task_id = self._running("batch_backfill_loudness", "enrichment", run_id=1)

        recover_tasks(["enrichment"])

        assert _status(task_id) == "failed"

    def test_other_lanes_are_left_alone(self):
        task_id = self._running("align_song_lyrics", "lyrics")

        assert recover_tasks(["audio", "audio_backfill"]) == 0
        assert _status(task_id) == "running"


def test_the_supervisor_loads_no_gpu_code():
    """Else a crash in it could take the supervisor down, and it would hold
    GPU memory of its own."""
    code = (
        "import sys; import app.jobs.worker, app.utils.cleanup_jobs, "
        "app.db.database; print('torch' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parents[2],
        env=os.environ,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "False"


def test_waiting_tasks_survive_a_restart(db):
    task_queue.send_task("note", queue="audio")

    recover_tasks(["audio"])

    assert db.query(QueuedTask).one().status == "queued"
