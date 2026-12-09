//! In-app song finder: search YouTube, download, add to the library and
//! queue analysis. See docs/superpowers/specs/2026-12-09-song-finder-design.md.

mod dedupe;
mod store;
mod types;

pub use types::{
    DownloadMode, JobError, JobOrigin, JobStatus, SongFinderCandidate, SongFinderJob,
    SongFinderSettings,
};
