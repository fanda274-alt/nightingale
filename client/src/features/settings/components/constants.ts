import { DEFAULT_PLAYBACK_SCALE } from '@/features/playback/lib/display-scale';
import {
  DEFAULT_MIC_LATENCY_COMPENSATION_SEC,
  MAX_MIC_LATENCY_COMPENSATION_SEC,
} from '@/features/playback/lib/pitch/constants';
import type { TranslationKey } from '@/i18n';
import type { AppConfig } from '@/types/AppConfig';

export { PLAYBACK_SCALE_MAX, PLAYBACK_SCALE_MIN } from '@/features/playback/lib/display-scale';

export type SettingsTab = 'general' | 'playback' | 'analysis' | 'ai' | 'log';
export type SettingsOption = {
  value: string;
  label: TranslationKey;
  description?: TranslationKey;
};

export const SETTINGS_TABS: { value: SettingsTab; label: TranslationKey }[] = [
  { value: 'general', label: 'settings.constants.general' },
  { value: 'playback', label: 'settings.constants.playback' },
  { value: 'analysis', label: 'settings.constants.analysis' },
  { value: 'ai', label: 'settings.constants.ai' },
  { value: 'log', label: 'settings.constants.log' },
];

export const SEPARATORS: SettingsOption[] = [
  {
    value: 'karaoke',
    label: 'settings.constants.uvrKaraoke',
    description: 'settings.constants.usuallySeparatesMoreCleanlyButDescription',
  },
  {
    value: 'demucs',
    label: 'settings.constants.demucs',
    description: 'settings.constants.smootherAndMoreConsistentWithDescription',
  },
];

export const ASR_ENGINES: SettingsOption[] = [
  {
    value: 'whisper',
    label: 'settings.constants.whisper',
    description: 'settings.constants.worksInAnyLanguageAndDescription',
  },
  {
    value: 'parakeet',
    label: 'settings.constants.parakeetV3Experimental',
    description: 'settings.constants.muchFasterAndProducesItsDescription',
  },
];

export const ALIGN_BACKENDS: SettingsOption[] = [
  {
    value: 'whisperx',
    label: 'settings.constants.whisperx',
    description: 'settings.constants.theReliableDefaultTimingWordsDescription',
  },
  {
    value: 'ctc',
    label: 'settings.constants.ctcForcedAlignmentExperimental',
    description: 'settings.constants.calculatesWordStartEndPointsDescription',
  },
  {
    value: 'qwen',
    label: 'settings.constants.qwenForcedAlignmentExperimental',
    description: 'settings.constants.aFastAiModelCoveringDescription',
  },
  {
    value: 'wav2vec2_bert_2pass',
    label: 'settings.constants.wav2vec2BertTwoPassAlignmentExperimental',
    description: 'settings.constants.splitsTheSongAtNaturalDescription',
  },
];

export const ON_OFF_OPTIONS: { value: boolean; label: TranslationKey }[] = [
  { value: false, label: 'common.states.off' },
  { value: true, label: 'common.states.on' },
];

export const MODELS = ['large-v3', 'large-v3-turbo', 'medium', 'small', 'base', 'tiny'];

export const PLAYBACK_MODES: SettingsOption[] = [
  {
    value: 'classic',
    label: 'settings.constants.classicMode',
    description: 'settings.constants.playbackReplacesTheMenuInDescription',
  },
  {
    value: 'session',
    label: 'settings.constants.sessionMode',
    description: 'settings.constants.playbackUsesASeparateWindowDescription',
  },
];

export const LYRICS_VERTICAL_POSITIONS: SettingsOption[] = [
  { value: 'bottom', label: 'settings.constants.bottom' },
  { value: 'center', label: 'settings.constants.center' },
  { value: 'top', label: 'settings.constants.top' },
];

export const LYRICS_HORIZONTAL_POSITIONS: SettingsOption[] = [
  { value: 'left', label: 'settings.constants.left' },
  { value: 'center', label: 'settings.constants.center' },
  { value: 'right', label: 'settings.constants.right' },
];

export const LYRICS_ROMANIZATION_MODES: SettingsOption[] = [
  { value: 'enabled', label: 'settings.constants.enabled' },
  { value: 'disabled', label: 'settings.constants.disabled' },
];

export const DEFAULTS = {
  separator: 'karaoke',
  asr_engine: 'whisper',
  align_backend: 'whisperx',
  vocal_detection_threshold_pct: 0.15,
  whisper_model: 'large-v3',
  beam_size: 8,
  batch_size: 8,
  auto_tune: true,
  mic_monitor_gain: 0.65,
  mic_latency_compensation_sec: DEFAULT_MIC_LATENCY_COMPENSATION_SEC,
  combine_multi_channel: true,
  multiplayer_combine_multi_channel: true,
  auto_analyze: false,
  tj_timing: true,
  master_volume: 1,
  last_background: { kind: 'built_in_shader', id: 'plasma' },
  playback_mode: 'classic',
  lyrics_vertical_position: 'bottom',
  lyrics_horizontal_position: 'center',
  lyrics_scale: DEFAULT_PLAYBACK_SCALE,
  pitch_graph_scale: DEFAULT_PLAYBACK_SCALE,
  lyrics_romanization_mode: 'enabled',
} satisfies Pick<
  AppConfig,
  | 'separator'
  | 'asr_engine'
  | 'align_backend'
  | 'vocal_detection_threshold_pct'
  | 'whisper_model'
  | 'beam_size'
  | 'batch_size'
  | 'auto_tune'
  | 'mic_monitor_gain'
  | 'mic_latency_compensation_sec'
  | 'combine_multi_channel'
  | 'multiplayer_combine_multi_channel'
  | 'auto_analyze'
  | 'tj_timing'
  | 'master_volume'
  | 'last_background'
  | 'playback_mode'
  | 'lyrics_vertical_position'
  | 'lyrics_horizontal_position'
  | 'lyrics_scale'
  | 'pitch_graph_scale'
  | 'lyrics_romanization_mode'
