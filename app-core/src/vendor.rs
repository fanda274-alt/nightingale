use std::{
    path::{Path, PathBuf},
    process::Command,
    time::Duration,
};

use serde::{Deserialize, Serialize};
#[allow(unused_imports)]
use tracing::{info, warn};
use ts_rs::TS;

use crate::{
    cache::{
        CachePaths, change_app_data_path, migrate_directory_contents, models_dir, nightingale_dir,
        normalized_target_path, same_path, songs_cache_dir, vendor_dir, videos_dir,
    },
    playback::prefetch_one_per_flavor,
    vendor_scripts,
};

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[ts(export)]
#[serde(rename_all = "lowercase")]
pub enum SetupStep {
    MigrateData,
    ClearVendor,
    Ffmpeg,
    Uv,
    Python,
    Venv,
    Dependencies,
    ExtractScripts,
    Videos,
    Finish,
}

#[derive(Debug, Clone, Serialize, Deserialize, TS)]
#[ts(export)]
pub struct SetupProgress {
    pub step: SetupStep,
    pub percent: usize,
    pub action: String,
}

pub fn resolve_data_path_input(input: &str) -> Result<PathBuf, String> {
    normalized_target_path(PathBuf::from(input))
}

// ─── Directory Helpers ───────────────────────────────────────────────

pub fn clear_vendor_dir() -> Result<(), String> {
    let dir = vendor_dir();
    if dir.is_dir() && !crate::cache::refuse_to_clear(&dir) {
        std::fs::remove_dir_all(&dir)
            .map_err(|e| format!("Failed to clear vendor directory: {e}"))?;
    }
    Ok(())
}

/// Readies an existing vendor folder for another setup run without throwing
/// away what already works: on a slow connection, wiping it meant downloading
/// ffmpeg, uv, Python and every wheel again. Only pieces that no longer run
/// (a power cut mid-install, a half-written file) are removed so their step
/// redoes them; `uv pip install` then adds or upgrades whatever is missing.
fn prepare_vendor_for_rerun() -> Result<(), String> {
    let dir = vendor_dir();
    if !dir.is_dir() {
        return Ok(());
    }
    // Setup is not finished until it says so again.
    let _ = std::fs::remove_file(ready_marker());
    for scratch in ["_tmp_ffmpeg", "_tmp_uv"] {
        let _ = std::fs::remove_dir_all(dir.join(scratch));
    }

    for (binary, arg) in [(ffmpeg_path(), "-version"), (uv_path(), "--version")] {
        if binary.is_file() && !runs_ok(&binary, &[arg]) {
            warn!(
                "[vendor] {} does not run; reinstalling it",
                binary.display()
            );
            let _ = std::fs::remove_file(&binary);
        }
    }

    let _ = std::fs::remove_dir_all(dir.join("python").join(UV_PYTHON_SCRATCH));

    let venv = dir.join("venv");
    let python = python_path();
    if PackageInstall::was_cut_off(&venv) || !damaged_packages(&venv).is_empty() {
        PackageInstall::start_over(&venv)?;
    } else if python.is_file() && !runs_ok(&python, &["-I", "-c", "pass"]) {
        warn!("[vendor] venv Python does not run; recreating the venv");
        let _ = std::fs::remove_dir_all(&venv);
    }
    if find_installed_python().is_some_and(|base| !runs_ok(&base, &["-I", "-c", "pass"])) {
        let _ = std::fs::remove_dir_all(dir.join("python"));
    }
    crate::song_finder::repair_if_damaged();
    Ok(())
}

const DAMAGED_PACKAGES: &str = include_str!("../analyzer/damaged_packages.py");

/// The packages a power cut left damaged in a venv or in uv's cache.
pub(crate) fn damaged_packages(dir: &Path) -> Vec<String> {
    let Some(python) = find_installed_python().filter(|_| dir.is_dir()) else {
        return Vec::new();
    };
    match silent_command(python)
        .args(["-I", "-X", "utf8", "-c", DAMAGED_PACKAGES])
        .arg(dir)
        .output()
    {
        Ok(output) if output.status.success() => String::from_utf8_lossy(&output.stdout)
            .split_whitespace()
            .map(str::to_string)
            .collect(),
        failed => {
            warn!(
                "[vendor] could not check the packages in {}: {failed:?}",
                dir.display()
            );
            Vec::new()
        }
    }
}

/// uv's words for a failure while it was writing packages into the venv.
const WRITING_PACKAGES_FAILED: &str = "Failed to install: ";

/// Marks a venv while uv installs packages into it. uv takes a package it was
/// cut off unpacking for installed and never completes it, so a venv still
/// marked at the next setup is made anew; uv fills it from its cache. The mark
/// lies beside the venv: deleting the venv can be cut off or fail as well.
pub(crate) struct PackageInstall {
    marker: PathBuf,
}

impl PackageInstall {
    fn marker(venv: &Path) -> PathBuf {
        venv.with_extension("installing")
    }

    pub(crate) fn was_cut_off(venv: &Path) -> bool {
        Self::marker(venv).is_file()
    }

    /// Deletes the venv, and from uv's cache the packages that would come back
    /// damaged.
    pub(crate) fn start_over(venv: &Path) -> Result<(), String> {
        warn!(
            "[vendor] {} is incomplete or damaged; recreating it",
            venv.display()
        );
        Self::begin(venv)?;
        clean_damaged_from_uv_cache();
        match waiting_while_locked(venv, || std::fs::remove_dir_all(venv)) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => {
                Err(format!("Failed to remove {}: {e}", venv.display()))
            }
            _ => Ok(()),
        }
    }

    pub(crate) fn begin(venv: &Path) -> Result<Self, String> {
        let marker = Self::marker(venv);
        std::fs::write(&marker, "")
            .map_err(|e| format!("Failed to write {}: {e}", marker.display()))?;
        Ok(Self { marker })
    }

    /// Takes the mark away, unless uv failed with a package half written.
    pub(crate) fn end(self, result: &Result<(), String>) {
        let half_written = matches!(result, Err(error) if error.contains(WRITING_PACKAGES_FAILED));
        if !half_written {
            let _ = std::fs::remove_file(&self.marker);
        }
    }
}

fn clean_damaged_from_uv_cache() {
    let Ok(cache) = uv_command().args(["cache", "dir"]).output() else {
        return;
    };
    let cache = String::from_utf8_lossy(&cache.stdout).trim().to_string();
    let packages = damaged_packages(Path::new(&cache));
    if packages.is_empty() {
        return;
    }
    warn!("[vendor] damaged in uv's cache, will be downloaded again: {packages:?}");
    let cleaned = uv_command()
        .args(["cache", "clean"])
        .args(&packages)
        .output();
    if !cleaned.as_ref().is_ok_and(|output| output.status.success()) {
        warn!("[vendor] could not clean uv's cache: {cleaned:?}");
    }
}

fn runs_ok(program: &Path, args: &[&str]) -> bool {
    silent_command(program)
        .args(args)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .is_ok_and(|s| s.success())
}

pub(crate) fn ffmpeg_path() -> PathBuf {
    let name = if cfg!(windows) {
        "ffmpeg.exe"
    } else {
        "ffmpeg"
    };

    vendor_dir().join(name)
}

pub(crate) fn python_path() -> PathBuf {
    if cfg!(windows) {
        vendor_dir().join("venv").join("Scripts").join("python.exe")
    } else {
        vendor_dir().join("venv").join("bin").join("python")
    }
}

pub(crate) fn analyzer_dir() -> PathBuf {
    vendor_dir().join("analyzer")
}

pub(crate) fn uv_path() -> PathBuf {
    let name = if cfg!(windows) { "uv.exe" } else { "uv" };
    vendor_dir().join(name)
}

fn ready_marker() -> PathBuf {
    vendor_dir().join(".ready")
}

pub fn is_ready() -> bool {
    ready_marker().is_file()
        && ffmpeg_path().is_file()
        && python_path().is_file()
        && analyzer_dir().join("analyze.py").is_file()
}

#[derive(Debug, Clone, Serialize, Deserialize, Default, TS)]
#[ts(export)]
#[serde(rename_all = "camelCase")]
pub struct SetupFolders {
    pub data_path: Option<String>,
    pub cache_paths: Option<CachePaths>,
}

fn normalize_optional_path(path: Option<PathBuf>) -> Result<Option<PathBuf>, String> {
    path.map(normalized_target_path).transpose()
}

fn normalize_cache_paths(paths: CachePaths) -> Result<CachePaths, String> {
    Ok(CachePaths {
        songs: normalize_optional_path(paths.songs)?,
        videos: normalize_optional_path(paths.videos)?,
        models: normalize_optional_path(paths.models)?,
        vendor: normalize_optional_path(paths.vendor)?,
    })
}

fn default_cache_paths_for_data_root() -> CachePaths {
    let root = nightingale_dir();
    CachePaths {
        songs: Some(root.join("cache")),
        videos: Some(root.join("videos")),
        models: Some(root.join("models")),
        vendor: Some(root.join("vendor")),
    }
}

fn migrate_cache_data_to_targets(targets: &CachePaths) -> Result<(), String> {
    let old_songs = songs_cache_dir();
    let old_videos = videos_dir();
    let old_models = models_dir();

    if let Some(target) = targets.songs.as_ref() {
        migrate_directory_contents(&old_songs, target)?;
    }
    if let Some(target) = targets.videos.as_ref() {
        migrate_directory_contents(&old_videos, target)?;
    }
    if let Some(target) = targets.models.as_ref() {
        migrate_directory_contents(&old_models, target)?;
    }

    Ok(())
}

/// Whether a setup run is in flight, and the last progress it reported.
struct SetupRunState {
    running: bool,
    last: Option<SetupProgress>,
}

