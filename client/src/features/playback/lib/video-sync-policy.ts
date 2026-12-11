/**
 * How the source video follows the audio clock, kept free of the DOM so it can
 * be tested against jittery clocks.
 *
 * The video runs on its own media clock and is only steered. Pausing or
 * seeking an H.264 video is expensive (a seek decodes from the previous
 * keyframe, which takes a visible moment on an integrated GPU), so:
 * - the video pauses only while the audio clock really holds — its own phase
 *   says so (start, resume, seek, pause) or it has not moved for a long while
 *   (an audio stall). A frame that merely arrives late, or a clock that moves
 *   in coarse steps, is not a hold;
 * - small drift is left alone, medium drift is closed by running the video a
 *   few percent faster or slower, and only large drift seeks — at most once
 *   per cooldown.
 */

import type { ClockPhase } from '@/features/playback/lib/audio-clock';

/** Drift (seconds of source video) left alone: sampling noise of both clocks. */
export const DRIFT_IGNORE_SEC = 0.08;
/** A running nudge stops once the drift is back under this. */
export const DRIFT_SETTLED_SEC = 0.03;
/** Drift above which the nudge runs at the faster rate. */
export const DRIFT_FAST_NUDGE_SEC = 0.2;
/** Drift that seeks instead of nudging. */
export const DRIFT_SEEK_SEC = 0.5;
/** Playback-rate change of a nudge (3% is not visible in a music video). */
export const NUDGE_RATE = 0.03;
export const NUDGE_RATE_FAST = 0.06;
/** Least time between two drift seeks. */
export const SEEK_COOLDOWN_MS = 3000;
/** A playing clock that has not moved for this long is stalled (audio starved). */
export const STALL_MS = 250;
/** While the clock holds, the paused video is lined up to within this. */
export const HOLD_TOLERANCE_SEC = 0.04;
/** The clock jumped (a seek the phase did not show, e.g. with no output delay). */
export const JUMP_SEC = 0.25;
/** Pause tail of the video kept at its end so a seek never lands past the last frame. */
export const END_PADDING_SEC = 0.05;

/** Weight of the newest drift sample in the smoothed drift. */
const DRIFT_SMOOTHING = 0.25;
/** Ticks (~33 ms each) a drift must persist before a nudge starts. */
const NUDGE_CONFIRM_TICKS = 3;
/** Ticks a large drift must persist before it seeks. */
const SEEK_CONFIRM_TICKS = 2;

export type SyncedVideoState = {
  readonly currentTime: number;
  readonly duration: number;
  readonly paused: boolean;
  readonly ended: boolean;
  readonly seeking: boolean;
};

export type VideoSyncTick = {
  /** `performance.now()` of this tick. */
  readonly nowMs: number;
  /** The user wants playback (not paused, song loaded, background active). */
  readonly shouldPlay: boolean;
  readonly phase: ClockPhase;
  /** Audible song position of this tick. */
  readonly clockTime: number;
  /** Where the video should be now, in source-video seconds. */
  readonly target: number;
};

export type VideoSyncDecision = {
  readonly transport: 'play' | 'pause' | 'none';
  /** Set `video.currentTime` to this first, or leave it. */
  readonly seekTo: number | null;
  /** Multiplies the tempo playback rate (1 = no nudge). */
  readonly rateFactor: number;
};

const NOTHING: VideoSyncDecision = { transport: 'none', seekTo: null, rateFactor: 1 };

/** `target` kept inside the video, so a video shorter than the audio rests on its last frame. */
export function clampToVideo(target: number, duration: number): number {
  if (Number.isFinite(duration) && duration > 0) {
    return Math.min(target, Math.max(0, duration - END_PADDING_SEC));
  }
  return target;
}

export class VideoSyncPolicy {
  private lastClockTime = Number.NaN;
  private lastTickMs = Number.NaN;
  private lastProgressMs = Number.NaN;
  private smoothedDrift = 0;
  private driftSamples = 0;
  private overTicks = 0;
  private largeTicks = 0;
  /** -1 slows the video down, +1 speeds it up. */
  private nudge: -1 | 0 | 1 = 0;
  private nudgeFast = false;
  private lastSeekMs = Number.NEGATIVE_INFINITY;

  /** Something else moved the video (initial seek, tempo change). */
  noteSeek(nowMs: number): void {
    this.lastSeekMs = nowMs;
    this.resetDrift();
  }

  decide(tick: VideoSyncTick, video: SyncedVideoState): VideoSyncDecision {
    const stalled = this.trackProgress(tick);

    if (!tick.shouldPlay) {
      this.resetDrift();
      return this.paused(tick, video);
    }

    const target = clampToVideo(tick.target, video.duration);
    // The audio is past the end of a shorter video that already shows its last frame.
    const pastEnd = target < tick.target && video.currentTime >= target;
    const moving = (tick.phase === 'playing' || tick.phase === 'draining') && !stalled;
    if (!moving) {
      return this.hold(tick.nowMs, video, pastEnd ? null : target);
    }
    if (video.paused) {
      return this.start(tick.nowMs, video, pastEnd ? null : target);
    }
    if (video.seeking) {
      // `currentTime` already reads the seek target; drift means nothing yet.
      return { transport: 'none', seekTo: null, rateFactor: this.rateFactor() };
    }
    return this.follow(tick.nowMs, video.currentTime - target, target);
  }

