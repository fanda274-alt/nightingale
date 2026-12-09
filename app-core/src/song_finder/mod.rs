//! In-app song finder: search YouTube, download, add to the library and
//! queue analysis. See docs/superpowers/specs/2026-12-09-song-finder-design.md.

mod dedupe;
mod env;
mod runner;
mod store;
mod types;

pub use env::{EnvState, SongFinderEnv};
pub use types::{
    DownloadMode, JobError, JobOrigin, JobStatus, SongFinderCandidate, SongFinderJob,
    SongFinderSettings,
};