static SETUP_RUN: std::sync::Mutex<SetupRunState> = std::sync::Mutex::new(SetupRunState {
    running: false,
    last: None,
});

fn setup_run_state() -> std::sync::MutexGuard<'static, SetupRunState> {
    SETUP_RUN
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

/// Marks a setup run as in flight until dropped.
struct SetupRun(());

impl Drop for SetupRun {
    fn drop(&mut self) {
        let mut state = setup_run_state();
        state.running = false;
        state.last = None;
    }
}

/// Starts a setup run, or returns the progress of the one already running.
fn begin_setup_run() -> Result<SetupRun, Option<SetupProgress>> {
    let mut state = setup_run_state();
    if state.running {
        return Err(state.last.clone());
    }
    state.running = true;
    state.last = None;
    Ok(SetupRun(()))
}

fn record_setup_progress(progress: &SetupProgress) {
    setup_run_state().last = Some(progress.clone());
}

pub fn run_vendor_setup(
    folders: SetupFolders,
    mut on_progress: impl FnMut(SetupProgress) + Send,
    mut on_data_migrated: impl FnMut(&Path) -> Result<(), String>,
) -> Result<(), String> {
    // A second Continue press before the first progress arrived, or the
    // window reloading mid-setup and the user pressing Continue again, used to
    // start a second run that wrote the same `.part` downloads and the same
    // venv at once. Show the running one's progress instead; its finish or
    // error reaches the window as usual.
    let _run = match begin_setup_run() {
        Ok(run) => run,
        Err(last) => {
            info!("[vendor] setup is already running; not starting another run");
            if let Some(progress) = last {
                on_progress(progress);
            }
            return Ok(());
        }
    };
    // The running analyzer locks files in the venv (and the vendor folder
    // that may be cleared or moved below) on Windows; keep it stopped until
    // setup returns.
    let _analyzer_paused = crate::analyzer::pause_for_setup();
    let mut emit = |step: SetupStep, percent: usize, action: String| {
        let progress = SetupProgress {
            step,
            percent,
            action,
        };
        record_setup_progress(&progress);
        on_progress(progress);
    };

    let mut cleared_vendor = false;
    if let Some(raw_path) = folders
        .data_path
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        let target = resolve_data_path_input(raw_path)?;
        let current = nightingale_dir();
        if !same_path(&current, &target) {
            emit(
                SetupStep::ClearVendor,
                6,
                "Clearing vendor folder before migration...".to_string(),
            );
            clear_vendor_dir()?;
            cleared_vendor = true;

            emit(
                SetupStep::MigrateData,
                12,
                "Migrating app data...".to_string(),
            );
            let new_path = change_app_data_path(target)?;
            on_data_migrated(&new_path)?;
            emit(
                SetupStep::MigrateData,
                18,
                format!("Data migrated to {}", new_path.display()),
            );
        }
    }

    emit(
        SetupStep::MigrateData,
        20,
        "Moving cache data to selected folders...".to_string(),
    );

    let separate_targets = folders.cache_paths.map(normalize_cache_paths).transpose()?;
    let targets = separate_targets
        .clone()
        .unwrap_or_else(default_cache_paths_for_data_root);
    let old_songs_cache = songs_cache_dir();
    migrate_cache_data_to_targets(&targets)?;
    if let Some(new_songs_cache) = targets.songs.as_ref() {
        crate::library_db::rebase_song_album_art_cache_paths(&old_songs_cache, new_songs_cache)?;
    }

    crate::config::AppConfig::try_update(|cfg| {
        cfg.cache_paths = separate_targets;
        Ok::<_, String>(())
    })?;

    if !cleared_vendor {
        emit(
            SetupStep::ClearVendor,
            14,
            "Checking previously installed tools...".to_string(),
        );
        prepare_vendor_for_rerun()?;
    }

    emit(SetupStep::Ffmpeg, 24, "Downloading ffmpeg...".to_string());
    step_download_ffmpeg()?;

    emit(SetupStep::Uv, 34, "Downloading uv...".to_string());
    step_download_uv()?;

    emit(
        SetupStep::Python,
        46,
        "Installing python3.10 via uv...".to_string(),
    );
    step_install_python()?;

    emit(SetupStep::Venv, 58, "Setting up .venv...".to_string());
    step_create_venv()?;

    emit(
        SetupStep::Dependencies,
        70,
        "Installing python dependencies...".to_string(),
    );
    step_install_packages()?;

    emit(
        SetupStep::ExtractScripts,
        80,
        "Extracting analyzer scripts...".to_string(),
    );
    step_extract_scripts()?;

    emit(
        SetupStep::Videos,
        90,
        "Pre-downloading video backgrounds...".to_string(),
    );
    prefetch_one_per_flavor(|detail| {
        emit(SetupStep::Videos, 90, detail.to_string());
    });

    mark_ready()?;

    crate::config::AppConfig::update(|cfg| {
        cfg.analyzer_setup_version = Some(crate::config::ANALYZER_SETUP_REFRESH_VERSION);
    });

    emit(SetupStep::Finish, 100, "Done".to_string());

    Ok(())
}

// ─── Download helpers ───────────────────────────────────────────────
//
// Setup has to survive slow 2.4 GHz Wi-Fi that drops out and power that is
// cut when the car stops. Downloads therefore go to a `.part` file next to
// the destination, resume with an HTTP Range request (guarded by If-Range so
// a "latest" asset that changed in the meantime restarts cleanly), retry with
// backoff while they keep making progress, and only appear under their final
// name once complete.

/// Failed attempts in a row that made no progress before a download gives up.
const DOWNLOAD_ATTEMPTS_WITHOUT_PROGRESS: u32 = 6;

fn download_agent() -> ureq::Agent {
    let config = ureq::Agent::config_builder()
        .timeout_resolve(Some(Duration::from_secs(30)))
        .timeout_connect(Some(Duration::from_secs(30)))
        .timeout_recv_response(Some(Duration::from_secs(60)))
        // ureq has no idle timeout, so cap each attempt instead: a stalled
        // connection costs at most this long, and the next attempt resumes
        // from what was already written.
        .timeout_recv_body(Some(Duration::from_secs(300)))
        .http_status_as_error(false)
        .build();
    config.into()
}

pub(crate) fn partial_path(dest: &Path) -> PathBuf {
    let mut name = dest.file_name().unwrap_or_default().to_os_string();
    name.push(".part");
    dest.with_file_name(name)
}

fn validator_path(part: &Path) -> PathBuf {
    let mut name = part.file_name().unwrap_or_default().to_os_string();
    name.push(".validator");
    part.with_file_name(name)
}

pub(crate) fn file_len(path: &Path) -> u64 {
    std::fs::metadata(path).map(|m| m.len()).unwrap_or(0)
}

fn remove_partial(part: &Path) {
    let _ = std::fs::remove_file(part);
    let _ = std::fs::remove_file(validator_path(part));
}

enum AttemptError {
    /// Network trouble or a server hiccup: try again.
    Retry(String),
    /// The server says the file is not there (404 and the like).
    Fatal(String),
}

/// Parses the start offset and total size from `Content-Range: bytes a-b/total`.
fn parse_content_range(value: &str) -> Option<(u64, Option<u64>)> {
    let rest = value.trim().strip_prefix("bytes")?.trim_start();
    let (range, total) = rest.split_once('/')?;
    let (start, _) = range.split_once('-')?;
    let start = start.trim().parse().ok()?;
    let total = total.trim().parse().ok();
    Some((start, total))
}

/// Cuts off the zeros a power cut leaves at the end of a file that was being
/// written: carried on behind them, the whole file had to be downloaded again.
fn drop_zeros_at_the_end(part: &Path) -> std::io::Result<()> {
    use std::io::{Read, Seek, SeekFrom};

    let mut file = std::fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(part)?;
    let len = file.metadata()?.len();
    let mut end = len;
    let mut block = vec![0u8; 1024 * 1024];
    while end > 0 {
        let start = end.saturating_sub(block.len() as u64);
        let size = usize::try_from(end - start).unwrap_or(block.len());
        file.seek(SeekFrom::Start(start))?;
        file.read_exact(&mut block[..size])?;
        if let Some(last) = block[..size].iter().rposition(|byte| *byte != 0) {
            end = start + last as u64 + 1;
            break;
        }
        end = start;
    }
    if end < len {
        file.set_len(end)?;
        file.sync_all()?;
    }
    Ok(())
}

fn header_str<'a>(resp: &'a ureq::http::Response<ureq::Body>, name: &str) -> Option<&'a str> {
    resp.headers().get(name).and_then(|v| v.to_str().ok())
}

/// How long a connection may stay silent before the download tries another.
const SILENCE_BEFORE_RETRY: Duration = Duration::from_secs(30);
const STOP_POLL: Duration = Duration::from_millis(200);

/// Copies `body` to `file`. A read waits for as long as the connection stays
/// silent, so it runs on its own thread and a stop or a new attempt does not
/// wait for it.
pub(crate) fn copy_body(
    mut body: impl std::io::Read + Send + 'static,
    file: &mut std::fs::File,
    stopped: &dyn Fn() -> bool,
) -> std::io::Result<()> {
    use std::io::Write;
    use std::sync::mpsc::{RecvTimeoutError, sync_channel};

    let (send, receive) = sync_channel::<std::io::Result<Vec<u8>>>(16);
    std::thread::spawn(move || {
        loop {
            let mut block = vec![0u8; 64 * 1024];
            let read = body.read(&mut block).map(|len| {
                block.truncate(len);
                block
            });
            let last = !read.as_ref().is_ok_and(|block| !block.is_empty());
            if send.send(read).is_err() || last {
                return;
            }
        }
    });
    let mut heard = std::time::Instant::now();
    loop {
        if stopped() {
            return Err(std::io::Error::other(DOWNLOAD_STOPPED));
        }
        match receive.recv_timeout(STOP_POLL) {
            Ok(block) => {
                let block = block?;
                if block.is_empty() {
                    return Ok(());
                }
                file.write_all(&block)?;
                heard = std::time::Instant::now();
            }
            Err(RecvTimeoutError::Timeout) if heard.elapsed() < SILENCE_BEFORE_RETRY => {}
            Err(_) => return Err(std::io::ErrorKind::TimedOut.into()),
        }
    }
}

