import { open } from '@tauri-apps/plugin-dialog';
import { revealItemInDir } from '@tauri-apps/plugin-opener';
import { z } from 'zod';

import type { DownloadMode } from '@/types/DownloadMode';
import type { JobError } from '@/types/JobError';
import type { RecognizeResponse } from '@/types/RecognizeResponse';
import type { SearchResponse } from '@/types/SearchResponse';
import type { SongFinderCandidate } from '@/types/SongFinderCandidate';
import type { SongFinderFolder } from '@/types/SongFinderFolder';
import type { SongFinderStatus } from '@/types/SongFinderStatus';

import { invoke, isTauri } from './runtime';

/** Picking and showing the save folder needs the desktop app's file dialogs. */
export const FOLDER_ACTIONS_SUPPORTED = isTauri;

const downloadModeSchema = z.enum(['audio', 'video', 'karaoke']) satisfies z.ZodType<DownloadMode>;

const jobErrorSchema = z.object({
  code: z.string(),
  message: z.string(),
}) satisfies z.ZodType<JobError>;

const candidateSchema = z.object({
  id: z.string(),
  url: z.string(),
  title: z.string(),
  channel: z.string(),
  duration: z.number().nullable(),
  views: z.number().nullable(),
  score: z.number(),
  notes: z.array(z.string()),
  artist: z.string(),
  songTitle: z.string(),
  alreadyHave: z.boolean(),
}) satisfies z.ZodType<SongFinderCandidate>;

const folderSchema = z.object({
  path: z.string(),
  libraryRoot: z.string(),
  createdDefault: z.boolean(),
}) satisfies z.ZodType<SongFinderFolder>;

const statusSchema = z.object({
  env: z.object({
    state: z.enum(['needs_setup', 'not_prepared', 'preparing', 'ready', 'failed']),
    message: z.string().nullable(),
  }),
  settings: z.object({
    folder: z.string().nullable(),
    mode: downloadModeSchema,
    autoDownload: z.boolean(),
    legacyImported: z.boolean(),
    defaultFolderCreated: z.boolean(),
    videoDefaultApplied: z.boolean(),
  }),
  folder: folderSchema.nullable(),
  jobs: z.array(
    z.object({
      id: z.string(),
      query: z.string(),
      mode: downloadModeSchema,
      origin: z.enum(['single', 'batch']),
      status: z.enum([
        'pending',
        'searching',
        'downloading',
        'adding',
        'done',
        'failed',
        'skipped',
      ]),
      progress: z.number().nullable(),
      chosen: candidateSchema.nullable(),
      candidates: z.array(candidateSchema),
      filePath: z.string().nullable(),
      fileHash: z.string().nullable(),
      error: jobErrorSchema.nullable(),
      force: z.boolean(),
      createdAtMs: z.number(),
      musicVideoMissing: z.boolean(),
      replaces: z
        .object({ path: z.string(), hash: z.string(), videoId: z.string().nullable() })
        .nullable(),
      analysis: z.object({
        state: z.enum(['none', 'queued', 'analyzing', 'ready', 'failed']),
        percent: z.number().nullable(),
        message: z.string().nullable(),
      }),
    }),
  ),
}) satisfies z.ZodType<SongFinderStatus>;

const searchResponseSchema = z.object({
  candidates: z.array(candidateSchema),
  mode: downloadModeSchema,
  error: jobErrorSchema.nullable(),
}) satisfies z.ZodType<SearchResponse>;

const recognizeResponseSchema = z.object({
  text: z.string().nullable(),
  error: jobErrorSchema.nullable(),
}) satisfies z.ZodType<RecognizeResponse>;

export const loadSongFinderStatus = async (): Promise<SongFinderStatus> =>
  statusSchema.parse(await invoke('song_finder_status'));

/** Installs the song finder's tools when needed; returns immediately. */
export const prepareSongFinder = async (): Promise<void> => {
  await invoke('song_finder_prepare');
};

export const searchSongs = async (query: string, mode: DownloadMode): Promise<SearchResponse> =>
  searchResponseSchema.parse(await invoke('song_finder_search', { query, mode }));

export const addSong = async (
  query: string,
  mode: DownloadMode,
  candidate: SongFinderCandidate,
): Promise<string> => z.string().parse(await invoke('song_finder_add', { query, mode, candidate }));

export const addSongBatch = async (text: string, mode: DownloadMode): Promise<string[]> =>
  z.array(z.string()).parse(await invoke('song_finder_add_batch', { text, mode }));

export const retrySongJob = async (id: string, force: boolean): Promise<void> => {
  await invoke('song_finder_retry', { id, force });
};

export const replaceSongJob = async (id: string, candidate: SongFinderCandidate): Promise<void> => {
  await invoke('song_finder_replace', { id, candidate });
};

export const removeSongJob = async (id: string): Promise<void> => {
  await invoke('song_finder_remove', { id });
};

export const clearFinishedSongJobs = async (): Promise<void> => {
  await invoke('song_finder_clear_finished');
};

const pcmToBase64 = (pcm: Int16Array): string => {
  const view = new DataView(new ArrayBuffer(pcm.length * 2));
  pcm.forEach((sample, index) => view.setInt16(index * 2, sample, true));
  const bytes = new Uint8Array(view.buffer);
  const chunks: string[] = [];
  const chunkSize = 0x8000;
  for (let start = 0; start < bytes.length; start += chunkSize) {
    chunks.push(String.fromCharCode(...bytes.subarray(start, start + chunkSize)));
  }
  return btoa(chunks.join(''));
};

/** Sends 16 kHz mono PCM for Korean speech recognition. */
export const recognizeVoice = async (pcm16k: Int16Array): Promise<RecognizeResponse> =>
  recognizeResponseSchema.parse(
    await invoke('song_finder_recognize', { pcmBase64: pcmToBase64(pcm16k) }),
  );

export const setSongFinderFolder = async (path: string): Promise<SongFinderFolder> =>
  folderSchema.parse(await invoke('song_finder_set_folder', { path }));

export const setSongFinderPreferences = async (
  mode: DownloadMode,
  autoDownload: boolean,
): Promise<void> => {
  await invoke('song_finder_set_preferences', { mode, autoDownload });
};

/** Returns `undefined` when the user closes the picker. */
export const pickFolder = async (defaultPath: string): Promise<string | undefined> => {
  const picked = await open({ directory: true, multiple: false, defaultPath });
  return picked ?? undefined;
};

export const revealFolder = async (path: string): Promise<void> => {
  await revealItemInDir(path);
};
