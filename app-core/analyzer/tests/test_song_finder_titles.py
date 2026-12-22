"""Tests for the singer and title taken from an upload's title.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``.
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _stubs  # noqa: E402,F401

import song_finder as sf  # noqa: E402


class DeriveMetaTest(unittest.TestCase):
    def assert_names(self, cases):
        for upload, artist, title in cases:
            with self.subTest(upload=upload):
                found = sf.derive_meta({"title": upload, "channel": "가사모아"})
                self.assertEqual(found[:2], (artist, title))

    def test_lyric_channel_words_at_the_end_are_dropped(self):
        self.assert_names([
            ("머무르 - 꿈꾸던 어른이 되었나요? / Lyrics / 가사", "머무르", "꿈꾸던 어른이 되었나요?"),
            ("AKMU (악뮤) - 소문의 낙원 {가사 Lyrics}", "AKMU (악뮤)", "소문의 낙원"),
            ("김나영 - 솔직하게 말해서 나 | 가사", "김나영", "솔직하게 말해서 나"),
            ("ASH ISLAND – Beautiful (Feat. Skinny Brown) | Lyrics · 가사",
             "ASH ISLAND", "Beautiful (Feat. Skinny Brown)"),
            ("CORTIS (코르티스) - YOUNGCREATORCREWㅣ[가사/Lyrics]", "CORTIS (코르티스)", "YOUNGCREATORCREW"),
            ("VINXEN - 파란방 / 가사 (lyrics)", "VINXEN", "파란방"),
            ("임창정 - 소주 한 잔 | K-pop", "임창정", "소주 한 잔"),
            ("BIGBANG - '꽃 길' LYRICS VIDEO", "BIGBANG", "꽃 길"),
        ])

    def test_a_last_bracket_that_repeats_the_title_is_dropped(self):
        self.assert_names([
            ("기리보이 - KISS ME (Feat. BIG Naughty) [KISS ME]ㅣLyrics/가사",
             "기리보이", "KISS ME (Feat. BIG Naughty)"),
            ("ASH ISLAND - Kill Me Tonight [More ISLAND]ᅵLyrics/가사",
             "ASH ISLAND", "Kill Me Tonight [More ISLAND]"),
        ])

    def test_a_quoted_title_may_be_followed_by_brackets_and_mv(self):
        self.assert_names([
            ("임창정 '소주 한 잔' (Soju Hanjan)", "임창정", "소주 한 잔"),
            ("NewJeans (뉴진스) 'Ditto' Official MV (side A)", "NewJeans (뉴진스)", "Ditto"),
            ("임영웅 '사랑은 늘 도망가' [신사와 아가씨 OST]", "임영웅", "사랑은 늘 도망가"),
        ])

    def test_a_quoted_name_on_the_left_is_the_title(self):
        self.assert_names([
            ("'소주 한 잔' (Soju Hanjan) - IM CHANG JUNG | K-pop", "IM CHANG JUNG", "소주 한 잔"),
            ("'첫눈처럼 너에게 가겠다' - 에일리 (Ailee)", "에일리 (Ailee)", "첫눈처럼 너에게 가겠다"),
        ])

    def test_titles_that_were_right_stay_right(self):
        self.assert_names([
            ("[MV] IU(아이유) _ Good Day(좋은 날)", "IU(아이유)", "Good Day(좋은 날)"),
            ("버즈 - 가시 [가사/Lyrics]", "버즈", "가시"),
            ("임창정 '소주 한 잔'", "임창정", "소주 한 잔"),
            ("NewJeans (뉴진스) 'Bubble Gum' Official MV", "NewJeans (뉴진스)", "Bubble Gum"),
            ("BLACKPINK - '뚜두뚜두 (DDU-DU DDU-DU)' M/V", "BLACKPINK", "뚜두뚜두 (DDU-DU DDU-DU)"),
            ("에픽하이 (Epik High) feat. 윤하 - 우산", "에픽하이 (Epik High) feat. 윤하", "우산"),
            ("Eminem ft. Rihanna - Love The Way You Lie", "Eminem ft. Rihanna", "Love The Way You Lie"),
            ("“Weird Al” Yankovic - Eat It", "“Weird Al” Yankovic", "Eat It"),
            ("Guns N' Roses - Sweet Child O' Mine (Official Music Video)",
             "Guns N' Roses", "Sweet Child O' Mine"),
            ("거미 - 구르미 그린 달빛 [구르미 그린 달빛 OST] [가사/Lyrics]",
             "거미", "구르미 그린 달빛 [구르미 그린 달빛 OST]"),
            ("장범준 - 노래방에서", "장범준", "노래방에서"),
            ("AC/DC - Thunderstruck", "AC/DC", "Thunderstruck"),
        ])

    def test_a_stored_title_without_its_slashes_loses_the_words_too(self):
        # Downloads lose "/" in their file name, which is a video's title.
        self.assertEqual(sf.strip_tags("꿈꾸던 어른이 되었나요 Lyrics 가사"), "꿈꾸던 어른이 되었나요")


class SwappedNamesTest(unittest.TestCase):
    """A song stored as "singer - title" the wrong way round."""

    def find(self, uploads, title, artist, *, searches=2):
        queries = []

        def search(query, tools, log):
            queries.append(query)
            return sf.rank_karaoke(
                [{"id": "aaaaaaaaaaa", "title": t, "duration": 235.0,
                  "channel": "TJ노래방 공식 유튜브채널"} for t in uploads], query)

        match = sf.find_tj_video(title, artist, 230.0, None, lambda message: None, search=search)
        self.assertEqual(len(queries), searches, "no search beyond the usual ones")
        return match

    def test_the_tj_video_is_found_the_other_way_round(self):
        match = self.find(["[TJ노래방] 눈물샤워(Feat.에일리) - 배치기 / TJ Karaoke"],
                          "배치기", "눈물샤워 (feat. 에일리)")
        self.assertIsNotNone(match)
        self.assertEqual(match.artist_sim, 1.0)

    def test_both_names_must_match(self):
        for upload in (
            "[TJ노래방] 눈물샤워 - 다른가수 / TJ Karaoke",
            "[TJ노래방] 눈물 - 배치기 / TJ Karaoke",
            "[TJ노래방] 눈물샤워 - Baechigi / TJ Karaoke",
        ):
            with self.subTest(upload=upload):
                self.assertIsNone(self.find([upload], "배치기", "눈물샤워 (feat. 에일리)"))

    def test_an_unknown_singer_is_not_swapped(self):
        self.assertIsNone(self.find(["[TJ노래방] 봄날 - 방탄소년단 / TJ Karaoke"], "방탄소년단", "", searches=1))


if __name__ == "__main__":
    unittest.main()
