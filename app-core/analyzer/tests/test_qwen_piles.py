"""Tests for words the Qwen aligner piles up on one instant, and for which
aligner runs where.

In one pass over a whole song the Qwen aligner puts whole lines on a single
instant, mostly from a repeated chorus on; the player then never shows them.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``. Only
numpy is needed; whisperx and the aligners are replaced by fakes.
"""

import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import load, stubbed  # noqa: E402

import resources  # noqa: E402
from audio import ALIGNMENT_SAMPLE_RATE as SR, vocal_activity  # noqa: E402

align, transcribe = load("align", "transcribe", fakes={"gpu": {}, "language": {}, "whisper_compat": {}})

LINES = ["바람이 불어요", "그대는 지금 행복한가요", "나는 여기에 서있어", "언젠가 만날 우리의 날에", "안녕 잘가"]
SUNG = ((2, 4), (10.3, 22), (30, 31))
# Lines 2-4 are sung from 10.3 to 22 s; the aligner puts nine of their ten
# words on 10.32, the last one there too but until 15.1.
PILED = [(2, 3), (3, 4)] + [(10.32, 10.32)] * 9 + [(10.32, 15.1), (30, 30.4), (30.4, 31)]
PLACED = [(2, 3), (3, 4)] + [(10.4 + i, 11.2 + i) for i in range(10)] + [(30, 30.4), (30.4, 31)]

LOW = resources.MachineInfo(total_gb=7.7, available_gb=4.0, physical_cores=4, logical_cores=8)
FULL = resources.MachineInfo(total_gb=31.7, available_gb=16.6, physical_cores=16, logical_cores=24)


def vocals(duration=35):
    t = np.arange(duration * SR) / SR
    audio = np.zeros_like(t)
    for start, end in SUNG:
        sung = (t >= start) & (t < end)
        audio[sung] = 0.3 * np.sin(2 * np.pi * 220 * t[sung])
    return audio.astype(np.float32)


def timed_words(times, lines=LINES):
    words = [word for line in lines for word in line.split()]
    return [{"word": w, "start": float(s), "end": float(e)} for w, (s, e) in zip(words, times, strict=True)]


class QwenAlignerTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(resources.set_active_profile, None)
        self.qwen_calls = 0
        self.wav2vec2_calls = 0
        self.wav2vec2_parts = []

    def run_align(self, qwen_times, *, lines=LINES, machine=FULL, wav2vec2_error=None,
                  wav2vec2_times=PLACED):
        """``align_lyrics`` with the qwen backend; the fake wav2vec2 aligner
        places every word sung in the part it is given, right unless told
        otherwise."""
        audio = vocals()

        def qwen_align(*args):
            self.qwen_calls += 1
            return {"segments": [{"text": "", "words": timed_words(qwen_times, lines)}]}

        def wav2vec2(raw_segments, *args, **kwargs):
            self.wav2vec2_calls += 1
            if wav2vec2_error is not None:
                raise wav2vec2_error
            (part,) = raw_segments
            self.wav2vec2_parts.append((part["start"], part["end"]))
            words = timed_words(wav2vec2_times, lines) if wav2vec2_times else []
            words = [w for w in words if part["start"] <= w["start"] < part["end"]]
            return {"segments": [{"text": part["text"], "words": words}]}

        qwen = types.ModuleType("qwen_align")
        qwen.QwenUnsupportedError = type("QwenUnsupportedError", (Exception,), {})
        qwen.is_supported = lambda language: True
        qwen.qwen_align_with_cpu_fallback = qwen_align
        whisperx = types.ModuleType("whisperx")
        whisperx.load_audio = lambda path: audio
        profile = resources.select_profile("cpu", machine=machine)
        with stubbed({"whisperx": whisperx, "qwen_align": qwen}), \
                resources.using_profile(profile), \
                mock.patch.multiple(align, align_with_fallback=wav2vec2,
                                    get_align_backend=lambda: "qwen", progress=lambda *a: None,
                                    align_device_for=lambda d: "cpu", compute_type_for=lambda d: "int8"), \
                tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "lyrics.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"lines": lines}, f)
            return align.align_lyrics(path, "vocals.wav", "cpu", language_override="ko")

    def assert_every_line_is_readable(self, segments, lines=LINES):
        self.assertEqual([s["text"] for s in segments], lines)
        for segment in segments:
            self.assertGreater(segment["end"] - segment["start"], 0.5, segment["text"])
            for word in segment["words"]:
                self.assertGreater(word["end"], word["start"], word["word"])
        starts = [w["start"] for s in segments for w in s["words"]]
        self.assertEqual(starts, sorted(starts))

    def test_only_the_lines_around_a_pile_go_to_wav2vec2(self):
        lines = ["바람이 불어요", "노을이 져요", "그대는 행복한가요", "나는 여기에", "언젠가 만날", "다시 만나요",
                 "안녕 잘가", "내일 봐요"]
        good = [(2, 2.5), (2.5, 3), (3, 3.5), (3.5, 4), (10.4, 11), (11, 12), (13, 14), (14, 15), (16, 17),
                (17, 18), (19, 20), (20, 21), (30, 30.2), (30.2, 30.5), (30.5, 30.7), (30.7, 31)]
        # The fourth line and the start of the fifth sit on one instant.
        qwen = good[:6] + [(13, 13)] * 3 + [(13, 18)] + good[10:]
        heard = [(start + 0.1, end + 0.1) for start, end in good]
        segments = self.run_align(qwen, lines=lines, wav2vec2_times=heard)["segments"]

        self.assertEqual([s["text"] for s in segments], lines)
        # From the line before the pile up to the line after it: the aligner is
        # off there too. Everywhere else its words stay.
        self.assertEqual(self.wav2vec2_parts, [(10.4, 30.0)])
        starts = [s["start"] for s in segments]
        self.assertEqual(starts[:2] + starts[6:], [2.0, 3.0, 30.0, 30.5])
        self.assertEqual(starts[2:6], [10.5, 13.1, 16.1, 19.1])

    def test_two_piles_close_together_are_one_part(self):
        lines = LINES + ["그날 그때처럼", "다시 또"]
        times = PLACED + [(31, 31.2), (31.2, 31.4), (32, 32.3), (32.3, 32.6)]
        qwen = PILED + [(31, 31), (31, 31), (31, 31), (31, 32)]
        self.run_align(qwen, lines=lines, wav2vec2_times=times)
        self.assertEqual(self.wav2vec2_calls, 1)

    def test_a_long_line_is_realigned_as_one(self):
        # Shown as two lines of ten and two words, but one line for the aligner.
        long = "가 나 다 라 마 바 사 아 자 차 카 타"
        lines = ["바람이 불어요", "노을이 져요", long, "나는 여기에", "안녕 잘가", "내일 봐요"]
        good = [(2, 2.5), (2.5, 3), (3, 3.5), (3.5, 4)] + [(10.4 + i / 2, 10.9 + i / 2) for i in range(12)] + [
            (17, 18), (18, 19), (20, 21), (21, 22), (30, 30.5), (30.5, 31)]
        qwen = good[:16] + [(17, 17), (17, 17)] + good[18:]
        qwen[14] = qwen[15] = (17, 17)
        segments = self.run_align(qwen, lines=lines, wav2vec2_times=good)["segments"]
        self.assertEqual(self.wav2vec2_parts, [(10.4, 30.0)])
        words = [w for s in segments for w in s["words"]]
        self.assertEqual([w["word"] for w in words], " ".join(lines).split())
        self.assertEqual([w["start"] for w in words], [start for start, _ in good])
        self.assertEqual({key for s in segments for key in s}, {"text", "start", "end", "words"})

    def test_a_part_wav2vec2_loses_lines_in_is_not_used(self):
        segments = self.run_align(PILED, wav2vec2_times=[(-1, -1)] * 12 + PLACED[12:])["segments"]
        self.assertEqual(self.wav2vec2_calls, 1)
        self.assert_every_line_is_readable(segments)

    def test_a_pile_over_the_whole_song_is_realigned_whole(self):
        segments = self.run_align(PILED)["segments"]
        self.assertEqual((self.qwen_calls, self.wav2vec2_calls), (1, 1))
        self.assertAlmostEqual(segments[1]["start"], 10.4, delta=0.05)
        self.assert_every_line_is_readable(segments)

    def test_without_wav2vec2_the_piled_words_share_the_singing(self):
        error = OSError("We couldn't connect to 'https://huggingface.co'")
        segments = self.run_align(PILED, wav2vec2_error=error)["segments"]
        self.assert_every_line_is_readable(segments)
        # The words around the pile stay where the aligner put them.
        self.assertEqual([w["start"] for w in segments[0]["words"]], [2.0, 3.0])
        self.assertEqual([w["start"] for w in segments[4]["words"]], [30.0, 30.4])
        # The piled ones are estimates, spread over 10.3-22 s.
        self.assertTrue(all(w["estimated"] for s in segments[1:4] for w in s["words"]))
        self.assertLess(segments[3]["end"], 22.1)
        self.assertGreater(segments[3]["start"], 15)

    def test_a_song_wav2vec2_places_nothing_in_keeps_the_qwen_lines(self):
        segments = self.run_align(PILED, wav2vec2_times=None)["segments"]
        self.assertEqual((self.qwen_calls, self.wav2vec2_calls), (1, 1))
        self.assert_every_line_is_readable(segments)

    def test_a_good_qwen_result_is_kept(self):
        segments = self.run_align(PLACED)["segments"]
        self.assertEqual((self.qwen_calls, self.wav2vec2_calls), (1, 0))
        self.assertEqual([w["start"] for w in segments[1]["words"]], [10.4, 11.4, 12.4])
        self.assertFalse(any(w.get("estimated") for s in segments for w in s["words"]))

    def test_little_memory_uses_wav2vec2(self):
        self.run_align(PLACED, machine=LOW)
        self.assertEqual((self.qwen_calls, self.wav2vec2_calls), (0, 1))

    def test_little_memory_still_uses_qwen_when_wav2vec2_cannot_load(self):
        error = OSError("We couldn't connect to 'https://huggingface.co'")
        segments = self.run_align(PILED, machine=LOW, wav2vec2_error=error)["segments"]
        self.assertEqual((self.qwen_calls, self.wav2vec2_calls), (1, 1))
        self.assert_every_line_is_readable(segments)

    def test_running_out_of_memory_does_not_load_the_larger_qwen(self):
        with self.assertRaises(MemoryError):
            self.run_align(PLACED, machine=LOW, wav2vec2_error=MemoryError())
        self.assertEqual(self.qwen_calls, 0)


