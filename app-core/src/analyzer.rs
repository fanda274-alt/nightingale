use std::collections::{HashMap, HashSet, VecDeque};
use std::io::{BufRead, BufReader, BufWriter, Write};
use std::net::{Shutdown, SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Stdio};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{RecvTimeoutError, sync_channel};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard, Once, PoisonError, TryLockError};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tracing::{info, warn};
use ts_rs::TS;

use crate::cache::{CacheDir, models_dir};
use crate::config::AppConfig;
use crate::error::NightingaleError;
use crate::hardware::whisper_load;
use crate::library_db;
use crate::library_model::{LibraryMenuFilters, SongTarget};
use crate::lyrics::{
    LyricsLookup, fetch_lrclib_lyrics, lyrics_file_fits_language, lyrics_file_language,
    lyrics_file_may_read_as_korean_or_japanese, lyrics_file_readable, write_lyrics_file,
};
use crate::process_tree::ChildTree;
use crate::song::{
    Song, SongOrigin, TranscriptSource, compute_file_hash, read_transcript_meta,
    read_transcript_meta_at, try_read_transcript_meta,
};
use crate::source::{remote_media_path, source_for_song};

// ─── Analysis queue (persisted to disk) ──────────────────────────────

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, TS)]
#[ts(export)]
pub enum QueuedStatus {
    Queued,
    Analyzing(usize),
    Failed(String),
}

#[derive(Debug, Clone, Serialize, Deserialize, Default, TS)]
#[ts(export)]
pub struct AnalysisQueue {
    pub entries: HashMap<String, QueuedStatus>,
}

impl AnalysisQueue {
    pub fn load() -> Self {
        let entries = library_db::analysis_queue_load_rows()
            .map(|rows| {
                rows.into_iter()
                    .map(|(h, st, pct, msg)| {
                        let status = match st.as_str() {
                            "queued" => QueuedStatus::Queued,
                            "analyzing" => QueuedStatus::Analyzing(pct.unwrap_or(0) as usize),
                            "failed" => QueuedStatus::Failed(msg.unwrap_or_default()),
                            _ => QueuedStatus::Queued,
                        };
                        (h, status)
                    })
                    .collect()
            })
            .unwrap_or_default();
        Self { entries }
    }

    pub fn save(&self) {
        let rows: Vec<_> = self
            .entries
            .iter()
            .map(|(k, v)| match v {
                QueuedStatus::Queued => (k.clone(), "queued".to_string(), None, None),
                QueuedStatus::Analyzing(p) => {
                    (k.clone(), "analyzing".to_string(), Some(*p as i64), None)
                }
                QueuedStatus::Failed(s) => (k.clone(), "failed".to_string(), None, Some(s.clone())),
            })
            .collect();
        let _ = library_db::analysis_queue_save_rows(&rows);
    }

    /// Returns the songs the persisted queue the last run left was still
    /// going to analyze (queued, or cut off mid-analysis by a power cut or an
    /// update), for [`resume_interrupted_analysis`]. Their rows stay, marked
    /// queued, until they are queued again; only the others are removed. The
    /// queue used to be emptied here, so a power cut before the songs were
    /// queued again (the car PC starts with the engine) lost every one.
    ///
    /// Songs that crashed the analyzer stay marked as failed. Without the mark
    /// "analyze automatically" crashed it with them again at every start.
    pub(crate) fn take_interrupted() -> Vec<String> {
        let pending = Self::load().interrupted(|hash| {
            library_db::load_song_by_hash(hash)
                .ok()
                .flatten()
                .map(|song| song.is_analyzed)
        });
        pending.save();
        let mut hashes: Vec<String> = pending
            .entries
            .into_iter()
            .filter(|(_, status)| *status == QueuedStatus::Queued)
            .map(|(hash, _)| hash)
            .collect();
        hashes.sort();
        hashes
    }

    /// Queued and analyzing entries whose song is still in the library and not
    /// analyzed (`is_analyzed` gives `None` for a song that is gone), all
    /// queued. Failed entries are dropped, as a restart always did, except
    /// those of a crash.
    fn interrupted(&self, is_analyzed: impl Fn(&str) -> Option<bool>) -> Self {
        let entries = self
            .entries
            .iter()
            .filter_map(|(hash, status)| match status {
                QueuedStatus::Failed(reason) if !reason.starts_with(CRASHED) => None,
                QueuedStatus::Failed(_) => Some((hash.clone(), status.clone())),
                QueuedStatus::Queued | QueuedStatus::Analyzing(_) => {
                    Some((hash.clone(), QueuedStatus::Queued))
                }
            })
            .filter(|(hash, _)| is_analyzed(hash) == Some(false))
            .collect();
        Self { entries }
    }
}

/// Queues again the songs [`AnalysisQueue::take_interrupted`] returned. The
/// startup used to empty the queue, so a song the song finder had just
/// downloaded (queued whatever the auto-analyze setting says) stayed
/// "downloaded" and unanalyzed for good once the car PC lost power.
///
/// A song with a transcript but no analysis was queued by "provide LRC" to
/// separate stems only (every other path deletes the transcript before it
/// queues the song), which an in-memory mark said; a full analysis would
/// overwrite the provided timing, so the mark is set again.
pub(crate) fn resume_interrupted_analysis(hashes: Vec<String>) -> usize {
    let cache = CacheDir::new();
    // Without a finished setup every song would only fail to start; a row
    // left queued would make "analyze all" skip its song.
    if !crate::vendor::is_ready() {
        for hash in &hashes {
            remove_from_queue(hash);
            settle_set_aside_transcript(&cache, hash);
        }
        return 0;
    }
    if hashes.is_empty() {
        return 0;
    }
    for hash in &hashes {
        if cache.transcript_path(hash).is_file() {
            mark_stems_only(hash);
        }
    }
    let queued = enqueue_hashes(hashes, false);
    if queued > 0 {
        info!("[analyzer] Resumed {queued} song(s) left in the analysis queue");
    }
    queued
}
use crate::vendor::{analyzer_dir, ffmpeg_path, python_path, silent_command};

// ─── Server process ──────────────────────────────────────────────────

const HANDSHAKE_TIMEOUT: Duration = Duration::from_secs(60);

/// Longest wait for a starting analyzer to report ready. Importing torch and
/// the models on an i3 car PC, with Defender scanning each DLL on first load,
/// took 60-120 s; a Python stuck in an import used to hold the server lock
/// (and the whole analysis queue) forever.
const STARTUP_TIMEOUT: Duration = Duration::from_secs(300);
/// How often a start in progress looks for a cancel, shutdown or setup.
const STARTUP_POLL: Duration = Duration::from_millis(250);

/// server.py sends a heartbeat this often during a long step.
const HEARTBEAT: Duration = Duration::from_secs(120);
/// Most heartbeats in a row without progress. The analyzer's heartbeat
/// thread keeps beating while its main thread is stuck in native code, so the
/// socket timeout below never fires for such a hang. One step on a CPU-only
/// PC (separation or transcription of a long song) has taken 15-25 minutes;
/// two hours leaves a wide margin for long songs and a swapping 8 GB PC.
/// Counted, not measured: a clock goes on while the PC sleeps, and a song
/// was given up as hung when the PC woke up.
const NO_PROGRESS_LIMIT: u32 = 60;

/// How long the analyzer server may sit unused before it is stopped, so an idle
/// Python process (and its CUDA context) does not stay resident all session.
const SERVER_IDLE_TIMEOUT: Duration = Duration::from_secs(300);
const SERVER_IDLE_POLL: Duration = Duration::from_secs(30);

/// Longest silence from the analyzer before the current request is treated as
/// stalled.
const SERVER_EVENT_TIMEOUT: Duration = Duration::from_secs(3600);

/// How long a server whose connection broke may take to end.
const EXIT_WAIT: Duration = Duration::from_secs(5);

struct ServerProcess {
    child: Child,
    /// The analyzer's ffmpeg children die with it (see `process_tree`).
    tree: ChildTree,
    reader: BufReader<TcpStream>,
    writer: BufWriter<TcpStream>,
    stderr_reader: Option<std::thread::JoinHandle<()>>,
    stderr_tail: Arc<Mutex<VecDeque<String>>>,
}

impl ServerProcess {
    /// The exit code of a server that crashed, or `None` when it still runs.
    fn exit_code(&mut self) -> Option<String> {
        let waited = Instant::now();
        while waited.elapsed() < EXIT_WAIT {
            if let Some(status) = self.child.try_wait().ok()? {
                return Some(
                    status
                        .code()
                        .map_or_else(|| status.to_string(), exit_code_label),
                );
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        None
    }
}

impl Drop for ServerProcess {
    fn drop(&mut self) {
        let pid = self.child.id();
        info!("[analyzer] Killing server process (pid={pid})");
        lock_unpoisoned(&SERVER_INTERRUPT).take();
        if let Ok(stream) = self.writer.get_ref().try_clone() {
            let _ = stream.shutdown(Shutdown::Both);
        }
        kill_child(&mut self.child, &self.tree);
    }
}

fn kill_child(child: &mut Child, tree: &ChildTree) {
    tree.kill();
    let _ = child.kill();
    let _ = child.wait();
}

/// Windows names a crash by a code such as 0xC00000FD (stack overflow), which
/// arrives here as a negative number.
fn exit_code_label(code: i32) -> String {
    if code < 0 {
        format!("0x{code:08X}")
    } else {
        code.to_string()
    }
}

/// How the reason of a song that crashed the analyzer begins.
const CRASHED: &str = "The analyzer crashed twice on this song";

fn crash_message(exit_code: Option<&str>) -> String {
    let (english, korean) = exit_code.map_or_else(Default::default, |code| {
        (
            format!(" (exit code {code})"),
            format!(" (종료 코드 {code})"),
        )
    });
    format!(
        "{CRASHED}, even with the lightest settings{english}. / \
         이 곡을 분석하다가 분석기가 두 번 멈췄습니다. 가장 가벼운 설정으로도 같았습니다{korean}."
    )
}

/// Set when the app is closing; a server still starting gives up.
static SHUTTING_DOWN: AtomicBool = AtomicBool::new(false);
/// Number of setup runs in progress; while any runs, no server starts (it
/// would lock files in the venv that setup is replacing).
static SETUP_RUNS: AtomicUsize = AtomicUsize::new(0);

fn setup_running() -> bool {
    SETUP_RUNS.load(Ordering::SeqCst) > 0
}

/// A server start or request should stop because the app is closing or setup
/// is about to replace the venv.
fn analyzer_stopping() -> bool {
    SHUTTING_DOWN.load(Ordering::SeqCst) || setup_running()
}

/// Sleeps in `poll` steps while `busy` holds, unless `stop` says to give up.
/// The queue worker waits out a setup run this way, without holding the
/// server lock that `pause_for_setup` takes; otherwise every queued song
/// failed one after another with "setup is running" while setup ran.
fn wait_while(busy: impl Fn() -> bool, stop: impl Fn() -> bool, poll: Duration) {
    while busy() && !stop() {
        std::thread::sleep(poll);
    }
}

/// Keeps the analyzer server stopped while setup changes the venv; dropping
/// it lets analysis start again.
pub(crate) struct SetupPause(());

impl Drop for SetupPause {
    fn drop(&mut self) {
        SETUP_RUNS.fetch_sub(1, Ordering::SeqCst);
    }
}

/// Stops the analyzer server before setup touches the venv: on Windows a
/// running `python.exe` keeps its DLLs and `.pyd` files locked, so reinstalling
/// packages failed. A request in flight is cut off (the worker runs that song
/// again once setup is done) and no new server starts until the pause is
/// dropped.
/// The song finder has a venv of its own and is left alone.
pub(crate) fn pause_for_setup() -> SetupPause {
    SETUP_RUNS.fetch_add(1, Ordering::SeqCst);
    let pause = SetupPause(());
    cut_off_request();
    // A starting server sees `setup_running` within `STARTUP_POLL`, and a
    // request cut off above returns, so this wait is short.
    if let Some(pid) = lock_unpoisoned(&ANALYZER_SERVER)
        .take()
        .map(|server| server.child.id())
    {
        info!("[analyzer] Stopped server for setup (pid={pid})");
    }
    pause
}

static ANALYZER_SERVER: LazyLock<Mutex<Option<ServerProcess>>> = LazyLock::new(|| Mutex::new(None));
static SERVER_INTERRUPT: LazyLock<Mutex<Option<Interrupt>>> = LazyLock::new(|| Mutex::new(None));

/// What ends the running request from another thread.
struct Interrupt {
    stream: TcpStream,
    tree: ChildTree,
}

/// Ends the running request, and the analyzer with it. On Windows shutting a
/// socket down does not wake a thread that already waits in a read on it: the
/// request went on until the next heartbeat, up to two minutes later. The end
/// of the process does wake it. (On Unix `ChildTree` does nothing, and the
/// shutdown is enough.)
fn cut_off_request() {
    if let Some(interrupt) = lock_unpoisoned(&SERVER_INTERRUPT).as_ref() {
        let _ = interrupt.stream.shutdown(Shutdown::Both);
        interrupt.tree.kill();
    }
}

fn lock_unpoisoned<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// `None` only while another thread holds the lock. A poisoned lock (a panic
/// while it was held) still counts as free: plain `try_lock().ok()` read it as
/// busy forever, so the idle analyzer was never stopped and kept its RAM.
fn try_lock_unpoisoned<T>(mutex: &Mutex<T>) -> Option<MutexGuard<'_, T>> {
    match mutex.try_lock() {
        Ok(guard) => Some(guard),
        Err(TryLockError::Poisoned(poisoned)) => Some(poisoned.into_inner()),
        Err(TryLockError::WouldBlock) => None,
    }
}

#[derive(Debug, Deserialize)]
struct ReadyHandshake {
    port: u16,
    token: String,
    #[serde(default)]
    device: Option<String>,
}

/// Reads one line, replacing bytes that are not UTF-8. Native libraries in the
/// analyzer write to stdout/stderr in the console code page (CP949 on Korean
/// Windows); `read_line` fails on those bytes. `None` at end of stream.
fn read_line_lossy<R: BufRead>(
    reader: &mut R,
    buf: &mut Vec<u8>,
) -> std::io::Result<Option<String>> {
    buf.clear();
    if reader.read_until(b'\n', buf)? == 0 {
        return Ok(None);
    }
    Ok(Some(String::from_utf8_lossy(buf).into_owned()))
}

/// Logs every line until the stream ends. It must keep reading after a bad
/// line: once nobody drains the pipe, the analyzer blocks on its next log
/// write and the song never finishes.
fn drain_lines<R: BufRead>(mut reader: R, mut sink: impl FnMut(&str)) {
    let mut buf = Vec::new();
    loop {
        match read_line_lossy(&mut reader, &mut buf) {
            Ok(None) => return,
            Ok(Some(line)) => {
                let trimmed = line.trim_end();
                if !trimmed.is_empty() {
                    sink(trimmed);
                }
            }
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => {}
            Err(_) => return,
        }
    }
}

/// How many of the analyzer's last stderr lines a failed start reports.
const STDERR_TAIL_LINES: usize = 20;
/// Longest kept piece of one stderr line (a progress bar redrawn with `\r`
/// for a whole step is one line).
const STDERR_TAIL_LINE_CHARS: usize = 500;
/// How long a failed start waits for the last stderr lines still in the pipe.
const STDERR_TAIL_WAIT: Duration = Duration::from_secs(2);

/// Logs the analyzer's stderr and keeps its last lines in `tail`, so a start
/// that fails can say why: a Python that dies on import (a DLL that does not
/// load, a package left half-installed) writes its traceback there and
/// nowhere else, and the song only showed "exited before handshake".
fn drain_stderr<R: BufRead + Send + 'static>(
    reader: R,
    tail: Arc<Mutex<VecDeque<String>>>,
) -> std::thread::JoinHandle<()> {
    std::thread::spawn(move || {
        drain_lines(reader, |line| {
            info!("[analyzer stderr] {line}");
            let last_redraw = line.rsplit('\r').next().unwrap_or(line);
            let kept: String = last_redraw.chars().take(STDERR_TAIL_LINE_CHARS).collect();
            let mut tail = lock_unpoisoned(&tail);
            if tail.len() >= STDERR_TAIL_LINES {
                tail.pop_front();
            }
            tail.push_back(kept);
        });
    })
}

