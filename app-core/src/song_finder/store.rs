//! The persisted list of song finder jobs and the pure operations on it.

use std::collections::HashSet;
use std::path::Path;

use tracing::warn;

use super::dedupe::normalize_key;
use super::types::{
    DownloadMode, JobOrigin, JobStatus, ReplacedSong, SongFinderCandidate, SongFinderJob,
    SongFinderStore,
};

fn is_running(status: JobStatus) -> bool {
    matches!(
        status,
        JobStatus::Searching | JobStatus::Downloading | JobStatus::Adding
    )
}

fn new_job_id(now_ms: u64) -> String {
    format!("{now_ms:x}-{:06x}", rand::random::<u32>() & 0x00ff_ffff)
}

fn new_job(
    query: &str,
    mode: DownloadMode,
    origin: JobOrigin,
    chosen: Option<SongFinderCandidate>,
    now_ms: u64,
) -> SongFinderJob {
    SongFinderJob {
        id: new_job_id(now_ms),
        query: query.to_string(),
        mode,
        origin,
        status: JobStatus::Pending,
        progress: None,
        chosen,
        candidates: Vec::new(),
        file_path: None,
        file_hash: None,
        error: None,
        force: false,
        created_at_ms: now_ms,
        music_video_missing: false,
        replaces: None,
    }
}

impl SongFinderStore {
    /// Reads the store; a missing or unreadable file gives an empty store,
    /// which is not saved over a file that is there but could not be read.
    /// Jobs that were mid-flight when the app closed go back to pending.
    pub(crate) fn load_from(path: &Path) -> Self {
        let mut store = match crate::config::read_settings_file(path) {
            Ok(Some(bytes)) => serde_json::from_slice(&bytes).unwrap_or_else(|error| {
                warn!(
                    "[song-finder] ignoring unreadable {}: {error}",
                    path.display()
                );
                // Keep the damaged file for recovery instead of overwriting it.
                let aside = path.with_extension("json.damaged");
                if let Err(rename) = std::fs::rename(path, &aside) {
                    warn!("[song-finder] could not keep {}: {rename}", aside.display());
                }
                Self::default()
            }),
            Ok(None) => Self::default(),
            Err(error) => {
                warn!(
                    "[song-finder] could not read {} ({error}); not saving over it",
                    path.display()
                );
                Self {
                    read_failed: true,
                    ..Self::default()
                }
            }
        };
        store.reset_interrupted();
        if !store.settings.video_default_applied {
            store.settings.video_default_applied = true;
            store.settings.mode = DownloadMode::Video;
        }
        store
    }

    pub(crate) fn save_to(&self, path: &Path) -> std::io::Result<()> {
        if self.read_failed {
            return Err(std::io::Error::other(
                "the job list could not be read at start; not saving over it",
            ));
        }
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let json = serde_json::to_string_pretty(self).map_err(std::io::Error::other)?;
        crate::config::write_atomic(path, json.as_bytes())
    }

    pub(crate) fn reset_interrupted(&mut self) {
        for job in &mut self.jobs {
            if is_running(job.status) {
                job.status = JobStatus::Pending;
                job.progress = None;
            }
        }
    }

    /// Adds a job for a picked result. The same video picked again for the
    /// same mode while its first job has not finished gives that job's id
    /// instead of a second job, which would download it again as "(2)".
    pub(crate) fn add_single(
        &mut self,
        query: &str,
        mode: DownloadMode,
        candidate: SongFinderCandidate,
        now_ms: u64,
    ) -> String {
        if let Some(job) = self
            .unfinished(mode)
            .find(|job| job.chosen.as_ref().is_some_and(|c| c.id == candidate.id))
        {
            return job.id.clone();
        }
        let job = new_job(
            query.trim(),
            mode,
            JobOrigin::Single,
            Some(candidate),
            now_ms,
        );
        let id = job.id.clone();
        self.jobs.push(job);
        id
    }

    /// One job per non-empty line; lines that differ only in spacing,
    /// case or symbols are added once (first spelling kept).
    pub(crate) fn add_batch(&mut self, text: &str, mode: DownloadMode, now_ms: u64) -> Vec<String> {
        let mut seen = HashSet::new();
        let mut ids = Vec::new();
        for line in text.lines().map(str::trim).filter(|line| !line.is_empty()) {
            let key = normalize_key(line);
            if key.is_empty() || !seen.insert(key) {
                continue;
            }
            let job = new_job(line, mode, JobOrigin::Batch, None, now_ms);
            ids.push(job.id.clone());
            self.jobs.push(job);
        }
        ids
    }

    /// Jobs of `mode` that are still waiting or running.
    fn unfinished(&self, mode: DownloadMode) -> impl Iterator<Item = &SongFinderJob> {
        self.jobs.iter().filter(move |job| {
            job.mode == mode && (job.status == JobStatus::Pending || is_running(job.status))
        })
    }

