/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { AudioClock, type ClockPhase } from './audio-clock';
import {
  DRIFT_SEEK_SEC,
  NUDGE_RATE,
  NUDGE_RATE_FAST,
  SEEK_COOLDOWN_MS,
  type SyncedVideoState,
  type VideoSyncDecision,
  VideoSyncPolicy,
  type VideoSyncTick,
} from './video-sync-policy';

// ---------------------------------------------------------------------------
// Single decisions

function video(overrides: Partial<SyncedVideoState> = {}): SyncedVideoState {
  return {
    currentTime: 10,
    duration: 180,
    paused: false,
    ended: false,
    seeking: false,
    ...overrides,
  };
}

/** A tick of a clock playing from 10 s at wall time `nowMs`. */
function tick(overrides: Partial<VideoSyncTick> = {}): VideoSyncTick {
  const nowMs = overrides.nowMs ?? 0;
  const time = 10 + nowMs / 1000;
  return {
    nowMs,
    shouldPlay: true,
    phase: 'playing',
    clockTime: time,
    target: time,
    ...overrides,
  };
}

/** A playing video `offset` seconds off the clock of {@link tick}. */
function off(nowMs: number, offset: number): SyncedVideoState {
  return video({ currentTime: 10 + nowMs / 1000 + offset });
}

void test('a held clock pauses a playing video and lines its frame up during the hold', () => {
  for (const phase of ['holding', 'stopped'] as const) {
    const policy = new VideoSyncPolicy();
    const d = policy.decide(tick({ phase, target: 42, clockTime: 42 }), video());
    assert.equal(d.transport, 'pause');
    assert.equal(d.seekTo, 42);
    // Still held, the frame already lined up: nothing more to do.
    const again = policy.decide(
      tick({ phase, target: 42, clockTime: 42, nowMs: 33 }),
      video({ currentTime: 42, paused: true }),
    );
    assert.deepEqual(again, { transport: 'none', seekTo: null, rateFactor: 1 });
  }
});

void test('the video starts once the clock plays, snapping only when off', () => {
  const policy = new VideoSyncPolicy();
  const far = policy.decide(tick({ target: 42 }), video({ currentTime: 41.88, paused: true }));
  assert.equal(far.transport, 'play');
  assert.equal(far.seekTo, 42);

  const near = policy.decide(tick({ target: 42 }), video({ currentTime: 41.98, paused: true }));
  assert.equal(near.transport, 'play');
  assert.equal(near.seekTo, null);
});

void test('a paused transport leaves the video alone', () => {
  const policy = new VideoSyncPolicy();
  for (const phase of ['playing', 'draining', 'holding', 'stopped'] as const) {
    assert.deepEqual(policy.decide(tick({ shouldPlay: false, phase }), video({ paused: true })), {
      transport: 'none',
      seekTo: null,
      rateFactor: 1,
    });
  }
});

void test('a seek while paused moves the paused frame at once', () => {
  const policy = new VideoSyncPolicy();
  const paused = video({ currentTime: 10.2, paused: true });
  // The pause itself (the drained stop a little past the frame) leaves it alone.
  assert.deepEqual(
    policy.decide(
      tick({ shouldPlay: false, phase: 'stopped', clockTime: 10.4, target: 10.4 }),
      paused,
    ),
    { transport: 'none', seekTo: null, rateFactor: 1 },
  );
  const d = policy.decide(
    tick({ shouldPlay: false, phase: 'stopped', clockTime: 60, target: 60, nowMs: 5000 }),
    paused,
  );
  assert.deepEqual(d, { transport: 'none', seekTo: 60, rateFactor: 1 });
  // Kept inside a shorter video, and not again while that seek is under way.
  assert.equal(
    policy.decide(
      tick({ shouldPlay: false, phase: 'stopped', clockTime: 200, target: 200, nowMs: 6000 }),
      paused,
    ).seekTo,
    180 - 0.05,
  );
  assert.equal(
    policy.decide(
      tick({ shouldPlay: false, phase: 'stopped', target: 90, nowMs: 7000 }),
      video({ currentTime: 60, paused: true, seeking: true }),
    ).seekTo,
    null,
  );
});

