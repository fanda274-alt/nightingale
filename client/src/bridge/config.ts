import type { AnalysisDefaults } from '@/types/AnalysisDefaults';
import type { AppConfig } from '@/types/AppConfig';
import type { LightAnalysisSuggestion } from '@/types/LightAnalysisSuggestion';

import { updateMicMonitorGain } from './microphone';
import { invoke } from './runtime';

export function getPreloadedConfig(): AppConfig | undefined {
  if (typeof window === 'undefined') {
    return undefined;
  }

  return window.__NIGHTINGALE_APP_CONFIG__;
}

export const loadConfig = async (): Promise<AppConfig> => {
  return await invoke<AppConfig>('load_config');
};

/**
 * Saves only the fields in `changes`. The backend applies them to the config
 * as stored, so a page holding an older copy can't undo what setup, the
 * library or another window saved in the meantime.
 */
export const saveConfig = async (changes: Partial<AppConfig>): Promise<AppConfig> => {
  const saved = await invoke<AppConfig>('save_config', { changes });

  if (saved.mic_monitor_gain !== null) {
    updateMicMonitorGain(saved.mic_monitor_gain);
  }

  return saved;
};

export const analyzerSetupRefreshNeeded = async (): Promise<boolean> => {
  return await invoke<boolean>('analyzer_setup_refresh_needed');
};

/**
 * What to suggest to this CPU-only PC with little memory: lighter Whisper
 * settings and/or the faster vocal separator. `null` when nothing (or once answered).
 */
export const lightAnalysisSettingsSuggested = async (): Promise<LightAnalysisSuggestion | null> => {
  return await invoke<LightAnalysisSuggestion | null>('light_analysis_settings_suggested');
};

/**
 * Answers the light-settings notice; `apply` switches to the light Whisper
 * settings, `fastSeparator` (only when the user picks it) the separator to Demucs.
 */
export const answerLightAnalysisSettings = async (
  apply: boolean,
  fastSeparator = false,
): Promise<AppConfig> => {
  return await invoke<AppConfig>('answer_light_analysis_settings', { apply, fastSeparator });
};

/** The analysis settings a fresh install picks on this PC (light ones without a GPU). */
export const analysisDefaults = async (): Promise<AnalysisDefaults> => {
  return await invoke<AnalysisDefaults>('analysis_defaults');
};
