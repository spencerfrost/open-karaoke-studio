import React from "react";
import { Badge } from "@/components/ui/badge";
import { CardContent } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import { formatTime } from "@/utils/formatters";
import { getSongDuration } from "@/utils/songUtils";
import { SongInfoProps } from "./SongCard.types";

export const SongInfo: React.FC<SongInfoProps> = ({
  song,
  showArtist = true,
}) => {
  return (
    <CardContent className="p-3 flex-1">
      <div className="flex justify-between items-start">
        <h3
          className="font-medium truncate whitespace-nowrap"
          title={song.title}
        >
          {song.title?.length > 50
            ? song.title.slice(0, 47) + "..."
            : song.title}
        </h3>
        <span className="text-xs opacity-60 whitespace-nowrap">
          {formatTime(getSongDuration(song))}
        </span>
      </div>
      {showArtist && (
        <p
          className="text-sm opacity-75 truncate whitespace-nowrap"
          title={song.artist}
        >
          {song.artist?.length > 50
            ? song.artist.slice(0, 47) + "..."
            : song.artist}
        </p>
      )}
      {song.showName && (
        <p
          className="text-xs opacity-60 italic truncate whitespace-nowrap"
          title={`from ${song.showName}`}
        >
          from {song.showName}
        </p>
      )}
      <div className="flex gap-2 justify-between items-center mt-1">
        <p
          className="text-xs text-card-detail truncate whitespace-nowrap"
          title={song.album}
        >
          {song.album && song.album.length > 50
            ? song.album.slice(0, 25) + "..."
            : song.album}
        </p>
        {song.lyricsFromTranscript && (
          <Badge
            variant="outline"
            className="ml-auto border-warning/40 text-warning"
            title="These lyrics were written by AI from the recording, so some words may be wrong."
          >
            Lyrics by AI
          </Badge>
        )}
        {(song.vocalRangeLow || song.vocalRangeHigh) && (
          <span
            className={cn(
              "text-xs opacity-60 whitespace-nowrap",
              !song.lyricsFromTranscript && "ml-auto",
            )}
          >
            {song.vocalRangeLow ?? "?"}–{song.vocalRangeHigh ?? "?"}
          </span>
        )}
      </div>
    </CardContent>
  );
};
