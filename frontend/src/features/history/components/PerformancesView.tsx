/**
 * Every performance: one row per time a song was sung.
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
import { formatDate } from "@/utils/formatters";
import type { PerformanceHistoryItem } from "@/hooks/api/usePerformanceHistory";
import SortableHead, { type SortState } from "./SortableHead";
import { compareBy } from "../sort";

const PAGE = 100;

type Column = "performedAt" | "title" | "artist" | "singer";

function sortValue(item: PerformanceHistoryItem, column: Column) {
  switch (column) {
    case "performedAt":
      return new Date(item.performed_at).getTime();
    case "title":
      return item.song_title ?? "";
    case "artist":
      return item.artist ?? "";
    case "singer":
      return item.singer_name.trim();
  }
}

const timeFormat = new Intl.DateTimeFormat(undefined, {
  hour: "numeric",
  minute: "2-digit",
});

const PerformancesView: React.FC<{ items: PerformanceHistoryItem[] }> = ({
  items,
}) => {
  const [sort, setSort] = useState<SortState<Column>>({
    key: "performedAt",
    direction: "desc",
  });
  const [limit, setLimit] = useState(PAGE);

  const rows = useMemo(
    () =>
      [...items].sort((a, b) =>
        compareBy(
          sortValue(a, sort.key),
          sortValue(b, sort.key),
          sort.direction,
        ),
      ),
    [items, sort],
  );

  if (rows.length === 0) {
    return (
      <p className="py-8 text-center text-foreground-faint">Nothing sung.</p>
    );
  }

  return (
    <div className="space-y-3">
      <div className="rounded-lg border border-border/40">
        <Table>
          <TableHeader>
            <TableRow>
              <SortableHead
                column="performedAt"
                label="When"
                sort={sort}
                onSort={setSort}
                firstDirection="desc"
              />
              <SortableHead
                column="title"
                label="Song"
                sort={sort}
                onSort={setSort}
              />
              <SortableHead
                column="artist"
                label="Artist"
                sort={sort}
                onSort={setSort}
              />
              <SortableHead
                column="singer"
                label="Singer"
                sort={sort}
                onSort={setSort}
              />
              <TableHead className="text-foreground-dim">Session</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.slice(0, limit).map((item) => (
              <TableRow key={item.id}>
                <TableCell className="text-xs text-foreground-dim">
                  {formatDate(item.performed_at)}
                  <span className="text-foreground-faint">
                    {" "}
                    {timeFormat.format(new Date(item.performed_at))}
                  </span>
                </TableCell>
                <TableCell className="max-w-64 truncate font-medium">
                  {item.song_title ?? (
                    <span className="font-normal text-foreground-faint">
                      Deleted song
                    </span>
                  )}
                </TableCell>
                <TableCell className="max-w-48 truncate text-foreground-dim">
                  {item.artist ?? "—"}
                </TableCell>
                <TableCell>{item.singer_name}</TableCell>
                <TableCell className="font-mono text-xs text-foreground-dim">
                  {item.session_code ?? "—"}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {rows.length > limit && (
        <Button variant="ghost" onClick={() => setLimit((l) => l + PAGE)}>
          Show more ({rows.length - limit} left)
        </Button>
      )}
    </div>
  );
};

export default PerformancesView;
