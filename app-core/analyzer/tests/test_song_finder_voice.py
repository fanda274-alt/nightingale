"""song_finder.py voice search: what is searched for a spoken request.

The recognizer returns the whole sentence ('아이유 좋은 날 노래 좀 틀어줘');
only the song (and artist) should be searched, without cutting song titles
that end in the same words.
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _stubs  # noqa: E402,F401  (puts the analyzer folder on sys.path)

import song_finder as sf  # noqa: E402

CASES = [
    ("아이유 좋은 날 틀어줘", "아이유 좋은 날"),
    ("좋은날틀어줘", "좋은날"),
    ("아이유 좋은 날 노래 틀어줘", "아이유 좋은 날"),
    ("아이유 좋은 날 노래 좀 불러 줄래", "아이유 좋은 날"),
    ("아이유 좋은 날 곡 좀 찾아봐", "아이유 좋은 날"),
    ("아이유 좋은 날 노래를 틀어줘", "아이유 좋은 날"),
    ("아이유 노래 좀 찾아줘", "아이유"),
    ("임영웅 사랑은 늘 도망가 재생", "임영웅 사랑은 늘 도망가"),
    ("아이유 좋은 날 재생해 줘", "아이유 좋은 날"),
    ("뉴진스 디토 들려주세요", "뉴진스 디토"),
    ("버즈 가시 다운받아줘", "버즈 가시"),
    ("아이유 좋은 날 해줘", "아이유 좋은 날"),
    ("아이유 좋은 날.", "아이유 좋은 날"),
    ("밤편지라는 노래 재생", "밤편지"),
    ("좋은 날이라는 노래 틀어 주세요", "좋은 날"),
    ("아이라는 노래 틀어줘", "아이"),
    # Titles that contain or end in the same words stay whole.
    ("노래 틀어줘", "노래"),
    ("2AM 이 노래 틀어줘", "2AM 이 노래"),
    ("너의 노래 들려줘", "너의 노래"),
    ("장범준 노래방에서 틀어줘", "장범준 노래방에서"),
    ("날 사랑해줘", "날 사랑해줘"),
    ("사랑해줘 틀어줘", "사랑해줘"),
    ("날 찾아줘", "날 찾아줘"),
    ("아이유 좋은 날", "아이유 좋은 날"),
]


class VoiceTextTest(unittest.TestCase):
    def test_request_words_are_dropped(self):
        for spoken, query in CASES:
            with self.subTest(spoken):
                self.assertEqual(sf.clean_voice_text(spoken), query)


if __name__ == "__main__":
    unittest.main()
