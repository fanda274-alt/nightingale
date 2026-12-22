/// <reference types="node" />
import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { Song } from '@/types/Song';

import { buildActionGroups } from './song-actions';

const ignore = (): void => undefined;
const nothing = (): Promise<undefined> => Promise.resolve(undefined);

const song: Song = {
  path: 'C:\\Music\\a.mp3',
  file_hash: 'a',
  source_id: null,
  title: '배치기',
  artist: '반갑습니다',
  album: '',
  genre: null,
  duration_secs: 200,
  album_art_path: null,
  is_analyzed: false,
  language: null,
  transcript_source: null,
  key: null,
  override_key: null,
  tempo: 1,
  key_offset: 0,
  is_video: false,
  usdx: null,
  origin: { kind: 'local_file' },
  no_stems: false,
  names_swapped: false,
};

const titles = (changes: Partial<Song>, supportsAnalysisActions: boolean): string[] =>
  buildActionGroups({
    song: { ...song, ...changes },
    status: { variant: 'secondary', label: '', isReady: supportsAnalysisActions },
    analysisBusy: false,
    supportsAnalysisActions,
    tjTiming: true,
    analysis: {
      enqueueOne: nothing,
      cancelAnalysisOne: nothing,
      deleteSongCache: nothing,
      reanalyzeFull: nothing,
      reanalyzeTranscript: nothing,
      realign: nothing,
      realignWithTj: nothing,
      reanalyzeForceTranscribe: nothing,
      refreshMetadata: nothing,
    },
    onEditLyrics: ignore,
    onChangeLanguage: ignore,
    onSwapNames: nothing,
    onExport: nothing,
    onViewLyrics: ignore,
    confirmReset: () => ignore,
    run: () => nothing,
  })
    .flat()
    .map((item) => item.title);

const SWAP = 'library.songDetails.songActions.swapNames';

void test('title and artist can be swapped once, before and after the analysis', () => {
  for (const analyzed of [false, true]) {
    const offered = titles({ is_analyzed: analyzed }, analyzed);
    assert.equal(offered.filter((title) => title === SWAP).length, 1);
  }
});

void test('a song without a known artist has nothing to swap', () => {
  assert.equal(titles({ artist: 'Unknown Artist' }, true).includes(SWAP), false);
  assert.equal(titles({ artist: '' }, false).includes(SWAP), false);
});