/// `error` with the analyzer's last stderr lines after it, the way the
/// analyzer itself reports a failure (a readable line, a blank line, then the
/// traceback). Waits a moment for `stderr` to end: the process has exited or
/// was just killed, but its last lines may still be in the pipe.
fn with_stderr_tail(
    error: NightingaleError,
    stderr: Option<&std::thread::JoinHandle<()>>,
    tail: &Mutex<VecDeque<String>>,
) -> NightingaleError {
    let waited = Instant::now();
    while stderr.is_some_and(|handle| !handle.is_finished()) && waited.elapsed() < STDERR_TAIL_WAIT
    {
        std::thread::sleep(Duration::from_millis(20));
    }
    let lines = lock_unpoisoned(tail);
    if lines.is_empty() {
        return error;
    }
    let lines: Vec<&str> = lines.iter().map(String::as_str).collect();
    NightingaleError::Other(format!("{error}\n\n{}", lines.join("\n")))
}

fn read_ready_handshake<R: BufRead>(reader: &mut R) -> Result<ReadyHandshake, NightingaleError> {
    let mut buf = Vec::new();
    loop {
        let Some(line) = read_line_lossy(reader, &mut buf)? else {
            return Err(NightingaleError::Other(
                "Analyzer server exited before handshake".into(),
            ));
        };
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        match serde_json::from_str::<serde_json::Value>(trimmed) {
            Ok(value) if value.get("event").and_then(|v| v.as_str()) == Some("ready") => {
                return serde_json::from_value::<ReadyHandshake>(value).map_err(|e| {
                    NightingaleError::Other(format!("Malformed ready handshake: {e}"))
                });
            }
            _ => {
                info!("[analyzer stdout] {trimmed}");
            }
        }
    }
}

/// Reads the ready handshake on a thread of its own, which then goes on
/// logging the analyzer's stdout, and waits for it at most `timeout`. Gives up
/// early once `should_stop` says so; the caller then kills the process, which
/// ends the reading thread.
fn wait_for_ready_handshake<R: BufRead + Send + 'static>(
    mut reader: R,
    timeout: Duration,
    should_stop: &dyn Fn() -> bool,
) -> Result<ReadyHandshake, NightingaleError> {
    let (sender, receiver) = sync_channel(1);
    std::thread::spawn(move || {
        let handshake = read_ready_handshake(&mut reader);
        let _ = sender.send(handshake);
        drain_lines(reader, |line| info!("[analyzer stdout] {line}"));
    });
    let started = Instant::now();
    loop {
        match receiver.recv_timeout(STARTUP_POLL) {
            Ok(handshake) => return handshake,
            Err(RecvTimeoutError::Disconnected) => {
                return Err(NightingaleError::Other(
                    "Analyzer server output stopped before handshake".into(),
                ));
            }
            Err(RecvTimeoutError::Timeout) => {}
        }
        if should_stop() {
            return Err(NightingaleError::Other(
                "Analyzer server start was cancelled".into(),
            ));
        }
        if started.elapsed() >= timeout {
            return Err(NightingaleError::Other(format!(
                "Analyzer server did not start within {} s",
                timeout.as_secs()
            )));
        }
    }
}

fn connect_and_authenticate(
    port: u16,
    token: &str,
) -> Result<(BufReader<TcpStream>, BufWriter<TcpStream>), NightingaleError> {
    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    let stream = TcpStream::connect_timeout(&addr, HANDSHAKE_TIMEOUT).map_err(|e| {
        NightingaleError::Other(format!("Failed to connect to analyzer server: {e}"))
    })?;
    stream.set_nodelay(true).ok();
    stream.set_read_timeout(Some(HANDSHAKE_TIMEOUT))?;
    stream.set_write_timeout(Some(HANDSHAKE_TIMEOUT))?;

    let writer_stream = stream
        .try_clone()
        .map_err(|e| NightingaleError::Other(format!("Failed to clone analyzer socket: {e}")))?;
    let mut reader = BufReader::new(stream);
    let mut writer = BufWriter::new(writer_stream);

    let hello = serde_json::json!({"type": "hello", "token": token});
    serde_json::to_writer(&mut writer, &hello)?;
    writer.write_all(b"\n")?;
    writer.flush()?;

    let mut line = String::new();
    let bytes = reader.read_line(&mut line)?;
    if bytes == 0 {
        return Err(NightingaleError::Other(
            "Analyzer server closed connection during handshake".into(),
        ));
    }
    let value: serde_json::Value = serde_json::from_str(line.trim())?;
    if value.get("type").and_then(|v| v.as_str()) != Some("hello_ack") {
        return Err(NightingaleError::Other(format!(
            "Analyzer auth failed: {}",
            line.trim()
        )));
    }

    reader
        .get_ref()
        .set_read_timeout(Some(SERVER_EVENT_TIMEOUT))?;
    reader
        .get_ref()
        .set_write_timeout(Some(SERVER_EVENT_TIMEOUT))?;

    Ok((reader, writer))
}

