import type { AnalysisQueue } from '@/types/AnalysisQueue';
import type { QueuedStatus } from '@/types/QueuedStatus';

const statusKey = (status: QueuedStatus): string => {
  if (status === 'Queued') {
    return 'queued';
  }
  if ('Analyzing' in status) {
    return 'analyzing';
  }
  return `failed:${status.Failed}`;
};

/**
 * What the song list depends on in the analysis queue: which songs are in it
 * and in which state. The percent of the song being analyzed is left out: it
 * changes on every poll, and the rows read it from the queue itself, so it
 * must not reload the whole library (every few seconds, during playback too).
 */
export const analysisQueueSignature = (queue: AnalysisQueue): string =>
  Object.entries(queue.entries)
    .toSorted(([a], [b]) => a.localeCompare(b))
    .map(([hash, status]) => `${hash}:${statusKey(status)}`)
    .join('|');
