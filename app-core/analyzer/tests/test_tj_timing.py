"""Tests for tj_timing: reading lyric timing from a TJ-style karaoke video.

The end-to-end tests render short synthetic karaoke videos with tj_synth
(needs ffmpeg with libx264 and Pillow) and score the timing read back against
the known truth. They are skipped when ffmpeg or Pillow is missing.
"""

import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _stubs  # noqa: E402,F401  (puts the analyzer on sys.path)

import tj_timing as T  # noqa: E402

try:
    import PIL  # noqa: F401

    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

HAVE_FFMPEG = shutil.which(os.environ.get("FFMPEG_PATH", "ffmpeg")) is not None and shutil.which("ffmpeg") is not None
E2E = HAVE_FFMPEG and HAVE_PIL


class _Quiet:
    """Silence the module's progress log during a test."""

    def __enter__(self):
        self._log = T._log
        T._log = lambda msg: None

    def __exit__(self, *exc):
        T._log = self._log


def _errors(S, score, layouts, fetched, segments, extra_prefix="라라라"):
    """Start/end errors (seconds) of every timed word that is on screen."""
    truth = S.truth_words(score, layouts)
    src, ti = [], 0
    for line in fetched:
        for _ in line.split():
            if line.startswith(extra_prefix):
                src.append(None)
            else:
                src.append(ti)
                ti += 1
    got = [w for seg in segments for w in seg["words"]]
    assert len(got) == len(src), (len(got), len(src))
    starts, ends = [], []
    for w, k in zip(got, src):
        if k is None or w.get("estimated"):
            continue
        text, s, e = truth[k][:3]
        assert text == w["word"], (text, w["word"])
        starts.append(w["start"] - s)
        ends.append(w["end"] - e)
    return np.abs(starts), np.abs(ends)


