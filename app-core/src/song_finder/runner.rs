//! Runs `song_finder.py` sub-commands and reads their JSON-line output.

use std::cell::RefCell;
use std::ffi::OsString;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, AtomicU8, Ordering};
use std::sync::{Condvar, Mutex, RwLock, RwLockReadGuard, RwLockWriteGuard};
use std::time::{Duration, Instant};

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
    /// `song_length` is the song's real length in seconds when known; audio
    /// results of that length are preferred.
    fn search(
        &self,
        query: &str,
        mode: DownloadMode,
        song_length: Option<f64>,
    ) -> Result<Vec<SongFinderCandidate>, JobError>;
    fn download(
        &self,
        url: &str,
        mode: DownloadMode,
        folder: &Path,
        on_progress: &mut dyn FnMut(Option<f32>),
    ) -> Result<DownloadedFile, JobError>;
    fn recognize(&self, pcm16k_le: &[u8]) -> Result<String, JobError>;
    /// Finds the TJ노래방 karaoke video of a song and saves it to `out`, for
    /// reading the lyric timing from its picture. `should_stop` is polled
    /// while it runs; returning `true` stops the search or download.
    fn tj_video(
        &self,
        title: &str,
        artist: &str,
        duration_secs: Option<f64>,
        out: &Path,
        should_stop: &(dyn Fn() -> bool + Sync),
    ) -> Result<DownloadedFile, JobError> {
        let _ = (title, artist, duration_secs, out, should_stop);
        Err(JobError::new(
            "not_ready",
            "this runner cannot look up TJ videos",
        ))
    }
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
/// ranked for. `song_length` is asked only before an audio search, the only
/// one that ranks by length.
pub(crate) fn search_for_mode(
    runner: &dyn FinderRunner,
    query: &str,
    mode: DownloadMode,
    song_length: &dyn Fn() -> Option<f64>,
) -> Result<(Vec<SongFinderCandidate>, DownloadMode), JobError> {
    let length = if mode == DownloadMode::Audio {
        song_length()
    } else {
        None
    };
    let mut candidates = runner.search(query, mode, length)?;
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
        runner.search(query, DownloadMode::Audio, song_length())?,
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

/// Jobs removed while the worker was running them. No new process starts
/// for them: a removal that lands just before the download's process starts
/// (while it waits for a yt-dlp upgrade, say) found nothing to stop, and the
/// whole song was downloaded only to be deleted.
static CANCELLED: Mutex<Vec<String>> = Mutex::new(Vec::new());

thread_local! {
    /// The job the worker thread is running, recorded with each process it starts.
    static CURRENT_JOB: RefCell<Option<String>> = const { RefCell::new(None) };
}

/// Runs `work` with `id` recorded as the job its processes belong to.
pub(super) fn for_job<R>(id: &str, work: impl FnOnce() -> R) -> R {
    CURRENT_JOB.with(|job| *job.borrow_mut() = Some(id.to_string()));
    let result = work();
    CURRENT_JOB.with(|job| *job.borrow_mut() = None);
    cancelled_jobs().retain(|job| job != id);
    result
}

fn cancelled_jobs() -> std::sync::MutexGuard<'static, Vec<String>> {
    CANCELLED
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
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

/// `None` while the environment is being upgraded, for work that would
/// rather be skipped than wait for it.
pub(super) fn try_env_read() -> Option<RwLockReadGuard<'static, ()>> {
    match ENV_LOCK.try_read() {
        Ok(guard) => Some(guard),
        Err(std::sync::TryLockError::Poisoned(poisoned)) => Some(poisoned.into_inner()),
        Err(std::sync::TryLockError::WouldBlock) => None,
    }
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
    // Under the lock a process is started with, so it either is listed
    // here or sees the job cancelled and does not start.
    let pids: Vec<u32> = {
        let running = running();
        cancelled_jobs().push(id.to_string());
        running
            .iter()
            .filter(|(_, job)| job.as_deref() == Some(id))
            .map(|(pid, _)| *pid)
            .collect()
    };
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
    let result = Command::new("kill")
        .args(["-KILL", "--", &format!("-{pid}")])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();
    if let Err(error) = result {
        tracing::warn!("[song-finder] could not stop process {pid}: {error}");
    }
}

