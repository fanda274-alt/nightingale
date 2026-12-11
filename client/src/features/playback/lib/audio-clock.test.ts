/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  AudioClock,
  audibleTime,
  MAX_OUTPUT_DELAY_SEC,
  NOTIFY_INTERVAL_MS,
  outputDelaySec,
  TickGate,
} from './audio-clock';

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

function near(actual: number, expected: number): void {
  assert.ok(Math.abs(actual - expected) < 1e-9, `${actual} != ${expected}`);
}

/** Audible positions sampled every 10 ms over [from, to] context seconds. */
function trace(clock: AudioClock, from: number, to: number, delay: (t: number) => number) {
  const out: number[] = [];
  for (let t = from; t <= to + 1e-9; t += 0.01) {
    out.push(clock.audibleTime(t, delay(t)));
  }
  return out;
}

/** No step bigger than the 10 ms sample spacing and never backwards. */
function assertContinuous(values: readonly number[]): void {
  for (let i = 1; i < values.length; i += 1) {
    const step = values[i] - values[i - 1];
    assert.ok(step >= -1e-9, `went backwards at ${i}: ${values[i - 1]} -> ${values[i]}`);
    assert.ok(step <= 0.01 + 1e-9, `jumped at ${i}: ${values[i - 1]} -> ${values[i]}`);
  }
}

const DELAYS = [0.12, 0.5, 0] as const;

void test('clock: start holds at the start point, then trails render by the delay', () => {
  for (const d of DELAYS) {
    const clock = new AudioClock();
    clock.start(100);
    near(clock.audibleTime(100, d), 0);
    near(clock.audibleTime(100 + d / 2, d), 0);
    near(clock.audibleTime(102, d), 2 - d);
    near(clock.renderTime(102), 2);
  }
});

void test('clock: pause then resume is continuous and resumes where rendering stopped', () => {
  for (const d of DELAYS) {
    const clock = new AudioClock();
    clock.start(0);
    const playing = trace(clock, 0, 10, () => d);
    near(clock.stop(10), 10);
    // The samples already sent keep playing for `d`, then the position rests.
    const paused = trace(clock, 10.01, 13, () => d);
    near(paused[paused.length - 1], 10);
    assert.equal(clock.isDraining(), false);
    clock.start(13);
    near(clock.renderTime(13), 10);
    const resumed = trace(clock, 13.01, 15, () => d);
    assertContinuous([...playing, ...paused, ...resumed]);
    near(resumed[resumed.length - 1], 12 - d);
  }
});

void test('clock: resume while the paused audio is still playing out stays continuous', () => {
  const d = 0.3;
  const clock = new AudioClock();
  clock.start(0);
  const before = trace(clock, 0, 5, () => d);
  clock.stop(5);
  assert.equal(clock.isDraining(), true);
  const draining = trace(clock, 5.01, 5.1, () => d);
  assert.equal(clock.isDraining(), true);
  clock.start(5.1);
  const after = trace(clock, 5.11, 7, () => d);
  assertContinuous([...before, ...draining, ...after]);
  near(after[after.length - 1], 5 + (7 - 5.1) - d);
});

void test('clock: seek while paused shows the target at once and holds it on resume', () => {
  const d = 0.2;
  const clock = new AudioClock();
  clock.start(0);
  clock.audibleTime(4, d);
  clock.stop(4);
  clock.seek(30);
  near(clock.audibleTime(4.05, d), 30);
  near(clock.audibleTime(9, d), 30);
  clock.start(9);
  near(clock.audibleTime(9.1, d), 30);
  near(clock.audibleTime(10, d), 30.8);
});

void test('clock: seek backwards while playing jumps to the target and holds', () => {
  const d = 0.15;
  const clock = new AudioClock();
  clock.start(0);
  near(clock.audibleTime(20, d), 20 - d);
  clock.stop(20);
  clock.seek(5);
  clock.start(20);
  near(clock.audibleTime(20, d), 5);
  near(clock.audibleTime(20.1, d), 5);
  near(clock.audibleTime(21, d), 6 - d);
});

void test('clock: intro skip (a forward seek while playing) lands on the target', () => {
  const d = 0.1;
  const clock = new AudioClock();
  clock.start(0);
  clock.audibleTime(3, d);
  clock.stop(3);
  clock.seek(25.5);
  clock.start(3);
  const values = trace(clock, 3, 4, () => d);
  near(values[0], 25.5);
  assertContinuous(values);
  near(values[values.length - 1], 26.5 - d);
});

void test('clock: start clamps by seeking when the offset differs', () => {
  const clock = new AudioClock();
  clock.seek(500);
  clock.start(1, 180);
  near(clock.audibleTime(1, 0.1), 180);
  near(clock.renderTime(2), 181);
});

void test('clock: song end keeps the position moving to the very end, then rests', () => {
  for (const d of DELAYS) {
    const clock = new AudioClock();
    clock.seek(170);
    clock.start(50);
    const playing = trace(clock, 50, 59.99, () => d);
    // `ended` fires a little after the last sample was rendered (t = 60).
    clock.finish(180);
    const tail = trace(clock, 60, 61, () => d);
    assertContinuous([...playing, ...tail]);
    near(tail[tail.length - 1], 180);
    assert.equal(clock.isDraining(), false);
  }
});

void test('clock: a reset (new song or new tempo/key stems) starts over at 0', () => {
  const clock = new AudioClock();
  clock.start(0);
  clock.audibleTime(40, 0.1);
  clock.stop(40);
  clock.reset(0);
  assert.equal(clock.isRunning(), false);
  assert.equal(clock.isDraining(), false);
  near(clock.audibleTime(41, 0.1), 0);
  clock.start(41);
  near(clock.audibleTime(41.05, 0.1), 0);
});

