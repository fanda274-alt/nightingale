import { useMutation, useQuery } from '@tanstack/react-query';
import { toast } from 'sonner';

import {
  estimateSongPack,
  exportSongPack,
  onSongPackProgress,
  type SongPackExport,
} from '@/bridge/song-pack';
import type { SongPicks } from '@/features/library/hooks/use-song-picks';
import {
  FAT32_MAX_FILE_BYTES,
  MAX_PACK_SONGS,
  skipReasonKey,
  songPackErrorKey,
  songPackErrorText,
} from '@/features/library/lib/song-pack';
import { formatBytes } from '@/features/library/utils/stats';
import { t, tp, useTranslation } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import { SONG_PACK_ESTIMATE } from '@/shared/query-keys';
import type { SongPackSkip } from '@/types/SongPackSkip';

const PROGRESS_TOAST_ID = 'song-pack-export';
const MAX_LISTED_SKIPS = 5;

const today = (): string => {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${now.getFullYear()}-${month}-${day}`;
};

const SkippedList = ({ skipped }: { skipped: readonly SongPackSkip[] }) => (
  <span className="flex flex-col">
    <span>{tp('library.songPack.skipped', skipped.length)}</span>
    {skipped.slice(0, MAX_LISTED_SKIPS).map((skip) => (
      <span key={skip.fileHash} className="truncate">
        {t('library.songPack.skippedItem', {
          title: skip.title,
          reason: t(skipReasonKey(skip.reason)),
        })}
      </span>
    ))}
  </span>
);

const exportDescription = (result: SongPackExport) => {
  const path = result.delivery === 'filesystem' ? result.path : null;
  if (result.skipped.length === 0) {
    return path;
  }
  return (
    <span className="flex flex-col gap-1">
      {path === null ? null : <span className="break-all">{path}</span>}
      <SkippedList skipped={result.skipped} />
    </span>
  );
};

const runExport = async (hashes: readonly string[]): Promise<SongPackExport | undefined> => {
  const unlisten = await onSongPackProgress((progress) => {
    if (progress.phase === 'export' && progress.done < progress.total) {
      toast.loading(
        t('library.songPack.exporting', {
          done: progress.done + 1,
          total: progress.total,
          title: progress.title,
        }),
        { id: PROGRESS_TOAST_ID },
      );
    }
  });
  try {
    return await exportSongPack(
      hashes,
      tp('library.songPack.fileName', hashes.length, { date: today() }),
    );
  } finally {
    unlisten();
  }
};

const exportErrorText = (error: unknown): string => {
  const text = songPackErrorText(error);
  if (text === 'pack_too_many') {
    return tp('library.songPack.tooMany', MAX_PACK_SONGS);
  }
  const key = songPackErrorKey(text);
  return key === undefined ? t('library.songPack.exportFailed', { error: text }) : t(key);
};

type PickBarProps = {
  picks: SongPicks;
};

const ActivePickBar = ({ picks }: PickBarProps) => {
  const hashes = [...picks.picked].toSorted();
  const estimate = useQuery({
    queryKey: [...SONG_PACK_ESTIMATE, hashes],
    queryFn: () => estimateSongPack(hashes),
    enabled: hashes.length > 0,
    keepPreviousData: true,
  });
  const exportPack = useMutation({
    mutationFn: runExport,
    onSuccess: (result) => {
      if (result === undefined) {
        toast.dismiss(PROGRESS_TOAST_ID);
        return;
      }
      toast.success(tp('library.songPack.exported', result.songs), {
        id: PROGRESS_TOAST_ID,
        description: exportDescription(result),
      });
      picks.stop();
    },
    onError: (error) => {
      toast.error(exportErrorText(error), { id: PROGRESS_TOAST_ID });
    },
  });
  const pickAll = () => {
    picks.pickAllMatching().catch((error: unknown) => {
      toast.error(t('library.songPack.pickAllFailed', { error: songPackErrorText(error) }));
    });
  };

  const summary = hashes.length > 0 ? estimate.data : undefined;
  const bytes = summary?.bytes ?? 0;
  const tooMany = hashes.length > MAX_PACK_SONGS;

  return (
    <section
      aria-label={t('library.songPack.pickSongs')}
      className="flex shrink-0 flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-lg border bg-card px-3 py-2"
    >
      <div className="min-w-0 text-sm" aria-live="polite">
        <p className="font-medium tabular-nums">
          {tp('library.songPack.summary', hashes.length, { size: formatBytes(bytes) })}
        </p>
        {summary !== undefined && summary.skipped.length > 0 ? (
          <p className="text-xs text-muted-foreground">
            {tp('library.songPack.skipped', summary.skipped.length)}
          </p>
        ) : null}
        {bytes > FAT32_MAX_FILE_BYTES ? (
          <p className="text-xs text-muted-foreground">{t('library.songPack.over4gb')}</p>
        ) : null}
        {tooMany ? (
          <p className="text-xs text-destructive">
            {tp('library.songPack.tooMany', MAX_PACK_SONGS)}
          </p>
        ) : null}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={pickAll}>
          {t('library.songPack.pickAll')}
        </Button>
        <Button variant="outline" size="sm" disabled={hashes.length === 0} onClick={picks.clear}>
          {t('library.songPack.clearPicks')}
        </Button>
        <Button
          size="sm"
          disabled={hashes.length === 0 || tooMany || exportPack.isLoading}
          onClick={() => exportPack.mutate(hashes)}
        >
          {t('library.songPack.export')}
        </Button>
        <Button variant="ghost" size="sm" disabled={exportPack.isLoading} onClick={picks.stop}>
          {t('library.songPack.close')}
        </Button>
      </div>
    </section>
  );
};

export const PickBar = ({ picks }: PickBarProps) => {
  useTranslation();
  if (!picks.active) {
    return null;
  }
  return <ActivePickBar picks={picks} />;
};
