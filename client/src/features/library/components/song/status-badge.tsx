import { ChevronDownIcon, LoaderCircleIcon } from 'lucide-react';

import { t } from '@/i18n';
import { FailureLog } from '@/shared/components/shared/failure-log';
import { Badge } from '@/shared/components/ui/badge';
import { Popover, PopoverContent, PopoverTrigger } from '@/shared/components/ui/popover';
import { cn } from '@/shared/utils/cn';
import type { QueuedStatus } from '@/types/QueuedStatus';
import type { Song } from '@/types/Song';

import { formatTranscriptSource, getSongStatusInfo } from './song-status';

export function StatusBadge({ song, queueStatus }: { song: Song; queueStatus?: QueuedStatus }) {
  const status = getSongStatusInfo(song.is_analyzed, queueStatus);
  const source =
    status.isReady === true && status.variant !== 'destructive' && song.transcript_source !== null
      ? formatTranscriptSource(song.transcript_source)
      : null;
  const className = cn('border-foreground/15', status.className);
  const content = (
    <>
      {status.isAnalyzing === true ? <LoaderCircleIcon className="animate-spin" /> : null}
      {source ?? status.label}
    </>
  );

  if (status.failureMessage === undefined) {
    return (
      <Badge variant={status.variant} className={className}>
        {content}
      </Badge>
    );
  }

  return (
    <Popover>
      <PopoverTrigger asChild>
        <Badge
          asChild
          variant={status.variant}
          className={cn(
            className,
            'relative z-10 cursor-pointer hover:bg-destructive/25 hover:ring-[1.5px] hover:ring-destructive/30',
          )}
        >
          <button
            type="button"
            onClick={(event) => event.stopPropagation()}
            onKeyDown={(event) => event.stopPropagation()}
            aria-label={t('library.songStatus.showFailureLog', { title: song.title })}
          >
            {content}
            <ChevronDownIcon className="opacity-60 transition-transform group-data-[state=open]/badge:rotate-180" />
          </button>
        </Badge>
      </PopoverTrigger>
      <PopoverContent
        className="w-80 gap-2"
        align="end"
        onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => event.stopPropagation()}
      >
        <FailureLog message={status.failureMessage} />
      </PopoverContent>
    </Popover>
  );
}
