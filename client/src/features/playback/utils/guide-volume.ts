const DEFAULT_GUIDE_VOLUME = 0.3;

let lastAudibleVolume = DEFAULT_GUIDE_VOLUME;

/** Keeps the volume to come back to; the next song may start with the guide off. */
export const rememberGuideVolume = (volume: number): void => {
  if (volume > 0) {
    lastAudibleVolume = volume;
  }
};

/** In whole percents, so that steps down end at 0 and not at a tiny rest. */
export const steppedVolume = (volume: number, step: number): number =>
  Math.max(0, Math.min(1, Math.round((volume + step) * 100) / 100));

export const toggledGuideVolume = (volume: number): number => (volume > 0 ? 0 : lastAudibleVolume);
