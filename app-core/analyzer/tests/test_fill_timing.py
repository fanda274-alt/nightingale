"""Tests for lyric fill timing: word ends from the vocal stem and Korean
syllable fill curves.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``. Only
numpy is needed; the GPU/Whisper modules are stubbed.
"""

import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import load  # noqa: E402

# align imports the GPU/Whisper helpers at module level: give it fakes.
align = load("align", fakes={"gpu": {}, "language": {}, "whisper_compat": {}})

import cjk  # noqa: E402
from audio import ALIGNMENT_SAMPLE_RATE as SR, detect_vocal_region, vocal_activity  # noqa: E402


def voice(duration: float, sung: list[tuple[float, float]], level: float = 0.3) -> np.ndarray:
    """A vocal stem: 220 Hz tone during each ``(start, end)``, faint noise elsewhere."""
    rng = np.random.default_rng(0)
    audio = rng.normal(0, 0.001, int(duration * SR)).astype(np.float32)
    t = np.arange(len(audio)) / SR
    for start, end in sung:
        mask = (t >= start) & (t < end)
        audio[mask] += (level * np.sin(2 * np.pi * 220 * t[mask])).astype(np.float32)
    return audio


def seg(*words):
    ws = [dict(word=w, start=s, end=e) for w, s, e in words]
    return {"text": " ".join(w["word"] for w in ws), "start": ws[0]["start"], "end": ws[-1]["end"], "words": ws}


class VocalActivityTest(unittest.TestCase):
    def test_flags_sung_frames_only(self):
        active = vocal_activity(voice(3.0, [(1.0, 2.0)]))
        self.assertFalse(active[: int(0.9 / 0.02)].any())
        self.assertTrue(active[int(1.1 / 0.02): int(1.9 / 0.02)].all())
        self.assertFalse(active[int(2.1 / 0.02):].any())

    def test_silent_audio(self):
        self.assertFalse(vocal_activity(np.zeros(SR, dtype=np.float32)).any())


class VocalRegionTest(unittest.TestCase):
    def test_a_short_phrase_before_or_after_a_breath_is_inside(self):
        audio = voice(40.0, [(5.0, 6.0), (8.0, 20.0), (22.0, 23.0), (25.0, 25.5)])
        self.assertEqual(detect_vocal_region(audio), (4.0, 26.5))

    def test_a_sound_a_silent_gap_away_is_not(self):
        audio = voice(40.0, [(2.0, 3.0), (8.0, 20.0), (24.0, 25.0)])
        self.assertEqual(detect_vocal_region(audio), (7.0, 21.0))


