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
