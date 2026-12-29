import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { toast } from 'sonner';

import type { PlaybackPlayer } from '@/bridge/playback-session';
import { useMicCapture, useMicPitch } from '@/features/microphone/hooks/use-mic-pitch';
import { useMicReactive, type MicReactiveRef } from '@/features/microphone/hooks/use-mic-reactive';
import { useMicDevices, type MicDevice } from '@/features/microphone/queries/use-mic-devices';
import {
  usePitchScoring,
  type PitchScoringSource,
} from '@/features/playback/hooks/use-pitch-scoring';
import { usePlaybackConfigPersist } from '@/features/playback/hooks/use-playback-config-persist';
import { micNoticeKey, MicNotices } from '@/features/playback/lib/mic-notices';
import { pitchPlayers, samePitchPlayers } from '@/features/playback/lib/pitch-players';
import { DEFAULT_MIC_LATENCY_COMPENSATION_SEC } from '@/features/playback/lib/pitch/constants';
import type { ScoreBreakdown } from '@/features/playback/lib/pitch/rhythm';
import type { PitchSeriesSource } from '@/features/playback/lib/pitch/series-store';
import { t } from '@/i18n';
import { defaultPlayerColor, type PlayerColor } from '@/shared/player-colors';
import type { AppConfig } from '@/types/AppConfig';

import { PlaybackMicPitchContext, type PlaybackMicPitchState } from './playback-mic-pitch-context';
import {
  usePlaybackTransportActions,
  usePlaybackTransportState,
} from './playback-transport-context';

export type PlaybackPlayerMicState = {
  id: string;
  profile: string | null;
  microphoneId: string | null;
  color: PlayerColor;
  micName: string;
  liveScores: ScoreBreakdown | null;
  scores: ScoreBreakdown;
  /** Live pitch series; subscribe to it instead of reading it during render. */
  pitchSeries: PitchSeriesSource;
  micCaptureActive: boolean;
  micPitchActive: boolean;
  micReady: boolean;
  error: string | null;
};

export type PlaybackMicState = {
  multiplayer: boolean;
  players: PlaybackPlayerMicState[];
  devices: readonly MicDevice[];
  micUserEnabled: boolean;
  micMonitorUserEnabled: boolean;
  selectedMicId: string | null;
  micName: string;
  liveScores: ScoreBreakdown | null;
  scores: ScoreBreakdown;
  /** Live pitch series; subscribe to it instead of reading it during render. */
  pitchSeries: PitchSeriesSource;
  micCaptureActive: boolean;
  micPitchActive: boolean;
  micReady: boolean;
};

export type PlaybackMicActions = {
  reactiveRef: MicReactiveRef;
  handleToggleMic: () => void;
  handleCycleMic: () => void;
  handleToggleMicMonitor: () => void;
  selectMic: (deviceId: string) => void;
};

const EMPTY_PLAYERS: readonly PlaybackPlayer[] = [];
const NO_VOCALS = (): AudioBuffer | null => null;
const MicStateContext = createContext<PlaybackMicState | null>(null);
const MicActionsContext = createContext<PlaybackMicActions | null>(null);

type PlaybackMicProviderProps = {
  config: AppConfig | null;
  players?: readonly PlaybackPlayer[];
  /** False for songs that are never scored: reference and microphone pitch analysis stay off. */
  scoring: boolean;
  /** False when the song has no separate vocals track to score rhythm against. */
  rhythmScoring: boolean;
  children: ReactNode;
};

type MicPlayerConfig = {
  present: boolean;
  id: string;
  profile: string | null;
  microphoneId: string | null;
  color: PlayerColor;
};

type InternalPlayerMicState = PlaybackPlayerMicState & { present: boolean };

type PlayerMicInput = {
  player: MicPlayerConfig;
  captureEnabled: boolean;
  pitchEnabled: boolean;
  emitAudio: boolean;
  source: PitchScoringSource;
  latencySec: number;
};

type CaptureSettings = {
  captureEnabled: boolean;
  pitchEnabled: boolean;
  emitAudio: boolean;
};

const latencyCompensation = (config: AppConfig | null): number =>
  config?.mic_latency_compensation_sec ?? DEFAULT_MIC_LATENCY_COMPENSATION_SEC;

