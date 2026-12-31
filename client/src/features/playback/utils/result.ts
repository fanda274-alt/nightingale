import type { ScoreRecord } from '@/types/ScoreRecord';

export function halfStarUnits(score: number): number {
  return Math.min(10, Math.round(score / 100));
}

/**
 * Reserved songs play on without a singer. A microphone that hears the speakers
 * earns a few points then: less than half a star is no score to keep.
 */
export function scoresToSave<T extends { profile: string | null; score: number }>(
  results: readonly T[],
): (T & { profile: string })[] {
  return results.filter(
    (result): result is T & { profile: string } =>
      result.profile !== null && halfStarUnits(result.score) > 0,
  );
}

export function topScoresForSong(
  records: ScoreRecord[],
  songHash: string,
  limit: number,
): ScoreRecord[] {
  const best = new Map<string, ScoreRecord>();

  for (const record of records) {
    if (record.song_hash !== songHash) {
      continue;
    }

    const previous = best.get(record.profile);
    if (previous === undefined || record.score > previous.score) {
      best.set(record.profile, record);
    }
  }

  return [...best.values()].toSorted((a, b) => b.score - a.score).slice(0, limit);
}
