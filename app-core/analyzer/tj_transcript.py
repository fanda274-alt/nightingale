"""Lyrics transcript timed from a TJ karaoke video, for the analysis pipeline.

:func:`tj_timing.time_lyrics` reads when each lyric word is coloured in a TJ
노래방 video. This module turns that into the same transcript the lyrics
alignment path writes, and decides whether it is complete enough to use: when
it is not, :func:`try_tj_transcript` returns ``None`` and the pipeline runs the
usual AI alignment, so a TJ video can never leave a song worse off than
before.

Rules:

* The language must be known without a speech model: the analyze command's
  language, or the lyrics' own script (Hangul -> ko, kana -> ja). Otherwise
  the AI path, which detects it, is used.
* At least ``MIN_LINE_COVERAGE`` of the lyric lines and ``MIN_TIMED_WORDS`` of
  the lyric words must have been read from the screen. Up to the rest of the
  lines may be missing; they are spread evenly over the gap they belong in and
  marked ``estimated`` so every lyric line is still shown.
* Every word gets ``"lead": 0.0``: the wipe is drawn on time, so the player
  must not run the colour ahead as it does for AI timings.
"""

from __future__ import annotations

import json
import math
import os

import cjk
import resources
from align import _finalize_fill_marks, _line_windows, _split_long_segments, clean_lyric_lines
from whisper_compat import progress

MIN_LINE_COVERAGE = 0.9
MIN_TIMED_WORDS = 0.75
# Lines before the first or after the last line read from the screen get this
# much time each.
EDGE_LINE_SECONDS = 3.0
# Wipe times mapped through the soundtrack sync may land slightly before 0.
MAX_NEGATIVE_START = 0.5


class TjTranscriptError(RuntimeError):
    """The TJ timing is not complete or sane enough to replace AI alignment."""


class TjLyricsUnsuitable(TjTranscriptError):
    """The lyrics, not the video, keep the video from being read this time."""


def _log(msg: str) -> None:
    print(f"[nightingale:LOG] TJ transcript: {msg}", flush=True)


def lyric_lines(lyrics_path: str) -> tuple[list[str], list[list[tuple[int, int, str]]]]:
    """Displayed lyric lines (``{base|note}`` markup removed) and their note spans.

    Same cleaning as :func:`align.align_lyrics` (:func:`align.clean_lyric_lines`),
    so line texts match: title, credit and section-label lines (``작사 : ...``,
    ``[Chorus]``) and translation lines, which TJ never shows, are dropped
    rather than counted as lines missing from the screen.
    """
    with open(lyrics_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    raw = data.get("lines", []) or []
    cleaned = clean_lyric_lines(raw, _line_windows(data.get("windows"), len(raw)))
    return cleaned.lines, cleaned.spans


def lyrics_language(lines: list[str], override: str | None) -> str | None:
    """The language to stamp on the transcript, or ``None`` when unknown."""
    if override and override.strip().lower() not in ("unknown", "und", ""):
        return override.strip()
    hangul = kana = letters = 0
    for line in lines:
        for ch in line:
            if not ch.isalpha():
                continue
            letters += 1
            c = ord(ch)
            if 0xAC00 <= c <= 0xD7AF or 0x1100 <= c <= 0x11FF or 0x3130 <= c <= 0x318F:
                hangul += 1
            elif 0x3040 <= c <= 0x30FF:
                kana += 1
    if not letters:
        return None
    if hangul >= 0.3 * letters:
        return "ko"
    if kana >= 0.1 * letters:
        return "ja"
    return None


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x)


def _assign_lines(segments: list[dict], lines: list[str]) -> dict[int, dict]:
    """Which lyric line each TJ segment is (they come in line order, text unchanged).

    The segment's own ``_line`` index is used when it fits: by text alone, a
    line sung twice in a row whose first time was not on screen would take
    the second one's timing.
    """
    by_line: dict[int, dict] = {}
    cursor = 0
    for seg in segments:
        text = seg.get("text")
        own = seg.pop("_line", None)
        if isinstance(own, int) and cursor <= own < len(lines) and lines[own] == text:
            index = own
        else:
            index = next((i for i in range(cursor, len(lines)) if lines[i] == text), None)
        if index is None:
            raise TjTranscriptError(f"segment text not in the lyrics: {str(text)[:40]!r}")
        by_line[index] = seg
        cursor = index + 1
    return by_line


