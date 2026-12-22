import { ChevronDownIcon, PlayIcon, XIcon } from 'lucide-react';
import { useState } from 'react';

import { ReplacePanel } from '@/features/song-finder/components/replace-panel';
import { usePlayDownloadedSong } from '@/features/song-finder/hooks/use-play-downloaded-song';
import { jobStatusLabel } from '@/features/song-finder/lib/job-status';
import {
  useAddSongBatch,
  useRemoveSongJob,
  useRetrySongJob,
} from '@/features/song-finder/queries/use-song-finder-actions';
import { t, useLocale } from '@/i18n';
import { FailureLog } from '@/shared/components/shared/failure-log';
import { Button } from '@/shared/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/shared/components/ui/popover';
import { cn } from '@/shared/utils/cn';
import { failureReason } from '@/shared/utils/failure-summary';
import type { SongFinderJobView } from '@/types/SongFinderJobView';

const canReplace = (job: SongFinderJobView): boolean =>
  job.status === 'done' || job.status === 'failed' || job.status === 'skipped';

const offersKaraokeVersion = (job: SongFinderJobView): boolean =>
  job.analysis.state === 'failed' && job.mode !== 'karaoke';

const playableHash = (job: SongFinderJobView): string | null =>
  job.status === 'done' && job.analysis.state === 'ready' ? job.fileHash : null;

type JobActionsProps = {
  job: SongFinderJobView;
  replaceOpen: boolean;
  onToggleReplace: () => void;
};

const JobActions = ({ job, replaceOpen, onToggleReplace }: JobActionsProps) => {
  const { mutate: retry, isPending: retrying } = useRetrySongJob();
  const { mutate: remove, isPending: removing } = useRemoveSongJob();
  const { mutate: addBatch, isPending: addingKaraoke } = useAddSongBatch();
  const play = usePlayDownloadedSong();
  const hash = playableHash(job);
  const retryForce = job.status === 'skipped';

  return (
    <div className="flex items-center gap-1">
      {hash !== null && (
        <Button size="sm" onClick={() => void play(hash)}>
          <PlayIcon />
          {t('songFinder.actions.sing')}
        </Button>
      )}
      {(job.status === 'failed' || job.status === 'skipped') && (
        <Button
          size="sm"
          variant="outline"
          disabled={retrying}
          onClick={() => retry({ id: job.id, force: retryForce })}
        >
          {retryForce ? t('songFinder.actions.downloadAnyway') : t('songFinder.actions.retry')}
        </Button>
      )}
      {offersKaraokeVersion(job) && (
        <Button
          size="sm"
          variant="outline"
          disabled={addingKaraoke}
          onClick={() => addBatch({ text: job.query, mode: 'karaoke' })}
        >
          {t('songFinder.actions.getKaraokeVersion')}
        </Button>
      )}
      {canReplace(job) && (
        <Button size="sm" variant="ghost" aria-expanded={replaceOpen} onClick={onToggleReplace}>
          {t('songFinder.actions.otherResults')}
        </Button>
      )}
      {job.status !== 'adding' && (
        <Button
          size="icon-sm"
          variant="ghost"
          aria-label={t('songFinder.actions.remove')}
          title={t('songFinder.actions.remove')}
          disabled={removing}
          onClick={() => remove(job.id)}
        >
          <XIcon />
        </Button>
      )}
    </div>
  );
};

const analysisFailureLog = (job: SongFinderJobView): string | null =>
  job.analysis.state === 'failed' && job.analysis.message !== null && job.analysis.message !== ''
    ? job.analysis.message
    : null;

const FailureLogButton = ({ title, message }: { title: string; message: string }) => (
  <Popover>
    <PopoverTrigger asChild>
      <Button
        size="sm"
        variant="ghost"
        aria-label={t('songFinder.jobs.showFailureLogFor', { title })}
      >
        {t('songFinder.jobs.showFailureLog')}
        <ChevronDownIcon />
      </Button>
    </PopoverTrigger>
    <PopoverContent data-nav-passthrough className="w-80 gap-2" align="end">
      <FailureLog message={message} />
    </PopoverContent>
  </Popover>
);

const jobNote = (job: SongFinderJobView): string | null => {
  if (job.status === 'done' && job.musicVideoMissing) {
    return t('songFinder.jobs.savedAsAudio');
  }
  return job.status === 'failed' && job.replaces !== null
    ? t('songFinder.jobs.previousKept')
    : null;
};

type JobRowProps = {
  job: SongFinderJobView;
};

export const JobRow = ({ job }: JobRowProps) => {
  const [replaceOpen, setReplaceOpen] = useState(false);
  const note = jobNote(job);
  const failureLog = analysisFailureLog(job);
  const preferKorean = useLocale() === 'ko';
  const reason = failureLog === null ? undefined : failureReason(failureLog, preferKorean);

  return (
    <li className="border-b py-2 last:border-b-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <div className="min-w-48 flex-1">
          <p className="truncate font-medium">{job.query}</p>
          {job.chosen !== null && (
            <p className="truncate text-xs text-muted-foreground">
              {job.chosen.title} · {job.chosen.channel}
            </p>
          )}
          {note !== null && <p className="text-xs text-muted-foreground">{note}</p>}
          {reason !== undefined && (
            <p className="line-clamp-2 text-xs text-muted-foreground">{reason}</p>
          )}
        </div>

        <span
          className={cn(
            'text-sm',
            job.status === 'failed' ? 'text-destructive' : 'text-muted-foreground',
          )}
        >
          {jobStatusLabel(job)}
        </span>
        {failureLog !== null && <FailureLogButton title={job.query} message={failureLog} />}

        <JobActions
          job={job}
          replaceOpen={replaceOpen}
          onToggleReplace={() => setReplaceOpen((open) => !open)}
        />
      </div>

      {replaceOpen && canReplace(job) && (
        <ReplacePanel job={job} onReplaced={() => setReplaceOpen(false)} />
      )}
    </li>
  );
};
