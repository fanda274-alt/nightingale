//! A second place to look lyrics up: NetEase Cloud Music, whose catalogue
//! has Korean songs under their Korean names ("좋은 날" by IU) with
//! line-timed lyrics, where LRCLIB often only knows the English name
//! ("Good Day"). Its results also carry the song's other names, which are
//! then searched on LRCLIB too.
//!
//! Every failure (no connection, a refused or changed answer) only means no
//! results from here; the lookup goes on with what LRCLIB found.

use std::time::Duration;

use serde::Deserialize;
use tracing::warn;

use crate::lrc;
use crate::lyrics::null_as_default;

/// The plain search. `/api/search/get/web` now answers with an encrypted
/// string in place of the song list (seen December 2026), so it found nothing.
const SEARCH_URL: &str = "https://music.163.com/api/search/get";
const LYRIC_URL: &str = "https://music.163.com/api/song/lyric";
/// NetEase answers its web API only to a browser-like request.
const USER_AGENT: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 \
                          (KHTML, like Gecko) Chrome/120.0 Safari/537.36";
const REFERER: &str = "https://music.163.com/";
/// Results asked for per search.
const SEARCH_LIMIT: usize = 10;
/// The most of an answer read: ten search results or one song's lyrics are
/// tens of kilobytes, where ureq alone would take up to 10 MiB.
const MAX_ANSWER_BYTES: u64 = 1024 * 1024;

/// The source name shown in the lyrics editor.
pub(crate) const SOURCE_NAME: &str = "NetEase";

#[derive(Debug, Clone, Default, Deserialize)]
pub(crate) struct NeteaseName {
    #[serde(default, deserialize_with = "null_as_default")]
    pub name: String,
}

/// One song of a search answer. The web search sends `artists`, `album`,
/// `duration` and `alias`; the newer search sends `ar`, `al`, `dt` and
/// `alia`, so both are read.
#[derive(Debug, Clone, Default, Deserialize)]
pub(crate) struct NeteaseSong {
    #[serde(default, deserialize_with = "null_as_default")]
    pub id: i64,
    #[serde(default, deserialize_with = "null_as_default")]
    pub name: String,
    #[serde(default, alias = "ar", deserialize_with = "null_as_default")]
    pub artists: Vec<NeteaseName>,
    #[serde(default, alias = "al", deserialize_with = "null_as_default")]
    pub album: NeteaseName,
    /// Milliseconds.
    #[serde(default, alias = "dt", deserialize_with = "null_as_default")]
    pub duration: f64,
    /// Other names of the song, such as its English name.
    #[serde(default, alias = "alia", deserialize_with = "null_as_default")]
    pub alias: Vec<String>,
    #[serde(
        default,
        rename = "transNames",
        alias = "tns",
        deserialize_with = "null_as_default"
    )]
    pub trans_names: Vec<String>,
}

impl NeteaseSong {
    pub(crate) fn artist(&self) -> String {
        self.artists
            .iter()
            .map(|a| a.name.trim())
            .filter(|n| !n.is_empty())
            .collect::<Vec<_>>()
            .join(", ")
    }

    pub(crate) fn duration_secs(&self) -> f64 {
        self.duration / 1000.0
    }

    /// The song's other names (English or translated), without empties.
    pub(crate) fn other_names(&self) -> Vec<String> {
        self.alias
            .iter()
            .chain(&self.trans_names)
            .map(|n| n.trim().to_string())
            .filter(|n| !n.is_empty())
            .collect()
    }
}

#[derive(Debug, Default, Deserialize)]
struct SearchResult {
    /// Read one by one: some songs carry `alias` twice, which as a
    /// [`NeteaseSong`] is an error that lost every song of the answer.
    #[serde(default, deserialize_with = "null_as_default")]
    songs: Vec<serde_json::Value>,
}

#[derive(Debug, Deserialize)]
struct SearchAnswer {
    #[serde(default, deserialize_with = "null_as_default")]
    code: i64,
    #[serde(default, deserialize_with = "null_as_default")]
    result: SearchResult,
}

#[derive(Debug, Default, Deserialize)]
struct LyricText {
    #[serde(default, deserialize_with = "null_as_default")]
    lyric: String,
}

#[derive(Debug, Deserialize)]
struct LyricAnswer {
    #[serde(default, deserialize_with = "null_as_default")]
    code: i64,
    #[serde(default, deserialize_with = "null_as_default")]
    lrc: LyricText,
}

