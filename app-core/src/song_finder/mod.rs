//! In-app song finder: search YouTube, download, add to the library and
//! queue analysis.

mod dedupe;
mod env;
mod library;
mod runner;
mod song_length;
mod store;
mod tj;
mod types;
mod worker;

use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use ts_rs::TS;

pub use env::{EnvState, SongFinderEnv};
pub use library::{AnalysisState, JobAnalysis, SongFinderFolder};
pub(crate) use tj::{
    TjSong, TjVideo, discard_tj_video, note_tj_video_unreadable, set_tj_allowed, tj_allowed,
    tj_cache_files, tj_video_for_song,
};
pub use types::{
    DownloadMode, JobError, JobOrigin, JobStatus, ReplacedSong, SongFinderCandidate, SongFinderJob,
    SongFinderSettings,
};

use dedupe::mark_already_have;
use env::env_status;
pub(crate) use env::repair_if_damaged;
use library::{
    AnalysisLookup, LibraryOps, RealLibrary, ensure_folder, folder_source, remove_downloaded,
    validate_folder,
};
use runner::{FinderRunner, PythonRunner, search_for_mode};
use types::SongFinderStore;
use worker::{ensure_worker, lock_store, persist};

const MAX_BATCH_LINES: usize = 500;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongFinderJobView {
    #[serde(flatten)]
    pub job: SongFinderJob,
    pub analysis: JobAnalysis,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongFinderStatus {
    pub env: SongFinderEnv,
    pub settings: SongFinderSettings,
    pub folder: Option<SongFinderFolder>,
    pub jobs: Vec<SongFinderJobView>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SearchResponse {
    pub candidates: Vec<SongFinderCandidate>,
    /// The mode the results were ranked for: audio when a music video
    /// search found no music video.
    pub mode: DownloadMode,
    pub error: Option<JobError>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct RecognizeResponse {
    pub text: Option<String>,
    pub error: Option<JobError>,
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| u64::try_from(elapsed.as_millis()).unwrap_or(u64::MAX))
        .unwrap_or_default()
}

fn env_ready() -> bool {
    env_status().state == EnvState::Ready
}

fn not_ready() -> JobError {
    JobError::new("not_ready", "the song finder is not prepared yet")
}

/// Only YouTube videos are downloaded: the URL is rebuilt from a checked
/// video id instead of trusting the one sent by the client.
fn checked_candidate(mut candidate: SongFinderCandidate) -> Result<SongFinderCandidate, String> {
    let id_ok = candidate.id.len() == 11
        && candidate
            .id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
    if !id_ok {
        return Err("invalid_candidate".to_string());
    }
    candidate.url = format!("https://www.youtube.com/watch?v={}", candidate.id);
    Ok(candidate)
}

fn save_settings_change(store: &mut SongFinderStore) -> Option<SongFinderFolder> {
    let before = store.settings.clone();
    let folder = ensure_folder(&mut store.settings)
        .map_err(|error| tracing::warn!("[song-finder] save folder unavailable: {error}"))
        .ok();
    if store.settings != before {
        persist(store);
    }
    folder
}

pub fn song_finder_status() -> SongFinderStatus {
    let env = env_status();
    let mut store = lock_store();
    let folder = save_settings_change(&mut store);
    let settings = store.settings.clone();
    let jobs = store.jobs.clone();
    let has_pending = store.next_pending().is_some();
    drop(store);

    if env.state == EnvState::Ready && has_pending {
        ensure_worker();
    }
    let hashes: Vec<String> = jobs
        .iter()
        .filter_map(|job| job.file_hash.clone())
        .collect();
    let lookup = AnalysisLookup::load(&hashes);
    let jobs = jobs
        .into_iter()
        .map(|job| SongFinderJobView {
            analysis: lookup.get(job.file_hash.as_deref()),
            job,
        })
        .collect();
    SongFinderStatus {
        env,
        settings,
        folder,
        jobs,
    }
}

/// Carries on with songs left in the list when the app was closed.
pub(crate) fn song_finder_resume() {
    worker::finish_replacements();
    if env_ready() && lock_store().next_pending().is_some() {
        ensure_worker();
    }
}

pub fn song_finder_prepare() {
    env::start_prepare();
}

pub fn song_finder_search(query: &str, mode: DownloadMode) -> SearchResponse {
    let failed = |error| SearchResponse {
        candidates: Vec::new(),
        mode,
        error: Some(error),
    };
    if !env_ready() {
        return failed(not_ready());
    }
    let query = query.trim();
    if query.is_empty() {
        return failed(JobError::new("no_results", ""));
    }
    let song_length = || song_length::typed_song_length(query);
    match search_for_mode(&PythonRunner, query, mode, &song_length) {
        Ok((mut candidates, ranked_for)) if !candidates.is_empty() => {
            let downloaded_ids = lock_store().downloaded_ids.clone();
            mark_already_have(
                &mut candidates,
                &RealLibrary.keys(mode == DownloadMode::Karaoke),
                &downloaded_ids,
            );
            SearchResponse {
                candidates,
                mode: ranked_for,
                error: None,
            }
        }
        Ok(_) => failed(JobError::new("no_results", query)),
        Err(error) => failed(error),
    }
}

pub fn song_finder_add(
    query: &str,
    mode: DownloadMode,
    candidate: SongFinderCandidate,
) -> Result<String, String> {
    if !env_ready() {
        return Err("not_ready".to_string());
    }
    let candidate = checked_candidate(candidate)?;
    let mut store = lock_store();
    let id = store.add_single(query, mode, candidate, now_ms());
    persist(&store);
    drop(store);
    ensure_worker();
    Ok(id)
}

pub fn song_finder_add_batch(text: &str, mode: DownloadMode) -> Result<Vec<String>, String> {
    if !env_ready() {
        return Err("not_ready".to_string());
    }
    if text.lines().filter(|line| !line.trim().is_empty()).count() > MAX_BATCH_LINES {
        return Err("too_many_lines".to_string());
    }
    let mut store = lock_store();
    let ids = store.add_batch(text, mode, now_ms());
    persist(&store);
    drop(store);
    ensure_worker();
    Ok(ids)
}

pub fn song_finder_retry(id: &str, force: bool) -> Result<(), String> {
    let mut store = lock_store();
    store.retry(id, force)?;
    persist(&store);
    drop(store);
    ensure_worker();
    Ok(())
}

/// Downloads another candidate for a job; the song it added before is removed
/// from the library and disk once the new one is there.
pub fn song_finder_replace(id: &str, candidate: SongFinderCandidate) -> Result<(), String> {
    let candidate = checked_candidate(candidate)?;
    let mut store = lock_store();
    let not_added = store.replace(id, candidate)?;
    persist(&store);
    drop(store);
    if let Some(path) = not_added {
        remove_downloaded(Path::new(&path), None);
    }
    ensure_worker();
    Ok(())
}

/// Removes the job from the list; a downloaded file stays. A job that is
/// still searching or downloading is cancelled and its process stopped.
pub fn song_finder_remove(id: &str) -> Result<(), String> {
    let mut store = lock_store();
    let removed = store.remove(id)?;
    persist(&store);
    drop(store);
    if matches!(
        removed.status,
        JobStatus::Searching | JobStatus::Downloading
    ) {
        worker::cancel_job(&removed.id);
    }
    Ok(())
}

/// Stops every song finder process; called when the app exits so downloads
/// do not finish behind its back and come back as duplicates.
pub(crate) fn song_finder_shutdown() {
    runner::shut_down();
}

pub fn song_finder_clear_finished() -> Result<(), String> {
    let mut store = lock_store();
    let hashes: Vec<String> = store
        .jobs
        .iter()
        .filter_map(|job| job.file_hash.clone())
        .collect();
    let lookup = AnalysisLookup::load(&hashes);
    store.clear_finished(&|hash| lookup.get(Some(hash)).state == AnalysisState::Ready);
    persist(&store);
    Ok(())
}

pub fn song_finder_recognize(pcm16k_le: &[u8]) -> RecognizeResponse {
    if !env_ready() {
        return RecognizeResponse {
            text: None,
            error: Some(not_ready()),
        };
    }
    match PythonRunner.recognize(pcm16k_le) {
        Ok(text) => RecognizeResponse {
            text: Some(text),
            error: None,
        },
        Err(error) => RecognizeResponse {
            text: None,
            error: Some(error),
        },
    }
}

/// Where imported songs are written.
pub(crate) struct ImportFolder {
    pub path: PathBuf,
    pub source_id: Option<String>,
    /// The folder library was registered just now, which starts a scan.
    pub registered: bool,
}

/// The folder imported songs are written to, with the folder library's source
/// id. Creates and registers `~/Music/노래방` when no folder library exists.
pub(crate) fn import_folder() -> Result<ImportFolder, String> {
    let registered = folder_source().is_none();
    let mut store = lock_store();
    let before = store.settings.clone();
    let folder = ensure_folder(&mut store.settings)?;
    if store.settings != before {
        persist(&store);
    }
    drop(store);
    Ok(ImportFolder {
        path: PathBuf::from(folder.path),
        source_id: folder_source().map(|(id, _)| id),
        registered,
    })
}

/// Saves a new download folder; it must be a folder inside the music folder.
pub fn song_finder_set_folder(path: &str) -> Result<SongFinderFolder, String> {
    validate_folder(Path::new(path))?;
    let mut store = lock_store();
    store.settings.folder = Some(path.to_string());
    let folder = ensure_folder(&mut store.settings)?;
    persist(&store);
    Ok(folder)
}

pub fn song_finder_set_preferences(mode: DownloadMode, auto_download: bool) -> Result<(), String> {
    let mut store = lock_store();
    store.settings.mode = mode;
    store.settings.auto_download = auto_download;
    persist(&store);
    Ok(())
}
