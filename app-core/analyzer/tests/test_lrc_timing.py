"""Tests for LRC line timings: fitting them to the vocals, mapping windowed
alignment output back to lines, and the estimated fallbacks.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``. Only
numpy is needed; whisperx and the aligners are replaced by fakes.
"""

import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import load, stubbed  # noqa: E402

# align imports the GPU/Whisper helpers at module level: give it fakes.
align = load("align", fakes={"gpu": {}, "language": {}, "whisper_compat": {}})

import lrc_sync  # noqa: E402
from audio import ALIGNMENT_SAMPLE_RATE as SR, VOICE_HOP_SECONDS as HOP, vocal_activity  # noqa: E402

SYLLABLES = "가나다라마바사아자차카타파하고노도로모보소오조초코토포호"


def make_song(seed=1, n=40, intro=14.0, breaks=(11, 27)):
    """Synthetic lyric lines: LRC windows, texts and where each line is sung."""
    rng = np.random.default_rng(seed)
    t = intro
    windows, texts, sung = [], [], []
    for i in range(n):
        words = [
            "".join(rng.choice(list(SYLLABLES), int(rng.integers(2, 5))))
            for _ in range(int(rng.integers(2, 4)))
        ]
        text = " ".join(words)
        syl = sum(len(w) for w in words)
        dur = syl * rng.uniform(0.25, 0.4)
        texts.append(text)
        sung.append((t, t + dur))
        gap = 18.0 if i in breaks else rng.uniform(0.3, 1.5)
        windows.append((t, t + dur + gap))
        t = t + dur + gap
    return windows, texts, sung, t + 8.0


def activity(sung, duration, shift=0.0, scale=1.0, noise=0.03, seed=2):
    rng = np.random.default_rng(seed)
    frames = int(duration / HOP)
    a = rng.random(frames) < noise
    for s, e in sung:
        f0, f1 = int((s * scale + shift) / HOP), min(frames, int((e * scale + shift) / HOP))
        a[max(0, f0):f1] = True
        a[max(0, f0):f1:17] = False  # consonant dips
    return a


def voice(duration, sung, level=0.3):
    rng = np.random.default_rng(0)
    audio = rng.normal(0, 0.001, int(duration * SR)).astype(np.float32)
    t = np.arange(len(audio)) / SR
    for start, end in sung:
        mask = (t >= start) & (t < end)
        audio[mask] += (level * np.sin(2 * np.pi * 220 * t[mask])).astype(np.float32)
    return audio


class FitLineWindowsTest(unittest.TestCase):
    def setUp(self):
        self.windows, self.texts, self.sung, self.duration = make_song()

    def fit(self, a, duration=None):
        return lrc_sync.fit_line_windows(
            self.windows, self.texts, a, HOP, duration or self.duration + 20,
        )

    def test_matching_lrc_is_kept_as_written(self):
        fit = self.fit(activity(self.sung, self.duration + 20))
        self.assertIsNotNone(fit.windows)
        self.assertEqual((fit.shift, fit.scale), (0.0, 1.0))
        self.assertEqual(fit.windows[0], tuple(round(t, 3) for t in self.windows[0]))

    def test_shifted_lrc_is_moved_onto_the_vocals(self):
        for shift in (1.3, -4.2, 12.0):
            with self.subTest(shift=shift):
                fit = self.fit(activity(self.sung, self.duration + 20, shift=shift))
                self.assertIsNotNone(fit.windows, fit.reason)
                self.assertAlmostEqual(fit.shift, shift, delta=0.05)
                self.assertAlmostEqual(fit.windows[5][0], self.windows[5][0] + shift, delta=0.05)

    def test_small_tempo_difference_is_fitted(self):
        fit = self.fit(activity(self.sung, self.duration + 20, shift=0.5, scale=1.01))
        self.assertIsNotNone(fit.windows, fit.reason)
        self.assertAlmostEqual(fit.scale, 1.01, delta=0.003)
        last = self.windows[-1][0]
        self.assertAlmostEqual(fit.windows[-1][0], last * 1.01 + 0.5, delta=0.15)

    def test_lrc_of_another_cut_is_rejected(self):
        # The audio has 6 s more between the 20th and 21st line.
        sung = [(s, e) if i < 20 else (s + 6, e + 6) for i, (s, e) in enumerate(self.sung)]
        fit = self.fit(activity(sung, self.duration + 30), self.duration + 30)
        self.assertIsNone(fit.windows)
        self.assertIn("another version", fit.reason)

    def test_lrc_missing_a_late_part_is_rejected(self):
        sung = [(s, e) if i < 30 else (s - 3, e - 3) for i, (s, e) in enumerate(self.sung)]
        self.assertIsNone(self.fit(activity(sung, self.duration + 20)).windows)

    def test_lrc_of_another_song_is_rejected(self):
        _, _, other, other_duration = make_song(seed=7)
        duration = max(self.duration, other_duration) + 10
        self.assertIsNone(self.fit(activity(other, duration), duration).windows)

    def test_lines_after_the_audio_ends_are_dropped(self):
        end = self.sung[-3][0]
        fit = self.fit(activity(self.sung, end), end)
        self.assertIsNotNone(fit.windows, fit.reason)
        self.assertEqual([w is None for w in fit.windows[-3:]], [True, True, True])
        self.assertTrue(all(w is not None for w in fit.windows[:-3]))

    def test_mostly_outside_the_audio_is_rejected(self):
        end = self.sung[25][0]
        self.assertIsNone(self.fit(activity(self.sung, end), end).windows)

    def test_correct_lrc_with_a_repeated_section_echoed_later_is_kept(self):
        # Real vocal stems carry backing vocals and repeated choruses: the
        # later lines' pattern also sounds 8 s on, so that part fits somewhat
        # better there, but still worse than the whole LRC fits as written.
        # Rejecting it threw the correct line timings away ("Embers": lines
        # 2-28 s off after whole-song alignment).
        a = activity(self.sung, self.duration + 30, noise=0.2)
        echo = activity(self.sung[14:], self.duration + 30, shift=8.0, noise=0.0, seed=5)
        echo &= np.random.default_rng(3).random(echo.size) < 0.9
        fit = self.fit(a | echo, self.duration + 30)
        self.assertGreater(fit.part_gain, lrc_sync.PART_GAIN_R)
        self.assertLess(fit.part_r, fit.r)
        self.assertIsNotNone(fit.windows, fit.reason)
        self.assertEqual((fit.shift, fit.scale), (0.0, 1.0))

    def test_silent_vocals_reject(self):
        self.assertIsNone(self.fit(np.zeros(int(self.duration / HOP), dtype=bool)).windows)

    def test_sung_units(self):
        self.assertEqual(lrc_sync.sung_units("사랑해 너를"), 5)
        self.assertEqual(lrc_sync.sung_units("baby I love you"), 6)
        self.assertEqual(lrc_sync.sung_units("..."), 1)
        # Digits are sung (이천이년, 원 투 쓰리 포): about a syllable each.
        self.assertEqual(lrc_sync.sung_units("2002년 월드컵"), 8)
        self.assertEqual(lrc_sync.sung_units("1 2 3 4"), 4)


