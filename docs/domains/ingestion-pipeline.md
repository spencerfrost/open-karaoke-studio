# Ingestion & Processing Pipeline

How a YouTube URL becomes a set of karaoke tracks on disk: search → download → source
separation → enrichment → the progress bar you see in the UI.

## The slice at a glance

```mermaid
flowchart TB
    subgraph FE["Frontend"]
        Search["AddSongFlow<br/><i>song-library.md</i>"]
        Creation["useSongCreation"]
        WSHook["useJobsWebSocket"]
        Sync["useJobsSync (App.tsx)"]
        Store["processingIndicatorsStore<br/><i>keyed by song_id</i>"]
        Tracker["jobTrackerStore<br/><i>one timeline per song</i>"]
        WSSvc["jobsWebSocketService<br/><i>module singleton</i>"]
    end

    subgraph API["API process (FastAPI, :5123)"]
        YT["/api/youtube/*"]
        YTM["/api/youtube-music/*"]
        Jobs["/api/jobs/*"]
        WSJobs["/ws/jobs"]
        YTSvc["YouTubeService"]
        JobsSvc["JobsService"]
    end

    subgraph Broker["Redis"]
        QA(["queue: audio<br/>then audio_backfill"])
        QE(["queue: enrichment"])
        QL(["queue: lyrics<br/>then lyrics_backfill"])
    end

    subgraph Worker["Celery workers (separate processes)"]
        Audio["audio worker<br/>concurrency=1"]
        Enrich["enrichment worker<br/>concurrency=3"]
        Lyrics["lyrics worker<br/>concurrency=1"]
    end

    Engines["separation_engines/<br/>Demucs · Roformer · three_track"]
    DB[("SQLite / Postgres<br/>songs · jobs")]
    Disk[("karaoke_library/{song_id}/")]

    Search --> Creation --> YT
    YTM -.->|browse/search| Search
    YT --> YTSvc --> DB
    YTSvc -->|send_task| QA
    QA --> Audio --> Engines --> Disk
    Audio -->|send_task| QE & QL
    QE --> Enrich
    QL --> Lyrics
    Audio --> DB
    Jobs --> JobsSvc --> DB
    WSJobs --> JobsSvc
    WSSvc <-->|"poll every 3s"| WSJobs
    WSHook --> WSSvc
    Sync --> WSHook --> Store
    WSHook --> Tracker

    style Engines fill:#2d3748,color:#fff
    style Disk fill:#2d3748,color:#fff
    style DB fill:#2d3748,color:#fff
```

The single most important structural fact: **the API process and the Celery workers do not
share memory, and there is no pub/sub between them.** Everything the UI knows about a running
job it learns by polling the API process, which reads the `jobs` table. See
[How progress actually reaches the UI](#how-progress-actually-reaches-the-ui).

## Entry points

| Route | Auth | What it does |
|---|---|---|
| `GET /api/youtube/search` | host **or** session member, 30/min per IP | yt-dlp flat search, returns video candidates with their `library` state |
| `GET /api/youtube/preview/{video_id}` | none (it's an `<audio>` src), 30/min per IP | 302 redirect to a direct audio stream URL — no download |
| `POST /api/songs/from-youtube` | host **or** session member | What the add-song page calls. Checks the demo quota, restarts the song's failed copy if that's the only one, otherwise creates the song row; queues `process_youtube_job`, broadcasts `job_created`, returns `202` with `songId` and `jobId`. `409` when a working copy exists |
| `POST /api/youtube/download` | host **or** session member | Queues `process_youtube_job` for a song row that already exists (`POST /api/songs` first), returns `202` with `jobId` |
| `GET /api/youtube-music/search`, `/suggestions`, `/artist/{id}`, `/artist/{id}/songs`, `/album/{id}/tracks` | host **or** session member, rate limited per IP | `ytmusicapi` browse, in FastAPI's threadpool. Each song carries `library`: ready, processing, or failed (the only copy; adding restarts it), matched by `video_id` or artist + title in two queries per list. `502` when YouTube Music fails |
| `POST /api/songs/{id}/replace-youtube` | admin | Re-ingest an existing song from a different video (same `download_and_process_async` path) |
| `POST /api/songs/{id}/retry` | host or session member | Restart a **failed** song from its own `video_id` (409 for any other status) |
| `POST /api/songs/from-upload` | admin | Add a song from an MP3, for one that isn't on YouTube (the admin "Upload a song" page). Matches the library by artist + title like a YouTube add: `409` for a working copy, a failed copy gets the file. Saves `original.mp3`, queues `process_audio_job`, broadcasts `job_created` at `separate`. `400` for a file that isn't an MP3 |
| `POST /api/songs/{id}/replace-upload` | admin | Upload an MP3 for an existing song, queues `process_audio_job`. `400` for a file that isn't an MP3 |
| `POST /api/songs/{id}/reprocess` | admin | Re-separate the song's existing `original.mp3` with another engine, queues `process_audio_job` |
| `GET /api/jobs`, `/api/jobs/status`, `/api/jobs/{id}` | admin | Read job state |
| `POST /api/jobs/{id}/cancel` | admin | Revokes the Celery task (`SIGTERM`) and marks the job cancelled |

Files: [api/youtube.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/api/youtube.py),
[api/youtube_music.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/api/youtube_music.py),
[api/jobs.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/api/jobs.py).

An upload has no download step: `queue_uploaded_audio` in
[song_intake_service.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/song_intake_service.py)
writes the file to `original.mp3` and creates the job at `separate`, and `process_audio_job` sends
the same enrichment tasks the YouTube flow sends after its download. Only MP3s are taken, since
everything downstream reads `original.mp3`. An uploaded song has no `video_id`, so retry and the
audio-source upgrade skip it; replace-upload is how to give it new audio.

## One song's journey

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant FE as useSongCreation
    participant API as FastAPI
    participant DB as Database
    participant R as Redis
    participant W as audio worker
    participant E as Separation engine
    participant EW as enrichment/lyrics workers

    U->>FE: picks a search result
    FE->>API: POST /api/songs/from-youtube (video_id, title, artists)
    API->>API: enforce_demo_download_quota → 429 if over
    API->>DB: insert song (status "processing"), or restart its failed copy
    API->>DB: insert job (PENDING, progress 0)
    API->>R: send_task process_youtube_job
    API->>DB: save job.task_id
    API-->>FE: 202 { songId, jobId }
    API-)FE: ws job_created (fires once, from the API process)

    R->>W: process_youtube_job
    W->>DB: job → DOWNLOADING, step download, 5%
    W-)R: fetch_song_artwork
    W->>W: yt-dlp → original.mp3 (10%)
    W->>DB: song.duration, video_is_album_art (from yt-dlp's info)
    W->>DB: job → PROCESSING, step separate, 12%
    W-)R: fingerprint_single_song · prefetch_song_lyrics
    W->>E: run_separation_with_fallback(engine_type)
    E-->>W: status strings → progress mapper → DB writes
    E-)W: on_vocals_ready(vocals.mp3) once backing_vocals.mp3 is written too
    W-)R: align_song_lyrics
    E-->>W: instrumental.mp3
    W-)R: detect_song_loudness · detect_song_singing_map (both read the stems, so they wait for separation)
    W->>DB: song.engine_type, duration, status "processed"
    R-)R: detect_song_vocal_range, from whichever of singing map and alignment finishes second
    W->>DB: job → COMPLETED 100% (the row stays)
    R->>EW: enrichment + lyrics tasks run independently

    loop every 3s while any job is active
        FE->>API: ws request_jobs_list
        API->>DB: read in-flight jobs
        API-->>FE: jobs_list
    end
