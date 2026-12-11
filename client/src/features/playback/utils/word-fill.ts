import type { Word } from '@/types/Transcript';

import { WORD_HIGHLIGHT_LEAD } from './lyrics-gap';

type FillKnot = readonly [number, number];

const isKnot = (knot: unknown): knot is FillKnot =>
  Array.isArray(knot) &&
  knot.length === 2 &&
  knot.every((v) => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v <= 1);

/**
 * The word's syllable fill curve, or `null` when it has none or it is malformed.
 * Knots must rise in time and never fall in fill.
 */
function fillCurve(word: Word): readonly FillKnot[] | null {
  const knots: unknown = word.fill;
  if (!Array.isArray(knots) || knots.length === 0) {
    return null;
  }
  const valid: FillKnot[] = [];
  for (const knot of knots) {
    if (!isKnot(knot)) {
      return null;
    }
    const prev = valid.at(-1);
    if (prev && (knot[0] <= prev[0] || knot[1] < prev[1])) {
      return null;
    }
    valid.push(knot);
  }
  return valid;
}

/** Piecewise-linear fill through (0,0), the curve's knots and (1,1). */
function curveAt(knots: readonly FillKnot[], progress: number): number {
  let prevT = 0;
  let prevF = 0;
  for (const [t, f] of knots) {
    if (progress <= t) {
      return t === prevT ? f : prevF + ((f - prevF) * (progress - prevT)) / (t - prevT);
    }
    prevT = t;
    prevF = f;
  }
  return prevT >= 1 ? 1 : prevF + ((1 - prevF) * (progress - prevT)) / (1 - prevT);
}

/**
 * How much of a word is coloured (0..1) at `time`. Without a fill curve the
 * colour moves evenly from start to end; with one (Korean syllable timings) it
 * reaches each syllable when that syllable is sung.
 */
export function wordFill(word: Word, time: number, isActive: boolean): number {
  if (!isActive) {
    return 0;
  }

  const lead =
    typeof word.lead === 'number' && Number.isFinite(word.lead) ? word.lead : WORD_HIGHLIGHT_LEAD;
  const wStart = word.start - lead;
  const wEnd = word.end - lead;

  if (time >= wEnd) {
    return 1;
  }
  if (time <= wStart) {
    return 0;
  }
  const progress = (time - wStart) / (wEnd - wStart);
  const knots = fillCurve(word);
  return knots ? curveAt(knots, progress) : progress;
}