/// The songs of a search answer; `Err` when it is not a search answer or
/// NetEase refused the search.
pub(crate) fn parse_search(body: &str) -> Result<Vec<NeteaseSong>, ()> {
    let answer: SearchAnswer = serde_json::from_str(body).map_err(|e| {
        if encrypted_result(body) {
            warn!("[netease] Search answered with an encrypted result; the search API changed");
        } else {
            warn!("[netease] Unreadable search answer: {e}");
        }
    })?;
    if answer.code != 200 {
        warn!("[netease] Search refused (code {})", answer.code);
        return Err(());
    }
    Ok(answer
        .result
        .songs
        .into_iter()
        .filter_map(|song| serde_json::from_value::<NeteaseSong>(song).ok())
        .filter(|s| s.id > 0 && !s.name.trim().is_empty())
        .collect())
}

/// Whether `body` is an answer whose `result` is a string (NetEase's
/// encrypted form) rather than the song list.
fn encrypted_result(body: &str) -> bool {
    serde_json::from_str::<serde_json::Value>(body)
        .is_ok_and(|v| v.get("result").is_some_and(serde_json::Value::is_string))
}

/// The cleaned LRC of a lyric answer, `None` when the song has none.
pub(crate) fn parse_lyrics(body: &str) -> Result<Option<String>, ()> {
    let answer: LyricAnswer = serde_json::from_str(body).map_err(|e| {
        warn!("[netease] Unreadable lyrics answer: {e}");
    })?;
    if answer.code != 200 {
        warn!("[netease] Lyrics refused (code {})", answer.code);
        return Err(());
    }
    Ok(clean_lrc(&answer.lrc.lyric))
}

/// Words that start a credit line ("作词 : 김이나", "작곡: …") rather than a
/// sung line, anywhere in the part before the colon.
const CREDIT_WORDS: &[&str] = &[
    "作词",
    "作詞",
    "作曲",
    "编曲",
    "編曲",
    "制作",
    "製作",
    "监制",
    "混音",
    "录音",
    "和声",
    "和音",
    "吉他",
    "贝斯",
    "钢琴",
    "键盘",
    "弦乐",
    "母带",
    "出品",
    "发行",
    "企划",
    "统筹",
    "配唱",
    "작사",
    "작곡",
    "편곡",
    "프로듀서",
    "프로듀싱",
    "디렉팅",
    "믹싱",
    "마스터링",
    "레코딩",
    "랩메이킹",
    "lyricist",
    "composer",
    "composed by",
    "arranger",
    "arranged by",
    "producer",
    "produced by",
    "written by",
    "mixed by",
    "mixing",
    "mastered by",
    "mastering",
    "recorded by",
    "recording",
    "engineer",
    "directed by",
    "rap making",
    "guitar",
    "bass",
    "piano",
    "keyboard",
    "drum",
    "strings",
];
/// Short credit words that count only as the whole part before the colon.
const CREDIT_KEYS: &[&str] = &["词", "曲", "鼓", "op", "sp", "lyrics", "music", "vocal"];

/// NetEase's copyright notice ("未经著作权人许可，不得翻唱、翻录或使用"), which
/// it puts among the first timed lines like a credit.
fn is_notice(content: &str) -> bool {
    (content.contains("未经") && content.contains("许可"))
        || (content.contains("不得") && content.contains("翻唱"))
}

pub(crate) fn is_credit(content: &str) -> bool {
    if is_notice(content) {
        return true;
    }
    let Some(cut) = content.find([':', '：']) else {
        return false;
    };
    let key = content[..cut].trim().to_lowercase();
    !key.is_empty()
        && key.chars().count() <= 12
        && (CREDIT_KEYS.contains(&key.as_str())
            || CREDIT_WORDS.iter().any(|word| key.contains(word)))
}

/// `text` without its credit lines ("[00:00.00] 作词 : 김이나", "작곡: …"),
/// which lyrics sites copied from NetEase carry too; every other line,
/// metadata tags such as `[offset:…]` included, is kept as it is.
pub(crate) fn without_credits(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for line in text.lines() {
        let (_, content, _) = lrc::split_line(line);
        if !is_credit(&content) {
            out.push_str(line);
            out.push('\n');
        }
    }
    out
}

/// NetEase's LRC with its credit lines, untimed lines and an instrumental
/// note taken out; `None` when no timed sung line is left.
pub(crate) fn clean_lrc(text: &str) -> Option<String> {
    let mut out = String::new();
    let mut sung = 0;
    for line in text.lines() {
        let line = line.trim().trim_start_matches('\u{feff}');
        if !line.starts_with('[') {
            continue;
        }
        let (timestamps, content, _) = lrc::split_line(line);
        if timestamps.is_empty() || is_credit(&content) {
            continue;
        }
        let words = content.trim();
        if words.contains("纯音乐") {
            return None;
        }
        if !words.is_empty() {
            sung += 1;
        }
        out.push_str(line);
        out.push('\n');
    }
    (sung > 0).then_some(out)
}

