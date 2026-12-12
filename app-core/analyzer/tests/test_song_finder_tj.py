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


class TitleMatchTest(unittest.TestCase):
    """The whole title must match: a title that only starts the same is another song."""

    def test_longer_titles_by_the_same_artist_are_other_songs(self):
        for asked, other, artist in (("Love", "Love Me", "아무개"), ("봄날", "봄날2", "방탄소년단"),
                                     ("사랑해", "사랑해요", "아무개"), ("봄날", "봄날 2", "방탄소년단"),
                                     ("좋은날", "좋은날이야", "아이유")):
            with self.subTest(asked=asked, other=other):
                self.assertFalse(sf.title_matches(asked, other))
                cands = ranked(entry("o", tj_title(other, artist)))
                self.assertIsNone(sf.pick_tj_match(cands, asked, artist, 240.0))
                self.assertIsNone(sf.pick_tj_match(cands, asked, "", 240.0))

    def test_right_song_wins_over_a_longer_title(self):
        cands = ranked(entry("o", tj_title("봄날2", "방탄소년단(BTS)")),
                       entry("r", tj_title("봄날", "방탄소년단(BTS)")))
        m = sf.pick_tj_match(cands, "봄날", "BTS", 240.0)
        self.assertTrue(m.candidate.id.startswith("r"))

    def test_harmless_differences_still_match(self):
        for asked, tj in (("좋은 날", "좋은날"), ("HYPE BOY", "Hype Boy"), ("Love wins all", "Love Wins All"),
                          ("Ｌｏｖｅ ｗｉｎｓ ａｌｌ", "Love wins all"), ("밤양갱!", "밤양갱"),
                          ("Love & Peace", "Love and Peace"), ("Hype-Boy", "Hype Boy"),
                          ("Good Day", "좋은날(Good Day)"), ("좋은 날", "좋은날(Good Day)"),
                          ("밤양갱 (feat. 누구)", "밤양갱"), ("Hype Boy", "Hype Boy (Live)")):
            with self.subTest(asked=asked, tj=tj):
                self.assertTrue(sf.title_matches(asked, tj))

    def test_tj_decorations_are_ignored(self):
        for tj in (tj_title("밤양갱(MR)", "비비(BIBI)"), tj_title("밤양갱(Inst.)", "비비(BIBI)"),
                   tj_title("밤양갱", "비비(BIBI)", " / 남자키"), "[TJ노래방] 밤양갱 / 여자키 - 비비(BIBI) / TJ Karaoke",
                   "[TJ노래방] 밤양갱 MR - 비비(BIBI) / TJ Karaoke", tj_title("밤양갱(2024 Ver.)", "비비(BIBI)"),
                   tj_title("밤양갱(Feat. 누구)", "비비(BIBI)")):
            with self.subTest(tj=tj):
                self.assertIsNotNone(sf.pick_tj_match(ranked(entry("a", tj)), "밤양갱", "BIBI", 230.0))

    def test_same_script_brackets_are_part_of_the_name(self):
        # 'Love (Me)' is not 'Love' with another name in brackets.
        self.assertFalse(sf.title_matches("Love", "Love (Me)"))
        self.assertFalse(sf.title_matches("봄날", "봄날 (2)"))
        self.assertTrue(sf.title_matches("Love (Me)", "Love(Me)"))

    def test_mr_chu_is_a_title(self):
        self.assertTrue(sf.title_matches("Mr. Chu", "Mr.Chu"))
        self.assertFalse(sf.title_matches("Chu", "Mr. Chu"))