/// Limits on one run of the script; the default is none of them.
#[derive(Default)]
pub(crate) struct RunLimits<'a> {
    /// The process (and everything it started) is stopped after this long,
    /// with error code `timeout`.
    pub(crate) deadline: Option<Duration>,
    /// Polled while the process runs; `true` stops it with error code
    /// `cancelled`.
    pub(crate) should_stop: Option<&'a (dyn Fn() -> bool + Sync)>,
    /// Fail with `env_busy` instead of waiting while the environment is
    /// being upgraded.
    pub(crate) skip_if_env_busy: bool,
    /// The process is stopped, with error code `network`, when it reports
    /// nothing (no progress or other event) for this long: on the car's
    /// Wi-Fi a dropped connection must end as a failed job the user can
    /// retry (and resume), not as a download that shows "downloading"
    /// forever.
    pub(crate) stall: Option<Duration>,
}

const WATCHDOG_POLL: Duration = Duration::from_millis(250);
/// How long the output may stay open once the script has exited, for its
/// last lines to arrive.
const OUTPUT_GRACE: Duration = Duration::from_secs(1);
const STOPPED_NONE: u8 = 0;
const STOPPED_DEADLINE: u8 = 1;
const STOPPED_ASKED: u8 = 2;
const STOPPED_STALLED: u8 = 3;

/// Stops process `pid` when `limits` say so, until `reaped` turns true. The
/// main thread sets `reaped` (under its lock) before it waits for the
/// process, so a kill never reaches a reused process id.
fn watchdog(
    pid: u32,
    limits: &RunLimits<'_>,
    reaped: &(Mutex<bool>, Condvar),
    stopped: &AtomicU8,
    last_event: &Mutex<Instant>,
) {
    let started = Instant::now();
    let (lock, wake) = reaped;
    let mut done = lock
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    loop {
        if *done {
            return;
        }
        let reason = if limits
            .deadline
            .is_some_and(|limit| started.elapsed() >= limit)
        {
            STOPPED_DEADLINE
        } else if limits.should_stop.is_some_and(|stop| stop()) {
            STOPPED_ASKED
        } else if limits.stall.is_some_and(|limit| {
            last_event
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner)
                .elapsed()
                >= limit
        }) {
            STOPPED_STALLED
        } else {
            STOPPED_NONE
        };
        if reason != STOPPED_NONE {
            stopped.store(reason, Ordering::SeqCst);
            kill_tree(pid);
            return;
        }
        done = wake
            .wait_timeout(done, WATCHDOG_POLL)
            .unwrap_or_else(std::sync::PoisonError::into_inner)
            .0;
    }
}

