import type { Song } from '@/types/Song';

/** Karaoke videos carry no reference vocal to score against. */
export const songHasScoring = (song: Song): boolean => song.transcript_source !== 'Karaoke';
