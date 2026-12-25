"""Tests for how the Qwen aligner is used: lyrics without line times are
timed passage by passage, words it piles up get some time, and which aligner
runs where.

In one pass over a whole song the Qwen aligner puts lines far from where they
are sung and whole lines on a single instant, mostly from a repeated chorus on.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``. Only
numpy is needed; whisperx and the aligners are replaced by fakes.
"""

import contextlib
import itertools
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
SUNG = ((2, 4), (10.3, 22), (30, 32.5))
# Lines 2-4 are sung from 10.3 to 22 s; the aligner puts nine of their ten
# words on 10.32, the last one there too but until 15.1.
PILED = [(2, 3), (3, 4)] + [(10.32, 10.32)] * 9 + [(10.32, 15.1), (30, 31), (31, 32.5)]
PLACED = [(2, 3), (3, 4)] + [(10.4 + i, 11.2 + i) for i in range(10)] + [(30, 31), (31, 32.5)]

LOW = resources.MachineInfo(total_gb=7.7, available_gb=4.0, physical_cores=4, logical_cores=8)
FULL = resources.MachineInfo(total_gb=31.7, available_gb=16.6, physical_cores=16, logical_cores=24)


def vocals(duration=35, parts=SUNG):
    t = np.arange(duration * SR) / SR
    audio = np.zeros_like(t)
    for start, end in parts:
        sung = (t >= start) & (t < end)
        audio[sung] = 0.3 * np.sin(2 * np.pi * 220 * t[sung])
    return audio.astype(np.float32)


def timed_words(times, lines=LINES):
    words = [word for line in lines for word in line.split()]
    return [{"word": w, "start": float(s), "end": float(e)} for w, (s, e) in zip(words, times, strict=True)]


def wav2vec2_segment(text, words):
    chars = []
    for word in words:
        if word["end"] <= word["start"]:
            del word["start"], word["end"]
        if chars:
            chars.append({"char": " "})
        size = len(word["word"])
        for i, char in enumerate(word["word"]):
            chars.append({"char": char})
            if "start" in word:
                chars[-1]["start"] = word["start"] + (word["end"] - word["start"]) * i / size
    return {"text": text, "words": words, "chars": chars}


class QwenAlignerTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(resources.set_active_profile, None)
        self.calls = []
        self.passages = []
        self.given = []

    def run_align(self, qwen_times, *, lines=LINES, windows=None, machine=FULL, wav2vec2_error=None,
                  wav2vec2_times=PLACED, qwen_error=None, loses=(), audio=None):
        """``align_lyrics`` with the qwen backend. The fake aligners give every
        word its time from the list, whatever part of the song they are given;
        ``loses`` are the passages the fake Qwen returns nothing for.
        ``given`` keeps what each run of Qwen got, ``passages`` that of the last."""
        audio = vocals() if audio is None else audio

        def qwen_align(raw_segments, *args):
            self.calls.append("qwen")
            if qwen_error is not None:
                raise qwen_error
            words = iter(timed_words(qwen_times, lines))
            of_line = {line: [next(words) for _ in line.split()] for line in lines}
            self.passages = []
            self.given.append(self.passages)
            out = []
            for index, part in enumerate(raw_segments):
                self.passages.append((part["text"].split("\n"), part["start"], part["end"]))
                found = [dict(word) for line in part["text"].split("\n") for word in of_line[line]]
                out.append({"text": part["text"], "words": [] if index in loses else found})
            return {"segments": out}

        def wav2vec2(raw_segments, *args, **kwargs):
            self.calls.append("wav2vec2")
            if wav2vec2_error is not None:
                raise wav2vec2_error
            words = iter(timed_words(wav2vec2_times, lines) if wav2vec2_times else [])
            return {"segments": [
                wav2vec2_segment(part["text"], list(itertools.islice(words, len(part["text"].split()))))
                for part in raw_segments
            ]}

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
                json.dump({"lines": lines, "windows": windows}, f)
            return align.align_lyrics(path, "vocals.wav", "cpu", language_override="ko")

    def assert_every_line_is_readable(self, segments, lines=LINES):
        self.assertEqual([s["text"] for s in segments], lines)
        for segment in segments:
            self.assertGreater(segment["end"] - segment["start"], 0.5, segment["text"])
            for word in segment["words"]:
                self.assertGreater(word["end"], word["start"], word["word"])
        starts = [w["start"] for s in segments for w in s["words"]]
        self.assertEqual(starts, sorted(starts))

    # Eight lines of two words over 70 s, with long pauses after the second and
    # sixth line and a shorter one after the fifth.
    LONG = ["바람이 불어요", "노을이 져요", "그대는 행복한가요", "나는 여기에", "언젠가 만날", "다시 만나요",
            "안녕 잘가", "내일 봐요"]
    LONG_STARTS = [2, 5, 22, 25, 28, 42, 64, 69]
    LONG_TIMES = [t for s in LONG_STARTS for t in ((s, s + 1), (s + 1, s + 3))]

    def long_vocals(self):
        return vocals(80, tuple((s, s + 3) for s in self.LONG_STARTS))

    def run_long(self, qwen_times=LONG_TIMES, **kwargs):
        # wav2vec2 hears every word a little late.
        heard = [(s + 0.25, e) for s, e in self.LONG_TIMES]
        return self.run_align(qwen_times, lines=self.LONG, audio=self.long_vocals(),
                              **{"wav2vec2_times": heard, **kwargs})["segments"]

    def test_qwen_times_passages_cut_at_the_widest_pauses(self):
        segments = self.run_long()
        # Qwen runs once more before that, to check the lines around the pauses.
        self.assertEqual(self.calls, ["wav2vec2", "qwen", "qwen"])
        self.assertEqual([lines for lines, _, _ in self.passages],
                         [self.LONG[:2], self.LONG[2:6], self.LONG[6:]])
        for (_, start, end), (first, last) in zip(self.passages, [(2, 8), (22, 45), (64, 72)]):
            self.assertAlmostEqual(start, first, delta=0.1)
            self.assertAlmostEqual(end, last + 0.3, delta=0.1)
        self.assertEqual([s["text"] for s in segments], self.LONG)
        self.assertEqual([s["start"] for s in segments], self.LONG_STARTS)
        self.assertEqual({key for s in segments for key in s}, {"text", "start", "end", "words"})

    def test_syllables_keep_the_times_wav2vec2_heard(self):
        # "바람이" is sung from 2 to 3 s for Qwen and from 2.1 s for wav2vec2.
        heard = [(s + 0.1, e) for s, e in self.LONG_TIMES]
        # The two disagree on when "불어요" (3-5 s) starts and "져요" (6-8 s) ends.
        heard[1], heard[3] = (3.6, 5), (6.1, 11)
        words = [w for s in self.run_long(wav2vec2_times=heard) for w in s["words"]]
        self.assertEqual(words[0]["fill"], [[0.4, 0.333], [0.7, 0.667]])
        self.assertNotIn("fill", words[1])
        self.assertNotIn("fill", words[3])
        self.assertTrue(all("fill" in w for w in words[4:]))
        self.assertFalse(any("_syl" in w for w in words))

    def test_a_line_wav2vec2_did_not_place_goes_with_the_one_before(self):
        heard = list(self.LONG_TIMES)
        heard[10] = heard[11] = (0, 0)
        segments = self.run_long(wav2vec2_times=heard)
        self.assertEqual([lines for lines, _, _ in self.passages], [self.LONG[:6], self.LONG[6:]])
        # It is sung somewhere in the pause after that line.
        self.assertAlmostEqual(self.passages[0][2], 64, delta=0.4)
        self.assertEqual([s["text"] for s in segments], self.LONG)

    def test_a_long_line_stays_whole_for_the_aligner(self):
        # Shown as two lines of ten and two words.
        long = "가 나 다 라 마 바 사 아 자 차 카 타"
        lines = ["바람이 불어요", long, "안녕 잘가"]
        times = [(2, 3), (3, 4)] + [(10.4 + i / 2, 10.9 + i / 2) for i in range(12)] + [(30, 30.4), (30.4, 31)]
        segments = self.run_align(times, lines=lines, wav2vec2_times=times)["segments"]
        self.assertEqual([line for part, _, _ in self.passages for line in part], lines)
        words = [w for s in segments for w in s["words"]]
        self.assertEqual([w["word"] for w in words], " ".join(lines).split())
        self.assertEqual([w["start"] for w in words], [start for start, _ in times])
        self.assertEqual({key for s in segments for key in s}, {"text", "start", "end", "words"})

    def test_a_line_torn_apart_by_an_interlude_is_aligned_on_the_side_it_is_sung(self):
        # Line 6 is sung before the interlude (45-64 s) and line 7 after it, but
        # wav2vec2 hears a word of each on the other side.
        for word, time, borders in ((11, (63.8, 64.2), (45.4, 63.9)), (12, (45.1, 45.2), (45.3, 63.9))):
            with self.subTest(word=word):
                heard = list(self.LONG_TIMES)
                heard[word] = time
                self.run_long(wav2vec2_times=heard)
                self.assertEqual([lines for lines, _, _ in self.passages],
                                 [self.LONG[:2], self.LONG[2:6], self.LONG[6:]])
                self.assertAlmostEqual(self.passages[1][2], borders[0], delta=0.2)
                self.assertAlmostEqual(self.passages[2][1], borders[1], delta=0.2)

    def test_a_line_wav2vec2_puts_on_the_wrong_side_of_an_interlude_is_moved(self):
        # Line 6 is the last one before the interlude (45-64 s), line 7 the first after it.
        for line, times in ((5, [(64, 64.2), (64.2, 64.4)]), (6, [(44.4, 44.6), (44.6, 45)])):
            with self.subTest(line=line):
                heard = list(self.LONG_TIMES)
                heard[2 * line:2 * line + 2] = times
                if line == 5:
                    heard[12] = (64.4, 65)
                segments = self.run_long(wav2vec2_times=heard)
                self.assertEqual([lines for lines, _, _ in self.passages],
                                 [self.LONG[:2], self.LONG[2:6], self.LONG[6:]])
                self.assertAlmostEqual(self.passages[1][2], 45.3, delta=0.2)
                self.assertAlmostEqual(self.passages[2][1], 63.7, delta=0.2)
                self.assertEqual([s["start"] for s in segments], self.LONG_STARTS)

    def test_a_word_qwen_leaves_across_an_interlude_does_not_move_its_line(self):
        for word, time in ((11, (64.1, 64.2)), (12, (44.9, 45))):
            with self.subTest(word=word):
                qwen = list(self.LONG_TIMES)
                qwen[word] = time
                self.run_long(qwen)
                self.assertEqual([lines for lines, _, _ in self.passages],
                                 [self.LONG[:2], self.LONG[2:6], self.LONG[6:]])

    def test_a_line_stays_when_qwen_moves_it_past_the_line_after_it(self):
        # wav2vec2 has every line in its place. Qwen, hearing both sides of the
        # interlude (45-64 s) in one go, puts line 6 in the singing of line 7, or
        # line 7 in that of line 6.
        after = [(65, 65.5), (65.5, 66), (66, 66.5), (66.5, 67)]
        before = [(36, 37), (37, 38), (41, 42), (42, 44)]
        for side, times in (("after", after), ("before", before)):
            with self.subTest(side):
                qwen = list(self.LONG_TIMES)
                qwen[10:14] = times
                self.run_long(qwen)
                self.assertEqual([lines for lines, _, _ in self.passages],
                                 [self.LONG[:2], self.LONG[2:6], self.LONG[6:]])

    def test_lines_stay_when_qwen_moves_more_than_one_over_an_interlude(self):
        qwen = list(self.LONG_TIMES)
        qwen[8:12] = [(62, 62.5), (62.5, 63), (63, 63.5), (63.5, 64)]
        self.run_long(qwen)
        self.assertEqual([lines for lines, _, _ in self.passages],
                         [self.LONG[:2], self.LONG[2:6], self.LONG[6:]])

    def test_a_very_long_interlude_does_not_keep_qwen_from_the_song(self):
        times = self.LONG_TIMES[:12] + [(s + 300, e + 300) for s, e in self.LONG_TIMES[12:]]
        audio = vocals(380, tuple((s + 300 * (s > 60), s + 3 + 300 * (s > 60)) for s in self.LONG_STARTS))
        self.run_align(times, lines=self.LONG, wav2vec2_times=times, audio=audio)
        self.assertEqual([lines for lines, _, _ in self.passages],
                         [self.LONG[:2], self.LONG[2:6], self.LONG[6:]])
        self.assertLess(max(end - start for window in self.given for _, start, end in window), 120)

    # Most of the second passage (lines 3-5, sung 22-31) sits on one instant.
    LONG_PILED = LONG_TIMES[:4] + [(22.4, 22.4)] * 6 + LONG_TIMES[10:]

    def test_lines_qwen_piles_up_keep_the_wav2vec2_timing(self):
        segments = self.run_long(self.LONG_PILED)
        self.assert_every_line_is_readable(segments, self.LONG)
        self.assertEqual([s["start"] for s in segments], [2, 5, 22.25, 25.25, 28.25, 42, 64, 69])

    def test_piled_words_share_the_singing_of_their_own_passage(self):
        # wav2vec2 is no help: it crams the same lines into half a second.
        heard = [(s + 0.25, e) for s, e in self.LONG_TIMES]
        heard[4:10] = [(22.25 + i / 10, 22.3 + i / 10) for i in range(6)]
        segments = self.run_long(self.LONG_PILED, wav2vec2_times=heard)
        self.assert_every_line_is_readable(segments, self.LONG)
        starts = [s["start"] for s in segments]
        self.assertEqual(starts[:2] + starts[5:], [2, 5, 42, 64, 69])
        self.assertTrue(all(w["estimated"] for s in segments[2:5] for w in s["words"]))
        self.assertGreaterEqual(starts[2], 22)
        self.assertLess(segments[4]["end"], 31.4)

    def test_words_qwen_times_after_the_song_are_sung_in_the_last_passage(self):
        qwen = self.LONG_TIMES[:13] + [(85, 86), (90, 91), (95, 99)]
        segments = self.run_long(qwen)
        self.assert_every_line_is_readable(segments, self.LONG)
        self.assertEqual(segments[6]["start"], 64)
        self.assertLess(segments[7]["end"], 72.4)
        self.assertGreater(segments[7]["start"], 65)

    def test_lines_stay_in_order_where_two_passages_meet(self):
        # Sung without a pause for 40 s: the passages overlap by their padding,
        # and in the second one Qwen starts within the line before.
        lines = [f"{a}{b} 노래" for a in "가나다라" for b in "마바사아자"]
        times = [(2 + i, 3 + i) for i in range(40)]
        qwen = list(times)
        audio = vocals(45, ((2, 42),))
        self.run_align(times, lines=lines, wav2vec2_times=times, audio=audio)
        cut = 2 * len(self.passages[0][0])
        qwen[cut] = (times[cut][0] - 0.3, times[cut][1])
        segments = self.run_align(qwen, lines=lines, wav2vec2_times=times, audio=audio)["segments"]
        words = [w for s in segments for w in s["words"]]
        self.assertEqual([(a, b) for a, b in zip(words, words[1:]) if b["start"] < a["end"]], [])

    def test_a_passage_qwen_finds_nothing_in_keeps_the_wav2vec2_timing(self):
        segments = self.run_long(loses={1})
        self.assertEqual([s["start"] for s in segments], [2, 5, 22.25, 25.25, 28.25, 42.25, 64, 69])

    def test_without_qwen_the_song_keeps_the_wav2vec2_timing(self):
        for error in (RuntimeError("no model"), MemoryError()):
            with self.subTest(error=error):
                self.calls.clear()
                segments = self.run_long(qwen_error=error)
                self.assertEqual(self.calls, ["wav2vec2", "qwen"])
                self.assertEqual([s["start"] for s in segments], [s + 0.25 for s in self.LONG_STARTS])

    def test_without_wav2vec2_qwen_times_the_whole_song(self):
        error = OSError("We couldn't connect to 'https://huggingface.co'")
        segments = self.run_align(PILED, wav2vec2_error=error)["segments"]
        self.assertEqual([part[0] for part in self.passages], [LINES])
        self.assert_every_line_is_readable(segments)
        # The words around the pile stay where the aligner put them.
        self.assertEqual([w["start"] for w in segments[0]["words"]], [2.0, 3.0])
        self.assertEqual([w["start"] for w in segments[4]["words"]], [30.0, 31.0])
        # The piled ones are estimates, spread over 10.3-22 s.
        self.assertTrue(all(w["estimated"] for s in segments[1:4] for w in s["words"]))
        self.assertLess(segments[3]["end"], 22.1)
        self.assertGreater(segments[3]["start"], 15)

    def test_a_song_wav2vec2_places_nothing_in_is_timed_by_qwen_alone(self):
        segments = self.run_align(PILED, wav2vec2_times=None)["segments"]
        self.assertEqual(self.calls, ["wav2vec2", "qwen"])
        self.assertEqual([part[0] for part in self.passages], [LINES])
        self.assert_every_line_is_readable(segments)

    def run_with_line_times(self, qwen_times=LONG_TIMES, **kwargs):
        windows = [{"start": s, "end": e} for s, e in zip(self.LONG_STARTS, self.LONG_STARTS[1:] + [73])]
        heard = [(s + 0.1, e) for s, e in self.LONG_TIMES]
        result = self.run_align(qwen_times, lines=self.LONG, windows=windows,
                                **{"wav2vec2_times": heard, "audio": self.long_vocals(), **kwargs})
        self.assertEqual((self.calls, result["timing"]), (["qwen", "wav2vec2"], "lrc_sync"))
        self.assert_every_line_is_readable(result["segments"], self.LONG)
        return result["segments"]

    def test_with_line_times_piled_words_stay_in_their_line(self):
        qwen = list(self.LONG_TIMES)
        qwen[4] = qwen[5] = (22.1, 22.1)
        segments = self.run_with_line_times(qwen)
        self.assertEqual([s["start"] for s in segments], [2, 5, 22.1, 25, 28, 42, 64, 69])

    def test_with_line_times_syllables_keep_the_times_wav2vec2_heard(self):
        segments = self.run_with_line_times()
        self.assertEqual([s["start"] for s in segments], self.LONG_STARTS)
        words = [w for s in segments for w in s["words"]]
        self.assertEqual(words[0]["fill"], [[0.4, 0.333], [0.7, 0.667]])
        self.assertTrue(all("fill" in w for w in words))

    # The second line, sung from 5 s on, is piled up on its last syllable.
    LATE = [*LONG_TIMES[:2], (7.8, 7.8), (7.8, 7.8), *LONG_TIMES[4:]]

    def test_with_line_times_a_line_qwen_piles_up_keeps_the_wav2vec2_timing(self):
        # Its five syllables are held for four seconds.
        audio = vocals(80, ((2, 9), *((s, s + 3) for s in self.LONG_STARTS[2:])))
        heard = [*self.LONG_TIMES[:2], (5.1, 7), (7, 9), *self.LONG_TIMES[4:]]
        segments = self.run_with_line_times(self.LATE, wav2vec2_times=heard, audio=audio)
        self.assertEqual([s["start"] for s in segments], [2, 5.1, 22, 25, 28, 42, 64, 69])

    def test_with_line_times_a_line_wav2vec2_stretches_over_a_pause_stays(self):
        heard = [*self.LONG_TIMES[:2], (5.1, 6), (11, 11.5), *self.LONG_TIMES[4:]]
        segments = self.run_with_line_times(self.LATE, wav2vec2_times=heard)
        self.assertEqual([s["start"] for s in segments], [2, 7.8, 22, 25, 28, 42, 64, 69])

    def test_with_line_times_a_piled_line_never_runs_into_the_ones_around_it(self):
        for heard in ([(1.5, 5), (6, 8)], [(5.1, 7), (22.5, 24)]):
            with self.subTest(heard=heard):
                self.calls.clear()
                segments = self.run_with_line_times(
                    self.LATE, wav2vec2_times=[*self.LONG_TIMES[:2], *heard, *self.LONG_TIMES[4:]])
                self.assertEqual([s["start"] for s in segments], [2, 7.8, 22, 25, 28, 42, 64, 69])

    def test_with_line_times_qwen_is_enough_when_wav2vec2_fails(self):
        for error in (OSError("We couldn't connect to 'https://huggingface.co'"), MemoryError()):
            with self.subTest(error=error):
                self.calls.clear()
                segments = self.run_with_line_times(wav2vec2_error=error)
                self.assertEqual([s["start"] for s in segments], self.LONG_STARTS)

    def test_little_memory_uses_wav2vec2(self):
        self.run_align(PLACED, machine=LOW)
        self.assertEqual(self.calls, ["wav2vec2"])

    def test_little_memory_still_uses_qwen_when_wav2vec2_cannot_load(self):
        error = OSError("We couldn't connect to 'https://huggingface.co'")
        segments = self.run_align(PILED, machine=LOW, wav2vec2_error=error)["segments"]
        self.assertEqual(self.calls, ["wav2vec2", "qwen"])
        self.assert_every_line_is_readable(segments)

    def test_running_out_of_memory_does_not_load_the_larger_qwen(self):
        for machine in (LOW, FULL):
            with self.subTest(machine=machine), self.assertRaises(MemoryError):
                self.run_align(PLACED, machine=machine, wav2vec2_error=MemoryError())
        self.assertEqual(self.calls, ["wav2vec2"] * 2)


