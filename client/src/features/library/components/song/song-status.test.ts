/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { getSongStatusInfo } from './song-status';

void test('a failed re-timing of an analyzed song still plays and shows the failure', () => {
  const kept = getSongStatusInfo(true, { Failed: 'Server crashed' });
  assert.equal(kept.isReady, true);
  assert.equal(kept.variant, 'destructive');
  assert.equal(kept.failureMessage, 'Server crashed');

  const firstAnalysis = getSongStatusInfo(false, { Failed: 'Server crashed' });
  assert.notEqual(firstAnalysis.isReady, true);
  assert.equal(firstAnalysis.failureMessage, 'Server crashed');
});