@unittest.skipUnless(E2E, "needs ffmpeg and Pillow")
class TjVideoTest(unittest.TestCase):
    """One short clip per look; each is rendered once and read once."""

    LINES = [
        "하나 둘 세어 보다가",
        "어느새 별이 떠오르네",
        "괜찮아 천천히 가도 돼",
        "내일은 또 다른 하루니까",
        "손을 잡고 노래해 봐",
        "환한 햇살 아래서",
    ]

    @classmethod
    def setUpClass(cls):
        import tj_synth as S

        cls.S = S
        cls.tmp = tempfile.mkdtemp(prefix="tj_test_")
        cls.score = S.make_score(4, cls.LINES)
        cls.orig = S.render_audio(cls.score, karaoke=False)
        cls.orig_path = os.path.join(cls.tmp, "orig.wav")
        S.write_wav(cls.orig_path, cls.orig)
        cls.tj_audio = S.render_audio(cls.score, karaoke=True)
        lines = cls.LINES
        # Lyrics as a lyrics site might have them: two screen lines joined into
        # one, and a line TJ never shows.
        cls.fetched = [lines[0], lines[1] + " " + lines[2], "라라라 라라라 라라라"] + lines[3:]
        cls.font = S.find_font()
        cls.cache = {}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _video(self, name, style=None, font="default"):
        if name not in self.cache:
            font_path = self.font if font == "default" else font
            path = os.path.join(self.tmp, name + ".mp4")
            layouts = self.S.render_video(self.score, path, self.tj_audio, font_path, style=style)
            self.cache[name] = (path, layouts)
        return self.cache[name]

    def _read(self, name, style=None, font="default", lines=None):
        path, layouts = self._video(name, style, font)
        with _Quiet():
            segments, stats = T.time_lyrics(path, self.orig_path, lines or self.fetched)
        return layouts, segments, stats

    def _check(self, layouts, segments, stats, med=0.08, p95=0.3):
        starts, ends = _errors(self.S, self.score, layouts, self.fetched, segments)
        self.assertGreaterEqual(len(starts), 20)
        self.assertLess(float(np.median(starts)), med, f"start errors {np.round(starts, 3)}")
        self.assertLess(float(np.percentile(starts, 95)), p95, f"start errors {np.round(starts, 3)}")
        self.assertLess(float(np.median(ends)), med + 0.02, f"end errors {np.round(ends, 3)}")
        self.assertLess(float(np.percentile(ends, 95)), p95, f"end errors {np.round(ends, 3)}")
        self.assertGreaterEqual(stats["coverage"], 0.8)
        self.assertAlmostEqual(stats["tempo"], 1 / self.S.TJ_RATE, delta=0.01)

    def test_plain_video(self):
        layouts, segments, stats = self._read("plain")
        self._check(layouts, segments, stats)
        # Every screen line found, nothing invented for the extra lyric line.
        self.assertEqual(stats["lines"], len(self.LINES))
        extra = [s for s in segments if s["text"].startswith("라라라")]
        self.assertTrue(all(w.get("estimated") for s in extra for w in s["words"]))
        # Fill knots rise through each word.
        for seg in segments:
            for w in seg["words"]:
                ts = [t for t, _ in w.get("_syl", [])]
                self.assertEqual(ts, sorted(ts))
                if ts:
                    self.assertGreaterEqual(ts[0], w["start"] - 1e-3)
                    self.assertLessEqual(ts[-1], w["end"] + 1e-3)

    def test_duet_busy_background_low_bitrate(self):
        style = self.S.Style(duet=self.S.PINK, background="busy", crf=34, instant_swap=True)
        layouts, segments, stats = self._read("duet_busy", style)
        self._check(layouts, segments, stats)

    def test_pink_cards_countdown(self):
        style = self.S.Style(sung=self.S.PINK, title_in_rows=True, ending_card=True, countdown=True)
        layouts, segments, stats = self._read("pink_cards", style)
        self._check(layouts, segments, stats)

    def test_real_tj_looks(self):
        # What real TJ videos may add (docs/tj_video_layout.md): a third,
        # purple colour for both singers, a 남/여 note beside each line,
        # countdown dots, yellow backing parts, shaded letters with a thick
        # outline and a shadow, "간주중" in a break and a logo in the corner.
        S = self.S
        style = S.Style(duet=S.PINK, trio=S.PURPLE, marker=True, countdown=True, chorus_yellow=True,
                        outline=4.0, shadow=True, interlude=True, logo="corner")
        layouts, segments, stats = self._read("tj_looks", style)
        self._check(layouts, segments, stats)
        starts, _ = _errors(S, self.score, layouts, self.fetched, segments)
        self.assertLess(float(starts.max()), 0.3, f"start errors {np.round(starts, 3)}")

    def test_line_wiped_as_soon_as_it_appears(self):
        # Each line comes up only 0.05 s before its wipe starts: its first
        # syllables are white for a frame or two. They did not count as text,
        # so every line lost its start and the lyrics no longer fit (rejected).
        style = self.S.Style(lead=0.05)
        layouts, segments, stats = self._read("lead", style)
        self._check(layouts, segments, stats)
        starts, _ = _errors(self.S, self.score, layouts, self.fetched, segments)
        self.assertLess(float(starts.max()), 0.3, f"start errors {np.round(starts, 3)}")

    def test_variable_frame_rate(self):
        # Every 7th frame dropped (average 25.7 fps on a 30 fps base): frames
        # are read with their own timestamps, not spread evenly at the average.
        import subprocess

        src, _ = self._video("plain")
        path = os.path.join(self.tmp, "vfr.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vf", "select='not(eq(mod(n,7),3))'",
                        "-fps_mode", "vfr", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-c:a", "copy",
                        path], check=True)
        self.assertTrue(T.probe_video(path).variable)
        self.assertFalse(T.probe_video(src).variable)
        logs = []
        with _Quiet():
            T._log = logs.append
            segments, stats = T.time_lyrics(path, self.orig_path, self.fetched)
        self.assertTrue(any("(variable)" in m for m in logs), logs)
        self._check(self._video("plain")[1], segments, stats)

    @unittest.skipUnless(os.environ.get("NIGHTINGALE_SLOW_TESTS"), "set NIGHTINGALE_SLOW_TESTS=1")
    def test_more_tj_looks(self):
        # Each look must be timed right or given up on (TjTimingError), never
        # timed wrong. On this short clip some give up: the tilde after a held
        # note leaves too little room for the extra lyric line, and countdown
        # dots filling in the row itself widen the first line.
        S = self.S
        looks = {
            "ruby": S.Style(ruby=True),
            "cuts": S.Style(background="cuts", duet=S.PINK, instant_swap=True),
            "soft_tilde_flash": S.Style(soft_edge=6.0, tilde=True, flash_back=True),
            "pulse_pink": S.Style(sung=S.PINK, logo="pulse", title_in_rows=True, ending_card=True),
            "gradient": S.Style(gradient=True, outline=4.0, shadow=True, duet=S.PINK, trio=S.PURPLE),
            "dots_in_row": S.Style(countdown_inline=True, marker=True),
            "hd720": S.Style(width=1280, height=720, crf=28, duet=S.PINK, trio=S.PURPLE, marker=True,
                             gradient=True, outline=4.0, shadow=True, countdown=True, interlude=True),
        }
        for name, style in looks.items():
            with self.subTest(name):
                try:
                    layouts, segments, stats = self._read(name, style)
                except T.TjTimingError:
                    continue
                self._check(layouts, segments, stats, med=0.08, p95=0.35)
                starts, _ = _errors(S, self.score, layouts, self.fetched, segments)
                self.assertLess(float(starts.max()), 0.4, f"start errors {np.round(starts, 3)}")

    def test_block_glyphs_without_font(self):
        # No Korean font: tj_synth draws each syllable as an outlined block.
        layouts, segments, stats = self._read("blocks", font=None)
        self._check(layouts, segments, stats)

    def test_wrong_lyrics_are_rejected(self):
        other = ["사랑은 언제나 그렇게 와", "너의 눈빛 속에 숨어 있던", "그 말을 이제야 들어",
                 "멈춰 버린 시간 속에서", "우린 다시 만나 노래해", "하얀 눈이 내리던 밤 창밖을 바라보며"]
        path, _ = self._video("plain")
        with _Quiet(), self.assertRaises(T.TjTimingError) as ctx:
            T.time_lyrics(path, self.orig_path, other)
        self.assertIn("lyrics", str(ctx.exception))

    def test_lyrics_with_an_extra_repeat_are_rejected(self):
        # The lyrics repeat two lines the singer does not sing again (a chorus
        # written out once more than in this version): there is no room for
        # them between the lines on screen, so none of it can be trusted.
        lines = self.LINES
        fetched = lines[:3] + lines[1:3] + lines[3:]
        path, _ = self._video("plain")
        with _Quiet(), self.assertRaises(T.TjTimingError) as ctx:
            T.time_lyrics(path, self.orig_path, fetched)
        self.assertIn("not on screen", str(ctx.exception))

    def test_unrelated_soundtrack_is_rejected(self):
        path, _ = self._video("plain")
        other = self.S.make_score(9, self.LINES[::-1])
        audio = self.S.render_audio(other, karaoke=False, seed=9)
        with _Quiet(), self.assertRaises(T.TjTimingError) as ctx:
            T.time_lyrics(path, self.orig_path, self.fetched, sync_audio=audio)
        self.assertIn("soundtrack", str(ctx.exception))

    def test_video_without_lyrics_is_rejected(self):
        path = os.path.join(self.tmp, "nolyrics.mp4")
        import subprocess

        # With a soundtrack, so it is the picture that gets it rejected.
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30",
                        "-f", "lavfi", "-i", "sine=frequency=440",
                        "-t", "8", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", path],
                       check=True)
        with _Quiet(), self.assertRaisesRegex(T.TjTimingError, "no lyric wipe"):
            T.time_lyrics(path, self.orig_path, self.fetched)


