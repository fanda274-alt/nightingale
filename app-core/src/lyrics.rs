use std::collections::HashSet;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use tracing::{info, warn};
use ts_rs::TS;

use crate::analyzer::{
    enqueue_one, is_usdx_song, mark_stems_only, prepare_no_stems, update_song_analyzed,
    when_not_analyzing,
};
use crate::cache::CacheDir;
use crate::library_db;
use crate::lrc::{self, ParsedLrc};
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
}

/// LRCLIB sends `null` for the lyrics of an instrumental entry (and may for
/// other missing fields); read it as the field's default, or one such entry
/// would make the whole search answer unreadable.
fn null_as_default<'de, D, T>(deserializer: D) -> Result<T, D::Error>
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
/// The whole lookup for one song stops after this long, so a slow or broken
/// connection never holds up analysis; the song then falls back to transcription.
const LRCLIB_LOOKUP_BUDGET: std::time::Duration = std::time::Duration::from_secs(20);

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
    lrclib_search_once(agent, params).ok()
}

/// `Err` when the request itself failed (no connection, timeout, bad reply),
/// so the caller can stop instead of sending the remaining searches; `true`
/// when sending it again may help ([`worth_retrying`]).
fn lrclib_search_once(
    agent: &ureq::Agent,
    params: &[(&'static str, String)],
) -> Result<Vec<LrclibCandidate>, bool> {
    let query: Vec<String> = params
        .iter()
        .map(|(key, value)| format!("{key}={}", urlencoding::encode(value)))
        .collect();
    let url = format!("https://lrclib.net/api/search?{}", query.join("&"));
    let resp = match agent
        .get(&url)
        .header("User-Agent", "Nightingale/1.0")
        .call()
    {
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
        .filter(|l| !l.is_empty())
        .collect();
    if r.lines.is_empty()
        && let Some(parsed) = r
            .synced_lyrics
            .as_deref()
            .and_then(|s| lrc::parse_lrc(s).ok())
    {
        r.lines = parsed
            .segments
            .into_iter()
            .map(|segment| segment.text.trim().to_string())
            .filter(|l| !l.is_empty())
            .collect();
    }
    (!r.lines.is_empty()).then_some(r)
}

fn lrclib_results(song: &Song) -> LrclibResults {
    let config = ureq::Agent::config_builder()
        .timeout_global(Some(LRCLIB_REQUEST_TIMEOUT))
        .build();
    let agent = ureq::Agent::new_with_config(config);
    lrclib_results_with(
        song,
        |params| lrclib_search_once(&agent, params),
        LRCLIB_RETRY_PAUSE,
    )
}

/// [`lrclib_results`] with `search` sending one LRCLIB search
/// ([`lrclib_search_once`]) and `retry_pause` before its one repeat.
fn lrclib_results_with(
    song: &Song,
    mut search: impl FnMut(&[(&'static str, String)]) -> Result<Vec<LrclibCandidate>, bool>,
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
    let mut seen = HashSet::new();
    let mut scored: Vec<(i64, bool, LrclibCandidate)> = Vec::new();
    // One passing network error is sent again once per lookup; a song whose
    // lookup failed is transcribed for good, so one Wi-Fi drop should not
    // decide that, but a dead connection is not hammered either.
    let mut retried = false;

    for params in lyrics_search::search_plan(&query) {
        if started.elapsed() >= LRCLIB_LOOKUP_BUDGET {
            warn!("[lrclib] Lookup took too long; giving up on the remaining searches");
            results.failed = true;
            break;
        }
        let found = match search(&params) {
            Ok(found) => found,
            Err(true)
                if !retried
                    && started.elapsed() + retry_pause + LRCLIB_REQUEST_TIMEOUT
                        <= LRCLIB_LOOKUP_BUDGET =>
            {
                retried = true;
                std::thread::sleep(retry_pause);
                info!("[lrclib] Sending the search again");
                match search(&params) {
                    Ok(found) => found,
                    Err(_) => {
                        results.failed = true;
                        break;
                    }
                }
            }
            Err(_) => {
                results.failed = true;
                break;
            }
        };
        info!(
            "[lrclib] Search {params:?} returned {} results",
            found.len()
        );
        for candidate in found.into_iter().filter_map(with_lines) {
            let key = candidate.id.map_or_else(
                || {
                    format!(
                        "{}|{}|{}",
                        candidate.track_name, candidate.artist_name, candidate.duration_secs
                    )
                },
                |id| id.to_string(),
            );
            if !seen.insert(key) {
                continue;
            }
            let found = Found {
                track: &candidate.track_name,
                artist: &candidate.artist_name,
                album: &candidate.album_name,
                duration_secs: candidate.duration_secs,
                has_synced: candidate.synced_lyrics.is_some(),
            };
            match lyrics_search::score(&query, &found) {
                Some(score) => {
                    let sure = lyrics_search::auto_pick_ok(&query, &found);
                    scored.push((score, sure, candidate));
                }
                None => results.others.push(candidate),
            }
        }
        if scored
            .iter()
            .any(|(score, sure, _)| *sure && *score <= GOOD_ENOUGH)
        {
            break;
        }
    }

    scored.sort_by_key(|(score, _, _)| *score);
    results.auto_pick = scored.iter().position(|(_, sure, _)| *sure);
    results.matches = scored.into_iter().map(|(_, _, c)| c).collect();
    results
        .others
        .sort_by_key(|c| ((c.duration_secs - song.duration_secs).abs() * 10.0).round() as i64);
    info!(
        "[lrclib] {} matching results, {} others",
        results.matches.len(),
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

pub fn save_lyrics_and_realign(file_hash: &str, lines: Vec<String>) -> Result<(), String> {
    if is_usdx_song(file_hash) {
        return Err("Cannot edit lyrics for USDX songs".to_string());
    }

    let normalized: Vec<String> = lines
        .into_iter()
        .map(|l| l.trim().to_string())
        .filter(|l| !l.is_empty())
        .collect();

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
    write_lyrics_json(&cache, file_hash, lyrics)
        .map_err(|e| format!("Failed to write lyrics file: {e}"))?;

    // A running analysis of the song would write its old result over this.
    when_not_analyzing(file_hash, |file_hash| {
        let cache = CacheDir::new();
        let previous_language = library_db::load_song_by_hash(file_hash)
            .ok()
            .flatten()
            .and_then(|song| song.language);
        let _ = std::fs::remove_file(cache.transcript_path(file_hash));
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

    let Some(song) = library_db::load_song_by_hash(file_hash).ok().flatten() else {
        return Err("Song not found".to_string());
    };

    let cache = CacheDir::new();
    cache.delete_transcript_variants(file_hash);
    let _ = std::fs::remove_file(cache.lyrics_path(file_hash));

    let language = song.language.clone();

    if separate_stems {
        let value = build_lrc_transcript(&parsed, language.as_deref(), None, 1.0, false);
        write_transcript_json(&cache, file_hash, &value)
            .map_err(|e| format!("Failed to write transcript: {e}"))?;
        // Stays not-analyzed until stem separation finishes.
        update_song_analyzed(file_hash, false, language, None, None, None);
        mark_stems_only(file_hash);
        enqueue_one(file_hash);
    } else {
        let value = build_lrc_transcript(&parsed, language.as_deref(), None, 1.0, true);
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

/// Lyrics to register for a fetched result: its line timings become alignment
/// windows only when the entry is as long as the file.
fn lyrics_from_candidate(candidate: &LrclibCandidate, song_duration_secs: f64) -> LyricsFile {
    let timed = candidate
        .synced_lyrics
        .as_deref()
        .filter(|_| lyrics_search::windows_fit(candidate.duration_secs, song_duration_secs))
        .and_then(|text| lrc::parse_lrc(text).ok())
        .map(|parsed| {
            parsed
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
                .unzip::<_, _, Vec<_>, Vec<_>>()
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

fn lyrics_file_readable(path: &Path) -> bool {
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

/// Register the song's lyrics before alignment: an existing lyrics file (typed
/// or pasted in the editor) wins, otherwise the best LRCLIB match is saved.
/// `None` sends the song to speech recognition instead.
pub(crate) fn fetch_lrclib_lyrics(song: &Song, cache: &CacheDir) -> Option<PathBuf> {
    let existing = cache.lyrics_path(&song.file_hash);
    if existing.is_file() {
        if lyrics_file_readable(&existing) {
            info!(
                "[lrclib] Using existing lyrics file at {}",
                existing.display()
            );
            return Some(existing);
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
    let Some(pick) = results
        .auto_pick
        .and_then(|index| results.matches.into_iter().nth(index))
    else {
        info!("[lrclib] No matching lyrics found; the vocals will be transcribed instead");
        return None;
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
            Some(out)
        }
        Err(e) => {
            warn!("[lrclib] Failed to write lyrics: {e}");
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{
        LrclibCandidate, lyrics_file_readable, lyrics_from_candidate, timing_of, with_lines,
    };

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
        }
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
    fn different_length_uses_text_only() {
        let found = with_lines(candidate(233.0, "첫 줄\n둘째 줄\n셋째 줄", Some(SYNCED)));
        let lyrics = found.map(|c| lyrics_from_candidate(&c, 290.0));
        assert!(lyrics.as_ref().is_some_and(|l| l.windows.is_none()));
        assert_eq!(lyrics.map(|l| l.lines.len()), Some(3));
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
