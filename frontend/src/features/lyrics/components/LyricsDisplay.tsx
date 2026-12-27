/**
 * LyricsDisplay - Pure component for rendering synced/unsynced lyrics
 * Handles scrolling, highlighting, and different sizes
 * Optimized for performance with smooth scrolling and proper accessibility
 */

import React, { memo, useState, useMemo } from "react";
import { Button } from "@/components/ui/button";
import { Search, FileText, Mic2, Loader2 } from "lucide-react";
import LyricsFetchDialog from "./LyricsFetchDialog";
import PasteLyricsDialog from "./PasteLyricsDialog";
import { useSongs } from "@/hooks/api/useSongs";
import { toast } from "sonner";
import type { LyricsResult } from "./LyricsFetchDialog";
import type { Song } from "@/types/Song";
import KaraokeLyricsRenderer from "./KaraokeLyricsRenderer";
import { useTranscribeLyrics } from "../hooks/useTranscribeLyrics";
import { parseLrcData, attachWordTimestamps } from "@/utils/lrcParser";
import { useLyricsAlignment } from "@/hooks/api/useLyricsAlignment";

interface InstrumentalStyleConfig {
  showProgressBar?: boolean;
  showLeadInHighlight?: boolean;
}

interface LyricsDisplayProps {
  lyrics: string;
  isSync: boolean;
  currentTime: number; // in seconds
  isPlaying: boolean;
  lyricsSize: "small" | "medium" | "large";
  lyricsOffset: number; // in milliseconds
  className?: string;
  "aria-label"?: string;
  // Optional song data for lyrics search
  songId?: string;
  songTitle?: string;
  songArtist?: string;
  songAlbum?: string | null;
  songDuration?: number | null; // in seconds
  // Optional seek callback for clicking on lyrics
  onSeek?: (timeSeconds: number) => void;
  // Optional instrumental-interval style configuration
  instrumentalStyle?: InstrumentalStyleConfig;
}

