//! Runs `song_finder.py` sub-commands and reads their JSON-line output.

use std::cell::RefCell;
use std::ffi::OsString;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, RwLock, RwLockReadGuard, RwLockWriteGuard};

use serde::Deserialize;
use tracing::info;

use super::env::{ensure_script, song_finder_python};
use super::types::{DownloadMode, JobError, SongFinderCandidate};
use crate::vendor::{ffmpeg_path, silent_command};

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct DownloadedFile {
    pub(crate) path: PathBuf,
    pub(crate) artist: String,
    pub(crate) title: String,
    pub(crate) video_id: String,
}

pub(crate) trait FinderRunner: Send + Sync {
    fn search(&self, query: &str, mode: DownloadMode)
    -> Result<Vec<SongFinderCandidate>, JobError>;
    fn download(
        &self,
        url: &str,
        mode: DownloadMode,
        folder: &Path,
        on_progress: &mut dyn FnMut(Option<f32>),
    ) -> Result<DownloadedFile, JobError>;
    fn recognize(&self, pcm16k_le: &[u8]) -> Result<String, JobError>;
}

fn normalized(text: &str) -> String {
    text.chars()
        .filter(|c| c.is_alphanumeric())
        .flat_map(char::to_lowercase)
        .collect()
}

fn matched_words(candidate: &SongFinderCandidate, words: &[String]) -> usize {
    let haystack = normalized(&format!("{} {}", candidate.title, candidate.channel));
    words
        .iter()
        .filter(|word| haystack.contains(word.as_str()))
        .count()
}

/// Searches for `mode`. In video mode real music videos that match the query
/// as well as the best result come first, and when there is none the song is
/// searched again for audio. Returns the results and the mode they were
/// ranked for.
pub(crate) fn search_for_mode(
    runner: &dyn FinderRunner,
    query: &str,
    mode: DownloadMode,
) -> Result<(Vec<SongFinderCandidate>, DownloadMode), JobError> {
    let mut candidates = runner.search(query, mode)?;
    if mode != DownloadMode::Video {
        return Ok((candidates, mode));
    }
    let words: Vec<String> = query
        .split_whitespace()
        .map(normalized)
        .filter(|word| !word.is_empty())
        .collect();
    let best = candidates
        .iter()
        .map(|candidate| matched_words(candidate, &words))
        .max()
        .unwrap_or(0);
    let is_matching_video = |candidate: &SongFinderCandidate| {
        candidate.is_music_video() && matched_words(candidate, &words) >= best
    };
    if candidates.iter().any(is_matching_video) {
        candidates.sort_by_key(|candidate| !is_matching_video(candidate));
        return Ok((candidates, mode));
    }
    Ok((
        runner.search(query, DownloadMode::Audio)?,
        DownloadMode::Audio,
    ))
}

#[derive(Debug, Clone, PartialEq)]
pub(crate) enum RunnerEvent {
    Progress(Option<f32>),
    Candidates(Vec<SongFinderCandidate>),
    Text(String),
    Done(DownloadedFile),
    Error(JobError),
}

#[derive(Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
enum RawEvent {
    Progress {
        percent: Option<f32>,
    },
    Result {
        candidates: Option<Vec<SongFinderCandidate>>,
        text: Option<String>,
    },
    Done {
        path: String,
        artist: String,
        title: String,
        #[serde(rename = "videoId")]
        video_id: String,
    },
    Error {
        code: String,
        message: String,
    },
}

/// One stdout line of `song_finder.py`; anything that is not one of its JSON
/// events (yt-dlp chatter, blank lines) gives `None`.
pub(crate) fn parse_event_line(line: &str) -> Option<RunnerEvent> {
    let raw: RawEvent = serde_json::from_str(line.trim()).ok()?;
    Some(match raw {
        RawEvent::Progress { percent } => RunnerEvent::Progress(percent),
        RawEvent::Result {
            candidates: Some(candidates),
            ..
        } => RunnerEvent::Candidates(candidates),
        RawEvent::Result {
            text: Some(text), ..
        } => RunnerEvent::Text(text),
        RawEvent::Result { .. } => return None,
        RawEvent::Done {
            path,
            artist,
            title,
            video_id,
        } => RunnerEvent::Done(DownloadedFile {
            path: PathBuf::from(path),
            artist,
            title,
            video_id,
        }),
        RawEvent::Error { code, message } => RunnerEvent::Error(JobError { code, message }),
    })
}

