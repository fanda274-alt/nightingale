use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use serde::{Deserialize, Serialize};
use ts_rs::TS;
use walkdir::WalkDir;

#[derive(Debug, Clone, Serialize, Deserialize, Default, TS)]
#[ts(export)]
pub struct CachePaths {
    pub songs: Option<PathBuf>,
    pub videos: Option<PathBuf>,
    pub models: Option<PathBuf>,
    pub vendor: Option<PathBuf>,
}

#[derive(Debug, Clone)]
pub struct CacheDir {
    pub path: PathBuf,
}

impl Default for CacheDir {
    fn default() -> Self {
        Self::new()
    }
}

impl CacheDir {
    pub fn new() -> Self {
        Self::at(songs_cache_dir())
    }

    /// A cache folder set to a USB drive or SD card that is not plugged in
    /// (a car PC starts with whatever is attached) cannot be created. That
    /// used to panic: at startup it closed the app before its window opened,
    /// later it killed the library scan or left a command unanswered. Reads
    /// and writes in it now fail as ordinary errors until the drive is back.
    fn at(path: PathBuf) -> Self {
        if let Err(error) = std::fs::create_dir_all(&path) {
            tracing::warn!(
                "[cache] Could not create the songs cache folder {}: {error}",
                path.display()
            );
        }
        Self { path }
    }

    pub fn transcript_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_transcript.json"))
    }

    /// The transcript a re-timing replaces, kept until the new one is written
    /// so a re-timing that fails, is cancelled or is cut off by closing the app
    /// gives the song its previous timing back.
    pub(crate) fn previous_transcript_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_previous_transcript.json"))
    }

    /// The lyrics file a refetch looks up anew, kept like the transcript above
    /// so a refetch that finds none gives the song its lyrics back.
    pub(crate) fn previous_lyrics_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_previous_lyrics.json"))
    }

    pub fn variant_transcript_path(&self, hash: &str, tempo: f64) -> PathBuf {
        self.path
            .join(format!("{hash}_transcript_{}.json", format_tempo(tempo)))
    }

    pub fn instrumental_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_instrumental.mp3"))
    }

    pub fn vocals_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_vocals.mp3"))
    }

    /// Marker left when key detection ran but found no key, so it is not
    /// retried on every launch.
    pub(crate) fn key_unknown_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_key_unknown"))
    }

    pub fn variant_instrumental_path(&self, hash: &str, key: &str, tempo: f64) -> PathBuf {
        self.path.join(format!(
            "{hash}_instrumental_{}_{}.mp3",
            sanitize_key(key),
            format_tempo(tempo)
        ))
    }

    pub fn variant_vocals_path(&self, hash: &str, key: &str, tempo: f64) -> PathBuf {
        self.path.join(format!(
            "{hash}_vocals_{}_{}.mp3",
            sanitize_key(key),
            format_tempo(tempo)
        ))
    }

    pub fn legacy_instrumental_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_instrumental.ogg"))
    }

    pub fn legacy_vocals_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_vocals.ogg"))
    }

    fn stems_exist(&self, hash: &str) -> bool {
        (self.instrumental_path(hash).is_file() && self.vocals_path(hash).is_file())
            || (self.legacy_instrumental_path(hash).is_file()
                && self.legacy_vocals_path(hash).is_file())
            || self.has_variant_stems(hash)
    }

    pub fn has_variant_stems(&self, hash: &str) -> bool {
        let Ok(entries) = std::fs::read_dir(&self.path) else {
            return false;
        };

        let inst_prefix = format!("{hash}_instrumental_");
        let voc_prefix = format!("{hash}_vocals_");
        let mut inst_suffixes = std::collections::HashSet::new();
        let mut voc_suffixes = std::collections::HashSet::new();

        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            if let Some(suffix) = stem_suffix(&name, &inst_prefix) {
                inst_suffixes.insert(suffix.to_string());
            } else if let Some(suffix) = stem_suffix(&name, &voc_prefix) {
                voc_suffixes.insert(suffix.to_string());
            }
        }

        inst_suffixes.iter().any(|s| voc_suffixes.contains(s))
    }

    pub fn lyrics_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_lyrics.json"))
    }

    pub fn cover_path(&self, hash: &str) -> PathBuf {
        self.path.join(format!("{hash}_cover.jpg"))
    }

    /// Stores cover art under its content hash and returns its path. The
    /// file is written only when no cover of that hash and size is there
    /// yet, and atomically: a plain write cut off by a full drive or a power
    /// cut left a short file under the hash name, which counted as cached
    /// and showed as a broken cover for good.
    pub(crate) fn store_cover(&self, bytes: &[u8]) -> std::io::Result<PathBuf> {
        let cover_hash = blake3::hash(bytes).to_hex()[..32].to_string();
        let cover_path = self.cover_path(&cover_hash);
        let complete = std::fs::metadata(&cover_path)
            .is_ok_and(|meta| meta.is_file() && meta.len() == bytes.len() as u64);
        if !complete {
            write_file_atomic(&cover_path, bytes)?;
        }
        Ok(cover_path)
    }

    pub fn playable_video_path(&self, hash: &str) -> PathBuf {
        let dir = self.path.join("playable_videos");
        std::fs::create_dir_all(&dir).ok();
        dir.join(format!("{hash}.mp4"))
    }

    pub fn transcript_exists(&self, hash: &str) -> bool {
        let transcript = self.transcript_path(hash);
        if !transcript.is_file() {
            return false;
        }
        // A transcript built from provided LRC without stem separation is
        // complete on its own; stems are only required for the normal pipeline.
        self.stems_exist(hash) || transcript_marks_no_stems(&transcript)
    }

    pub fn delete_song_cache(&self, hash: &str) {
        for path in [
            self.transcript_path(hash),
            self.previous_transcript_path(hash),
            self.instrumental_path(hash),
            self.vocals_path(hash),
            self.legacy_instrumental_path(hash),
            self.legacy_vocals_path(hash),
            self.lyrics_path(hash),
            self.previous_lyrics_path(hash),
            self.playable_video_path(hash),
            self.key_unknown_path(hash),
        ]
        .into_iter()
        .chain(crate::song_finder::tj_cache_files(&self.path, hash))
        {
            if path.is_file() {
                let _ = std::fs::remove_file(&path);
            }
        }

        if let Ok(entries) = std::fs::read_dir(&self.path) {
            for entry in entries.flatten() {
                let path = entry.path();
                let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
                    continue;
                };
                if name.starts_with(&format!("{hash}_instrumental_"))
                    || name.starts_with(&format!("{hash}_vocals_"))
                    || is_variant_transcript_file(name, hash)
                    // Left by `write_file_atomic` when power was cut mid-write.
                    || (name.starts_with(&format!("{hash}_")) && name.ends_with(".tmp"))
                {
                    let _ = std::fs::remove_file(&path);
                }
            }
        }
    }

    pub fn delete_transcript_variants(&self, hash: &str) {
        if let Ok(entries) = std::fs::read_dir(&self.path) {
            for entry in entries.flatten() {
                let path = entry.path();
                let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
                    continue;
                };
                if is_variant_transcript_file(name, hash) {
                    let _ = std::fs::remove_file(&path);
                }
            }
        }
    }

    pub fn clear_all(&self) {
        if self.path.is_dir() {
            let _ = std::fs::remove_dir_all(&self.path);
            let _ = std::fs::create_dir_all(&self.path);
        }
    }
}

