/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { analysisStage } from './analysis-stage';

void test('analyzer percents map to the step the user sees', () => {
  assert.equal(analysisStage(0), 'preparing');
  assert.equal(analysisStage(2), 'separating');
  assert.equal(analysisStage(50), 'separating');
  assert.equal(analysisStage(51), 'separating', 'stems are encoded to MP3 at 51');
  assert.equal(analysisStage(55), 'lyrics');
  assert.equal(analysisStage(90), 'lyrics');
  assert.equal(analysisStage(95), 'finishing');
  assert.equal(analysisStage(100), 'finishing');
});
