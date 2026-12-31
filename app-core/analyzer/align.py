"""Lyrics alignment: align pre-fetched lyrics text to vocals audio using WhisperX."""

import dataclasses
import html
import itertools
import json
import math
import re
import statistics
import unicodedata

import numpy as np

import cjk
import resources
from audio import ALIGNMENT_SAMPLE_RATE, VOICE_HOP_SECONDS, detect_vocal_region, silent_gaps, vocal_activity
from gpu import gpu_model
from language import detect_language_multiwindow
from whisper_compat import progress, align_device_for, compute_type_for, align_with_fallback, get_align_backend, load_whisper_model


def align_lyrics(
    lyrics_path: str,
    vocals_path: str,
    device: str,
    model_name: str = "large-v3",
    language_override: str | None = None,
    whisper_model=None,
    pre_align_cleanup=None,
) -> dict:
    """Align pre-existing lyrics to vocals audio using WhisperX.

    Steps:
      1. Load lyrics text from JSON
      2. Load vocals audio and detect vocal region via RMS
      3. Detect language
      4. Probe multiple start offsets to find where vocals actually begin
      5. Run final forced alignment from the best offset
      6. Map aligned word timestamps back to original lyric lines
    """
    import whisperx

    progress(55, "Loading lyrics...")
    with open(lyrics_path, "r", encoding="utf-8") as f:
        lyrics_data = json.load(f)

    lines = lyrics_data.get("lines", [])
    print(f"[nightingale:LOG] Lyrics loaded: {len(lines)} lines", flush=True)
    windows = _line_windows(lyrics_data.get("windows"), len(lines))

    # {base|note} markup puts a note above a word; strip it here so the
    # aligners and displayed text only see the base, and keep the spans.
    cleaned = clean_lyric_lines(lines, windows)
    clean_lines, line_spans, line_windows = cleaned.lines, cleaned.spans, cleaned.windows
    if cleaned.labels:
        print(
            f"[nightingale:LOG] Skipped {cleaned.labels} title/credit/section-label lines (not sung)",
            flush=True,
        )
    if cleaned.duplicates:
        print(
            f"[nightingale:LOG] Skipped {cleaned.duplicates} lines sharing a timestamp with a line "
            f"in the song's own script (translation/romanization)",
            flush=True,
        )
    if any(line_spans):
        print(
            f"[nightingale:LOG] Lyric notes: {sum(len(s) for s in line_spans)}",
            flush=True,
        )

    audio = whisperx.load_audio(vocals_path)
    duration_secs = len(audio) / ALIGNMENT_SAMPLE_RATE
    print(f"[nightingale:LOG] Vocals audio loaded: {len(audio)} samples ({duration_secs:.1f}s)", flush=True)

    # One voice-activity pass, shared by the LRC check, line fallbacks and
    # word-end settling.
    active = vocal_activity(audio)
    unconfirmed = None
    if line_windows is not None:
        lrc_windows = line_windows
        clean_lines, line_spans, line_windows = _fit_lrc_windows(
            clean_lines, line_spans, line_windows, active, duration_secs,
        )
        if line_windows is None:
            unconfirmed = lrc_windows

    progress(56, "Detecting vocal regions...")
    vocal_start, vocal_end = detect_vocal_region(audio)
    if unconfirmed:
        vocal_start = _opening_start(vocal_start, unconfirmed[0][0], active)

    a_device = align_device_for(device)
    c_type = compute_type_for(device)

    if language_override and language_override.strip().lower() not in ("unknown", "und", ""):
        language = language_override
        print(f"[nightingale:LOG] Using language override: '{language}'", flush=True)
        progress(59, f"Language override: {language}")
    else:
        progress(58, "Detecting language...")
        with gpu_model(f"whisper:{model_name}:lang_detect") as held:
            model = load_whisper_model(
                model_name, a_device, c_type, task="transcribe",
            )
            held.append(model)
            language = detect_language_multiwindow(model, audio)
            # gpu_model drops its own reference on exit; this local one kept
            # Whisper (~1 GB as int8 on CPU) loaded through the alignment.
            del model
        print(f"[nightingale:LOG] Detected language: '{language}'", flush=True)
        progress(59, f"Detected language: {language}")

    progress(80, f"Final alignment from {vocal_start:.1f}s...")

    import qwen_align

    def align_with_qwen():
        return _align_lyrics_qwen(
            clean_lines, line_spans, audio, language, vocal_start, vocal_end, pre_align_cleanup,
            line_windows, active,
        )

    use_qwen = get_align_backend() == "qwen" and qwen_align.is_supported(language)
    # Qwen takes about 6 GB; with less, wav2vec2 works alone, in chunks if need be.
    enough_memory = not resources.low_memory()

    def align_windows_with_qwen():
        segments = align_with_qwen()
        if segments is None:
            print(
                "[nightingale:LOG] Qwen lyrics alignment unavailable; falling back to wav2vec2 path",
                flush=True,
            )
        if not segments:
            return segments
        return _check_with_wav2vec2(
            segments, clean_lines, line_spans, line_windows, audio, language, a_device, pre_align_cleanup, active,
        )

    def align_with_wav2vec2():
        return _align_lyrics_wav2vec2(
            clean_lines, line_spans, audio, language, vocal_start, vocal_end, a_device,
            pre_align_cleanup, line_windows, active,
        )

    if unconfirmed and _nobody_sings(audio) and unconfirmed[-1][0] < duration_secs:
        print("[nightingale:LOG] No voice in the vocals: keeping the LRC line timings", flush=True)
        return _lyrics_result(language, _lines_on_lrc(clean_lines, unconfirmed, active), unconfirmed)

    qwen_first = use_qwen and enough_memory and line_windows is not None
    segments = align_windows_with_qwen() if qwen_first else None

    if get_align_backend() == "wav2vec2_bert_2pass":
        import wav2vec2_bert_2pass
        if wav2vec2_bert_2pass.is_supported(language):
            # Pass 1: plain WhisperX on the whole song, same call every other
            # backend already falls back to. Not one of `_run_align`'s
            # specially-dispatched backend names, so this transparently runs
            # the default wav2vec2-base CTC path regardless of the
            # "wav2vec2_bert_2pass" backend configured above. Line windows are
            # deliberately bypassed here (`line_windows=None` below): pass 2's
            # pause-bounded chunks don't line up with per-line LRC windows, so
            # reconciling the two isn't attempted -- this backend always maps
            # from its own whole-song passes.
            pass1_result = align_with_fallback(
                [{"text": " ".join(clean_lines), "start": vocal_start, "end": vocal_end}],
                audio, language, a_device, pre_align_cleanup,
            )
            pass1_segments = _map_words_to_lines(pass1_result, clean_lines, line_spans, language, None)

            try:
                pass2_result = wav2vec2_bert_2pass.refine_with_pauses(
                    pass1_segments, audio, vocal_start, vocal_end, a_device,
                )
            except Exception as e:
                print(
                    f"[nightingale:LOG] wav2vec2-bert-2pass: pass 2 failed ({e}); "
                    f"using pass 1 (whisperx) timing only",
                    flush=True,
                )
                pass2_result = None

            segments = pass1_segments
            if pass2_result is not None:
                pass2_segments = _map_words_to_lines(pass2_result, clean_lines, line_spans, language, None)
                segments = wav2vec2_bert_2pass.merge_with_pass1(pass1_segments, pass2_segments)

            fit_words_to_vocals(segments, audio, active)
            progress(90, f"Alignment complete: {len(segments)} segments, lang={language}")
            if segments:
                print(f"[nightingale:LOG] First segment: '{segments[0]['text'][:100]}'", flush=True)
                print(f"[nightingale:LOG] Last segment: '{segments[-1]['text'][:100]}'", flush=True)
            return _lyrics_result(language, segments, None)
        print(
            f"[nightingale:LOG] wav2vec2-bert-2pass unsupported for language "
            f"'{language}'; falling back to whisperx path",
            flush=True,
        )

    if segments is None:
        try:
            segments = align_with_wav2vec2()
        except Exception as e:
            if not use_qwen or qwen_first or resources.is_memory_error(e):
                raise
            segments = align_with_qwen()
            if segments is None:
                raise
            print(f"[nightingale:LOG] wav2vec2 alignment failed ({e}); using Qwen's", flush=True)
        else:
            if unconfirmed is not None:
                line_windows = _windows_heard(clean_lines, unconfirmed, segments, duration_secs)
            if line_windows is not None and unconfirmed is not None:
                try:
                    with_qwen = align_windows_with_qwen() if use_qwen and enough_memory else None
                    segments = with_qwen or align_with_wav2vec2()
                except Exception as e:
                    line_windows = None
                    print(f"[nightingale:LOG] Keeping the whole-song alignment ({e})", flush=True)
            if use_qwen and enough_memory and line_windows is None:
                segments = _align_passages_qwen(
                    segments, clean_lines, line_spans, audio, language, pre_align_cleanup, active,
                ) or align_with_qwen() or segments

    fit_words_to_vocals(segments, audio, active)
    _finalize_fill_marks(segments)

    progress(90, f"Alignment complete: {len(segments)} segments, lang={language}")
    if segments:
        print(f"[nightingale:LOG] First segment: '{segments[0]['text'][:100]}'", flush=True)
        print(f"[nightingale:LOG] Last segment: '{segments[-1]['text'][:100]}'", flush=True)

    return _lyrics_result(language, segments, line_windows)


# The loudest half second of a vocal stem with a singer is far above this (RMS);
# without one (an MR), only what the separation let through is left.
NOBODY_SINGS_RMS = 0.01


def _nobody_sings(audio) -> bool:
    """Whether the vocal stem holds no voice at any time."""
    half = ALIGNMENT_SAMPLE_RATE // 2
    usable = len(audio) // half * half
    if not usable:
        return True
    power = np.mean(np.square(np.asarray(audio[:usable], dtype=np.float64)).reshape(-1, half), axis=1)
    return float(np.sqrt(power.max())) < NOBODY_SINGS_RMS


def _lines_on_lrc(lines: list[str], windows: list[tuple[float, float]], active) -> list[dict]:
    """Lines at their LRC times, words spread evenly: there is no voice to align to."""
    nothing = np.zeros_like(active)
    segments = []
    for text, window in zip(lines, windows):
        words = _fallback_line(text, window, nothing)
        segments.append({"text": text, "start": words[0]["start"], "end": words[-1]["end"], "words": words})
    return segments


# The first lines can be sung too quietly, or too briefly, to count as singing in
# detect_vocal_region. They are there when a voice sounds for this long, within
# this of where the LRC starts the first line.
OPENING_VOICE_SECONDS = 1.0
OPENING_LRC_SECONDS = 2.0