const combineMultiChannel = (config: AppConfig | null, multiplayer: boolean): boolean =>
  multiplayer
    ? (config?.multiplayer_combine_multi_channel ?? true)
    : (config?.combine_multi_channel ?? true);

function playerConfigs(
  players: readonly PlaybackPlayer[],
  selectedMicId: string | null,
): MicPlayerConfig[] {
  if (players.length === 0) {
    return [
      {
        present: true,
        id: 'solo',
        profile: null,
        microphoneId: selectedMicId,
        color: defaultPlayerColor(0),
      },
    ];
  }
  return players.map((player) => ({
    present: true,
    id: player.id,
    profile: player.profile,
    microphoneId: player.microphoneId,
    color: player.color,
  }));
}

function playerAt(players: readonly MicPlayerConfig[], index: number): MicPlayerConfig {
  const player = players.at(index);
  if (player !== undefined) {
    return player;
  }
  return {
    present: false,
    id: `inactive-${index + 1}`,
    profile: null,
    microphoneId: null,
    color: defaultPlayerColor(index),
  };
}

type CaptureInput = {
  multiplayer: boolean;
  playbackActive: boolean;
  scoring: boolean;
  micUserEnabled: boolean;
  micMonitorUserEnabled: boolean;
};

function captureSettings({
  multiplayer,
  playbackActive,
  scoring,
  micUserEnabled,
  micMonitorUserEnabled,
}: CaptureInput): CaptureSettings {
  if (multiplayer) {
    return {
      captureEnabled: (playbackActive && scoring) || micMonitorUserEnabled,
      pitchEnabled: playbackActive && scoring,
      emitAudio: playbackActive && micMonitorUserEnabled,
    };
  }
  const pitchEnabled = playbackActive && scoring && micUserEnabled;
  return {
    captureEnabled: pitchEnabled || micMonitorUserEnabled,
    pitchEnabled,
    emitAudio: playbackActive && micMonitorUserEnabled,
  };
}

function usePlayerMic({
  player,
  captureEnabled,
  pitchEnabled,
  emitAudio,
  source,
  latencySec,
}: PlayerMicInput): InternalPlayerMicState {
  const shouldCapture = captureEnabled && player.present;
  const shouldTrackPitch = pitchEnabled && player.present;
  const captureOptions = useMemo(() => ({ emit_audio: emitAudio }), [emitAudio]);
  const { active: micCaptureActive, error: micCaptureError } = useMicCapture({
    captureId: player.id,
    deviceId: player.microphoneId,
    enabled: shouldCapture,
    options: captureOptions,
  });
  const {
    latestPitchRef,
    active: micPitchActive,
    error: micPitchError,
  } = useMicPitch(player.id, shouldTrackPitch);
  const { series, scores } = usePitchScoring(
    { ...source, isReady: source.isReady && player.present },
    latestPitchRef,
    latencySec,
  );
  const micReady = micCaptureActive && micPitchActive;

  return {
    ...player,
    micName: '',
    liveScores: micReady ? scores : null,
    scores,
    pitchSeries: series,
    micCaptureActive,
    micPitchActive,
    micReady,
    error: micCaptureError ?? micPitchError,
  };
}

function namePlayer(player: InternalPlayerMicState, devices: readonly MicDevice[]) {
  const device = devices.find((candidate) => candidate.deviceId === player.microphoneId);
  return {
    id: player.id,
    profile: player.profile,
    microphoneId: player.microphoneId,
    color: player.color,
    micName: device?.label ?? player.microphoneId ?? t('settings.microphone.default'),
    liveScores: player.liveScores,
    scores: player.scores,
    pitchSeries: player.pitchSeries,
    micCaptureActive: player.micCaptureActive,
    micPitchActive: player.micPitchActive,
    micReady: player.micReady,
    error: player.error,
  } satisfies PlaybackPlayerMicState;
}

const PLAYER_FIELDS = [
  'id',
  'profile',
  'microphoneId',
  'color',
  'micName',
  'liveScores',
  'scores',
  'pitchSeries',
  'micCaptureActive',
  'micPitchActive',
  'micReady',
  'error',
] as const satisfies readonly (keyof PlaybackPlayerMicState)[];

function samePlayers(a: PlaybackPlayerMicState[], b: PlaybackPlayerMicState[]): boolean {
  return (
    a.length === b.length &&
    a.every((player, index) => PLAYER_FIELDS.every((key) => Object.is(player[key], b[index][key])))
  );
}