fn spawn_server(should_stop: &dyn Fn() -> bool) -> Result<ServerProcess, NightingaleError> {
    let python = python_path();
    let script = analyzer_dir().join("server.py");
    let models = models_dir();
    let ffmpeg = ffmpeg_path();
    let ffmpeg_dir = ffmpeg.parent().unwrap_or(Path::new("."));
    let path_env = if let Some(existing) = std::env::var_os("PATH") {
        let mut paths = std::env::split_paths(&existing).collect::<Vec<_>>();
        paths.insert(0, ffmpeg_dir.to_path_buf());
        std::env::join_paths(paths).unwrap_or(existing)
    } else {
        ffmpeg_dir.as_os_str().to_os_string()
    };

    let mut cmd = silent_command(&python);
    cmd.env("PATH", &path_env)
        .env("TORCH_HOME", models.join("torch"))
        .env("HF_HOME", models.join("huggingface"))
        .env("FFMPEG_PATH", &ffmpeg)
        .env("PYTHONIOENCODING", "utf-8")
        .env("PYTHONWARNINGS", "ignore")
        // A crash in native code says nothing by itself. With this, Python
        // writes to stderr, and so to the log, where it happened.
        .env("PYTHONFAULTHANDLER", "1")
        .env("PYTORCH_ENABLE_MPS_FALLBACK", "1")
        .env("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
        .env("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        // The first song downloads the models. huggingface_hub gives up on a
        // read that stalls for 10 s (its default), which slow car Wi-Fi does
        // routinely; a longer wait keeps the transfer alive through a stall.
        .env("HF_HUB_DOWNLOAD_TIMEOUT", "60")
        .env("NLTK_DATA", models.join("nltk_data"))
        .env("NEMO_CACHE_DIR", models.join("nemo"))
        .env("ONNX_ASR_CACHE_DIR", models.join("onnx_asr"))
        // pyannote (voice detection) otherwise reports each use to its makers.
        .env("PYANNOTE_METRICS_ENABLED", "0")
        .arg(&script)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    // Background work: playback, the UI and the mic come first.
    crate::process_tree::run_in_background(&mut cmd);

    let mut child = cmd
        .spawn()
        .map_err(|e| NightingaleError::Other(format!("Failed to start analyzer server: {e}")))?;
    let tree = ChildTree::attach(&child);
    let pid = child.id();
    info!("[analyzer] Server process spawned (pid={pid})");

    // Drained from the start: native libraries can fill the stderr pipe while
    // the analyzer imports them, and a full pipe blocks it before it is ready.
    let stderr_tail = Arc::new(Mutex::new(VecDeque::new()));
    let stderr_reader = child
        .stderr
        .take()
        .map(|stderr| drain_stderr(BufReader::new(stderr), Arc::clone(&stderr_tail)));
    let stdout = match child.stdout.take() {
        Some(s) => s,
        None => {
            kill_child(&mut child, &tree);
            return Err(NightingaleError::Other(
                "Failed to capture server stdout".into(),
            ));
        }
    };

    let handshake =
        match wait_for_ready_handshake(BufReader::new(stdout), STARTUP_TIMEOUT, should_stop) {
            Ok(h) => h,
            Err(e) => {
                warn!("[analyzer] Server start failed (pid={pid}): {e}");
                kill_child(&mut child, &tree);
                return Err(with_stderr_tail(e, stderr_reader.as_ref(), &stderr_tail));
            }
        };
    if let Some(device) = handshake.device.as_deref() {
        info!(
            "[analyzer] Handshake ok: device={device} port={}",
            handshake.port
        );
    } else {
        info!("[analyzer] Handshake ok: port={}", handshake.port);
    }

    let (reader, writer) = match connect_and_authenticate(handshake.port, &handshake.token) {
        Ok(pair) => pair,
        Err(e) => {
            kill_child(&mut child, &tree);
            return Err(with_stderr_tail(e, stderr_reader.as_ref(), &stderr_tail));
        }
    };

    let interrupt = match writer.get_ref().try_clone() {
        Ok(stream) => stream,
        Err(error) => {
            kill_child(&mut child, &tree);
            return Err(error.into());
        }
    };
    *lock_unpoisoned(&SERVER_INTERRUPT) = Some(Interrupt {
        stream: interrupt,
        tree: tree.clone(),
    });

    Ok(ServerProcess {
        child,
        tree,
        reader,
        writer,
        stderr_reader,
        stderr_tail,
    })
}

/// Starts the server unless one runs. `should_stop` lets a cancel interrupt a
/// slow start; closing the app or running setup always does.
fn ensure_server(
    guard: &mut MutexGuard<'_, Option<ServerProcess>>,
    should_stop: &dyn Fn() -> bool,
) -> Result<(), NightingaleError> {
    spawn_idle_watchdog();
    if guard.is_some() {
        return Ok(());
    }
    if setup_running() {
        return Err(NightingaleError::Other(
            "Analyzer setup is running; analyze the song again once it finishes".into(),
        ));
    }
    let stop = || analyzer_stopping() || should_stop();
    let server = spawn_server(&stop)?;
    **guard = Some(server);
    Ok(())
}

fn spawn_idle_watchdog() {
    static STARTED: Once = Once::new();
    STARTED.call_once(|| {
        std::thread::spawn(|| {
            let mut idle_since: Option<Instant> = None;

            loop {
                std::thread::sleep(SERVER_IDLE_POLL);

                let busy = {
                    let state = lock_unpoisoned(&ANALYZER);
                    state.worker_running || state.active_hash.is_some()
                };
                if busy {
                    idle_since = None;
                    continue;
                }

                let idle = idle_since.get_or_insert_with(Instant::now);
                if idle.elapsed() < SERVER_IDLE_TIMEOUT {
                    continue;
                }
                idle_since = None;

                if let Some(pid) = stop_idle_server() {
                    info!("[analyzer] Stopped idle server (pid={pid})");
                }
            }
        });
    });
}

fn stop_idle_server() -> Option<u32> {
    // Both analysis paths hold this lock while talking to the server, so a
    // failed `try_lock` means real work is in flight.
    let mut guard = try_lock_unpoisoned(&ANALYZER_SERVER)?;
    let pid = {
        let state = lock_unpoisoned(&ANALYZER);
        if state.worker_running || state.active_hash.is_some() {
            return None;
        }
        guard.as_ref()?.child.id()
    };

    guard.take();
    Some(pid)
}

// ─── Queue state ─────────────────────────────────────────────────────

/// A request for the song being analyzed, run with the hash the song ends
/// up under once its analysis is over.
type WaitingRequest = Box<dyn FnOnce(&str) + Send>;

struct AnalyzerState {
    queue: VecDeque<String>,
    active_hash: Option<String>,
    /// The content hash a remote active song was rekeyed to after download.
    active_rekeyed: Option<String>,
    /// Requests (reanalyze, realign, new lyrics) that came for the active
    /// song. Done at once, their changes were overwritten by the running
    /// job's old result, and queueing the song again was skipped while it ran.
    waiting: Vec<WaitingRequest>,
    cancelled: HashSet<String>,
    /// The active song's request is with the analyzer, so a cancel cuts the
    /// connection. Cut before that (during the lyrics or TJ lookup), it broke
    /// the analyzer kept from the song before: the next song took that for a
    /// crash and was analyzed again with the lightest settings.
    request_sent: bool,
    worker_running: bool,
}

impl AnalyzerState {
    fn new() -> Self {
        Self {
            queue: VecDeque::new(),
            active_hash: None,
            active_rekeyed: None,
            waiting: Vec::new(),
            cancelled: HashSet::new(),
            request_sent: false,
            worker_running: false,
        }
    }

    /// Whether `hash` names the song being analyzed, under either hash.
    fn is_active(&self, hash: &str) -> bool {
        self.active_hash.as_deref() == Some(hash) || self.active_rekeyed.as_deref() == Some(hash)
    }

    /// Whether a request to analyze `hash` queues it: not while it is queued,
    /// nor while it is analyzed, unless that analysis was cancelled and so
    /// ends without a result.
    fn takes_request(&self, hash: &str) -> bool {
        (!self.is_active(hash) || self.cancelled.contains(hash))
            && !self.queue.iter().any(|queued| queued == hash)
    }

    /// Marks the active song's request as sent unless the song was cancelled.
    fn start_request(&mut self, initial_hash: &str, file_hash: &str) -> bool {
        if self.cancelled.contains(initial_hash) || self.cancelled.contains(file_hash) {
            return false;
        }
        self.request_sent = true;
        true
    }

    /// Whether cancelling `hash` must cut its request off at the analyzer.
    fn request_in_flight(&self, hash: &str) -> bool {
        self.request_sent && self.is_active(hash)
    }

    /// Keeps `request` for after the running job when `hash` is its song;
    /// otherwise hands it back to be done now.
    fn hold_for_active(&mut self, hash: &str, request: WaitingRequest) -> Option<WaitingRequest> {
        if self.is_active(hash) {
            self.waiting.push(request);
            None
        } else {
            Some(request)
        }
    }

    /// Ends the running job: the hash its song ended up under and the
    /// requests that waited for it, in the order they came.
    fn finish_active(&mut self) -> Option<(String, Vec<WaitingRequest>)> {
        let initial = self.active_hash.take()?;
        // A cancel that came once the song was done (its video still being
        // converted) must not drop the song's next analysis.
        self.clear_cancel_marks(&initial);
        let hash = self.active_rekeyed.take().unwrap_or(initial);
        Some((hash, std::mem::take(&mut self.waiting)))
    }

    /// The running job's hashes (`initial_hash` and, once rekeyed, the
    /// content hash), with their cancel marks taken off.
    fn clear_cancel_marks(&mut self, initial_hash: &str) -> Vec<String> {
        let mut hashes = vec![initial_hash.to_string()];
        hashes.extend(self.active_rekeyed.clone());
        for hash in &hashes {
            self.cancelled.remove(hash);
        }
        hashes
    }
}

static ANALYZER: LazyLock<Mutex<AnalyzerState>> =
    LazyLock::new(|| Mutex::new(AnalyzerState::new()));

/// Clears [`AnalyzerState::request_sent`] when the request is over, however
/// it ends.
struct RequestSent;

impl Drop for RequestSent {
    fn drop(&mut self) {
        lock_unpoisoned(&ANALYZER).request_sent = false;
    }
}

/// Does `request` with `file_hash` now, or, while that song is being
/// analyzed, once its analysis is over, with the hash the song ends up under.
pub(crate) fn when_not_analyzing(file_hash: &str, request: impl FnOnce(&str) + Send + 'static) {
    let request = lock_unpoisoned(&ANALYZER).hold_for_active(file_hash, Box::new(request));
    match request {
        Some(request) => request(file_hash),
        None => info!("[analyzer] {file_hash} is being analyzed; the request runs after it"),
    }
}

/// [`when_not_analyzing`] for a request that can fail: its error is returned
/// when it runs now, and logged when it runs after the analysis.
pub(crate) fn try_when_not_analyzing(
    file_hash: &str,
    request: impl FnOnce(&str) -> Result<(), String> + Send + 'static,
) -> Result<(), String> {
    let outcome = Arc::new(Mutex::new(Ok(())));
    let slot = Arc::clone(&outcome);
    when_not_analyzing(file_hash, move |file_hash| {
        let result = request(file_hash);
        if let Err(error) = &result {
            warn!("[analyzer] A request for {file_hash} failed: {error}");
        }
        *lock_unpoisoned(&slot) = result;
    });
    std::mem::replace(&mut *lock_unpoisoned(&outcome), Ok(()))
}

/// Why a refetch left the song as it was, in the two languages the client
/// picks from (`failure-summary.ts`).
const LYRICS_SITES_UNREACHABLE: &str = "Could not reach the lyrics sites, so the song keeps its \
    current lyrics / 가사 사이트에 연결하지 못해서 지금 있는 가사를 그대로 두었어요";
const NO_NEW_LYRICS: &str = "The lyrics sites have no lyrics that match this song, so it keeps its \
    current lyrics / 이 노래에 맞는 가사를 새로 찾지 못해서 지금 있는 가사를 그대로 두었어요";

static FORCE_TRANSCRIBE: LazyLock<Mutex<HashSet<String>>> =
    LazyLock::new(|| Mutex::new(HashSet::new()));

/// Hashes whose queued job should only run stem separation (key detect +
/// separation) and keep the already-written LRC-provided transcript.
static STEMS_ONLY: LazyLock<Mutex<HashSet<String>>> = LazyLock::new(|| Mutex::new(HashSet::new()));

/// Mark a hash so its next analysis pass separates stems without transcribing,
/// preserving the transcript built from provided LRC.
pub(crate) fn mark_stems_only(file_hash: &str) {
    lock_unpoisoned(&STEMS_ONLY).insert(file_hash.to_string());
}

// ─── Helpers ─────────────────────────────────────────────────────────

fn update_queue_status(file_hash: &str, status: QueuedStatus) {
    let (st, pct, msg) = match &status {
        QueuedStatus::Queued => ("queued", None, None::<String>),
        QueuedStatus::Analyzing(p) => ("analyzing", Some(*p as i64), None::<String>),
        QueuedStatus::Failed(s) => ("failed", None, Some(s.clone())),
    };
    let _ = library_db::analysis_queue_upsert_row(file_hash, st, pct, msg.as_deref());
}

fn remove_from_queue(file_hash: &str) {
    let _ = library_db::analysis_queue_delete(file_hash);
}

/// Removes the queue rows of a cancelled job, but not the row of a song asked
/// for again after the cancel. Called with the state locked, so the row
/// `enqueue_hashes` writes cannot come in between.
fn remove_cancelled_rows(state: &AnalyzerState, initial_hash: &str, file_hash: &str) {
    for hash in [initial_hash, file_hash] {
        if !state.queue.iter().any(|queued| queued == hash) {
            remove_from_queue(hash);
        }
    }
}

fn discard_cancelled_job(initial_hash: &str, file_hash: &str) -> bool {
    {
        let mut state = lock_unpoisoned(&ANALYZER);
        if !(state.cancelled.remove(initial_hash) | state.cancelled.remove(file_hash)) {
            return false;
        }
        remove_cancelled_rows(&state, initial_hash, file_hash);
    }

    lock_unpoisoned(&FORCE_TRANSCRIBE).remove(initial_hash);
    lock_unpoisoned(&FORCE_TRANSCRIBE).remove(file_hash);
    lock_unpoisoned(&STEMS_ONLY).remove(initial_hash);
    lock_unpoisoned(&STEMS_ONLY).remove(file_hash);
    info!("[analyzer] Analysis cancelled for {file_hash}");
    true
}

/// Returns whether a library row was written; `false` when the song is gone.
pub(crate) fn update_song_analyzed(
    file_hash: &str,
    is_analyzed: bool,
    language: Option<String>,
    transcript_source: Option<TranscriptSource>,
    key: Option<String>,
    tempo: Option<f64>,
) -> bool {
    let Some(mut song) = library_db::load_song_by_hash(file_hash).ok().flatten() else {
        return false;
    };
    song.is_analyzed = is_analyzed;
    song.language = language;
    song.transcript_source = transcript_source;
    if is_analyzed {
        song.key = key;
        if let Some(value) = tempo {
            song.tempo = value;
        }
        // LRC-provided songs without stem separation are flagged in the
        // transcript; mirror that onto the song so playback hides the guide.
        song.no_stems = read_transcript_meta(&CacheDir::new(), file_hash).no_stems;
    } else {
        song.key = None;
        song.override_key = None;
        song.tempo = 1.0;
        song.key_offset = 0;
        song.no_stems = false;
    }
    library_db::update_song_fields(file_hash, &song).is_ok()
}

// ─── Public API ──────────────────────────────────────────────────────

pub(crate) fn is_usdx_song(file_hash: &str) -> bool {
    library_db::load_song_by_hash(file_hash)
        .ok()
        .flatten()
        .map(|s| s.usdx.is_some())
        .unwrap_or(false)
}

fn resolve_target<F>(target: SongTarget, filtered: F) -> Result<Vec<String>, String>
where
    F: FnOnce(&LibraryMenuFilters) -> Result<Vec<String>, NightingaleError>,
{
    let mut hashes = match target {
        SongTarget::Hashes { hashes } => hashes,
        SongTarget::Filter { filters } => filtered(&filters).map_err(|e| e.to_string())?,
    };
    let mut seen = HashSet::new();
    hashes.retain(|hash| seen.insert(hash.clone()));
    Ok(hashes)
}

fn run_for_target<Q, A>(target: SongTarget, filtered: Q, mut action: A) -> Result<usize, String>
where
    Q: FnOnce(&LibraryMenuFilters) -> Result<Vec<String>, NightingaleError>,
    A: FnMut(&str) -> Result<bool, String>,
{
    let hashes = resolve_target(target, filtered)?;
    let mut affected = 0;
    let mut failures = Vec::new();

    for hash in &hashes {
        match action(hash) {
            Ok(true) => affected += 1,
            Ok(false) => {}
            Err(error) => failures.push(format!("{hash}: {error}")),
        }
    }

    if failures.is_empty() {
        Ok(affected)
    } else {
        Err(format!(
            "Updated {affected} song(s); {} failed: {}",
            failures.len(),
            failures.join("; ")
        ))
    }
}

fn enqueue_hashes(mut hashes: Vec<String>, skip_persisted: bool) -> usize {
    hashes.retain(|hash| !is_usdx_song(hash));
    let persisted = skip_persisted.then(AnalysisQueue::load);
    let mut state = lock_unpoisoned(&ANALYZER);
    let mut newly_queued = Vec::new();

    for file_hash in hashes {
        if persisted
            .as_ref()
            .is_some_and(|queue| queue.entries.contains_key(&file_hash))
        {
            continue;
        }
        if state.takes_request(&file_hash) {
            state.queue.push_back(file_hash.clone());
            newly_queued.push(file_hash);
        }
    }

    // Written before the lock goes, so before the worker can take the songs:
    // a running worker that reached one first (a song gone, or its server
    // offline, fails within milliseconds) had its "failed" or "analyzing" row
    // overwritten by this "queued" one, which then stayed for good and made
    // every later "analyze all" skip the song as already queued.
    for hash in &newly_queued {
        let _ = library_db::analysis_queue_upsert_row(hash, "queued", None, None);
    }

    let should_start = !state.worker_running && !state.queue.is_empty();
    if should_start {
        state.worker_running = true;
    }
    drop(state);

    if should_start {
        spawn_worker();
    }

    newly_queued.len()
}

pub(crate) fn enqueue_one(file_hash: &str) {
    enqueue_hashes(vec![file_hash.to_string()], false);
}

pub fn enqueue(target: SongTarget) -> Result<usize, String> {
    let (hashes, skip_persisted) = match target {
        SongTarget::Hashes { hashes } => (hashes, false),
        SongTarget::Filter { filters } => (
            library_db::iter_file_hashes_filtered_not_analyzed(&filters)
                .map_err(|e| e.to_string())?,
            true,
        ),
    };
    Ok(enqueue_hashes(hashes, skip_persisted))
}

pub fn cancel_analysis(target: SongTarget) -> Result<usize, String> {
    let hashes = resolve_target(target, library_db::iter_file_hashes_filtered_analysis_busy)?;
    let persisted = AnalysisQueue::load();
    let has_active_row = persisted
        .entries
        .values()
        .any(|status| matches!(status, QueuedStatus::Analyzing(_)));
    let mut state = lock_unpoisoned(&ANALYZER);
    let mut affected = Vec::new();
    // The worker puts back the timing of a running re-timing once it stops.
    let mut not_started = Vec::new();
    let mut interrupt = false;

    for hash in hashes {
        let persisted_busy = persisted.entries.get(&hash).is_some_and(|status| {
            matches!(status, QueuedStatus::Queued | QueuedStatus::Analyzing(_))
        });
        let active =
            state.active_hash.as_deref() == Some(&hash) && (persisted_busy || has_active_row);
        let queued = state.queue.iter().any(|queued_hash| queued_hash == &hash);

        if !persisted_busy && !active && !queued {
            continue;
        }

        state.queue.retain(|queued_hash| queued_hash != &hash);
        let persisted_analyzing = matches!(
            persisted.entries.get(&hash),
            Some(QueuedStatus::Analyzing(_))
        );
        if active || persisted_analyzing {
            state.cancelled.insert(hash.clone());
        }
        if state.is_active(&hash) {
            // A request that waited for this analysis would start it again.
            state.waiting.clear();
        } else {
            not_started.push(hash.clone());
        }
        if state.request_in_flight(&hash) {
            interrupt = true;
        }
        affected.push(hash);
    }
    // Cut while the state is locked: the request is still marked as sent, so
    // the worker sees the cancel once it ends and drops the cut connection.
    if interrupt {
        cut_off_request();
    }
    drop(state);

    for hash in &affected {
        remove_from_queue(hash);
        lock_unpoisoned(&FORCE_TRANSCRIBE).remove(hash);
        lock_unpoisoned(&STEMS_ONLY).remove(hash);
    }
    let cache = CacheDir::new();
    for hash in &not_started {
        settle_set_aside_transcript(&cache, hash);
    }

    Ok(affected.len())
}

/// Cancels the analysis of `file_hash` and waits until the worker has let go of
/// its files, for a caller about to write them itself.
pub(crate) fn stop_analysis_of(file_hash: &str) -> Result<(), String> {
    const LONGEST: Duration = Duration::from_secs(10);
    cancel_analysis(SongTarget::Hashes {
        hashes: vec![file_hash.to_string()],
    })?;
    let started = Instant::now();
    wait_while(
        || lock_unpoisoned(&ANALYZER).is_active(file_hash),
        || started.elapsed() >= LONGEST,
        Duration::from_millis(50),
    );
    Ok(())
}

pub fn shutdown_server() {
    SHUTTING_DOWN.store(true, Ordering::SeqCst);
    // Song finder downloads would otherwise finish after the app is gone and
    // be downloaded again as duplicates at the next start.
    crate::song_finder::song_finder_shutdown();
    // `ServerProcess::drop` kills the child on every platform, which the old
    // Unix-only `kill` shell-out could not do on Windows.
    let Some(mut guard) = try_lock_unpoisoned(&ANALYZER_SERVER) else {
        warn!("[analyzer] Server busy during shutdown; child will exit with the app");
        return;
    };
    if let Some(pid) = guard.take().map(|server| server.child.id()) {
        info!("[analyzer] Stopped server (pid={pid})");
    }
}

fn delete_cache_one(file_hash: &str) -> bool {
    if is_usdx_song(file_hash) {
        return false;
    }
    let cache = CacheDir::new();
    cache.delete_song_cache(file_hash);
    update_song_analyzed(file_hash, false, None, None, None, None);
    true
}

pub fn delete_cache(target: SongTarget) -> Result<usize, String> {
    run_for_target(
        target,
        library_db::iter_file_hashes_filtered_full_reanalyzable,
        |hash| Ok(delete_cache_one(hash)),
    )
}

fn reanalyze_transcript_one(file_hash: &str, language: Option<String>) -> bool {
    if is_usdx_song(file_hash) {
        return false;
    }

    when_not_analyzing(file_hash, move |file_hash| {
        if let Some(lang) = language
            && !lang.is_empty()
        {
            AppConfig::update(|config| config.set_language_override(file_hash.to_string(), lang));
        }
        reanalyze_now(file_hash, false);
    });
    true
}

pub fn reanalyze_transcript(target: SongTarget, language: Option<String>) -> Result<usize, String> {
    run_for_target(
        target,
        library_db::iter_file_hashes_filtered_realignable,
        |hash| Ok(reanalyze_transcript_one(hash, language.clone())),
    )
}

fn reanalyze_full_one(file_hash: &str) -> bool {
    if is_usdx_song(file_hash) {
        return false;
    }

    reanalyze(file_hash, true);
    true
}

pub fn reanalyze_full(target: SongTarget) -> Result<usize, String> {
    run_for_target(
        target,
        library_db::iter_file_hashes_filtered_full_reanalyzable,
        |hash| Ok(reanalyze_full_one(hash)),
    )
}

fn realign_one(file_hash: &str, language: Option<String>, use_tj: bool) -> bool {
    if is_usdx_song(file_hash) {
        return false;
    }

    when_not_analyzing(file_hash, move |file_hash| {
        realign_now(file_hash, language, use_tj);
    });
    true
}

fn realign_now(file_hash: &str, language: Option<String>, use_tj: bool) {
    if let Some(lang) = language.as_ref().filter(|lang| !lang.is_empty()) {
        AppConfig::update(|config| {
            config.set_language_override(file_hash.to_string(), lang.clone());
        });
    }

    let cache = CacheDir::new();
    let previous_language = library_db::load_song_by_hash(file_hash)
        .ok()
        .flatten()
        .and_then(|song| song.language);
    materialize_lyrics_from_transcript(&cache, file_hash);
    set_transcript_aside(&cache, file_hash);
    cache.delete_transcript_variants(file_hash);
    crate::song_finder::set_tj_allowed(&cache.path, file_hash, use_tj);
    update_song_analyzed(
        file_hash,
        false,
        language.or(previous_language),
        None,
        None,
        None,
    );
    enqueue_one(file_hash);
}

/// Rebuild the timing of the current lyrics. `use_tj` false means AI
/// alignment: the song's TJ video stays out of this and later analyses (so a
/// TJ-timed song can be realigned at all); true times it from the TJ video
/// again, searching anew when none was found before.
pub fn realign(
    target: SongTarget,
    language: Option<String>,
    use_tj: bool,
) -> Result<usize, String> {
    run_for_target(
        target,
        library_db::iter_file_hashes_filtered_realignable,
        |hash| Ok(realign_one(hash, language.clone(), use_tj)),
    )
}

fn reanalyze_force_transcribe_one(file_hash: &str) -> bool {
    if is_usdx_song(file_hash) {
        return false;
    }

    when_not_analyzing(file_hash, |file_hash| {
        lock_unpoisoned(&FORCE_TRANSCRIBE).insert(file_hash.to_string());
        reanalyze_now(file_hash, false);
    });
    true
}

pub fn reanalyze_force_transcribe(target: SongTarget) -> Result<usize, String> {
    run_for_target(
        target,
        library_db::iter_file_hashes_filtered_realignable,
        |hash| Ok(reanalyze_force_transcribe_one(hash)),
    )
}

// Refresh metadata such as artist and cover art without touching analysis-derived fields.
fn refresh_metadata_one(file_hash: &str, cache: &CacheDir) -> Result<bool, String> {
    let songs =
        library_db::load_songs_by_hashes(&[file_hash.to_string()]).map_err(|e| e.to_string())?;
    let mut refreshed = false;
    for song in songs {
        refreshed |= refresh_file_metadata(song, cache)?;
    }
    Ok(refreshed)
}

fn refresh_file_metadata(mut song: Song, cache: &CacheDir) -> Result<bool, String> {
    if song.usdx.is_some() || crate::playback::song_is_nge(&song) {
        return Ok(false);
    }
    let source = source_for_song(&song).map_err(|e| e.to_string())?;
    let swapped = std::mem::take(&mut song.names_swapped);
    source
        .refresh_metadata(&mut song, cache)
        .map_err(|e| e.to_string())?;
    song.set_names_swapped(swapped);
    library_db::update_song_fields(&song.file_hash, &song).map_err(|e| e.to_string())?;
    Ok(true)
}

pub fn refresh_metadata(target: SongTarget) -> Result<usize, String> {
    let cache = CacheDir::new();
    run_for_target(
        target,
        library_db::iter_file_hashes_filtered_refreshable,
        |hash| refresh_metadata_one(hash, &cache),
    )
}

/// Shows the song with title and artist swapped, or as its source names them.
pub fn set_names_swapped(file_hash: &str, swapped: bool) -> Result<(), String> {
    match library_db::set_names_swapped(file_hash, swapped) {
        Ok(true) => Ok(()),
        Ok(false) => Err("Song not found".into()),
        Err(error) => Err(error.to_string()),
    }
}

fn reanalyze(file_hash: &str, full: bool) {
    when_not_analyzing(file_hash, move |file_hash| reanalyze_now(file_hash, full));
}

fn reanalyze_now(file_hash: &str, full: bool) {
    let cache = CacheDir::new();
    if full {
        cache.delete_song_cache(file_hash);
    } else {
        set_transcript_aside(&cache, file_hash);
        cache.delete_transcript_variants(file_hash);
        set_lyrics_aside(&cache, file_hash);
        // New lyrics may use a TJ video again, and look for one anew: it may
        // have been uploaded since.
        crate::song_finder::set_tj_allowed(&cache.path, file_hash, true);
    }
    update_song_analyzed(file_hash, false, None, None, None, None);
    enqueue_one(file_hash);
}

/// Moves the transcript of a song about to be timed again aside instead of
/// deleting it: a re-timing that fails, is cancelled or is cut off by closing
/// the app then gives the song its previous timing back instead of leaving it
/// unplayable. The stems stay, so the old transcript plays as before.
pub(crate) fn set_transcript_aside(cache: &CacheDir, file_hash: &str) {
    let current = cache.transcript_path(file_hash);
    if cache.transcript_exists(file_hash)
        && try_read_transcript_meta(cache, file_hash).is_some()
        && std::fs::rename(&current, cache.previous_transcript_path(file_hash)).is_ok()
    {
        return;
    }
    // Nothing playable to keep, or it could not be moved. A transcript set
    // aside by an earlier re-timing still waiting to run stays.
    let _ = std::fs::remove_file(&current);
}

/// Moves the lyrics of a song about to get new ones aside, for
/// [`put_back_set_aside_transcript`]. They were deleted before: with the
/// lyrics sites out of reach or without the song, a refetch replaced good
/// lyrics with what speech recognition heard.
fn set_lyrics_aside(cache: &CacheDir, file_hash: &str) {
    let current = cache.lyrics_path(file_hash);
    if lyrics_file_readable(&current)
        && std::fs::rename(&current, cache.previous_lyrics_path(file_hash)).is_ok()
    {
        return;
    }
    let _ = std::fs::remove_file(&current);
}

/// Whether the song had lyrics (looked up, typed or provided) before the
/// refetch now running, rather than speech recognition alone. Lyrics that
/// cannot be in the `language` the user chose for the song do not count:
/// "change language" is there to replace them.
fn refetch_would_lose_lyrics(cache: &CacheDir, file_hash: &str, language: Option<&str>) -> bool {
    let previous = cache.previous_lyrics_path(file_hash);
    if previous.is_file() {
        return language.is_none_or(|language| lyrics_file_fits_language(&previous, language));
    }
    read_transcript_meta_at(&cache.previous_transcript_path(file_hash)).is_some_and(|meta| {
        matches!(
            meta.source,
            TranscriptSource::Lyrics | TranscriptSource::Lrc
        )
    })
}

/// Whether the analysis just done only transcribed a song that had lyrics.
fn refetch_found_no_lyrics(cache: &CacheDir, file_hash: &str, language: Option<&str>) -> bool {
    refetch_would_lose_lyrics(cache, file_hash, language)
        && try_read_transcript_meta(cache, file_hash)
            .is_some_and(|meta| meta.source == TranscriptSource::Generated)
}

/// After a re-timing of `file_hash` ended: drops the transcript and lyrics set
/// aside for it when the re-timing `finished`, or puts them back when it did
/// not. Returns whether the previous transcript was put back.
fn put_back_set_aside_transcript(cache: &CacheDir, file_hash: &str, finished: bool) -> bool {
    // A power cut can lose the last changes to `songs.db`: the song then still
    // counts as analyzed, with nothing but the files set aside.
    let finished = finished && cache.transcript_path(file_hash).is_file();
    let previous_lyrics = cache.previous_lyrics_path(file_hash);
    let mut lyrics_back = false;
    if finished {
        let _ = std::fs::remove_file(&previous_lyrics);
    } else if previous_lyrics.is_file() {
        match std::fs::rename(&previous_lyrics, cache.lyrics_path(file_hash)) {
            Ok(()) => lyrics_back = true,
            Err(error) => {
                warn!("[analyzer] Could not put the previous lyrics of {file_hash} back: {error}");
            }
        }
    }

    let previous = cache.previous_transcript_path(file_hash);
    if !previous.is_file() {
        if lyrics_back {
            // Made without these lyrics: the next analysis would take the song
            // for done and never time them.
            let _ = std::fs::remove_file(cache.transcript_path(file_hash));
        }
        return false;
    }
    if finished {
        let _ = std::fs::remove_file(&previous);
        return false;
    }
    if let Err(error) = std::fs::rename(&previous, cache.transcript_path(file_hash)) {
        warn!("[analyzer] Could not put the previous timing of {file_hash} back: {error}");
        return false;
    }
    // The stems may have gone meanwhile (cache cleared): then the song needs
    // a full analysis anyway.
    cache.transcript_exists(file_hash)
}

/// [`put_back_set_aside_transcript`], marking the song ready again with the
/// timing it had before when it was put back.
pub(crate) fn settle_set_aside_transcript(cache: &CacheDir, file_hash: &str) {
    let finished = library_db::load_song_by_hash(file_hash)
        .ok()
        .flatten()
        .is_some_and(|song| song.is_analyzed);
    if !put_back_set_aside_transcript(cache, file_hash, finished) {
        return;
    }
    let meta = read_transcript_meta(cache, file_hash);
    update_song_analyzed(
        file_hash,
        true,
        meta.language,
        Some(meta.source),
        meta.key,
        Some(meta.tempo),
    );
    info!("[analyzer] Re-timing of {file_hash} did not finish; its previous timing is kept");
}

/// Puts back the timing of songs whose re-timing was cut off by the app
/// closing. A re-timing of lyrics still in the queue (saved lyrics, realign)
/// is left to run again: put back, its song counted as analyzed and its
/// queue row was dropped, so the lyrics the user saved were never timed.
pub(crate) fn settle_interrupted_retimings(cache: &CacheDir) {
    const SUFFIXES: [&str; 2] = ["_previous_transcript.json", "_previous_lyrics.json"];
    let Ok(entries) = std::fs::read_dir(&cache.path) else {
        return;
    };
    let queue = AnalysisQueue::load();
    for entry in entries.flatten() {
        let name = entry.file_name();
        let Some(hash) = name
            .to_str()
            .and_then(|name| SUFFIXES.iter().find_map(|suffix| name.strip_suffix(suffix)))
        else {
            continue;
        };
        let waiting = matches!(
            queue.entries.get(hash),
            Some(QueuedStatus::Queued | QueuedStatus::Analyzing(_))
        );
        if !(waiting && cache.lyrics_path(hash).is_file()) {
            settle_set_aside_transcript(cache, hash);
        }
    }
}

fn materialize_lyrics_from_transcript(cache: &CacheDir, file_hash: &str) {
    if cache.lyrics_path(file_hash).is_file() {
        return;
    }

    let transcript_path = cache.transcript_path(file_hash);
    let Ok(data) = std::fs::read_to_string(&transcript_path) else {
        return;
    };

    #[derive(Deserialize)]
    struct Segment {
        #[serde(default)]
        text: String,
    }

    #[derive(Deserialize)]
    struct TranscriptShape {
        #[serde(default)]
        segments: Vec<Segment>,
    }

    let Ok(parsed) = serde_json::from_str::<TranscriptShape>(&data) else {
        return;
    };

    let lines: Vec<String> = parsed
        .segments
        .into_iter()
        .map(|s| s.text.trim().to_string())
        .filter(|l| !l.is_empty())
        .collect();

    if lines.is_empty() {
        return;
    }

    if let Err(e) = write_lyrics_file(cache, file_hash, &lines) {
        warn!("[analyzer] Failed to materialize lyrics from transcript for {file_hash}: {e}");
    }
}

// ─── Worker ──────────────────────────────────────────────────────────

fn spawn_worker() {
    std::thread::spawn(|| {
        let cache = CacheDir::new();

        loop {
            let file_hash = {
                let mut state = lock_unpoisoned(&ANALYZER);
                match state.queue.pop_front() {
                    Some(hash) => {
                        state.active_hash = Some(hash.clone());
                        hash
                    }
                    None => {
                        state.worker_running = false;
                        state.active_hash = None;
                        return;
                    }
                }
            };

            if let Err(message) = run_guarded(|| process_song(&file_hash, &cache)) {
                recover_from_panic(&file_hash, &message);
            }

            let finished = lock_unpoisoned(&ANALYZER).finish_active();
            if let Some((hash, waiting)) = finished {
                // A re-timing that failed or was cancelled keeps the timing
                // the song had, before a waiting request sets it aside again.
                for settled in [file_hash.as_str(), hash.as_str()] {
                    settle_set_aside_transcript(&cache, settled);
                }
                for request in waiting {
                    if let Err(message) = run_guarded(|| request(&hash)) {
                        warn!("[analyzer] A request for {hash} stopped by a panic: {message}");
                    }
                }
            }
        }
    });
}

/// Runs `work`, turning a panic into its message. Without this a panic in one
/// song (a bad file, a full disk) ended the worker thread with
/// `worker_running` still set, so no song was analyzed again until restart
/// and the idle server was never stopped.
fn run_guarded(work: impl FnOnce()) -> Result<(), String> {
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(work)).map_err(|payload| {
        payload
            .downcast_ref::<&str>()
            .map(|s| (*s).to_string())
            .or_else(|| payload.downcast_ref::<String>().cloned())
            .unwrap_or_else(|| "unknown panic".to_string())
    })
}

fn recover_from_panic(initial_hash: &str, message: &str) {
    warn!("[analyzer] Analysis of {initial_hash} stopped by a panic: {message}");
    // The request may have been cut off mid-stream; a fresh server never
    // hands its leftover events to the next song.
    lock_unpoisoned(&ANALYZER_SERVER).take();
    let hashes = lock_unpoisoned(&ANALYZER).clear_cancel_marks(initial_hash);
    for hash in &hashes {
        lock_unpoisoned(&FORCE_TRANSCRIBE).remove(hash);
        lock_unpoisoned(&STEMS_ONLY).remove(hash);
    }
    // Only one song analyzes at a time, so an `Analyzing` row is this song
    // (possibly under the hash it was rekeyed to).
    let failure = format!("analysis stopped by an internal error: {message}");
    for (hash, status) in AnalysisQueue::load().entries {
        if hash == initial_hash || matches!(status, QueuedStatus::Analyzing(_)) {
            update_queue_status(&hash, QueuedStatus::Failed(failure.clone()));
        }
    }
}

fn process_song(initial_hash: &str, cache: &CacheDir) {
    let Some(song) = library_db::load_song_by_hash(initial_hash).ok().flatten() else {
        if !discard_cancelled_job(initial_hash, initial_hash) {
            warn!("[analyzer] Song with hash {initial_hash} not found in store, skipping");
        }
        return;
    };

    let (song, local_path, file_hash_owned) = match prepare_audio_for_analysis(&song, cache) {
        Ok(out) => out,
        Err(e) => {
            if !discard_cancelled_job(initial_hash, initial_hash) {
                warn!("[analyzer] Failed to prepare audio for analysis: {e}");
                update_queue_status(
                    initial_hash,
                    QueuedStatus::Failed(format!("audio prep failed: {e}")),
                );
            }
            return;
        }
    };
    let file_hash = file_hash_owned.as_str();
    if file_hash != initial_hash {
        lock_unpoisoned(&ANALYZER).active_rekeyed = Some(file_hash.to_string());
        adopt_placeholder_lyrics(cache, initial_hash, file_hash);
    }

    if discard_cancelled_job(initial_hash, file_hash) {
        return;
    }

    info!(
        "[analyzer] Starting analysis: {} (hash={})",
        local_path.display(),
        file_hash
    );

    update_queue_status(file_hash, QueuedStatus::Analyzing(0));

    // Stems-only: keep the LRC-provided transcript and just separate stems.
    // The intent may have been keyed by the pre-rekey hash for remote songs.
    let stems_only = {
        let mut set = lock_unpoisoned(&STEMS_ONLY);
        set.remove(file_hash) || set.remove(initial_hash)
    } || lrc_awaiting_stems(cache, song.is_analyzed, initial_hash, file_hash);
    if stems_only && file_hash != initial_hash {
        // Move the pre-written transcript to the rekeyed hash so the pass can
        // patch it in place.
        let _ = std::fs::rename(
            cache.transcript_path(initial_hash),
            cache.transcript_path(file_hash),
        );
    }

    let config = AppConfig::load();
    let skip_lrclib = stems_only || lock_unpoisoned(&FORCE_TRANSCRIBE).remove(file_hash);
    let lyrics_path = if skip_lrclib {
        None
    } else {
        match fetch_lrclib_lyrics(&song, cache) {
            LyricsLookup::Found(path) => Some(path),
            LyricsLookup::NotFound => None,
            LyricsLookup::Unreachable => {
                if refetch_would_lose_lyrics(cache, file_hash, config.language_override(file_hash))
                {
                    if !discard_cancelled_job(initial_hash, file_hash) {
                        update_queue_status(
                            file_hash,
                            QueuedStatus::Failed(LYRICS_SITES_UNREACHABLE.into()),
                        );
                    }
                    return;
                }
                None
            }
        }
    };

    let (beam_size, batch_size) = whisper_load(&config);
    let mut cmd_json = serde_json::json!({
        "type": "analyze",
        "audio_path": local_path.to_string_lossy(),
        "cache_path": cache.path.to_string_lossy(),
        "hash": file_hash,
        "model": config.whisper_model(),
        "beam_size": beam_size,
        "batch_size": batch_size,
        "separator": config.separator(),
        "engine": config.asr_engine(),
        "align_backend": config.align_backend(),
        "vocal_detection_threshold_pct": config.vocal_detection_threshold_pct(),
        "ai_models": crate::ai_models::ai_model_folders(),
    });

    if stems_only {
        cmd_json["skip_transcription"] = serde_json::json!(true);
    }

    // With no lyrics found here, the analyzer searches LRCLIB/NetEase again by
    // these names and the file's own tags, and keeps a result only when it
    // matches the words it hears (`lyrics_fallback.py`). "Transcribe only"
    // asks for speech recognition alone.
    cmd_json["song_title"] = serde_json::json!(song.title);
    cmd_json["song_artist"] = serde_json::json!(song.artist);
    if skip_lrclib {
        cmd_json["skip_internet_lyrics"] = serde_json::json!(true);
    }

    if let Some(ref lp) = lyrics_path {
        cmd_json["lyrics"] = serde_json::json!(lp.to_string_lossy());
    }
    let language_hint = analysis_language(
        config.language_override(file_hash),
        lyrics_path.as_deref(),
        song.language.as_deref(),
    );
    if let Some(lang) = &language_hint {
        cmd_json["language"] = serde_json::json!(lang);
    }

    // A song whose transcript is already there is skipped by the analyzer,
    // so it needs no TJ lookup. Neither does one whose timing the user chose
    // (realign with AI, align LRC). A lookup that could not run (song finder
    // busy or offline) is not retried later on its own: re-timing a finished
    // song is the user's call, with "realign with TJ".
    // However this analysis ends from here on (done, failed, cancelled), the
    // downloaded TJ video goes with it.
    let _tj_video_cleanup = TjVideoCleanup {
        cache_dir: &cache.path,
        hash: file_hash,
    };
    let tj_video = if tj_lookup_wanted(
        cache,
        lyrics_path.is_some(),
        config.tj_timing(),
        tj_language_possible(language_hint.as_deref(), lyrics_path.as_deref()),
        initial_hash,
        file_hash,
    ) {
        find_tj_video(&song, &local_path, cache, initial_hash, file_hash)
    } else {
        None
    };
    if let Some(video) = &tj_video {
        cmd_json["tj_video"] = serde_json::json!(video.path.to_string_lossy());
    }

    if discard_cancelled_job(initial_hash, file_hash) {
        return;
    }

    let mut json_str = match serde_json::to_string(&cmd_json) {
        Ok(json) => json,
        Err(error) => {
            if !discard_cancelled_job(initial_hash, file_hash) {
                update_queue_status(file_hash, QueuedStatus::Failed(error.to_string()));
            }
            return;
        }
    };
    let mut retried = false;
    // The readable out-of-memory text of a first attempt, shown instead of
    // "Server crashed" when the retry then dies without a message.
    let mut oom_message: Option<String> = None;

    loop {
        wait_while(
            setup_running,
            || SHUTTING_DOWN.load(Ordering::SeqCst) || is_cancelled(initial_hash, file_hash),
            STARTUP_POLL,
        );
        let mut guard = lock_unpoisoned(&ANALYZER_SERVER);

        if let Err(e) = ensure_server(&mut guard, &|| is_cancelled(initial_hash, file_hash)) {
            if discard_cancelled_job(initial_hash, file_hash) {
                return;
            }
            if setup_running() && !SHUTTING_DOWN.load(Ordering::SeqCst) {
                // Setup began while the server was starting (a start takes
                // minutes on a slow PC) and stopped it: wait setup out and
                // run the song again, as for a request setup cut off.
                info!("[analyzer] Setup stopped the analyzer start; analyzing again after it");
                continue;
            }
            warn!("[analyzer] Failed to start server: {e}");
            update_queue_status(file_hash, QueuedStatus::Failed(e.to_string()));
            return;
        }

        if discard_cancelled_job(initial_hash, file_hash) {
            *guard = None;
            return;
        }

        // A setup that began after the start had passed its last stop check
        // found no request to cut off and now waits for this lock: sending the
        // song would hold setup for the whole analysis.
        if setup_running() {
            *guard = None;
            continue;
        }

        let Some(server) = guard.as_mut() else {
            update_queue_status(
                file_hash,
                QueuedStatus::Failed("analyzer server unavailable".into()),
            );
            return;
        };
        if !lock_unpoisoned(&ANALYZER).start_request(initial_hash, file_hash) {
            let _ = discard_cancelled_job(initial_hash, file_hash);
            return;
        }
        let sent = RequestSent;
        let result = send_and_monitor(server, &json_str, Some(file_hash), Some(initial_hash));
        drop(sent);
        match result {
            Ok(SongResult::Done) => {
                let mut state = lock_unpoisoned(&ANALYZER);
                let cancelled =
                    state.cancelled.remove(initial_hash) | state.cancelled.remove(file_hash);
                if cancelled {
                    remove_cancelled_rows(&state, initial_hash, file_hash);
                    drop(state);
                    lock_unpoisoned(&FORCE_TRANSCRIBE).remove(initial_hash);
                    lock_unpoisoned(&FORCE_TRANSCRIBE).remove(file_hash);
                    lock_unpoisoned(&STEMS_ONLY).remove(initial_hash);
                    lock_unpoisoned(&STEMS_ONLY).remove(file_hash);
                    *guard = None;
                } else if !skip_lrclib
                    && refetch_found_no_lyrics(
                        cache,
                        file_hash,
                        config.language_override(file_hash),
                    )
                {
                    info!("[analyzer] No new lyrics for {file_hash}; its previous ones are kept");
                    update_queue_status(file_hash, QueuedStatus::Failed(NO_NEW_LYRICS.into()));
                } else {
                    finalize_song(file_hash, cache);
                    if let Some(video) = &tj_video
                        && let Some(reason) = tj_unused_reason(cache, file_hash)
                    {
                        crate::song_finder::note_tj_video_unreadable(
                            &cache.path,
                            file_hash,
                            &tj_song(&song, &local_path),
                            video,
                            &reason,
                        );
                    }
                }
                return;
            }
            Ok(SongResult::Cancelled) => {
                let _ = discard_cancelled_job(initial_hash, file_hash);
                *guard = None;
                return;
            }
            Ok(SongResult::Oom(msg)) => {
                warn!("[analyzer] CUDA OOM, killing server to free GPU memory");
                *guard = None;

                if !retried {
                    retried = true;
                    info!("[analyzer] Respawning server and retrying with clean GPU");
                    json_str = with_memory_retry(&mut cmd_json, json_str);
                    update_queue_status(file_hash, QueuedStatus::Analyzing(0));
                    oom_message = Some(msg);
                    continue;
                }
                // A cancel that came with the error must not leave its mark
                // behind: the song's next analysis would be dropped at once.
                if !discard_cancelled_job(initial_hash, file_hash) {
                    update_queue_status(file_hash, QueuedStatus::Failed(msg));
                }
                return;
            }
            Ok(SongResult::Error(msg)) => {
                if discard_cancelled_job(initial_hash, file_hash) {
                    *guard = None;
                } else {
                    update_queue_status(file_hash, QueuedStatus::Failed(msg));
                }
                return;
            }
            Ok(SongResult::Stalled(msg)) => {
                // Not retried: a second hang would hold the queue as long
                // again. The stuck process is killed to free its memory.
                warn!("[analyzer] {msg}; killing the server");
                *guard = None;
                if !discard_cancelled_job(initial_hash, file_hash) {
                    update_queue_status(file_hash, QueuedStatus::Failed(msg));
                }
                return;
            }
            Err(e) => {
                if discard_cancelled_job(initial_hash, file_hash) {
                    *guard = None;
                    return;
                }

                let next = after_broken_connection(setup_running(), retried);
                if next == AfterBrokenConnection::WaitForSetup {
                    *guard = None;
                    info!("[analyzer] Setup stopped the analyzer; analyzing again after it");
                    update_queue_status(file_hash, QueuedStatus::Analyzing(0));
                    continue;
                }

                let exit_code = server.exit_code();
                warn!(
                    "[analyzer] Server crashed: {e} (exit code {})",
                    exit_code.as_deref().unwrap_or("unknown")
                );
                if next == AfterBrokenConnection::RetryLighter {
                    *guard = None;
                    retried = true;
                    info!("[analyzer] Respawning server and retrying");
                    json_str = with_memory_retry(&mut cmd_json, json_str);
                    update_queue_status(file_hash, QueuedStatus::Analyzing(0));
                    continue;
                }

                let failure = oom_message.unwrap_or_else(|| {
                    with_stderr_tail(
                        NightingaleError::Other(crash_message(exit_code.as_deref())),
                        server.stderr_reader.as_ref(),
                        &server.stderr_tail,
                    )
                    .to_string()
                });
                *guard = None;
                if !discard_cancelled_job(initial_hash, file_hash) {
                    update_queue_status(file_hash, QueuedStatus::Failed(failure));
                }
                return;
            }
        }
    }
}

/// Whether the song's transcript is provided LRC still waiting for its stems:
/// the stems-only pass queued with it was cancelled, failed, or cut off by
/// closing the app (its mark lives only in memory). Analyzed like any other
/// song, the analyzer found the transcript and skipped the song as already
/// analyzed; with no stems it then failed with "Transcript file not found"
/// every time, and only discarding the provided lyrics got it analyzed.
fn lrc_awaiting_stems(
    cache: &CacheDir,
    is_analyzed: bool,
    initial_hash: &str,
    file_hash: &str,
) -> bool {
    if is_analyzed {
        return false;
    }
    try_read_transcript_meta(cache, file_hash)
        .or_else(|| try_read_transcript_meta(cache, initial_hash))
        .is_some_and(|meta| meta.source == TranscriptSource::Lrc && !meta.no_stems)
}

/// Lyrics saved for a remote song before its first download are kept under
/// its placeholder hash; the lyrics lookup reads them under the content hash
/// the song was just rekeyed to.
fn adopt_placeholder_lyrics(cache: &CacheDir, placeholder: &str, file_hash: &str) {
    let saved = cache.lyrics_path(placeholder);
    if saved.is_file()
        && let Err(error) = std::fs::rename(&saved, cache.lyrics_path(file_hash))
    {
        warn!("[analyzer] Could not keep the lyrics saved for {placeholder}: {error}");
    }
}

#[derive(Debug, PartialEq, Eq)]
enum AfterBrokenConnection {
    /// `pause_for_setup` cut the request off: run the song again, unchanged,
    /// once setup is done (the worker loop waits for it).
    WaitForSetup,
    /// A crash on a CPU-only PC is usually memory running out in native code;
    /// retry once with the analyzer's lightest settings.
    RetryLighter,
    Fail,
}

/// What to do when the connection to the analyzer broke mid-song (and the
/// song was not cancelled). A setup run is no memory problem: treating it as
/// a crash analyzed the song with the lightest settings and used up its one
/// retry.
fn after_broken_connection(setup_cut_it_off: bool, retried: bool) -> AfterBrokenConnection {
    if setup_cut_it_off {
        AfterBrokenConnection::WaitForSetup
    } else if retried {
        AfterBrokenConnection::Fail
    } else {
        AfterBrokenConnection::RetryLighter
    }
}

/// True once the job was cancelled; it leaves the mark for
/// `discard_cancelled_job` to clean up.
fn is_cancelled(initial_hash: &str, file_hash: &str) -> bool {
    let state = lock_unpoisoned(&ANALYZER);
    state.cancelled.contains(initial_hash) || state.cancelled.contains(file_hash)
}

/// Whether the TJ transcript could name the lyrics' language: the one sent
/// along, or else one it reads from the lyrics. The script rule behind the
/// language sent counts romanization and translation lines that the
/// transcript drops first where they start with the line they go with, so it
/// misses Korean the transcript still finds in such timed lyrics.
fn tj_language_possible(language_hint: Option<&str>, lyrics_path: Option<&Path>) -> bool {
    language_hint.is_some() || lyrics_path.is_some_and(lyrics_file_may_read_as_korean_or_japanese)
}

/// Whether `process_song` looks for a TJ video to time the lyrics with: only
/// for lyrics to align, with TJ timing on in the settings, for a song not
/// analyzed yet whose timing the user did not choose themselves (an `.off`
/// marker under either of its hashes).
///
/// And only when the TJ transcript could name the lyrics' language
/// (`language_possible`, see [`tj_language_possible`]): it leaves the video
/// unused without one, so the 10-30 MB video was downloaded for nothing.
fn tj_lookup_wanted(
    cache: &CacheDir,
    has_lyrics: bool,
    tj_timing: bool,
    language_possible: bool,
    initial_hash: &str,
    file_hash: &str,
) -> bool {
    has_lyrics
        && tj_timing
        && language_possible
        && !cache.transcript_path(file_hash).is_file()
        && crate::song_finder::tj_allowed(&cache.path, file_hash)
        && crate::song_finder::tj_allowed(&cache.path, initial_hash)
}

/// The song's TJ노래방 karaoke video for timing its lyrics, found (and
/// downloaded into the cache) by the song finder. Any problem only means the
/// song is analyzed without it; a cancel stops the search early.
fn find_tj_video(
    song: &Song,
    local_path: &Path,
    cache: &CacheDir,
    initial_hash: &str,
    file_hash: &str,
) -> Option<crate::song_finder::TjVideo> {
    let should_stop = || is_cancelled(initial_hash, file_hash);
    crate::song_finder::tj_video_for_song(
        &tj_song(song, local_path),
        &cache.path,
        file_hash,
        &should_stop,
    )
}

fn tj_song<'a>(song: &'a Song, local_path: &'a Path) -> crate::song_finder::TjSong<'a> {
    crate::song_finder::TjSong {
        title: &song.title,
        artist: &song.artist,
        album: &song.album,
        duration_secs: song.duration_secs,
        is_video: song.is_video,
        media_path: local_path,
    }
}

/// Why the analyzer left the TJ video it was given unused (it could not read
/// the timing from it), as it noted in the song's transcript; `None` when it
/// used the video or did not get to read it.
fn tj_unused_reason(cache: &CacheDir, file_hash: &str) -> Option<String> {
    let data = std::fs::read_to_string(cache.transcript_path(file_hash)).ok()?;
    let transcript: serde_json::Value = serde_json::from_str(&data).ok()?;
    transcript
        .get("tj_unused")
        .and_then(|reason| reason.as_str())
        .map(str::to_string)
}

/// Drops the song's downloaded TJ video when `process_song` returns, whatever
/// the outcome: a failed or cancelled analysis left it for good before. Only
/// one song analyzes at a time and its TJ download is over by then.
struct TjVideoCleanup<'a> {
    cache_dir: &'a Path,
    hash: &'a str,
}