/// Sends `req` on its own thread, like [`copy_body`]: on a network that is
/// there but answers nothing, finding the server, connecting and waiting for
/// its answer take up to two minutes, and a stop does not wait for them.
fn call_until_stopped(
    req: ureq::RequestBuilder<ureq::typestate::WithoutBody>,
    stopped: &dyn Fn() -> bool,
) -> Result<ureq::http::Response<ureq::Body>, AttemptError> {
    use std::sync::mpsc::{RecvTimeoutError, sync_channel};

    let (send, receive) = sync_channel(1);
    std::thread::spawn(move || {
        let _ = send.send(req.call());
    });
    loop {
        if stopped() {
            return Err(AttemptError::Retry(DOWNLOAD_STOPPED.to_string()));
        }
        match receive.recv_timeout(STOP_POLL) {
            Ok(answer) => return answer.map_err(|e| AttemptError::Retry(e.to_string())),
            Err(RecvTimeoutError::Timeout) => {}
            Err(e) => return Err(AttemptError::Retry(e.to_string())),
        }
    }
}

fn download_attempt(
    agent: &ureq::Agent,
    url: &str,
    part: &Path,
    stopped: &dyn Fn() -> bool,
) -> Result<(), AttemptError> {
    use std::io::Write;

    let validator_file = validator_path(part);
    // A power cut can leave zeros in a file this small; sent as a header they
    // fail every attempt.
    let validator = std::fs::read_to_string(&validator_file)
        .ok()
        .filter(|v| !v.trim().is_empty() && !v.trim().contains(char::is_control));
    let offset = match validator {
        Some(_) => file_len(part),
        // Without an ETag/Last-Modified we cannot tell whether the bytes on
        // disk belong to the file the server has now, so start over.
        None => 0,
    };

    let mut req = agent.get(url);
    if offset > 0
        && let Some(v) = validator.as_deref()
    {
        req = req
            .header("Range", format!("bytes={offset}-"))
            .header("If-Range", v.trim());
    }
    let resp = call_until_stopped(req, stopped)?;

    let status = resp.status().as_u16();
    let (append, expected_total) = match status {
        206 if offset > 0 => {
            let (start, total) = header_str(&resp, "content-range")
                .and_then(parse_content_range)
                .unwrap_or((u64::MAX, None));
            if start != offset {
                remove_partial(part);
                return Err(AttemptError::Retry(format!(
                    "server resumed at the wrong offset ({start} instead of {offset})"
                )));
            }
            (true, total)
        }
        200 => {
            let total = header_str(&resp, "content-length").and_then(|v| v.trim().parse().ok());
            (false, total)
        }
        416 => {
            // The whole file is already on disk: the download finished but
            // was not moved into place (the app closed, or antivirus held
            // the new file). Throwing it away meant fetching it all again.
            let remote_total = header_str(&resp, "content-range")
                .and_then(|v| v.trim().rsplit_once('/'))
                .and_then(|(_, total)| total.trim().parse::<u64>().ok());
            if offset > 0 && remote_total == Some(offset) {
                return Ok(());
            }
            // Our partial file is longer than the remote one: it changed.
            remove_partial(part);
            return Err(AttemptError::Retry("HTTP 416 while resuming".to_string()));
        }
        408 | 429 | 500..=599 => return Err(AttemptError::Retry(format!("HTTP {status}"))),
        _ => return Err(AttemptError::Fatal(format!("HTTP {status} for {url}"))),
    };

    if !append {
        let new_validator =
            header_str(&resp, "etag").or_else(|| header_str(&resp, "last-modified"));
        match new_validator {
            Some(v) => {
                let _ = crate::config::write_atomic(&validator_file, v.as_bytes());
            }
            None => {
                let _ = std::fs::remove_file(&validator_file);
            }
        }
    }

    let mut file = std::fs::OpenOptions::new()
        .create(true)
        .write(true)
        .append(append)
        .truncate(!append)
        .open(part)
        .map_err(|e| AttemptError::Fatal(format!("Cannot write {}: {e}", part.display())))?;

    let copied = copy_body(resp.into_body().into_reader(), &mut file, stopped);
    let flushed = file.flush().and_then(|()| file.sync_all());
    drop(file);
    if let Err(e) = copied {
        // Trying again fills the drive up; what is there goes, or the drive
        // stays full for everything else.
        return Err(if e.kind() == std::io::ErrorKind::StorageFull {
            AttemptError::Fatal(format!("{DRIVE_FULL}: {}", part.display()))
        } else {
            AttemptError::Retry(e.to_string())
        });
    }
    flushed.map_err(|e| AttemptError::Fatal(format!("Cannot write {}: {e}", part.display())))?;

    let len = file_len(part);
    if let Some(total) = expected_total
        && len != total
    {
        if len > total {
            remove_partial(part);
        }
        return Err(AttemptError::Retry(format!(
            "download ended early ({len} of {total} bytes)"
        )));
    }
    Ok(())
}

fn download_to_file(url: &str, dest: &Path) -> Result<(), String> {
    download_until_stopped(url, dest, &|| false)
}

pub(crate) const DOWNLOAD_STOPPED: &str = "the download was stopped";
pub(crate) const DRIVE_FULL: &str = "the drive is full";

/// Downloads `url` to `dest`. When `stopped` says so it fails with
/// [`DOWNLOAD_STOPPED`] and keeps what it has, so the next one carries on.
pub(crate) fn download_until_stopped(
    url: &str,
    dest: &Path,
    stopped: &dyn Fn() -> bool,
) -> Result<(), String> {
    download_to_file_with(
        &download_agent(),
        url,
        dest,
        Duration::from_secs(2),
        stopped,
    )
}

fn download_to_file_with(
    agent: &ureq::Agent,
    url: &str,
    dest: &Path,
    base_backoff: Duration,
    stopped: &dyn Fn() -> bool,
) -> Result<(), String> {
    if let Some(parent) = dest.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("Cannot create {parent:?}: {e}"))?;
    }
    let part = partial_path(dest);
    let _ = drop_zeros_at_the_end(&part);
    let mut stalled = 0u32;
    loop {
        if stopped() {
            return Err(DOWNLOAD_STOPPED.to_string());
        }
        let before = file_len(&part);
        match download_attempt(agent, url, &part, stopped) {
            Ok(()) => {
                rename_waiting_for_scan(&part, dest).map_err(|e| {
                    format!("Cannot move download into place {}: {e}", dest.display())
                })?;
                let _ = std::fs::remove_file(validator_path(&part));
                return Ok(());
            }
            Err(AttemptError::Fatal(e)) => {
                remove_partial(&part);
                return Err(format!("Download failed: {e}"));
            }
            Err(AttemptError::Retry(e)) => {
                if file_len(&part) > before {
                    stalled = 0;
                } else {
                    stalled += 1;
                }
                warn!("[vendor] download of {url} interrupted ({e}); retry {stalled}");
                if stalled >= DOWNLOAD_ATTEMPTS_WITHOUT_PROGRESS {
                    return Err(format!(
                        "Download failed after {stalled} attempts without progress ({url}): {e}"
                    ));
                }
                let again =
                    std::time::Instant::now() + base_backoff * 2u32.saturating_pow(stalled.min(4));
                while std::time::Instant::now() < again && !stopped() {
                    std::thread::sleep(STOP_POLL.min(base_backoff));
                }
            }
        }
    }
}

/// Downloads `url` to `archive` (resuming a previous partial download) and
/// hands it to `install`. If installing fails — typically a corrupt archive
/// left by a power cut — the archive is downloaded again from scratch once.
/// The archive is deleted after a successful install.
fn download_and_install(
    url: &str,
    archive: &Path,
    mut install: impl FnMut(&Path) -> Result<(), String>,
) -> Result<(), String> {
    let mut last_err = String::new();
    for _ in 0..2 {
        if !archive.is_file() {
            download_to_file(url, archive)?;
        }
        match install(archive) {
            Ok(()) => {
                let _ = std::fs::remove_file(archive);
                return Ok(());
            }
            Err(e) => {
                warn!("[vendor] installing {} failed: {e}", archive.display());
                let _ = std::fs::remove_file(archive);
                last_err = e;
            }
        }
    }
    Err(last_err)
}

/// Renames `from` to `to`, waiting out a short lock: Windows Defender scans a
/// freshly written `.exe` or archive and holds it meanwhile, so the rename
/// failed with "being used by another process" and setup threw away a good
/// download and fetched it again.
pub(crate) fn rename_waiting_for_scan(from: &Path, to: &Path) -> std::io::Result<()> {
    waiting_while_locked(from, || std::fs::rename(from, to))
}

/// Runs `change` on `path`, again for a few seconds while another program has
/// the file open.
pub(crate) fn waiting_while_locked(
    path: &Path,
    mut change: impl FnMut() -> std::io::Result<()>,
) -> std::io::Result<()> {
    const ATTEMPTS: u32 = 10;
    let mut attempt = 1;
    loop {
        match change() {
            Ok(()) => return Ok(()),
            Err(e)
                if attempt < ATTEMPTS
                    && (e.kind() == std::io::ErrorKind::PermissionDenied
                        // ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
                        || matches!(e.raw_os_error(), Some(32 | 33))) =>
            {
                warn!(
                    "[vendor] {} is locked ({e}); waiting before trying again",
                    path.display()
                );
                std::thread::sleep(Duration::from_millis(500));
                attempt += 1;
            }
            Err(e) => return Err(e),
        }
    }
}