void test('a clock that skips a few ticks is not a hold', () => {
  const policy = new VideoSyncPolicy();
  // Same audible time for 200 ms of ticks (coarse audio updates, a late frame).
  for (let ms = 0; ms <= 200; ms += 33) {
    const d = policy.decide(tick({ nowMs: ms, clockTime: 10, target: 10 }), video());
    assert.equal(d.transport, 'none');
    assert.equal(d.seekTo, null);
  }
});

void test('a playing clock that stops moving for long is a stall: the video waits, then resumes', () => {
  const policy = new VideoSyncPolicy();
  let paused = false;
  let pauses = 0;
  for (let ms = 0; ms <= 600; ms += 33) {
    const d = policy.decide(tick({ nowMs: ms, clockTime: 10, target: 10 }), video({ paused }));
    if (d.transport === 'pause') {
      pauses += 1;
      paused = true;
    }
  }
  assert.equal(pauses, 1);
  const d = policy.decide(
    tick({ nowMs: 633, clockTime: 10.033, target: 10.033 }),
    video({ paused }),
  );
  assert.equal(d.transport, 'play');
  assert.equal(d.seekTo, null);
});

void test('small drift is ignored, medium drift nudges the rate, settled drift stops the nudge', () => {
  const policy = new VideoSyncPolicy();
  const at = (ms: number, offset: number) => policy.decide(tick({ nowMs: ms }), off(ms, offset));
  // 60 ms ahead: left alone.
  for (let i = 0; i < 10; i += 1) {
    assert.equal(at(i * 33, 0.06).rateFactor, 1);
  }
  // 150 ms behind: speeds up once the drift persists.
  let d = at(400, -0.15);
  for (let i = 1; i < 10; i += 1) {
    d = at(400 + i * 33, -0.15);
  }
  assert.equal(d.rateFactor, 1 + NUDGE_RATE);
  assert.equal(d.seekTo, null);
  // Caught up: back to the tempo rate.
  for (let i = 0; i < 20; i += 1) {
    d = at(800 + i * 33, 0);
  }
  assert.equal(d.rateFactor, 1);

  // 150 ms ahead: slows down; 300 ms ahead: faster.
  for (let i = 0; i < 10; i += 1) {
    d = at(2000 + i * 33, 0.15);
  }
  assert.equal(d.rateFactor, 1 - NUDGE_RATE);
  for (let i = 0; i < 10; i += 1) {
    d = at(2400 + i * 33, 0.3);
  }
  assert.equal(d.rateFactor, 1 - NUDGE_RATE_FAST);
});

void test('one noisy frame does not start a nudge', () => {
  const policy = new VideoSyncPolicy();
  for (let i = 0; i < 30; i += 1) {
    const offset = i % 10 === 5 ? 0.2 : 0;
    assert.equal(policy.decide(tick({ nowMs: i * 33 }), off(i * 33, offset)).rateFactor, 1);
  }
});

void test('large drift seeks once, then not again within the cooldown', () => {
  const policy = new VideoSyncPolicy();
  const seeks: number[] = [];
  for (let ms = 0; ms < SEEK_COOLDOWN_MS + 200; ms += 33) {
    // The seeks never land: the video stays far behind.
    const d = policy.decide(tick({ nowMs: ms }), off(ms, -DRIFT_SEEK_SEC - 0.3));
    if (d.seekTo !== null) {
      seeks.push(ms);
    }
  }
  // The first one waits for a second tick; the next one for the cooldown.
  assert.deepEqual(seeks.length, 2);
  assert.equal(seeks[0], 33);
  assert.ok(seeks[1] - seeks[0] >= SEEK_COOLDOWN_MS);
});

void test('a clock that jumps (a seek with no output delay) is followed at once', () => {
  const policy = new VideoSyncPolicy();
  // A seek just happened, so the cooldown would hold back a drift seek.
  policy.noteSeek(0);
  policy.decide(tick({ nowMs: 33 }), off(33, 0));
  const d = policy.decide(
    tick({ nowMs: 66, clockTime: 90, target: 90 }),
    video({ currentTime: 10.066 }),
  );
  assert.equal(d.seekTo, 90);
  assert.equal(d.transport, 'none');
});

void test('the drift is not judged while the video is still seeking', () => {
  const policy = new VideoSyncPolicy();
  for (let ms = 0; ms < 500; ms += 33) {
    const d = policy.decide(tick({ nowMs: ms }), video({ currentTime: 0, seeking: true }));
    assert.equal(d.transport, 'none');
    assert.equal(d.seekTo, null);
    assert.equal(d.rateFactor, 1);
  }
});

