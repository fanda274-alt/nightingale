//! The whole online lookup ([`super::lyrics_results_with`]) for realistic
//! Korean songs, against fake LRCLIB and NetEase catalogues that answer
//! searches roughly the way the real sites do.

use std::time::Duration;

use super::{
    LRCLIB_REQUEST_TIMEOUT, LrclibCandidate, LrclibResults, OtherSource, lyrics_results_with,
    request_timeout,
};
use crate::lyrics_netease::{NeteaseSong, parse_lyrics, parse_search};
use crate::lyrics_search::normalize_key;
use crate::song::Song;

/// One LRCLIB entry: id, track, artist, album, seconds, synced lyrics.
type Entry = (i64, &'static str, &'static str, &'static str, f64, bool);
/// One NetEase song: id, name, artists, seconds, aliases, has lyrics.
type Listed = (
    i64,
    &'static str,
    &'static [&'static str],
    f64,
    &'static [&'static str],
    bool,
);

const KOREAN_LRC: &str = "[00:00.00] 作词 : 김이나\n[00:01.00] 作曲 : 이민수\n\
                          [00:15.00]어쩜 이렇게 하늘은 더 파란 건지\n\
                          [00:20.00]오늘따라 왜 바람은 또 완벽한지\n\
                          [00:25.00]그냥 모르는 척 하나 못 들은 척\n";

fn song(title: &str, artist: &str, album: &str, secs: f64) -> Song {
    serde_json::from_value(serde_json::json!({
        "path": format!("/music/{title}.mp3"),
        "file_hash": "lookup",
        "title": title,
        "artist": artist,
        "album": album,
        "duration_secs": secs,
        "album_art_path": null,
        "is_analyzed": false,
        "language": null,
        "is_video": false,
    }))
    .expect("song")
}

/// Every word of `wanted` is in `field` (LRCLIB's word search).
fn words_in(wanted: &str, field: &str) -> bool {
    let field = normalize_key(field);
    wanted
        .split_whitespace()
        .map(normalize_key)
        .filter(|w| !w.is_empty())
        .all(|w| field.contains(&w))
}