/// Copies `src` to `dest` through a temporary name, so a power cut never
/// leaves a truncated binary under the final name.
fn install_file_atomically(src: &Path, dest: &Path) -> Result<(), String> {
    let tmp = partial_path(dest);
    std::fs::copy(src, &tmp).map_err(|e| format!("Failed to copy {}: {e}", dest.display()))?;
    mark_executable(&tmp)?;
    rename_waiting_for_scan(&tmp, dest)
        .map_err(|e| format!("Failed to install {}: {e}", dest.display()))
}

fn extract_archive(archive: &Path, dest_dir: &Path) -> Result<(), String> {
    let name = archive.to_string_lossy();

    let output = if name.ends_with(".tar.xz") {
        silent_command("tar")
            .arg("-xmJf")
            .arg(archive)
            .arg("-C")
            .arg(dest_dir)
            .output()
    } else if name.ends_with(".tar.gz") {
        silent_command("tar")
            .arg("-xmzf")
            .arg(archive)
            .arg("-C")
            .arg(dest_dir)
            .output()
    } else if name.ends_with(".zip") {
        #[cfg(windows)]
        {
            silent_command("tar")
                .arg("-xmf")
                .arg(archive)
                .arg("-C")
                .arg(dest_dir)
                .output()
        }
        #[cfg(not(windows))]
        {
            silent_command("unzip")
                .arg("-o")
                .arg(archive)
                .arg("-d")
                .arg(dest_dir)
                .output()
        }
    } else {
        return Err(format!("Unknown archive format: {name}"));
    };

    let output = output.map_err(|e| format!("Failed to run extraction command: {e}"))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("Extraction failed: {stderr}"));
    }
    Ok(())
}

fn find_file_in(dir: &Path, name: &str) -> Option<PathBuf> {
    walkdir::WalkDir::new(dir)
        .into_iter()
        .flatten()
        .find(|e| e.file_type().is_file() && e.file_name().to_string_lossy() == name)
        .map(|e| e.into_path())
}

fn mark_executable(_path: &Path) -> Result<(), String> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(_path, std::fs::Permissions::from_mode(0o755))
            .map_err(|e| format!("Failed to set permissions: {e}"))?;
    }
    Ok(())
}

// ─── Other Helpers ───────────────────────────────────────────────────

pub(crate) fn silent_command(program: impl AsRef<std::ffi::OsStr>) -> Command {
    #[allow(unused_mut)]
    let mut cmd = Command::new(program);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

// ─── Step 1: Download ffmpeg ─────────────────────────────────────────

fn ffmpeg_download_url() -> Result<&'static str, String> {
    match (std::env::consts::OS, std::env::consts::ARCH) {
        ("linux", "x86_64") => Ok(
            "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz",
        ),
        ("linux", "aarch64") => Ok(
            "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linuxarm64-gpl.tar.xz",
        ),
        ("macos", "aarch64") => Ok("https://evermeet.cx/ffmpeg/ffmpeg-9.1.zip"),
        ("macos", "x86_64") => Ok("https://evermeet.cx/ffmpeg/ffmpeg-9.1.zip"),
        ("windows", "x86_64") => Ok(
            "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
        ),
        ("windows", "aarch64") => Ok(
            "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-winarm64-gpl.zip",
        ),
        (os, arch) => Err(format!("Unsupported platform for ffmpeg: {os}-{arch}")),
    }
}

fn downloads_dir() -> PathBuf {
    vendor_dir().join("downloads")
}

pub fn step_download_ffmpeg() -> Result<(), String> {
    let dest = ffmpeg_path();
    if dest.is_file() {
        return Ok(());
    }

    let url = ffmpeg_download_url()?;
    let ext = if url.ends_with(".tar.xz") {
        "tar.xz"
    } else {
        "zip"
    };
    let archive = downloads_dir().join(format!("ffmpeg.{ext}"));
    let binary_name = if cfg!(windows) {
        "ffmpeg.exe"
    } else {
        "ffmpeg"
    };

    download_and_install(url, &archive, |archive| {
        extract_single_binary(
            archive,
            &vendor_dir().join("_tmp_ffmpeg"),
            binary_name,
            &dest,
        )
    })
}

/// Extracts `archive` into a scratch folder and installs the one binary
/// named `binary_name` from it as `dest`.
fn extract_single_binary(
    archive: &Path,
    tmp_dir: &Path,
    binary_name: &str,
    dest: &Path,
) -> Result<(), String> {
    let _ = std::fs::remove_dir_all(tmp_dir);
    std::fs::create_dir_all(tmp_dir).map_err(|e| format!("Cannot create {tmp_dir:?}: {e}"))?;
    let result = (|| {
        extract_archive(archive, tmp_dir)?;
        let found = find_file_in(tmp_dir, binary_name)
            .ok_or_else(|| format!("Could not find {binary_name} in downloaded archive"))?;
        install_file_atomically(&found, dest)
    })();
    let _ = std::fs::remove_dir_all(tmp_dir);
    result
}

// ─── Step 2: Download uv ────────────────────────────────────────────

fn uv_download_url() -> Result<&'static str, String> {
    match (std::env::consts::OS, std::env::consts::ARCH) {
        ("linux", "x86_64") => Ok(
            "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-unknown-linux-gnu.tar.gz",
        ),
        ("linux", "aarch64") => Ok(
            "https://github.com/astral-sh/uv/releases/latest/download/uv-aarch64-unknown-linux-gnu.tar.gz",
        ),
        ("macos", "aarch64") => Ok(
            "https://github.com/astral-sh/uv/releases/latest/download/uv-aarch64-apple-darwin.tar.gz",
        ),
        ("macos", "x86_64") => Ok(
            "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-apple-darwin.tar.gz",
        ),
        ("windows", "x86_64") => Ok(
            "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip",
        ),
        (os, arch) => Err(format!("Unsupported platform for uv: {os}-{arch}")),
    }
}

pub fn step_download_uv() -> Result<(), String> {
    let dest = uv_path();
    if dest.is_file() {
        return Ok(());
    }

    let url = uv_download_url()?;
    let ext = if url.ends_with(".zip") {
        "zip"
    } else {
        "tar.gz"
    };
    let archive = downloads_dir().join(format!("uv.{ext}"));
    let binary_name = if cfg!(windows) { "uv.exe" } else { "uv" };

    download_and_install(url, &archive, |archive| {
        extract_single_binary(archive, &vendor_dir().join("_tmp_uv"), binary_name, &dest)
    })
}

// ─── uv helpers ──────────────────────────────────────────────────────

/// How often a uv command is run before setup gives up. uv keeps every
/// wheel it finished downloading in its cache, so a retry after a Wi-Fi
/// drop only fetches what is still missing.
const UV_ATTEMPTS: u64 = 3;

fn uv_command() -> Command {
    let mut cmd = silent_command(uv_path());
    // Slow, flaky Wi-Fi: wait longer for reads, retry more, and download a
    // few wheels at a time instead of dozens in parallel. Older uv builds
    // ignore variables they don't know.
    cmd.env("UV_HTTP_TIMEOUT", "180")
        .env("UV_HTTP_RETRIES", "8")
        .env("UV_CONCURRENT_DOWNLOADS", "4")
        .env("UV_NO_PROGRESS", "1");
    cmd
}

/// The last lines of a command's stderr: enough to see the actual error
/// without burying the setup screen in a pip log.
fn stderr_tail(stderr: &[u8]) -> String {
    const MAX_LINES: usize = 30;
    let text = String::from_utf8_lossy(stderr);
    let lines: Vec<&str> = text.lines().filter(|l| !l.trim().is_empty()).collect();
    let start = lines.len().saturating_sub(MAX_LINES);
    lines[start..].join("\n")
}

fn run_uv<S: AsRef<std::ffi::OsStr>>(
    what: &str,
    args: &[S],
    envs: &[(&str, &str)],
) -> Result<(), String> {
    let mut last_err = String::new();
    for attempt in 1..=UV_ATTEMPTS {
        // Ends with the app: a setup cut off by closing the window otherwise
        // went on downloading and installing into the venv unseen, beside
        // the next start's analyzer and setup run.
        let mut command = uv_command();
        command.args(args).envs(envs.iter().copied());
        if last_err.contains(WRITING_PACKAGES_FAILED) {
            // Without this uv passes over the package it left half written.
            command.arg("--reinstall");
        }
        let output = crate::process_tree::output_ending_with_app(&mut command)
            .map_err(|e| format!("Failed to run uv ({what}): {e}"))?;
        if output.status.success() {
            return Ok(());
        }
        last_err = stderr_tail(&output.stderr);
        warn!("[vendor] {what} failed (attempt {attempt}/{UV_ATTEMPTS}): {last_err}");
        if attempt < UV_ATTEMPTS {
            std::thread::sleep(Duration::from_secs(5 * attempt));
        }
    }
    Err(format!("{what} failed: {last_err}"))
}

// ─── Step 3: Install Python via uv ──────────────────────────────────

pub fn step_install_python() -> Result<(), String> {
    let python_dir = vendor_dir().join("python");
    if find_python_in(&python_dir).is_some() {
        return Ok(());
    }

    let args: [&std::ffi::OsStr; 4] = [
        "python".as_ref(),
        "install".as_ref(),
        "3.10".as_ref(),
        "--install-dir".as_ref(),
    ];
    let mut args = args.to_vec();
    args.push(python_dir.as_os_str());
    run_uv("uv python install", &args, &[])
}

