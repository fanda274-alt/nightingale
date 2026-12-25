//! The song finder's own Python environment under `<vendor>/song-finder`.
//!
//! It is separate from the analyzer venv (Python 3.10) so yt-dlp can stay on
//! a current Python and be upgraded without touching the analyzer packages.

use std::path::PathBuf;
use std::process::Output;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard};

use serde::{Deserialize, Serialize};
use tracing::{info, warn};
use ts_rs::TS;

use crate::cache::vendor_dir;
use crate::vendor::{PackageInstall, damaged_packages, is_ready, silent_command, uv_path};

const SCRIPT: &str = include_str!("../../analyzer/song_finder.py");
const PYTHON_VERSION: &str = "3.12";
const PACKAGES: [&str; 4] = ["yt-dlp[default]", "deno", "mutagen", "SpeechRecognition"];

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "snake_case")]
#[ts(export)]
pub enum EnvState {
    NeedsSetup,
    NotPrepared,
    Preparing,
    Ready,
    Failed,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
#[ts(export)]
pub struct SongFinderEnv {
    pub state: EnvState,
    pub message: Option<String>,
}

struct PrepareState {
    running: bool,
    last_error: Option<String>,
}

static PREPARE: Mutex<PrepareState> = Mutex::new(PrepareState {
    running: false,
    last_error: None,
});
static UPGRADED: AtomicBool = AtomicBool::new(false);
static SCRIPT_WRITTEN: AtomicBool = AtomicBool::new(false);

fn prepare_state() -> MutexGuard<'static, PrepareState> {
    PREPARE
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

pub(crate) fn song_finder_dir() -> PathBuf {
    vendor_dir().join("song-finder")
}

fn venv_dir() -> PathBuf {
    song_finder_dir().join("venv")
}

pub(crate) fn song_finder_python() -> PathBuf {
    let venv = venv_dir();
    if cfg!(windows) {
        venv.join("Scripts").join("python.exe")
    } else {
        venv.join("bin").join("python")
    }
}

pub(crate) fn script_path() -> PathBuf {
    song_finder_dir().join("song_finder.py")
}

fn ready_marker() -> PathBuf {
    song_finder_dir().join(".ready")
}

/// Not when the last install or upgrade was cut off. This run's own upgrade
/// (`UPGRADED` is set before it starts) does not count as that.
fn is_prepared() -> bool {
    ready_marker().is_file()
        && song_finder_python().is_file()
        && (UPGRADED.load(Ordering::SeqCst) || !PackageInstall::was_cut_off(&venv_dir()))
}

pub(crate) fn env_status() -> SongFinderEnv {
    if !is_ready() {
        return SongFinderEnv {
            state: EnvState::NeedsSetup,
            message: None,
        };
    }
    let state = prepare_state();
    let (state, message) = if is_prepared() {
        (EnvState::Ready, None)
    } else if state.running {
        (EnvState::Preparing, None)
    } else if let Some(error) = &state.last_error {
        (EnvState::Failed, Some(error.clone()))
    } else {
        (EnvState::NotPrepared, None)
    };
    SongFinderEnv { state, message }
}

/// Writes the embedded script once per app run so an app update ships its
/// new script without a re-setup.
pub(crate) fn ensure_script() -> Result<PathBuf, String> {
    // One writer at a time: a second `fs::write` truncating the script while
    // a Python process started by the first one reads it made that search or
    // download fail with a syntax error (the worker, a search and the
    // prepare thread all arrive here when the app starts).
    static WRITE: Mutex<()> = Mutex::new(());
    let _write = WRITE
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    let path = script_path();
    if SCRIPT_WRITTEN.load(Ordering::SeqCst) && path.is_file() {
        return Ok(path);
    }
    std::fs::create_dir_all(song_finder_dir())
        .map_err(|e| format!("Failed to create song finder dir: {e}"))?;
    std::fs::write(&path, SCRIPT)
        .map_err(|e| format!("Failed to write song finder script: {e}"))?;
    SCRIPT_WRITTEN.store(true, Ordering::SeqCst);
    Ok(path)
}

/// Setup run again also repairs the song finder: its next use prepares it anew.
pub(crate) fn repair_if_damaged() {
    if !damaged_packages(&venv_dir()).is_empty() {
        let _ = std::fs::remove_file(ready_marker());
        let _ = PackageInstall::begin(&venv_dir());
    }
}

fn check(output: std::io::Result<Output>, what: &str) -> Result<(), String> {
    let output = output.map_err(|e| format!("{what}: {e}"))?;
    if output.status.success() {
        return Ok(());
    }
    let stderr = String::from_utf8_lossy(&output.stderr);
    Err(format!("{what}: {}", stderr.trim()))
}

fn upgrade_ytdlp() {
    // Packages are only replaced while nothing uses them. If a search or
    // download is already running, skip this launch's upgrade instead of
    // making every new search wait for that download and then the upgrade.
    let Some(_env) = super::runner::try_env_write() else {
        info!("[song-finder] a job is running, so yt-dlp is not upgraded this time");
        return;
    };
    let install = match PackageInstall::begin(&venv_dir()) {
        Ok(install) => install,
        Err(error) => {
            warn!("[song-finder] {error}");
            return;
        }
    };
    let result = check(
        silent_command(uv_path())
            .args([
                "pip",
                "install",
                "--upgrade-package",
                "yt-dlp",
                "yt-dlp[default]",
                "--python",
            ])
            .arg(song_finder_python())
            .output(),
        "yt-dlp upgrade failed",
    );
    install.end(&result);
    match result {
        Ok(()) => info!("[song-finder] yt-dlp is up to date"),
        Err(error) => warn!("[song-finder] {error}"),
    }
}

pub(crate) fn prepare_blocking() -> Result<(), String> {
    ensure_script()?;
    let dir = song_finder_dir();
    if !is_prepared() && PackageInstall::was_cut_off(&venv_dir()) {
        let _ = std::fs::remove_file(ready_marker());
        PackageInstall::start_over(&venv_dir())?;
    }
    if !song_finder_python().is_file() {
        info!("[song-finder] creating venv (Python {PYTHON_VERSION})");
        check(
            silent_command(uv_path())
                .arg("venv")
                .arg(venv_dir())
                .args(["--python", PYTHON_VERSION, "--managed-python"])
                .env("UV_PYTHON_INSTALL_DIR", dir.join("python"))
                .output(),
            "Creating the song finder Python failed",
        )?;
    }
    if !ready_marker().is_file() {
        info!("[song-finder] installing packages");
        let install = PackageInstall::begin(&venv_dir())?;
        let installed = check(
            silent_command(uv_path())
                .args(["pip", "install"])
                .args(PACKAGES)
                .arg("--python")
                .arg(song_finder_python())
                .output(),
            "Installing song finder packages failed",
        );
        install.end(&installed);
        installed?;
        std::fs::write(ready_marker(), "ok").map_err(|e| format!("Failed to mark ready: {e}"))?;
        UPGRADED.store(true, Ordering::SeqCst);
    }
    if !UPGRADED.swap(true, Ordering::SeqCst) {
        upgrade_ytdlp();
    }
    Ok(())
}

/// Prepares the environment in the background. When it is already prepared,
/// only this run's yt-dlp upgrade is started (state stays ready).
pub(crate) fn start_prepare() {
    if !is_ready() {
        return;
    }
    {
        let mut state = prepare_state();
        if state.running {
            return;
        }
        if is_prepared() && UPGRADED.load(Ordering::SeqCst) {
            return;
        }
        state.running = true;
        state.last_error = None;
    }
    std::thread::spawn(|| {
        let result = prepare_blocking();
        let mut state = prepare_state();
        state.running = false;
        if let Err(error) = result {
            warn!("[song-finder] prepare failed: {error}");
            state.last_error = Some(error);
        }
    });
}
