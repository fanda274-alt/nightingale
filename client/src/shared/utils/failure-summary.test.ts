/// <reference types="node" />

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { failureReason, failureSummary } from './failure-summary';

const OOM =
  'Not enough memory to analyze this song (RAM 7.8 GB, free 1.2 GB), even with the lightest settings. Close other programs and try again. / ' +
  '메모리가 부족해 이 곡을 분석하지 못했습니다 (RAM 7.8 GB, 여유 1.2 GB). 다른 프로그램을 닫고 다시 시도해 주세요.' +
  '\n\nTraceback (most recent call last):\n  File "server.py", line 1, in run\nMemoryError';

void test('the readable first paragraph is shown in the reader’s language', () => {
  assert.equal(
    failureSummary(OOM, true),
    '메모리가 부족해 이 곡을 분석하지 못했습니다 (RAM 7.8 GB, 여유 1.2 GB). 다른 프로그램을 닫고 다시 시도해 주세요.',
  );
  assert.match(failureSummary(OOM, false) ?? '', /^Not enough memory/);
});

void test('a bare traceback is summarized by its error line', () => {
  const trace =
    'Traceback (most recent call last):\n  File "a.py", line 3, in f\n    g()\nRuntimeError: boom\n';
  assert.equal(failureSummary(trace, true), 'RuntimeError: boom');
  assert.equal(
    failureSummary('… (truncated)\n  File "a.py", line 3\nValueError: bad\n', false),
    'ValueError: bad',
  );
});

void test('a one-paragraph message needs no summary', () => {
  assert.equal(failureSummary('Server crashed: broken pipe', true), undefined);
  assert.equal(failureSummary('', true), undefined);
});

void test('a single-language first paragraph is kept as written', () => {
  assert.equal(
    failureSummary('메모리가 부족해 이 곡을 분석하지 못했습니다\n\nTraceback', false),
    '메모리가 부족해 이 곡을 분석하지 못했습니다',
  );
  assert.equal(failureSummary('a / b\n\ntrace', true), 'a / b');
});

void test('only an "English / 한국어" line is split, never a title or an error line', () => {
  assert.equal(
    failureSummary('Could not read 아이유 / IU\n\nTraceback (most recent call last)', false),
    'Could not read 아이유 / IU',
  );
  assert.equal(
    failureSummary('아이유 / IU failed\n\nTraceback (most recent call last)', false),
    '아이유 / IU failed',
  );
  const trace =
    'Traceback (most recent call last):\n  File "a.py", line 3, in f\nValueError: line 사랑해 / love you\n';
  assert.equal(failureSummary(trace, true), 'ValueError: line 사랑해 / love you');
});

void test('a job row always gets a short reason, even from a single paragraph', () => {
  assert.equal(failureReason('Server crashed: broken pipe', true), 'Server crashed: broken pipe');
  assert.equal(
    failureReason('The analyzer stopped. It may have run out of memory.', false),
    'The analyzer stopped.',
  );
  assert.equal(
    failureReason('분석기가 멈췄습니다. 메모리가 부족했을 수 있습니다.', true),
    '분석기가 멈췄습니다.',
  );
  assert.equal(failureReason('  \n ', true), undefined);
});

void test('the reason is the first sentence in the reader’s language', () => {
  assert.equal(
    failureReason(OOM, true),
    '메모리가 부족해 이 곡을 분석하지 못했습니다 (RAM 7.8 GB, 여유 1.2 GB).',
  );
  assert.equal(
    failureReason(OOM, false),
    'Not enough memory to analyze this song (RAM 7.8 GB, free 1.2 GB), even with the lightest settings.',
  );
  assert.equal(
    failureReason('Could not decode the audio. / 오디오를 읽지 못했습니다.', true),
    '오디오를 읽지 못했습니다.',
  );
});

void test('a bare traceback still gives its error line, and long reasons are cut', () => {
  assert.equal(
    failureReason(
      'Traceback (most recent call last):\n  File "a.py", line 3\nRuntimeError: boom',
      true,
    ),
    'RuntimeError: boom',
  );
  assert.equal(failureReason('first line\nsecond line', true), 'first line');
  const long = failureReason('x'.repeat(300), true) ?? '';
  assert.equal(long.length, 120);
  assert.ok(long.endsWith('…'));
});
