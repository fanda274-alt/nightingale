import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';

import type { TimeSubscriber } from '@/features/playback/hooks/use-audio-player';
import { clampToVideo, VideoSyncPolicy } from '@/features/playback/lib/video-sync-policy';
import { useLatestRef } from '@/shared/hooks/use-latest-ref';

/** A tempo change moves the target by more than this: snap at once. */
const TEMPO_SNAP_SEC = 0.5;

const PLAYBACK_RATE_MIN = 0.25;
const PLAYBACK_RATE_MAX = 4;

const INITIAL_SEEK_SKIP_THRESHOLD_SEC = 0.1;
const INITIAL_SEEK_TOLERANCE_SEC = 0.12;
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
  const rate = Math.min(PLAYBACK_RATE_MAX, Math.max(PLAYBACK_RATE_MIN, ratio));
  // Rewriting an unchanged rate every tick is not free in every engine.
  if (Math.abs(video.playbackRate - rate) > 1e-6) {
    video.playbackRate = rate;
  }
}

/** Snaps the video to `target` when it is further off than `tolerance`. Exported for tests. */
export function snapToTarget(
  video: Pick<HTMLVideoElement, 'currentTime' | 'duration'>,
  target: number,
  tolerance: number,
): boolean {
  const clamped = clampToVideo(target, video.duration);
  if (Math.abs(video.currentTime - clamped) <= tolerance) {
    return false;
  }
  video.currentTime = clamped;
  return true;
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

    const seekTarget = clampToVideo(target, video.duration);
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
  /** When to pause, nudge or seek the video; see video-sync-policy.ts. */
  const [policy] = useState(() => new VideoSyncPolicy());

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
        policy.noteSeek(performance.now());
        setReady(true);
        applyPlaybackRate(video, currentRatio());
        // The clock tick starts the video once the audio is moving.
      },
    );
  }, [currentRatio, getCurrentTime, policy, src, toSourceTime, videoRef]);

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

    if (snapToTarget(video, toSourceTime(getCurrentTime()), TEMPO_SNAP_SEC)) {
      policy.noteSeek(performance.now());
    }
  }, [currentRatio, getCurrentTime, policy, toSourceTime, videoRef]);

  useEffect(() => {
    return subscribe((time, _renderTime, phase) => {
      const video = videoRef.current;
      if (!video || !readyRef.current) {
        return;
      }

      const decision = policy.decide(
        {
          nowMs: performance.now(),
          shouldPlay: isPlayingRef.current,
          phase,
          clockTime: time,
          target: toSourceTime(time),
        },
        video,
      );
      if (decision.seekTo !== null) {
        video.currentTime = decision.seekTo;
      }
      if (isPlayingRef.current) {
        applyPlaybackRate(video, currentRatio() * decision.rateFactor);
      }
      if (decision.transport === 'play') {
        safePlay(video);
      } else if (decision.transport === 'pause') {
        video.pause();
      }
    });
  }, [currentRatio, isPlayingRef, policy, subscribe, toSourceTime, videoRef]);

  return { ready };
}
