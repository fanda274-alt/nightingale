import { memo } from 'react';

import { t, useTranslation } from '@/i18n';
import { Stars } from '@/shared/components/shared/stars';
import { Checkbox } from '@/shared/components/ui/checkbox';
import { cn } from '@/shared/utils/cn';
import { formatSeconds } from '@/shared/utils/format-duration';
import { tagName } from '@/shared/utils/tag-name';

import { AlbumArt } from '../../song/album-art';
import { LanguageBadge, NgeBadge } from '../../song/language-badge';
import { SongQuickActions } from '../../song/song-quick-actions';
import { SourceLabel } from '../../song/source-label';
import { StatusBadge } from '../../song/status-badge';
import { isHighlighted } from '../item-state';
import type { SongItemProps, SongListActions } from '../types';

type SongGridCardProps = {
  bestScore?: number;
  actions: SongListActions;
} & SongItemProps;

export const SongGridCard = memo(
  ({
    song,
    queueStatus,
    index,
    isFocused,
    isSelected,
    picking,
    picked,
    onSelect,
    bestScore,
    actions,
  }: SongGridCardProps) => {
    useTranslation();

    return (
      <article
        className={cn(
          'group relative flex h-full min-h-32 w-full min-w-0 items-start gap-3 rounded-lg border bg-card p-3 text-left transition-colors hover:border-ring hover:bg-muted/40',
          isHighlighted({ isFocused, isSelected, picking, picked }) &&
            'border-ring bg-muted ring-2 ring-ring/30',
        )}
      >
        <button
          type="button"
          data-song-index={index}
          aria-pressed={picking ? picked : isSelected}
          aria-label={t(
            picking ? 'library.songPack.pickSong' : 'library.songList.viewDetailsLabel',
            { title: song.title },
          )}
          onClick={() => onSelect(song)}
          className="absolute inset-0 rounded-lg outline-none focus-visible:ring-2 focus-visible:ring-ring/30"
        />
        {picking ? (
          <Checkbox
            checked={picked}
            tabIndex={-1}
            aria-hidden="true"
            className="pointer-events-none absolute top-2 left-2 z-10 bg-background"
          />
        ) : null}
        <AlbumArt
          song={song}
          className="size-24 rounded-md"
          displaySize={96}
          fallbackIconClassName="size-5"
          showVideoBadge
        />
        <div className="flex min-w-0 flex-1 self-stretch flex-col py-0.5">
          <div className="flex min-w-0 items-start gap-2">
            <div className="min-w-0 flex-1 line-clamp-2 text-sm leading-snug font-semibold">
              {song.title}
            </div>
            <div className="relative z-10 shrink-0">
              <SongQuickActions song={song} queueStatus={queueStatus} {...actions} />
            </div>
          </div>
          <p className="mt-1 truncate text-xs font-medium text-foreground/90">
            {tagName(song.artist) || '—'}
          </p>
          <p className="truncate text-[0.68rem] italic text-muted-foreground">
            {tagName(song.album) || '—'}
          </p>
          <SourceLabel song={song} className="mt-1.5 text-[0.65rem] text-muted-foreground" />
          {bestScore === undefined ? null : <Stars score={bestScore} size="sm" className="mt-1" />}
          <div className="mt-auto flex flex-wrap items-center justify-between gap-2 pt-2">
            <span className="text-xs tabular-nums text-muted-foreground">
              {formatSeconds(song.duration_secs)}
            </span>
            <div className="flex items-center gap-1">
              <LanguageBadge language={song.language} />
              <NgeBadge song={song} />
              <StatusBadge song={song} queueStatus={queueStatus} />
            </div>
          </div>
        </div>
      </article>
    );
  },
);
