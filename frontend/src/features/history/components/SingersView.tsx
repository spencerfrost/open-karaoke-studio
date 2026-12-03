/**
 * By singer: a card per singer with the songs they sing most, ranked.
 * Answers "what does Jess sing?" at a glance.
 */

import React, { useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { formatRelativeTime } from "@/utils/formatters";
import { groupBySinger, type SingerSummary } from "../historyStats";
import type { PerformanceHistoryItem } from "@/hooks/api/usePerformanceHistory";

const TOP_SONGS = 10;

type SingerSort = "times" | "recent" | "name";

const SORTS: { value: SingerSort; label: string }[] = [
  { value: "times", label: "Most songs sung" },
  { value: "recent", label: "Sang most recently" },
  { value: "name", label: "Name" },
];

function sortSingers(singers: SingerSummary[], sort: SingerSort) {
  return [...singers].sort((a, b) => {
    if (sort === "name") return a.name.localeCompare(b.name);
    if (sort === "recent") {
      return (
        new Date(b.lastSungAt).getTime() - new Date(a.lastSungAt).getTime()
      );
    }
    return b.times - a.times;
  });
}

const SingerCard: React.FC<{ singer: SingerSummary; expanded: boolean }> = ({
  singer,
  expanded: startExpanded,
}) => {
  const [expanded, setExpanded] = useState(startExpanded);
  const shown = expanded ? singer.songs : singer.songs.slice(0, TOP_SONGS);
  const most = singer.songs[0]?.times ?? 1;

  return (
    <Card className="gap-3">
      <CardHeader>
        <CardTitle className="text-lg">{singer.name}</CardTitle>
        <p className="text-sm text-foreground-dim">
          Sang {singer.times} {singer.times === 1 ? "time" : "times"}
          {" · "}
          {singer.songCount} different{" "}
          {singer.songCount === 1 ? "song" : "songs"}
          {" · "}
          last {formatRelativeTime(singer.lastSungAt)}
        </p>
      </CardHeader>
      <CardContent>
        {singer.songs.length === 0 ? (
          <p className="text-sm text-foreground-faint">
            Every song they sang has been deleted.
          </p>
        ) : (
          <ol className="space-y-1.5">
            {shown.map((song, index) => (
              <li
                key={song.songId}
                className="grid grid-cols-[1.5rem_1fr_auto] items-center gap-x-2 text-sm"
              >
                <span className="text-right text-foreground-faint tabular-nums">
                  {index + 1}
                </span>
                <div className="relative min-w-0 overflow-hidden rounded px-2 py-1">
                  {/* How often, against their most-sung song. */}
                  <div
                    className="absolute inset-y-0 left-0 bg-primary/15"
                    style={{ width: `${(song.times / most) * 100}%` }}
                    aria-hidden
                  />
                  <div className="relative truncate">
                    <span className="text-foreground">{song.title}</span>
                    <span className="text-foreground-dim">
                      {" "}
                      · {song.artist}
                    </span>
                  </div>
                </div>
                <span
                  className="text-right tabular-nums text-foreground"
                  title={`Last sung ${formatRelativeTime(song.lastSungAt)}`}
                >
                  ×{song.times}
                </span>
              </li>
            ))}
          </ol>
        )}
        {singer.songs.length > TOP_SONGS && (
          <Button
            variant="ghost"
            size="sm"
            className="mt-2 text-foreground-dim"
            onClick={() => setExpanded((e) => !e)}
          >
            {expanded ? "Show top 10" : `Show all ${singer.songs.length} songs`}
          </Button>
        )}
      </CardContent>
    </Card>
  );
};

interface SingersViewProps {
  items: PerformanceHistoryItem[];
  /** One singer picked in the filters: show their whole list. */
  oneSinger: boolean;
}

const SingersView: React.FC<SingersViewProps> = ({ items, oneSinger }) => {
  const [sort, setSort] = useState<SingerSort>("times");
  const singers = useMemo(
    () => sortSingers(groupBySinger(items), sort),
    [items, sort],
  );

  if (singers.length === 0) {
    return <p className="py-8 text-center text-foreground-faint">No one.</p>;
  }

  return (
    <div className="space-y-4">
      {!oneSinger && (
        <div className="flex items-center gap-2">
          <span className="text-sm text-foreground-dim">Sort singers by</span>
          <Select
            value={sort}
            onValueChange={(value) => setSort(value as SingerSort)}
          >
            <SelectTrigger className="w-48" aria-label="Sort singers by">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {SORTS.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}
      <div className="grid gap-4 lg:grid-cols-2 2xl:grid-cols-3">
        {singers.map((singer) => (
          <SingerCard key={singer.key} singer={singer} expanded={oneSinger} />
        ))}
      </div>
    </div>
  );
};

export default SingersView;
