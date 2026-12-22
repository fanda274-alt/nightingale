import { t } from '@/i18n';
import type { Segment } from '@/types/Transcript';

// Small timing leads keep lyric transitions visually in sync with the audio.
export const LYRICS_LEAD = 0.15;
export const WORD_HIGHLIGHT_LEAD = 0.25;
export const SEGMENT_LINGER = 0.5;
export const GAP_THRESHOLD_SEC = 3.5;
export const BUBBLE_COUNTDOWN_SEC = 3.0;

// Lines starting closer together than this count as one stop: a jump to the
// neighbour would land on the line it left.
const MIN_LINE_JUMP_SEC = 0.5;

/** Finds the displayed segment, using `hint` to skip already-passed entries. */
export function findCurrentSegment(segments: Segment[], time: number, hint: number): number {
  const start = hint < segments.length && time >= segments[hint].start - LYRICS_LEAD ? hint : 0;

  for (let i = start; i < segments.length; i++) {
    if (time >= segments[i].end + SEGMENT_LINGER) {
      const next = i + 1;

      // Keep a finished line through short pauses until the next line's lead-in.
      if (
        next < segments.length &&
        segments[next].start - segments[i].end < GAP_THRESHOLD_SEC &&
        time < segments[next].start - LYRICS_LEAD
      ) {
        return i;
      }

      continue;
    }

    const next = i + 1;
    if (next < segments.length && time >= segments[next].start - LYRICS_LEAD) {
      return next;
    }

    return i;
  }

  return Math.max(0, segments.length - 1);
}

/**
 * Where "previous/next lyric line" jumps from `time`: the shown line's index
 * (to reuse as the next `hint`) and the target line, or -1 when there is none.
 * Before a line's lead-in (the intro or a long break) the shown line is still
 * upcoming, so "next" goes to it rather than past it.
 */
export function lineJumpTarget(
  segments: Segment[],
  time: number,
  hint: number,
  delta: 1 | -1,
): { index: number; target: number } {
  if (segments.length === 0) {
    return { index: -1, target: -1 };
  }
  const index = findCurrentSegment(segments, time, hint);
  if (delta > 0 && time < segments[index].start - LYRICS_LEAD) {
    return { index, target: index };
  }

  const { start } = segments[index];
  let target = index + delta;
  while (
    target >= 0 &&
    target < segments.length &&
    Math.abs(segments[target].start - start) < MIN_LINE_JUMP_SEC
  ) {
    target += delta;
  }
  return { index, target: target < segments.length ? target : -1 };
}

type SegmentVisibility = {
  segment: Segment;
  isActive: boolean;
  bridgeShortGap: boolean;
  showCountdown: boolean;
  showCurrent: boolean;
  showNext: boolean;
  timeUntil: number;
};

// The intro counts as a long gap even when it is short, so the first line
// always gets its countdown and shows up to BUBBLE_COUNTDOWN_SEC early instead
// of popping in LYRICS_LEAD before it is sung.
const segmentEdges = (segments: readonly Segment[], index: number) => ({
  gapBefore: index === 0 ? Infinity : segments[index].start - segments[index - 1].end,
  nextStart: index + 1 < segments.length ? segments[index + 1].start : Infinity,
});

export function segmentVisibility(
  segments: readonly Segment[],
  index: number,
  time: number,
): SegmentVisibility {
  const segment = segments[index];
  const { gapBefore, nextStart } = segmentEdges(segments, index);
  const timeUntil = segment.start - time;
  const isActive = time >= segment.start - LYRICS_LEAD && time <= segment.end + SEGMENT_LINGER;
  const showCountdown =
    gapBefore >= GAP_THRESHOLD_SEC && timeUntil > 0 && timeUntil <= BUBBLE_COUNTDOWN_SEC;
  const bridgeShortGap =
    time > segment.end + SEGMENT_LINGER && nextStart - segment.end < GAP_THRESHOLD_SEC;
  const showCurrent = isActive || showCountdown || bridgeShortGap;
  const nextIsContinuous =
    index + 1 < segments.length && nextStart - segment.end < GAP_THRESHOLD_SEC;
  const inLongGap = gapBefore >= GAP_THRESHOLD_SEC && timeUntil > LYRICS_LEAD;
  const showNext = [showCurrent, nextIsContinuous, !inLongGap || showCountdown].every(Boolean);

  return {
    segment,
    isActive,
    bridgeShortGap,
    showCountdown,
    showCurrent,
    showNext,
    timeUntil,
  };
}

export function computeLyricGapCaption(
  segments: Segment[],
  time: number,
  segIdx: number,
): string | null {
  const seg = segments.at(segIdx);
  if (!seg) {
    return null;
  }

  // Intro gaps do not get a HUD caption.
  if (segIdx === 0) {
    return null;
  }

  const gapBefore = seg.start - segments[segIdx - 1].end;
  const timeUntil = seg.start - time;
  const inGap = gapBefore >= GAP_THRESHOLD_SEC && timeUntil > 0;
  if (!inGap) {
    return null;
  }

  return t('playback.lyrics.nextIn', { seconds: Math.ceil(timeUntil) });
}