def bar_grid_song(seed=4, bpm=124.0, layout=(0, 8, 4, 8, 4, 0, 8, 4, 8, 4, 4, 0, 8, 4), bars_per_line=1,
                  fill=(0.2, 0.35)):
    """A K-pop-like song: one line per ``bars_per_line`` bars on a strict bar
    grid, a repeated chorus, LRC stamps tapped a little after the singer
    starts. ``layout`` gives lines per section, 0 = 4 bars without singing;
    ``fill`` is how much of its slot a line is sung (per bar of 6 syllables)."""
    rng = np.random.default_rng(seed)
    bar = 240.0 / bpm
    slot = bars_per_line * bar
    t = 8 * bar
    windows, texts, sung = [], [], []
    for n in layout:
        if n == 0:
            t += 4 * bar
            continue
        for _ in range(n):
            text = " ".join("".join(rng.choice(list(SYLLABLES), 3)) for _ in range(2 * bars_per_line))
            onset = t + rng.uniform(-0.15, 0.1) * bar
            sung.append((onset, onset + min(0.9 * slot, 6 * bars_per_line * rng.uniform(*fill))))
            windows.append(onset + rng.uniform(0.0, 0.4))
            texts.append(text)
            t += slot
    windows = [(s, windows[i + 1] if i + 1 < len(windows) else s + 4.0) for i, s in enumerate(windows)]
    return bar, windows, texts, sung, t + 2.0


def ballad(seed):
    """Slow song: a line every two bars, sung for most of it."""
    return bar_grid_song(seed, bpm=72.0, layout=(8, 4, 8, 0, 8, 4, 8, 4, 8), bars_per_line=2, fill=(0.3, 0.4))


def slow_ballad(seed):
    """Slower still, every note held: a line is sung for most of its two bars."""
    return bar_grid_song(seed, bpm=66.0, layout=(8, 4, 8, 0, 8, 4, 8, 4, 8), bars_per_line=2, fill=(0.45, 0.6))


def dense_mix(seed):
    """Idol mix: a line every bar, sung nearly all through, one short break."""
    return bar_grid_song(seed, bpm=126.0, layout=(8, 8, 4, 8, 4, 8, 8, 4, 0, 8, 8), fill=(0.28, 0.3))


class BarGridAmbiguityTest(unittest.TestCase):
    """The dangerous outcome: an LRC from another cut accepted at a wrong
    shift (one or two bars off fits a strict bar grid almost as well)."""

    def test_bar_multiple_shifts_are_fitted_or_rejected_never_misplaced(self):
        bar, windows, texts, sung, duration = bar_grid_song()
        for k in (-2, -1, 1, 2, 4):
            with self.subTest(bars=k):
                shift = k * bar
                a = activity(sung, duration + 10, shift=shift, noise=0.05)
                fit = lrc_sync.fit_line_windows(windows, texts, a, HOP, duration + 10)
                if fit.windows is not None:
                    # Tapped stamps lag the onsets by ~0.2 s, so the fit lands a bit earlier.
                    self.assertAlmostEqual(fit.shift, shift - 0.2, delta=0.6)

    def test_correct_lrc_on_a_strict_bar_grid_is_accepted(self):
        # Inside a run of near-continuous lines a part has no timing structure
        # of its own and noise can make it prefer a one-bar shift; a part only
        # counts as disagreeing when it clearly does, scaled by its length.
        bar, windows, texts, sung, duration = bar_grid_song()
        a = activity(sung, duration + 10, noise=0.05)
        fit = lrc_sync.fit_line_windows(windows, texts, a, HOP, duration + 10)
        self.assertIsNotNone(fit.windows, fit.reason)
        # Tapped stamps lag the onsets by ~0.2 s, so the fit may move them a bit earlier.
        self.assertAlmostEqual(fit.shift, -0.2, delta=0.3)

    def test_correct_ballad_and_dense_mix_lrcs_are_accepted(self):
        # A ballad's correlation curve has a peak every line, so the fit can't
        # stand out from all shifts; it only has to win where it matters.
        for name, make in (("ballad", ballad), ("dense", dense_mix)):
            for seed in (1, 2, 3):
                with self.subTest(song=name, seed=seed):
                    bar, windows, texts, sung, duration = make(seed)
                    a = activity(sung, duration + 10, noise=0.05, seed=seed)
                    fit = lrc_sync.fit_line_windows(windows, texts, a, HOP, duration + 10)
                    self.assertIsNotNone(fit.windows, fit.reason)
                    self.assertAlmostEqual(fit.shift, -0.2, delta=0.3)

    def test_ballad_and_dense_mix_of_another_cut_are_rejected(self):
        for name, make in (("ballad", ballad), ("dense", dense_mix)):
            bar, windows, texts, sung, duration = make(2)
            cut = 3 * len(sung) // 4
            for k in (1, 2, 4, 8):
                with self.subTest(song=name, bars=k):
                    moved = [(s, e) if i < cut else (s + k * bar, e + k * bar) for i, (s, e) in enumerate(sung)]
                    a = activity(moved, duration + 40, noise=0.05, seed=k)
                    fit = lrc_sync.fit_line_windows(windows, texts, a, HOP, duration + 40)
                    self.assertIsNone(fit.windows, (fit.shift, fit.part_gain))

    def test_slow_ballad_from_a_video_with_a_longer_intro_is_moved(self):
        # Notes held for half a second and more: counted at the pace of an
        # ordinary song, the lines looked silent for half of the time they are
        # sung, and correct line timings were thrown away.
        for seed in (1, 2, 3):
            for shift in (0.0, 13.7):
                with self.subTest(seed=seed, shift=shift):
                    _, windows, texts, sung, duration = slow_ballad(seed)
                    a = activity(sung, duration + 20, shift=shift, noise=0.05, seed=seed)
                    fit = lrc_sync.fit_line_windows(windows, texts, a, HOP, duration + 20)
                    self.assertIsNotNone(fit.windows, fit.reason)
                    self.assertAlmostEqual(fit.shift, shift - 0.2, delta=0.3)
                    self.assertEqual(fit.scale, 1.0)

    def test_slow_ballad_of_another_cut_or_song_is_rejected(self):
        for seed in (1, 2, 3):
            bar, windows, texts, sung, duration = slow_ballad(seed)
            cut = len(sung) // 2
            for bars in (2, 4):
                with self.subTest(seed=seed, bars=bars):
                    moved = [(s, e) if i < cut else (s + bars * bar, e + bars * bar) for i, (s, e) in enumerate(sung)]
                    a = activity(moved, duration + 40, shift=13.7, noise=0.05, seed=seed)
                    self.assertIsNone(lrc_sync.fit_line_windows(windows, texts, a, HOP, duration + 40).windows)
            with self.subTest(seed=seed, song="another"):
                _, _, _, other, other_duration = bar_grid_song(
                    seed + 50, bpm=72.0, layout=(4, 8, 8, 0, 4, 8, 8, 8), bars_per_line=2, fill=(0.45, 0.6))
                a = activity(other, max(duration, other_duration) + 10, noise=0.05, seed=seed)
                fit = lrc_sync.fit_line_windows(windows, texts, a, HOP, max(duration, other_duration) + 10)
                self.assertIsNone(fit.windows, (fit.shift, fit.part_gain))

    def test_bar_grid_lrc_of_another_song_is_rejected(self):
        # Another song with the same layout at the same tempo would fit; a
        # different tempo or layout must not.
        others = {
            "ballad": bar_grid_song(9, bpm=78.0, layout=(4, 8, 8, 0, 4, 8, 8, 8), bars_per_line=2, fill=(0.35, 0.5)),
            "dense": bar_grid_song(9, bpm=118.0, layout=(8, 4, 8, 8, 0, 8, 4, 8, 8), fill=(0.28, 0.3)),
        }
        for name, make in (("ballad", ballad), ("dense", dense_mix)):
            _, windows, texts, _, duration = make(2)
            _, _, _, other, other_duration = others[name]
            with self.subTest(song=name):
                a = activity(other, max(duration, other_duration) + 10, noise=0.05)
                fit = lrc_sync.fit_line_windows(windows, texts, a, HOP, max(duration, other_duration) + 10)
                self.assertIsNone(fit.windows, (fit.shift, fit.part_gain))


