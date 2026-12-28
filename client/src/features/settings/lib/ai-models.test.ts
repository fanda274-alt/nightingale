/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { getSettingsStopNames, getSettingsStops } from '@/features/settings/components/constants';
import type { AiModel } from '@/types/AiModel';

import { aiModelButtons, aiModelRows, offersUpdate } from './ai-models';

const VIEW = { isParakeet: false, autoTune: true };

const model = (changes: Partial<AiModel> = {}): AiModel => ({
  role: 'qwen_aligner',
  name: 'Qwen3 ForcedAligner 0.6B',
  released: '2026-06',
  used: true,
  update: null,
  previous: null,
  progress: null,
  error: null,
  ...changes,
});

const update = { name: 'New', released: '2026-12', bytes: 1_840_000_000 };
const progress = { done: 1, total: 2 };

void test('the buttons follow what can be done with a model', () => {
  assert.deepEqual(aiModelButtons(model()), []);
  assert.deepEqual(aiModelButtons(model({ update })), ['update']);
  assert.deepEqual(aiModelButtons(model({ previous: 'Old' })), ['goBack']);
  assert.deepEqual(aiModelButtons(model({ update, previous: 'Old' })), ['update', 'goBack']);
  assert.deepEqual(aiModelButtons(model({ update, previous: 'Old', progress })), ['stop']);
});

void test('a model this PC does not use is not offered for download', () => {
  assert.deepEqual(aiModelButtons(model({ used: false, update })), []);
  assert.deepEqual(aiModelButtons(model({ used: false, update, previous: 'Old' })), ['goBack']);
  assert.deepEqual(aiModelButtons(model({ used: false, update, progress })), ['stop']);
  assert.equal(offersUpdate([model({ used: false, update })]), false);
  assert.equal(offersUpdate([model(), model({ update })]), true);
  assert.equal(offersUpdate(undefined), false);
});

void test('going back to the previous version takes the mark off the tab', () => {
  const kept = { ...update, bytes: 0 };
  assert.deepEqual(aiModelButtons(model({ update: kept })), ['update']);
  assert.equal(offersUpdate([model({ update: kept })]), false);
});

void test('every button of the AI tab is one stop of the remote', () => {
  const rows = aiModelRows([
    model({ role: 'karaoke_separator' }),
    model({ update, previous: 'Old' }),
    model({ role: 'korean_aligner', previous: 'Old' }),
  ]);
  const stops = getSettingsStops('ai', VIEW, false, rows);
  assert.deepEqual(stops.slice(1), [2, 1, 1, 2]);
  assert.deepEqual(getSettingsStopNames('ai', VIEW, rows), [
    'tabs',
    'ai.qwen_aligner',
    'ai.korean_aligner',
    'ai.check',
    'footer',
  ]);
  assert.deepEqual(getSettingsStops('ai', VIEW, false, aiModelRows(undefined)).slice(1), [1, 2]);
});
