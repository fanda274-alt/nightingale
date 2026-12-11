"""Tests for the song finder's ``tj`` command: picking the TJ karaoke video of
a song from search results and saving it for lyric timing.

No network: searches are fake result lists and yt-dlp is a stub module.
"""

import argparse
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import stubbed  # noqa: E402

import song_finder as sf  # noqa: E402


def entry(vid, title, duration=240.0, **extra):
    vid = (vid + "x" * 11)[:11]
    return {"id": vid, "title": title, "duration": duration, "channel": sf.TJ_NAME, **extra}


def tj_title(song, artist, tag=""):
    return f"[TJ노래방{tag}] {song} - {artist} / TJ Karaoke"


def ranked(*entries, query="q"):
    return sf.rank_karaoke(list(entries), query)


class VariantTest(unittest.TestCase):
    def test_alternate_name_in_brackets_counts(self):
        self.assertIn("goodday", sf.tj_variants("좋은날(Good Day)"))
        self.assertIn("좋은날", sf.tj_variants("좋은날(Good Day)"))

    def test_featuring_and_live_tags_are_dropped(self):
        self.assertEqual(sf.tj_variants("밤양갱 (Feat. 누구)"), {"밤양갱"})
        self.assertEqual(sf.tj_variants("Hype Boy (Live)"), {"hypeboy"})
        self.assertEqual(sf.tj_variants("Love wins all feat. Someone"), {"lovewinsall"})

    def test_words_like_forever_are_not_tags(self):
        self.assertIn("forever", sf.tj_variants("사랑(Forever)"))

    def test_artists_are_split(self):
        v = sf.tj_artist_variants("IU, 박명수")
        self.assertIn("iu", v)
        self.assertIn("박명수", v)

    def test_similarity_levels(self):
        self.assertEqual(sf.name_similarity({"좋은날"}, {"좋은날", "goodday"}), 1.0)
        self.assertEqual(sf.name_similarity({"사랑"}, {"사랑했지만"}), 0.0)
        self.assertEqual(sf.name_similarity(set(), {"x"}), 0.0)


class PickTest(unittest.TestCase):
    def test_picks_matching_song_with_korean_english_artist(self):
        cands = ranked(
            entry("a", tj_title("좋은날", "아이유(IU)")),
            entry("b", tj_title("좋은날", "다른가수")),
        )
        m = sf.pick_tj_match(cands, "좋은 날", "IU", 235.0)
        self.assertIsNotNone(m)
        self.assertTrue(m.candidate.id.startswith("a"))

    def test_rejects_same_title_by_another_artist(self):
        cands = ranked(entry("b", tj_title("좋은날", "다른가수")))
        self.assertIsNone(sf.pick_tj_match(cands, "좋은날", "아이유", 240.0))

    def test_rejects_other_title(self):
        cands = ranked(entry("a", tj_title("너랑나", "아이유(IU)")))
        self.assertIsNone(sf.pick_tj_match(cands, "좋은날", "아이유", 240.0))

    def test_plain_version_beats_mr_and_key_versions(self):
        cands = ranked(
            entry("mr", tj_title("밤양갱(MR)", "비비(BIBI)")),
            entry("key", tj_title("밤양갱", "비비(BIBI)", " / 남자키")),
            entry("plain", tj_title("밤양갱", "비비(BIBI)")),
        )
        m = sf.pick_tj_match(cands, "밤양갱", "BIBI", 230.0)
        self.assertTrue(m.candidate.id.startswith("plain"))

    def test_asked_for_live_is_not_penalised(self):
        cands = ranked(entry("live", tj_title("Hype Boy(Live)", "NewJeans")))
        m = sf.pick_tj_match(cands, "Hype Boy (Live)", "NewJeans", 200.0)
        self.assertIsNotNone(m)
        self.assertNotIn("variant:live", m.notes)

    def test_far_duration_rejects(self):
        cands = ranked(entry("a", tj_title("좋은날", "아이유"), duration=600.0))
        self.assertIsNone(sf.pick_tj_match(cands, "좋은날", "아이유", 230.0))
        cands = ranked(entry("a", tj_title("좋은날", "아이유"), duration=255.0))
        self.assertIsNotNone(sf.pick_tj_match(cands, "좋은날", "아이유", 230.0))

    def test_shorts_and_too_short_are_rejected(self):
        cands = ranked(
            entry("s", tj_title("좋은날", "아이유", " #shorts")),
            entry("t", tj_title("좋은날", "아이유"), duration=40.0),
        )
        self.assertIsNone(sf.pick_tj_match(cands, "좋은날", "아이유", None))

    def test_without_artist_only_exact_titles(self):
        cands = ranked(entry("a", tj_title("좋은날이야", "아이유")))
        self.assertIsNone(sf.pick_tj_match(cands, "좋은날", "", None))
        cands = ranked(entry("a", tj_title("좋은날", "아이유")))
        self.assertIsNotNone(sf.pick_tj_match(cands, "좋은날", "", None))

    def test_artist_found_in_unsplit_title(self):
        cands = ranked(entry("a", "[TJ노래방] 좋은날 아이유 / TJ Karaoke"))
        self.assertIsNone(sf.pick_tj_match(cands, "좋은날", "아이유", None))  # title is '좋은날 아이유'
        cands = ranked(entry("a", "[TJ노래방] 좋은날 (아이유)"))
        m = sf.pick_tj_match(cands, "좋은날", "아이유", None)
        self.assertIsNotNone(m)
        self.assertIn("artist_in_title", m.notes)