class FitInAlignTest(unittest.TestCase):
    def test_dropped_lines_keep_lines_spans_and_windows_parallel(self):
        windows, texts, sung, duration = make_song()
        end = sung[-2][0]
        lines, spans, fitted = align._fit_lrc_windows(
            texts, [[(0, 1, str(i))] for i in range(len(texts))], windows,
            activity(sung, end), end,
        )
        self.assertEqual(len(lines), len(texts) - 2)
        self.assertEqual(len(spans), len(lines))
        self.assertEqual(len(fitted), len(lines))
        self.assertEqual(spans[-1], [(0, 1, str(len(texts) - 3))])

    def test_last_line_without_an_end_gets_room_to_be_sung(self):
        # LRC gives the last line no end, so its window ends 4 s after the
        # stamp; a ballad's held last line (9 s) must not be squeezed into it.
        windows, texts, sung, duration = make_song()
        start = windows[-1][0]
        windows[-1] = (start, start + 4.0)
        texts[-1] = "그대 없는 하루가 너무 길어요"
        sung[-1] = (start, start + 9.0)
        audio_len = duration + 10.0
        lines, _, fitted = align._fit_lrc_windows(
            texts, [[] for _ in texts], windows, activity(sung, audio_len), audio_len,
        )
        self.assertIsNotNone(fitted)
        self.assertGreaterEqual(fitted[-1][1], fitted[-1][0] + 9.0)
        seg = align._window_segments(lines, fitted, audio_len)[-1]
        self.assertGreaterEqual(seg["end"], sung[-1][1])
        # Lines before it keep their LRC ends.
        self.assertAlmostEqual(fitted[-2][1] - fitted[-2][0], windows[-2][1] - windows[-2][0], places=2)

    def test_rejected_lrc_aligns_without_windows(self):
        windows, texts, sung, duration = make_song()
        lines, _, fitted = align._fit_lrc_windows(
            texts, [[] for _ in texts], windows, np.zeros(int(duration / HOP), dtype=bool), duration,
        )
        self.assertIsNone(fitted)
        self.assertEqual(lines, texts)


def out_seg(text, words):
    """An aligner output segment: ``words`` is ``[(word, start, end)]``; a
    ``None`` start leaves the word untimed."""
    ws = []
    for w, s, e in words:
        entry = {"word": w}
        if s is not None:
            entry.update(start=s, end=e, score=0.9)
        ws.append(entry)
    return {"text": text, "words": ws}


class WindowMappingTest(unittest.TestCase):
    def test_sentence_split_does_not_shift_later_lines(self):
        # WhisperX splits "Oh! 사랑해" into two output segments.
        result = {"segments": [
            out_seg("Oh!", [("Oh!", 1.0, 1.3)]),
            out_seg("사랑해", [("사랑해", 1.5, 2.2)]),
            out_seg("너를 봐", [("너를", 4.0, 4.4), ("봐", 4.5, 4.9)]),
        ]}
        segs = align._map_words_to_lines(
            result, ["Oh! 사랑해", "너를 봐"], [[], []], "ko",
            line_windows=[(1.0, 3.0), (4.0, 6.0)],
        )
        self.assertEqual([w["word"] for w in segs[0]["words"]], ["Oh!", "사랑해"])
        self.assertEqual(segs[0]["words"][1]["start"], 1.5)
        self.assertEqual(segs[1]["words"][0]["start"], 4.0)
        self.assertFalse(any(w.get("estimated") for s in segs for w in s["words"]))

    def test_untimed_leading_word_before_a_late_lrc_stamp_keeps_its_length(self):
        # The stamp (10.0) is a beat late: the first timed word starts in the
        # window's 1 s pad. "Oh" (outside the Korean vocab) used to be clamped
        # to the stamp and squashed to zero length at 9.6.
        result = {"segments": [out_seg("Oh 내 사랑", [
            ("Oh", None, None), ("내", 9.6, 9.9), ("사랑", 9.9, 10.6),
        ])]}
        segs = align._map_words_to_lines(
            result, ["Oh 내 사랑"], [[]], "ko", line_windows=[(10.0, 14.0)],
        )
        oh = segs[0]["words"][0]
        self.assertEqual(oh["end"], 9.6)
        self.assertAlmostEqual(oh["start"], 9.6 - align.EST_SECONDS_PER_UNIT)
        # Still never before the audio the line was aligned in.
        result = {"segments": [out_seg("우리 함께 가자", [
            ("우리", None, None), ("함께", 9.1, 9.4), ("가자", 9.4, 9.9),
        ])]}
        segs = align._map_words_to_lines(
            result, ["우리 함께 가자"], [[]], "ko", line_windows=[(10.0, 14.0)],
        )
        self.assertEqual((segs[0]["words"][0]["start"], segs[0]["words"][0]["end"]), (9.0, 9.1))

    def test_window_segments_are_padded_and_cut_before_long_breaks(self):
        segs = align._window_segments(
            ["사랑해 너를", "", "보고 싶어"], [(10.0, 13.0), (13.0, 14.0), (14.0, 44.0)], 60.0,
        )
        self.assertEqual(len(segs), 2)
        self.assertEqual((segs[0]["start"], segs[0]["end"]), (9.0, 13.6))
        # 4 syllables: the 30 s window is cut to the 6 s minimum.
        self.assertEqual((segs[1]["start"], segs[1]["end"]), (13.0, 20.6))
        self.assertEqual(align._window_segments(["가"], [(0.3, 59.9)], 60.0)[0]["start"], 0.0)

    def test_segments_per_line_skips_empty_lines(self):
        result = {"segments": [out_seg("ab", []), out_seg("cd", [])]}
        grouped = align._segments_per_line(result, ["ab", "", "cd"])
        self.assertEqual([[s["text"] for s in g] for g in grouped], [["ab"], [], ["cd"]])

    def test_cjk_window_chars_follow_their_lines(self):
        # ja/zh output: one "word" per character.
        seg = lambda text, t: out_seg(  # noqa: E731
            text, [(c, t + i * 0.2, t + i * 0.2 + 0.1) for i, c in enumerate(text)],
        )
        result = {"segments": [seg("あい", 1.0), seg("うえ", 2.0), seg("お", 5.0)]}
        lines = align._chars_per_window_line(result, ["あいうえ", "お"], [4, 1])
        self.assertEqual([c["word"] for c in lines[0]], list("あいうえ"))
        self.assertEqual(lines[1][0]["start"], 5.0)

    def test_failed_line_is_spread_over_where_it_is_sung(self):
        active = np.zeros(int(12 / HOP), dtype=bool)
        active[int(5.2 / HOP):int(6.8 / HOP)] = True
        result = {"segments": [
            out_seg("하나 둘", [("하나", 1.0, 1.4), ("둘", 1.5, 1.8)]),
            {"text": "보고 싶은 너", "words": []},
        ]}
        segs = align._map_words_to_lines(
            result, ["하나 둘", "보고 싶은 너"], [[], []], "ko",
            line_windows=[(1.0, 4.5), (4.5, 11.0)], active=active,
        )
        words = segs[1]["words"]
        self.assertEqual([w["word"] for w in words], ["보고", "싶은", "너"])
        self.assertTrue(all(w["estimated"] for w in words))
        self.assertAlmostEqual(words[0]["start"], 5.2, delta=0.03)
        self.assertAlmostEqual(words[-1]["end"], 6.8, delta=0.03)
        # By syllable count: 2 + 2 + 1 of 5 syllables over 1.6 s.
        self.assertAlmostEqual(words[1]["start"] - words[0]["start"], 0.64, delta=0.02)

    def test_failed_line_in_silence_is_not_stretched_over_the_break(self):
        words = align._fallback_line("보고 싶어", (10.0, 40.0), np.zeros(int(50 / HOP), dtype=bool))
        self.assertEqual(words[0]["start"], 10.0)
        self.assertLessEqual(words[-1]["end"], 10.0 + 4 * align.MAX_SECONDS_PER_UNIT + 1e-6)


