//! Where downloads are saved, and how a finished download joins the library
//! and the analysis queue.

use std::collections::HashSet;
use std::path::{Component, Path, PathBuf};

use serde::{Deserialize, Serialize};
use tracing::warn;
use ts_rs::TS;

use super::dedupe::LibraryKeys;
use super::types::{DownloadMode, ReplacedSong, SongFinderSettings};
use crate::SongTarget;
use crate::analyzer::{self, AnalysisQueue, QueuedStatus};
use crate::cache::CacheDir;
use crate::config::{AppConfig, LibrarySource};
use crate::library_db;
use crate::lyrics;
use crate::song::{TranscriptSource, build_song};
use crate::vendor::waiting_while_locked;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongFinderFolder {
    pub path: String,
    pub library_root: String,
    pub created_default: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum AnalysisState {
    None,
    Queued,
    Analyzing,
    Ready,
    Failed,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct JobAnalysis {
    pub state: AnalysisState,
    pub percent: Option<u32>,
    pub message: Option<String>,
}

/// Same default as the old helper, so songs it already saved there are found.
fn default_folder() -> PathBuf {
    dirs::home_dir()
        .unwrap_or_default()
        .join("Music")
        .join("노래방")
}

fn legacy_folder() -> Option<PathBuf> {
    let text =
        std::fs::read_to_string(dirs::home_dir()?.join(".nightingale-song-fetcher.json")).ok()?;
    let value: serde_json::Value = serde_json::from_str(&text).ok()?;
    let folder = value.get("folder")?.as_str()?;
    (!folder.is_empty()).then(|| PathBuf::from(folder))
}

pub(crate) fn folder_source() -> Option<(String, PathBuf)> {
    folder_source_in(AppConfig::load())
}

fn folder_source_in(config: AppConfig) -> Option<(String, PathBuf)> {
    config
        .library_sources
        .into_iter()
        .find_map(|entry| match entry.source {
            LibrarySource::Folder { path } => Some((entry.id, path)),
            _ => None,
        })
}

fn same_component(a: Component<'_>, b: Component<'_>) -> bool {
    if cfg!(windows) {
        a.as_os_str().to_string_lossy().to_lowercase()
            == b.as_os_str().to_string_lossy().to_lowercase()
    } else {
        a == b
    }
}

/// Component-wise prefix check; `root` itself counts as inside.
pub(crate) fn is_inside(child: &Path, root: &Path) -> bool {
    if child.components().any(|c| c == Component::ParentDir) {
        return false;
    }
    let mut child = child.components();
    root.components()
        .all(|r| child.next().is_some_and(|c| same_component(c, r)))
}

/// An existing directory inside the music folder, also after resolving
/// symlinks.
pub(crate) fn is_library_folder(path: &Path, root: &Path) -> bool {
    if !path.is_dir() || !is_inside(path, root) {
        return false;
    }
    match (std::fs::canonicalize(path), std::fs::canonicalize(root)) {
        (Ok(path), Ok(root)) => is_inside(&path, &root),
        _ => false,
    }
}

/// An existing file somewhere inside `folder`, also after resolving symlinks.
pub(crate) fn is_file_inside(file: &Path, folder: &Path) -> bool {
    file.is_file()
        && file
            .parent()
            .is_some_and(|dir| is_library_folder(dir, folder))
}

/// The saved folder when it is still a folder inside the music folder,
/// otherwise the music folder itself.
fn save_folder(saved: Option<&str>, root: &Path) -> PathBuf {
    saved
        .map(PathBuf::from)
        .filter(|path| is_library_folder(path, root))
        .unwrap_or_else(|| root.to_path_buf())
}

/// Resolves the save folder. Without a folder library this creates
/// `~/Music/노래방` and registers it; the old helper's own folder is taken
/// over once when it lies inside the music folder. A config that could not be
/// read is an error: taken for one without a folder library, registering
/// `~/Music/노래방` replaced the user's folder and removed its songs.
pub(crate) fn ensure_folder(settings: &mut SongFinderSettings) -> Result<SongFinderFolder, String> {
    let default_dir = default_folder();
    let config = AppConfig::load_readable().ok_or("config.json could not be read")?;
    let root = match folder_source_in(config) {
        Some((_, root)) => root,
        None => {
            std::fs::create_dir_all(&default_dir)
                .map_err(|e| format!("Failed to create the music folder: {e}"))?;
            crate::set_library_source(LibrarySource::Folder {
                path: default_dir.clone(),
            })?;
            settings.default_folder_created = true;
            default_dir.clone()
        }
    };

    if !settings.legacy_imported {
        settings.legacy_imported = true;
        if let Some(old) = legacy_folder().filter(|old| is_library_folder(old, &root)) {
            settings.folder = Some(old.to_string_lossy().into_owned());
        }
    }

    let path = save_folder(settings.folder.as_deref(), &root);
    Ok(SongFinderFolder {
        path: path.to_string_lossy().into_owned(),
        library_root: root.to_string_lossy().into_owned(),
        created_default: settings.default_folder_created && root == default_dir,
    })
}

/// Checks a folder the user picked; `Err("outside_library")` when it is not
/// inside the music folder.
pub(crate) fn validate_folder(path: &Path) -> Result<(), String> {
    let (_, root) = folder_source().ok_or("outside_library")?;
    if is_library_folder(path, &root) {
        Ok(())
    } else {
        Err("outside_library".to_string())
    }
}

pub(crate) trait LibraryOps: Send + Sync {
    /// Artist/title keys of the karaoke videos, or of every other song, so a
    /// TJ version and the original never count as the same download.
    fn keys(&self, karaoke: bool) -> LibraryKeys;
    fn add(&self, path: &Path, mode: DownloadMode) -> Result<String, String>;
    /// Removes the song that the one now at `new` replaces.
    fn remove_replaced(&self, old: &ReplacedSong, new: &Path);
}

pub(crate) struct RealLibrary;

impl LibraryOps for RealLibrary {
    fn keys(&self, karaoke: bool) -> LibraryKeys {
        let songs = library_db::load_all_songs().unwrap_or_else(|error| {
            warn!("[song-finder] could not read the library: {error}");
            Vec::new()
        });
        LibraryKeys::from_pairs(
            songs
                .into_iter()
                .filter(|song| {
                    (song.transcript_source == Some(TranscriptSource::Karaoke)) == karaoke
                })
                .map(|song| (song.artist, song.title)),
        )
    }

    /// Adds the file to the folder library and returns its file hash. A
    /// karaoke video is playable at once; anything else is queued for analysis
    /// whatever the auto-analyze setting says.
    fn add(&self, path: &Path, mode: DownloadMode) -> Result<String, String> {
        let is_video = mode != DownloadMode::Audio;
        let mut song = build_song(path, &CacheDir::new(), is_video).map_err(|e| e.to_string())?;
        song.source_id = folder_source().map(|(id, _)| id);
        // A file downloaded again to the same path replaces the old row,
        // which would otherwise keep the old hash and hide the new file.
        if let Some(source_id) = &song.source_id {
            library_db::delete_song_by_path(source_id, &path.to_string_lossy())
                .map_err(|e| e.to_string())?;
        }
        let inserted = library_db::insert_song(&song).map_err(|e| e.to_string())?;
        let listed_here = || {
            matches!(
                library_db::load_song_by_hash(&song.file_hash),
                Ok(Some(row)) if row.path == song.path
            )
        };
        if !inserted && !listed_here() {
            return Err("could not add the song to the library".to_string());
        }
        if mode == DownloadMode::Karaoke {
            lyrics::provide_karaoke_video(&song.file_hash)?;
        } else {
            analyzer::enqueue_one(&song.file_hash);
        }
        Ok(song.file_hash)
    }

    fn remove_replaced(&self, old: &ReplacedSong, new: &Path) {
        let path = Path::new(&old.path);
        // The new download got the old one's name when that file was gone.
        if path == new {
            forget_analysis(&old.hash);
        } else {
            remove_downloaded(path, Some(&old.hash));
        }
    }
}

/// Deletes the analysis of a file no library row has any more.
fn forget_analysis(hash: &str) {
    if !matches!(library_db::load_song_by_hash(hash), Ok(None)) {
        return;
    }
    let target = || SongTarget::Hashes {
        hashes: vec![hash.to_string()],
    };
    if let Err(error) = analyzer::cancel_analysis(target()) {
        warn!("[song-finder] could not cancel analysis: {error}");
    }
    if let Err(error) = analyzer::delete_cache(target()) {
        warn!("[song-finder] could not delete the analysis: {error}");
    }
}

/// Removes a file the song finder downloaded: its library row, its analysis
/// (unless another library row has the same file) and the file itself.
pub(crate) fn remove_downloaded(path: &Path, hash: Option<&str>) {
    let source = folder_source();
    if let Some((source_id, _)) = &source
        && let Err(error) = library_db::delete_song_by_path(source_id, &path.to_string_lossy())
    {
        warn!("[song-finder] could not remove the library row: {error}");
    }

    if let Some(hash) = hash {
        forget_analysis(hash);
    }

    if !source
        .as_ref()
        .is_some_and(|(_, root)| is_file_inside(path, root))
    {
        if path.exists() {
            warn!("[song-finder] kept the old file: it is not inside the music folder");
        }
        return;
    }
    // Its analysis, cancelled just now, may still have the file open for a
    // moment; left in the music folder, the next scan would add it again.
    if let Err(error) = waiting_while_locked(path, || std::fs::remove_file(path)) {
        warn!("[song-finder] could not delete the old file: {error}");
    }
}

/// Analysis progress for the finished jobs of one status poll.
pub(crate) struct AnalysisLookup {
    queue: AnalysisQueue,
    analyzed: HashSet<String>,
}

impl AnalysisLookup {
    pub(crate) fn load(hashes: &[String]) -> Self {
        let analyzed = library_db::load_songs_by_hashes(hashes)
            .unwrap_or_default()
            .into_iter()
            .filter(|song| song.is_analyzed)
            .map(|song| song.file_hash)
            .collect();
        Self {
            queue: AnalysisQueue::load(),
            analyzed,
        }
    }

    pub(crate) fn get(&self, hash: Option<&str>) -> JobAnalysis {
        let (state, percent, message) = match hash {
            None => (AnalysisState::None, None, None),
            Some(hash) => match self.queue.entries.get(hash) {
                Some(QueuedStatus::Queued) => (AnalysisState::Queued, None, None),
                Some(QueuedStatus::Analyzing(percent)) => {
                    (AnalysisState::Analyzing, u32::try_from(*percent).ok(), None)
                }
                Some(QueuedStatus::Failed(message)) => {
                    (AnalysisState::Failed, None, Some(message.clone()))
                }
                None if self.analyzed.contains(hash) => (AnalysisState::Ready, None, None),
                None => (AnalysisState::None, None, None),
            },
        };
        JobAnalysis {
            state,
            percent,
            message,
        }
    }
}
