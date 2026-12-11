import { MusicIcon, VideoIcon } from 'lucide-react';

import { convertFileSrc } from '@/bridge/media';
import { cn } from '@/shared/utils/cn';
import type { Song } from '@/types/Song';

type AlbumArtProps = {
  song: Song;
  className?: string;
  fallbackIconClassName?: string;
  showVideoBadge?: boolean;
  lazy?: boolean;
  /**
   * The CSS size the art is shown at, in pixels. Given as the image's width and
   * height so the browser reserves the box before the file arrives and can
   * schedule a smaller decode for a small thumbnail.
   */
  displaySize?: number;
};

export function AlbumArt({
  song,
  className,
  fallbackIconClassName,
  showVideoBadge,
  lazy = true,
  displaySize,
}: AlbumArtProps) {
  return (
    <div
      className={cn('relative shrink-0 overflow-hidden bg-muted text-muted-foreground', className)}
    >
      {typeof song.album_art_path === 'string' && song.album_art_path !== '' ? (
        <img
          src={convertFileSrc(song.album_art_path)}
          alt=""
          width={displaySize}
          height={displaySize}
          loading={lazy ? 'lazy' : undefined}
          decoding={lazy ? 'async' : undefined}
          fetchPriority={lazy ? 'low' : undefined}
          className="size-full object-cover"
        />
      ) : (
        <MusicIcon
          className={cn('absolute inset-0 m-auto', fallbackIconClassName)}
          aria-hidden="true"
        />
      )}
      {showVideoBadge === true && song.is_video ? (
        <VideoIcon className="absolute right-1 bottom-1 size-3 rounded-sm bg-background/85 p-0.5" />
      ) : null}
    </div>
  );
}
