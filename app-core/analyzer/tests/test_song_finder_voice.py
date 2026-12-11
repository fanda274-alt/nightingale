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
    # Spoken requests in other shapes are still cleaned.
    ("아이유 좋은날 찾아줘", "아이유 좋은날"),
    ("좋은날 찾아줘", "좋은날"),
    ("좋은날 틀어 줘", "좋은날"),
    ("아이유 좋은날 틀어줘요", "아이유 좋은날"),
    ("아이유 좋은날 좀 찾아줄래", "아이유 좋은날"),
    ("아이유 좋은 날 찾아 주세요", "아이유 좋은 날"),
    ("아이유 좋은 날 검색해줘", "아이유 좋은 날"),
    ("좋은 날 검색해 줘", "좋은 날"),
    ("아이유 좋은 날 검색", "아이유 좋은 날"),
    ("아이유 좋은 날 노래 검색 좀 해줘", "아이유 좋은 날"),
    ("아이유 노래 검색해줘", "아이유"),
    ("윤종신 노래 틀어줘", "윤종신"),
    ("밤편지라는 노래를 찾아줘", "밤편지"),
    ("아이유 밤편지 노래를 불러줘", "아이유 밤편지"),
    ("가을 찾아줘", "가을"),  # '가을' is a noun, not '가' + object particle
    ("검색해줘", "검색해줘"),  # nothing else said: keep it
    # Titles with 찾아·불러·받아·줘 after an object ('나를', '이름을') are titles.
    ("나를 찾아줘", "나를 찾아줘"),
    ("나를 찾아줘 틀어줘", "나를 찾아줘"),
    ("나를 찾아줘 노래 틀어줘", "나를 찾아줘"),
    ("나를 찾아줘 좀 틀어줘", "나를 찾아줘"),
    ("나를 불러줘", "나를 불러줘"),
    ("내 이름을 불러줘", "내 이름을 불러줘"),
    ("날 받아줘", "날 받아줘"),
    ("그대 이름을 불러 틀어줘", "그대 이름을 불러"),
    ("너를 찾아서 틀어줘", "너를 찾아서"),
    ("정준일 안아줘 틀어줘", "정준일 안아줘"),
    ("정준일 안아줘", "정준일 안아줘"),
    ("기억해줘 틀어줘", "기억해줘"),
    ("말해줘 검색해줘", "말해줘"),
    # Titles that end in 노래 after a describing word stay whole.
    ("지코 아무 노래 틀어줘", "지코 아무 노래"),
    ("지코 아무노래 틀어줘", "지코 아무노래"),
    ("그대에게 바치는 노래 들려줘", "그대에게 바치는 노래"),
    ("내가 부르던 노래 재생", "내가 부르던 노래"),
    ("10cm 사랑은 은하수 다방에서 틀어줘", "10cm 사랑은 은하수 다방에서"),
]


class VoiceTextTest(unittest.TestCase):
    def test_request_words_are_dropped(self):
        for spoken, query in CASES:
            with self.subTest(spoken):
                self.assertEqual(sf.clean_voice_text(spoken), query)


if __name__ == "__main__":
    unittest.main()
