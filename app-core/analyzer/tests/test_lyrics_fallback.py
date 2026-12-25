"""lyrics_fallback.py: which internet lyrics are taken for a song the app
found none for. Offline: the sites are never asked."""

import gzip
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _stubs import load

# pipeline imports the speech/GPU stages at module level: give it fakes
# (loaded together so pipeline uses this lyrics_fallback).
pipeline, lf = load("pipeline", "lyrics_fallback", fakes={
    name: {} for name in ("gpu", "language", "whisper_compat", "key_detect", "stems", "transcribe", "align")
})

# Made-up English songs: what speech recognition heard, and another song's
# lyrics that only share common English letter pairs with it.
HEARD_ENGLISH = """I left the porch light on for you tonight
the kettle hums a tune we used to know
the streets are wet and shining under neon
I count the cars that never slow for me
come home before the winter finds the door
"""
OTHER_ENGLISH = """We built a castle out of paper cups
and painted all the windows gold and green
my brother said the tide would never reach us
we laughed until the evening swallowed the sun
now every summer smells of salt and smoke
and I keep running back along the shore
"""

# Made-up Korean songs: this one's lyrics, and another song's.
THIS_KOREAN = """창밖에 내리는 첫눈을 보며
따뜻한 차 한 잔에 손을 녹이고
멀리 있는 너에게 편지를 쓴다
올해도 함께 걷자고
"""
OTHER_KOREAN = """너를 처음 만난 그날 밤
사랑해 사랑해 말하지 못했어
기억 속에 남은 너의 목소리
"""


def candidate(plain, name_score=1.0, delta=3.0, title="Other Song", artist="Someone"):
    return {"source": "LRCLIB", "id": 1, "title": title, "artist": artist, "duration": 200.0,
            "synced": "", "plain": plain, "delta": delta, "other_cut": False, "name_score": name_score}


HEARD = {"language": "ko", "segments": [{"text": THIS_KOREAN.replace("녹이고", "녹이구")}]}
USER_LINES = ["내가 고친 첫 줄", "내가 고친 둘째 줄"]


class Base(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(lf, "log")
        patch.start()
        self.addCleanup(patch.stop)

    def cache_dir(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return tmp.name


def write_lines(path, lines):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"lines": lines}, f, ensure_ascii=False)


