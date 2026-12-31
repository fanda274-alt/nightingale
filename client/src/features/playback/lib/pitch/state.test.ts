/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { analyzeReferencePitches, PitchScoring } from './state';

/** Sings a perfect `seconds` of a song at `fps` scoring ticks a second. */
function perfectRun(fps: number, seconds: number): number {
  const scoring = new PitchScoring(seconds);
  const frames = Math.round(seconds * fps);
  for (let i = 1; i <= frames; i++) {
    scoring.accumulate(i / fps, 440, 440, 1);
  }
  return scoring.score();
}

void test('a perfect run scores the same at any frame rate', () => {
  assert.equal(perfectRun(30, 20), 1000);
  assert.equal(perfectRun(8, 20), 1000);
  assert.equal(perfectRun(4, 20), 1000);
});

void test('a forward seek earns nothing for the skipped time', () => {
  const scoring = new PitchScoring(10);
  for (let i = 1; i <= 30; i++) {
    scoring.accumulate(i / 30, 440, 440, 1);
  }
  scoring.accumulate(9, 440, 440, 1);
  assert.equal(scoring.score(), 100);
});

void test('a seek back takes back what was earned past it', () => {
  const scoring = new PitchScoring(10);
  for (let i = 1; i <= 60; i++) {
    scoring.accumulate(i / 30, 440, 440, 1);
  }
  scoring.accumulate(1, 440, 440, 1);
  assert.equal(scoring.score(), 100);
});

void test('the vocals are gone through once for all singers of a song', () => {
  const samples = Float32Array.from({ length: 44100 }, (_, i) =>
    Math.sin((2 * Math.PI * 220 * i) / 44100),
  );
  let reads = 0;
  const vocals = {
    sampleRate: 44100,
    numberOfChannels: 1,
    getChannelData: () => {
      reads += 1;
      return samples;
    },
  };

  const track = analyzeReferencePitches(vocals);
  assert.ok(track.singableTime > 0.8);
  assert.deepEqual(analyzeReferencePitches(vocals), track);
  assert.equal(reads, 1);
});