  /**
   * Paused by the user. The frame is left alone (the audio that already went
   * out plays on a moment, and a seek here would only cost a decode), except
   * after a seek while paused: the stopped clock then stands somewhere else
   * and the picture moves there now instead of on resume.
   */
  private paused(tick: VideoSyncTick, video: SyncedVideoState): VideoSyncDecision {
    if (tick.phase !== 'stopped' || video.seeking) {
      return NOTHING;
    }
    const target = clampToVideo(tick.target, video.duration);
    if (Math.abs(video.currentTime - target) <= DRIFT_SEEK_SEC) {
      return NOTHING;
    }
    this.lastSeekMs = tick.nowMs;
    return { transport: 'none', seekTo: target, rateFactor: 1 };
  }

  /**
   * A real hold: the audio is not being heard, so the picture waits too. The
   * held position does not move, so the frame is lined up now (at most once):
   * the decode then happens during the hold, not after it.
   */
  private hold(nowMs: number, video: SyncedVideoState, target: number | null): VideoSyncDecision {
    this.resetDrift();
    const seekTo =
      target !== null && !video.seeking && Math.abs(video.currentTime - target) > HOLD_TOLERANCE_SEC
        ? target
        : null;
    if (seekTo !== null) {
      this.lastSeekMs = nowMs;
    }
    return { transport: video.paused ? 'none' : 'pause', seekTo, rateFactor: 1 };
  }

  /**
   * The audio is heard and the video waits. Starting a little off is what
   * drift correction handles; a seek on top of the start would only freeze the
   * first frame longer.
   */
  private start(nowMs: number, video: SyncedVideoState, target: number | null): VideoSyncDecision {
    this.resetDrift();
    if (target === null) {
      return NOTHING;
    }
    const off = Math.abs(video.currentTime - target) > DRIFT_IGNORE_SEC;
    if (off) {
      this.lastSeekMs = nowMs;
    }
    return { transport: 'play', seekTo: off ? target : null, rateFactor: 1 };
  }

  /** Both run: nudge medium drift, seek large drift at most once per cooldown. */
  private follow(nowMs: number, drift: number, target: number): VideoSyncDecision {
    this.largeTicks = Math.abs(drift) > DRIFT_SEEK_SEC ? this.largeTicks + 1 : 0;
    if (this.largeTicks >= SEEK_CONFIRM_TICKS && nowMs - this.lastSeekMs >= SEEK_COOLDOWN_MS) {
      this.noteSeek(nowMs);
      return { transport: 'none', seekTo: target, rateFactor: 1 };
    }

    this.updateNudge(drift);
    return { transport: 'none', seekTo: null, rateFactor: this.rateFactor() };
  }

  /**
   * True when a playing clock has not moved for {@link STALL_MS}. A clock that
   * jumped (a seek) lifts the seek confirmation and cooldown, so the video
   * follows at once.
   */
  private trackProgress(tick: VideoSyncTick): boolean {
    const step = tick.clockTime - this.lastClockTime;
    const elapsedSec = (tick.nowMs - this.lastTickMs) / 1000;
    if (step < -1e-6 || step > elapsedSec + JUMP_SEC) {
      this.resetDrift();
      this.lastSeekMs = Number.NEGATIVE_INFINITY;
      this.largeTicks = SEEK_CONFIRM_TICKS - 1;
    }
    this.lastClockTime = tick.clockTime;
    this.lastTickMs = tick.nowMs;

    if (tick.phase !== 'playing' || step !== 0 || Number.isNaN(this.lastProgressMs)) {
      this.lastProgressMs = tick.nowMs;
      return false;
    }
    return tick.nowMs - this.lastProgressMs > STALL_MS;
  }

  private updateNudge(drift: number): void {
    this.smoothedDrift =
      this.driftSamples === 0
        ? drift
        : this.smoothedDrift + DRIFT_SMOOTHING * (drift - this.smoothedDrift);
    this.driftSamples += 1;
    const size = Math.abs(this.smoothedDrift);
    // Video ahead (positive drift) slows down; behind speeds up.
    const direction = this.smoothedDrift > 0 ? -1 : 1;

    if (this.nudge !== 0) {
      if (size < DRIFT_SETTLED_SEC || direction !== this.nudge) {
        this.nudge = 0;
        this.overTicks = 0;
      } else {
        this.nudgeFast = size > DRIFT_FAST_NUDGE_SEC;
      }
      return;
    }

    this.overTicks = size >= DRIFT_IGNORE_SEC ? this.overTicks + 1 : 0;
    if (this.overTicks >= NUDGE_CONFIRM_TICKS) {
      this.nudge = direction;
      this.nudgeFast = size > DRIFT_FAST_NUDGE_SEC;
    }
  }

  private rateFactor(): number {
    return 1 + this.nudge * (this.nudgeFast ? NUDGE_RATE_FAST : NUDGE_RATE);
  }

  private resetDrift(): void {
    this.smoothedDrift = 0;
    this.driftSamples = 0;
    this.overTicks = 0;
    this.largeTicks = 0;
    this.nudge = 0;
    this.nudgeFast = false;
  }
}