def _check_times(by_line: dict[int, dict]) -> None:
    for seg in by_line.values():
        words = seg.get("words") or []
        if not words:
            raise TjTranscriptError("a line has no words")
        for w in words:
            start, end = w.get("start"), w.get("end")
            if not (_finite(start) and _finite(end)) or end < start:
                raise TjTranscriptError(f"bad word time {start!r}..{end!r}")
            if start < -MAX_NEGATIVE_START:
                raise TjTranscriptError(f"word starts before the song ({start:.2f}s)")
            if start < 0:
                w["start"] = 0.0
                w["end"] = max(0.0, end)
        seg["start"] = words[0]["start"]
        seg["end"] = max(seg["start"], words[-1]["end"])


def _even_words(text: str, start: float, end: float) -> list[dict]:
    from tj_timing import split_lyric_words

    tokens = [w.text for w in split_lyric_words([text])] or [text]
    step = max(0.0, end - start) / len(tokens)
    return [
        {"word": tok, "start": round(start + i * step, 3), "end": round(start + (i + 1) * step, 3),
         "estimated": True}
        for i, tok in enumerate(tokens)
    ]


def _fill_missing_lines(by_line: dict[int, dict], lines: list[str]) -> int:
    """Give lines the screen did not show even times in their gap. Returns how many."""
    covered = sorted(by_line)
    missing = [i for i in range(len(lines)) if i not in by_line]
    if not missing:
        return 0
    runs: list[list[int]] = []
    for i in missing:
        if runs and runs[-1][-1] == i - 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    for run in runs:
        prev = max((c for c in covered if c < run[0]), default=None)
        nxt = min((c for c in covered if c > run[-1]), default=None)
        if prev is not None and nxt is not None:
            a, b = by_line[prev]["end"], by_line[nxt]["start"]
        elif nxt is not None:
            b = by_line[nxt]["start"]
            a = max(0.0, b - EDGE_LINE_SECONDS * len(run))
        else:
            a = by_line[prev]["end"]  # type: ignore[index]
            b = a + EDGE_LINE_SECONDS * len(run)
        b = max(a, b)
        step = (b - a) / len(run)
        for k, li in enumerate(run):
            s, e = a + k * step, a + (k + 1) * step
            words = _even_words(lines[li], s, e)
            by_line[li] = {"text": lines[li], "start": words[0]["start"], "end": words[-1]["end"],
                           "words": words}
    return len(missing)


def _clean_stats(stats: dict) -> dict:
    out = {}
    for k, v in (stats or {}).items():
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            out[k] = round(f, 3)
    return out


