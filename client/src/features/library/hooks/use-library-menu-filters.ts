import { useMemo } from 'react';

import { useLibraryFilter } from '@/features/menu/hooks/use-library-filter';
import { useSearch } from '@/features/menu/hooks/use-search';
import type { LibraryMenuFilters } from '@/types/LibraryMenuFilters';

/** The library filters and search currently applied to the song list. */
export const useLibraryMenuFilters = (): LibraryMenuFilters => {
  const { artist, album, genre, playlist, folder, query, status, transcript_source, source_id } =
    useLibraryFilter();
  const { search } = useSearch();

  return useMemo(
    () => ({
      artist,
      album,
      genre,
      playlist,
      folder,
      query,
      status,
      transcript_source,
      source_id,
      search: search || null,
    }),
    [artist, album, genre, playlist, folder, query, status, transcript_source, source_id, search],
  );
};