fn lrclib_answer(catalogue: &[Entry], params: &[(&'static str, String)]) -> Vec<LrclibCandidate> {
    let get = |key: &str| params.iter().find(|(k, _)| *k == key).map(|(_, v)| v);
    catalogue
        .iter()
        .filter(|(_, track, artist, album, _, _)| {
            if let Some(q) = get("q") {
                return words_in(q, &format!("{track} {artist} {album}"));
            }
            get("track_name").is_none_or(|t| words_in(t, track))
                && get("artist_name").is_none_or(|a| words_in(a, artist))
        })
        .map(|&(id, track, artist, album, secs, synced)| {
            let plain = KOREAN_LRC
                .lines()
                .map(|l| l.rsplit(']').next().unwrap_or(""))
                .collect::<Vec<_>>()
                .join("\n");
            serde_json::from_value(serde_json::json!({
                "id": id, "trackName": track, "artistName": artist,
                "albumName": album, "duration": secs,
                "plainLyrics": plain,
                "syncedLyrics": synced.then_some(KOREAN_LRC),
            }))
            .expect("entry")
        })
        .collect()
}

/// NetEase lists every song whose name or alias is in the searched text,
/// whoever sings it.
struct FakeNetease {
    catalogue: &'static [Listed],
    searches: usize,
    fetches: usize,
}

impl OtherSource for FakeNetease {
    fn search(&mut self, text: &str) -> Result<Vec<NeteaseSong>, ()> {
        self.searches += 1;
        let key = normalize_key(text);
        let songs: Vec<serde_json::Value> = self
            .catalogue
            .iter()
            .filter(|(_, name, _, _, alias, _)| {
                std::iter::once(name)
                    .chain(alias.iter())
                    .map(|n| normalize_key(n))
                    .any(|n| n.chars().count() >= 2 && key.contains(&n))
            })
            .map(|(id, name, artists, secs, alias, _)| {
                serde_json::json!({
                    "id": id, "name": name,
                    "artists": artists.iter().map(|a| serde_json::json!({"name": a}))
                        .collect::<Vec<_>>(),
                    "album": {"name": "앨범"}, "duration": secs * 1000.0, "alias": alias,
                })
            })
            .collect();
        parse_search(&serde_json::json!({"code": 200, "result": {"songs": songs}}).to_string())
    }

    fn lyrics(&mut self, id: i64) -> Result<Option<String>, ()> {
        self.fetches += 1;
        let has = self
            .catalogue
            .iter()
            .any(|&(listed, _, _, _, _, has)| listed == id && has);
        let lyric = if has { KOREAN_LRC } else { "" };
        parse_lyrics(&serde_json::json!({"code": 200, "lrc": {"lyric": lyric}}).to_string())
    }
}

struct Case {
    title: &'static str,
    artist: &'static str,
    secs: f64,
    lrclib: &'static [Entry],
    netease: &'static [Listed],
    /// The source and id of the result taken without asking.
    pick: Option<(&'static str, i64)>,
    /// Ids listed in the editor in this order (not necessarily next to
    /// each other).
    order: &'static [i64],
}

fn look_up(case: &Case) -> (LrclibResults, usize) {
    let mut other = FakeNetease {
        catalogue: case.netease,
        searches: 0,
        fetches: 0,
    };
    let mut lrclib_searches = 0;
    let results = lyrics_results_with(
        &song(case.title, case.artist, "", case.secs),
        |params| {
            lrclib_searches += 1;
            Ok(lrclib_answer(case.lrclib, params))
        },
        &mut other,
        Duration::ZERO,
    );
    (results, lrclib_searches + other.searches + other.fetches)
}

const CASES: &[Case] = &[
    // Solo, tagged in Korean, filed under the English artist name.
    Case {
        title: "좋은 날",
        artist: "아이유",
        secs: 233.0,
        lrclib: &[
            (1, "좋은 날", "IU", "Real", 233.0, true),
            (2, "좋은 날", "다른 가수", "", 190.0, true),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 1)),
        order: &[1],
    },
    // An untagged file named "아이유 - 좋은 날".
    Case {
        title: "아이유 - 좋은 날",
        artist: "",
        secs: 233.0,
        lrclib: &[
            (1, "좋은 날", "IU", "Real", 233.5, true),
            (2, "좋은 날", "Julius", "", 233.0, true),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 1)),
        order: &[1, 2],
    },
    // A group, LRCLIB's two-language name, a Japanese version beside it.
    Case {
        title: "봄날",
        artist: "방탄소년단",
        secs: 274.0,
        lrclib: &[
            (3, "Spring Day (Japanese Ver.)", "BTS", "", 274.0, true),
            (
                4,
                "봄날 (Spring Day)",
                "BTS",
                "YOU NEVER WALK ALONE",
                274.5,
                true,
            ),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 4)),
        order: &[4],
    },
    // Only another singer's "봄날" at the length: never taken.
    Case {
        title: "봄날",
        artist: "방탄소년단",
        secs: 274.0,
        lrclib: &[(5, "봄날", "벤", "", 274.5, true)],
        netease: &[(51, "봄날", &["벤"], 275.0, &["Spring Day"], true)],
        pick: None,
        order: &[],
    },
    // A featured singer in the title.
    Case {
        title: "에잇 (Prod.&Feat. SUGA of BTS)",
        artist: "아이유",
        secs: 167.0,
        lrclib: &[
            (6, "eight", "Someone", "", 167.0, true),
            (
                7,
                "에잇(Prod.&Feat. SUGA of BTS)",
                "IU",
                "에잇",
                167.5,
                true,
            ),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 7)),
        order: &[7],
    },
    // A drama OST under two names.
    Case {
        title: "모든 날, 모든 순간 (Every day, Every Moment)",
        artist: "폴킴",
        secs: 205.0,
        lrclib: &[(
            8,
            "모든 날, 모든 순간",
            "Paul Kim",
            "키스 먼저 할까요? OST",
            205.0,
            true,
        )],
        netease: &[],
        pick: Some(("LRCLIB", 8)),
        order: &[8],
    },
    // An OST by two singers no one lists in Korean.
    Case {
        title: "Stay With Me",
        artist: "찬열, 펀치",
        secs: 191.0,
        lrclib: &[
            (9, "Stay With Me", "Sam Smith", "", 172.0, true),
            (
                10,
                "Stay With Me",
                "CHANYEOL & Punch",
                "도깨비 OST",
                191.0,
                true,
            ),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 10)),
        order: &[10, 9],
    },
    // A remake: the original singer's entry is not the file.
    Case {
        title: "너의 의미",
        artist: "아이유",
        secs: 228.0,
        lrclib: &[
            (11, "너의 의미", "산울림", "", 229.0, true),
            (12, "너의 의미 (Feat. 김창완)", "IU", "꽃갈피", 228.0, true),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 12)),
        order: &[12],
    },
    // A remake on file and only the original on LRCLIB.
    Case {
        title: "너의 의미",
        artist: "아이유",
        secs: 228.0,
        lrclib: &[(11, "너의 의미", "산울림", "", 228.5, true)],
        netease: &[],
        pick: None,
        order: &[11],
    },
    // English-titled K-pop, another hit of the same name.
    Case {
        title: "Dynamite",
        artist: "방탄소년단",
        secs: 199.0,
        lrclib: &[
            (13, "Dynamite", "Taio Cruz", "", 202.0, true),
            (14, "Dynamite", "BTS", "Dynamite", 199.0, true),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 14)),
        order: &[14],
    },
    Case {
        title: "Hype Boy",
        artist: "뉴진스",
        secs: 179.0,
        lrclib: &[(15, "Hype Boy", "NewJeans", "New Jeans", 179.0, true)],
        netease: &[],
        pick: Some(("LRCLIB", 15)),
        order: &[15],
    },
    // A group whose name has brackets.
    Case {
        title: "퀸카 (Queencard)",
        artist: "(여자)아이들",
        secs: 161.0,
        lrclib: &[(16, "퀸카 (Queencard)", "(G)I-DLE", "I feel", 161.0, true)],
        netease: &[],
        pick: Some(("LRCLIB", 16)),
        order: &[16],
    },
    // Trot, with another singer's cover in Hangul at the same length.
    Case {
        title: "이제 나만 믿어요",
        artist: "임영웅",
        secs: 236.0,
        lrclib: &[
            (17, "이제 나만 믿어요", "이찬원", "", 236.0, true),
            (18, "이제 나만 믿어요", "Lim Young Woong", "", 236.5, true),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 18)),
        order: &[18],
    },
    // Only NetEase knows the Korean name; LRCLIB has the English one.
    Case {
        title: "밤편지",
        artist: "아이유",
        secs: 253.0,
        lrclib: &[(19, "Through the Night", "IU", "Palette", 253.0, true)],
        netease: &[(61, "밤편지", &["IU"], 253.5, &["Through the Night"], false)],
        pick: Some(("LRCLIB", 19)),
        order: &[19],
    },
    // NetEase's Chinese version is never taken; its own entry is.
    Case {
        title: "Ditto",
        artist: "뉴진스",
        secs: 186.0,
        lrclib: &[],
        netease: &[
            (71, "Ditto (中文版)", &["小歌手"], 186.0, &[], true),
            (72, "Ditto", &["NewJeans"], 185.5, &[], true),
        ],
        pick: Some(("NetEase", 72)),
        order: &[72],
    },
    // Two credited artists, listed in English.
    Case {
        title: "봄 사랑 벚꽃 말고",
        artist: "하이포, 아이유",
        secs: 196.0,
        lrclib: &[(20, "봄 사랑 벚꽃 말고", "HIGH4 & IU", "", 196.0, true)],
        netease: &[],
        pick: Some(("LRCLIB", 20)),
        order: &[20],
    },
    // Only a Western hit of the same name and length: never taken for
    // a known group's song.
    Case {
        title: "Dynamite",
        artist: "방탄소년단",
        secs: 199.0,
        lrclib: &[(13, "Dynamite", "Taio Cruz", "", 202.0, true)],
        netease: &[],
        pick: None,
        order: &[13],
    },
    Case {
        title: "아이유 - 좋은 날",
        artist: "",
        secs: 233.0,
        lrclib: &[(2, "좋은 날", "Julius", "", 233.0, true)],
        netease: &[],
        pick: None,
        order: &[2],
    },
    // An untagged music video download.
    Case {
        title: "[MV] 볼빨간사춘기 - 우주를 줄게",
        artist: "",
        secs: 275.0,
        lrclib: &[
            (23, "우주를 줄게", "다른 가수", "", 240.0, true),
            (
                24,
                "우주를 줄게 (Galaxy)",
                "BOL4",
                "Full Album RED PLANET",
                274.0,
                true,
            ),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 24)),
        order: &[24],
    },
    // A known group, its Japanese version beside the Korean one.
    Case {
        title: "Love Dive",
        artist: "아이브",
        secs: 177.0,
        lrclib: &[
            (21, "LOVE DIVE (Japanese ver.)", "IVE", "", 177.0, true),
            (22, "LOVE DIVE", "IVE", "LOVE DIVE", 177.5, true),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 22)),
        order: &[22, 21],
    },
    // Downloaded from an upload named "title - singer": the names are swapped.
    Case {
        title: "배치기",
        artist: "눈물샤워 (feat. 에일리)",
        secs: 236.0,
        lrclib: &[
            (31, "눈물샤워 2", "배치기", "", 236.0, true),
            (32, "눈물샤워 (Feat. 에일리)", "배치기", "", 235.0, true),
        ],
        netease: &[],
        pick: Some(("LRCLIB", 32)),
        order: &[32, 31],
    },
    // Swapped names count only when both are the same: another title, another
    // singer, another length.
    Case {
        title: "배치기",
        artist: "눈물샤워",
        secs: 236.0,
        lrclib: &[
            (33, "눈물샤워 2", "배치기", "", 236.0, true),
            (34, "눈물샤워", "배치기 밴드", "", 236.0, true),
            (35, "눈물샤워", "배치기", "", 480.0, true),
        ],
        netease: &[],
        pick: None,
        order: &[],
    },
];

