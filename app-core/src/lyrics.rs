use std::collections::HashSet;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use tracing::{info, warn};
use ts_rs::TS;
use unicode_normalization::UnicodeNormalization;

use crate::analyzer::{
    enqueue_one, is_usdx_song, mark_stems_only, prepare_no_stems, try_when_not_analyzing,
    update_song_analyzed, when_not_analyzing,
};
use crate::cache::CacheDir;
use crate::library_db;
use crate::lrc::{self, ParsedLrc};
use crate::lyrics_netease::{self, NeteaseSong};
use crate::lyrics_search::{self, Found, GOOD_ENOUGH, SongQuery};
use crate::song::{Song, SongOrigin, TranscriptSource, read_transcript_meta};
use crate::usdx::decode_text;

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[ts(export)]
pub struct LrclibCandidate {
    /// LRCLIB's own id, used to drop a result that several searches return.
    #[serde(default, skip_serializing)]
    #[ts(skip)]
    id: Option<i64>,
    #[serde(default, deserialize_with = "null_as_default", alias = "trackName")]
    pub track_name: String,
    #[serde(default, deserialize_with = "null_as_default", alias = "artistName")]
    pub artist_name: String,
    #[serde(default, deserialize_with = "null_as_default", alias = "albumName")]
    pub album_name: String,
    #[serde(default, deserialize_with = "null_as_default", alias = "duration")]
    pub duration_secs: f64,
    #[serde(skip_deserializing, default)]
    pub lines: Vec<String>,
    /// Raw LRC (line-level synced lyrics) from LRCLIB, when available. Exposed
    /// to the frontend so the editor can offer timed lyrics without alignment.
    /// `alias` (not `rename`) so it deserializes from LRCLIB's `syncedLyrics`
    /// but still serializes as `synced_lyrics` for the frontend type.
    #[serde(default, alias = "syncedLyrics")]
    pub synced_lyrics: Option<String>,
    #[serde(
        default,
        rename = "plainLyrics",
        deserialize_with = "null_as_default",
        skip_serializing
    )]
    #[ts(skip)]
    plain_lyrics: String,
    /// The site the lyrics came from ("LRCLIB", "NetEase"), shown in the
    /// lyrics editor.
    #[serde(skip_deserializing, default = "lrclib_source")]
    pub source: String,
}

fn lrclib_source() -> String {
    "LRCLIB".to_string()
}

/// LRCLIB sends `null` for the lyrics of an instrumental entry (and may for
/// other missing fields); read it as the field's default, or one such entry
/// would make the whole search answer unreadable.
pub(crate) fn null_as_default<'de, D, T>(deserializer: D) -> Result<T, D::Error>
where
    D: serde::Deserializer<'de>,
    T: Deserialize<'de> + Default,
{
    Ok(Option::<T>::deserialize(deserializer)?.unwrap_or_default())
}

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[ts(export)]
pub struct LyricsFile {
    pub lines: Vec<String>,
    /// Per-line time windows from line-timed LRC, parallel to `lines`. When
    /// present, alignment only places each line's words inside its window.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    #[ts(optional)]
    pub windows: Option<Vec<LineWindow>>,
}

/// Start and end of a lyric line, in seconds on the original-tempo timeline.
#[derive(Debug, Clone, Copy, Serialize, Deserialize, TS)]
#[ts(export)]
pub struct LineWindow {
    pub start: f64,
    pub end: f64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum SidecarLrcKind {
    Lrc,
    Elrc,
}

impl SidecarLrcKind {
    fn rank(self) -> u8 {
        match self {
            Self::Lrc => 0,
            Self::Elrc => 1,
        }
    }

    fn extension(self) -> &'static str {
        match self {
            Self::Lrc => "lrc",
            Self::Elrc => "elrc",
        }
    }
}

/// An `.lrc` / `.elrc` file found next to a local song's audio. `file_name` is
/// the bare basename so the UI can say which file was picked without ever
/// receiving a directory.
#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[ts(export)]
pub struct SidecarLrc {
    pub text: String,
    pub file_name: String,
    pub kind: SidecarLrcKind,
}

const SIDECAR_LRC_MAX_BYTES: u64 = 1024 * 1024;

/// Results that are this song, best first, followed by the other results
/// with lyrics (closest in length first) so the editor can still offer them.
struct LrclibResults {
    matches: Vec<LrclibCandidate>,
    /// Index into `matches` of the best result sure enough to take without
    /// asking (see `lyrics_search::auto_pick_ok`).
    auto_pick: Option<usize>,
    others: Vec<LrclibCandidate>,
    /// A search could not be sent or answered (no connection, timeout), so
    /// the lookup stopped early: empty results then do not mean LRCLIB has
    /// no lyrics for the song.
    failed: bool,
}

/// Each LRCLIB request may take this long before it is given up.
const LRCLIB_REQUEST_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(8);
/// The LRCLIB searches for one song stop after this long, so a slow or broken
/// connection never holds up analysis; the song then falls back to transcription.
const LRCLIB_LOOKUP_BUDGET: std::time::Duration = std::time::Duration::from_secs(20);
/// The whole lookup, the other lyrics site and the searches for the names it
/// gave included, stops after this long.
const LYRICS_LOOKUP_BUDGET: std::time::Duration = std::time::Duration::from_secs(32);
/// Results of the other site whose lyrics are fetched, best first.
const OTHER_SOURCE_LYRICS_FETCHES: usize = 3;
/// Searches of the other site per song.
const OTHER_SOURCE_SEARCHES: usize = 3;
/// LRCLIB searches for the other names the other site gave.
const ALIAS_SEARCHES: usize = 4;

/// Pause before the one repeat of a search that failed on a passing network
/// error.
const LRCLIB_RETRY_PAUSE: std::time::Duration = std::time::Duration::from_secs(1);

/// Whether a failed LRCLIB request may succeed if sent again: the connection
/// dropped or timed out (a weak Wi-Fi), or LRCLIB was briefly overloaded. A
/// refused request (429, 4xx) or an answer that is not LRCLIB's is not
/// repeated.
fn worth_retrying(error: &ureq::Error) -> bool {
    match error {
        ureq::Error::StatusCode(code) => (500..=599).contains(code),
        ureq::Error::Json(e) => e.is_io() || e.is_eof(),
        ureq::Error::Io(_)
        | ureq::Error::Timeout(_)
        | ureq::Error::ConnectionFailed
        | ureq::Error::BodyStalled => true,
        _ => false,
    }
}