impl Drop for TjVideoCleanup<'_> {
    fn drop(&mut self) {
        crate::song_finder::discard_tj_video(self.cache_dir, self.hash);
    }
}

/// Mark the request as a retry after running out of memory (or crashing), so
/// the analyzer starts with its lightest settings on CPU-only machines. GPU
/// machines ignore the flag. Keeps `previous` if the JSON cannot be rebuilt.
fn with_memory_retry(cmd_json: &mut serde_json::Value, previous: String) -> String {
    cmd_json["memory_retry"] = serde_json::json!(true);
    serde_json::to_string(&*cmd_json).unwrap_or(previous)
}

fn finalize_song(file_hash: &str, cache: &CacheDir) {
    if cache.transcript_exists(file_hash) {
        if let Err(err) = crate::playback::ensure_playable_source_video(file_hash) {
            warn!("[analyzer] Playable source-video conversion failed for {file_hash}: {err}");
        }
        let meta = read_transcript_meta(cache, file_hash);
        remove_from_queue(file_hash);
        update_song_analyzed(
            file_hash,
            true,
            meta.language,
            Some(meta.source),
            meta.key,
            Some(meta.tempo),
        );
        info!("[analyzer] Analysis complete for {file_hash}");
    } else {
        update_queue_status(
            file_hash,
            QueuedStatus::Failed("Transcript file not found after analysis".into()),
        );
    }
}

