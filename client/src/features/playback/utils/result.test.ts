/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { scoresToSave } from './result';

void test('a song nobody sang leaves no score', () => {
  assert.deepEqual(scoresToSave([{ profile: 'A', score: 0 }]), []);
});

void test('scores are saved for the singers who have a profile', () => {
  const sung = { profile: 'A', score: 512 };
  assert.deepEqual(
    scoresToSave([sung, { profile: null, score: 700 }, { profile: 'B', score: 0 }]),
    [sung],
  );
});

void test('the few points a microphone earns from the speakers are no score', () => {
  const least = { profile: 'A', score: 50 };
  assert.deepEqual(scoresToSave([{ profile: 'A', score: 49 }, least]), [least]);
});
