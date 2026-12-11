/**
 * Web Audio–based playback for instrumental + guide vocals, with a shared
 * rAF tick that notifies subscribers for visuals (background sync, lyrics, HUD).
 * The returned API object is referentially stable across renders when its fields are unchanged.
 *
 * Graph: instrumental buffer → master gain → destination; vocals buffer → guide gain → master gain.
 * Playback position is derived from AudioContext.currentTime by an AudioClock (start offset and
 * context time at start) because BufferSourceNode is one-shot: pause/seek recreate sources rather
 * than mutating time.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import type { PlaybackAdapter } from '@/bridge/playback';
import { playbackAdapter } from '@/bridge/playback';
import {
  AudioClock,
  OUTPUT_DELAY_REFRESH_MS,
  type ClockPhase,
  outputDelaySec,
} from '@/features/playback/lib/audio-clock';
import { mixToMono } from '@/features/playback/lib/mono-mix';
import { t } from '@/i18n';

/**
 * `time` is the audible song position (render position minus the device's
 * output delay) for lyrics, video and HUD. `renderTime` is the raw render
 * position, for mic scoring whose latency calibration already includes the
 * output delay. `phase` is what the clock is doing (see `ClockPhase`): only it
 * tells a real hold (start, seek, pause) from a position that merely did not
 * move between two late or coarse frames.
 */
export type TimeSubscriber = (time: number, renderTime: number, phase: ClockPhase) => void;

type InitialVolumes = {
  guide: number;
  master: number;
};

export type AudioPlayer = {
  getCurrentTime: () => number;
  subscribe: (fn: TimeSubscriber) => () => void;
  duration: number;
  isReady: boolean;
  isPlaying: boolean;
  isFinished: boolean;
  error: string | null;
  guideVolume: number;
  masterVolume: number;
  /** False for LRC-provided songs without stems: the original mix plays and
   * there is no separate guide vocal track to control. */
  guideAvailable: boolean;
  play: () => void;
  pause: () => void;
  resume: () => void;
  seek: (time: number) => void;
  setGuideVolume: (v: number) => void;
  setMasterVolume: (v: number) => void;
  cleanup: () => void;
  getVocalsBuffer: () => AudioBuffer | null;
  getScoringBuffer: () => AudioBuffer | null;
  getAudioContext: () => AudioContext | null;
};

/**
 * The guide vocal is a reference voice under the instrumental, so one channel
 * is enough. A decoded 4-minute stereo stem at 48 kHz holds ~92 MB of float32
 * for the whole song; mono halves that. Pitch scoring reads the same buffer and
 * gets the average of both channels instead of the left one.
 */
function guideVocalBuffer(ctx: BaseAudioContext, stem: AudioBuffer): AudioBuffer {
  if (stem.numberOfChannels <= 1) {
    return stem;
  }
  const mono = ctx.createBuffer(1, stem.length, stem.sampleRate);
  const channels = Array.from({ length: stem.numberOfChannels }, (_, channel) =>
    stem.getChannelData(channel),
  );
  mixToMono(channels, mono.getChannelData(0));
  return mono;
}

