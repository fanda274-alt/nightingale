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
use zip::{CompressionMethod, ZipArchive, ZipWriter};

use crate::cache::CacheDir;
use crate::error::NightingaleError;
use crate::library_db;
use crate::library_model::LibraryMenuFilters;
use crate::song::{Song, build_nge_song, build_song, compute_file_hash};
use crate::song_export::resolve_stem_files;
use crate::song_finder::ImportFolder;
use crate::source::folder::{AUDIO_EXTENSIONS, MediaKind, VIDEO_EXTENSIONS, classify_media_file};

const PACK_EXTENSION: &str = "ngepack";
const PACK_VERSION: u32 = 1;
const MANIFEST_NAME: &str = "manifest.json";
const MAX_FILE_STEM_CHARS: usize = 80;
const COPY_BUFFER_BYTES: usize = 256 * 1024;
const MAX_MANIFEST_BYTES: u64 = 8 * 1024 * 1024;
const MAX_PACK_SONGS: usize = 5000;
const FAT32_LIMIT_MARGIN_BYTES: u64 = 1024 * 1024;
const MAX_SONG_ENTRIES: usize = 6;
const MAX_MEDIA_NAME_CHARS: usize = 120;
/// Same cap the .nge reader uses for entries it reads into memory.
const MAX_TEXT_ENTRY_BYTES: u64 = 16 * 1024 * 1024;
const RESERVED_WINDOWS_NAMES: [&str; 30] = [
    "con",
    "prn",
    "aux",
    "nul",
    "com0",
    "com1",
    "com2",
    "com3",
    "com4",
    "com5",
    "com6",
    "com7",
    "com8",
    "com9",
    "com\u{b9}",
    "com\u{b2}",
    "com\u{b3}",
    "lpt0",
    "lpt1",
    "lpt2",
    "lpt3",
    "lpt4",
    "lpt5",
    "lpt6",
    "lpt7",
    "lpt8",
    "lpt9",
    "lpt\u{b9}",
    "lpt\u{b2}",
    "lpt\u{b3}",
];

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
    pub file_hash: String,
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

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongPackFailure {
    pub file_hash: String,
    pub title: String,
    pub message: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongPackImportResult {
    pub imported: Vec<String>,
    pub existing: Vec<String>,
    pub failed: Vec<SongPackFailure>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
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

impl PackEntryKind {
    fn stem(self) -> &'static str {
        match self {
            Self::Media => "media",
            Self::Transcript => "transcript",
            Self::Lyrics => "lyrics",
            Self::Instrumental => "instrumental",
            Self::Vocals => "vocals",
            Self::PlayableVideo => "playable_video",
        }
    }

    fn allows_extension(self, extension: &str) -> bool {
        match self {
            Self::Media => {
                extension == "nge"
                    || AUDIO_EXTENSIONS.contains(&extension)
                    || VIDEO_EXTENSIONS.contains(&extension)
            }
            Self::Transcript | Self::Lyrics => extension == "json",
            Self::Instrumental | Self::Vocals => matches!(extension, "mp3" | "ogg"),
            Self::PlayableVideo => extension == "mp4",
        }
    }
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
    if hashes.iter().collect::<HashSet<_>>().len() > MAX_PACK_SONGS {
        return Err(NightingaleError::Other("pack_too_many".into()));
    }
    let (songs, mut skipped) = pick_songs(hashes)?;
    if songs.is_empty() {
        return Err(NightingaleError::Other("pack_empty".into()));
    }

    std::fs::create_dir_all(dest_dir).map_err(|error| pack_write_error(error.into(), None))?;
    let path = available_pack_path(dest_dir, &sanitize_file_stem(file_name));
    let temporary = path.with_extension(format!("{PACK_EXTENSION}.part"));
    let written = write_pack(&temporary, &songs, &CacheDir::new(), progress)
        .and_then(|written| {
            std::fs::rename(&temporary, &path)?;
            Ok(written)
        })
        .map_err(|error| pack_write_error(error, Some(&temporary)));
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

pub fn import_song_pack(
    path: &Path,
    progress: &dyn Fn(SongPackProgress),
) -> Result<SongPackImportResult, NightingaleError> {
    let _guard = PackGuard::acquire()?;
    let (mut archive, manifest) = open_pack(path).map_err(|error| {
        tracing::warn!("[song-pack] Rejected a pack: {error}");
        NightingaleError::Other("pack_invalid".into())
    })?;
    let folder = crate::song_finder::import_folder().map_err(NightingaleError::Other)?;
    let cache = CacheDir::new();
    let total = manifest.songs.len();
    let mut result = SongPackImportResult::default();

    for (index, song) in manifest.songs.iter().enumerate() {
        progress(SongPackProgress {
            phase: SongPackPhase::Import,
            done: index,
            total,
            title: song.title.clone(),
        });
        let mut created = Vec::new();
        let outcome =
            library_db::load_song_by_hash(&song.file_hash).and_then(|existing| match existing {
                Some(existing) if existing.is_analyzed => Ok(false),
                Some(_) => complete_song(&mut archive, song, &cache, &mut created),
                None => {
                    import_song(&mut archive, song, &cache, &folder, &mut created)?;
                    Ok(true)
                }
            });
        match outcome {
            Ok(true) => result.imported.push(song.title.clone()),
            Ok(false) => result.existing.push(song.title.clone()),
            Err(error) => {
                for leftover in created.iter().rev() {
                    if let Err(remove) = std::fs::remove_file(leftover) {
                        tracing::warn!(
                            "[song-pack] Could not remove {}: {remove}",
                            leftover.display()
                        );
                    }
                }
                // FAT32 reports a file past 4 GiB as a full disk; that only
                // rules out this song, not the ones after it.
                let past_fat32_limit = song
                    .entries
                    .iter()
                    .any(|entry| entry.length >= u64::from(u32::MAX));
                let disk_full = !past_fat32_limit
                    && matches!(&error, NightingaleError::Io(io) if io.kind() == ErrorKind::StorageFull);
                let pack_gone = !path.is_file();
                let message = error.to_string();
                result.failed.push(SongPackFailure {
                    file_hash: song.file_hash.clone(),
                    title: song.title.clone(),
                    message: message.clone(),
                });
                if disk_full || pack_gone {
                    // Report every song that was not tried, so none goes missing
                    // from the result.
                    for rest in &manifest.songs[index + 1..] {
                        result.failed.push(SongPackFailure {
                            file_hash: rest.file_hash.clone(),
                            title: rest.title.clone(),
                            message: message.clone(),
                        });
                    }
                    break;
                }
            }
        }
    }

    progress(SongPackProgress {
        phase: SongPackPhase::Import,
        done: total,
        total,
        title: String::new(),
    });
    info!(
        "[song-pack] Imported {}, already had {}, failed {}",
        result.imported.len(),
        result.existing.len(),
        result.failed.len()
    );
    if !result.imported.is_empty() {
        crate::analyzer::resume_key_detection();
        if folder.registered {
            crate::start_scan();
        } else {
            refresh_song_count();
        }
    }
    Ok(result)
}

/// Brings the library's song total in line with the rows an import added,
/// without rescanning every source.
fn refresh_song_count() {
    let refreshed = library_db::read_library_meta()
        .and_then(|(label, _)| library_db::update_library_meta(&label, library_db::count_songs()?));
    if let Err(error) = refreshed {
        tracing::warn!("[song-pack] Could not update the song count: {error}");
    }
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
        file_hash: song.file_hash.clone(),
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
    let mut entries = Vec::new();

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
        // Import refuses text entries past this size, so leave them out here.
        let fits = path
            .metadata()
            .is_ok_and(|meta| meta.is_file() && meta.len() <= MAX_TEXT_ENTRY_BYTES);
        if fits {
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
    // Media goes last: if a smaller file changes mid-export, the big media
    // entry has not been written yet and nothing large is left orphaned.
    entries.push(SourceEntry {
        kind: PackEntryKind::Media,
        name: format!("media.{}", lowercase_extension(&song.path)),
        path: song.path.clone(),
    });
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
        let mut song_changed = false;
        for source in source_entries(song, cache) {
            let Ok((length, mut input)) = source
                .path
                .metadata()
                .and_then(|meta| Ok((meta.len(), File::open(&source.path)?)))
            else {
                song_changed = true;
                break;
            };
            let options = SimpleFileOptions::default()
                .compression_method(CompressionMethod::Stored)
                .large_file(length >= u64::from(u32::MAX));
            zip.start_file(format!("songs/{}/{}", song.file_hash, source.name), options)
                .map_err(zip_error)?;
            let (copied, blake3) = copy_hashed(&mut input, &mut zip)?;
            if copied != length || (source.kind == PackEntryKind::Media && blake3 != song.file_hash)
            {
                // Entries already written for this song stay as unlisted
                // orphans; import only reads what the manifest names.
                zip.abort_file().map_err(zip_error)?;
                song_changed = true;
                break;
            }
            entries.push(PackEntry {
                kind: source.kind,
                name: source.name,
                length: copied,
                blake3,
            });
        }
        if song_changed {
            changed.push(skip(song, SongPackSkipReason::ChangedFile));
            continue;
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

fn copy_hashed(
    reader: &mut dyn Read,
    writer: &mut dyn Write,
) -> Result<(u64, String), std::io::Error> {
    let mut hasher = blake3::Hasher::new();
    let mut buffer = vec![0; COPY_BUFFER_BYTES];
    let mut copied = 0;
    loop {
        let count = reader.read(&mut buffer)?;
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

/// Windows reports a FAT32 drive refusing a file past 4 GiB as a full disk, so
/// a full disk with the pack at that size is the file size limit.
fn pack_write_error(error: NightingaleError, partial: Option<&Path>) -> NightingaleError {
    let at_fat32_limit = || {
        partial
            .and_then(|path| path.metadata().ok())
            .is_some_and(|meta| meta.len() + FAT32_LIMIT_MARGIN_BYTES >= u64::from(u32::MAX))
    };
    match &error {
        NightingaleError::Io(io) if io.kind() == ErrorKind::FileTooLarge => {
            NightingaleError::Other("pack_file_too_large".into())
        }
        NightingaleError::Io(io) if io.kind() == ErrorKind::StorageFull && at_fat32_limit() => {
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
        avoid_reserved_name(stem.to_string())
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

fn open_pack(path: &Path) -> Result<(ZipArchive<File>, PackManifest), NightingaleError> {
    let is_pack = path
        .extension()
        .and_then(|extension| extension.to_str())
        .is_some_and(|extension| extension.eq_ignore_ascii_case(PACK_EXTENSION));
    if !is_pack || !path.is_file() {
        return Err(NightingaleError::Other("not a .ngepack file".into()));
    }

    let mut archive = ZipArchive::new(File::open(path)?).map_err(zip_error)?;
    let mut bytes = Vec::new();
    {
        let entry = archive.by_name(MANIFEST_NAME).map_err(zip_error)?;
        if entry.size() > MAX_MANIFEST_BYTES {
            return Err(NightingaleError::Other("manifest is too large".into()));
        }
        entry.take(MAX_MANIFEST_BYTES + 1).read_to_end(&mut bytes)?;
    }
    if bytes.len() as u64 > MAX_MANIFEST_BYTES {
        return Err(NightingaleError::Other("manifest is too large".into()));
    }
    let manifest: PackManifest = serde_json::from_slice(&bytes)?;
    validate_manifest(&manifest, &mut archive)?;
    Ok((archive, manifest))
}

fn is_short_hash(value: &str) -> bool {
    value.len() == 32
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn invalid(message: impl Into<String>) -> NightingaleError {
    NightingaleError::Other(message.into())
}

fn validate_manifest(
    manifest: &PackManifest,
    archive: &mut ZipArchive<File>,
) -> Result<(), NightingaleError> {
    if manifest.version != PACK_VERSION {
        return Err(invalid("unsupported pack version"));
    }
    if manifest.songs.is_empty() || manifest.songs.len() > MAX_PACK_SONGS {
        return Err(invalid("song count out of range"));
    }

    let mut hashes = HashSet::new();
    let mut ranges: Vec<(u64, u64)> = Vec::new();
    for song in &manifest.songs {
        if !is_short_hash(&song.file_hash) || !hashes.insert(song.file_hash.as_str()) {
            return Err(invalid("invalid or duplicate song hash"));
        }
        if song.entries.is_empty() || song.entries.len() > MAX_SONG_ENTRIES {
            return Err(invalid("entry count out of range"));
        }

        let mut kinds = HashSet::new();
        for entry in &song.entries {
            if !kinds.insert(entry.kind) {
                return Err(invalid("duplicate entry kind"));
            }
            let allowed_name = entry
                .name
                .strip_prefix(entry.kind.stem())
                .and_then(|rest| rest.strip_prefix('.'))
                .is_some_and(|extension| entry.kind.allows_extension(extension));
            if !allowed_name {
                return Err(invalid("entry name is not allowed"));
            }
            if !is_short_hash(&entry.blake3) {
                return Err(invalid("invalid entry hash"));
            }
            if entry.kind == PackEntryKind::Media && entry.blake3 != song.file_hash {
                return Err(invalid("media does not match the song hash"));
            }
            let stored = archive
                .by_name(&format!("songs/{}/{}", song.file_hash, entry.name))
                .map_err(zip_error)?;
            if stored.size() != entry.length {
                return Err(invalid("entry length does not match"));
            }
            if stored.compressed_size() > 0 {
                let start = stored.data_start();
                ranges.push((start, start + stored.compressed_size()));
            }
            let is_text = matches!(
                entry.kind,
                PackEntryKind::Transcript | PackEntryKind::Lyrics
            );
            if is_text && entry.length > MAX_TEXT_ENTRY_BYTES {
                return Err(invalid("text entry is too large"));
            }
        }
        if !kinds.contains(&PackEntryKind::Media) {
            return Err(invalid("song has no media"));
        }
    }
    // Entries pointing at shared data would let a small pack fill the disk.
    ranges.sort_unstable();
    if ranges.windows(2).any(|pair| pair[1].0 < pair[0].1) {
        return Err(invalid("entries overlap"));
    }
    Ok(())
}

fn entry_extension(entry: &PackEntry) -> &str {
    entry
        .name
        .rsplit_once('.')
        .map_or("", |(_, extension)| extension)
}

fn cache_destination(cache: &CacheDir, hash: &str, entry: &PackEntry) -> Option<PathBuf> {
    let legacy = entry_extension(entry) == "ogg";
    match entry.kind {
        PackEntryKind::Media => None,
        PackEntryKind::Transcript => Some(cache.transcript_path(hash)),
        PackEntryKind::Lyrics => Some(cache.lyrics_path(hash)),
        PackEntryKind::Instrumental if legacy => Some(cache.legacy_instrumental_path(hash)),
        PackEntryKind::Instrumental => Some(cache.instrumental_path(hash)),
        PackEntryKind::Vocals if legacy => Some(cache.legacy_vocals_path(hash)),
        PackEntryKind::Vocals => Some(cache.vocals_path(hash)),
        PackEntryKind::PlayableVideo => Some(cache.playable_video_path(hash)),
    }
}

/// Writes the song's cache files that are not there yet and returns its media
/// entry. With `replace_text` the pack's words and timing replace those there.
fn extract_cache_entries<'a>(
    archive: &mut ZipArchive<File>,
    song: &'a PackSong,
    cache: &CacheDir,
    replace_text: bool,
    created: &mut Vec<PathBuf>,
) -> Result<Option<&'a PackEntry>, NightingaleError> {
    let mut media = None;
    for entry in &song.entries {
        let Some(destination) = cache_destination(cache, &song.file_hash, entry) else {
            media = Some(entry);
            continue;
        };
        let replaced = destination.exists();
        let is_text = matches!(
            entry.kind,
            PackEntryKind::Transcript | PackEntryKind::Lyrics
        );
        if replaced && !(replace_text && is_text) {
            continue;
        }
        let temporary = PathBuf::from(format!("{}.part", destination.display()));
        extract_entry(archive, song, entry, &temporary, &destination)?;
        if !replaced {
            created.push(destination);
        }
    }
    Ok(media)
}

/// Brings the pack's analysis to a song the library has but has not analyzed.
/// `false` when the pack carries no analysis for it.
fn complete_song(
    archive: &mut ZipArchive<File>,
    song: &PackSong,
    cache: &CacheDir,
    created: &mut Vec<PathBuf>,
) -> Result<bool, NightingaleError> {
    if !song
        .entries
        .iter()
        .any(|entry| entry.kind == PackEntryKind::Transcript)
    {
        return Ok(false);
    }
    // An analysis of the song running or waiting here would write its own
    // result over the pack's, and the lyrics this PC found for it may be wrong.
    crate::analyzer::stop_analysis_of(&song.file_hash).map_err(NightingaleError::Other)?;
    extract_cache_entries(archive, song, cache, true, created)?;
    crate::scanner::adopt_cached_analysis(cache, &song.file_hash)
        .ok_or_else(|| invalid("the analysis in the pack is incomplete"))
}

fn import_song(
    archive: &mut ZipArchive<File>,
    song: &PackSong,
    cache: &CacheDir,
    folder: &ImportFolder,
    created: &mut Vec<PathBuf>,
) -> Result<(), NightingaleError> {
    let media = extract_cache_entries(archive, song, cache, false, created)?
        .ok_or_else(|| invalid("song has no media"))?;

    std::fs::create_dir_all(&folder.path)?;
    let in_library = |path: &Path| library_db::song_path_exists(&path.to_string_lossy());
    let destination = available_media_path(&folder.path, song, media, in_library)?;
    if !destination.is_file() {
        // The same name at every try: one a power cut left behind is written over.
        let temporary = folder.path.join(format!("{}.part", song.file_hash));
        extract_entry(archive, song, media, &temporary, &destination)?;
        created.push(destination.clone());
    }

    let mut built = match classify_media_file(&destination) {
        Some(MediaKind::Nge) => build_nge_song(&destination, cache)?,
        Some(MediaKind::Video) => build_song(&destination, cache, true)?,
        Some(MediaKind::Audio) => build_song(&destination, cache, false)?,
        Some(MediaKind::Usdx) | None => return Err(invalid("unsupported media file")),
    };
    if built.file_hash != song.file_hash {
        return Err(invalid("media does not match the song hash"));
    }
    built.source_id = folder.source_id.clone();
    keep_swapped_names(&mut built, song);
    if library_db::insert_song(&built)? {
        Ok(())
    } else if library_db::load_song_by_hash(&song.file_hash)?
        .is_some_and(|existing| existing.path == destination)
    {
        // A library scan found the renamed file first; the row is ours.
        created.clear();
        Ok(())
    } else {
        Err(NightingaleError::Other(
            "the library already has a song at this file's path".into(),
        ))
    }
}

/// A pack names its songs as they were shown on the PC it comes from. The media
/// file only has its own tags, so a song whose title and artist were swapped
/// there would arrive the wrong way round again.
fn keep_swapped_names(built: &mut Song, song: &PackSong) {
    let swapped = built.title == song.artist && built.artist == song.title;
    built.set_names_swapped(swapped && built.title != built.artist);
}

fn extract_entry(
    archive: &mut ZipArchive<File>,
    song: &PackSong,
    entry: &PackEntry,
    temporary: &Path,
    destination: &Path,
) -> Result<(), NightingaleError> {
    let written = (|| {
        let mut stored = archive
            .by_name(&format!("songs/{}/{}", song.file_hash, entry.name))
            .map_err(zip_error)?;
        let mut output = File::create(temporary)?;
        let (copied, blake3) = copy_hashed(&mut stored, &mut output)?;
        output.sync_all()?;
        drop(output);
        if copied != entry.length || blake3 != entry.blake3 {
            return Err(invalid("a file in the pack is damaged"));
        }
        std::fs::rename(temporary, destination)?;
        Ok(())
    })();
    if written.is_err() {
        let _ = std::fs::remove_file(temporary);
    }
    written
}

/// Windows opens a device for `CON`, `NUL.txt`, `COM1.tar.gz` and the like,
/// whatever follows the first dot, so the mark goes right after that part.
fn avoid_reserved_name(mut stem: String) -> String {
    let device = stem.split('.').next().unwrap_or_default().trim_end();
    if RESERVED_WINDOWS_NAMES
        .iter()
        .any(|name| device.to_lowercase() == *name)
    {
        let at = device.len();
        stem.insert(at, '_');
    }
    stem
}

fn clean_name_part(value: &str) -> String {
    value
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
        .collect::<String>()
        .trim_matches(|character: char| character.is_whitespace() || character == '.')
        .to_string()
}

/// Where the media file of `song` goes. It is already there when an import was
/// cut off before the library had the song; with a second copy beside it, the
/// next scan put the song into the library twice.
fn available_media_path(
    folder: &Path,
    song: &PackSong,
    media: &PackEntry,
    in_library: impl Fn(&Path) -> Result<bool, NightingaleError>,
) -> Result<PathBuf, NightingaleError> {
    let extension = entry_extension(media);
    let original = song
        .media_name
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or_default();
    let original_stem = original.rsplit_once('.').map_or(original, |(stem, _)| stem);
    let mut stem = clean_name_part(original_stem);
    if stem.is_empty() {
        stem = clean_name_part(&song.title);
    }
    if stem.is_empty() {
        stem = "song".to_string();
    }
    let room = MAX_MEDIA_NAME_CHARS.saturating_sub(extension.chars().count() + 6);
    let stem: String = stem.chars().take(room).collect();
    let stem = avoid_reserved_name(stem.trim_end().to_string());

    let taken = |candidate: &Path| -> Result<bool, NightingaleError> {
        Ok(candidate.exists()
            || PathBuf::from(format!("{}.part", candidate.display())).exists()
            || in_library(candidate)?)
    };
    let mut candidate = folder.join(format!("{stem}.{extension}"));
    let mut counter = 2;
    while taken(&candidate)? {
        if crate::vendor::file_len(&candidate) == media.length
            && !in_library(&candidate)?
            && compute_file_hash(&candidate).is_ok_and(|hash| hash == song.file_hash)
        {
            return Ok(candidate);
        }
        candidate = folder.join(format!("{stem} ({counter}).{extension}"));
        counter += 1;
    }
    Ok(candidate)
}

#[cfg(test)]
mod tests {
    use super::{
        PackEntry, PackEntryKind, PackSong, available_media_path, avoid_reserved_name,
        extract_cache_entries, keep_swapped_names, sanitize_file_stem,
    };
    use crate::cache::CacheDir;
    use crate::song::Song;

    #[test]
    fn a_song_swapped_on_the_other_pc_arrives_swapped() {
        let imported = |title: &str, artist: &str| -> Song {
            let mut built: Song = serde_json::from_value(serde_json::json!({
                "path": "/m/a.mp3", "file_hash": "a", "title": "배치기", "artist": "반갑습니다",
                "album": "", "duration_secs": 1.0, "album_art_path": null, "is_analyzed": true,
                "language": null, "is_video": false,
            }))
            .unwrap_or_else(|e| panic!("{e}"));
            let song = PackSong {
                file_hash: "a".into(),
                title: title.into(),
                artist: artist.into(),
                media_name: "a.mp3".into(),
                entries: Vec::new(),
            };
            keep_swapped_names(&mut built, &song);
            built
        };

        let swapped = imported("반갑습니다", "배치기");
        assert_eq!(
            (swapped.title.as_str(), swapped.artist.as_str()),
            ("반갑습니다", "배치기")
        );
        assert!(swapped.names_swapped);
        assert!(!imported("배치기", "반갑습니다").names_swapped);
        assert!(!imported("반갑습니다", "다른 가수").names_swapped);
    }

    #[test]
    #[allow(clippy::unwrap_used)]
    fn a_media_file_an_import_cut_off_left_behind_is_used_again() {
        let dir = std::env::temp_dir().join(format!("ngepack-again-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let left = dir.join("배치기.mp4");
        std::fs::write(&left, b"video").unwrap();
        let song = |hash: String| PackSong {
            file_hash: hash,
            title: "배치기".into(),
            artist: String::new(),
            media_name: "배치기.mp4".into(),
            entries: Vec::new(),
        };
        let media = PackEntry {
            kind: PackEntryKind::Media,
            name: "media.mp4".into(),
            length: 5,
            blake3: String::new(),
        };
        let same = song(crate::song::compute_file_hash(&left).unwrap());
        let path = |song: &PackSong, listed: &[&std::path::Path]| {
            available_media_path(&dir, song, &media, |path| Ok(listed.contains(&path))).unwrap()
        };

        let second = dir.join("배치기 (2).mp4");
        assert_eq!(path(&same, &[]), left);
        assert_eq!(path(&same, &[&left]), second);
        assert_eq!(path(&song("other".into()), &[]), second);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn reserved_device_names_get_a_mark_after_the_device_part() {
        assert_eq!(avoid_reserved_name("CON".into()), "CON_");
        assert_eq!(avoid_reserved_name("nul".into()), "nul_");
        assert_eq!(
            avoid_reserved_name("Con.Te.Partiro".into()),
            "Con_.Te.Partiro"
        );
        assert_eq!(avoid_reserved_name("com1.tar".into()), "com1_.tar");
        assert_eq!(avoid_reserved_name("LPT\u{b9}".into()), "LPT\u{b9}_");
    }

    #[test]
    fn ordinary_names_are_left_alone() {
        assert_eq!(avoid_reserved_name("console".into()), "console");
        assert_eq!(avoid_reserved_name("COM1 (2)".into()), "COM1 (2)");
        assert_eq!(avoid_reserved_name("노래묶음".into()), "노래묶음");
    }

    #[test]
    #[allow(clippy::unwrap_used)]
    fn an_aborted_entry_leaves_a_readable_archive_without_overlaps() {
        use std::io::{Read, Write};
        use zip::write::SimpleFileOptions;
        use zip::{CompressionMethod, ZipArchive, ZipWriter};

        let path = std::env::temp_dir().join(format!("ngepack-abort-{}.zip", std::process::id()));
        let options = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
        let mut zip = ZipWriter::new(std::fs::File::create(&path).unwrap());
        zip.start_file("a", options).unwrap();
        zip.write_all(&[1; 1000]).unwrap();
        zip.start_file("b", options).unwrap();
        zip.write_all(&[2; 5000]).unwrap();
        zip.abort_file().unwrap();
        zip.start_file("c", options).unwrap();
        zip.write_all(&[3; 10]).unwrap();
        zip.finish().unwrap();

        let mut archive = ZipArchive::new(std::fs::File::open(&path).unwrap()).unwrap();
        assert!(archive.by_name("b").is_err());
        let mut ranges = Vec::new();
        for (name, byte, length) in [("a", 1_u8, 1000_usize), ("c", 3, 10)] {
            let mut entry = archive.by_name(name).unwrap();
            ranges.push((
                entry.data_start(),
                entry.data_start() + entry.compressed_size(),
            ));
            let mut data = Vec::new();
            entry.read_to_end(&mut data).unwrap();
            assert_eq!(data, vec![byte; length]);
        }
        ranges.sort_unstable();
        assert!(ranges[1].0 >= ranges[0].1);
        std::fs::remove_file(&path).unwrap();
    }

    #[test]
    #[allow(clippy::unwrap_used)]
    fn the_pack_s_words_replace_those_of_a_song_not_analyzed_here() {
        use std::io::Write;

        let dir = std::env::temp_dir().join(format!("ngepack-words-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let cache = CacheDir { path: dir.clone() };
        let mut zip = zip::ZipWriter::new(std::fs::File::create(dir.join("pack")).unwrap());
        let mut entries = Vec::new();
        for (kind, name, data) in [
            (PackEntryKind::Transcript, "transcript.json", "pack timing"),
            (PackEntryKind::Lyrics, "lyrics.json", "pack words"),
            (PackEntryKind::Vocals, "vocals.mp3", "pack vocals"),
        ] {
            let options = zip::write::SimpleFileOptions::default();
            zip.start_file(format!("songs/h/{name}"), options).unwrap();
            zip.write_all(data.as_bytes()).unwrap();
            entries.push(PackEntry {
                kind,
                name: name.into(),
                length: data.len() as u64,
                blake3: blake3::hash(data.as_bytes()).to_hex()[..32].to_string(),
            });
        }
        zip.finish().unwrap();
        let song = PackSong {
            file_hash: "h".into(),
            title: String::new(),
            artist: String::new(),
            media_name: String::new(),
            entries,
        };
        std::fs::write(cache.lyrics_path("h"), "looked up here").unwrap();
        std::fs::write(cache.vocals_path("h"), "vocals from here").unwrap();

        let mut archive =
            zip::ZipArchive::new(std::fs::File::open(dir.join("pack")).unwrap()).unwrap();
        let mut created = Vec::new();
        extract_cache_entries(&mut archive, &song, &cache, true, &mut created).unwrap();
        let read = |path| std::fs::read_to_string(path).unwrap();
        assert_eq!(read(cache.lyrics_path("h")), "pack words");
        assert_eq!(read(cache.transcript_path("h")), "pack timing");
        assert_eq!(read(cache.vocals_path("h")), "vocals from here");
        // Only new files are taken back when the import fails later on.
        assert_eq!(created, [cache.transcript_path("h")]);
        // Windows does not delete a folder with an open file in it.
        drop(archive);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn pack_file_names_avoid_device_names() {
        assert_eq!(sanitize_file_stem("nul.ngepack"), "nul_");
        assert_eq!(sanitize_file_stem("  "), "songs");
    }
}