```

Song row creation (step 4) is covered in [song-library.md](song-library.md); it's shown here
because the row and its job are made in the same request.

## Backend walkthrough

### Queueing (`YouTubeService.download_and_process_async`)

[services/youtube_service.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/youtube_service.py) does five things, in
this order, and the order matters:

1. Normalises the input — accepts either a bare video ID or a full URL.
2. Ensures a `songs` row exists, creating a minimal one (`source: "youtube"`) if not.
3. Creates the `jobs` row **before** dispatching to Celery, then re-reads it to confirm the
   write landed. This is deliberate: the worker's first act is `JobRepository.get_by_id`, and a
   task that outruns its own job row is the classic race here (`process_audio_job` still carries
   a three-attempt exponential retry for exactly that reason).
4. `celery.send_task("process_youtube_job", …)`.
5. Writes `task_id` back onto the job so `POST /api/jobs/{id}/cancel` can revoke it.

The API layer then broadcasts `job_created` on `/ws/jobs` — the one and only real server-push
event in this pipeline, because it happens inside the API process.

### Workers and queues

Three workers, started by [celery_workers.sh](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/celery_workers.sh) in dev (via `run_celery.sh`) and in the prod
`celery` container alike, consuming queues routed by task name in
[jobs/celery_app.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/celery_app.py):

| Worker | Concurrency | Queues | Tasks |
|---|---|---|---|
| `audio` | 1 | `audio`, then `audio_backfill` | `process_youtube_job`, `process_audio_job` on `audio`; a library run's `upgrade_song_audio_source` on `audio_backfill` |
| `lyrics` | 1 | `lyrics`, then `lyrics_backfill` | `align_song_lyrics`: a new song's or a person's on `lyrics`, a library run's on `lyrics_backfill` |
| `enrichment` | 3 | `enrichment` | artwork, loudness, singing map, vocal range, album-art video, fingerprint, artist credits, `update_song_step`, all `batch_*`, and — by falling through to the default queue — `prefetch_song_lyrics` |

The split follows one rule: what a song needs before it can be sung (separation, then lyrics)
has a worker to itself, and everything that can finish after the song is playable waits on
`enrichment`. A new song's alignment starts as soon as `vocals.mp3` exists, while separation is
still writing the backing vocals, and never queues behind a slow vocal range check.

Two settings make the audio and lyrics workers' queue order a real priority:

- `queue_order_strategy: "sorted"` (a broker transport option) makes a worker check its queues
  in name order on every fetch, so `audio` is always tried before `audio_backfill` and `lyrics`
  before `lyrics_backfill`. Celery's
  default rotates between them.
- `--disable-prefetch` makes a worker fetch only when it has a free slot. Otherwise it would
  hold the next backfill task in reserve, ahead of anything that arrives later.

`audio` and `lyrics` are pinned to `concurrency=1` so at most one separation and one alignment
share the GPU. All workers run `--without-gossip --without-mingle` (single box, and gossip
heartbeats were producing false "missed heartbeat" warnings when a heavy task starved the GIL).
Celery also forces the `spawn` multiprocessing start method, which CUDA requires.

All of a worker's tasks are threads in one process, so a task that holds the GIL for long
freezes the rest: its other tasks stall, and the worker can't answer pings, so the admin page
shows its queue with nobody serving it. Vocal range detection is the one that does this:
librosa's `pyin` runs numba loops that never release the GIL, for about a minute per song.
`detect_vocal_range` in [services/audio.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/audio.py) therefore runs it in a child process,
[services/vocal_range_child.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/vocal_range_child.py), started by file path with `python -I` so
it imports only librosa and numpy, and killed after 600 s. The admin "analyze vocal range"
endpoint goes through the same function, which keeps the API process responsive too. A crash, a
timeout or an unreadable file raises, so the batch counts it as `error` and the endpoint answers
`500`.

**How the range is decided** (method `lyrics-v3`, picked by ear on the benchmark below). pyin's
pitch track of `vocals.mp3` is kept only where the [singing map](lyrics-system.md#singing-map-breaks-from-the-audio) says the lead
sings and a synced-lyrics line is on screen (each line from its timestamp to the next, at most
10 s; a song without synced lyrics skips this second gate). The kept frames join into held notes
(steady within half a semitone for at least 0.15 s), and the range runs from the lowest to the
highest note held for 0.25 s in total, after dropping top notes that sit an octave above
everything sung around them, which is pyin misreading the singer. Some songs get a label and no
range: **rapped** when under 7% of the lead's singing is clearly pitched, **no lead found**
under 10 s of lead singing, **one note** when both ends are the same note. A song whose kept
frames add up to under 10 s gets no range and no label: pyin is rarely sure of shouted or
heavily treated voices, and a range read from a few seconds is mostly wrong. On the 72 test songs
checked by ear it picks the right note for 76% of range ends (today's earlier method: 46%); the
known error left is held notes read an octave high.

[jobs/metadata_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/metadata_tasks.py) `detect_and_store_vocal_range`
builds those inputs ([services/vocal_range.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/vocal_range.py)) and saves the
answer: `vocal_range_low` and `vocal_range_high` (both null with no range) and
`vocal_range_detail`, JSON with the method, the label, the moments that set each end, the
pitched share, the seconds of confident pitch and the md5 of the synced lyrics it read. A song with no singing map yet is
`waiting` and saves nothing. Because the range needs both the map and the lyrics, a new song's
range is queued by `queue_vocal_range_if_ready`, which the singing map task and the lyrics
alignment task each call when they finish: whichever finishes second queues it. It also queues a
song whose range was measured against other synced lyrics than it has now.

The admin page **Check vocal range**
([AdminCheckVocalRangePage.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/AdminCheckVocalRangePage.tsx),
route `/admin/vocal-range`) checks range methods by ear. The vocal range benchmark
([scripts/experiments/vocal_range](https://github.com/spencerfrost/open-karaoke-studio/tree/master/backend/scripts/experiments/vocal_range))
runs methods over a test set and writes each song's range, the moments that set each end and the
pitch tracks to a gitignored folder on the machine it runs on;
[vocal_range_review.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/vocal_range_review.py)
reads that folder, never the database. Each moment plays from the lead stem (the full mix a click
away) and stops by itself, beside tones at its note and an octave either side and a strip of the
pitch track around it. It takes an answer (right, an octave too high or too low, another note, not
the singer, rapped or spoken, screamed, can't tell), and each song takes its kind (sung, rap with a sung part, rapped, spoken,
no vocals). Answers are saved in the folder (`answers.json`) and keyed by note and time, so methods
that agree on a moment share its answer. Nothing here changes the range the app stores.

### Catching up when a song is queued

A song processed months ago was processed by older code. Instead of re-running the whole
library after every change, a song catches up when someone queues it to sing.

```mermaid
flowchart LR
    Add["POST /api/karaoke-queue<br/>item saved"] --> Check["update_queued_song<br/><i>song is processed?</i>"]
    Check -->|"per batch job with a per-song task:<br/>is this song in its 'missing' set?"| Step["update_song_step(kind, song_id)<br/><i>enrichment queue</i>"]
    Step -->|still needs it| Task["the job's per-song task"]
    Step -->|done meanwhile| Skip["up_to_date"]
    Check -->|"has vocals, word timing version behind"| Enq["enqueue_song_alignment<br/><i>lyrics queue</i>"]
