import {
  ENTRY_CARRIED_OVER_CREDIT,
  ENTRY_EARLY_WINDOW_SEC,
  ENTRY_LATE_WINDOW_SEC,
  ENTRY_ON_TIME_SEC,
  REFERENCE_MIN_PHRASE_SEC,
  REFERENCE_MIN_REST_SEC,
  RHYTHM_ENTRY_WEIGHT,
  SHORT_REST_MAX_SEC,
  SINGER_MIN_NOTE_SEC,
  SINGER_MIN_REST_SEC,
  TOTAL_RHYTHM_WEIGHT,
} from './constants';

/** A sung stretch of the reference vocal, in reference-clock seconds. */
export type Phrase = {
  start: number;
  end: number;
};

/** Scores on the 0–1000 scale; `total` blends pitch and rhythm. */
export type ScoreBreakdown = {
  total: number;
  pitch: number;
  rhythm: number;
};

export const EMPTY_SCORES: ScoreBreakdown = { total: 0, pitch: 0, rhythm: 0 };

export function combineScores(pitch: number, rhythm: number): ScoreBreakdown {
  return {
    total: Math.round(pitch * (1 - TOTAL_RHYTHM_WEIGHT) + rhythm * TOTAL_RHYTHM_WEIGHT),
    pitch,
    rhythm,
  };
}

export function sameScores(a: ScoreBreakdown, b: ScoreBreakdown): boolean {
  return a.total === b.total && a.pitch === b.pitch && a.rhythm === b.rhythm;
}

/**
 * Groups voiced reference frames into phrases: gaps shorter than a rest are
 * bridged and blips shorter than a phrase are dropped.
 */
export function referencePhrases(
  pitches: readonly (number | null)[],
  intervalSec: number,
): Phrase[] {
  const spans: Phrase[] = [];
  let start: number | null = null;

  for (let i = 0; i <= pitches.length; i++) {
    const voiced = i < pitches.length && pitches[i] !== null;
    if (voiced && start === null) {
      start = i * intervalSec;
    } else if (!voiced && start !== null) {
      spans.push({ start, end: i * intervalSec });
      start = null;
    }
  }

  const merged: Phrase[] = [];
  for (const span of spans) {
    const last = merged.at(-1);
    if (last !== undefined && span.start - last.end < REFERENCE_MIN_REST_SEC) {
      last.end = span.end;
    } else {
      merged.push({ ...span });
    }
  }

  return merged.filter((phrase) => phrase.end - phrase.start >= REFERENCE_MIN_PHRASE_SEC);
}

/** Credit in [0, 1] for entering `offsetSec` after (positive) or before the reference. */
export function entryCredit(offsetSec: number): number {
  const distance = Math.abs(offsetSec);
  if (distance <= ENTRY_ON_TIME_SEC) {
    return 1;
  }
  const limit = offsetSec < 0 ? ENTRY_EARLY_WINDOW_SEC : ENTRY_LATE_WINDOW_SEC;
  return Math.max(0, 1 - (distance - ENTRY_ON_TIME_SEC) / (limit - ENTRY_ON_TIME_SEC));
}

/** Debounced singing state of the microphone, reporting when each entry began. */
class SingerVoicing {
  voiced = false;
  private changeSince: number | null = null;

  update(time: number, hasPitch: boolean): number | null {
    if (hasPitch === this.voiced) {
      this.changeSince = null;
      return null;
    }

    this.changeSince ??= time;
    const needed = this.voiced ? SINGER_MIN_REST_SEC : SINGER_MIN_NOTE_SEC;
    if (time - this.changeSince < needed) {
      return null;
    }

    const changedAt = this.changeSince;
    this.voiced = hasPitch;
    this.changeSince = null;
    return hasPitch ? changedAt : null;
  }

  reset(): void {
    this.voiced = false;
    this.changeSince = null;
  }
}

type Contribution = {
  time: number;
  entry: number;
  held: number;
  judgedPhrase: number | null;
};

type Position = {
  index: number;
  inside: boolean;
  shortRest: boolean;
};

/**
 * Rhythm on the 0–1000 scale: mostly whether each phrase is entered on time,
 * plus whether the singer holds through phrases and rests between them.
 */
export class RhythmScoring {
  private readonly phrases: readonly Phrase[];
  private readonly phraseTime: number;
  private readonly singer = new SingerVoicing();
  private readonly contributions: Contribution[] = [];
  private readonly carriedIn: boolean[];
  private entries: number[] = [];
  private nextJudged = 0;
  private cursor = 0;
  private entryEarned = 0;
  private heldEarned = 0;
  private lastTime = 0;

