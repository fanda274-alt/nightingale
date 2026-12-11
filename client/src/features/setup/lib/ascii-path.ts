import type { CachePaths } from '@/types/CachePaths';

// ctranslate2 (Whisper) and other native libraries open files through the
// ANSI code page on Windows, so model and venv paths containing Korean or
// other non-ASCII characters (e.g. C:\Users\<Korean name>) can fail to load.
// Offer a short ASCII folder on the same drive instead.
const NON_ASCII = /[^\u0020-\u007e]/;
const WINDOWS_DRIVE = /^([A-Za-z]):[\\/]/;

export const asciiFolderSuggestion = (
  paths: Array<string | null | undefined>,
): string | undefined => {
  const risky = paths.find(
    (path): path is string => typeof path === 'string' && NON_ASCII.test(path),
  );
  const drive = risky === undefined ? undefined : WINDOWS_DRIVE.exec(risky)?.[1];
  return drive === undefined ? undefined : `${drive.toUpperCase()}:\\Nightingale`;
};

// Separate cache folders that hold the Python venv, the vendored tools, the
// models they load and the videos they process; each gets its own suggestion
// under the ASCII folder (e.g. C:\Nightingale\models).
const ASCII_SENSITIVE_CACHE_FOLDERS: Partial<Record<keyof CachePaths, string>> = {
  videos: 'videos',
  models: 'models',
  vendor: 'vendor',
};

export const asciiCacheFolderSuggestion = (
  key: keyof CachePaths,
  path?: string | null,
): string | undefined => {
  const subfolder = ASCII_SENSITIVE_CACHE_FOLDERS[key];
  const base = subfolder === undefined ? undefined : asciiFolderSuggestion([path]);
  return base === undefined ? undefined : `${base}\\${subfolder}`;
};
