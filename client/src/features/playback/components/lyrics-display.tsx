import { memo, useLayoutEffect, useRef, useState } from 'react';

import { clampPlaybackScale } from '@/features/playback/lib/display-scale';
import {
  usePlaybackTransportActions,
  usePlaybackTransportState,
} from '@/features/playback/providers';
import { findCurrentSegment, segmentVisibility } from '@/features/playback/utils/lyrics-gap';
import { wordFill } from '@/features/playback/utils/word-fill';
import { cn } from '@/shared/utils/cn';
import type { AppConfig } from '@/types/AppConfig';
import type { Segment, Word } from '@/types/Transcript';

// --- Per-frame DOM updates (called via rAF subscriber, no React re-renders) ---

function updateWordSpans(
  spans: (HTMLSpanElement | null)[],
  words: Word[],
  time: number,
  isActive: boolean,
) {
  for (let i = 0; i < words.length; i++) {
    const span = spans[i];
    if (!span) {
      continue;
    }
    const fill = `${(wordFill(words[i], time, isActive) * 100).toFixed(1)}%`;
    if (span.style.getPropertyValue('--lyric-fill') !== fill) {
      span.style.setProperty('--lyric-fill', fill);
    }
  }
}

function updateCountdown(el: HTMLSpanElement | null, showCountdown: boolean, timeUntil: number) {
  if (!el) {
    return;
  }

  if (showCountdown) {
    el.style.display = '';
    // Runs every frame; rewriting the same digit replaces the text node and
    // forces a relayout, so only write when the number changes.
    const count = String(Math.ceil(timeUntil));
    if (el.textContent !== count) {
      el.textContent = count;
    }
  } else {
    el.style.display = 'none';
  }
}

// --- Word rendering ---

type WordTokenProps = {
  word: Word;
  hasReading: boolean;
  isLast: boolean;
  readingClass: string;
  refSetter?: (el: HTMLSpanElement | null) => void;
};

function WordToken({ word, hasReading, isLast, readingClass, refSetter }: WordTokenProps) {
  return (
    <span className={hasReading ? 'inline-flex flex-col items-center leading-tight' : undefined}>
      {hasReading && (
        <span className={`block leading-tight font-medium text-white/80 ${readingClass}`}>
          {word.reading ?? '\u00A0'}
        </span>
      )}
      <span
        ref={refSetter}
        className={cn(
          'lyric-word bg-clip-text text-transparent',
          word.estimated === true && 'lyric-word-estimated',
        )}
      >
        {word.word}
      </span>
      {!hasReading && !isLast ? ' ' : ''}
    </span>
  );
}

type LyricsVerticalPosition = NonNullable<AppConfig['lyrics_vertical_position']>;

type LyricsHorizontalPosition = NonNullable<AppConfig['lyrics_horizontal_position']>;

type LyricsRomanizationMode = NonNullable<AppConfig['lyrics_romanization_mode']>;

const verticalClass: Record<LyricsVerticalPosition, string> = {
  bottom: 'top-[8rem] bottom-[calc(2rem+env(safe-area-inset-bottom))] justify-end sm:bottom-[60px]',
  center: 'inset-y-[6rem] justify-center',
  top: 'top-[calc(2rem+env(safe-area-inset-top))] bottom-[10rem] justify-start overflow-visible sm:top-[60px]',
};

const horizontalItemsClass: Record<LyricsHorizontalPosition, string> = {
  left: 'items-start',
  center: 'items-center',
  right: 'items-end',
};

const horizontalTextClass: Record<LyricsHorizontalPosition, string> = {
  left: 'text-left justify-start',
  center: 'text-center justify-center',
  right: 'text-right justify-end',
};

const COUNTDOWN_CLASS =
  'absolute -top-12 left-2 z-10 flex size-10 items-center justify-center rounded-full bg-black/40 text-[1rem] font-bold text-white sm:-left-9 sm:-top-9';

// Korean breaks only between words (keep-all). A word wider than the screen,
// such as a line written with no spaces ("사랑해사랑해사랑해…"), still has to
// break somewhere: without wrap-anywhere it ran off the edge and was clipped.
const lineClass = (
  hasReading: boolean,
  base: string,
  gap: string,
  horizontalPosition: LyricsHorizontalPosition,
) =>
  hasReading
    ? `flex flex-wrap items-end wrap-anywhere ${horizontalTextClass[horizontalPosition]} ${gap} ${base}`
    : `text-balance break-keep wrap-anywhere ${horizontalTextClass[horizontalPosition]} ${base}`;

// --- Component ---

const hasReading = (word: Word): boolean => typeof word.reading === 'string' && word.reading !== '';

// The index keeps keys unique when squeezed estimated timings repeat a word
// ("la la la") with the same rounded start and end.
const wordKey = (word: Word, index: number): string =>
  `${index}-${word.start}-${word.end}-${word.word}`;

type LyricsDisplayProps = {
  segments: Segment[];
  verticalPosition?: LyricsVerticalPosition | null;
  horizontalPosition?: LyricsHorizontalPosition | null;
  scale?: number | null;
  romanizationMode: LyricsRomanizationMode;
};

const lyricPositions = (props: LyricsDisplayProps) => ({
  vertical: props.verticalPosition ?? 'bottom',
  horizontal: props.horizontalPosition ?? 'center',
});

