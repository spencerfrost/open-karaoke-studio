# Lyrics System

How a song gets its words, how those words get timed to the singing, and how the player turns
the result into a highlighted line or a highlighted word.

## The slice at a glance

```mermaid
flowchart TB
    subgraph FE["Frontend"]
        Player["KaraokePlayer<br/><i>ThrottledLyricsDisplay → LyricsDisplay</i>"]
        Controls["LyricsControlsCard<br/><i>search · paste · offset · report</i>"]
        SongTab["Song dialog<br/><i>LyricsTab · DetailsTab language</i>"]
        Admin["Admin<br/><i>Lyrics reports · Background jobs</i>"]
    end

    subgraph API["API process (FastAPI)"]
        LyricsAPI["/api/lyrics/*<br/><i>search · alignment · reports</i>"]
        SongsAPI["PATCH /api/songs/{id}<br/><i>the write path the UI uses</i>"]
    end

    subgraph Worker["Worker"]
        Prefetch["prefetch_song_lyrics<br/><i>enrichment queue</i>"]
        Align["align_song_lyrics<br/><i>lyrics lane, one at a time:<br/>lyrics queue, then lyrics_backfill</i>"]
        Batch["batch_align_lyrics<br/><i>enrichment queue</i>"]
    end

    subgraph Ext["External"]
        LRCLIB(["LRCLIB<br/>+ mirror"])
        SL(["syncedlyrics<br/>Genius · Musixmatch · NetEase…"])
        GPU(["WhisperX / faster-whisper<br/>on the GPU"])
    end

    DB[("songs.plain_lyrics<br/>songs.synced_lyrics<br/>songs.word_synced_lyrics<br/>lyrics_reports")]

    Player -->|GET alignment, polls| LyricsAPI
    Controls -->|save| SongsAPI
    Controls -->|report| LyricsAPI
    SongTab --> SongsAPI
    SongTab -->|POST align| LyricsAPI
    Admin --> LyricsAPI
    Controls & SongTab & Admin -->|search dialog| LyricsAPI

    LyricsAPI -->|search| LRCLIB & SL
    SongsAPI & LyricsAPI -->|enqueue_song_alignment| Align
    Batch --> Align
    Prefetch --> LRCLIB & SL
    Align --> LRCLIB & SL
    Align --> GPU
    Prefetch & Align --> DB
    LyricsAPI & SongsAPI --> DB
```

Lyrics reach the player through two separate reads. The song object (from the songs API or the
queue payload) carries `plainLyrics` and `syncedLyrics`. The word timings are a separate query,
`GET /api/lyrics/songs/{id}/alignment`, cached under its own React Query key.

## Three layers, one row

Everything lives on the `songs` row
([song.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/db/models/song.py)), as three independent nullable `Text` columns
plus some bookkeeping. Nothing in the schema ties the layers together. No column says which one is
authoritative, and no versioning table exists. Only the code paths described below keep them
consistent.