class KaraokeSearchOrderTest(unittest.TestCase):
    """Karaoke mode downloads the first result when the user does not pick one."""

    def test_plain_version_comes_before_key_and_mr_versions(self):
        results = [entry("key", tj_title("밤양갱", "비비(BIBI)", " / 남자키")),
                   entry("mr", tj_title("밤양갱(MR)", "비비(BIBI)")),
                   entry("plain", tj_title("밤양갱", "비비(BIBI)"))]
        self.assertTrue(sf.rank_karaoke(results, "비비 밤양갱")[0].id.startswith("plain"))
        self.assertTrue(sf.rank_karaoke(results, "밤양갱 남자키")[0].id.startswith("key"))
        self.assertTrue(sf.rank_karaoke(results, "밤양갱 MR")[0].id.startswith("mr"))

    def test_a_version_word_in_the_artist_name_is_not_a_version(self):
        results = [entry("a", tj_title("Gasoline", "키(KEY)")), entry("b", tj_title("Gasoline", "키(KEY)", " / 여자키"))]
        ranked_ = sf.rank_karaoke(results, "키 Gasoline")
        self.assertTrue(ranked_[0].id.startswith("a"))
        self.assertEqual(ranked_[0].score, sf.rank_karaoke(results[:1], "키 Gasoline")[0].score)


class SameTitleOtherArtistTest(unittest.TestCase):
    """Two songs with one title: the wrong one's video would time the lyrics wrongly but plausibly."""

    def test_without_an_artist_two_singers_of_the_title_give_no_video(self):
        cands = ranked(entry("bts", tj_title("봄날", "방탄소년단(BTS)"), duration=280.0),
                       entry("kim", tj_title("봄날", "김연자"), duration=250.0))
        self.assertIsNone(sf.pick_tj_match(cands, "봄날", "", 270.0))

    def test_without_an_artist_one_singer_in_two_spellings_is_one_singer(self):
        cands = ranked(entry("a", tj_title("좋은날", "아이유"), duration=235.0),
                       entry("b", tj_title("좋은날", "아이유(IU)"), duration=236.0))
        self.assertIsNotNone(sf.pick_tj_match(cands, "좋은날", "", 233.0))

    def test_plain_video_of_the_confirmed_artist_beats_a_live_one(self):
        # Only the live video spells the artist 'IU'; the plain one says '아이유', the same singer.
        cands = ranked(entry("live", tj_title("좋은날(Live)", "아이유(IU)"), duration=250.0),
                       entry("plain", tj_title("좋은날", "아이유"), duration=236.0))
        m = sf.pick_tj_match(cands, "좋은 날", "IU", 233.0)
        self.assertTrue(m.candidate.id.startswith("plain"))
        self.assertEqual(m.artist_sim, 1.0)

    def test_unconfirmed_video_of_another_singer_stays_out(self):
        cands = ranked(entry("live", tj_title("봄날(Live)", "방탄소년단(BTS)"), duration=280.0),
                       entry("kim", tj_title("봄날", "김연자"), duration=275.0))
        m = sf.pick_tj_match(cands, "봄날", "BTS", 274.0)
        self.assertTrue(m.candidate.id.startswith("live"))