/// Writes `bytes` to `path` so that a power cut leaves either the old file or
/// the whole new one, never a truncated file: the data goes to a temporary
/// file in the same folder, is flushed to disk, then renamed over `path`.
/// When the rename is refused (on Windows another process may have `path`
/// open), the file is written in place instead.
pub(crate) fn write_file_atomic(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    use std::io::Write;

    let mut tmp_name = path.file_name().unwrap_or_default().to_os_string();
    tmp_name.push(format!(".{:08x}.tmp", rand::random::<u32>()));
    let tmp = path.with_file_name(tmp_name);
    let written = (|| {
        let mut file = std::fs::File::create(&tmp)?;
        file.write_all(bytes)?;
        file.sync_all()
    })();
    if let Err(error) = written {
        let _ = std::fs::remove_file(&tmp);
        return Err(error);
    }
    if std::fs::rename(&tmp, path).is_ok() {
        return Ok(());
    }
    let _ = std::fs::remove_file(&tmp);
    let mut file = std::fs::File::create(path)?;
    file.write_all(bytes)?;
    file.sync_all()
}

/// Partial files older than this are left over from a write that was cut off.
pub(crate) const STALE_PARTIAL_AGE: std::time::Duration = std::time::Duration::from_secs(3600);

/// Removes `.part` / `.tmp` files older than `max_age` under the songs cache
/// `dir` (down to remote sources' download folders). They are what a write
/// cut off by a power cut or a kill leaves: the analyzer's MP3/JSON output,
/// `write_file_atomic`, remote downloads. Nothing removed them unless the same
/// song was analyzed again, so each could hold tens of megabytes for good.
/// Only these suffixes, only regular files, no symlinks followed. Returns how
/// many were removed.
pub(crate) fn sweep_stale_partial_files(dir: &Path, max_age: std::time::Duration) -> usize {
    let now = std::time::SystemTime::now();
    let mut removed = 0;
    for entry in WalkDir::new(dir)
        .min_depth(1)
        .max_depth(3)
        .follow_links(false)
        .into_iter()
        .flatten()
    {
        if !entry.file_type().is_file() {
            continue;
        }
        let Some(name) = entry.file_name().to_str() else {
            continue;
        };
        // `.tmp.mp4`: a playable-video transcode (`<hash>.<pid>.tmp.mp4`),
        // named after the process that wrote it, so no later run reuses it.
        if !(name.ends_with(".part") || name.ends_with(".tmp") || name.ends_with(".tmp.mp4")) {
            continue;
        }
        let old_enough = entry
            .metadata()
            .ok()
            .and_then(|meta| meta.modified().ok())
            .and_then(|modified| now.duration_since(modified).ok())
            .is_some_and(|age| age >= max_age);
        if old_enough && std::fs::remove_file(entry.path()).is_ok() {
            removed += 1;
        }
    }
    removed
}

fn stem_suffix<'a>(name: &'a str, prefix: &str) -> Option<&'a str> {
    name.strip_prefix(prefix)
        .and_then(|tail| tail.strip_suffix(".mp3"))
}