class QwenBatchTest(unittest.TestCase):
    def batches(self, device, profile):
        """How many of ten segments every pass of the model gets."""
        sizes = []

        class Processor:
            def prepare_forced_aligner_inputs(self, audio, transcript, language):
                sizes.append(len(audio))
                return mock.MagicMock(), transcript

            def decode_forced_alignment(self, word_lists, **_):
                return [[{"text": text, "start_time": 0.1, "end_time": 0.5}] for text in word_lists]

        model = mock.MagicMock()
        model.to.return_value = model
        transformers = {
            "AutoProcessor": mock.Mock(from_pretrained=lambda *a, **k: Processor()),
            "AutoModelForTokenClassification": mock.Mock(from_pretrained=lambda *a, **k: model),
        }
        torch = {"is_tensor": lambda x: False, "inference_mode": contextlib.nullcontext,
                 "bfloat16": "bfloat16", "float32": "float32"}
        gpu = {"gpu_model": lambda label: contextlib.nullcontext([])}
        with stubbed({"transformers": transformers, "torch": torch, "gpu": gpu, "whisper_compat": {"detect_device": None}},
                     fresh=["qwen_align"]), \
                resources.using_profile(resources.select_profile(device, machine=profile)):
            import qwen_align
            result = qwen_align.qwen_align(
                [{"text": str(i), "start": i, "end": i + 1} for i in range(10)],
                np.zeros(10 * SR, np.float32), "ko", device,
            )
        self.assertEqual([w["word"] for w in result["word_segments"]], [str(i) for i in range(10)])
        return sizes

    def test_the_cpu_takes_two_segments_at_a_time(self):
        # A larger batch only needs more memory there.
        self.assertEqual(self.batches("cpu", FULL), [2] * 5)
        self.assertEqual(self.batches("cuda", FULL), [8, 2])


