/// <reference types="node" />
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { followStop } from './follow-stop';

const byHand = ['tabs', 'autoTune', 'beamSize', 'vocalThreshold', 'batchSize', 'footer'];
const automatic = ['tabs', 'autoTune', 'vocalThreshold', 'footer'];

void test('the ring stays on its control when controls above it come or go', () => {
  assert.equal(followStop(byHand, automatic, 3), 2);
  assert.equal(followStop(byHand, automatic, 5), 3);
  assert.equal(followStop(automatic, byHand, 3), 5);
  assert.equal(followStop(byHand, automatic, 0), 0);
});

void test('a control that is gone hands the ring to the one above it, never to the one below', () => {
  assert.equal(followStop(byHand, automatic, 2), 1);
  assert.equal(followStop(byHand, automatic, 4), 2);
  assert.equal(followStop(['tabs', 'a', 'b'], ['tabs', 'c'], 2), 0);
});