/// Starts `command` and reads its JSON-line events: progress goes to
/// `on_progress`, the last result/done/error event is returned.
fn run_command(
    mut command: Command,
    failure_code: &str,
    on_progress: &mut dyn FnMut(Option<f32>),
    limits: &RunLimits<'_>,
) -> Result<RunnerEvent, JobError> {
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(unix)]
    std::os::unix::process::CommandExt::process_group(&mut command, 0);
    // Searches and downloads run beside playback; it comes first.
    crate::process_tree::run_in_background(&mut command);
    // Checked under the same lock `shut_down` takes, so no process
    // starts after the app has begun closing.
    let mut child = {
        let mut running = running();
        if shutting_down() {
            return Err(JobError::new("cancelled", "the app is closing"));
        }
        if current_job().is_some_and(|job| cancelled_jobs().contains(&job)) {
            return Err(JobError::new("cancelled", "the job was removed"));
        }
        let child = command
            .spawn()
            .map_err(|e| JobError::new("not_ready", format!("failed to start Python: {e}")))?;
        running.push((child.id(), current_job()));
        child
    };
    // On Windows the Python and its yt-dlp/ffmpeg children share a job that
    // closes with the app, so an app crash no longer leaves downloads running;
    // whatever is left once the Python exits is stopped when this drops.
    #[cfg_attr(not(windows), allow(unused_variables))]
    let tree = crate::process_tree::ChildTree::attach(&child);
    let pid = child.id();

    let stderr_logger = child.stderr.take().map(|stderr| {
        std::thread::spawn(move || {
            for line in read_lines(stderr) {
                info!("[song-finder py] {line}");
            }
        })
    });
    // Read on a thread of its own, so the run can end when the script has
    // exited but a process it started still holds its output open: the read
    // would never see the end of it.
    let (line_sender, lines) = std::sync::mpsc::channel::<String>();
    let stdout_reader = child.stdout.take().map(|stdout| {
        std::thread::spawn(move || {
            for line in read_lines(stdout) {
                if line_sender.send(line).is_err() {
                    break;
                }
            }
        })
    });

    let reaped = (Mutex::new(false), Condvar::new());
    let stopped = AtomicU8::new(STOPPED_NONE);
    let last_event = Mutex::new(Instant::now());
    let watched =
        limits.deadline.is_some() || limits.should_stop.is_some() || limits.stall.is_some();
    let mut terminal = None;
    let mut cut_off = false;
    let status = std::thread::scope(|scope| {
        if watched {
            scope.spawn(|| watchdog(pid, limits, &reaped, &stopped, &last_event));
        }
        let mut exited_at: Option<Instant> = None;
        loop {
            match lines.recv_timeout(WATCHDOG_POLL) {
                Ok(line) => {
                    let event = parse_event_line(&line);
                    if event.is_some() {
                        *last_event
                            .lock()
                            .unwrap_or_else(std::sync::PoisonError::into_inner) = Instant::now();
                    }
                    match event {
                        Some(RunnerEvent::Progress(percent)) => on_progress(percent),
                        Some(event) => terminal = Some(event),
                        None => {}
                    }
                    continue;
                }
                Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
                Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
            }
            match exited_at {
                Some(at) if at.elapsed() >= OUTPUT_GRACE => {
                    cut_off = true;
                    break;
                }
                Some(_) => {}
                None => {
                    // Under the watchdog's lock, which then kills no more:
                    // the process id is free for reuse once reaped.
                    let (lock, wake) = &reaped;
                    let mut done = lock
                        .lock()
                        .unwrap_or_else(std::sync::PoisonError::into_inner);
                    if matches!(child.try_wait(), Ok(Some(_))) {
                        *done = true;
                        wake.notify_all();
                        exited_at = Some(Instant::now());
                    }
                }
            }
        }
        {
            let (lock, wake) = &reaped;
            *lock
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner) = true;
            wake.notify_all();
        }
        child.wait()
    });
    running().retain(|(running_pid, _)| *running_pid != pid);
    // The error output can be held open the same way.
    let stderr_open_since = Instant::now();
    while !cut_off
        && stderr_logger
            .as_ref()
            .is_some_and(|handle| !handle.is_finished())
    {
        if stderr_open_since.elapsed() >= OUTPUT_GRACE {
            cut_off = true;
        } else {
            std::thread::sleep(Duration::from_millis(20));
        }
    }
    if cut_off {
        // What the script left running is stopped, which also closes the
        // output; the readers are not waited for in case something escaped.
        tracing::warn!("[song-finder] the script exited but its output stayed open");
        #[cfg(windows)]
        tree.kill();
        #[cfg(not(windows))]
        kill_tree(pid);
    } else {
        if let Some(handle) = stdout_reader {
            let _ = handle.join();
        }
        if let Some(handle) = stderr_logger {
            let _ = handle.join();
        }
    }
    match stopped.load(Ordering::SeqCst) {
        STOPPED_DEADLINE => {
            let limit = limits.deadline.unwrap_or_default().as_secs();
            return Err(JobError::new(
                "timeout",
                format!("song finder stopped after {limit} s"),
            ));
        }
        STOPPED_ASKED => return Err(JobError::new("cancelled", "the work was cancelled")),
        STOPPED_STALLED => {
            let limit = limits.stall.unwrap_or_default().as_secs();
            return Err(JobError::new(
                "network",
                format!("no progress for {limit} s; the connection was probably lost"),
            ));
        }
        _ => {}
    }
    terminal.ok_or_else(|| {
        let detail = match status {
            Ok(status) => format!("song finder exited without a result ({status})"),
            Err(e) => format!("song finder did not finish: {e}"),
        };
        JobError::new(failure_code, detail)
    })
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
        self.run_limited(args, failure_code, on_progress, &RunLimits::default())
    }

    fn run_limited(
        &self,
        args: &[OsString],
        failure_code: &str,
        on_progress: &mut dyn FnMut(Option<f32>),
        limits: &RunLimits<'_>,
    ) -> Result<RunnerEvent, JobError> {
        let script = ensure_script().map_err(|e| JobError::new("not_ready", e))?;
        let _env = if limits.skip_if_env_busy {
            try_env_read()
                .ok_or_else(|| JobError::new("env_busy", "the song finder is being updated"))?
        } else {
            env_read()
        };
        let mut command = silent_command(song_finder_python());
        command
            .arg(script)
            .args(args)
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8");
        run_command(command, failure_code, on_progress, limits)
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

/// Arguments of a `search` run; `--duration` only with a known length.
fn search_args(query: &str, mode: DownloadMode, song_length: Option<f64>) -> Vec<OsString> {
    let mut args: Vec<OsString> = vec![
        "search".into(),
        option("--query", query),
        option("--mode", mode_arg(mode)),
    ];
    if let Some(length) = song_length.filter(|secs| secs.is_finite() && *secs > 0.0) {
        args.push(option("--duration", format!("{length:.1}")));
    }
    args
}

impl FinderRunner for PythonRunner {
    fn search(
        &self,
        query: &str,
        mode: DownloadMode,
        song_length: Option<f64>,
    ) -> Result<Vec<SongFinderCandidate>, JobError> {
        let args = search_args(query, mode, song_length);
        let limits = RunLimits {
            deadline: Some(SEARCH_DEADLINE),
            ..RunLimits::default()
        };
        let event = self
            .run_limited(&args, "search_failed", &mut |_| {}, &limits)
            .map_err(|error| {
                if error.code == "timeout" {
                    // Shown as "couldn't reach YouTube, check the connection".
                    JobError::new("network", error.message)
                } else {
                    error
                }
            })?;
        match event {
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
        let limits = RunLimits {
            stall: Some(DOWNLOAD_STALL),
            ..RunLimits::default()
        };
        match self.run_limited(&args, "download_failed", on_progress, &limits)? {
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

    fn tj_video(
        &self,
        title: &str,
        artist: &str,
        duration_secs: Option<f64>,
        out: &Path,
        should_stop: &(dyn Fn() -> bool + Sync),
    ) -> Result<DownloadedFile, JobError> {
        let mut args: Vec<OsString> = vec![
            "tj".into(),
            option("--title", title),
            option("--artist", artist),
            option("--out", out),
            option("--ffmpeg", ffmpeg_path()),
        ];
        if let Some(duration) = duration_secs {
            args.push(option("--duration", format!("{duration:.1}")));
        }
        let limits = RunLimits {
            deadline: Some(TJ_VIDEO_DEADLINE),
            should_stop: Some(should_stop),
            skip_if_env_busy: true,
            ..RunLimits::default()
        };
        match self.run_limited(&args, "download_failed", &mut |_| {}, &limits)? {
            RunnerEvent::Done(file) => Ok(file),
            other => Err(unexpected(other, "download_failed")),
        }
    }
}

/// A search (up to two tries in the script, 20 s socket timeout each) that
/// takes longer than this is stopped and reported as a network problem, so
/// the search box never spins forever on a dead connection.
const SEARCH_DEADLINE: Duration = Duration::from_secs(120);

/// A download that reports nothing for this long is stopped as a network
/// failure. The script reports at least every 15 s while bytes arrive, and
/// yt-dlp's own retries ride out about 1.5 to 5 minutes of dead zone (backoff
/// plus socket timeouts) before it gives up and the script tries another
/// round, so this only catches a run that is truly stuck. The partial file
/// stays and the next try resumes it.
const DOWNLOAD_STALL: Duration = Duration::from_secs(7 * 60);

/// Time for the TJ search (up to two queries) and the small video download
/// over slow Wi-Fi; past it analysis goes on without the video.
const TJ_VIDEO_DEADLINE: Duration = Duration::from_secs(180);

#[cfg(all(test, unix))]
mod tests {
    use std::process::Command;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::time::{Duration, Instant};

    use super::{DownloadedFile, RunLimits, RunnerEvent, run_command};

    fn shell(script: &str) -> Command {
        let mut command = Command::new("sh");
        command.args(["-c", script]);
        command
    }

    const DONE: &str = r#"{"event":"done","path":"/tmp/x_tj.mp4","videoId":"abcdefghijk","title":"좋은 날","artist":"아이유","duration":233.0,"score":91}"#;

    #[test]
    fn a_finished_run_returns_its_last_event_and_progress() {
        let mut seen = Vec::new();
        let script = format!(
            "echo '{{\"event\":\"progress\",\"stage\":\"downloading\",\"percent\":42.0}}'; echo '{DONE}'"
        );
        let limits = RunLimits {
            deadline: Some(Duration::from_secs(30)),
            ..RunLimits::default()
        };
        let event = run_command(
            shell(&script),
            "download_failed",
            &mut |p| seen.push(p),
            &limits,
        )
        .expect("done event");
        assert_eq!(seen, [Some(42.0)]);
        assert_eq!(
            event,
            RunnerEvent::Done(DownloadedFile {
                path: "/tmp/x_tj.mp4".into(),
                artist: "아이유".to_string(),
                title: "좋은 날".to_string(),
                video_id: "abcdefghijk".to_string(),
            })
        );
    }

    #[test]
    fn the_deadline_stops_a_hanging_run_and_its_children() {
        let started = Instant::now();
        let limits = RunLimits {
            deadline: Some(Duration::from_millis(300)),
            ..RunLimits::default()
        };
        // The inner sleep is a grandchild holding stdout open: only killing
        // the whole tree ends the read.
        let error = run_command(
            shell("sleep 30 & sleep 30"),
            "download_failed",
            &mut |_| {},
            &limits,
        )
        .expect_err("timed out");
        assert_eq!(error.code, "timeout");
        assert!(started.elapsed() < Duration::from_secs(10));
    }

    #[test]
    fn a_run_without_limits_ends_when_a_leftover_child_holds_its_output() {
        // The script prints its result and exits, but a process it started
        // keeps stdout and stderr open; the read used to wait for it.
        let started = Instant::now();
        let script = format!("echo '{DONE}'; sleep 30 &");
        let event = run_command(
            shell(&script),
            "download_failed",
            &mut |_| {},
            &RunLimits::default(),
        )
        .expect("done event");
        assert!(matches!(event, RunnerEvent::Done(_)));
        assert!(started.elapsed() < Duration::from_secs(10));

        // Only the error output left open.
        let started = Instant::now();
        let script = format!("echo '{DONE}'; sleep 30 >/dev/null &");
        let event = run_command(
            shell(&script),
            "download_failed",
            &mut |_| {},
            &RunLimits::default(),
        )
        .expect("done event");
        assert!(matches!(event, RunnerEvent::Done(_)));
        assert!(started.elapsed() < Duration::from_secs(10));
    }

    #[test]
    fn should_stop_cancels_a_run() {
        let stop = AtomicBool::new(false);
        let should_stop = || stop.load(Ordering::SeqCst);
        let limits = RunLimits {
            should_stop: Some(&should_stop),
            ..RunLimits::default()
        };
        let started = Instant::now();
        let error = std::thread::scope(|scope| {
            scope.spawn(|| {
                std::thread::sleep(Duration::from_millis(200));
                stop.store(true, Ordering::SeqCst);
            });
            run_command(shell("sleep 30"), "download_failed", &mut |_| {}, &limits)
        })
        .expect_err("cancelled");
        assert_eq!(error.code, "cancelled");
        assert!(started.elapsed() < Duration::from_secs(10));
    }

    #[test]
    fn a_job_removed_before_its_process_starts_starts_none() {
        let id = format!("removed-{:08x}", rand::random::<u32>());
        let marker = std::env::temp_dir().join(format!("{id}.started"));
        let script = format!("touch '{}'; echo '{DONE}'", marker.display());
        let error = super::for_job(&id, || {
            // The removal lands while the worker is between marking the job
            // downloading and starting the download.
            super::stop_job(&id);
            run_command(
                shell(&script),
                "download_failed",
                &mut |_| {},
                &RunLimits::default(),
            )
        })
        .expect_err("cancelled");
        assert_eq!(error.code, "cancelled");
        assert!(!marker.exists(), "the download started anyway");

        // The mark ends with the job's run.
        let event = super::for_job(&id, || {
            run_command(
                shell(&script),
                "download_failed",
                &mut |_| {},
                &RunLimits::default(),
            )
        })
        .expect("a later run of the id starts");
        assert!(matches!(event, RunnerEvent::Done(_)));
        let _ = std::fs::remove_file(&marker);
    }

    #[test]
    fn a_run_that_goes_quiet_is_stopped_as_a_network_failure() {
        let mut seen = Vec::new();
        let limits = RunLimits {
            stall: Some(Duration::from_millis(400)),
            ..RunLimits::default()
        };
        let started = Instant::now();
        let script = r#"echo '{"event":"progress","stage":"downloading","percent":10.0}'; sleep 30 & sleep 30"#;
        let error = run_command(
            shell(script),
            "download_failed",
            &mut |p| seen.push(p),
            &limits,
        )
        .expect_err("stalled");
        assert_eq!(error.code, "network");
        assert_eq!(seen, [Some(10.0)]);
        assert!(started.elapsed() < Duration::from_secs(10));
    }

    #[test]
    fn steady_progress_keeps_a_slow_run_going() {
        let mut seen = 0;
        let limits = RunLimits {
            stall: Some(Duration::from_millis(600)),
            ..RunLimits::default()
        };
        // Takes about 1.5 s in all, much longer than the stall window, but
        // reports every 0.15 s.
        let script = format!(
            "for i in 1 2 3 4 5 6 7 8 9 10; do echo '{{\"event\":\"progress\",\"stage\":\"downloading\",\"percent\":null}}'; sleep 0.15; done; echo '{DONE}'"
        );
        let event = run_command(
            shell(&script),
            "download_failed",
            &mut |_| seen += 1,
            &limits,
        )
        .expect("finished");
        assert!(matches!(event, RunnerEvent::Done(_)));
        assert_eq!(seen, 10);
    }

    #[test]
    fn an_error_event_is_returned_as_the_last_event() {
        let script = r#"echo '{"event":"error","code":"tj_not_found","message":"none"}'; exit 1"#;
        let event = run_command(
            shell(script),
            "download_failed",
            &mut |_| {},
            &RunLimits::default(),
        )
        .expect("error event");
        assert!(matches!(event, RunnerEvent::Error(error) if error.code == "tj_not_found"));
    }
}

#[cfg(test)]
mod search_tests {
    use std::cell::Cell;
    use std::ffi::OsString;
    use std::path::Path;
    use std::sync::Mutex;

    use super::{DownloadedFile, FinderRunner, search_args, search_for_mode};
    use crate::song_finder::types::{DownloadMode, JobError, SongFinderCandidate};

    fn candidate(id: &str, title: &str, notes: &[&str]) -> SongFinderCandidate {
        SongFinderCandidate {
            id: id.to_string(),
            url: String::new(),
            title: title.to_string(),
            channel: String::new(),
            duration: Some(233.0),
            views: None,
            score: 0.0,
            notes: notes.iter().map(ToString::to_string).collect(),
            artist: String::new(),
            song_title: String::new(),
            already_have: false,
        }
    }

    /// Records each search's mode and length; video searches find `videos`.
    struct RecordingRunner {
        videos: Vec<SongFinderCandidate>,
        searches: Mutex<Vec<(DownloadMode, Option<f64>)>>,
    }

    impl FinderRunner for RecordingRunner {
        fn search(
            &self,
            query: &str,
            mode: DownloadMode,
            song_length: Option<f64>,
        ) -> Result<Vec<SongFinderCandidate>, JobError> {
            self.searches
                .lock()
                .expect("searches lock")
                .push((mode, song_length));
            Ok(match mode {
                DownloadMode::Video => self.videos.clone(),
                _ => vec![candidate("audio", query, &["official_audio"])],
            })
        }

        fn download(
            &self,
            _url: &str,
            _mode: DownloadMode,
            _folder: &Path,
            _on_progress: &mut dyn FnMut(Option<f32>),
        ) -> Result<DownloadedFile, JobError> {
            Err(JobError::new("download_failed", "not in this test"))
        }

        fn recognize(&self, _pcm16k_le: &[u8]) -> Result<String, JobError> {
            Err(JobError::new("voice_failed", "not in this test"))
        }
    }

    fn strings(args: &[OsString]) -> Vec<String> {
        args.iter()
            .map(|arg| arg.to_string_lossy().into_owned())
            .collect()
    }

    #[test]
    fn duration_is_passed_only_when_known() {
        assert_eq!(
            strings(&search_args(
                "아이유 좋은 날",
                DownloadMode::Audio,
                Some(233.04)
            )),
            [
                "search",
                "--query=아이유 좋은 날",
                "--mode=audio",
                "--duration=233.0"
            ]
        );
        assert_eq!(
            strings(&search_args("아이유 좋은 날", DownloadMode::Audio, None)),
            ["search", "--query=아이유 좋은 날", "--mode=audio"]
        );
        for odd in [0.0, -3.0, f64::NAN, f64::INFINITY] {
            assert!(
                !strings(&search_args("q", DownloadMode::Audio, Some(odd)))
                    .iter()
                    .any(|arg| arg.starts_with("--duration")),
                "{odd}"
            );
        }
    }

    #[test]
    fn audio_search_asks_for_the_length() {
        let runner = RecordingRunner {
            videos: Vec::new(),
            searches: Mutex::new(Vec::new()),
        };
        let (found, mode) = search_for_mode(
            &runner,
            "아이유 좋은 날",
            DownloadMode::Audio,
            &|| Some(233.0),
        )
        .expect("search");
        assert_eq!(mode, DownloadMode::Audio);
        assert_eq!(found[0].id, "audio");
        assert_eq!(
            *runner.searches.lock().expect("searches lock"),
            [(DownloadMode::Audio, Some(233.0))]
        );
    }

    #[test]
    fn video_and_karaoke_searches_do_not_wait_for_the_length() {
        let asked = Cell::new(0);
        let length = || {
            asked.set(asked.get() + 1);
            Some(233.0)
        };
        let runner = RecordingRunner {
            videos: vec![candidate("mv", "아이유 좋은 날 MV", &["music_video"])],
            searches: Mutex::new(Vec::new()),
        };
        search_for_mode(&runner, "아이유 좋은 날", DownloadMode::Video, &length).expect("video");
        search_for_mode(&runner, "아이유 좋은 날", DownloadMode::Karaoke, &length)
            .expect("karaoke");
        assert_eq!(asked.get(), 0);
        assert_eq!(
            *runner.searches.lock().expect("searches lock"),
            [(DownloadMode::Video, None), (DownloadMode::Karaoke, None)]
        );
    }

    #[test]
    fn video_search_without_a_music_video_falls_back_to_audio_with_the_length() {
        let runner = RecordingRunner {
            videos: vec![candidate("live", "아이유 좋은 날 live", &["live"])],
            searches: Mutex::new(Vec::new()),
        };
        let (_, mode) = search_for_mode(
            &runner,
            "아이유 좋은 날",
            DownloadMode::Video,
            &|| Some(233.0),
        )
        .expect("search");
        assert_eq!(mode, DownloadMode::Audio);
        assert_eq!(
            *runner.searches.lock().expect("searches lock"),
            [
                (DownloadMode::Video, None),
                (DownloadMode::Audio, Some(233.0))
            ]
        );
    }
}