class QwenTranscriptionTest(unittest.TestCase):
    """The same aligner for the words Whisper heard (no lyrics)."""

    def setUp(self):
        self.addCleanup(resources.set_active_profile, None)

    def build(self, *, machine, wav2vec2_error=None):
        calls = []

        def qwen_align(*args):
            calls.append("qwen")
            return {"segments": [{"text": " ".join(LINES), "words": timed_words(PILED)}]}

        def wav2vec2(*args, **kwargs):
            calls.append("wav2vec2")
            if wav2vec2_error is not None:
                raise wav2vec2_error
            return {"segments": [{"text": " ".join(LINES), "start": 2.0, "end": 31.0,
                                  "words": timed_words(PLACED)}]}

        qwen = types.ModuleType("qwen_align")
        qwen.QwenUnsupportedError = type("QwenUnsupportedError", (Exception,), {})
        qwen.is_supported = lambda language: True
        qwen.qwen_align_with_cpu_fallback = qwen_align
        heard = [{"text": " ".join(LINES), "start": 2.0, "end": 31.0}]
        with stubbed({"qwen_align": qwen}), \
                resources.using_profile(resources.select_profile("cpu", machine=machine)), \
                mock.patch.multiple(transcribe, align_with_fallback=wav2vec2,
                                    get_align_backend=lambda: "qwen", progress=lambda *a: None):
            result = transcribe._align_and_build(heard, vocals(), "ko", "cpu")
        return calls, [w for s in result["segments"] for w in s["words"]]

    def test_every_word_gets_some_time(self):
        calls, words = self.build(machine=FULL)
        self.assertEqual(calls, ["qwen"])
        self.assertEqual(len(words), len(PILED))
        self.assertEqual([w["word"] for w in words if w["end"] <= w["start"]], [])

    def test_little_memory_uses_wav2vec2(self):
        self.assertEqual(self.build(machine=LOW)[0], ["wav2vec2"])

    def test_little_memory_still_uses_qwen_when_wav2vec2_cannot_load(self):
        calls, words = self.build(machine=LOW, wav2vec2_error=OSError("offline"))
        self.assertEqual(calls, ["wav2vec2", "qwen"])
        self.assertEqual(len(words), len(PILED))


class SpreadTest(unittest.TestCase):
    def test_words_faster_than_anyone_sings_are_spread_too(self):
        # The clinic PC's pattern: 4 words in 0.08 s, then more on its end.
        times = [(10.24, 10.24)] * 3 + [(10.24, 10.32)] + [(10.32, 10.32)] * 5 + [(10.32, 15)]
        words = timed_words([(2, 3), (3, 4)] + times + [(30, 30.4), (30.4, 31)])
        align.spread_piled_words(words, vocal_activity(vocals()), 35.0)
        piled = words[2:12]
        self.assertTrue(all(w["end"] - w["start"] > 0.3 for w in piled), piled)
        self.assertGreaterEqual(piled[0]["start"], 10.24)
        self.assertEqual(words[12]["start"], 30.0)

    def test_a_pile_at_the_end_of_the_song_stays_inside_it(self):
        words = timed_words(PLACED[:-2] + [(34.5, 34.5)] * 2)
        align.spread_piled_words(words, vocal_activity(vocals()), 35.0)
        self.assertGreater(words[-1]["start"], words[-2]["start"])
        self.assertLessEqual(words[-1]["end"], 35.0)


if __name__ == "__main__":
    unittest.main()