class FindTest(unittest.TestCase):
    def test_retries_with_title_only(self):
        queries = []

        def search(query, tools, log):
            queries.append(query)
            if len(queries) == 1:
                return ranked(entry("x", tj_title("다른노래", "누군가")))
            return ranked(entry("a", tj_title("좋은날", "아이유(IU)")))

        m = sf.find_tj_video("좋은날", "IU", None, sf.Tools(None, None), print, search=search)
        self.assertEqual(queries, ["좋은날 IU", "좋은날"])
        self.assertTrue(m.candidate.id.startswith("a"))

    def test_none_when_nothing_matches(self):
        m = sf.find_tj_video("좋은날", "IU", None, sf.Tools(None, None), print,
                             search=lambda q, t, l: [])
        self.assertIsNone(m)


def capture_stdout():
    buf = io.BytesIO()
    return buf, io.TextIOWrapper(buf, encoding="utf-8")


def run_main(argv):
    buf, out = capture_stdout()
    with mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
        code = sf.main(argv)
        out.flush()
    events = [json.loads(line) for line in buf.getvalue().decode("utf-8").splitlines() if line.strip()]
    return code, events


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "h_tj.mp4")
        patcher = mock.patch.object(sf, "find_deno", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def argv(self):
        return ["tj", "--title", "좋은날", "--artist", "IU", "--duration", "240", "--out", self.out]

    def test_done_event_has_fields_the_app_reads(self):
        match = sf.TjMatch(ranked(entry("a", tj_title("좋은날", "아이유(IU)")))[0], 90.0, 1.0, 1.0)

        def fake_download(url, out, tools, log, progress):
            progress(50.0)
            out.write_bytes(b"video")
            return {"id": "a"}

        with mock.patch.object(sf, "find_tj_video", return_value=match) as find, \
                mock.patch.object(sf, "download_tj_video", side_effect=fake_download):
            code, events = run_main(self.argv())
        self.assertEqual(code, 0)
        self.assertEqual(find.call_args.args[:3], ("좋은날", "IU", 240.0))
        done = events[-1]
        self.assertEqual(done["event"], "done")
        for key in ("path", "videoId", "title", "artist"):
            self.assertIsInstance(done[key], str)
        self.assertEqual(done["path"], self.out)
        self.assertEqual(done["title"], "좋은날")
        self.assertEqual(done["artist"], "아이유(IU)")
        self.assertIn({"event": "progress", "stage": "downloading", "percent": 50.0}, events)

    def test_not_found(self):
        with mock.patch.object(sf, "find_tj_video", return_value=None):
            code, events = run_main(self.argv())
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]["event"], "error")
        self.assertEqual(events[-1]["code"], "tj_not_found")
        self.assertIn("message", events[-1])
        self.assertFalse(os.path.exists(self.out))

    def test_search_and_download_errors_are_classified(self):
        with mock.patch.object(sf, "find_tj_video", side_effect=RuntimeError("HTTP Error 429: Too Many Requests")):
            code, events = run_main(self.argv())
        self.assertEqual((code, events[-1]["code"]), (1, "rate_limited"))

        match = sf.TjMatch(ranked(entry("a", tj_title("좋은날", "아이유")))[0], 90.0, 1.0, 1.0)
        with mock.patch.object(sf, "find_tj_video", return_value=match), \
                mock.patch.object(sf, "download_tj_video", side_effect=RuntimeError("boom")):
            code, events = run_main(self.argv())
        self.assertEqual((code, events[-1]["code"]), (1, "download_failed"))


class FakeYoutubeDL:
    last_opts = None

    def __init__(self, opts):
        FakeYoutubeDL.last_opts = opts
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        path = self.opts["outtmpl"]["default"].replace("%(id)s", "abc").replace("%(ext)s", "mp4")
        Path(path).write_bytes(b"x" * 100)
        for hook in self.opts["progress_hooks"]:
            hook({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100, "info_dict": {}})
            hook({"status": "finished", "info_dict": {}})
        return {"id": "abc", "requested_downloads": [{"filepath": path}]}


class DownloadTest(unittest.TestCase):
    def test_small_format_and_atomic_save(self):
        fake = types.ModuleType("yt_dlp")
        fake.YoutubeDL = FakeYoutubeDL
        with tempfile.TemporaryDirectory() as tmp, stubbed({"yt_dlp": fake}):
            out = Path(tmp) / "sub" / "h_tj.mp4"
            seen = []
            sf.download_tj_video("https://www.youtube.com/watch?v=abc", out,
                                 sf.Tools("/x/ffmpeg", None), print, seen.append)
            self.assertEqual(out.read_bytes(), b"x" * 100)
            self.assertEqual(sorted(p.name for p in out.parent.iterdir()), ["h_tj.mp4"])
        opts = FakeYoutubeDL.last_opts
        self.assertTrue(opts["format"].startswith("bv*[height<=480]+ba"))
        # A video with no small rendition still downloads, capped at 720p.
        self.assertIn("height<=720", opts["format"])
        self.assertNotIn("height<=1080", opts["format"])
        self.assertNotIn("/b/", opts["format"] + "/")
        self.assertEqual(opts["format_sort"][0], "res:360")
        self.assertEqual(opts["ffmpeg_location"], "/x/ffmpeg")
        self.assertEqual(seen, [50.0])


if __name__ == "__main__":
    unittest.main()
