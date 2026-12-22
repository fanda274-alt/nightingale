import { atom, useAtom } from 'jotai';

import type { Song } from '@/types/Song';

export type ClearCacheTarget = 'all' | 'videos' | 'models';

/** An action that deletes song analyses, waiting for the user to confirm it. */
export type AnalysisReset = {
  kind: 'full-reanalysis' | 'delete-cache';
  /** The song it is for; without one, every analyzed song in the filtered list. */
  songTitle?: string;
  run: () => void;
};

export type DialogMode =
  | 'exit'
  | 'create-profile'
  | 'select-profile'
  | 'leaderboards'
  | 'about'
  | 'clear-playback-queue'
  | 'light-analysis-settings'
  | 'remote-control'
  | 'folder-connect'
  | 'jellyfin-connect'
  | 'navidrome-connect'
  | 'plex-connect'
  | { mode: 'language'; song: Song }
  | { mode: 'edit-lyrics'; song: Song }
  | { mode: 'view-lyrics'; song: Song }
  | { mode: 'song-leaderboard'; song: Song }
  | { mode: 'clear-cache'; target: ClearCacheTarget }
  | { mode: 'reset-analysis'; reset: AnalysisReset }
  | null;

const dialogAtom = atom<DialogMode>(null);

export const useDialog = () => {
  const [mode, setMode] = useAtom(dialogAtom);

  return {
    mode,
    setMode,
    close: () => setMode(null),
  };
};