def read_lines(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["lines"]


class LatinScriptTest(Base):
    def test_another_english_song_is_not_taken_for_this_one(self):
        cand = candidate(OTHER_ENGLISH)
        self.assertIsNone(lf.choose([cand], HEARD_ENGLISH, 203.0))

    def test_latin_letters_do_not_count_toward_coverage(self):
        self.assertEqual(lf.coverage("사랑해 love you", "사랑해"), 1.0)


class LittleHeardTest(Base):
    def test_a_few_common_words_do_not_pick_another_song(self):
        cand = candidate(OTHER_KOREAN, name_score=0.0, delta=10.0)
        self.assertIsNone(lf.choose([cand], "사랑해 사랑해", 250.0))

    def test_an_exact_name_and_length_match_wins_over_coverage(self):
        other = candidate(OTHER_KOREAN, name_score=0.0, delta=10.0, title="다른 노래")
        this = candidate(THIS_KOREAN, name_score=1.5, delta=1.0, title="첫눈")
        self.assertIs(lf.choose([other, this], "사랑해 사랑해", 250.0), this)

    def test_enough_heard_picks_by_coverage_whatever_the_name(self):
        heard = THIS_KOREAN.replace("녹이고", "녹이구")
        cand = candidate(THIS_KOREAN, name_score=0.0, delta=10.0)
        self.assertIs(lf.choose([cand], heard, 250.0), cand)


class SaveMatchTest(Base):
    def setUp(self):
        super().setUp()
        self.dir = self.cache_dir()
        self.out = os.path.join(self.dir, "abc_lyrics.json")
        self.cand = candidate(THIS_KOREAN, name_score=1.5, delta=1.0)

    def test_the_match_is_saved_when_the_song_has_no_lyrics(self):
        self.assertIs(lf.save_match([self.cand], HEARD, 250.0, self.out), self.cand)
        self.assertEqual(read_lines(self.out), THIS_KOREAN.splitlines())
        self.assertEqual(os.listdir(self.dir), ["abc_lyrics.json"])

    def test_lyrics_the_user_saved_meanwhile_are_kept(self):
        write_lines(self.out, USER_LINES)
        self.assertIsNone(lf.save_match([self.cand], HEARD, 250.0, self.out))
        self.assertEqual(read_lines(self.out), USER_LINES)
        self.assertEqual(os.listdir(self.dir), ["abc_lyrics.json"])

    def test_without_hard_links_the_match_is_saved(self):
        with mock.patch.object(lf.os, "link", side_effect=PermissionError(1, "Operation not permitted")):
            self.assertIs(lf.save_match([self.cand], HEARD, 250.0, self.out), self.cand)
        self.assertEqual(read_lines(self.out), THIS_KOREAN.splitlines())
        self.assertEqual(os.listdir(self.dir), ["abc_lyrics.json"])

    def test_without_hard_links_the_user_lyrics_are_kept(self):
        write_lines(self.out, USER_LINES)
        with mock.patch.object(lf.os, "link", side_effect=PermissionError(1, "Operation not permitted")):
            self.assertIsNone(lf.save_match([self.cand], HEARD, 250.0, self.out))
        self.assertEqual(read_lines(self.out), USER_LINES)
        self.assertEqual(os.listdir(self.dir), ["abc_lyrics.json"])


class AlignmentTest(Base):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.cache_dir(), "abc_lyrics.json")
        patch = mock.patch.object(pipeline, "traceback")
        patch.start()
        self.addCleanup(patch.stop)

    def transcribe_or_align(self, align, heard=HEARD, language_override=None):
        cand = candidate(THIS_KOREAN, name_score=1.5, delta=1.0)
        with mock.patch.object(lf, "search", return_value=([cand], 250.0)), \
                mock.patch.object(pipeline, "transcribe_vocals", return_value=heard), \
                mock.patch.object(pipeline, "align_lyrics", side_effect=align):
            return pipeline.transcribe_or_align(
                "vocals.mp3", "song.mp3", "cpu", model_name="small", language_override=language_override,
                internet_lyrics_path=self.out, song_title="첫눈", song_artist="누군가",
            )

    def aligned_language(self, **kwargs):
        languages = []

        def align(path, *args, language_override=None, **rest):
            languages.append(language_override)
            return {"segments": []}

        self.transcribe_or_align(align, **kwargs)
        return languages

    def test_korean_lyrics_are_aligned_as_korean_after_an_english_intro(self):
        heard = dict(HEARD, language="en")
        self.assertEqual(self.aligned_language(heard=heard), ["ko"])

    def test_the_language_chosen_for_the_song_comes_first(self):
        self.assertEqual(self.aligned_language(language_override="ja"), ["ja"])

    def test_a_song_sung_in_english_is_not_searched(self):
        heard = {"language": "en", "segments": [{"text": HEARD_ENGLISH}]}
        with mock.patch.object(lf, "search", return_value=([], 250.0)) as search, \
                mock.patch.object(pipeline, "transcribe_vocals", return_value=heard):
            result = pipeline.transcribe_or_align(
                "vocals.mp3", "song.mp3", "cpu", model_name="small",
                internet_lyrics_path=self.out, song_title="Porch Light", song_artist="Someone",
            )
        self.assertIs(result, heard)
        search.assert_not_called()

    def test_the_internet_lyrics_go_when_their_alignment_fails(self):
        def align(path, *args, **kwargs):
            raise RuntimeError("alignment failed")

        self.assertIs(self.transcribe_or_align(align), HEARD)
        self.assertFalse(os.path.exists(self.out))

    def test_lyrics_the_user_saved_during_the_alignment_are_kept(self):
        def align(path, *args, **kwargs):
            write_lines(path, USER_LINES)
            raise RuntimeError("alignment failed")

        self.assertIs(self.transcribe_or_align(align), HEARD)
        self.assertEqual(read_lines(self.out), USER_LINES)


SONG_FILE = "/cache/0123456789abcdef0123.mp3"
LRCLIB_HIT = {"id": 1, "trackName": "첫눈", "artistName": "누군가", "duration": 250.0,
              "plainLyrics": THIS_KOREAN, "syncedLyrics": None}