    /// Videos the library already has, and those another unfinished job of
    /// `mode` is about to download: a song searched for while its own pick
    /// still waits in the list counts as one we have, so it is not
    /// downloaded twice.
    pub(crate) fn taken_ids(&self, except: &str, mode: DownloadMode) -> Vec<String> {
        let mut ids = self.downloaded_ids.clone();
        ids.extend(
            self.unfinished(mode)
                .filter(|job| job.id != except)
                .filter_map(|job| job.chosen.as_ref().map(|chosen| chosen.id.clone())),
        );
        ids
    }

    pub(crate) fn next_pending(&self) -> Option<String> {
        self.jobs
            .iter()
            .find(|job| job.status == JobStatus::Pending)
            .map(|job| job.id.clone())
    }

    pub(crate) fn job_mut(&mut self, id: &str) -> Option<&mut SongFinderJob> {
        self.jobs.iter_mut().find(|job| job.id == id)
    }

    pub(crate) fn retry(&mut self, id: &str, force: bool) -> Result<(), String> {
        let job = self.job_mut(id).ok_or("job_not_found")?;
        // The second press of a double click.
        if job.status == JobStatus::Pending || is_running(job.status) {
            return Ok(());
        }
        if !matches!(job.status, JobStatus::Failed | JobStatus::Skipped) {
            return Err("job_not_retryable".into());
        }
        job.status = JobStatus::Pending;
        job.progress = None;
        job.error = None;
        job.force = job.force || force;
        Ok(())
    }

    /// Points the job at another candidate. The song it added to the library
    /// stays there until the new one is in; a download it could not add is
    /// returned, so the caller can delete it.
    pub(crate) fn replace(
        &mut self,
        id: &str,
        candidate: SongFinderCandidate,
    ) -> Result<Option<String>, String> {
        let job = self.job_mut(id).ok_or("job_not_found")?;
        let removing_old = job.status == JobStatus::Done && job.replaces.is_some();
        if is_running(job.status) || removing_old {
            return Err("job_running".into());
        }
        let video_id = job.chosen.replace(candidate).map(|chosen| chosen.id);
        let not_added = match (job.file_path.take(), job.file_hash.take()) {
            (Some(path), Some(hash)) => {
                job.replaces = Some(ReplacedSong {
                    path,
                    hash,
                    video_id,
                });
                None
            }
            (path, _) => path,
        };
        job.status = JobStatus::Pending;
        job.progress = None;
        job.error = None;
        job.force = true;
        Ok(not_added)
    }

    /// Marks the job done with the song it added, and returns the song that
    /// one replaces, for the caller to remove.
    pub(crate) fn finish(
        &mut self,
        id: &str,
        path: &Path,
        hash: String,
        video_id: &str,
    ) -> Option<ReplacedSong> {
        let replaced = self.job_mut(id).and_then(|job| {
            job.status = JobStatus::Done;
            job.progress = None;
            job.error = None;
            job.file_path = Some(path.to_string_lossy().into_owned());
            job.file_hash = Some(hash);
            job.replaces.clone()
        });
        // The replaced video was the wrong song, so it no longer counts as
        // one the library already has.
        if let Some(wrong_pick) = replaced.as_ref().and_then(|old| old.video_id.as_ref()) {
            self.downloaded_ids.retain(|id| id != wrong_pick);
        }
        if !self.downloaded_ids.iter().any(|id| id == video_id) {
            self.downloaded_ids.push(video_id.to_string());
        }
        replaced
    }

    pub(crate) fn remove(&mut self, id: &str) -> Result<SongFinderJob, String> {
        let index = self
            .jobs
            .iter()
            .position(|job| job.id == id)
            .ok_or("job_not_found")?;
        // A job that is searching or downloading can be cancelled; the caller
        // stops its process. Adding to the library is too short to interrupt.
        if self.jobs[index].status == JobStatus::Adding {
            return Err("job_running".into());
        }
        Ok(self.jobs.remove(index))
    }

    /// Drops skipped jobs and done jobs whose song is ready to sing.
    pub(crate) fn clear_finished(&mut self, is_playable: &dyn Fn(&str) -> bool) {
        self.jobs.retain(|job| match job.status {
            JobStatus::Skipped => false,
            JobStatus::Done => !job.file_hash.as_deref().is_some_and(is_playable),
            _ => true,
        });
    }
}

#[cfg(test)]
mod tests {
    use std::path::Path;

    use super::super::types::{DownloadMode, JobStatus, SongFinderCandidate, SongFinderStore};

    fn candidate(id: &str) -> SongFinderCandidate {
        SongFinderCandidate {
            id: id.to_string(),
            url: format!("https://www.youtube.com/watch?v={id}"),
            title: "아이유 - 좋은 날".to_string(),
            channel: "아이유".to_string(),
            duration: Some(233.0),
            views: None,
            score: 90.0,
            notes: Vec::new(),
            artist: "아이유".to_string(),
            song_title: "좋은 날".to_string(),
            already_have: false,
        }
    }

