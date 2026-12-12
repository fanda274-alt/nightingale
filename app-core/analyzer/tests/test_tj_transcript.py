"""Tests for using TJ karaoke video timing in the analysis pipeline.

``tj_timing.time_lyrics`` is mocked; the speech/GPU modules are stubbed so
only numpy is needed.
"""

import json
import math
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import load  # noqa: E402

import tj_timing  # noqa: E402

# pipeline and tj_transcript import the speech/GPU modules at module level:
# give them fakes (loaded together so pipeline uses this tj_transcript).
pipeline, tt = load("pipeline", "tj_transcript", fakes={
    name: {} for name in ("gpu", "language", "whisper_compat", "key_detect", "stems", "transcribe")
})

LINES = [f"가사 {i}번 줄 노래" for i in range(10)]


def tj_segments(lines, skip=(), t0=10.0, estimated=()):
    """What time_lyrics returns: one segment per shown line, words 0.5 s apart."""
    segs = []
    t = t0
    for li, line in enumerate(lines):
        words = []
        for wi, tok in enumerate(line.split()):
            w = {"word": tok, "start": round(t, 3), "end": round(t + 0.4, 3),
                 "_syl": [(t, 0.0), (t + 0.2, 0.5)]}
            if (li, wi) in estimated:
                w["estimated"] = True
                del w["_syl"]
            words.append(w)
            t += 0.5
        t += 1.0
        if li in skip:
            continue
        segs.append({"text": line, "start": words[0]["start"], "end": words[-1]["end"], "words": words})
    return segs


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.video = self.path("h_tj.mp4", b"video")
        self.audio = self.path("song.mp3", b"audio")
        self.lyrics = self.write_lyrics(LINES)
        for target in (tt, pipeline):
            p = mock.patch.object(target, "progress")
            p.start()
            self.addCleanup(p.stop)

    def path(self, name, data=None):
        p = os.path.join(self.tmp.name, name)
        if data is not None:
            with open(p, "wb") as f:
                f.write(data)
        return p

    def write_lyrics(self, lines):
        p = self.path("lyrics.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"lines": lines}, f, ensure_ascii=False)
        return p

    def run_tj(self, segments=None, side_effect=None, language=None, sync=None, lines=LINES):
        stats = {"coverage": 0.95, "tempo": 1.02, "offset": 3.0}
        kwargs = {"side_effect": side_effect} if side_effect else {
            "return_value": (segments if segments is not None else tj_segments(lines), stats)}
        with mock.patch.object(tj_timing, "time_lyrics", **kwargs) as tl:
            out = tt.try_tj_transcript(self.video, self.audio, self.lyrics,
                                       language_override=language, sync_audio_path=sync)
        return out, tl


class TranscriptShapeTest(Base):
    def test_full_timing_becomes_lyrics_transcript(self):
        out, tl = self.run_tj()
        self.assertEqual(out["source"], "lyrics")
        self.assertEqual(out["timing"], "tj")
        self.assertEqual(out["language"], "ko")
        self.assertEqual([s["text"] for s in out["segments"]], LINES)
        self.assertEqual(tl.call_args.args, (self.video, self.audio, LINES))
        self.assertIsNone(tl.call_args.kwargs["sync_audio"])
        for seg in out["segments"]:
            for w in seg["words"]:
                self.assertEqual(w["lead"], 0.0)
                self.assertNotIn("_syl", w)
                self.assertIn("fill", w)
        json.dumps(out)  # serialisable as written to the cache
        self.assertEqual(out["timing_stats"]["lines_filled"], 0)

    def test_markup_is_removed_before_timing_and_notes_kept(self):
        self.lyrics = self.write_lyrics(["{사랑|love} 해요", "두번째 줄"])
        segs = tj_segments(["사랑 해요", "두번째 줄"])
        out, tl = self.run_tj(segs, lines=["사랑 해요", "두번째 줄"])
        self.assertEqual(tl.call_args.args[2], ["사랑 해요", "두번째 줄"])
        self.assertEqual(out["segments"][0]["words"][0].get("reading"), "love")

    def test_credit_and_section_lines_are_not_lyric_lines(self):
        # LRCLIB copies credits into Korean lyrics; TJ never shows them, and
        # counted as missing lines they made a short song fall back to AI.
        lines = LINES[:4]
        self.lyrics = self.write_lyrics(["작사 : 김작사", "작곡 : 이작곡", "[Chorus]"] + lines)
        out, tl = self.run_tj(tj_segments(lines), lines=lines)
        self.assertEqual(tl.call_args.args[2], lines)
        self.assertIsNotNone(out)
        self.assertEqual([s["text"] for s in out["segments"]], lines)
        self.assertEqual(out["timing_stats"]["lines_on_screen"], 1.0)

    def test_title_and_translation_lines_are_not_lyric_lines(self):
        # Same cleaning as alignment: the "Artist - Title" header at 00:00,
        # a credit without a colon and a translation sharing a line's stamp.
        lines = LINES[:3]
        raw = ["아이유 (IU) - 밤편지", "작곡 이작곡", lines[0], "romanized first line", lines[1], lines[2]]
        stamps = [0.0, 0.5, 12.0, 12.0, 15.0, 18.0]
        p = self.path("lyrics.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"lines": raw, "windows": [{"start": s, "end": s + 3.0} for s in stamps]},
                      f, ensure_ascii=False)
        self.lyrics = p
        out, tl = self.run_tj(tj_segments(lines), lines=lines)
        self.assertEqual(tl.call_args.args[2], lines)

    def test_language_override_wins_and_latin_needs_one(self):
        lines = ["hello my love", "good night"]
        self.lyrics = self.write_lyrics(lines)
        out, _ = self.run_tj(tj_segments(lines), lines=lines)
        self.assertIsNone(out)  # language unknown without a model -> AI path
        out, _ = self.run_tj(tj_segments(lines), language="en", lines=lines)
        self.assertEqual(out["language"], "en")
        self.assertEqual(out["segments"][0]["text"], "hello my love")

    def test_long_lines_are_split(self):
        line = " ".join(f"말{i}" for i in range(14))
        self.lyrics = self.write_lyrics([line])
        out, _ = self.run_tj(tj_segments([line]), lines=[line])
        self.assertEqual([len(s["words"]) for s in out["segments"]], [10, 4])
        self.assertTrue(all(w["lead"] == 0.0 for s in out["segments"] for w in s["words"]))

    def test_instrumental_stem_is_the_sync_reference(self):
        stem = self.path("h_instrumental_C_1.0.mp3", b"mp3")
        fake = mock.sentinel.audio
        with mock.patch.object(tj_timing, "load_audio", return_value=fake) as load:
            _, tl = self.run_tj(sync=stem)
        load.assert_called_once_with(stem, tj_timing.SYNC_SR)
        self.assertIs(tl.call_args.kwargs["sync_audio"], fake)

    def test_unreadable_stem_falls_back_to_the_mix(self):
        stem = self.path("h_instrumental_C_1.0.mp3", b"mp3")
        with mock.patch.object(tj_timing, "load_audio", side_effect=tj_timing.TjTimingError("x")):
            out, tl = self.run_tj(sync=stem)
        self.assertIsNotNone(out)
        self.assertIsNone(tl.call_args.kwargs["sync_audio"])


class CoverageTest(Base):
    def test_one_missing_line_is_spread_over_its_gap(self):
        out, _ = self.run_tj(tj_segments(LINES, skip={4}))
        self.assertEqual([s["text"] for s in out["segments"]], LINES)
        seg3, seg4, seg5 = out["segments"][3:6]
        self.assertTrue(all(w.get("estimated") for w in seg4["words"]))
        self.assertGreaterEqual(seg4["start"], seg3["end"])
        self.assertLessEqual(seg4["end"], seg5["start"])
        self.assertEqual(out["timing_stats"]["lines_filled"], 1)

    def test_missing_last_line_goes_after_the_last_timed_line(self):
        out, _ = self.run_tj(tj_segments(LINES, skip={9}))
        last, prev = out["segments"][-1], out["segments"][-2]
        self.assertEqual(last["text"], LINES[9])
        self.assertGreaterEqual(last["start"], prev["end"])

    def test_missing_first_line_goes_before_never_below_zero(self):
        out, _ = self.run_tj(tj_segments(LINES, skip={0}, t0=1.0))
        first = out["segments"][0]
        self.assertEqual(first["text"], LINES[0])
        self.assertGreaterEqual(first["start"], 0.0)
        self.assertLessEqual(first["end"], out["segments"][1]["start"])

    def test_repeated_line_keeps_its_own_place(self):
        # The song opens with one line sung twice; the first time is not on
        # screen. Its second time must not be taken for the first.
        lines = [LINES[1]] + LINES
        self.lyrics = self.write_lyrics(lines)
        segs = tj_segments(lines, skip={0})
        for li, seg in enumerate(segs, start=1):
            seg["_line"] = li
        out, _ = self.run_tj(segs, lines=lines)
        first, second = out["segments"][0], out["segments"][1]
        self.assertEqual(second["start"], segs[0]["start"])
        self.assertTrue(all(w.get("estimated") for w in first["words"]))
        self.assertLessEqual(first["end"], second["start"])
        self.assertTrue(all("_line" not in seg for seg in out["segments"]))

    def test_too_few_lines_falls_back(self):
        out, _ = self.run_tj(tj_segments(LINES, skip={2, 7}))
        self.assertIsNone(out)

    def test_lines_estimated_by_time_lyrics_do_not_count_as_on_screen(self):
        # time_lyrics itself spreads the words of unseen lines over their gap
        # (all marked estimated) instead of leaving the line out.
        est = {(li, wi) for li in (2, 7) for wi in range(4)}
        out, _ = self.run_tj(tj_segments(LINES, estimated=est))
        self.assertIsNone(out)
        # One such line is still fine.
        est = {(4, wi) for wi in range(4)}
        out, _ = self.run_tj(tj_segments(LINES, estimated=est))
        self.assertIsNotNone(out)
        self.assertEqual(out["timing_stats"]["lines_on_screen"], 0.9)

    def test_too_many_estimated_words_falls_back(self):
        est = {(li, wi) for li in range(10) for wi in range(4) if wi < 2}
        out, _ = self.run_tj(tj_segments(LINES, estimated=est))
        self.assertIsNone(out)


class FailureTest(Base):
    def test_timing_error_falls_back(self):
        out, _ = self.run_tj(side_effect=tj_timing.TjTimingError("no wipe"))
        self.assertIsNone(out)

    def test_any_exception_falls_back(self):
        out, _ = self.run_tj(side_effect=MemoryError())
        self.assertIsNone(out)

    def test_bad_times_fall_back(self):
        segs = tj_segments(LINES)
        segs[3]["words"][1]["end"] = math.nan
        self.assertIsNone(self.run_tj(segs)[0])
        segs = tj_segments(LINES)
        segs[3]["words"][1]["end"] = segs[3]["words"][1]["start"] - 1
        self.assertIsNone(self.run_tj(segs)[0])
        segs = tj_segments(LINES, t0=-3.0)
        self.assertIsNone(self.run_tj(segs)[0])

    def test_slightly_negative_start_is_clamped(self):
        segs = tj_segments(LINES, t0=-0.2)
        out, _ = self.run_tj(segs)
        self.assertEqual(out["segments"][0]["start"], 0.0)

    def test_held_last_word_ends_where_the_next_line_starts(self):
        # The last syllable of "노래" is held (its box trails on screen) past
        # the moment the next line's wipe starts.
        segs = tj_segments(LINES)
        held, nxt = segs[2]["words"][-1], segs[3]["words"][0]
        held["end"] = nxt["start"] + 0.3
        segs[2]["end"] = held["end"]
        out, _ = self.run_tj(segs)
        line2, line3 = out["segments"][2], out["segments"][3]
        last, first = line2["words"][-1], line3["words"][0]
        self.assertEqual(last["end"], first["start"])
        self.assertLessEqual(line2["end"], line3["start"])
        # The next line starts with its first word, which fills from there.
        self.assertEqual(line3["start"], first["start"])
        # The syllable knot (래 at 17.7) is placed on the word's final span.
        self.assertEqual(last["fill"], [[0.0, 0.0], [0.133, 0.5]])

    def test_unknown_segment_text_falls_back(self):
        segs = tj_segments(LINES)
        segs[2]["text"] = "엉뚱한 줄"
        self.assertIsNone(self.run_tj(segs)[0])

    def test_missing_video_skips_without_calling(self):
        os.remove(self.video)
        out, tl = self.run_tj()
        self.assertIsNone(out)
        tl.assert_not_called()

    def test_unreadable_video_reports_why(self):
        unused = []
        with mock.patch.object(tj_timing, "time_lyrics", side_effect=RuntimeError("no wipe found")):
            out = tt.try_tj_transcript(self.video, self.audio, self.lyrics,
                                       language_override="ko", unused=unused)
        self.assertIsNone(out)
        self.assertEqual(unused, ["RuntimeError: no wipe found"])

    def test_out_of_memory_is_not_reported_unreadable(self):
        for err in (MemoryError(), RuntimeError("[enforce fail at alloc_cpu.cpp:117] "
                                                "DefaultCPUAllocator: not enough memory")):
            unused = []
            with mock.patch.object(tj_timing, "time_lyrics", side_effect=err):
                out = tt.try_tj_transcript(self.video, self.audio, self.lyrics,
                                           language_override="ko", unused=unused)
            self.assertIsNone(out)
            self.assertEqual(unused, [], repr(err))

    def test_video_that_could_not_be_opened_is_not_reported_unreadable(self):
        # An antivirus holding the fresh download, or no ffmpeg: a later try may read it.
        for err in (PermissionError("the karaoke video could not be opened"), FileNotFoundError("ffmpeg")):
            unused = []
            with mock.patch.object(tj_timing, "time_lyrics", side_effect=err):
                out = tt.try_tj_transcript(self.video, self.audio, self.lyrics,
                                           language_override="ko", unused=unused)
            self.assertIsNone(out)
            self.assertEqual(unused, [], repr(err))

    def test_lyrics_in_an_unknown_language_do_not_mark_the_video_unreadable(self):
        # English lyrics with no language stored yet: nothing is wrong with the
        # video, and once the language is known it should still be tried.
        lyrics = self.write_lyrics(["Hold me closer tonight", "Never let me go"])
        unused = []
        with mock.patch.object(tj_timing, "time_lyrics") as tl:
            out = tt.try_tj_transcript(self.video, self.audio, lyrics, unused=unused)
        self.assertIsNone(out)
        tl.assert_not_called()
        self.assertEqual(unused, [])

    def test_missing_video_is_not_reported_unreadable(self):
        os.remove(self.video)
        unused = []
        self.assertIsNone(tt.try_tj_transcript(self.video, self.audio, self.lyrics, unused=unused))
        self.assertEqual(unused, [])


class PipelineTest(Base):
    def run_pipeline(self, tj_result, tj_video="video", tj_error=None):
        calls = {}
        out_dir = self.path("cache")

        def fake_align(*a, **kw):
            calls["align"] = kw
            return {"language": "ko", "segments": [], "source": "lyrics"}

        def fake_tj(*a, unused=None, **kw):
            if tj_error is not None and unused is not None:
                unused.append(tj_error)
            return tj_result

        model_factory = mock.Mock(return_value="model")
        with mock.patch.object(pipeline, "detect_key_or_none", return_value="C"), \
                mock.patch.object(pipeline, "separate_and_cache", return_value="vocals.mp3"), \
                mock.patch.object(pipeline, "hard_free_gpu"), mock.patch.object(pipeline, "log_vram"), \
                mock.patch.object(pipeline, "try_tj_transcript", side_effect=fake_tj) as tj, \
                mock.patch.object(pipeline, "transcribe_or_align", side_effect=fake_align):
            pipeline.run_pipeline(
                self.audio, out_dir, "h", "cpu",
                lyrics_path=self.lyrics, language_override="ko",
                whisper_model=model_factory,
                tj_video=self.video if tj_video == "video" else tj_video,
            )
        with open(os.path.join(out_dir, "h_transcript.json"), encoding="utf-8") as f:
            written = json.load(f)
        return written, calls, tj, model_factory

    def test_tj_transcript_is_used_and_ai_skipped(self):
        result = {"language": "ko", "segments": [{"text": "x"}], "source": "lyrics", "timing": "tj"}
        written, calls, tj, model_factory = self.run_pipeline(result)
        self.assertNotIn("align", calls)
        model_factory.assert_not_called()  # no speech model loaded at all
        self.assertEqual(written["timing"], "tj")
        self.assertEqual(written["key"], "C")
        self.assertEqual(written["tempo"], 1.0)
        args, kwargs = tj.call_args
        self.assertEqual(args, (self.video, self.audio, self.lyrics))
        self.assertEqual(kwargs["language_override"], "ko")
        self.assertEqual(kwargs["sync_audio_path"],
                         os.path.join(self.path("cache"), "h_instrumental_C_1.0.mp3"))

    def test_fallback_runs_the_usual_alignment(self):
        written, calls, tj, model_factory = self.run_pipeline(None)
        self.assertIn("align", calls)
        self.assertEqual(calls["align"]["lyrics_path"], self.lyrics)
        self.assertEqual(calls["align"]["whisper_model"], "model")
        self.assertNotIn("timing", written)
        self.assertNotIn("tj_unused", written)

    def test_unreadable_video_is_noted_in_the_transcript(self):
        written, calls, _, _ = self.run_pipeline(None, tj_error="TjTranscriptError: only 10% on screen")
        self.assertIn("align", calls)
        self.assertEqual(written["tj_unused"], "TjTranscriptError: only 10% on screen")

    def test_without_video_tj_is_not_tried(self):
        _, calls, tj, _ = self.run_pipeline(None, tj_video=None)
        tj.assert_not_called()
        self.assertIn("align", calls)

    def test_instrumental_path_matches_separation_cache(self):
        self.assertEqual(
            pipeline.instrumental_stem_path("/c", "h", "F#", 1.0),
            os.path.join("/c", "h_instrumental_F#_1.0.mp3"),
        )


if __name__ == "__main__":
    unittest.main()