/**
 * Keeps the previous value while `same` finds nothing changed, so a context
 * value built from it (and every consumer) only changes with real state.
 */
function useStable<T>(value: T, same: (previous: T, next: T) => boolean): T {
  const [stable, setStable] = useState(value);
  if (same(stable, value)) {
    return stable;
  }
  setStable(value);
  return value;
}

function showMicError(error: string, multiplayer: boolean, index: number): void {
  const key = micNoticeKey(error);
  if (key !== null && !multiplayer) {
    toast.info(t(key));
    return;
  }
  toast.error(
    t('playback.playbackMicContext.message', {
      value1: multiplayer
        ? t('playback.players.playerNumber', { number: index + 1 })
        : t('settings.microphone.label'),
      value2: key === null ? error : t(key),
    }),
  );
}

type MicStateInput = {
  multiplayer: boolean;
  players: PlaybackPlayerMicState[];
  devices: readonly MicDevice[];
  primary: PlaybackPlayerMicState;
  micUserEnabled: boolean;
  micMonitorUserEnabled: boolean;
};

function micState(input: MicStateInput): PlaybackMicState {
  const { multiplayer, players, primary } = input;
  if (multiplayer) {
    return {
      multiplayer,
      players,
      devices: input.devices,
      micUserEnabled: true,
      micMonitorUserEnabled: input.micMonitorUserEnabled,
      selectedMicId: primary.microphoneId,
      micName: primary.micName,
      liveScores: primary.liveScores,
      scores: primary.scores,
      pitchSeries: primary.pitchSeries,
      micCaptureActive: primary.micCaptureActive,
      micPitchActive: primary.micPitchActive,
      micReady: primary.micReady,
    };
  }
  return {
    multiplayer,
    players,
    devices: input.devices,
    micUserEnabled: input.micUserEnabled,
    micMonitorUserEnabled: input.micMonitorUserEnabled,
    selectedMicId: primary.microphoneId,
    micName: primary.micName,
    liveScores: primary.liveScores,
    scores: primary.scores,
    pitchSeries: primary.pitchSeries,
    micCaptureActive: primary.micCaptureActive,
    micPitchActive: primary.micPitchActive,
    micReady: primary.micReady,
  };
}

