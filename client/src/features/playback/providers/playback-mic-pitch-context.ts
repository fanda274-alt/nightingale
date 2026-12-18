import { createContext, useContext } from 'react';

import type { PitchPlayer } from '@/features/playback/lib/pitch-players';
import type { PitchSeriesSource } from '@/features/playback/lib/pitch/series-store';

/**
 * The part of the mic state the pitch canvases draw from. It leaves out the
 * scores, so a score update does not make them render or subscribe again.
 */
export type PlaybackMicPitchState = {
  multiplayer: boolean;
  micReady: boolean;
  /** Live pitch series; subscribe to it instead of reading it during render. */
  pitchSeries: PitchSeriesSource;
  players: readonly PitchPlayer[];
};

export const PlaybackMicPitchContext = createContext<PlaybackMicPitchState | null>(null);

export function usePlaybackMicPitch(): PlaybackMicPitchState {
  const context = useContext(PlaybackMicPitchContext);
  if (!context) {
    throw new Error('usePlaybackMicPitch must be used within a PlaybackMicProvider');
  }
  return context;
}
