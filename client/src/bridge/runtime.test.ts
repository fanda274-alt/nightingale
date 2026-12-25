/// <reference types="node" />

import assert from 'node:assert/strict';
import { mock, test } from 'node:test';

/** A browser WebSocket the test opens, drops and fails by hand. */
class FakeSocket extends EventTarget {
  static readonly OPEN = 1;
  static all: FakeSocket[] = [];
  readyState = 0;
  readonly url: string;
  readonly sentByPage: string[] = [];

  constructor(url: string) {
    super();
    this.url = url;
    FakeSocket.all.push(this);
  }

  open(): void {
    this.readyState = FakeSocket.OPEN;
    this.dispatchEvent(new Event('open'));
  }

  /** The signal drops (or the try fails): browsers send 'error', then 'close'. */
  lose(): void {
    this.readyState = 3;
    this.dispatchEvent(new Event('error'));
    this.dispatchEvent(new Event('close'));
  }

  /** What the page sends. */
  send(text: string): void {
    this.sentByPage.push(text);
  }

  receive(text: string): void {
    this.dispatchEvent(new MessageEvent('message', { data: text }));
  }
}

void test('the phone reopens a lost event socket and reads state again', async () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  Object.assign(globalThis.window, { location: { protocol: 'http:', host: 'car-pc:7777' } });
  Object.assign(globalThis, { WebSocket: FakeSocket });
  const runtime = await import('./runtime');

  const received: unknown[] = [];
  let reconnects = 0;
  runtime.onEventsReconnected(() => {
    reconnects += 1;
  });
  const listening = runtime.listen('playback-progress', (event) => received.push(event.payload));
  FakeSocket.all[0]?.open();
  const unlisten = await listening;
  assert.equal(FakeSocket.all[0]?.url, 'ws://car-pc:7777/ws');

  FakeSocket.all[0]?.lose();
  mock.timers.tick(1000);
  assert.equal(FakeSocket.all.length, 2);
  // The hotspot is still down: the next try waits longer.
  FakeSocket.all[1]?.lose();
  mock.timers.tick(1000);
  assert.equal(FakeSocket.all.length, 2);
  mock.timers.tick(1000);
  assert.equal(FakeSocket.all.length, 3);
  assert.equal(reconnects, 0);

  FakeSocket.all[2]?.open();
  assert.equal(reconnects, 1);
  FakeSocket.all[2]?.receive(
    JSON.stringify({ type: 'playback-progress', payload: { positionMs: 5 } }),
  );
  assert.deepEqual(received, [{ positionMs: 5 }]);
  mock.timers.tick(60_000);
  assert.equal(FakeSocket.all.length, 3);
  unlisten();
  mock.timers.reset();
});

void test('a listener added while the server cannot be reached still gets a socket', async () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  const runtime = await import('./runtime');
  const before = FakeSocket.all.length;
  // The previous test left an open socket: lose it while nobody listens.
  FakeSocket.all.at(-1)?.lose();
  mock.timers.tick(60_000);
  assert.equal(FakeSocket.all.length, before);

  const listening = runtime.listen('queue-changed', () => undefined);
  FakeSocket.all.at(-1)?.lose();
  await listening;
  mock.timers.tick(1000);
  assert.equal(FakeSocket.all.length, before + 2);
  mock.timers.reset();
});

void test('an open socket is tried now and then, or a PC that went away is never noticed', async () => {
  mock.timers.enable({ apis: ['setTimeout', 'setInterval'] });
  const runtime = await import('./runtime');
  const listening = runtime.listen('queue-changed', () => undefined);
  FakeSocket.all.at(-1)?.lose();
  await listening;
  mock.timers.tick(60_000);
  const socket = FakeSocket.all.at(-1);
  assert.ok(socket);
  socket.open();

  mock.timers.tick(12_000);
  assert.equal(socket.sentByPage.length, 2);
  socket.lose();
  mock.timers.tick(12_000);
  assert.equal(socket.sentByPage.length, 2);
  mock.timers.reset();
});