fn lrclib_search(
    agent: &ureq::Agent,
    params: &[(&'static str, String)],
) -> Option<Vec<LrclibCandidate>> {
    lrclib_search_once(agent, params, None).ok()
}

/// How long one request of a lookup ending at `deadline` may take: the
/// request timeout, or less when less of the lookup's budget is left, so the
/// last request does not run past the budget.
fn request_timeout(deadline: std::time::Instant) -> std::time::Duration {
    LRCLIB_REQUEST_TIMEOUT.min(deadline.saturating_duration_since(std::time::Instant::now()))
}

/// `Err` when the request itself failed (no connection, timeout, bad reply),
/// so the caller can stop instead of sending the remaining searches; `true`
/// when sending it again may help ([`worth_retrying`]). `timeout`, when
/// given, replaces the agent's own for this request.
fn lrclib_search_once(
    agent: &ureq::Agent,
    params: &[(&'static str, String)],
    timeout: Option<std::time::Duration>,
) -> Result<Vec<LrclibCandidate>, bool> {
    let query: Vec<String> = params
        .iter()
        .map(|(key, value)| format!("{key}={}", urlencoding::encode(value)))
        .collect();
    let url = format!("https://lrclib.net/api/search?{}", query.join("&"));
    let mut request = agent.get(&url).header("User-Agent", "Nightingale/1.0");
    if let Some(timeout) = timeout {
        request = request.config().timeout_global(Some(timeout)).build();
    }
    let resp = match request.call() {
        Ok(r) => r,
        Err(e) => {
            warn!("[lrclib] Search request failed: {e}");
            return Err(worth_retrying(&e));
        }
    };
    match resp.into_body().read_json() {
        Ok(r) => Ok(r),
        Err(e) => {
            warn!("[lrclib] Failed to parse search results: {e}");
            Err(worth_retrying(&e))
        }
    }
}

/// Fill `lines` (from the plain lyrics, or else from the synced ones) and drop
/// empty synced payloads; `None` when the result has no lyrics at all.
fn with_lines(mut r: LrclibCandidate) -> Option<LrclibCandidate> {
    // Credit lines would be shown, timed and sung as the song's first lines.
    if let Some(synced) = r.synced_lyrics.as_mut() {
        *synced = lyrics_netease::without_credits(synced);
    }
    if r.synced_lyrics
        .as_deref()
        .is_some_and(|s| s.trim().is_empty())
    {
        r.synced_lyrics = None;
    }
    r.lines = r
        .plain_lyrics
        .lines()
        .map(|l| l.trim().to_string())
        .filter(|l| !l.is_empty() && !lyrics_netease::is_credit(l))
        .collect();
    // When the synced lyrics carried a translation or romanization under
    // each line, the plain lyrics carry it too, with no timestamp left to
    // tell it apart: the synced lines are taken instead.
    if let Some(parsed) = r
        .synced_lyrics
        .as_deref()
        .and_then(|s| lrc::parse_lrc(s).ok())
        .filter(|parsed| r.lines.is_empty() || parsed.companions_dropped > 0)
    {
        r.lines = parsed
            .segments
            .into_iter()
            .map(|segment| segment.text.trim().to_string())
            .filter(|l| !l.is_empty())
            .collect();
    }
    // A romanization written under each Korean line is not sung on its own.
    let romanized = lyrics_search::romanization_lines(&r.lines);
    let mut marks = romanized.into_iter();
    r.lines.retain(|_| !marks.next().unwrap_or(false));
    (!r.lines.is_empty()).then_some(r)
}

/// A second lyrics site, asked when LRCLIB has no sure match
/// ([`crate::lyrics_netease`]).
trait OtherSource {
    fn search(&mut self, text: &str) -> Result<Vec<NeteaseSong>, ()>;
    fn lyrics(&mut self, id: i64) -> Result<Option<String>, ()>;
}

struct Netease {
    agent: ureq::Agent,
    /// When the whole lookup's budget runs out.
    deadline: std::time::Instant,
}

impl OtherSource for Netease {
    fn search(&mut self, text: &str) -> Result<Vec<NeteaseSong>, ()> {
        lyrics_netease::search(&self.agent, text, request_timeout(self.deadline))
    }

    fn lyrics(&mut self, id: i64) -> Result<Option<String>, ()> {
        lyrics_netease::lyrics(&self.agent, id, request_timeout(self.deadline))
    }
}

fn lrclib_results(song: &Song) -> LrclibResults {
    let config = ureq::Agent::config_builder()
        .timeout_global(Some(LRCLIB_REQUEST_TIMEOUT))
        .build();
    let agent = ureq::Agent::new_with_config(config);
    let deadline = std::time::Instant::now() + LYRICS_LOOKUP_BUDGET;
    let mut netease = Netease {
        agent: agent.clone(),
        deadline,
    };
    lyrics_results_with(
        song,
        |params| lrclib_search_once(&agent, params, Some(request_timeout(deadline))),
        &mut netease,
        LRCLIB_RETRY_PAUSE,
    )
}

/// No second site: LRCLIB alone, as the older tests expect.
#[cfg(test)]
struct NoOtherSource;

#[cfg(test)]
impl OtherSource for NoOtherSource {
    fn search(&mut self, _text: &str) -> Result<Vec<NeteaseSong>, ()> {
        Err(())
    }

    fn lyrics(&mut self, _id: i64) -> Result<Option<String>, ()> {
        Err(())
    }
}

#[cfg(test)]
fn lrclib_results_with(
    song: &Song,
    search: impl FnMut(&[(&'static str, String)]) -> Result<Vec<LrclibCandidate>, bool>,
    retry_pause: std::time::Duration,
) -> LrclibResults {
    lyrics_results_with(song, search, &mut NoOtherSource, retry_pause)
}

fn found_of(candidate: &LrclibCandidate) -> Found<'_> {
    Found {
        track: &candidate.track_name,
        artist: &candidate.artist_name,
        album: &candidate.album_name,
        duration_secs: candidate.duration_secs,
        has_synced: candidate.synced_lyrics.is_some(),
    }
}

/// The results gathered so far over every search, scored against the song.
struct Gathered {
    seen: HashSet<String>,
    scored: Vec<(i64, bool, LrclibCandidate)>,
    others: Vec<LrclibCandidate>,
    /// While LRCLIB is searched by the other site's names: the song as
    /// tagged and its artists' names. A result not by one of them is matched
    /// against the song as tagged only, since another singer's song of the
    /// same English or translated name ("Good Day") is not this song.
    by_other_names: Option<(SongQuery, Vec<String>)>,
}

impl Gathered {
    fn add(&mut self, query: &SongQuery, candidate: LrclibCandidate) {
        let query = match &self.by_other_names {
            Some((tagged, artists))
                if !lyrics_search::artist_named(artists, &candidate.artist_name) =>
            {
                tagged
            }
            _ => query,
        };
        let key = candidate.id.map_or_else(
            || {
                format!(
                    "{}|{}|{}|{}",
                    candidate.source,
                    candidate.track_name,
                    candidate.artist_name,
                    candidate.duration_secs
                )
            },
            |id| format!("{}|{id}", candidate.source),
        );
        if !self.seen.insert(key) {
            return;
        }
        let found = found_of(&candidate);
        match lyrics_search::score(query, &found) {
            Some(score) => {
                let sure = lyrics_search::auto_pick_ok(query, &found);
                self.scored.push((score, sure, candidate));
            }
            None => self.others.push(candidate),
        }
    }

    /// With no match for the song as tagged, takes the results that name
    /// both its title and its artist the other way round: an upload called
    /// "title - singer" is downloaded with the two swapped.
    fn try_swapped(&mut self, song: &Song) {
        if !self.scored.is_empty() {
            return;
        }
        let swapped = SongQuery::new(&song.artist, &song.title, &song.album, song.duration_secs);
        for candidate in std::mem::take(&mut self.others) {
            let found = found_of(&candidate);
            let score = lyrics_search::score(&swapped, &found).filter(|_| {
                lyrics_search::auto_pick_ok(&swapped, &found)
                    && lyrics_search::artist_named(&swapped.artists, found.artist)
            });
            match score {
                Some(score) => self.scored.push((score, true, candidate)),
                None => self.others.push(candidate),
            }
        }
    }

    /// A sure match close enough that no more searching is needed.
    fn settled(&self) -> bool {
        self.scored
            .iter()
            .any(|(score, sure, _)| *sure && *score <= GOOD_ENOUGH)
    }
}

/// The one repeat of a failed LRCLIB search allowed per lookup, and the
/// pause before it.
struct Retry {
    used: bool,
    pause: std::time::Duration,
}

/// Sends LRCLIB `plan`'s searches until one gives a settled match. `true`
/// when a search failed (no connection, timeout) and the rest were dropped.
fn run_lrclib_plan(
    plan: Vec<Vec<(&'static str, String)>>,
    query: &SongQuery,
    search: &mut impl FnMut(&[(&'static str, String)]) -> Result<Vec<LrclibCandidate>, bool>,
    gathered: &mut Gathered,
    started: std::time::Instant,
    budget: std::time::Duration,
    retry: &mut Retry,
) -> bool {
    for params in plan {
        if started.elapsed() >= budget {
            warn!("[lrclib] Lookup took too long; giving up on the remaining searches");
            return true;
        }
        let found = match search(&params) {
            Ok(found) => found,
            Err(true)
                if !retry.used
                    && started.elapsed() + retry.pause + LRCLIB_REQUEST_TIMEOUT <= budget =>
            {
                retry.used = true;
                std::thread::sleep(retry.pause);
                info!("[lrclib] Sending the search again");
                match search(&params) {
                    Ok(found) => found,
                    Err(_) => return true,
                }
            }
            Err(_) => return true,
        };
        info!(
            "[lrclib] Search {params:?} returned {} results",
            found.len()
        );
        for candidate in found.into_iter().filter_map(with_lines) {
            gathered.add(query, candidate);
        }
        if gathered.settled() {
            break;
        }
    }
    false
}

/// What the other site gave for the song: whether it answered at all, and
/// the other names (English title, artist as listed there) of the songs it
/// surely has, to search LRCLIB by.
struct OtherSourceFindings {
    answered: bool,
    titles: Vec<String>,
    artists: Vec<String>,
}

/// Asks the other site ([`OtherSource`]) for the song and adds the lyrics of
/// its best matches to `gathered`.
fn ask_other_source(
    query: &SongQuery,
    other: &mut dyn OtherSource,
    gathered: &mut Gathered,
    started: std::time::Instant,
) -> OtherSourceFindings {
    let mut findings = OtherSourceFindings {
        answered: false,
        titles: Vec::new(),
        artists: Vec::new(),
    };
    let Some(title) = query.titles.first() else {
        return findings;
    };
    // The artist as tagged and in its other known names, then the title
    // alone: the site may list the artist under a name the file does not use.
    let mut texts: Vec<String> = query
        .artists
        .iter()
        .take(OTHER_SOURCE_SEARCHES - 1)
        .map(|artist| format!("{artist} {title}"))
        .collect();
    texts.push(title.clone());

    let mut songs: Vec<(i64, bool, NeteaseSong)> = Vec::new();
    let mut seen_ids = HashSet::new();
    for text in texts.into_iter().take(OTHER_SOURCE_SEARCHES) {
        if started.elapsed() >= LYRICS_LOOKUP_BUDGET {
            break;
        }
        let Ok(found) = other.search(&text) else {
            // A site that refuses one search refuses the rest too.
            break;
        };
        findings.answered = true;
        info!(
            "[{}] Search \"{text}\" returned {} results",
            lyrics_netease::SOURCE_NAME,
            found.len()
        );
        for song in found {
            if !seen_ids.insert(song.id) {
                continue;
            }
            let artist = song.artist();
            let item = Found {
                track: &song.name,
                artist: &artist,
                album: &song.album.name,
                duration_secs: song.duration_secs(),
                has_synced: true,
            };
            if let Some(score) = lyrics_search::score(query, &item) {
                let sure = lyrics_search::auto_pick_ok(query, &item);
                songs.push((score, sure, song));
            }
        }
        if songs
            .iter()
            .any(|(score, sure, _)| *sure && *score <= GOOD_ENOUGH)
        {
            break;
        }
    }

    songs.sort_by_key(|(score, _, _)| *score);
    for (_, sure, song) in &songs {
        if *sure {
            findings.titles.extend(song.other_names());
            findings.artists.push(song.artist());
        }
    }
    for (_, _, song) in songs.into_iter().take(OTHER_SOURCE_LYRICS_FETCHES) {
        if started.elapsed() >= LYRICS_LOOKUP_BUDGET {
            break;
        }
        let Ok(lrc) = other.lyrics(song.id) else {
            break;
        };
        let Some(lrc) = lrc else {
            continue;
        };
        let candidate = LrclibCandidate {
            id: Some(song.id),
            track_name: song.name.clone(),
            artist_name: song.artist(),
            album_name: song.album.name.clone(),
            duration_secs: song.duration_secs(),
            lines: Vec::new(),
            synced_lyrics: Some(lrc),
            plain_lyrics: String::new(),
            source: lyrics_netease::SOURCE_NAME.to_string(),
        };
        if let Some(candidate) = with_lines(candidate) {
            gathered.add(query, candidate);
        }
    }
    findings
}

/// A timed line, its letters alone, with its start in seconds.
type TimedLetters = (f64, Vec<char>);

/// The timed lines of a result, `None` when it has no usable ones.
fn timed_letters(candidate: &LrclibCandidate) -> Option<Vec<TimedLetters>> {
    let synced = candidate.synced_lyrics.as_deref()?;
    let lines: Vec<TimedLetters> = lrc::parse_lrc(synced)
        .ok()
        .filter(|_| stamps_in_order(synced))?
        .segments
        .iter()
        .map(|s| (s.start, s.text.chars().filter(|c| c.is_alphanumeric()).collect()))
        .filter(|(_, letters): &TimedLetters| !letters.is_empty())
        .collect();
    (!lines.is_empty()).then_some(lines)
}

/// Copies of one song's lyrics stamp a line this close to each other (s).
const COPY_STAMP_SECS: f64 = 3.0;
/// Letters of the picked lyrics that a fuller copy must have at the same times.
const COPY_SHARE: f64 = 0.9;
/// Letters a fuller copy may have up to where the picked lyrics end, against
/// theirs: more is a translation or romanization between the lines.
const COPY_MOST_LETTERS: f64 = 1.2;
/// A fuller copy goes on at least this long after the picked lyrics end (s).
const COPY_LONGER_SECS: f64 = 20.0;

/// The place in `matches` of a copy of the picked lyrics that goes on where
/// they stop, else `pick`. Some LRCLIB entries end halfway: the song then has
/// no lyrics after its first chorus, while the entry next to it, listed under
/// a longer title or uploaded later, has the same lines and the rest.
fn fuller_copy(matches: &[LrclibCandidate], pick: usize, song_secs: f64) -> usize {
    let Some(picked) = matches.get(pick).and_then(timed_letters) else {
        return pick;
    };
    let picked_letters: usize = picked.iter().map(|(_, l)| l.len()).sum();
    let picked_end = picked.last().map_or(0.0, |(start, _)| *start);
    let goes_on = |candidate: &LrclibCandidate| {
        let Some(lines) = timed_letters(candidate) else {
            return false;
        };
        let end = lines.last().map_or(0.0, |(start, _)| *start);
        if end < picked_end + COPY_LONGER_SECS
            || end >= song_secs
            || !lyrics_search::windows_fit(candidate.duration_secs, song_secs)
        {
            return false;
        }
        // Every letter with the time it is sung at, evenly over its line.
        let mut letters: Vec<(f64, char)> = Vec::new();
        for (i, (start, line)) in lines.iter().enumerate() {
            let next = lines.get(i + 1).map_or(start + LINE_SECS, |(next, _)| *next);
            let each = (next - start).min(LINE_SECS) / line.len() as f64;
            letters.extend(line.iter().enumerate().map(|(k, c)| (start + each * k as f64, *c)));
        }
        let before = letters
            .iter()
            .filter(|(time, _)| *time <= picked_end + LINE_SECS)
            .count();
        if before as f64 > picked_letters as f64 * COPY_MOST_LETTERS {
            return false;
        }
        let same: usize = picked
            .iter()
            .filter(|(start, line)| {
                letters.windows(line.len()).any(|at| {
                    (at[0].0 - start).abs() <= COPY_STAMP_SECS
                        && at.iter().map(|(_, c)| c).eq(line.iter())
                })
            })
            .map(|(_, line)| line.len())
            .sum();
        same as f64 >= picked_letters as f64 * COPY_SHARE
    };
    match matches.iter().position(goes_on) {
        Some(fuller) => {
            info!("[lyrics] The best match ends at {picked_end:.0}s; taking a copy that goes on");
            fuller
        }
        None => pick,
    }
}

/// About how long a line is sung, where the next one starts much later (s).
const LINE_SECS: f64 = 6.0;

/// [`lrclib_results`] with `search` sending one LRCLIB search
/// ([`lrclib_search_once`]), `other` the second lyrics site and
/// `retry_pause` before the one repeat of a failed LRCLIB search.
///
/// LRCLIB is searched first. When it has no sure match, the other site is
/// asked: its matches' lyrics are added, and LRCLIB is searched again by the
/// other names it lists for the song ("좋은 날" is "Good Day" by "IU" there).
fn lyrics_results_with(
    song: &Song,
    mut search: impl FnMut(&[(&'static str, String)]) -> Result<Vec<LrclibCandidate>, bool>,
    other: &mut dyn OtherSource,
    retry_pause: std::time::Duration,
) -> LrclibResults {
    let query = SongQuery::new(&song.title, &song.artist, &song.album, song.duration_secs);
    let mut results = LrclibResults {
        matches: Vec::new(),
        auto_pick: None,
        others: Vec::new(),
        failed: false,
    };
    if !query.is_searchable() {
        return results;
    }

    info!(
        "[lrclib] Looking up \"{}\" by \"{}\" ({:.0}s, album=\"{}\"); titles {:?}, artists {:?}",
        song.title, song.artist, song.duration_secs, song.album, query.titles, query.artists
    );

    let started = std::time::Instant::now();
    let mut gathered = Gathered {
        seen: HashSet::new(),
        scored: Vec::new(),
        others: Vec::new(),
        by_other_names: None,
    };
    // One passing network error is sent again once per lookup; a song whose
    // lookup failed is transcribed for good, so one Wi-Fi drop should not
    // decide that, but a dead connection is not hammered either.
    let mut retry = Retry {
        used: false,
        pause: retry_pause,
    };

    let lrclib_failed = run_lrclib_plan(
        lyrics_search::search_plan(&query),
        &query,
        &mut search,
        &mut gathered,
        started,
        LRCLIB_LOOKUP_BUDGET,
        &mut retry,
    );

    let mut other_answered = false;
    if !gathered.settled() {
        let findings = ask_other_source(&query, other, &mut gathered, started);
        other_answered = findings.answered;
        if !lrclib_failed && !gathered.settled() && !findings.titles.is_empty() {
            let mut wider = query.clone();
            wider.add_names(&findings.titles, &findings.artists);
            let plan = lyrics_search::alias_plan(&query, &findings.titles, &findings.artists);
            let artists: Vec<String> = findings
                .artists
                .iter()
                .flat_map(|a| lyrics_search::artist_variants(a))
                .chain(query.artists.iter().cloned())
                .collect();
            gathered.by_other_names = Some((query.clone(), artists));
            info!(
                "[lrclib] Searching again by the other names {:?} / {:?}",
                findings.titles, findings.artists
            );
            let _ = run_lrclib_plan(
                plan.into_iter().take(ALIAS_SEARCHES).collect(),
                &wider,
                &mut search,
                &mut gathered,
                started,
                LYRICS_LOOKUP_BUDGET,
                &mut retry,
            );
        }
    }
    gathered.try_swapped(song);
    results.failed = lrclib_failed && !other_answered;

    let Gathered {
        mut scored, others, ..
    } = gathered;
    scored.sort_by_key(|(score, _, _)| *score);
    results.auto_pick = scored.iter().position(|(_, sure, _)| *sure);
    results.matches = scored.into_iter().map(|(_, _, c)| c).collect();
    results.auto_pick = results
        .auto_pick
        .map(|pick| fuller_copy(&results.matches, pick, song.duration_secs));
    results.others = others;
    results
        .others
        .sort_by_key(|c| ((c.duration_secs - song.duration_secs).abs() * 10.0).round() as i64);
    info!(
        "[lyrics] {} matching results ({}), {} others",
        results.matches.len(),
        results
            .matches
            .iter()
            .map(|c| c.source.as_str())
            .collect::<Vec<_>>()
            .join(", "),
        results.others.len()
    );
    results
}

/// One LRCLIB request for a typed song search may take this long; the song
/// finder searches YouTube without the length rather than wait longer.
const TYPED_LENGTH_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(4);

/// The song's length for a search the user typed in the song finder
/// ("아이유 좋은 날"), from one free-text LRCLIB search. `Err` when LRCLIB could
/// not be asked (no connection, timeout, bad reply), `Ok(None)` when it
/// answered but no length is clearly this song's
/// (`lyrics_search::typed_song_length`).
pub(crate) fn lrclib_typed_song_length(query: &str) -> Result<Option<f64>, ()> {
    let config = ureq::Agent::config_builder()
        .timeout_global(Some(TYPED_LENGTH_TIMEOUT))
        .build();
    let agent = ureq::Agent::new_with_config(config);
    let found = lrclib_search(&agent, &[("q", query.to_string())]).ok_or(())?;
    Ok(lyrics_search::typed_song_length(
        query,
        found.iter().map(|r| {
            (
                r.track_name.as_str(),
                r.artist_name.as_str(),
                r.duration_secs,
            )
        }),
    ))
}

/// Every LRCLIB result with lyrics for the song, the ones that are this song
/// first. The lyrics editor lists them all; the analyzer only takes a match.
/// `Err` when LRCLIB could not be asked (no connection, timeout) and nothing
/// was found, so the editor says so instead of "no lyrics for this song".
pub(crate) fn lrclib_candidates(song: &Song) -> Result<Vec<LrclibCandidate>, String> {
    candidates_of(lrclib_results(song))
}

fn candidates_of(results: LrclibResults) -> Result<Vec<LrclibCandidate>, String> {
    let LrclibResults {
        mut matches,
        others,
        failed,
        ..
    } = results;
    matches.extend(others);
    if failed && matches.is_empty() {
        return Err("Could not reach LRCLIB (no internet connection?)".to_string());
    }
    Ok(matches)
}

pub fn search_lrclib_for_hash(file_hash: &str) -> Result<Vec<LrclibCandidate>, String> {
    let Some(song) = library_db::load_song_by_hash(file_hash).ok().flatten() else {
        return Ok(Vec::new());
    };
    lrclib_candidates(&song)
}

pub fn load_lyrics_file(file_hash: &str) -> Option<LyricsFile> {
    let cache = CacheDir::new();
    let path = cache.lyrics_path(file_hash);
    if !path.is_file() {
        return None;
    }
    let bytes = std::fs::read(&path).ok()?;
    serde_json::from_slice::<LyricsFile>(&bytes).ok()
}

/// Read-only lookup of a sidecar LRC next to a local song's audio. Nothing is
/// written; the editor decides whether to save the text. Remote origins point
/// `Song.path` at a cache placeholder and USDX songs at their descriptor, so
/// both are skipped. Any failure is treated as "no sidecar".
pub fn load_sidecar_lrc(file_hash: &str) -> Option<SidecarLrc> {
    let song = library_db::load_song_by_hash(file_hash).ok().flatten()?;
    if !matches!(song.origin, SongOrigin::LocalFile) || song.usdx.is_some() {
        return None;
    }

    let parent = song.path.parent()?;
    let stem = song.path.file_stem()?.to_str()?;
    let (path, kind) = find_sidecar(parent, stem)?;

    // A symlinked sidecar must not read outside the song's own directory.
    let canonical_parent = parent.canonicalize().ok()?;
    let canonical_file = path.canonicalize().ok()?;
    if canonical_file.parent()? != canonical_parent.as_path() {
        return None;
    }

    let metadata = std::fs::metadata(&canonical_file).ok()?;
    if !metadata.is_file() || metadata.len() > SIDECAR_LRC_MAX_BYTES {
        return None;
    }

    let bytes = std::fs::read(&canonical_file).ok()?;
    let text = normalize_newlines(&decode_text(&bytes));
    if text.trim().is_empty() {
        return None;
    }

    Some(SidecarLrc {
        text,
        file_name: path.file_name()?.to_str()?.to_string(),
        kind,
    })
}

/// Windows LRC tools commonly write CRLF; the raw text lands in the editor and
/// is sent back on save, so stray returns are normalised here.
fn normalize_newlines(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

fn match_sidecar_name(name: &str, stem: &str) -> Option<(SidecarLrcKind, bool)> {
    let path = Path::new(name);
    let ext = path.extension()?.to_str()?;
    let kind = if ext.eq_ignore_ascii_case("lrc") {
        SidecarLrcKind::Lrc
    } else if ext.eq_ignore_ascii_case("elrc") {
        SidecarLrcKind::Elrc
    } else {
        return None;
    };
    let file_stem = path.file_stem()?.to_str()?;
    if !file_stem.eq_ignore_ascii_case(stem) {
        return None;
    }
    let exact = file_stem == stem && ext == kind.extension();
    Some((kind, exact))
}

/// Case-insensitive sibling lookup so `Song.LRC` still matches on
/// case-sensitive filesystems. Exact-case names win, then `.lrc` over `.elrc`,
/// then name order so `read_dir` ordering never changes the result.
fn find_sidecar(parent: &Path, stem: &str) -> Option<(PathBuf, SidecarLrcKind)> {
    let mut best: Option<((bool, u8, String), PathBuf, SidecarLrcKind)> = None;
    for entry in std::fs::read_dir(parent).ok()?.flatten() {
        let name_os = entry.file_name();
        let Some(name) = name_os.to_str() else {
            continue;
        };
        let Some((kind, exact)) = match_sidecar_name(name, stem) else {
            continue;
        };
        // `metadata` follows symlinks; the caller's canonicalize check keeps
        // the target inside the song's directory.
        let path = entry.path();
        if !std::fs::metadata(&path).is_ok_and(|m| m.is_file()) {
            continue;
        }
        let key = (!exact, kind.rank(), name.to_string());
        if best.as_ref().is_none_or(|(current, _, _)| key < *current) {
            best = Some((key, path, kind));
        }
    }
    best.map(|(_, path, kind)| (path, kind))
}

/// The sung lines of lyrics typed or pasted into the editor. A romanization
/// under each line goes, as it does from lyrics found online: timed as if it
/// were sung too, it put most lines in the wrong place. Text from a Mac has its
/// syllables taken apart, and each one would count as several.
fn typed_lines(lines: Vec<String>) -> Vec<String> {
    let lines: Vec<String> = lines
        .into_iter()
        .map(|l| l.trim().nfc().collect::<String>())
        .filter(|l| !l.is_empty())
        .collect();
    let romanized = lyrics_search::romanization_lines(&lines);
    lines
        .into_iter()
        .zip(romanized)
        .filter_map(|(line, romanized)| (!romanized).then_some(line))
        .collect()
}

pub fn save_lyrics_and_realign(file_hash: &str, lines: Vec<String>) -> Result<(), String> {
    if is_usdx_song(file_hash) {
        return Err("Cannot edit lyrics for USDX songs".to_string());
    }

    let normalized = typed_lines(lines);
    if normalized.is_empty() {
        return Err("Lyrics cannot be empty".to_string());
    }

    store_lyrics_and_realign(
        file_hash,
        &LyricsFile {
            lines: normalized,
            windows: None,
        },
    )
}

/// Save line-timed LRC and realign it: each line keeps its LRC timing as a
/// window and alignment only times the words inside it.
pub fn align_lrc_lyrics(file_hash: &str, lrc_text: &str) -> Result<(), String> {
    if is_usdx_song(file_hash) {
        return Err("Cannot edit lyrics for USDX songs".to_string());
    }

    let parsed = lrc::parse_lrc(lrc_text)?;
    let (lines, windows) = parsed
        .segments
        .iter()
        .map(|segment| {
            (
                segment.text.clone(),
                LineWindow {
                    start: segment.start,
                    end: segment.end,
                },
            )
        })
        .unzip();

    // The user's line timings win over a TJ video's.
    crate::song_finder::set_tj_allowed(&CacheDir::new().path, file_hash, false);
    store_lyrics_and_realign(
        file_hash,
        &LyricsFile {
            lines,
            windows: Some(windows),
        },
    )
}

fn store_lyrics_and_realign(file_hash: &str, lyrics: &LyricsFile) -> Result<(), String> {
    let cache = CacheDir::new();
    // Lyrics a waiting refetch set aside must not come back over these.
    let _ = std::fs::remove_file(cache.previous_lyrics_path(file_hash));
    write_lyrics_json(&cache, file_hash, lyrics)
        .map_err(|e| format!("Failed to write lyrics file: {e}"))?;

    // A running analysis of the song would write its old result over this.
    when_not_analyzing(file_hash, |file_hash| {
        let cache = CacheDir::new();
        let previous_language = library_db::load_song_by_hash(file_hash)
            .ok()
            .flatten()
            .and_then(|song| song.language);
        crate::analyzer::set_transcript_aside(&cache, file_hash);
        cache.delete_transcript_variants(file_hash);

        update_song_analyzed(file_hash, false, previous_language, None, None, None);
        enqueue_one(file_hash);
    });
    Ok(())
}

/// Build the transcript JSON (playback shape) from parsed LRC segments.
fn build_lrc_transcript(
    parsed: &ParsedLrc,
    language: Option<&str>,
    key: Option<&str>,
    tempo: f64,
    no_stems: bool,
) -> serde_json::Value {
    serde_json::json!({
        // Leave language null when unknown so it isn't later mistaken for a
        // forced alignment language override (whisperx has no "unknown" model).
        "language": language,
        "source": "lrc",
        "key": key,
        "tempo": tempo,
        "no_stems": no_stems,
        "segments": parsed.segments,
    })
}

fn write_transcript_json(
    cache: &CacheDir,
    file_hash: &str,
    value: &serde_json::Value,
) -> std::io::Result<()> {
    let out = cache.transcript_path(file_hash);
    let json = serde_json::to_vec_pretty(value).map_err(std::io::Error::other)?;
    // The song is marked ready right after; a half-written transcript after a
    // power cut would leave it unplayable.
    crate::cache::write_file_atomic(&out, &json)
}

/// Provide LRC / Enhanced LRC for a not-yet-analyzed song, building the
/// transcript directly and skipping transcription. When `separate_stems` is
/// true, a stems-only analysis pass is queued (guide vocals + karaoke
/// instrumental); otherwise the song plays over its original mix and the guide
/// control is hidden on playback.
pub fn provide_lrc(file_hash: &str, lrc_text: &str, separate_stems: bool) -> Result<(), String> {
    if is_usdx_song(file_hash) {
        return Err("Cannot provide lyrics for USDX songs".to_string());
    }

    let parsed = lrc::parse_lrc(lrc_text)?;

    // The song may have started its analysis while the lyrics were typed (the
    // dialog was opened before the queue reached it): that analysis would
    // write its own timing over the provided one when it ends, and the
    // stems-only mark would be left for a later, unrelated analysis.
    try_when_not_analyzing(file_hash, move |file_hash| {
        write_provided_lrc(file_hash, &parsed, separate_stems)
    })
}

fn write_provided_lrc(
    file_hash: &str,
    parsed: &ParsedLrc,
    separate_stems: bool,
) -> Result<(), String> {
    let Some(song) = library_db::load_song_by_hash(file_hash).ok().flatten() else {
        return Err("Song not found".to_string());
    };

    let cache = CacheDir::new();
    cache.delete_transcript_variants(file_hash);
    let _ = std::fs::remove_file(cache.lyrics_path(file_hash));
    let _ = std::fs::remove_file(cache.previous_lyrics_path(file_hash));

    let language = song.language.clone();

    if separate_stems {
        let value = build_lrc_transcript(parsed, language.as_deref(), None, 1.0, false);
        write_transcript_json(&cache, file_hash, &value)
            .map_err(|e| format!("Failed to write transcript: {e}"))?;
        // Stays not-analyzed until stem separation finishes.
        update_song_analyzed(file_hash, false, language, None, None, None);
        mark_stems_only(file_hash);
        enqueue_one(file_hash);
    } else {
        let value = build_lrc_transcript(parsed, language.as_deref(), None, 1.0, true);
        write_transcript_json(&cache, file_hash, &value)
            .map_err(|e| format!("Failed to write transcript: {e}"))?;
        // Playing over the original mix needs no separation. Prepare everything
        // synchronously (materialize audio, detect the key) and only then mark
        // the song ready — no status-queue pass, and no transient window where
        // playback assets aren't in place yet.
        prepare_no_stems(file_hash, TranscriptSource::Lrc).map_err(|e| e.to_string())?;
    }

    Ok(())
}

/// Make a karaoke video (lyrics drawn into the picture) playable right away:
/// an empty no-stems transcript, so it plays over its own backing track with
/// no lyrics overlay, guide vocal or scoring.
pub(crate) fn provide_karaoke_video(file_hash: &str) -> Result<(), String> {
    let value = serde_json::json!({
        "language": null,
        "source": "karaoke",
        "key": null,
        "tempo": 1.0,
        "no_stems": true,
        "segments": [],
    });
    let cache = CacheDir::new();
    write_transcript_json(&cache, file_hash, &value)
        .map_err(|e| format!("Failed to write transcript: {e}"))?;
    prepare_no_stems(file_hash, TranscriptSource::Karaoke).map_err(|e| e.to_string())
}

/// Apply provided timed LRC to an already-analyzed song, rebuilding the
/// transcript directly (no realignment) while keeping the existing stems.
pub fn apply_timed_lyrics(file_hash: &str, lrc_text: &str) -> Result<(), String> {
    if is_usdx_song(file_hash) {
        return Err("Cannot edit lyrics for USDX songs".to_string());
    }

    let parsed = lrc::parse_lrc(lrc_text)?;

    let Some(song) = library_db::load_song_by_hash(file_hash).ok().flatten() else {
        return Err("Song not found".to_string());
    };

    let cache = CacheDir::new();
    let meta = read_transcript_meta(&cache, file_hash);
    // Base (unshifted) key so timings line up with the canonical stems.
    let key = song.key.clone().or(meta.key);
    let no_stems = song.no_stems;

    // Timing changed: drop any tempo-shifted transcript variants and the plain
    // lyrics sidecar, and reset the song back to its base key/tempo.
    cache.delete_transcript_variants(file_hash);
    let _ = std::fs::remove_file(cache.lyrics_path(file_hash));
    let _ = std::fs::remove_file(cache.previous_lyrics_path(file_hash));

    let value = build_lrc_transcript(
        &parsed,
        song.language.as_deref(),
        key.as_deref(),
        1.0,
        no_stems,
    );
    write_transcript_json(&cache, file_hash, &value)
        .map_err(|e| format!("Failed to write transcript: {e}"))?;

    let mut updated = song;
    updated.is_analyzed = true;
    updated.transcript_source = Some(TranscriptSource::Lrc);
    updated.key = key;
    updated.override_key = None;
    updated.tempo = 1.0;
    updated.key_offset = 0;
    updated.no_stems = no_stems;
    library_db::update_song_fields(file_hash, &updated).map_err(|e| e.to_string())?;

    Ok(())
}

pub(crate) fn write_lyrics_file(
    cache: &CacheDir,
    file_hash: &str,
    lines: &[String],
) -> std::io::Result<PathBuf> {
    write_lyrics_json(
        cache,
        file_hash,
        &LyricsFile {
            lines: lines.to_vec(),
            windows: None,
        },
    )
}

fn write_lyrics_json(
    cache: &CacheDir,
    file_hash: &str,
    lyrics: &LyricsFile,
) -> std::io::Result<PathBuf> {
    let out = cache.lyrics_path(file_hash);
    let json = serde_json::to_vec_pretty(lyrics).map_err(std::io::Error::other)?;
    crate::cache::write_file_atomic(&out, &json)?;
    Ok(out)
}

/// Whether the lyric lines of a synced text are stamped in the order they are
/// listed. A line stamped before the line above it (a typo in a hand-made LRC)
/// would be sorted into another line's place: its words would be aligned
/// there, and the line it lands after would be cut short. Lines with several
/// stamps (a chorus listed once) and empty stamps are left out of the check.
fn stamps_in_order(synced: &str) -> bool {
    let mut previous = f64::NEG_INFINITY;
    for line in synced.lines() {
        let (stamps, content, _) = lrc::split_line(line);
        let [stamp] = stamps[..] else {
            continue;
        };
        if content.trim().is_empty() {
            continue;
        }
        if stamp < previous {
            return false;
        }
        previous = stamp;
    }
    true
}

/// Lyrics to register for a fetched result: its line timings become alignment
/// windows only when the entry is as long as the file and its lines are
/// stamped in order.
fn lyrics_from_candidate(candidate: &LrclibCandidate, song_duration_secs: f64) -> LyricsFile {
    let timed = candidate
        .synced_lyrics
        .as_deref()
        .filter(|_| lyrics_search::windows_fit(candidate.duration_secs, song_duration_secs))
        .filter(|text| stamps_in_order(text))
        .and_then(|text| lrc::parse_lrc(text).ok())
        .map(|parsed| {
            let (texts, windows): (Vec<String>, Vec<LineWindow>) = parsed
                .segments
                .into_iter()
                .filter(|segment| !segment.text.trim().is_empty() && segment.end > segment.start)
                .map(|segment| {
                    (
                        segment.text.trim().to_string(),
                        LineWindow {
                            start: segment.start,
                            end: segment.end,
                        },
                    )
                })
                .unzip();
            // A romanization timed after its Korean line: the Korean line
            // is sung over both lines' time.
            let romanized = lyrics_search::romanization_lines(&texts);
            let mut lines = Vec::with_capacity(texts.len());
            let mut kept: Vec<LineWindow> = Vec::with_capacity(windows.len());
            for ((text, window), romanization) in texts.into_iter().zip(windows).zip(romanized) {
                match kept.last_mut() {
                    Some(last) if romanization => last.end = last.end.max(window.end),
                    _ => {
                        lines.push(text);
                        kept.push(window);
                    }
                }
            }
            (lines, kept)
        })
        .filter(|(lines, _)| !lines.is_empty());

    match timed {
        Some((lines, windows)) => LyricsFile {
            lines,
            windows: Some(windows),
        },
        None => LyricsFile {
            lines: candidate.lines.clone(),
            windows: None,
        },
    }
}

/// How the lyric timing of an analyzed song was made, for the song details:
/// `"tj"` read from a TJ karaoke video, `"lrc_sync"` AI-placed words inside
/// LRC line timings, `"ai"` AI alignment of the whole song. `None` when the
/// transcript was not aligned to lyrics (provided LRC, USDX, transcription,
/// karaoke video): its source already names the timing.
pub fn lyrics_timing(file_hash: &str) -> Option<&'static str> {
    let transcript = crate::playback::load_transcript(file_hash).ok()?;
    timing_of(&transcript, &CacheDir::new().lyrics_path(file_hash))
}

fn timing_of(transcript: &serde_json::Value, lyrics_path: &Path) -> Option<&'static str> {
    if transcript.get("source").and_then(|v| v.as_str()) != Some("lyrics") {
        return None;
    }
    // The analyzer records the method it actually used: LRC timings it
    // rejected, or a TJ video it could not read, leave "ai" or "lrc_sync".
    match transcript.get("timing").and_then(|v| v.as_str()) {
        Some("tj") => return Some("tj"),
        Some("lrc_sync") => return Some("lrc_sync"),
        Some("ai") => return Some("ai"),
        _ => {}
    }
    // Transcripts analyzed before the method was recorded: LRC windows in the
    // lyrics file were most likely used.
    let windowed = std::fs::read(lyrics_path)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<LyricsFile>(&bytes).ok())
        .is_some_and(|file| file.windows.is_some_and(|w| !w.is_empty()));
    Some(if windowed { "lrc_sync" } else { "ai" })
}

pub(crate) fn lyrics_file_readable(path: &Path) -> bool {
    std::fs::read(path)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<LyricsFile>(&bytes).ok())
        .is_some_and(|file| !file.lines.is_empty())
}

/// The language a lyrics file is written in, judged from its script.
pub(crate) fn lyrics_file_language(path: &Path) -> Option<&'static str> {
    let bytes = std::fs::read(path).ok()?;
    let file = serde_json::from_slice::<LyricsFile>(&bytes).ok()?;
    lyrics_search::script_language(&file.lines)
}

/// Lines whose windows start within this many seconds of each other start
/// together (`_SAME_START_SECONDS` in `analyzer/align.py`).
const SAME_START_SECONDS: f64 = 0.05;

/// Whether the TJ transcript could read Korean or Japanese from a lyrics file
/// that holds Hangul or kana, but maybe too little of it to name a language
/// (see `lyrics_language` in `analyzer/tj_transcript.py`): only when its line
/// windows start lines together, since only there are the translation or
/// romanization lines dropped before the language is read
/// (`clean_lyric_lines` in `analyzer/align.py`). Plain lyrics keep every line.
pub(crate) fn lyrics_file_may_read_as_korean_or_japanese(path: &Path) -> bool {
    std::fs::read(path)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<LyricsFile>(&bytes).ok())
        .is_some_and(|file| {
            file.windows.as_ref().is_some_and(|windows| {
                windows.len() == file.lines.len()
                    && windows
                        .windows(2)
                        .any(|pair| (pair[1].start - pair[0].start).abs() <= SAME_START_SECONDS)
            }) && lyrics_search::script_has_korean_or_japanese(&file.lines)
        })
}

/// Whether a lyrics file's script allows `language` (see
/// [`lyrics_search::script_fits_language`]); an unreadable file rules
/// nothing out.
pub(crate) fn lyrics_file_fits_language(path: &Path, language: &str) -> bool {
    std::fs::read(path)
        .ok()
        .and_then(|bytes| serde_json::from_slice::<LyricsFile>(&bytes).ok())
        .is_none_or(|file| lyrics_search::script_fits_language(&file.lines, language))
}

/// The lyrics to align a song with, from [`fetch_lrclib_lyrics`].
pub(crate) enum LyricsLookup {
    Found(PathBuf),
    /// No lyrics match; the song goes to speech recognition.
    NotFound,
    /// No site answered, so whether there are lyrics is not known.
    Unreachable,
}

/// Register the song's lyrics before alignment: an existing lyrics file (typed
/// or pasted in the editor) wins, otherwise the best LRCLIB match is saved.
pub(crate) fn fetch_lrclib_lyrics(song: &Song, cache: &CacheDir) -> LyricsLookup {
    let existing = cache.lyrics_path(&song.file_hash);
    if existing.is_file() {
        if lyrics_file_readable(&existing) {
            info!(
                "[lrclib] Using existing lyrics file at {}",
                existing.display()
            );
            return LyricsLookup::Found(existing);
        }
        // A file cut short (power loss while it was written) failed every
        // analysis of the song; look the lyrics up again instead.
        warn!(
            "[lrclib] Ignoring unreadable lyrics file at {}",
            existing.display()
        );
        let _ = std::fs::remove_file(&existing);
    }

    let results = lrclib_results(song);
    let unreachable = results.failed;
    let Some(pick) = results
        .auto_pick
        .and_then(|index| results.matches.into_iter().nth(index))
    else {
        if unreachable {
            info!("[lrclib] The lyrics sites could not be reached");
            return LyricsLookup::Unreachable;
        }
        info!("[lrclib] No matching lyrics found; the vocals will be transcribed instead");
        return LyricsLookup::NotFound;
    };

    let lyrics = lyrics_from_candidate(&pick, song.duration_secs);
    info!(
        "[lrclib] Picked \"{}\" by \"{}\" (duration {:.0}s, delta {:.1}s): {} lines{}",
        pick.track_name,
        pick.artist_name,
        pick.duration_secs,
        (pick.duration_secs - song.duration_secs).abs(),
        lyrics.lines.len(),
        if lyrics.windows.is_some() {
            ", with line timings"
        } else {
            ""
        }
    );

    match write_lyrics_json(cache, &song.file_hash, &lyrics) {
        Ok(out) => {
            info!("[lrclib] Lyrics saved to {}", out.display());
            LyricsLookup::Found(out)
        }
        Err(e) => {
            warn!("[lrclib] Failed to write lyrics: {e}");
            LyricsLookup::NotFound
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{
        LrclibCandidate, lyrics_file_readable, lyrics_from_candidate, timing_of, typed_lines,
        with_lines,
    };
    use unicode_normalization::UnicodeNormalization;

    // Sidecar LRC files are read with the shared text decoder.
    use crate::usdx::decode_text_with as decode_sidecar;

    const SYNCED: &str = "[00:10.00]첫 줄\n[00:14.50]둘째 줄\n[00:19.00]\n[00:21.00]셋째 줄\n";

    fn candidate(duration_secs: f64, plain: &str, synced: Option<&str>) -> LrclibCandidate {
        LrclibCandidate {
            id: Some(1),
            track_name: "좋은 날".to_string(),
            artist_name: "IU".to_string(),
            album_name: String::new(),
            duration_secs,
            lines: Vec::new(),
            synced_lyrics: synced.map(str::to_string),
            plain_lyrics: plain.to_string(),
            source: "LRCLIB".to_string(),
        }
    }

    #[test]
    fn sidecar_lrc_in_korean_windows_encodings_is_read() {
        let no_ansi = |_: &[u8]| None;
        // Notepad's "Unicode" (UTF-16 LE with a BOM).
        let mut utf16 = vec![0xFF, 0xFE];
        utf16.extend(
            "[00:01.00]좋은 날\r\n"
                .encode_utf16()
                .flat_map(u16::to_le_bytes),
        );
        assert_eq!(decode_sidecar(&utf16, no_ansi), "[00:01.00]좋은 날\r\n");
        // UTF-8 with a BOM.
        let utf8 = [&[0xEF, 0xBB, 0xBF][..], "[00:01.00]좋은 날".as_bytes()].concat();
        assert_eq!(decode_sidecar(&utf8, no_ansi), "[00:01.00]좋은 날");
        // "노래" in CP949, read in the Korean code page.
        let cp949 = b"[00:01.00]\xb3\xeb\xb7\xa1";
        let korean = |bytes: &[u8]| (bytes == &cp949[..]).then(|| "[00:01.00]노래".to_string());
        assert_eq!(decode_sidecar(cp949, korean), "[00:01.00]노래");
        // Not Korean: Windows-1252 as before.
        assert_eq!(decode_sidecar(b"Caf\xe9", korean), "Café");
    }

    #[test]
    fn same_length_keeps_line_timings_as_windows() {
        let found = with_lines(candidate(233.0, "첫 줄\n둘째 줄\n셋째 줄", Some(SYNCED)));
        let lyrics = found.map(|c| lyrics_from_candidate(&c, 234.0));
        let lyrics = lyrics.as_ref();
        assert_eq!(
            lyrics.map(|l| l.lines.clone()),
            Some(vec![
                "첫 줄".to_string(),
                "둘째 줄".to_string(),
                "셋째 줄".to_string()
            ])
        );
        let windows = lyrics.and_then(|l| l.windows.clone()).unwrap_or_default();
        assert_eq!(windows.len(), 3);
        assert!((windows[0].start - 10.0).abs() < 1e-6);
        assert!((windows[1].end - 19.0).abs() < 1e-6);
    }

    #[test]
    fn a_line_stamped_out_of_order_sends_the_song_to_whole_song_alignment() {
        // "[00:28.40]" typed as "[00:18.40]": sorted, "눈을 감으면" would be
        // aligned in the intro, ahead of the line sung before it.
        let synced = "[00:21.10]너의 이름을 부르면\n[00:24.90]너의 목소리가\n\
                      [00:25.30]다시 들려와\n[00:28.40]눈을 감으면\n";
        let plain = "너의 이름을 부르면\n너의 목소리가\n다시 들려와\n눈을 감으면";
        let found = with_lines(candidate(233.0, plain, Some(synced))).expect("lyrics");
        assert!(lyrics_from_candidate(&found, 234.0).windows.is_some());

        let typo = synced.replace("[00:28.40]", "[00:18.40]");
        let found = with_lines(candidate(233.0, plain, Some(&typo))).expect("lyrics");
        let lyrics = lyrics_from_candidate(&found, 234.0);
        assert!(lyrics.windows.is_none());
        assert_eq!(lyrics.lines.last().map(String::as_str), Some("눈을 감으면"));
    }

    #[test]
    fn a_chorus_listed_once_with_several_stamps_keeps_its_windows() {
        let synced = "[00:10.00]첫 소절\n[00:40.00][01:30.00]사랑해 사랑해\n\
                      [00:44.00][01:34.00]너만을 사랑해\n[00:50.00]둘째 소절\n";
        let found = with_lines(candidate(233.0, "", Some(synced))).expect("lyrics");
        let lyrics = lyrics_from_candidate(&found, 234.0);
        let starts: Vec<f64> = lyrics
            .windows
            .unwrap_or_default()
            .iter()
            .map(|w| w.start)
            .collect();
        assert_eq!(starts, vec![10.0, 40.0, 44.0, 50.0, 90.0, 94.0]);
    }

    #[test]
    fn different_length_uses_text_only() {
        let found = with_lines(candidate(233.0, "첫 줄\n둘째 줄\n셋째 줄", Some(SYNCED)));
        let lyrics = found.map(|c| lyrics_from_candidate(&c, 290.0));
        assert!(lyrics.as_ref().is_some_and(|l| l.windows.is_none()));
        assert_eq!(lyrics.map(|l| l.lines.len()), Some(3));
    }

    #[test]
    fn credit_lines_of_a_result_are_not_lyrics() {
        let found = with_lines(candidate(
            233.0,
            "작사 : 김이나\n작곡 : 이민수\n첫 줄\n둘째 줄",
            Some("[00:00.00] 作词 : 김이나\r\n[00:00.50] 作曲 : 이민수\r\n[00:10.00]첫 줄\r\n[00:14.00]둘째 줄\r\n"),
        ))
        .expect("lyrics");
        assert_eq!(
            found.lines,
            vec!["첫 줄".to_string(), "둘째 줄".to_string()]
        );
        assert_eq!(
            found.synced_lyrics.as_deref(),
            Some("[00:10.00]첫 줄\n[00:14.00]둘째 줄\n")
        );
        let lyrics = lyrics_from_candidate(&found, 234.0);
        assert_eq!(lyrics.lines.len(), 2);
        let windows = lyrics.windows.unwrap_or_default();
        assert!((windows[0].start - 10.0).abs() < 1e-6);
    }

    #[test]
    fn translation_under_each_line_is_neither_shown_nor_aligned() {
        let found = with_lines(candidate(
            233.0,
            "어쩜 이렇게 하늘은\n天空怎么会\n더 파란 건지\n这么蓝\n",
            Some(
                "[00:10.00]어쩜 이렇게 하늘은\n[00:10.00]天空怎么会\n\
                 [00:14.50]더 파란 건지\n[00:14.50]这么蓝\n[00:19.00]\n",
            ),
        ))
        .expect("lyrics");
        let sung = vec!["어쩜 이렇게 하늘은".to_string(), "더 파란 건지".to_string()];
        assert_eq!(found.lines, sung);
        let timed = lyrics_from_candidate(&found, 234.0);
        assert_eq!(timed.lines, sung);
        let windows = timed.windows.unwrap_or_default();
        assert_eq!(windows.len(), 2);
        assert!((windows[0].end - 14.5).abs() < 1e-6);
        // A song of another length takes the lines alone, still without the
        // translation.
        assert_eq!(lyrics_from_candidate(&found, 290.0).lines, sung);
    }

    #[test]
    fn romanization_under_each_line_is_neither_shown_nor_aligned() {
        let plain = "어쩜 이렇게 하늘은\neojjeom ireoke haneureun\n더 파란 건지\ndeo paran geonji\n\
                     오늘은 너와 함께\noneureun neowa hamkke\nOh my love";
        let synced = "[00:10.00]어쩜 이렇게 하늘은\n[00:12.00]eojjeom ireoke haneureun\n\
                      [00:14.50]더 파란 건지\n[00:16.00]deo paran geonji\n\
                      [00:18.00]오늘은 너와 함께\n[00:20.00]oneureun neowa hamkke\n\
                      [00:22.00]Oh my love\n[00:25.00]\n";
        let sung = vec![
            "어쩜 이렇게 하늘은".to_string(),
            "더 파란 건지".to_string(),
            "오늘은 너와 함께".to_string(),
            "Oh my love".to_string(),
        ];
        let found = with_lines(candidate(233.0, plain, Some(synced))).expect("lyrics");
        assert_eq!(found.lines, sung);
        let timed = lyrics_from_candidate(&found, 234.0);
        assert_eq!(timed.lines, sung);
        let windows = timed.windows.unwrap_or_default();
        assert_eq!(windows.len(), 4);
        // The Korean line keeps the time its romanization was given.
        assert!((windows[0].start - 10.0).abs() < 1e-6);
        assert!((windows[0].end - 14.5).abs() < 1e-6);
        assert!((windows[3].start - 22.0).abs() < 1e-6);
    }

    #[test]
    fn pasted_lyrics_lose_the_romanization_under_each_line() {
        let typed = |text: &str| typed_lines(text.lines().map(String::from).collect());
        assert_eq!(
            typed("작은 새가 노래해\njageun saega noraehae\n\n창밖을 바라봐\nchangbakkeul barabwa\n다시 돌아와줘\ndasi dorawajwo\nOh my love"),
            ["작은 새가 노래해", "창밖을 바라봐", "다시 돌아와줘", "Oh my love"]
        );
        // English lines of the song itself stay.
        assert_eq!(
            typed("작은 새가 노래해\nI love you\n  창밖을 바라봐 \ncome back to me\n다시 돌아와줘"),
            ["작은 새가 노래해", "I love you", "창밖을 바라봐", "come back to me", "다시 돌아와줘"]
        );
    }

    #[test]
    fn lyrics_from_a_mac_keep_whole_syllables() {
        let apart: String = "작은 새가 노래해".nfd().collect();
        assert_eq!(typed_lines(vec![apart.clone()]), ["작은 새가 노래해"]);
        let timed = crate::lrc::parse_lrc(&format!("[00:01.00]{apart}")).expect("lrc");
        assert_eq!(timed.segments[0].text, "작은 새가 노래해");
    }

    #[test]
    fn synced_only_results_still_give_lines() {
        let found = with_lines(candidate(233.0, "", Some(SYNCED)));
        assert_eq!(
            found.map(|c| c.lines),
            Some(vec![
                "첫 줄".to_string(),
                "둘째 줄".to_string(),
                "셋째 줄".to_string()
            ])
        );
    }

    #[test]
    fn lyrics_file_cut_short_is_not_reused() {
        let dir = std::env::temp_dir().join(format!("ng-lyrics-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let whole = dir.join("whole_lyrics.json");
        let cut = dir.join("cut_lyrics.json");
        std::fs::write(&whole, "{\"lines\":[\"첫 줄\"]}").expect("whole file");
        std::fs::write(&cut, "{\"lines\":[\"첫").expect("cut file");
        let empty = dir.join("empty_lyrics.json");
        std::fs::write(&empty, "").expect("empty file");

        let readable = (
            lyrics_file_readable(&whole),
            lyrics_file_readable(&cut),
            lyrics_file_readable(&empty),
        );
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(readable, (true, false, false));
    }

    #[test]
    fn results_without_lyrics_are_dropped() {
        assert!(with_lines(candidate(233.0, "  \n", Some(" "))).is_none());
    }

    #[test]
    fn timing_names_tj_lrc_windows_or_ai() {
        let dir = std::env::temp_dir().join(format!("ng-timing-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let windowed = dir.join("windowed.json");
        let plain = dir.join("plain.json");
        std::fs::write(
            &windowed,
            r#"{"lines":["a"],"windows":[{"start":1.0,"end":2.0}]}"#,
        )
        .expect("write");
        std::fs::write(&plain, r#"{"lines":["a"]}"#).expect("write");
        let missing = dir.join("missing.json");
        let lyrics = serde_json::json!({"source": "lyrics"});
        let tj = serde_json::json!({"source": "lyrics", "timing": "tj"});
        let found = (
            timing_of(&tj, &windowed),
            timing_of(&lyrics, &windowed),
            timing_of(&lyrics, &plain),
            timing_of(&lyrics, &missing),
            timing_of(&serde_json::json!({"source": "lrc"}), &windowed),
            timing_of(&serde_json::json!({}), &plain),
        );
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(
            found,
            (
                Some("tj"),
                Some("lrc_sync"),
                Some("ai"),
                Some("ai"),
                None,
                None
            )
        );
    }

    #[test]
    fn recorded_timing_wins_over_the_lyrics_file() {
        let dir = std::env::temp_dir().join(format!("ng-timing-rec-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let windowed = dir.join("windowed.json");
        let plain = dir.join("plain.json");
        std::fs::write(
            &windowed,
            r#"{"lines":["a"],"windows":[{"start":1.0,"end":2.0}]}"#,
        )
        .expect("write");
        std::fs::write(&plain, r#"{"lines":["a"]}"#).expect("write");
        let with = |timing: &str| serde_json::json!({"source": "lyrics", "timing": timing});
        let found = (
            // LRC windows rejected by the analyzer: the whole song was aligned.
            timing_of(&with("ai"), &windowed),
            timing_of(&with("lrc_sync"), &windowed),
            timing_of(&with("lrc_sync"), &plain),
            timing_of(&with("tj"), &plain),
            // An unknown value from a newer analyzer falls back to the guess.
            timing_of(&with("something_new"), &windowed),
            timing_of(
                &serde_json::json!({"source": "generated", "timing": "ai"}),
                &plain,
            ),
        );
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(
            found,
            (
                Some("ai"),
                Some("lrc_sync"),
                Some("lrc_sync"),
                Some("tj"),
                Some("lrc_sync"),
                None
            )
        );
    }
}

#[cfg(test)]
mod lrclib_json_tests {
    use super::{LrclibCandidate, with_lines};

    /// A search answer as LRCLIB sends it: an instrumental entry carries
    /// `null` lyrics, and must not make the whole answer unreadable.
    const SEARCH_ANSWER: &str = r#"[
        {"id": 11, "name": "좋은 날 (Inst.)", "trackName": "좋은 날 (Inst.)",
         "artistName": "IU", "albumName": "Real", "duration": 233.0,
         "instrumental": true, "plainLyrics": null, "syncedLyrics": null},
        {"id": 12, "name": "좋은 날", "trackName": "좋은 날", "artistName": "IU",
         "albumName": null, "duration": 233,
         "instrumental": false, "plainLyrics": "어쩜 이렇게 하늘은\r\n더 파란 건지",
         "syncedLyrics": "[00:10.00]어쩜 이렇게 하늘은\n[00:14.00]더 파란 건지\n"}
    ]"#;

    #[test]
    fn only_passing_network_errors_are_sent_again() {
        use super::worth_retrying;
        assert!(worth_retrying(&ureq::Error::StatusCode(503)));
        assert!(worth_retrying(&ureq::Error::ConnectionFailed));
        assert!(worth_retrying(&ureq::Error::Io(std::io::Error::from(
            std::io::ErrorKind::ConnectionReset
        ))));
        // A body cut off mid-answer.
        let cut = serde_json::from_str::<Vec<LrclibCandidate>>(r#"[{"id": 1, "trackN"#)
            .expect_err("cut answer");
        assert!(worth_retrying(&ureq::Error::Json(cut)));
        // Refused, or not LRCLIB's answer at all: no repeat.
        assert!(!worth_retrying(&ureq::Error::StatusCode(429)));
        assert!(!worth_retrying(&ureq::Error::StatusCode(404)));
        assert!(!worth_retrying(&ureq::Error::HostNotFound));
        let html = serde_json::from_str::<Vec<LrclibCandidate>>("<html>").expect_err("not json");
        assert!(!worth_retrying(&ureq::Error::Json(html)));
    }

    #[test]
    fn null_lyrics_of_an_instrumental_do_not_break_the_search() {
        let parsed: Vec<LrclibCandidate> =
            serde_json::from_str(SEARCH_ANSWER).expect("LRCLIB answer parses");
        assert_eq!(parsed.len(), 2);
        let with: Vec<LrclibCandidate> = parsed.into_iter().filter_map(with_lines).collect();
        assert_eq!(with.len(), 1);
        assert_eq!(with[0].track_name, "좋은 날");
        assert_eq!(with[0].lines, vec!["어쩜 이렇게 하늘은", "더 파란 건지"]);
        assert!(with[0].synced_lyrics.is_some());
    }
}

#[cfg(test)]
mod lrclib_offline_tests {
    use std::time::Duration;

    use super::{LrclibCandidate, candidates_of, lrclib_results_with};
    use crate::song::Song;

    fn song() -> Song {
        serde_json::from_value(serde_json::json!({
            "path": "/music/좋은 날.mp3",
            "file_hash": "offline",
            "title": "좋은 날",
            "artist": "아이유",
            "album": "Real",
            "duration_secs": 233.0,
            "album_art_path": null,
            "is_analyzed": false,
            "language": null,
            "is_video": false,
        }))
        .expect("song")
    }

    fn found() -> Vec<LrclibCandidate> {
        serde_json::from_str(
            r#"[{"id": 12, "trackName": "좋은 날", "artistName": "아이유",
                 "albumName": "Real", "duration": 233,
                 "plainLyrics": "어쩜 이렇게 하늘은\n더 파란 건지"}]"#,
        )
        .expect("answer")
    }

    #[test]
    fn no_connection_is_not_reported_as_no_lyrics() {
        let mut calls = 0;
        let results = lrclib_results_with(
            &song(),
            |_| {
                calls += 1;
                Err(true)
            },
            Duration::ZERO,
        );
        // Sent once more, then the remaining searches are not tried.
        assert_eq!(calls, 2);
        assert!(results.failed);
        assert!(candidates_of(results).is_err());
    }

    #[test]
    fn a_lookup_that_got_answers_is_not_an_error() {
        let results = lrclib_results_with(&song(), |_| Ok(Vec::new()), Duration::ZERO);
        assert!(!results.failed);
        assert_eq!(candidates_of(results).expect("answered").len(), 0);

        // Found before the connection dropped: show what was found.
        let mut first = true;
        let results = lrclib_results_with(
            &song(),
            |_| {
                if std::mem::take(&mut first) {
                    Ok(found())
                } else {
                    Err(false)
                }
            },
            Duration::ZERO,
        );
        assert_eq!(candidates_of(results).expect("partial").len(), 1);
    }
}

#[cfg(test)]
mod other_source_tests {
    use std::time::Duration;

    use super::{LrclibCandidate, OtherSource, lyrics_results_with};
    use crate::lyrics_netease::{NeteaseSong, parse_search};
    use crate::song::Song;

    fn song(artist: &str) -> Song {
        serde_json::from_value(serde_json::json!({
            "path": "/music/좋은 날.mp3",
            "file_hash": "other",
            "title": "좋은 날",
            "artist": artist,
            "album": "",
            "duration_secs": 234.0,
            "album_art_path": null,
            "is_analyzed": false,
            "language": null,
            "is_video": false,
        }))
        .expect("song")
    }

    /// LRCLIB, which only knows the song by its English name.
    fn lrclib(params: &[(&'static str, String)]) -> Result<Vec<LrclibCandidate>, bool> {
        let track = params
            .iter()
            .find(|(k, _)| *k == "track_name")
            .map(|(_, v)| v.as_str());
        if track == Some("Good Day") {
            return Ok(serde_json::from_str(
                r#"[{"id": 40, "trackName": "Good Day", "artistName": "IU",
                     "albumName": "Real", "duration": 234,
                     "syncedLyrics": "[00:10.00]어쩜 이렇게 하늘은\n[00:14.00]더 파란 건지\n"}]"#,
            )
            .expect("answer"));
        }
        Ok(Vec::new())
    }

    struct FakeNetease {
        lyrics: Option<&'static str>,
        searches: Vec<String>,
        fetched: Vec<i64>,
    }

    impl OtherSource for FakeNetease {
        fn search(&mut self, text: &str) -> Result<Vec<NeteaseSong>, ()> {
            self.searches.push(text.to_string());
            parse_search(
                r#"{"code": 200, "result": {"songs": [
                    {"id": 5300112, "name": "좋은 날", "artists": [{"name": "IU"}],
                     "album": {"name": "Real"}, "duration": 233960, "alias": ["Good Day"]},
                    {"id": 9, "name": "좋은 날", "artists": [{"name": "다른 가수"}],
                     "album": {"name": "X"}, "duration": 190000, "alias": []}
                ]}}"#,
            )
        }

        fn lyrics(&mut self, id: i64) -> Result<Option<String>, ()> {
            self.fetched.push(id);
            Ok(self.lyrics.map(str::to_string))
        }
    }

    #[test]
    fn korean_artist_name_finds_the_english_tag_on_lrclib() {
        // "아이유" on the file, "IU" on LRCLIB under the Korean title.
        let mut other = FakeNetease {
            lyrics: None,
            searches: Vec::new(),
            fetched: Vec::new(),
        };
        let results = lyrics_results_with(
            &song("아이유"),
            |params| {
                let artist = params.iter().find(|(k, _)| *k == "artist_name");
                if artist.is_some_and(|(_, v)| v == "IU") {
                    return Ok(serde_json::from_str(
                        r#"[{"id": 41, "trackName": "좋은 날", "artistName": "IU",
                             "duration": 234, "plainLyrics": "어쩜 이렇게 하늘은"}]"#,
                    )
                    .expect("answer"));
                }
                Ok(Vec::new())
            },
            &mut other,
            Duration::ZERO,
        );
        let pick = results.auto_pick.expect("picked");
        assert_eq!(results.matches[pick].artist_name, "IU");
        assert_eq!(results.matches[pick].source, "LRCLIB");
        assert!(other.searches.is_empty(), "LRCLIB was enough");
    }

    #[test]
    fn the_other_site_lyrics_are_taken_when_lrclib_has_none() {
        let mut other = FakeNetease {
            lyrics: Some("[00:10.00]어쩜 이렇게 하늘은\n[00:14.00]더 파란 건지\n"),
            searches: Vec::new(),
            fetched: Vec::new(),
        };
        let results = lyrics_results_with(
            &song("아이유"),
            |_| Ok(Vec::new()),
            &mut other,
            Duration::ZERO,
        );
        let pick = results.auto_pick.expect("picked");
        assert_eq!(results.matches[pick].source, "NetEase");
        assert_eq!(results.matches[pick].track_name, "좋은 날");
        assert_eq!(results.matches[pick].lines.len(), 2);
        assert_eq!(other.searches[0], "아이유 좋은 날");
        // Only the matching song's lyrics are fetched.
        assert_eq!(other.fetched, vec![5300112]);
        // The other singer's "좋은 날" is not this song.
        assert!(results.matches.iter().all(|c| c.artist_name == "IU"));
    }

    #[test]
    fn lrclib_is_searched_again_by_the_english_name() {
        let mut other = FakeNetease {
            lyrics: None,
            searches: Vec::new(),
            fetched: Vec::new(),
        };
        let results = lyrics_results_with(&song("아이유"), lrclib, &mut other, Duration::ZERO);
        let pick = results.auto_pick.expect("picked");
        assert_eq!(results.matches[pick].track_name, "Good Day");
        assert_eq!(results.matches[pick].source, "LRCLIB");
        assert!(!results.failed);
    }

    #[test]
    fn another_singers_song_under_the_english_name_is_not_taken() {
        // NetEase knows the song but has no lyrics for it; LRCLIB has no
        // "Good Day" by IU, only another band's song of that name and length.
        let mut other = FakeNetease {
            lyrics: None,
            searches: Vec::new(),
            fetched: Vec::new(),
        };
        let results = lyrics_results_with(
            &song("아이유"),
            |params| {
                if params.len() == 1 && params[0] == ("track_name", "Good Day".to_string()) {
                    return Ok(serde_json::from_str(
                        r#"[{"id": 77, "trackName": "Good Day", "artistName": "Other Band",
                             "duration": 233,
                             "syncedLyrics": "[00:10.00]Woke up this morning\n[00:14.00]Sun\n"}]"#,
                    )
                    .expect("answer"));
                }
                Ok(Vec::new())
            },
            &mut other,
            Duration::ZERO,
        );
        assert_eq!(results.auto_pick, None);
        assert!(results.matches.is_empty());
        // Still listed in the editor among the other results.
        assert_eq!(results.others.len(), 1);
    }

    /// NetEase answering every search with `songs` and the same lyrics
    /// for each.
    struct ListedNetease {
        songs: &'static str,
        fetched: Vec<i64>,
    }

    impl OtherSource for ListedNetease {
        fn search(&mut self, _text: &str) -> Result<Vec<NeteaseSong>, ()> {
            parse_search(self.songs)
        }

        fn lyrics(&mut self, id: i64) -> Result<Option<String>, ()> {
            self.fetched.push(id);
            Ok(Some(
                "[00:20.00]보고 싶다 이렇게 말하니까\n[00:25.00]더 보고 싶다\n".to_string(),
            ))
        }
    }

    fn spring_day() -> Song {
        serde_json::from_value(serde_json::json!({
            "path": "/music/봄날.mp3",
            "file_hash": "spring",
            "title": "봄날",
            "artist": "방탄소년단",
            "album": "",
            "duration_secs": 274.0,
            "album_art_path": null,
            "is_analyzed": false,
            "language": null,
            "is_video": false,
        }))
        .expect("song")
    }

    #[test]
    fn other_singers_songs_of_the_same_name_are_never_taken() {
        // NetEase's search for "봄날" lists other singers' "봄날" and a
        // Chinese cover at the song's length, but not BTS's own entry.
        let mut other = ListedNetease {
            songs: r#"{"code": 200, "result": {"songs": [
                {"id": 1, "name": "봄날", "artists": [{"name": "벤"}],
                 "album": {"name": "봄날"}, "duration": 275000, "alias": ["Spring Day"]},
                {"id": 2, "name": "봄날 (中文版)", "artists": [{"name": "小歌手"}],
                 "album": {"name": "翻唱"}, "duration": 274000},
                {"id": 3, "name": "봄날", "artists": [{"name": "이찬원"}, {"name": "영탁"}],
                 "album": {"name": "트롯"}, "duration": 273500}
            ]}}"#,
            fetched: Vec::new(),
        };
        let mut lrclib_searches = Vec::new();
        let results = lyrics_results_with(
            &spring_day(),
            |params| {
                lrclib_searches.push(params.to_vec());
                Ok(Vec::new())
            },
            &mut other,
            Duration::ZERO,
        );
        assert_eq!(results.auto_pick, None);
        // Listed in the editor all the same.
        assert!(!results.matches.is_empty());
        // LRCLIB is not searched again by another singer's names.
        assert!(
            lrclib_searches
                .iter()
                .all(|p| !p.iter().any(|(_, v)| v == "Spring Day" || v == "벤"))
        );

        // With BTS's own entry among them, that one is taken.
        let mut other = ListedNetease {
            songs: r#"{"code": 200, "result": {"songs": [
                {"id": 1, "name": "봄날", "artists": [{"name": "벤"}],
                 "album": {"name": "봄날"}, "duration": 275000},
                {"id": 4, "name": "봄날", "artists": [{"name": "BTS"}],
                 "album": {"name": "YOU NEVER WALK ALONE"}, "duration": 274200,
                 "alias": ["Spring Day"]}
            ]}}"#,
            fetched: Vec::new(),
        };
        let results = lyrics_results_with(
            &spring_day(),
            |_| Ok(Vec::new()),
            &mut other,
            Duration::ZERO,
        );
        let pick = results.auto_pick.expect("picked");
        assert_eq!(results.matches[pick].artist_name, "BTS");
        assert_eq!(results.matches[pick].id, Some(4));
    }

    #[test]
    fn lrclib_offline_but_the_other_site_answers() {
        let mut other = FakeNetease {
            lyrics: Some("[00:10.00]어쩜 이렇게 하늘은\n"),
            searches: Vec::new(),
            fetched: Vec::new(),
        };
        let results = lyrics_results_with(&song("IU"), |_| Err(false), &mut other, Duration::ZERO);
        assert!(!results.failed);
        assert!(results.auto_pick.is_some());
    }
}

#[cfg(test)]
#[path = "lyrics_lookup_tests.rs"]
mod lookup_tests;

#[cfg(test)]
mod fuller_copy_tests {
    use super::{LrclibCandidate, fuller_copy, with_lines};

    fn entry(title: &str, stamps: &[(u32, &str)]) -> LrclibCandidate {
        let synced: Vec<String> = stamps
            .iter()
            .map(|(secs, line)| format!("[{:02}:{:02}.00]{line}", secs / 60, secs % 60))
            .collect();
        let candidate = serde_json::from_value(serde_json::json!({
            "trackName": title, "artistName": "가수", "duration": 200,
            "syncedLyrics": synced.join("\n"), "plainLyrics": "",
        }))
        .expect("entry");
        with_lines(candidate).expect("lyrics")
    }

    const VERSE: [(u32, &str); 4] = [
        (20, "하나 둘 셋"),
        (23, "넷 다섯 여섯"),
        (32, "일곱 여덟"),
        (38, "아홉 그리고 열"),
    ];

    #[test]
    fn lyrics_that_stop_halfway_give_way_to_the_copy_that_goes_on() {
        let half = entry("숫자", &VERSE);
        // The same lines run together, a little earlier, and the rest.
        let whole = entry(
            "가수 - 숫자",
            &[(19, "하나 둘 셋 넷 다섯 여섯"), (31, "일곱 여덟"), (37, "아홉 그리고 열"), (120, "다시 하나 둘"), (126, "끝")],
        );
        assert_eq!(fuller_copy(&[half.clone(), whole.clone()], 0, 201.0), 1);
        assert_eq!(fuller_copy(&[whole, half], 0, 201.0), 0);
    }

    #[test]
    fn a_translated_an_other_or_a_shifted_text_is_not_a_copy() {
        let half = entry("숫자", &VERSE);
        let mut translated: Vec<(u32, &str)> = Vec::new();
        for (secs, line) in VERSE {
            translated.extend([(secs, line), (secs + 2, "one two three four five")]);
        }
        translated.push((120, "the end"));
        let other = [(20, "전혀 다른 노래"), (30, "다른 가사"), (120, "끝")];
        let shifted: Vec<(u32, &str)> = VERSE.iter().map(|(s, l)| (s + 12, *l)).chain([(120, "끝")]).collect();
        for longer in [&translated[..], &other[..], &shifted[..]] {
            assert_eq!(fuller_copy(&[half.clone(), entry("숫자", longer)], 0, 201.0), 0);
        }
    }
}
