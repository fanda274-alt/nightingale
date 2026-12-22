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

/** `count` words, one every `step` seconds. */
const fastLine = (count: number, step: number, text = 'w'): Segment => {
  const words: Word[] = Array.from({ length: count }, (_, i) => ({
    word: text,
    start: i * step,
    end: (i + 1) * step,
  }));
  return { text: '', start: 0, end: count * step, words };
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

// Korean lyrics pasted with no line breaks: one line runs through an
// instrumental break that the even 6 + 5 chunks would straddle.
const timed = (text: string, from: number): Word[] =>
  text.split(' ').map((word, i) => ({ word, start: from + i * 0.6, end: from + i * 0.6 + 0.5 }));

void test('an over-long line is cut at a pause long enough for a countdown', () => {
  const before = timed('어쩜 이렇게 하늘은 파란 건지', 10);
  const after = timed('오늘따라 왜 바람은 또 완벽한지 그냥 좋아', 25);
  const words = [...before, ...after];
  const segments = splitLongSegments([
    { text: words.map((w) => w.word).join(' '), start: 10, end: after[6].end, words },
  ]);
  assert.deepEqual(
    segments.map((segment) => segment.text),
    ['어쩜 이렇게 하늘은 파란 건지', '오늘따라 왜 바람은 또 완벽한지 그냥 좋아'],
  );
  assert.equal(segments[0].end, before[4].end);
  assert.equal(segments[1].start, 25);
});

void test('a short line keeps a pause inside it', () => {
  const words = [...timed('사랑해 너를', 0), ...timed('정말로', 10)];
  const seg: Segment = { text: '사랑해 너를 정말로', start: 0, end: 10.5, words };
  assert.deepEqual(splitLongSegments([seg]), [seg]);
});

void test('a line sung too fast to read in halves stays whole if it fits the screen', () => {
  assert.deepEqual(sizes(splitLongSegments([fastLine(9, 0.11, '노래')])), [9]);
  // Slow enough to read each half.
  assert.deepEqual(sizes(splitLongSegments([fastLine(9, 0.3, '노래')])), [5, 4]);
  // Too long for the screen.
  assert.deepEqual(sizes(splitLongSegments([fastLine(20, 0.05, '노래')])), [7, 7, 6]);
  assert.deepEqual(sizes(splitLongSegments([fastLine(9, 0.11, '노래노래노래')])), [5, 4]);
});
