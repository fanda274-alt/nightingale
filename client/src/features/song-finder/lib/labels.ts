import type { TranslationKey } from '@/i18n';

const NOTE_KEYS = new Map<string, TranslationKey>([
  ['official_audio', 'songFinder.notes.official_audio'],
  ['audio', 'songFinder.notes.audio'],
  ['music_video', 'songFinder.notes.music_video'],
  ['lyric_video', 'songFinder.notes.lyric_video'],
  ['cover', 'songFinder.notes.cover'],
  ['live', 'songFinder.notes.live'],
  ['karaoke', 'songFinder.notes.karaoke'],
  ['edited', 'songFinder.notes.edited'],
  ['other_video', 'songFinder.notes.other_video'],
  ['too_short', 'songFinder.notes.too_short'],
  ['too_long', 'songFinder.notes.too_long'],
  ['other_length', 'songFinder.notes.other_length'],
  ['live_stream', 'songFinder.notes.live_stream'],
]);

const ERROR_KEYS = new Map<string, TranslationKey>([
  ['age_restricted', 'songFinder.errors.age_restricted'],
  ['geo_blocked', 'songFinder.errors.geo_blocked'],
  ['unavailable', 'songFinder.errors.unavailable'],
  ['network', 'songFinder.errors.network'],
  ['download_failed', 'songFinder.errors.download_failed'],
  ['search_failed', 'songFinder.errors.search_failed'],
  ['voice_failed', 'songFinder.errors.voice_failed'],
  ['rate_limited', 'songFinder.errors.rate_limited'],
  ['job_running', 'songFinder.errors.job_running'],
  ['job_not_found', 'songFinder.errors.job_not_found'],
  ['not_understood', 'songFinder.errors.not_understood'],
  ['no_results', 'songFinder.errors.no_results'],
  ['not_ready', 'songFinder.errors.not_ready'],
  ['outside_library', 'songFinder.errors.outside_library'],
  ['add_failed', 'songFinder.errors.add_failed'],
  ['folder', 'songFinder.errors.folder'],
  ['too_many_lines', 'songFinder.errors.too_many_lines'],
]);

/** Unknown note codes are not shown. */
export const noteLabelKey = (code: string): TranslationKey | undefined => NOTE_KEYS.get(code);

export const errorLabelKey = (code: string): TranslationKey =>
  ERROR_KEYS.get(code) ?? 'songFinder.errors.generic';

/** Command failures arrive as an Error on the web and as a string from Tauri. */
export const errorCodeOf = (error: unknown): string => {
  if (error instanceof Error) {
    return error.message;
  }
  return typeof error === 'string' ? error : '';
};