class InterpolateMissingTest(unittest.TestCase):
    def entries(self, *words):
        return [
            {"word": w, "start": s, "end": e, **({} if s is not None else {"estimated": True})}
            for w, s, e in words
        ]

    def test_run_between_neighbours_shares_the_gap(self):
        e = self.entries(("하나", 1.0, 1.5), ("둘", None, None), ("셋넷", None, None), ("다섯", 3.0, 3.5))
        align._interpolate_missing(e)
        self.assertEqual((e[1]["start"], e[1]["end"]), (1.5, 2.0))
        self.assertEqual((e[2]["start"], e[2]["end"]), (2.0, 3.0))

    def test_run_with_no_gap_takes_the_stretched_previous_word(self):
        e = self.entries(("하나", 1.0, 2.0), ("둘", None, None), ("셋", 2.0, 2.5))
        align._interpolate_missing(e)
        self.assertEqual(e[0]["end"], 1.5)
        self.assertEqual((e[1]["start"], e[1]["end"]), (1.5, 2.0))

    def test_leading_run_goes_before_the_first_timed_word_within_the_window(self):
        e = self.entries(("우리", None, None), ("함께", 5.0, 5.6))
        align._interpolate_missing(e, 4.8, 9.0)
        self.assertEqual((e[0]["start"], e[0]["end"]), (4.8, 5.0))
        e = self.entries(("우리", None, None), ("함께", 5.0, 5.6))
        align._interpolate_missing(e)
        self.assertEqual((e[0]["start"], e[0]["end"]), (4.4, 5.0))

    def test_trailing_run_follows_the_last_timed_word(self):
        e = self.entries(("함께", 5.0, 5.6), ("가자", None, None))
        align._interpolate_missing(e, 4.0, 5.8)
        self.assertEqual((e[1]["start"], e[1]["end"]), (5.6, 5.8))

    def test_untimed_words_no_longer_get_identical_spans(self):
        e = self.entries(("a", 0.0, 1.0), ("b", None, None), ("c", None, None), ("d", 3.0, 4.0))
        align._interpolate_missing(e)
        self.assertLess(e[1]["end"], e[2]["end"])
        self.assertEqual(e[1]["end"], e[2]["start"])


class WholeSongMappingTest(unittest.TestCase):
    def test_unaligned_line_is_placed_between_its_neighbours(self):
        result = {"segments": [out_seg("하나 둘 보고 싶어 다섯", [
            ("하나", 1.0, 1.4), ("둘", 1.5, 1.8),
            ("보고", None, None), ("싶어", None, None),
            ("다섯", 6.0, 6.5),
        ])]}
        segs = align._map_words_to_lines(result, ["하나 둘", "보고 싶어", "다섯"], [[], [], []], "ko")
        self.assertEqual([s["text"] for s in segs], ["하나 둘", "보고 싶어", "다섯"])
        middle = segs[1]["words"]
        self.assertTrue(all(w["estimated"] for w in middle))
        self.assertGreaterEqual(middle[0]["start"], 1.8)
        self.assertLessEqual(middle[-1]["end"], 6.0)

    def test_line_with_no_room_is_still_left_out(self):
        result = {"segments": [out_seg("하나 보고싶어요너를 다섯", [
            ("하나", 1.0, 2.0), ("보고싶어요너를", None, None), ("다섯", 2.05, 2.5),
        ])]}
        segs = align._map_words_to_lines(result, ["하나", "보고싶어요너를", "다섯"], [[], [], []], "ko")
        self.assertEqual([s["text"] for s in segs], ["하나", "다섯"])


class OverlapTest(unittest.TestCase):
    def seg(self, *words):
        ws = [{"word": w, "start": s, "end": e, **extra} for w, s, e, *rest in words for extra in [rest[0] if rest else {}]]
        return {"text": "", "start": ws[0]["start"], "end": ws[-1]["end"], "words": ws}

    def test_previous_line_ends_where_the_next_starts(self):
        segs = [self.seg(("a", 1.0, 2.0), ("b", 2.0, 3.5)), self.seg(("c", 3.0, 3.6))]
        align._resolve_line_overlaps(segs)
        self.assertEqual(segs[0]["words"][-1]["end"], 3.0)
        self.assertEqual(segs[0]["end"], 3.0)
        self.assertEqual(segs[1]["start"], 3.0)

    def test_word_placed_inside_the_next_line_moves_just_before_its_start(self):
        # It used to collapse to zero length on the next line's start (the
        # colour jumped over it at once).
        segs = [self.seg(("a", 1.0, 2.0), ("b", 3.2, 3.5)), self.seg(("c", 3.0, 3.6))]
        align._resolve_line_overlaps(segs)
        b = segs[0]["words"][1]
        self.assertEqual((b["start"], b["end"]), (2.7, 3.0))
        self.assertTrue(b.get("estimated"))
        self.assertEqual(segs[0]["words"][0]["end"], 2.0)
        self.assertEqual(segs[0]["end"], 3.0)

    def test_fast_rap_line_end_keeps_every_word_when_the_next_line_starts_early(self):
        # Back-to-back rap lines aligned in overlapping windows: the next
        # line's first word lands just before the previous line's last word.
        segs = [
            self.seg(("보고", 10.0, 10.5), ("싶어", 10.5, 11.0), ("너무", 11.0, 11.6)),
            self.seg(("오늘도", 10.9, 11.5), ("난", 11.5, 11.8)),
        ]
        align._resolve_line_overlaps(segs)
        words = segs[0]["words"]
        self.assertTrue(all(w["end"] > w["start"] for w in words), words)
        self.assertEqual([(w["start"], w["end"]) for w in words], [(10.0, 10.5), (10.5, 10.7), (10.7, 10.9)])
        self.assertEqual(segs[0]["end"], 10.9)
        self.assertEqual(segs[1]["start"], 10.9)

    def test_rap_line_end_keeps_its_last_word_when_the_next_line_starts_with_it(self):
        # The next line's first word lands on the same frame as the previous
        # line's last word, right where the word before it ends: there is no
        # time between them, so the last word takes that word's second half
        # (it used to be squeezed to zero length on the next line's start).
        segs = [
            self.seg(("보고", 10.0, 10.5), ("싶어", 10.5, 11.0), ("너무", 11.0, 11.6)),
            self.seg(("오늘도", 11.0, 11.5), ("난", 11.5, 11.8)),
        ]
        align._resolve_line_overlaps(segs)
        words = segs[0]["words"]
        self.assertTrue(all(w["end"] > w["start"] for w in words), words)
        self.assertEqual([(w["start"], w["end"]) for w in words], [(10.0, 10.5), (10.5, 10.75), (10.75, 11.0)])
        self.assertTrue(words[2].get("estimated"))
        self.assertEqual(segs[1]["start"], 11.0)

    def test_estimated_leading_words_move_after_the_previous_line(self):
        segs = [
            self.seg(("a", 1.0, 2.5)),
            self.seg(("b", 2.0, 2.4, {"estimated": True}), ("c", 3.0, 3.5)),
        ]
        align._resolve_line_overlaps(segs)
        self.assertEqual(segs[0]["end"], 2.5)
        self.assertEqual((segs[1]["words"][0]["start"], segs[1]["words"][0]["end"]), (2.5, 3.0))
        self.assertEqual(segs[1]["start"], 2.5)


    def test_next_line_reaching_back_over_the_previous_does_not_erase_it(self):
        # A repeated line aligned onto the previous line's singing (its padded
        # window holds both) used to squash the previous line to zero length
        # and move it earlier than it is sung.
        segs = [
            self.seg(("사랑해", 10.0, 11.0), ("너를", 11.0, 12.0)),
            self.seg(("사랑해", 9.2, 12.5), ("너를", 12.5, 13.0)),
        ]
        align._resolve_line_overlaps(segs)
        self.assertEqual([(w["start"], w["end"]) for w in segs[0]["words"]], [(10.0, 11.0), (11.0, 12.0)])
        first = segs[1]["words"][0]
        self.assertEqual((first["start"], first["end"]), (12.0, 12.5))
        self.assertTrue(first.get("estimated"))
        self.assertEqual(segs[1]["start"], 12.0)

    def test_a_moved_rap_line_does_not_push_the_rest_of_the_song(self):
        # Eight syllables a second without a pause: one line heard on the line
        # before it took 0.3 s a syllable after it, over the next lines, which
        # each went after the one before the same way, 24 s late at the end.
        line = [("하나둘셋", 0.0, 0.5), ("넷다섯여섯", 0.5, 1.2)]
        starts = [10.0 + 1.2 * n for n in range(20)]
        starts[3] = starts[2] - 0.1
        segs = [self.seg(*((w, s + at, e + at) for w, s, e in line)) for at in starts]
        align._resolve_line_overlaps(segs)
        late = [seg["words"][0]["start"] - (10.0 + 1.2 * n) for n, seg in enumerate(segs)]
        self.assertLess(max(late), 0.7, late)
        self.assertLess(max(late[6:]), 0.1, late)
        words = [w for seg in segs for w in seg["words"]]
        self.assertTrue(all(w["start"] <= w["end"] <= after["start"] + 0.002 for w, after in zip(words, words[1:])))

    def test_lines_moved_together_share_the_time_up_to_the_next_good_line(self):
        # Three lines heard on the line before them: the first took no more than
        # the start of the second left it, so all three rushed by in a second.
        line = [("하나둘셋", 0.0, 1.0), ("넷다섯여섯", 1.0, 2.2)]
        starts = [10.0 + 2.7 * n for n in range(10)]
        heard = [starts[3] + 0.1 * (n - 3) if n in (4, 5, 6) else at for n, at in enumerate(starts)]
        segs = [self.seg(*((w, s + at, e + at) for w, s, e in line)) for at in heard]
        align._resolve_line_overlaps(segs)
        off = [seg["words"][0]["start"] - at for seg, at in zip(segs, starts)]
        self.assertLess(max(map(abs, off)), 1.0, off)

    def test_next_line_entirely_inside_the_previous_moves_after_it(self):
        segs = [
            self.seg(("a", 10.0, 11.0), ("b", 11.0, 12.0)),
            self.seg(("c", 9.5, 10.0), ("d", 10.0, 10.4)),
        ]
        align._resolve_line_overlaps(segs)
        self.assertEqual(segs[0]["start"], 10.0)
        self.assertEqual(segs[0]["end"], 12.0)
        starts = [w["start"] for w in segs[1]["words"]]
        self.assertGreaterEqual(starts[0], 12.0)
        self.assertEqual(starts, sorted(starts))
        self.assertTrue(all(w["end"] > w["start"] for w in segs[1]["words"]))


