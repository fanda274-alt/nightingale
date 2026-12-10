import type { TranslationKey } from '@/i18n';
import type { SongPackSkipReason } from '@/types/SongPackSkipReason';

/** A pack bigger than this does not fit on a FAT32 drive. */
export const FAT32_MAX_FILE_BYTES = 4_294_967_295;

/** The most songs one pack holds; import refuses bigger packs. */
export const MAX_PACK_SONGS = 5000;

const ERROR_KEYS = new Map<string, TranslationKey>([
  ['pack_busy', 'library.songPack.busy'],
  ['pack_file_too_large', 'library.songPack.fileTooLarge'],
  ['pack_no_space', 'library.songPack.noSpace'],
  ['pack_empty', 'library.songPack.nothingToExport'],
  ['pack_invalid', 'library.songPack.invalid'],
]);

const REASON_KEYS: Record<SongPackSkipReason, TranslationKey> = {
  usdx: 'library.songPack.reason.usdx',
  missing_file: 'library.songPack.reason.missingFile',
  unsupported_file: 'library.songPack.reason.unsupportedFile',
  changed_file: 'library.songPack.reason.changedFile',
};

/** Command failures arrive as an Error on the web and as a string from Tauri. */
export const songPackErrorText = (error: unknown): string => {
  if (error instanceof Error) {
    return error.message;
  }
  return typeof error === 'string' ? error : String(error);
};

export const songPackErrorKey = (text: string): TranslationKey | undefined => ERROR_KEYS.get(text);

export const skipReasonKey = (reason: SongPackSkipReason): TranslationKey => REASON_KEYS[reason];
