import { useQuery } from '@tanstack/react-query';

import { type LyricsTiming, loadLyricsTiming } from '@/bridge/lyrics';
import { t, type TranslationKey } from '@/i18n';
import { LYRICS_TIMING } from '@/shared/query-keys';
import type { Song } from '@/types/Song';

const SOURCE_KEYS: Record<LyricsTiming, TranslationKey> = {
  tj: 'library.songDetails.lyricsTiming.tj',
  lrc_sync: 'library.songDetails.lyricsTiming.lrcSync',
  ai: 'library.songDetails.lyricsTiming.ai',
};

/** Where an analyzed song's lyric timing came from (TJ video, LRC sync or AI). */
export const LyricsTimingLabel = ({ song }: { song: Song }) => {
  const enabled = song.is_analyzed && song.transcript_source === 'Lyrics';
  const { data: timing } = useQuery({
    queryKey: [...LYRICS_TIMING, song.file_hash, song.is_analyzed, song.transcript_source],
    queryFn: () => loadLyricsTiming(song.file_hash),
    enabled,
    staleTime: Infinity,
    // A re-timing (realign, align LRC) takes is_analyzed false and back to
    // true, so the key comes back to the same value; drop the old answer as
    // soon as the key moves on, or the label kept naming the previous timing.
    cacheTime: 0,
  });

  if (!enabled || timing === undefined || timing === null) {
    return null;
  }

  return (
    <>
      <span aria-hidden="true">·</span>
      <span>{t('library.songDetails.lyricsTiming.label', { source: t(SOURCE_KEYS[timing]) })}</span>
    </>
  );
};
