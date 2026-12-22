import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import {
  addSong,
  addSongBatch,
  clearFinishedSongJobs,
  prepareSongFinder,
  recognizeVoice,
  removeSongJob,
  replaceSongJob,
  retrySongJob,
  searchSongs,
  setSongFinderFolder,
  setSongFinderPreferences,
} from '@/bridge/song-finder';
import { errorCodeOf, errorLabelKey } from '@/features/song-finder/lib/labels';
import { t } from '@/i18n';
import { SONG_FINDER_STATUS } from '@/shared/query-keys';
import type { DownloadMode } from '@/types/DownloadMode';
import type { SearchResponse } from '@/types/SearchResponse';
import type { SongFinderCandidate } from '@/types/SongFinderCandidate';

export const showSongFinderError = (error: unknown): void => {
  toast.error(t(errorLabelKey(errorCodeOf(error))));
};

/** A song finder command that refreshes the job list when it succeeds. */
const useSongFinderMutation = <TArgs = void, TResult = void>(
  run: (args: TArgs) => Promise<TResult>,
) => {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: run,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: SONG_FINDER_STATUS }),
    onError: showSongFinderError,
  });
};

export const usePrepareSongFinder = () => useSongFinderMutation(prepareSongFinder);

type SongSearch = { query: string; mode: DownloadMode };

/** `onFound` also runs when the user has left the page before the results came. */
export const useSearchSongs = (onFound?: (response: SearchResponse, search: SongSearch) => void) =>
  useMutation({
    mutationFn: ({ query, mode }: SongSearch) => searchSongs(query, mode),
    onSuccess: onFound,
    onError: showSongFinderError,
  });

/** Failures are shown next to the voice button, so this does not toast. */
export const useRecognizeVoice = () => useMutation({ mutationFn: recognizeVoice });

export const useAddSong = () =>
  useSongFinderMutation(
    ({
      query,
      mode,
      candidate,
    }: {
      query: string;
      mode: DownloadMode;
      candidate: SongFinderCandidate;
    }) => addSong(query, mode, candidate),
  );

export const useAddSongBatch = () =>
  useSongFinderMutation(({ text, mode }: { text: string; mode: DownloadMode }) =>
    addSongBatch(text, mode),
  );

export const useRetrySongJob = () =>
  useSongFinderMutation(({ id, force }: { id: string; force: boolean }) => retrySongJob(id, force));

export const useReplaceSongJob = () =>
  useSongFinderMutation(({ id, candidate }: { id: string; candidate: SongFinderCandidate }) =>
    replaceSongJob(id, candidate),
  );

export const useRemoveSongJob = () => useSongFinderMutation(removeSongJob);

export const useClearFinishedSongJobs = () => useSongFinderMutation(clearFinishedSongJobs);

export const useSetSongFinderFolder = () => useSongFinderMutation(setSongFinderFolder);

export const useSetSongFinderPreferences = () =>
  useSongFinderMutation(({ mode, autoDownload }: { mode: DownloadMode; autoDownload: boolean }) =>
    setSongFinderPreferences(mode, autoDownload),
  );
