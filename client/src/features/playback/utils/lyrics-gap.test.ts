/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { Segment } from '@/types/Transcript';

import {
  findCurrentSegment,
  lineJumpTarget,
  LYRICS_LEAD,
  segmentVisibility,
  WORD_HIGHLIGHT_LEAD,
} from './lyrics-gap';
import { wordFill } from './word-fill';

const seg = (start: number, end: number): Segment => ({ text: '', start, end, words: [] });

// Intro until 10 s, a short gap after line 1 and a long break after line 2.
const lines = [seg(10, 14), seg(15, 19), seg(30, 34)];

void test('the shown line is the upcoming one in the intro and in a long break', () => {
  assert.equal(findCurrentSegment(lines, 2, 0), 0);
  assert.equal(findCurrentSegment(lines, 25, 0), 2);
});

void test('next line in the intro goes to the first line, not the second', () => {
  assert.equal(lineJumpTarget(lines, 2, 0, 1).target, 0);
  assert.equal(lineJumpTarget(lines, 2, 0, -1).target, -1);
});

void test('next line in a long break goes to the line after the break', () => {
  assert.equal(lineJumpTarget(lines, 25, 0, 1).target, 2);
  assert.equal(lineJumpTarget(lines, 25, 0, -1).target, 1);
});

void test('while a line is sung, jumps go to its neighbours', () => {
  assert.equal(lineJumpTarget(lines, 16, 0, 1).target, 2);
  assert.equal(lineJumpTarget(lines, 16, 0, -1).target, 0);
  // Landing on a line's start keeps it as the current line.
  assert.equal(lineJumpTarget(lines, 15, 0, 1).target, 2);
});

void test('there is no next line after the last one or without lyrics', () => {
  assert.equal(lineJumpTarget(lines, 32, 2, 1).target, -1);
  assert.deepEqual(lineJumpTarget([], 3, 0, 1), { index: -1, target: -1 });
});

void test('jumps leave lines that start at the same moment', () => {
  // Lines 1-4 as some stored transcripts have them: almost or exactly on one instant.
  const piled = [
    seg(156, 159.5),
    seg(163.24, 163.32),
    seg(163.32, 163.32),
    seg(163.32, 163.32),
    seg(163.32, 168.1),
    seg(170.5, 173),
  ];
  // Each press lands on a line and plays 0.4 s of it before the next one.
  const presses = (from: number, delta: 1 | -1): number[] => {
    const seen: number[] = [];
    let time = from;

    for (;;) {
      const { target } = lineJumpTarget(piled, time, 0, delta);
      if (target < 0 || seen.length > 5) {
        return seen;
      }
      seen.push(target);
      time = piled[target].start + 0.4;
    }
  };

  assert.deepEqual(presses(171, -1), [4, 0]);
  assert.deepEqual(presses(157, 1), [1, 5]);
});

void test('a first line after a short intro shows with its countdown before it is sung', () => {
  const shortIntro = [seg(2, 5), seg(6, 9)];
  const early = segmentVisibility(shortIntro, 0, 0.5);
  assert.equal(early.showCurrent, true);
  assert.equal(early.showCountdown, true);
  assert.equal(early.showNext, true);
});

void test('a first line after a long intro waits for its countdown', () => {
  assert.equal(segmentVisibility(lines, 0, 2).showCurrent, false);
  assert.equal(segmentVisibility(lines, 0, 7.5).showCountdown, true);
});

void test('a line after a short gap gets no countdown', () => {
  const visibility = segmentVisibility(lines, 1, 14.9);
  assert.equal(visibility.showCountdown, false);
  assert.equal(visibility.showCurrent, true);
});

void test('a line counted down in place starts its colour at the word lead, not later', () => {
  const word = { word: 'a', start: 10, end: 10.4 };
  const counted: Segment[] = [{ text: 'a', start: 10, end: 10.4, words: [word] }];
  const fill = (time: number) =>
    wordFill(word, time, segmentVisibility(counted, 0, time).showCurrent);
  // Before the lead nothing is coloured; inside it the wipe has begun.
  assert.equal(fill(10 - WORD_HIGHLIGHT_LEAD - 0.01), 0);
  const justBeforeActive = fill(10 - LYRICS_LEAD - 0.001);
  assert.ok(justBeforeActive > 0);
  // Turning active does not make the wipe jump.
  assert.ok(fill(10 - LYRICS_LEAD) - justBeforeActive < 0.01);
});
