/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { DEFAULTS } from '@/features/settings/components/constants';

import { restoredDefaults, separatorCpuTime, separatorOptions } from './analysis-defaults';

const CPU_ONLY = {
  cpu_only: true,
  separator: 'demucs',
  whisper_model: 'large-v3-turbo',
  beam_size: 2,
  batch_size: 1,
};

void test('restore defaults on a CPU-only PC writes the light analysis settings', () => {
  const restored = restoredDefaults(CPU_ONLY);
  assert.equal(restored.separator, 'demucs');
  assert.equal(restored.whisper_model, 'large-v3-turbo');
  assert.equal(restored.beam_size, 2);
  assert.equal(restored.batch_size, 1);
  // Everything else is the usual defaults.
  assert.equal(restored.master_volume, DEFAULTS.master_volume);
  assert.equal(restored.asr_engine, DEFAULTS.asr_engine);
});

void test('restore defaults with a GPU, or unknown, keeps the full settings', () => {
  const gpu = { ...CPU_ONLY, cpu_only: false, separator: 'karaoke', whisper_model: 'large-v3' };
  assert.equal(restoredDefaults({ ...gpu, beam_size: 8, batch_size: 8 }).separator, 'karaoke');
  assert.deepEqual(restoredDefaults(undefined), DEFAULTS);
});

void test('separator time notes show only without a GPU', () => {
  assert.equal(separatorCpuTime('karaoke', true), 'settings.separatorCpuTime.karaoke');
  assert.equal(separatorCpuTime('demucs', true), 'settings.separatorCpuTime.demucs');
  assert.equal(separatorCpuTime('karaoke', false), undefined);
  assert.equal(separatorCpuTime('demucs', false), undefined);
  assert.equal(separatorCpuTime('other', true), undefined);
});

void test('separator options carry the time note only without a GPU', () => {
  const descriptions = separatorOptions(true).map((option) => option.description ?? '');
  assert.match(descriptions[0] ?? '', /20–30 minutes per song/);
  assert.match(descriptions[1] ?? '', /1–2 minutes per song/);
  for (const option of separatorOptions(false)) {
    assert.doesNotMatch(option.description ?? '', /per song/);
  }
});