void test('a video shorter than the audio keeps its last frame', () => {
  const policy = new VideoSyncPolicy();
  const ended = video({ currentTime: 180, paused: true, ended: true });
  for (const phase of ['playing', 'holding'] as const) {
    assert.deepEqual(policy.decide(tick({ phase, target: 185, clockTime: 185 }), ended), {
      transport: 'none',
      seekTo: null,
      rateFactor: 1,
    });
  }
  // A seek back into the video starts it again.
  const back = policy.decide(tick({ target: 100, clockTime: 100 }), ended);
  assert.equal(back.transport, 'play');
  assert.equal(back.seekTo, 100);
  // Running at its end while the audio goes on: no seek.
  const atEnd = video({ currentTime: 179.97 });
  for (let i = 0; i < 10; i += 1) {
    assert.equal(policy.decide(tick({ nowMs: i * 33, target: 181 + i / 30 }), atEnd).seekTo, null);
  }
});

// ---------------------------------------------------------------------------
// Simulated playback

/** Deterministic PRNG (mulberry32). */
function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** HTMLVideoElement as the policy sees it: own media clock, frame-quantized reads, slow seeks. */
class FakeVideo implements SyncedVideoState {
  media = 0;
  readonly duration = 600;
  paused = true;
  readonly ended = false;
  playbackRate = 1;
  private seekingUntil = Number.NEGATIVE_INFINITY;
  private now = 0;
  private readonly clockRate: number;

  constructor(clockRate: number) {
    this.clockRate = clockRate;
  }

  get seeking(): boolean {
    return this.now < this.seekingUntil;
  }

  get currentTime(): number {
    return Math.floor(this.media * 30) / 30;
  }

  seek(to: number, seekMs: number): void {
    this.media = to;
    this.seekingUntil = this.now + seekMs;
  }

  advance(nowMs: number): void {
    const dt = nowMs - this.now;
    this.now = nowMs;
    if (!this.paused && !this.seeking) {
      this.media += (dt / 1000) * this.playbackRate * this.clockRate;
    }
  }
}

type Scenario = {
  readonly seed: number;
  readonly seconds: number;
  /** How often the context publishes a new `currentTime` (render quantum 2.67 ms … 40 ms buffers). */
  readonly audioUpdateMs: number;
  /** Extra random delay of each audio update (audio thread starved by the separator). */
  readonly audioLateMs: number;
  /** Chance per frame of a main-thread stall, and its length range. */
  readonly jankChance: number;
  readonly jankMs: readonly [number, number];
  /** Audio device clock vs wall clock, and the video's media clock vs wall clock. */
  readonly audioRate: number;
  readonly videoRate: number;
  /** Seek latency of the H.264 decoder. */
  readonly seekMs: number;
  /** Transport events: [wall ms, action]. */
  readonly events?: readonly (readonly [number, 'pause' | 'resume' | `seek:${number}`])[];
  /** The audio thread freezes completely over these wall-time ranges. */
  readonly freezes?: readonly (readonly [number, number])[];
};

type Result = {
  seeks: number;
  /** Seeks of a running video (the expensive kind: the picture freezes mid-play). */
  playingSeeks: number;
  pauses: number;
  plays: number;
  nudgeTicks: number;
  ticks: number;
  /** Largest |video - audible| while both run. */
  maxDrift: number;
  /** The same, from 5 s after each start, seek or resume on (outside audio freezes). */
  steadyDrift: number;
  /** Pauses the earlier rule ("clock did not move since the last tick") would have made. */
  naivePauses: number;
  /** Times the audible position delivered to subscribers went backwards (seeks excluded). */
  backwards: number;
};

function emptyResult(): Result {
  return {
    seeks: 0,
    playingSeeks: 0,
    pauses: 0,
    plays: 0,
    nudgeTicks: 0,
    ticks: 0,
    maxDrift: 0,
    steadyDrift: 0,
    naivePauses: 0,
    backwards: 0,
  };
}

/**
 * The audio player's rAF loop, its audio context and the video element, run
 * in 1 ms wall-clock steps.
 */
class Simulation {
  readonly r = emptyResult();
  private readonly random: () => number;
  private readonly clock = new AudioClock();
  private readonly policy = new VideoSyncPolicy();
  private readonly v: FakeVideo;
  private readonly events: (readonly [number, string])[];

