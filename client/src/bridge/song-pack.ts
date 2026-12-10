import { z } from 'zod';

import type { LibraryMenuFilters } from '@/types/LibraryMenuFilters';
import type { SongPackEstimate } from '@/types/SongPackEstimate';
import type { SongPackExportResult } from '@/types/SongPackExportResult';
import type { SongPackProgress } from '@/types/SongPackProgress';
import type { SongPackSkip } from '@/types/SongPackSkip';

import { downloadWebExport } from './playback';
import { invoke, isTauri, listen, type UnlistenFn } from './runtime';
import { selectFolderPath } from './source';

const skipSchema = z.object({
  fileHash: z.string(),
  title: z.string(),
  artist: z.string(),
  reason: z.enum(['usdx', 'missing_file', 'unsupported_file', 'changed_file']),
}) satisfies z.ZodType<SongPackSkip>;

const estimateSchema = z.object({
  songs: z.number().int().nonnegative(),
  bytes: z.number().nonnegative(),
  skipped: z.array(skipSchema),
}) satisfies z.ZodType<SongPackEstimate>;

const exportResultSchema = z.object({
  path: z.string(),
  songs: z.number().int().nonnegative(),
  bytes: z.number().nonnegative(),
  skipped: z.array(skipSchema),
}) satisfies z.ZodType<SongPackExportResult>;

const progressSchema = z.object({
  phase: z.enum(['export', 'import']),
  done: z.number().int().nonnegative(),
  total: z.number().int().nonnegative(),
  title: z.string(),
}) satisfies z.ZodType<SongPackProgress>;

export const listSongHashes = async (filters: LibraryMenuFilters): Promise<string[]> =>
  z.array(z.string()).parse(await invoke('list_song_hashes', { filters }));

export const estimateSongPack = async (hashes: readonly string[]): Promise<SongPackEstimate> =>
  estimateSchema.parse(await invoke('estimate_song_pack', { hashes }));

export type SongPackExport = SongPackExportResult & {
  delivery: 'download' | 'filesystem';
};

/** Desktop asks for a folder first (`undefined` when cancelled); the web build downloads the file. */
export const exportSongPack = async (
  hashes: readonly string[],
  fileName: string,
): Promise<SongPackExport | undefined> => {
  const destDir = isTauri ? await selectFolderPath() : undefined;
  if (isTauri && destDir === undefined) {
    return undefined;
  }

  const args = destDir === undefined ? { hashes, fileName } : { hashes, fileName, destDir };
  const result = exportResultSchema.parse(await invoke('export_song_pack', args));
  if (!isTauri) {
    downloadWebExport(result.path);
  }
  return { ...result, delivery: isTauri ? 'filesystem' : 'download' };
};

export const onSongPackProgress = async (
  cb: (progress: SongPackProgress) => void,
): Promise<UnlistenFn> =>
  await listen<unknown>('song-pack-progress', ({ payload }) => {
    const parsed = progressSchema.safeParse(payload);
    if (parsed.success) {
      cb(parsed.data);
    }
  });