    #[test]
    fn the_same_pick_added_twice_gives_one_job() {
        let mut store = SongFinderStore::default();
        let first = store.add_single("좋은 날", DownloadMode::Video, candidate("abcdefghijk"), 1);
        let again = store.add_single("좋은날", DownloadMode::Video, candidate("abcdefghijk"), 2);
        assert_eq!(first, again);
        assert_eq!(store.jobs.len(), 1);

        // Another mode is another file; a finished or failed job may be
        // downloaded again on purpose.
        store.add_single("좋은 날", DownloadMode::Audio, candidate("abcdefghijk"), 3);
        assert_eq!(store.jobs.len(), 2);
        store.jobs[0].status = JobStatus::Failed;
        let retry = store.add_single("좋은 날", DownloadMode::Video, candidate("abcdefghijk"), 4);
        assert_ne!(retry, first);
        assert_eq!(store.jobs.len(), 3);
    }

    #[test]
    fn a_video_another_job_will_download_counts_as_taken() {
        let mut store = SongFinderStore::default();
        store.downloaded_ids.push("downloaded1".to_string());
        let batch = store.add_batch("좋은 날", DownloadMode::Video, 1)[0].clone();
        let single = store.add_single("좋은 날", DownloadMode::Video, candidate("abcdefghijk"), 2);
        store.add_single("좋은 날", DownloadMode::Audio, candidate("audioonly11"), 3);

        let taken = store.taken_ids(&batch, DownloadMode::Video);
        assert_eq!(taken, ["downloaded1", "abcdefghijk"]);
        // A job's own pick is not taken from itself.
        assert_eq!(
            store.taken_ids(&single, DownloadMode::Video),
            ["downloaded1"]
        );
        // A pick whose job failed is free again.
        store.job_mut(&single).expect("job").status = JobStatus::Failed;
        assert_eq!(store.taken_ids(&batch, DownloadMode::Video), ["downloaded1"]);
    }

    #[test]
    fn a_replaced_song_is_given_up_only_once_the_new_one_is_in() {
        let mut store = SongFinderStore::default();
        let id = store.add_single("좋은 날", DownloadMode::Video, candidate("wrongsong11"), 1);
        let added = Path::new("/m/wrong.mp4");
        assert_eq!(store.finish(&id, added, "old".into(), "wrongsong11"), None);

        // The new download fails, another one cannot be added to the library.
        assert_eq!(store.replace(&id, candidate("unavailable")), Ok(None));
        store.job_mut(&id).expect("job").status = JobStatus::Failed;
        assert_eq!(
            store.downloaded_ids,
            ["wrongsong11"],
            "still in the library"
        );
        store.job_mut(&id).expect("job").file_path = Some("/m/not added.mp4".into());
        assert_eq!(
            store.replace(&id, candidate("rightsong11")),
            Ok(Some("/m/not added.mp4".into()))
        );

        let old = store
            .finish(&id, Path::new("/m/right.mp4"), "new".into(), "rightsong11")
            .expect("the song to remove");
        assert_eq!(
            (old.path.as_str(), old.hash.as_str()),
            ("/m/wrong.mp4", "old")
        );
        assert_eq!(store.downloaded_ids, ["rightsong11"]);
        assert!(store.replace(&id, candidate("othersong11")).is_err());
    }

    #[test]
    fn a_second_press_on_retry_is_no_error() {
        let mut store = SongFinderStore::default();
        let id = store.add_single("좋은 날", DownloadMode::Video, candidate("abcdefghijk"), 1);
        store.job_mut(&id).expect("job").status = JobStatus::Failed;

        assert_eq!(store.retry(&id, false), Ok(()));
        assert_eq!(store.retry(&id, false), Ok(()));
        store.job_mut(&id).expect("job").status = JobStatus::Downloading;
        assert_eq!(store.retry(&id, false), Ok(()));
        assert_eq!(store.jobs[0].status, JobStatus::Downloading);
        store.job_mut(&id).expect("job").status = JobStatus::Done;
        assert!(store.retry(&id, false).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn a_job_list_that_cannot_be_read_is_not_saved_over() {
        let dir = std::env::temp_dir().join(format!(
            "nightingale-song-finder-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        std::fs::create_dir_all(&dir).expect("dir");
        // A link to itself is there but never reads, as a file a virus
        // scanner holds open does on Windows.
        let path = dir.join("song_finder.json");
        std::os::unix::fs::symlink("song_finder.json", &path).expect("link");

        let mut store = SongFinderStore::load_from(&path);
        store.add_batch("좋은 날", DownloadMode::Video, 1);
        let saved = store.save_to(&path);

        let kept = path
            .symlink_metadata()
            .expect("meta")
            .file_type()
            .is_symlink();
        assert!(kept, "the job history was saved over");
        assert!(saved.is_err());

        let fresh = dir.join("fresh.json");
        let mut store = SongFinderStore::load_from(&fresh);
        store.add_batch("좋은 날", DownloadMode::Video, 1);
        store.save_to(&fresh).expect("a missing file is saved");
        assert_eq!(SongFinderStore::load_from(&fresh).jobs, store.jobs);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