  private ms = 0;
  private frozen = false;
  /** Context seconds actually rendered, and what `currentTime` reports. */
  private audioTrue = 0;
  private ctxShown = 0;
  private nextAudioUpdate = 0;
  private delay = 0.12;
  private nextDelayRead = 0;
  private nextFrame = 0;
  private lastNotify = Number.NEGATIVE_INFINITY;
  private shouldPlay = true;
  private runStartMs = 0;
  private previousTime = Number.NaN;
  private lastDelivered = Number.NEGATIVE_INFINITY;

  private readonly s: Scenario;

  constructor(s: Scenario) {
    this.s = s;
    this.random = rng(s.seed);
    this.v = new FakeVideo(s.videoRate);
    this.events = [...(s.events ?? [])];
    this.clock.start(0, 0);
  }

  run(): Result {
    for (this.ms = 0; this.ms <= this.s.seconds * 1000; this.ms += 1) {
      this.stepAudio();
      this.v.advance(this.ms);
      this.runEvents();
      if (this.frameDue()) {
        this.tick();
      }
    }
    return this.r;
  }

  private stepAudio(): void {
    this.frozen = (this.s.freezes ?? []).some(([a, b]) => this.ms >= a && this.ms < b);
    if (this.frozen) {
      return;
    }
    this.audioTrue += 0.001 * this.s.audioRate;
    if (this.ms >= this.nextAudioUpdate) {
      this.ctxShown = this.audioTrue;
      this.nextAudioUpdate = this.ms + this.s.audioUpdateMs + this.random() * this.s.audioLateMs;
    }
  }

  /** What the player's pause, resume and seek do to the clock. */
  private runEvents(): void {
    if (this.events.length === 0 || this.ms < this.events[0][0]) {
      return;
    }
    const [, action] = this.events[0];
    this.events.shift();
    if (action === 'pause') {
      this.clock.stop(this.ctxShown);
      this.shouldPlay = false;
      // The hook's isPlaying effect.
      this.v.paused = true;
      this.v.playbackRate = 1;
      return;
    }
    if (action !== 'resume') {
      this.clock.stop(this.ctxShown);
      this.clock.seek(Number(action.slice('seek:'.length)));
      this.lastDelivered = Number.NEGATIVE_INFINITY;
    }
    this.clock.start(this.ctxShown);
    this.shouldPlay = true;
    this.runStartMs = this.ms;
  }

  /** rAF at ~60 Hz with a little jitter and some long stalls; subscribers every >= 33 ms. */
  private frameDue(): boolean {
    if (this.ms < this.nextFrame) {
      return false;
    }
    this.nextFrame = this.ms + 16.7 + (this.random() - 0.5) * 4;
    if (this.random() < this.s.jankChance) {
      const [min, max] = this.s.jankMs;
      this.nextFrame += min + this.random() * (max - min);
    }
    const ticking = this.clock.isRunning() || this.clock.isDraining();
    if (!ticking || this.ms - this.lastNotify < 33) {
      return false;
    }
    this.lastNotify = this.ms;
    return true;
  }

  private tick(): void {
    if (this.ms >= this.nextDelayRead) {
      // outputLatency wobbles by a few ms between reads.
      this.delay = 0.12 + (this.random() - 0.5) * 0.01;
      this.nextDelayRead = this.ms + 1000;
    }
    const time = this.clock.audibleTime(this.ctxShown, this.delay);
    const phase: ClockPhase = this.clock.phase(this.ctxShown, this.delay);
    this.observeClock(time, phase);

    const d = this.policy.decide(
      { nowMs: this.ms, shouldPlay: this.shouldPlay, phase, clockTime: time, target: time },
      this.v,
    );
    this.apply(d);
    if (this.shouldPlay && !this.v.paused && !this.v.seeking && phase === 'playing') {
      this.measureDrift();
    }
  }

  private observeClock(time: number, phase: ClockPhase): void {
    this.r.ticks += 1;
    if (time < this.lastDelivered) {
      this.r.backwards += 1;
    }
    this.lastDelivered = time;
    // The earlier rule, for comparison: pause whenever the clock did not move.
    const playing = this.shouldPlay && !this.v.paused && phase === 'playing';
    if (playing && !(time > this.previousTime)) {
      this.r.naivePauses += 1;
    }
    this.previousTime = time;
  }