class SettleWordEndsTest(unittest.TestCase):
    def test_spiky_ctc_end_is_extended_to_the_held_note(self):
        segments = [seg(("사랑해", 1.0, 1.1)), seg(("너를", 3.0, 3.2))]
        align._settle_word_ends(segments, voice(5.0, [(1.0, 1.8), (3.0, 3.6)]))
        self.assertAlmostEqual(segments[0]["words"][0]["end"], 1.8, delta=0.03)
        self.assertAlmostEqual(segments[0]["end"], 1.8, delta=0.03)
        self.assertAlmostEqual(segments[1]["words"][0]["end"], 3.6, delta=0.03)

    def test_line_end_held_to_next_line_is_cut_at_the_pause(self):
        # What the old hold produced for LRC lines: the last word lasting until
        # the next line starts, though the singer stopped at 2.0.
        segments = [seg(("보고", 1.0, 1.5), ("싶어", 1.5, 4.0)), seg(("오늘도", 4.0, 4.5))]
        align._settle_word_ends(segments, voice(6.0, [(1.0, 2.0), (4.0, 4.6)]))
        self.assertEqual(segments[0]["words"][0]["end"], 1.5)
        self.assertAlmostEqual(segments[0]["words"][1]["end"], 2.0, delta=0.03)

    def test_legato_word_runs_until_the_next_word(self):
        segments = [seg(("우린", 1.0, 1.2), ("함께", 2.0, 2.3))]
        align._settle_word_ends(segments, voice(4.0, [(1.0, 2.8)]))
        self.assertEqual(segments[0]["words"][0]["end"], 2.0)
        self.assertAlmostEqual(segments[0]["words"][1]["end"], 2.8, delta=0.03)

    def test_a_word_is_not_held_through_an_interlude_the_band_is_heard_in(self):
        # The band left in the vocal stem sounds on until the next line.
        segments = [seg(("사랑해", 1.0, 1.6)), seg(("너를", 20.0, 20.5))]
        align._settle_word_ends(segments, voice(22.0, [(1.0, 21.0)]))
        self.assertAlmostEqual(segments[0]["words"][0]["end"], 4.6, delta=0.03)
        # A long note does end with a breath.
        segments = [seg(("사랑해", 1.0, 1.6)), seg(("너를", 20.0, 20.5))]
        align._settle_word_ends(segments, voice(22.0, [(1.0, 7.0), (20.0, 21.0)]))
        self.assertAlmostEqual(segments[0]["words"][0]["end"], 7.0, delta=0.03)

    def test_stop_consonant_closure_does_not_end_the_word(self):
        segments = [seg(("합니다", 1.0, 1.1))]
        align._settle_word_ends(segments, voice(4.0, [(1.0, 1.4), (1.48, 2.2)]))
        self.assertAlmostEqual(segments[0]["words"][0]["end"], 2.2, delta=0.03)

    def test_word_with_no_sound_keeps_its_end(self):
        segments = [seg(("음", 0.2, 0.4)), seg(("다음", 3.0, 3.2))]
        align._settle_word_ends(segments, voice(4.0, [(3.0, 3.5)]))
        self.assertEqual(segments[0]["words"][0]["end"], 0.4)

    def test_a_word_starting_where_the_sound_stops_keeps_its_length(self):
        for start in (1.99, 2.0):
            segments = [seg(("가", start, 2.4), ("나", 3.0, 3.4))]
            align._settle_word_ends(segments, voice(4.0, [(1.0, 2.0), (3.0, 3.5)]))
            self.assertEqual(segments[0]["words"][0]["end"], 2.4, start)

    def test_a_word_timed_after_the_singing_is_not_held_to_the_next_line(self):
        # The aligner put the last word just behind the singing; what is heard next is the line after the break.
        segments = [seg(("가", 2.1, 2.4)), seg(("나", 20.0, 20.5))]
        align._settle_word_ends(segments, voice(22.0, [(1.0, 2.0), (19.9, 21.0)]))
        self.assertEqual(segments[0]["words"][0]["end"], 2.4)

    def test_a_syllable_timed_after_the_singing_does_not_keep_the_word_going(self):
        # Sung from 1.0 to 1.7 s and again from 3.0 s; the aligner put 해 at 1.8.
        word = {"word": "사랑해", "start": 1.0, "end": 1.9, "_syl": [(1.0, 0.0), (1.25, 1 / 3), (1.8, 2 / 3)]}
        segments = [{"text": "사랑해", "start": 1.0, "end": 1.9, "words": [word]}, seg(("너를", 3.4, 3.9))]
        align._settle_word_ends(segments, voice(5.0, [(1.0, 1.7), (3.0, 4.0)]))
        self.assertAlmostEqual(word["end"], 1.7, delta=0.03)

    def test_breath_inside_a_timed_word_does_not_end_it_before_its_last_syllable(self):
        # "사랑해" with a breath between 랑 and 해: 해 is sung from 1.8, so the
        # word must not end (fill completely) at the breath at 1.5.
        word = {"word": "사랑해", "start": 1.0, "end": 1.1, "_syl": [(1.0, 0.0), (1.25, 1 / 3), (1.8, 2 / 3)]}
        segments = [{"text": "사랑해", "start": 1.0, "end": 1.1, "words": [word]}, seg(("너를", 4.0, 4.2))]
        align._settle_word_ends(segments, voice(5.0, [(1.0, 1.5), (1.8, 2.6), (4.0, 4.5)]))
        self.assertAlmostEqual(word["end"], 2.6, delta=0.03)
        align._finalize_fill_marks(segments)
        self.assertEqual(len(word["fill"]), 3)

    def test_never_runs_into_the_next_word(self):
        segments = [seg(("하나", 1.0, 1.2), ("둘", 1.5, 1.7))]
        align._settle_word_ends(segments, voice(3.0, [(1.0, 2.0)]))
        self.assertEqual(segments[0]["words"][0]["end"], 1.5)


