import {
  AlignLeftIcon,
  ArrowLeftRightIcon,
  AudioLinesIcon,
  FilmIcon,
  ImageIcon,
  LanguagesIcon,
  MicIcon,
  PackageIcon,
  PencilLineIcon,
  RefreshCwIcon,
  ScrollTextIcon,
  Trash2Icon,
  XCircleIcon,
} from 'lucide-react';

import type { AnalysisReset } from '@/features/menu/hooks/use-dialog';
import { t } from '@/i18n';
import type { Song } from '@/types/Song';

import type { SongStatusInfo } from '../song/song-status';
import type { ActionItemProps } from './action-item';

function bundleActionCaps(
  song: Song,
  status: SongStatusInfo,
): { canExport: boolean; canViewLyrics: boolean } {
  const isNge = song.path.toLowerCase().endsWith('.nge');
  const ready = status.isReady === true;
  return {
    canExport: ready && !isNge,
    canViewLyrics: ready && isNge,
  };
}

type AnalysisHandler = (fileHash: string) => void | Promise<void>;

type AnalysisHandlers = {
  enqueueOne: AnalysisHandler;
  cancelAnalysisOne: AnalysisHandler;
  deleteSongCache: AnalysisHandler;
  reanalyzeFull: AnalysisHandler;
  reanalyzeTranscript: AnalysisHandler;
  realign: AnalysisHandler;
  realignWithTj: AnalysisHandler;
  reanalyzeForceTranscribe: AnalysisHandler;
  refreshMetadata: (fileHash: string) => Promise<boolean | undefined>;
};

type BuildActionGroupsParams = {
  song: Song;
  status: SongStatusInfo;
  analysisBusy: boolean;
  supportsAnalysisActions: boolean;
  /** TJ video timing is switched on in the settings. */
  tjTiming: boolean;
  analysis: AnalysisHandlers;
  onEditLyrics: () => void;
  onChangeLanguage: () => void;
  onSwapNames: () => Promise<void>;
  /** Resolves once the export is over, so a second press meanwhile is ignored. */
  onExport: () => Promise<void>;
  onViewLyrics: () => void;
  /** Asks first, then runs an action that deletes the song's analysis. */
  confirmReset: (kind: AnalysisReset['kind'], action: () => Promise<void>) => () => void;
  run: (
    message: string,
    action: () => void | boolean | undefined | Promise<void | boolean | undefined>,
    onFalse?: string,
  ) => () => Promise<void>;
};

/**
 * "Realign" means AI alignment; with lyrics and TJ timing on, the TJ video can
 * be asked for again explicitly.
 */
function realignWithTjItems({
  song,
  tjTiming,
  analysis,
  run,
}: Pick<BuildActionGroupsParams, 'song' | 'tjTiming' | 'analysis' | 'run'>): ActionItemProps[] {
  if (!tjTiming || song.transcript_source !== 'Lyrics') {
    return [];
  }
  return [
    {
      icon: FilmIcon,
      title: 'library.songDetails.songActions.realignWithTj',
      description: 'library.songDetails.songActions.realignWithTjDescription',
      onClick: run(t('library.songActions.realigning', { title: song.title }), () =>
        analysis.realignWithTj(song.file_hash),
      ),
    },
  ];
}

/** What an untagged file or a server without an artist is stored with. */
const NO_ARTIST: ReadonlySet<string> = new Set(['', 'Unknown Artist']);

function nameItems({
  song,
  supportsAnalysisActions,
  analysis,
  onSwapNames,
  run,
}: Pick<
  BuildActionGroupsParams,
  'song' | 'supportsAnalysisActions' | 'analysis' | 'onSwapNames' | 'run'
>): ActionItemProps[] {
  const items: ActionItemProps[] = [];

  if (supportsAnalysisActions && !song.usdx) {
    items.push({
      icon: ImageIcon,
      title: 'library.songDetails.songActions.refreshMetadata',
      description: 'library.songDetails.songActions.reloadTitleArtistAlbumDurationDescription',
      onClick: run(
        t('library.songActions.metadataRefreshed', { title: song.title }),
        () => analysis.refreshMetadata(song.file_hash),
        t('library.songActions.nothingToRefresh', { title: song.title }),
      ),
    });
  }

  if (!NO_ARTIST.has(song.artist)) {
    items.push({
      icon: ArrowLeftRightIcon,
      title: 'library.songDetails.songActions.swapNames',
      description: 'library.songDetails.songActions.swapNamesDescription',
      onClick: onSwapNames,
    });
  }

  return items;
}

