use std::{
    path::{Path, PathBuf},
    process::Stdio,
};

use lofty::{
    file::{AudioFile, TaggedFileExt},
    tag::Accessor,
};
use serde::{Deserialize, Serialize};
use ts_rs::TS;
use unicode_normalization::UnicodeNormalization;

use blake3::Hasher;
use std::{fs::File, io::Read};

use crate::{cache::CacheDir, error::NightingaleError, usdx::UsdxBundle};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS)]
#[ts(export)]
pub enum TranscriptSource {
    Lyrics,
    Generated,
    Usdx,
    /// Timing came directly from a provided LRC / Enhanced LRC file (no AI
    /// transcription or alignment).
    Lrc,
    /// A karaoke video with its lyrics drawn into the picture: no timed lyrics,
    /// no stems and no scoring; it plays over its own backing track.
    Karaoke,
}

/// Where the bytes for a song actually live. `LocalFile` means `Song.path` is the
/// real source-of-truth on disk; the remote variants (`Jellyfin`, `Navidrome`,
/// `Plex`) mean `Song.path` is a placeholder inside `cache/sources/` that the source
/// adapter will materialise on demand.
///
/// The server's base URL deliberately does NOT live on the origin: it lives on
/// the active `AppConfig.library_source` and would otherwise go stale the next
/// time the user reconnects to a different host.
#[derive(Debug, Clone, Serialize, Deserialize, TS, PartialEq, Eq)]
#[serde(tag = "kind", rename_all = "snake_case")]
#[ts(export)]
pub enum SongOrigin {
    LocalFile,
    Jellyfin {
        item_id: String,
        #[serde(default)]
        container: Option<String>,
        /// Jellyfin's `ImageTags.Primary` for this item, captured at scan
        /// time. We re-fetch the cover only when this value changes.
        #[serde(default)]
        cover_tag: Option<String>,
    },
    Navidrome {
        item_id: String,
        #[serde(default)]
        container: Option<String>,
        /// Subsonic `coverArt` id for this song, captured at scan time. We
        /// re-fetch the cover only when this value changes.
        #[serde(default)]
        cover_tag: Option<String>,
    },
    Plex {
        item_id: String,
        /// Server-relative original-media part key. Keeping it relative lets
        /// the backend authenticate without exposing a token-bearing URL.
        part_key: String,
        #[serde(default)]
        container: Option<String>,
        /// Server-relative Plex thumb path used for cover invalidation.
        #[serde(default)]
        cover_tag: Option<String>,
    },
}

pub(crate) fn default_origin() -> SongOrigin {
    SongOrigin::LocalFile
}