class QwenTranscriptionTest(unittest.TestCase):
    """The same aligner for the words Whisper heard (no lyrics)."""

    def setUp(self):
        self.addCleanup(resources.set_active_profile, None)

    HEARD = [{"text": " ".join(LINES), "start": 2.0, "end": 33.0}]

    def build(self, *, machine=FULL, wav2vec2_error=None, heard=HEARD, times=PILED, audio=None, wav2vec2_words=None):
        calls = []

        def qwen_align(raw_segments, *args):
            calls.append("qwen")
            words = iter(times)
            return {"segments": [
                {"text": seg["text"], "words": [
                    {"word": w, "start": float(s), "end": float(e)}
                    for w, (s, e) in zip(seg["text"].split(), words)
                ]}
                for seg in raw_segments
            ]}

        def wav2vec2(*args, **kwargs):
            calls.append("wav2vec2")
            if wav2vec2_error is not None:
                raise wav2vec2_error
            timed = wav2vec2_words or timed_words(PLACED)
            return {"segments": [{"text": " ".join(w["word"] for w in timed), "start": 2.0, "end": 33.0,
                                  "words": timed}]}

        qwen = types.ModuleType("qwen_align")
        qwen.QwenUnsupportedError = type("QwenUnsupportedError", (Exception,), {})
        qwen.is_supported = lambda language: True
        qwen.qwen_align_with_cpu_fallback = qwen_align
        audio = vocals() if audio is None else audio
        with stubbed({"qwen_align": qwen}), \
                resources.using_profile(resources.select_profile("cpu", machine=machine)), \
                mock.patch.multiple(transcribe, align_with_fallback=wav2vec2,
                                    get_align_backend=lambda: "qwen", progress=lambda *a: None):
            result = transcribe._build_result_from_raw_segments(
                heard, audio, "ko", len(audio) / SR, "cpu", None, "whisper",
            )
        self.segments = result["segments"]
        return calls, [w for s in self.segments for w in s["words"]]

    def test_every_word_gets_some_time(self):
        calls, words = self.build()
        self.assertEqual(calls, ["qwen"])
        self.assertEqual(len(words), len(PILED))
        self.assertEqual([w["word"] for w in words if w["end"] <= w["start"]], [])

    def test_little_memory_uses_wav2vec2(self):
        self.assertEqual(self.build(machine=LOW)[0], ["wav2vec2"])

    def test_little_memory_still_uses_qwen_when_wav2vec2_cannot_load(self):
        calls, words = self.build(machine=LOW, wav2vec2_error=OSError("offline"))
        self.assertEqual(calls, ["wav2vec2", "qwen"])
        self.assertEqual(len(words), len(PILED))

    def test_little_memory_ends_a_word_before_a_pause_with_the_singing_too(self):
        # wav2vec2 stretches the last word before a pause up to the next one.
        text = "바람이 불어요 그대는 지금 행복한가요 정말"
        times = [(2, 2.5), (2.5, 3), (3, 20), (20, 21), (21, 22), (22, 24)]
        _, words = self.build(machine=LOW, heard=[{"text": text, "start": 2.0, "end": 26.0}],
                              audio=vocals(30, ((2, 4), (20, 24))),
                              wav2vec2_words=timed_words(times, [text]))
        self.assertAlmostEqual(words[2]["end"], 4.0, delta=0.1)
        self.assertEqual([len(s["words"]) for s in self.segments], [3, 3])

    def test_a_long_line_is_cut_at_a_breath_when_the_singing_runs_on(self):
        # Sung without a pause: only the aligner tells that the line ends after
        # the seventh word.
        text = "하나 둘 셋 넷 다섯 여섯 일곱 여덟 아홉 열 하나 둘 셋 넷"
        starts = [2 + 0.5 * i + 0.3 * (i >= 7) for i in range(14)]
        times = [(s, s + 0.45) for s in starts]
        heard = [{"text": text, "start": 2.0, "end": 10.0}]
        for machine in (LOW, FULL):
            with self.subTest(machine.total_gb):
                self.build(machine=machine, heard=heard, times=times, audio=vocals(12, ((2, 10),)),
                           wav2vec2_words=timed_words(times, [text]))
                self.assertEqual([len(s["words"]) for s in self.segments], [7, 7])
                self.assertAlmostEqual(self.segments[0]["end"], starts[7], delta=0.05)
                self.assertFalse([w for s in self.segments for w in s["words"] if "_cut" in w])

    def test_a_pile_in_one_part_leaves_the_next_part_alone(self):
        # Whisper hears up to 30 s at once; the first part is one pile, partly
        # after its own end, and more than can be sung there.
        text = " ".join(a + b + "다라마바사" for a in "가나하아자" for b in "고노도로모보")
        first = {"text": text, "start": 2.0, "end": 10.0}
        second = {"text": "나는 여기에 서있어", "start": 10.0, "end": 16.0}
        times = [(4, 4)] * 20 + [(14, 14)] * 10 + [(10.2, 11), (11.5, 12), (13, 15)]
        _, words = self.build(heard=[first, second], times=times, audio=vocals(20, ((2, 16),)))
        self.assertEqual([w["start"] for w in words[30:]], [10.2, 11.5, 13])
        self.assertLess(words[29]["start"], 10)
        self.assertLessEqual(words[29]["end"], 10.2)
        self.assertEqual([w for w in words if w["end"] <= w["start"]], [])

    def test_a_word_before_a_pause_ends_with_the_singing(self):
        heard = [{"text": "바람이 불어요 그대는 지금 행복한가요 정말", "start": 2.0, "end": 26.0}]
        times = [(2, 2.5), (2.5, 3), (3, 20), (20, 21), (21, 22), (22, 24)]
        _, words = self.build(heard=heard, times=times, audio=vocals(30, ((2, 4), (20, 24))))
        self.assertAlmostEqual(words[2]["end"], 4.0, delta=0.1)
        # The pause is a gap between two lines now.
        self.assertEqual([len(s["words"]) for s in self.segments], [3, 3])


