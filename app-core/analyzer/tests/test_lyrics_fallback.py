"""lyrics_fallback.py: which internet lyrics are taken for a song the app
found none for. Offline: the sites are never asked."""

import json
import os
import sys
import tempfile
import unittest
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


class FailedAlignmentTest(Base):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.cache_dir(), "abc_lyrics.json")
        patch = mock.patch.object(pipeline, "traceback")
        patch.start()
        self.addCleanup(patch.stop)

    def transcribe_or_align(self, align):
        cand = candidate(THIS_KOREAN, name_score=1.5, delta=1.0)
        with mock.patch.object(lf, "search", return_value=([cand], 250.0)), \
                mock.patch.object(pipeline, "transcribe_vocals", return_value=HEARD), \
                mock.patch.object(pipeline, "align_lyrics", side_effect=align):
            return pipeline.transcribe_or_align(
                "vocals.mp3", "song.mp3", "cpu", model_name="small",
                internet_lyrics_path=self.out, song_title="첫눈", song_artist="누군가",
            )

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


if __name__ == "__main__":
    unittest.main()
