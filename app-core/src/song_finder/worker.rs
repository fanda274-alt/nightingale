//! The single background thread that works through pending jobs one by one,
//! and the process-wide job store it shares with the commands.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard, OnceLock};

use tracing::warn;

use super::dedupe::mark_already_have;
use super::env::{EnvState, env_status};
use super::library::{LibraryOps, RealLibrary, ensure_folder, is_file_inside};
use super::runner::{DownloadedFile, FinderRunner, PythonRunner, search_for_mode};
use super::types::{
    DownloadMode, JobError, JobStatus, ReplacedSong, SongFinderCandidate, SongFinderJob,
    SongFinderStore,
};
use crate::cache::nightingale_dir;

static STORE: OnceLock<Mutex<SongFinderStore>> = OnceLock::new();
static WORKER_RUNNING: AtomicBool = AtomicBool::new(false);
/// Stops the processes of job `id` after it was removed.
pub(crate) fn cancel_job(id: &str) {
    super::runner::stop_job(id);
}

fn job_exists(id: &str) -> bool {
    lock_store().job_mut(id).is_some()
}

fn cancelled() -> JobError {
    JobError::new("cancelled", "the job was removed")
}

fn store_path() -> PathBuf {
    nightingale_dir().join("song_finder.json")
}

pub(crate) fn lock_store() -> MutexGuard<'static, SongFinderStore> {
    STORE
        .get_or_init(|| Mutex::new(SongFinderStore::load_from(&store_path())))
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

pub(crate) fn persist(store: &SongFinderStore) {
    if let Err(error) = store.save_to(&store_path()) {
        warn!("[song-finder] could not save the job list: {error}");
    }
}

/// Changes one job under the lock; `save` writes the list to disk. A job
/// that was removed meanwhile is left alone.
fn update_job(save: bool, id: &str, change: impl FnOnce(&mut SongFinderJob)) -> bool {
    let mut store = lock_store();
    let Some(job) = store.job_mut(id) else {
        return false;
    };
    change(job);
    if save {
        persist(&store);
    }
    true
}

fn set_status(id: &str, status: JobStatus) {
    update_job(true, id, |job| {
        job.status = status;
        job.progress = None;
    });
}

/// Runs one job to the end. Searching, downloading and adding each persist
/// once; download progress stays in memory.
fn process_job(id: &str, runner: &dyn FinderRunner, lib: &dyn LibraryOps, folder: &Path) {
    let input = {
        let store = lock_store();
        store
            .jobs
            .iter()
            .find(|job| job.id == id)
            .map(|job| JobInput {
                query: job.query.clone(),
                mode: job.mode,
                chosen: job.chosen.clone(),
                force: job.force,
                kept_file: job.file_path.clone().filter(|_| job.file_hash.is_none()),
                music_video_missing: job.music_video_missing,
            })
    };
    let Some(input) = input else {
        return;
    };

    let result = super::runner::for_job(id, || run_job(id, input, runner, lib, folder));
    if let Err(error) = result {
        if super::runner::shutting_down() {
            // The app is closing and stopped this job; it stays as it was and
            // is picked up again on the next start.
            return;
        }
        update_job(true, id, |job| {
            job.status = JobStatus::Failed;
            job.progress = None;
            job.error = Some(error);
        });
    }
}

struct JobInput {
    query: String,
    mode: DownloadMode,
    chosen: Option<SongFinderCandidate>,
    force: bool,
    /// A file an earlier try downloaded but could not add to the library.
    kept_file: Option<String>,
    music_video_missing: bool,
}

/// Errors after which another upload of the same song may still download.
const UNDOWNLOADABLE_VIDEO: [&str; 3] = ["age_restricted", "geo_blocked", "unavailable"];