>;

export const MIC_MONITOR_GAIN_STEP = 0.01;
export const MIC_MONITOR_GAIN_MAX = 2;
export const MIC_LATENCY_STEP = 0.005;
export const MIC_LATENCY_MAX = MAX_MIC_LATENCY_COMPENSATION_SEC;
export const PLAYBACK_SCALE_STEP = 0.05;
// Vocal-detection threshold is stored as a fraction of peak RMS (0-1) but shown
// as a percentage. Capped at 60% since anything higher trims almost everything.
export const VOCAL_THRESHOLD_STEP = 0.01;
export const VOCAL_THRESHOLD_MIN = 0;
export const VOCAL_THRESHOLD_MAX = 0.6;
export const NUMBER_PICKER_SIZE = 16;

export const NAV = {
  tabSegment: 0,
  general: {
    window: 1,
    language: 2,
    microphone: 3,
    micMonitorGain: 4,
    micLatency: 5,
    micTest: 6,
  },
  playback: {
    background: 1,
    mode: 2,
    masterVolume: 3,
    lyricsVerticalPosition: 4,
    lyricsHorizontalPosition: 5,
    lyricsScale: 6,
    pitchGraphScale: 7,
    lyricsRomanizationMode: 8,
  },
} as const;

type AnalysisView = { isParakeet: boolean; autoTune: boolean };

type AnalysisControl =
  | 'separator'
  | 'asrEngine'
  | 'whisperModel'
  | 'autoTune'
  | 'beamSize'
  | 'alignBackend'
  | 'autoAnalyze'
  | 'tjTiming'
  | 'vocalThreshold'
  | 'batchSize';

const ANALYSIS_CONTROLS: { control: AnalysisControl; stops: number }[] = [
  { control: 'separator', stops: 1 },
  { control: 'asrEngine', stops: 1 },
  { control: 'whisperModel', stops: 1 },
  { control: 'autoTune', stops: 2 },
  { control: 'beamSize', stops: NUMBER_PICKER_SIZE },
  { control: 'alignBackend', stops: 1 },
  { control: 'autoAnalyze', stops: 2 },
  { control: 'tjTiming', stops: 2 },
  { control: 'vocalThreshold', stops: 1 },
  { control: 'batchSize', stops: NUMBER_PICKER_SIZE },
];

// The model and beam size are Whisper's own, and the beam and batch size are
// only picked by hand while the app does not pick them.
function shownAnalysisControls({ isParakeet, autoTune }: AnalysisView) {
  const hidden = new Set<AnalysisControl>([
    ...(isParakeet ? (['whisperModel', 'beamSize'] as const) : []),
    ...(autoTune ? (['beamSize', 'batchSize'] as const) : []),
  ]);
  return ANALYSIS_CONTROLS.filter(({ control }) => !hidden.has(control));
}

// Controls that aren't rendered map to -1 so focus rings never match them.
export function getAnalysisNav(view: AnalysisView) {
  const shown = shownAnalysisControls(view);
  const segment = (name: AnalysisControl) => {
    const index = shown.findIndex(({ control }) => control === name);
    return index === -1 ? -1 : index + 1;
  };

  return {
    separator: segment('separator'),
    asrEngine: segment('asrEngine'),
    whisperModel: segment('whisperModel'),
    autoTune: segment('autoTune'),
    beamSize: segment('beamSize'),
    alignBackend: segment('alignBackend'),
    autoAnalyze: segment('autoAnalyze'),
    tjTiming: segment('tjTiming'),
    vocalThreshold: segment('vocalThreshold'),
    batchSize: segment('batchSize'),
  };
}

/** A row of the AI tab with buttons, and how many. */
export type AiModelRow = { name: string; stops: number };

export function getSettingsStops(
  tab: SettingsTab,
  analysisView: AnalysisView,
  hasMultiChannelInput: boolean,
  aiRows: readonly AiModelRow[] = [],
) {
  const tabs = SETTINGS_TABS.length;

  if (tab === 'general') {
    return [tabs, 2, 1, hasMultiChannelInput ? 2 : 1, 1, 2, 2, 2];
  }
  if (tab === 'playback') {
    return [tabs, 2, 1, 1, 1, 1, 1, 1, 2, 2];
  }
  if (tab === 'ai') {
    return [tabs, ...aiRows.map(({ stops }) => stops), 2];
  }
  if (tab === 'log') {
    return [tabs, 2];
  }

  return [tabs, ...shownAnalysisControls(analysisView).map(({ stops }) => stops), 2];
}

/** A name for every row of {@link getSettingsStops}. */
export function getSettingsStopNames(
  tab: SettingsTab,
  analysisView: AnalysisView,
  aiRows: readonly AiModelRow[] = [],
): string[] {
  const rows = (): string[] => {
    if (tab === 'analysis') {
      return shownAnalysisControls(analysisView).map(({ control }) => control);
    }
    if (tab === 'ai') {
      return aiRows.map(({ name }) => name);
    }
    return getSettingsStops(tab, analysisView, false)
      .slice(1, -1)
      .map((_, row) => `${tab}.${row}`);
  };
  return ['tabs', ...rows(), 'footer'];
}
