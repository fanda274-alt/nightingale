/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { alignForStart, correctDrift, videoTransportAction } from './use-source-video-sync';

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

void test('the video waits while the audio clock holds after a start, resume or seek', () => {
  const paused = { paused: true, ended: false };
  assert.equal(videoTransportAction(true, false, paused), 'none');
  assert.equal(videoTransportAction(true, true, paused), 'play');
});

void test('a playing video pauses while the clock holds after a seek', () => {
  const playing = { paused: false, ended: false };
  assert.equal(videoTransportAction(true, false, playing), 'pause');
  assert.equal(videoTransportAction(true, true, playing), 'none');
});

void test('the tick leaves a paused or ended video alone when playback is paused or over', () => {
  assert.equal(videoTransportAction(false, true, { paused: true, ended: false }), 'none');
  assert.equal(videoTransportAction(true, true, { paused: true, ended: true }), 'none');
});

void test('a video starting a little behind the audio is lined up first', () => {
  // Paused at the pause moment, while the audio played out its last 120 ms.
  const video = { currentTime: 41.88, duration: 180 };
  alignForStart(video, 42);
  assert.equal(video.currentTime, 42);

  const close = { currentTime: 41.98, duration: 180 };
  alignForStart(close, 42);
  assert.equal(close.currentTime, 41.98);
});