  constructor(phrases: readonly Phrase[]) {
    this.phrases = phrases;
    this.phraseTime = phrases.reduce((sum, phrase) => sum + (phrase.end - phrase.start), 0);
    this.carriedIn = phrases.map(() => false);
  }

  accumulate(referenceTime: number, hasPitch: boolean): void {
    if (referenceTime < this.lastTime) {
      this.rewind(referenceTime);
    }

    const dt = Math.min(0.1, Math.max(0, referenceTime - this.lastTime));
    this.lastTime = referenceTime;

    const entry = this.singer.update(referenceTime, hasPitch);
    if (entry !== null) {
      this.entries.push(entry);
    }

    const position = this.positionAt(referenceTime);
    if (this.singer.voiced && position.inside) {
      const phrase = this.phrases[position.index];
      if (referenceTime - phrase.start <= ENTRY_LATE_WINDOW_SEC) {
        this.carriedIn[position.index] = true;
      }
    }

    const held = this.heldDelta(dt, position);
    if (held !== 0) {
      this.heldEarned += held;
      this.contributions.push({ time: referenceTime, entry: 0, held, judgedPhrase: null });
    }

    this.judgeEntries(referenceTime);
  }

  score(): number {
    if (this.phrases.length === 0 || this.phraseTime <= 0) {
      return 0;
    }
    const entryPart = this.entryEarned / this.phrases.length;
    const heldPart = Math.max(0, this.heldEarned) / this.phraseTime;
    const value = RHYTHM_ENTRY_WEIGHT * entryPart + (1 - RHYTHM_ENTRY_WEIGHT) * heldPart;
    return Math.round(Math.min(1000, Math.max(0, value * 1000)));
  }

  private heldDelta(dt: number, position: Position): number {
    if (dt <= 0 || !this.singer.voiced) {
      return 0;
    }
    if (position.inside) {
      return dt;
    }
    return position.shortRest ? -dt : 0;
  }

  private positionAt(time: number): Position {
    while (this.cursor < this.phrases.length && this.phrases[this.cursor].end <= time) {
      this.cursor++;
    }

    const next = this.phrases.at(this.cursor);
    if (next !== undefined && next.start <= time) {
      return { index: this.cursor, inside: true, shortRest: false };
    }

    const previous = this.cursor > 0 ? this.phrases[this.cursor - 1] : undefined;
    const shortRest =
      previous !== undefined &&
      next !== undefined &&
      next.start - previous.end <= SHORT_REST_MAX_SEC;
    return { index: this.cursor, inside: false, shortRest };
  }

  private judgeEntries(time: number): void {
    while (
      this.nextJudged < this.phrases.length &&
      time > this.phrases[this.nextJudged].start + ENTRY_LATE_WINDOW_SEC
    ) {
      const index = this.nextJudged;
      const credit = this.entryCreditFor(index);
      this.entryEarned += credit;
      this.contributions.push({ time, entry: credit, held: 0, judgedPhrase: index });
      this.nextJudged++;
    }
  }

  private entryCreditFor(index: number): number {
    const start = this.phrases[index].start;
    let best: number | null = null;

    for (const entry of this.entries) {
      const offset = entry - start;
      if (offset >= -ENTRY_EARLY_WINDOW_SEC && offset <= ENTRY_LATE_WINDOW_SEC) {
        best = Math.max(best ?? 0, entryCredit(offset));
      }
    }

    if (best !== null) {
      return best;
    }
    return this.carriedIn[index] ? ENTRY_CARRIED_OVER_CREDIT : 0;
  }

  private rewind(time: number): void {
    while (
      this.contributions.length > 0 &&
      this.contributions[this.contributions.length - 1].time > time
    ) {
      const removed = this.contributions.pop();
      if (removed === undefined) {
        break;
      }
      this.entryEarned -= removed.entry;
      this.heldEarned -= removed.held;
      if (removed.judgedPhrase !== null) {
        this.nextJudged = Math.min(this.nextJudged, removed.judgedPhrase);
      }
    }

    for (let i = this.nextJudged; i < this.carriedIn.length; i++) {
      this.carriedIn[i] = false;
    }
    this.entries = this.entries.filter((entry) => entry < time);
    this.singer.reset();
    this.cursor = 0;
    this.lastTime = time;
  }
}
