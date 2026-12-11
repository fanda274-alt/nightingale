/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { Segment, Word } from '@/types/Transcript';

import { splitLongSegments } from './transcript-segments';

const line = (count: number): Segment => {
  const words: Word[] = Array.from({ length: count }, (_, i) => ({
    word: `w${i}`,
    start: i,
    end: i + 0.5,
  }));
  return { text: '', start: 0, end: count, words };
};

const sizes = (segments: Segment[]) => segments.map((segment) => segment.words.length);

void test('long lines split into even chunks without a lone last word', () => {
  assert.deepEqual(sizes(splitLongSegments([line(9)])), [5, 4]);
  assert.deepEqual(sizes(splitLongSegments([line(17)])), [6, 6, 5]);
  assert.deepEqual(sizes(splitLongSegments([line(16)])), [8, 8]);
  assert.deepEqual(sizes(splitLongSegments([line(8)])), [8]);
});

void test('split chunks keep their word timings', () => {
  const [first, second] = splitLongSegments([line(9)]);
  assert.equal(first.start, 0);
  assert.equal(first.end, 4.5);
  assert.equal(second.start, 5);
  assert.equal(second.text, 'w5 w6 w7 w8');
});
