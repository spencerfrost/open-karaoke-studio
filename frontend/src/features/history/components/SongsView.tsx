/**
 * By song: every song sung, how often, and by whom. Sorts by any column.
 */

import React, { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatRelativeTime } from "@/utils/formatters";
import { groupBySong, type SongSummary } from "../historyStats";
import type { PerformanceHistoryItem } from "@/hooks/api/usePerformanceHistory";
import SortableHead, { type SortState } from "./SortableHead";
import { compareBy } from "../sort";

const PAGE = 100;

type SongColumn = "title" | "artist" | "times" | "singers" | "lastSungAt";

function sortValue(song: SongSummary, column: SongColumn): string | number {
  switch (column) {
    case "title":
      return song.title;
    case "artist":
      return song.artist;
    case "times":
      return song.times;
    case "singers":
      return song.singers.length;
    case "lastSungAt":
      return new Date(song.lastSungAt).getTime();
  }
}

const SongsView: React.FC<{ items: PerformanceHistoryItem[] }> = ({
  items,
}) => {
  const [sort, setSort] = useState<SortState<SongColumn>>({
    key: "times",
    direction: "desc",
  });
  const [limit, setLimit] = useState(PAGE);

  const songs = useMemo(
    () =>
      groupBySong(items).sort(
        (a, b) =>
          compareBy(
            sortValue(a, sort.key),
            sortValue(b, sort.key),
            sort.direction,
          ) || b.times - a.times,
      ),
    [items, sort],
  );

  if (songs.length === 0) {
    return <p className="py-8 text-center text-foreground-faint">No songs.</p>;
  }

  const head = (column: SongColumn, label: string, numeric = false) => (
    <SortableHead
      column={column}
      label={label}
      sort={sort}
      onSort={setSort}
      firstDirection={numeric ? "desc" : "asc"}
      className={numeric ? "text-right" : undefined}
    />
  );

  return (
    <div className="space-y-3">
      <div className="rounded-lg border border-border/40">
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="w-10 text-right text-foreground-dim">
                #
              </TableHead>
              {head("title", "Song")}
              {head("artist", "Artist")}
              {head("times", "Times sung", true)}
              {head("singers", "Who sang it")}
              {head("lastSungAt", "Last sung", true)}
            </TableRow>
          </TableHeader>
          <TableBody>
            {songs.slice(0, limit).map((song, index) => (
              <TableRow key={song.songId}>
                <TableCell className="text-right text-foreground-faint tabular-nums">
                  {index + 1}
                </TableCell>
                <TableCell className="max-w-64 truncate font-medium">
                  {song.title}
                </TableCell>
                <TableCell className="max-w-48 truncate text-foreground-dim">
                  {song.artist}
                </TableCell>
                <TableCell className="text-right tabular-nums">
                  {song.times}
                </TableCell>
                <TableCell className="whitespace-normal">
                  <div className="flex flex-wrap gap-1">
                    {song.singers.map((singer) => (
                      <span
                        key={singer.key}
                        className="rounded bg-surface-hover px-1.5 py-0.5 text-xs text-foreground"
                      >
                        {singer.name}
                        {singer.times > 1 && (
                          <span className="text-foreground-dim">
                            {" "}
                            ×{singer.times}
                          </span>
                        )}
                      </span>
                    ))}
                  </div>
                </TableCell>
                <TableCell className="text-right text-xs text-foreground-dim">
                  {formatRelativeTime(song.lastSungAt)}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {songs.length > limit && (
        <Button variant="ghost" onClick={() => setLimit((l) => l + PAGE)}>
          Show more ({songs.length - limit} left)
        </Button>
      )}
    </div>
  );
};

export default SongsView;