fn download(
    id: &str,
    candidate: &SongFinderCandidate,
    download_mode: DownloadMode,
    requested: DownloadMode,
    runner: &dyn FinderRunner,
    folder: &Path,
) -> Result<DownloadedFile, JobError> {
    // Checked and marked under one lock: a removal either comes first or
    // sees the job downloading and stops it.
    let started = update_job(true, id, |job| {
        job.chosen = Some(candidate.clone());
        job.status = JobStatus::Downloading;
        job.progress = None;
        job.music_video_missing = download_mode != requested;
    });
    if !started {
        return Err(cancelled());
    }
    runner.download(&candidate.url, download_mode, folder, &mut |percent| {
        update_job(false, id, |job| job.progress = percent);
    })
}

/// The best audio upload of the song other than `failed`, for when its music
/// video cannot be downloaded.
fn audio_fallback(
    id: &str,
    query: &str,
    mode: DownloadMode,
    failed: &SongFinderCandidate,
    runner: &dyn FinderRunner,
    lib: &dyn LibraryOps,
) -> Result<Option<SongFinderCandidate>, JobError> {
    let length = super::song_length::typed_song_length(query);
    let mut candidates = runner.search(query, DownloadMode::Audio, length)?;
    let downloaded_ids = lock_store().taken_ids(id, mode);
    mark_already_have(&mut candidates, &lib.keys(false), &downloaded_ids);
    Ok(candidates
        .into_iter()
        .find(|candidate| candidate.id != failed.id))
}

fn run_job(
    id: &str,
    input: JobInput,
    runner: &dyn FinderRunner,
    lib: &dyn LibraryOps,
    folder: &Path,
) -> Result<(), JobError> {
    let JobInput {
        query,
        mode,
        chosen,
        force,
        kept_file,
        music_video_missing,
    } = input;

    // A retry after the adding step failed adds the file it already has
    // instead of downloading a second copy.
    if let (Some(path), Some(chosen)) = (kept_file, chosen.as_ref()) {
        let path = PathBuf::from(path);
        if path.is_file() && is_file_inside(&path, folder) {
            let download_mode = if music_video_missing {
                DownloadMode::Audio
            } else {
                chosen.download_mode(mode)
            };
            let file = DownloadedFile {
                path,
                artist: String::new(),
                title: String::new(),
                video_id: chosen.id.clone(),
            };
            return add_to_library(id, &file, download_mode, lib);
        }
    }

    let picked_by_search = chosen.is_none();
    let chosen = match chosen {
        Some(chosen) => chosen,
        None => {
            set_status(id, JobStatus::Searching);
            let song_length = || super::song_length::typed_song_length(&query);
            let (mut candidates, _) = search_for_mode(runner, &query, mode, &song_length)?;
            let downloaded_ids = lock_store().taken_ids(id, mode);
            let keys = lib.keys(mode == DownloadMode::Karaoke);
            mark_already_have(&mut candidates, &keys, &downloaded_ids);
            let top = candidates
                .first()
                .cloned()
                .ok_or_else(|| JobError::new("no_results", query.as_str()))?;
            let skip = !force && top.already_have;
            update_job(true, id, |job| {
                job.candidates = candidates;
                job.chosen = Some(top.clone());
                if skip {
                    job.status = JobStatus::Skipped;
                }
            });
            if skip {
                return Ok(());
            }
            top
        }
    };

    let mut download_mode = chosen.download_mode(mode);
    let file = match download(id, &chosen, download_mode, mode, runner, folder) {
        Err(error)
            if picked_by_search
                && download_mode == DownloadMode::Video
                && UNDOWNLOADABLE_VIDEO.contains(&error.code.as_str()) =>
        {
            let Some(fallback) = audio_fallback(id, &query, mode, &chosen, runner, lib)? else {
                return Err(error);
            };
            if !force && fallback.already_have {
                update_job(true, id, |job| {
                    job.chosen = Some(fallback);
                    job.status = JobStatus::Skipped;
                });
                return Ok(());
            }
            download_mode = DownloadMode::Audio;
            download(id, &fallback, download_mode, mode, runner, folder)?
        }
        result => result?,
    };

    if !is_file_inside(&file.path, folder) {
        return Err(JobError::new(
            "download_failed",
            "the download was not saved in the save folder",
        ));
    }

    if !job_exists(id) {
        // Removed while the download finished: drop the file it left.
        if let Err(error) = std::fs::remove_file(&file.path) {
            warn!("[song-finder] could not remove a cancelled download: {error}");
        }
        return Ok(());
    }
    // Keep the path first, so a retry after a failed add reuses the file.
    update_job(true, id, |job| {
        job.file_path = Some(file.path.to_string_lossy().into_owned());
        job.file_hash = None;
    });
    add_to_library(id, &file, download_mode, lib)
}