/// Where uv unpacks a Python before moving it into place. What a setup cut off
/// there leaves is no installed Python.
const UV_PYTHON_SCRATCH: &str = ".temp";

fn find_python_in(dir: &Path) -> Option<PathBuf> {
    let target = if cfg!(windows) {
        "python.exe"
    } else {
        "python3.10"
    };
    walkdir::WalkDir::new(dir)
        .max_depth(5)
        .into_iter()
        .filter_entry(|entry| entry.file_name() != UV_PYTHON_SCRATCH)
        .flatten()
        .find(|entry| entry.file_type().is_file() && entry.file_name() == target)
        .map(walkdir::DirEntry::into_path)
}

// ─── Step 4: Create venv ─────────────────────────────────────────────

fn find_installed_python() -> Option<PathBuf> {
    find_python_in(&vendor_dir().join("python"))
}

pub fn step_create_venv() -> Result<(), String> {
    let venv_dir = vendor_dir().join("venv");
    if python_path().is_file() {
        return Ok(());
    }

    let installed_python = find_installed_python()
        .ok_or("Could not find installed Python — run python install first")?;

    let args: [&std::ffi::OsStr; 4] = [
        "venv".as_ref(),
        venv_dir.as_os_str(),
        "--python".as_ref(),
        installed_python.as_os_str(),
    ];
    run_uv("uv venv", &args, &[])
}

// ─── Step 5: Install packages ────────────────────────────────────────

struct GpuInfo {
    device: &'static str,
    torch_index: &'static str,
    legacy_torch: bool,
}

fn detect_gpu() -> GpuInfo {
    #[cfg(target_os = "macos")]
    {
        if cfg!(target_arch = "x86_64") {
            info!("[vendor] GPU detection: Intel Mac (CPU-only, torch < 2.3)");
            return GpuInfo {
                device: "cpu",
                torch_index: "https://download.pytorch.org/whl/cpu",
                legacy_torch: true,
            };
        }
        GpuInfo {
            device: "mps",
            torch_index: "https://download.pytorch.org/whl/cpu",
            legacy_torch: false,
        }
    }

    #[cfg(not(target_os = "macos"))]
    {
        match nvidia_smi_path() {
            Some(smi) => {
                let cuda_index = query_cuda_index(smi);
                info!("[vendor] GPU detection: CUDA (index {cuda_index})");
                GpuInfo {
                    device: "cuda",
                    torch_index: cuda_index,
                    legacy_torch: false,
                }
            }
            None => {
                info!("[vendor] GPU detection: CPU (nvidia-smi not found)");
                GpuInfo {
                    device: "cpu",
                    torch_index: "https://download.pytorch.org/whl/cpu",
                    legacy_torch: false,
                }
            }
        }
    }
}

/// Whether analysis can run on a GPU here, by the same rule setup uses to pick
/// the torch build: an NVIDIA driver on Windows/Linux, Apple Silicon on macOS.
pub(crate) fn has_gpu_acceleration() -> bool {
    #[cfg(target_os = "macos")]
    {
        !cfg!(target_arch = "x86_64")
    }

    #[cfg(not(target_os = "macos"))]
    {
        nvidia_smi_path().is_some()
    }
}

/// How long `nvidia-smi` may take. A sleeping laptop card needs a few seconds;
/// a driver in a bad state never answers.
#[cfg(not(target_os = "macos"))]
const NVIDIA_SMI_LIMIT: Duration = Duration::from_secs(10);

/// [`Command::output`] that gives up after `limit` with `TimedOut`. The process
/// is left to end by itself: one stuck in a driver cannot be killed.
#[cfg(not(target_os = "macos"))]
fn output_within(mut command: Command, limit: Duration) -> std::io::Result<std::process::Output> {
    let (sender, receiver) = std::sync::mpsc::channel();
    std::thread::spawn(move || sender.send(command.output()));
    receiver
        .recv_timeout(limit)
        .unwrap_or_else(|_| Err(std::io::ErrorKind::TimedOut.into()))
}

/// The NVIDIA cards' names and memory in MiB, one `name, memory` line each as
/// `nvidia-smi` prints them; empty when the driver does not know the query or
/// does not answer, `None` without an NVIDIA card.
pub(crate) fn nvidia_gpu_query() -> Option<String> {
    #[cfg(target_os = "macos")]
    {
        None
    }

    #[cfg(not(target_os = "macos"))]
    {
        let mut query = silent_command(nvidia_smi_path()?);
        query.args([
            "--query-gpu=name,memory.total",
            "--format=csv,noheader,nounits",
        ]);
        let output = output_within(query, NVIDIA_SMI_LIMIT)
            .inspect_err(|error| warn!("[vendor] nvidia-smi gave no answer: {error}"))
            .ok()
            .filter(|output| output.status.success());
        Some(output.map_or_else(String::new, |output| {
            String::from_utf8_lossy(&output.stdout).into_owned()
        }))
    }
}

/// Installed memory in GiB, or `None` where it can't be read.
pub(crate) fn total_memory_gib() -> Option<f64> {
    total_memory_bytes().map(|bytes| bytes as f64 / f64::from(1u32 << 30))
}

#[cfg(windows)]
#[allow(unsafe_code)]
fn total_memory_bytes() -> Option<u64> {
    use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};

    let mut status = MEMORYSTATUSEX {
        dwLength: u32::try_from(size_of::<MEMORYSTATUSEX>()).ok()?,
        ..MEMORYSTATUSEX::default()
    };
    // SAFETY: `status` is a writable MEMORYSTATUSEX with dwLength set, as the
    // call requires; it only writes into that struct.
    let ok = unsafe { GlobalMemoryStatusEx(&mut status) };
    (ok != 0 && status.ullTotalPhys > 0).then_some(status.ullTotalPhys)
}

#[cfg(target_os = "linux")]
fn total_memory_bytes() -> Option<u64> {
    let meminfo = std::fs::read_to_string("/proc/meminfo").ok()?;
    meminfo_total_bytes(&meminfo)
}

#[cfg(target_os = "macos")]
fn total_memory_bytes() -> Option<u64> {
    let output = silent_command("sysctl")
        .args(["-n", "hw.memsize"])
        .output()
        .ok()?;
    let bytes = String::from_utf8_lossy(&output.stdout).trim().parse().ok()?;
    (bytes > 0).then_some(bytes)
}

#[cfg(not(any(windows, target_os = "linux", target_os = "macos")))]
fn total_memory_bytes() -> Option<u64> {
    None
}

#[cfg_attr(not(any(test, target_os = "linux")), allow(dead_code))]
fn meminfo_total_bytes(meminfo: &str) -> Option<u64> {
    let line = meminfo.lines().find(|line| line.starts_with("MemTotal:"))?;
    let kib: u64 = line
        .trim_start_matches("MemTotal:")
        .trim()
        .trim_end_matches("kB")
        .trim()
        .parse()
        .ok()?;
    kib.checked_mul(1024).filter(|bytes| *bytes > 0)
}

#[cfg(not(target_os = "macos"))]
fn nvidia_smi_path() -> Option<&'static str> {
    let found = match output_within(silent_command("nvidia-smi"), NVIDIA_SMI_LIMIT) {
        Ok(output) => output.status.success(),
        Err(error) => error.kind() == std::io::ErrorKind::TimedOut,
    };

    if found {
        info!("[vendor] nvidia-smi found on PATH");
        Some("nvidia-smi")
    } else {
        info!("[vendor] nvidia-smi not found on PATH");
        None
    }
}

#[cfg(not(target_os = "macos"))]
fn query_cuda_index(nvidia_smi: &str) -> &'static str {
    let mut query = silent_command(nvidia_smi);
    query.args(["--query-gpu=compute_cap", "--format=csv,noheader"]);
    let output = output_within(query, NVIDIA_SMI_LIMIT);

    let major = output.ok().filter(|o| o.status.success()).and_then(|o| {
        let text = String::from_utf8_lossy(&o.stdout).trim().to_string();
        info!("[vendor] GPU compute capability: {text}");
        text.split('.').next().and_then(|m| m.parse::<u32>().ok())
    });

    match major {
        Some(v) if v >= 10 => "https://download.pytorch.org/whl/cu128",
        Some(_) => "https://download.pytorch.org/whl/cu126",
        None => {
            info!("[vendor] Could not query compute capability, falling back to cu126");
            "https://download.pytorch.org/whl/cu126"
        }
    }
}

/// Rough free space a fresh analyzer environment needs on the vendor drive
/// (wheels in uv's cache plus the unpacked venv), before any models.
fn required_free_bytes(device: &str) -> u64 {
    const GIB: u64 = 1024 * 1024 * 1024;
    if device == "cuda" { 14 * GIB } else { 5 * GIB }
}

fn torch_installed() -> bool {
    let venv = vendor_dir().join("venv");
    let site_packages = if cfg!(windows) {
        venv.join("Lib").join("site-packages")
    } else {
        // lib/python3.10/site-packages
        venv.join("lib").join("python3.10").join("site-packages")
    };
    site_packages.join("torch").is_dir()
}

/// Free bytes on the drive holding `path`, asked of the vendored Python so no
/// platform-specific code is needed here. `None` when it cannot be measured.
pub(crate) fn free_bytes(python: &Path, path: &Path) -> Option<u64> {
    let output = silent_command(python)
        .args([
            "-I",
            "-c",
            "import shutil, sys; print(shutil.disk_usage(sys.argv[1]).free)",
        ])
        .arg(path)
        .output()
        .ok()?;
    if !output.status.success() {
        return None;
    }
    String::from_utf8_lossy(&output.stdout).trim().parse().ok()
}