NETEASE_HIT = {"result": {"songs": [{"id": 7, "name": "첫눈", "artists": [{"name": "누군가"}],
                                     "duration": 250000}]}}
ENCRYPTED = "35b1748964af8a7c1d883e3a6f3c773bc1ab67b1"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class SearchTest(Base):
    """One song's search, with the sites faked by ``answer(url)``."""

    seconds_per_request = 0.5

    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.calls = []
        for name, value in (("read_tags", lambda path: ({}, 250.0)), ("_http", self.fake_http),
                            ("_clock", self.clock)):
            patch = mock.patch.object(lf, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def fake_http(self, url, data=None, headers=None, timeout=None):
        self.calls.append((url.split("?")[0], timeout))
        self.clock.now += self.seconds_per_request
        reply = self.answer(url)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def answer(self, url):
        return []

    def search(self):
        cands, _ = lf.search(SONG_FILE, "첫눈", "누군가")
        return cands

    def test_offline_the_first_failed_connection_ends_the_search(self):
        for error in (urllib.error.URLError(OSError(101, "Network is unreachable")),
                      TimeoutError("timed out"), ConnectionResetError(104, "Connection reset by peer")):
            with self.subTest(error=error):
                self.calls.clear()
                self.answer = lambda url, error=error: error
                self.assertEqual(self.search(), [])
                self.assertEqual(len(self.calls), 1, self.calls)

    def test_a_site_answering_with_an_error_does_not_end_the_search(self):
        def answer(url):
            if not self.calls[1:]:
                return urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None)
            return [LRCLIB_HIT] if "lrclib" in url else {}

        self.answer = answer
        self.assertEqual([c["id"] for c in self.search()], [1])
        self.assertGreater(len(self.calls), 2)

    def test_the_whole_search_takes_at_most_30_seconds(self):
        self.seconds_per_request = 8.0
        self.search()
        self.assertEqual([timeout for _, timeout in self.calls], [8.0, 8.0, 8.0, 6.0])

    def test_netease_is_asked_for_a_song_with_a_decorated_upload_title(self):
        lf.search("/music/꿈꾸던 어른이 되었나요_ _ Lyrics _ 가사.mp3",
                  "꿈꾸던 어른이 되었나요? / Lyrics / 가사", "머무르 Official")
        sites = [url.split("/")[2] for url, _ in self.calls]
        self.assertIn("music.163.com", sites)
        self.assertLessEqual(len(sites), lf.MAX_QUERIES)

    def test_an_encrypted_netease_search_reply_keeps_the_other_results(self):
        self.answer = lambda url: [LRCLIB_HIT] if "lrclib" in url else {"result": ENCRYPTED}
        self.assertEqual([c["id"] for c in self.search()], [1])

    def test_encrypted_netease_lyrics_keep_the_other_results(self):
        def answer(url):
            if "lrclib" in url:
                return [LRCLIB_HIT]
            return NETEASE_HIT if "search" in url else {"lrc": ENCRYPTED}

        self.answer = answer
        self.assertEqual([c["id"] for c in self.search()], [1])


class Reply(io.BytesIO):
    def __init__(self, body, headers=None):
        super().__init__(body)
        self.headers = headers or {}


class HttpTest(Base):
    def fetch(self, reply):
        sent = []

        def urlopen(req, timeout=None):
            sent.append(req)
            return reply

        with mock.patch.object(lf.urllib.request, "urlopen", urlopen):
            result = lf._http("https://lrclib.net/api/search?q=x")
        return result, sent[0]

    def test_replies_are_asked_for_and_read_gzipped(self):
        body = gzip.compress(json.dumps([LRCLIB_HIT], ensure_ascii=False).encode())
        result, req = self.fetch(Reply(body, {"Content-Encoding": "gzip"}))
        self.assertEqual(result, [LRCLIB_HIT])
        self.assertEqual(req.get_header("Accept-encoding"), "gzip")

    def test_a_reply_over_1_mb_is_refused(self):
        with self.assertRaisesRegex(ValueError, "reply over"):
            self.fetch(Reply(b"[" + b" " * 2_000_000 + b"]"))

    def test_a_gzipped_reply_over_1_mb_is_refused(self):
        body = gzip.compress(b"[" + b" " * 2_000_000 + b"]")
        with self.assertRaisesRegex(ValueError, "reply over"):
            self.fetch(Reply(body, {"Content-Encoding": "gzip"}))