fn add_to_library(
    id: &str,
    file: &DownloadedFile,
    download_mode: DownloadMode,
    lib: &dyn LibraryOps,
) -> Result<(), JobError> {
    set_status(id, JobStatus::Adding);
    let hash = lib
        .add(&file.path, download_mode)
        .map_err(|message| JobError::new("add_failed", message))?;

    let mut store = lock_store();
    let replaced = store.finish(id, &file.path, hash, &file.video_id);
    persist(&store);
    drop(store);
    if let Some(old) = replaced {
        remove_replaced(id, &old, &file.path, lib);
    }
    Ok(())
}

fn remove_replaced(id: &str, old: &ReplacedSong, new: &Path, lib: &dyn LibraryOps) {
    lib.remove_replaced(old, new);
    update_job(true, id, |job| job.replaces = None);
}

/// Removes the songs whose replacement was in the library when the app was
/// closed, just before they went.
pub(crate) fn finish_replacements() {
    let unfinished: Vec<SongFinderJob> = lock_store()
        .jobs
        .iter()
        .filter(|job| job.status == JobStatus::Done && job.replaces.is_some())
        .cloned()
        .collect();
    for job in unfinished {
        if let (Some(old), Some(new)) = (&job.replaces, &job.file_path) {
            remove_replaced(&job.id, old, Path::new(new), &RealLibrary);
        }
    }
}

fn next_job() -> Option<(String, Result<PathBuf, String>)> {
    if super::runner::shutting_down() {
        return None;
    }
    if env_status().state != EnvState::Ready {
        return None;
    }
    let mut store = lock_store();
    let id = store.next_pending()?;
    let before = store.settings.clone();
    let folder = ensure_folder(&mut store.settings).map(|folder| PathBuf::from(folder.path));
    if store.settings != before {
        persist(&store);
    }
    Some((id, folder))
}

/// A panic in one job used to end the worker thread with `WORKER_RUNNING`
/// still set, so no song was searched or downloaded again until restart, and
/// the job stayed in the list as running.
fn process_job_guarded(id: &str, folder: &Path) {
    let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        process_job(id, &PythonRunner, &RealLibrary, folder);
    }));
    if let Err(payload) = outcome {
        let message = payload
            .downcast_ref::<&str>()
            .map(|s| (*s).to_string())
            .or_else(|| payload.downcast_ref::<String>().cloned())
            .unwrap_or_else(|| "unknown panic".to_string());
        warn!("[song-finder] job {id} stopped by a panic: {message}");
        update_job(true, id, |job| {
            job.status = JobStatus::Failed;
            job.progress = None;
            job.error = Some(JobError::new("internal", message));
        });
    }
}

/// Starts the worker thread unless one is running. It stops when no job is
/// pending or the environment is not ready.
pub(crate) fn ensure_worker() {
    if WORKER_RUNNING.swap(true, Ordering::SeqCst) {
        return;
    }
    std::thread::spawn(|| {
        loop {
            while let Some((id, folder)) = next_job() {
                match folder {
                    Ok(folder) => process_job_guarded(&id, &folder),
                    Err(message) => {
                        update_job(true, &id, |job| {
                            job.status = JobStatus::Failed;
                            job.error = Some(JobError::new("folder", message));
                        });
                    }
                }
            }
            WORKER_RUNNING.store(false, Ordering::SeqCst);
            // A job added after the last check must not wait for the next one.
            if next_job().is_none() || WORKER_RUNNING.swap(true, Ordering::SeqCst) {
                break;
            }
        }
    });
}