fn format_gib(bytes: u64) -> String {
    format!("{:.1} GB", bytes as f64 / (1024.0 * 1024.0 * 1024.0))
}

fn check_free_space(device: &str) -> Result<(), String> {
    // A rerun on top of an installed environment only adds a little.
    if torch_installed() {
        return Ok(());
    }
    let need = required_free_bytes(device);
    let dir = vendor_dir();
    match free_bytes(&python_path(), &dir) {
        Some(free) if free < need => Err(format!(
            "Not enough disk space: setup needs about {} free on the drive of {}, but only {} is available.",
            format_gib(need),
            dir.display(),
            format_gib(free)
        )),
        Some(_) => Ok(()),
        None => {
            warn!("[vendor] could not measure free disk space; continuing");
            Ok(())
        }
    }
}

pub fn step_install_packages() -> Result<(), String> {
    let gpu = detect_gpu();
    check_free_space(gpu.device)?;

    let py = python_path();
    let venv = vendor_dir().join("venv");
    let install = PackageInstall::begin(&venv)?;
    let installed = install_packages(&gpu, &py);
    install.end(&installed);
    installed?;

    if let Err(error) = verify_python_imports(&py) {
        // Installing over it would find every package there: start anew.
        let _ = PackageInstall::begin(&venv);
        return Err(error);
    }
    prefetch_punkt_tab(&py);
    Ok(())
}

fn install_packages(gpu: &GpuInfo, py: &Path) -> Result<(), String> {
    let py_str = py.to_string_lossy().to_string();
    let index = gpu.torch_index;

    let (audio_sep_pkg, whisperx_pkg) = if gpu.legacy_torch {
        ("audio-separator>=0.24,<0.25", "whisperx>=3.3.0,<3.3.4")
    } else if gpu.device == "cuda" {
        ("audio-separator[gpu]>=0.25", "whisperx>=3.8.7rc1")
    } else {
        ("audio-separator>=0.25", "whisperx>=3.8.7rc1")
    };

    run_uv(
        "Build deps install",
        &[
            "pip",
            "install",
            "cython",
            "setuptools",
            "--python",
            &py_str,
        ],
        &[],
    )?;

    let mut pkg_args: Vec<&str> = vec![
        "pip",
        "install",
        "demucs>=4.0.0",
        whisperx_pkg,
        "soundfile",
        "huggingface_hub>=0.27.0",
        "transformers>=5.13.0",
        audio_sep_pkg,
        "onnx-asr>=0.5.0",
        "onnxruntime>=1.17",
        "fugashi[unidic-lite]>=1.3",
        "pykakasi>=2.3",
        "jieba>=0.42",
        "pypinyin>=0.50",
        "ToJyutping>=3.0",
        "hangul-romanize>=0.1.0",
        // Tokenizers the Qwen3 forced aligner uses internally for ja/ko.
        "nagisa>=0.2.11",
        "soynlp>=0.0.493",
    ];

    if gpu.legacy_torch {
        pkg_args.push("torch<2.3");
        pkg_args.push("torchaudio<2.3");
    }

    pkg_args.push("--python");
    pkg_args.push(&py_str);

    // Without a GPU, take torch from PyTorch's CPU index: on Linux the PyPI
    // wheel is the multi-GB CUDA build. (On Windows PyPI already ships the
    // CPU build, so this changes where it comes from, not what it is.)
    let torch_backend: &[(&str, &str)] = if gpu.device == "cpu" && !cfg!(target_os = "macos") {
        &[("UV_TORCH_BACKEND", "cpu")]
    } else {
        &[]
    };
    run_uv("Package install", &pkg_args, torch_backend)?;

    if gpu.device == "cuda" {
        let torch_args: Vec<&str> = vec![
            "pip",
            "install",
            "--reinstall-package",
            "torch",
            "--reinstall-package",
            "torchaudio",
            "--reinstall-package",
            "torchvision",
            "torch==2.10.0",
            "torchaudio==2.10.0",
            "torchvision==0.25.0",
            "--python",
            &py_str,
            "--index-url",
            index,
        ];
        run_uv("CUDA PyTorch install", &torch_args, &[])?;

        let nemo_args: Vec<&str> = vec![
            "pip",
            "install",
            "nemo_toolkit[asr]>=2.0.0",
            "--python",
            &py_str,
        ];
        run_uv("NeMo install", &nemo_args, &[])?;

        // `faster-whisper` pulls the CPU `onnxruntime` wheel and
        // `audio-separator[gpu]` pulls `onnxruntime-gpu`; both install under
        // the same import path, so whichever lands last wins the shared files.
        // The CPU wheel's build info has no `cuda_version`, which makes
        // onnxruntime skip loading the bundled CUDA/cuDNN wheels and silently
        // drop the CUDA provider. Reinstall the GPU wheel last so stem
        // separation can actually use the GPU.
        let ort_args: Vec<&str> = vec![
            "pip",
            "install",
            "--reinstall-package",
            "onnxruntime-gpu",
            "onnxruntime-gpu",
            "--python",
            &py_str,
        ];
        run_uv("onnxruntime-gpu reinstall", &ort_args, &[])?;
    }
    Ok(())
}

/// Downloads NLTK's `punkt_tab` data, which every word alignment loads, into
/// the models folder the analyzer gets as `NLTK_DATA`. Without it whisperx
/// fetches it in the middle of the first song, and a song analysed while
/// offline failed. A failure here is only logged: the analyzer tries again
/// before aligning and then says what is missing.
fn prefetch_punkt_tab(py: &Path) {
    let dir = models_dir().join("nltk_data");
    let result = silent_command(py)
        .args([
            "-I",
            "-c",
            "import sys, nltk; nltk.download('punkt_tab', download_dir=sys.argv[1], \
             quiet=True, raise_on_error=True)",
        ])
        .arg(&dir)
        .output();
    match result {
        Ok(output) if output.status.success() => {
            info!("[vendor] NLTK punkt_tab saved to {}", dir.display());
        }
        Ok(output) => warn!(
            "[vendor] Could not download NLTK punkt_tab; the analyzer will try again: {}",
            stderr_tail(&output.stderr)
        ),
        Err(e) => warn!("[vendor] Could not run Python to download NLTK punkt_tab: {e}"),
    }
}

/// What a failed import check means on Windows, where the usual cause is a
/// missing or outdated Microsoft Visual C++ runtime: python-build-standalone
/// ships `vcruntime140.dll` but torch also needs `msvcp140.dll`, which only
/// the VC++ Redistributable installs.
fn import_failure_message(stderr: &str) -> String {
    let dll_problem = [
        "WinError 126",
        "WinError 1114",
        "DLL load failed",
        "Visual C++",
    ]
    .iter()
    .any(|needle| stderr.contains(needle));
    if dll_problem {
        format!(
            "Python packages were installed but could not be loaded. The Microsoft Visual C++ \
             Redistributable (x64) is missing or outdated: install the latest one from \
             https://aka.ms/vs/17/release/vc_redist.x64.exe and run setup again.\n{stderr}"
        )
    } else {
        format!("Python packages were installed but could not be loaded:\n{stderr}")
    }
}

/// Loads the native libraries analysis depends on, so a broken environment
/// fails here, with advice, instead of on the first song.
fn verify_python_imports(py: &Path) -> Result<(), String> {
    let output = silent_command(py)
        .args([
            "-I",
            "-c",
            "import torch, ctranslate2, onnxruntime, soundfile",
        ])
        .output()
        .map_err(|e| format!("Failed to run the installed Python: {e}"))?;
    if output.status.success() {
        return Ok(());
    }
    let tail = format!(
        "{}\n{}",
        stderr_tail(&output.stdout),
        stderr_tail(&output.stderr)
    );
    Err(import_failure_message(tail.trim()))
}

// ─── Step 6: Extract analyzer scripts ────────────────────────────────

pub fn step_extract_scripts() -> Result<(), String> {
    vendor_scripts::write_scripts(&analyzer_dir())
        .map_err(|e| format!("Failed to write scripts: {e}"))?;
    Ok(())
}

/// Refresh the embedded analyzer scripts on top of an already-set-up vendor dir.
/// No-op when setup hasn't completed yet — initial extraction is handled by
/// `step_extract_scripts` during the setup flow.
pub fn refresh_analyzer_scripts_if_ready() -> Result<(), String> {
    if !is_ready() {
        return Ok(());
    }

    vendor_scripts::write_scripts(&analyzer_dir())
        .map_err(|e| format!("Failed to refresh analyzer scripts: {e}"))
}

pub fn mark_ready() -> Result<(), String> {
    std::fs::write(ready_marker(), "ok").map_err(|e| format!("Failed to mark ready: {e}"))
}

#[cfg(test)]
mod tests {
    use std::{
        io::{Read, Write},
        net::TcpListener,
        sync::{Arc, Mutex},
    };

    use super::*;

    #[test]
    fn meminfo_total() {
        let meminfo = "MemTotal:        7968292 kB\nMemFree:          123456 kB\n";
        assert_eq!(meminfo_total_bytes(meminfo), Some(7_968_292 * 1024));
        assert_eq!(meminfo_total_bytes("MemFree: 1 kB\n"), None);
        assert_eq!(meminfo_total_bytes("MemTotal: x kB\n"), None);
    }