| Column | Holds | Written by |
|---|---|---|
| `plain_lyrics` | Untimed text, one line per line | Provider fetch, paste, edit, ASR transcript |
| `synced_lyrics` | LRC text: `[mm:ss.xx]line` | Provider fetch, edit, offset save, alignment (it rewrites this) |
| `word_synced_lyrics` | JSON blob in a `Text` column (shape [below](#the-word-synced-payload)) | Only `align_song_lyrics` |
| `lyrics_hand_picked_at` | When a person last saved lyrics. While set, automatic runs only *time* the stored lyrics and never replace them | Every save path that a person triggers |
| `lyrics_from_transcript` | The lyrics are an AI transcript of the recording, so guests are told some words may be wrong (a **Lyrics by AI** tag on song cards, a line under the lyrics on stage) | Set by the ASR fallback, cleared when other lyrics replace it; see the Flag column in [Who writes what](#who-writes-what) |
| `language` | Whisper language code ("en", "fr"), or null until detected | Detection from the lyrics text inside the alignment task, or the song dialog |

A `lyrics_line_fixes` table
([lyrics_line_fix.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/db/models/lyrics_line_fix.py))
holds lines a host fixed on the stage, a layer every job puts back over whatever lyrics it stores
(see [Line fixes](#line-fixes-a-host-fixes-lines-on-the-stage)).

A separate `lyrics_reports` table
([lyrics_report.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/db/models/lyrics_report.py)) records "these lyrics are
wrong" reports, and it doubles as the memory of rejected lyrics (see
[Reports](#reports-someone-singing-says-the-lyrics-are-wrong)).

The layers are not independent in practice. **Word timings are only valid against the exact
`synced_lyrics` text stored beside them.** Every word carries a `line_index` into that LRC, so any
change to `synced_lyrics` must clear `word_synced_lyrics`. Plain lyrics never get word timings
directly. A plain-only song is turned into a synced one first (ASR re-timing, below), and the
words are timed against that.

### Which code touches which layer

Red edges mark logic that exists in more than one place.

```mermaid
flowchart LR
    subgraph Layers["Stored layers (songs row)"]
        direction TB
        P["plain_lyrics"]
        S["synced_lyrics<br/>(LRC)"]
        W["word_synced_lyrics<br/>(JSON words + intervals)"]
    end

    subgraph BE["Backend"]
        direction TB
        Fetch["lyrics_service.py · syncedlyrics_service.py<br/><i>fetch both P and S</i>"]
        Sel["lyrics_selection.py<br/><i>candidates from P, S, remote</i>"]
        Ana["lyrics_analysis.py<br/><i>parse_lrc_lines · section breaks</i>"]
        Off["lyrics_offset.py<br/><i>RMS estimator · shift sweep</i>"]
        Al["lyrics_alignment.py<br/><i>WhisperX forced alignment</i>"]
        Ret["lyrics_retiming.py<br/><i>P or bad S → new S via ASR</i>"]
        Tr["lyrics_transcription.py<br/><i>ASR → P + S + W</i>"]
        Rep["lyrics_repair.py<br/><i>checks W against S</i>"]
    end

    subgraph FEc["Frontend"]
        direction TB
        LP["lrcParser.ts<br/><i>parseLrc · attachWordTimestamps</i>"]
        LT["activeLineTiming.ts"]
        KR["KaraokeLyricsRenderer"]
        LD["LyricsDisplay<br/><i>plain branch = static div</i>"]
        Strip["4 × strip-timestamps regex<br/><i>LyricsPreview · LyricsCard · upload/LyricsTab · reports page</i>"]
    end

    Fetch --> P & S
    Sel --> P & S
    Ana --> S
    Off --> S
    Al --> S
    Al --> W
    Ret --> P
    Ret --> S
    Ret --> W
    Tr --> P & S & W
    Rep --> S & W

    LD --> P
    LP --> S
    LP --> W
    LT --> S & W
    KR --> S & W
    Strip --> S

    Ana -. "LRC parser #1" .- LP
    Ana -. "line_index namespace<br/>differs" .- LP
    Ret -. "LRC timestamp formatter<br/>(×4 in backend)" .- Off
    Strip -. "timestamp regex<br/>(×5 in frontend)" .- LP

    linkStyle 24,25,26,27 stroke:#d33,stroke-width:2px
```

Reading it by layer:

- **Plain** is the simplest layer. It is fetched or pasted, and on screen it renders as one static
  `<div>`. Its only interaction with the timing machinery is as an *input* to ASR re-timing,
  which converts it into a synced layer.
- **Synced** is the hub. Every timing path reads and rewrites it: section-break formatting, the
  offset sweep, re-timing and ASR. The frontend renders from it. It is also the layer parsed by
  two unrelated parsers (backend `parse_lrc_lines`, frontend `parseLrc`) that don't agree on
  line numbering.
- **Word-synced** is written by exactly one task, `align_song_lyrics`, and read by exactly one
  endpoint. That part is clean. The mess is in how the frontend maps its words back onto lines
  (see [line-index namespaces](#two-line-index-namespaces)).

### The word-synced payload

```json
{
  "words": [{"word": "Hello", "start": 12.34, "end": 12.71, "score": 0.82, "line_index": 3}],
  "instrumental_intervals": [{"start": 40.1, "end": 52.6, "duration": 12.5,
    "lead_in_start": 51.1, "next_line_index": 9, "confidence": 1.0, "source": "whisperx_gap"}],
  "language": "en", "mean_score": 0.61, "word_count": 312, "line_count": 48,
  "aligned_at": "2026-10-09T…",
  "lyrics_source_type": "synced",
  "lyrics_source": "lrclib:1",
  "lyrics_attempt": 1,
  "offset_applied": -3.5,
  "retimed_from": "plain", "retimed_by": "asr:whisperx", "retime_match_ratio": 0.83,
  "fallback_reason": "no_candidates", "asr_provider": "whisperx", "asr_model": "large-v3-turbo"
}
```

Everything from `offset_applied` down is optional and depends on which branch of the
[waterfall](#the-alignment-waterfall) produced it. `lyrics_source` is how an admin can tell where
the words on screen came from: `db:synced`, `lrclib:N`, `syncedlyrics:N` or `asr:whisperx`. The
lyrics reports page shows it.

`instrumental_intervals` are derived from the words (any gap ≥ 6s between lines, including the
intro) by `_build_instrumental_intervals`. They drive the progress bar the player shows during
instrumental breaks. A song whose lyrics never aligned has no word timing, so it gets no bars.
The [singing map](#singing-map-breaks-from-the-audio) works breaks out from the audio instead; so
far only the admin **Compare breaks** page uses it.

## Who writes what

Many paths write the lyrics columns, and they don't all follow the same rules. This table is the
honest version:

| Path | Writes | Clears `word_synced`? | Sets hand-picked? | Queues re-alignment? | Flag (`lyrics_from_transcript`) |
|---|---|---|---|---|---|
| `PATCH /api/songs/{id}` with `plainLyrics`/`syncedLyrics` ([songs.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/api/songs.py)) — **what every UI save uses** | P and/or S | ✅ | ✅ | ✅ `realign_hand_picked_lyrics` | cleared |
| `PATCH /api/songs/{id}` with `wordSyncedLyrics` | W, raw | n/a | ❌ | ❌ | kept |
| `POST /api/lyrics/songs/{id}?type=` ([lyrics.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/api/lyrics.py)) — no frontend caller | P or S | ✅ | ✅ | ✅ | cleared |
| `DELETE /api/lyrics/songs/{id}/{type}` — no frontend caller | clears P, S or W | ✅ | ❌ (stays set) | ❌ | cleared once P and S are both empty |
| `POST …/analyze/apply` (section breaks) — no frontend caller | S | ✅ | ❌ | ❌ | kept |
| `POST …/analyze/offset/apply` (RMS estimator) — no frontend caller | S | ✅ | ❌ | ❌ | kept |
| `POST …/reports/{id}/undo` | restores P + S | ✅ | ✅ | ✅ | restored to what it was when first reported |
| `POST /api/lyrics/songs/{id}/line-fixes` and `DELETE /api/lyrics/line-fixes/{id}` | up to a few lines in a row of S, and their twins in P | only those lines' words (kept words keep their times, new ones take the replaced words' time) | ❌ | ❌, `align_lyrics_words` times just the new words | kept: one fixed line doesn't mean the rest were checked |
| `prefetch_song_lyrics` / start of `align_song_lyrics` | P or S, **only if empty** | when it writes S | ❌ | — | cleared when it writes |
| `align_song_lyrics` success paths | S (always the aligned text) + W; P on re-time/ASR | — | ❌ | — | ASR fallback sets it. Alignment, offset correction and re-time clear it, unless the candidate is the stored text (`db:*`) being timed again |
| `redo_song_lyrics` ([Redo AI lyrics](#redo-ai-lyrics)), waiting song only | S + W, and P when it was the old transcript | — (replaces it) | ❌ | ❌ | kept |
| Long-line split job | S + W (+ P) | — | ❌ | — | kept |

The "clear W whenever P or S changes" rule is written out by hand in each of these handlers. There
are no shared setters: `api/validators.py` only has `extract_lyrics_fields`, which splits the lyrics keys out of a PATCH body and encodes no rule. The
two live save paths (songs PATCH and lyrics POST) each set hand-picked and re-align on their own.

## How a song gets its lyrics

### Entry points

```mermaid
flowchart LR
    Ingest["Ingestion<br/>download done ~12%"] -->|send_task| Prefetch["prefetch_song_lyrics"]
    Vocals["Ingestion<br/>vocals.mp3 ready"] -->|send_task, direct| Align["align_song_lyrics"]
    Save["Person saves lyrics or picks an option<br/>PATCH /songs · POST /lyrics/songs · report undo · options/use"] -->|realign_hand_picked_lyrics<br/>include_remote=False| Enq["enqueue_song_alignment<br/><i>skips if a run is in flight</i>"]
    Report["POST /lyrics/songs/{id}/reports"] -->|include_remote=True| Enq
    Button["Song dialog: language change<br/>POST /lyrics/songs/{id}/align"] --> Enq
    Queued["Song queued to sing<br/>word timing version behind"] -->|include_remote only<br/>without lyrics| Enq
    AlignDb["POST …/align-db<br/><i>no UI caller</i>"] -->|include_remote=False| Enq
    BatchBtn["Admin → Background jobs<br/>Lyrics alignment: Missing · Needs repair · All · Find options"] --> Batch["batch_align_lyrics"] -->|per song, include_remote=True,<br/>background=True| Enq
    Enq --> Align
    Align -->|lyrics changed mid-run| Enq
```

[lyrics_dispatch.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lyrics_dispatch.py) is the one entry point that
deduplicates: it creates the `lyrics_alignment` job row and refuses to queue a second run while
one is pending or processing.

It also picks the queue. Runs someone is waiting on (a fix, a language change, a fresh run after
lyrics changed mid-run) go on `lyrics`. A library run passes `background=True` and goes on
`lyrics_backfill`. The lyrics worker serves both and always empties `lyrics` first, so a guest's
fix waits for at most the one backfill song already running. When a waiting run finds the song
still pending (likely sitting in a library run), it revokes that queued task and queues itself on
`lyrics` in its place. The job row is written before the task is sent and names the task; a task
whose row is gone or names another task aligns nothing, so a revoke a worker missed costs
nothing. A run that has already started is never replaced; the run token handles
lyrics that change under it. Ingestion's `_dispatch_vocals_ready_tasks`
([audio_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/audio_tasks.py)) bypasses it. It creates the job row and
calls `send_task` directly. In practice this is harmless, because nothing else has a reason to
align a song that is still being separated.

A finished run saves `WORD_TIMING_VERSION` on the song (`songs.word_timing_version`), whatever
its answer; only a run that never got to look (no vocals, no song) saves nothing. A song whose
version is behind is aligned again when it's next queued to sing, keeping its words if it has
any. See
[Ingestion pipeline § Catching up when a song is queued](ingestion-pipeline.md#catching-up-when-a-song-is-queued).

`prefetch_song_lyrics` exists so a newly added song shows *some* lyrics within seconds, before
separation produces `vocals.mp3`. It finds the song's [lyrics options](#lyrics-options) and
stores the most confident one (synced before plain), but only into empty columns. When
`align_song_lyrics` starts later it repeats that step (`select_initial_lyrics` +
`_persist_initial_lyrics_candidate`), so a song uploaded without the YouTube flow still gets
lyrics up front.

A person changing a song's title or artist (the song dialog, applying a recording, accepting an
AcoustID suggestion) queues `refresh_song_lyrics_options` (`search_lyrics_again` in
[lyrics_dispatch.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lyrics_dispatch.py)):
the title-search sources are asked again under the new names, their old results are dropped
unless one is on screen, and a song that isn't hand-picked is timed again.

### Lyrics options

Every copy of a song's lyrics a search finds is kept as a row in `song_lyrics_options`
([lyrics_option.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/db/models/lyrics_option.py)),
with its source, kind (synced or plain), listed track length, a confidence, the signals behind
it, and its timing once lined up with the vocals. `songs.lyrics_option_id` names the one on
screen; the song's lyrics columns stay the copy everything reads.

```mermaid
flowchart LR
    Search["find_options<br/><i>every source in parallel</i>"] --> Clean["clean: credit lines out,<br/>repeated lines written out,<br/>exact repeats merged"]
    Clean --> Found["found step<br/><i>source, synced, length vs our audio</i>"]
    Found -->|wrong length, too short,<br/>rejected words| Dropped["dropped / rejected<br/><i>kept, never shown</i>"]
    Found --> Timed["timed step<br/><i>alignment score, whole-song shift</i>"]
    Timed --> Shown["most confident one on screen"]
    Timed --> Switch["the rest: one click away"]
```

**Sources** ([lyrics_options.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_options.py)),
asked in parallel with a 25 s limit (all but the web); one that fails or is slow is logged and
left out:

| Source | How it's found | Gives |
|---|---|---|
| YouTube Music | `get_watch_playlist(video_id)`: the song's own video, no title search | LyricFind or Musixmatch text, line-timed or plain, and the track length |
| LRCLIB | title, artist (and album, dropped if it hides every result) | up to 8 synced and 8 plain results, each with its length |
| Musixmatch, NetEase, Megalobiz | syncedlyrics, one call per provider | synced |
| Genius | syncedlyrics | plain |
| The web | Brave Search, only when the song would otherwise get an AI transcript (see [below](#the-alignment-waterfall)) | plain |

Musixmatch (no user token) and Genius (403) currently return nothing.

Lyrics the song already had become a `stored` option, a person's paste or search pick a
`person` option, and an AI transcript a `transcript` option, so nothing on screen is lost when
options are found. These three are never dropped by the found-step checks, only ranked.

**Confidence** ([lyrics_confidence.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_confidence.py))
is updated at each step, and each input is kept in the option's `signals`:

- **Found:** a starting value by source (person 0.7, YouTube Music 0.6, LRCLIB and Musixmatch
  0.5, stored 0.45, NetEase and Genius 0.35, Megalobiz and the web 0.3, transcript 0.2), +0.1 for synced,
  +0.1 for a listed length within 3 s of our audio (+0.03 within 8 s). A listed length more than
  8 s off is another version: **dropped**. A source with no length (syncedlyrics) is checked one
  way only: a last lyric more than 5 s after our audio ends is dropped, an early one isn't
  (outros). The length checks are off when our own duration is under 30 s. Fewer than 4 lines is
  dropped.
- **Timed:** 0.75 × the alignment score (the shifted score when a shift was applied) + 0.25 ×
  the found confidence, +0.02 when it's matched to the song's video.

Rejected words (a "words" report's **words key**) mark an option `rejected`. Line fixes go on
every option's text when it's aligned, as before.

`include_remote` is forced off when the song is hand-picked, and when the only reports the app
hasn't acted on yet are "timing" reports. Then only the lyrics on screen (`db:synced`,
`db:plain`, from `build_alignment_attempts` in
[lyrics_selection.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_selection.py))
are timed.

A run within 10 minutes of the last search reuses its options instead of asking every source
again: the add-time search runs minutes before alignment.

The **words key** (`lyrics_words_key` in
[lyrics_retiming.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_retiming.py)) is a hash of the lowercased,
punctuation-free word sequence, ignoring timestamps, blank lines and `[Chorus]` headers. A plain
and a synced copy of the same lyrics share a key. This is what lets "these words are wrong" reject
a lyrics *text* across every provider that serves it, and what groups options with the same
words for the [options panel](#switching-lyrics-on-the-stage).

### The alignment waterfall

[lyrics_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lyrics_tasks.py) `_align_song_lyrics` is about 1,500
lines including helpers. This is its decision tree:

```mermaid
flowchart TB
    Start(["align_song_lyrics(song_id)"]) --> Vocals{"vocals.mp3<br/>exists?"}
    Vocals -->|no| NoAudio["no_audio"]
    Vocals -->|yes| State["Load lyrics state<br/><i>hand-picked? rejected keys?<br/>open reports? run token</i>"]
    State --> Cands["Build candidates, then format every synced one<br/>(section-break blank lines inserted)"]
    Cands --> Lang["Resolve language<br/><i>requested → song.language →<br/>first candidate's text (stored if p ≥ 0.9) →<br/>no lyrics: the singing (this run only) → 'en'</i>"]
    Lang --> Initial["Store top remote candidate<br/>into empty columns"]
    Initial --> Any{"any<br/>candidates?"}
    Any -->|no| Web0{"transcribe, then search the web:<br/>lyrics that fit?"}
    Web0 -->|yes| Retimed
    Web0 -->|no| ASR["ASR transcript becomes the lyrics<br/><i>_run_asr_fallback</i>"]
    ASR --> ASRok["ok, source asr:*"]
    Any -->|yes| Model{"alignment model<br/>for language?"}
    Model -->|no: ja, zh, or unsupported| NoModel["no_alignment_model<br/><i>lines scroll, no words</i>"]
    Model -->|yes| TimingOnly{"only 'timing'<br/>reports open?"}
    TimingOnly -->|yes| RetimeT["Re-time from ASR"] --> RT1{"fit?"}
    RT1 -->|yes| Retimed["retimed"]
    RT1 -->|no| RetimeFail["retime_failed"]
    TimingOnly -->|no| HasSynced{"any synced<br/>candidate?"}
    HasSynced -->|no, plain only| RetimeP["Re-time plain from ASR"] --> RT2{"fit?"}
    RT2 -->|yes| Retimed
    RT2 -->|no| PlainOnly["plain_only<br/><i>static text</i>"]
    HasSynced -->|"only the song's own<br/>AI transcript"| PlainFound{"plain lyrics<br/>from a source?"}
    PlainFound -->|yes| RetimeF["Re-time those from ASR"] --> RT4{"fit?"}
    RT4 -->|yes| Retimed
    RT4 -->|no| Web1{"transcribe, then search the web:<br/>lyrics that fit?"}
    PlainFound -->|no| Web1
    Web1 -->|yes| Retimed
    Web1 -->|no| Loop
    HasSynced -->|yes| Loop["Force-align every synced option<br/>most confident first, up to 8<br/><i>timing kept on each option</i>"]
    Loop --> Score{"any with mean score ≥ 0.3<br/>and words that read as<br/>the LRC?"}
    Score -->|yes| Winner["Most confident one wins<br/><i>score weighed with found confidence</i>"]
    Winner --> WSweep{"shift known from an<br/>earlier check, and<br/>still better?"}
    WSweep -->|yes| Offset
    WSweep -->|no| OK["ok<br/><i>store that LRC + its words</i>"]
    OK -.->|"queued, low priority"| Check["whole-song shift check"]
    Check -.-> Heard["check against the singing"]
    Offset -.-> Heard
    Retimed -.-> Heard
    Score -->|none| Sweep["Offset sweep on the best one<br/><i>±12s in 0.5s steps, and around<br/>the start of the singing</i>"]
    Sweep --> SweepOk{"gain ≥ 0.03<br/>and score ≥ 0.3?"}
    SweepOk -->|yes| Offset["offset_corrected"]
    SweepOk -->|no| RetimeL["Re-time candidates from ASR"] --> RT3{"fit?"}
    RT3 -->|yes| Retimed
    RT3 -->|no| Low["low_confidence<br/><i>initial candidate stays, no words</i>"]
```

The rules behind those boxes:

- **Every option is timed, and the best wins.** All synced options (up to 8) are lined up with
  the vocals in one run, sharing one load of the audio and the alignment model
  (`shared_alignment_inputs` in
  [lyrics_alignment.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_alignment.py)).
  Each option keeps its alignment, so switching to it later needs no GPU.

- **The slow last resort makes way.** When no synced option passes, the run sweeps the best one
  for a whole-song shift, which can take minutes on a long song. Before each alignment it checks
  whether another song is waiting on the `lyrics` queue. If one is, the run ends there and starts
  again on `lyrics_backfill`; the song keeps its line-timed lyrics on screen meanwhile.

- **The whole-song shift check comes after the lyrics are stored.** It takes about 25 alignments,
  so it's its own task, `check_song_lyrics_shift` in
  [lrc_offset_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lrc_offset_tasks.py),
  on the low-priority `lyrics_backfill` queue. It runs the [LRC offset sweep job](#lrc-offset-sweep-job)'s
  sweep on the stored lyrics and applies a shift that passes its gate (a gain of at least 0.07),
  keeping the timing as found and shifted on the option.
  - It makes way: before each alignment it looks at the `lyrics` queue, and if anyone is waiting it
    goes back on the low-priority queue and starts over later.
  - It never moves the lyrics of a song loaded on a stage. The measured shift waits on the song
    (`lrc_offset_pending_shift`) and the task looks again every minute. A session untouched for an
    hour doesn't count.
  - Hand-picked lyrics, AI transcripts and lyrics re-timed from the recording aren't checked.
  - Aligning the song again keeps a shift found before, as long as it still scores at least 0.03
    better than the lyrics as found.

- **The check against the singing comes last.** `check_song_lyrics_heard`, also on
  `lyrics_backfill`, runs [its library job's](#check-lyrics-against-the-singing-job) check on the
  one song: after the shift check, or straight away for lyrics that were shifted or re-timed. It
  makes way and waits for the stage the same way.

- **Real lyrics beat the song's own AI transcript.** A transcribed song's transcript is one of
  its options, and it's synced, so on its own it would always beat lyrics a source found as plain
  text (plain is never force-aligned). When the transcript is the only synced option, the plain
  ones found are re-timed from ASR first. If one fits, it's shown and the **Lyrics by AI** flag
  clears. If none fits, the transcript is timed and stays. Either way the other stays an option.

- **The web is searched before settling for an AI transcript**
  ([lyrics_web_search.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_web_search.py)),
  when `BRAVE_SEARCH_API_KEY` is set. One Brave search, then up to 8 of the pages are fetched.
  - The transcript finds the lyrics in a page: the run of lines that best matches it, grown to the
    rest of the page element those lines are in. No site has its own parser.
  - Chords on a chord sheet and bare headings ("Verse 2") are left out. "A B C" can be sung, so
    lines of chords go only when the page clearly is a chord sheet.
  - At least 50% of the text's words must be heard in the singing, and at least 60% of the sung
    words must be in the text, both in order. The first rejects other songs, the second snippets.
    A page with 30–60% of the sung words may only be leaving out repeats, so it's filled in first
    ([below](#filling-in-a-web-page)).
  - Only text that passes becomes an option (`web`), since a plain option can go on screen before
    it's timed. It's timed like other plain lyrics, from the same transcript.
  - Only public web addresses are fetched, redirects included. Brave's terms don't allow storing
    its results, so an option keeps the page's site name, not its address.
  - Skipped for hand-picked lyrics, timing reports and languages with no alignment model. Any
    failure leaves the transcript.

- **Web lyrics beat the song's own AI transcript** when a song is timed again: they were checked
  against a transcript when they were found, so the transcript's better score doesn't count.

- **Alignment hears the lead and backing vocals together.** Forced alignment, the offset sweep
  and the anchor offset estimate load `vocals.mp3` summed with `backing_vocals.mp3`
  (`load_sung_vocals` in [audio.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/audio.py)),
  scaled down only if the sum clips. Lines the backing vocals sing would otherwise be aligned
  against silence. A song separated without backing vocals is aligned on its lead alone.
  WhisperX transcription hears the same mix; language detection from the singing still listens
  to `vocals.mp3`. Where
  the backing stem is mostly echoes and doubles of the lead (a heavily delayed vocal, such as
  Grimes' Delicate Weapon), the mix can pull a line's words late or early.
- **Whisper loops are heard again.** Whisper can get stuck and write one word or phrase over and
  over. A phrase written 6 or more times in a row that scores under 0.2 against the audio counts
  as a loop (sung repeats score about 0.45 or more). Whisper's segments with a loop in them are
  transcribed again on the lead vocal alone. Words that loop there too are left out.
- **Two models listen on a GPU.** Transcription uses faster-whisper `large-v3-turbo`, which
  mishears about a third fewer words than `small` but sometimes skips up to half a minute of
  singing. Where it has no word for 6 seconds or more, `small` listens too, and its words are
  used there if it heard at least 4. Without a GPU, or on a card under 6 GB, `small` transcribes
  alone. Turbo takes 4 chunks at once and peaks at up to 4.6 GB of GPU memory. Each
  model leaves the card before the next one loads, and nothing is kept between songs.
- **Forced alignment only works on synced text.** WhisperX's aligner searches for each line's
  words in the window between its LRC timestamp and the next one
  ([lyrics_alignment.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_alignment.py) `_lrc_lines_to_segments`).
  Plain lyrics have no windows, so plain is never force-aligned.
- **Re-timing** (`_retime_from_asr` + [lyrics_retiming.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_retiming.py))
  runs Whisper ASR on the vocals, pairs its words with the candidate's words (longest common
  subsequence), and treats lines where ≥2 words were clearly heard as anchors. Anchors cut the
  song into chunks. Forced alignment then places each line inside its chunk, and the result
  becomes a *new LRC* that goes through ordinary forced alignment again. The transcript only
  supplies timing. The stored words are always the candidate's, and a candidate needs ≥ 50% of
  its words matched to be used.
- **ASR text replaces lyrics only when there were no usable candidates at all**, meaning no
  lyrics anywhere (the web included) or only rejected ones. A transcript only ever replaces another transcript ([Redo AI lyrics](#redo-ai-lyrics)).
  Storing one sets `lyrics_from_transcript`, so guests see **Lyrics by AI** on the song's cards
  and a line under the lyrics while they sing. The flag is a column of its own because the
  `asr:*` `lyrics_source` doesn't last: re-timing a transcript stores it as `db:synced`, and
  clearing word timing drops the payload. The helpers are in
  [lyrics_origin.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_origin.py).
- **Lines are cut from the words' timing, not taken as the ASR hands them back.** WhisperX
  returns chunks of up to ~30 s of singing and splits one only where it heard a sentence end,
  so a verse sung without full stops would be one line. [lyrics_line_split.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_line_split.py)
  cuts a transcript at a pause over 1.25 s and after a sentence end, then cuts any line over
  12 words where the singer pauses longest (a comma counts as a little more pause). Qwen3's
  word stream goes through the same rules. Stored LRCs are cut too, when an alignment is saved
  (`_with_long_lines_split`), but only lines over 20 words: rap verses from lyrics sites run past
  12 on purpose. A cut line's first part keeps its timestamp, later parts start at their first
  word, and a break line timed inside the long line moves to its end.
- **Words must read as the stored LRC.** `_fit_words_to_lyrics` re-derives every word's
  `line_index` from the exact text being stored and rejects the result if the words don't match
  that text token by token. WhisperX repeats the end of a word like "forever!?" as a word
  of its own; `_without_repeated_endings` drops that first.
- **Section-break formatting happens before alignment.** `_format_synced_lyrics_for_storage` runs
  [lyrics_analysis.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_analysis.py) and inserts blank timestamped
  lines at likely verse/chorus boundaries. That renumbers lines, so it has to happen before
  alignment for the `line_index` values to point at the stored text.

The task ends by completing the job row, which the frontend sees over `/ws/jobs`. The jobs hook
then invalidates both `["songs", id]` and `["lyrics", id]`.

### Concurrency: the run token

People can save or report lyrics while a run is working, and a run can take minutes because of
ASR. Every write in the task goes through `_fetch_song_for_write`, which compares a **run token**
against the one taken at the start. The token is `(lyrics_hand_picked_at, [(report id,
report_count)…], [(line fix id, new text)…])`, so a line fixed mid-run starts the run again. If it changed, the task raises `LyricsChangedDuringRun`, stops without writing,
and queues a fresh run with the same arguments. A change that lands after the last write is caught
by a final `_lyrics_changed_since` check, which also queues a fresh run. The run also looks before
each option it aligns, during the offset sweep and before re-timing, so it ends early once someone
picks other lyrics. No fresh run is queued when they picked an option whose timing already fits.

### Filling in a web page

A lyrics page usually has the right words but writes a repeated part once. The transcript hears
every repeat but gets words wrong ("Won't you take a loan" for "Won't you tag along"). In English,
[lyrics_fill.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_fill.py)
puts the two together:

```mermaid
flowchart TB
    Page["the page: the right words"] --> Match
    ASR["the transcript: what's sung and when"] --> Match
    Match["1. Split the transcript into runs that each<br/>sound like one of the page's lines"] --> Audio
    Map["the singing map"] --> Audio["2. Singing with no line: the page line<br/>the audio itself fits"]
    Audio --> Between["3. A page line with no place goes between<br/>its neighbours, if someone sings there"]
    Between --> Guess["4. Singing that's left: the transcript's own words,<br/>marked as a guess"]
    Guess --> Enough{"page lines account for<br/>60% of the sung words?"}
    Enough -->|yes| Option["a synced web option"]
    Enough -->|no| Drop["not used"]
```

- **Any line can come back, or never be sung.** The page's order is only a preference.
- **A page that covers the song as it is** is filled in only when its lines still account for 60%
  of the sung words and that adds more repeats than it loses lines. Otherwise it's timed like
  other plain lyrics.
- **Guesses are in italics on the TV**, with a line under the lyrics saying so. The option remembers
  which lines they are (`signals.filled`), and their words carry `guess: true` in
  `word_synced_lyrics`.
- **Reported as wrong words**, the page is left out of later searches too.
- **Limits.** Echo and other heavy vocal effects can be heard as repeats. A line that's nearly the
  same ("baby I'm long gone" for "that I'm long gone") is shown as the page's line.

### A full GPU: wait and retry

The lyrics worker and the separation worker can be on the GPU at once, so running out of GPU
memory says nothing about the song. Every GPU step (language detection, transcription and its
word timing, forced alignment, the offset sweep) catches its own failures and carries on with
less, but lets an out-of-memory error through. `is_cuda_out_of_memory`
([gpu_memory.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/gpu_memory.py)) recognises torch's error and the plain
`RuntimeError`s faster-whisper, cuDNN and cuBLAS raise, including when another error wraps one.
`align_song_lyrics` then parks the job as `PENDING` ("The server is busy — trying again in N min")
and retries after 1, 5, then 15 minutes, on the queue it came from. Nothing is stored and the run
doesn't fall back to transcribing. After the last wait the job fails with "the GPU stayed full"
and the song keeps the lyrics it had.

### Transcription that breaks

`transcribe_lyrics_from_vocals` returns `None` when it heard no words and raises
`TranscriptionFailedError` when it broke (a model that won't load, say). For a song with no
lyrics, the first ends the job as completed ("No lyrics found, and no words heard in the
singing"). The second fails it, with the cause as its error, and leaves `word_timing_version`
behind so the song is tried again. Timing existing lyrics treats both alike: the song keeps its
lyrics, untimed.

Nothing is pushed when a run ends and its job row is deleted, so a page that started one asks
`GET /api/lyrics/songs/{id}/align/{task_id}`: `queued` or `working` from the job row, then `done`
or `failed` from the result kept on its task. If a newer run replaced it, the answer's `taskId` is the
one to ask about next. On the player's empty state,
[useTranscribeLyrics.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/lyrics/hooks/useTranscribeLyrics.ts)
polls that: the button stays busy until the run ends, and the line under it says that it's
working, that no words were heard, or that it failed.

### Any other crash

An error the steps don't catch (an unreadable stem, say, which the offset sweep loads outside
any `try`) fails the job row with "Lyrics timing failed" and the exception's type and message
as its error, then lets the exception reach the worker. The row never sits at "aligning" for a task
that has stopped. The song keeps the lyrics it had and its `word_timing_version` stays behind,
so it's aligned again the next time it's queued to sing.

### Language

[lyrics_language.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_language.py). Language picks both the
wav2vec2 alignment model and the ASR language:

- A song with no stored language takes the language its lyrics are written in: `langdetect` on
  the text of the run's first candidate, with LRC timestamps and `[Chorus]`-style tags removed
  and a fixed seed so the same text always gives the same answer. An answer with probability
  ≥ 0.9 is used and stored on the song. Less than 200 letters of text, or a less certain answer,
  aligns in `en` without storing.
- Only a song with no lyrics at all (its language feeds ASR transcription) is listened to:
  faster-whisper's language ID on up to three 30-second windows of singing. An answer with
  probability ≥ 0.5 is used for this run only, and never stored. Whisper hears accented English
  as other languages often enough (Muse as Danish at 0.52, reggae as Yoruba at 0.74) while real
  French and Spanish songs can score lower, so no threshold separates them.
- `supports_word_alignment` returns false for Japanese and Chinese. WhisperX aligns those per
  character, but stored words are checked against space-split lyrics. Those songs end as
  `no_alignment_model` and scroll line by line.
- The song dialog's **Sung language** picker ([DetailsTab.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/songs/components/song-details/tabs/DetailsTab.tsx))
  saves the language and, if it changed, calls `POST /lyrics/songs/{id}/align`.

## Switching lyrics on the stage

Whoever has the mouse at the TV, or a phone in the session, can switch the song to another
option while it plays. A pick is saved for the song: it sets `lyrics_option_id` and
`lyrics_hand_picked_at`, so later runs only time it. Every switch is recorded in
`lyrics_option_picks` (from, to, where it was made), as a vote on which sources to trust.

- **Wrong words** and **Out of sync** (TV rail, phone controls) open the options panel on the
  TV. Wrong words shows one column per different text (by words key). Out of sync shows the lyrics
  on screen next to other timings of them: with or without the whole-song shift, and other
  sources' synced copies that share at least 70% of the words (sources rarely agree on every
  "ooh"). It also has 1 s earlier/later nudges on the live offset. Each column lights its own line against the same
  playback time. "Use this" switches; "Use and restart" also starts the song again. The
  button at the bottom right is always there and files the [report](#reports-someone-singing-says-the-lyrics-are-wrong).
- **Next lyrics** goes to the next timed synced option by confidence, wrapping round; plain and
  untimed ones only when nothing else is left.
- **The list** under them picks any option directly.
- An option with a whole-song shift goes up shifted, unless the timing as found is picked in Out
  of sync. Undo brings back the timing that was on screen.

A timed option shows at once. A plain or untimed one shows as it is and is timed in the
background (the hand-picked run), then updates. The routes are in
[lyrics.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/api/lyrics.py)
(`GET /songs/{id}/options`, `POST /songs/{id}/options/{option_id}/use`,
`POST /songs/{id}/options/next`), the logic in
[lyrics_option_service.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_option_service.py).
After a switch the route sends `lyrics_changed` to the session, so every screen reloads the song's
lyrics. A phone opens the panel with `open_lyrics_options` (see
[WebSocket protocol](../websocket-protocol.md)). The panel is
[LyricsOptionsPanel.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/lyrics/components/LyricsOptionsPanel.tsx).

## Reports: someone singing says the lyrics are wrong

A report comes from the button at the bottom right of the options panel (**None of these: look
for other lyrics** or **Time these from the recording**), opened by the **Wrong words** / **Out of
sync** buttons. "None of these" also sends the other versions in the panel (`wrong_option_ids`):
each gets its own "words" report, so none of them is put up and an admin can undo any one
([LyricsOptionsPanel.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/lyrics/components/LyricsOptionsPanel.tsx)).
Any session member can send one, not only admins.

```mermaid
sequenceDiagram
    autonumber
    participant G as Guest (performance controls)
    participant API as POST /lyrics/songs/{id}/reports
    participant DB as lyrics_reports
    participant T as align_song_lyrics
    participant A as Admin (Lyrics reports page)

    G->>API: kind = "words" | "timing"
    API->>DB: upsert by (song, kind, words key of lyrics on screen)<br/>bump report_count, keep the reported text
    alt kind = words and song is hand-picked
        API->>API: clear lyrics_hand_picked_at<br/>(other sources may now replace them)
    end
    API-)T: enqueue_song_alignment(include_remote=True)
    Note over T: words report → reported text is now a rejected key,<br/>so other candidates win or ASR transcribes.<br/>Only timing reports → remote off, re-time the same words.
    T->>DB: outcome = replaced | retimed | transcribed | unchanged
    A->>DB: Resolve (rejection stays)<br/>or Undo: "the report was wrong"
    Note over A,DB: Undo restores the reported text, marks it hand-picked,<br/>deletes the report (lifting the rejection), re-aligns.
```

A "words" report is permanent memory. Resolving it leaves the rejection in place, and only
**Undo** lifts it. The admin page is
[AdminLyricsReportsPage.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/AdminLyricsReportsPage.tsx) (route
`/admin/lyrics-reports`). Next to each report it shows the source the current words came from, and
it offers `LyricsFixButtons` (search or paste) from
[SongActions.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/review/SongActions.tsx). The review panel's
[KaraokePreview](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/review/KaraokePreview.tsx) plays the song with
its lyrics in step: `SongAudioPreview` reports its position every frame, and clicking a line jumps
the audio there. [StemPreview](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/review/StemPreview.tsx) plays the
separated stems.

## Line fixes: a host fixes lines on the stage

On the stage, a host points at a wrong line (or presses E for the line being sung) and types
([player-stage.md](player-stage.md#fixing-lines) has the screen side). The editor holds that line
and the sung lines right before and after it, so a fix can change words, split a line, join two,
or move a word to the line before or after. The fix is the human layer: it is kept over every
later job, and only the changed words' timing is touched.

```mermaid
sequenceDiagram
    autonumber
    participant TV as Stage (host)
    participant API as POST /lyrics/songs/{id}/line-fixes
    participant DB as songs + lyrics_line_fixes
    participant T as align_lyrics_words (lyrics queue)

    TV->>API: line_start of the first line, old_text (up to 3 lines as shown), new_text
    API->>DB: find the lines by time and text (409 if they're gone)
    API->>API: leave out lines that didn't change at the top and bottom
    API->>DB: write the lines in S (and P). Compare old and new words as one run:<br/>kept words keep their times, new words take the replaced words' time
    API->>DB: one fix row per stretch: first text, new text, its neighbours, its place
    API-)T: song, block, runs of new words, aligned_at of W (only if there are new words)
    T->>T: force-align each run from the word before it to the word after<br/>(at most 1 s before / 2 s after the run)
    T->>DB: patch the runs into W, move lines that start on a re-timed word,<br/>if the lines still read the text and W is still that aligned_at
    TV->>API: polls the fixes until alignStatus leaves "pending",<br/>then reads the word timing again
```

[lyrics_line_fix_service.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_line_fix_service.py)
saves and undoes fixes; [lyrics_line_fixes.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_line_fixes.py)
finds lines and works out word timing; [lyrics_line_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lyrics_line_tasks.py)
is the task.

- **A fix is a block of lines.** `old_text` and `new_text` are lines joined by "\n": up to 3 in
  (what the editor shows) and up to 6 out. Changing a line's words is 1 → 1, a split 1 → 2, a
  join 2 → 1, a word moved to the next line 2 → 2. Lines that read the same at the top and bottom
  of what the editor sent are left out, so fixing one line of the three is a one-line fix.
- **Times belong to words.** Saving compares the block's old words with its new ones as one run,
  line breaks left out (`retime_block`, `difflib` on words without case or punctuation). A word
  still there keeps its start, end and score, whichever line it is on now, so a split, a join or a
  moved word needs no new timing and is `aligned` at once. Words that replace others share their
  time ("nowhere" → "no way": the two words split "nowhere"'s span); typed-in words share the gap
  they were typed into. Only those are timed again.
- **Where a line starts.** A line whose first word began the same line before (words before it
  on that line deleted, not moved) keeps its LRC time. Any other line starts when its first word
  does: a split's second half, or the line a word moved to. Line times stay between the LRC lines
  either side of the block.
- **Without word timing** the old words' times are spread over their LRC lines, and the new
  lines' times come from that estimate. That is also how a fix goes back on fetched lyrics (see
  below); the whole-song alignment that follows times the words.
- **Not a hand-pick.** A fix doesn't set `lyrics_hand_picked_at` and doesn't queue a whole-song
  alignment, so remote lyrics can still replace the rest of the song; the fix goes back on them.
- **One row per stretch.** A fix touching lines another fix covers merges with it into one row,
  which keeps the stretch's first text. A row counts as these lines' only when a neighbour or the
  LRC time matches as well as the words, so a lost fix isn't taken for other lines that read the
  same. Typing the first text back removes the row. Undo puts the first lines back while the
  lyrics still show the fix (through the same word comparison, so undoing a split needs no new
  timing), and otherwise only removes the row.
- **Finding the lines again.** Line numbers and timestamps move under a fix (re-timing, break
  lines, a fetched LRC with a line more or less), so a fix keeps what is stable: sung lines in a
  row that read its old or new lines, line for line (compared without case or punctuation), are
  candidates, ranked by how many of the sung lines either side of the block match, then by being
  the same one of those candidates counting from the start, then by closeness in time. That keeps
  a fix on the right one of a repeated chorus line. Fixes go back oldest first, so a fix saved
  next to an earlier split finds the split's lines as its neighbours.
- **Every job keeps fixes.** `align_song_lyrics` and `prefetch_song_lyrics` apply them to every
  candidate (see [Candidates](#candidates)), so a re-time, an offset correction or a new fetch
  stores the fixed text. The ASR fallback, which stores a transcript only when no lyrics exist,
  doesn't: its words are timed to the transcript text. [Redo AI lyrics](#redo-ai-lyrics) carries them over by time.
- **Lost fixes.** A fix with no candidate block changes nothing and is listed (`shown: false`) in
  the song dialog's **Fixed lines** tab and on the admin **Lost line fixes** page
  ([AdminLostLineFixesPage.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/AdminLostLineFixesPage.tsx)).
- **Timing the new words.** Each run of new words is aligned in its own window (`span_window`):
  from the end of the word before to the start of the word after, but never opening more than 1 s
  before the run's current start or running more than 2 s past its end. A wider window lets the
  aligner stretch a first word back over the silence before it. With no word before, the window
  opens 5 s early; with none after, it runs 10 s on. All runs go to the aligner in one call, and
  the words back are checked against the runs word for word. Lines that start on a re-timed word
  move with it. A full GPU waits and retries like a whole-song run.
- **The lines always have words.** If the task fails or can't run (no vocals, a language without
  word timing), the new words stay on the time of the words they replaced.
- **When the task steps aside.** It runs while the block still reads its lines with a word for
  each of their words, and W has the `aligned_at` the save patched, so fixes to other lines and
  offset shifts don't stop it. Lines edited again have their own task. Replaced lyrics or a new
  whole-song W were timed as a song, and the task settles the fix (`aligned` if the lyrics show
  it and W exists, else `no_timing`), so a fix never stays `pending`.
- **Who.** Hosts and admins; the lost list is admin only.

## Feedback: "How were the lyrics?" after each song

Between songs the stage's handoff screen asks **How were the lyrics? [Spot on] [A bit off]
[Way off]** about the song that just finished
([LyricsFeedbackRow.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/stage/components/LyricsFeedbackRow.tsx)).
Unlike a report it starts no fix. Each answer is a `lyrics_feedback` row, one per queue item
(answering again replaces it), holding the rating, the words key of the lyrics on screen and the
`aligned_at` of the word timings on screen.

The admin page **Lyrics feedback**
([AdminLyricsFeedbackPage.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/AdminLyricsFeedbackPage.tsx),
route `/admin/lyrics-feedback`) lists songs worst first, with how often each was sung. It counts
only answers whose words key and `aligned_at` match what the song shows now, so new lyrics or a
re-time clear a song's count. Answers about replaced lyrics show as "older". "Spot on" songs are
meant for the benchmark: songs that are right today and must stay right.

## Singing map: breaks from the audio

After separation, `detect_song_singing_map` measures when the lead (`vocals.mp3`) and the
backing vocals (`backing_vocals.mp3`) are singing and stores both lists in `songs.singing_map`
([singing_map.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/singing_map.py)).
A frame counts as singing when its RMS is above 15% of the stem's 95th-percentile RMS and above
−45 dBFS; pauses under 0.6 s are joined and runs under 0.25 s dropped. The numbers are stored
with each map. The `singing_map` batch job fills in the library, and a song whose map is from an older
`SINGING_MAP_VERSION` is re-measured when it's next queued to sing.
It needs no lyrics, so lyrics changes never rerun it.

`breaks_from_map` builds breaks in the `instrumental_intervals` shape, on request, from the map
and the current synced lyrics. Singing that counts is the lead, plus the backing only while a
lyric line is on screen: backing that sings lines the lyrics have shows those lines, and backing
ad-libs with no line can be part of a break. A line with word timing is on screen from its first
word to its last; any other line from its timestamp to the next line's. A break is 3 s or more
with nothing counted as singing, leading into the first line that starts after it begins.

The admin page **Compare breaks**
([AdminCompareBreaksPage.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/AdminCompareBreaksPage.tsx),
route `/admin/compare-breaks`) puts these breaks next to today's word-gap breaks
([singing_map_review.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/singing_map_review.py)).
Each song lists the moments to listen to (breaks the two disagree on, backing singing on its
own) with buttons that play from 3 s before each, over a timeline of both stems, both sets of
breaks and the lyric lines. Each moment takes an answer by ear (map right, today right, both
wrong, either fine; for backing alone, whether a bar is fine or the lyrics match), saved in
`break_checks` with the map's settings, and the page counts them all at the top. A moment is
keyed by its exact times, so a re-measure that moves it asks again. The TV still shows the
word-gap breaks.

The admin page **Compare word timing**
([AdminCompareWordTimingPage.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/AdminCompareWordTimingPage.tsx),
route `/admin/compare-word-timing`) checks alignment experiments by ear. An experiment script
aligns test songs two ways and writes both timings to a gitignored folder on the machine it runs
on; [word_timing_experiments.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/word_timing_experiments.py)
reads that folder (the one experiment from the database is the LRC offset sweep's, below). Each
song lists the lines whose two timings differ, or, when the experiment's `samplePerPart` is set,
that many from each of the start, middle and end of the song. Each line is shown both ways as word blocks on one time axis and as words that light up while it plays, with
the TV's crammed-line rule marking lines the TV would sweep. Answers (which timing is right, both
wrong, can't tell) are saved in the experiment's folder. The first experiment,
[align_on_mix.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/scripts/experiments/align_on_mix.py),
aligns against the lead stem alone and against the lead and backing stems mixed.

## Library-wide repair

[lyrics_repair.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_repair.py) decides which songs need another
run, and why:

| Reason | Means |
|---|---|
| `no_word_timing` | Synced lyrics, no word timings |
| `plain_only` | Plain lyrics only, no word timings |
| `plain_timing` | Word timings whose `lyrics_source_type` is `plain`, which current alignment never produces |
| `words_mismatch` | Stored words don't re-derive cleanly against the stored LRC |
| `reported` | An unresolved lyrics report exists |

`batch_align_lyrics` ([batch_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/batch_tasks.py)) runs in mode
`missing`, `repair`, `all`, `retime`, `retime_old` or `options`. `retime` takes every song with vocals and lyrics and
runs it without remote candidates, so each keeps its lyrics and only the timing is redone: the
way to measure an aligner change on the same words. `retime_old` does the same for processed songs
whose `word_timing_version` is behind, so running it again picks up only what failed. It leaves out songs with
words reported as wrong, since a transcript could replace those. `options` takes songs whose
[lyrics options](#lyrics-options) were never searched for (hand-picked ones left alone), newest
first, since new songs are the likeliest to have bad lyrics. It aligns nothing itself. Its run stays open after queuing and counts the queued jobs as they finish (`refresh_handed_off` in [batch_run_repository.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/repositories/batch_run_repository.py)), and stopping or pausing it takes the waiting ones off the queue (Resume queues the paused ones again). It only takes off jobs still on the tasks it queued, so a song someone asked for by hand meanwhile keeps its place. It queues one `align_song_lyrics` per
selected song on the low-priority `lyrics_backfill` queue, so a batch song goes through exactly
the waterfall above, but only when no new song or fix is waiting. The admin control is the **Lyrics alignment** card on the
Background jobs page ([jobInfo.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/admin/jobInfo.ts)). Its counts come
from `alignment_summary` in [batch_jobs.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/batch_jobs.py).

**Library runs leave lyrics that work alone** (`lyrics_work` in
[lyrics_repair.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_repair.py)):
synced lyrics with word timing that fits them, not an AI transcript, with no open report. In every
mode but the two re-time ones, such a song gets its other options found and timed, ready to switch to, and
what's on screen isn't touched (`options_only`). Re-timing working lyrics is their job.

### LRC offset sweep job

Inside the waterfall, a sweep runs only when no candidate passes the 0.3 gate. An LRC off by a
whole line passes anyway: each line's window still holds someone singing, just the line before
or after, which scores about 0.4–0.5. Its words are then lit one line early or late.

The **LRC offset sweep** job (`batch_sweep_lrc_offsets` in
[batch_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/batch_tasks.py),
per-song work in [lrc_offset_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lrc_offset_tasks.py))
sweeps every song with synced lyrics and vocals, whatever it scores, and stores the result as a
layer ([lrc_offset_layer.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lrc_offset_layer.py)):

```mermaid
flowchart LR
    Sweep["missing / all<br/><i>re-align at −12…+12 s in 1 s steps<br/>and around the start of the singing,<br/>then 0.1 s steps within 0.5 s<br/>of a best shift that isn't 0</i>"] --> Gate{"passes the waterfall's gate<br/>and gains ≥ 0.07?"}
    Gate -->|no| Kept["layer stored,<br/>nothing waiting"]
    Gate -->|yes| Waiting["layer stored with the shifted words;<br/>lrc_offset_pending_shift set"]
    Waiting --> Compare["Compare word timing:<br/>today's timing vs shifted"]
    Compare --> Apply["apply<br/><i>shift the LRC, re-align,<br/>store both (store_offset_corrected_lrc)</i>"]
```

- **Sweeping changes nothing the TV shows.** The layer is `songs.lrc_offset_sweep` (JSON: the
  score at every shift, the best shift and its gain, why it was rejected, the words at the
  shift when it passes, and answers from Compare word timing), with `lrc_offset_version`,
  `lrc_offset_lrc_md5` (the synced lyrics it measured) and `lrc_offset_pending_shift`. Most
  songs take 25 alignments, about half a minute on the GPU.
- **The start of the singing suggests a shift.** An LRC made for another version of the song can
  be off by more than 12 s (Queen "We Will Rock You" was 24 s late). So every sweep also tries the
  shift that puts the first lyric (past credits and "♪" lines) on the first second-long run of
  lead singing, and the shifts within 2 s of it, when that's outside what it already tried. The
  first singing can be an "ooh", talking or a leaked guitar, so it's only tried: the scores and
  the gate decide.
- **Scores are kept while they hold.** The job passes the song's stored scores back to the sweep
  (moved by the shift, if one was applied). If the LRC as it is scores within 0.002 of what it did
  then, only the new shifts are aligned.
- **The gate is the waterfall's, plus a higher gain.** A shift must pass
  `_offset_rejection_reason` (a shift other than 0, a gain of at least 0.03 and a score of at
  least 0.3) and gain at least `APPLY_MIN_GAIN` (0.07). These songs already align, so a wrong
  shift spoils timing that works: checked by ear, shifts under 0.07 made songs with unusual
  singing worse, and shifts from 0.07 up were right. A shift that passes the waterfall but not
  0.07 is stored with the rejection `gain_below_apply`. Waiting songs are listed on Compare
  word timing as the `lrc_offset_sweep` experiment, read from the database, so the shifts can
  be heard first. A shift moves every line, so each song asks about only two lines each from
  its start, middle and end. Answers are spot checks: Apply shifts every song listed, heard or
  not.
- **Apply** shifts and re-aligns only songs whose sweep is current, the same way the waterfall
  stores an offset correction. The layer then describes the shifted LRC, so the song isn't
  swept again. A shift that no longer aligns well enough is left alone.
- **A changed LRC makes the sweep stale**: `missing` sweeps the song again, and `apply` skips it.
- The job runs song by song inside one task on the enrichment worker, so it stops, pauses and
  resumes between songs, and a full GPU waits a minute and tries the song again (three times).

### Check lyrics against the singing job

The alignment score can't tell whether the right words are on screen at the right time. Lyrics
made for another version, or that drift, still find something to fit in each line's window:
"Skyfall" scored 0.40 with 1% of its words on time. This job (`batch_check_lyrics_heard`, kind
`lyrics_heard`) transcribes the vocals without looking at the lyrics and compares the two
([lyrics_heard.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_heard.py),
per-song work in [lyrics_heard_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lyrics_heard_tasks.py)):

```mermaid
flowchart LR
    Listen["transcribe the vocals<br/><i>kept on the song</i>"] --> Share{"share of heard words<br/>on screen within 1 s"}
    Share -->|"85% or more"| Good["good<br/><i>left alone</i>"]
    Share -->|less| Try["search for other copies, then try each<br/>as found, moved, and<br/>timed from the recording"]
    Try --> Better{"one clearly better?"}
    Better -->|no| Song{"another song's lyrics?"}
    Song -->|no| Keep["no_better<br/><i>left alone</i>"]
    Song -->|yes| Wrong["wrong_song<br/><i>rejected: lyrics sites,<br/>then the web, then AI</i>"]
    Better -->|yes| Switch["switched<br/><i>old lyrics stay an option</i>"]
```

- **What counts.** Words the transcriber placed with a score of at least 0.4, without oohs and
  yeahs. A perfect song doesn't reach 100%, since the transcriber mishears words too. With fewer
  than 30 such words the job can't tell and changes nothing.
- **Clearly better** means at least 10 points more of the heard words on time (15 when the times
  were worked out from the same transcript), and at least 40% in all. The copy's alignment score
  and the share of its own words that are sung may each drop by 0.05, or by two thirds of what it
  gains if that's more. So fuller lyrics beat ones missing whole verses, and extra words nobody
  sings don't win.
- **Another song's lyrics are rejected.** When at most 15% is on time, no copy is better, and the
  text shares about none of the transcript's three-word phrases and few of its longer words, the
  lyrics belong to another song. So do mostly Japanese, Chinese or Korean lyrics on a song sung in
  another language. The check then does what **Wrong words** does: it files a report (from "Lyrics
  check", which an admin can undo) and queues the song to have its lyrics looked for again. Only
  words are compared, so lyrics that are just out of sync aren't rejected. A short or unsure
  transcript rejects nothing.
- **Every word gets a time.** The aligner sometimes leaves out a line it can't place. Its words go
  between their neighbours, so the copy isn't lost over one line.
- **Written line times are preferred.** Between copies that do about as well, one as found beats a
  moved one, and that beats times worked out from the recording.
- **A copy dropped for its length is tried too.** The length is a guess at whether it's the same
  recording; here it's measured.
- **Nothing is lost.** The replaced lyrics stay an option with the timing they had. A moved or
  re-timed copy is an option of its own, labelled "Timed from the recording".
- **Left alone:** lyrics people picked, AI transcripts, lyrics from a web page (checked when they were
  found), and a song on stage (the next run takes it).
- **Stored** as `songs.lyrics_heard` (JSON: the transcript, what was decided and the numbers), with
  `lyrics_heard_version` and `lyrics_heard_lrc_md5`. `missing` checks songs never checked or whose
  lyrics changed since; `all` checks every song. Neither transcribes the same vocals file twice. After a
  version change, a song whose copies still don't pass isn't searched for again.

### Redo AI lyrics

Transcribes a song with AI lyrics again
([lyrics_redo_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lyrics_redo_tasks.py)). The admin Live page has a
button per song and **Redo all**.

```mermaid
flowchart TB
    One["One song<br/><i>lyrics queue, ahead of background work</i>"] --> T
    All["Redo all: batch_redo_ai_lyrics<br/><i>one song at a time on lyrics_backfill</i>"] --> Wait{"new song processing, or<br/>a singer waiting for lyrics?"}
    Wait -->|yes| Wait
    Wait -->|no| T["transcribe the vocals"]
    T -->|failed| Keep["old lyrics stay"]
    T --> Fix["put people's line fixes<br/>on the new lines"]
    Fix --> Check{"checked while saving:<br/>loaded on a stage, hand-picked,<br/>or no longer AI lyrics?"}
    Check -->|yes| Copy["saved as another copy"]
    Check -->|no| Replace["goes on the song<br/><i>still AI lyrics, old ones stay a copy</i>"]
```

- **On a stage** means loaded in a running session, playing or paused, however long.
- **A line fix** goes on lines that read the same within 3 s of where it was. If the new
  transcript has none, it replaces whatever was heard at that time.
- **Words reported as wrong** aren't stored again.
- **Older transcripts are only for switching back to** ("Written by AI (older)"): while a
  transcript is on screen, aligning the song doesn't try the others.
- **Redo all** (kind `redo_ai_lyrics`): `missing` takes songs whose transcript on screen isn't from
  the current GPU model, without hand-picked ones; `all` takes every song with AI lyrics that
  isn't hand-picked.

### Long lyric lines job

Lyrics stored before line cutting existed, or aligned on a path that skips it, can still have
a line too long for the screen. The **Long lyric lines** job (`batch_split_long_lyric_lines`,
per-song work `split_stored_long_lines` in [lyrics_line_tasks.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/jobs/lyrics_line_tasks.py))
applies the same cut to songs with synced lyrics and word timing:

- **What counts as too long depends on who wrote the lines.** A transcript (word payload
  `lyrics_source` `asr:*`) is cut past 12 words, as a new one would be; any other LRC past 20.
  A transcript re-timed later reads `db:synced` and is held to 20, so its 13–20-word lines stay.
- **Text work only.** It reads the stored word timing, cuts the LRC, renumbers the words'
  `line_index` and, when the plain lyrics are the synced lines' text (as ASR stores them),
  rebuilds them. The words, their times and the lyrics' words key don't change, so reports and
  line fixes still find their song and line, and a current offset sweep's `lrc_offset_lrc_md5`
  moves to the new text instead of going stale.
- **A line whose stored words aren't its text stays whole**, and the song stays counted as
  missing. Selection counts words in Python over every timed song (`_long_lyric_line_ids` in
  [batch_jobs.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/batch_jobs.py)). It has only a `missing` mode.

## Frontend: from columns to pixels

### The render path

```mermaid
flowchart TB
    KP["KaraokePlayer<br/><i>features/player</i>"] --> TLD["ThrottledLyricsDisplay<br/><i>re-renders at 10 Hz buckets</i>"]
    TLD --> LD["LyricsDisplay"]
    Hook["useKaraokePlayer<br/>lyrics = synced ‖ plain<br/>isSync = !!synced"] -.-> KP

    LD --> Q1{"isSync?"}
    Q1 -->|no| Plain["Static div of plain text<br/><i>or empty state: Search · Paste · Transcribe</i>"]
    Q1 -->|yes| Parse["parseLrcData(synced)"]
    LD --> UA["useLyricsAlignment(songId)<br/><i>GET …/alignment, polls while null</i>"]
    Parse --> Attach["attachWordTimestamps(lines, words)"]
    UA --> Attach
    Attach --> KR["KaraokeLyricsRenderer"]
    KR --> ALT["activeLineTiming.ts<br/><i>getActiveLineIndex</i>"]
    KR --> PerLine{"per line:<br/>getLineRenderMode"}
    PerLine -->|words| Words["word spans, highlighted up to<br/>the current word"]
    PerLine -->|sweep| Sweep["one sweep across the line,<br/>first word's start → last word's end"]
    PerLine -->|content| Line["whole line, highlighted while active"]
    KR --> Instr["InstrumentalSeparator<br/><i>progress bar from instrumental_intervals</i>"]
```

- **Which layer is shown** is decided in [useKaraokePlayer.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/player/hooks/useKaraokePlayer.ts):
  synced wins if present, otherwise plain. Word timings are only fetched in the synced branch.
- **Plain** is rendered by [LyricsDisplay.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/lyrics/components/LyricsDisplay.tsx)
  directly. It never reaches `KaraokeLyricsRenderer`.
- **Synced vs word-synced is decided per line**, not per song
  (`getLineRenderMode` in [activeLineTiming.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/lyrics/components/activeLineTiming.ts)).
  A partly aligned song highlights words where it has them and whole lines elsewhere.
- **Crammed lines sweep.** When alignment can't hear a line it still places the words: one
  stretches over most of the line and the rest are packed a frame apart at its end, with scores
  near zero. Highlighted word by word, the line would freeze and then flash through the rest.
  `isWordTimingCrammed` spots that (packed *and* unheard, since fast rap is packed but scores
  well), and those lines get a sweep across the whole line instead. *Which line is active* still switches per song (`anyLineHasWordTiming`). If any
  line has words, active-line timing comes from word start/end times, with LRC timestamps used
  only for the lines that lack words.
- The **lyrics offset** (ms, per session, from the performance controls) is added to the playback
  time inside the renderer. **Save** on the offset row bakes it into the LRC with
  `applyOffsetToLrc` and saves through the songs PATCH. That counts as hand-picking, so it clears
  the word timings and queues a re-alignment. Offset and size state belong to
  [player-stage.md](player-stage.md).
- **The wheel's lyrics badge** ([wheelModel.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/stage/wheel/wheelModel.ts)
  `lyricsKind`) is a fourth, independent "which layer does this song have" check.

### Two line-index namespaces

`word.line_index` and the frontend's `LrcLine.sourceLineIndex` look like the same thing, but they
aren't:

| | Counts | Example: LRC starting with an `[ar:Artist]` header line |
|---|---|---|
| Backend `line_index` | Position among lines that **matched** the timestamp regex, blanks included (`_content_line_indices` in lyrics_alignment.py) | First lyric line = 0 |
| Frontend `sourceLineIndex` | Position among **all raw lines** of the text, including ones the regex skipped ([lrcParser.ts](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/utils/lrcParser.ts)) | First lyric line = 1 |

The two parsers also disagree in smaller ways. The backend accepts `[mm:ss]` without a fraction
and the frontend doesn't. The frontend sorts lines by timestamp and the backend doesn't. They
agree for typical LRCLIB text (no header lines, no bare `[mm:ss]`), which is why this rarely
shows. `attachWordTimestamps` does not trust `line_index` on its own. It cross-checks each word
group against "the last line whose timestamp is ≤ the group's start", with 0.8s of tolerance, and
falls back to timestamp matching when they disagree. A group's start is its second word's, since
alignment often stretches a line's first word back over the gap before it. `getInstrumentalTargetLineIndex` in the
renderer has the same distrust built in. Its comment says so outright: *"backend line indexes use
a different namespace"*.

That timestamp fallback is also the cause of the open
[tech-debt #21](../tech-debt.md#_21-repeated-lyric-lines-break-word-alignment-matching): when
several LRC lines share one timestamp, the fallback can't tell them apart and words pile onto one
line.

### Where lyrics get edited

All of these write through `useUpdateSong` → `PATCH /api/songs/{id}`:

| UI | File | Can do |
|---|---|---|
| Player empty state | `LyricsDisplay.tsx` | Search, paste, "Transcribe Lyrics" (which just calls `/align`) |
| Performance controls | [LyricsControlsCard.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/performance/controls/LyricsControlsCard.tsx) | Search & replace, paste, offset save, report |
| Song dialog → Lyrics tab | [song-details/tabs/LyricsTab.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/songs/components/song-details/tabs/LyricsTab.tsx) | Edit plain, edit synced, search for each, clear word timings, view the raw word JSON |
| Admin review pages | `LyricsFixButtons` in SongActions.tsx | Search, paste |

One edit doesn't go through that PATCH: **Fix this line** on the stage, which fixes a few lines in
a row through its own endpoint (see [Line fixes](#line-fixes-a-host-fixes-lines-on-the-stage)).

The shared dialogs are [LyricsFetchDialog.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/lyrics/components/LyricsFetchDialog.tsx)
(defaults to the syncedlyrics provider and falls back to LRCLIB when it finds nothing; results
sorted synced-first, then by closeness to the song's duration, via `LyricsResults` → `LyricsCard`)
and [PasteLyricsDialog.tsx](https://github.com/spencerfrost/open-karaoke-studio/blob/master/frontend/src/features/lyrics/components/PasteLyricsDialog.tsx).

## Known debt

The three layers are bolted together, and this section shows the mess as it is.

### Bug: pasting plain lyrics doesn't clear synced lyrics

`LyricsControlsCard`, `LyricsFixButtons` and `LyricsDisplay` all paste with
`{ plainLyrics: pasted, syncedLyrics: undefined }` and a comment saying this clears the synced
lyrics. It doesn't. `JSON.stringify` drops `undefined` keys, and the PATCH handler uses
`model_dump(exclude_unset=True)`, so `synced_lyrics` is never touched. On a song that already has
synced lyrics, the pasted text is saved and the old synced text keeps showing, because synced wins
the display. The re-alignment queued by the save then aligns the old synced text (`db:synced` is
the first candidate), and the hand-picked flag now protects it. The same happens when **Search &
replace** picks a plain-only result. `LyricsDisplay` only offers paste when the song has no lyrics
at all, so it is unaffected. The other two are affected. Found by reading the code. It has not
been reproduced in the app.

### Timing from the recording packs lines together where no line was heard

Lyrics timed from the recording (`plan_retiming` → `align_line_chunks`) are cut into chunks at
the lines the transcript clearly heard. Where the transcript gives no anchor line for a long
stretch, typically repeated "whoa oh" choruses or a long instrumental, one chunk spans it and
forced alignment packs its lines into a fraction of the time they're sung, too early. The
retime from ASR in the alignment waterfall (`_retime_from_asr`), web lyrics and the lyrics
check's "Timed from the recording" copies all go through this path.

The [JamendoLyrics benchmark](https://github.com/spencerfrost/open-karaoke-studio/tree/master/backend/scripts/experiments/jamendo_benchmark)
measures it against hand-marked word times: 80% of words start within 0.3 s, but the average
error is 0.84 s, driven by a few songs where this happens. In Ridgway "Fire Inside", 17 lines
sung from 159 s to 255 s were aligned between 159 s and 180 s. Given the right line starts,
the same aligner gets 91% of words within 0.3 s, so the gap is in finding the lines, not in
placing the words.

### Duplication between the layers

| What | Copies | Where |
|---|---|---|
| LRC line parser | 2, with different index schemes | `lyrics_analysis.parse_lrc_lines`, `lrcParser.parseLrc` ([above](#two-line-index-namespaces)) |
| LRC timestamp regex | 2 backend + 5 frontend, with different strictness | `lyrics_analysis`, `lyrics_offset`; `lrcParser`, `lrcUtils` ×2, `LyricsPreview`, `LyricsCard`, `upload/LyricsTab` |
| LRC timestamp formatter | 4 | `lyrics_retiming._format_timestamp`, `lyrics_offset._seconds_to_lrc_ts`, `lyrics_line_split.format_lrc_timestamp`, inline in `lyrics_analysis._build_modified_lrc` |
| "Strip timestamps for a preview" | 4 | `LyricsPreview`, `LyricsCard`, `upload/LyricsTab`, the reports page (via `parseLrc`) |
| "Does this song have word timing / which layer" | 4 | `activeLineTiming` (per line and per song), `wheelModel.lyricsKind`, `lyrics_repair._word_timing_reasons` |
| Clear-W-on-save + hand-pick rule | 2 live paths + 4 that only clear W | [Who writes what](#who-writes-what) |
| Lyrics search result shape | 4 types | backend `LyricsResult` (pydantic, `extra="allow"`), syncedlyrics' ad-hoc dict, `LyricsOption` (useLyrics.ts), `LyricsResult` (LyricsFetchDialog.tsx) |
| Pass-through wrappers | 3 levels | `lyrics_tasks._build_alignment_attempts` → `lyrics_support.build_alignment_attempts_for_song` → `lyrics_selection.build_alignment_attempts`; `run_alignment_attempt` is a one-line wrapper too |
| Library alignment counts | 2 | `GET /api/lyrics/batch/align` and `batch_jobs.alignment_summary`, which compute the same numbers. Only the latter has a UI |
| ASR provider/model resolution | 2 | Copied between `_persist_asr_fallback` and `_run_asr_fallback` |

### Two offset estimators

[lyrics_offset.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_offset.py) has two estimators with
**opposite sign conventions**, documented at the top of the file. The automatic pipeline uses the
WhisperX shift sweep. The RMS-onset estimator
(`analyze_global_offset`) backs only the manual `…/analyze/offset` endpoints, which no UI calls.
It is kept, but nothing exercises it.

### Endpoints with no caller

The frontend uses `search`, `search-synced`, `languages`, `…/alignment`, `…/align` and the
reports endpoints. These have no frontend caller: `GET|POST /lyrics/songs/{id}`,
`DELETE /lyrics/songs/{id}/{type}`, `…/analyze`, `…/analyze/apply`, `…/analyze/offset`,
`…/analyze/offset/apply`, `…/align-db` and `GET /lyrics/batch/align`. They work and are
documented in [Lyrics API](../api/lyrics.md). Several of them skip the hand-picked rule.

### Smaller things

- **`useLyricsAlignment` polls songs that will never align.** While the alignment is null it
  refetches every 5s for 2 minutes, then every 15s up to 10 minutes. A plain-only or
  `no_alignment_model` song polls the whole 10 minutes on every mount.
- **"Transcribe Lyrics" doesn't force a transcript.** The button in `LyricsDisplay` calls the
  general `/align`. ASR only transcribes when no candidate exists, so on a song where
  LRCLIB finds lyrics, the button fetches them instead.
- **Repeated lines** ([tech-debt #21](../tech-debt.md#_21-repeated-lyric-lines-break-word-alignment-matching)):
  still open. Duplicate-timestamp LRC lines confuse the frontend's line matching, and forced
  alignment can anchor a repeated line to its twin.

### Dead code

| What | Where | Notes |
|---|---|---|
| `LyricsServiceInterface` Protocol | [services/interfaces/lyrics_service.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/interfaces/lyrics_service.py) | Describes a `get_lyrics(song_id)` file-based design nothing implements. Only re-exported from `interfaces/__init__.py` |
| `upload/LyricsTab.tsx` | `features/songs/components/upload/` | No importers. Also listed in [song-library.md](song-library.md#dead-code) |

## Diagnostics

Every step of a lyrics run emits a structured event through `log_lyrics_event`
([lyrics_timing.py](https://github.com/spencerfrost/open-karaoke-studio/blob/master/backend/app/services/lyrics_timing.py)) into `logs/lyrics_timing.jsonl`:
attempts built, each candidate's score, sweep results, re-time match ratios, report outcomes.
When a song's lyrics look wrong, grep that file for the song id first. A full GPU shows there as
`lyrics_gpu_full`, and each run records how full the card got as a `gpu_memory_peak` event (see
[ingestion](./ingestion-pipeline.md)).

Model choices are constants at the top of `lyrics_transcription.py`: WhisperX with faster-whisper
`large-v3-turbo` and `small` (`small` alone without a GPU), or `qwen3` with the Qwen3 ASR and forced-aligner models. The device is picked
automatically (CUDA when available). The benchmark and experiment scripts pass `provider`,
`model_name` and `device` to try others. Hugging Face models cache in the standard
`~/.cache/huggingface` (the `hf_cache` volume in the prod worker container).

Tests: backend `tests/` has about 20 lyrics test files (`test_lyrics_*`, `test_batch_align_lyrics`,
`test_syncedlyrics_service`). Frontend has `lrcParser.test.ts`, `activeLineTiming.test.ts` and
`KaraokeLyricsRenderer.test.ts`.

## Cross-references

- **Where `prefetch_song_lyrics` and `align_song_lyrics` are dispatched from during ingestion,
  and the `lyrics` queue's worker** — [ingestion-pipeline.md](ingestion-pipeline.md).
- **The song row, the song dialog's other tabs, `LyricsPreview` on the song card** —
  [song-library.md](song-library.md).
- **`/ws/jobs`, which tells the frontend a lyrics job finished** — [sessions-realtime.md](sessions-realtime.md).
- **`KaraokePlayer`, the stage, lyrics size and offset as session state, the performance
  controls sheet** — [player-stage.md](player-stage.md).
- **The thinking behind section breaks and offset detection** —
  [Lyrics Analysis](../lyrics-analysis-system.md).