def build_tj_transcript(
    tj_video: str,
    audio_path: str,
    lyrics_path: str,
    *,
    language_override: str | None = None,
    sync_audio_path: str | None = None,
) -> dict:
    """The transcript timed from ``tj_video``; raises when it should not be used."""
    import tj_timing

    lines, spans = lyric_lines(lyrics_path)
    if not lines:
        raise TjLyricsUnsuitable("the lyrics have no lines")
    language = lyrics_language(lines, language_override)
    if language is None:
        raise TjLyricsUnsuitable("language unknown without a speech model")

    sync_audio = None
    if sync_audio_path and os.path.isfile(sync_audio_path):
        try:
            sync_audio = tj_timing.load_audio(sync_audio_path, tj_timing.SYNC_SR)
        except Exception as e:  # the original mix still works for syncing
            _log(f"instrumental stem unreadable ({e}); syncing to the original mix")
            sync_audio = None

    segments, stats = tj_timing.time_lyrics(tj_video, audio_path, lines, sync_audio=sync_audio)
    by_line = _assign_lines(list(segments or []), lines)
    _check_times(by_line)

    # time_lyrics already spreads the words of lines it did not see over their
    # gap (marked estimated): such a line was not on screen.
    on_screen = sum(1 for seg in by_line.values() if any(not w.get("estimated") for w in seg["words"]))
    line_coverage = on_screen / len(lines)
    total_words = max(1, len(tj_timing.split_lyric_words(lines)))
    timed_words = sum(
        1 for seg in by_line.values() for w in seg["words"] if not w.get("estimated")
    )
    timed_share = timed_words / total_words
    _log(
        f"{on_screen}/{len(lines)} lines, {timed_words}/{total_words} words read from the video "
        f"(stats: {_clean_stats(stats)})"
    )
    if line_coverage < MIN_LINE_COVERAGE:
        raise TjTranscriptError(f"only {line_coverage:.0%} of the lyric lines were on screen")
    if timed_share < MIN_TIMED_WORDS:
        raise TjTranscriptError(f"only {timed_share:.0%} of the lyric words were timed on screen")

    filled = _fill_missing_lines(by_line, lines)
    if filled:
        _log(f"{filled} line(s) not on screen were spread over their gaps")

    ordered: list[dict] = []
    for index in sorted(by_line):
        seg = by_line[index]
        words = seg["words"]
        if cjk.is_supported_lang(language) or spans[index]:
            cjk.attach_reading(words, language, line=lines[index], spans=spans[index])
        ordered.append(seg)

    for i in range(1, len(ordered)):
        prev, cur = ordered[i - 1], ordered[i]
        # A held last syllable (its box trailing on screen) can run past the
        # start of the next line's wipe: end the previous line's words where
        # the next line starts, before the fill knots are made relative to
        # the word ends. Words starting after that are left as they are.
        limit = cur["words"][0]["start"]
        for w in reversed(prev["words"]):
            if w["end"] <= limit or w["start"] >= limit:
                break
            w["end"] = limit
        prev["end"] = max(prev["start"], prev["words"][-1]["end"])

    _finalize_fill_marks(ordered)

    for i in range(1, len(ordered)):
        prev, cur = ordered[i - 1], ordered[i]
        if cur["start"] < prev["end"]:
            cur["start"] = prev["end"]
            if cur["end"] < cur["start"]:
                cur["end"] = cur["start"]

    for seg in ordered:
        for w in seg["words"]:
            w["lead"] = 0.0

    joiner = "" if cjk.is_cjk(language) else " "
    final = _split_long_segments(ordered, joiner=joiner)
    stats_out = _clean_stats(stats)
    stats_out.update(lines_on_screen=round(line_coverage, 3), words_timed=round(timed_share, 3),
                     lines_filled=filled)
    return {
        "language": language,
        "segments": final,
        "source": "lyrics",
        "timing": "tj",
        "timing_stats": stats_out,
    }


def try_tj_transcript(
    tj_video: str | None,
    audio_path: str,
    lyrics_path: str | None,
    *,
    language_override: str | None = None,
    sync_audio_path: str | None = None,
    unused: list[str] | None = None,
) -> dict | None:
    """:func:`build_tj_transcript`, or ``None`` (with the reason logged) on any failure.

    When the video was there but could not be read, the reason is appended to
    ``unused``: the app then keeps later analyses from downloading it again.
    """
    if not tj_video or not lyrics_path:
        return None
    if not os.path.isfile(tj_video) or not os.path.isfile(lyrics_path):
        _log(f"skipped: missing file ({tj_video if not os.path.isfile(tj_video) else lyrics_path})")
        return None
    progress(55, "Reading lyric timing from the TJ karaoke video...")
    try:
        transcript = build_tj_transcript(
            tj_video, audio_path, lyrics_path,
            language_override=language_override, sync_audio_path=sync_audio_path,
        )
    except Exception as e:  # never let the video block analysis
        _log(f"not used ({type(e).__name__}: {e}); aligning the lyrics with AI instead")
        # Running out of memory says nothing about the video: noting it as
        # unreadable would keep the app from ever downloading it again.
        # Nor does a file that could not be opened (held by an antivirus
        # scan, ffmpeg missing): a later analysis may read it fine. Lyrics
        # in a language not known yet leave the video unread: it may be
        # used once the language is stored.
        if (
            unused is not None
            and not resources.is_memory_error(e)
            and not isinstance(e, (OSError, TjLyricsUnsuitable))
        ):
            unused.append(f"{type(e).__name__}: {e}"[:200])
        progress(55, "TJ video timing not usable; aligning lyrics with AI")
        return None
    progress(90, f"TJ video timing complete: {len(transcript['segments'])} segments")
    return transcript