class ArtistTest(unittest.TestCase):
    def test_both_forms_on_either_side_confirm_the_artist(self):
        # TJ line has both forms; the user's tag has one of them.
        for asked in ("IU", "아이유", "아이유(IU)"):
            m = sf.pick_tj_match(ranked(entry("a", tj_title("좋은날", "아이유(IU)"))), "좋은날", asked, None)
            self.assertIsNotNone(m, asked)
            self.assertEqual(m.artist_sim, 1.0)
        # The user's tag has both forms; the TJ line only one.
        for tj_artist in ("IU", "아이유"):
            m = sf.pick_tj_match(ranked(entry("a", tj_title("좋은날", tj_artist))), "좋은날", "아이유 (IU)", None)
            self.assertIsNotNone(m, tj_artist)
            self.assertEqual(m.artist_sim, 1.0)

    def test_other_script_only_needs_a_close_duration(self):
        cands = ranked(entry("a", tj_title("봄날", "방탄소년단"), duration=278.0))
        m = sf.pick_tj_match(cands, "봄날", "BTS", 274.0)
        self.assertIsNotNone(m)
        self.assertIn("artist_unconfirmed", m.notes)
        self.assertIsNone(sf.pick_tj_match(cands, "봄날", "BTS", None))  # no duration to check
        self.assertIsNone(sf.pick_tj_match(cands, "봄날", "BTS", 240.0))  # 38 s off
        self.assertIsNone(sf.pick_tj_match(ranked(entry("a", tj_title("봄날2", "방탄소년단"), duration=278.0)),
                                           "봄날", "BTS", 274.0))

    def test_same_script_different_artist_is_rejected(self):
        self.assertIsNone(sf.pick_tj_match(ranked(entry("a", tj_title("좋은날", "다른가수"), duration=240.0)),
                                           "좋은날", "아이유", 240.0))
        self.assertIsNone(sf.pick_tj_match(ranked(entry("a", tj_title("Love", "Other Band"), duration=240.0)),
                                           "Love", "IU", 240.0))
        # The TJ line gives both forms and neither is the asked artist.
        self.assertIsNone(sf.pick_tj_match(ranked(entry("a", tj_title("좋은날", "다른가수(OTHER)"), duration=240.0)),
                                           "좋은날", "아이유", 240.0))

    def test_confirmed_artist_beats_unconfirmed(self):
        cands = ranked(entry("u", tj_title("봄날", "방탄소년단"), duration=240.0),
                       entry("c", tj_title("봄날", "BTS"), duration=250.0))
        m = sf.pick_tj_match(cands, "봄날", "BTS", 240.0)
        self.assertTrue(m.candidate.id.startswith("c"))

    def test_two_unconfirmed_artists_are_ambiguous(self):
        cands = ranked(entry("a", tj_title("봄날", "방탄소년단"), duration=240.0),
                       entry("b", tj_title("봄날", "다른가수"), duration=242.0))
        self.assertIsNone(sf.pick_tj_match(cands, "봄날", "BTS", 240.0))


