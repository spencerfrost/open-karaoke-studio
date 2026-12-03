/**
 * HistoryScreen - who sang what, for a host.
 *
 * Loads every finished performance once and groups it three ways: by singer
 * (their most-sung songs), by song (how often and by whom) and as the plain
 * list. The filters above the tabs apply to all three.
 */

import React, { useMemo, useState } from "react";
import { Search } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import LoadingSpinner from "@/components/ui/LoadingSpinner";
import { useAllPerformances } from "@/hooks/api/usePerformanceHistory";
import { createLogger } from "@/lib/logger";
import {
  DEFAULT_FILTERS,
  UNKNOWN_SINGER_KEY,
  filterPerformances,
  singerOptions,
  type HistoryFilters,
  type Period,
} from "../historyStats";
import SingersView from "./SingersView";
import SongsView from "./SongsView";
import PerformancesView from "./PerformancesView";

const logger = createLogger("component:HistoryScreen");

const PERIODS: { value: Period; label: string }[] = [
  { value: "all", label: "All time" },
  { value: "30", label: "Last 30 days" },
  { value: "90", label: "Last 90 days" },
  { value: "365", label: "Last year" },
];

const TAB_CLASS =
  "text-lg font-semibold text-foreground-dim hover:text-foreground data-[state=active]:text-foreground";

const HistoryScreen: React.FC = () => {
  const { data, isLoading, error } = useAllPerformances();
  const [filters, setFilters] = useState<HistoryFilters>(DEFAULT_FILTERS);
  const all = useMemo(() => data?.items ?? [], [data]);

  const update = (change: Partial<HistoryFilters>) =>
    setFilters((current) => ({ ...current, ...change }));

  const singers = useMemo(
    () =>
      singerOptions(all).filter(
        (s) => !filters.hideUnknown || s.key !== UNKNOWN_SINGER_KEY,
      ),
    [all, filters.hideUnknown],
  );
  const hasUnknown = useMemo(
    () => singerOptions(all).some((s) => s.key === UNKNOWN_SINGER_KEY),
    [all],
  );
  const items = useMemo(() => filterPerformances(all, filters), [all, filters]);

  if (isLoading) {
    return (
      <div className="flex justify-center py-12">
        <LoadingSpinner size={24} />
      </div>
    );
  }

  if (error) {
    logger.error("Couldn't load performance history", error);
    return (
      <p className="py-12 text-center text-destructive">
        Couldn&apos;t load the history: {error.message}
      </p>
    );
  }

  if (all.length === 0) {
    return (
      <p className="py-12 text-center text-foreground-faint">
        No performances yet. Songs show up here once they&apos;re 90% sung.
      </p>
    );
  }

  return (
    <div className="space-y-4">
      {/* Filters: apply to every tab. */}
      <div className="flex flex-wrap items-center gap-3">
        <div className="relative w-full sm:w-72">
          <Search className="absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-foreground-faint" />
          <Input
            value={filters.search}
            onChange={(e) => update({ search: e.target.value })}
            placeholder="Song, artist or singer"
            className="pl-8"
            aria-label="Search the history"
          />
        </div>
        <Select
          value={filters.singer}
          onValueChange={(singer) => update({ singer })}
        >
          <SelectTrigger className="w-48" aria-label="Singer">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">Everyone</SelectItem>
            {singers.map((singer) => (
              <SelectItem key={singer.key} value={singer.key}>
                {singer.name} ({singer.times})
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Select
          value={filters.period}
          onValueChange={(period) => update({ period: period as Period })}
        >
          <SelectTrigger className="w-40" aria-label="When">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {PERIODS.map((period) => (
              <SelectItem key={period.value} value={period.value}>
                {period.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {hasUnknown && (
          <div className="flex items-center gap-2">
            <Switch
              id="history-hide-unknown"
              checked={filters.hideUnknown}
              onCheckedChange={(hideUnknown) =>
                update({
                  hideUnknown,
                  // Hiding them while they're the one singer picked would
                  // leave an empty page and a picker that can't show why.
                  singer:
                    hideUnknown && filters.singer === UNKNOWN_SINGER_KEY
                      ? "all"
                      : filters.singer,
                })
              }
            />
            <Label htmlFor="history-hide-unknown" className="cursor-pointer">
              Hide &ldquo;Unknown Singer&rdquo;
            </Label>
          </div>
        )}
        <span className="text-sm text-foreground-dim">
          {items.length} {items.length === 1 ? "performance" : "performances"}
        </span>
      </div>

      <Tabs defaultValue="singers">
        <TabsList className="mb-4" variant="line">
          <TabsTrigger className={TAB_CLASS} value="singers">
            By singer
          </TabsTrigger>
          <TabsTrigger className={TAB_CLASS} value="songs">
            By song
          </TabsTrigger>
          <TabsTrigger className={TAB_CLASS} value="performances">
            Every performance
          </TabsTrigger>
        </TabsList>
        <TabsContent value="singers">
          <SingersView items={items} oneSinger={filters.singer !== "all"} />
        </TabsContent>
        <TabsContent value="songs">
          <SongsView items={items} />
        </TabsContent>
        <TabsContent value="performances">
          <PerformancesView items={items} />
        </TabsContent>
      </Tabs>
    </div>
  );
};

export default HistoryScreen;