@unittest.skipUnless(E2E, "needs ffmpeg and Pillow")
class EnglishTest(unittest.TestCase):
    LINES = ["Hold me close tonight", "Under the city lights", "We were young and free", "Dancing in the rain",
             "Never let me go", "Sing it one more time", "All the stars above", "Shining down on you"]

    def test_english_lyrics(self):
        # Latin letters differ in width (i, l vs m, w): a flat width per
        # letter made English lines fit too loosely to be trusted.
        import tj_synth as S

        tmp = tempfile.mkdtemp(prefix="tj_en_")
        self.addCleanup(shutil.rmtree, tmp, True)
        score = S.make_score(6, self.LINES)
        orig_path, video = os.path.join(tmp, "orig.wav"), os.path.join(tmp, "en.mp4")
        S.write_wav(orig_path, S.render_audio(score, karaoke=False))
        layouts = S.render_video(score, video, S.render_audio(score, karaoke=True), S.find_font())
        with _Quiet():
            segments, stats = T.time_lyrics(video, orig_path, self.LINES)
        self.assertGreaterEqual(stats["coverage"], 0.85)
        starts, ends = _errors(S, score, layouts, self.LINES, segments)
        self.assertGreaterEqual(len(starts), 30)
        self.assertLess(float(np.median(starts)), 0.08)
        self.assertLess(float(np.percentile(starts, 95)), 0.3)


