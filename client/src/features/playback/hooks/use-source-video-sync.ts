import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';

import type { TimeSubscriber } from '@/features/playback/hooks/use-audio-player';
import { useLatestRef } from '@/shared/hooks/use-latest-ref';

const DRIFT_LARGE_SEC = 0.75;
const DRIFT_CORRECT_SEC = 0.5;
const DRIFT_THROTTLE_MS = 500;

const PLAYBACK_RATE_MIN = 0.25;
const PLAYBACK_RATE_MAX = 4;

/** A video (re)starting further than this from the audio snaps to it first. */
const START_TOLERANCE_SEC = 0.04;

const INITIAL_SEEK_SKIP_THRESHOLD_SEC = 0.1;
const INITIAL_SEEK_TOLERANCE_SEC = 0.12;
const INITIAL_SEEK_END_PADDING_SEC = 0.05;
const INITIAL_SEEK_WATCHDOG_INTERVAL_MS = 120;

type UseSourceVideoSyncOptions = {
  videoRef: RefObject<HTMLVideoElement | null>;
  src: string | null;
  isPlaying: boolean;
  tempoRatio: number;
  subscribe: (fn: TimeSubscriber) => () => void;
  getCurrentTime: () => number;
};

function safePlay(video: HTMLVideoElement): void {
  void video.play().catch(() => {});
}

function normalizeRatio(ratio: number): number {
  if (!Number.isFinite(ratio) || ratio <= 0) {
    return 1;
  }

  return ratio;
}

function enforceSilent(video: HTMLVideoElement): void {
  // Some browsers ignore one or two of these in isolation; setting all three
  // is the only reliable way to keep the source video silent.
  video.defaultMuted = true;
  video.muted = true;
  video.volume = 0;
}

function applyPlaybackRate(video: HTMLVideoElement, ratio: number): void {
  video.playbackRate = Math.min(PLAYBACK_RATE_MAX, Math.max(PLAYBACK_RATE_MIN, ratio));
}

type SyncedVideo = Pick<HTMLVideoElement, 'currentTime' | 'duration'>;

/** Snaps the video to `target` when it drifted too far. Exported for tests. */
export function correctDrift(
  video: SyncedVideo,
  target: number,
  lastSyncRef: { current: number },
  mode: 'throttled' | 'aggressive',
): void {
  // Past the video's own end (a video a little shorter than the audio) there is
  // nothing to show: keep the last frame instead of seeking to the end twice a second.
  const clamped = clampSeekTarget(target, video);
  const drift = Math.abs(video.currentTime - clamped);
  if (drift <= DRIFT_CORRECT_SEC) {
    return;
  }

  const now = performance.now();
  const shouldSnap =
    mode === 'aggressive' ||
    drift > DRIFT_LARGE_SEC ||
    now - lastSyncRef.current > DRIFT_THROTTLE_MS;

  if (shouldSnap) {
    video.currentTime = clamped;
    lastSyncRef.current = now;
  }
}

/**
 * What the video should do on a clock tick. The audio clock holds still after
 * a start, resume or seek until the new audio is heard (the output delay), so
 * the video starts only once the clock moves; starting it with the play state
 * instead would run it ahead of the lyrics and the speakers by that delay.
 * Exported for tests.
 */
export function videoTransportAction(
  shouldPlay: boolean,
  clockAdvancing: boolean,
  video: Pick<HTMLVideoElement, 'paused' | 'ended'>,
): 'play' | 'pause' | 'none' {
  if (!shouldPlay || video.ended) {
    return 'none';
  }
  if (video.paused) {
    return clockAdvancing ? 'play' : 'none';
  }
  return clockAdvancing ? 'none' : 'pause';
}

/** Lines the video up with the audio before it starts moving. Exported for tests. */
export function alignForStart(video: SyncedVideo, target: number): void {
  const clamped = clampSeekTarget(target, video);
  if (Math.abs(video.currentTime - clamped) > START_TOLERANCE_SEC) {
    video.currentTime = clamped;
  }
}

function clampSeekTarget(target: number, video: SyncedVideo): number {
  if (Number.isFinite(video.duration) && video.duration > 0) {
    return Math.min(target, Math.max(0, video.duration - INITIAL_SEEK_END_PADDING_SEC));
  }

  return target;
}

/**
 * Drives the initial seek for the source video. Some WebKit builds miss the
 * `seeked` event when sources swap rapidly; this watchdog re-issues the seek
 * until the frame position falls within tolerance, then calls `onReady` once.
 */