/// True when a transcript file was built from provided LRC without stem
/// separation (`"no_stems": true`), meaning it is playable without stems.
fn transcript_marks_no_stems(path: &Path) -> bool {
    #[derive(serde::Deserialize)]
    struct NoStemsProbe {
        #[serde(default)]
        no_stems: bool,
    }
    std::fs::read_to_string(path)
        .ok()
        .and_then(|data| serde_json::from_str::<NoStemsProbe>(&data).ok())
        .map(|probe| probe.no_stems)
        .unwrap_or(false)
}

fn is_variant_transcript_file(name: &str, hash: &str) -> bool {
    name.starts_with(&format!("{hash}_transcript_")) && name.ends_with(".json")
}

pub(crate) fn sanitize_key(key: &str) -> String {
    let mut out = String::with_capacity(key.len());
    for ch in key.trim().chars() {
        if ch.is_ascii_alphanumeric() || ch == '#' || ch == 'b' {
            out.push(ch);
        } else if ch == ' ' || ch == '-' || ch == '_' {
            out.push('_');
        }
    }
    let cleaned = out.trim_matches('_').replace("__", "_");
    if cleaned.is_empty() {
        "Unknown".to_string()
    } else {
        cleaned
    }
}

/// Slowest and fastest tempo the player offers (the song details buttons stop
/// at these).
const MIN_TEMPO: f64 = 0.5;
const MAX_TEMPO: f64 = 2.0;

/// Rounds a tempo to the 0.1 steps the variants are named by, inside the
/// player's range. A tiny value such as 0.04 used to round to 0.0, and the
/// transcript timings were then divided by zero; a value from an old client or
/// a hand-edited request beyond 2.0 asked rubberband for a variant the UI
/// never offers.
pub(crate) fn normalize_tempo(tempo: f64) -> f64 {
    if !tempo.is_finite() || tempo <= 0.0 {
        1.0
    } else {
        ((tempo * 10.0).round() / 10.0).clamp(MIN_TEMPO, MAX_TEMPO)
    }
}

pub(crate) fn format_tempo(tempo: f64) -> String {
    format!("{:.1}", normalize_tempo(tempo))
}

#[derive(Debug, Clone, Serialize, Deserialize, Default, TS)]
#[ts(export)]
pub struct CacheStats {
    pub songs_bytes: u64,
    pub videos_bytes: u64,
    pub models_bytes: u64,
    pub other_bytes: u64,
    pub clearable_videos_bytes: u64,
}

impl CacheStats {
    pub fn calculate() -> Self {
        let base = nightingale_dir();

        let songs_bytes = dir_size(&songs_cache_dir());
        let videos_bytes = dir_size(&videos_dir());
        let models_bytes = dir_size(&models_dir());
        let other_bytes = dir_size(&vendor_dir())
            + dir_size(&base.join("sounds"))
            + default_nightingale_dir()
                .join(crate::log_file::LOG_FILE)
                .metadata()
                .map(|m| m.len())
                .unwrap_or(0)
            + config_path().metadata().map(|m| m.len()).unwrap_or(0)
            + base
                .join("profiles.json")
                .metadata()
                .map(|m| m.len())
                .unwrap_or(0);

        Self {
            songs_bytes,
            videos_bytes,
            models_bytes,
            other_bytes,
            clearable_videos_bytes: clearable_video_bytes(),
        }
    }
}

static DEFAULT_DATA_PATH_OVERRIDE: OnceLock<PathBuf> = OnceLock::new();

pub fn set_default_data_path(path: PathBuf) -> Result<(), String> {
    if path.as_os_str().is_empty() {
        return Err("data path cannot be empty".into());
    }
    DEFAULT_DATA_PATH_OVERRIDE
        .set(path)
        .map_err(|_| "default data path already configured".into())
}

pub fn nightingale_dir() -> PathBuf {
    configured_data_path().unwrap_or_else(default_nightingale_dir)
}

pub fn default_nightingale_dir() -> PathBuf {
    if let Some(path) = DEFAULT_DATA_PATH_OVERRIDE.get() {
        return path.clone();
    }

    if let Some(path) = std::env::var_os("NIGHTINGALE_DATA_PATH") {
        let p = PathBuf::from(path);

        if !p.as_os_str().is_empty() {
            return p;
        }
    }

    dirs::home_dir()
        .expect("could not find home directory")
        .join(".nightingale")
}

pub(crate) fn config_path() -> PathBuf {
    default_nightingale_dir().join("config.json")
}

pub(crate) fn profiles_path() -> PathBuf {
    nightingale_dir().join("profiles.json")
}

pub(crate) fn songs_path() -> PathBuf {
    nightingale_dir().join("songs.json")
}

pub(crate) fn analysis_queue_path() -> PathBuf {
    nightingale_dir().join("analysis_queue.json")
}

pub(crate) fn songs_cache_dir() -> PathBuf {
    configured_cache_paths()
        .songs
        .unwrap_or_else(|| nightingale_dir().join("cache"))
}

pub(crate) fn videos_dir() -> PathBuf {
    configured_cache_paths()
        .videos
        .unwrap_or_else(|| nightingale_dir().join("videos"))
}

pub(crate) fn models_dir() -> PathBuf {
    configured_cache_paths()
        .models
        .unwrap_or_else(|| nightingale_dir().join("models"))
}