class KoreanTaggingStylesTest(unittest.TestCase):
    """Common ways Korean songs are tagged, against how TJ titles them."""

    def test_untagged_artist_is_no_artist(self):
        # The app tags a song without an artist 'Unknown Artist'; that is no singer to check.
        cands = ranked(entry("a", tj_title("Hype Boy", "NewJeans"), duration=182.0))
        m = sf.pick_tj_match(cands, "Hype Boy", "Unknown Artist", 179.0)
        self.assertIsNotNone(m)
        self.assertIn("no_artist", m.notes)
        self.assertIsNotNone(sf.pick_tj_match(cands, "Hype Boy", "[Unknown Artist]", 179.0))
        # Two singers of the title stay ambiguous, as with an empty artist.
        cands = ranked(entry("bts", tj_title("봄날", "방탄소년단(BTS)"), duration=276.0),
                       entry("kim", tj_title("봄날", "김연자"), duration=273.0))
        self.assertIsNone(sf.pick_tj_match(cands, "봄날", "Unknown Artist", 274.0))

    def test_untagged_artist_is_not_searched_for(self):
        queries = []

        def search(query, tools, log):
            queries.append(query)
            return ranked(entry("a", tj_title("사랑했지만", "김광석"), duration=240.0))

        m = sf.find_tj_video("사랑했지만", "Unknown Artist", 238.0, sf.Tools(None, None), print, search=search)
        self.assertEqual(queries, ["사랑했지만"])
        self.assertTrue(m.candidate.id.startswith("a"))

    def test_without_an_artist_the_length_must_be_close(self):
        # A remake or another song of the same title by a singer we cannot check.
        cands = ranked(entry("a", tj_title("사랑했지만", "김광석"), duration=300.0))
        self.assertIsNone(sf.pick_tj_match(cands, "사랑했지만", "", 238.0))
        self.assertIsNotNone(sf.pick_tj_match(cands, "사랑했지만", "", 290.0))

    def test_accented_artist_matches_tj_spelling(self):
        m = sf.pick_tj_match(ranked(entry("a", tj_title("APT.", "로제(ROSE),Bruno Mars"), duration=172.0)),
                             "APT.", "ROSÉ", 170.0)
        self.assertIsNotNone(m)
        self.assertEqual(m.artist_sim, 1.0)
        self.assertIsNotNone(sf.pick_tj_match(ranked(entry("a", tj_title("Gone", "로제(ROSE)"), duration=210.0)),
                                              "Gone", "로제 (ROSÉ)", 206.0))
        # Accents only fold; Hangul is not broken apart.
        self.assertEqual(sf._canon("좋은 날 Café"), "좋은날cafe")
        # Japanese voiced marks are letters, not accents: が is not か.
        self.assertFalse(sf.title_matches("がっこう", "かっこう"))
        self.assertTrue(sf.title_matches("ぱぴぷ", "ぱぴぷ"))

    def test_feat_inside_a_bracket_with_prod(self):
        # Melon tags IU's '에잇' as '에잇(Prod.&Feat. SUGA of BTS)'.
        for tj in (tj_title("에잇(Prod.&Feat.SUGA of BTS)", "아이유"), tj_title("에잇", "아이유(IU)")):
            with self.subTest(tj=tj):
                cands = ranked(entry("a", tj, duration=170.0))
                self.assertIsNotNone(sf.pick_tj_match(cands, "에잇(Prod.&Feat. SUGA of BTS)", "아이유", 168.0))
        self.assertEqual(sf.tj_variants("에잇(Prod.&Feat. SUGA of BTS)"), {"에잇"})

    def test_feat_inside_a_word_is_part_of_the_title(self):
        # 'Defeat the Night' kept only 'De', so any 'Defeat ...' TJ video matched it.
        self.assertFalse(sf.title_matches("Defeat the Night", "Defeat Everything"))
        self.assertEqual(sf.tj_variants("Defeat the Night"), {"defeatthenight"})
        self.assertEqual(sf.tj_variants("Left. Right"), {"leftright"})
        # A real feat tail still goes, also glued to Hangul.
        self.assertEqual(sf.tj_variants("Defeat the Night feat. Someone"), {"defeatthenight"})
        self.assertEqual(sf.tj_variants("에잇feat. SUGA"), {"에잇"})
        self.assertEqual(sf.tj_artist_variants("아이유 Feat. 박명수"), {"아이유"})

    def test_ost_and_alternate_titles(self):
        for asked, artist, tj, tj_artist in (
                ("Stay With Me (도깨비 OST Part.1)", "찬열 (CHANYEOL), 펀치 (Punch)",
                 "Stay With Me(도깨비OST)", "찬열,펀치"),
                ("모든 날, 모든 순간 (Every day, Every Moment)", "폴킴", "모든날모든순간(Every day, Every Moment)", "폴킴"),
                ("Every day, Every Moment", "Paul Kim", "모든날모든순간(Every day, Every Moment)", "폴킴(Paul Kim)"),
                ("사랑은 늘 도망가", "임영웅", "사랑은늘도망가(신사와아가씨OST)", "임영웅"),
                ("Rough", "GFRIEND", "시간을달려서(ROUGH)", "여자친구(GFRIEND)")):
            with self.subTest(asked=asked):
                cands = ranked(entry("a", tj_title(tj, tj_artist), duration=232.0))
                self.assertIsNotNone(sf.pick_tj_match(cands, asked, artist, 230.0))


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


class SearchYoutubeDL:
    """Fake yt-dlp for searches: the TJ channel search and the search across YouTube
    answer from class-level lists (or raise when given an exception)."""
    channel: object = []
    wide: object = []
    urls: list = []

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        SearchYoutubeDL.urls.append(url)
        answer = SearchYoutubeDL.channel if url.startswith(sf.TJ_CHANNEL_SEARCH) else SearchYoutubeDL.wide
        if isinstance(answer, Exception):
            raise answer
        return {"entries": list(answer)}