/// `timeout` bounds the whole request, the answer's reading included.
fn get(agent: &ureq::Agent, url: &str, timeout: Duration) -> Result<String, ()> {
    let response = agent
        .get(url)
        .header("User-Agent", USER_AGENT)
        .header("Referer", REFERER)
        .config()
        .timeout_global(Some(timeout))
        .build()
        .call()
        .map_err(|e| warn!("[netease] Request failed: {e}"))?;
    read_answer(&mut response.into_body())
}

fn read_answer(body: &mut ureq::Body) -> Result<String, ()> {
    body.with_config()
        .limit(MAX_ANSWER_BYTES)
        .read_to_string()
        .map_err(|e| warn!("[netease] Answer cut off or too long: {e}"))
}

pub(crate) fn search(
    agent: &ureq::Agent,
    text: &str,
    timeout: Duration,
) -> Result<Vec<NeteaseSong>, ()> {
    let url = format!(
        "{SEARCH_URL}?s={}&type=1&offset=0&limit={SEARCH_LIMIT}",
        urlencoding::encode(text)
    );
    parse_search(&get(agent, &url, timeout)?)
}

pub(crate) fn lyrics(
    agent: &ureq::Agent,
    id: i64,
    timeout: Duration,
) -> Result<Option<String>, ()> {
    let url = format!("{LYRIC_URL}?id={id}&lv=1&kv=1&tv=-1");
    parse_lyrics(&get(agent, &url, timeout)?)
}

#[cfg(test)]
mod tests {
    use super::{
        MAX_ANSWER_BYTES, SEARCH_URL, clean_lrc, encrypted_result, parse_lyrics, parse_search,
        read_answer,
    };

