import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { importSongPack, onSongPackProgress, pickSongPack } from '@/bridge/song-pack';
import { ImportDetails } from '@/features/library/components/song-pack/import-details';
import { songPackErrorKey, songPackErrorText } from '@/features/library/lib/song-pack';
import { t, tp } from '@/i18n';
import { CONFIG, MENU, SONGS, SONGS_META } from '@/shared/query-keys';
import type { SongPackImportResult } from '@/types/SongPackImportResult';

const PROGRESS_TOAST_ID = 'song-pack-import';

const runImport = async (): Promise<SongPackImportResult | undefined> => {
  const path = await pickSongPack();
  if (path === undefined) {
    return undefined;
  }

  const unlisten = await onSongPackProgress((progress) => {
    if (progress.phase === 'import' && progress.done < progress.total) {
      toast.loading(
        t('library.songPack.importing', {
          done: progress.done + 1,
          total: progress.total,
          title: progress.title,
        }),
        { id: PROGRESS_TOAST_ID },
      );
    }
  });
  try {
    return await importSongPack(path);
  } finally {
    unlisten();
  }
};

const showResult = (result: SongPackImportResult) => {
  if (result.imported.length > 0) {
    const hasDetails = result.existing.length > 0 || result.failed.length > 0;
    toast.success(tp('library.songPack.imported', result.imported.length), {
      id: PROGRESS_TOAST_ID,
      description: hasDetails ? <ImportDetails result={result} /> : undefined,
    });
    return;
  }
  if (result.failed.length > 0) {
    toast.error(tp('library.songPack.failed', result.failed.length), {
      id: PROGRESS_TOAST_ID,
      description: <ImportDetails result={result} />,
    });
    return;
  }
  toast.info(tp('library.songPack.existing', result.existing.length), { id: PROGRESS_TOAST_ID });
};

export const useSongPackImport = () => {
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: runImport,
    onSuccess: (result) => {
      if (result === undefined) {
        toast.dismiss(PROGRESS_TOAST_ID);
        return;
      }
      showResult(result);
      // The import may have registered the import folder as a library source.
      void queryClient.invalidateQueries({ queryKey: CONFIG });
      if (result.imported.length > 0) {
        void queryClient.invalidateQueries({ queryKey: MENU });
        void queryClient.invalidateQueries({ queryKey: SONGS });
        void queryClient.invalidateQueries({ queryKey: SONGS_META });
      }
    },
    onError: (error) => {
      const text = songPackErrorText(error);
      const key = songPackErrorKey(text);
      toast.error(
        key === undefined ? t('library.songPack.importFailed', { error: text }) : t(key),
        { id: PROGRESS_TOAST_ID },
      );
    },
  });

  return { start: () => mutation.mutate(), isImporting: mutation.isLoading };
};
