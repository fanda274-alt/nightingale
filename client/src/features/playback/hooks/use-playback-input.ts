import { useCallback, useEffect } from 'react';

import { useNavInput } from '@/features/menu/hooks/use-nav-input';
import { usePlaybackConfigPersist } from '@/features/playback/hooks/use-playback-config-persist';
import {
  usePlaybackMicActions,
  usePlaybackMicState,
  usePlaybackThemeActions,
  usePlaybackTranscriptActions,
  usePlaybackTranscriptState,
  usePlaybackTransportActions,
  usePlaybackTransportState,
} from '@/features/playback/providers';
import {
  rememberGuideVolume,
  steppedVolume,
  toggledGuideVolume,
} from '@/features/playback/utils/guide-volume';
import { lineJumpTarget } from '@/features/playback/utils/lyrics-gap';
import { useLatestRef } from '@/shared/hooks/use-latest-ref';
import type { AppConfig } from '@/types/AppConfig';
import type { Segment } from '@/types/Transcript';

type KeyboardActions = {
  paused: boolean;
  guideVolume: number;
  masterVolume: number;
  guideAvailable: boolean;
  setGuideVolume: (volume: number) => void;
  setMasterVolume: (volume: number) => void;
  persistConfig: (patch: Partial<AppConfig>) => void;
  handlePause: () => void;
  handleContinue: () => void;
  cycleTheme: () => void;
  cycleFlavor: () => void;
  handleToggleMic: () => void;
  handleCycleMic: () => void;
  handleToggleMicMonitor: () => void;
  multiplayer: boolean;
};

function handleGuideKey(key: string, actions: KeyboardActions): boolean {
  let next: number;
  if (key === 'g' || key === 'G') {
    next = toggledGuideVolume(actions.guideVolume);
  } else if (key === '=' || key === '+') {
    next = steppedVolume(actions.guideVolume, 0.1);
  } else if (key === '-') {
    next = steppedVolume(actions.guideVolume, -0.1);
  } else {
    return false;
  }

  if (actions.guideAvailable) {
    actions.setGuideVolume(next);
    actions.persistConfig({ guide_volume: next, master_volume: actions.masterVolume });
  }
  return true;
}

function handleMasterKey(key: string, actions: KeyboardActions): boolean {
  if (key !== '[' && key !== ']') {
    return false;
  }

  const next = steppedVolume(actions.masterVolume, key === ']' ? 0.1 : -0.1);
  actions.setMasterVolume(next);
  actions.persistConfig({ master_volume: next, guide_volume: actions.guideVolume });
  return true;
}

function handleKeyboardShortcut(event: KeyboardEvent, actions: KeyboardActions): void {
  if (event.key === ' ') {
    event.preventDefault();
    if (actions.paused) {
      actions.handleContinue();
    } else {
      actions.handlePause();
    }
    return;
  }
  if (actions.paused || handleGuideKey(event.key, actions) || handleMasterKey(event.key, actions)) {
    return;
  }

  if (actions.multiplayer && ['m', 'n'].includes(event.key.toLowerCase())) {
    return;
  }

  const shortcuts: Readonly<Record<string, () => void>> = {
    t: actions.cycleTheme,
    f: actions.cycleFlavor,
    m: actions.handleToggleMic,
    n: actions.handleCycleMic,
    r: actions.handleToggleMicMonitor,
  };
  shortcuts[event.key.toLowerCase()]?.();
}

type LineJump = {
  segments: Segment[];
  getCurrentTime: () => number;
  seek: (time: number) => void;
};

function jumpLine(delta: 1 | -1, { segments, getCurrentTime, seek }: LineJump): void {
  const { target } = lineJumpTarget(segments, getCurrentTime(), 0, delta);
  if (target >= 0) {
    seek(segments[target].start);
  }
}

type SkipBounds = {
  time: number;
  firstSegmentStart: number;
  introSkipLeadSec: number;
  lastSegmentEnd: number;
  handleSkipIntro: () => void;
  handleSkipOutro: () => void;
};

