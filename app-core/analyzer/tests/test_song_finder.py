"""Tests for the headless song finder script (run: python3 -I app-core/analyzer/tests/test_song_finder.py)."""

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import song_finder as sf  # noqa: E402


class SongFinderTests(unittest.TestCase):
    def test_quoted_artist_title(self):
        self.assertEqual(
            sf.derive_meta({"title": "Girls' Generation 소녀시대 'Lion Heart' MV", "channel": "SMTOWN"})[:2],
            ("Girls' Generation 소녀시대", "Lion Heart"),
        )

    def test_topic_channel(self):
        self.assertEqual(sf.derive_meta({"title": "좋은 날", "channel": "IU - Topic"})[:2], ("IU", "좋은 날"))

    def test_voice_suffix_kept_for_title_word(self):
        self.assertEqual(sf.clean_voice_text("2AM 이 노래"), "2AM 이 노래")
        self.assertEqual(sf.clean_voice_text("아이유 좋은 날 틀어줘"), "아이유 좋은 날")

    def test_mr_dot_is_not_karaoke(self):
        c = sf.score_candidate(
            {"id": "a", "title": "Apink 에이핑크 'Mr. Chu' MV", "channel": "Apink", "duration": 200},
            "에이핑크 Mr. Chu",
            False,
            0,
        )
        self.assertEqual(c.notes, ["music_video"])

    def test_karaoke_upload_is_flagged(self):
        c = sf.score_candidate(
            {"id": "b", "title": "[TJ노래방] Mr.Chu - 에이핑크", "channel": "TJ KARAOKE", "duration": 200},
            "에이핑크 Mr. Chu",
            False,
            1,
        )
        self.assertIn("karaoke", c.notes)

    def test_topic_ranks_first_in_audio_mode(self):
        ranked = sf.rank_candidates(
            [
                {"id": "mv", "title": "[MV] IU(아이유) _ Good Day(좋은 날)", "channel": "1theK", "duration": 240,
                 "view_count": 50_000_000},
                {"id": "t", "title": "좋은 날", "channel": "IU - Topic", "duration": 233, "view_count": 1_000_000},
            ],
            "아이유 좋은 날",
            False,
        )
        self.assertEqual(ranked[0].id, "t")
        self.assertEqual(ranked[0].notes, ["official_audio"])

    def test_unique_path_adds_counter(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "아이유 - 좋은 날.m4a").write_bytes(b"x")
            self.assertEqual(sf.unique_path(Path(d), "아이유 - 좋은 날", "m4a").name, "아이유 - 좋은 날 (2).m4a")

    def test_classify_error(self):
        self.assertEqual(sf.classify_error("ERROR: Sign in to confirm your age"), "age_restricted")
        self.assertEqual(
            sf.classify_error("The uploader has not made this video available in your country"), "geo_blocked"
        )
        self.assertEqual(sf.classify_error("Video unavailable. This video has been removed"), "unavailable")
        self.assertEqual(sf.classify_error("<urlopen error [Errno 11001] getaddrinfo failed>"), "network")
        self.assertEqual(sf.classify_error("something else"), "download_failed")

    def test_emit_is_utf8_even_on_cp949_stdout(self):
        buf = io.BytesIO()
        stream = io.TextIOWrapper(buf, encoding="cp949")
        sf.emit({"event": "done", "path": "C:\\Users\\홍길동\\노래 ♪.m4a"}, stream)
        self.assertEqual(json.loads(buf.getvalue().decode("utf-8"))["path"], "C:\\Users\\홍길동\\노래 ♪.m4a")


if __name__ == "__main__":
    unittest.main()
