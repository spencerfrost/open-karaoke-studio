import type { JobKind } from "./hooks/useBatchJobs";

/* What each batch job is called and counts, for the jobs page and overview. */

export interface JobInfo {
  name: string;
  description: string;
  /** What the job counts: songs, or artists. */
  unit: [singular: string, plural: string];
}

export const JOB_INFO: Record<JobKind, JobInfo> = {
  loudness: {
    name: "Loudness",
    description:
      "Measures how loud each song plays, so the volume evens out between songs. A second or two per song.",
    unit: ["song", "songs"],
  },
  singing_map: {
    name: "Singing map",
    description:
      "Finds when the lead and the backing vocals are singing, from the separated stems. Compare breaks uses it. A second or two per song.",
    unit: ["song", "songs"],
  },
  vocal_range: {
    name: "Vocal range",
    description:
      "Finds the lowest and highest note the lead singer holds while a lyric line is on screen, or marks the song rapped. Needs the singing map first. About a minute per song.",
    unit: ["song", "songs"],
  },
  duration: {
    name: "Song length",
    description: "Reads each song's length from its audio file.",
    unit: ["song", "songs"],
  },
  song_albums: {
    name: "Album covers",
    description:
      "Finds each song's album and cover on YouTube Music from the exact video it was downloaded from, or on Deezer when that fails.",
    unit: ["song", "songs"],
  },
  album_art_videos: {
    name: "Album-art videos",
    description:
      "Marks the songs whose YouTube video is just the album cover over the audio, so the stage shows that picture once. Reads what was saved at download; asks YouTube only for songs without it.",
    unit: ["song", "songs"],
  },
  fingerprint: {
    name: "AcoustID fingerprints",
    description:
      "Identifies each song from its audio and links it to MusicBrainz. A song AcoustID names differently goes to the AcoustID page for review; nothing is renamed automatically.",
    unit: ["song", "songs"],
  },
  artist_images: {
    name: "Artist photos",
    description: "Fetches a photo of each artist from Discogs.",
    unit: ["artist", "artists"],
  },
  artist_credits: {
    name: "Artist credits",
    description:
      "Credits every song from its MusicBrainz recording (or re-reads the artist line of older songs without one), merges duplicate artists and fixes their names. Preview changes nothing and writes a report; Apply makes the changes. Take a database backup before applying.",
    unit: ["song", "songs"],
  },
  lrc_offset: {
    name: "LRC offset sweep",
    description:
      "Checks whether each song's whole LRC is early or late, by up to 12 seconds, on the GPU (about half a minute per song). It changes nothing: shifts it finds are listed on Compare word timing to listen to, and Apply shifts them.",
    unit: ["song", "songs"],
  },
  long_lyric_lines: {
    name: "Long lyric lines",
    description:
      "Cuts lyric lines too long to be one line into lines a singer can read, where the singer pauses. A transcript's lines are cut past 12 words; an LRC from a lyrics site only past 20, since rap verses run long on purpose. Uses the word timing already stored, so it's quick and needs no GPU.",
    unit: ["song", "songs"],
  },
  audio_source: {
    name: "Re-download low-quality audio",
    description:
      "Downloads YouTube songs again whose audio came from a 360p video (about 96 kbps, nothing above 16 kHz) and separates them again, about a minute each on the GPU. Songs people add go first. A song waiting in a queue is left for a later run, and lyrics and their timing are kept. Songs already downloaded as audio only are just marked, without downloading.",
    unit: ["song", "songs"],
  },
  lyrics_alignment: {
    name: "Lyrics alignment",
    description:
      "Times lyrics word by word to the singing. Each song is queued as its own job, and the coverage fills in as they finish.",
    unit: ["song", "songs"],
  },
};

export function countOf(
  n: number,
  [singular, plural]: JobInfo["unit"],
): string {
  return `${n.toLocaleString()} ${n === 1 ? singular : plural}`;
}