#[test]
fn realistic_korean_songs_are_looked_up_right() {
    for (n, case) in CASES.iter().enumerate() {
        let (results, requests) = look_up(case);
        let label = format!("case {n}: {} / {}", case.title, case.artist);
        let picked = results
            .auto_pick
            .map(|i| (results.matches[i].source.as_str(), results.matches[i].id));
        assert_eq!(
            picked,
            case.pick.map(|(source, id)| (source, Some(id))),
            "{label}: auto-pick; matches {:?}",
            results
                .matches
                .iter()
                .map(|c| (&c.source, c.id, &c.artist_name))
                .collect::<Vec<_>>()
        );
        if case.pick.is_some() {
            assert_eq!(
                results.auto_pick,
                Some(0),
                "{label}: the pick is listed first"
            );
        }
        let listed: Vec<Option<i64>> = results
            .matches
            .iter()
            .chain(&results.others)
            .map(|c| c.id)
            .collect();
        let at: Vec<usize> = case
            .order
            .iter()
            .map(|id| {
                listed
                    .iter()
                    .position(|l| *l == Some(*id))
                    .unwrap_or_else(|| panic!("{label}: {id} not listed in {listed:?}"))
            })
            .collect();
        assert!(at.is_sorted(), "{label}: editor order {listed:?}");
        for c in results.matches.iter().chain(&results.others) {
            assert!(
                c.lines
                    .iter()
                    .all(|l| !l.contains("作词") && !l.contains("作曲")),
                "{label}: credits left in {:?}",
                c.lines
            );
        }
        assert!(!results.failed, "{label}");
        // LRCLIB's searches, NetEase's three searches and three fetches,
        // and the searches by NetEase's names.
        assert!(requests <= 10 + 3 + 3 + 4, "{label}: {requests} requests");
    }
}

#[test]
fn no_request_runs_past_the_lookup_budget() {
    let now = std::time::Instant::now();
    assert_eq!(
        request_timeout(now + Duration::from_secs(60)),
        LRCLIB_REQUEST_TIMEOUT
    );
    // Three seconds left: the request may take three seconds, not eight.
    let left = request_timeout(now + Duration::from_secs(3));
    assert!(left <= Duration::from_secs(3) && left > Duration::from_secs(2));
    assert_eq!(request_timeout(now), Duration::ZERO);
}
