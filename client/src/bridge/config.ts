import type { AnalysisDefaults } from '@/types/AnalysisDefaults';
import type { AnalysisTuning } from '@/types/AnalysisTuning';
import type { AppConfig } from '@/types/AppConfig';
import type { LightAnalysisSuggestion } from '@/types/LightAnalysisSuggestion';

import { createConfigSaveQueue } from './config-save-queue';
import { updateMicMonitorGain } from './microphone';
import { invoke } from './runtime';
import {
  analysisDefaultsSchema,
  analysisTuningSchema,
  appConfigSchema,
  lightAnalysisSuggestionSchema,
} from './schemas';

export function getPreloadedConfig(): AppConfig | undefined {
  if (typeof window === 'undefined') {
    return undefined;
  }

  return window.__NIGHTINGALE_APP_CONFIG__;
}

// One save in flight per window, the rest merged into the next: saves then
// reach the backend in the order this window made them.
const saveQueue = createConfigSaveQueue<AppConfig>(async (changes) => {
  const saved = await invoke<AppConfig>('save_config', { changes });

  if (saved.mic_monitor_gain !== null) {
    updateMicMonitorGain(saved.mic_monitor_gain);
  }

  return saved;
});

/** Includes this window's saves not yet answered, so a refetch can't show an older value. */
export const loadConfig = async (): Promise<AppConfig> => {
  const loaded = await invoke<AppConfig>('load_config');
  return { ...loaded, ...saveQueue.unsettled() };
};

/**
 * Saves only the fields in `changes`. The backend applies them to the config
 * as stored, so a page holding an older copy can't undo what setup, the
 * library or another window saved in the meantime. Saves go out one at a
 * time in the order made (see `createConfigSaveQueue`).
 */
export const saveConfig = async (changes: Partial<AppConfig>): Promise<AppConfig> => {
  return await saveQueue.save(changes);
};

export const analyzerSetupRefreshNeeded = async (): Promise<boolean> => {
  return await invoke<boolean>('analyzer_setup_refresh_needed');
};

/**
 * What to suggest to this CPU-only PC with little memory: lighter Whisper
 * settings and/or the faster vocal separator. `null` when nothing (or once answered).
 */
export const lightAnalysisSettingsSuggested = async (): Promise<LightAnalysisSuggestion | null> => {
  return lightAnalysisSuggestionSchema
    .nullable()
    .parse(await invoke('light_analysis_settings_suggested'));
};

/**
 * Answers the light-settings notice; `apply` switches to the light Whisper
 * settings, `fastSeparator` (only when the user picks it) the separator to Demucs.
 */
export const answerLightAnalysisSettings = async (
  apply: boolean,
  fastSeparator = false,
): Promise<AppConfig> => {
  return appConfigSchema.parse(
    await invoke('answer_light_analysis_settings', { apply, fastSeparator }),
  );
};

/** The analysis settings a fresh install picks on this PC (light ones without a GPU). */
export const analysisDefaults = async (): Promise<AnalysisDefaults> => {
  return analysisDefaultsSchema.parse(await invoke('analysis_defaults'));
};

/** This PC's hardware and the beam and batch size that suit it. */
export const analysisTuning = async (): Promise<AnalysisTuning> => {
  return analysisTuningSchema.parse(await invoke('analysis_tuning'));
};
