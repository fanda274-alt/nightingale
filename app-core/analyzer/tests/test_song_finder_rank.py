"""song_finder.py search ranking: which result is picked for a typed song.

The app downloads the first result when the user did not pick one, so these
tests use result lists shaped like real YouTube searches for Korean songs
(titles, channels and lengths typical of each kind of upload) and check that
the song's own recording comes first, not a live stage, a music video with a
long skit, a cover, a sped-up edit, a loop or a karaoke track.
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _stubs  # noqa: E402,F401  (puts the analyzer folder on sys.path)

import song_finder as sf  # noqa: E402


def e(vid, title, channel, duration, views, verified=False):
    vid = (vid + "_" * 11)[:11]
    return {"id": vid, "title": title, "channel": channel, "duration": duration,
            "view_count": views, "channel_is_verified": verified}


def m(minutes, seconds):
    return minutes * 60 + seconds


# (name, query, mode, results in YouTube's order, expected first id)
SCENARIOS = [
    (
        "topic_track_beats_mv", "아이유 좋은 날", "audio",
        [
            e("mv", "[MV] IU(아이유) _ Good Day(좋은 날)", "1theK (원더케이)", m(3, 58), 98_000_000, True),
            e("topic", "좋은 날", "아이유 - Topic", m(3, 53), 1_200_000),
            e("live", "아이유 좋은날 3단고음 라이브 | 2011 콘서트", "Kpop Live", m(4, 12), 3_000_000),
            e("tj", "[TJ노래방] 좋은날 - 아이유 / TJ Karaoke", "TJ노래방 TJKaraoke", m(4, 1), 2_500_000, True),
            e("lyric", "아이유 (IU) - 좋은 날 (Good Day) [가사/Lyrics]", "멜로디 가사", m(3, 53), 900_000),
        ],
        "topic",
    ),
    (
        "other_song_topic_track_loses_to_the_song", "아이유 좋은 날", "audio",
        [
            e("mv", "[MV] IU(아이유) _ Good Day(좋은 날)", "1theK (원더케이)", m(3, 53), 98_000_000, True),
            e("other1", "너랑 나", "아이유 - Topic", m(4, 6), 900_000),
            e("lyric", "아이유 (IU) - 좋은 날 (Good Day) [가사/Lyrics]", "멜로디 가사", m(3, 53), 900_000),
            e("other2", "잔소리", "아이유 - Topic", m(3, 40), 400_000),
        ],
        "mv",
    ),
    (
        "mv_with_drama_skit_loses_to_matching_audio", "임영웅 사랑은 늘 도망가", "audio",
        [
            e("mv", "[MV] 임영웅 - 사랑은 늘 도망가 (신사와 아가씨 OST)", "임영웅 Lim Young Woong", m(5, 41),
              52_000_000, True),
            e("audio", "임영웅 - 사랑은 늘 도망가 (Official Audio)", "신사와 아가씨 OST", m(4, 7), 3_000_000),
            e("lyric", "임영웅 - 사랑은 늘 도망가 / 가사", "가사 맛집", m(4, 7), 6_000_000),
            e("show", "[풀버전] 임영웅 - 사랑은 늘 도망가 ♬ 사랑의 콜센타", "TV CHOSUN JOY", m(4, 33), 9_000_000, True),
        ],
        "audio",
    ),
    (
        "mv_with_long_intro_loses_to_lyric_uploads_of_the_song_length", "김호중 나보다 더 사랑해요", "audio",
        [
            e("mv", "김호중 - 나보다 더 사랑해요 Official M/V", "김호중 Kim Ho Joong", m(6, 2), 4_000_000, True),
            e("lyric1", "김호중 - 나보다 더 사랑해요 (가사)", "트로트 가사", m(4, 21), 800_000),
            e("lyric2", "[Lyrics] 김호중 나보다 더 사랑해요 가사", "노래가사방", m(4, 21), 300_000),
            e("live", "김호중 - 나보다 더 사랑해요 | 열린음악회", "KBS 레전드 케이팝", m(4, 40), 2_000_000, True),
        ],
        "lyric1",
    ),
    (
        "extra_query_word_keeps_the_topic_track", "아이유 밤편지 노래", "audio",
        [
            e("mv", "[MV] IU(아이유) _ Through the Night(밤편지)", "1theK (원더케이)", m(4, 53),
              200_000_000, True),
            e("topic", "밤편지", "IU - Topic", m(4, 13), 3_000_000),
            e("other", "너랑 나", "IU - Topic", m(4, 6), 900_000),
            e("live", "아이유 밤편지 라이브 콘서트", "Kpop Live", m(4, 30), 3_000_000),
        ],
        "topic",
    ),
    (
        "stage_mix_is_live", "아이브 러브다이브", "audio",
        [
            e("mix", "아이브 러브다이브 교차편집", "교편장인", m(3, 10), 25_000_000),
            e("lyric", "IVE (아이브) - LOVE DIVE (러브다이브) [가사/Lyrics]", "케이팝 가사", m(2, 58), 2_000_000),
            e("fancam", "[4K] 아이브 장원영 러브다이브 직캠", "팬캠 저장소", m(3, 5), 8_000_000),
        ],
        "lyric",
    ),
    (
        "korean_remix_and_speed_edits", "뉴진스 디토", "audio",
        [
            e("remix", "뉴진스 디토 리믹스 (클럽 버전)", "DJ 믹스", m(3, 30), 3_000_000),
            e("sped", "뉴진스 디토 1.25배속", "빠른노래", m(2, 30), 5_000_000),
            e("lyric", "NewJeans (뉴진스) - Ditto [가사/Lyrics]", "케이팝 가사", m(3, 6), 1_000_000),
        ],
        "lyric",
    ),
    (
        "hours_long_loop", "성시경 거리에서", "audio",
        [
            e("loop", "성시경 거리에서 3시간 연속재생 광고없음", "노동요 채널", m(180, 0), 2_000_000),
            e("loop2", "성시경 - 거리에서 10 hours", "Loop Songs", m(30, 0), 400_000),
            e("live", "성시경 - 거리에서 [더 시즌즈]", "KBS Kpop", m(4, 50), 5_000_000, True),
            e("lyric", "성시경 - 거리에서 (가사)", "발라드 가사", m(4, 36), 1_500_000),
        ],
        "lyric",
    ),
    (
        "trot_audition_stage", "송가인 가인이어라", "audio",
        [
            e("show", "[미스트롯] 송가인 - 가인이어라 ♬ 결승전", "TV CHOSUN", m(4, 25), 15_000_000, True),
            e("ky", "[KY 금영노래방] 송가인 - 가인이어라 (KY.24578)", "KY KARAOKE", m(3, 58), 800_000, True),
            e("lyric", "송가인 - 가인이어라 (가사)", "트로트 가사", m(3, 52), 600_000),
        ],
        "lyric",
    ),
    (
        "killing_voice_and_karaoke", "볼빨간사춘기 우주를 줄게", "audio",
        [
            e("kv", "볼빨간사춘기(BOL4)의 킬링보이스를 라이브로! - 우주를줄게, 여행", "딩고 뮤직 / dingo music",
              m(18, 30), 9_000_000, True),
            e("mr", "[MR/노래방] 우주를 줄게 - 볼빨간사춘기 (멜로디 제거)", "MR 반주", m(4, 0), 500_000),
            e("mv", "[MV] 볼빨간사춘기 (BOL4) _ 우주를 줄게 (Galaxy)", "1theK (원더케이)", m(4, 3), 70_000_000, True),
        ],
        "mv",
    ),
    (
        "male_key_cover", "버즈 가시", "audio",
        [
            e("cover", "버즈 - 가시 (여자키 커버) | 불러봤어요", "노래하는 지수", m(4, 20), 2_000_000),
            e("audio", "버즈 (Buzz) - 가시 [Audio]", "Buzz Official", m(4, 32), 4_000_000),
            e("live", "버즈 - 가시 LIVE (2019 콘서트)", "버즈 팬", m(5, 2), 6_000_000),
        ],
        "audio",
    ),
    (
        "video_mode_keeps_the_music_video", "임영웅 사랑은 늘 도망가", "video",
        [
            e("mv", "[MV] 임영웅 - 사랑은 늘 도망가 (신사와 아가씨 OST)", "임영웅 Lim Young Woong", m(5, 41),
              52_000_000, True),
            e("audio", "임영웅 - 사랑은 늘 도망가 (Official Audio)", "신사와 아가씨 OST", m(4, 7), 3_000_000),
            e("lyric", "임영웅 - 사랑은 늘 도망가 / 가사", "가사 맛집", m(4, 7), 6_000_000),
        ],
        "mv",
    ),
    (
        "asked_for_live_gets_live", "아이유 좋은 날 라이브", "audio",
        [
            e("topic", "좋은 날", "아이유 - Topic", m(3, 53), 1_200_000),
            e("live", "아이유 좋은날 라이브 | 2011 콘서트", "Kpop Live", m(4, 12), 3_000_000),
        ],
        "live",
    ),
    (
        # A Korean spelling of an English title can't be compared with the Topic titles; the
        # lyric upload naming 'Hype Boy' tells which of the group's Topic tracks is the song.
        "hangul_spelling_of_an_english_title", "뉴진스 하입보이", "audio",
        [
            e("lyric", "NewJeans (뉴진스) - Hype Boy [가사/Lyrics]", "케이팝 가사", m(2, 59), 3_000_000),
            e("att", "Attention", "NewJeans - Topic", m(3, 0), 90_000_000),
            e("hype", "Hype Boy", "NewJeans - Topic", m(2, 59), 50_000_000),
        ],
        "hype",
    ),
    (
        "english_query_for_a_korean_title", "IU Good Day", "audio",
        [
            e("mv", "[MV] IU(아이유) _ Good Day(좋은 날)", "1theK (원더케이)", m(3, 58), 98_000_000, True),
            e("other", "너랑 나", "아이유 - Topic", m(4, 6), 9_000_000),
            e("topic", "좋은 날", "아이유 - Topic", m(3, 53), 1_200_000),
        ],
        "topic",
    ),
    (
        # 'Mr' is part of the band name (Mr.Children - Topic), not a request for an MR track.
        "mr_in_the_artist_name_is_not_a_karaoke_request", "Mr Children Sign", "audio",
        [
            e("mr", "[MR] Mr.Children - Sign (Instrumental) 노래방", "MR 반주", m(5, 30), 300_000),
            e("topic", "Sign", "Mr.Children - Topic", m(5, 28), 900_000),
            e("live", "Mr.Children - Sign (Live)", "미스치루 팬", m(6, 1), 400_000),
        ],
        "topic",
    ),
    (
        # The band 'Live': the live recording is still a live recording.
        "live_as_the_band_name_is_not_a_live_request", "Live Lightning Crashes", "audio",
        [
            e("woodstock", "Live - Lightning Crashes (Live at Woodstock 1999)", "LIVE", m(5, 40), 9_000_000, True),
            e("topic", "Lightning Crashes", "Live - Topic", m(5, 25), 2_000_000),
            e("mv", "Live - Lightning Crashes (Official Music Video)", "LIVE", m(5, 30), 90_000_000, True),
        ],
        "topic",
    ),
    (
        # '노래방' inside the song title '노래방에서'; a version word next to the title is still asked.
        "karaoke_word_in_the_song_title_with_mr_asked", "장범준 노래방에서 mr", "audio",
        [
            e("topic", "노래방에서", "장범준 - Topic", m(4, 2), 600_000),
            e("mr", "[MR/노래방] 노래방에서 - 장범준 (멜로디 제거)", "MR 반주", m(4, 2), 300_000),
        ],
        "mr",
    ),
]


def first_pick(query, mode, entries):
    return sf.rank_candidates(entries, query, mode == "video")[0].id.rstrip("_")


class RankScenarios(unittest.TestCase):
    def test_scenarios(self):
        for name, query, mode, entries, expected in SCENARIOS:
            with self.subTest(name):
                self.assertEqual(first_pick(query, mode, entries), expected)


class RankDetails(unittest.TestCase):
    def test_hours_in_the_song_title_is_not_a_loop(self):
        entries = [
            e("topic", "24시간이 모자라", "선미 - Topic", m(3, 26), 500_000),
            e("loop", "선미 24시간이 모자라 1시간 반복", "노동요", m(60, 0), 90_000),
        ]
        cands = sf.rank_candidates(entries, "선미 24시간이 모자라", False)
        self.assertEqual(cands[0].id.rstrip("_"), "topic")
        self.assertEqual(cands[0].notes, ["official_audio"])

    def test_song_title_with_a_variant_word_keeps_the_official_audio(self):
        entries = [
            e("cover", "Piano Man 피아노 커버 | 마마무", "피아노치는 언니", m(3, 40), 3_000_000),
            e("topic", "Piano Man", "MAMAMOO - Topic", m(3, 37), 400_000),
        ]
        self.assertEqual(first_pick("마마무 piano man", "audio", entries), "topic")

    def test_query_in_other_script_keeps_the_topic_bonus(self):
        self.assertIsNone(sf.title_coverage("IU Good Day", "좋은 날", "아이유 - Topic"))
        self.assertEqual(sf.title_coverage("아이유 좋은 날", "너랑 나", "아이유 - Topic"), 0.0)
        self.assertEqual(sf.title_coverage("IU 좋은날", "좋은 날", "아이유 - Topic"), 1.0)
        # Extra query words ('원곡', '노래', '가사') don't hide a title fully named in the query.
        self.assertEqual(sf.title_coverage("IU 좋은 날 원곡", "좋은 날", "IU - Topic"), 1.0)
        self.assertEqual(sf.title_coverage("아이유 밤편지 노래", "밤편지", "IU - Topic"), 1.0)
        self.assertEqual(sf.title_coverage("아이유 좋은 날 노래", "너랑 나", "IU - Topic"), 0.0)
        # Half of another song's title in the query is not that song's title.
        self.assertEqual(sf.title_coverage("IU Love wins all", "Love poem", "IU - Topic"), 1 / 3)
        self.assertEqual(sf.title_coverage("IU Love wins all", "Love wins all", "IU - Topic"), 1.0)
        self.assertIsNone(sf.title_coverage("아이유", "좋은 날", "아이유 - Topic"))

    def test_topic_tracks_named_nowhere_else_keep_the_bonus(self):
        # No other result names either Topic track: nothing is changed.
        entries = [e("att", "Attention", "NewJeans - Topic", m(3, 0), 90_000_000),
                   e("hype", "Hype Boy", "NewJeans - Topic", m(2, 59), 50_000_000),
                   e("cover", "뉴진스 하입보이 커버", "커버채널", m(3, 1), 1_000)]
        cands = {c.id.rstrip("_"): c for c in sf.rank_candidates(entries, "뉴진스 하입보이", False)}
        self.assertEqual(cands["att"].topic_bonus, sf.TOPIC_BONUS)
        self.assertEqual(cands["hype"].topic_bonus, sf.TOPIC_BONUS)

    def test_expected_duration_wins_over_the_guess(self):
        entries = [
            e("mv", "[MV] 임영웅 - 사랑은 늘 도망가", "임영웅 Lim Young Woong", m(5, 41), 52_000_000, True),
            e("lyric", "임영웅 - 사랑은 늘 도망가 / 가사", "가사 맛집", m(4, 7), 6_000_000),
        ]
        self.assertEqual(first_pick("임영웅 사랑은 늘 도망가", "audio", entries), "mv")  # nothing to compare
        cands = sf.rank_candidates(entries, "임영웅 사랑은 늘 도망가", False, expected_duration=247.0)
        self.assertEqual(cands[0].id.rstrip("_"), "lyric")
        self.assertIn("other_length", cands[1].notes)

    def test_given_length_picks_among_disagreeing_uploads(self):
        # No official audio and no two uploads agree, so nothing is guessed;
        # LRCLIB's length then picks the full-length upload over the cut one.
        entries = [
            e("cut", "임영웅 - 사랑은 늘 도망가 (1절)", "노래 모음", m(2, 30), 9_000_000),
            e("full", "임영웅 - 사랑은 늘 도망가 / 가사", "가사 맛집", m(4, 7), 600_000),
        ]
        self.assertEqual(first_pick("임영웅 사랑은 늘 도망가", "audio", entries), "cut")
        cands = sf.rank_candidates(entries, "임영웅 사랑은 늘 도망가", False, expected_duration=248.5)
        self.assertEqual(cands[0].id.rstrip("_"), "full")

    def test_wrong_given_length_is_ignored(self):
        entries = [
            e("mv", "[MV] IU(아이유) _ Good Day(좋은 날)", "1theK (원더케이)", m(3, 58), 98_000_000, True),
            e("topic", "좋은 날", "아이유 - Topic", m(3, 53), 1_200_000),
            e("lyric", "아이유 (IU) - 좋은 날 (Good Day) [가사/Lyrics]", "멜로디 가사", m(3, 53), 900_000),
        ]
        plain = sf.rank_candidates(entries, "아이유 좋은 날", False)
        # A length that matches no upload (another song's LRCLIB entry, say)
        # changes nothing: the guess from the results is used as before.
        wrong = sf.rank_candidates(entries, "아이유 좋은 날", False, expected_duration=301.0)
        self.assertEqual([c.id for c in wrong], [c.id for c in plain])
        self.assertEqual([c.score for c in wrong], [c.score for c in plain])
        self.assertEqual(wrong[0].id.rstrip("_"), "topic")

    def test_given_length_must_agree_with_the_official_audio_when_there_is_one(self):
        entries = [
            e("topic", "좋은 날", "아이유 - Topic", m(3, 53), 1_200_000),
            e("mv", "[MV] IU(아이유) _ Good Day(좋은 날)", "1theK (원더케이)", m(3, 58), 98_000_000, True),
        ]
        cands = sf.rank_candidates(entries, "아이유 좋은 날", False)
        # 238 s only agrees with the music video (with its intro), not the
        # official audio, so the official audio's length still decides.
        self.assertEqual(sf.trusted_duration(cands, 238.0), float(m(3, 53)))
        self.assertEqual(sf.trusted_duration(cands, 234.5), 234.5)
        self.assertEqual(sf.trusted_duration(cands, None), float(m(3, 53)))
        ranked = sf.rank_candidates(entries, "아이유 좋은 날", False, expected_duration=238.0)
        self.assertEqual(ranked[0].id.rstrip("_"), "topic")

    def test_length_is_not_used_in_video_mode(self):
        entries = [
            e("mv", "[MV] 임영웅 - 사랑은 늘 도망가", "임영웅 Lim Young Woong", m(5, 41), 52_000_000, True),
        ]
        cands = sf.rank_candidates(entries, "임영웅 사랑은 늘 도망가", True, expected_duration=247.0)
        self.assertNotIn("other_length", cands[0].notes)

    def test_length_note_only_on_otherwise_clean_results(self):
        entries = [
            e("topic", "좋은 날", "아이유 - Topic", m(3, 53), 1_200_000),
            e("live", "아이유 좋은날 라이브", "Kpop Live", m(4, 30), 3_000_000),
        ]
        live = sf.rank_candidates(entries, "아이유 좋은 날", False)[1]
        self.assertEqual(live.notes, ["live"])

    def test_broadcaster_stage_channel_is_live_unless_asked(self):
        entries = [e("kbs", "아이유 - 좋은 날", "KBS Kpop", m(4, 0), 1_000_000, True)]
        self.assertIn("live", sf.rank_candidates(entries, "아이유 좋은 날", False)[0].notes)
        self.assertNotIn("live", sf.rank_candidates(entries, "아이유 좋은 날 콘서트", False)[0].notes)

    def test_version_words_in_names(self):
        topic = e("topic", "Sign", "Mr.Children - Topic", m(5, 28), 900_000)
        self.assertEqual(sf.name_phrases([topic], "Mr Children Sign"), ["mr.children"])
        song = e("topic", "노래방에서", "장범준 - Topic", m(4, 2), 600_000)
        self.assertEqual(sf.name_phrases([song], "장범준 노래방에서"), ["노래방에서"])
        # A Topic track's own version tag ('(Inst.)', ' - Live') is not part of its name.
        inst = e("inst", "좋은 날 (Inst.)", "아이유 - Topic", m(3, 53), 100_000)
        dash = e("dash", "좋은 날 - Live", "아이유 - Topic", m(4, 10), 100_000)
        self.assertEqual(sf.name_phrases([inst, dash], "아이유 좋은 날 inst live"), [])
        # A Topic name that is only the version word counts only with the rest of that result in the query.
        other = e("other", "Live", "다른 가수 - Topic", m(3, 0), 1_000)
        self.assertEqual(sf.name_phrases([other], "아이유 좋은 날 live"), [])

    def test_asked_version_still_wins_with_a_topic_instrumental(self):
        entries = [
            e("topic", "좋은 날", "아이유 - Topic", m(3, 53), 1_200_000),
            e("inst", "좋은 날 (Inst.)", "아이유 - Topic", m(3, 53), 100_000),
        ]
        self.assertEqual(first_pick("아이유 좋은 날 inst", "audio", entries), "inst")

    def test_mr_chu_is_not_karaoke(self):
        entries = [e("mv", "Apink 에이핑크 'Mr. Chu' MV", "1theK (원더케이)", m(3, 30), 50_000_000, True)]
        self.assertNotIn("karaoke", sf.rank_candidates(entries, "에이핑크 미스터 츄", False)[0].notes)

    def test_candidate_json_keys_unchanged(self):
        cand = sf.rank_candidates([e("topic", "좋은 날", "아이유 - Topic", m(3, 53), 1)], "아이유 좋은 날", False)[0]
        self.assertEqual(set(sf._candidate_json(cand)),
                         {"id", "url", "title", "channel", "duration", "views", "score", "notes", "artist",
                          "songTitle"})

    def test_a_title_cut_inside_an_emoji_does_not_lose_the_results(self):
        # YouTube sometimes cuts a long title in the middle of an emoji's surrogate pair.
        import io
        import json
        from unittest import mock
        entries = [e("cut", "아이유 좋은 날 \ud83c", "팬 채널", m(3, 53), 10),
                   e("topic", "좋은 날", "아이유 - Topic", m(3, 53), 1_000)]
        buf = io.BytesIO()
        out = io.TextIOWrapper(buf, encoding="utf-8")
        ranked = sf.rank_candidates(entries, "아이유 좋은 날", False)
        with mock.patch.object(sf, "find_deno", return_value=None), \
                mock.patch.object(sf, "search_youtube", return_value=ranked), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
            code = sf.main(["search", "--query", "아이유 좋은 날"])
            out.flush()
        events = [json.loads(line) for line in buf.getvalue().decode("utf-8").splitlines()]
        self.assertEqual(code, 0)
        self.assertEqual(events[-1]["event"], "result")
        self.assertEqual(len(events[-1]["candidates"]), 2)
        self.assertEqual(sf.safe_filename("아이유 - 좋은 날 \ud83c"), "아이유 - 좋은 날")

    def test_search_cli_accepts_a_duration(self):
        args = sf.build_parser().parse_args(["search", "--query", "q", "--duration", "233"])
        self.assertEqual(args.duration, 233.0)
        self.assertEqual(sf.build_parser().parse_args(["search", "--query", "q"]).duration, 0.0)


if __name__ == "__main__":
    for name, query, mode, entries, expected in SCENARIOS:
        got = first_pick(query, mode, entries)
        print(f"{name:62s} {got:8s} {'ok' if got == expected else 'WANT ' + expected}")
