"""lyrics_fallback.py: which internet lyrics are taken for a song the app
found none for. Offline: the sites are never asked."""

import os
import sys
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


class Base(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(lf, "log")
        patch.start()
        self.addCleanup(patch.stop)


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


if __name__ == "__main__":
    unittest.main()
