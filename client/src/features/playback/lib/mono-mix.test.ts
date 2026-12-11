/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { mixToMono } from './mono-mix';

void test('mono mix averages the channels', () => {
  const out = new Float32Array(3);
  mixToMono([new Float32Array([1, 0.5, -1]), new Float32Array([0, 0.5, 1])], out);
  assert.deepEqual([...out], [0.5, 0.5, 0]);
});

void test('mono mix copies a single channel', () => {
  const out = new Float32Array(2);
  mixToMono([new Float32Array([0.25, -0.25])], out);
  assert.deepEqual([...out], [0.25, -0.25]);
});

void test('mono mix may write over its first input', () => {
  const left = new Float32Array([1, -1]);
  mixToMono([left, new Float32Array([0, 0])], left);
  assert.deepEqual([...left], [0.5, -0.5]);
});

void test('mono mix of no channels is silence', () => {
  const out = new Float32Array([1, 1]);
  mixToMono([], out);
  assert.deepEqual([...out], [0, 0]);
});
