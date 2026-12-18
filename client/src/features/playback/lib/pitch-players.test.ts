/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ScoreBreakdown } from '@/features/playback/lib/pitch/rhythm';
import { PitchSeriesStore } from '@/features/playback/lib/pitch/series-store';

import { type PitchPlayer, pitchPlayers, samePitchPlayers } from './pitch-players';

type ScoredPlayer = PitchPlayer & { scores: ScoreBreakdown; liveScores: ScoreBreakdown | null };

const singer = (id: string, series: PitchSeriesStore, total: number): ScoredPlayer => ({
  id,
  color: 'rose',
  micReady: true,
  pitchSeries: series,
  scores: { total, pitch: total, rhythm: null },
  liveScores: { total, pitch: total, rhythm: null },
});

void test('a score update leaves the players the pitch canvases draw unchanged', () => {
  const first = new PitchSeriesStore();
  const second = new PitchSeriesStore();
  const before = pitchPlayers([singer('player-1', first, 120), singer('player-2', second, 80)]);
  const after = pitchPlayers([singer('player-1', first, 135), singer('player-2', second, 92)]);

  assert.ok(samePitchPlayers(before, after));
  assert.ok(!('scores' in before[0]), 'scores are not part of what the canvases get');
});

void test('a microphone getting ready, a new colour or another series is a change', () => {
  const series = new PitchSeriesStore();
  const base = pitchPlayers([singer('player-1', series, 0)]);

  assert.ok(
    !samePitchPlayers(base, pitchPlayers([{ ...singer('player-1', series, 0), micReady: false }])),
  );
  assert.ok(
    !samePitchPlayers(base, pitchPlayers([{ ...singer('player-1', series, 0), color: 'amber' }])),
  );
  assert.ok(!samePitchPlayers(base, pitchPlayers([singer('player-1', new PitchSeriesStore(), 0)])));
  assert.ok(!samePitchPlayers(base, pitchPlayers([singer('player-2', series, 0)])));
  assert.ok(!samePitchPlayers(base, []));
});
