use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::{ErrorKind, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};

use serde::{Deserialize, Serialize};
use tracing::info;
use ts_rs::TS;
use zip::result::ZipError;
use zip::write::SimpleFileOptions;
use zip::{CompressionMethod, ZipWriter};

use crate::cache::CacheDir;
use crate::error::NightingaleError;
use crate::library_db;
use crate::library_model::LibraryMenuFilters;
use crate::song::{Song, compute_file_hash};
use crate::song_export::resolve_stem_files;
use crate::source::folder::{MediaKind, classify_media_file};

const PACK_EXTENSION: &str = "ngepack";
const PACK_VERSION: u32 = 1;
const MANIFEST_NAME: &str = "manifest.json";
const MAX_FILE_STEM_CHARS: usize = 80;
const COPY_BUFFER_BYTES: usize = 256 * 1024;

static PACK_BUSY: AtomicBool = AtomicBool::new(false);

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum SongPackSkipReason {
    Usdx,
    MissingFile,
    UnsupportedFile,
    ChangedFile,
}

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongPackSkip {
    pub title: String,
    pub artist: String,
    pub reason: SongPackSkipReason,
}

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongPackEstimate {
    pub songs: usize,
    #[ts(type = "number")]
    pub bytes: u64,
    pub skipped: Vec<SongPackSkip>,
}

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongPackExportResult {
    pub path: String,
    pub songs: usize,
    #[ts(type = "number")]
    pub bytes: u64,
    pub skipped: Vec<SongPackSkip>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum SongPackPhase {
    Export,
    Import,
}

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongPackProgress {
    pub phase: SongPackPhase,
    pub done: usize,
    pub total: usize,
    pub title: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum PackEntryKind {
    Media,
    Transcript,
    Lyrics,
    Instrumental,
    Vocals,
    PlayableVideo,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct PackEntry {
    kind: PackEntryKind,
    name: String,
    length: u64,
    blake3: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct PackSong {
    file_hash: String,
    title: String,
    artist: String,
    media_name: String,
    entries: Vec<PackEntry>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct PackManifest {
    version: u32,
    songs: Vec<PackSong>,
}

struct PackGuard;

impl PackGuard {
    fn acquire() -> Result<Self, NightingaleError> {
        PACK_BUSY
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .map(|_| Self)
            .map_err(|_| NightingaleError::Other("pack_busy".into()))
    }
}

impl Drop for PackGuard {
    fn drop(&mut self) {
        PACK_BUSY.store(false, Ordering::Release);
    }
}

struct SourceEntry {
    kind: PackEntryKind,
    name: String,
    path: PathBuf,
}

pub fn list_song_hashes(filters: &LibraryMenuFilters) -> Result<Vec<String>, NightingaleError> {
    let mut seen = HashSet::new();
    Ok(library_db::iter_file_hashes_matching(filters)?
        .into_iter()
        .filter(|hash| seen.insert(hash.clone()))
        .collect())
}

pub fn estimate_song_pack(hashes: &[String]) -> Result<SongPackEstimate, NightingaleError> {
    let (songs, skipped) = pick_songs(hashes)?;
    let cache = CacheDir::new();
    let mut bytes = 0;
    for song in &songs {
        for entry in source_entries(song, &cache) {
            bytes += entry.path.metadata().map(|meta| meta.len()).unwrap_or(0);
        }
    }
    Ok(SongPackEstimate {
        songs: songs.len(),
        bytes,
        skipped,
    })
}

pub fn export_song_pack(
    hashes: &[String],
    dest_dir: &Path,
    file_name: &str,
    progress: &dyn Fn(SongPackProgress),
) -> Result<SongPackExportResult, NightingaleError> {
    let _guard = PackGuard::acquire()?;
    let (songs, mut skipped) = pick_songs(hashes)?;
    if songs.is_empty() {
        return Err(NightingaleError::Other("pack_empty".into()));
    }

    std::fs::create_dir_all(dest_dir).map_err(|error| pack_write_error(error.into()))?;
    let path = available_pack_path(dest_dir, &sanitize_file_stem(file_name));
    let temporary = path.with_extension(format!("{PACK_EXTENSION}.part"));
    let written = write_pack(&temporary, &songs, &CacheDir::new(), progress)
        .and_then(|written| {
            std::fs::rename(&temporary, &path)?;
            Ok(written)
        })
        .map_err(pack_write_error);
    let written = match written {
        Ok(written) => written,
        Err(error) => {
            let _ = std::fs::remove_file(&temporary);
            return Err(error);
        }
    };
    skipped.extend(written.changed);

    info!(
        "[song-pack] Exported {} song(s), skipped {}",
        written.songs,
        skipped.len()
    );
    Ok(SongPackExportResult {
        path: path.to_string_lossy().into_owned(),
        songs: written.songs,
        bytes: written.bytes,
        skipped,
    })
}

fn pick_songs(hashes: &[String]) -> Result<(Vec<Song>, Vec<SongPackSkip>), NightingaleError> {
    let mut seen = HashSet::new();
    let unique: Vec<String> = hashes
        .iter()
        .filter(|hash| seen.insert(hash.as_str()))
        .cloned()
        .collect();

    let mut by_hash: HashMap<String, Song> = HashMap::new();
    for song in library_db::load_songs_by_hashes(&unique)? {
        by_hash.entry(song.file_hash.clone()).or_insert(song);
    }

    let mut songs = Vec::new();
    let mut skipped = Vec::new();
    for hash in &unique {
        let Some(song) = by_hash.remove(hash) else {
            continue;
        };
        let reason = if song.usdx.is_some() {
            Some(SongPackSkipReason::Usdx)
        } else if !song.path.is_file() {
            Some(SongPackSkipReason::MissingFile)
        } else if !matches!(
            classify_media_file(&song.path),
            Some(MediaKind::Audio | MediaKind::Video | MediaKind::Nge)
        ) {
            Some(SongPackSkipReason::UnsupportedFile)
        } else {
            None
        };
        match reason {
            Some(reason) => skipped.push(skip(&song, reason)),
            None => songs.push(song),
        }
    }

    if songs.is_empty() && skipped.is_empty() {
        return Err(NightingaleError::Other("pack_empty".into()));
    }
    Ok((songs, skipped))
}

fn skip(song: &Song, reason: SongPackSkipReason) -> SongPackSkip {
    SongPackSkip {
        title: song.title.clone(),
        artist: song.artist.clone(),
        reason,
    }
}

fn lowercase_extension(path: &Path) -> String {
    path.extension()
        .and_then(|extension| extension.to_str())
        .map(str::to_ascii_lowercase)
        .unwrap_or_default()
}

fn source_entries(song: &Song, cache: &CacheDir) -> Vec<SourceEntry> {
    let hash = &song.file_hash;
    let mut entries = vec![SourceEntry {
        kind: PackEntryKind::Media,
        name: format!("media.{}", lowercase_extension(&song.path)),
        path: song.path.clone(),
    }];

    for (kind, name, path) in [
        (
            PackEntryKind::Transcript,
            "transcript.json",
            cache.transcript_path(hash),
        ),
        (
            PackEntryKind::Lyrics,
            "lyrics.json",
            cache.lyrics_path(hash),
        ),
    ] {
        if path.is_file() {
            entries.push(SourceEntry {
                kind,
                name: name.to_string(),
                path,
            });
        }
    }

    if !song.no_stems
        && let Some((instrumental, vocals)) = resolve_stem_files(song, cache)
    {
        for (kind, stem, path) in [
            (PackEntryKind::Instrumental, "instrumental", instrumental),
            (PackEntryKind::Vocals, "vocals", vocals),
        ] {
            entries.push(SourceEntry {
                kind,
                name: format!("{stem}.{}", lowercase_extension(&path)),
                path,
            });
        }
    }

    let playable_video = cache.playable_video_path(hash);
    if playable_video.is_file() {
        entries.push(SourceEntry {
            kind: PackEntryKind::PlayableVideo,
            name: "playable_video.mp4".to_string(),
            path: playable_video,
        });
    }
    entries
}

fn media_name(song: &Song) -> String {
    song.path
        .file_name()
        .map(|name| name.to_string_lossy().into_owned())
        .unwrap_or_default()
}

struct WrittenPack {
    songs: usize,
    bytes: u64,
    changed: Vec<SongPackSkip>,
}

fn write_pack(
    output: &Path,
    songs: &[Song],
    cache: &CacheDir,
    progress: &dyn Fn(SongPackProgress),
) -> Result<WrittenPack, NightingaleError> {
    let total = songs.len();
    let mut zip = ZipWriter::new(File::create(output)?);
    let mut manifest = PackManifest {
        version: PACK_VERSION,
        songs: Vec::with_capacity(total),
    };
    let mut changed = Vec::new();

    for (index, song) in songs.iter().enumerate() {
        progress(SongPackProgress {
            phase: SongPackPhase::Export,
            done: index,
            total,
            title: song.title.clone(),
        });
        if compute_file_hash(&song.path).ok().as_deref() != Some(song.file_hash.as_str()) {
            changed.push(skip(song, SongPackSkipReason::ChangedFile));
            continue;
        }

        let mut entries = Vec::new();
        for source in source_entries(song, cache) {
            let length = source.path.metadata()?.len();
            let options = SimpleFileOptions::default()
                .compression_method(CompressionMethod::Stored)
                .large_file(length >= u64::from(u32::MAX));
            zip.start_file(format!("songs/{}/{}", song.file_hash, source.name), options)
                .map_err(zip_error)?;
            let (copied, blake3) = copy_hashed(&source.path, &mut zip)?;
            if copied != length || (source.kind == PackEntryKind::Media && blake3 != song.file_hash)
            {
                return Err(NightingaleError::Other(format!(
                    "{} changed while it was exported",
                    song.title
                )));
            }
            entries.push(PackEntry {
                kind: source.kind,
                name: source.name,
                length: copied,
                blake3,
            });
        }

        manifest.songs.push(PackSong {
            file_hash: song.file_hash.clone(),
            title: song.title.clone(),
            artist: song.artist.clone(),
            media_name: media_name(song),
            entries,
        });
    }

    if manifest.songs.is_empty() {
        return Err(NightingaleError::Other("pack_empty".into()));
    }
    zip.start_file(
        MANIFEST_NAME,
        SimpleFileOptions::default().compression_method(CompressionMethod::Stored),
    )
    .map_err(zip_error)?;
    zip.write_all(&serde_json::to_vec(&manifest)?)?;
    let file = zip.finish().map_err(zip_error)?;
    file.sync_all()?;

    progress(SongPackProgress {
        phase: SongPackPhase::Export,
        done: total,
        total,
        title: String::new(),
    });
    Ok(WrittenPack {
        songs: manifest.songs.len(),
        bytes: file.metadata()?.len(),
        changed,
    })
}

fn copy_hashed(path: &Path, writer: &mut dyn Write) -> Result<(u64, String), std::io::Error> {
    let mut file = File::open(path)?;
    let mut hasher = blake3::Hasher::new();
    let mut buffer = vec![0; COPY_BUFFER_BYTES];
    let mut copied = 0;
    loop {
        let count = file.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        hasher.update(&buffer[..count]);
        writer.write_all(&buffer[..count])?;
        copied += count as u64;
    }
    Ok((copied, hasher.finalize().to_hex()[..32].to_string()))
}

fn zip_error(error: ZipError) -> NightingaleError {
    match error {
        ZipError::Io(error) => NightingaleError::Io(error),
        other => NightingaleError::Other(format!("ngepack: {other}")),
    }
}

fn pack_write_error(error: NightingaleError) -> NightingaleError {
    match &error {
        NightingaleError::Io(io) if io.kind() == ErrorKind::FileTooLarge => {
            NightingaleError::Other("pack_file_too_large".into())
        }
        NightingaleError::Io(io) if io.kind() == ErrorKind::StorageFull => {
            NightingaleError::Other("pack_no_space".into())
        }
        _ => error,
    }
}

fn sanitize_file_stem(file_name: &str) -> String {
    let trimmed = file_name.trim();
    let suffix = format!(".{PACK_EXTENSION}");
    let base = if trimmed.to_ascii_lowercase().ends_with(&suffix) {
        &trimmed[..trimmed.len() - suffix.len()]
    } else {
        trimmed
    };
    let replaced: String = base
        .chars()
        .map(|character| {
            let forbidden = matches!(
                character,
                '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*'
            );
            if forbidden || character.is_control() {
                '_'
            } else {
                character
            }
        })
        .collect();
    let is_edge = |character: char| character.is_whitespace() || character == '.';
    let limited: String = replaced
        .trim_matches(is_edge)
        .chars()
        .take(MAX_FILE_STEM_CHARS)
        .collect();
    let stem = limited.trim_end_matches(is_edge);
    if stem.is_empty() {
        "songs".to_string()
    } else {
        stem.to_string()
    }
}

fn available_pack_path(dir: &Path, stem: &str) -> PathBuf {
    let mut candidate = dir.join(format!("{stem}.{PACK_EXTENSION}"));
    let mut counter = 2;
    while candidate.exists() {
        candidate = dir.join(format!("{stem} ({counter}).{PACK_EXTENSION}"));
        counter += 1;
    }
    candidate
}