class LateLineTest(unittest.TestCase):
    """A line crowded at the end of its LRC window starts where the window does."""

    LINES = ["하나 둘", "보고 싶은 너", "다섯"]
    WINDOWS = [(1.0, 4.0), (4.0, 10.0), (10.0, 12.0)]

    def words(self, start, estimated=()):
        times = [("보고", start, start + 0.3), ("싶은", start + 0.4, start + 0.6), ("너", start + 0.7, start + 0.9)]
        seg = out_seg("보고 싶은 너", times)
        for i in estimated:
            seg["words"][i]["estimated"] = True
        return seg

    def second_line(self, mapped, middle, sung=(1.0, 12.0), windows=WINDOWS):
        active = np.zeros(int(14 / HOP), dtype=bool)
        active[int(sung[0] / HOP):int(sung[1] / HOP)] = True
        result = {"segments": [
            out_seg("하나 둘", [("하나", 1.0, 1.4), ("둘", 1.5, 1.8)]), middle, out_seg("다섯", [("다섯", 10.0, 10.5)]),
        ]}
        with mock.patch.object(align.cjk, "attach_reading"):
            return mapped(result, self.LINES, [[], [], []], "ko", windows, active)[1]["words"]

    def test_line_wav2vec2_heard_late_starts_with_its_window(self):
        words = self.second_line(align._map_words_to_lines, self.words(8.5))
        self.assertAlmostEqual(words[0]["start"], 4.0, delta=0.03)
        # 5 syllables of at most 0.6 s.
        self.assertAlmostEqual(words[-1]["end"], 7.0, delta=0.03)
        self.assertTrue(all(w["estimated"] for w in words))

    def test_line_heard_near_its_window_start_is_kept(self):
        words = self.second_line(align._map_words_to_lines, self.words(4.8))
        self.assertEqual([w["start"] for w in words], [4.8, 5.2, 5.5])

    def test_line_sung_after_a_pause_is_kept(self):
        words = self.second_line(align._map_words_to_lines, self.words(8.5), sung=(8.4, 12.0))
        self.assertEqual(words[0]["start"], 8.5)

    def test_line_qwen_mostly_guessed_late_starts_with_its_window(self):
        words = self.second_line(align._map_qwen_units_to_lines, self.words(8.5, estimated=(1, 2)))
        self.assertAlmostEqual(words[0]["start"], 4.0, delta=0.03)

    def test_line_qwen_heard_late_is_kept(self):
        words = self.second_line(align._map_qwen_units_to_lines, self.words(8.5, estimated=(2,)))
        self.assertEqual(words[0]["start"], 8.5)

    def test_line_qwen_heard_in_the_next_line_starts_with_its_window(self):
        words = self.second_line(align._map_qwen_units_to_lines, self.words(9.8))
        self.assertAlmostEqual(words[0]["start"], 4.0, delta=0.03)
        self.assertTrue(all(w["estimated"] for w in words))

    def test_short_line_heard_in_the_next_line_starts_with_its_window(self):
        windows = [(1.0, 4.0), (4.0, 4.7), (4.7, 12.0)]
        for mapped in (align._map_words_to_lines, align._map_qwen_units_to_lines):
            with self.subTest(mapped.__name__):
                words = self.second_line(mapped, self.words(4.6), windows=windows)
                self.assertAlmostEqual(words[0]["start"], 4.0, delta=0.03)

    def test_line_heard_on_time_past_its_window_is_kept(self):
        windows = [(1.0, 4.0), (4.0, 4.3), (4.3, 12.0)]
        words = self.second_line(align._map_qwen_units_to_lines, self.words(4.1), windows=windows)
        self.assertEqual([w["start"] for w in words], [4.1, 4.5, 4.8])

    def test_late_chinese_line_starts_with_its_window(self):
        chars = lambda text, t: out_seg(text, [(c, t + i * 0.2, t + i * 0.2 + 0.1) for i, c in enumerate(text)])  # noqa: E731
        with mock.patch.object(align.cjk, "attach_reading"):
            segs = align._map_chars_to_lines_cjk(
                {"segments": [chars("你好", 1.0), chars("我想你", 8.5)]}, ["你好", "我想你"],
                [[("你", "你"), ("好", "好")], [("我", "我"), ("想", "想"), ("你", "你")]], [[], []], "zh",
                self.WINDOWS[:2], np.ones(int(14 / HOP), dtype=bool),
            )
        self.assertAlmostEqual(segs[1]["words"][0]["start"], 4.0, delta=0.03)