class DisplayLineTest(unittest.TestCase):
    """Transcribed words grouped into lines."""

    def lines(self, *times):
        words = [{"word": f"말{i}", "start": s, "end": e} for i, (s, e) in enumerate(times)]
        return [(seg["start"], seg["end"]) for seg in transcribe._build_segments(words)]

    def test_a_short_line_is_not_joined_across_an_interlude(self):
        verse = [(30, 31), (31, 32), (32, 33), (33, 34)]
        # Two words, then 18 s without singing.
        self.assertEqual(self.lines((10, 11), (11, 12), *verse), [(10, 12), (30, 34)])
        self.assertEqual(self.lines(*verse, (60, 61)), [(30, 34), (60, 61)])
        self.assertEqual(self.lines(*verse, (39, 40), (60, 61), (61, 62), (62, 63)),
                         [(30, 34), (39, 40), (60, 63)])

    def test_words_with_a_breath_between_them_stay_one_line(self):
        self.assertEqual(self.lines((1, 2), (4.5, 5), (7.5, 8)), [(1, 8)])


class LoopTest(unittest.TestCase):
    """Whisper stuck on one phrase until it runs out of tokens."""

    def shorten(self, text, seconds, language="ko"):
        return transcribe._without_loop({"text": text, "start": 10.0, "end": 10.0 + seconds}, language)["text"]

    def test_a_looped_phrase_is_repeated_as_often_as_it_can_be_sung(self):
        phrase = " 달려가자 저 바다 끝까지"
        short = self.shorten(" 나는 여기에 서있어" + phrase * 58, 25.4)
        times = short.count(phrase)
        self.assertEqual(short, " 나는 여기에 서있어" + phrase * times)
        self.assertTrue(4 <= times <= 9, times)

    def test_a_loop_cut_off_in_its_phrase_and_one_without_spaces(self):
        self.assertLess(len(self.shorten("너를 사랑해 " * 100 + "너를", 20)), 60 * 7)
        self.assertLess(len(self.shorten("愛してる" * 100, 20, "ja")), 60 * 4)

    def test_a_fast_rap_without_a_loop_is_unchanged(self):
        rng = np.random.default_rng(1)
        words = ["".join(rng.choice(list("가나다라마바사아자차카타파하"), 3)) for _ in range(120)]
        for text in (" ".join(words), " ".join(words[:60] + ["예예예"] * 5 + words[60:])):
            self.assertEqual(self.shorten(text, 20), text)

    def test_a_repeated_chorus_at_a_singable_pace_is_unchanged(self):
        for text, seconds in (("달려가자 저 바다 끝까지 " * 10, 25), ("라라라라 " * 30, 12)):
            self.assertEqual(self.shorten(text, seconds), text)


class SpreadTest(unittest.TestCase):
    def test_words_faster_than_anyone_sings_are_spread_too(self):
        # The clinic PC's pattern: 4 words in 0.08 s, then more on its end.
        times = [(10.24, 10.24)] * 3 + [(10.24, 10.32)] + [(10.32, 10.32)] * 5 + [(10.32, 15)]
        words = timed_words([(2, 3), (3, 4)] + times + [(30, 30.4), (30.4, 31)])
        align.spread_piled_words(words, vocal_activity(vocals()), 1.0, 35.0)
        piled = words[2:12]
        self.assertTrue(all(w["end"] - w["start"] > 0.3 for w in piled), piled)
        self.assertGreaterEqual(piled[0]["start"], 10.24)
        self.assertEqual(words[12]["start"], 30.0)

    def test_a_pile_at_the_end_of_the_song_stays_inside_it(self):
        words = timed_words(PLACED[:-2] + [(34.5, 34.5)] * 2)
        align.spread_piled_words(words, vocal_activity(vocals()), 1.0, 35.0)
        self.assertGreater(words[-1]["start"], words[-2]["start"])
        self.assertLessEqual(words[-1]["end"], 35.0)


if __name__ == "__main__":
    unittest.main()
