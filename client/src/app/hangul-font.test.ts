/// <reference types="node" />

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const css = readFileSync(new URL('./app.css', import.meta.url), 'utf8');

const faces = [...css.matchAll(/@font-face\s*\{([^}]*)\}/g)]
  .map((match) => match[1])
  .filter((body) => body.includes("'Nightingale Hangul'"));

const covers = (body: string, codePoint: number) =>
  [...body.matchAll(/U\+([0-9A-F]+)-([0-9A-F]+)/gi)].some(
    ([, lo, hi]) => parseInt(lo, 16) <= codePoint && codePoint <= parseInt(hi, 16),
  );

void test('Hangul lyrics get Malgun Gothic in regular and real bold', () => {
  assert.equal(faces.length, 2);
  assert.ok(faces.some((body) => /font-weight:\s*700/.test(body) && body.includes('Bold')));
  // 사, 랑 and the jamo of ㅋㅋ all go to the Hangul face; Latin and CJK
  // punctuation (U+2019, U+3001) do not.
  for (const body of faces) {
    assert.ok(body.includes("local('Malgun Gothic"));
    for (const ch of '사랑ㅋ') {
      assert.ok(covers(body, ch.codePointAt(0) ?? 0), ch);
    }
    for (const ch of 'A’、') {
      assert.ok(!covers(body, ch.codePointAt(0) ?? 0), ch);
    }
  }
});

void test('the Hangul face comes before the bundled Chinese font', () => {
  const stack = /--font-sans:([^;]*);/.exec(css)?.[1] ?? '';
  const hangul = stack.indexOf("'Nightingale Hangul'");
  assert.ok(hangul >= 0 && hangul < stack.indexOf("'Noto Sans CJK SC'"));
});
