import { JobRow } from '@/features/song-finder/components/job-row';
import { isJobFinished } from '@/features/song-finder/lib/job-status';
import { useClearFinishedSongJobs } from '@/features/song-finder/queries/use-song-finder-actions';
import { t } from '@/i18n';
import { Button } from '@/shared/components/ui/button';
import type { SongFinderJobView } from '@/types/SongFinderJobView';

type JobListProps = {
  jobs: readonly SongFinderJobView[];
};

/** Jobs from both tabs, newest first; a pasted list keeps its line order. */
export const JobList = ({ jobs }: JobListProps) => {
  const { mutate: clearFinished, isPending: clearing } = useClearFinishedSongJobs();
  const ordered = jobs.toSorted((a, b) => b.createdAtMs - a.createdAtMs);
  const hasFinished = jobs.some(isJobFinished);

  return (
    <section aria-labelledby="song-finder-jobs" className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <h2 id="song-finder-jobs" className="text-base font-semibold">
          {t('songFinder.jobs.title')}
        </h2>
        <Button
          size="sm"
          variant="outline"
          disabled={!hasFinished || clearing}
          onClick={() => clearFinished()}
        >
          {t('songFinder.jobs.clearFinished')}
        </Button>
      </div>

      {ordered.length === 0 ? (
        <p className="text-sm text-muted-foreground">{t('songFinder.jobs.empty')}</p>
      ) : (
        <ul>
          {ordered.map((job) => (
            <JobRow key={job.id} job={job} />
          ))}
        </ul>
      )}
    </section>
  );
};
