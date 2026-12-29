import type { LrclibCandidate } from '@/types/LrclibCandidate';

/**
 * Whether the lyrics editor shows its online lyrics tab. A failed lookup
 * (offline) keeps the tab: its error asks to check the internet connection,
 * and hiding the tab hid that message too. A song that already uses lyrics
 * (`usesLyrics`) has no use for a single match, a song whose words were
 * written down from the singing has.
 */
export const matchesTab = (
  candidates: readonly LrclibCandidate[],
  usesLyrics: boolean,
  loading: boolean,
  failed: boolean,
) => {
  const count = candidates.length;
  const hasMatches = usesLyrics ? count > 1 : count > 0;
  return { count, showMatchesTab: hasMatches || loading || failed };
};

/**
 * The lookup's error. The desktop app's invoke rejects with the command's
 * error text, a plain string, so `instanceof Error` alone missed it there.
 */
export const lookupError = (failed: boolean, error: unknown): Error | null => {
  if (!failed) {
    return null;
  }
  return error instanceof Error ? error : new Error(String(error));
};