    #[test]
    fn a_file_another_program_has_open_is_tried_again() {
        let mut tries = 0;
        let locked = |kind: std::io::ErrorKind| Err(std::io::Error::from(kind));
        let freed = waiting_while_locked(Path::new("song.mp4"), || {
            tries += 1;
            if tries < 3 {
                return locked(std::io::ErrorKind::PermissionDenied);
            }
            Ok(())
        });
        assert!(freed.is_ok());
        assert_eq!(tries, 3);

        let mut tries = 0;
        let gone = waiting_while_locked(Path::new("song.mp4"), || {
            tries += 1;
            locked(std::io::ErrorKind::NotFound)
        });
        assert!(gone.is_err());
        assert_eq!(tries, 1, "waiting does not help here");
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn a_command_that_hangs_is_given_up() {
        let mut hanging = silent_command("sleep");
        hanging.arg("20");
        let started = std::time::Instant::now();
        let error = output_within(hanging, Duration::from_millis(200)).expect_err("no answer");
        assert_eq!(error.kind(), std::io::ErrorKind::TimedOut);
        assert!(started.elapsed() < Duration::from_secs(5));

        let mut quick = silent_command("echo");
        quick.arg("NVIDIA T400, 2048");
        let output = output_within(quick, Duration::from_secs(10)).expect("answer");
        assert_eq!(output.stdout, b"NVIDIA T400, 2048\n");
        assert!(output_within(silent_command("no-such-program"), Duration::from_secs(10)).is_err());
    }

    type Handler = Box<dyn Fn(usize, &str) -> Vec<u8> + Send>;

    /// A one-thread HTTP server: request `i` gets `handler(i, request_head)`
    /// written back verbatim, then the connection is closed. Returns the base
    /// URL and the request heads it saw.
    fn serve(requests: usize, handler: Handler) -> (String, Arc<Mutex<Vec<String>>>) {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let url = format!("http://{}/file.bin", listener.local_addr().expect("addr"));
        let seen = Arc::new(Mutex::new(Vec::new()));
        let seen_in_thread = seen.clone();
        std::thread::spawn(move || {
            for i in 0..requests {
                let Ok((mut stream, _)) = listener.accept() else {
                    return;
                };
                let mut head = Vec::new();
                let mut byte = [0u8; 1];
                while !head.ends_with(b"\r\n\r\n") {
                    if stream.read(&mut byte).unwrap_or(0) == 0 {
                        break;
                    }
                    head.push(byte[0]);
                }
                let head = String::from_utf8_lossy(&head).to_lowercase();
                let reply = handler(i, &head);
                seen_in_thread.lock().expect("lock").push(head);
                let _ = stream.write_all(&reply);
                let _ = stream.flush();
            }
        });
        (url, seen)
    }

    fn response(status: &str, headers: &[String], body: &[u8]) -> Vec<u8> {
        let mut out = format!("HTTP/1.1 {status}\r\nConnection: close\r\n");
        for h in headers {
            out.push_str(h);
            out.push_str("\r\n");
        }
        out.push_str("\r\n");
        let mut out = out.into_bytes();
        out.extend_from_slice(body);
        out
    }

    fn payload(len: usize, seed: u8) -> Vec<u8> {
        (0..len)
            .map(|i| (i as u8).wrapping_mul(31).wrapping_add(seed))
            .collect()
    }

    fn quick_download(url: &str, dest: &Path) -> Result<(), String> {
        download_to_file_with(
            &download_agent(),
            url,
            dest,
            Duration::from_millis(1),
            &|| false,
        )
    }

    #[test]
    fn parses_content_range() {
        assert_eq!(
            parse_content_range("bytes 400-999/1000"),
            Some((400, Some(1000)))
        );
        assert_eq!(parse_content_range("bytes 5-9/*"), Some((5, None)));
        assert_eq!(parse_content_range("items 1-2/3"), None);
    }

    #[test]
    fn resumes_a_download_cut_off_midway() {
        let data = payload(1000, 7);
        let served = data.clone();
        let (url, seen) = serve(
            2,
            Box::new(move |i, head| match i {
                // Promise 1000 bytes, deliver 400, drop the connection.
                0 => response(
                    "200 OK",
                    &["Content-Length: 1000".into(), "ETag: \"v1\"".into()],
                    &served[..400],
                ),
                _ if head.contains("range: bytes=400-") && head.contains("if-range: \"v1\"") => {
                    response(
                        "206 Partial Content",
                        &[
                            "Content-Length: 600".into(),
                            "Content-Range: bytes 400-999/1000".into(),
                            "ETag: \"v1\"".into(),
                        ],
                        &served[400..],
                    )
                }
                _ => response(
                    "500 Internal Server Error",
                    &["Content-Length: 0".into()],
                    b"",
                ),
            }),
        );
        let dir = tempdir();
        let dest = dir.join("file.bin");

        quick_download(&url, &dest).expect("download");

        assert_eq!(std::fs::read(&dest).expect("read"), data);
        assert!(!partial_path(&dest).exists());
        assert!(!validator_path(&partial_path(&dest)).exists());
        assert_eq!(seen.lock().expect("lock").len(), 2);
    }

    #[test]
    fn a_stopped_download_carries_on_where_it_was() {
        let data = payload(100_000, 9);
        let served = data.clone();
        let (url, seen) = serve(
            2,
            Box::new(move |i, head| {
                let from = head
                    .split("range: bytes=")
                    .nth(1)
                    .and_then(|rest| rest.split('-').next())
                    .and_then(|from| from.parse::<usize>().ok());
                match (i, from) {
                    (0, None) => response(
                        "200 OK",
                        &["Content-Length: 100000".into(), "ETag: \"v1\"".into()],
                        &served,
                    ),
                    (_, Some(from)) => response(
                        "206 Partial Content",
                        &[
                            format!("Content-Length: {}", served.len() - from),
                            format!("Content-Range: bytes {from}-99999/100000"),
                        ],
                        &served[from..],
                    ),
                    _ => response("404 Not Found", &["Content-Length: 0".into()], b""),
                }
            }),
        );
        let dir = tempdir();
        let dest = dir.join("file.bin");
        let part = partial_path(&dest);
        let get = |stopped: &dyn Fn() -> bool| {
            let backoff = Duration::from_millis(1);
            download_to_file_with(&download_agent(), &url, &dest, backoff, stopped)
        };

        let result = get(&|| file_len(&part) > 0);
        assert_eq!(result, Err(DOWNLOAD_STOPPED.to_string()));
        assert!(!dest.exists());
        let kept = file_len(&part);
        assert!(kept > 0 && kept < 100_000, "{kept}");

        get(&|| false).expect("download");
        assert_eq!(std::fs::read(&dest).expect("read"), data);
        let seen = seen.lock().expect("lock");
        assert!(seen[1].contains(&format!("range: bytes={kept}-")));
    }

    /// Leaves the first `kept` bytes of `served` and then `zeros` zeros as a
    /// power cut would, and answers one request with what it asks for.
    fn download_after_a_power_cut(
        served: Vec<u8>,
        kept: usize,
        zeros: usize,
        validator: &str,
    ) -> (Vec<u8>, String) {
        let dir = tempdir();
        let dest = dir.join("file.bin");
        let part = partial_path(&dest);
        std::fs::write(&part, [&served[..kept], &vec![0; zeros][..]].concat()).expect("part");
        std::fs::write(validator_path(&part), validator).expect("validator");
        let (url, seen) = serve(
            1,
            Box::new(move |_, head| {
                let total = served.len();
                let from = head
                    .split("range: bytes=")
                    .nth(1)
                    .and_then(|rest| rest.split('-').next())
                    .and_then(|from| from.parse::<usize>().ok());
                match from {
                    Some(from) => response(
                        "206 Partial Content",
                        &[
                            format!("Content-Length: {}", total - from),
                            format!("Content-Range: bytes {from}-{}/{total}", total - 1),
                        ],
                        &served[from..],
                    ),
                    None => response("200 OK", &[format!("Content-Length: {total}")], &served),
                }
            }),
        );
        quick_download(&url, &dest).expect("download");
        let head = seen.lock().expect("lock")[0].clone();
        (std::fs::read(&dest).expect("read"), head)
    }

    #[test]
    fn zeros_a_power_cut_left_are_not_carried_on() {
        let data = payload(1000, 7);
        let (got, head) = download_after_a_power_cut(data.clone(), 400, 300, "\"v1\"");
        assert!(got == data, "the zeros stayed in the file");
        assert!(head.contains("range: bytes=400-"), "{head}");
    }

    #[test]
    fn a_validator_damaged_by_a_power_cut_is_not_sent() {
        let data = payload(1000, 7);
        let (got, head) = download_after_a_power_cut(data.clone(), 400, 0, "\0\0\0\0");
        assert!(got == data);
        assert!(!head.contains("range:"), "{head}");
    }

    #[test]
    fn a_stop_does_not_wait_for_a_server_that_never_answers() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let url = format!("http://{}/file.bin", listener.local_addr().expect("addr"));
        std::thread::spawn(move || {
            let _stream = listener.accept().expect("accept");
            std::thread::sleep(Duration::from_secs(10));
        });
        let begin = std::time::Instant::now();

        let result = download_to_file_with(
            &download_agent(),
            &url,
            &tempdir().join("file.bin"),
            Duration::from_millis(1),
            &|| begin.elapsed() > Duration::from_secs(1),
        );

        assert_eq!(result, Err(DOWNLOAD_STOPPED.to_string()));
        assert!(begin.elapsed() < Duration::from_secs(5));
    }