pub(crate) fn vendor_dir() -> PathBuf {
    configured_cache_paths()
        .vendor
        .unwrap_or_else(|| nightingale_dir().join("vendor"))
}

pub fn cache_roots() -> Vec<PathBuf> {
    vec![songs_cache_dir(), videos_dir(), models_dir(), vendor_dir()]
}

pub(crate) fn dir_size(path: &Path) -> u64 {
    if !path.is_dir() {
        return 0;
    }

    WalkDir::new(path)
        .into_iter()
        .filter_map(|e| e.ok())
        .filter(|e| e.file_type().is_file())
        .filter_map(|e| e.metadata().ok())
        .map(|m| m.len())
        .sum()
}

pub(crate) fn clearable_video_bytes() -> u64 {
    let base = videos_dir();

    if !base.is_dir() {
        return 0;
    }

    let mut total: u64 = 0;
    for entry in std::fs::read_dir(&base).into_iter().flatten().flatten() {
        let flavor_dir = entry.path();

        if !flavor_dir.is_dir() {
            continue;
        }

        let mut mp4s: Vec<_> = std::fs::read_dir(&flavor_dir)
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.extension().is_some_and(|ext| ext == "mp4"))
            .collect();
        mp4s.sort();

        for path in mp4s.into_iter().skip(1) {
            total += path.metadata().map(|m| m.len()).unwrap_or(0);
        }
    }
    total
}

pub fn clear_videos() {
    let base = videos_dir();

    if !base.is_dir() || refuse_to_clear(&base) {
        return;
    }

    for entry in std::fs::read_dir(&base).into_iter().flatten().flatten() {
        let flavor_dir = entry.path();
        if !flavor_dir.is_dir() {
            continue;
        }
        let mut mp4s: Vec<_> = std::fs::read_dir(&flavor_dir)
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.extension().is_some_and(|ext| ext == "mp4"))
            .collect();

        mp4s.sort();

        for path in mp4s.into_iter().skip(1) {
            let _ = std::fs::remove_file(&path);
        }
    }
}

pub fn clear_models() {
    let dir = models_dir();

    if dir.is_dir() && !refuse_to_clear(&dir) {
        crate::ai_models::end_ai_model_update();
        let _ = std::fs::remove_dir_all(&dir);
    }
}

/// True (and logged) when the cache folder `dir` must not be cleared. Setup
/// lets each cache folder be picked by hand and uses the picked folder itself,
/// so it can be a drive root, the home folder, the data folder, a folder
/// another cache shares, or a library folder; clearing models there ran
/// `remove_dir_all` on all of it, and clearing videos deleted the music
/// videos in every subfolder.
pub(crate) fn refuse_to_clear(dir: &Path) -> bool {
    let canonical = |path: &Path| std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let dir = canonical(dir);
    let mut holders = vec![
        canonical(&nightingale_dir()),
        canonical(&default_nightingale_dir()),
    ];
    holders.extend(dirs::home_dir().map(|home| canonical(&home)));
    let caches: Vec<PathBuf> = cache_roots().iter().map(|root| canonical(root)).collect();
    let libraries: Vec<PathBuf> = crate::config::AppConfig::load()
        .library_sources
        .iter()
        .filter_map(|entry| match &entry.source {
            crate::config::LibrarySource::Folder { path } => Some(canonical(path)),
            _ => None,
        })
        .collect();

    let refused = overlaps_user_data(&dir, &holders, &caches, &libraries);
    if refused {
        tracing::warn!(
            "not clearing {}: it holds or shares data that is not this cache",
            dir.display()
        );
    }
    refused
}

/// `holders` (home, data folders) and the other `caches` must not lie in
/// `dir`; a library must neither lie in `dir` nor contain it. `caches` lists
/// every cache folder, `dir` included, so `dir` appearing twice means two
/// caches share it.
fn overlaps_user_data(
    dir: &Path,
    holders: &[PathBuf],
    caches: &[PathBuf],
    libraries: &[PathBuf],
) -> bool {
    dir.parent().is_none()
        || holders.iter().any(|holder| holder.starts_with(dir))
        || caches
            .iter()
            .filter(|cache| cache.starts_with(dir))
            .count()
            > 1
        || libraries
            .iter()
            .any(|library| library.starts_with(dir) || dir.starts_with(library))
}

#[derive(Debug, Deserialize)]
struct DataPathOnlyConfig {
    data_path: Option<PathBuf>,
}

#[derive(Debug, Deserialize)]
struct PathsOnlyConfig {
    cache_paths: Option<CachePaths>,
}

fn resolve_configured_path(path: PathBuf) -> Option<PathBuf> {
    if path.as_os_str().is_empty() {
        return None;
    }

    if path.is_absolute() {
        Some(path)
    } else {
        std::env::current_dir().ok().map(|cwd| cwd.join(path))
    }
}

/// `config.json` as text, without the byte-order mark Notepad on Windows 10
/// 1809 puts before UTF-8 it saves (serde_json refuses one), so a hand-edited
/// config still points at the data and cache folders the user chose. A file
/// held for a moment is read again, as settings are: read once, the data and
/// cache folders fell back to the defaults for that call.
fn read_config_json(path: &Path) -> Option<String> {
    let content = String::from_utf8(crate::config::read_settings_file(path).ok()??).ok()?;
    Some(match content.strip_prefix('\u{feff}') {
        Some(rest) => rest.to_string(),
        None => content,
    })
}