export function buildActionGroups({
  song,
  status,
  analysisBusy,
  supportsAnalysisActions,
  tjTiming,
  analysis,
  onEditLyrics,
  onChangeLanguage,
  onSwapNames,
  onExport,
  onViewLyrics,
  confirmReset,
  run,
}: BuildActionGroupsParams): ActionItemProps[][] {
  const groups: ActionItemProps[][] = [];

  const supportsProvideLyrics =
    song.transcript_source !== 'Usdx' && song.transcript_source !== 'Karaoke';
  const { canExport, canViewLyrics } = bundleActionCaps(song, status);

  if (status.isReady !== true) {
    const notReadyGroup: ActionItemProps[] = [
      analysisBusy
        ? {
            icon: XCircleIcon,
            title: 'library.songDetails.songActions.cancelAnalysis',
            description: 'library.songDetails.songActions.stopAnalysisAndRemoveThisDescription',
            destructive: true,
            onClick: run(t('library.songActions.analysisCancelled', { title: song.title }), () =>
              analysis.cancelAnalysisOne(song.file_hash),
            ),
          }
        : {
            icon: AudioLinesIcon,
            title: 'library.songDetails.songActions.analyzeSong',
            description: 'library.songDetails.songActions.prepareLyricsTimingKeyTempoAndStems',
            onClick: () => analysis.enqueueOne(song.file_hash),
          },
    ];

    if (supportsProvideLyrics) {
      notReadyGroup.push({
        icon: PencilLineIcon,
        title: 'library.songDetails.songActions.provideLyrics',
        description: 'library.songDetails.songActions.pasteTimedLrcOrLyricsToAlign',
        disabled: analysisBusy,
        onClick: onEditLyrics,
      });
    }

    groups.push(notReadyGroup);
  }

  if (canViewLyrics) {
    groups.push([
      {
        icon: ScrollTextIcon,
        title: 'library.songDetails.songActions.viewLyrics',
        description: 'library.songDetails.songActions.showTheLyricsForThisDescription',
        onClick: onViewLyrics,
      },
    ]);
  }

  if (supportsAnalysisActions) {
    // LRC-provided songs have no AI-generated stems/timing to rebuild, so the
    // realign/refetch/transcribe actions don't apply. Offer editing the LRC and
    // an explicit opt-in to replace it with full AI analysis instead.
    if (song.transcript_source === 'Lrc') {
      groups.push([
        {
          icon: PencilLineIcon,
          title: 'library.songDetails.songActions.editLyricsLrc',
          description: 'library.songDetails.songActions.replaceOrReTimeTheProvidedLrc',
          onClick: onEditLyrics,
        },
        {
          icon: AudioLinesIcon,
          title: 'library.songDetails.songActions.analyzeWithAi',
          description: 'library.songDetails.songActions.replaceTheLrcWithAiDescription',
          onClick: confirmReset(
            'full-reanalysis',
            run(t('library.songActions.analyzingWithAi', { title: song.title }), () =>
              analysis.reanalyzeFull(song.file_hash),
            ),
          ),
        },
      ]);
    } else {
      groups.push([
        {
          icon: AlignLeftIcon,
          title: 'library.songDetails.songActions.realign',
          description: 'library.songDetails.songActions.rebuildTimingFromTheCurrentLyrics',
          onClick: run(t('library.songActions.realigning', { title: song.title }), () =>
            analysis.realign(song.file_hash),
          ),
        },
        ...realignWithTjItems({ song, tjTiming, analysis, run }),
        {
          icon: RefreshCwIcon,
          title: 'library.songDetails.songActions.refetchLyricsAlign',
          description: 'library.songDetails.songActions.fetchFreshLyricsThenRebuildTiming',
          onClick: run(t('library.songActions.refetchingLyrics', { title: song.title }), () =>
            analysis.reanalyzeTranscript(song.file_hash),
          ),
        },
        {
          icon: MicIcon,
          title: 'library.songDetails.songActions.forceTranscribe',
          description: 'library.songDetails.songActions.ignoreOnlineLyricsAndTranscribeTheVocals',
          onClick: run(t('library.songActions.forceTranscribing', { title: song.title }), () =>
            analysis.reanalyzeForceTranscribe(song.file_hash),
          ),
        },
        {
          icon: AudioLinesIcon,
          title: 'library.songDetails.songActions.fullReanalysis',
          description: 'library.songDetails.songActions.recreateStemsLyricsTimingKeyAndTempo',
          onClick: confirmReset(
            'full-reanalysis',
            run(t('library.songActions.fullReanalysis', { title: song.title }), () =>
              analysis.reanalyzeFull(song.file_hash),
            ),
          ),
        },
      ]);

      groups.push([
        {
          icon: PencilLineIcon,
          title: 'library.songDetails.songActions.editLyrics',
          description: 'library.songDetails.songActions.correctTheWordsAndRebuildTheirTiming',
          onClick: onEditLyrics,
        },
        {
          icon: LanguagesIcon,
          title: 'library.songDetails.songActions.changeLanguage',
          description: 'library.songDetails.songActions.setTheLanguageAndChooseDescription',
          onClick: onChangeLanguage,
        },
      ]);
    }
  }

  groups.push(nameItems({ song, supportsAnalysisActions, analysis, onSwapNames, run }));

  if (supportsAnalysisActions) {
    groups.push([
      {
        icon: Trash2Icon,
        title: 'library.songDetails.songActions.deleteCache',
        description: 'library.songDetails.songActions.removeEveryGeneratedFileForThisSong',
        destructive: true,
        onClick: confirmReset(
          'delete-cache',
          run(t('library.songActions.cacheDeleted', { title: song.title }), () =>
            analysis.deleteSongCache(song.file_hash),
          ),
        ),
      },
    ]);
  }

  if (canExport) {
    groups.push([
      {
        icon: PackageIcon,
        title: 'library.songDetails.songActions.exportNge',
        description: 'library.songDetails.songActions.createASingleFileBundleDescription',
        onClick: onExport,
      },
    ]);
  }

  return groups.filter((group) => group.length > 0);
}