fn mode_arg(mode: DownloadMode) -> &'static str {
    match mode {
        DownloadMode::Audio => "audio",
        DownloadMode::Video => "video",
        DownloadMode::Karaoke => "karaoke",
    }
}

/// Runs the real script with the song finder venv's Python.
pub(crate) struct PythonRunner;

/// Every running song finder process and the job it works for (`None` for a
/// search or voice lookup outside a job), so removing a job or closing the app
/// can stop it (and the yt-dlp and ffmpeg processes under it) instead of
/// leaving it to finish on its own.
static RUNNING: Mutex<Vec<(u32, Option<String>)>> = Mutex::new(Vec::new());

/// Set once the app is closing: no new process starts after that.
static SHUTTING_DOWN: AtomicBool = AtomicBool::new(false);

thread_local! {
    /// The job the worker thread is running, recorded with each process it starts.
    static CURRENT_JOB: RefCell<Option<String>> = const { RefCell::new(None) };
}

/// Runs `work` with `id` recorded as the job its processes belong to.
pub(super) fn for_job<R>(id: &str, work: impl FnOnce() -> R) -> R {
    CURRENT_JOB.with(|job| *job.borrow_mut() = Some(id.to_string()));
    let result = work();
    CURRENT_JOB.with(|job| *job.borrow_mut() = None);
    result
}

fn current_job() -> Option<String> {
    CURRENT_JOB.with(|job| job.borrow().clone())
}

/// Runs read the shared Python environment; the yt-dlp upgrade replaces
/// packages in it, so it only runs while no run is using it.
static ENV_LOCK: RwLock<()> = RwLock::new(());

pub(super) fn env_read() -> RwLockReadGuard<'static, ()> {
    ENV_LOCK
        .read()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

/// `None` while a search or download is running; the caller skips its work
/// rather than make new searches wait behind it.
pub(super) fn try_env_write() -> Option<RwLockWriteGuard<'static, ()>> {
    match ENV_LOCK.try_write() {
        Ok(guard) => Some(guard),
        Err(std::sync::TryLockError::Poisoned(poisoned)) => Some(poisoned.into_inner()),
        Err(std::sync::TryLockError::WouldBlock) => None,
    }
}

fn running() -> std::sync::MutexGuard<'static, Vec<(u32, Option<String>)>> {
    RUNNING
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

pub(crate) fn shutting_down() -> bool {
    SHUTTING_DOWN.load(Ordering::SeqCst)
}

/// Stops the processes started for job `id`.
pub(crate) fn stop_job(id: &str) {
    let pids: Vec<u32> = running()
        .iter()
        .filter(|(_, job)| job.as_deref() == Some(id))
        .map(|(pid, _)| *pid)
        .collect();
    for pid in pids {
        kill_tree(pid);
    }
}

/// Stops every process and lets no new one start; called when the app exits.
pub(crate) fn shut_down() {
    let pids: Vec<u32> = {
        let running = running();
        SHUTTING_DOWN.store(true, Ordering::SeqCst);
        running.iter().map(|(pid, _)| *pid).collect()
    };
    for pid in pids {
        kill_tree(pid);
    }
}

#[cfg(windows)]
fn kill_tree(pid: u32) {
    let result = silent_command("taskkill")
        .args(["/PID", &pid.to_string(), "/T", "/F"])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    if let Err(error) = result {
        tracing::warn!("[song-finder] could not stop process {pid}: {error}");
    }
}

#[cfg(not(windows))]
fn kill_tree(pid: u32) {
    // The child leads its own process group, so this reaches yt-dlp and
    // ffmpeg too.
    let result = std::process::Command::new("kill")
        .args(["-KILL", "--", &format!("-{pid}")])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    if let Err(error) = result {
        tracing::warn!("[song-finder] could not stop process {pid}: {error}");
    }
}

