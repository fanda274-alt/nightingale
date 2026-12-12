/**
 * Transcript post-processing for the playback lyrics UI.
 * Splits segments that exceed a word limit so lines wrap predictably on screen.
 */

import type { Segment, Word } from '@/types/Transcript';

import { GAP_THRESHOLD_SEC } from './lyrics-gap';

/** Seconds before the first lyric that "Skip intro" still applies (keyboard + HUD). */
export const INTRO_SKIP_LEAD_SEC = 3;

const DEFAULT_CHUNK_WORDS = 8;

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
 * preserving word-level timing from the original chunk.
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