// ─── Play-original (no stems) preparation ────────────────────────────

/// Prepare a song that plays over its original mix (provided LRC or a karaoke
/// video), without routing it through the analysis status queue.
///
/// The analyzer-free work runs synchronously so the song is immediately
/// playable: materialize the audio, rekey remote rows to the content hash, and
/// mark the song ready (`source`, no_stems). None of this touches the
/// analyzer server, so it never stalls behind a running analysis.
///
/// The musical key is then detected on a background thread (which contends on
/// the analyzer server) and patched in once it lands, so the key/tempo controls
/// unlock later without blocking playback.
pub(crate) fn prepare_no_stems(
    file_hash: &str,
    source: TranscriptSource,
) -> Result<(), NightingaleError> {
    let cache = CacheDir::new();
    let Some(song) = library_db::load_song_by_hash(file_hash).ok().flatten() else {
        return Err(NightingaleError::Other("Song not found".into()));
    };

    // Materialize the audio and, for remote sources, rekey the row to the
    // content hash so all downstream cache files follow the usual layout.
    let (mut song, local_path, real_hash) = prepare_audio_for_analysis(&song, &cache)?;
    let real_hash = real_hash.to_string();

    // A rekey moves the row — carry the transcript we wrote under the original
    // hash across so the key pass can patch it in place.
    if real_hash != file_hash {
        let _ = std::fs::rename(
            cache.transcript_path(file_hash),
            cache.transcript_path(&real_hash),
        );
    }

    // Mark ready right away (key still unknown) so playback over the original
    // mix is available immediately, before the key detection runs.
    song.is_analyzed = true;
    song.transcript_source = Some(source);
    song.key = None;
    song.override_key = None;
    song.tempo = 1.0;
    song.key_offset = 0;
    song.no_stems = true;
    library_db::update_song_fields(&real_hash, &song)
        .map_err(|e| NightingaleError::Other(e.to_string()))?;
    let _ = crate::playback::ensure_playable_source_video(&real_hash);

    // Detect the key off-queue in the background; patch it onto the row once it
    // lands so the key/tempo shift controls unlock without blocking playback.
    std::thread::spawn(move || detect_key(&local_path, &real_hash));
    Ok(())
}

/// Retry key detection for original-mix songs whose key never landed (the app
/// closed mid-detection or the analyzer was unavailable), one song at a time
/// in the background.
pub(crate) fn resume_key_detection() {
    let cache = CacheDir::new();
    let pending: Vec<Song> = match library_db::load_original_mix_songs() {
        Ok(songs) => songs
            .into_iter()
            .filter(|song| {
                song.no_stems
                    && song.key.is_none()
                    && song.path.is_file()
                    && !cache.key_unknown_path(&song.file_hash).exists()
            })
            .collect(),
        Err(e) => {
            warn!("[analyzer] Could not list songs waiting for key detection: {e}");
            return;
        }
    };
    if pending.is_empty() {
        return;
    }
    info!(
        "[analyzer] Resuming key detection for {} song(s)",
        pending.len()
    );
    std::thread::spawn(move || {
        for song in pending {
            detect_key(&song.path, &song.file_hash);
        }
    });
}

