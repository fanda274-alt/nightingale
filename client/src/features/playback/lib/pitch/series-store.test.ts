/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { EMPTY_PITCH_SERIES, PitchSeriesStore } from './series-store';
import type { PitchSeries } from './state';

const seriesAt = (time: number): PitchSeries => ({
  ...EMPTY_PITCH_SERIES,
  times: [time],
  referenceTime: time,
  currentTime: time,
});

void test('pitch series store starts empty', () => {
  const store = new PitchSeriesStore();
  assert.equal(store.getSnapshot(), EMPTY_PITCH_SERIES);
});

void test('pitch series store builds lazily and only once per publish', () => {
  const store = new PitchSeriesStore();
  let builds = 0;
  store.publish(() => {
    builds += 1;
    return seriesAt(1);
  });
  store.publish(() => {
    builds += 1;
    return seriesAt(2);
  });
  assert.equal(builds, 0);

  const first = store.getSnapshot();
  assert.equal(first.currentTime, 2);
  assert.equal(store.getSnapshot(), first);
  assert.equal(builds, 1);
});

void test('pitch series store notifies subscribers until they leave', () => {
  const store = new PitchSeriesStore();
  const seen: number[] = [];
  const unsubscribe = store.subscribe(() => seen.push(store.getSnapshot().currentTime));

  store.publish(() => seriesAt(1));
  unsubscribe();
  store.publish(() => seriesAt(2));

  assert.deepEqual(seen, [1]);
  assert.equal(store.getSnapshot().currentTime, 2);
});