```

`update_queued_song` ([song_updates.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/song_updates.py)) runs after the queue item is
saved. It never fails the request, and it skips a song that isn't `processed`, whose pipeline
is still doing all of this.

**Which steps.** Each batch job in [batch_jobs.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/batch_jobs.py) can name a
`song_task`, the Celery task that does the job for one song. A song in the job's `missing` set
(the same filter the library-wide run selects with) gets `update_song_step`, which checks
again when it starts, so a song queued twice in a row is done once.

A song's own pipeline sends the same task with `force`, and it always runs. Both senders go
through `send_song_step` ([song_steps.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/song_steps.py)),
which keeps a Redis key per song and step from the moment it's sent until the task finishes
(expiring after an hour if a worker died). The queue-time update skips a step whose key is
there: a song processed moments ago, whose pipeline's loudness and singing map are still on the
way, isn't measured twice. The pipeline sends loudness and the singing map before it marks the
song `processed`, so a song can't be queued to sing in between without them being on the way.

| Batch job | Per-song task | The song needs it when |
|---|---|---|
| `loudness` | `detect_song_loudness` | its `loudness_version` is behind |
| `singing_map` | `detect_song_singing_map` | its `singing_map_version` is behind |
| `vocal_range` | `detect_song_vocal_range` | its `vocal_range_version` is behind (it waits for the singing map) |
| `song_albums` | `fetch_song_artwork` | never looked up, and it has no album cover |
| `album_art_videos` | `detect_song_album_art_video` | `video_is_album_art` is null |
| `fingerprint` | `fingerprint_single_song` | its status is `not_checked` |

The update runs once the response is sent. A song that starts at once (nothing loaded or
waiting in the session) keeps its word timing as it is: a re-time would land while it's being
sung.

Word timing goes through `enqueue_song_alignment` on the `lyrics` queue, which pulls the song
forward if it was waiting in a library run. A song that has lyrics keeps its words and is only
re-timed (`include_remote=False`); a song with none gets the full search.

**Step versions.** [processing_versions.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/processing_versions.py) holds one
number per step that can change: `LOUDNESS_VERSION`, `SINGING_MAP_VERSION`,
`VOCAL_RANGE_VERSION` and `WORD_TIMING_VERSION`. A step saves its number on the song
(`songs.<step>_version`) whenever it reaches an answer, and "no range found" or "no lyrics
found" is an answer. A step that couldn't run (no audio, an error, a full GPU) saves nothing.
A song is **behind** when its saved number is empty or lower. Adding 1 to a constant is all it
takes to have every song redo that step: when it's next queued, or in the batch job's
`missing` run.

The stage reloads lyrics when an alignment job finishes, so a re-time of the song that's next
up can land after it has started. The words are the same; their timing shifts mid-song.

### When a worker stops

Native code in the GPU tasks (PyTorch's CUDA library) can segfault, which kills the worker
process outright: no Python exception, no task failure, nothing in the Celery log. The kernel log
(`journalctl -k`) and `coredumpctl` show it. Two things recover from it:

- **The worker restarts.** `celery_workers.sh` runs each worker in its own restart loop, five
  seconds after it exits; Ctrl-C (or the container stopping) stops the loops and the workers
  together. Each loop waits for its worker to exit, so the script runs until the workers are gone.
- **Its jobs fail.** The task a dead worker was running had already left the broker, so nothing
  would ever finish its job row. When a worker starts, a `worker_ready` handler in
  [jobs/celery_app.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/celery_app.py)
  calls `fail_interrupted_jobs` in
  [utils/cleanup_jobs.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/utils/cleanup_jobs.py)
  for the queues it consumes. It fails started jobs (`downloading`, `processing`) whose step runs
  on those queues: `download` and `separate` on `audio`, `align` on `lyrics` and `lyrics_backfill`. A failed download or
  separation marks the song `error` too; a failed alignment leaves the song playable with the
  lyrics it already had. Pending jobs are left alone, since their messages are still in the broker.
- **Its batch runs carry on.** The same handler calls `resume_interrupted_runs` in
  [jobs/_batch_runs.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/_batch_runs.py)
  when the worker consumes `enrichment`, where every `batch_*` task runs. Each run that is
  `interrupted`, or still `running` (its task died with the old worker), has its task queued
  again. A run saves the ids it works through (`batch_runs.item_ids`) when it starts, and a
  resumed task skips the first `done + failed` of them. Before each song the task records it
  (`item_started`). If that song is the next one unhandled when the run resumes, the worker died
  on it (a CUDA segfault, say): it's counted failed, added to `crashed_item_ids`, and skipped, so
  one song can't crash every worker that picks the run up. The admin Background jobs page shows
  how many of a run's failures crashed the worker. Runs that don't go song by song save no
  ids and start over: lyrics alignment's queueing step, and the artist credits rebuild (one
  transaction, its MusicBrainz lookups cached on disk). A lyrics alignment run already waiting on
  its songs' jobs has nothing to resume and is skipped. This assumes one enrichment worker: a
  second one started alongside would queue the first one's running runs again.

A stop on purpose goes through Celery's warm shutdown, which waits for every running task:
the thread pool can't stop a task part-way. A batch task is one task for the whole library,
so between songs it checks Celery's shutdown flags (`worker_stopping`). Once they are set, it
stops and marks its run `interrupted`, and the wait is one song. The vocal range child and the
loudness `ffmpeg` start in their own session, so a Ctrl-C in the terminal lets the current
song finish instead of killing it. A second Ctrl-C makes `celery_workers.sh` kill the workers
outright (`SIGKILL`); that is the same as a crash, and the next start recovers it the same way.
In prod, `docker stop` sends `SIGKILL` after its grace period, with the same result.

A run's row is the only sign its worker died, so reading the admin job lists marks a `running`
run that hasn't reported for 15 minutes `interrupted`. If its worker turns out to be alive, its
next progress write marks it `running` again.

**Pause** uses the same stop between songs, on purpose, to free the GPU (say, for a game).
Pausing a running run marks it `pausing`; before its next song the task sees that (`run.each`
reads the row), marks it `paused`, and gives back the GPU memory it used
(`release_gpu_memory_now` in
[gpu_idle_cleanup.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/gpu_idle_cleanup.py)
instead of the 30-minute idle timeout; the CUDA context stays with the worker). A paused run
isn't resumed when a worker starts, and a `pausing` run whose worker restarted is marked
`paused`. **Resume** queues the task again and it carries on from its saved ids. A lyrics
alignment run waiting on its songs pauses by taking the queued ones off the queue, and the
`release_gpu_memory` task on the `lyrics` queue frees the lyrics worker's memory after the song
it's aligning; Resume queues those songs again. The alignment task can't stop while it is still
queuing songs, so a Pause pressed then takes effect when it has queued the last one
(`RunTracker.hand_off`). The artist credits rebuild is one transaction and can't pause.

Taking a task off the queue means revoking it, and a revoke only lives in the memory of the
workers running at that moment: a worker that was down, or restarts before it reaches the
message, would run the task anyway. Two checks cover that:

- **One task per run.** Whoever queues a run's task saves the task's id on the row first
  (`queue_run_task` in
  [_batch_runs.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/_batch_runs.py)).
  A task that finds another id there stops without touching the run. So a run paused while
  queued and then resumed is worked once, even if the old task turns up as well.
- **One task per alignment.** `align_song_lyrics` runs only while its job row still names it
  (`alignment_is_still_wanted` in
  [lyrics_dispatch.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lyrics_dispatch.py)).
  A paused or stopped run deletes its songs' rows, so their tasks align nothing if they run.

::: tip Operational gotcha
Celery does not hot-reload — restart it after editing anything under `backend/app/jobs/` or the
services it imports.
:::

### Inside `process_youtube_job`

[jobs/audio_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/audio_tasks.py). The task is one long function with a
local `update_progress(progress, message, status, step)` closure, and its shape is best understood as
**a short critical path with enrichment tasks flung off it as soon as their inputs exist**:

```mermaid
flowchart LR
    A["5%<br/>DOWNLOADING · download"] --> B["10%<br/>yt-dlp running"]
    B --> C["12%<br/>PROCESSING · separate"]
    C --> D["separation<br/>12% → ~95%"]
    D --> E["100%<br/>COMPLETED<br/><i>row kept</i>"]

    A -.-> A1["fetch_song_artwork"]
    C -.-> C1["fingerprint_single_song"]
    C -.-> C3["prefetch_song_lyrics"]
    D -.->|after separation| D3["detect_song_loudness"]
    D -.->|after separation| D4["detect_song_singing_map"]
    D -.->|on_vocals_ready| D2["align_song_lyrics"]
    D4 -.->|second of the two to finish| D1["detect_song_vocal_range"]
    D2 -.->|second of the two to finish| D1

    style A1 fill:#1f4d3d,color:#fff
    style C1 fill:#1f4d3d,color:#fff
    style C3 fill:#1f4d3d,color:#fff
    style D1 fill:#1f4d3d,color:#fff
    style D2 fill:#1f4d3d,color:#fff
    style D3 fill:#1f4d3d,color:#fff
    style D4 fill:#1f4d3d,color:#fff