fn configured_data_path() -> Option<PathBuf> {
    let content = read_config_json(&config_path())?;
    let configured = serde_json::from_str::<DataPathOnlyConfig>(&content)
        .ok()
        .and_then(|cfg| cfg.data_path)?;
    resolve_configured_path(configured)
}

fn configured_cache_paths() -> CachePaths {
    let Some(content) = read_config_json(&config_path()) else {
        return CachePaths::default();
    };
    let Some(paths) = serde_json::from_str::<PathsOnlyConfig>(&content)
        .ok()
        .and_then(|cfg| cfg.cache_paths)
    else {
        return CachePaths::default();
    };

    CachePaths {
        songs: paths.songs.and_then(resolve_configured_path),
        videos: paths.videos.and_then(resolve_configured_path),
        models: paths.models.and_then(resolve_configured_path),
        vendor: paths.vendor.and_then(resolve_configured_path),
    }
}

pub fn normalized_target_path(path: PathBuf) -> Result<PathBuf, String> {
    if path.as_os_str().is_empty() {
        return Err("data_path cannot be empty".to_string());
    }

    if path.is_absolute() {
        Ok(path)
    } else {
        std::env::current_dir()
            .map(|cwd| cwd.join(path))
            .map_err(|e| format!("failed to resolve relative data_path: {e}"))
    }
}

pub fn same_path(lhs: &Path, rhs: &Path) -> bool {
    match (
        std::fs::canonicalize(lhs).ok(),
        std::fs::canonicalize(rhs).ok(),
    ) {
        (Some(a), Some(b)) => a == b,
        _ => lhs == rhs,
    }
}

/// True when something (even a dangling symlink) is at `path`.
fn path_is_taken(path: &Path) -> bool {
    std::fs::symlink_metadata(path).is_ok()
}

/// Renames what is at `dst` to a free `<name>.old` / `<name>.old-N` next to it,
/// so a collision during a data move keeps both copies instead of deleting
/// the one that was already there.
fn move_aside(dst: &Path) -> Result<(), String> {
    let name = dst.file_name().unwrap_or_default();
    for n in 1..10_000_u32 {
        let mut aside = name.to_os_string();
        if n == 1 {
            aside.push(".old");
        } else {
            aside.push(format!(".old-{n}"));
        }
        let aside = dst.with_file_name(aside);
        if !path_is_taken(&aside) {
            return std::fs::rename(dst, &aside)
                .map_err(|e| format!("failed moving {:?} aside to {:?}: {e}", dst, aside));
        }
    }
    Err(format!("no free name to move {:?} aside", dst))
}

/// True when `a` and `b` are regular files with the same bytes (an earlier,
/// interrupted move already copied this file).
fn same_file_contents(a: &Path, b: &Path) -> bool {
    use std::io::Read;

    let (Ok(meta_a), Ok(meta_b)) = (std::fs::symlink_metadata(a), std::fs::symlink_metadata(b))
    else {
        return false;
    };
    if !meta_a.is_file() || !meta_b.is_file() || meta_a.len() != meta_b.len() {
        return false;
    }
    let (Ok(mut file_a), Ok(mut file_b)) = (std::fs::File::open(a), std::fs::File::open(b)) else {
        return false;
    };
    let mut buf_a = vec![0u8; 64 * 1024];
    let mut buf_b = vec![0u8; 64 * 1024];
    loop {
        let Ok(read) = file_a.read(&mut buf_a) else {
            return false;
        };
        if read == 0 {
            return true;
        }
        if file_b.read_exact(&mut buf_b[..read]).is_err() || buf_a[..read] != buf_b[..read] {
            return false;
        }
    }
}

/// Copies `src` to `dst`. A folder is merged into a folder already at `dst`.
/// Anything else already at `dst` is never deleted: an identical file is
/// kept as is, and anything different is moved aside (see [`move_aside`]).
fn copy_path_entry(src: &Path, dst: &Path) -> Result<(), String> {
    let metadata = std::fs::symlink_metadata(src)
        .map_err(|e| format!("failed reading metadata for {:?}: {e}", src))?;
    let file_type = metadata.file_type();

    if file_type.is_dir() {
        if path_is_taken(dst) && !dst.is_dir() {
            move_aside(dst)?;
        }
        std::fs::create_dir_all(dst)
            .map_err(|e| format!("failed creating destination directory {:?}: {e}", dst))?;
        for child in std::fs::read_dir(src)
            .map_err(|e| format!("failed reading directory {:?}: {e}", src))?
        {
            let child = child.map_err(|e| format!("failed reading directory entry: {e}"))?;
            let child_src = child.path();
            let child_dst = dst.join(child.file_name());
            copy_path_entry(&child_src, &child_dst)?;
        }
        return Ok(());
    }

    if file_type.is_file() && same_file_contents(src, dst) {
        return Ok(());
    }
    if path_is_taken(dst) {
        move_aside(dst)?;
    } else if let Some(parent) = dst.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|e| format!("failed creating destination parent {:?}: {e}", parent))?;
    }

    if file_type.is_symlink() {
        let link_target = std::fs::read_link(src)
            .map_err(|e| format!("failed reading symlink {:?}: {e}", src))?;
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(&link_target, dst)
                .map_err(|e| format!("failed creating symlink {:?}: {e}", dst))?;
        }
        #[cfg(windows)]
        {
            let target_is_dir = src.is_dir();
            if target_is_dir {
                std::os::windows::fs::symlink_dir(&link_target, dst)
                    .map_err(|e| format!("failed creating symlink dir {:?}: {e}", dst))?;
            } else {
                std::os::windows::fs::symlink_file(&link_target, dst)
                    .map_err(|e| format!("failed creating symlink file {:?}: {e}", dst))?;
            }
        }
        return Ok(());
    }

    std::fs::copy(src, dst).map_err(|e| format!("failed copying {:?} -> {:?}: {e}", src, dst))?;
    Ok(())
}

