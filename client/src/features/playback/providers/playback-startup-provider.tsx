import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';

import { themeKey } from '@/features/playback/components/theme';
import { useLatestRef } from '@/shared/hooks/use-latest-ref';

import {
  PlaybackStartupActionsContext,
  PlaybackStartupStateContext,
  type PlaybackStartupActions,
  type PlaybackStartupState,
} from './playback-startup-context';
import { usePlaybackThemeState } from './playback-theme-context';
import { usePlaybackTranscriptState } from './playback-transcript-context';
import {
  usePlaybackTransportActions,
  usePlaybackTransportState,
} from './playback-transport-context';

export function PlaybackStartupProvider({ children }: { children: ReactNode }) {
  const { isReady: audioReady, paused } = usePlaybackTransportState();
  const pausedRef = useLatestRef(paused);
  const { startPlayback } = usePlaybackTransportActions();
  const { isReady: transcriptReady } = usePlaybackTranscriptState();
  const { theme } = usePlaybackThemeState();
  const activeThemeKey = themeKey(theme);
  const [readyBackgroundKey, setReadyBackgroundKey] = useState<string | null>(null);
  const [started, setStarted] = useState(false);

  const markBackgroundReady = useCallback((key: string) => {
    setReadyBackgroundKey(key);
  }, []);

  useEffect(() => {
    if (!audioReady || !transcriptReady || readyBackgroundKey !== activeThemeKey || started) {
      return undefined;
    }

    let paintFrame = 0;
    const commitFrame = requestAnimationFrame(() => {
      paintFrame = requestAnimationFrame(() => setStarted(true));
    });

    return () => {
      cancelAnimationFrame(commitFrame);
      cancelAnimationFrame(paintFrame);
    };
  }, [activeThemeKey, audioReady, readyBackgroundKey, started, transcriptReady]);

  useEffect(() => {
    if (!started) {
      return undefined;
    }

    // Paused during loading (Space, the gamepad's back button, a phone): stay
    // paused behind the pause overlay; Continue starts the audio.
    const playbackFrame = requestAnimationFrame(() => {
      if (!pausedRef.current) {
        startPlayback();
      }
    });
    return () => cancelAnimationFrame(playbackFrame);
  }, [pausedRef, startPlayback, started]);

  const stateValue = useMemo<PlaybackStartupState>(() => ({ started }), [started]);
  const actionsValue = useMemo<PlaybackStartupActions>(
    () => ({ markBackgroundReady }),
    [markBackgroundReady],
  );

  return (
    <PlaybackStartupStateContext.Provider value={stateValue}>
      <PlaybackStartupActionsContext.Provider value={actionsValue}>
        {children}
      </PlaybackStartupActionsContext.Provider>
    </PlaybackStartupStateContext.Provider>
  );
}
