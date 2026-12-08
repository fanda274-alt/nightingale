import {
  ENTRY_CARRIED_OVER_CREDIT,
  ENTRY_EARLY_WINDOW_SEC,
  ENTRY_LATE_WINDOW_SEC,
  ENTRY_ON_TIME_SEC,
  FULL_WEIGHT_PHRASE_SEC,
  REFERENCE_MIN_PHRASE_SEC,
  REFERENCE_MIN_REST_SEC,
  RHYTHM_ENTRY_WEIGHT,
  SEEK_JUMP_SEC,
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

/**
 * Scores on the 0–1000 scale. `rhythm` is null when the song has no separated
 * vocal phrases to time against; `total` is then the pitch score alone.
 */
export type ScoreBreakdown = {
  total: number;
  pitch: number;
  rhythm: number | null;
};

export const EMPTY_SCORES: ScoreBreakdown = { total: 0, pitch: 0, rhythm: null };

export function combineScores(pitch: number, rhythm: number | null): ScoreBreakdown {
  return {
    total:
      rhythm === null
        ? pitch
        : Math.round(pitch * (1 - TOTAL_RHYTHM_WEIGHT) + rhythm * TOTAL_RHYTHM_WEIGHT),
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

  seed(hasPitch: boolean): void {
    this.voiced = hasPitch;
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
  private readonly weights: readonly number[];
  private readonly totalWeight: number;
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
    this.weights = phrases.map((phrase) =>
      Math.min(1, (phrase.end - phrase.start) / FULL_WEIGHT_PHRASE_SEC),
    );
    this.totalWeight = this.weights.reduce((sum, weight) => sum + weight, 0);
    this.carriedIn = phrases.map(() => false);
  }

  accumulate(referenceTime: number, hasPitch: boolean): void {
    const seeked = referenceTime < this.lastTime || referenceTime - this.lastTime > SEEK_JUMP_SEC;
    if (referenceTime < this.lastTime) {
      this.rewind(referenceTime);
    }

    const dt = seeked ? 0 : referenceTime - this.lastTime;
    this.lastTime = referenceTime;

    if (seeked) {
      this.singer.seed(hasPitch);
    } else {
      const entry = this.singer.update(referenceTime, hasPitch);
      if (entry !== null) {
        this.entries.push(entry);
      }
    }

    const position = this.positionAt(referenceTime);
    if (this.singer.voiced && position.inside) {
      const phrase = this.phrases[position.index];
      if (referenceTime - phrase.start <= ENTRY_LATE_WINDOW_SEC) {
        this.carriedIn[position.index] = true;
      }
    }

    const held = this.heldDelta(dt, position, hasPitch);
    if (held !== 0) {
      this.heldEarned += held;
      this.contributions.push({ time: referenceTime, entry: 0, held, judgedPhrase: null });
    }

    this.judgeEntries(referenceTime);
  }

  score(): number | null {
    if (this.totalWeight <= 0 || this.phraseTime <= 0) {
      return null;
    }
    const entryPart = this.entryEarned / this.totalWeight;
    const heldPart = Math.max(0, this.heldEarned) / this.phraseTime;
    const value = RHYTHM_ENTRY_WEIGHT * entryPart + (1 - RHYTHM_ENTRY_WEIGHT) * heldPart;
    return Math.round(Math.min(1000, Math.max(0, value * 1000)));
  }

  private heldDelta(dt: number, position: Position, hasPitch: boolean): number {
    if (dt <= 0) {
      return 0;
    }
    if (position.inside) {
      return this.singer.voiced || hasPitch ? dt : 0;
    }
    return position.shortRest && hasPitch ? -dt : 0;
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
      time > this.phrases[this.nextJudged].start + ENTRY_LATE_WINDOW_SEC + SINGER_MIN_NOTE_SEC
    ) {
      const index = this.nextJudged;
      const credit = this.entryCreditFor(index) * this.weights[index];
      this.entryEarned += credit;
      this.contributions.push({ time, entry: credit, held: 0, judgedPhrase: index });
      this.nextJudged++;
    }
  }

  private entryCreditFor(index: number): number {
    const start = this.phrases[index].start;
    let best = this.carriedIn[index] ? ENTRY_CARRIED_OVER_CREDIT : 0;

    for (const entry of this.entries) {
      const offset = entry - start;
      if (offset >= -ENTRY_EARLY_WINDOW_SEC && offset <= ENTRY_LATE_WINDOW_SEC) {
        best = Math.max(best, entryCredit(offset));
      }
    }

    return best;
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
    this.cursor = 0;
  }
}