impl PythonRunner {
    /// Runs one sub-command; progress goes to `on_progress`, the last
    /// result/done/error event is returned.
    fn run(
        &self,
        args: &[OsString],
        failure_code: &str,
        on_progress: &mut dyn FnMut(Option<f32>),
    ) -> Result<RunnerEvent, JobError> {
        let script = ensure_script().map_err(|e| JobError::new("not_ready", e))?;
        let _env = env_read();
        let mut command = silent_command(song_finder_python());
        command
            .arg(script)
            .args(args)
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(unix)]
        std::os::unix::process::CommandExt::process_group(&mut command, 0);
        // Checked under the same lock `shut_down` takes, so no process
        // starts after the app has begun closing.
        let mut child = {
            let mut running = running();
            if shutting_down() {
                return Err(JobError::new("cancelled", "the app is closing"));
            }
            let child = command
                .spawn()
                .map_err(|e| JobError::new("not_ready", format!("failed to start Python: {e}")))?;
            running.push((child.id(), current_job()));
            child
        };
        let pid = child.id();

        let stderr_logger = child.stderr.take().map(|stderr| {
            std::thread::spawn(move || {
                for line in read_lines(stderr) {
                    info!("[song-finder py] {line}");
                }
            })
        });

        let mut terminal = None;
        if let Some(stdout) = child.stdout.take() {
            for line in read_lines(stdout) {
                match parse_event_line(&line) {
                    Some(RunnerEvent::Progress(percent)) => on_progress(percent),
                    Some(event) => terminal = Some(event),
                    None => {}
                }
            }
        }
        let status = child.wait();
        running().retain(|(running_pid, _)| *running_pid != pid);
        if let Some(handle) = stderr_logger {
            let _ = handle.join();
        }
        terminal.ok_or_else(|| {
            let detail = match status {
                Ok(status) => format!("song finder exited without a result ({status})"),
                Err(e) => format!("song finder did not finish: {e}"),
            };
            JobError::new(failure_code, detail)
        })
    }
}

fn read_lines(reader: impl Read) -> impl Iterator<Item = String> {
    let mut reader = BufReader::new(reader);
    std::iter::from_fn(move || {
        let mut buf = Vec::new();
        match reader.read_until(b'\n', &mut buf) {
            Ok(0) | Err(_) => None,
            Ok(_) => Some(String::from_utf8_lossy(&buf).trim_end().to_string()),
        }
    })
}

/// `--name=value` in one argument, so a value starting with `-` is never
/// read as an option.
fn option(name: &str, value: impl AsRef<std::ffi::OsStr>) -> OsString {
    let mut arg = OsString::from(name);
    arg.push("=");
    arg.push(value);
    arg
}

fn unexpected(event: RunnerEvent, failure_code: &str) -> JobError {
    match event {
        RunnerEvent::Error(error) => error,
        other => JobError::new(failure_code, format!("unexpected output: {other:?}")),
    }
}

impl FinderRunner for PythonRunner {
    fn search(
        &self,
        query: &str,
        mode: DownloadMode,
    ) -> Result<Vec<SongFinderCandidate>, JobError> {
        let args: Vec<OsString> = vec![
            "search".into(),
            option("--query", query),
            option("--mode", mode_arg(mode)),
        ];
        match self.run(&args, "search_failed", &mut |_| {})? {
            RunnerEvent::Candidates(candidates) => Ok(candidates),
            other => Err(unexpected(other, "search_failed")),
        }
    }

    fn download(
        &self,
        url: &str,
        mode: DownloadMode,
        folder: &Path,
        on_progress: &mut dyn FnMut(Option<f32>),
    ) -> Result<DownloadedFile, JobError> {
        let args: Vec<OsString> = vec![
            "download".into(),
            option("--url", url),
            option("--mode", mode_arg(mode)),
            option("--folder", folder),
            option("--ffmpeg", ffmpeg_path()),
        ];
        match self.run(&args, "download_failed", on_progress)? {
            RunnerEvent::Done(file) => Ok(file),
            other => Err(unexpected(other, "download_failed")),
        }
    }

    fn recognize(&self, pcm16k_le: &[u8]) -> Result<String, JobError> {
        let pcm_path = std::env::temp_dir().join(format!(
            "nightingale-voice-{:08x}.pcm",
            rand::random::<u32>()
        ));
        std::fs::write(&pcm_path, pcm16k_le)
            .map_err(|e| JobError::new("not_understood", format!("could not save audio: {e}")))?;
        let args: Vec<OsString> = vec!["recognize".into(), option("--pcm", &pcm_path)];
        let result = self.run(&args, "voice_failed", &mut |_| {});
        let _ = std::fs::remove_file(&pcm_path);
        match result? {
            RunnerEvent::Text(text) => Ok(text),
            other => Err(unexpected(other, "voice_failed")),
        }
    }
}
