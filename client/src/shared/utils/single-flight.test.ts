/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { singleFlight } from './single-flight';

void test('a second press while the first one runs is ignored', async () => {
  let calls = 0;
  let finish: (() => void) | undefined;
  const press = singleFlight(async () => {
    calls += 1;
    await new Promise<void>((resolve) => {
      finish = resolve;
    });
  });

  const first = press();
  await press();
  assert.equal(calls, 1);

  finish?.();
  await first;
  const again = press();
  assert.equal(calls, 2, 'once the work is over the button works again');
  finish?.();
  await again;
});

void test('a failed press does not lock the button', async () => {
  let calls = 0;
  const press = singleFlight(() => {
    calls += 1;
    throw new Error('IPC failed');
  });

  await assert.rejects(press());
  await assert.rejects(press());
  assert.equal(calls, 2);
});