  private apply(d: VideoSyncDecision): void {
    if (d.seekTo !== null) {
      this.r.seeks += 1;
      if (!this.v.paused && d.transport === 'none') {
        this.r.playingSeeks += 1;
      }
      this.v.seek(d.seekTo, this.s.seekMs);
    }
    if (this.shouldPlay) {
      this.v.playbackRate = d.rateFactor;
    }
    if (d.rateFactor !== 1) {
      this.r.nudgeTicks += 1;
    }
    if (d.transport === 'play') {
      this.r.plays += 1;
      this.v.paused = false;
    } else if (d.transport === 'pause') {
      this.r.pauses += 1;
      this.v.paused = true;
    }
  }

  private measureDrift(): void {
    const heard = this.clock.renderTime(this.audioTrue) - this.delay;
    const drift = Math.abs(this.v.media - heard);
    this.r.maxDrift = Math.max(this.r.maxDrift, drift);
    if (this.ms - this.runStartMs > 5000 && !this.frozen) {
      this.r.steadyDrift = Math.max(this.r.steadyDrift, drift);
    }
  }
}

function simulate(s: Scenario): Result {
  return new Simulation(s).run();
}

const JANKY = {
  seconds: 180,
  jankChance: 0.03,
  jankMs: [50, 200],
  audioRate: 1.0001,
  videoRate: 0.99995,
  seekMs: 150,
} as const;

void test('3 minutes of janky playback with no real hold: no pauses, no seeks', () => {
  for (const audioUpdateMs of [2.67, 10.7, 21.3, 42.7]) {
    for (const seed of [1, 2, 3]) {
      const r = simulate({ ...JANKY, seed, audioUpdateMs, audioLateMs: audioUpdateMs });
      const label = `update ${audioUpdateMs} ms, seed ${seed}: ${JSON.stringify(r)}`;
      // The single play is the start, once the first audio is heard. A frame
      // that comes late then can line the still paused video up once.
      assert.equal(r.plays, 1, label);
      assert.equal(r.pauses, 0, label);
      assert.ok(r.seeks <= 1, label);
      assert.equal(r.playingSeeks, 0, label);
      assert.equal(r.backwards, 0, label);
      assert.ok(r.maxDrift < 0.3, label);
      assert.ok(r.steadyDrift < 0.1, label);
    }
  }
});

void test('the earlier "did the clock move" rule stutters under the same coarse audio updates', () => {
  const r = simulate({ ...JANKY, seed: 1, audioUpdateMs: 42.7, audioLateMs: 42.7 });
  assert.ok(r.naivePauses > 100, JSON.stringify(r));
  assert.equal(r.pauses, 0);
});

void test('a video whose clock runs off is held in sync by nudges, without seeking', () => {
  // 0.3% off: half a second behind after under three minutes if left alone.
  const r = simulate({
    ...JANKY,
    seed: 7,
    audioUpdateMs: 10.7,
    audioLateMs: 10.7,
    videoRate: 0.997,
  });
  assert.equal(r.seeks, 0, JSON.stringify(r));
  assert.equal(r.pauses, 0, JSON.stringify(r));
  assert.ok(r.nudgeTicks > 0, JSON.stringify(r));
  assert.ok(r.steadyDrift < 0.12, JSON.stringify(r));
});

void test('real holds (seek, pause/resume, an audio freeze) pause the video once each', () => {
  const r = simulate({
    ...JANKY,
    seed: 11,
    audioUpdateMs: 10.7,
    audioLateMs: 10.7,
    events: [
      [60_000, 'seek:120'],
      [100_000, 'pause'],
      [103_000, 'resume'],
      [140_000, 'seek:30'],
    ],
    freezes: [[160_000, 160_600]],
  });
  const label = JSON.stringify(r);
  // Both seeks and the freeze pause the running video (the user's pause is
  // done by the transport, not by the policy).
  assert.equal(r.pauses, 3, label);
  // Start, after seek 1, resume, after seek 2, after the freeze.
  assert.equal(r.plays, 5, label);
  // Each hold lines the paused frame up once (two seeks, the resume, the
  // freeze, maybe the start); a running video is never seeked.
  assert.ok(r.seeks <= 5, label);
  assert.equal(r.playingSeeks, 0, label);
  assert.equal(r.backwards, 0, label);
  assert.ok(r.steadyDrift < 0.1, label);
});