impl SongOrigin {
    /// Mutable handle to the `cover_tag` slot on any remote-origin variant.
    /// `library_db::remote::refresh_remote_cover_for_item` uses this to clear
    /// the stored tag when the upstream cover disappears, without needing to
    /// know which remote source it's dealing with.
    pub fn cover_tag_mut(&mut self) -> Option<&mut Option<String>> {
        match self {
            Self::LocalFile => None,
            Self::Jellyfin { cover_tag, .. }
            | Self::Navidrome { cover_tag, .. }
            | Self::Plex { cover_tag, .. } => Some(cover_tag),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[ts(export)]
pub struct Song {
    pub path: PathBuf,
    pub file_hash: String,
    /// Configured source entry this row came from. Older libraries have
    /// `None`; startup backfills it from the migrated single-source config.
    #[serde(default)]
    pub source_id: Option<String>,
    pub title: String,
    pub artist: String,
    pub album: String,
    #[serde(default)]
    pub genre: Option<String>,
    pub duration_secs: f64,
    pub album_art_path: Option<PathBuf>,
    pub is_analyzed: bool,
    pub language: Option<String>,
    #[serde(default)]
    pub transcript_source: Option<TranscriptSource>,
    #[serde(default)]
    pub key: Option<String>,
    #[serde(default)]
    pub override_key: Option<String>,
    #[serde(default = "default_tempo")]
    pub tempo: f64,
    #[serde(default)]
    pub key_offset: i32,
    pub is_video: bool,
    #[serde(default)]
    pub usdx: Option<UsdxBundle>,
    #[serde(default = "default_origin")]
    pub origin: SongOrigin,
    /// True when the song was made playable from provided LRC without stem
    /// separation: playback uses the original mix and the guide control is
    /// hidden. Defaults to `false` for stem-separated songs.
    #[serde(default)]
    pub no_stems: bool,
    /// Title and artist are swapped against what the file or server says, at
    /// the user's request.
    #[serde(default)]
    pub names_swapped: bool,
}

fn default_tempo() -> f64 {
    1.0
}

#[derive(Debug, Clone)]
pub(crate) struct TranscriptMetaInfo {
    pub source: TranscriptSource,
    pub language: Option<String>,
    pub key: Option<String>,
    pub tempo: f64,
    pub no_stems: bool,
}

/// File-derived fields -- everything `Song::from_path` reads straight from
/// the audio file itself (tags + sidecar), as opposed to analysis-derived
/// fields (key, tempo, transcript_source, ...) which live in the cache and
/// are untouched by a metadata refresh.
struct FileDerivedFields {
    title: String,
    artist: String,
    album: String,
    genre: Option<String>,
    duration_secs: f64,
    album_art_path: Option<PathBuf>,
}

fn try_read_file_derived_fields(
    path: &Path,
    is_video: bool,
    cache: &CacheDir,
) -> Result<FileDerivedFields, NightingaleError> {
    let (mut title, mut artist, mut album, genre, duration_secs, cover_bytes) = if is_video {
        read_video_metadata(path)?
    } else {
        read_metadata(path)?
    };
    let genre = if genre.is_empty() { None } else { Some(genre) };

    if title.is_empty() {
        title = title_from_file_name(path);
    }
    if artist.is_empty() {
        artist = "Unknown Artist".to_string();
    }
    if album.is_empty() {
        album = "Unknown Album".to_string();
    }

    // Content-addressed: writes only if a cover with this exact hash isn't
    // already cached, so a refresh after the physical cover file was
    // deleted (but the DB row still references its path) re-materializes
    // it, while re-reading an unchanged embedded cover is a no-op write.
    let album_art_path = cover_bytes
        .map(|bytes| cache.store_cover(&bytes))
        .transpose()?;

    Ok(FileDerivedFields {
        title,
        artist,
        album,
        genre,
        duration_secs,
        album_art_path,
    })
}

/// The file name without its extension, composed (NFC). Files copied from a
/// Mac keep decomposed Hangul names (NFD); used as a title as-is they sorted
/// before every other Korean title, split into loose jamo in some fonts and
/// never equalled the same title typed or tagged in NFC.
fn title_from_file_name(path: &Path) -> String {
    path.file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("Unknown")
        .nfc()
        .collect()
}

/// Whether a video's file name is its title tag plus the number that keeps two
/// files apart ("봄날 (2)" for another singer's "봄날").
fn is_numbered_copy(file_title: &str, tag: &str) -> bool {
    let tag: String = tag.trim().nfc().collect();
    !tag.is_empty()
        && file_title
            .strip_prefix(tag.as_str())
            .and_then(|rest| rest.strip_prefix(" ("))
            .and_then(|rest| rest.strip_suffix(')'))
            .is_some_and(|number| number.parse::<u32>().is_ok())
}

fn read_file_derived_fields(path: &Path, is_video: bool, cache: &CacheDir) -> FileDerivedFields {
    try_read_file_derived_fields(path, is_video, cache).unwrap_or_else(|_| FileDerivedFields {
        title: title_from_file_name(path),
        artist: "Unknown Artist".to_string(),
        album: "Unknown Album".to_string(),
        genre: None,
        duration_secs: 0.0,
        album_art_path: None,
    })
}

impl Song {
    /// Puts title and artist in the asked state; `false` when they already are.
    pub(crate) fn set_names_swapped(&mut self, swapped: bool) -> bool {
        if self.names_swapped == swapped {
            return false;
        }
        std::mem::swap(&mut self.title, &mut self.artist);
        self.names_swapped = swapped;
        true
    }

    /// Re-reads title/artist/album/duration/album art straight from
    /// `self.path`, overwriting the current values in place. Everything
    /// analysis-derived (key, tempo,
    /// transcript_source, is_analyzed, ...) is untouched -- this is a
    /// metadata-only refresh, not a reanalysis. Exists for the "Refresh
    /// metadata" action: unlike a rescan (which only ever runs this logic
    /// for brand-new paths, see `source::folder::scan`), it re-derives
    /// these fields for a song already in the library -- e.g. to
    /// re-materialize an album art cache file that was deleted outside the
    /// app, since `Song::from_path`'s cover write only fires for paths the
    /// scanner has never seen before.
    pub fn refresh_metadata(&mut self, cache: &CacheDir) -> Result<(), NightingaleError> {
        let FileDerivedFields {
            title,
            artist,
            album,
            genre,
            duration_secs,
            album_art_path,
        } = try_read_file_derived_fields(&self.path, self.is_video, cache)?;

        self.title = title;
        self.artist = artist;
        self.album = album;
        self.genre = genre;
        self.duration_secs = duration_secs;
        self.album_art_path = album_art_path;
        Ok(())
    }
}

pub(crate) fn compute_file_hash(path: &Path) -> Result<String, std::io::Error> {
    let mut file = File::open(path)?;
    let mut hasher = Hasher::new();
    let mut buf = [0u8; 8192];

    loop {
        let n = file.read(&mut buf)?;

        if n == 0 {
            break;
        }

        hasher.update(&buf[..n]);
    }

    Ok(hasher.finalize().to_hex()[..32].to_string())
}

pub(crate) fn build_song(
    path: &Path,
    cache: &CacheDir,
    is_video: bool,
) -> Result<Song, NightingaleError> {
    let file_hash = compute_file_hash(path)?;

    let is_analyzed = cache.transcript_exists(&file_hash);
    let (transcript_source, language, key, tempo, no_stems) = if is_analyzed {
        let meta = read_transcript_meta(cache, &file_hash);
        (
            Some(meta.source),
            meta.language,
            meta.key,
            meta.tempo,
            meta.no_stems,
        )
    } else {
        (None, None, None, default_tempo(), false)
    };

    let FileDerivedFields {
        title,
        artist,
        album,
        genre,
        duration_secs,
        album_art_path,
    } = read_file_derived_fields(path, is_video, cache);

    Ok(Song {
        path: path.to_path_buf(),
        file_hash,
        source_id: None,
        title,
        artist,
        album,
        genre,
        duration_secs,
        album_art_path,
        is_analyzed,
        language,
        transcript_source,
        key,
        override_key: None,
        tempo,
        key_offset: 0,
        is_video,
        usdx: None,
        origin: SongOrigin::LocalFile,
        no_stems,
        names_swapped: false,
    })
}

fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub(crate) struct NgeSongMeta {
    pub title: String,
    pub artist: String,
    pub album: String,
    pub duration_secs: f64,
    #[serde(default = "default_true")]
    pub is_analyzed: bool,
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub transcript_source: Option<TranscriptSource>,
    #[serde(default)]
    pub key: Option<String>,
    #[serde(default)]
    pub override_key: Option<String>,
    #[serde(default = "default_tempo")]
    pub tempo: f64,
    #[serde(default)]
    pub key_offset: i32,
    #[serde(default)]
    pub is_video: bool,
    #[serde(default)]
    pub no_stems: bool,
}

impl NgeSongMeta {
    pub(crate) fn from_song(song: &Song) -> Self {
        Self {
            title: song.title.clone(),
            artist: song.artist.clone(),
            album: song.album.clone(),
            duration_secs: song.duration_secs,
            is_analyzed: song.is_analyzed,
            language: song.language.clone(),
            transcript_source: song.transcript_source,
            key: song.key.clone(),
            override_key: song.override_key.clone(),
            tempo: song.tempo,
            key_offset: song.key_offset,
            is_video: song.is_video,
            no_stems: song.no_stems,
        }
    }
}

pub(crate) fn build_nge_song(path: &Path, cache: &CacheDir) -> Result<Song, NightingaleError> {
    let nge = crate::nge_format::NgeFile::open(path)?;
    nge.validate()?;
    let meta: NgeSongMeta = serde_json::from_value(nge.manifest.metadata.clone())?;
    let entry_count = |prefix: &str| {
        nge.manifest
            .entries
            .iter()
            .filter(|entry| entry.name.starts_with(prefix))
            .count()
    };

    if !meta.duration_secs.is_finite()
        || meta.duration_secs < 0.0
        || !meta.tempo.is_finite()
        || meta.tempo != 1.0
        || meta.override_key.is_some()
        || meta.key_offset != 0
    {
        return Err(NightingaleError::Other(
            "nge: invalid base song metadata".into(),
        ));
    }
    if (meta.no_stems && entry_count("audio.") != 1)
        || (!meta.no_stems && (entry_count("instrumental.") != 1 || entry_count("vocals.") != 1))
    {
        return Err(NightingaleError::Other(
            "nge: audio entries do not match the metadata".into(),
        ));
    }
    if meta.is_video && nge.manifest.entry("video.mp4").is_none() {
        return Err(NightingaleError::Other(
            "nge: video metadata requires video.mp4".into(),
        ));
    }
    if meta.is_analyzed {
        let transcript = nge.read_entry("transcript.json")?;
        serde_json::from_slice::<serde_json::Value>(&transcript)?;
    }

    Ok(Song {
        path: path.to_path_buf(),
        file_hash: compute_file_hash(path)?,
        source_id: None,
        title: meta.title,
        artist: meta.artist,
        album: meta.album,
        genre: None,
        duration_secs: meta.duration_secs,
        album_art_path: extract_nge_cover(&nge, cache),
        is_analyzed: meta.is_analyzed,
        language: meta.language,
        transcript_source: meta.transcript_source,
        key: meta.key,
        override_key: meta.override_key,
        tempo: meta.tempo,
        key_offset: meta.key_offset,
        is_video: meta.is_video,
        usdx: None,
        origin: SongOrigin::LocalFile,
        no_stems: meta.no_stems,
        names_swapped: false,
    })
}

fn extract_nge_cover(nge: &crate::nge_format::NgeFile, cache: &CacheDir) -> Option<PathBuf> {
    let name = nge
        .manifest
        .entries
        .iter()
        .find(|e| e.name.starts_with("cover."))
        .map(|e| e.name.clone())?;
    let bytes = nge.read_entry(&name).ok()?;
    cache.store_cover(&bytes).ok()
}

pub(crate) fn read_transcript_meta(cache: &CacheDir, hash: &str) -> TranscriptMetaInfo {
    try_read_transcript_meta(cache, hash).unwrap_or(TranscriptMetaInfo {
        source: TranscriptSource::Generated,
        language: None,
        key: None,
        tempo: default_tempo(),
        no_stems: false,
    })
}

/// `None` when the transcript is missing or not (yet) valid JSON — a
/// half-written file from another machine must not pass as an analysis.
pub(crate) fn try_read_transcript_meta(cache: &CacheDir, hash: &str) -> Option<TranscriptMetaInfo> {
    read_transcript_meta_at(&cache.transcript_path(hash))
}

pub(crate) fn read_transcript_meta_at(transcript: &Path) -> Option<TranscriptMetaInfo> {
    #[derive(serde::Deserialize)]
    struct TranscriptMeta {
        #[serde(default)]
        source: Option<String>,
        #[serde(default)]
        language: Option<String>,
        #[serde(default)]
        key: Option<String>,
        #[serde(default = "default_tempo")]
        tempo: f64,
        #[serde(default)]
        no_stems: bool,
    }
    let data = std::fs::read_to_string(transcript).ok()?;
    let parsed = serde_json::from_str::<TranscriptMeta>(&data).ok()?;
    let source = match parsed.source.as_deref() {
        Some("lyrics") => TranscriptSource::Lyrics,
        Some("usdx") => TranscriptSource::Usdx,
        Some("lrc") => TranscriptSource::Lrc,
        Some("karaoke") => TranscriptSource::Karaoke,
        _ => TranscriptSource::Generated,
    };
    Some(TranscriptMetaInfo {
        source,
        language: parsed.language,
        key: parsed.key,
        tempo: parsed.tempo,
        no_stems: parsed.no_stems,
    })
}

type MediaMetadata = (String, String, String, String, f64, Option<Vec<u8>>);

fn read_metadata(path: &Path) -> Result<MediaMetadata, NightingaleError> {
    let tagged = lofty::read_from_path(path)
        .map_err(|e| NightingaleError::Other(format!("failed reading {}: {e}", path.display())))?;

    let properties = tagged.properties();
    let duration_secs = properties.duration().as_secs_f64();

    let tag = match tagged.primary_tag().or_else(|| tagged.first_tag()) {
        Some(t) => t,
        None => {
            return Ok((
                String::new(),
                String::new(),
                String::new(),
                String::new(),
                duration_secs,
                None,
            ));
        }
    };

    let is_id3 = matches!(
        tag.tag_type(),
        lofty::tag::TagType::Id3v1 | lofty::tag::TagType::Id3v2
    );
    let text = |value: Option<std::borrow::Cow<'_, str>>| {
        let value = value.map(|s| s.to_string()).unwrap_or_default();
        if is_id3 {
            repair_legacy_korean(value, decode_korean_ansi)
        } else {
            value
        }
    };
    let title = text(tag.title());
    let artist = text(tag.artist());
    let album = text(tag.album());
    let genre = text(tag.genre());

    let album_art = tag.pictures().first().map(|pic| pic.data().to_vec());

    Ok((title, artist, album, genre, duration_secs, album_art))
}

/// Korean MP3s tagged by older Korean software carry CP949 bytes in ID3
/// fields marked Latin-1 (ID3v1 has no other encoding). Read as Latin-1 they
/// show as mojibake ("¾ÆÀÌÀ¯" for "아이유"); Korean Windows itself (Explorer,
/// Media Player) reads them in the ANSI code page. `text` is decoded again
/// with `decode` when every character is a Latin-1 byte, at least one is not
/// ASCII, the bytes are valid in that code page and the result holds Hangul.
fn repair_legacy_korean(text: String, decode: impl Fn(&[u8]) -> Option<String>) -> String {
    if text.is_ascii() || text.chars().any(|c| u32::from(c) > 0xFF) {
        return text;
    }
    let bytes: Vec<u8> = text
        .chars()
        .filter_map(|c| u8::try_from(u32::from(c)).ok())
        .collect();
    let is_hangul = |c: char| ('\u{AC00}'..='\u{D7A3}').contains(&c);
    match decode(&bytes) {
        Some(decoded) if decoded.chars().any(is_hangul) => decoded,
        _ => text,
    }
}

/// `bytes` decoded as CP949 when that is the system ANSI code page (Korean
/// Windows); `None` elsewhere or when the bytes are not valid CP949.
#[cfg(windows)]
pub(crate) fn decode_korean_ansi(bytes: &[u8]) -> Option<String> {
    use windows_sys::Win32::Globalization::{GetACP, MB_ERR_INVALID_CHARS, MultiByteToWideChar};

    const KOREAN_CODE_PAGE: u32 = 949;
    // SAFETY: GetACP takes no arguments and only reads process state.
    #[allow(unsafe_code)]
    let code_page = unsafe { GetACP() };
    if code_page != KOREAN_CODE_PAGE || bytes.is_empty() {
        return None;
    }
    let len = i32::try_from(bytes.len()).ok()?;
    // A code-page byte never decodes to more than one UTF-16 unit.
    let mut wide = vec![0u16; bytes.len()];
    // SAFETY: the input pointer and length come from `bytes`; the output
    // buffer holds `len` UTF-16 units, which the call never writes past.
    #[allow(unsafe_code)]
    let written = unsafe {
        MultiByteToWideChar(
            KOREAN_CODE_PAGE,
            MB_ERR_INVALID_CHARS,
            bytes.as_ptr(),
            len,
            wide.as_mut_ptr(),
            len,
        )
    };
    wide.truncate(usize::try_from(written).ok().filter(|&n| n > 0)?);
    String::from_utf16(&wide).ok()
}

#[cfg(not(windows))]
pub(crate) fn decode_korean_ansi(_bytes: &[u8]) -> Option<String> {
    None
}

fn read_video_metadata(path: &Path) -> Result<MediaMetadata, NightingaleError> {
    let ffmpeg = crate::vendor::ffmpeg_path();

    // Just probe the header -- no output file means ffmpeg reads metadata and exits immediately.
    let output = crate::vendor::silent_command(&ffmpeg)
        .args(["-i", &path.to_string_lossy()])
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .output()
        .map_err(|e| NightingaleError::Other(format!("failed reading {}: {e}", path.display())))?;

    let mut title = String::new();
    let mut file_tag = String::new();
    let mut artist = String::new();
    let mut album = String::new();
    let mut genre = String::new();
    let mut duration_secs = 0.0;
    let mut found_duration = false;
    let mut reading_audio_stream = false;
    let stderr = String::from_utf8_lossy(&output.stderr);

    for line in stderr.lines() {
        let trimmed = line.trim();
        if trimmed.starts_with("Stream #") {
            reading_audio_stream = trimmed.contains(" Audio:");
        }
        if let Some(rest) = trimmed.strip_prefix("Duration:") {
            found_duration = true;
            if let Some(ts) = rest.split(',').next() {
                duration_secs = parse_ffmpeg_duration(ts.trim());
            }
        }
        if let Some(val) = strip_meta_tag(trimmed, "title") {
            if reading_audio_stream && title.is_empty() {
                title = val;
            } else if !found_duration {
                file_tag = val;
            }
        }
        if let Some(val) = strip_meta_tag(trimmed, "artist") {
            artist = val;
        }
        if let Some(val) = strip_meta_tag(trimmed, "album") {
            album = val;
        }
        if let Some(val) = strip_meta_tag(trimmed, "genre") {
            genre = val;
        }
    }

    if title.is_empty() && is_numbered_copy(&title_from_file_name(path), &file_tag) {
        title = file_tag;
    }

    if !found_duration {
        return Err(NightingaleError::Other(format!(
            "failed reading {}",
            path.display()
        )));
    }

    let album_art = extract_video_thumbnail(&ffmpeg, path);

    Ok((title, artist, album, genre, duration_secs, album_art))
}

fn extract_video_thumbnail(ffmpeg: &Path, video_path: &Path) -> Option<Vec<u8>> {
    let output = crate::vendor::silent_command(ffmpeg)
        .args([
            "-i",
            &video_path.to_string_lossy(),
            "-vframes",
            "1",
            "-f",
            "image2pipe",
            "-c:v",
            "mjpeg",
            "-vf",
            "scale=300:-1",
            "-v",
            "error",
            "pipe:1",
        ])
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
        .ok()?;

    if output.status.success() && !output.stdout.is_empty() {
        Some(output.stdout)
    } else {
        None
    }
}

fn strip_meta_tag(line: &str, tag: &str) -> Option<String> {
    let lower = line.to_lowercase();
    if lower.starts_with(tag) {
        let after = &line[tag.len()..];
        let after = after.trim_start();
        if let Some(val) = after.strip_prefix(':') {
            let val = val.trim();
            if !val.is_empty() {
                return Some(val.to_string());
            }
        }
    }
    None
}

fn parse_ffmpeg_duration(s: &str) -> f64 {
    let parts: Vec<&str> = s.split(':').collect();
    if parts.len() == 3 {
        let h: f64 = parts[0].parse().unwrap_or(0.0);
        let m: f64 = parts[1].parse().unwrap_or(0.0);
        let s: f64 = parts[2].parse().unwrap_or(0.0);
        h * 3600.0 + m * 60.0 + s
    } else {
        0.0
    }
}

#[cfg(test)]
mod legacy_korean_tests {
    use super::repair_legacy_korean;

    /// "아이유" and "좋은날" in CP949, as an old Korean tagger wrote them.
    const IU: &[u8] = b"\xbe\xc6\xc0\xcc\xc0\xaf";
    const GOOD_DAY: &[u8] = b"\xc1\xc1\xc0\xba\xb3\xaf";

    fn cp949(bytes: &[u8]) -> Option<String> {
        match bytes {
            IU => Some("아이유".into()),
            GOOD_DAY => Some("좋은날".into()),
            b"Caf\xe9" => None,
            _ => Some(String::from_utf8_lossy(bytes).into_owned()),
        }
    }

    fn as_latin1(bytes: &[u8]) -> String {
        bytes.iter().map(|&b| char::from(b)).collect()
    }

    #[test]
    fn cp949_tags_read_as_latin1_are_decoded() {
        assert_eq!(as_latin1(IU), "¾ÆÀÌÀ¯");
        assert_eq!(repair_legacy_korean(as_latin1(IU), cp949), "아이유");
        assert_eq!(repair_legacy_korean(as_latin1(GOOD_DAY), cp949), "좋은날");
    }

    #[test]
    fn other_text_is_left_alone() {
        let unicode = |_: &[u8]| -> Option<String> { panic!("must not decode") };
        assert_eq!(repair_legacy_korean("Good Day".into(), unicode), "Good Day");
        assert_eq!(repair_legacy_korean("아이유".into(), unicode), "아이유");
        assert_eq!(repair_legacy_korean("Café".into(), cp949), "Café");
        // Valid in the code page but no Hangul: not Korean mojibake.
        assert_eq!(repair_legacy_korean("Ü".into(), |_| Some("?".into())), "Ü");
    }
}

#[cfg(test)]
mod file_name_title_tests {
    use super::{is_numbered_copy, title_from_file_name};
    use std::path::Path;

    #[test]
    fn the_number_of_a_second_file_is_no_part_of_the_title() {
        assert!(is_numbered_copy("봄날 (2)", "봄날"));
        assert!(is_numbered_copy(
            "봄날 (13)",
            "\u{1107}\u{1169}\u{11B7}\u{1102}\u{1161}\u{11AF}"
        ));
        for (file_title, tag) in [
            ("봄날", "봄날"),
            ("봄날 (2)", "봄날 (2)"),
            ("봄날 (2)", ""),
            ("봄날 (Live)", "봄날"),
            ("봄날 (2)", "BTS - 봄날 MV"),
            ("봄날 ()", "봄날"),
        ] {
            assert!(!is_numbered_copy(file_title, tag), "{file_title} / {tag}");
        }
    }

    #[test]
    fn a_decomposed_file_name_gives_a_composed_title() {
        let nfd = "\u{110C}\u{1169}\u{11C2}\u{110B}\u{1173}\u{11AB}\u{1102}\u{1161}\u{11AF}";
        let path = format!("/usb/{nfd}.mp3");
        assert_eq!(title_from_file_name(Path::new(&path)), "좋은날");
        assert_eq!(title_from_file_name(Path::new("/usb/좋은날.mp3")), "좋은날");
    }
}