function skipIntroOrOutro(bounds: SkipBounds): void {
  if (bounds.time < bounds.firstSegmentStart - bounds.introSkipLeadSec) {
    bounds.handleSkipIntro();
  } else if (bounds.time > bounds.lastSegmentEnd + 1) {
    bounds.handleSkipOutro();
  }
}

/**
 * Wires keyboard + gamepad input for the playback session. Reads everything it
 * needs from the playback contexts; only the app config is passed in so we can
 * persist volume changes without coupling this hook to the config query.
 */
export function usePlaybackInput(config: AppConfig | null, enabled = true) {
  const { paused, isReady, guideVolume, masterVolume, guideAvailable } =
    usePlaybackTransportState();
  const { getCurrentTime, seek, setGuideVolume, setMasterVolume, handlePause, handleContinue } =
    usePlaybackTransportActions();
  const { cycleTheme, cycleFlavor } = usePlaybackThemeActions();
  const { firstSegmentStart, lastSegmentEnd, introSkipLeadSec, segments } =
    usePlaybackTranscriptState();
  const { handleSkipIntro, handleSkipOutro } = usePlaybackTranscriptActions();
  const { handleToggleMic, handleCycleMic, handleToggleMicMonitor } = usePlaybackMicActions();
  const { multiplayer } = usePlaybackMicState();

  const persistConfig = usePlaybackConfigPersist(config);

  const pausedRef = useLatestRef(paused);

  // Gamepad (and remote arrow keys): nav.back = pause/resume, nav.confirm =
  // skip intro/outro, nav.left/right = previous/next lyric line.
  useNavInput(
    useCallback(
      (action) => {
        if (!enabled) {
          return;
        }
        if (action.back) {
          if (pausedRef.current) {
            handleContinue();
          } else {
            handlePause();
          }
          return;
        }

        if (pausedRef.current) {
          return;
        }

        if (!isReady) {
          return;
        }
        if (action.left || action.right) {
          jumpLine(action.right ? 1 : -1, { segments, getCurrentTime, seek });
        } else if (action.confirm) {
          skipIntroOrOutro({
            time: getCurrentTime(),
            firstSegmentStart,
            introSkipLeadSec,
            lastSegmentEnd,
            handleSkipIntro,
            handleSkipOutro,
          });
        }
      },
      [
        enabled,
        handlePause,
        handleContinue,
        pausedRef,
        isReady,
        getCurrentTime,
        seek,
        segments,
        firstSegmentStart,
        lastSegmentEnd,
        introSkipLeadSec,
        handleSkipIntro,
        handleSkipOutro,
      ],
    ),
  );

  // The saved volume, not the live one: a slider dragged to 0 passes 1 %.
  const savedGuideVolume = config?.guide_volume ?? 0;
  useEffect(() => rememberGuideVolume(savedGuideVolume), [savedGuideVolume]);

  // Keyboard-only shortcuts (G, T, F, M, N, R, +/-, [, ], Space)
  useEffect(() => {
    if (!enabled) {
      return undefined;
    }
    const actions: KeyboardActions = {
      paused,
      guideVolume,
      masterVolume,
      guideAvailable,
      setGuideVolume,
      setMasterVolume,
      persistConfig,
      handlePause,
      handleContinue,
      cycleTheme,
      cycleFlavor,
      handleToggleMic,
      handleCycleMic,
      handleToggleMicMonitor,
      multiplayer,
    };
    const onKeyDown = (event: KeyboardEvent) => handleKeyboardShortcut(event, actions);

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    enabled,
    paused,
    guideVolume,
    masterVolume,
    guideAvailable,
    setGuideVolume,
    setMasterVolume,
    cycleTheme,
    cycleFlavor,
    persistConfig,
    handlePause,
    handleContinue,
    handleToggleMic,
    handleCycleMic,
    handleToggleMicMonitor,
    multiplayer,
  ]);
}
