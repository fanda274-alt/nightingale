/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createSerialSender } from './serial-sender';

/** A fake backend whose replies the test releases one at a time. */
function fakeBackend() {
  const started: string[] = [];
  const replies: { ok: boolean; release: () => void }[] = [];
  const send = (value: string) =>
    new Promise<void>((resolve, reject) => {
      started.push(value);
      const entry = {
        ok: true,
        release: () => (entry.ok ? resolve() : reject(new Error('failed'))),
      };
      replies.push(entry);
    });
  return { send, started, replies };
}

/** Lets queued promise callbacks run (a macrotask turn runs every microtask). */
const settle = () => new Promise((resolve) => setImmediate(resolve));

void test('a later value is not sent before the earlier one settles', async () => {
  const backend = fakeBackend();
  const publish = createSerialSender(backend.send);

  const idle = publish('idle');
  const active = publish('active');
  await settle();
  assert.deepEqual(backend.started, ['idle']);

  backend.replies[0].release();
  await idle;
  await settle();
  assert.deepEqual(backend.started, ['idle', 'active']);

  backend.replies[1].release();
  await active;
});

void test('a failed send still lets the next one go out, and reports its own error', async () => {
  const backend = fakeBackend();
  const publish = createSerialSender(backend.send);

  const first = publish('first');
  const second = publish('second');
  await settle();
  backend.replies[0].ok = false;
  backend.replies[0].release();
  await assert.rejects(first);
  await settle();
  assert.deepEqual(backend.started, ['first', 'second']);
  backend.replies[1].release();
  await second;
});