```

Solid = the critical path inside the task. Dashed = `send_task` fire-and-forget; the pipeline
never waits for any of them and never learns whether they succeeded.

The `on_vocals_ready` hook is the interesting one. Lyrics alignment listens to the lead and
backing vocals mixed together (`load_sung_vocals` in
[services/audio.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/audio.py)), so it can start as soon as
`vocals.mp3` and `backing_vocals.mp3` are both written. Three-track separation calls back at
that moment, while the instrumental may still be encoding. Only the `three_track*` engines get
the callback
([jobs/separation.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/separation.py) only forwards `on_vocals_ready` when
`engine_type.startswith("three_track")`); with any other engine the task dispatches alignment
itself once separation returns.

Each three-track stem is encoded to a hidden `.<name>.part` file and renamed into place
([three_track.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/separation_engines/three_track.py)), so a task reading the song folder
mid-separation finds a stem missing or finished, never half-written. A half-written
`backing_vocals.mp3` exists but can't be decoded, and alignment would crash on it.

### Progress accounting (why the numbers look arbitrary)

Two mechanisms overlap in `create_audio_progress_mapper`
([services/audio.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/audio.py)):

- **Demucs-style messages** (`"Separating: Model 1/2 (Overall 45.3%)"`) are scaled into the
  caller's band. `process_youtube_job` passes `base_start=12, base_end=50`, so a pure-Demucs run
  crawls from 12% to 50% and then jumps to 100%.
- **three_track stage markers** (`"Progress: 76% - Loading model: …"`) are used **verbatim,
  ignoring the band**. The default engine therefore progresses 12 → ~95 fairly smoothly.

So the `12..50` band is real but only binds the fallback engines. Writes are also throttled:
the job row is only persisted when progress moves ≥5 points, hits a hardcoded milestone value,
or the status changes.

### Separation engines

Seven engines are registered in
[services/separation_engines/](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/separation_engines/), selected by the
`engine_type` string with `separate_with_demucs` as the fallback for any unrecognised value:

| `engine_type` | Output | Notes |
|---|---|---|
| `three_track` | vocals + backing_vocals + instrumental | **Default.** Demucs `htdemucs_ft` → Roformer karaoke on the vocal stem → de-noise |
| `three_track_duality_v2` | 3 tracks | Same shape, InstVoc Duality V2 for the vocal split |
| `three_track_mel1143` | 3 tracks | Same shape, Mel-Roformer-Viperx-1143 |
| `demucs` | 2 stems | Baseline |
| `roformer` | 2 stems | Single-pass ViperX |
| `hybrid` | 2 stems | Demucs → audio-separator refinement |
| `clean_backing` | multi-pass | Experimental |

`run_separation_with_fallback` wraps the call: if a `three_track*` engine fails, it retries once
with `demucs` and returns the engine that actually produced the output, which is what gets stored
on `song.engine_type`. The exception is CUDA out-of-memory: engines re-raise
`torch.cuda.OutOfMemoryError` instead of returning `False`, so it skips the demucs fallback (which
would hit the same full GPU) and reaches the task.

**Transient failures retry.** In both `process_youtube_job` and `process_audio_job`, a failure that
`is_transient_processing_error` ([jobs/exceptions.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/exceptions.py))
recognises — GPU out of memory (`is_cuda_out_of_memory`, shared with lyrics alignment; the error has to name CUDA, so the machine's own RAM running out doesn't count), or a network-level download error (DNS, timeouts, resets, HTTP
5xx) — parks the job as `PENDING` with a "trying again in N min" message and calls `self.retry`
after 1, 5, then 15 minutes. The song stays `processing` throughout. A retry reuses the
already-downloaded `original.mp3`; first attempts always download. Only once retries run out does
the song become `error`, with the real cause in `error_message`. The whole call is bracketed by
`begin_gpu_activity` / `end_gpu_activity` ([services/gpu_idle_cleanup.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/gpu_idle_cleanup.py)),
a refcount + generation-counter guard that releases VRAM (`gc.collect`, `empty_cache`,
`ipc_collect`) after `IDLE_CLEANUP_SECONDS` (30 min) of no GPU work.

**How full the card gets.** Separation and each lyrics run are wrapped in `track_gpu_memory`
([services/gpu_memory.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/gpu_memory.py)), which reads the whole card's used
memory through NVML every half second (no CUDA context needed) and logs one line when the task
ends:

```
[GPU] separation for song …: card peaked at 7400 of 12288 MiB (2900 MiB at start, 4888 MiB free at the tightest) over 25.8s; torch peak in this process 3100 MiB
```

The card numbers include every other process on it (the other worker, dev's workers, the
desktop), which is what decides whether the next allocation fits. The torch number is this
process's own peak, and misses faster-whisper's models. Under 1 GiB free at the tightest moment
logs as a warning. The same numbers are written to `logs/lyrics_timing.jsonl` as a
`gpu_memory_peak` event, which is recorded whatever `LOG_LEVEL` is, so prod (whose console shows
warnings only) still has every run's peak.

In practice new songs never pick an engine: `POST /api/songs/from-youtube` sends none, so
`download_and_process_async` uses its `"three_track"` default. The other six are reachable only
through the admin reprocess and replace panels and the benchmark scripts.

**Steps.** Alongside `status`, each job has a `step` column (`JobStep`: `download`, `separate`,
`align`). The job row is created on the step it will start with (`download` for a YouTube job,
`separate` for a reprocess or an upload), so a pending job already says what it's waiting for.
The worker moves it on at 5% and 12%. The lyrics alignment job (`engine_type =
"lyrics_alignment"`) is always on `align`.

### Terminal states

```mermaid
stateDiagram-v2
    [*] --> PENDING: POST /api/youtube/download
    PENDING --> DOWNLOADING: worker picks up (5%)
    DOWNLOADING --> PROCESSING: download done (12%)
    PROCESSING --> COMPLETED: separation ok (100%)
    PROCESSING --> FAILED: exception
    DOWNLOADING --> FAILED: exception
    PROCESSING --> PENDING: transient failure (retry in 1 / 5 / 15 min)
    DOWNLOADING --> PENDING: transient failure (retry in 1 / 5 / 15 min)
    PENDING --> CANCELLED: POST /api/jobs/{id}/cancel
    PROCESSING --> CANCELLED: StopProcessingError

    COMPLETED --> [*]: row KEPT
    CANCELLED --> [*]: row DELETED + song dir rmtree'd
    FAILED --> [*]: row KEPT, song.status = "error"
