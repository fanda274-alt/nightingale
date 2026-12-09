import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { prepareSongFinder } from '@/bridge/song-finder';
import { errorCodeOf, errorLabelKey } from '@/features/song-finder/lib/labels';
import { t } from '@/i18n';
import { SONG_FINDER_STATUS } from '@/shared/query-keys';

export const showSongFinderError = (error: unknown): void => {
  toast.error(t(errorLabelKey(errorCodeOf(error))));
};

export const usePrepareSongFinder = () => {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: prepareSongFinder,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: SONG_FINDER_STATUS }),
    onError: showSongFinderError,
  });
};
