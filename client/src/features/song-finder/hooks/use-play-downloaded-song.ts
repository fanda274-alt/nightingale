import { useCallback } from 'react';
import { toast } from 'sonner';

import { loadSongsByHashes } from '@/bridge/songs';
import { usePlaybackLauncher } from '@/features/playback/hooks/use-playback-launcher';
import { showSongFinderError } from '@/features/song-finder/queries/use-song-finder-actions';
import { t } from '@/i18n';

/** Starts playback of a downloaded song; failures are reported as toasts. */
export const usePlayDownloadedSong = () => {
  const { launch, reserveTarget } = usePlaybackLauncher();

  return useCallback(
    async (fileHash: string): Promise<void> => {
      const target = reserveTarget();
      if (target === undefined) {
        return;
      }
      try {
        const song = (await loadSongsByHashes([fileHash])).at(0);
        if (song === undefined) {
          target?.close();
          toast.error(t('songFinder.errors.generic'));
          return;
        }
        await launch({ song, queuePlayback: false }, target);
      } catch (error) {
        target?.close();
        showSongFinderError(error);
      }
    },
    [launch, reserveTarget],
  );
};