```

Completed and failed download/separation jobs keep their row; a cancelled job **deletes its own
row** right after writing its terminal status. The completed rows are what the demo download
quotas count (see [Demo Accounts](../demo-accounts.md)). The lyrics alignment job is different:
it deletes its row whenever it finishes, success or not. `/ws/jobs` lists only in-flight jobs
(`pending`, `downloading`, `processing`), so to the frontend a finished job still looks like a job
*disappearing* from the feed, and that's how it infers success rather than from a status value.
Cancellation also `rmtree`s the song directory and sets `song.status = "error"` — a cancelled
song is left as a broken library row, not removed.

## Where files land

```
karaoke_library/{song_id}/
├── original.mp3          # yt-dlp, FFmpegExtractAudio @ 320kbps
├── original.info.json    # writeinfojson — raw yt-dlp metadata
├── vocals.mp3            # lead vocals; stems are MP3 at MP3_BITRATE_KBPS (320)
├── backing_vocals.mp3    # three_track engines only
├── instrumental.mp3      # the karaoke track
└── thumbnail.jpg         # fetched by fetch_song_artwork when no album cover is found
```

The admin page **Compare bitrates**
([AdminCompareBitratesPage.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/AdminCompareBitratesPage.tsx),
route `/admin/compare-bitrates`) is for hearing whether the stem bitrate matters.
[bitrate_compare.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/scripts/experiments/bitrate_compare.py)
separates a song once with the three-track engine, keeps each stem's WAV, encodes it at 128k and
320k with the engine's own MP3 export, and decodes both back to FLAC beside a lossless copy, into a
gitignored folder. The page plays all three versions of a stem at once and switches which one is
heard, so a switch keeps the place. Its blind mode hides which of A and B is 320k and counts the
guesses.

Path construction goes through
[services/file_management.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/file_management.py) (module-level
`get_*_path_stem` helpers) and [services/file_service.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/file_service.py)
(`FileService`, instance methods over `BASE_LIBRARY_DIR`). The two overlap almost entirely and
disagree on default extension (`FileService.get_vocals_path` defaults to `.wav`; everything
actually written is `.mp3`), and `file_management.get_thumbnail_path` carries a "consider using
`FileService.get_thumbnail_path()`" note pointing at a method that doesn't exist. Prefer
`FileService` in new code.

Search and download leave yt-dlp's player clients at its defaults, plus optional cookie support
(`_cookie_opts` writes a temp cookie file and deletes it in a `finally`). Forcing clients such as
`android`/`web` returns no audio-only formats. A download then falls back to format 18, a 360p
mp4 whose AAC audio stops at 16 kHz, and separation runs on that.

Downloads ask for `bestaudio/best`, which on YouTube is normally format 251 (Opus, ~130 kbps,
full bandwidth) or 140 (AAC, 128 kbps). YouTube sometimes lists an audio-only stream and then
refuses it (HTTP 403) while the combined file still downloads, so a failed download tries again
with `best` before giving up. `FFmpegExtractAudio` then re-encodes it to a 320 kbps
`original.mp3`, the name every later step reads. The re-encode adds no quality. The format yt-dlp
picked is in `original.info.json` (`format_id`), and `songs.audio_source_version` is set when it
was an audio-only stream. Songs downloaded from format 18 keep that audio until the
[low-quality audio job](#re-downloading-low-quality-audio) downloads them again.

### Re-downloading low-quality audio

The **Re-download low-quality audio** job (kind `audio_source`, `batch_upgrade_audio_source` in
[jobs/batch_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/batch_tasks.py)) covers YouTube songs whose
`audio_source_version` is behind `AUDIO_SOURCE_VERSION` in
[services/processing_versions.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/processing_versions.py).
It runs on the enrichment worker like every batch task, one song at a time:

```mermaid
flowchart TD
    Next["next song"] --> Info{"original.info.json:<br/>vcodec is none?"}
    Info -- yes --> Mark["set audio_source_version<br/>(no download)"]
    Info -- "no, or no info" --> Send["send upgrade_song_audio_source<br/>to audio_backfill"]
    Send --> Wait["poll its result every 5 s"]
    Wait --> Next
    Mark --> Next
