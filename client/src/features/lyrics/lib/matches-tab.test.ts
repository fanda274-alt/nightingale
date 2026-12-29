/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { LrclibCandidate } from '@/types/LrclibCandidate';

import { lookupError, matchesTab } from './matches-tab';

const candidate: LrclibCandidate = {
  track_name: '좋은 날',
  artist_name: '아이유',
  album_name: '',
  duration_secs: 230,
  lines: ['어쩜 이렇게 하늘은'],
  synced_lyrics: null,
  source: 'LRCLIB',
};

void test('the online lyrics tab shows while searching and when there are matches', () => {
  assert.equal(matchesTab([], false, true, false).showMatchesTab, true);
  assert.equal(matchesTab([candidate], false, false, false).showMatchesTab, true);
  assert.equal(matchesTab([], false, false, false).showMatchesTab, false);
  // A song analyzed with lyrics already uses its one match.
  assert.equal(matchesTab([candidate], true, false, false).showMatchesTab, false);
});

void test('a failed lookup keeps the tab so its error can be read', () => {
  // Offline, the search fails with no results: hiding the tab hid the
  // "check the internet connection" message with it.
  assert.equal(matchesTab([], false, false, true).showMatchesTab, true);
  assert.equal(matchesTab([], true, false, true).showMatchesTab, true);
});

void test('the desktop app rejects with a plain string, which is still an error', () => {
  // Tauri's invoke rejects with the command's error text, not an Error.
  assert.equal(
    lookupError(true, 'LRCLIB search failed: timed out')?.message,
    'LRCLIB search failed: timed out',
  );
  assert.equal(lookupError(true, new Error('HTTP 500'))?.message, 'HTTP 500');
  assert.equal(lookupError(false, null), null);
});
