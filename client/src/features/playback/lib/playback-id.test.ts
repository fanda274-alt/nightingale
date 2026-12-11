/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { withPlaybackId } from './playback-id';

type Launch = { fileHash: string; playbackId?: string };

const launch = (playbackId?: string): Launch => ({ fileHash: 'a', playbackId });

void test('every launch of the same song gets its own playback id', () => {
  const first = withPlaybackId(launch()).playbackId;
  const second = withPlaybackId(launch()).playbackId;
  assert.equal(typeof first, 'string');
  assert.equal(typeof second, 'string');
  assert.notEqual(first, second);
});

void test('a queued entry keeps its own playback id', () => {
  assert.equal(withPlaybackId(launch('entry-1')).playbackId, 'entry-1');
});