@unittest.skipUnless(E2E, "needs ffmpeg and Pillow")
class HardLooksTest(unittest.TestCase):
    """Looks that once read as passing with wrong times: each must be timed
    right or given up on (TjTimingError), never timed wrong."""

    def _time(self, lines, fetched, style, max_err, log=None):
        import tj_synth as S

        tmp = tempfile.mkdtemp(prefix="tj_hard_")
        self.addCleanup(shutil.rmtree, tmp, True)
        score = S.make_score(4, lines)
        orig_path, video = os.path.join(tmp, "orig.wav"), os.path.join(tmp, "tj.mp4")
        S.write_wav(orig_path, S.render_audio(score, karaoke=False))
        layouts = S.render_video(score, video, S.render_audio(score, karaoke=True), S.find_font(), style=style)
        try:
            with _Quiet():
                if log is not None:
                    T._log = log.append
                segments, _ = T.time_lyrics(video, orig_path, fetched)
        except T.TjTimingError:
            return None
        starts, _ = _errors(S, score, layouts, fetched, segments)
        self.assertLess(float(starts.max()), max_err, f"start errors {np.round(starts, 3)}")
        return starts

    def test_wide_latin_word_is_not_cut_off_a_line(self):
        # Latin drawn ~20 % wider than the width model: "Oh yeah 내 사랑 My
        # love" is too wide for its words and fits once "Oh" is cut off, which
        # timed every word of the line one word late (up to 2 s) and passed.
        lines = ["하나 둘 세어 보다가", "I love you 오늘 밤", "괜찮아 천천히 가도 돼", "Hey 오늘 밤 Baby love me",
                 "손을 잡고 노래해 봐", "Oh yeah 내 사랑 My love", "어느새 별이 떠오르네", "환한 햇살 아래서"]
        style = __import__("tj_synth").Style(latin_font="/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
        if not os.path.isfile(style.latin_font):
            self.skipTest("needs DejaVu Sans Bold")
        self._time(lines, lines, style, 0.4)

    def test_caption_box_changing_colour_is_not_an_unsung_colour(self):
        # A box behind the lyrics cutting between orange and blue: the
        # orange inside the letters turning blue was learnt as a second
        # unsung colour (like yellow backing parts).
        import tj_synth as S

        style = S.Style(lyric_box=(230, 120, 30), lyric_box_to=(30, 100, 230), lyric_box_cut=3.7)
        lines = TjVideoTest.LINES
        fetched = [lines[0], lines[1] + " " + lines[2], "라라라 라라라 라라라"] + lines[3:]
        logs = []
        starts = self._time(lines, fetched, style, 0.3, log=logs)
        self.assertIsNotNone(starts)
        colours = next(m for m in logs if m.startswith("wipe colours"))
        self.assertTrue(colours.startswith("wipe colours [1] ->"), colours)


@unittest.skipUnless(E2E, "needs ffmpeg and Pillow")
class SyncTest(unittest.TestCase):
    def test_key_shift_and_tempo(self):
        import tj_synth as S

        score = S.make_score(4, TjVideoTest.LINES)
        orig = S.render_audio(score, karaoke=False)
        tj = S.render_audio(score, karaoke=True, key_shift=2)
        with _Quiet():
            smap = T.sync_map(tj, orig, S.SR, (S.TJ_OFFSET, len(tj) / S.SR))
        self.assertEqual(smap.key_shift, 10)  # TJ two semitones up: roll its chroma back by two
        self.assertAlmostEqual(smap.tempo, 1 / S.TJ_RATE, delta=0.01)
        for t in (10.0, 20.0, 30.0):
            self.assertAlmostEqual(smap(t), S.orig_time(t), delta=0.12)


    def test_key_shift_whose_chroma_profile_looks_unshifted(self):
        # This song's overall chroma profile looks alike two semitones apart:
        # the shift is settled by which one aligns best, not by the profile.
        import tj_synth as S

        score = S.make_score(2, S.LYRICS[:10])
        tj = S.render_audio(score, karaoke=True, key_shift=2)
        with _Quiet():
            smap = T.sync_map(tj, S.render_audio(score, karaoke=False), S.SR, (S.TJ_OFFSET, len(tj) / S.SR))
        self.assertEqual(smap.key_shift, 10)
        self.assertLess(smap.contrast, 0.3)
        self.assertAlmostEqual(smap.tempo, 1 / S.TJ_RATE, delta=0.01)


    def test_cut_section_keeps_the_map_sharp(self):
        # TJ's arrangement drops (or adds) a few seconds: the map must jump
        # there, not smear the jump over the words around it.
        import tj_synth as S

        score = S.make_score(5, S.LYRICS)
        orig = S.render_audio(score, karaoke=False)
        tj = S.render_audio(score, karaoke=True)
        sr, c0, cut = S.SR, 60.0, 6.0
        orig_cut = np.concatenate([orig[:int(c0 * sr)], orig[int((c0 + cut) * sr):]])
        a = S.tj_time(c0)
        tj_cut = np.concatenate([tj[:int(a * sr)], tj[int((a + cut * S.TJ_RATE) * sr):]])
        for name, t_audio, o_audio in (("song shorter", tj, orig_cut), ("video shorter", tj_cut, orig)):
            with _Quiet():
                smap = T.sync_map(t_audio, o_audio, sr, (S.TJ_OFFSET + 5, len(t_audio) / sr - 5))
            errs = []
            for to in np.arange(15.0, 105.0, 1.0):
                if c0 - 1 <= to < c0 + cut + 1:
                    continue
                if name == "song shorter":
                    tt, want = S.tj_time(to), (to if to < c0 else to - cut)
                else:
                    tt, want = (S.tj_time(to) if to < c0 else S.tj_time(to) - cut * S.TJ_RATE), to
                errs.append(abs(smap(tt) - want))
            self.assertLess(max(errs), 0.12, f"{name}: map errors {np.round(errs, 2)}")


class SyncFineTest(unittest.TestCase):
    """The chroma path steps in 0.1 s frames; the onsets must take the map
    the rest of the way, or every word of a song is off by up to 50 ms."""

    @classmethod
    def setUpClass(cls):
        import tj_synth as S

        cls.S = S
        cls.score = S.make_score(4, S.LYRICS[:12])
        cls.orig = S.render_audio(cls.score, karaoke=False)

    def test_same_recording_between_chroma_frames(self):
        sr = self.S.SR
        for delay in (0.023, 0.071):  # 23 ms and 29 ms from the nearest chroma frame
            tj = np.concatenate([np.zeros(int(round(delay * sr)), np.float32), self.orig])
            with _Quiet():
                smap = T.sync_map(tj, self.orig, sr)
            errs = [smap(t + delay) - t for t in np.arange(8.0, 60.0, 0.7)]
            self.assertLess(max(abs(e) for e in errs), 0.008, f"delay {delay}: {np.round(errs, 3)}")

    def test_tj_backing_track_at_the_same_speed(self):
        S = self.S
        rate, offset = S.TJ_RATE, S.TJ_OFFSET
        S.TJ_RATE, S.TJ_OFFSET = 1.0, 3.06
        try:
            tj = S.render_audio(self.score, karaoke=True)
            with _Quiet():
                smap = T.sync_map(tj, self.orig, S.SR, (S.TJ_OFFSET, len(tj) / S.SR))
            errs = np.array([smap(S.tj_time(t)) - t for t in np.arange(8.0, 80.0, 0.7)])
        finally:
            S.TJ_RATE, S.TJ_OFFSET = rate, offset
        self.assertLess(abs(float(errs.mean())), 0.012, f"mean error {errs.mean():+.3f}")
        self.assertLess(float(errs.std()), 0.006)

    def test_unrelated_onsets_give_no_correction(self):
        # Chance correlation peaks spread over the whole lag range: keep the chroma map.
        sr = 22050
        grid = np.arange(0.0, 20.0, 0.5)
        x, y = (T.onset_envelope((0.01 * np.random.default_rng(seed).standard_normal(20 * sr)).astype(np.float32), sr)
                for seed in (0, 1))
        self.assertTrue(np.all(T._onset_correction(grid, grid, x, y, (0.0, 20.0)) == 0.0))


def _warped_chroma(n, seed=0, cut=None):
    """Chroma of a made-up song (n frames) and of a version 2 % slower with
    a short silent lead-in; ``cut`` = (start, length) frames dropped from it."""
    rng = np.random.default_rng(seed)
    bars = rng.random((n // 20 + 2, 12)).astype(np.float32) ** 3
    X = np.repeat(bars, 20, axis=0)[:n] + 0.05 * rng.random((n, 12)).astype(np.float32)
    src = np.arange(int(n * 1.02)) / 1.02
    Y = X[np.clip(src.astype(int), 0, n - 1)] + 0.05 * rng.random((len(src), 12)).astype(np.float32)
    Y = np.concatenate([np.zeros((30, 12), np.float32), Y])
    if cut:
        Y = np.concatenate([Y[:cut[0]], Y[cut[0] + cut[1]:]])
    X /= np.linalg.norm(X, axis=1, keepdims=True)
    norm = np.linalg.norm(Y, axis=1, keepdims=True)
    Y = np.where(norm > 0, Y / np.maximum(norm, 1e-9), 0).astype(np.float32)
    return X, Y


class SyncPathTest(unittest.TestCase):
    def test_banded_path_matches_full_dtw(self):
        for cut in (None, (900, 60)):
            X, Y = _warped_chroma(1500, seed=3, cut=cut)
            full = T.dtw_path(T._chroma_cost(X, Y).astype(np.float64))
            np.testing.assert_array_equal(T.sync_path(X, Y), full)

    def test_memory_stays_bounded_for_ten_minute_songs(self):
        import tracemalloc

        X, Y = _warped_chroma(6000, seed=4)  # 10 min at 0.1 s per frame
        tracemalloc.start()
        try:
            base = tracemalloc.get_traced_memory()[0]
            path = T.sync_path(X, Y)
            peak = tracemalloc.get_traced_memory()[1] - base
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 150e6, f"peak {peak / 1e6:.0f} MB")
        # The path still follows the warp: frame i of X sits at 30 + 1.02 i of Y.
        i = np.arange(100, 6000, 50)
        got = np.array([path[path[:, 0] == k, 1].mean() for k in i])
        self.assertLess(float(np.max(np.abs(got - (30 + 1.02 * i)))), 3.0)


@unittest.skipUnless(E2E, "needs ffmpeg and Pillow")
class RepeatedChorusTest(unittest.TestCase):
    """The song repeats its chorus (same music, same words) once more than
    TJ's arrangement. The screen lines can be matched to either copy of the
    chorus in the lyrics and the sync can keep either repetition of the song;
    the result must be right or rejected, never a chorus timed one repetition
    off."""

    def test_one_chorus_repetition_fewer_on_screen(self):
        import tj_synth as S

        song = S.make_form_score(list("ABCCABCCDCCC"), seed=3)
        tj = S.make_form_score(list("ABCCABCCDCC"), seed=3)
        # Choruses repeat exactly in the made-up song.
        c = [i for i, name in enumerate("ABCCABCCDCCC") if name == "C"]
        self.assertEqual(song.lines[2 * c[0]], song.lines[2 * c[-1]])
        tmp = tempfile.mkdtemp(prefix="tj_rep_")
        self.addCleanup(shutil.rmtree, tmp, True)
        orig_path, video = os.path.join(tmp, "orig.wav"), os.path.join(tmp, "tj.mp4")
        S.write_wav(orig_path, S.render_audio(song, karaoke=False))
        S.render_video(tj, video, S.render_audio(tj, karaoke=True), S.find_font())
        # Short made-up songs trip the overall speed check at the jump; real
        # songs are long enough not to, so look past it to the checks behind.
        speed = T.SYNC_SPEED_RANGE
        T.SYNC_SPEED_RANGE = (0.0, float("inf"))
        self.addCleanup(setattr, T, "SYNC_SPEED_RANGE", speed)
        try:
            with _Quiet():
                segments, _ = T.time_lyrics(video, orig_path, song.lines)
        except T.TjTimingError:
            return
        for li, seg in enumerate(segments):
            for w in seg["words"]:
                if w.get("estimated"):
                    continue
                truth = song.syllables[li][0].start
                if w is seg["words"][0]:
                    self.assertLess(abs(w["start"] - truth), 0.5, f"line {li} ({song.lines[li]})")


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class ClockTest(unittest.TestCase):
    def test_soundtrack_starting_late_keeps_its_place_against_the_picture(self):
        # The audio stream starts 0.5 s into the file (muxer delay or edit
        # list) with a tone; the picture turns white at 1 s. Read without
        # padding, the tone (and so every wipe timed against the soundtrack)
        # would sit 0.5 s early.
        import subprocess

        tmp = tempfile.mkdtemp(prefix="tj_clock_")
        try:
            src = os.path.join(tmp, "src.mp4")
            path = os.path.join(tmp, "late.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "color=black:size=64x64:rate=25:d=3,drawbox=enable='gte(t,1)':w=64:h=64:color=white:t=fill",
                            "-f", "lavfi", "-i", "sine=f=440:d=2.5", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", src], check=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-itsoffset", "0.5", "-i", src,
                            "-map", "0:v", "-map", "1:a", "-c", "copy", path], check=True)
            info = T.probe_video(path)
            frames = [float(f.mean()) for f in T.iter_frames(path, 25.0, 64, 64)]
            white = next(i for i, v in enumerate(frames) if v > 128) / 25.0
            audio = T.load_audio(path, 22050, on_video_clock=True)
            tone = int(np.argmax(np.abs(audio) > 0.05)) / 22050
            self.assertAlmostEqual(white, 1.0, delta=0.05)
            self.assertAlmostEqual(tone, 0.5, delta=0.06)
            self.assertGreater(info.duration, 2.9)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


    def test_variable_frame_rate_frames_keep_their_own_times(self):
        # 15 fps for the first second, then 30 fps (average 25 fps); the
        # picture turns white at 1.5 s. Spread evenly at the average rate the
        # white frame would sit at 30 / 25 = 1.2 s.
        import subprocess

        tmp = tempfile.mkdtemp(prefix="tj_vfr_")
        try:
            path = os.path.join(tmp, "vfr.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "color=black:size=64x64:rate=30:d=3,drawbox=enable='gte(t,1.5)':w=64:h=64:color=white:t=fill,"
                            "select='gte(t,1)+not(mod(n,2))'", "-fps_mode", "vfr", "-c:v", "libx264",
                            "-pix_fmt", "yuv420p", path], check=True)
            info = T.probe_video(path)
            self.assertTrue(info.variable, info)
            times: list = []
            frames = [float(f.mean()) for f in T.iter_frames(path, 30.0, 64, 64, times=times)]
            self.assertEqual(len(times), len(frames))
            self.assertEqual(len(frames), 15 + 60)
            white = next(i for i, v in enumerate(frames) if v > 128)
            self.assertAlmostEqual(times[white], 1.5, delta=0.002)
            self.assertAlmostEqual(times[1] - times[0], 2 / 30, delta=0.002)
            # A faster base rate is thinned to the rate asked for, keeping each frame's time.
            times2: list = []
            n2 = sum(1 for _ in T.iter_frames(path, 10.0, 64, 64, times=times2))
            self.assertEqual(n2, len(times2))
            self.assertLess(n2, 35)
            self.assertGreaterEqual(float(np.diff(times2).min()), 0.095)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class _Map:
    tempo = 1.0

    def __init__(self, fn):
        self.fn = fn

    def __call__(self, t):
        return self.fn(t)