def _opening_start(vocal_start: float, first_line: float, active) -> float:
    """``vocal_start``, moved ahead to a first line sung before it.

    Only the LRC tells such a line from an ad-lib or a hum that is not in the
    lyrics, which would get the first line's words.
    """
    start = max(0.0, first_line - OPENING_LRC_SECONDS)
    lo, hi = int(start / VOICE_HOP_SECONDS), int((first_line + OPENING_LRC_SECONDS) / VOICE_HOP_SECONDS)
    if first_line >= vocal_start or active[lo:hi].sum() * VOICE_HOP_SECONDS < OPENING_VOICE_SECONDS:
        return vocal_start
    print(f"[nightingale:LOG] The first line is sung quietly: starting at {start:.1f}s", flush=True)
    return start


def _align_lyrics_wav2vec2(
    clean_lines: list[str],
    line_spans: list[list[tuple[int, int, str]]],
    audio,
    language: str,
    vocal_start: float,
    vocal_end: float,
    device: str,
    pre_align_cleanup=None,
    line_windows: list[tuple[float, float]] | None = None,
    active=None,
) -> list[dict]:
    """Align lyrics with a wav2vec2 CTC model and map the words back to lines."""
    line_token_pairs: list[list[tuple[str, str]]] | None = None
    if cjk.is_cjk(language):
        line_token_pairs = [
            cjk.tokenize_for_alignment(line, language, spans)
            for line, spans in zip(clean_lines, line_spans)
        ]
        cleaned_lines = ["".join(r for _, r in toks) for toks in line_token_pairs]
        full_text = "".join(cleaned_lines)
        segment_texts = cleaned_lines
        print(
            f"[nightingale:LOG] CJK alignment input: {len(full_text)} chars across "
            f"{sum(1 for c in cleaned_lines if c)} non-empty lines (lang={language}, "
            f"model={cjk.align_model_for(language) or 'default'})",
            flush=True,
        )
    else:
        full_text = " ".join(clean_lines)
        segment_texts = clean_lines

    if line_windows is not None:
        raw_segments = _window_segments(segment_texts, line_windows, len(audio) / ALIGNMENT_SAMPLE_RATE)
    else:
        raw_segments = [{"text": full_text, "start": vocal_start, "end": vocal_end}]

    align_result = align_with_fallback(
        raw_segments, audio, cjk.align_lang_code(language), device, pre_align_cleanup,
        model_name=cjk.align_model_for(language),
        return_chars=cjk.is_korean(language),
    )

    if cjk.is_cjk(language):
        return _map_chars_to_lines_cjk(
            align_result, clean_lines, line_token_pairs, line_spans, language, line_windows,
            active,
        )
    return _map_words_to_lines(
        align_result, clean_lines, line_spans, language, line_windows, active,
    )


def _lyrics_result(language: str, segments: list[dict], line_windows) -> dict:
    """The transcript of an alignment, recording how its timing was made.

    ``timing`` is ``"lrc_sync"`` when the words were aligned inside LRC line
    windows that fit the vocals, ``"ai"`` when the whole song was aligned
    (no LRC timings, LRC timings rejected by :mod:`lrc_sync`, or a backend
    that does not use windows). The app shows this in the song details.
    """
    for seg in segments:
        seg.pop("line", None)
    timing = "lrc_sync" if line_windows is not None else "ai"
    return {"language": language, "segments": segments, "source": "lyrics", "timing": timing}


# LRC line timestamps are often a little early or late (they are tapped in by
# hand, usually a beat after the singer starts), so each line is aligned
# against its window widened by these amounts.
WINDOW_PAD_BEFORE_SECONDS = 1.0
WINDOW_PAD_AFTER_SECONDS = 0.6
# Qwen takes the end of the line before for the start of this one when it hears
# it, so it gets less of it: this, and what qwen_align adds to every slice.
QWEN_WINDOW_PAD_BEFORE_SECONDS = 0.1
# A window runs until the next line, which after the last line before an
# interlude can be half a minute of no singing. The aligner only gets this
# much per sung syllable (and at least WINDOW_MIN_SECONDS) of it: less audio
# through the model, and less room to stretch the line over the break.
WINDOW_SECONDS_PER_UNIT = 1.0
WINDOW_MIN_SECONDS = 6.0


def _line_windows(raw, line_count: int) -> list[tuple[float, float]] | None:
    """Validate the lyrics file's optional per-line ``{start, end}`` windows.

    Returns ``None`` (plain whole-song alignment) when absent or malformed.
    """
    if raw is None:
        return None
    if not isinstance(raw, list) or len(raw) != line_count:
        print("[nightingale:LOG] Ignoring line timings: they don't match the lyric lines", flush=True)
        return None
    windows: list[tuple[float, float]] = []
    for window in raw:
        try:
            start, end = float(window["start"]), float(window["end"])
        except (TypeError, KeyError, ValueError):
            print("[nightingale:LOG] Ignoring line timings: malformed window", flush=True)
            return None
        if not (math.isfinite(start) and math.isfinite(end)) or start < 0 or end <= start:
            print("[nightingale:LOG] Ignoring line timings: invalid window", flush=True)
            return None
        windows.append((start, end))
    return windows


def _window_segments(
    texts: list[str], windows: list[tuple[float, float]], duration: float,
    pad_before: float = WINDOW_PAD_BEFORE_SECONDS,
) -> list[dict]:
    """One alignment segment per non-empty line, spanning its padded window
    (cut short when it runs far past what the line could take to sing)."""
    segments = []
    for text, (start, end) in zip(texts, windows):
        if not text:
            continue
        end = min(end, start + max(WINDOW_MIN_SECONDS, _units(text) * WINDOW_SECONDS_PER_UNIT))
        segments.append({
            "text": text,
            "start": round(max(0.0, start - pad_before), 3),
            "end": round(min(duration, end + WINDOW_PAD_AFTER_SECONDS), 3),
        })
    return segments