function LyricsDisplayImpl(props: LyricsDisplayProps) {
  const { segments, romanizationMode } = props;
  const { vertical, horizontal } = lyricPositions(props);
  const scale = clampPlaybackScale(props.scale);
  const currentFontSize = `clamp(${1.35 * scale}rem, min(${5.6 * scale}svh, ${4 * scale}vw), ${4 * scale}rem)`;
  const nextFontSize = `clamp(${0.9 * scale}rem, min(${3.4 * scale}svh, ${2.8 * scale}vw), ${2.4 * scale}rem)`;
  const { isPlaying, paused } = usePlaybackTransportState();
  const { subscribe, getCurrentTime } = usePlaybackTransportActions();
  const animate = isPlaying && !paused;

  const [segIdx, setSegIdx] = useState(() =>
    segments.length === 0 ? 0 : findCurrentSegment(segments, getCurrentTime(), 0),
  );

  const hintRef = useRef(0);
  const renderedIdxRef = useRef(segIdx);
  const appliedIdxRef = useRef<number | null>(null);
  const applyRef = useRef<((time: number) => void) | null>(null);
  const wordRefs = useRef<(HTMLSpanElement | null)[]>([]);
  const countdownRef = useRef<HTMLSpanElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const nextContainerRef = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    if (segments.length === 0) {
      return undefined;
    }

    let raf = 0;
    let cancelled = false;

    const apply = (time: number) => {
      const idx = findCurrentSegment(segments, time, hintRef.current);
      if (idx !== hintRef.current) {
        hintRef.current = idx;
        setSegIdx(idx);
      }

      // Wait for React to render the new segment before mutating its visibility.
      if (idx !== renderedIdxRef.current) {
        return;
      }

      const visibility = segmentVisibility(segments, idx, time);

      if (containerRef.current) {
        containerRef.current.style.display = visibility.showCurrent ? '' : 'none';
      }
      if (nextContainerRef.current) {
        nextContainerRef.current.style.display = visibility.showNext ? '' : 'none';
      }

      updateCountdown(countdownRef.current, visibility.showCountdown, visibility.timeUntil);
      // Colour every shown line. Bridged finished lines are past every word's
      // end, so they keep the already-sung colours instead of dropping to
      // unsung. A line counted down in place starts its wipe at the word lead
      // (WORD_HIGHLIGHT_LEAD), which comes before the line turns active
      // (LYRICS_LEAD); gating on `isActive` made the wipe jump ahead there.
      updateWordSpans(wordRefs.current, visibility.segment.words, time, visibility.showCurrent);
      appliedIdxRef.current = idx;
    };

    applyRef.current = apply;

    const cleanup = () => {
      cancelled = true;
      cancelAnimationFrame(raf);
      if (applyRef.current === apply) {
        applyRef.current = null;
        appliedIdxRef.current = null;
      }
    };

    apply(getCurrentTime());

    let unsubscribe = () => {};
    if (animate) {
      const loop = () => {
        if (cancelled) {
          return;
        }
        apply(getCurrentTime());
        raf = requestAnimationFrame(loop);
      };
      raf = requestAnimationFrame(loop);
    } else {
      unsubscribe = subscribe((time) => apply(time));
    }

    return () => {
      cleanup();
      unsubscribe();
    };
  }, [segments, subscribe, getCurrentTime, animate]);

  // Synchronize visibility with the committed segment before paint.
  useLayoutEffect(() => {
    renderedIdxRef.current = segIdx;
    if (appliedIdxRef.current !== segIdx) {
      applyRef.current?.(getCurrentTime());
    }
  }, [segIdx, getCurrentTime]);

  if (segments.length === 0) {
    return null;
  }

  const seg = segments[segIdx];
  const nextSeg = segIdx + 1 < segments.length ? segments[segIdx + 1] : null;

  const readingDisabled = romanizationMode === 'disabled';
  const segHasReading = !readingDisabled && seg.words.some(hasReading);
  const nextHasReading = !readingDisabled && (nextSeg?.words.some(hasReading) ?? false);

  return (
    <div
      className={cn(
        'pointer-events-none absolute inset-x-0 z-10 flex flex-col gap-2 overflow-hidden px-3 sm:px-10',
        verticalClass[vertical],
        horizontalItemsClass[horizontal],
      )}
    >
      <div
        ref={containerRef}
        className="relative max-w-full rounded-lg bg-black/60 px-3 py-2 sm:px-5 sm:py-2.5"
        style={{ display: 'none' }}
      >
        <span ref={countdownRef} className={COUNTDOWN_CLASS} style={{ display: 'none' }} />
        {seg.words.length > 0 && (
          <p
            className={lineClass(
              segHasReading,
              'leading-tight font-bold',
              'gap-x-3 gap-y-1',
              horizontal,
            )}
            style={{ fontSize: currentFontSize }}
          >
            {seg.words.map((word, wi) => (
              <WordToken
                key={wordKey(word, wi)}
                word={word}
                hasReading={segHasReading}
                isLast={wi === seg.words.length - 1}
                readingClass="text-[0.4em]"
                refSetter={(el) => {
                  wordRefs.current[wi] = el;
                }}
              />
            ))}
          </p>
        )}
      </div>

      {nextSeg && (
        <div
          ref={nextContainerRef}
          className="max-w-full rounded-md bg-black/40 px-3 py-1.5 sm:px-4"
          style={{ display: 'none' }}
        >
          <p
            className={lineClass(
              nextHasReading,
              'leading-tight font-semibold opacity-80',
              'gap-x-2 gap-y-0.5',
              horizontal,
            )}
            style={{ fontSize: nextFontSize }}
          >
            {nextSeg.words.map((word, wi) => (
              <WordToken
                key={wordKey(word, wi)}
                word={word}
                hasReading={nextHasReading}
                isLast={wi === nextSeg.words.length - 1}
                readingClass="text-[0.467em]"
              />
            ))}
          </p>
        </div>
      )}
    </div>
  );
}

export const LyricsDisplay = memo(LyricsDisplayImpl);
