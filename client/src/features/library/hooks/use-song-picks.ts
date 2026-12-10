import { useCallback, useMemo, useState } from 'react';

import { listSongHashes } from '@/bridge/song-pack';

import { useLibraryMenuFilters } from './use-library-menu-filters';

export type SongPicks = {
  active: boolean;
  picked: ReadonlySet<string>;
  start: () => void;
  stop: () => void;
  toggle: (fileHash: string) => void;
  pickAllMatching: () => Promise<void>;
  clear: () => void;
};

/** Songs picked for a song pack, by file hash. Picks survive filter changes. */
export const useSongPicks = (): SongPicks => {
  const filters = useLibraryMenuFilters();
  const [active, setActive] = useState(false);
  const [picked, setPicked] = useState<ReadonlySet<string>>(() => new Set());

  const start = useCallback(() => setActive(true), []);
  const clear = useCallback(() => setPicked(new Set()), []);
  const stop = useCallback(() => {
    setActive(false);
    setPicked(new Set());
  }, []);
  const toggle = useCallback((fileHash: string) => {
    setPicked((current) => {
      const next = new Set(current);
      if (!next.delete(fileHash)) {
        next.add(fileHash);
      }
      return next;
    });
  }, []);
  const pickAllMatching = useCallback(async () => {
    const hashes = await listSongHashes(filters);
    setPicked((current) => new Set([...current, ...hashes]));
  }, [filters]);

  return useMemo(
    () => ({ active, picked, start, stop, toggle, pickAllMatching, clear }),
    [active, picked, start, stop, toggle, pickAllMatching, clear],
  );
};