def _visible_len(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _segments_per_line(align_result: dict, texts: list[str]) -> list[list[dict]]:
    """Group the aligner's output segments by the line window they came from.

    Each non-empty line was sent as its own segment, but the aligner does not
    give back exactly one segment per input: WhisperX (and ``ctc_align``)
    split a segment into sentences at ``.``/``!``/``?``, so a line like
    "Oh! 사랑해" comes back as two. Matching outputs to lines by position then
    shifts every later line onto its neighbour's words. Output segments keep
    the input text (split at sentence ends, or whole when alignment failed),
    so they are handed to lines by cumulative non-space character count
    instead; empty lines (never sent) get no segments.
    """
    outputs = align_result.get("segments", [])
    grouped: list[list[dict]] = []
    pos = consumed = target = 0
    for text in texts:
        need = _visible_len(text or "")
        if need == 0:
            grouped.append([])
            continue
        target += need
        taken: list[dict] = []
        while pos < len(outputs) and consumed < target:
            taken.append(outputs[pos])
            consumed += _visible_len(str(outputs[pos].get("text", "")))
            pos += 1
        grouped.append(taken)
    return grouped


def _chars_per_window_line(
    align_result: dict, texts: list[str], counts: list[int],
) -> list[list[dict]]:
    """Aligned chars of each line when every line was its own alignment segment.

    A segment the aligner could not place comes back with no words, so lines
    are matched to output segments (see :func:`_segments_per_line`) instead
    of slicing a flat char stream, which would shift every later line.
    ``counts`` is each line's alignment-char count; a line whose segment
    failed gets no chars.
    """
    return [
        _collect_aligned({"segments": segs})[:count]
        for segs, count in zip(_segments_per_line(align_result, texts), counts)
    ]


# Lyric files often carry lines nobody sings: songwriter credits at the top
# (LRCLIB copies them from Korean music sites) and section labels. Aligned,
# they grab the intro or the first sung line's audio.
_CREDIT_LINE = re.compile(
    r"^\s*[\[(]?\s*(작사|작곡|편곡|노래|가수|프로듀서|lyrics?(\s+by)?|lyricist|music\s+by|"
    r"composed\s+by|composer|arranged\s+by|arranger|written\s+by|produced\s+by|producer|"
    r"作詞|作曲|編曲|作词|编曲|演唱)\s*[:：]",
    re.IGNORECASE,
)
_CREDIT_BY_LINE = re.compile(
    r"^\s*(lyrics|words|music|composed|arranged|written|produced)"
    r"(\s*(&|and|/|,)\s*(lyrics|words|music|composed|arranged|written|produced))*\s+by\s+\S",
    re.IGNORECASE,
)
# The same credits without a colon ("작곡 김이나", "작사/작곡 아이유"): only on a
# short line, the keyword followed by a name.
_CREDIT_NAME_LINE = re.compile(
    r"^\s*(작사|작곡|편곡|作詞|作曲|編曲|作词|编曲)(\s*[/,&·]\s*(작사|작곡|편곡|作詞|作曲|編曲|作词|编曲))*"
    r"\s+\S",
)
_CREDIT_NAME_MAX_CHARS = 40
# "아이유 (IU) - 밤편지": an "Artist - Title" header, among the first lines and
# stamped near 00:00 (a sung line that early with " - " in it is very rare).
_TITLE_LINE = re.compile(r"^(?=.{3,120}$)\S.*?\s[-–—]\s+\S.*$")
_TITLE_MAX_INDEX = 3
_TITLE_MAX_START_SECONDS = 1.0
# Lines starting within this of each other share a timestamp.
_SAME_START_SECONDS = 0.05
_PRIMARY_SCRIPT_SHARE = 0.2
_SECTION_WORDS = (
    r"(verse|chorus|pre-?chorus|post-?chorus|hook|pre-?hook|post-?hook|bridge|intro|outro|refrain|"
    r"interlude|instrumental|inst\.?|rap|rap\s+break|breakdown|spoken|narration|ad-?libs?|repeat|"
    r"간주|간주\s*중|전주|후주|후렴|브릿지|브리지|코러스|랩|나레이션|내레이션|애드리브|반복|도입부|"
    r"\d\s*절|副歌|主歌|间奏|说唱|念白)"
)
# "x2", "×2", "2x", "2번 반복", "반복", "repeat": the line (or label) is sung again.
_REPEAT_WORDS = r"([x×]\s*\d{1,2}|\d{1,2}\s*[x×]|\d{1,2}\s*(번|회)(\s*반복)?|반복|repeat)"
_SECTION_LABEL = re.compile(
    r"^\s*[*※]*\s*[\[(【]\s*" + _SECTION_WORDS
    + r"(\s*\d+)?(\s*" + _REPEAT_WORDS + r")?(\s*[:：-][^\])】]*)?\s*[\])】]\s*[*※]*\s*$",
    re.IGNORECASE,
)
# The same labels without brackets, alone on their line ("후렴", "Verse 1:",
# "* 후렴 반복 *"); never with lyrics after them.
_BARE_SECTION_LABEL = re.compile(
    r"^\s*[*※]*\s*" + _SECTION_WORDS + r"(\s*\d+)?\s*[:：]?(\s*" + _REPEAT_WORDS
    + r")?\s*[*※]*\s*$",
    re.IGNORECASE,
)
# A whole line in square brackets ("[정국]", "[RM, SUGA]"): a part or singer
# note, never sung (parentheses can hold sung backing vocals, brackets don't).
_BRACKETED_LINE = re.compile(r"^\s*[\[【][^\]】]*[\]】]\s*$")
# Such a note in front of the lyrics ("[RM] 사랑해", "(후렴) 너를"), taken off.
_LEADING_NOTE = re.compile(
    r"^\s*([\[【][^\]】]{1,30}[\]】]|[(（]\s*" + _SECTION_WORDS + r"(\s*\d+)?\s*[)）])\s*(?=\S)",
    re.IGNORECASE,
)
# A repeat mark after the lyrics ("사랑해 (x2)", "너를 ×2", "그대여 (2번 반복)"),
# taken off. Words ("반복", "repeat") only in brackets, so "Don't repeat" stays.
_TRAILING_REPEAT = re.compile(
    r"(^|\s)([\[(（]\s*" + _REPEAT_WORDS + r"\s*[\])）]|[x×]\s*\d{1,2}|\d{1,2}\s*[x×])\s*$",
    re.IGNORECASE,
)
# Credit lines in the longer forms music sites and NetEase copy from album
# booklets ("Mixed by : 고현정", "混音师：…", "Guitar : 홍준호"): the part before
# the colon is short and holds one of these.
_CREDIT_KEY_WORDS = (
    "작사", "작곡", "편곡", "프로듀서", "프로듀싱", "디렉팅", "믹싱", "마스터링", "레코딩", "랩메이킹",
    "作词", "作詞", "作曲", "编曲", "編曲", "制作", "製作", "监制", "混音", "录音", "和声", "和音",
    "吉他", "贝斯", "钢琴", "键盘", "弦乐", "母带", "出品", "发行", "企划", "统筹", "配唱",
    "lyricist", "composer", "arranger", "producer", "produced by", "written by", "mixed by",
    "mixing", "mastered by", "mastering", "recorded by", "recording", "engineer", "directed by",
    "rap making", "guitar", "bass", "piano", "keyboard", "drum", "strings", "synth", "programming",
)
_CREDIT_KEYS = {"词", "曲", "鼓", "op", "sp", "lyrics", "music", "vocal", "vocals"}
_CREDIT_KEY_MAX_CHARS = 16
# NetEase's copyright notice ("未经著作权人许可，不得翻唱、翻录或使用").
_NOTICE_LINE = re.compile(r"未经.{0,12}许可|不得.{0,6}翻唱|版权所有")
# HTML entities left in lyrics by the sites they were copied from ("&#39;", "&amp;").
_HTML_ENTITY = re.compile(r"&(#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")
# Emoji and pictographs (♥, ★, ♪, 💕): never sung, and no aligner model knows them.
_PICTOGRAPHS = re.compile(r"\s*[\u2600-\u27bf\u2b00-\u2bff\U0001f000-\U0001faff]+\s*")


def _is_credit_key(text: str) -> bool:
    cut = min((i for i in (text.find(":"), text.find("：")) if i >= 0), default=-1)
    if cut < 0:
        return False
    key = text[:cut].strip().strip("[]()").strip().lower()
    return bool(key) and len(key) <= _CREDIT_KEY_MAX_CHARS and (
        key in _CREDIT_KEYS or any(word in key for word in _CREDIT_KEY_WORDS)
    )


def _plain_text(line: str) -> str:
    """``line`` without what a lyrics site left in it that is not text: HTML
    entities decoded, zero-width and other invisible characters, emoji and
    pictographs taken out."""
    for _ in range(2):  # "&amp;#39;" was escaped twice
        unescaped = _HTML_ENTITY.sub(lambda m: html.unescape(m.group(0)), line)
        if unescaped == line:
            break
        line = unescaped
    line = "".join(
        ch for ch in line
        if unicodedata.category(ch) != "Cf" and not "\ufe00" <= ch <= "\ufe0f" and ch != "\u20e3"
    )
    return _PICTOGRAPHS.sub(" ", line).strip()


def _without_marks(text: str) -> str:
    """A sung line without a part note in front and a repeat mark after it."""
    text = _LEADING_NOTE.sub("", text, count=1)
    return _TRAILING_REPEAT.sub("", text, count=1).strip()


def _is_sung_line(text: str) -> bool:
    """False for credit lines, bare section labels and lines with no letters."""
    if not any(ch.isalnum() for ch in text):
        return False
    return not (
        _CREDIT_LINE.match(text) or _CREDIT_BY_LINE.match(text) or _SECTION_LABEL.match(text)
        or _BARE_SECTION_LABEL.match(text) or _BRACKETED_LINE.match(text)
        or _is_credit_key(text) or _NOTICE_LINE.search(text)
        or (len(text) <= _CREDIT_NAME_MAX_CHARS and _CREDIT_NAME_LINE.match(text))
    )


def _is_title_line(text: str, index: int, window: tuple[float, float] | None) -> bool:
    """A "Artist - Title" header at the top of the lyrics (LRCLIB copies it
    from Korean music sites, stamped 00:00): with timings, any of the first
    lines starting near 00:00; without, only the very first line."""
    if index >= _TITLE_MAX_INDEX or (window is None and index > 0):
        return False
    if window is not None and window[0] > _TITLE_MAX_START_SECONDS:
        return False
    return bool(_TITLE_LINE.match(text))


@dataclasses.dataclass
class CleanLyrics:
    """Lyric lines that are sung, see :func:`clean_lyric_lines`."""

    lines: list[str]
    spans: list[list[tuple[int, int, str]]]
    windows: list[tuple[float, float]] | None
    labels: int = 0
    duplicates: int = 0


def clean_lyric_lines(raw_lines, windows: list[tuple[float, float]] | None = None) -> CleanLyrics:
    """The lyric lines to align and show, with their note spans and windows.

    Drops lines nobody sings: an "Artist - Title" header near 00:00, credit
    lines, section labels. With line timings, of lines sharing one timestamp
    (an LRC carrying a translation or romanization under each line) only those
    in the song's own script are kept. Shared by alignment and the TJ
    transcript so both see the same lines.
    """
    texts: list[str] = []
    spans: list[list[tuple[int, int, str]]] = []
    kept_windows: list[tuple[float, float]] = []
    labels = 0
    for index, line in enumerate(raw_lines):
        raw = line if isinstance(line, str) else str(line)
        if not raw.strip():
            continue
        raw = _plain_text(raw)
        text, line_spans = cjk.parse_reading_markup(raw)
        window = windows[index] if windows is not None else None
        if not text or not _is_sung_line(text) or _is_title_line(text, index, window):
            labels += 1
            continue
        # "[RM] 사랑해 (x2)": the note and the mark are not sung either.
        text, line_spans = cjk.parse_reading_markup(_without_marks(raw))
        if not _is_sung_line(text):
            labels += 1
            continue
        texts.append(text)
        spans.append(line_spans)
        if window is not None:
            kept_windows.append(window)
    if windows is None:
        return CleanLyrics(texts, spans, None, labels)
    keep = _primary_script_lines(texts, kept_windows)
    return CleanLyrics(
        [texts[i] for i in keep], [spans[i] for i in keep], [kept_windows[i] for i in keep],
        labels, len(texts) - len(keep),
    )


def _script_counts(text: str) -> tuple[int, int, int]:
    """Letters in ``text``: (Hangul, kana/Han, other)."""
    hangul = cjk_count = other = 0
    for ch in text:
        if not ch.isalpha():
            continue
        c = ord(ch)
        if 0xAC00 <= c <= 0xD7AF or 0x1100 <= c <= 0x11FF or 0x3130 <= c <= 0x318F:
            hangul += 1
        elif 0x3040 <= c <= 0x30FF or 0x3400 <= c <= 0x9FFF:
            cjk_count += 1
        else:
            other += 1
    return hangul, cjk_count, other


def _primary_script_lines(texts: list[str], windows: list[tuple[float, float]]) -> list[int]:
    """Indices of the lines to keep where several share a start time.

    The song's script is Hangul or kana/Han when that makes up a fair share of
    all letters (Latin translations are wordier), else Latin. In a group of
    lines starting together, lines with much less of that script than the
    group's best are translations or romanizations; lines in the same script
    (a duet's two parts) are all kept.
    """
    totals = [sum(c) for c in zip(*(_script_counts(t) for t in texts))] or [0, 0, 0]
    letters = sum(totals)
    if letters and totals[0] >= _PRIMARY_SCRIPT_SHARE * letters:
        script = 0
    elif letters and totals[1] >= _PRIMARY_SCRIPT_SHARE * letters:
        script = 1
    else:
        script = 2

    def share(text: str) -> float:
        counts = _script_counts(text)
        return counts[script] / max(1, sum(counts))

    keep: list[int] = []
    i = 0
    while i < len(texts):
        j = i + 1
        while j < len(texts) and abs(windows[j][0] - windows[i][0]) <= _SAME_START_SECONDS:
            j += 1
        group = range(i, j)
        best = max(share(texts[k]) for k in group)
        keep.extend(k for k in group if j - i == 1 or share(texts[k]) >= 0.5 * best)
        i = j
    return keep


def _fit_lrc_windows(
    clean_lines: list[str],
    line_spans: list,
    line_windows: list[tuple[float, float]],
    active,
    duration: float,
):
    """Check LRC line windows against the vocals (see :mod:`lrc_sync`).

    Returns ``(lines, spans, windows)``: the windows shifted onto the audio,
    with lines outside the audio dropped, or ``windows=None`` (align the song
    without windows) when the LRC does not fit these vocals.
    """
    import lrc_sync

    fit = lrc_sync.fit_line_windows(line_windows, clean_lines, active, VOICE_HOP_SECONDS, duration)
    if fit.windows is None:
        print(
            f"[nightingale:LOG] Not using LRC line timings: {fit.reason}; aligning the whole song",
            flush=True,
        )
        return clean_lines, line_spans, None
    if fit.part_gain > lrc_sync.PART_GAIN_R:
        print(
            f"[nightingale:LOG] A part of the LRC ({fit.part_lines} lines) fits "
            f"{fit.part_shift:+.1f}s off (r={fit.part_r:.2f}), but worse than the whole song "
            f"(r={fit.r:.2f}): a repeated section, not another version; keeping the line timings",
            flush=True,
        )
    kept = [i for i, w in enumerate(fit.windows) if w is not None]
    if len(kept) < len(clean_lines):
        print(
            f"[nightingale:LOG] Dropped {len(clean_lines) - len(kept)} LRC lines that fall "
            f"outside the audio",
            flush=True,
        )
    print(
        f"[nightingale:LOG] LRC line timings fit the vocals (r={fit.r:.2f}, shift "
        f"{fit.shift:+.2f}s, tempo x{fit.scale:.4f}): aligning words within "
        f"{len(kept)} line windows",
        flush=True,
    )
    lines = [clean_lines[i] for i in kept]
    return (
        lines,
        [line_spans[i] for i in kept],
        _open_last_window(lines, [fit.windows[i] for i in kept], duration),
    )


def _windows_heard(
    clean_lines: list[str], windows: list[tuple[float, float]], segments: list[dict], duration: float,
) -> list[tuple[float, float]] | None:
    """The rejected LRC ``windows`` after all, moved to where most lines of the
    whole-song alignment (``segments``) are; ``None`` when they don't agree."""
    import lrc_sync

    placed = {}
    for line, segs in _by_line(segments).items():
        words = [w for seg in segs for w in seg["words"]]
        if not all(w.get("estimated") for w in words):
            placed[line] = words[0]["start"]
    moved = lrc_sync.follow_placed_lines(windows, placed, duration)
    if moved is None:
        return None
    offsets = [start - lrc_start for (start, _), (lrc_start, _) in zip(moved, windows)]
    print(
        f"[nightingale:LOG] Most lines were heard at their LRC line timings (shift "
        f"{min(offsets):+.2f}s to {max(offsets):+.2f}s): aligning words within them after all",
        flush=True,
    )
    return _open_last_window(clean_lines, moved, duration)


def _open_last_window(
    texts: list[str], windows: list[tuple[float, float]], duration: float,
) -> list[tuple[float, float]]:
    """Give the last line the room any line before a break gets.

    LRC gives the last line no end, so its window ends a few seconds after its
    stamp (4 s, ``lrc.rs``); a ballad's held last line outlasts that, and the
    aligner would squeeze every syllable into it. Its window runs as long as
    :func:`_window_segments` lets a line run (inside the audio).
    """
    if not windows:
        return windows
    last = max(start for start, _ in windows)
    out = []
    for text, (start, end) in zip(texts, windows):
        if start >= last - 1e-6:
            room = max(WINDOW_MIN_SECONDS, _units(text) * WINDOW_SECONDS_PER_UNIT)
            end = round(max(end, min(duration, start + room)), 3)
        out.append((start, end))
    return out


# A line nothing could be aligned in is spread over where it is sung, assuming
# about this long per sung syllable at most.
MAX_SECONDS_PER_UNIT = 0.6
EST_SECONDS_PER_UNIT = 0.3
# A line placed this long after the singing starts in its LRC window was missed
# there: on test songs that went for all such lines of wav2vec2 (52 of 703), and
# for all of Qwen's with at least QWEN_LATE_ESTIMATED of the words estimated.
LATE_LINE_SECONDS = 1.0
QWEN_LATE_ESTIMATED = 0.5
# A line with most of its time after its window was heard where the next one is
# sung: on test songs that went for all such lines of Qwen and all but one of
# wav2vec2's.
NEXT_LINE_SHARE = 0.5
NEXT_LINE_LATE_SECONDS = 0.3


def _units(text: str) -> int:
    import lrc_sync

    return lrc_sync.sung_units(text)


def _voiced_span(start: float, end: float, active) -> tuple[float, float]:
    """``[start, end]`` from where singing starts in it to where it stops (all
    of it when it is silent).

    A sliver of sound at an edge, cut off from the rest by a pause, is the end
    of the word before or the start of the next one.
    """
    hop = VOICE_HOP_SECONDS
    first = max(0, int(start / hop))
    last = min(len(active), int(math.ceil(end / hop))) if active is not None else 0
    pause = round(WORD_END_SILENCE_SECONDS / hop)
    runs: list[list[int]] = []
    for f in range(first, last):
        if active[f]:
            if runs and f - runs[-1][1] < pause:
                runs[-1][1] = f + 1
            else:
                runs.append([f, f + 1])
    if runs and runs[-1][1] == last and last - runs[-1][0] < pause:
        runs.pop()
    if runs and runs[0][0] == first and runs[0][1] - first < pause:
        runs.pop(0)
    if not runs:
        return start, end
    return max(start, runs[0][0] * hop), min(end, runs[-1][1] * hop)


def _estimated_span(start: float, end: float, units: int, active) -> tuple[float, float]:
    """Narrow ``[start, end]`` (a line's LRC window) to where it is likely sung.

    A window runs to the next line, so it often includes a pause or a whole
    interlude. The span starts and ends with the singing inside the window and
    lasts at most ``MAX_SECONDS_PER_UNIT`` per syllable.
    """
    lo, hi = _voiced_span(start, end, active)
    hi = min(hi, lo + max(0.5, units * MAX_SECONDS_PER_UNIT))
    if hi <= lo:
        hi = min(end, lo + max(0.5, units * EST_SECONDS_PER_UNIT))
    if hi <= lo:
        hi = lo + 0.1
    return round(lo, 3), round(hi, 3)


def _spread_words(words: list[str], start: float, end: float) -> list[dict]:
    """Estimated timings for ``words`` across ``[start, end]``, by syllable count."""
    weights = [_units(w) for w in words]
    total = sum(weights) or 1
    out: list[dict] = []
    t = start
    for w, n in zip(words, weights):
        e = t + (end - start) * n / total
        out.append({"word": w, "start": round(t, 3), "end": round(e, 3), "estimated": True})
        t = e
    return out


def _start_late_lines(
    segments: list[dict], line_windows: list[tuple[float, float]], active, min_estimated: float = 0.0,
) -> None:
    """Spread a line placed long after its LRC window opens over where that
    window is sung, when at least ``min_estimated`` of its words are estimates
    or most of the line lies after the window.

    An aligner that misses the start of a line crowds its words at the end of
    the window, or takes the same words of the next line, which the padded
    window holds. The LRC, which fits the lines around it, says when it starts.
    """
    for seg in segments:
        words = seg["words"]
        window = line_windows[seg["line"]]
        start, end = _estimated_span(*window, _units(seg["text"]), active)
        placed, placed_end = words[0]["start"], words[-1]["end"]
        late = placed - start
        guessed = sum(bool(w.get("estimated")) for w in words) >= min_estimated * len(words)
        past = placed_end - max(placed, window[1]) > NEXT_LINE_SHARE * (placed_end - placed)
        if late > LATE_LINE_SECONDS and guessed or late > NEXT_LINE_LATE_SECONDS and past:
            _respread_estimated(words, start, end)
            seg["start"], seg["end"] = words[0]["start"], words[-1]["end"]


def _fallback_line(line_text: str, window: tuple[float, float], active) -> list[dict]:
    """Estimated word timings for a line the aligner placed nothing in."""
    words = line_text.split() or [line_text]
    start, end = _estimated_span(window[0], window[1], _units(line_text), active)
    return _spread_words(words, start, end)


def _resolve_line_overlaps(segments: list[dict]) -> None:
    """Keep consecutive lines from overlapping, words included.

    Estimated words at the start of a line move after the previous line;
    otherwise the previous line's words end where the next line starts (CTC
    places onsets better than ends). Segment bounds follow their words.
    """
    for i in range(1, len(segments)):
        prev, cur = segments[i - 1], segments[i]
        pw, cw = prev.get("words") or [], cur.get("words") or []
        if not pw or not cw:
            continue
        prev_end = max(w["end"] for w in pw)
        if cw[0]["start"] >= prev_end:
            continue
        run = 0
        while run < len(cw) and cw[run].get("estimated"):
            run += 1
        if run:
            anchor = cw[run]["start"] if run < len(cw) else max(cw[run - 1]["end"], prev_end + 0.1 * run)
            if anchor > prev_end:
                cw[:run] = _respread(cw[:run], prev_end, anchor)
        if cw[0]["start"] < prev_end:
            _move_misplaced_lead(pw, cw, prev_end, _room_until(segments, i, prev_end))
        limit = cw[0]["start"]
        _fit_tail_before(pw, limit)
        for w in reversed(pw):
            if w["end"] <= limit and w["start"] <= limit:
                break
            w["end"] = round(min(w["end"], limit), 3)
            w["start"] = round(min(w["start"], w["end"]), 3)
            limit = w["start"]
        for seg in (prev, cur):
            seg["start"] = seg["words"][0]["start"]
            seg["end"] = max(seg["start"], seg["words"][-1]["end"])


def _room_until(segments: list[dict], i: int, prev_end: float) -> float:
    """Where line ``i``, moved after ``prev_end``, has to end: the lines placed
    before ``prev_end`` like it share the time up to the next line that is not."""
    units = []
    for seg in segments[i:]:
        words = seg.get("words")
        if not words:
            continue
        if units and words[0]["start"] >= prev_end:
            return prev_end + (words[0]["start"] - prev_end) * units[0] / sum(units)
        units.append(sum(_units(w["word"]) for w in words))
    return math.inf


def _fit_tail_before(pw: list[dict], limit: float) -> None:
    """Fit the previous line's words placed at or after ``limit`` (the next
    line's start) in just before it, as estimates.

    Cutting them at ``limit`` left them zero-length on the next line's start,
    so the colour jumped over them (fast rap lines aligned in overlapping
    windows). They take at most their estimated length before ``limit``: the
    time after the last word that starts before it, or else that word's
    second half, as :func:`_interpolate_missing` does for an untimed run.
    """
    k = len(pw)
    while k > 0 and pw[k - 1]["start"] >= limit:
        k -= 1
    if k == 0 or k == len(pw):
        return
    before = pw[k - 1]
    # (Almost) no time left after that word -- it ends on or just before
    # ``limit``, as when the next line starts on the same frame as these
    # words: take its second half, like _interpolate_missing.
    if limit - before["end"] >= 0.05 * (len(pw) - k):
        lo = before["end"]
    else:
        lo = before["start"] + (min(before["end"], limit) - before["start"]) / 2
        before["end"] = round(lo, 3)
    est = sum(_units(w["word"]) for w in pw[k:]) * EST_SECONDS_PER_UNIT
    _respread(pw[k:], max(lo, limit - est), limit)
    for w in pw[k:]:
        w["estimated"] = True


def _move_misplaced_lead(pw: list[dict], cw: list[dict], prev_end: float, until: float) -> None:
    """Move the next line's leading words after the previous line when they
    reach back over most of it.

    Ending the previous line where the next one starts is right for a small
    overlap (a held last word). But when the next line starts before the
    middle of the previous one -- typically a repeated line whose padded
    window also holds the previous line's singing, and which the aligner put
    there -- cutting would squash the whole previous line to nothing and move
    it earlier than it is sung. The next line's words that start inside the
    previous line are then spread after it instead, as estimates, up to the
    line after it (``until``): past that, in a fast song, each line would push
    the next one further, to the end of the song.
    """
    first = pw[0]["start"]
    if cw[0]["start"] >= first + 0.5 * (prev_end - first):
        return
    m = 0
    while m < len(cw) and cw[m]["start"] < prev_end:
        m += 1
    while m < len(cw) and cw[m]["start"] - prev_end < MIN_GAP_SECONDS_PER_UNIT * sum(
        _units(w["word"]) for w in cw[:m]
    ):
        m += 1
    if m < len(cw):
        end = cw[m]["start"]
    else:
        units = sum(_units(w["word"]) for w in cw)
        end = max(cw[-1]["end"], prev_end + units * EST_SECONDS_PER_UNIT)
        end = max(min(end, until), prev_end + units * MIN_GAP_SECONDS_PER_UNIT)
    _respread(cw[:m], prev_end, end)
    for w in cw[:m]:
        w["estimated"] = True


def _respread(entries: list[dict], start: float, end: float) -> list[dict]:
    spread = _spread_words([e["word"] for e in entries], start, end)
    for e, s in zip(entries, spread):
        e["start"], e["end"] = s["start"], s["end"]
        e.pop("_syl", None)
    return entries


def _piles(words: list[dict], units: list[int], end: float):
    """Runs of words the aligner piled up, as ``(first, last, stop)``.

    Qwen puts words it cannot place on one instant, whole lines of them in a
    long passage. A run is a word without length, or words with less time than
    anyone can sing them in before ``stop``, where the next one starts.
    """
    first = 0
    while first < len(words):
        start = words[first]["start"]
        last = first
        needed = 0.0
        while True:
            needed += units[last] * MIN_GAP_SECONDS_PER_UNIT
            last += 1
            stop = words[last]["start"] if last < len(words) else end
            if last == len(words) or stop - start >= needed:
                break
        if last - first > 1 or words[first]["end"] <= start:
            yield first, last, stop
        first = last


def spread_piled_words(words: list[dict], active, start: float, end: float) -> None:
    """Keep the words Qwen found for ``start``-``end`` inside it, and share the
    time up to the next placed word among piled ones, as estimates."""
    earliest = start
    for w in words:
        earliest = w["start"] = min(max(w["start"], earliest), end)
        w["end"] = min(max(w["end"], w["start"]), end)
    units = [_units(w["word"]) for w in words]
    piles = list(_piles(words, units, end))
    if piles and end - words[piles[-1][0]]["start"] < sum(units[piles[-1][0]:]) * MIN_GAP_SECONDS_PER_UNIT:
        first, _, _ = piles.pop()
        _spread_before(words, units, first, piles, active, start, end)
    for first, last, stop in piles:
        total = sum(units[first:last])
        lo, hi = _estimated_span(words[first]["start"], stop, total, active)
        if hi > stop or hi - lo < total * MIN_GAP_SECONDS_PER_UNIT:
            lo, hi = words[first]["start"], stop
        _respread_estimated(words[first:last], lo, hi)


def _spread_before(
    words: list[dict], units: list[int], first: int, piles: list, active, start: float, end: float,
) -> None:
    """Spread the words from ``first`` on over the last singing before ``end``.

    They start too late to be sung before it, so they share the time of the
    words before them, as many as it takes; ``piles`` among those are taken
    whole, and off the list.
    """
    def seconds(index: int) -> float:
        return sum(units[index:]) * MIN_GAP_SECONDS_PER_UNIT

    late = first
    while first > 0 and end - words[first]["start"] < seconds(first):
        first -= 1
        if piles and piles[-1][1] > first:
            first, _, _ = piles.pop()
    word = words[first]
    if first < late and word["end"] > word["start"] and end - word["end"] >= seconds(first + 1):
        start = word["end"]
        first += 1
    elif end - word["start"] >= seconds(first):
        start = word["start"]
    lo, hi = _voiced_span(start, end, active)
    lo = max(lo, hi - sum(units[first:]) * MAX_SECONDS_PER_UNIT)
    if hi - lo < seconds(first):
        lo, hi = start, end
    _respread_estimated(words[first:], lo, hi)


def _respread_estimated(entries: list[dict], start: float, end: float) -> None:
    for w in _respread(entries, start, end):
        w["estimated"] = True


def fit_words_to_vocals(segments: list[dict], audio, active) -> None:
    """End every word where the singer stops, and keep all of them inside the song."""
    _settle_word_ends(segments, audio, active)
    _trim_words_to_vocals(segments, audio)
    _keep_inside_song(segments, len(audio) / ALIGNMENT_SAMPLE_RATE, active)


def fit_lines_to_words(segments: list[dict]) -> None:
    for seg in segments:
        seg["start"] = seg["words"][0]["start"]
        seg["end"] = max(seg["start"], seg["words"][-1]["end"])


def _keep_inside_song(segments: list[dict], duration: float, active) -> None:
    """Move words timed after the end of the audio into the last singing."""
    words = [w for seg in segments for w in seg["words"]]
    late = next((i for i, w in enumerate(words) if w["start"] >= duration), None)
    if late is not None:
        for w in words[late:]:
            w["start"] = duration
        _spread_before(words, [_units(w["word"]) for w in words], late, [], active, 0.0, duration)
    for w in words:
        w["end"] = round(max(w["start"], min(w["end"], duration)), 3)
    fit_lines_to_words(segments)


# A vocal-stem pause at least this long ends a word; shorter dips are the
# closures of stop consonants (ㅂ, ㄷ, ㄱ, p, t, k) inside a sung word.
WORD_END_SILENCE_SECONDS = 0.15
# The most a word is held past its aligner end when the sound runs on to the
# next word without a pause: that long, it is the band left in the stem.
MAX_HELD_SECONDS = 3.0


def _settle_word_ends(segments: list[dict], audio, active=None) -> None:
    """End each word where the singer actually stops, from the vocal stem.

    The player fills a word's colour linearly from its start to its end, so the
    end decides how fast the colour moves. CTC aligners end a word right after
    its onset (the colour races ahead of a held note), and line-timed lyrics
    used to hold each word until the next one (the colour crawled through the
    pause after a line). Here a word ends at the first pause in the vocal stem
    after it starts sounding, or at the next word's start when the singing
    runs straight on. Words with no sound before the next word keep their
    aligner end. Starts are left alone: onsets are what CTC places best.
    """
    words = [
        w
        for seg in segments
        for w in (seg.get("words") or [])
        if w.get("start") is not None and w.get("end") is not None
    ]
    if not words:
        return
    if active is None:
        active = vocal_activity(audio)
    if not active.size or not active.any():
        return
    hop = VOICE_HOP_SECONDS
    frames = len(active)
    duration = len(audio) / ALIGNMENT_SAMPLE_RATE
    min_silence = max(1, round(WORD_END_SILENCE_SECONDS / hop))

    # silence_after[f]: first frame >= f that starts a pause of min_silence frames.
    silence_after = [frames] * (frames + 1)
    run = 0
    for f in range(frames - 1, -1, -1):
        run = run + 1 if not active[f] else 0
        silence_after[f] = f if run >= min_silence else silence_after[f + 1]

    changed = 0
    for index, word in enumerate(words):
        start, end = word["start"], word["end"]
        limit = words[index + 1]["start"] if index + 1 < len(words) else duration
        if limit <= start:
            continue
        # A Korean word's syllables are timed (``_syl``): it is still being
        # sung until its last syllable starts, so a pause before then (a
        # breath between 사랑 and 해) must not end it -- the colour would
        # reach the last syllable before it is sung. A syllable timed in silence
        # is not sung there.
        sung_from = max([start] + [
            t for t, _ in word.get("_syl") or ()
            if t < limit and active[int(t / hop):int(t / hop) + min_silence].any()
        ])
        first = int(sung_from / hop)
        last = min(frames, int(math.ceil(limit / hop)))
        voiced = next((f for f in range(first, last) if active[f]), None)
        if voiced is None:
            continue
        pause = silence_after[voiced]
        if pause >= last and voiced - first >= min_silence and voiced * hop >= end:
            # Timed just behind the singing: this sound is the next word's.
            continue
        sung_end = min(limit, pause * hop) if pause < last else min(limit, max(end, sung_from) + MAX_HELD_SECONDS)
        # A word starting on the last frame of the sound before it is not sung there.
        if sung_end - start < hop:
            continue
        sung_end = round(sung_end, 3)
        if sung_end != end:
            word["end"] = sung_end
            changed += 1

    for seg in segments:
        seg_words = seg.get("words") or []
        if seg_words and seg_words[-1].get("end") is not None:
            seg["end"] = max(seg["start"], seg_words[-1]["end"])
    if changed:
        print(f"[nightingale:LOG] Set {changed} word ends from the vocal stem", flush=True)


def _finalize_fill_marks(segments: list[dict]) -> None:
    """Turn absolute syllable knots into the ``fill`` curve the player reads.

    ``fill`` is a list of ``[time_fraction, fill_fraction]`` pairs relative to
    the word's final start/end, so tempo changes (which rescale start/end) keep
    it valid. Knots outside the final span are dropped.
    """
    for seg in segments:
        for word in seg.get("words") or []:
            marks = word.pop("_syl", None)
            start, end = word.get("start"), word.get("end")
            if not marks or start is None or end is None or end <= start:
                continue
            span = end - start
            curve: list[list[float]] = []
            for t, f in marks:
                frac = round((t - start) / span, 3)
                if frac < 0 or frac >= 1:
                    continue
                if curve and (frac <= curve[-1][0] or f < curve[-1][1]):
                    continue
                curve.append([frac, round(f, 3)])
            if any(f > 0 for _, f in curve):
                word["fill"] = curve


def _trim_words_to_vocals(segments: list[dict], audio) -> None:
    """Shrink words that span a long vocal silence to their longest sung part.

    Aligners fill instrumental breaks by stretching the neighbouring word across
    them (風 highlighted through a 40 s interlude). Words lying entirely inside a
    silence are left alone: there is no sung part to move them to.
    """
    gaps = silent_gaps(audio)
    if not gaps:
        return
    trimmed = 0
    for seg in segments:
        words = seg.get("words") or []
        for w in words:
            start, end = w.get("start"), w.get("end")
            if start is None or end is None:
                continue
            pieces: list[tuple[float, float]] = []
            cursor = start
            for g_start, g_end in gaps:
                if g_end <= cursor or g_start >= end:
                    continue
                if g_start > cursor:
                    pieces.append((cursor, g_start))
                cursor = max(cursor, g_end)
            if cursor < end:
                pieces.append((cursor, end))
            if not pieces or pieces == [(start, end)]:
                continue
            best_start, best_end = max(pieces, key=lambda p: p[1] - p[0])
            w["start"] = round(best_start, 3)
            w["end"] = round(best_end, 3)
            trimmed += 1
        if words:
            seg["start"] = words[0]["start"]
            seg["end"] = max(seg["start"], words[-1]["end"])
    if trimmed:
        print(f"[nightingale:LOG] Trimmed {trimmed} words stretched over vocal silences", flush=True)


def _normalize(word: str) -> str:
    return re.sub(r"[^\w]", "", word).lower()


def _collect_aligned(align_result: dict) -> list[dict]:
    """Extract every aligned word in input-text order, including NaN-timestamp ones.

    WhisperX iterates input characters in order and groups them by a
    monotonically-increasing word index, so the resulting word list preserves
    lyric order. Words the CTC backtrack could not place are emitted without
    "start"/"end" keys (whisperx/alignment.py l.343-350); we keep those in the
    stream as None-timestamp entries so the line-mapper can treat them as
    missing rather than silently consuming a later occurrence's timestamp.
    """
    out: list[dict] = []
    for seg in align_result.get("segments", []):
        words = [w for w in seg.get("words", []) if w.get("word", "").strip()]
        groups = _char_groups(seg, words)
        for index, w in enumerate(words):
            text = w["word"].strip()
            entry = {
                "word": text,
                "norm": _normalize(text),
                "start": w.get("start"),
                "end": w.get("end"),
                "score": w.get("score"),
            }
            if w.get("estimated"):
                entry["estimated"] = True
            if groups is not None:
                entry["chars"] = groups[index]
            out.append(entry)
    return out


def _char_groups(segment: dict, words: list[dict]) -> list[list[dict]] | None:
    """Split a segment's per-character timings into one group per word.

    Only present when alignment ran with char output. Returns ``None`` unless
    the space-separated groups spell exactly the segment's words.
    """
    chars = segment.get("chars")
    if not chars:
        return None
    groups: list[list[dict]] = []
    current: list[dict] = []
    for c in chars:
        if not str(c.get("char", "")).strip():
            if current:
                groups.append(current)
                current = []
            continue
        current.append(c)
    if current:
        groups.append(current)
    if len(groups) != len(words):
        return None
    for group, w in zip(groups, words):
        if "".join(c["char"] for c in group) != w["word"].strip():
            return None
    return groups


def _map_chars_to_lines_cjk(
    align_result: dict,
    original_lines: list[str],
    line_token_pairs: list[list[tuple[str, str]]],
    line_spans: list[list[tuple[int, int, str]]],
    language: str,
    line_windows: list[tuple[float, float]] | None = None,
    active=None,
) -> list[dict]:
    """Map per-character whisperx timestamps onto fugashi/jieba tokens.

    ``line_token_pairs[i]`` is the per-token (display_surface,
    alignment_text) decomposition of ``original_lines[i]``. The aligner saw
    the concatenation of every alignment_text and emitted one timed entry
    per char in input order; we slice that stream per line by the line's
    total alignment-char count, then reattribute char timings onto tokens
    using each token's alignment-text length (which may differ from the
    surface length, e.g. when surface=kanji and alignment=hiragana).
    """
    aligned = _collect_aligned(align_result)
    timed_count = sum(1 for a in aligned if a["start"] is not None and a["end"] is not None)
    print(
        f"[nightingale:LOG] CJK alignment: {len(aligned)} chars emitted "
        f"({timed_count} timed, {len(aligned) - timed_count} NaN)",
        flush=True,
    )

    segments: list[dict] = []
    cursor = 0
    skipped_empty = 0
    window_chars = (
        _chars_per_window_line(
            align_result,
            ["".join(r for _, r in pairs) for pairs in line_token_pairs],
            [sum(len(r) for _, r in pairs) for pairs in line_token_pairs],
        )
        if line_windows is not None
        else None
    )

    for index, (original, token_pairs, spans) in enumerate(
        zip(original_lines, line_token_pairs, line_spans)
    ):
        n = sum(len(r) for _, r in token_pairs)
        if n == 0:
            skipped_empty += 1
            continue

        if window_chars is not None:
            slice_chars = window_chars[index]
        else:
            slice_chars = aligned[cursor:cursor + n]
            cursor += len(slice_chars)

        if not token_pairs:
            continue
        surfaces = [s for s, _ in token_pairs]
        lengths = [len(r) for _, r in token_pairs]

        fb_start = next((c["start"] for c in slice_chars if c["start"] is not None), None)
        fb_end = next((c["end"] for c in reversed(slice_chars) if c["end"] is not None), None)
        if line_windows is not None and (fb_start is None or fb_end is None):
            # Nothing in this line aligned: spread it over where its LRC
            # window is sung.
            fb_start, fb_end = _estimated_span(
                *line_windows[index], _units(original), active,
            )

        entries = cjk.attribute_chars_to_tokens(
            surfaces, slice_chars,
            fallback_start=fb_start,
            fallback_end=fb_end,
            cleaned_lengths=lengths,
        )
        entries = cjk.merge_punct(entries)

        valid = [e for e in entries if e.get("start") is not None and e.get("end") is not None]
        if not valid:
            continue

        for e in valid:
            e["start"] = round(e["start"], 3)
            e["end"] = round(e["end"], 3)
            if e["end"] < e["start"]:
                e["end"] = e["start"]
            if "score" in e and e["score"] is not None:
                e["score"] = round(e["score"], 3)

        cjk.attach_reading(valid, language, line=original, spans=spans)

        seg_start = valid[0]["start"]
        seg_end = valid[-1]["end"]
        if seg_end < seg_start:
            seg_end = seg_start

        segments.append({
            "text": original,
            "start": seg_start,
            "end": seg_end,
            "words": valid,
            "line": index,
        })

    if line_windows is not None:
        _start_late_lines(segments, line_windows, active)
    _resolve_line_overlaps(segments)

    total_words = sum(len(s["words"]) for s in segments)
    print(
        f"[nightingale:LOG] CJK lyrics alignment: {len(segments)} lines, "
        f"{total_words} tokens ({skipped_empty} empty lines skipped)",
        flush=True,
    )

    return _split_long_segments(segments, joiner="")


def _split_long_segments(segments: list[dict], joiner: str = " ") -> list[dict]:
    MAX_WORDS_PER_LINE = 10
    out: list[dict] = []
    for seg in segments:
        words = seg["words"]
        if len(words) <= MAX_WORDS_PER_LINE:
            out.append(seg)
            continue
        for chunk in [words[i:i+MAX_WORDS_PER_LINE] for i in range(0, len(words), MAX_WORDS_PER_LINE)]:
            out.append({
                **seg,
                "text": joiner.join(w["word"] for w in chunk),
                "start": chunk[0]["start"],
                "end": chunk[-1]["end"],
                "words": chunk,
            })
    return out


def _run_qwen(raw_segments: list[dict], audio, language: str, pre_align_cleanup=None) -> list[dict] | None:
    """What Qwen3-ForcedAligner hears in every segment, or ``None`` when it cannot run."""
    import qwen_align

    try:
        return qwen_align.qwen_align_with_cpu_fallback(
            raw_segments, audio, language, pre_align_cleanup,
        )["segments"]
    except qwen_align.QwenUnsupportedError as e:
        print(f"[nightingale:LOG] Qwen aligner unsupported: {e}", flush=True)
        return None
    except Exception as e:
        print(f"[nightingale:LOG] Qwen aligner failed: {e}", flush=True)
        return None


def align_segments_qwen(
    raw_segments: list[dict], audio, language: str, pre_align_cleanup=None, active=None,
) -> list[dict] | None:
    """Align every segment with Qwen3-ForcedAligner, or ``None`` when it cannot.

    Each segment's words stay inside it, piled ones spread over the time it has
    for them, so a segment that went wrong never moves the next one.
    """
    segments = _run_qwen(raw_segments, audio, language, pre_align_cleanup)
    if segments is None:
        return None
    duration = len(audio) / ALIGNMENT_SAMPLE_RATE
    for raw, seg in zip(raw_segments, segments):
        spread_piled_words(seg["words"], active, raw["start"], min(raw["end"], duration))
    return segments


def _align_lyrics_qwen(
    clean_lines: list[str],
    line_spans: list[list[tuple[int, int, str]]],
    audio,
    language: str,
    vocal_start: float,
    vocal_end: float,
    pre_align_cleanup=None,
    line_windows: list[tuple[float, float]] | None = None,
    active=None,
) -> list[dict] | None:
    """Align lyrics with Qwen3-ForcedAligner and map tokens back to lines.

    Without LRC windows, the whole vocal region is aligned in one pass against
    the newline-joined lyrics and the flat token stream is sliced onto lines.
    With windows, each line is aligned independently so a failed line cannot
    shift later ones. Returns ``None`` on any qwen failure so the caller falls
    back to the wav2vec2 path.
    """
    if line_windows is not None:
        raw_segments = _window_segments(
            clean_lines, line_windows, len(audio) / ALIGNMENT_SAMPLE_RATE, QWEN_WINDOW_PAD_BEFORE_SECONDS,
        )
    else:
        full_text = "\n".join(clean_lines)
        raw_segments = [{"text": full_text, "start": vocal_start, "end": vocal_end}]
    aligned = align_segments_qwen(raw_segments, audio, language, pre_align_cleanup, active)
    if aligned is None:
        return None

    segments = _map_qwen_units_to_lines(
        {"segments": aligned}, clean_lines, line_spans, language, line_windows, active,
    )
    if not segments:
        return None

    total_words = sum(len(s["words"]) for s in segments)
    print(
        f"[nightingale:LOG] Qwen lyrics alignment: {len(segments)} lines, {total_words} tokens",
        flush=True,
    )
    return segments


# Over a few lines Qwen is the more precise aligner, over a whole song it loses
# its place and puts lines far from where they are sung. So wav2vec2 finds the
# lines first, and Qwen times them in passages of at most this length.
PASSAGE_SECONDS = 30.0
PASSAGE_PAD_SECONDS = 0.3
# Lines on each side of an interlude Qwen hears in one go to tell which side
# each of them is sung on, if that is no longer than SIDE_SECONDS.
SIDE_LINES = 3
SIDE_SECONDS = 120.0

# wav2vec2's syllable times are used for a word Qwen timed when the two start it
# within this of each other (on test songs six words in ten do).
SYLLABLE_AGREEMENT_SECONDS = 0.2


def _sung_spans(segments: list[dict], gaps: list[tuple[float, float]]) -> dict[int, tuple[float, float]]:
    """Where every line wav2vec2 placed is sung, as ``{line: (start, end)}``.

    wav2vec2 can leave a part of a line on the other side of an interlude
    (``gaps``). The line is sung on the side with most of its syllables.
    """
    spans: dict[int, tuple[float, float]] = {}
    for line, segs in _by_line(segments).items():
        words = [w for seg in segs for w in seg["words"] if not w.get("estimated")]
        if not words:
            continue
        start, end = words[0]["start"], words[-1]["end"]
        needed = sum(_units(w["word"]) for w in words) * MIN_GAP_SECONDS_PER_UNIT
        onsets = [t for w in words for t, _ in w.get("_syl") or [(w["start"], 0.0)]]
        for gap_start, gap_end in gaps:
            if end <= gap_start or start >= gap_end:
                continue
            if statistics.median(onsets) < (gap_start + gap_end) / 2:
                end = min(end, max(gap_start, start + needed))
            else:
                start = max(start, min(gap_end, end - needed))
        spans[line] = start, end
    return spans


def _settle_sides(
    spans: dict[int, tuple[float, float]], gaps: list[tuple[float, float]], clean_lines: list[str],
    audio, language: str, pre_align_cleanup=None,
) -> bool:
    """Move the lines in ``spans`` to the side of an interlude (``gaps``) they are sung on.

    wav2vec2 can put the last line before an interlude after it, or the first
    one after it before. Qwen, hearing the lines on both sides in one go, often
    knows better. But when it moves more than that one line, or one into the
    singing of the lines already there, it is mostly wrong, and the lines stay.
    ``False`` when Qwen cannot run.
    """
    placed = sorted(spans)
    duration = len(audio) / ALIGNMENT_SAMPLE_RATE
    around = []
    windows = []
    for start, end in gaps:
        split = sum(spans[line][0] < (start + end) / 2 for line in placed)
        if not 0 < split < len(placed):
            continue
        lines = placed[max(0, split - SIDE_LINES):split + SIDE_LINES]
        window = {
            "text": "\n".join(clean_lines[lines[0]:lines[-1] + 1]),
            "start": max(0.0, spans[lines[0]][0] - PASSAGE_PAD_SECONDS),
            "end": min(duration, spans[lines[-1]][1] + PASSAGE_PAD_SECONDS),
        }
        if window["end"] - window["start"] <= SIDE_SECONDS:
            around.append((start, end, lines))
            windows.append(window)
    if not windows:
        return True
    heard = _run_qwen(windows, audio, language, pre_align_cleanup)
    if heard is None:
        return False
    for (start, end, lines), result in zip(around, heard):
        texts = clean_lines[lines[0]:lines[-1] + 1]
        middle = (start + end) / 2
        placed_before = dict(spans)
        moved = 0
        for index, segs in _by_line(
            _map_qwen_units_to_lines({"segments": [result]}, texts, [[] for _ in texts], language)
        ).items():
            line = lines[0] + index
            words = [w for seg in segs for w in seg["words"]]
            # Qwen can leave a word of the line at the edge of the other side; of
            # two words, the one further into the singing counts.
            before = statistics.median(w["start"] for w in words) < middle
            if line not in spans or before == (spans[line][0] < middle):
                continue
            side, limit = (min, start) if before else (max, end)
            spans[line] = side(words[0]["start"], limit), side(words[-1]["end"], limit)
            moved += 1
        if not moved:
            continue
        starts = [spans[line][0] for line in lines]
        if moved > 1 or starts != sorted(starts):
            spans.update(placed_before)
            continue
        print(f"[nightingale:LOG] Moved a line over the pause {start:.1f}-{end:.1f}s", flush=True)
        # The singing next to the pause belongs to the lines that are now there.
        last = max((line for line in lines if spans[line][0] < middle), default=None)
        first = min((line for line in lines if spans[line][0] >= middle), default=None)
        if last is not None:
            spans[last] = min(spans[last][0], start), start
        if first is not None:
            spans[first] = end, max(spans[first][1], end)
    return True


def _passages(
    spans: dict[int, tuple[float, float]], line_count: int, duration: float,
) -> list[tuple[int, int, float, float]]:
    """Cut the song at its widest gaps between lines, as ``(first, last, start, end)``.

    Lines without a span go with the one before them. Empty when no line has one.
    """
    placed = sorted(spans)
    starts = [spans[line][0] for line in placed] + [duration]
    ends = [0.0] + [spans[line][1] for line in placed]
    # Each passage takes a little of the pauses around it, and all of a pause
    # that lines without a place are sung in.
    first_lines = [0] + placed[1:] + [line_count]
    froms = [s - min(PASSAGE_PAD_SECONDS, max(0.0, s - e) / 2) for s, e in zip(starts, ends)]
    if placed and placed[0] > 0:
        froms[0] = 0.0
    passages: list[tuple[int, int, float, float]] = []
    first = 0
    while first < len(placed):
        last = first + 1
        while last < len(placed) and ends[last + 1] - starts[first] <= PASSAGE_SECONDS:
            last += 1
        if last < len(placed):
            last = max(range(first + 1, last + 1), key=lambda i: (starts[i] - ends[i], i))
        until = froms[last]
        if first_lines[last] == placed[last - 1] + 1:
            until = min(until, ends[last] + PASSAGE_PAD_SECONDS)
        passages.append((first_lines[first], first_lines[last], froms[first], until))
        first = last
    return passages


def _align_passages_qwen(
    segments: list[dict],
    clean_lines: list[str],
    line_spans: list[list[tuple[int, int, str]]],
    audio,
    language: str,
    pre_align_cleanup=None,
    active=None,
) -> list[dict] | None:
    """Time the lines wav2vec2 placed (``segments``) again with Qwen, passage by
    passage. ``None`` when wav2vec2 placed no line to cut the song at.
    """
    _settle_word_ends(segments, audio, active)
    gaps = silent_gaps(audio)
    spans = _sung_spans(segments, gaps)
    if not spans:
        return None
    settled = _settle_sides(spans, gaps, clean_lines, audio, language, pre_align_cleanup)
    passages = _passages(spans, len(clean_lines), len(audio) / ALIGNMENT_SAMPLE_RATE)
    aligned = settled and align_segments_qwen(
        [
            {"text": "\n".join(clean_lines[first:last]), "start": start, "end": end}
            for first, last, start, end in passages
        ],
        audio, language, pre_align_cleanup, active,
    )
    if not aligned:
        print("[nightingale:LOG] Keeping the wav2vec2 timing", flush=True)
        return segments
    placed = _by_line(segments)
    out: list[dict] = []
    for (first, last, start, end), result in zip(passages, aligned):
        timed = _map_qwen_units_to_lines(
            {"segments": [result]}, clean_lines[first:last], line_spans[first:last], language,
        )
        for seg in timed:
            seg["line"] += first
        lines = _by_line(timed)
        _keep_syllables(lines, placed)
        out.extend(_fill_piled_lines(
            lines, {n: placed[n] for n in range(first, last) if n in placed}, start, end,
        ))
    _resolve_line_overlaps(out)
    print(f"[nightingale:LOG] Qwen aligned {len(passages)} passages", flush=True)
    return out


def _by_line(segments: list[dict]) -> dict[int, list[dict]]:
    """The segments of every line (a long line is several)."""
    lines: dict[int, list[dict]] = {}
    for seg in segments:
        lines.setdefault(seg["line"], []).append(seg)
    return lines


def _keep_syllables(timed: dict[int, list[dict]], placed: dict[int, list[dict]]) -> None:
    """Give Qwen's Korean words (``timed``) the syllable times wav2vec2 heard
    (``placed``) where the two agree on when the word is sung. Qwen times whole
    words only."""
    for line in timed.keys() & placed.keys():
        words, heard = (
            [w for seg in lines[line] for w in seg["words"]] for lines in (timed, placed)
        )
        if [w["word"] for w in words] != [w["word"] for w in heard]:
            continue
        for word, other in zip(words, heard):
            # The first syllable starts with the word, when Qwen says.
            later = [(t, fill) for t, fill in other.get("_syl") or () if fill > 0]
            if (
                later
                and not word.get("estimated")
                and abs(word["start"] - other["start"]) <= SYLLABLE_AGREEMENT_SECONDS
                and word["start"] < later[0][0]
                and later[-1][0] < word["end"]
            ):
                word["_syl"] = later


def _check_with_wav2vec2(
    segments: list[dict],
    clean_lines: list[str],
    line_spans: list[list[tuple[int, int, str]]],
    line_windows: list[tuple[float, float]],
    audio,
    language: str,
    device: str,
    pre_align_cleanup,
    active,
) -> list[dict]:
    """The lines Qwen timed within their windows (``segments``), with what
    wav2vec2 hears in the same windows: the syllables of Korean words, and the
    lines Qwen piled up."""
    timed = _by_line(segments)
    if not cjk.is_korean(language) and not any(_is_piled(line) for line in timed.values()):
        return segments
    duration = len(audio) / ALIGNMENT_SAMPLE_RATE
    try:
        placed = _by_line(_align_lyrics_wav2vec2(
            clean_lines, line_spans, audio, language, 0.0, duration, device, pre_align_cleanup, line_windows, active,
        ))
    except Exception as e:
        print(f"[nightingale:LOG] wav2vec2 alignment failed ({e}); Qwen's timing alone", flush=True)
        return segments
    _keep_syllables(timed, placed)
    return _fill_piled_lines(
        timed, {n: line for n, line in placed.items() if n in timed}, 0.0, duration, WINDOW_SECONDS_PER_UNIT,
    )


def _fill_piled_lines(
    timed: dict[int, list[dict]], placed: dict[int, list[dict]], start: float, end: float,
    seconds_per_unit: float = MAX_SECONDS_PER_UNIT,
) -> list[dict]:
    """The segments of a passage: Qwen's (``timed``), with wav2vec2's (``placed``)
    for lines Qwen piled up, where these fit between the lines around them.

    All of them are wav2vec2's when Qwen lost a line.
    """
    if placed.keys() - timed.keys():
        return [seg for segs in placed.values() for seg in segs]
    out: list[dict] = []
    for piled, run in itertools.groupby(sorted(timed), key=lambda n: _is_piled(timed[n])):
        lines = list(run)
        if piled and all(n in placed for n in lines):
            following = timed.get(lines[-1] + 1)
            before = out[-1]["words"][-1] if out else None
            limit = following[0]["start"] if following else end
            if _fits([placed[n] for n in lines], before["start"] if before else start, limit, seconds_per_unit):
                out.extend(seg for n in lines for seg in placed[n])
                if before:
                    before["end"] = min(before["end"], placed[lines[0]][0]["start"])
                last = out[-1]["words"][-1]
                last["end"] = min(last["end"], limit)
                continue
        out.extend(seg for n in lines for seg in timed[n])
    return out


def _is_piled(line: list[dict]) -> bool:
    return all(w.get("estimated") for seg in line for w in seg["words"])


def _fits(lines: list[list[dict]], start: float, end: float, seconds_per_unit: float) -> bool:
    """Whether ``lines`` were each placed in one go (``seconds_per_unit`` per
    syllable at most), after ``start`` and with room to sing them before ``end``."""
    for line, following in zip(lines, [*lines[1:], None]):
        words = [w for seg in line for w in seg["words"]]
        units = sum(_units(w["word"]) for w in words)
        first = words[0]["start"]
        limit = following[0]["start"] if following else end
        if (
            any(w.get("estimated") for w in words)
            or first <= start
            or limit - first < units * MIN_GAP_SECONDS_PER_UNIT
            or words[-1]["start"] >= limit
            or words[-1]["end"] - first > units * seconds_per_unit
        ):
            return False
        start = first
    return True


def _map_qwen_units_to_lines(
    align_result: dict,
    clean_lines: list[str],
    line_spans: list[list[tuple[int, int, str]]],
    language: str,
    line_windows: list[tuple[float, float]] | None = None,
    active=None,
) -> list[dict]:
    """Map Qwen's timed-token stream onto lyric lines.

    With LRC windows, output segments map directly to their source lines.
    Otherwise, token surfaces concatenate to each line's kept content, so a
    running kept-char counter attributes tokens without normalized-text matching.
    Readings are attached per line for CJK/Korean.

    Qwen's tokenizer can merge the last word of a line with the first of the next
    (金の塔 / 北の丘 -> "塔北"), so such units are split at the line boundary
    first, and the counter is cumulative so any leftover mismatch stays local
    instead of shifting every following line.
    """
    line_lens = [cjk.qwen_kept_len(line) for line in clean_lines]
    window_units = (
        [
            _collect_aligned({"segments": [segment]})
            for segment in align_result.get("segments", [])
        ]
        if line_windows is not None
        else None
    )
    units = (
        []
        if window_units is not None
        else _split_units_at_boundaries(
            _collect_aligned(align_result),
            set(itertools.accumulate(line_lens)),
        )
    )
    segments: list[dict] = []
    cursor = 0
    consumed = 0
    target = 0

    for index, (line_text, spans, need) in enumerate(zip(clean_lines, line_spans, line_lens)):
        if need == 0:
            continue
        target += need

        if window_units is not None:
            taken = window_units[index] if index < len(window_units) else []
        else:
            taken: list[dict] = []
            while cursor < len(units) and consumed < target:
                u = units[cursor]
                cursor += 1
                taken.append(u)
                consumed += cjk.qwen_kept_len(u["word"])

        words: list[dict] = []
        for u in taken:
            if u["start"] is None or u["end"] is None:
                continue
            entry = {"word": u["word"], "start": round(u["start"], 3), "end": round(u["end"], 3)}
            if entry["end"] < entry["start"]:
                entry["end"] = entry["start"]
            if u["score"] is not None:
                entry["score"] = round(u["score"], 3)
            if u.get("estimated"):
                entry["estimated"] = True
            words.append(entry)

        if not words and line_windows is not None:
            words = _fallback_line(line_text, line_windows[index], active)
        if not words:
            continue

        if cjk.is_supported_lang(language) or spans:
            cjk.attach_reading(words, language, line=line_text, spans=spans)

        seg_start = words[0]["start"]
        seg_end = words[-1]["end"]
        if seg_end < seg_start:
            seg_end = seg_start

        segments.append({
            "text": line_text,
            "start": seg_start,
            "end": seg_end,
            "words": words,
            "line": index,
        })

    if line_windows is not None:
        _start_late_lines(segments, line_windows, active, QWEN_LATE_ESTIMATED)
    _resolve_line_overlaps(segments)

    joiner = "" if cjk.is_cjk(language) else " "
    return _split_long_segments(segments, joiner=joiner)


def _split_units_at_boundaries(units: list[dict], boundaries: set[int]) -> list[dict]:
    """Split units whose kept chars straddle a cumulative line boundary.

    Each piece keeps its share of the unit's time span, proportional to its
    kept-char count.
    """
    out: list[dict] = []
    consumed = 0
    for u in units:
        n = cjk.qwen_kept_len(u["word"])
        cuts = sorted(b - consumed for b in boundaries if consumed < b < consumed + n)
        consumed += n
        if not cuts:
            out.append(u)
            continue

        pieces: list[str] = []
        current = ""
        kept = 0
        for ch in u["word"]:
            current += ch
            kept += cjk.qwen_kept_len(ch)
            if cuts and kept == cuts[0]:
                pieces.append(current)
                current = ""
                cuts.pop(0)
        if current:
            pieces.append(current)

        timed = u["start"] is not None and u["end"] is not None
        offset = 0
        for piece in pieces:
            k = cjk.qwen_kept_len(piece)
            part = dict(u, word=piece, norm=_normalize(piece))
            if timed:
                span = u["end"] - u["start"]
                part["start"] = u["start"] + span * offset / n
                part["end"] = u["start"] + span * (offset + k) / n
            offset += k
            out.append(part)
    return out


def _map_words_to_lines(
    align_result: dict,
    clean_lines: list[str],
    line_spans: list[list[tuple[int, int, str]]],
    language: str,
    line_windows: list[tuple[float, float]] | None = None,
    active=None,
) -> list[dict]:
    """Map aligned word timestamps back to original lyric lines.

    Without LRC windows, walks the aligned stream with a single forward cursor
    and bounded lookahead. With windows, each line only searches its own output
    segments so a failed line cannot consume a later line's timestamps.

    Words the aligner could not place are spread between their timed
    neighbours; a line with nothing placed is spread over where its window is
    sung, or (without windows) over the gap its neighbours leave for it.
    """
    aligned = _collect_aligned(align_result)
    timed_count = sum(1 for a in aligned if a["start"] is not None and a["end"] is not None)
    print(
        f"[nightingale:LOG] Final alignment: {len(aligned)} words emitted "
        f"({timed_count} timed, {len(aligned) - timed_count} NaN)",
        flush=True,
    )

    LOOKAHEAD = 6
    ai = 0
    window_words = (
        [_collect_aligned({"segments": segs}) for segs in _segments_per_line(align_result, clean_lines)]
        if line_windows is not None
        else None
    )
    # One entry per line: its timed words, or None when nothing was placed.
    placed: list[list[dict] | None] = []
    missed_lyric_words = 0
    interpolated_drops = 0

    for index, (line_text, spans) in enumerate(zip(clean_lines, line_spans)):
        candidates = (
            window_words[index]
            if window_words is not None and index < len(window_words)
            else ([] if window_words is not None else aligned)
        )
        line_ai = 0 if window_words is not None else ai
        word_entries = []
        for word_text in line_text.split():
            target = _normalize(word_text)
            matched = -1
            if target:
                limit = min(line_ai + LOOKAHEAD, len(candidates))
                for k in range(line_ai, limit):
                    if candidates[k]["norm"] == target:
                        matched = k
                        break

            if matched >= 0:
                a = candidates[matched]
                line_ai = matched + 1
                if a["start"] is not None and a["end"] is not None:
                    entry = {
                        "word": word_text,
                        "start": round(a["start"], 3),
                        "end": round(a["end"], 3),
                    }
                    if a["score"] is not None:
                        entry["score"] = round(a["score"], 3)
                    if cjk.is_korean(language) and a.get("chars") and a["word"] == word_text:
                        marks = cjk.syllable_fill_marks(word_text, a["chars"])
                        if marks:
                            entry["_syl"] = marks
                else:
                    entry = {"word": word_text, "start": None, "end": None, "estimated": True}
                    interpolated_drops += 1
            else:
                entry = {"word": word_text, "start": None, "end": None, "estimated": True}
                missed_lyric_words += 1
            word_entries.append(entry)

        if window_words is None:
            ai = line_ai
        # The line was aligned in its window widened by WINDOW_PAD_BEFORE_SECONDS
        # (LRC stamps are often a beat late), so its first timed word can start
        # before the stamp; clamping leading untimed words to the stamp itself
        # then squashed them to zero length on that word's start.
        bounds = (
            (line_windows[index][0] - WINDOW_PAD_BEFORE_SECONDS, line_windows[index][1])
            if line_windows is not None
            else (None, None)
        )
        _interpolate_missing(word_entries, *bounds)

        valid_words = [e for e in word_entries if e["start"] is not None]
        if not valid_words and line_windows is not None:
            valid_words = _fallback_line(line_text, line_windows[index], active)
        placed.append(valid_words or None)

    estimated_lines = _place_unaligned_lines(placed, clean_lines, active)

    segments = []
    for index, (line_text, spans, valid_words) in enumerate(zip(clean_lines, line_spans, placed)):
        if not valid_words:
            continue
        if cjk.is_supported_lang(language) or spans:
            cjk.attach_reading(valid_words, language, line=line_text, spans=spans)

        seg_start = valid_words[0]["start"]
        seg_end = valid_words[-1]["end"]
        if seg_end < seg_start:
            seg_end = seg_start

        segments.append({
            "text": line_text,
            "start": seg_start,
            "end": seg_end,
            "words": valid_words,
            "line": index,
        })

    if line_windows is not None:
        _start_late_lines(segments, line_windows, active)
    _resolve_line_overlaps(segments)

    total_words = sum(len(s["words"]) for s in segments)
    print(
        f"[nightingale:LOG] Lyrics alignment: {len(segments)} lines preserved, "
        f"{total_words} words ({interpolated_drops} interpolated from NaN, "
        f"{missed_lyric_words} unmatched lyric words, {estimated_lines} whole lines estimated)",
        flush=True,
    )

    return _split_long_segments(segments, joiner=" ")


# A whole unaligned line is only placed in a gap at least this long per syllable
# (shorter gaps can't hold it; the line is then left out as before).
MIN_GAP_SECONDS_PER_UNIT = 0.08


def _place_unaligned_lines(placed: list, clean_lines: list[str], active) -> int:
    """Give lines with no aligned word estimated timings between their neighbours.

    Without LRC windows a line can come back with nothing placed (every word
    unmatched or untimed). Dropping it hides a sung line, so runs of such
    lines share the gap between the previous placed line's end and the next
    one's start, narrowed to where the vocals sound. Returns how many lines
    were placed this way.
    """
    count = 0
    i = 0
    while i < len(placed):
        if placed[i]:
            i += 1
            continue
        j = i
        while j < len(placed) and not placed[j]:
            j += 1
        prev_end = placed[i - 1][-1]["end"] if i > 0 else None
        next_start = placed[j][0]["start"] if j < len(placed) else None
        run_lines = clean_lines[i:j]
        units = sum(_units(t) for t in run_lines)
        if prev_end is None and next_start is not None:
            prev_end = max(0.0, next_start - units * EST_SECONDS_PER_UNIT)
        if next_start is None and prev_end is not None:
            next_start = prev_end + units * EST_SECONDS_PER_UNIT
        if prev_end is None or next_start is None or next_start - prev_end < units * MIN_GAP_SECONDS_PER_UNIT:
            i = j
            continue
        lo, hi = _estimated_span(prev_end, next_start, units, active)
        weights = [_units(t) for t in run_lines]
        t = lo
        for k, (text, n) in enumerate(zip(run_lines, weights)):
            e = t + (hi - lo) * n / sum(weights)
            placed[i + k] = _spread_words(text.split() or [text], t, e)
            t = e
            count += 1
        i = j
    return count


def _interpolate_missing(word_entries: list[dict], lo: float | None = None, hi: float | None = None):
    """Fill in timestamps for words the aligner couldn't place, using neighbors.

    A run of unplaced words between two timed words shares the gap between
    them by syllable count; when there is (almost) no gap, the run takes the
    second half of the previous word, which the aligner most likely stretched
    over it. Runs before the first or after the last timed word extend outward
    by an estimated length, within ``lo``/``hi`` (the line's window) when given.
    """
    n = len(word_entries)
    timed = [i for i, e in enumerate(word_entries) if e["start"] is not None]
    if not timed or len(timed) == n:
        return

    i = 0
    while i < n:
        if word_entries[i]["start"] is not None:
            i += 1
            continue
        j = i
        while j < n and word_entries[j]["start"] is None:
            j += 1
        run = word_entries[i:j]
        est = sum(_units(e["word"]) for e in run) * EST_SECONDS_PER_UNIT
        prev = word_entries[i - 1] if i > 0 else None
        nxt = word_entries[j] if j < n else None
        if prev is not None and nxt is not None:
            start, end = prev["end"], nxt["start"]
            if end - start < 0.05 * len(run):
                start = prev["start"] + max(0.0, prev["end"] - prev["start"]) / 2
                end = max(start, nxt["start"])
                prev["end"] = round(start, 3)
                prev.pop("_syl", None)
        elif nxt is not None:
            end = nxt["start"]
            start = end - est
            if lo is not None:
                start = max(start, min(lo, end))
            start = max(0.0, start)
        else:
            start = prev["end"]
            end = start + est
            if hi is not None:
                end = min(end, max(hi, start))
        for e, s in zip(run, _spread_words([e["word"] for e in run], start, end)):
            e["start"], e["end"] = s["start"], s["end"]
        i = j
