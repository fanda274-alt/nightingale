import type { AppConfig } from '@/types/AppConfig';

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

/** True when this CPU-only PC with little memory has heavy analysis settings saved. */
export const lightAnalysisSettingsSuggested = async (): Promise<boolean> => {
  return await invoke<boolean>('light_analysis_settings_suggested');
};

/** Answers the light-settings notice; `apply` switches to the light Whisper settings. */
export const answerLightAnalysisSettings = async (apply: boolean): Promise<AppConfig> => {
  return await invoke<AppConfig>('answer_light_analysis_settings', { apply });
};