    #[test]
    fn a_stop_does_not_wait_for_a_silent_connection() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind");
        let url = format!("http://{}/file.bin", listener.local_addr().expect("addr"));
        std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().expect("accept");
            let head = ["Content-Length: 1000".into(), "ETag: \"v1\"".into()];
            let _ = stream.write_all(&response("200 OK", &head, &payload(400, 7)));
            std::thread::sleep(Duration::from_secs(10));
        });
        let dir = tempdir();
        let dest = dir.join("file.bin");
        let part = partial_path(&dest);
        let begin = std::time::Instant::now();

        let result = download_to_file_with(
            &download_agent(),
            &url,
            &dest,
            Duration::from_millis(1),
            &|| begin.elapsed() > Duration::from_secs(1),
        );

        assert_eq!(result, Err(DOWNLOAD_STOPPED.to_string()));
        assert!(begin.elapsed() < Duration::from_secs(5));
        assert_eq!(file_len(&part), 400);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn a_full_drive_ends_the_download_at_once() {
        let data = payload(1000, 7);
        let (url, seen) = serve(
            2,
            Box::new(move |_, _| response("200 OK", &["Content-Length: 1000".into()], &data)),
        );
        let dir = tempdir();
        let dest = dir.join("file.bin");
        let part = partial_path(&dest);
        std::os::unix::fs::symlink("/dev/full", &part).expect("symlink");

        let err = quick_download(&url, &dest).expect_err("nothing can be written");

        assert!(err.contains(DRIVE_FULL), "{err}");
        assert!(part.symlink_metadata().is_err(), "the part takes no room");
        assert_eq!(seen.lock().expect("lock").len(), 1);
    }

    #[test]
    fn complete_partial_is_kept_when_the_server_says_416() {
        let data = payload(500, 5);
        let (url, seen) = serve(
            2,
            Box::new(move |i, head| match i {
                0 if head.contains("range: bytes=500-") => response(
                    "416 Range Not Satisfiable",
                    &[
                        "Content-Range: bytes */500".into(),
                        "Content-Length: 0".into(),
                    ],
                    b"",
                ),
                _ => response(
                    "500 Internal Server Error",
                    &["Content-Length: 0".into()],
                    b"",
                ),
            }),
        );
        let dir = tempdir();
        let dest = dir.join("file.bin");
        let part = partial_path(&dest);
        std::fs::write(&part, &data).expect("write part");
        std::fs::write(validator_path(&part), "\"v1\"").expect("write validator");

        quick_download(&url, &dest).expect("download");

        assert_eq!(std::fs::read(&dest).expect("read"), data);
        assert_eq!(
            seen.lock().expect("lock").len(),
            1,
            "nothing is fetched again"
        );
    }

    #[test]
    fn restarts_when_the_remote_file_changed() {
        let new = payload(300, 99);
        let served = new.clone();
        let (url, _) = serve(
            1,
            // Ignores the Range because If-Range no longer matches.
            Box::new(move |_, _| {
                response(
                    "200 OK",
                    &["Content-Length: 300".into(), "ETag: \"v2\"".into()],
                    &served,
                )
            }),
        );
        let dir = tempdir();
        let dest = dir.join("file.bin");
        let part = partial_path(&dest);
        std::fs::write(&part, payload(120, 1)).expect("write part");
        std::fs::write(validator_path(&part), "\"v1\"").expect("write validator");

        quick_download(&url, &dest).expect("download");

        assert_eq!(std::fs::read(&dest).expect("read"), new);
    }

    #[test]
    fn partial_without_validator_is_not_resumed() {
        let data = payload(50, 3);
        let served = data.clone();
        let (url, seen) = serve(
            1,
            Box::new(move |_, _| response("200 OK", &["Content-Length: 50".into()], &served)),
        );
        let dir = tempdir();
        let dest = dir.join("file.bin");
        std::fs::write(partial_path(&dest), b"garbage from a power cut").expect("write");

        quick_download(&url, &dest).expect("download");

        assert_eq!(std::fs::read(&dest).expect("read"), data);
        assert!(!seen.lock().expect("lock")[0].contains("range:"));
    }

    #[test]
    fn missing_file_fails_without_retrying() {
        let (url, seen) = serve(
            3,
            Box::new(|_, _| response("404 Not Found", &["Content-Length: 0".into()], b"")),
        );
        let dir = tempdir();
        let dest = dir.join("file.bin");

        let err = quick_download(&url, &dest).expect_err("404 must fail");

        assert!(err.contains("404"), "{err}");
        assert!(!dest.exists() && !partial_path(&dest).exists());
        assert_eq!(seen.lock().expect("lock").len(), 1);
    }

    #[test]
    fn gives_up_after_attempts_without_progress() {
        let (url, seen) = serve(
            DOWNLOAD_ATTEMPTS_WITHOUT_PROGRESS as usize,
            Box::new(|_, _| {
                response(
                    "503 Service Unavailable",
                    &["Content-Length: 0".into()],
                    b"",
                )
            }),
        );
        let dir = tempdir();

        let err = quick_download(&url, &dir.join("file.bin")).expect_err("must give up");

        assert!(err.contains("503"), "{err}");
        assert_eq!(
            seen.lock().expect("lock").len(),
            DOWNLOAD_ATTEMPTS_WITHOUT_PROGRESS as usize
        );
    }

    #[test]
    fn install_failure_downloads_the_archive_again() {
        let good = payload(64, 5);
        let served = good.clone();
        let (url, seen) = serve(
            1,
            Box::new(move |_, _| response("200 OK", &["Content-Length: 64".into()], &served)),
        );
        let dir = tempdir();
        let archive = dir.join("tool.zip");
        // A corrupt archive left over from an earlier run.
        std::fs::write(&archive, b"truncated").expect("write");

        let mut installed = Vec::new();
        download_and_install(&url, &archive, |path| {
            let bytes = std::fs::read(path).map_err(|e| e.to_string())?;
            if bytes != good {
                return Err("corrupt archive".into());
            }
            installed = bytes;
            Ok(())
        })
        .expect("install");

        assert_eq!(installed, good);
        assert!(!archive.exists(), "archive is removed after install");
        assert_eq!(seen.lock().expect("lock").len(), 1);
    }

    #[test]
    fn a_second_setup_run_waits_for_the_first() {
        let first = begin_setup_run().expect("no run in flight");
        assert!(matches!(begin_setup_run(), Err(None)));
        record_setup_progress(&SetupProgress {
            step: SetupStep::Dependencies,
            percent: 70,
            action: "Installing python dependencies...".to_string(),
        });
        match begin_setup_run() {
            Err(Some(progress)) => assert_eq!(progress.percent, 70),
            _ => panic!("a second run started while the first was running"),
        }
        drop(first);
        let again = begin_setup_run();
        assert!(again.is_ok(), "a run can start once the first ended");
    }

    #[test]
    fn a_python_still_being_unpacked_is_not_an_installed_one() {
        let dir = tempdir();
        let name = if cfg!(windows) {
            "python.exe"
        } else {
            "python3.10"
        };
        // uv unpacks here and moves the finished folder into place.
        let half = dir.join(".temp").join(".tmpAbCdEf").join("python");
        std::fs::create_dir_all(&half).expect("dir");
        std::fs::write(half.join(name), b"half").expect("file");
        assert_eq!(find_python_in(&dir), None);

        let whole = dir.join("cpython-3.10.20").join("bin");
        std::fs::create_dir_all(&whole).expect("dir");
        std::fs::write(whole.join(name), b"whole").expect("file");
        assert_eq!(find_python_in(&dir), Some(whole.join(name)));
        assert_eq!(find_python_in(&dir.join("missing")), None);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_venv_stays_marked_when_its_packages_may_be_half_written() {
        let dir = tempdir();
        let venv = dir.join("venv");
        std::fs::create_dir_all(&venv).expect("dir");
        assert!(!PackageInstall::was_cut_off(&venv));

        // The power went off, or the app was closed.
        let install = PackageInstall::begin(&venv).expect("mark");
        assert!(PackageInstall::was_cut_off(&venv));
        install.end(&Ok(()));
        assert!(!PackageInstall::was_cut_off(&venv));

        // The next setup deletes it, and that can be cut off or stopped by a
        // file in use as well, with its names deleted in any order.
        let install = PackageInstall::begin(&venv).expect("mark");
        std::fs::write(venv.join("python.exe"), "in use").expect("file");
        for entry in std::fs::read_dir(&venv).expect("dir").flatten() {
            if entry.file_name() != "python.exe" {
                std::fs::remove_file(entry.path()).expect("delete");
            }
        }
        assert!(PackageInstall::was_cut_off(&venv));
        install.end(&Ok(()));

        for (error, marked) in [
            (
                "Package install failed: error: Failed to install: torch-2.8.0.whl (torch==2.8.0)\n  Caused by: os error 112",
                true,
            ),
            (
                "Package install failed: error: Failed to fetch: `https://pypi.org/simple/torch/`",
                false,
            ),
        ] {
            let install = PackageInstall::begin(&venv).expect("mark");
            install.end(&Err(error.to_string()));
            assert_eq!(PackageInstall::was_cut_off(&venv), marked, "{error}");
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn stderr_tail_keeps_the_last_lines() {
        let text: String = (0..100).map(|i| format!("line {i}\n\n")).collect();
        let tail = stderr_tail(text.as_bytes());
        assert_eq!(tail.lines().count(), 30);
        assert!(tail.starts_with("line 70") && tail.ends_with("line 99"));
    }

    #[test]
    fn dll_load_errors_point_to_the_vc_runtime() {
        let msg = import_failure_message(
            "OSError: [WinError 1114] A dynamic link library (DLL) initialization routine failed. Error loading c10.dll",
        );
        assert!(msg.contains("vc_redist.x64.exe"), "{msg}");
        let other = import_failure_message("ModuleNotFoundError: No module named 'ctranslate2'");
        assert!(!other.contains("vc_redist"), "{other}");
    }

    #[test]
    fn cpu_needs_less_space_than_cuda() {
        assert!(required_free_bytes("cpu") < required_free_bytes("cuda"));
    }

    fn tempdir() -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "nightingale-vendor-test-{}-{}",
            std::process::id(),
            rand::random::<u64>()
        ));
        std::fs::create_dir_all(&dir).expect("tempdir");
        dir
    }
}
