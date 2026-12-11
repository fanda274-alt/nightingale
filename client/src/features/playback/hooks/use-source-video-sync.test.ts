/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { correctDrift } from './use-source-video-sync';

void test('a video shorter than the audio is not re-seeked once it reached its end', () => {
  const video = { currentTime: 179.95, duration: 180 };
  const lastSync = { current: 0 };
  correctDrift(video, 185, lastSync, 'throttled');
  assert.equal(video.currentTime, 179.95);
  assert.equal(lastSync.current, 0);
});

void test('drift inside the video still snaps, clamped to its end', () => {
  const video = { currentTime: 10, duration: 180 };
  const lastSync = { current: 0 };
  correctDrift(video, 12, lastSync, 'aggressive');
  assert.equal(video.currentTime, 12);

  correctDrift(video, 200, { current: 0 }, 'aggressive');
  assert.ok(Math.abs(video.currentTime - 179.95) < 1e-9);
});