/// Run the key-only pass and patch the detected key onto the song row.
fn detect_key(local_path: &Path, file_hash: &str) {
    let cache = CacheDir::new();
    if let Err(e) = run_key_pass(&cache, local_path, file_hash) {
        warn!("[analyzer] Key detection failed for {file_hash}: {e}");
        return;
    }
    let meta = read_transcript_meta(&cache, file_hash);
    if meta.key.is_none() {
        // The pass ran but found no key; remember that so the next launch
        // does not run it again for nothing.
        if let Err(e) = std::fs::write(cache.key_unknown_path(file_hash), b"") {
            warn!("[analyzer] Could not mark key as unknown for {file_hash}: {e}");
        }
    }
    if let Some(mut updated) = library_db::load_song_by_hash(file_hash).ok().flatten() {
        updated.key = meta.key;
        let _ = library_db::update_song_fields(file_hash, &updated);
    }
    info!("[analyzer] Key detection complete for {file_hash}");
}

/// Run a key-only analysis pass (no transcription, no stem separation) against
/// the running analyzer server, keeping it off the status queue. On success the
/// detected key is patched into the existing transcript by the pipeline.
fn run_key_pass(
    cache: &CacheDir,
    local_path: &Path,
    file_hash: &str,
) -> Result<(), NightingaleError> {
    let config = AppConfig::load();
    let cmd_json = serde_json::json!({
        "type": "analyze",
        "audio_path": local_path.to_string_lossy(),
        "cache_path": cache.path.to_string_lossy(),
        "hash": file_hash,
        "model": config.whisper_model(),
        "beam_size": config.beam_size(),
        "batch_size": config.batch_size(),
        "separator": config.separator(),
        "engine": config.asr_engine(),
        "align_backend": config.align_backend(),
        "vocal_detection_threshold_pct": config.vocal_detection_threshold_pct(),
        // Key only: keep the provided LRC transcript and the original mix.
        "skip_transcription": true,
        "skip_separation": true,
    });
    let json_str = serde_json::to_string(&cmd_json)?;

    let mut retried = false;
    loop {
        let mut guard = lock_unpoisoned(&ANALYZER_SERVER);
        ensure_server(&mut guard, &|| false)?;
        let server = guard
            .as_mut()
            .ok_or_else(|| NightingaleError::Other("analyzer server unavailable".into()))?;
        // `None` progress hash keeps this off the status pipe (no queue rows).
        match send_and_monitor(server, &json_str, None, None) {
            Ok(SongResult::Done) => return Ok(()),
            Ok(SongResult::Cancelled) => {
                return Err(NightingaleError::Other("key detection cancelled".into()));
            }
            Ok(SongResult::Oom(_)) | Err(_) => {
                *guard = None;
                if !retried {
                    retried = true;
                    continue;
                }
                return Err(NightingaleError::Other("key detection failed".into()));
            }
            Ok(SongResult::Error(msg)) => {
                return Err(NightingaleError::Other(msg));
            }
            Ok(SongResult::Stalled(msg)) => {
                *guard = None;
                return Err(NightingaleError::Other(msg));
            }
        }
    }
}

// ─── Audio materialization for non-local sources ─────────────────────

/// Make sure the song's audio is present on disk and the row is keyed by the
/// true Blake3 hash before analysis kicks off. For `LocalFile` songs this is a
/// no-op. For Jellyfin songs we download once into `cache/sources/<hash>.<ext>`
/// then rekey the DB row + analysis queue from the placeholder id-hash to the
/// content hash so all downstream cache files (`<hash>_instrumental.mp3` etc.)
/// follow the existing convention.
fn prepare_audio_for_analysis(
    song: &Song,
    cache: &CacheDir,
) -> Result<(Song, PathBuf, String), NightingaleError> {
    match &song.origin {
        SongOrigin::LocalFile => Ok((song.clone(), song.path.clone(), song.file_hash.clone())),
        // Remote origins go through their owning source's `ensure_local_media`
        // and then get rekeyed to the true Blake3 hash.
        SongOrigin::Jellyfin { .. } | SongOrigin::Navidrome { .. } | SongOrigin::Plex { .. } => {
            let source = source_for_song(song)?;
            let downloaded_path = source.ensure_local_media(song, cache)?;

            let real_hash = compute_file_hash(&downloaded_path)?;
            if real_hash == song.file_hash {
                return Ok((song.clone(), downloaded_path, song.file_hash.clone()));
            }

            let ext = downloaded_path
                .extension()
                .and_then(|e| e.to_str())
                .unwrap_or("bin");
            let new_source_path = remote_media_path(cache, source.id(), &real_hash, Some(ext));

            if new_source_path != downloaded_path {
                if let Some(parent) = new_source_path.parent() {
                    let _ = std::fs::create_dir_all(parent);
                }
                if new_source_path.is_file() {
                    let _ = std::fs::remove_file(&downloaded_path);
                } else {
                    std::fs::rename(&downloaded_path, &new_source_path)?;
                }
            }

            let mut updated = song.clone();
            updated.file_hash = real_hash.clone();
            updated.path = new_source_path.clone();

            library_db::rekey_song(&song.file_hash, &real_hash, &updated).map_err(|e| {
                NightingaleError::Other(format!("failed to rekey remote song: {e}"))
            })?;

            Ok((updated, new_source_path, real_hash))
        }
    }
}

// ─── Server communication ────────────────────────────────────────────

enum SongResult {
    Done,
    Cancelled,
    Oom(String),
    Error(String),
    /// Only heartbeats for `NO_PROGRESS_LIMIT`: the analyzer is hung.
    Stalled(String),
}

#[derive(Debug, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
enum ServerEvent {
    Progress {
        pct: u32,
        #[serde(default)]
        msg: String,
    },
    Done,
    Error {
        #[serde(default)]
        kind: Option<String>,
        #[serde(default)]
        msg: String,
    },
    #[serde(other)]
    Unknown,
}

fn send_and_monitor(
    server: &mut ServerProcess,
    json_cmd: &str,
    progress_hash: Option<&str>,
    initial_hash: Option<&str>,
) -> Result<SongResult, NightingaleError> {
    server.writer.write_all(json_cmd.as_bytes())?;
    server.writer.write_all(b"\n")?;
    server.writer.flush()?;

    let is_cancelled = || {
        progress_hash.is_some_and(|hash| {
            let state = lock_unpoisoned(&ANALYZER);
            state.cancelled.contains(hash)
                || initial_hash.is_some_and(|initial| state.cancelled.contains(initial))
        })
    };
    monitor_events(&mut server.reader, NO_PROGRESS_LIMIT, is_cancelled, |pct| {
        if let Some(hash) = progress_hash {
            update_queue_status(hash, QueuedStatus::Analyzing(pct as usize));
        }
    })
}

/// Reads the server's events for one request until it is done, failed or
/// cancelled. A cancel shuts the socket down, so a closed or broken
/// connection after a cancel is the cancel, not a crash.
fn monitor_events<R: BufRead>(
    reader: &mut R,
    no_progress_limit: u32,
    is_cancelled: impl Fn() -> bool,
    mut on_progress: impl FnMut(u32),
) -> Result<SongResult, NightingaleError> {
    let mut line_buf = String::new();
    let mut heartbeats = 0;
    loop {
        if is_cancelled() {
            return Ok(SongResult::Cancelled);
        }

        line_buf.clear();
        let bytes = match reader.read_line(&mut line_buf) {
            Ok(bytes) => bytes,
            Err(_) if is_cancelled() => return Ok(SongResult::Cancelled),
            Err(error) => return Err(error.into()),
        };

        if is_cancelled() {
            return Ok(SongResult::Cancelled);
        }

        if bytes == 0 {
            return Err("Server closed connection unexpectedly".into());
        }

        let line = line_buf.trim();
        if line.is_empty() {
            continue;
        }

        let event: ServerEvent = match serde_json::from_str(line) {
            Ok(ev) => ev,
            Err(e) => {
                warn!("[analyzer] Skipping unparseable event: {e}; line={line:?}");
                continue;
            }
        };

        match event {
            ServerEvent::Progress { pct, msg } => {
                // An empty message is the analyzer's heartbeat during a long
                // step: it only keeps the read timeout from firing, and it is
                // sent by a thread of its own even while the step is hung.
                if msg.is_empty() {
                    heartbeats += 1;
                    if heartbeats >= no_progress_limit {
                        return Ok(SongResult::Stalled(format!(
                            "Analyzer made no progress for {} minutes at {pct}%",
                            (HEARTBEAT * heartbeats).as_secs() / 60
                        )));
                    }
                } else {
                    info!("[analyzer] progress {pct}% {msg}");
                    heartbeats = 0;
                }
                on_progress(pct);
            }
            ServerEvent::Done => return Ok(SongResult::Done),
            ServerEvent::Error { kind, msg } => {
                let msg = if msg.is_empty() {
                    "Unknown error".to_string()
                } else {
                    msg
                };
                if kind.as_deref() == Some("oom") {
                    return Ok(SongResult::Oom(msg));
                }
                return Ok(SongResult::Error(msg));
            }
            ServerEvent::Unknown => {
                warn!("[analyzer] Ignoring unknown event: {line}");
            }
        }
    }
}

/// The language sent with an analysis: the user's choice for the song, else
/// the one the lyrics' script names (a song that opens in English still
/// aligns its Hangul with the Korean model), else the one stored from an
/// earlier analysis, unless the lyrics' script rules it out: a Korean song
/// whose lyrics are now its English version must not align them with the
/// Korean model, which has none of their letters.
fn analysis_language(
    language_override: Option<&str>,
    lyrics_path: Option<&Path>,
    stored: Option<&str>,
) -> Option<String> {
    // "unknown"/empty is not a real language: passing it as a forced
    // alignment language crashes whisperx, so it gives way to the next guess
    // (the worker detects the language when none is left).
    let real = |lang: &&str| {
        let normalized = lang.trim().to_ascii_lowercase();
        !normalized.is_empty() && normalized != "unknown" && normalized != "und"
    };
    language_override
        .filter(real)
        .or_else(|| lyrics_path.and_then(lyrics_file_language))
        .or_else(|| {
            let path = lyrics_path?;
            stored
                .filter(real)
                .filter(|lang| lyrics_file_fits_language(path, lang))
        })
        .map(str::to_string)
}

#[cfg(test)]
mod tests {
    use std::cell::Cell;
    use std::io::{BufReader, Cursor, Read};
    use std::sync::{Arc, Mutex};

    use super::*;

    #[test]
    fn a_restart_keeps_the_songs_left_in_the_queue() {
        // What the last run left behind when the power was cut.
        let queue = AnalysisQueue {
            entries: [
                ("queued", QueuedStatus::Queued),
                ("cut_off", QueuedStatus::Analyzing(40)),
                ("failed", QueuedStatus::Failed("boom".to_string())),
                ("crashed", QueuedStatus::Failed(crash_message(Some("1")))),
                ("gone", QueuedStatus::Queued),
                ("done_since", QueuedStatus::Queued),
            ]
            .into_iter()
            .map(|(hash, status)| (hash.to_string(), status))
            .collect(),
        };
        let is_analyzed = |hash: &str| match hash {
            "gone" => None,
            "done_since" => Some(true),
            _ => Some(false),
        };
        let mut kept = queue.interrupted(is_analyzed).entries;
        // Still marked as failed, so "analyze automatically" leaves it alone.
        assert_eq!(
            kept.remove("crashed"),
            Some(QueuedStatus::Failed(crash_message(Some("1"))))
        );
        assert_eq!(
            kept,
            HashMap::from(
                ["cut_off", "queued"].map(|hash| (hash.to_string(), QueuedStatus::Queued))
            ),
            "failed, removed and analyzed songs are not queued again"
        );
    }

    #[test]
    fn a_crash_is_named_in_both_languages_with_its_exit_code() {
        assert_eq!(exit_code_label(-1_073_741_571), "0xC00000FD");
        assert_eq!(exit_code_label(1), "1");

        let message = crash_message(Some("0xC00000FD"));
        let (english, korean) = message.split_once(" / ").expect("both languages");
        assert!(english.contains("(exit code 0xC00000FD)"), "{english}");
        assert!(korean.contains("(종료 코드 0xC00000FD)"), "{korean}");
        assert!(!crash_message(None).contains('('));
    }

    #[test]
    fn a_request_for_the_song_being_analyzed_waits_for_its_analysis() {
        let mut state = AnalyzerState::new();
        let log = Arc::new(Mutex::new(Vec::new()));
        let request = |tag: &'static str| -> WaitingRequest {
            let log = Arc::clone(&log);
            Box::new(move |hash: &str| log.lock().expect("log").push(format!("{tag}:{hash}")))
        };

        // Nothing analyzing: done at once.
        assert!(state.hold_for_active("a", request("now")).is_some());
        state.active_hash = Some("placeholder".to_string());
        assert!(state.hold_for_active("other", request("other")).is_some());
        // The song asked for under its placeholder, then under the content
        // hash it was rekeyed to: both wait and run under the final hash.
        assert!(
            state
                .hold_for_active("placeholder", request("first"))
                .is_none()
        );
        state.active_rekeyed = Some("content".to_string());
        assert!(
            state
                .hold_for_active("content", request("second"))
                .is_none()
        );

        let (hash, waiting) = state.finish_active().expect("a job was running");
        assert_eq!(hash, "content");
        for request in waiting {
            request(&hash);
        }
        assert_eq!(
            *log.lock().expect("log"),
            ["first:content", "second:content"]
        );
        assert!(state.active_hash.is_none() && state.active_rekeyed.is_none());
        assert!(state.waiting.is_empty());
        assert!(state.finish_active().is_none());