const LyricsDisplay: React.FC<LyricsDisplayProps> = memo(
  ({
    lyrics,
    isSync,
    currentTime,
    isPlaying,
    lyricsSize,
    lyricsOffset,
    className = "",
    "aria-label": ariaLabel = "Song lyrics",
    songId,
    songTitle,
    songArtist,
    songAlbum,
    songDuration,
    onSeek,
    instrumentalStyle,
  }) => {
    const [isLyricsDialogOpen, setIsLyricsDialogOpen] = useState(false);
    const [isPasteLyricsDialogOpen, setIsPasteLyricsDialogOpen] =
      useState(false);
    const { useUpdateSong } = useSongs();
    const updateSongMutation = useUpdateSong();

    const {
      transcribe,
      isWorking: isTranscribing,
      run: lyricsRun,
    } = useTranscribeLyrics(songId);

    const handleLyricsSearch = () => {
      if (!songId || !songTitle || !songArtist) {
        toast.error("Missing song information for lyrics search");
        return;
      }
      setIsLyricsDialogOpen(true);
    };

    const handleLyricsSelected = (lyricsResult: LyricsResult) => {
      if (!songId) {
        toast.error("Cannot update song: missing song ID");
        return;
      }

      updateSongMutation.mutate(
        {
          id: songId,
          plainLyrics: lyricsResult.plainLyrics,
          syncedLyrics: lyricsResult.syncedLyrics,
        },
        {
          onSuccess: () => {
            setIsLyricsDialogOpen(false);
          },
          onError: (error) => {
            toast.error(`Failed to update lyrics: ${error.message}`);
          },
        },
      );
    };

    const handlePasteLyrics = () => {
      if (!songId) {
        toast.error("Missing song information");
        return;
      }
      setIsPasteLyricsDialogOpen(true);
    };

    const handlePasteLyricsConfirmed = (pastedLyrics: string) => {
      if (!songId) {
        toast.error("Cannot update song: missing song ID");
        return;
      }

      updateSongMutation.mutate(
        {
          id: songId,
          plainLyrics: pastedLyrics,
          syncedLyrics: undefined, // Clear synced lyrics when pasting plain lyrics
        },
        {
          onSuccess: () => {
            setIsPasteLyricsDialogOpen(false);
          },
          onError: (error) => {
            toast.error(`Failed to save lyrics: ${error.message}`);
          },
        },
      );
    };

    // Matches the synced renderer's 10-foot scale
    const lyricsSizeClass =
      lyricsSize === "small"
        ? "text-2xl"
        : lyricsSize === "large"
          ? "text-5xl"
          : "text-4xl";

    // Stable song object for LyricsFetchDialog — prevents re-triggering the
    // dialog's search useEffect on every currentTime re-render (every 100ms)
    const songForDialog = useMemo(
      () =>
        songId && songTitle && songArtist
          ? ({
              id: songId,
              title: songTitle,
              artist: songArtist,
              album: songAlbum || "",
              duration: songDuration,
            } as Song)
          : null,
      [songId, songTitle, songArtist, songAlbum, songDuration],
    );

    // Parse lyrics data for synced display
    const parsedLrcData = useMemo(() => {
      if (!isSync || !lyrics) return null;
      return parseLrcData(lyrics);
    }, [isSync, lyrics]);

    const { words: alignmentWords, instrumentalIntervals } = useLyricsAlignment(
      isSync ? songId : undefined,
    );

    const parsedLrcDataWithWords = useMemo(() => {
      if (!parsedLrcData) return null;
      if (!alignmentWords || alignmentWords.length === 0) {
        return {
          ...parsedLrcData,
          ...(instrumentalIntervals ? { instrumentalIntervals } : {}),
        };
      }
      return {
        ...parsedLrcData,
        lines: attachWordTimestamps(parsedLrcData.lines, alignmentWords),
        ...(instrumentalIntervals ? { instrumentalIntervals } : {}),
      };
    }, [parsedLrcData, alignmentWords, instrumentalIntervals]);

    if (isSync) {
      if (!lyrics || !parsedLrcDataWithWords) {
        return (
          <div
            className={`flex items-center justify-center h-full w-full ${className}`}
            role="region"
            aria-label={ariaLabel}
          >
            <div className="flex flex-col items-center gap-4">
              <div className="text-foreground-faint text-lg">
                No synced lyrics available
              </div>
              {songId && (
                <Button
                  onClick={transcribe}
                  variant="outline"
                  size="sm"
                  disabled={isTranscribing}
                >
                  {isTranscribing ? (
                    <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                  ) : (
                    <Mic2 className="w-4 h-4 mr-2" />
                  )}
                  Transcribe Lyrics
                </Button>
              )}
              {lyricsRun?.message && (
                <p
                  className={`mt-4 max-w-md text-base ${lyricsRun.phase === "failed" ? "text-destructive" : "text-foreground-dim"}`}
                  role={lyricsRun.phase === "failed" ? "alert" : "status"}
                >
                  {lyricsRun.message}
                </p>
              )}
            </div>
          </div>
        );
      }

      return (
        // Faded with a mask rather than a painted scrim: a gradient overlay
        // has to guess the backdrop, and its edges show wherever it guesses wrong.
        <div className={`flex h-full w-full flex-col ${className}`}>
          <div className="relative min-h-0 w-full flex-1 mask-image-fade-y">
            <KaraokeLyricsRenderer
              parsedData={parsedLrcDataWithWords}
              currentTime={currentTime}
              isPlaying={isPlaying}
              songId={songId}
              lyricsSize={lyricsSize}
              lyricsOffset={lyricsOffset}
              instrumentalStyle={instrumentalStyle}
              onSeek={onSeek}
            />
          </div>
          {alignmentWords?.some((word) => word.guess) && (
            <p className="shrink-0 pt-1 text-center text-sm leading-tight text-foreground-faint">
              Lines in <em>italics</em> are AI&apos;s best guess.
            </p>
          )}
        </div>
      );
    }

    return (
      <div
        className={`w-full h-full overflow-y-auto scrollbar-hide ${className}`}
        role="region"
        aria-label={ariaLabel}
      >
        {lyrics ? (
          <div
            className={`font-semibold text-foreground whitespace-pre-line text-center ${lyricsSizeClass}`}
            role="document"
          >
            {lyrics}
          </div>
        ) : (
          <div
            className="flex flex-col items-center justify-center h-full text-center p-8"
            role="status"
          >
            <div className="text-foreground-dim text-lg mb-2">
              🎵 No lyrics available
            </div>
            <div className="text-foreground-faint text-sm mb-4">
              Enjoy the music and sing along if you know the words!
            </div>
            {(songForDialog || songId) && (
              <div className="flex gap-2">
                {songForDialog && (
                  <Button
                    onClick={handleLyricsSearch}
                    variant="outline"
                    size="sm"
                    className="mt-2"
                  >
                    <Search className="w-4 h-4 mr-2" />
                    Search for Lyrics
                  </Button>
                )}
                {songForDialog && (
                  <Button
                    onClick={handlePasteLyrics}
                    variant="outline"
                    size="sm"
                    className="mt-2"
                  >
                    <FileText className="w-4 h-4 mr-2" />
                    Paste Lyrics
                  </Button>
                )}
                {songId && (
                  <Button
                    onClick={transcribe}
                    variant="outline"
                    size="sm"
                    className="mt-2"
                    disabled={isTranscribing}
                  >
                    {isTranscribing ? (
                      <Loader2 className="w-4 h-4 mr-2 animate-spin" />
                    ) : (
                      <Mic2 className="w-4 h-4 mr-2" />
                    )}
                    Transcribe Lyrics
                  </Button>
                )}
              </div>
            )}
            {lyricsRun?.message && (
              <p
                className={`mt-4 max-w-md text-base ${lyricsRun.phase === "failed" ? "text-destructive" : "text-foreground-dim"}`}
                role={lyricsRun.phase === "failed" ? "alert" : "status"}
              >
                {lyricsRun.message}
              </p>
            )}
          </div>
        )}

        {/* Lyrics Search Dialog */}
        {songForDialog && (
          <>
            <LyricsFetchDialog
              isOpen={isLyricsDialogOpen}
              onClose={() => setIsLyricsDialogOpen(false)}
              song={songForDialog}
              onLyricsSelected={handleLyricsSelected}
            />
            <PasteLyricsDialog
              isOpen={isPasteLyricsDialogOpen}
              onClose={() => setIsPasteLyricsDialogOpen(false)}
              onLyricsConfirmed={handlePasteLyricsConfirmed}
            />
          </>
        )}
      </div>
    );
  },
);

LyricsDisplay.displayName = "LyricsDisplay";

export default LyricsDisplay;
