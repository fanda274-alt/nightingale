import { type InfiniteData, useQueryClient } from '@tanstack/react-query';
import { useMemo } from 'react';
import { toast } from 'sonner';

import {
  cancelAnalysis,
  deleteSongCache,
  enqueue,
  realign,
  reanalyzeForceTranscribe,
  reanalyzeFull,
  reanalyzeTranscript,
  refreshMetadata,
  setNamesSwapped,
  songsByFilter,
  songsByHashes,
} from '@/bridge/analysis';
import { t, tp, type TranslationKey } from '@/i18n';
import { ANALYSIS_QUEUE, MENU, SONGS, SONGS_META } from '@/shared/query-keys';
import type { Song } from '@/types/Song';
import type { SongsStore } from '@/types/SongsStore';

import { useLibraryMenuFilters } from './use-library-menu-filters';

enum BulkActionKind {
  Queued,
  Immediate,
}

const withoutAnalysisCache = (song: Song): Song => ({
  ...song,
  is_analyzed: false,
  language: null,
  transcript_source: null,
  key: null,
  override_key: null,
  tempo: 1,
  key_offset: 0,
  no_stems: false,
});

export const useAnalysis = () => {
  const queryClient = useQueryClient();
  const filters = useLibraryMenuFilters();

  return useMemo(() => {
    const invalidateQueue = () => queryClient.invalidateQueries({ queryKey: ANALYSIS_QUEUE });

    const invalidateSongs = () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: MENU }),
        queryClient.invalidateQueries({ queryKey: SONGS }),
        queryClient.invalidateQueries({ queryKey: SONGS_META }),
        queryClient.invalidateQueries({ queryKey: ANALYSIS_QUEUE }),
      ]);

    const markSongCacheDeleted = (fileHash: string) => {
      queryClient.setQueriesData<InfiniteData<SongsStore>>(
        { queryKey: SONGS },
        (data) =>
          data && {
            ...data,
            pages: data.pages.map((page) => ({
              ...page,
              processed: page.processed.map((song) =>
                song.file_hash === fileHash ? withoutAnalysisCache(song) : song,
              ),
            })),
          },
      );
    };

    // Resolves once the lists have refreshed: until then the song still shows
    // the action, and a second press of it ran the work again.
    const run = async <R>(handler: () => Promise<R>, invalidate: () => Promise<unknown>) => {
      try {
        return await handler();
      } catch (error: unknown) {
        toast.error(
          t('library.useAnalysis.errorWhileRunningAnAnalysisAction', {
            value1: error instanceof Error ? error.message : t('common.errors.unknown'),
          }),
        );
        return undefined;
      } finally {
        await invalidate();
      }
    };

    const wrap =
      <A extends unknown[], R>(
        handler: (...args: A) => Promise<R>,
        invalidate: () => Promise<unknown>,
      ) =>
      async (...args: A) => {
        await run(() => handler(...args), invalidate);
      };

    const wrapBulk =
      <A extends unknown[]>(
        kind: BulkActionKind,
        label: TranslationKey,
        handler: (...args: A) => Promise<number>,
        invalidate: () => Promise<unknown>,
      ) =>
      async (...args: A) => {
        const count = await run(() => handler(...args), invalidate);
        if (count === undefined) {
          return;
        }

        if (count > 0) {
          const action = t(label);
          toast.success(
            kind === BulkActionKind.Queued
              ? tp('library.analysis.queued', count, { action })
              : tp('library.analysis.completed', count, { action }),
          );
        } else {
          toast.info(t('library.analysis.noneEligible', { action: t(label) }));
        }
      };

    const one = (fileHash: string) => songsByHashes([fileHash]);
    const filtered = () => songsByFilter(filters);

    return {
      enqueueOne: wrap((fileHash: string) => enqueue(one(fileHash)), invalidateQueue),
      enqueueAll: wrap(() => enqueue(filtered()), invalidateQueue),
      cancelAnalysisOne: wrap((fileHash: string) => cancelAnalysis(one(fileHash)), invalidateSongs),
      cancelAnalysisAll: wrapBulk(
        BulkActionKind.Immediate,
        'library.analysis.actions.cancelled',
        () => cancelAnalysis(filtered()),
        invalidateSongs,
      ),
      deleteSongCache: wrap(async (fileHash: string) => {
        await deleteSongCache(one(fileHash));
        markSongCacheDeleted(fileHash);
      }, invalidateSongs),
      deleteSongCacheAll: wrapBulk(
        BulkActionKind.Immediate,
        'library.analysis.actions.cacheDeleted',
        () => deleteSongCache(filtered()),
        invalidateSongs,
      ),
      reanalyzeTranscript: wrap(
        (fileHash: string, language?: string) => reanalyzeTranscript(one(fileHash), language),
        invalidateSongs,
      ),
      reanalyzeFull: wrap((fileHash: string) => reanalyzeFull(one(fileHash)), invalidateSongs),
      realign: wrap(
        (fileHash: string, language?: string) => realign(one(fileHash), language),
        invalidateSongs,
      ),
      realignWithTj: wrap(
        (fileHash: string) => realign(one(fileHash), undefined, true),
        invalidateSongs,
      ),
      realignAll: wrapBulk(
        BulkActionKind.Queued,
        'library.analysis.actions.realigning',
        () => realign(filtered()),
        invalidateSongs,
      ),
      reanalyzeForceTranscribe: wrap(
        (fileHash: string) => reanalyzeForceTranscribe(one(fileHash)),
        invalidateSongs,
      ),
      refreshMetadata: (fileHash: string) =>
        run(async () => (await refreshMetadata(one(fileHash))) > 0, invalidateSongs),
      /** Resolves to `true` once swapped, `undefined` after an error it has shown. */
      setNamesSwapped: (fileHash: string, swapped: boolean) =>
        run(async () => {
          await setNamesSwapped(fileHash, swapped);
          return true;
        }, invalidateSongs),
      refreshMetadataAll: wrapBulk(
        BulkActionKind.Immediate,
        'library.analysis.actions.metadataRefreshed',
        () => refreshMetadata(filtered()),
        invalidateSongs,
      ),
      reanalyzeAllFull: wrapBulk(
        BulkActionKind.Queued,
        'library.analysis.actions.fullReanalysis',
        () => reanalyzeFull(filtered()),
        invalidateSongs,
      ),
      reanalyzeAllTranscript: wrapBulk(
        BulkActionKind.Queued,
        'library.analysis.actions.refetchingLyrics',
        (language?: string) => reanalyzeTranscript(filtered(), language),
        invalidateSongs,
      ),
      reanalyzeAllForceTranscribe: wrapBulk(
        BulkActionKind.Queued,
        'library.analysis.actions.forceTranscribing',
        () => reanalyzeForceTranscribe(filtered()),
        invalidateSongs,
      ),
    };
  }, [queryClient, filters]);
};
