import { useEffect, useRef, useState } from 'react';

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
import type { PitchSeries, ReferencePitchTrack } from '@/features/playback/lib/pitch/state';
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

export function usePitchScoring(
  { isReady, duration, getReferenceBuffer, getVocalsBuffer, subscribe }: PitchScoringSource,
  micPitch: number | null,
  latencyCompensationSec = DEFAULT_MIC_LATENCY_COMPENSATION_SEC,
) {
  const refDetector = useRef(createPitchDetector());
  const scratchRef = useRef(new Float32Array(PITCH_WINDOW_SAMPLES));
  const bufferRef = useRef(new PitchStateBuffer());
  const scoringRef = useRef(new PitchScoring(1));
  const rhythmRef = useRef<RhythmScoring | null>(null);
  const referenceTrackRef = useRef<ReferencePitchTrack | null>(null);
  const micPitchRef = useLatestRef(micPitch);
  const latencyRef = useLatestRef(
    Math.min(
      MAX_MIC_LATENCY_COMPENSATION_SEC,
      Math.max(MIN_MIC_LATENCY_COMPENSATION_SEC, latencyCompensationSec),
    ),
  );
  const [series, setSeries] = useState<PitchSeries>({
    refPitches: [],
    userPitches: [],
    displaySemitones: [],
    similarities: [],
    times: [],
    referenceTrack: null,
    referenceTime: 0,
    currentTime: 0,
  });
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

    setSeries(bufferRef.current.snapshot());
    setScores(EMPTY_SCORES);
  }, [isReady, duration, getReferenceBuffer, getVocalsBuffer]);

  useEffect(() => {
    if (!isReady) {
      return undefined;
    }

    const run = (t: number) => {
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

      const snapshot = bufferRef.current.snapshot();
      snapshot.referenceTrack = track;
      snapshot.referenceTime = referenceTime;
      snapshot.currentTime = t;
      setSeries(snapshot);
      const next = combineScores(scoringRef.current.score(), rhythmRef.current?.score() ?? null);
      setScores((previous) => (sameScores(previous, next) ? previous : next));
    };

    return subscribe(run);
  }, [getReferenceBuffer, isReady, latencyRef, micPitchRef, subscribe]);

  return { series, scores };
}
