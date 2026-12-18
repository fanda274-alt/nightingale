import { z } from 'zod';

import type { LrclibCandidate } from '@/types/LrclibCandidate';
import type { LyricsFile } from '@/types/LyricsFile';
import type { SidecarLrc } from '@/types/SidecarLrc';

import { invoke } from './runtime';
import { lrclibCandidatesSchema } from './schemas';

const sidecarLrcSchema = z.object({
  text: z.string(),
  file_name: z.string(),
  kind: z.enum(['lrc', 'elrc']),
}) satisfies z.ZodType<SidecarLrc>;

export const loadLyrics = async (fileHash: string): Promise<LyricsFile | null> => {
  return await invoke<LyricsFile | null>('load_lyrics', { fileHash });
};

export const loadSidecarLrc = async (fileHash: string): Promise<SidecarLrc | null> => {
  const value = await invoke('load_sidecar_lrc', { fileHash });
  return value === null ? null : sidecarLrcSchema.parse(value);
};

/** How an analyzed song's lyrics were timed; null when not aligned to lyrics. */
export type LyricsTiming = 'tj' | 'lrc_sync' | 'ai';

const lyricsTimingSchema = z.enum(['tj', 'lrc_sync', 'ai']).nullable();

export const loadLyricsTiming = async (fileHash: string): Promise<LyricsTiming | null> => {
  return lyricsTimingSchema.parse(await invoke('lyrics_timing', { fileHash }));
};

export const searchLrclibLyrics = async (fileHash: string): Promise<LrclibCandidate[]> => {
  return lrclibCandidatesSchema.parse(await invoke('search_lrclib_lyrics', { fileHash }));
};

export const saveLyrics = async (fileHash: string, lines: string[]): Promise<void> => {
  return await invoke<void>('save_lyrics', { fileHash, lines });
};

export const provideLrc = async (
  fileHash: string,
  lrcText: string,
  separateStems: boolean,
): Promise<void> => {
  return await invoke<void>('provide_lrc', { fileHash, lrcText, separateStems });
};

export const applyTimedLyrics = async (fileHash: string, lrcText: string): Promise<void> => {
  return await invoke<void>('apply_timed_lyrics', { fileHash, lrcText });
};

export const alignLrcLyrics = async (fileHash: string, lrcText: string): Promise<void> => {
  return await invoke<void>('align_lrc_lyrics', { fileHash, lrcText });
};
