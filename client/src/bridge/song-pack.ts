import { open } from '@tauri-apps/plugin-dialog';
import { z } from 'zod';

import { t } from '@/i18n';
import type { LibraryMenuFilters } from '@/types/LibraryMenuFilters';
import type { SongPackEstimate } from '@/types/SongPackEstimate';
import type { SongPackExportResult } from '@/types/SongPackExportResult';
import type { SongPackImportResult } from '@/types/SongPackImportResult';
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

const importResultSchema = z.object({
  imported: z.array(z.string()),
  existing: z.array(z.string()),
  failed: z.array(z.object({ fileHash: z.string(), title: z.string(), message: z.string() })),
}) satisfies z.ZodType<SongPackImportResult>;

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

/** Desktop opens a file dialog; the web build asks for a path the server can read. */
export const pickSongPack = async (): Promise<string | undefined> => {
  if (isTauri) {
    const picked = await open({
      multiple: false,
      filters: [{ name: t('library.songPack.filterName'), extensions: ['ngepack'] }],
    });
    return picked ?? undefined;
  }
  const typed = window.prompt(t('library.songPack.serverPathPrompt'))?.trim();
  return typed === undefined || typed === '' ? undefined : typed;
};

export const importSongPack = async (path: string): Promise<SongPackImportResult> =>
  importResultSchema.parse(await invoke('import_song_pack', { path }));

export const onSongPackProgress = async (
  cb: (progress: SongPackProgress) => void,
): Promise<UnlistenFn> =>
  await listen<unknown>('song-pack-progress', ({ payload }) => {
    const parsed = progressSchema.safeParse(payload);
    if (parsed.success) {
      cb(parsed.data);
    }
  });
