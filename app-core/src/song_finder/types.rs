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
    /// A TJ노래방 karaoke video: backing track with the lyrics in the picture.
    Karaoke,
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

/// Notes from `song_finder.py` that mean a video is not the song's own
/// music video even when its title says MV.
const NOT_THE_MUSIC_VIDEO: [&str; 8] = [
    "cover",
    "live",
    "karaoke",
    "edited",
    "other_video",
    "too_short",
    "too_long",
    "live_stream",
];

impl SongFinderCandidate {
    pub(crate) fn is_music_video(&self) -> bool {
        self.notes.iter().any(|note| note == "music_video")
            && !self
                .notes
                .iter()
                .any(|note| NOT_THE_MUSIC_VIDEO.contains(&note.as_str()))
    }

    /// Video mode keeps the picture only for a real music video; anything
    /// else is saved as audio so playback uses the regular backgrounds.
    pub(crate) fn download_mode(&self, requested: DownloadMode) -> DownloadMode {
        match requested {
            DownloadMode::Video if self.is_music_video() => DownloadMode::Video,
            DownloadMode::Karaoke => DownloadMode::Karaoke,
            DownloadMode::Audio | DownloadMode::Video => DownloadMode::Audio,
        }
    }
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

/// The song a job added before another result was picked for it. It stays in
/// the library until the new one is there.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct ReplacedSong {
    pub path: String,
    pub hash: String,
    pub video_id: Option<String>,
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
    /// Asked for a music video but saved as audio because the result was not one.
    #[serde(default)]
    pub music_video_missing: bool,
    #[serde(default)]
    pub replaces: Option<ReplacedSong>,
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
    pub video_default_applied: bool,
}

impl Default for SongFinderSettings {
    fn default() -> Self {
        Self {
            folder: None,
            mode: DownloadMode::Video,
            auto_download: true,
            legacy_imported: false,
            default_folder_created: false,
            video_default_applied: false,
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
    /// Set when the file was there but could not be read: this store holds
    /// none of its jobs, so it is not saved over it.
    #[serde(skip)]
    pub(super) read_failed: bool,
}
