/**
 * Output-latency compensation for the playback clock.
 *
 * `AudioContext.currentTime` is the position being rendered, not the one being
 * heard: the device adds `baseLatency + outputLatency` (a few ms on a laptop,
 * 50–200 ms over HDMI or Bluetooth). Lyrics, the video and the HUD follow the
 * audible position so they don't run ahead of the speakers.
 *
 * Mic scoring deliberately stays on the render position: the mic latency
 * calibration (a scheduled beep heard back through the mic) already includes
 * the output delay, so moving scoring to the audible clock would count it twice.
 */

/** Ignore implausible reports so a bad value can never shift lyrics by more. */
export const MAX_OUTPUT_DELAY_SEC = 0.5;

/** How often the reported latency is re-read during playback. */
export const OUTPUT_DELAY_REFRESH_MS = 1000;

type LatencyReport = {
  readonly baseLatency?: number;
  readonly outputLatency?: number;
};

function latencyPart(value: number | undefined): number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0;
}

/** Seconds between rendering a sample and hearing it; 0 when not reported. */
export function outputDelaySec(context: LatencyReport): number {
  const total = latencyPart(context.baseLatency) + latencyPart(context.outputLatency);
  return Math.min(MAX_OUTPUT_DELAY_SEC, total);
}

/**
 * Song position being heard now. Right after a start or seek to `startOffset`
 * the first samples are still on their way, so the position holds there
 * instead of reading as earlier than where playback was started.
 */
export function audibleTime(renderTime: number, startOffset: number, delaySec: number): number {
  return Math.max(startOffset, renderTime - delaySec);
}

/**
 * What the audible clock is doing, as the clock itself knows it (not guessed
 * from whether the position moved since the last frame):
 * - `holding`: sources started (start, resume, seek) but their first samples
 *   are not heard yet; the position deliberately stands still;
 * - `playing`: the running sources are being heard;
 * - `draining`: stopped (pause, song end) while the samples already sent to
 *   the device play out;
 * - `stopped`: nothing is being heard.
 */
export type ClockPhase = 'stopped' | 'holding' | 'playing' | 'draining';

/** Render position `pos` was reached at context time `ctxTime`. */
type Anchor = {
  readonly pos: number;
  readonly ctxTime: number;
};

/**
 * Playback clock across start, pause, resume, seek and song end, kept free of
 * Web Audio so every transition can be unit tested. Times are
 * `AudioContext.currentTime` values; `delaySec` is the output delay now.
 *
 * The audible position is the song position of the sample rendered `delaySec`
 * ago:
 * - after a start or seek it holds at the target until the new audio arrives;
 * - after a pause (or the song end) it keeps moving while the samples already
 *   sent to the device play out, and stops where rendering stopped;
 * - a resume continues from there, so nothing jumps and nothing is replayed;
 * - between seeks it never goes backwards: a growing output delay is heard as
 *   a stall, not as a rewind.
 */
export class AudioClock {
  /** Where the next start begins; the start offset of the running sources. */
  private position = 0;
  /** Set while sources run. */
  private running: Anchor | null = null;
  /** Where and when rendering last stopped, unless a seek or reset followed. */
  private tail: Anchor | null = null;
  /** Last audible position reported (monotonic between seeks). */
  private floor = 0;

  /** Back to a stopped clock at `pos`, as on a fresh song load. */
  reset(pos = 0): void {
    this.position = pos;
    this.running = null;
    this.tail = null;
    this.floor = pos;
  }

  isRunning(): boolean {
    return this.running !== null;
  }

  /** Start offset of the running sources, or where the next start begins. */
  startOffset(): number {
    return this.position;
  }

  /** Sources started at `pos` at context time `ctxNow`. */
  start(ctxNow: number, pos: number = this.position): void {
    if (pos !== this.position) {
      this.seek(pos);
    }
    this.running = { pos: this.position, ctxTime: ctxNow };
  }

  /** Sources stopped at `ctxNow` (pause). Returns the render position reached. */
  stop(ctxNow: number): number {
    if (this.running !== null) {
      this.stopAt({ pos: this.renderTime(ctxNow), ctxTime: ctxNow });
    }
    return this.position;
  }

  /** The sources played to the end of a buffer `endPos` seconds long. */
  finish(endPos: number): void {
    const running = this.running;
    if (running === null) {
      return;
    }
    this.stopAt({ pos: endPos, ctxTime: running.ctxTime + (endPos - running.pos) });
  }

  /** Jump to `pos`; the caller restarts the sources when playback continues. */
  seek(pos: number): void {
    this.reset(pos);
  }

  /** Song position being rendered now (the mic scoring clock). */
  renderTime(ctxNow: number): number {
    const running = this.running;
    return running === null ? this.position : running.pos + (ctxNow - running.ctxTime);
  }

  /** Song position being heard now. */
  audibleTime(ctxNow: number, delaySec: number): number {
    const heardAt = ctxNow - delaySec;
    const running = this.running;
    const tail = this.tail;

    let time: number;
    if (running !== null && heardAt >= running.ctxTime) {
      time = running.pos + (heardAt - running.ctxTime);
    } else if (tail !== null) {
      time = Math.min(tail.pos, tail.pos + (heardAt - tail.ctxTime));
    } else {
      time = this.position;
    }

    this.floor = Math.max(this.floor, time);
    return this.floor;
  }

  /** See {@link ClockPhase}. */
  phase(ctxNow: number, delaySec: number): ClockPhase {
    const heardAt = ctxNow - delaySec;
    const running = this.running;
    if (running !== null) {
      return heardAt >= running.ctxTime ? 'playing' : 'holding';
    }
    const tail = this.tail;
    return tail !== null && heardAt < tail.ctxTime ? 'draining' : 'stopped';
  }

  /** Stopped, but samples rendered before the stop are still being heard. */
  isDraining(): boolean {
    return this.running === null && this.tail !== null && this.floor < this.tail.pos;
  }

  private stopAt(tail: Anchor): void {
    this.tail = tail;
    this.position = tail.pos;
    this.running = null;
  }
}

/** Least time between two subscriber notifications of the rAF tick. */
export const NOTIFY_INTERVAL_MS = 33;

type TickedClock = Pick<AudioClock, 'isRunning' | 'isDraining'>;

/**
 * Which rAF ticks read the clock and notify subscribers: throttled while it
 * runs or drains, plus one last delivery of the drained position. That last
 * one is owed from the tick that saw the clock moving, not from `isDraining()`
 * alone, because anyone reading `audibleTime` (`getCurrentTime`) can carry the
 * clock to its stop between two ticks.
 */
export class TickGate {
  private lastNotifyMs = Number.NEGATIVE_INFINITY;
  private finalOwed = false;

  /** Whether this tick reads the clock at all. */
  wants(clock: TickedClock): boolean {
    return this.finalOwed || clock.isRunning() || clock.isDraining();
  }

  /** After reading the clock this tick: whether to notify subscribers. */
  deliver(clock: TickedClock, nowMs: number): boolean {
    const drained = !clock.isRunning() && !clock.isDraining();
    this.finalOwed = !drained;
    // Always deliver the last drained position, whatever the throttle says.
    if (drained || nowMs - this.lastNotifyMs >= NOTIFY_INTERVAL_MS) {
      this.lastNotifyMs = nowMs;
      return true;
    }
    return false;
  }
}