class HelperTest(unittest.TestCase):
    def test_lines_squeezed_by_the_sync_are_rejected(self):
        ln = T.TjLine(0, 20.0, 24.0, 0, 200, np.arange(0, 201.0), np.linspace(20, 24, 201))
        reading = T.WipeReading([ln], 30.0, 640)
        match = [T.LineMatch(0, 0, 3, 1.0)]
        T._check_line_spans(reading, match, _Map(lambda t: t - 2.0))
        # The video has a part the song lacks: the sync holds still across it.
        with self.assertRaises(T.TjTimingError):
            T._check_line_spans(reading, match, _Map(lambda t: min(t, 21.0)))

    def test_repeat_left_out_with_a_skip_is_rejected(self):
        # Lyrics: verse, chorus, chorus, chorus. The screen shows the verse and
        # two choruses (matched to the first two copies).
        lines = ["하나 둘 셋 넷", "다섯 여섯 일곱", "괜찮아 천천히 가도 돼", "괜찮아 천천히 가도 돼",
                 "괜찮아 천천히 가도 돼"]
        words = T.split_lyric_words(lines)
        starts = [0, 4, 7, 11]
        screen = [T.TjLine(0, 10.0 + 6 * k, 14.0 + 6 * k, 0, 200, np.arange(0, 201.0),
                           np.linspace(10.0 + 6 * k, 14.0 + 6 * k, 201)) for k in range(4)]
        reading = T.WipeReading(screen, 30.0, 640)
        ends = starts[1:] + [15]
        matches = [T.LineMatch(k, starts[k], ends[k], 1.0) for k in range(4)]
        grid = np.arange(0.0, 50.0, 0.5)

        def smap(jump_at, jump):
            return T.SyncMap(grid, grid + np.where(grid >= jump_at, jump, 0.0), 0, 0.05, 0.0, 1.0)

        # The sync keeps the song as it is: whichever copy is matched, it is the same.
        T._check_repeat_choice(reading, words, matches, smap(30.0, 0.0))
        # The sync jumps over 12 s of the song between the two choruses.
        with self.assertRaises(T.TjTimingError) as ctx:
            T._check_repeat_choice(reading, words, matches, smap(27.0, 12.0))
        self.assertIn("repetition", str(ctx.exception))
        # Every copy on screen: nothing to choose between.
        all_shown = matches + [T.LineMatch(3, 15, 19, 1.0)]
        T._check_repeat_choice(reading, words, all_shown, smap(27.0, 12.0))
        # A left-out line that is not a repeat: the words go in the skipped part.
        other = lines[:4] + ["전혀 다른 마지막 줄"]
        T._check_repeat_choice(reading, T.split_lyric_words(other), matches, smap(27.0, 12.0))

    def test_line_wiped_in_one_jump_is_not_timed(self):
        def band(front):  # front column per frame; text in columns 50..250
            n, w = len(front), 300
            U = np.zeros((n, w), dtype=np.uint16)
            S = np.zeros((n, w), dtype=np.uint16)
            for t, f in enumerate(front):
                U[t, max(50, f):250] = 6
                S[t, 50:max(50, f)] = 6
            return T._band_lines(0, U, S, 30.0, 20.0)

        steady = [50] * 10 + list(range(50, 250, 5)) + [250] * 10
        lines = band(steady)
        self.assertEqual(len(lines), 1)
        self.assertAlmostEqual(lines[0].end - lines[0].start, 40 / 30.0, delta=0.1)
        # The same line shown, then all of it sung from one frame to the next
        # (the video skips a part): not a wipe anyone sang.
        self.assertEqual(band([50] * 30 + [250] * 30), [])

    def test_line_wiped_right_after_it_appears_keeps_its_start(self):
        # Text in columns 50..250 shows up at frame 10 and the wipe sets off
        # at once (5 columns a frame); the line then stays sung a while. Its
        # first syllables were unsung for only a few frames of the long run.
        n, w = 160, 300
        U = np.zeros((n, w), dtype=np.uint16)
        S = np.zeros((n, w), dtype=np.uint16)
        for t in range(10, n):
            f = min(250, 50 + 5 * (t - 10))
            U[t, f:250] = 6
            S[t, 50:f] = 6
        lines = T._band_lines(0, U, S, 30.0, 20.0)
        self.assertEqual(len(lines), 1)
        self.assertLessEqual(lines[0].x0, 52)
        self.assertAlmostEqual(lines[0].start, 10 / 30.0, delta=0.05)
        # With frame times given (a variable frame rate) those are the times.
        times = np.arange(n) / 30.0 + np.where(np.arange(n) >= 30, 0.5, 0.0)
        late = T._band_lines(0, U, S, 30.0, 20.0, times)[0]
        self.assertAlmostEqual(late.time_at(200), lines[0].time_at(200) + 0.5, delta=1e-6)

    def test_skip_is_looked_for_until_the_last_line_ends(self):
        # Lines are in start order: the first one, in the other row, is still
        # being wiped long after the last one to start has ended.
        long_ = T.TjLine(0, 10.0, 40.0, 0, 200, np.arange(0, 201.0), np.linspace(10, 40, 201))
        short = T.TjLine(1, 12.0, 16.0, 0, 200, np.arange(0, 201.0), np.linspace(12, 16, 201))
        reading = T.WipeReading([long_, short], 30.0, 640)
        grid = np.arange(0.0, 50.0, 0.5)
        smap = T.SyncMap(grid, grid + np.where(grid >= 30.0, 8.0, 0.0), 0, 0.05, 0.0, 1.0)
        self.assertGreaterEqual(T._skipped_song(reading, smap), 7.9)

    def test_latin_letters_are_proportional(self):
        self.assertLess(T.char_units("ill"), 0.8 * T.char_units("mow"))
        self.assertLess(T.char_units("I"), 0.6 * T.char_units("W"))
        # On average still about half a syllable.
        self.assertAlmostEqual(T.char_units("the quick brown fox") / 18, 0.46, delta=0.06)
        self.assertEqual(T.char_units("하늘"), 2.0)

    def test_estimated_words_need_room(self):
        words = T.split_lyric_words(["하나 둘", "셋 넷 다섯 여섯", "일곱 여덟"])
        timed = {"start": 0.0, "end": 0.5, "_syl": []}

        def timings(gap):
            t = [None] * len(words)
            t[0] = dict(timed)
            t[1] = dict(timed, start=1.0, end=1.5)
            t[6] = dict(timed, start=1.5 + gap, end=2.0 + gap)
            t[7] = dict(timed, start=2.5 + gap, end=3.0 + gap)
            return t

        segs = T._segments(["하나 둘", "셋 넷 다섯 여섯", "일곱 여덟"], words, timings(2.0))
        self.assertTrue(all(w["estimated"] for w in segs[1]["words"]))
        with self.assertRaises(T.TjTimingError):
            T._segments(["하나 둘", "셋 넷 다섯 여섯", "일곱 여덟"], words, timings(0.2))

    def test_an_ad_lib_next_to_an_interlude_stays_next_to_its_line(self):
        # The screen does not show the ad-libs, and nobody sings from 15 to 41.
        shown = {"하나": 11.0, "둘": 12.0, "셋": 13.0, "넷": 14.0, "다섯": 41.0, "여섯": 42.0, "일곱": 43.0, "여덟": 44.0}

        def spans(*lines):
            words = T.split_lyric_words(list(lines))
            timings = [
                {"start": shown[w.text], "end": shown[w.text] + 1, "_syl": []} if w.text in shown else None
                for w in words
            ]
            return [(round(s["start"], 1), round(s["end"], 1)) for s in T._segments(list(lines), words, timings)]

        self.assertEqual(spans("하나 둘 셋 넷", "oh yeah 다섯 여섯 일곱 여덟"), [(11.0, 15.0), (40.4, 45.0)])
        self.assertEqual(spans("하나 둘 셋 넷 oh yeah", "다섯 여섯 일곱 여덟"), [(11.0, 15.6), (41.0, 45.0)])
        self.assertEqual(spans("하나 둘 셋 넷", "oh yeah", "다섯 여섯 일곱 여덟"),
                         [(11.0, 15.0), (15.0, 15.6), (41.0, 45.0)])

    def test_words_not_shown_fill_the_singing_between_their_neighbours(self):
        lines = ["하나 둘", "셋 넷 다섯 여섯 일곱 여덟 아홉 열", "열하나 열둘"]
        words = T.split_lyric_words(lines)
        timings = [None] * len(words)
        for i, t in ((0, 1.0), (1, 2.0), (len(words) - 2, 11.0), (len(words) - 1, 12.0)):
            timings[i] = {"start": t, "end": t + 1, "_syl": []}
        middle = T._segments(lines, words, timings)[1]
        self.assertEqual((middle["start"], middle["end"]), (3.0, 11.0))

    def test_words_before_the_first_and_after_the_last_timed_word_are_kept(self):
        # The screen shows "오늘" first and "걸어가" last: "Yeah" and the
        # ad-lib "oh oh" are on the same lines and must still be drawn.
        lines = ["음", "Yeah 오늘 밤 너와 나", "함께 걸어가 oh oh"]
        words = T.split_lyric_words(lines)
        timings = [None] * len(words)
        for i in range(2, len(words) - 2):
            timings[i] = {"start": 10.0 + i, "end": 10.8 + i, "_syl": []}
        segs = T._segments(lines, words, timings)
        # A line with no timed word stays out (the transcript spreads it over its gap).
        self.assertEqual([s["_line"] for s in segs], [1, 2])
        first, last = segs[0]["words"], segs[1]["words"]
        self.assertEqual([w["word"] for w in first], ["Yeah", "오늘", "밤", "너와", "나"])
        self.assertEqual([w["word"] for w in last], ["함께", "걸어가", "oh", "oh"])
        self.assertTrue(first[0]["estimated"] and last[2]["estimated"] and last[3]["estimated"])
        self.assertNotIn("estimated", first[1])
        # About as long as they are sung, right before / after their timed neighbour.
        self.assertAlmostEqual(first[0]["start"], 12.0 - 0.3)
        self.assertAlmostEqual(first[0]["end"], 12.0)
        self.assertEqual(segs[0]["start"], first[0]["start"])
        self.assertAlmostEqual(last[2]["start"], 17.8)
        self.assertAlmostEqual(last[3]["end"], 17.8 + 0.6)
        self.assertEqual(segs[1]["end"], last[3]["end"])

    def test_words_before_the_first_timed_word_do_not_start_before_the_song(self):
        lines = ["Yeah yeah yeah 오늘 밤 너와 나", "함께 걸어가", "멀리 멀리"]
        words = T.split_lyric_words(lines)
        timings = [None] * 3 + [{"start": 0.4 + i, "end": 1.2 + i, "_syl": []} for i in range(len(words) - 3)]
        first = T._segments(lines, words, timings)[0]["words"]
        self.assertEqual(first[0]["start"], 0.0)
        self.assertEqual(first[2]["end"], 0.4)
        self.assertTrue(all(w["start"] <= w["end"] for w in first))

    def test_packed_classes_match_rgb(self):
        rng = np.random.default_rng(0)
        rgb = rng.integers(0, 32, (40, 50, 3)).astype(np.uint8) * 8
        rgb[..., 1] |= 4 * rng.integers(0, 2, (40, 50)).astype(np.uint8)
        rgb[:5] = [255, 255, 255]
        rgb[5:10] = [40, 110, 255]  # saturated blue: chroma * 255 once overflowed
        r, g, b = (rgb[..., i].astype(np.uint16) for i in range(3))
        packed = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
        cls, dark = T.classify_packed(packed.astype(np.uint16))
        # Expand back the way the table does and compare with classify().
        r5, g6, b5 = r >> 3, g >> 2, b >> 3
        back = np.stack([(r5 << 3) | (r5 >> 2), (g6 << 2) | (g6 >> 4), (b5 << 3) | (b5 >> 2)], -1).astype(np.uint8)
        np.testing.assert_array_equal(cls, T.classify(back))
        np.testing.assert_array_equal(dark, back.max(axis=2) < 100)
        self.assertTrue((cls[:5] == T.WHITE).all())
        self.assertTrue((cls[5:10] >= 2).all())

    def test_front_ignores_stray_pixels(self):
        u = np.zeros(100)
        s = np.zeros(100)
        u[10:90] = 6
        s[95] = 1  # one stray sung pixel right of the unsung text
        self.assertEqual(T._front(s, u), 0)
        s[10:40] = 6
        u[10:40] = 0
        self.assertEqual(T._front(s, u), 40)

    def test_crossing_times_extrapolate_start(self):
        # Front stands at 10 until it moves 10 px per frame from t = 1.05 s.
        ft = np.arange(0, 2.0, 0.1)
        fx = np.where(ft < 1.05, 10.0, 10.0 + 100.0 * (ft - 1.05))
        ts = T._crossing_times(np.maximum.accumulate(fx), ft, np.array([12.0, 30.0]))
        self.assertAlmostEqual(ts[0], 1.07, delta=0.01)
        self.assertAlmostEqual(ts[1], 1.25, delta=0.01)

    def test_spaceless_lines_have_no_spaces(self):
        words = T.split_lyric_words(["夜空に輝く星のように", "하늘 아래"])
        self.assertTrue(all(not w.spaced for w in words[1:10]))
        spans = T._Spans(words)
        self.assertAlmostEqual(spans.units(0, 10), 10.0)
        self.assertEqual(spans.boundaries(0, 10), [])
        self.assertTrue(words[10].spaced and words[11].spaced)

    def test_hue_clusters_split_neighbouring_colours(self):
        # Blue, purple and pink wipes (TJ's him, both, her) are 60 degrees
        # apart: three colours, not one smeared one.
        hist = np.zeros(24)
        hist[[14, 15, 16]] = [1500, 1700, 270]
        hist[[17, 18, 19]] = [1650, 640, 30]
        hist[[20, 21, 22]] = [400, 2000, 1000]
        got = sorted(T._hue_clusters(hist))
        self.assertEqual(got, [[14, 15, 16], [17, 18], [20, 21, 22]])  # 19: too few to be either
        # One colour smeared over two bins stays one.
        hist = np.zeros(24)
        hist[[14, 15, 16]] = [4090, 4262, 127]
        self.assertEqual(T._hue_clusters(hist), [[14, 15]])

    def test_unwiped_mark_beside_a_line_is_left_out(self):
        n, w = 40, 300
        U = np.zeros((n, w), dtype=np.uint16)
        S = np.zeros((n, w), dtype=np.uint16)
        U[:, 20:40] = 4  # a white 남 in a note left of the line, never wiped
        S[:, 15:45] = 3  # the note itself, in the sung colour from the start
        for t in range(n):
            f = 60 + 7 * max(0, t - 10)  # shown for 10 frames, then wiped
            U[t, f:250] = 6
            S[t, 60:min(f, 250)] = 6
        cols = np.nonzero((U >= 2).sum(axis=0) >= 4)[0]
        kept = T._drop_unwiped_ends(cols, U, S, 25.0)
        self.assertEqual((int(kept[0]), int(kept[-1])), (60, 249))

    def test_trim_needs_the_wipe_to_confirm(self):
        # Columns 0..300, a gap at 60..70; the wipe's time at each column.
        def line(ts):
            ln = T.TjLine(0, float(ts[0]), float(ts[-1]), 0, 300, np.arange(0, 301.0), np.asarray(ts, float))
            ln.words = [(60, 70)]
            return ln

        reading = T.WipeReading([], 30.0, 640)
        xs = np.arange(0, 301.0)
        # A word wiped on into the next one: it is one of the line's words.
        word = line(10.0 + xs / 100)
        self.assertFalse(T._trim_confirmed(reading, word, 60, 70, 30.0))
        # A marker coloured all at once when the line shows up.
        marker = line(np.where(xs < 70, 10.0, 10.0 + (xs - 70) / 100))
        self.assertTrue(T._trim_confirmed(reading, marker, 60, 70, 30.0))
        # Countdown dots filled one by one, then a beat before the first word.
        dots = line(np.where(xs < 65, 8.0 + xs / 30, 11.0 + (xs - 65) / 100))
        self.assertTrue(T._trim_confirmed(reading, dots, 60, 70, 30.0))
        # Text after the line, wiped on from its last word: kept.
        self.assertFalse(T._trim_confirmed(reading, line(10.0 + xs / 100), 250, 240, 30.0))

    def test_pick_gaps_prefers_wide_gap(self):
        ln = T.TjLine(0, 0.0, 1.0, 0, 200, np.arange(0, 201.0), np.linspace(0, 1, 201))
        ln.words = [(95, 99), (104, 118)]  # a syllable gap and, nearby, the real space
        self.assertEqual(T._pick_gaps(ln, [0.5], 30.0), [(104, 118)])


