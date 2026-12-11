/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { analysisQueueSignature } from './analysis-queue-signature';

const analyzingAt = (percent: number) =>
  analysisQueueSignature({ entries: { a: { Analyzing: percent }, b: 'Queued' } });

void test('analysis progress alone does not change the signature', () => {
  assert.equal(analyzingAt(12), analyzingAt(57));
});

void test('a song entering, leaving or changing state changes the signature', () => {
  const base = analysisQueueSignature({ entries: { a: { Analyzing: 40 }, b: 'Queued' } });

  assert.notEqual(base, analysisQueueSignature({ entries: { b: { Analyzing: 0 } } }));
  assert.notEqual(base, analysisQueueSignature({ entries: { a: { Analyzing: 40 } } }));
  assert.notEqual(
    base,
    analysisQueueSignature({ entries: { a: { Failed: 'boom' }, b: 'Queued' } }),
  );
  assert.notEqual(
    analysisQueueSignature({ entries: { a: { Failed: 'one' } } }),
    analysisQueueSignature({ entries: { a: { Failed: 'two' } } }),
  );
});

void test('the order of the entries does not matter', () => {
  assert.equal(
    analysisQueueSignature({ entries: { a: 'Queued', b: { Analyzing: 3 } } }),
    analysisQueueSignature({ entries: { b: { Analyzing: 3 }, a: 'Queued' } }),
  );
});
