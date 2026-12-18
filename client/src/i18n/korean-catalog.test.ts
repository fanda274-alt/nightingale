/// <reference types="node" />

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

type Catalog = Record<string, string>;

const LOCALES = ['en', 'de', 'fr', 'ko', 'zh-cn'] as const;

const load = (locale: string): Catalog => {
  const parsed: unknown = JSON.parse(
    readFileSync(new URL(`./translations/${locale}.json`, import.meta.url), 'utf8'),
  );
  assert.ok(typeof parsed === 'object' && parsed !== null, locale);
  return Object.fromEntries(
    Object.entries(parsed).filter(
      (entry): entry is [string, string] => typeof entry[1] === 'string',
    ),
  );
};

const en = load('en');
const ko = load('ko');

const placeholders = (text: string): string[] =>
  [...text.matchAll(/\{\{(\w+)\}\}/g)].map(([, name]) => name).toSorted();

void test('every Korean text keeps the placeholders of its English text', () => {
  const broken = Object.keys(en).filter(
    (key) =>
      JSON.stringify(placeholders(ko[key] ?? '')) !== JSON.stringify(placeholders(en[key] ?? '')),
  );
  assert.deepEqual(broken, []);
});

void test('no Korean particle is fixed after a song title or a code', () => {
  // A title such as "좋은 날" takes 을, "봄날의 소나무" takes 를: a fixed particle
  // is wrong for one of them, and "을(를)" reads as a form, not a sentence.
  const fixedAfterName = /\{\{(?:title|code)\}\}[”」’"']?(?:을|를|이|가|은|는|와|과)/;
  const fallbackForm =
    /(?:을\(를\)|를\(을\)|은\(는\)|는\(은\)|이\(가\)|가\(이\)|와\(과\)|과\(와\))/;
  const broken = Object.entries(ko)
    .filter(([, text]) => fixedAfterName.test(text) || fallbackForm.test(text))
    .map(([key]) => key);
  assert.deepEqual(broken, []);
});

void test('the language dialog names its refetch option like the refetch action', () => {
  // The option re-fetches the online lyrics (and only transcribes when none are
  // found); "Force transcript" promised to ignore the lyrics.
  for (const locale of LOCALES) {
    const catalog = load(locale);
    assert.equal(
      catalog['lyrics.language.forceTranscript'],
      catalog['library.songDetails.songActions.refetchLyricsAlign'],
      locale,
    );
  }
});

void test('the Korean badge for online lyrics does not claim the timing is AI-made', () => {
  // With TJ timing on, most of these songs are timed from a TJ karaoke video;
  // the details header shows the badge right beside "가사 타이밍: TJ노래방 영상".
  for (const key of ['library.songStatus.aiAligned', 'library.libraryToolbar.aiAligned']) {
    assert.doesNotMatch(ko[key] ?? '', /AI/, key);
  }
});

void test('the light-settings text does not promise to keep the separator its checkbox can switch', () => {
  // Shown above the "also switch to Demucs" checkbox: ticked, the separator
  // does change, so only the recommended Whisper settings leave it alone.
  const keepsSeparator: Record<(typeof LOCALES)[number], RegExp> = {
    en: /separator stays/,
    de: /Gesangstrennung bleibt/,
    fr: /séparation vocale reste/,
    ko: /보컬 분리 방식은 그대로/,
    'zh-cn': /人声分离方式保持不变/,
  };
  for (const locale of LOCALES) {
    const text = load(locale)['menu.lightAnalysisSettings.description'] ?? '';
    assert.doesNotMatch(text, keepsSeparator[locale], locale);
    assert.match(text, /Demucs/, `${locale}: still names the out-of-memory retry`);
  }
});
