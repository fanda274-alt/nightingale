import type { PitchSeries } from './state';

/**
 * Read side of a live pitch series. The series changes on every audio tick
 * (~30 Hz), so it lives outside React state: only the canvases that draw pitch
 * subscribe and redraw, instead of the whole playback tree re-rendering.
 */
export type PitchSeriesSource = {
  /** Latest series; the same object is returned until the next publish. */
  getSnapshot: () => PitchSeries;
  /** Called after every publish. Returns the unsubscribe function. */
  subscribe: (listener: () => void) => () => void;
};

export const EMPTY_PITCH_SERIES: PitchSeries = {
  refPitches: [],
  userPitches: [],
  displaySemitones: [],
  similarities: [],
  times: [],
  referenceTrack: null,
  referenceTime: 0,
  currentTime: 0,
};

/**
 * Holds the latest pitch series. `publish` takes a builder instead of a
 * finished series so the copy is only made when someone reads it: with no
 * pitch display on screen (mic off, no pitch guide) nothing is allocated.
 * The builder must read state that does not change until the next publish.
 */
export class PitchSeriesStore implements PitchSeriesSource {
  private current: PitchSeries = EMPTY_PITCH_SERIES;
  private pending: (() => PitchSeries) | null = null;
  private readonly listeners = new Set<() => void>();

  readonly getSnapshot = (): PitchSeries => {
    if (this.pending !== null) {
      this.current = this.pending();
      this.pending = null;
    }
    return this.current;
  };

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  publish(build: () => PitchSeries): void {
    this.pending = build;
    for (const listener of this.listeners) {
      listener();
    }
  }
}
