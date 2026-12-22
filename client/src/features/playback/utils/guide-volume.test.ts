/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { rememberGuideVolume, steppedVolume, toggledGuideVolume } from './guide-volume';

void test('switching the guide vocals on again brings back the volume they had', () => {
  assert.equal(toggledGuideVolume(0), 0.3, 'nothing to bring back yet');

  rememberGuideVolume(0.1);
  assert.equal(toggledGuideVolume(0.1), 0);
  rememberGuideVolume(0);
  assert.equal(toggledGuideVolume(0), 0.1);
});

const down = (volume: number): number => steppedVolume(volume, -0.1);

void test('steps down from 30 % end at exactly 0', () => {
  assert.deepEqual([down(0.3), down(down(0.3)), down(down(down(0.3)))], [0.2, 0.1, 0]);
  assert.equal(down(0), 0);
  assert.equal(steppedVolume(0.95, 0.1), 1);
});
