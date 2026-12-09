import { useQuery } from '@tanstack/react-query';

import { loadSongFinderStatus } from '@/bridge/song-finder';
import { SONG_FINDER_STATUS } from '@/shared/query-keys';

export const useSongFinderStatus = () =>
  useQuery({
    queryKey: SONG_FINDER_STATUS,
    queryFn: loadSongFinderStatus,
    refetchInterval: 1000,
  });
