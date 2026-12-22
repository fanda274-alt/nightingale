/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  NUMBER_PICKER_SIZE,
  getAnalysisNav,
  getSettingsStopNames,
  getSettingsStops,
} from '@/features/settings/components/constants';
import type { AnalysisTuning } from '@/types/AnalysisTuning';

import { hardwareSummary } from './analysis-tuning';

const CLINIC_PC: AnalysisTuning = {
  cpu_name: '13th Gen Intel(R) Core(TM) i7-13700',
  cpu_threads: 24,
  memory_gib: 31.75,
  gpu_name: null,
  gpu_memory_gib: null,
  beam_size: 5,
  batch_size: 2,
};

void test('the hardware line names the CPU, the memory and the graphics card', () => {
  assert.equal(
    hardwareSummary(CLINIC_PC),
    '13th Gen Intel Core i7-13700 · 32 GB · no NVIDIA graphics card',
  );
  assert.equal(
    hardwareSummary({
      ...CLINIC_PC,
      gpu_name: 'NVIDIA GeForce RTX 5070',
      gpu_memory_gib: 11.94,
    }),
    '13th Gen Intel Core i7-13700 · 32 GB · NVIDIA GeForce RTX 5070 (12 GB)',
  );
});

void test('hardware that could not be read is left out', () => {
  assert.equal(
    hardwareSummary({ ...CLINIC_PC, cpu_name: null, memory_gib: null, gpu_name: 'NVIDIA' }),
    'CPU with 24 threads · NVIDIA',
  );
});

void test('every analysis control has its own stops, whatever is shown', () => {
  for (const isParakeet of [false, true]) {
    for (const autoTune of [false, true]) {
      const view = { isParakeet, autoTune };
      const nav = getAnalysisNav(view);
      const stops = getSettingsStops('analysis', view, false);
      const shown = Object.values(nav).filter((segment) => segment !== -1);
      // One segment per shown control, between the tabs and the footer.
      assert.deepEqual(
        shown.toSorted((a, b) => a - b),
        Array.from({ length: stops.length - 2 }, (_, index) => index + 1),
      );
      const names = getSettingsStopNames('analysis', view);
      assert.equal(names.length, stops.length);
      assert.equal(names[nav.vocalThreshold], 'vocalThreshold');
      assert.equal(stops[nav.autoTune], 2);
      assert.equal(nav.whisperModel === -1, isParakeet);
      assert.equal(nav.beamSize === -1, isParakeet || autoTune);
      assert.equal(nav.batchSize === -1, autoTune);
      if (!autoTune) {
        assert.equal(stops[nav.batchSize], NUMBER_PICKER_SIZE);
      }
    }
  }
});
