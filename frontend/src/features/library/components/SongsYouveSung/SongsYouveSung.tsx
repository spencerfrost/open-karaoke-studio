import React, { useState } from "react";
import { Music } from "lucide-react";
import { useMyPerformer, useSingerHistory } from "@/hooks/api/useRoster";
import { useSongs } from "@/hooks/api/useSongs";
import { useSessionStore } from "@/stores/sessionStore";
import { PerformerSongDrawer } from "@/features/songs/components/song-card";
import LoadingSpinner from "@/components/ui/LoadingSpinner";
import { formatRelativeTime } from "@/utils/formatters";
import type { SungSong } from "@/types/SessionPerformer";
import type { Song } from "@/types/Song";

/**
 * "Songs you've sung" - every song this phone's singer has sung, on any night,
 * so a regular can remember what to pick. Tapping one opens the same drawer as
 * a library card, where "Add to Queue" puts it in again.
 */
const SongsYouveSung: React.FC = () => {
  const sessionId = useSessionStore((state) => state.sessionId);
  const me = useMyPerformer();
  const history = useSingerHistory(sessionId ?? undefined, me.performer?.id);
  const [openSong, setOpenSong] = useState<Song | null>(null);

  if (me.isLoading || history.isLoading) {
    return (
      <div className="flex justify-center py-12">
        <LoadingSpinner size={24} />
      </div>
    );
  }

  const data = history.data ?? [];
  if (data.length === 0) {
    return (
      <div className="text-center py-12 text-foreground-faint">
        Nothing yet. The songs you sing show up here, night after night.
      </div>
    );
  }

  return (
    <div className="mb-8 w-full">
      <ul className="flex flex-col divide-y divide-glass-border/10">
        {data.map((item) => (
          <SungSongRow
            key={item.song.id}
            item={item}
            onOpen={() => setOpenSong(item.song)}
          />
        ))}
      </ul>

      {openSong && (
        <PerformerSongDrawer
          song={openSong}
          isOpen
          onClose={() => setOpenSong(null)}
        />
      )}
    </div>
  );
};

const SungSongRow: React.FC<{ item: SungSong; onOpen: () => void }> = ({
  item,
  onOpen,
}) => {
  const { getArtworkUrl } = useSongs();
  const artworkUrl = getArtworkUrl(item.song, "small");
  const times =
    item.times_sung === 1 ? "Sung once" : `Sung ${item.times_sung} times`;

  return (
    <li>
      <button
        type="button"
        onClick={onOpen}
        className="flex w-full items-center gap-3 py-2 text-left hover:bg-surface-hover active:scale-[0.99] transition-transform"
      >
        <div className="size-12 shrink-0 overflow-hidden rounded-md bg-muted">
          {artworkUrl ? (
            <img src={artworkUrl} alt="" className="size-full object-cover" />
          ) : (
            <div className="flex size-full items-center justify-center">
              <Music size={20} className="text-muted-foreground" />
            </div>
          )}
        </div>
        <div className="min-w-0 flex-1">
          <p className="truncate font-medium text-foreground">
            {item.song.title}
          </p>
          <p className="truncate text-sm text-foreground-dim">
            {item.song.artist}
          </p>
        </div>
        <div className="shrink-0 text-right text-xs text-foreground-dim">
          <p>{times}</p>
          <p>{formatRelativeTime(item.last_sung_at)}</p>
        </div>
      </button>
    </li>
  );
};

export default SongsYouveSung;