class ParseTest(unittest.TestCase):
    def test_a_line_sharing_its_timestamp_lasts_until_the_next_later_one(self):
        synced = "\n".join([
            "[00:10.00]창밖에 내리는 첫눈을 보며",
            "[00:10.00]changbakke naerineun cheonnuneul bomyeo",
            "[00:14.00]따뜻한 차 한 잔에 손을 녹이고",
            "[00:14.00]ttatteuthan cha han jane soneul nogigo",
            "[00:18.00]멀리 있는 너에게 편지를 쓴다",
            "[00:22.00]",
        ])
        lines, windows = lf.parse_lyrics({"synced": synced, "plain": ""}, 200.0)
        self.assertEqual([(w["start"], w["end"]) for w in windows],
                         [(10.0, 14.0), (10.0, 14.0), (14.0, 18.0), (14.0, 18.0), (18.0, 22.0)])
        self.assertEqual(lines[0], "창밖에 내리는 첫눈을 보며")

    def test_word_timed_lines_keep_their_words_and_line_times(self):
        synced = "\n".join([
            "[00:10.00]<00:10.00>바람이 <00:10.60>불어오는 <00:11.40>언덕",
            "[00:14.00]<00:14.00>너를 <00:14.50>기다리던 <00:15.20>그 밤",
            "[00:18.00]<00:18.00>별빛이 <00:18.70>내리는 <00:19.30>거리",
            "[00:22.00]<00:22.00>아직도<00:22.60>너의<00:23.10>목소리",
            "[00:26.00]",
        ])
        lines, windows = lf.parse_lyrics({"synced": synced, "plain": ""}, 200.0)
        self.assertEqual(lines, ["바람이 불어오는 언덕", "너를 기다리던 그 밤",
                                 "별빛이 내리는 거리", "아직도 너의 목소리"])
        self.assertEqual([(w["start"], w["end"]) for w in windows],
                         [(10.0, 14.0), (14.0, 18.0), (18.0, 22.0), (22.0, 26.0)])
        self.assertEqual(lf.parse_lyrics({"synced": synced, "plain": "", "other_cut": True}, 200.0)[0],
                         lines)


    def test_lines_marked_with_who_sings_them_are_kept_and_credits_are_not(self):
        sung = ["남: 바람이 불어오는 언덕", "너를 기다리던 그 밤", "여: 별빛이 내리는 거리",
                "남 : 아직도 너의 목소리", "여: 멀리서 들려와"]
        plain = ["작사: 홍길동", "가수: 아무개", *sung, "출처: 어딘가"]
        self.assertEqual(lf.parse_lyrics({"plain": "\n".join(plain)}, 200.0)[0], sung)
        synced = "\n".join(f"[00:{10 + 4 * i}.00]{line}" for i, line in enumerate(plain))
        self.assertEqual(lf.parse_lyrics({"synced": synced}, 200.0)[0], sung)


class NameTest(unittest.TestCase):
    def test_words_that_only_contain_a_junk_word_are_kept(self):
        for name in ("가사리", "노래방에서", "Lyrical Lemonade", "Daft Punk", "Official髭男dism"):
            with self.subTest(name=name):
                self.assertEqual(lf.name_variants(name)[0], name)

    def test_junk_words_on_their_own_go(self):
        self.assertEqual(lf.name_variants("꿈꾸던 어른이 되었나요 (가사) Lyrics")[0], "꿈꾸던 어른이 되었나요")
        self.assertEqual(lf.name_variants("눈물샤워 (feat. 에일리)")[0], "눈물샤워")

    def test_a_cleaned_name_is_also_searched_as_written(self):
        self.assertEqual(lf.name_variants("Mr. Chu"), ["Chu", "Mr. Chu"])
        self.assertEqual(lf.name_variants("Live and Let Die"), ["and Let Die", "Live and Let Die"])

    def test_a_name_that_is_all_junk_is_searched_as_written(self):
        self.assertEqual(lf.search_terms(SONG_FILE, {}, "Topic", "누군가"), (["Topic"], ["누군가"]))


if __name__ == "__main__":
    unittest.main()