void test('clock: a growing output delay mid-song stalls instead of going back', () => {
  const clock = new AudioClock();
  clock.start(0);
  const values = trace(clock, 0, 20, (t) => (t < 10 ? 0.05 : 0.3));
  assertContinuous(values);
  near(values[values.length - 1], 20 - 0.3);
});

void test('clock: a shrinking output delay mid-song catches up at once', () => {
  const clock = new AudioClock();
  clock.start(0);
  near(clock.audibleTime(10, 0.3), 9.7);
  near(clock.audibleTime(10.01, 0.05), 9.96);
});

void test('clock: unreported or invalid latency means no compensation', () => {
  for (const report of [{}, { outputLatency: 0 }, { outputLatency: Number.NaN }]) {
    const clock = new AudioClock();
    clock.start(0);
    const d = outputDelaySec(report);
    near(clock.audibleTime(5, d), 5);
    clock.stop(5);
    near(clock.audibleTime(5, d), 5);
    assert.equal(clock.isDraining(), false);
    clock.start(7);
    near(clock.audibleTime(8, d), 6);
  }
});

void test('clock: stop and finish without running sources change nothing', () => {
  const clock = new AudioClock();
  clock.seek(12);
  near(clock.stop(3), 12);
  clock.finish(180);
  assert.equal(clock.isDraining(), false);
  near(clock.audibleTime(9, 0.2), 12);
});

void test('clock phase: holding until heard, playing, draining after a stop, then stopped', () => {
  const d = 0.12;
  const clock = new AudioClock();
  assert.equal(clock.phase(0, d), 'stopped');
  clock.start(100);
  assert.equal(clock.phase(100, d), 'holding');
  assert.equal(clock.phase(100.1, d), 'holding');
  assert.equal(clock.phase(100.12, d), 'playing');
  clock.stop(105);
  assert.equal(clock.phase(105.05, d), 'draining');
  assert.equal(clock.phase(105.13, d), 'stopped');
  // Resume and seek hold again; the song end drains its tail.
  clock.start(110);
  assert.equal(clock.phase(110.05, d), 'holding');
  clock.seek(3);
  clock.start(120);
  assert.equal(clock.phase(120.05, d), 'holding');
  assert.equal(clock.phase(121, d), 'playing');
  clock.finish(4);
  assert.equal(clock.phase(121.05, d), 'draining');
  assert.equal(clock.phase(121.2, d), 'stopped');
});

void test('clock phase: with no output delay a start plays at once', () => {
  const clock = new AudioClock();
  clock.start(5);
  assert.equal(clock.phase(5, 0), 'playing');
});

void test('clock: coarse, late and wobbling context reads never move the position back', () => {
  // currentTime published in 2.67–42.7 ms steps, read by late frames, while the
  // reported output latency wobbles between reads.
  let seed = 3;
  const random = () => {
    seed = (seed * 16807) % 2147483647;
    return seed / 2147483647;
  };
  for (const quantum of [0.00267, 0.0107, 0.0427]) {
    const clock = new AudioClock();
    clock.start(0, 0);
    let last = 0;
    let wall = 0;
    while (wall < 60) {
      wall += 0.0167 + (random() < 0.05 ? 0.05 + random() * 0.15 : 0);
      const ctx = Math.floor(wall / quantum) * quantum;
      const delay = 0.1 + random() * 0.04;
      const time = clock.audibleTime(ctx, delay);
      assert.ok(time >= last, `${quantum}: ${last} -> ${time}`);
      last = time;
    }
    // A pause and resume in the middle of it neither.
    clock.stop(Math.floor(wall / quantum) * quantum);
    for (let i = 0; i < 20; i += 1) {
      wall += 0.0167;
      const time = clock.audibleTime(Math.floor(wall / quantum) * quantum, 0.12);
      assert.ok(time >= last);
      last = time;
    }
    clock.start(wall);
    for (let i = 0; i < 60; i += 1) {
      wall += 0.0167;
      const time = clock.audibleTime(Math.floor(wall / quantum) * quantum, 0.1 + random() * 0.04);
      assert.ok(time >= last);
      last = time;
    }
  }
});

void test('the tick delivers the drained position even when a reader got there first', () => {
  const clock = new AudioClock();
  const gate = new TickGate();
  clock.start(0, 0);
  assert.equal(gate.wants(clock), true);
  clock.audibleTime(5, 0.1);
  assert.equal(gate.deliver(clock, 1000), true);
  clock.stop(5);
  // A pause just after a delivery: the throttle holds the next tick back.
  assert.equal(gate.wants(clock), true);
  clock.audibleTime(5.05, 0.1);
  assert.equal(gate.deliver(clock, 1000 + NOTIFY_INTERVAL_MS - 10), false);
  // getCurrentTime() between two ticks carries the clock to where it stopped.
  assert.equal(clock.audibleTime(5.2, 0.1), 5);
  assert.equal(clock.isDraining(), false);
  // The next tick still reads it and delivers that final position, once.
  assert.equal(gate.wants(clock), true);
  assert.equal(clock.audibleTime(5.21, 0.1), 5);
  assert.equal(gate.deliver(clock, 1000 + NOTIFY_INTERVAL_MS - 5), true);
  assert.equal(gate.wants(clock), false);
});

void test('the tick stays idle on a clock that never ran', () => {
  const clock = new AudioClock();
  const gate = new TickGate();
  assert.equal(gate.wants(clock), false);
  clock.seek(30);
  assert.equal(gate.wants(clock), false);
});
