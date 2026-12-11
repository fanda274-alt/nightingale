/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createConfigSaveQueue, mergeChanges } from './config-save-queue';

type Config = {
  volume: number;
  fullscreen: boolean;
  view: string;
};

const initial: Config = { volume: 1, fullscreen: false, view: 'list' };

/** A fake backend whose replies the test releases one at a time. */
function fakeBackend() {
  let stored = { ...initial };
  const sent: Partial<Config>[] = [];
  const replies: (() => void)[] = [];
  const failNext = { value: false };
  const send = (changes: Partial<Config>) =>
    new Promise<Config>((resolve, reject) => {
      sent.push(changes);
      replies.push(() => {
        if (failNext.value) {
          failNext.value = false;
          reject(new Error('invalid'));
          return;
        }
        stored = { ...stored, ...changes };
        resolve({ ...stored });
      });
    });
  const reply = async () => {
    replies.shift()?.();
    await new Promise((resolve) => setImmediate(resolve));
  };
  return { send, sent, reply, failNext, stored: () => stored };
}

void test('later values win when changes merge', () => {
  assert.deepEqual(mergeChanges<Config>(null, { volume: 0.2 }), { volume: 0.2 });
  assert.deepEqual(mergeChanges<Config>({ volume: 0.2, view: 'grid' }, { volume: 0.5 }), {
    volume: 0.5,
    view: 'grid',
  });
});

void test('one save in flight; changes made meanwhile go out merged, in order', async () => {
  const backend = fakeBackend();
  const queue = createConfigSaveQueue(backend.send);

  const first = queue.save({ volume: 0.1 });
  const second = queue.save({ volume: 0.2 });
  const third = queue.save({ volume: 0.3, view: 'grid' });
  assert.deepEqual(backend.sent, [{ volume: 0.1 }]);
  assert.deepEqual(queue.unsettled(), { volume: 0.3, view: 'grid' });

  await backend.reply();
  assert.deepEqual(backend.sent, [{ volume: 0.1 }, { volume: 0.3, view: 'grid' }]);
  // The first reply already shows the values still waiting to go out.
  assert.deepEqual(await first, { volume: 0.3, fullscreen: false, view: 'grid' });

  await backend.reply();
  assert.deepEqual(await second, { volume: 0.3, fullscreen: false, view: 'grid' });
  assert.deepEqual(await third, { volume: 0.3, fullscreen: false, view: 'grid' });
  assert.equal(backend.stored().volume, 0.3);
  assert.deepEqual(queue.unsettled(), {});
});

void test('a toggle pressed twice ends on the second value', async () => {
  const backend = fakeBackend();
  const queue = createConfigSaveQueue(backend.send);

  void queue.save({ fullscreen: true });
  const last = queue.save({ fullscreen: false });
  await backend.reply();
  await backend.reply();

  assert.equal((await last).fullscreen, false);
  assert.equal(backend.stored().fullscreen, false);
});

void test('a failed save rejects its callers and later saves still go out', async () => {
  const backend = fakeBackend();
  const queue = createConfigSaveQueue(backend.send);

  backend.failNext.value = true;
  const failed = queue.save({ view: 'bad' });
  const later = queue.save({ volume: 0.4 });
  const rejected = assert.rejects(failed, /invalid/);
  await backend.reply();
  await rejected;
  assert.deepEqual(backend.sent, [{ view: 'bad' }, { volume: 0.4 }]);

  await backend.reply();
  assert.equal((await later).volume, 0.4);
  assert.equal(backend.stored().view, 'list');
});