/// Files of the data folder that are read from the default folder wherever the
/// data is. Moved along, a paired phone and a printed QR code stopped working:
/// the next start found no token and made a new one.
const STAYS_IN_DEFAULT_FOLDER: [&str; 6] = [
    "config.json",
    crate::log_file::LOG_FILE,
    crate::log_file::PREVIOUS_LOG_FILE,
    "nightingale.lock",
    "remote-control.json",
    ".secret_seed",
];

fn migrate_data_entries_with<F>(
    old_root: &Path,
    new_root: &Path,
    copy_entry: F,
) -> Result<Vec<std::ffi::OsString>, String>
where
    F: Fn(&Path, &Path) -> Result<(), String>,
{
    let mut migrated = Vec::new();
    if !old_root.is_dir() {
        return Ok(migrated);
    }

    for entry in std::fs::read_dir(old_root)
        .map_err(|e| format!("failed reading current data path {:?}: {e}", old_root))?
    {
        let entry = entry.map_err(|e| format!("failed reading data path entry: {e}"))?;
        let name = entry.file_name();
        if STAYS_IN_DEFAULT_FOLDER.iter().any(|stays| name == *stays) {
            continue;
        }

        let src = entry.path();
        let dst = new_root.join(&name);
        copy_entry(&src, &dst)?;
        migrated.push(name);
    }

    Ok(migrated)
}

fn cleanup_migrated_source_entries(old_root: &Path, migrated: &[std::ffi::OsString]) {
    for name in migrated {
        let src = old_root.join(name);
        if src.is_dir() {
            let _ = std::fs::remove_dir_all(&src);
        } else if src.exists() {
            let _ = std::fs::remove_file(&src);
        }
    }
}

pub(crate) fn migrate_directory_contents(old_root: &Path, new_root: &Path) -> Result<(), String> {
    if same_path(old_root, new_root) || !old_root.is_dir() {
        std::fs::create_dir_all(new_root)
            .map_err(|e| format!("failed creating cache path {:?}: {e}", new_root))?;
        return Ok(());
    }

    if new_root.starts_with(old_root) {
        return Err("new cache path cannot be inside current cache path".to_string());
    }

    std::fs::create_dir_all(new_root)
        .map_err(|e| format!("failed creating cache path {:?}: {e}", new_root))?;
    let migrated = migrate_data_entries_with(old_root, new_root, copy_path_entry)?;
    cleanup_migrated_source_entries(old_root, &migrated);

    Ok(())
}

pub fn change_app_data_path(new_path: PathBuf) -> Result<PathBuf, String> {
    let old_root = nightingale_dir();
    let new_root = normalized_target_path(new_path)?;

    if same_path(&old_root, &new_root) {
        let default_root = default_nightingale_dir();
        if !same_path(&new_root, &default_root) {
            crate::library_db::rebase_song_album_art_paths(&default_root, &new_root)?;
        }
        crate::config::AppConfig::try_update(|cfg| {
            cfg.data_path = Some(new_root.clone());
            Ok::<_, String>(())
        })?;
        crate::library_db::reconnect_library_at_root(&new_root)?;
        return Ok(new_root);
    }

    if new_root.starts_with(&old_root) {
        return Err("new data_path cannot be inside current data path".to_string());
    }

    std::fs::create_dir_all(&new_root)
        .map_err(|e| format!("failed creating new data path {:?}: {e}", new_root))?;
    let migrated = migrate_data_entries_with(&old_root, &new_root, copy_path_entry)?;

    crate::library_db::rebase_song_album_art_paths(&old_root, &new_root)?;
    crate::library_db::reconnect_library_at_root(&new_root)?;

    crate::config::AppConfig::try_update(|cfg| {
        cfg.data_path = Some(new_root.clone());
        Ok::<_, String>(())
    })?;
    cleanup_migrated_source_entries(&old_root, &migrated);

    Ok(new_root)
}

#[cfg(test)]
mod tests {
    use std::time::{Duration, SystemTime};

    use std::path::PathBuf;

    use super::{
        CacheDir, DataPathOnlyConfig, PathsOnlyConfig, format_tempo, migrate_directory_contents,
        normalize_tempo, overlaps_user_data, read_config_json, sweep_stale_partial_files,
        write_file_atomic,
    };

