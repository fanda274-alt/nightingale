//! Data shared by the song finder store, worker and the frontend.

use serde::{Deserialize, Serialize};
use ts_rs::TS;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum DownloadMode {
    #[default]
    Audio,
    Video,
}

/// One YouTube search result as ranked by `song_finder.py`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongFinderCandidate {
    pub id: String,
    pub url: String,
    pub title: String,
    pub channel: String,
    pub duration: Option<f64>,
    #[ts(type = "number | null")]
    pub views: Option<u64>,
    pub score: f64,
    pub notes: Vec<String>,
    pub artist: String,
    pub song_title: String,
    #[serde(default)]
    pub already_have: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum JobOrigin {
    Single,
    Batch,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum JobStatus {
    Pending,
    Searching,
    Downloading,
    Adding,
    Done,
    Failed,
    Skipped,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct JobError {
    pub code: String,
    pub message: String,
}

impl JobError {
    pub(crate) fn new(code: &str, message: impl Into<String>) -> Self {
        Self {
            code: code.to_string(),
            message: message.into(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongFinderJob {
    pub id: String,
    pub query: String,
    pub mode: DownloadMode,
    pub origin: JobOrigin,
    pub status: JobStatus,
    pub progress: Option<f32>,
    pub chosen: Option<SongFinderCandidate>,
    pub candidates: Vec<SongFinderCandidate>,
    pub file_path: Option<String>,
    pub file_hash: Option<String>,
    pub error: Option<JobError>,
    pub force: bool,
    #[ts(type = "number")]
    pub created_at_ms: u64,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", default)]
#[ts(export)]
pub struct SongFinderSettings {
    pub folder: Option<String>,
    pub mode: DownloadMode,
    pub auto_download: bool,
    pub legacy_imported: bool,
    pub default_folder_created: bool,
}

impl Default for SongFinderSettings {
    fn default() -> Self {
        Self {
            folder: None,
            mode: DownloadMode::Audio,
            auto_download: true,
            legacy_imported: false,
            default_folder_created: false,
        }
    }
}

/// Everything persisted in `song_finder.json`.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub(crate) struct SongFinderStore {
    pub(crate) settings: SongFinderSettings,
    pub(crate) jobs: Vec<SongFinderJob>,
    pub(crate) downloaded_ids: Vec<String>,
}