```

`upgrade_song_audio_source` in
[jobs/audio_source_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/audio_source_tasks.py) runs on the
audio worker, which takes from `audio_backfill` only when `audio` is empty, so songs people add
go first and only one separation is on the GPU. It:

1. Skips the song (`in_queue`) when it waits in an active session's queue, or (`busy`) when it
   has a job in flight. A later `missing` run picks it up.
2. Downloads into `{song_id}/.better_audio/` (`download_video(into=...)`, which leaves the song
   row alone). If YouTube still gives only a combined file it stops there (`no_audio_only`).
3. Separates with `three_track` into the same staging folder.
4. Checks the queue again, then moves each new file over the old one with a rename, and removes
   a stem the new separation didn't write. A file the TV is streaming keeps playing from the old
   copy.
5. Saves `audio_source_version`, `engine_type` and `duration`, and sends loudness and the
   singing map with `force`.

Lyrics and word timing are kept: it's the same video, so the singing happens at the same
moments. A download or separation that fails raises, the staging folder is removed, and the
song keeps its old files. The task is `acks_late` with `reject_on_worker_lost`, so an audio
worker that stops mid-song gets the message back instead of losing it. When the enrichment
worker stops while a song is on the audio worker, the run is interrupted; that song still
finishes, but the resumed run counts it failed.

## How progress actually reaches the UI

This is the part most likely to surprise you, and it's worth stating bluntly:
**there is no live progress push.** The relevant code is a documented no-op:

> `jobs/_events.py::broadcast_job_event` — *"Intentionally a no-op. This runs in the Celery
> worker process, which has no WebSocket connections of its own … and there is no cross-process
> broadcast mechanism (no Redis pub/sub) between them."*

What happens instead:

```mermaid
sequenceDiagram
    participant W as Celery worker
    participant DB as jobs table
    participant API as API process
    participant S as jobsWebSocketService
    participant H as useJobsWebSocket
    participant Z as processingIndicatorsStore
    participant T as jobTrackerStore
    participant C as Song cards
    participant L as Processing lists

    W->>DB: update_progress writes (throttled)
    Note over W,API: no channel between these two
    loop every 3000ms, only while jobs are active
        H->>S: requestJobsList()
        S->>API: {"type":"request_jobs_list"}
        API->>DB: get in-flight jobs
        API-->>S: {"type":"jobs_list", jobs:[…]}
        S-->>H: emit
    end
    H->>H: map backend status → SongStatus, keep step + owner_tag
    H->>Z: (via useJobsSync) setProcessing(song_id, earliest-step job)
    Z-->>C: O(1) lookup by song_id
    H->>T: (via useJobsSync) sync(jobs)
    T-->>L: rows filtered by this session's owner_tag