class SyllableMarksTest(unittest.TestCase):
    def chars(self, word, starts):
        # Like WhisperX: an untimed char has no start/end keys.
        return [
            {"char": c} if s is None else {"char": c, "start": s, "end": s + 0.05}
            for c, s in zip(word, starts)
        ]

    def test_each_syllable_reached_when_it_starts(self):
        marks = cjk.syllable_fill_marks("사랑해", self.chars("사랑해", [1.0, 1.3, 1.6]))
        self.assertEqual(marks, [(1.0, 0.0), (1.3, 1 / 3), (1.6, 2 / 3)])

    def test_punctuation_and_untimed_chars_are_skipped(self):
        chars = self.chars("사랑해,", [1.0, None, 1.6, 1.7])
        marks = cjk.syllable_fill_marks("사랑해,", chars)
        # The comma is narrower than a syllable.
        self.assertEqual(marks, [(1.0, 0.0), (1.6, 2 / 3.3)])

    def test_digits_and_latin_letters_take_their_narrower_width(self):
        # "2002년에": the speech model times only 년 and 에. The four digits
        # are narrower than Hangul, so 년 starts about half way across the
        # word, not two thirds: at its onset the colour must not cover 년.
        marks = cjk.syllable_fill_marks("2002년에", self.chars("2002년에", [None] * 4 + [1.0, 1.4]))
        self.assertEqual([t for t, _ in marks], [1.0, 1.4])
        self.assertAlmostEqual(marks[0][1], 2.2 / 4.2, delta=0.02)
        self.assertAlmostEqual(marks[1][1], 3.2 / 4.2, delta=0.02)
        # Pure Hangul words keep one equal share per syllable.
        marks = cjk.syllable_fill_marks("사랑해", self.chars("사랑해", [1.0, 1.3, 1.6]))
        self.assertEqual([round(f, 6) for _, f in marks], [0.0, round(1 / 3, 6), round(2 / 3, 6)])

    def test_mismatched_chars_give_none(self):
        self.assertIsNone(cjk.syllable_fill_marks("사랑해", self.chars("사랑", [1.0, 1.3])))
        self.assertIsNone(cjk.syllable_fill_marks("사랑", self.chars("사람", [1.0, 1.3])))

    def test_single_syllable_gives_none(self):
        self.assertIsNone(cjk.syllable_fill_marks("너", self.chars("너", [1.0])))


class KoreanAlignmentMappingTest(unittest.TestCase):
    def align_result(self):
        chars = []
        for text, starts in (("사랑해", [1.0, 1.3, 1.6]), (" ", [2.4]), ("너를", [2.5, 2.7])):
            for c, s in zip(text, starts):
                chars.append({"char": c, "start": s, "end": s + 0.05})
        return {"segments": [{
            "text": "사랑해 너를",
            "words": [
                {"word": "사랑해", "start": 1.0, "end": 1.65},
                {"word": "너를", "start": 2.5, "end": 2.75},
            ],
            "chars": chars,
        }]}

    def test_char_groups_follow_words(self):
        collected = align._collect_aligned(self.align_result())
        self.assertEqual(["".join(c["char"] for c in w["chars"]) for w in collected], ["사랑해", "너를"])

    def test_char_groups_dropped_when_they_do_not_spell_the_words(self):
        result = self.align_result()
        result["segments"][0]["words"][1]["word"] = "너랑"
        self.assertNotIn("chars", align._collect_aligned(result)[0])

    def test_korean_words_get_a_fill_curve(self):
        segments = align._map_words_to_lines(self.align_result(), ["사랑해 너를"], [[]], "ko")
        segments[0]["words"][0]["end"] = 2.2  # as if the note were held to 2.2
        align._finalize_fill_marks(segments)
        first, second = segments[0]["words"]
        self.assertEqual(first["fill"], [[0.0, 0.0], [0.25, 0.333], [0.5, 0.667]])
        self.assertEqual(second["fill"], [[0.0, 0.0], [0.8, 0.5]])
        self.assertNotIn("_syl", first)

    def test_other_languages_get_no_curve(self):
        segments = align._map_words_to_lines(self.align_result(), ["사랑해 너를"], [[]], "en")
        align._finalize_fill_marks(segments)
        self.assertNotIn("fill", segments[0]["words"][0])

    def test_knots_outside_a_trimmed_word_are_dropped(self):
        words = [{"word": "사랑해", "start": 1.3, "end": 2.0, "_syl": [(1.0, 0.0), (1.3, 1 / 3), (1.6, 2 / 3)]}]
        align._finalize_fill_marks([{"words": words}])
        self.assertEqual(words[0]["fill"], [[0.0, 0.333], [0.429, 0.667]])


if __name__ == "__main__":
    unittest.main()