    /// A web search answer as NetEase sends it, with `null`s where a field
    /// is missing.
    const SEARCH: &str = r#"{"result": {"songs": [
        {"id": 5300112, "name": "좋은 날", "artists": [{"id": 1, "name": "IU", "alias": []}],
         "album": {"id": 9, "name": "Real"}, "duration": 233960,
         "alias": ["Good Day"], "transNames": null, "status": 0},
        {"id": 7, "name": "좋은 날 (Inst.)", "artists": [{"name": "IU"}],
         "album": null, "duration": 233000, "alias": null}
    ], "songCount": 2}, "code": 200}"#;

    #[test]
    fn an_answer_longer_than_the_limit_is_not_read() {
        // ureq refuses an answer that reaches the limit.
        let len = usize::try_from(MAX_ANSWER_BYTES).expect("limit fits usize") - 1;
        let mut fits = ureq::Body::builder().data(vec![b' '; len]);
        assert_eq!(read_answer(&mut fits).map(|s| s.len()), Ok(len));
        let mut too_long = ureq::Body::builder().data(vec![b' '; len + 1]);
        assert!(read_answer(&mut too_long).is_err());
    }

    #[test]
    fn search_answer_is_read_with_its_other_names() {
        let songs = parse_search(SEARCH).expect("answer");
        assert_eq!(songs.len(), 2);
        assert_eq!(songs[0].name, "좋은 날");
        assert_eq!(songs[0].artist(), "IU");
        assert_eq!(songs[0].album.name, "Real");
        assert!((songs[0].duration_secs() - 233.96).abs() < 1e-9);
        assert_eq!(songs[0].other_names(), vec!["Good Day"]);
        assert!(songs[1].other_names().is_empty());
    }

    #[test]
    fn newer_field_names_are_read_too() {
        let songs = parse_search(
            r#"{"code": 200, "result": {"songs": [{"id": 3, "name": "밤편지",
                "ar": [{"name": "IU"}], "al": {"name": "Palette"}, "dt": 253000,
                "alia": [], "tns": ["Through the Night"]}]}}"#,
        )
        .expect("answer");
        assert_eq!(songs[0].artist(), "IU");
        assert_eq!(songs[0].album.name, "Palette");
        assert_eq!(songs[0].other_names(), vec!["Through the Night"]);
    }

    #[test]
    fn a_song_with_a_field_twice_does_not_lose_the_other_songs() {
        // As NetEase sent it on 2026-12-25: `alias` before and after `rUrl`.
        let songs = parse_search(
            r#"{"result": {"songs": [
                {"id": 1, "name": "소주 한 잔", "artists": [{"name": "임창정"}],
                 "album": {"name": "Bye"}, "duration": 291000, "alias": []},
                {"id": 2, "name": "소주 한 잔", "artists": [{"name": "가수"}],
                 "duration": 285000, "alias": ["Soju"], "rUrl": null, "alias": ["Soju"]},
                {"id": 3, "name": "소주 한 잔", "alias": ["a"], "alia": ["b"]},
                {"id": 4, "name": "소주 한 잔 (Live)", "duration": 311000}
            ]}, "code": 200}"#,
        )
        .expect("answer");
        let ids: Vec<i64> = songs.iter().map(|song| song.id).collect();
        assert_eq!(
            ids,
            [1, 2, 4],
            "only the song that cannot be read is left out"
        );
        assert_eq!(songs[1].other_names(), vec!["Soju"]);
    }

    #[test]
    fn empty_or_refused_searches() {
        assert!(
            parse_search(r#"{"result": {"songCount": 0}, "code": 200}"#)
                .expect("empty")
                .is_empty()
        );
        assert!(parse_search(r#"{"code": 200}"#).expect("empty").is_empty());
        assert!(parse_search(r#"{"code": -460, "message": "Cheating"}"#).is_err());
        assert!(parse_search("<html>").is_err());
    }

    #[test]
    fn an_encrypted_search_answer_is_no_result() {
        // What `/api/search/get/web` sends now: the result as a hex string.
        let body = r#"{"result":"35b1748964af8a7c1d883e3a6f3c773bc1ab67b1"}"#;
        assert!(encrypted_result(body));
        assert!(parse_search(body).is_err());
        assert!(!encrypted_result(SEARCH));
    }

    #[test]
    fn the_search_is_sent_to_the_plain_api() {
        assert!(!SEARCH_URL.ends_with("/web"));
    }

    #[test]
    fn credit_lines_are_taken_out_of_the_lyrics() {
        let body = r#"{"lrc": {"version": 3, "lyric":
            "[00:00.000] 作词 : 김이나\n[00:01.000] 作曲 : 이민수\n[00:02.00]编曲：이민수\n{\"t\":0,\"c\":[{\"tx\":\"x\"}]}\n[00:10.120]어쩜 이렇게 하늘은\n[00:14.5]더 파란 건지\n[00:19.00]\n"},
            "code": 200}"#;
        let lrc = parse_lyrics(body).expect("answer").expect("lyrics");
        assert_eq!(
            lrc,
            "[00:10.120]어쩜 이렇게 하늘은\n[00:14.5]더 파란 건지\n[00:19.00]\n"
        );
        let parsed = crate::lrc::parse_lrc(&lrc).expect("parses");
        assert_eq!(parsed.segments.len(), 2);
    }

    #[test]
    fn songs_without_lyrics_give_none() {
        assert_eq!(
            parse_lyrics(r#"{"nolyric": true, "code": 200}"#).expect("answer"),
            None
        );
        assert_eq!(
            parse_lyrics(r#"{"uncollected": true, "code": 200}"#).expect("answer"),
            None
        );
        assert_eq!(clean_lrc("[00:00.00] 纯音乐，请欣赏\n"), None);
        assert_eq!(clean_lrc("어쩜 이렇게\n"), None);
    }

    #[test]
    fn a_byte_order_mark_does_not_hide_the_first_line() {
        assert_eq!(
            clean_lrc("\u{feff}[00:10.00]어쩜 이렇게\r\n").as_deref(),
            Some("[00:10.00]어쩜 이렇게\n")
        );
    }

    #[test]
    fn booklet_credits_and_the_copyright_notice_are_taken_out() {
        let lrc = clean_lrc(
            "[00:00.00] 作词 : 김이나\n[00:01.00] Mixed by : 고현정 @ 821 Sound\n\
             [00:02.00] Guitar : 홍준호\n[00:03.00] 和音 : 김연서\n[00:04.00] 混音师：赵靖\n\
             [00:05.00] 未经著作权人许可，不得翻唱、翻录或使用\n[00:10.00]어쩜 이렇게 하늘은\n",
        )
        .expect("lyrics");
        assert_eq!(lrc, "[00:10.00]어쩜 이렇게 하늘은\n");
    }

    #[test]
    fn a_sung_line_with_a_colon_is_kept() {
        let lrc =
            clean_lrc("[00:10.00]Baby: 내 맘을 알아줘\n[00:12.00]Stop: 멈춰\n").expect("kept");
        assert!(lrc.contains("Baby") && lrc.contains("Stop"));
    }
}