export function PlaybackMicProvider({
  config,
  players,
  scoring,
  rhythmScoring,
  children,
}: PlaybackMicProviderProps) {
  const sessionPlayers = players ?? EMPTY_PLAYERS;
  const { isReady, isPlaying, paused, duration } = usePlaybackTransportState();
  const { subscribe, getScoringBuffer, getVocalsBuffer } = usePlaybackTransportActions();
  const persistConfig = usePlaybackConfigPersist(config);
  const multiplayer = sessionPlayers.length > 0;
  const [micUserEnabled, setMicUserEnabled] = useState(config?.mic_active ?? true);
  const [micMonitorUserEnabled, setMicMonitorUserEnabled] = useState(
    config?.mic_monitoring ?? false,
  );
  const [selectedMicId, setSelectedMicId] = useState<string | null>(config?.preferred_mic ?? null);
  const micDevices = useMicDevices(undefined, combineMultiChannel(config, multiplayer));
  const settings = captureSettings({
    multiplayer,
    playbackActive: isReady && isPlaying && !paused,
    scoring,
    micUserEnabled,
    micMonitorUserEnabled,
  });
  const source = useMemo<PitchScoringSource>(
    () => ({
      isReady: isReady && scoring,
      duration,
      getReferenceBuffer: getScoringBuffer,
      getVocalsBuffer: rhythmScoring ? getVocalsBuffer : NO_VOCALS,
      subscribe,
    }),
    [duration, getScoringBuffer, getVocalsBuffer, isReady, rhythmScoring, scoring, subscribe],
  );
  const configs = playerConfigs(sessionPlayers, selectedMicId);
  const latencySec = latencyCompensation(config);
  const playerInput = (index: number): PlayerMicInput => ({
    player: playerAt(configs, index),
    ...settings,
    source,
    latencySec,
  });
  const slotOne = usePlayerMic(playerInput(0));
  const slotTwo = usePlayerMic(playerInput(1));
  const slotThree = usePlayerMic(playerInput(2));
  const slotFour = usePlayerMic(playerInput(3));
  const namedPlayers = useStable(
    [slotOne, slotTwo, slotThree, slotFour]
      .filter((player) => player.present)
      .map((player) => namePlayer(player, micDevices)),
    samePlayers,
  );
  const primary = namedPlayers[0];
  const drawnPlayers = useStable(pitchPlayers(namedPlayers), samePitchPlayers);
  const reactiveRef = useMicReactive([
    { captureId: slotOne.id, enabled: slotOne.micReady },
    { captureId: slotTwo.id, enabled: slotTwo.micReady },
    { captureId: slotThree.id, enabled: slotThree.micReady },
    { captureId: slotFour.id, enabled: slotFour.micReady },
  ]);

  const [notices] = useState(() => new MicNotices());
  useEffect(() => {
    for (const [index, player] of namedPlayers.entries()) {
      const error = notices.next(player);
      if (error !== null) {
        showMicError(error, multiplayer, index);
      }
    }
  }, [multiplayer, namedPlayers, notices]);

  const handleToggleMic = useCallback(() => {
    if (multiplayer) {
      return;
    }
    notices.forget();
    setMicUserEnabled((previous) => {
      const next = !previous;
      if (!next && micMonitorUserEnabled) {
        setMicMonitorUserEnabled(false);
        persistConfig({ mic_active: false, mic_monitoring: false });
      } else {
        persistConfig({ mic_active: next });
      }
      return next;
    });
  }, [micMonitorUserEnabled, multiplayer, notices, persistConfig]);

  const selectMic = useCallback(
    (deviceId: string) => {
      if (multiplayer || !micDevices.some((device) => device.deviceId === deviceId)) {
        return;
      }
      setSelectedMicId(deviceId);
      persistConfig({ preferred_mic: deviceId });
    },
    [micDevices, multiplayer, persistConfig],
  );

  const handleCycleMic = useCallback(() => {
    if (multiplayer || micDevices.length <= 1) {
      return;
    }
    const currentIndex = micDevices.findIndex((device) => device.deviceId === selectedMicId);
    const next = micDevices[(currentIndex + 1) % micDevices.length];
    selectMic(next.deviceId);
  }, [micDevices, multiplayer, selectMic, selectedMicId]);

  const handleToggleMicMonitor = useCallback(() => {
    setMicMonitorUserEnabled((previous) => {
      const next = !previous;
      persistConfig({ mic_monitoring: next });
      if (!multiplayer && next && !micUserEnabled) {
        setMicUserEnabled(true);
        persistConfig({ mic_active: true });
      }
      return next;
    });
  }, [micUserEnabled, multiplayer, persistConfig]);

  const stateValue = useMemo(
    () =>
      micState({
        multiplayer,
        players: namedPlayers,
        devices: micDevices,
        primary,
        micUserEnabled,
        micMonitorUserEnabled,
      }),
    [micDevices, micMonitorUserEnabled, micUserEnabled, multiplayer, namedPlayers, primary],
  );
  const pitchValue = useMemo<PlaybackMicPitchState>(
    () => ({
      multiplayer,
      micReady: primary.micReady,
      pitchSeries: primary.pitchSeries,
      players: drawnPlayers,
    }),
    [drawnPlayers, multiplayer, primary.micReady, primary.pitchSeries],
  );
  const actionsValue = useMemo<PlaybackMicActions>(
    () => ({ reactiveRef, handleToggleMic, handleCycleMic, handleToggleMicMonitor, selectMic }),
    [handleCycleMic, handleToggleMic, handleToggleMicMonitor, reactiveRef, selectMic],
  );

  return (
    <MicStateContext.Provider value={stateValue}>
      <PlaybackMicPitchContext.Provider value={pitchValue}>
        <MicActionsContext.Provider value={actionsValue}>{children}</MicActionsContext.Provider>
      </PlaybackMicPitchContext.Provider>
    </MicStateContext.Provider>
  );
}

export function usePlaybackMicState(): PlaybackMicState {
  const context = useContext(MicStateContext);
  if (!context) {
    throw new Error('usePlaybackMicState must be used within a PlaybackMicProvider');
  }
  return context;
}

export function usePlaybackMicActions(): PlaybackMicActions {
  const context = useContext(MicActionsContext);
  if (!context) {
    throw new Error('usePlaybackMicActions must be used within a PlaybackMicProvider');
  }
  return context;
}