function runInitialSeek(
  video: HTMLVideoElement,
  computeTarget: () => number,
  onReady: () => void,
): () => void {
  let finalized = false;
  let cleanup: (() => void) | undefined;

  const finalize = () => {
    if (finalized) {
      return;
    }
    finalized = true;
    onReady();
  };

  const start = () => {
    const target = computeTarget();

    if (target <= INITIAL_SEEK_SKIP_THRESHOLD_SEC) {
      finalize();
      return;
    }

    const seekTarget = clampSeekTarget(target, video);
    const isAligned = () => Math.abs(video.currentTime - seekTarget) <= INITIAL_SEEK_TOLERANCE_SEC;
    const tryFinalize = () => {
      if (isAligned()) {
        finalize();
      }
    };

    const watchdog = window.setInterval(() => {
      if (finalized) {
        return;
      }

      if (isAligned()) {
        finalize();
        return;
      }

      if (!video.seeking && video.readyState >= 1) {
        video.currentTime = seekTarget;
      }
    }, INITIAL_SEEK_WATCHDOG_INTERVAL_MS);

    video.addEventListener('seeked', tryFinalize);
    video.addEventListener('canplay', tryFinalize);
    video.currentTime = seekTarget;

    cleanup = () => {
      window.clearInterval(watchdog);
      video.removeEventListener('seeked', tryFinalize);
      video.removeEventListener('canplay', tryFinalize);
    };
  };

  if (video.readyState >= 1) {
    start();
  } else {
    const onMeta = () => start();
    video.addEventListener('loadedmetadata', onMeta, { once: true });
    cleanup = () => video.removeEventListener('loadedmetadata', onMeta);
  }

  return () => {
    finalized = true;
    cleanup?.();
  };
}

export function useSourceVideoSync({
  videoRef,
  src,
  isPlaying,
  tempoRatio,
  subscribe,
  getCurrentTime,
}: UseSourceVideoSyncOptions): { ready: boolean } {
  const [ready, setReady] = useState(false);
  const readyRef = useRef(false);
  const lastSyncRef = useRef(0);
  /** Audible time of the previous tick, to tell a moving clock from a held one. */
  const lastTickTimeRef = useRef(Number.NaN);

  const tempoRatioRef = useLatestRef(tempoRatio);
  const isPlayingRef = useLatestRef(isPlaying);

  const currentRatio = useCallback(() => normalizeRatio(tempoRatioRef.current), [tempoRatioRef]);
  const toSourceTime = useCallback(
    (audioTime: number) => Math.max(0, audioTime * currentRatio()),
    [currentRatio],
  );

  useEffect(() => {
    const video = videoRef.current;
    if (!video || typeof src !== 'string' || src === '') {
      return undefined;
    }

    readyRef.current = false;
    setReady(false);
    enforceSilent(video);
    applyPlaybackRate(video, currentRatio());

    return runInitialSeek(
      video,
      () => toSourceTime(getCurrentTime()),
      () => {
        readyRef.current = true;
        setReady(true);
        applyPlaybackRate(video, currentRatio());
        // The clock tick starts the video once the audio is moving.
      },
    );
  }, [currentRatio, getCurrentTime, src, toSourceTime, videoRef]);

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !readyRef.current) {
      return;
    }

    enforceSilent(video);
    applyPlaybackRate(video, currentRatio());

    // Starting is left to the clock tick, which waits until the audio is heard.
    if (!isPlaying) {
      video.pause();
    }
  }, [currentRatio, isPlaying, videoRef]);

  useEffect(() => {
    const video = videoRef.current;
    if (!video) {
      return;
    }

    applyPlaybackRate(video, currentRatio());
    if (!readyRef.current) {
      return;
    }

    correctDrift(video, toSourceTime(getCurrentTime()), lastSyncRef, 'aggressive');
  }, [currentRatio, getCurrentTime, toSourceTime, videoRef]);

  useEffect(() => {
    return subscribe((time) => {
      const previous = lastTickTimeRef.current;
      lastTickTimeRef.current = time;
      const video = videoRef.current;
      if (!video || !readyRef.current) {
        return;
      }

      const target = toSourceTime(time);
      // A video that ended before the audio stays paused after a seek back.
      const action = videoTransportAction(isPlayingRef.current, time > previous, video);
      if (action === 'play') {
        alignForStart(video, target);
        safePlay(video);
        return;
      }
      if (action === 'pause') {
        video.pause();
        return;
      }

      correctDrift(video, target, lastSyncRef, 'throttled');
    });
  }, [isPlayingRef, subscribe, toSourceTime, videoRef]);

  return { ready };
}
