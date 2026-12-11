/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { audibleTime, MAX_OUTPUT_DELAY_SEC, outputDelaySec } from './audio-clock';

void test('output delay adds base and output latency', () => {
  assert.ok(Math.abs(outputDelaySec({ baseLatency: 0.01, outputLatency: 0.09 }) - 0.1) < 1e-9);
});

void test('output delay ignores missing or invalid reports', () => {
  assert.equal(outputDelaySec({}), 0);
  assert.equal(outputDelaySec({ baseLatency: Number.NaN, outputLatency: -1 }), 0);
  assert.equal(outputDelaySec({ outputLatency: Number.POSITIVE_INFINITY }), 0);
  assert.equal(outputDelaySec({ outputLatency: 0.04 }), 0.04);
});

void test('output delay is capped', () => {
  assert.equal(outputDelaySec({ baseLatency: 0.3, outputLatency: 2 }), MAX_OUTPUT_DELAY_SEC);
});

void test('audible time trails the render position by the delay', () => {
  assert.ok(Math.abs(audibleTime(10, 0, 0.12) - 9.88) < 1e-9);
  assert.equal(audibleTime(10, 0, 0), 10);
});

void test('audible time holds at the start offset while the first samples travel', () => {
  assert.equal(audibleTime(30.05, 30, 0.12), 30);
  assert.equal(audibleTime(0.01, 0, 0.12), 0);
});
