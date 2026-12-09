//! The persisted list of song finder jobs and the pure operations on it.

use std::collections::HashSet;
use std::path::Path;

use tracing::warn;

use super::dedupe::normalize_key;
use super::types::{
    DownloadMode, JobOrigin, JobStatus, SongFinderCandidate, SongFinderJob, SongFinderStore,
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
    }
}

impl SongFinderStore {
    /// Reads the store; a missing or unreadable file gives an empty store.
    /// Jobs that were mid-flight when the app closed go back to pending.
    pub(crate) fn load_from(path: &Path) -> Self {
        let mut store = match std::fs::read_to_string(path) {
            Ok(text) => serde_json::from_str(&text).unwrap_or_else(|error| {
                warn!("[song-finder] ignoring unreadable {}: {error}", path.display());
                Self::default()
            }),
            Err(_) => Self::default(),
        };
        store.reset_interrupted();
        store
    }

    pub(crate) fn save_to(&self, path: &Path) -> std::io::Result<()> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let json = serde_json::to_string_pretty(self).map_err(std::io::Error::other)?;
        let tmp = path.with_extension("json.tmp");
        std::fs::write(&tmp, json)?;
        std::fs::rename(&tmp, path)
    }

    pub(crate) fn reset_interrupted(&mut self) {
        for job in &mut self.jobs {
            if is_running(job.status) {
                job.status = JobStatus::Pending;
                job.progress = None;
            }
        }
    }

    pub(crate) fn add_single(
        &mut self,
        query: &str,
        mode: DownloadMode,
        candidate: SongFinderCandidate,
        now_ms: u64,
    ) -> String {
        let job = new_job(query.trim(), mode, JobOrigin::Single, Some(candidate), now_ms);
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
        if !matches!(job.status, JobStatus::Failed | JobStatus::Skipped) {
            return Err("job_not_retryable".into());
        }
        job.status = JobStatus::Pending;
        job.progress = None;
        job.error = None;
        job.force = job.force || force;
        Ok(())
    }

    /// Points the job at another candidate and returns the file it had
    /// downloaded before, so the caller can delete it.
    pub(crate) fn replace(
        &mut self,
        id: &str,
        candidate: SongFinderCandidate,
    ) -> Result<Option<(String, Option<String>)>, String> {
        let job = self.job_mut(id).ok_or("job_not_found")?;
        if is_running(job.status) {
            return Err("job_running".into());
        }
        let old = job.file_path.take().map(|path| (path, job.file_hash.take()));
        job.chosen = Some(candidate);
        job.status = JobStatus::Pending;
        job.progress = None;
        job.error = None;
        job.force = true;
        Ok(old)
    }

    pub(crate) fn remove(&mut self, id: &str) -> Result<SongFinderJob, String> {
        let index = self
            .jobs
            .iter()
            .position(|job| job.id == id)
            .ok_or("job_not_found")?;
        if is_running(self.jobs[index].status) {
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
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;
    use crate::song_finder::types::{JobError, JobOrigin, JobStatus};

    fn cand(id: &str) -> SongFinderCandidate {
        SongFinderCandidate {
            id: id.into(),
            url: format!("https://www.youtube.com/watch?v={id}"),
            title: format!("title {id}"),
            channel: "ch".into(),
            duration: Some(200.0),
            views: Some(10),
            score: 1.0,
            notes: vec!["official_audio".into()],
            artist: "아이유".into(),
            song_title: "좋은 날".into(),
            already_have: false,
        }
    }

    fn store_with_statuses(statuses: &[JobStatus]) -> SongFinderStore {
        let mut store = SongFinderStore::default();
        for status in statuses {
            let id = store.add_single("q", DownloadMode::Audio, cand("x"), 1);
            let job = store.job_mut(&id).unwrap();
            job.status = *status;
            job.progress = Some(50.0);
        }
        store
    }

    #[test]
    fn add_batch_skips_blank_and_duplicate_lines() {
        let mut store = SongFinderStore::default();
        let ids = store.add_batch(
            "아이유 좋은 날\n\n  아이유  좋은날 \n소녀시대 Lion Heart\n",
            DownloadMode::Audio,
            1,
        );
        assert_eq!(ids.len(), 2);
        let queries: Vec<&str> = store.jobs.iter().map(|j| j.query.as_str()).collect();
        assert_eq!(queries, vec!["아이유 좋은 날", "소녀시대 Lion Heart"]);
        for job in &store.jobs {
            assert_eq!(job.status, JobStatus::Pending);
            assert_eq!(job.origin, JobOrigin::Batch);
            assert_eq!(job.chosen, None);
        }
    }

    #[test]
    fn add_single_sets_chosen() {
        let mut store = SongFinderStore::default();
        let id = store.add_single("아이유 좋은 날", DownloadMode::Video, cand("a"), 5);
        let job = store.job_mut(&id).unwrap();
        assert_eq!(job.chosen, Some(cand("a")));
        assert_eq!(job.origin, JobOrigin::Single);
        assert_eq!(job.mode, DownloadMode::Video);
        assert_eq!(job.status, JobStatus::Pending);
    }

    #[test]
    fn reset_interrupted_moves_in_progress_to_pending() {
        use JobStatus::*;
        let mut store =
            store_with_statuses(&[Searching, Downloading, Adding, Done, Failed, Skipped]);
        store.reset_interrupted();
        let statuses: Vec<JobStatus> = store.jobs.iter().map(|j| j.status).collect();
        assert_eq!(statuses, vec![Pending, Pending, Pending, Done, Failed, Skipped]);
        assert!(store.jobs[..3].iter().all(|j| j.progress.is_none()));
    }

    #[test]
    fn next_pending_is_oldest() {
        use JobStatus::*;
        let store = store_with_statuses(&[Done, Pending, Pending]);
        assert_eq!(store.next_pending(), Some(store.jobs[1].id.clone()));
        assert_eq!(store_with_statuses(&[Done, Failed]).next_pending(), None);
    }

    #[test]
    fn retry_failed_with_force() {
        use JobStatus::*;
        let mut store = store_with_statuses(&[Failed, Downloading]);
        let failed = store.jobs[0].id.clone();
        store.job_mut(&failed).unwrap().error = Some(JobError::new("network", "x"));
        store.retry(&failed, true).unwrap();
        let job = store.job_mut(&failed).unwrap();
        assert_eq!(job.status, Pending);
        assert!(job.force);
        assert_eq!(job.error, None);
        let running = store.jobs[1].id.clone();
        assert!(store.retry(&running, false).is_err());
    }

    #[test]
    fn replace_returns_old_file_and_resets() {
        let mut store = store_with_statuses(&[JobStatus::Done]);
        let id = store.jobs[0].id.clone();
        {
            let job = store.job_mut(&id).unwrap();
            job.file_path = Some("a.m4a".into());
            job.file_hash = Some("h".into());
        }
        let old = store.replace(&id, cand("new")).unwrap();
        assert_eq!(old, Some(("a.m4a".to_string(), Some("h".to_string()))));
        let job = store.job_mut(&id).unwrap();
        assert_eq!(job.status, JobStatus::Pending);
        assert_eq!(job.chosen, Some(cand("new")));
        assert!(job.force);
        assert_eq!(job.file_path, None);
        assert_eq!(job.file_hash, None);
    }

    #[test]
    fn remove_refuses_running_job() {
        let mut store = store_with_statuses(&[JobStatus::Downloading, JobStatus::Done]);
        let running = store.jobs[0].id.clone();
        let done = store.jobs[1].id.clone();
        assert!(store.remove(&running).is_err());
        assert_eq!(store.remove(&done).unwrap().id, done);
        assert_eq!(store.jobs.len(), 1);
    }

    #[test]
    fn clear_finished_keeps_unplayable() {
        use JobStatus::*;
        let mut store = store_with_statuses(&[Skipped, Done, Done, Pending, Failed]);
        store.jobs[1].file_hash = Some("ready".into());
        store.jobs[2].file_hash = Some("analyzing".into());
        store.clear_finished(&|hash| hash == "ready");
        let statuses: Vec<JobStatus> = store.jobs.iter().map(|j| j.status).collect();
        assert_eq!(statuses, vec![Done, Pending, Failed]);
        assert_eq!(store.jobs[0].file_hash.as_deref(), Some("analyzing"));
    }

    #[test]
    fn save_and_load_roundtrip() {
        let dir = std::env::temp_dir().join(format!("sf-store-{}", rand::random::<u32>()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("song_finder.json");

        assert_eq!(SongFinderStore::load_from(&path), SongFinderStore::default());

        let mut store = store_with_statuses(&[JobStatus::Done, JobStatus::Downloading]);
        store.downloaded_ids.push("vid".into());
        store.settings.folder = Some("C:\\Users\\홍길동\\Music".into());
        store.save_to(&path).unwrap();
        let loaded = SongFinderStore::load_from(&path);
        let mut expected = store.clone();
        expected.reset_interrupted();
        assert_eq!(loaded, expected);

        std::fs::write(&path, "{not json").unwrap();
        assert_eq!(SongFinderStore::load_from(&path), SongFinderStore::default());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
