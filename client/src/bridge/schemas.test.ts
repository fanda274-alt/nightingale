/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { AppConfig } from '@/types/AppConfig';

import { appConfigSchema } from './schemas';

/** `config.json` as the backend sends it after a few settings were changed. */
const storedConfig = (overrides: Partial<AppConfig>): AppConfig => ({
  data_path: 'C:/Users/me/.nightingale',
  cache_paths: null,
  last_folder: null,
  library_source: null,
  library_sources: [],
  last_theme: null,
  custom_backgrounds: [],
  last_background: null,
  guide_volume: null,
  master_volume: null,
  fullscreen: null,
  playback_mode: null,
  dark_mode: null,
  mic_active: null,
  mic_monitoring: null,
  mic_monitor_gain: null,
  mic_latency_compensation_sec: null,
  combine_multi_channel: null,
  multiplayer_combine_multi_channel: null,
  preferred_mic: null,
  multiplayer_players: null,
  whisper_model: null,
  beam_size: null,
  batch_size: null,
  last_video_flavor: null,
  lyrics_vertical_position: null,
  lyrics_horizontal_position: null,
  lyrics_scale: null,
  pitch_graph_scale: null,
  lyrics_romanization_mode: null,
  separator: null,
  asr_engine: null,
  align_backend: null,
  vocal_detection_threshold_pct: null,
  auto_analyze: null,
  tj_timing: null,
  auto_continue_queue: null,
  song_list_view: null,
  playback_hud_view: null,
  song_list_sort: null,
  language: null,
  language_overrides: null,
  analyzer_setup_version: null,
  light_settings_notice_dismissed: null,
  ...overrides,
});

void test('a config whose library is sorted by every column parses', () => {
  // The library offers a Source column once there are several sources; a
  // config saved sorted by it made every parse fail (custom backgrounds,
  // the web client's start).
  const columns = ['title', 'artist', 'album', 'source', 'duration', 'status'] as const;
  for (const column of columns) {
    const config = storedConfig({ song_list_sort: [{ column, direction: 'ascending' }] });
    assert.deepEqual(appConfigSchema.parse(config), config, column);
  }
});