class PlacedLinesTest(unittest.TestCase):
    """LRC times checked against where the whole-song alignment put the lines."""

    def setUp(self):
        self.windows, _, self.sung, self.duration = make_song(n=36, breaks=(20,))
        self.starts = [s for s, _ in self.sung]

    def follow(self, placed, windows=None):
        return lrc_sync.follow_placed_lines(windows or self.windows, placed, self.duration)

    def test_misplaced_lines_get_the_lrc_time_of_their_side_of_the_interlude(self):
        # The interlude after line 20 is 1.6 s longer than in the LRC, which is
        # tapped 0.7 s late, and the alignment lost the five lines before it.
        lrc = [(s + (0.7 if i <= 20 else -0.9), e + (0.7 if i <= 20 else -0.9))
               for i, (s, e) in enumerate(self.windows)]
        placed = dict(enumerate(self.starts))
        for line, off in ((16, -5.8), (17, 11.8), (18, 21.3), (19, 23.7), (20, 26.7)):
            placed[line] += off
        fitted = self.follow(placed, lrc)
        self.assertIsNotNone(fitted)
        for (start, end), sung in zip(fitted, self.starts):
            self.assertAlmostEqual(start, sung, delta=0.05)
            self.assertGreater(end, start)

    def test_lines_the_alignment_left_out_get_the_lrc_time(self):
        placed = {i: s for i, s in enumerate(self.starts) if i not in (0, 7, 8, 35)}
        fitted = self.follow(placed)
        self.assertEqual(len(fitted), 36)
        for (start, _), sung in zip(fitted, self.starts):
            self.assertAlmostEqual(start, sung, delta=0.05)

    def test_two_lost_lines_off_by_the_same_do_not_move_the_ending(self):
        placed = dict(enumerate(self.starts))
        for line, off in zip(range(28, 36), (-3.6, -5.8, -7.5, -29.6, -32.5, -32.8, -35.9, -37.8)):
            placed[line] += off
        for (start, _), sung in zip(self.follow(placed), self.starts):
            self.assertAlmostEqual(start, sung, delta=0.05)

    def test_lrc_of_another_song_is_refused(self):
        for seed in range(4, 12):
            with self.subTest(seed=seed):
                other = make_song(seed=seed, n=36, breaks=(6, 25))[0]
                self.assertIsNone(self.follow(dict(enumerate(self.starts)), other))

    def test_few_placed_lines_say_nothing(self):
        self.assertIsNone(self.follow({i: self.starts[i] for i in range(9)}))
        self.assertIsNone(lrc_sync.follow_placed_lines(self.windows[:8], dict(enumerate(self.starts[:8])), 200.0))

    def test_lrc_running_past_the_audio_is_refused(self):
        self.assertIsNone(lrc_sync.follow_placed_lines(
            self.windows, dict(enumerate(self.starts[:30])), self.starts[33]))


class CleanupTest(unittest.TestCase):
    def keep_inside(self, lines, duration, sung):
        segs = [
            {"start": words[0][1], "end": words[-1][2],
             "words": [{"word": w, "start": s, "end": e} for w, s, e in words]}
            for words in lines
        ]
        align._keep_inside_song(segs, duration, vocal_activity(voice(duration, sung)))
        words = [w for seg in segs for w in seg["words"]]
        self.assertEqual([w["word"] for w in words], [w for line in lines for w, _, _ in line])
        self.assertEqual([seg["start"] for seg in segs], [seg["words"][0]["start"] for seg in segs])
        for word, later in zip(words, words[1:] + [{"start": duration}]):
            self.assertGreater(word["end"], word["start"], word["word"])
            self.assertLessEqual(word["end"], later["start"])
        return words

    def test_words_after_the_song_end_are_sung_before_it(self):
        words = self.keep_inside(
            [[("가", 1.0, 2.0), ("나비", 3.0, 3.5)], [("다시", 9.0, 9.5), ("안녕", 12.0, 13.0)]],
            8.0, [(1.0, 2.0), (3.0, 3.5), (5.0, 7.0)],
        )
        self.assertEqual([w["start"] for w in words[:2]], [1.0, 3.0])
        self.assertAlmostEqual(words[2]["start"], 5.0, delta=0.1)
        self.assertAlmostEqual(words[3]["end"], 7.0, delta=0.1)

    def test_a_last_word_moved_onto_the_end_shares_the_word_before(self):
        # Trimming the pause before it left the last word on the last frame.
        words = self.keep_inside(
            [[("가", 1.0, 2.0), ("나비야", 5.0, 7.95)], [("안녕", 8.0, 8.0)]], 8.0, [(1.0, 2.0), (5.0, 8.0)],
        )
        self.assertEqual(words[0]["start"], 1.0)
        self.assertAlmostEqual(words[1]["start"], 5.0, delta=0.1)
        self.assertAlmostEqual(words[2]["end"], 8.0, delta=0.05)

    def test_words_inside_the_song_only_end_with_it(self):
        words = self.keep_inside([[("가", 1.0, 2.0), ("나", 7.9, 8.3)]], 8.0, [(1.0, 2.0), (7.8, 8.0)])
        self.assertEqual([(w["start"], w["end"]) for w in words], [(1.0, 2.0), (7.9, 8.0)])

    def test_credit_and_section_lines_are_not_sung(self):
        for text in ("작사 : 김이박", "작곡: 누구", "Lyrics by Someone", "[Chorus]", "[Verse 2: RM]",
                     "(간주중)", "(Hook)", "♪ ♪", "..."):
            with self.subTest(text=text):
                self.assertFalse(align._is_sung_line(text))
        for text in ("사랑해 (사랑해)", "(Bridge over troubled water)", "Chorus girls dance", "Oh!",
                     "노래를 불러요"):
            with self.subTest(text=text):
                self.assertTrue(align._is_sung_line(text))

    def test_credit_lines_without_a_colon_are_not_sung(self):
        for text in ("작사 김이나", "작곡 김제휘, 김희원", "작사/작곡 아이유", "편곡 홍길동",
                     "Music & Lyrics by IU", "Composed by Someone", "作詞 秋元康"):
            with self.subTest(text=text):
                self.assertFalse(align._is_sung_line(text))
        for text in ("작곡가가 되고 싶어", "작사 작곡 다 내가 했지 이 노래 이 마음 이 밤 모두 다 너에게 주고 싶어서",
                     "Lyrics of my life", "Music is my life"):
            with self.subTest(text=text):
                self.assertTrue(align._is_sung_line(text))

    def test_part_notes_and_repeat_marks_are_not_sung(self):
        lines = ["[Verse 1: RM]", "[정국]", "[후렴 x2]", "후렴", "* 후렴 반복 *", "Verse 2:", "(랩)", "1절",
                 "【Chorus】", "(반복)", "x2", "[RM] 사랑해 너를", "이 밤 그날의 반딧불을 (x2)",
                 "당신의 창 가까이 ×2", "(후렴) 너를 원해", "그대여 (2번 반복)"]
        windows = [(float(i), float(i + 1)) for i in range(len(lines))]
        cleaned = align.clean_lyric_lines(lines, windows)
        self.assertEqual(cleaned.lines, ["사랑해 너를", "이 밤 그날의 반딧불을", "당신의 창 가까이",
                                         "너를 원해", "그대여"])
        self.assertEqual(cleaned.windows, [windows[i] for i in (11, 12, 13, 14, 15)])
        self.assertEqual(cleaned.labels, 11)
        # Sung words that only look like marks are kept.
        for line in ("Don't repeat", "사랑해 (사랑해)", "Chorus girls dance", "Rap 하는 너", "(Bridge over troubled water)"):
            with self.subTest(line=line):
                self.assertEqual(align.clean_lyric_lines([line]).lines, [line])

    def test_booklet_credits_and_copyright_notice_are_not_sung(self):
        lines = ["Mixed by : 고현정 @ 821 Sound", "Guitar : 홍준호", "混音师：赵靖", "和音 : 김연서",
                 "Rap Making : RM", "未经著作权人许可，不得翻唱、翻录或使用", "어쩜 이렇게 하늘은"]
        self.assertEqual(align.clean_lyric_lines(lines).lines, ["어쩜 이렇게 하늘은"])
        self.assertEqual(align.clean_lyric_lines(["Baby: 내 맘을 알아줘"]).lines, ["Baby: 내 맘을 알아줘"])

    def test_entities_invisible_characters_and_emoji_are_not_words(self):
        cleaned = align.clean_lyric_lines(
            ["I don&#39;t care &amp; 너만 봐 💕", "사랑\u200b해 ♥ 너를", "\ufeff좋은 날", "♪ ♪", "R&B 리듬에",
             "{漢字|かんじ} x2"])
        self.assertEqual(cleaned.lines, ["I don't care & 너만 봐", "사랑해 너를", "좋은 날", "R&B 리듬에", "漢字"])
        self.assertEqual(cleaned.spans[-1], [(0, 2, "かんじ")])
        self.assertEqual(cleaned.labels, 1)

    def test_title_header_near_the_start_is_not_sung(self):
        lines = ["아이유 (IU) - 밤편지", "작사 : 아이유", "이 밤 그날의 반딧불을", "사랑 - 그 쓸쓸함에"]
        windows = [(0.0, 0.5), (0.5, 20.0), (20.0, 24.0), (24.0, 28.0)]
        cleaned = align.clean_lyric_lines(lines, windows)
        self.assertEqual(cleaned.lines, lines[2:])
        self.assertEqual(cleaned.windows, windows[2:])
        self.assertEqual(cleaned.labels, 2)
        # Plain lyrics: only the very first line can be the header.
        self.assertEqual(align.clean_lyric_lines(["BLACKPINK - 뚜두뚜두 (DDU-DU DDU-DU)", "Hey"]).lines, ["Hey"])
        self.assertEqual(align.clean_lyric_lines(["Hey", "사랑 - 그 쓸쓸함에"]).lines, ["Hey", "사랑 - 그 쓸쓸함에"])
        # A sung line with " - " that starts well after 00:00 is kept.
        self.assertEqual(align.clean_lyric_lines(["Baby - 오늘 밤", "Hey"], [(12.0, 13.0), (13.0, 14.0)]).lines,
                         ["Baby - 오늘 밤", "Hey"])

    def test_translation_sharing_a_timestamp_is_dropped(self):
        lines = ["이 밤 그날의 반딧불을", "i bam geunarui bandisbureul", "The fireflies of that night",
                 "당신의 창 가까이 보낼게요", "Baby I love you", "너를 사랑해"]
        windows = [(20.0, 24.0), (20.0, 24.0), (20.02, 24.0), (24.0, 28.0), (28.0, 30.0), (30.0, 32.0)]
        cleaned = align.clean_lyric_lines(lines, windows)
        self.assertEqual(cleaned.lines, [lines[0], lines[3], lines[4], lines[5]])
        self.assertEqual(cleaned.windows, [windows[0], windows[3], windows[4], windows[5]])
        self.assertEqual(cleaned.duplicates, 2)

    def test_duet_lines_sharing_a_timestamp_are_kept(self):
        lines = ["너를 사랑해", "나도 사랑해", "Baby I love you"]
        windows = [(10.0, 12.0), (10.0, 12.0), (12.0, 14.0)]
        self.assertEqual(align.clean_lyric_lines(lines, windows).lines, lines)