    #[test]
    fn folders_in_a_config_saved_with_a_byte_order_mark_are_kept() {
        let dir = std::env::temp_dir().join(format!("ng-bom-paths-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("dir");
        let path = dir.join("config.json");
        std::fs::write(
            &path,
            "\u{feff}{\"data_path\":\"E:/노래방\",\"cache_paths\":{\"songs\":\"F:/cache\"}}",
        )
        .expect("write");

        let text = read_config_json(&path).expect("read");
        let data: DataPathOnlyConfig = serde_json::from_str(&text).expect("data path");
        assert_eq!(data.data_path, Some(PathBuf::from("E:/노래방")));
        let paths: PathsOnlyConfig = serde_json::from_str(&text).expect("cache paths");
        assert_eq!(
            paths.cache_paths.and_then(|paths| paths.songs),
            Some(PathBuf::from("F:/cache"))
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[cfg(unix)]
    #[test]
    fn a_config_that_cannot_be_read_for_a_moment_is_read_again() {
        let dir = std::env::temp_dir().join(format!("ng-held-config-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("dir");
        let path = dir.join("config.json");
        let saved = dir.join("config.json.saved");
        std::fs::write(&saved, r#"{"data_path":"/data"}"#).expect("write");
        std::os::unix::fs::symlink("config.json", &path).expect("unreadable config");
        let release = {
            let (saved, path) = (saved.clone(), path.clone());
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_millis(150));
                std::fs::rename(saved, path).expect("release");
            })
        };

        let text = read_config_json(&path);
        release.join().expect("release");
        assert_eq!(text.as_deref(), Some(r#"{"data_path":"/data"}"#));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_cache_folder_that_cannot_be_created_is_no_panic() {
        // A file where a folder of the path goes stands for a drive that is
        // not plugged in: the folder cannot be created either way.
        let root = std::env::temp_dir().join(format!("ng-unplugged-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).expect("dirs");
        std::fs::write(root.join("drive"), "not a folder").expect("write");
        let path = root.join("drive").join("cache");

        let cache = CacheDir::at(path.clone());

        assert_eq!(cache.path, path);
        assert!(std::fs::read(cache.transcript_path("abc")).is_err());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn moving_data_onto_existing_entries_never_deletes_them() {
        let root = std::env::temp_dir().join(format!("ng-collide-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let (old, new) = (root.join("old"), root.join("new"));
        std::fs::create_dir_all(old.join("models")).expect("dirs");
        std::fs::create_dir_all(new.join("cache")).expect("dirs");
        std::fs::write(old.join("cache"), "old file").expect("write");
        std::fs::write(new.join("cache").join("song.mp3"), "kept").expect("write");
        std::fs::write(old.join("models").join("m.bin"), "old model").expect("write");
        std::fs::write(new.join("models"), "a file where a folder goes").expect("write");
        std::fs::write(old.join("songs.db"), "current").expect("write");
        std::fs::write(new.join("songs.db"), "earlier install").expect("write");
        std::fs::write(old.join("same.txt"), "same").expect("write");
        std::fs::write(new.join("same.txt"), "same").expect("write");

        migrate_directory_contents(&old, &new).expect("migrate");

        let read = |path: PathBuf| std::fs::read_to_string(path).expect("read");
        assert_eq!(read(new.join("cache")), "old file");
        assert_eq!(read(new.join("cache.old").join("song.mp3")), "kept");
        assert_eq!(read(new.join("models").join("m.bin")), "old model");
        assert_eq!(read(new.join("models.old")), "a file where a folder goes");
        assert_eq!(read(new.join("songs.db")), "current");
        assert_eq!(read(new.join("songs.db.old")), "earlier install");
        assert_eq!(read(new.join("same.txt")), "same");
        assert!(!new.join("same.txt.old").exists(), "identical files are not doubled");
        assert!(!old.join("songs.db").exists(), "the source is cleared after the copy");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn moving_data_leaves_the_running_copy_its_instance_lock() {
        let root = std::env::temp_dir().join(format!("ng-lock-move-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let (old, new) = (root.join("old"), root.join("new"));
        std::fs::create_dir_all(&old).expect("dirs");
        std::fs::write(old.join("nightingale.lock"), "").expect("write");
        std::fs::write(old.join("songs.db"), "library").expect("write");

        migrate_directory_contents(&old, &new).expect("migrate");

        assert!(old.join("nightingale.lock").exists());
        assert!(!new.join("nightingale.lock").exists());
        assert!(new.join("songs.db").exists());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn moving_data_leaves_what_is_always_read_from_the_default_folder() {
        let root = std::env::temp_dir().join(format!("ng-pairing-move-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let (old, new) = (root.join("old"), root.join("new"));
        std::fs::create_dir_all(&old).expect("dirs");
        for name in ["remote-control.json", ".secret_seed"] {
            std::fs::write(old.join(name), "kept").expect("write");
        }

        migrate_directory_contents(&old, &new).expect("migrate");

        for name in ["remote-control.json", ".secret_seed"] {
            assert!(old.join(name).exists(), "{name}");
            assert!(!new.join(name).exists(), "{name}");
        }
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_cache_folder_that_cannot_be_made_does_not_panic() {
        let dir =
            std::env::temp_dir().join(format!("nightingale-nocache-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("dir");
        let blocker = dir.join("file");
        std::fs::write(&blocker, "not a folder").expect("write");

        let cache = CacheDir::at(blocker.join("cache"));
        assert!(!cache.transcript_exists("hash"));

        let deleted = dir.join("deleted");
        let _ = CacheDir::at(deleted.clone());
        assert!(deleted.is_dir(), "a deleted cache folder is made again");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn only_a_cache_of_its_own_is_cleared() {
        let p = |path: &str| PathBuf::from(path);
        let holders = [p("/home/u"), p("/home/u/.nightingale")];
        let caches = |dir: &str| {
            [
                p("/home/u/.nightingale/cache"),
                p("/home/u/.nightingale/videos"),
                p(dir),
                p("/home/u/.nightingale/vendor"),
            ]
        };
        let libraries = [p("/mnt/music")];
        let refused = |dir: &str| overlaps_user_data(&p(dir), &holders, &caches(dir), &libraries);

        assert!(!refused("/home/u/.nightingale/models"));
        assert!(!refused("/mnt/big/models"));
        assert!(refused("/"), "a drive root");
        assert!(refused("/home/u"), "the home folder");
        assert!(refused("/home"), "above the home folder");
        assert!(refused("/home/u/.nightingale"), "the data folder");
        assert!(refused("/home/u/.nightingale/cache"), "shared with the songs cache");
        assert!(refused("/mnt/music"), "a library folder");
        assert!(refused("/mnt/music/videos"), "inside a library folder");
        assert!(refused("/mnt"), "above a library folder");
    }

    #[test]
    fn stale_partial_files_are_swept_and_nothing_else() {
        let dir = std::env::temp_dir().join(format!("ng-sweep-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let sources = dir.join("sources").join("jellyfin");
        std::fs::create_dir_all(&sources).expect("dirs");
        let two_hours_ago = SystemTime::now() - Duration::from_secs(7200);
        let make = |path: PathBuf, old: bool| {
            let file = std::fs::File::create(&path).expect("create");
            if old {
                file.set_modified(two_hours_ago).expect("set mtime");
            }
            path
        };
        let old_mp3 = make(dir.join("h_instrumental.mp3.part"), true);
        let old_json = make(dir.join("h_transcript.json.1234abcd.tmp"), true);
        let old_download = make(sources.join("h.part"), true);
        let videos = dir.join("playable_videos");
        std::fs::create_dir_all(&videos).expect("videos dir");
        let old_transcode = make(videos.join("h.4321.tmp.mp4"), true);
        let finished_video = make(videos.join("h.mp4"), true);
        let writing_now = make(dir.join("g_vocals.mp3.part"), false);
        let finished = make(dir.join("h_instrumental.mp3"), true);

        assert_eq!(sweep_stale_partial_files(&dir, Duration::from_secs(3600)), 4);
        assert!(!old_mp3.exists() && !old_json.exists() && !old_download.exists());
        assert!(!old_transcode.exists(), "a cut-off video transcode is swept");
        assert!(finished_video.exists(), "a finished playable video is kept");
        assert!(writing_now.exists(), "a write in progress is kept");
        assert!(finished.exists(), "finished files are kept");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn tempo_never_rounds_to_zero_and_stays_in_the_players_range() {
        assert_eq!(normalize_tempo(0.04), 0.5);
        assert_eq!(normalize_tempo(0.3), 0.5);
        assert_eq!(normalize_tempo(0.5), 0.5);
        assert_eq!(normalize_tempo(1.26), 1.3);
        assert_eq!(normalize_tempo(2.0), 2.0);
        assert_eq!(normalize_tempo(3.7), 2.0);
        assert_eq!(normalize_tempo(0.0), 1.0);
        assert_eq!(normalize_tempo(-1.0), 1.0);
        assert_eq!(normalize_tempo(f64::NAN), 1.0);
        assert_eq!(normalize_tempo(f64::INFINITY), 1.0);
        assert_eq!(format_tempo(0.04), "0.5");
    }

    #[test]
    fn a_cover_cut_short_is_written_again() {
        let dir = std::env::temp_dir().join(format!("ng-cover-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("temp dir");
        let cache = CacheDir { path: dir.clone() };
        let bytes = b"\xff\xd8 a whole jpeg cover \xff\xd9".to_vec();
        let path = cache.store_cover(&bytes).expect("store");
        assert_eq!(std::fs::read(&path).expect("read"), bytes);

        // What a write stopped by a full drive left under the hash name.
        std::fs::write(&path, &bytes[..5]).expect("short file");
        assert_eq!(cache.store_cover(&bytes).expect("store again"), path);
        let read_back = std::fs::read(&path).expect("read again");
        let files = std::fs::read_dir(&dir).expect("list dir").count();
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(read_back, bytes);
        assert_eq!(files, 1);
    }

    #[test]
    fn atomic_write_replaces_the_file_and_leaves_no_temporary() {
        let dir = std::env::temp_dir().join(format!("ng-atomic-노래-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let path = dir.join("곡_lyrics.json");
        std::fs::write(&path, b"old old old old").expect("old file");

        write_file_atomic(&path, b"{\"lines\":[\"new\"]}").expect("atomic write");

        assert_eq!(
            std::fs::read(&path).expect("read back"),
            b"{\"lines\":[\"new\"]}"
        );
        let leftovers = std::fs::read_dir(&dir).expect("list dir").count();
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(leftovers, 1);
    }
}