class KaraokeSearchFallbackTest(unittest.TestCase):
    """The TJ channel search can answer with other songs only; then the search across
    YouTube must run too, or the song is marked as having no TJ video."""

    def search(self, query, channel, wide):
        fake = types.ModuleType("yt_dlp")
        fake.YoutubeDL = SearchYoutubeDL
        SearchYoutubeDL.channel, SearchYoutubeDL.wide, SearchYoutubeDL.urls = channel, wide, []
        with stubbed({"yt_dlp": fake}), mock.patch.object(sys, "stderr", io.StringIO()):
            return sf.search_karaoke(query, sf.Tools(None, None), print)

    def test_unrelated_channel_results_fall_back_to_a_wide_search(self):
        channel = [entry("o1", tj_title("너랑나", "아이유")), entry("o2", tj_title("밤편지", "아이유"))]
        wide = [entry("w1", "좋은날 아이유 노래방 커버", channel="아무개"),
                entry("w2", tj_title("좋은날", "아이유"))]
        cands = self.search("좋은날 아이유", channel, wide)
        self.assertEqual(len(SearchYoutubeDL.urls), 2)
        ids = [c.id[:2] for c in cands]
        self.assertIn("w2", ids)
        self.assertNotIn("w1", ids)  # not a TJ upload
        self.assertEqual(ids[0], "w2")
        m = sf.pick_tj_match(cands, "좋은날", "아이유", 240.0)
        self.assertTrue(m.candidate.id.startswith("w2"))

    def test_find_tj_video_finds_it_through_the_wide_search(self):
        channel = [entry("o1", tj_title("너랑나", "아이유"))]
        wide = [entry("w2", tj_title("좋은날", "아이유"))]
        fake = types.ModuleType("yt_dlp")
        fake.YoutubeDL = SearchYoutubeDL
        SearchYoutubeDL.channel, SearchYoutubeDL.wide, SearchYoutubeDL.urls = channel, wide, []
        with stubbed({"yt_dlp": fake}), mock.patch.object(sys, "stderr", io.StringIO()):
            m = sf.find_tj_video("좋은날", "아이유", 240.0, sf.Tools(None, None), print)
        self.assertTrue(m.candidate.id.startswith("w2"))

    def find(self, channel, wide):
        fake = types.ModuleType("yt_dlp")
        fake.YoutubeDL = SearchYoutubeDL
        SearchYoutubeDL.channel, SearchYoutubeDL.wide, SearchYoutubeDL.urls = channel, wide, []
        with stubbed({"yt_dlp": fake}), mock.patch.object(sys, "stderr", io.StringIO()):
            return sf.find_tj_video("좋은날", "아이유", 240.0, sf.Tools(None, None), print)

    def test_a_search_cut_off_by_the_network_is_not_a_missing_video(self):
        # "Not found" is remembered by the app for good; a weak Wi-Fi that cut
        # off one of the searches must leave the song to be looked up again.
        offline = RuntimeError("Unable to download API page: <urlopen error [Errno 11001] getaddrinfo failed>")
        other_song = [entry("o1", tj_title("너랑나", "아이유"))]
        for channel, wide in ((other_song, offline), (offline, other_song), (offline, [])):
            with self.assertRaises(RuntimeError) as ctx:
                self.find(channel, wide)
            self.assertEqual(sf.classify_error(str(ctx.exception)), "network")
        with self.assertRaises(RuntimeError):
            self.find(other_song, RuntimeError("HTTP Error 429: Too Many Requests"))

    def test_both_searches_answering_without_the_song_is_not_found(self):
        other_song = [entry("o1", tj_title("너랑나", "아이유"))]
        self.assertIsNone(self.find(other_song, []))
        # A failure that sending again will not fix does not hold "not found" back.
        self.assertIsNone(self.find(RuntimeError("Unsupported URL: tj channel"), other_song))

    def test_a_matching_channel_result_needs_no_wide_search(self):
        channel = [entry("o1", tj_title("좋은 날", "아이유")), entry("o2", tj_title("너랑나", "아이유"))]
        cands = self.search("좋은날 아이유", channel, RuntimeError("must not search wide"))
        self.assertEqual(len(SearchYoutubeDL.urls), 1)
        self.assertTrue(cands[0].id.startswith("o1"))

    def test_a_failed_wide_search_keeps_the_channel_results(self):
        channel = [entry("o1", tj_title("너랑나", "아이유"))]
        cands = self.search("좋은날 아이유", channel, RuntimeError("HTTP Error 429"))
        self.assertEqual([c.id[:2] for c in cands], ["o1"])

    def test_with_no_channel_results_a_failed_wide_search_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self.search("좋은날 아이유", [], RuntimeError("HTTP Error 429"))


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