class AlignLyricsEndToEndTest(unittest.TestCase):
    """``align_lyrics`` with fake whisperx/aligner and a synthetic vocal stem.

    The fake aligner behaves like CTC forced alignment: it always places every
    word inside the segment it is given, so a window in the wrong place gives
    confidently wrong times.
    """

    def run_align(self, lrc_shift, fail_lines=(), lrc="windows", backend="whisperx", patches=None,
                  held=False, lost=(), fail_windows=False, quiet=0, adlib=None, level=1.0):
        import json
        import tempfile

        windows, texts, sung, duration = make_song(n=24, breaks=(9,))
        if lrc == "other_song":
            windows = make_song(seed=7, n=24, breaks=(3,))[0]
        duration += abs(lrc_shift) + 5
        # ``held``: the voice never pauses, so its activity can't confirm the LRC.
        audio = voice(duration, [(sung[0][0], sung[-1][1])] if held else sung)
        audio[: int(sung[quiet][0] * SR)] *= 0.12  # the first ``quiet`` lines
        if adlib:
            audio += voice(duration, [adlib])[: len(audio)]
        audio *= level
        truth = {}
        for text, (s, e) in zip(texts, sung):
            words = text.split()
            total = sum(len(w) for w in words)
            t, spans = s, []
            for w in words:
                d = (e - s) * len(w) / total
                spans.append((w, t, t + d * 0.8))
                t += d
            truth[text] = spans
        calls = []

        def fake_align(raw_segments, audio_, language, device, cleanup=None, model_name=None, return_chars=False):
            calls.append(raw_segments)
            out = []
            if held and len(raw_segments) == 1:  # whole song: all but the ``lost`` lines well placed
                return {"segments": [out_seg("", [
                    (w, s + 12.0 * (i in lost), e + 12.0 * (i in lost))
                    for i, text in enumerate(texts) for w, s, e in truth[text]
                ])]}
            if fail_windows:
                raise RuntimeError("no room")
            for seg in raw_segments:
                if seg["text"] in fail_lines or seg["text"] not in truth:  # whole song: untimed
                    out.append({"text": seg["text"], "words": []})
                    continue
                words = []
                for w, s, e in truth[seg["text"]]:
                    s = min(max(s, seg["start"]), seg["end"] - 0.1)
                    e = min(max(e, s + 0.05), seg["end"])
                    words.append((w, s, e))
                out.append(out_seg(seg["text"], words))
            return {"segments": out}

        whisperx = types.ModuleType("whisperx")
        whisperx.load_audio = lambda path: audio
        qwen = types.ModuleType("qwen_align")
        qwen.is_supported = lambda lang: backend == "qwen"
        two_pass = types.ModuleType("wav2vec2_bert_2pass")
        two_pass.is_supported = lambda lang: True
        two_pass.refine_with_pauses = mock.Mock(side_effect=RuntimeError("no pass 2"))
        with stubbed({"whisperx": whisperx, "qwen_align": qwen, "wav2vec2_bert_2pass": two_pass}), \
                mock.patch.multiple(align, align_with_fallback=fake_align,
                                    get_align_backend=lambda: backend, progress=lambda *a: None,
                                    align_device_for=lambda d: "cpu", compute_type_for=lambda d: "int8",
                                    **(patches or {})), \
                tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "lyrics.json")
            data = {"lines": ["작사 : 누구"] + texts}
            if lrc != "none":
                lrc_windows = [{"start": s - lrc_shift, "end": e - lrc_shift} for s, e in windows]
                data["windows"] = [{"start": 0.0, "end": 5.0}] + lrc_windows
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)
            result = align.align_lyrics(path, "vocals.wav", "cpu", language_override="ko")
        return result, truth, texts, calls

    def test_offset_lrc_is_corrected_before_aligning(self):
        result, truth, texts, calls = self.run_align(lrc_shift=3.0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0]), len(texts))  # windowed, credit line skipped
        by_text = {s["text"]: s for s in result["segments"]}
        self.assertEqual(set(by_text), set(texts))
        errors = [
            abs(w["start"] - t[1])
            for text in texts
            for w, t in zip(by_text[text]["words"], truth[text])
        ]
        self.assertLess(max(errors), 0.05)

    def test_timing_records_the_lrc_windows_used(self):
        result, _, _, _ = self.run_align(lrc_shift=3.0)
        self.assertEqual(result["timing"], "lrc_sync")

    def test_rejected_lrc_is_recorded_as_whole_song_ai_timing(self):
        result, _, texts, calls = self.run_align(lrc_shift=0.0, lrc="other_song")
        self.assertEqual([len(c) for c in calls], [1])  # whole song, no windows
        self.assertEqual(result["timing"], "ai")

    def test_a_song_without_a_singer_keeps_the_lrc_times(self):
        # An instrumental (MR): the vocal stem holds nothing, or what the separation let through.
        for left in ({"level": 0.0}, {"level": 0.002, "held": True}):
            with self.subTest(left=left):
                result, truth, texts, calls = self.run_align(lrc_shift=0.0, **left)
                self.assertEqual(calls, [])
                self.assertEqual(result["timing"], "lrc_sync")
                self.assertEqual([s["text"] for s in result["segments"]], texts)
                for seg in result["segments"]:
                    self.assertAlmostEqual(seg["words"][0]["start"], truth[seg["text"]][0][1], delta=1.0)

    def test_a_quiet_singer_is_still_listened_to(self):
        _, _, _, calls = self.run_align(lrc_shift=0.0, held=True, level=0.1)
        self.assertGreater(len(calls), 0)

    def test_lrc_the_vocals_cannot_confirm_is_used_when_the_placed_lines_do(self):
        for lost in ((), (11, 12, 13)):
            with self.subTest(lost=lost):
                result, truth, texts, calls = self.run_align(lrc_shift=0.0, held=True, lost=lost)
                self.assertEqual([len(c) for c in calls], [1, len(texts)])
                self.assertEqual(result["timing"], "lrc_sync")
                by_text = {s["text"]: s for s in result["segments"]}
                for text in texts:
                    self.assertAlmostEqual(by_text[text]["words"][0]["start"], truth[text][0][1], delta=0.1)

    def test_whole_song_alignment_stays_when_the_windows_cannot_be_aligned(self):
        result, truth, texts, _ = self.run_align(lrc_shift=0.0, held=True, fail_windows=True)
        self.assertEqual(result["timing"], "ai")
        self.assertEqual([s["text"] for s in result["segments"]], texts)

    def whole_song_start(self, lrc_shift=0.0, **kwargs):
        """Where the whole-song alignment starts when the LRC is rejected."""
        rejected = {"_fit_lrc_windows": lambda lines, spans, *_: (lines, spans, None)}
        _, truth, texts, calls = self.run_align(lrc_shift=lrc_shift, patches=rejected, **kwargs)
        return calls[0][0]["start"], [truth[t][0][1] for t in texts]

    def test_whole_song_alignment_hears_first_lines_sung_quietly(self):
        # They used to be left out, and squeezed in with the first loud line.
        start, sung = self.whole_song_start(quiet=2)
        self.assertLessEqual(start, sung[0])
        self.assertGreater(start, sung[0] - 4.0)

    def test_a_sound_long_before_the_first_lrc_line_is_not_its_start(self):
        # An ad-lib that is not in the lyrics would take the first line's words.
        start, sung = self.whole_song_start(adlib=(3.0, 4.2))
        self.assertGreater(start, 5.0)
        self.assertLessEqual(start, sung[0])

    def test_quiet_first_lines_are_not_looked_for_where_nobody_sings(self):
        for lrc in ({"lrc_shift": 7.0}, {"lrc": "none"}):
            with self.subTest(**lrc):
                start, sung = self.whole_song_start(quiet=2, **lrc)
                self.assertGreater(start, sung[1])

    def test_lyrics_without_lrc_are_recorded_as_ai_timing(self):
        result, _, _, calls = self.run_align(lrc_shift=0.0, lrc="none")
        self.assertEqual([len(c) for c in calls], [1])
        self.assertEqual(result["timing"], "ai")

    def test_qwen_backend_records_whether_it_used_the_windows(self):
        seen = []

        def fake_qwen(clean_lines, line_spans, audio, language, vocal_start, vocal_end,
                      cleanup=None, line_windows=None, active=None):
            seen.append(line_windows is not None)
            return [
                {"text": t, "start": 2.0 * i, "end": 2.0 * i + 1, "line": i,
                 "words": [{"word": t, "start": 2.0 * i, "end": 2.0 * i + 1}]}
                for i, t in enumerate(clean_lines)
            ]

        # Without line times wav2vec2 looks for the lines first; here it finds none.
        # With them it is asked for the syllables after Qwen.
        for lrc, timing, heard in (("windows", "lrc_sync", 1), ("other_song", "ai", 1), ("none", "ai", 1)):
            with self.subTest(lrc=lrc):
                result, _, _, calls = self.run_align(
                    lrc_shift=0.0, lrc=lrc, backend="qwen", patches={"_align_lyrics_qwen": fake_qwen},
                )
                self.assertEqual(len(calls), heard)
                self.assertEqual(result["timing"], timing)
        self.assertEqual(seen, [True, False, False])

    def test_two_pass_backend_ignores_windows_and_records_ai_timing(self):
        result, _, _, calls = self.run_align(
            lrc_shift=0.0, backend="wav2vec2_bert_2pass",
            patches={"_map_words_to_lines": lambda *a, **k: []},
        )
        self.assertEqual([len(c) for c in calls], [1])
        self.assertEqual(result["timing"], "ai")

    def test_failed_line_gets_estimated_words_near_its_time(self):
        windows, texts, sung, _ = make_song(n=24, breaks=(9,))
        result, truth, texts, _ = self.run_align(lrc_shift=0.0, fail_lines=(texts[4],))
        seg = next(s for s in result["segments"] if s["text"] == texts[4])
        self.assertTrue(all(w.get("estimated") for w in seg["words"]))
        self.assertEqual(len(seg["words"]), len(texts[4].split()))
        self.assertAlmostEqual(seg["words"][0]["start"], sung[4][0], delta=0.1)
        self.assertLessEqual(seg["words"][-1]["end"], sung[4][1] + 0.1)


