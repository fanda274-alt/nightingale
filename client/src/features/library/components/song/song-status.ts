import { analysisStage } from '@/features/library/lib/analysis-stage';
import { ANALYSIS_STATUS_STYLES } from '@/features/library/lib/analysis-status-styles';
import { t, type TranslationKey } from '@/i18n';
import type { QueuedStatus } from '@/types/QueuedStatus';
import type { Song } from '@/types/Song';

export type SongStatusInfo = {
  label: string;
  variant: 'default' | 'secondary' | 'destructive' | 'outline';
  className?: string;
  isAnalyzing?: boolean;
  isReady?: boolean;
  failureMessage?: string;
};

const STAGE_KEYS = {
  preparing: 'library.songStatus.stage.preparing',
  separating: 'library.songStatus.stage.separating',
  lyrics: 'library.songStatus.stage.lyrics',
  finishing: 'library.songStatus.stage.finishing',
} as const satisfies Record<ReturnType<typeof analysisStage>, TranslationKey>;

/** "Separating vocals 32%": the analyzer's step and its percent. */
export function analysisProgressLabel(progress: number): string {
  return t(STAGE_KEYS[analysisStage(progress)], { progress });
}

export function formatTranscriptSource(source: Song['transcript_source']): string {
  if (source === 'Lyrics') {
    return t('library.songStatus.aiAligned');
  }
  if (source === 'Usdx') {
    return 'USDX';
  }
  if (source === 'Lrc') {
    return 'LRC';
  }
  if (source === 'Karaoke') {
    return t('library.songStatus.karaokeVideo');
  }
  return t('library.songStatus.aiTranscribed');
}

export function getSongStatusInfo(isAnalyzed: boolean, queueStatus?: QueuedStatus): SongStatusInfo {
  if (queueStatus === 'Queued') {
    return {
      label: t('library.songStatus.queued'),
      variant: 'secondary',
      className: ANALYSIS_STATUS_STYLES.queued,
    };
  }

  if (typeof queueStatus === 'object') {
    if ('Analyzing' in queueStatus) {
      return {
        label: analysisProgressLabel(queueStatus.Analyzing),
        variant: 'default',
        className: `${ANALYSIS_STATUS_STYLES.analysing} animate-pulse`,
        isAnalyzing: true,
      };
    }
    if ('Failed' in queueStatus) {
      const failureMessage = queueStatus.Failed.trim();
      // A re-timing that failed keeps the song's previous timing: it still
      // plays, and the failure stays readable on its badge.
      const ready = isAnalyzed ? { isReady: true } : {};

      return failureMessage === ''
        ? { label: t('library.songStatus.failed'), variant: 'destructive', ...ready }
        : {
            label: t('library.songStatus.failed'),
            variant: 'destructive',
            failureMessage,
            ...ready,
          };
    }
  }

  if (isAnalyzed) {
    return {
      label: t('library.songStatus.ready'),
      variant: 'default',
      className: ANALYSIS_STATUS_STYLES.analysed,
      isReady: true,
    };
  }

  return { label: t('library.songStatus.notAnalyzed'), variant: 'outline' };
}
