/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { Word } from '@/types/Transcript';

import { wordFill } from './word-fill';

const word = (extra: Partial<Word> = {}): Word => ({ word: 'a', start: 1, end: 2, ...extra });

void test('word fill moves evenly with the default lead', () => {
  assert.equal(wordFill(word(), 0.75, true), 0);
  assert.ok(Math.abs(wordFill(word(), 1.25, true) - 0.5) < 1e-9);
  assert.equal(wordFill(word(), 1.75, true), 1);
});

void test('word fill honours a zero lead', () => {
  assert.ok(Math.abs(wordFill(word({ lead: 0 }), 1.5, true) - 0.5) < 1e-9);
});