class LanguageDetectionModelFreedTest(unittest.TestCase):
    def test_whisper_is_released_before_alignment(self):
        """The Whisper model loaded only to detect the lyrics' language must be
        gone before the align model loads: on an 8 GB CPU-only PC the two
        together are ~1 GB more at the analysis peak."""
        import contextlib
        import gc
        import json
        import tempfile
        import weakref

        class FakeWhisper:
            pass

        refs = []

        def load_model(*_a, **_kw):
            model = FakeWhisper()
            refs.append(weakref.ref(model))
            return model

        @contextlib.contextmanager
        def gpu_model(_name):
            held = []
            try:
                yield held
            finally:
                held.clear()
                gc.collect()

        alive_at_align = []

        class Stop(Exception):
            pass

        def fake_align(*_a, **_kw):
            alive_at_align.append(refs[0]() is not None)
            raise Stop

        _, texts, sung, duration = make_song(n=6, breaks=())
        whisperx = types.ModuleType("whisperx")
        whisperx.load_audio = lambda path: voice(duration, sung)
        qwen = types.ModuleType("qwen_align")
        qwen.is_supported = lambda lang: False
        with stubbed({"whisperx": whisperx, "qwen_align": qwen}), \
                mock.patch.multiple(align, align_with_fallback=fake_align, gpu_model=gpu_model,
                                    load_whisper_model=load_model,
                                    detect_language_multiwindow=lambda model, audio: "en",
                                    get_align_backend=lambda: "whisperx", progress=lambda *a: None,
                                    align_device_for=lambda d: "cpu", compute_type_for=lambda d: "int8"), \
                tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "lyrics.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"lines": texts}, f, ensure_ascii=False)
            with self.assertRaises(Stop):
                align.align_lyrics(path, "vocals.mp3", "cpu", model_name="large-v3-turbo")
        self.assertEqual(alive_at_align, [False])


if __name__ == "__main__":
    unittest.main()
