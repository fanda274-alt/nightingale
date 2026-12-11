import { useEffect, useRef, useState, type RefObject } from 'react';

import type { TimeSubscriber } from '@/features/playback/hooks/use-audio-player';
import {
  DEFAULT_MIC_LATENCY_COMPENSATION_SEC,
  MAX_MIC_LATENCY_COMPENSATION_SEC,
  MIN_MIC_LATENCY_COMPENSATION_SEC,
  PITCH_WINDOW_SAMPLES,
} from '@/features/playback/lib/pitch/constants';
import { createPitchDetector, detectPitchFromSamples } from '@/features/playback/lib/pitch/detect';
import {
  combineScores,
  EMPTY_SCORES,
  referencePhrases,
  RhythmScoring,
  sameScores,
  type ScoreBreakdown,
} from '@/features/playback/lib/pitch/rhythm';
import {
  PitchSeriesStore,
  type PitchSeriesSource,
} from '@/features/playback/lib/pitch/series-store';
import type { ReferencePitchTrack } from '@/features/playback/lib/pitch/state';
import {
  analyzeReferencePitches,
  PitchScoring,
  PitchStateBuffer,
  pitchSimilarity,
  sampleVocalsWindow,
} from '@/features/playback/lib/pitch/state';
import { useLatestRef } from '@/shared/hooks/use-latest-ref';

export type PitchScoringSource = {
  isReady: boolean;
  duration: number;
  getReferenceBuffer: () => AudioBuffer | null;
  getVocalsBuffer: () => AudioBuffer | null;
  subscribe: (fn: TimeSubscriber) => () => void;
};

function currentScores(pitch: PitchScoring, rhythm: RhythmScoring | null): ScoreBreakdown {
  return combineScores(pitch.score(), rhythm?.score() ?? null);
}

/**
 * Scores the singer against the reference on every audio tick. The pitch
 * series is published to a store (`series`) instead of React state so only the
 * pitch canvases redraw; `scores` stays state and only changes with the score.
 */
export function usePitchScoring(
  { isReady, duration, getReferenceBuffer, getVocalsBuffer, subscribe }: PitchScoringSource,
  micPitchRef: RefObject<number | null>,
  latencyCompensationSec = DEFAULT_MIC_LATENCY_COMPENSATION_SEC,
): { series: PitchSeriesSource; scores: ScoreBreakdown } {
  const refDetector = useRef(createPitchDetector());
  const scratchRef = useRef(new Float32Array(PITCH_WINDOW_SAMPLES));
  const bufferRef = useRef(new PitchStateBuffer());
  const scoringRef = useRef(new PitchScoring(1));
  const rhythmRef = useRef<RhythmScoring | null>(null);
  const referenceTrackRef = useRef<ReferencePitchTrack | null>(null);
  const latencyRef = useLatestRef(
    Math.min(
      MAX_MIC_LATENCY_COMPENSATION_SEC,
      Math.max(MIN_MIC_LATENCY_COMPENSATION_SEC, latencyCompensationSec),
    ),
  );
  const [series] = useState(() => new PitchSeriesStore());
  const [scores, setScores] = useState<ScoreBreakdown>(EMPTY_SCORES);

  useEffect(() => {
    if (!isReady || duration <= 0) {
      return;
    }
    bufferRef.current.reset();

    const reference = getReferenceBuffer();
    const track = reference ? analyzeReferencePitches(reference) : null;
    bufferRef.current.setOctaveAnchor(track?.octaveAnchorSemitone ?? null);
    referenceTrackRef.current = track;
    scoringRef.current = new PitchScoring(track?.singableTime ?? duration);
    rhythmRef.current =
      track && getVocalsBuffer()
        ? new RhythmScoring(referencePhrases(track.pitches, track.intervalSec))
        : null;

    const buffer = bufferRef.current;
    series.publish(() => buffer.snapshot());
    // All-zero scores of the fresh scorers, as the first tick reports them.
    setScores(currentScores(scoringRef.current, rhythmRef.current));
  }, [isReady, duration, getReferenceBuffer, getVocalsBuffer, series]);

  useEffect(() => {
    if (!isReady) {
      return undefined;
    }

    // Scoring runs on the render clock: the mic latency calibration measures
    // from the scheduled beep, so it already covers the output delay.
    let lastRenderTime = Number.NaN;
    const run = (_audibleTime: number, t: number) => {
      // After a pause the tick keeps reporting while the last audio plays out,
      // with the render clock already stopped: nothing new to score.
      if (t === lastRenderTime) {
        return;
      }
      lastRenderTime = t;
      const reference = getReferenceBuffer();
      const track = referenceTrackRef.current;
      const mp = micPitchRef.current;
      const referenceTime = Math.max(0, t - latencyRef.current);
      const refHz =
        reference && sampleVocalsWindow(reference, t, scratchRef.current, latencyRef.current)
          ? detectPitchFromSamples(refDetector.current, scratchRef.current, reference.sampleRate)
          : null;
      const sim = refHz !== null && mp !== null ? pitchSimilarity(refHz, mp) : 0;

      bufferRef.current.tryPush(refHz, mp, sim, t);
      scoringRef.current.accumulate(t, refHz, mp, sim);
      rhythmRef.current?.accumulate(referenceTime, mp !== null);

      const buffer = bufferRef.current;
      series.publish(() => {
        const snapshot = buffer.snapshot();
        snapshot.referenceTrack = track;
        snapshot.referenceTime = referenceTime;
        snapshot.currentTime = t;
        return snapshot;
      });
      const next = currentScores(scoringRef.current, rhythmRef.current);
      setScores((previous) => (sameScores(previous, next) ? previous : next));
    };

    return subscribe(run);
  }, [getReferenceBuffer, isReady, latencyRef, micPitchRef, series, subscribe]);

  return { series, scores };
}
