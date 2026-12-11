/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { Segment } from '@/types/Transcript';

import { findCurrentSegment, lineJumpTarget } from './lyrics-gap';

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