        // A local song keeps its hash.
        state.active_hash = Some("local".to_string());
        assert!(state.hold_for_active("local", request("again")).is_none());
        let (hash, waiting) = state.finish_active().expect("a job was running");
        assert_eq!((hash.as_str(), waiting.len()), ("local", 1));
    }

    #[test]
    fn a_cancel_cuts_off_only_a_request_the_analyzer_has() {
        let mut state = AnalyzerState::new();
        state.active_hash = Some("song".to_string());
        assert!(
            !state.request_in_flight("song"),
            "still looking up its lyrics"
        );

        assert!(state.start_request("song", "song"));
        assert!(state.request_in_flight("song"));
        assert!(!state.request_in_flight("other"));

        state.request_sent = false;
        state.cancelled.insert("song".to_string());
        assert!(
            !state.start_request("song", "song"),
            "cancelled before it was sent"
        );
        assert!(!state.request_in_flight("song"));
    }

    #[test]
    fn a_song_cancelled_while_it_runs_can_be_queued_again() {
        let mut state = AnalyzerState::new();
        state.active_hash = Some("song".to_string());
        assert!(!state.takes_request("song"), "already being analyzed");

        state.cancelled.insert("song".to_string());
        assert!(state.takes_request("song"));

        state.queue.push_back("song".to_string());
        assert!(!state.takes_request("song"), "already queued again");
    }

    #[test]
    fn lrc_provided_while_the_song_is_analyzed_waits_for_the_analysis() {
        let hash = "lrc-provided-while-analyzing";
        let mut state = lock_unpoisoned(&ANALYZER);
        assert!(state.active_hash.is_none(), "no worker runs in the tests");
        state.active_hash = Some(hash.to_string());
        drop(state);

        // Written now, the transcript and its stems-only mark were overwritten
        // and left over by the running analysis; the song is not even in the
        // test library, so running now fails with "Song not found".
        let provided =
            crate::lyrics::provide_lrc(hash, "[00:01.00]첫 줄\n[00:03.00]둘째 줄\n", true);
        let failing = try_when_not_analyzing("another-song", |_| Err("disk full".to_string()));

        let mut state = lock_unpoisoned(&ANALYZER);
        let waiting = state.waiting.len();
        state.waiting.clear();
        state.active_hash = None;
        drop(state);
        assert_eq!(provided, Ok(()));
        assert_eq!(waiting, 1, "the lyrics go in once the analysis is over");
        assert!(!lock_unpoisoned(&STEMS_ONLY).contains(hash));
        assert_eq!(
            failing,
            Err("disk full".to_string()),
            "run now, the error is shown"
        );
    }

    #[test]
    fn a_cancel_that_came_too_late_does_not_drop_the_next_analysis() {
        let mut state = AnalyzerState::new();
        state.active_hash = Some("placeholder".to_string());
        state.active_rekeyed = Some("content".to_string());
        // Cancelled while the finished song's video was being converted.
        for hash in ["placeholder", "content", "queued"] {
            state.cancelled.insert(hash.to_string());
        }
        let _ = state.finish_active();
        assert_eq!(state.cancelled, HashSet::from(["queued".to_string()]));
    }

    #[test]
    fn a_panic_clears_the_cancel_marks_of_both_hashes() {
        let mut state = AnalyzerState::new();
        state.active_hash = Some("placeholder".to_string());
        state.active_rekeyed = Some("content".to_string());
        for hash in ["placeholder", "content", "queued"] {
            state.cancelled.insert(hash.to_string());
        }
        assert_eq!(
            state.clear_cancel_marks("placeholder"),
            ["placeholder", "content"]
        );
        assert_eq!(
            state.cancelled,
            HashSet::from(["queued".to_string()]),
            "a mark left behind drops the song's next analysis at once"
        );
    }

    #[test]
    fn analysis_language_follows_the_lyrics_script() {
        let dir = std::env::temp_dir().join(format!(
            "ng-analysis-language-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        std::fs::create_dir_all(&dir).expect("temp dir");
        // A K-pop song with English lines, stored as English after Whisper
        // heard its English intro.
        let kpop = dir.join("kpop_lyrics.json");
        std::fs::write(
            &kpop,
            r#"{"lines":["Baby, baby, you're my everything","끝없이 달려가 너에게로","Hold on tight, don't let me go","눈부신 밤하늘 아래 춤을 춰"]}"#,
        )
        .expect("kpop lyrics");
        // The English version of a song first analyzed in Korean.
        let english = dir.join("english_lyrics.json");
        std::fs::write(
            &english,
            r#"{"lines":["Under the summer rain I call your name","Dancing in the moonlight all night long"]}"#,
        )
        .expect("english lyrics");

        let chosen = (
            analysis_language(None, Some(&kpop), Some("en")),
            analysis_language(None, Some(&english), Some("ko")),
            analysis_language(None, Some(&english), Some("en")),
            analysis_language(Some("ja"), Some(&kpop), Some("en")),
            analysis_language(None, None, Some("ko")),
            analysis_language(None, Some(&english), Some("unknown")),
            analysis_language(Some("unknown"), Some(&kpop), None),
        );
        let _ = std::fs::remove_dir_all(&dir);
        assert_eq!(
            chosen,
            (
                Some("ko".to_string()),
                None,
                Some("en".to_string()),
                Some("ja".to_string()),
                None,
                None,
                Some("ko".to_string()),
            )
        );
    }

    /// The TJ transcript takes the language sent with the analysis, else its
    /// own reading of the script: Korean from 30% Hangul, Japanese from 10%
    /// kana (`lyrics_language` in `analyzer/tj_transcript.py`). The language
    /// sent comes from the script first, so it must name Korean and Japanese
    /// at least from those shares, or a TJ video it could use is skipped.
    #[test]
    fn the_lyrics_script_names_every_language_the_tj_transcript_would() {
        let korean = ["사랑해 love you"]; // 3 of 10 letters Hangul
        let japanese = ["あ abcdefghi"]; // 1 of 10 letters kana
        let english = ["Hold me closer tonight"];
        assert_eq!(crate::lyrics_search::script_language(&korean), Some("ko"));
        assert_eq!(crate::lyrics_search::script_language(&japanese), Some("ja"));
        assert_eq!(crate::lyrics_search::script_language(&english), None);
    }

    #[test]
    fn lyrics_saved_under_the_placeholder_follow_the_rekey() {
        let dir = std::env::temp_dir().join(format!(
            "ng-rekey-lyrics-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let cache = CacheDir { path: dir.clone() };
        adopt_placeholder_lyrics(&cache, "placeholder", "content");
        assert!(!cache.lyrics_path("content").exists(), "nothing saved");

        std::fs::write(cache.lyrics_path("placeholder"), r#"{"lines":["a"]}"#).expect("lyrics");
        adopt_placeholder_lyrics(&cache, "placeholder", "content");
        assert!(!cache.lyrics_path("placeholder").exists());
        assert_eq!(
            std::fs::read_to_string(cache.lyrics_path("content")).expect("moved"),
            r#"{"lines":["a"]}"#
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn drain_keeps_reading_after_bytes_that_are_not_utf8() {
        // "실패" in CP949, as a native library prints it on Korean Windows.
        let mut input = b"first\n".to_vec();
        input.extend_from_slice(&[0xBD, 0xC7, 0xC6, 0xD0, b'\n']);
        input.extend_from_slice(b"last\n");
        let mut lines = Vec::new();
        drain_lines(Cursor::new(input), |line| lines.push(line.to_string()));
        assert_eq!(lines.len(), 3);
        assert_eq!(lines[0], "first");
        assert_eq!(lines[2], "last");
    }

    #[test]
    fn a_failed_start_says_why_from_the_last_stderr_lines() {
        let mut input = String::from("Traceback (most recent call last):\n");
        for frame in 0..30 {
            input.push_str(&format!(
                "  File \"frame{frame}.py\", line 1, in <module>\n"
            ));
        }
        input.push_str(&format!("loading 10%\r{}\r100%\n", "가".repeat(2000)));
        input.push_str("ImportError: DLL load failed while importing _multiarray_umath\n");
        let tail = Arc::new(Mutex::new(VecDeque::new()));
        let reader = drain_stderr(Cursor::new(input.into_bytes()), Arc::clone(&tail));

        let error = with_stderr_tail(
            NightingaleError::Other("Analyzer server exited before handshake".into()),
            Some(&reader),
            &tail,
        )
        .to_string();

        let (summary, log) = error.split_once("\n\n").expect("a log after the summary");
        assert_eq!(summary, "Analyzer server exited before handshake");
        let lines: Vec<&str> = log.lines().collect();
        assert_eq!(lines.len(), STDERR_TAIL_LINES);
        assert_eq!(lines[STDERR_TAIL_LINES - 2], "100%");
        assert_eq!(
            lines[STDERR_TAIL_LINES - 1],
            "ImportError: DLL load failed while importing _multiarray_umath"
        );

        let silent = Arc::new(Mutex::new(VecDeque::new()));
        let quiet = with_stderr_tail(NightingaleError::Other("timed out".into()), None, &silent);
        assert_eq!(quiet.to_string(), "timed out");
    }

    #[test]
    fn a_long_stderr_line_is_kept_short_and_whole() {
        let tail = Arc::new(Mutex::new(VecDeque::new()));
        let line = format!("{}\n", "노래".repeat(1000));
        let reader = drain_stderr(Cursor::new(line.into_bytes()), Arc::clone(&tail));
        reader.join().expect("drained");
        let kept = tail.lock().expect("tail")[0].clone();
        assert_eq!(kept.chars().count(), STDERR_TAIL_LINE_CHARS);
        assert!(kept.starts_with("노래"));
    }

    #[test]
    fn handshake_skips_noise_that_is_not_utf8() {
        let mut input = vec![0xBF, 0xA1, 0xB7, 0xAF, b'\n'];
        input.extend_from_slice(br#"{"event":"ready","port":4242,"token":"t"}"#);
        input.push(b'\n');
        let handshake = read_ready_handshake(&mut Cursor::new(input)).map(|h| (h.port, h.token));
        assert_eq!(handshake.ok(), Some((4242, "t".to_string())));
    }

    fn events(text: &str) -> Cursor<Vec<u8>> {
        Cursor::new(text.as_bytes().to_vec())
    }

    #[test]
    fn heartbeat_progress_keeps_waiting_for_done() {
        let mut seen = Vec::new();
        let result = monitor_events(
            &mut events(
                "{\"type\":\"progress\",\"pct\":40,\"msg\":\"Separating\"}\n\
                 {\"type\":\"progress\",\"pct\":40,\"msg\":\"\"}\n\
                 {\"type\":\"done\",\"hash\":\"h\"}\n",
            ),
            NO_PROGRESS_LIMIT,
            || false,
            |pct| seen.push(pct),
        );
        assert!(matches!(result, Ok(SongResult::Done)));
        assert_eq!(seen, vec![40, 40]);
    }

    #[test]
    fn readable_out_of_memory_message_is_kept() {
        let result = monitor_events(
            &mut events(
                "{\"type\":\"error\",\"kind\":\"oom\",\"msg\":\"메모리가 부족해 이 곡을 분석하지 못했습니다\\n\\nTraceback\"}\n",
            ),
            NO_PROGRESS_LIMIT,
            || false,
            |_| {},
        );
        match result {
            Ok(SongResult::Oom(msg)) => assert!(msg.starts_with("메모리가 부족해")),
            _ => panic!("expected an out-of-memory result"),
        }
    }

    #[test]
    fn oom_is_retried_but_oom_final_and_generic_errors_are_shown() {
        let result_for = |kind: &str| {
            monitor_events(
                &mut events(&format!(
                    "{{\"type\":\"progress\",\"pct\":10,\"msg\":\"Separating\"}}\n\
                     {{\"type\":\"error\",\"kind\":\"{kind}\",\"msg\":\"Not enough memory\\n\\nTraceback\"}}\n\
                     {{\"type\":\"done\",\"hash\":\"h\"}}\n"
                )),
                NO_PROGRESS_LIMIT,
                || false,
                |_| {},
            )
        };
        assert!(matches!(result_for("oom"), Ok(SongResult::Oom(_))));
        // The analyzer already ran the lightest settings: one readable error,
        // no restart, and the worker goes on to the next song.
        match result_for("oom_final") {
            Ok(SongResult::Error(msg)) => assert!(msg.starts_with("Not enough memory"), "{msg}"),
            _ => panic!("oom_final must not be retried"),
        }
        assert!(matches!(result_for("generic"), Ok(SongResult::Error(_))));
    }

    /// Stands in for an analyzer busy with a song: connects to the port it is
    /// given and says nothing. Run on its own it has no port and does nothing.
    #[test]
    fn silent_analyzer() {
        let Ok(port) = std::env::var(SILENT_ANALYZER_PORT) else {
            return;
        };
        let addr = format!("127.0.0.1:{port}");
        let mut stream = TcpStream::connect(addr).expect("connect");
        let _ = stream.read(&mut [0]);
        std::thread::sleep(Duration::from_secs(60));
    }

    const SILENT_ANALYZER_PORT: &str = "NG_TEST_SILENT_ANALYZER_PORT";

    #[test]
    fn setup_cutting_a_song_off_is_not_a_memory_crash() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").expect("bind");
        let port = listener.local_addr().expect("addr").port();
        let mut command = silent_command(std::env::current_exe().expect("test program"));
        command
            .args(["--exact", "analyzer::tests::silent_analyzer"])
            .env(SILENT_ANALYZER_PORT, port.to_string())
            .stdout(Stdio::null());
        crate::process_tree::run_in_background(&mut command);
        let mut child = command.spawn().expect("spawn");
        let tree = ChildTree::attach(&child);
        let (stream, _) = listener.accept().expect("accept");
        *lock_unpoisoned(&SERVER_INTERRUPT) = Some(Interrupt {
            stream: stream.try_clone().expect("clone"),
            tree: tree.clone(),
        });
        let (sender, receiver) = sync_channel(1);
        std::thread::spawn(move || {
            let mut reader = BufReader::new(stream);
            let result = monitor_events(&mut reader, NO_PROGRESS_LIMIT, || false, |_| {});
            let _ = sender.send(result.is_err());
        });
        // Long enough for the thread above to be waiting in its read.
        std::thread::sleep(Duration::from_millis(500));

        // Setup starts while the song is analyzed: the request is cut off.
        let pause = pause_for_setup();
        let cut_off = receiver.recv_timeout(Duration::from_secs(10));
        kill_child(&mut child, &tree);
        assert_eq!(
            cut_off,
            Ok(true),
            "the cut-off reads as a broken connection"
        );
        assert_eq!(
            after_broken_connection(setup_running(), false),
            AfterBrokenConnection::WaitForSetup
        );
        // Even after an earlier crash retry the song is not failed for it.
        assert_eq!(
            after_broken_connection(setup_running(), true),
            AfterBrokenConnection::WaitForSetup
        );
        drop(pause);
        lock_unpoisoned(&SERVER_INTERRUPT).take();

        // A real crash still gets one retry with lighter settings, then fails.
        assert_eq!(
            after_broken_connection(setup_running(), false),
            AfterBrokenConnection::RetryLighter
        );
        assert_eq!(
            after_broken_connection(setup_running(), true),
            AfterBrokenConnection::Fail
        );
    }

    #[test]
    fn a_korean_song_with_romanized_lines_still_looks_for_its_tj_video() {
        let dir = std::env::temp_dir().join(format!(
            "ng-tj-language-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let write = |name: &str, lines: &[&str], starts: Option<&[f64]>| {
            let path = dir.join(name);
            let mut json = serde_json::json!({ "lines": lines });
            if let Some(starts) = starts {
                json["windows"] = starts
                    .iter()
                    .map(|start| serde_json::json!({ "start": start, "end": start + 3.0 }))
                    .collect();
            }
            std::fs::write(&path, json.to_string()).expect("lyrics");
            path
        };
        // Romanization and translation lines dilute the Hangul below what
        // the script rule calls Korean. The TJ transcript drops such lines
        // only where they start with the Korean line they go with, and then
        // reads Korean from what is left.
        let lines = [
            "오늘 밤 너와 나",
            "oneul bam neowa na",
            "Tonight it is you and me",
        ];
        let plain = write("plain.json", &lines, None);
        let synced = write("synced.json", &lines, Some(&[12.0, 12.0, 15.0]));
        let one_line_each = write("one_line_each.json", &lines, Some(&[12.0, 15.0, 18.0]));
        let english = write("english.json", &["Hold me closer tonight"], None);

        assert_eq!(analysis_language(None, Some(&plain), None), None);
        assert!(!tj_language_possible(None, Some(&plain)));
        assert!(tj_language_possible(None, Some(&synced)));
        assert!(!tj_language_possible(None, Some(&one_line_each)));
        assert!(!tj_language_possible(None, Some(&english)));
        assert!(tj_language_possible(Some("en"), Some(&english)));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn tj_lookup_follows_settings_markers_and_realign() {
        use crate::song_finder::set_tj_allowed;

        let dir = std::env::temp_dir().join(format!(
            "ng-tj-gate-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let cache = CacheDir { path: dir.clone() };
        let wanted =
            |lyrics, tj_timing| tj_lookup_wanted(&cache, lyrics, tj_timing, true, "remote", "h");

        assert!(wanted(true, true));
        assert!(!wanted(false, true), "transcription needs no lyric timing");
        assert!(!wanted(true, false), "TJ timing off in the settings");
        assert!(
            !tj_lookup_wanted(&cache, true, true, false, "remote", "h"),
            "no language for the lyrics: the analyzer would leave the video unused"
        );
        let files = |dir: &Path| std::fs::read_dir(dir).map(|d| d.count()).unwrap_or(0);
        assert_eq!(
            files(&dir),
            0,
            "turning it off leaves no marker or download"
        );

        // Realign with AI (under either hash, the song may have been rekeyed).
        set_tj_allowed(&dir, "h", false);
        assert!(!wanted(true, true));
        set_tj_allowed(&dir, "h", true);
        set_tj_allowed(&dir, "remote", false);
        assert!(!wanted(true, true));
        // Realign with TJ, after "not found" was remembered.
        std::fs::write(dir.join("remote_tj.none"), "a\nt\n").expect("marker");
        set_tj_allowed(&dir, "remote", true);
        assert!(wanted(true, true));

        // Already analyzed: the analyzer skips it, so no lookup either.
        std::fs::write(cache.transcript_path("h"), "{}").expect("transcript");
        assert!(!wanted(true, true));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn provided_lrc_without_its_stems_pass_gets_one_on_the_next_analysis() {
        let dir = std::env::temp_dir().join(format!(
            "ng-lrc-stems-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let cache = CacheDir { path: dir.clone() };
        let write = |hash: &str, json: &str| {
            std::fs::write(cache.transcript_path(hash), json).expect("transcript");
        };
        assert!(
            !lrc_awaiting_stems(&cache, false, "h", "h"),
            "no transcript"
        );

        // provide_lrc with stems, then the pass was cancelled or the app closed.
        write(
            "h",
            r#"{"source":"lrc","no_stems":false,"key":null,"segments":[]}"#,
        );
        assert!(lrc_awaiting_stems(&cache, false, "h", "h"));
        assert!(!lrc_awaiting_stems(&cache, true, "h", "h"), "already ready");
        // A remote song not rekeyed yet keeps it under its placeholder hash.
        assert!(lrc_awaiting_stems(&cache, false, "h", "content"));

        // Played over the original mix, or analyzed lyrics: nothing to separate.
        write("h", r#"{"source":"lrc","no_stems":true,"segments":[]}"#);
        assert!(!lrc_awaiting_stems(&cache, false, "h", "h"));
        write("h", r#"{"source":"lyrics","timing":"tj","segments":[]}"#);
        assert!(!lrc_awaiting_stems(&cache, false, "h", "h"));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_retiming_that_writes_no_transcript_keeps_the_previous_timing() {
        let dir = std::env::temp_dir().join(format!(
            "ng-retime-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let cache = CacheDir { path: dir.clone() };
        std::fs::write(cache.instrumental_path("h"), b"i").expect("stem");
        std::fs::write(cache.vocals_path("h"), b"v").expect("stem");
        let old = r#"{"source":"lyrics","timing":"tj","segments":[]}"#;
        std::fs::write(cache.transcript_path("h"), old).expect("transcript");

        // Set aside: the analyzer sees no transcript and times the song again.
        set_transcript_aside(&cache, "h");
        assert!(!cache.transcript_path("h").exists());
        // A second request before the first ran keeps the good copy.
        set_transcript_aside(&cache, "h");
        assert!(cache.previous_transcript_path("h").is_file());

        // The re-timing failed or was cancelled: the old timing comes back.
        assert!(put_back_set_aside_transcript(&cache, "h", false));
        assert_eq!(
            std::fs::read_to_string(cache.transcript_path("h")).expect("transcript"),
            old
        );
        assert!(!cache.previous_transcript_path("h").exists());

        // Cancelled just after its new transcript was written: the old timing
        // comes back all the same, or the song would stay unplayable.
        set_transcript_aside(&cache, "h");
        std::fs::write(cache.transcript_path("h"), "{}").expect("new transcript");
        assert!(put_back_set_aside_transcript(&cache, "h", false));
        assert_eq!(
            std::fs::read_to_string(cache.transcript_path("h")).expect("transcript"),
            old
        );

        // The re-timing finished: its new transcript stays.
        set_transcript_aside(&cache, "h");
        std::fs::write(cache.transcript_path("h"), "{}").expect("new transcript");
        assert!(!put_back_set_aside_transcript(&cache, "h", true));
        assert_eq!(
            std::fs::read_to_string(cache.transcript_path("h")).expect("transcript"),
            "{}"
        );
        assert!(!cache.previous_transcript_path("h").exists());

        // A transcript that is not playable (no stems) is not kept.
        std::fs::write(cache.transcript_path("x"), old).expect("transcript");
        set_transcript_aside(&cache, "x");
        assert!(!cache.transcript_path("x").exists());
        assert!(!cache.previous_transcript_path("x").exists());

        // Clearing the song's cache takes the set-aside copy too.
        set_transcript_aside(&cache, "h");
        cache.delete_song_cache("h");
        assert!(!cache.previous_transcript_path("h").exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_refetch_that_finds_no_lyrics_keeps_the_ones_the_song_had() {
        let dir = std::env::temp_dir().join(format!(
            "ng-refetch-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let cache = CacheDir { path: dir.clone() };
        std::fs::write(cache.instrumental_path("h"), b"i").expect("stem");
        std::fs::write(cache.vocals_path("h"), b"v").expect("stem");
        let aligned = r#"{"source":"lyrics","segments":[]}"#;
        let heard = r#"{"source":"generated","segments":[]}"#;
        let typed = r#"{"lines":["a"],"windows":null}"#;
        let read = |path: PathBuf| std::fs::read_to_string(path).ok();
        let start = |transcript: &str| {
            std::fs::write(cache.transcript_path("h"), transcript).expect("transcript");
            std::fs::write(cache.lyrics_path("h"), typed).expect("lyrics");
            set_transcript_aside(&cache, "h");
            set_lyrics_aside(&cache, "h");
            assert!(!cache.lyrics_path("h").exists(), "looked up anew");
        };

        // Nothing found: what speech recognition heard does not replace them.
        start(aligned);
        assert!(refetch_would_lose_lyrics(&cache, "h", None));
        std::fs::write(cache.transcript_path("h"), heard).expect("transcript");
        assert!(refetch_found_no_lyrics(&cache, "h", None));
        assert!(put_back_set_aside_transcript(&cache, "h", false));
        assert_eq!(read(cache.transcript_path("h")).as_deref(), Some(aligned));
        assert_eq!(read(cache.lyrics_path("h")).as_deref(), Some(typed));
        assert!(!cache.previous_lyrics_path("h").exists());

        // A second request before the first ran keeps the good copy.
        start(aligned);
        set_lyrics_aside(&cache, "h");
        assert_eq!(
            read(cache.previous_lyrics_path("h")).as_deref(),
            Some(typed)
        );

        // New lyrics found, then cancelled: the old lyrics fit the old timing.
        std::fs::write(cache.lyrics_path("h"), r#"{"lines":["b"]}"#).expect("lyrics");
        assert!(put_back_set_aside_transcript(&cache, "h", false));
        assert_eq!(read(cache.lyrics_path("h")).as_deref(), Some(typed));

        // New lyrics aligned: they stay.
        start(aligned);
        std::fs::write(cache.lyrics_path("h"), r#"{"lines":["b"]}"#).expect("lyrics");
        std::fs::write(cache.transcript_path("h"), aligned).expect("transcript");
        assert!(!refetch_found_no_lyrics(&cache, "h", None));
        assert!(!put_back_set_aside_transcript(&cache, "h", true));
        assert_eq!(
            read(cache.lyrics_path("h")).as_deref(),
            Some(r#"{"lines":["b"]}"#)
        );
        assert!(!cache.previous_lyrics_path("h").exists());

        // Timing from provided LRC has no lyrics file; it is kept the same way.
        let _ = std::fs::remove_file(cache.lyrics_path("h"));
        std::fs::write(
            cache.transcript_path("h"),
            r#"{"source":"lrc","segments":[]}"#,
        )
        .expect("transcript");
        set_transcript_aside(&cache, "h");
        set_lyrics_aside(&cache, "h");
        assert!(refetch_would_lose_lyrics(&cache, "h", None));
        assert!(put_back_set_aside_transcript(&cache, "h", false));

        // A song that never had lyrics is transcribed again as before.
        std::fs::write(cache.transcript_path("h"), heard).expect("transcript");
        set_transcript_aside(&cache, "h");
        set_lyrics_aside(&cache, "h");
        assert!(!refetch_would_lose_lyrics(&cache, "h", None));
        std::fs::write(cache.transcript_path("h"), heard).expect("transcript");
        assert!(!refetch_found_no_lyrics(&cache, "h", None));
        let _ = put_back_set_aside_transcript(&cache, "h", true);

        // Lyrics typed for a song that has no timing yet come back as well,
        // and clearing the song's cache takes the set-aside copy too.
        let _ = std::fs::remove_file(cache.transcript_path("h"));
        std::fs::write(cache.lyrics_path("h"), typed).expect("lyrics");
        set_lyrics_aside(&cache, "h");
        assert!(refetch_would_lose_lyrics(&cache, "h", None));
        assert!(!put_back_set_aside_transcript(&cache, "h", false));
        assert_eq!(read(cache.lyrics_path("h")).as_deref(), Some(typed));
        // What speech recognition heard instead goes, or the next analysis
        // would take the song for done without timing these lyrics.
        set_lyrics_aside(&cache, "h");
        std::fs::write(cache.transcript_path("h"), heard).expect("transcript");
        assert!(!put_back_set_aside_transcript(&cache, "h", false));
        assert!(!cache.transcript_path("h").exists());

        // The song counts as analyzed but has no new transcript: a power cut
        // lost the last changes to `songs.db`, not that the files were moved.
        start(aligned);
        assert!(put_back_set_aside_transcript(&cache, "h", true));
        assert_eq!(read(cache.transcript_path("h")).as_deref(), Some(aligned));
        assert_eq!(read(cache.lyrics_path("h")).as_deref(), Some(typed));

        set_lyrics_aside(&cache, "h");
        cache.delete_song_cache("h");
        assert!(!cache.previous_lyrics_path("h").exists());

        // Lyrics that are not in the language the user chose are what
        // "change language" is there to replace.
        std::fs::write(
            cache.previous_lyrics_path("h"),
            r#"{"lines":["wrong words for this song","in another language"],"windows":null}"#,
        )
        .expect("lyrics");
        std::fs::write(cache.transcript_path("h"), heard).expect("transcript");
        for (language, kept) in [(None, true), (Some("en"), true), (Some("ko"), false)] {
            assert_eq!(refetch_would_lose_lyrics(&cache, "h", language), kept);
            assert_eq!(refetch_found_no_lyrics(&cache, "h", language), kept);
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn tj_video_left_unused_is_read_from_the_transcript_and_cleaned_up() {
        let dir = std::env::temp_dir().join(format!(
            "ng-tj-unused-{}-{:08x}",
            std::process::id(),
            rand::random::<u32>()
        ));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let cache = CacheDir { path: dir.clone() };
        assert_eq!(tj_unused_reason(&cache, "h"), None, "no transcript");
        std::fs::write(cache.transcript_path("h"), r#"{"timing":"tj"}"#).expect("transcript");
        assert_eq!(tj_unused_reason(&cache, "h"), None, "read from the video");
        std::fs::write(
            cache.transcript_path("h"),
            r#"{"timing":"ai","tj_unused":"TjTranscriptError: no wipe"}"#,
        )
        .expect("transcript");
        assert_eq!(
            tj_unused_reason(&cache, "h").as_deref(),
            Some("TjTranscriptError: no wipe")
        );

        // However the analysis ends, its downloaded TJ video goes.
        let video = dir.join("h_tj.mp4");
        std::fs::write(&video, b"mp4").expect("video");
        drop(TjVideoCleanup {
            cache_dir: &dir,
            hash: "h",
        });
        assert!(!video.exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn closed_connection_after_cancel_is_a_cancel() {
        // The cancel shuts the socket down while the request runs.
        let calls = Cell::new(0);
        let cancelled_after_first_check = || {
            calls.set(calls.get() + 1);
            calls.get() > 1
        };
        let result = monitor_events(
            &mut events(""),
            NO_PROGRESS_LIMIT,
            cancelled_after_first_check,
            |_| {},
        );
        assert!(matches!(result, Ok(SongResult::Cancelled)));
    }

    struct BrokenSocket;

    impl Read for BrokenSocket {
        fn read(&mut self, _: &mut [u8]) -> std::io::Result<usize> {
            Err(std::io::ErrorKind::ConnectionAborted.into())
        }
    }

    #[test]
    fn broken_socket_after_cancel_is_a_cancel() {
        let calls = Cell::new(0);
        let cancelled_after_first_check = || {
            calls.set(calls.get() + 1);
            calls.get() > 1
        };
        let result = monitor_events(
            &mut BufReader::new(BrokenSocket),
            NO_PROGRESS_LIMIT,
            cancelled_after_first_check,
            |_| {},
        );
        assert!(matches!(result, Ok(SongResult::Cancelled)));
    }

    #[test]
    fn closed_connection_without_cancel_is_an_error() {
        let result = monitor_events(&mut events(""), NO_PROGRESS_LIMIT, || false, |_| {});
        assert!(result.is_err());
        let result = monitor_events(
            &mut BufReader::new(BrokenSocket),
            NO_PROGRESS_LIMIT,
            || false,
            |_| {},
        );
        assert!(result.is_err());
    }

    #[test]
    fn panic_in_a_song_is_caught_with_its_message() {
        assert_eq!(run_guarded(|| {}), Ok(()));
        let result = run_guarded(|| panic!("byte index 3 is not a char boundary"));
        assert_eq!(
            result,
            Err("byte index 3 is not a char boundary".to_string())
        );
    }

    #[test]
    fn poisoned_lock_is_not_reported_as_busy() {
        let mutex = Arc::new(Mutex::new(1));
        let poisoner = Arc::clone(&mutex);
        let _ = std::thread::spawn(move || {
            let _guard = poisoner.lock();
            panic!("poison");
        })
        .join();
        assert!(mutex.is_poisoned());
        assert_eq!(try_lock_unpoisoned(&mutex).map(|guard| *guard), Some(1));

        let held = mutex.lock().unwrap_or_else(PoisonError::into_inner);
        assert!(try_lock_unpoisoned(&mutex).is_none());
        drop(held);
    }

    #[test]
    fn heartbeats_without_progress_past_the_limit_are_a_hang() {
        let beat = "{\"type\":\"progress\",\"pct\":15,\"msg\":\"\"}\n";
        let step = "{\"type\":\"progress\",\"pct\":15,\"msg\":\"Separating\"}\n";
        let done = "{\"type\":\"done\"}\n";
        let hung = [step, beat, beat, beat, done].concat();
        match monitor_events(&mut events(&hung), 3, || false, |_| {}) {
            Ok(SongResult::Stalled(msg)) => assert!(msg.contains("6 minutes at 15%")),
            _ => panic!("a hang behind heartbeats was not detected"),
        }

        // Real progress starts the count anew.
        let slow = [step, beat, beat, step, beat, beat, done].concat();
        let result = monitor_events(&mut events(&slow), 3, || false, |_| {});
        assert!(matches!(result, Ok(SongResult::Done)));
    }

    const READY: &str = "{\"event\":\"ready\",\"port\":4242,\"token\":\"t\"}\n";

    #[test]
    fn handshake_arrives_through_the_waiting_reader() {
        let reader = Cursor::new(format!("loading torch\n{READY}late log\n").into_bytes());
        let handshake = wait_for_ready_handshake(reader, Duration::from_secs(5), &|| false);
        assert_eq!(handshake.ok().map(|h| h.port), Some(4242));
    }

    #[test]
    fn hung_analyzer_start_times_out() {
        // The write end stays open and silent, like a Python stuck in import.
        let (reader, writer) = std::io::pipe().expect("pipe");
        let started = Instant::now();
        let result =
            wait_for_ready_handshake(BufReader::new(reader), Duration::from_millis(300), &|| {
                false
            });
        assert!(result.is_err());
        assert!(started.elapsed() < Duration::from_secs(5));
        drop(writer);
    }

    #[test]
    fn the_worker_waits_out_setup_and_stops_on_cancel() {
        use std::sync::atomic::AtomicU32;

        // Setup "runs" for the first three polls: the wait lasts until then.
        let polls = AtomicU32::new(0);
        wait_while(
            || polls.fetch_add(1, Ordering::SeqCst) < 3,
            || false,
            Duration::from_millis(1),
        );
        assert_eq!(polls.load(Ordering::SeqCst), 4);

        // A cancel ends the wait even while setup still runs.
        let started = Instant::now();
        wait_while(|| true, || true, Duration::from_secs(60));
        assert!(started.elapsed() < Duration::from_secs(5));
    }

    #[test]
    fn cancel_interrupts_a_slow_start() {
        let (reader, writer) = std::io::pipe().expect("pipe");
        let started = Instant::now();
        let result =
            wait_for_ready_handshake(BufReader::new(reader), Duration::from_secs(300), &|| true);
        assert!(result.is_err());
        assert!(started.elapsed() < Duration::from_secs(5));
        drop(writer);
    }

    #[test]
    fn analyzer_exiting_before_ready_is_an_error() {
        let result = wait_for_ready_handshake(
            Cursor::new(b"Traceback\n".to_vec()),
            Duration::from_secs(5),
            &|| false,
        );
        assert!(result.is_err());
    }
}
