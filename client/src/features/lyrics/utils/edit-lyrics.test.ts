import assert from 'node:assert/strict';
import { test } from 'node:test';

import { lyricLineCount, stripLrcToPlainLines } from './edit-lyrics.ts';

void test('a line with several timestamps is sung at each of them', () => {
  const lrc =
    '[ti:제목]\n[00:10.00]첫 줄\n[00:20.00][01:20.00]후렴\n[00:30.00]둘째 줄\n[01:30.50]끝';
  assert.deepEqual(stripLrcToPlainLines(lrc), ['첫 줄', '후렴', '둘째 줄', '후렴', '끝']);
});

void test('lines without a timestamp stay where they are', () => {
  assert.deepEqual(
    stripLrcToPlainLines('[00:20.00]가\n나\n[00:10.00]<00:10.00>다 <00:11.00>라\n'),
    ['다 라', '가', '나'],
  );
  assert.deepEqual(stripLrcToPlainLines('가\n\n나'), ['가', '나']);
});

void test('the line count leaves out tags and stamped rows without words', () => {
  const lrc = '[ti:제목]\n[ar:가수]\n[00:10.00]첫 줄\n[00:14.00]\n[00:20.00]둘째 줄\n[00:30.00]\n';
  assert.equal(lyricLineCount(lrc), 2);
  assert.equal(lyricLineCount('첫 줄\n\n둘째 줄\n'), 2);
  assert.equal(lyricLineCount(''), 0);
});
