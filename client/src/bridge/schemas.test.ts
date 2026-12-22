/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { AnalysisDefaults } from '@/types/AnalysisDefaults';
import type { AnalysisTuning } from '@/types/AnalysisTuning';
import type { AppConfig } from '@/types/AppConfig';
import type { LightAnalysisSuggestion } from '@/types/LightAnalysisSuggestion';
import type { LrclibCandidate } from '@/types/LrclibCandidate';

import {
  analysisDefaultsSchema,
  analysisTuningSchema,
  appConfigSchema,
  lightAnalysisSuggestionSchema,
  lrclibCandidatesSchema,
} from './schemas';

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
  auto_tune: null,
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

void test('the light-settings notice and the analysis defaults parse as the backend sends them', () => {
  const suggestion: LightAnalysisSuggestion = { heavy_transcription: true, slow_separator: false };
  assert.deepEqual(lightAnalysisSuggestionSchema.nullable().parse(suggestion), suggestion);
  assert.equal(lightAnalysisSuggestionSchema.nullable().parse(null), null, 'once answered');
  assert.throws(() => lightAnalysisSuggestionSchema.parse({ heavy_transcription: true }));

  const defaults: AnalysisDefaults = {
    cpu_only: true,
    separator: 'demucs',
    whisper_model: 'large-v3-turbo',
    beam_size: 2,
    batch_size: 1,
  };
  assert.deepEqual(analysisDefaultsSchema.parse(defaults), defaults);
  assert.throws(() => analysisDefaultsSchema.parse({ ...defaults, beam_size: '2' }));
});

void test('the hardware found and the beam and batch size picked for it parse', () => {
  const cpuOnly: AnalysisTuning = {
    cpu_name: '13th Gen Intel(R) Core(TM) i7-13700',
    cpu_threads: 24,
    memory_gib: 31.75,
    gpu_name: null,
    gpu_memory_gib: null,
    beam_size: 5,
    batch_size: 4,
  };
  assert.deepEqual(analysisTuningSchema.parse(cpuOnly), cpuOnly);
  const unknown = { ...cpuOnly, cpu_name: null, memory_gib: null, gpu_name: 'NVIDIA' };
  assert.deepEqual(analysisTuningSchema.parse(unknown), unknown);
});

void test('internet lyrics candidates parse with and without synced lyrics', () => {
  const candidates: LrclibCandidate[] = [
    {
      track_name: '좋은 날',
      artist_name: '아이유',
      album_name: 'Real',
      duration_secs: 233.5,
      lines: ['어쩜 이렇게 하늘은', '더 파란 건지'],
      synced_lyrics: '[00:12.30] 어쩜 이렇게 하늘은',
      source: 'LRCLIB',
    },
    {
      track_name: 'Song',
      artist_name: 'Artist',
      album_name: '',
      duration_secs: 0,
      lines: [],
      synced_lyrics: null,
      source: 'NetEase',
    },
  ];
  assert.deepEqual(lrclibCandidatesSchema.parse(candidates), candidates);
  assert.throws(() => lrclibCandidatesSchema.parse([{ ...candidates[0], lines: null }]));
  assert.throws(() => lrclibCandidatesSchema.parse({ candidates }));
});
