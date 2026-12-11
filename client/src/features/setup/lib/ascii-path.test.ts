/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { asciiCacheFolderSuggestion, asciiFolderSuggestion } from './ascii-path';

void test('a data folder under a Korean user name gets an ASCII folder on the same drive', () => {
  assert.equal(asciiFolderSuggestion(['c:\\Users\\홍길동\\.nightingale']), 'C:\\Nightingale');
  assert.equal(asciiFolderSuggestion(['D:\\Nightingale']), undefined);
  assert.equal(asciiFolderSuggestion([undefined, null]), undefined);
});

void test('separate models, vendor and video folders with non-ASCII paths get their own suggestion', () => {
  assert.equal(
    asciiCacheFolderSuggestion('models', 'C:\\Users\\홍길동\\모델'),
    'C:\\Nightingale\\models',
  );
  assert.equal(asciiCacheFolderSuggestion('vendor', 'E:/도구'), 'E:\\Nightingale\\vendor');
  assert.equal(asciiCacheFolderSuggestion('videos', 'D:\\영상'), 'D:\\Nightingale\\videos');
  assert.equal(asciiCacheFolderSuggestion('models', 'D:\\models'), undefined);
  assert.equal(asciiCacheFolderSuggestion('vendor', null), undefined);
});