export function useAudioPlayer(
  fileHash: string,
  initialVolumes: InitialVolumes,
  enabled: boolean,
  adapter: PlaybackAdapter = playbackAdapter,
): AudioPlayer {
  const { guide: initialGuideVolume, master: initialMasterVolume } = initialVolumes;
  const ctxRef = useRef<AudioContext | null>(null);
  const instrumentalBufRef = useRef<AudioBuffer | null>(null);
  const vocalsBufRef = useRef<AudioBuffer | null>(null);
  const instrumentalSrcRef = useRef<AudioBufferSourceNode | null>(null);
  const vocalsSrcRef = useRef<AudioBufferSourceNode | null>(null);
  const vocalsGainRef = useRef<GainNode | null>(null);
  const masterGainRef = useRef<GainNode | null>(null);
  const rafRef = useRef<number>(0);
  const subscribersRef = useRef<Set<TimeSubscriber>>(new Set());
  /** Render and audible position across start, pause, resume, seek and song end. */
  const [clock] = useState(() => new AudioClock());
  const playingRef = useRef(false);
  /** Seconds between rendering and hearing a sample, as the context reports it. */
  const outputDelayRef = useRef(0);
  /** Set on cleanup so async decode/start and onended ignore stale work after unmount. */
  const cancelledRef = useRef(false);

  const [duration, setDuration] = useState(0);
  const [isReady, setIsReady] = useState(false);
  const [isPlaying, setIsPlaying] = useState(false);
  const [isFinished, setIsFinished] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [guideVolume, setGuideVolumeState] = useState(initialGuideVolume);
  const [masterVolume, setMasterVolumeState] = useState(initialMasterVolume);
  const [guideAvailable, setGuideAvailable] = useState(true);

  const getVocalsBuffer = useCallback(() => vocalsBufRef.current, []);

  const getScoringBuffer = useCallback(
    () => vocalsBufRef.current ?? instrumentalBufRef.current,
    [],
  );

  const getAudioContext = useCallback(() => ctxRef.current, []);

  const getCurrentTime = useCallback(() => {
    const ctx = ctxRef.current;
    if (!ctx) {
      return clock.startOffset();
    }

    return clock.audibleTime(ctx.currentTime, outputDelayRef.current);
  }, [clock]);

  const subscribe = useCallback((fn: TimeSubscriber) => {
    subscribersRef.current.add(fn);

    return () => {
      subscribersRef.current.delete(fn);
    };
  }, []);

  const notifySubscribers = useCallback(() => {
    const ctx = ctxRef.current;
    const time = clock.startOffset();
    const phase = ctx ? clock.phase(ctx.currentTime, outputDelayRef.current) : 'stopped';
    for (const fn of subscribersRef.current) {
      fn(time, time, phase);
    }
  }, [clock]);

  const stopSources = useCallback(() => {
    playingRef.current = false;
    const ctx = ctxRef.current;
    if (ctx) {
      // Samples already sent to the device still play out; the clock follows them.
      clock.stop(ctx.currentTime);
    }

    try {
      instrumentalSrcRef.current?.stop();
    } catch {
      /* BufferSourceNode throws if stopped twice */
    }
    try {
      vocalsSrcRef.current?.stop();
    } catch {
      /* BufferSourceNode throws if stopped twice */
    }

    instrumentalSrcRef.current = null;
    vocalsSrcRef.current = null;
  }, [clock]);

  const startSources = useCallback(
    (offset: number) => {
      const ctx = ctxRef.current;
      const instBuf = instrumentalBufRef.current;
      const vocBuf = vocalsBufRef.current;
      const gainNode = vocalsGainRef.current;
      const masterGainNode = masterGainRef.current;

      if (!ctx || !instBuf || !masterGainNode) {
        return;
      }

      stopSources();

      const clamped = Math.max(0, Math.min(offset, instBuf.duration));

      const instSrc = ctx.createBufferSource();
      instSrc.buffer = instBuf;
      instSrc.connect(masterGainNode);

      instSrc.addEventListener(
        'ended',
        () => {
          if (
            !cancelledRef.current &&
            playingRef.current &&
            instrumentalSrcRef.current === instSrc
          ) {
            playingRef.current = false;
            clock.finish(instBuf.duration);

            setIsFinished(true);
            setIsPlaying(false);
          }
        },
        { once: true },
      );

      clock.start(ctx.currentTime, clamped);

      instSrc.start(0, clamped);
      instrumentalSrcRef.current = instSrc;

      // No vocals stem (LRC-provided, no separation): play the original mix
      // through the instrumental node only.
      if (vocBuf && gainNode) {
        const vocSrc = ctx.createBufferSource();
        vocSrc.buffer = vocBuf;
        vocSrc.connect(gainNode);
        vocSrc.start(0, clamped);
        vocalsSrcRef.current = vocSrc;
      }

      playingRef.current = true;
    },
    [clock, stopSources],
  );

  useEffect(() => {
    if (!enabled) {
      return undefined;
    }

    let cancelled = false;

    cancelledRef.current = false;
    playingRef.current = false;

    clock.reset(0);
    outputDelayRef.current = 0;

    const ctx = new AudioContext();
    ctxRef.current = ctx;

    const masterGainNode = ctx.createGain();
    masterGainNode.gain.value = Math.max(0, Math.min(1, initialMasterVolume));
    masterGainNode.connect(ctx.destination);
    masterGainRef.current = masterGainNode;

    const gainNode = ctx.createGain();
    gainNode.gain.value = Math.max(0, Math.min(1, initialGuideVolume));
    gainNode.connect(masterGainNode);
    vocalsGainRef.current = gainNode;

    const isCancelled = () => cancelled || cancelledRef.current;

    adapter
      .getAudioPaths(fileHash)
      .then(async (paths) => {
        if (isCancelled()) {
          return undefined;
        }

        const vocalsUrl = paths.vocals;
        setGuideAvailable(vocalsUrl !== null);

        const [instData, vocData] = await Promise.all([
          fetch(paths.instrumental).then((r) => {
            if (!r.ok) {
              throw new Error(t('playback.audio.instrumentalFetchError', { status: r.status }));
            }

            return r.arrayBuffer();
          }),

          vocalsUrl === null
            ? Promise.resolve(null)
            : fetch(vocalsUrl).then((r) => {
                if (!r.ok) {
                  throw new Error(t('playback.audio.vocalsFetchError', { status: r.status }));
                }

                return r.arrayBuffer();
              }),
        ]);

        if (isCancelled()) {
          return undefined;
        }

        if (ctx.state === 'suspended') {
          await ctx.resume();
        }

        const [instBuf, vocBuf] = await Promise.all([
          ctx.decodeAudioData(instData),
          vocData === null ? Promise.resolve(null) : ctx.decodeAudioData(vocData),
        ]);

        if (isCancelled()) {
          return undefined;
        }

        instrumentalBufRef.current = instBuf;
        vocalsBufRef.current = vocBuf === null ? null : guideVocalBuffer(ctx, vocBuf);

        setDuration(instBuf.duration);
        setIsReady(true);
        return undefined;
      })
      .catch((e: unknown) => {
        if (!isCancelled()) {
          setError(
            t('playback.audio.loadError', {
              error: e instanceof Error ? e.message : String(e),
            }),
          );
        }
      });

    let lastNotify = 0;
    let lastDelayRead = Number.NEGATIVE_INFINITY;
    const NOTIFY_INTERVAL = 33;

    const tick = () => {
      if (isCancelled()) {
        return;
      }

      const tickCtx = ctxRef.current;
      // Keep ticking after a pause or the song end until the samples already
      // sent to the device have played out, so lyrics stop where the audio does.
      if (tickCtx && (clock.isRunning() || clock.isDraining())) {
        const now = performance.now();
        if (now - lastDelayRead >= OUTPUT_DELAY_REFRESH_MS) {
          // Re-read now and then: the device (and its latency) can change mid-song.
          lastDelayRead = now;
          outputDelayRef.current = outputDelaySec(tickCtx);
        }
        const renderTime = clock.renderTime(tickCtx.currentTime);
        const currentTime = clock.audibleTime(tickCtx.currentTime, outputDelayRef.current);
        const phase = clock.phase(tickCtx.currentTime, outputDelayRef.current);
        // Always deliver the last drained position, whatever the throttle says.
        const drained = !clock.isRunning() && !clock.isDraining();

        if (drained || now - lastNotify >= NOTIFY_INTERVAL) {
          lastNotify = now;
          for (const fn of subscribersRef.current) {
            fn(currentTime, renderTime, phase);
          }
        }
      }

      rafRef.current = requestAnimationFrame(tick);
    };

    rafRef.current = requestAnimationFrame(tick);

    return () => {
      cancelled = true;
      cancelAnimationFrame(rafRef.current);
      stopSources();
      instrumentalBufRef.current = null;
      vocalsBufRef.current = null;
      vocalsGainRef.current = null;
      masterGainRef.current = null;
      // `cleanup()` (exit) already closed it, and closing a closed context
      // rejects (an unhandled InvalidStateError on every exit).
      if (ctxRef.current === ctx) {
        void ctx.close();
      }
      ctxRef.current = null;
    };
  }, [adapter, clock, enabled, fileHash, initialGuideVolume, initialMasterVolume, stopSources]);

  const play = useCallback(() => {
    if (playingRef.current) {
      return;
    }
    startSources(clock.startOffset());
    setIsPlaying(playingRef.current);
  }, [clock, startSources]);

  // The clock keeps the render position where the sources stopped and lets the
  // audible position drain up to it; resume restarts from that same position.
  const pause = useCallback(() => {
    stopSources();
    setIsPlaying(false);
  }, [stopSources]);

  const resume = useCallback(() => {
    startSources(clock.startOffset());
    setIsPlaying(true);
  }, [clock, startSources]);

  const seek = useCallback(
    (time: number) => {
      const wasPlaying = playingRef.current;

      stopSources();
      clock.seek(time);

      if (wasPlaying) {
        startSources(time);
        setIsPlaying(true);
      }

      // The clock's own start offset: a seek past the end is clamped to it.
      notifySubscribers();
      setIsFinished(false);
    },
    [clock, stopSources, startSources, notifySubscribers],
  );

  const setGuideVolume = useCallback((v: number) => {
    const clamped = Math.max(0, Math.min(1, v));

    setGuideVolumeState(clamped);

    if (vocalsGainRef.current) {
      vocalsGainRef.current.gain.value = clamped;
    }
  }, []);

  const setMasterVolume = useCallback((v: number) => {
    const clamped = Math.max(0, Math.min(1, v));

    setMasterVolumeState(clamped);

    if (masterGainRef.current) {
      masterGainRef.current.gain.value = clamped;
    }
  }, []);

  const cleanup = useCallback(() => {
    cancelledRef.current = true;

    cancelAnimationFrame(rafRef.current);

    stopSources();
    // Leaving the song: drop the decoded stems now rather than at unmount.
    instrumentalBufRef.current = null;
    vocalsBufRef.current = null;

    void ctxRef.current?.close();
    ctxRef.current = null;
  }, [stopSources]);

  return useMemo(
    () => ({
      getCurrentTime,
      subscribe,
      duration,
      isReady,
      isPlaying,
      isFinished,
      error,
      guideVolume,
      masterVolume,
      guideAvailable,
      play,
      pause,
      resume,
      seek,
      setGuideVolume,
      setMasterVolume,
      cleanup,
      getVocalsBuffer,
      getScoringBuffer,
      getAudioContext,
    }),
    [
      getCurrentTime,
      subscribe,
      duration,
      isReady,
      isPlaying,
      isFinished,
      error,
      guideVolume,
      masterVolume,
      guideAvailable,
      play,
      pause,
      resume,
      seek,
      setGuideVolume,
      setMasterVolume,
      cleanup,
      getVocalsBuffer,
      getScoringBuffer,
      getAudioContext,
    ],
  );
}