```

The pieces:

- **[services/jobsWebSocketService.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/services/jobsWebSocketService.ts)** — a
  module-level singleton over `/ws/jobs` (via the Vite proxy in dev). It opens the socket once the
  browser holds an account token or a session device, sends `authenticate` with them first, and
  reopens when they change. A refused `authenticate` closes with 1008 and isn't retried; any other
  drop reconnects with exponential backoff capped at 30s. It's an event emitter over the socket,
  not a store.
- **[hooks/api/useJobsWebSocket.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/hooks/api/useJobsWebSocket.ts)** — holds the
  job list in React state, maps backend statuses to `SongStatus`
  (`pending`→`queued`, `downloading`/`processing`→`processing`, `completed`→`processed`,
  `failed`/`cancelled`→`error`), runs the 3s poll while anything is active, and invalidates the
  `["songs"]` React Query caches on completion. Because the feed only carries in-flight jobs,
  completion is detected in `handleJobsList` by diffing the previous list against the new one.
  Finished jobs linger in the UI for 3 seconds before being dropped.
- **[hooks/useJobsSync.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/hooks/useJobsSync.ts)** — called exactly once, in
  `App.tsx`. Jobs arrive keyed by `job_id`; it feeds the two stores below. A song can have two jobs
  at once, because lyrics alignment runs as its own job and starts while separation is still going.
- **[stores/processingIndicatorsStore.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/stores/processingIndicatorsStore.ts)** —
  a Zustand `Map<song_id, SongProcessingStatus>`, so a song card can ask "am I processing?" in
  O(1). It gets the song's earliest-step job, the one that decides whether the song can play yet.
  The card's label comes from `step` ("Taking out the vocals 42%").
- **[stores/jobTrackerStore.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/stores/jobTrackerStore.ts)** —
  every song in the feed, everyone's, folded into one timeline per song by
  [jobTimeline.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/songs/processing/jobTimeline.ts).
  Each entry keeps the `owner_tag` it first saw from the song's main job (the alignment job has
  none of its own). `useJobTracker` turns it into rows for one session: songs still in the
  pipeline in queue order, plus this session's finished songs first. A finished song stays until
  it's queued, dismissed, or 15 minutes pass (`FINISHED_TTL_MS`). The
  stage's processing list and the inline tracker on add-song results
  (`SongProcessingTracker`) both read it.

**What a job says about itself.** Each job carries `step` (`download`, `separate` or `align`,
and while pending, the step it's waiting for) and `owner_tag`, an opaque HMAC of its session ID.
It never carries the session ID itself, which is the join code, or the user. The wire format is in
[Jobs API § Job Fields](../api/jobs.md#job-fields).

Consequences worth internalising: progress is up to 3 seconds stale; nothing updates while no
job is active (the poll is gated on `hasActiveJobs`); and a job that fails between two polls
still surfaces, because its row is kept with the error.

## Dead code and known debt

- **`jobs/jobs.py` is a compatibility shim.** It re-exports everything from the split task
  modules and keeps duplicate copies of `select_and_run_separation_engine` /
  `run_separation_with_fallback` that shadow the real ones in `jobs/separation.py`. The live code
  path uses `jobs/separation.py`; the copies exist for older imports and tests. Editing one and
  not the other is an easy trap.
- **Enrichment failures are invisible.** Every `send_task` is fire-and-forget with no result
  check; the pipeline reports `COMPLETED` whether or not artwork, fingerprinting, or lyrics
  alignment ever ran.
- **Cancelled ≠ removed.** Cancellation deletes the audio directory but leaves the song row with
  `status = "error"`, so the library keeps a dud entry. Failed rows are at least out of the way:
  the songbook endpoints (`GET /api/songs`, `/search`, `/artists`, `/shows`, `/by-artist`,
  `/by-show`) filter them out via `in_songbook()`, adding the song again restarts the row, and
  admins see them in Library Audit.
- **Vocal range octave errors.** pyin sometimes holds a note an octave above the singer. The
  octave check drops a top note only when it sits an octave above everything sung within 4 s,
  so 11% of range ends checked by ear are still an octave high. Another pitch model (torchcrepe,
  RMVPE, Basic Pitch) is the likely fix.
- **A rap with a sung hook is labelled rapped.** No pitched-share cut separates rap from sung
  songs cleanly, and a mostly rapped song with a sung chorus gets no range.

## Cross-references

- **`/ws/jobs` authentication and the two-endpoint WebSocket design** —
  [sessions-realtime.md](sessions-realtime.md#the-two-websockets) and
  [WebSocket Protocol](../websocket-protocol.md).
- **Song row creation, metadata enrichment, AcoustID/MusicBrainz/album lookup, and the search UI that
  feeds this pipeline** — [song-library.md](song-library.md).
- **`align_song_lyrics`, `prefetch_song_lyrics`, and everything downstream of `vocals.mp3`** —
  [lyrics-system.md](lyrics-system.md).
- **The stage's processing list and Sing this** — [player-stage.md](player-stage.md#song-select-the-wheel).
- **Demo download quotas** (`enforce_demo_download_quota`, the `429` on
  `POST /api/songs/from-youtube` and `POST /api/youtube/download`) —
  [Demo Accounts](../demo-accounts.md).