class OddVideoTest(unittest.TestCase):
    """Videos that cannot be timed fail fast and say why."""

    def test_locked_video_is_a_permission_error(self):
        # ffmpeg's answer when another program (an antivirus scan) holds the file.
        from types import SimpleNamespace
        from unittest import mock

        denied = SimpleNamespace(returncode=1, stdout="",
                                 stderr="C:\\cache\\h_tj.mp4: Permission denied\n")
        with mock.patch.object(T.subprocess, "run", return_value=denied):
            with self.assertRaises(PermissionError):
                T.probe_video("h_tj.mp4")
        broken = SimpleNamespace(returncode=1, stdout="", stderr="h_tj.mp4: Invalid data found when processing input\n")
        with mock.patch.object(T.subprocess, "run", return_value=broken):
            with self.assertRaises(T.TjTimingError):
                T.probe_video("h_tj.mp4")

    def test_locked_video_soundtrack_is_a_permission_error(self):
        # The soundtrack decode starts before the probe: a lock lifted in
        # between must not get the video noted as unreadable either.
        from types import SimpleNamespace
        from unittest import mock

        denied = SimpleNamespace(returncode=1, stdout=b"", stderr=b"C:\\cache\\h_tj.mp4: Permission denied\n")
        with mock.patch.object(T.subprocess, "run", return_value=denied):
            with self.assertRaises(PermissionError):
                T.load_audio("h_tj.mp4", T.SYNC_SR, True)
        broken = SimpleNamespace(returncode=1, stdout=b"",
                                 stderr=b"h_tj.mp4: Invalid data found when processing input\n")
        with mock.patch.object(T.subprocess, "run", return_value=broken):
            with self.assertRaises(T.TjTimingError):
                T.load_audio("h_tj.mp4", T.SYNC_SR, True)

    @unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
    def test_video_without_soundtrack_is_rejected_before_reading_the_picture(self):
        import subprocess
        from unittest import mock

        with tempfile.TemporaryDirectory(prefix="tj_test_") as tmp:
            silent = os.path.join(tmp, "silent.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30",
                            "-t", "2", "-pix_fmt", "yuv420p", silent], check=True)
            voiced = os.path.join(tmp, "voiced.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x180:rate=30",
                            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", "-pix_fmt", "yuv420p",
                            "-shortest", voiced], check=True)
            self.assertFalse(T.probe_video(silent).has_audio)
            self.assertTrue(T.probe_video(voiced).has_audio)
            with _Quiet(), mock.patch.object(T, "learn_palette") as learn, \
                    self.assertRaisesRegex(T.TjTimingError, "soundtrack"):
                T.time_lyrics(silent, voiced, ["하나 둘 셋"])
            learn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
