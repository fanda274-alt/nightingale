/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { snapToTarget } from './use-source-video-sync';

void test('a tempo change snaps the video only when the target moved far', () => {
  const video = { currentTime: 10, duration: 180 };
  assert.equal(snapToTarget(video, 10.3, 0.5), false);
  assert.equal(video.currentTime, 10);
  assert.equal(snapToTarget(video, 12, 0.5), true);
  assert.equal(video.currentTime, 12);
});

void test('a snap past the end of a shorter video lands on its last frame', () => {
  const video = { currentTime: 10, duration: 180 };
  snapToTarget(video, 200, 0.5);
  assert.ok(Math.abs(video.currentTime - 179.95) < 1e-9);
  // Already resting there: no second seek.
  assert.equal(snapToTarget(video, 200, 0.5), false);
});
