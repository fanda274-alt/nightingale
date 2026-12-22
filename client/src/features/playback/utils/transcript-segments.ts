/**
 * Transcript post-processing for the playback lyrics UI.
 * Splits segments that exceed a word limit so lines wrap predictably on screen.
 */

import type { Segment, Word } from '@/types/Transcript';

import { GAP_THRESHOLD_SEC } from './lyrics-gap';

/** Seconds before the first lyric that "Skip intro" still applies (keyboard + HUD). */
export const INTRO_SKIP_LEAD_SEC = 3;

const DEFAULT_CHUNK_WORDS = 8;

/** Each half of a line sung faster than this would be gone before it is read. */
const MIN_SPLIT_SEC = 2;

/** What fits in one row of a 16:9 screen at the default lyric size, in ems. */
const ROW_WIDTH_EM = 30;

const WIDE_LETTER = /[\u1100-\u11ff\u2e80-\ud7af\uf900-\ufaff\uff00-\uff60]/u;

const letterWidthEm = (letter: string): number => {
  if (letter === ' ') {
    return 0.3;
  }
  return WIDE_LETTER.test(letter) ? 1 : 0.55;
};

const isShortLived = (words: Word[]): boolean =>
  words[words.length - 1].end - words[0].start < MIN_SPLIT_SEC;

const fitsInOneRow = (words: Word[]): boolean => {
  const text = words.map((word) => word.word).join(' ');
  return (
    Array.from(text).reduce((width, letter) => width + letterWidthEm(letter), 0) <= ROW_WIDTH_EM
  );
};

const toSegment = (words: Word[]): Segment => ({
  text: words.map((w) => w.word).join(' '),
  start: words[0].start,
  end: words[words.length - 1].end,
  words,
});

/**
 * Cuts an over-long line where the singing pauses long enough for a countdown.
 * Lyrics with no line breaks come as one line for a whole verse; chunked by
 * word count alone, a chunk would stay on screen through an instrumental break.
 */
function splitAtPauses(words: Word[]): Word[][] {
  const runs: Word[][] = [];
  let run: Word[] = [];
  for (const word of words) {
    const prev = run.at(-1);
    if (prev !== undefined && word.start - prev.end >= GAP_THRESHOLD_SEC) {
      runs.push(run);
      run = [];
    }
    run.push(word);
  }
  runs.push(run);
  return runs;
}

/**
 * Splits segments with more than `maxWords` words into multiple segments,
 * preserving word-level timing from the original chunk. A very fast line that
 * fits in one row stays whole.
 */
export function splitLongSegments(
  segments: Segment[],
  maxWords: number = DEFAULT_CHUNK_WORDS,
): Segment[] {
  const result: Segment[] = [];
  for (const seg of segments) {
    if (seg.words.length <= maxWords) {
      result.push(seg);
      continue;
    }
    for (const run of splitAtPauses(seg.words)) {
      if (isShortLived(run) && fitsInOneRow(run)) {
        result.push(toSegment(run));
        continue;
      }
      // Even chunks: 9 words become 5 + 4, not 8 + a lone word on its own line.
      const chunkCount = Math.ceil(run.length / maxWords);
      const chunkSize = Math.ceil(run.length / chunkCount);
      for (let i = 0; i < run.length; i += chunkSize) {
        result.push(toSegment(run.slice(i, i + chunkSize)));
      }
    }
  }
  return result;
}
