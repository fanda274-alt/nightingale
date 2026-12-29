/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { micNoticeKey, MicNotices } from './mic-notices';

const NONE = 'No default microphone found';
const CHOSEN = "Microphone 'WASAPI:{0.0.1.00000000}.{1f2e}' not found";

const failing = (error: string) => ({ id: 'solo', error, micReady: false });
const paused = { id: 'solo', error: null, micReady: false };
const working = { id: 'solo', error: null, micReady: true };

void test('a computer without a microphone is told once, not at every resume or song', () => {
  const told = new Set<string>();
  const firstSong = new MicNotices(told);
  assert.equal(firstSong.next(failing(NONE)), NONE);
  assert.equal(firstSong.next(paused), null);
  assert.equal(firstSong.next(failing(NONE)), null);
  assert.equal(new MicNotices(told).next(failing(NONE)), null);
});

void test('another microphone problem is told once a song', () => {
  const told = new Set<string>();
  const firstSong = new MicNotices(told);
  assert.equal(firstSong.next(failing(CHOSEN)), CHOSEN);
  assert.equal(firstSong.next(paused), null);
  assert.equal(firstSong.next(failing(CHOSEN)), null);
  assert.equal(new MicNotices(told).next(failing(CHOSEN)), CHOSEN);
});

void test('a microphone lost after it worked is told again', () => {
  const notices = new MicNotices(new Set());
  assert.equal(notices.next(failing(NONE)), NONE);
  assert.equal(notices.next(working), null);
  assert.equal(notices.next(failing(NONE)), NONE);
});

void test('switching the microphone on by hand asks for an answer', () => {
  const notices = new MicNotices(new Set());
  notices.next(failing(NONE));
  notices.forget();
  assert.equal(notices.next(failing(NONE)), NONE);
});

void test('missing microphones are named in the interface language', () => {
  assert.equal(micNoticeKey(NONE), 'playback.playbackMicContext.noMicrophone');
  assert.equal(
    micNoticeKey('Requested device not found'),
    'playback.playbackMicContext.noMicrophone',
  );
  assert.equal(micNoticeKey(CHOSEN), 'playback.playbackMicContext.chosenMicrophoneMissing');
  assert.equal(micNoticeKey("'USB Mic' config error: busy"), null);
});
