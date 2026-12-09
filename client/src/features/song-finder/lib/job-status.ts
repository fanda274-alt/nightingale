import { errorLabelKey } from '@/features/song-finder/lib/labels';
import { t, type TranslationKey } from '@/i18n';
import type { JobAnalysis } from '@/types/JobAnalysis';
import type { JobStatus } from '@/types/JobStatus';
import type { SongFinderJobView } from '@/types/SongFinderJobView';

const ANALYSIS_KEYS: Record<
  Exclude<JobAnalysis['state'], 'analyzing' | 'failed'>,
  TranslationKey
> = {
  none: 'songFinder.status.downloaded',
  queued: 'songFinder.status.analysisQueued',
  ready: 'songFinder.status.ready',
};

const STATUS_KEYS: Record<Exclude<JobStatus, 'downloading' | 'done' | 'failed'>, TranslationKey> = {
  pending: 'songFinder.status.pending',
  searching: 'songFinder.status.searching',
  adding: 'songFinder.status.adding',
  skipped: 'songFinder.status.skipped',
};

const analysisLabel = ({ state, percent, message }: JobAnalysis): string => {
  if (state === 'analyzing') {
    return percent === null
      ? t('songFinder.status.analyzing')
      : t('songFinder.status.analyzingPercent', { percent });
  }
  if (state === 'failed') {
    return t('songFinder.status.analysisFailed', { message: message ?? '' });
  }
  return t(ANALYSIS_KEYS[state]);
};

/** What the job is doing now, including the analysis after the download. */
export const jobStatusLabel = (job: SongFinderJobView): string => {
  const { status } = job;
  if (status === 'done') {
    return analysisLabel(job.analysis);
  }
  if (status === 'failed') {
    return t('songFinder.status.failed', { reason: t(errorLabelKey(job.error?.code ?? '')) });
  }
  if (status === 'downloading') {
    return job.progress === null
      ? t('songFinder.status.downloading')
      : t('songFinder.status.downloadingPercent', { percent: Math.floor(job.progress) });
  }
  return t(STATUS_KEYS[status]);
};

export const isJobRunning = (job: SongFinderJobView): boolean =>
  job.status === 'searching' || job.status === 'downloading' || job.status === 'adding';

export const isJobFinished = (job: SongFinderJobView): boolean =>
  job.status === 'skipped' || (job.status === 'done' && job.analysis.state === 'ready');
