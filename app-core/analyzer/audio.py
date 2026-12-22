"""Audio analysis utilities: vocal region detection, silence splitting, normalization."""

import errno
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time

import numpy as np

MAX_FFMPEG_STDERR_CHARS = 1500


def run_ffmpeg(args, what):
    """Run ffmpeg and raise with its stderr so the failure reaches the analysis log."""
    proc = subprocess.run(
        [os.environ.get("FFMPEG_PATH", "ffmpeg"), "-v", "error", *args],
        capture_output=True,
        # ffmpeg writes UTF-8 (file names included). Without an explicit
        # codec Python decodes with the locale's (cp949 on Korean Windows), so a
        # Korean file name in the error turned the real failure into a
        # UnicodeDecodeError.
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip()[-MAX_FFMPEG_STDERR_CHARS:]
        raise RuntimeError(
            f"{what} failed (ffmpeg exit {proc.returncode})" + (f":\n{detail}" if detail else "")
        )


def replace_file(src, dest, attempts: int = 20, delay: float = 0.25) -> None:
    """``os.replace`` that waits out a short-lived lock on the target.

    On Windows replacing a file fails with PermissionError while another
    process has it open (the app reading the previous transcript, an antivirus
    scan of a new file); those locks clear within moments.
    """
    for attempt in range(attempts):
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def _remove_quietly(path) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def finite_json(obj):
    """``obj`` with every NaN/Infinity float replaced by ``None``.

    Python writes them as bare ``NaN``/``Infinity``, which is not JSON: the
    app (serde_json) could not read such a transcript at all.
    """
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: finite_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [finite_json(v) for v in obj]
    return obj


def write_json_atomic(path, obj) -> None:
    """Write ``obj`` as JSON so ``path`` is either the old file or the whole new one.

    A plain write cut short (power lost in the car, the process killed) left a
    truncated file that still counted as a finished analysis. NaN/Infinity
    are written as ``null`` (see :func:`finite_json`).
    """
    part = f"{path}.part"
    try:
        with open(part, "w", encoding="utf-8") as f:
            json.dump(finite_json(obj), f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        replace_file(part, path)
    except BaseException:
        _remove_quietly(part)
        raise


def _flush_to_disk(path) -> None:
    """Put ``path``'s contents on disk before it is renamed: a power cut after
    the rename could otherwise leave the final name on a zero-filled file.
    A file held for a moment is only renamed, as before."""
    try:
        with open(path, "r+b") as f:
            os.fsync(f.fileno())
    except OSError:
        pass


def run_ffmpeg_atomic(args, dest, what, fmt) -> None:
    """Run ffmpeg writing ``dest`` (muxer ``fmt``) only once the output is complete.

    ffmpeg writes to ``dest.part`` first, so an interrupted run never leaves a
    half-written file under the final name for later runs to treat as done.
    """
    part = f"{dest}.part"
    try:
        run_ffmpeg([*args, "-f", fmt, part], what)
        _flush_to_disk(part)
        replace_file(part, dest)
    except BaseException:
        _remove_quietly(part)
        raise


STEM_WAV_BYTES_PER_SEC = 44100 * 2 * 2
"""Stem separation's WAVs (decoded input, vocals, instrumental): 44.1 kHz stereo 16-bit."""
STEM_MP3_BYTES_PER_SEC = 40_000
"""An upper bound for the MP3 stems (320 kbps; ``-q:a 2`` writes about 190)."""
STEM_SPACE_MARGIN = 64 * 1024 * 1024
ASSUMED_SONG_SECS = 300.0
"""Song length to plan for when ffmpeg cannot tell it."""
_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


class NotEnoughDiskSpace(OSError):
    """Too little free space to start a step; the message is for the user."""

    def __init__(self, message):
        super().__init__(errno.ENOSPC, message)

    def __str__(self):
        return self.strerror


def audio_duration_secs(path):
    """Length of ``path`` in seconds from ffmpeg's header dump, or ``None``."""
    try:
        proc = subprocess.run(
            [os.environ.get("FFMPEG_PATH", "ffmpeg"), "-hide_banner", "-nostdin", "-i", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    m = _DURATION_RE.search(proc.stderr or "")
    if not m:
        return None
    secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return secs if secs > 0 else None


def _same_volume(a, b) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def check_stem_space(audio_path, temp_dir, output_dir, duration=None, disk_usage=None, max_secs=None):
    """Raise :class:`NotEnoughDiskSpace` when stem separation cannot fit.

    Separation decodes the song and writes both stems as WAV in ``temp_dir``,
    then encodes them as MP3 into ``output_dir``. On a nearly full drive it
    failed only after many minutes of CPU work, with a bare traceback. A
    drive whose free space cannot be read is not checked.

    ``max_secs`` is the most audio separation decodes (it stops there and
    refuses a longer song as too long). A length past it, whether a
    recording hours long or a header estimate far off (a VBR MP3 without a
    Xing header), must not ask for gigabytes that are never written.
    """
    disk_usage = disk_usage or shutil.disk_usage
    secs = duration or audio_duration_secs(audio_path) or ASSUMED_SONG_SECS
    if max_secs:
        secs = min(secs, max_secs)
    need_temp = int(3 * secs * STEM_WAV_BYTES_PER_SEC) + STEM_SPACE_MARGIN
    need_out = int(2 * secs * STEM_MP3_BYTES_PER_SEC) + STEM_SPACE_MARGIN // 4
    if _same_volume(temp_dir, output_dir):
        needs = [(output_dir, need_temp + need_out)]
    else:
        needs = [(temp_dir, need_temp), (output_dir, need_out)]
    for where, need in needs:
        try:
            free = disk_usage(where).free
        except OSError:
            continue
        if free >= need:
            continue
        drive = os.path.splitdrive(os.path.abspath(where))[0] or where
        need_mb, free_mb = -(-need // 2**20), free // 2**20
        raise NotEnoughDiskSpace(
            f"Not enough free disk space to separate this song: about {need_mb} MB is needed "
            f"on {drive}, but only {free_mb} MB is free. Free up space and analyze it again. / "
            f"디스크 공간이 부족해 이 곡의 음원을 분리하지 못했어요: {drive}에 약 {need_mb} MB가 "
            f"필요한데 {free_mb} MB만 남아 있어요. 공간을 비운 뒤 다시 분석해 주세요."
        )


_DISK_FULL_WINERRORS = frozenset({39, 112})  # ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL
_DISK_FULL_PATTERNS = (
    "no space left on device",  # ENOSPC, ffmpeg's av_strerror
    "not enough space on the disk",  # Windows' text for ERROR_DISK_FULL
    "디스크 공간이 부족",  # the same on Korean Windows
    "disk full",
)


def is_disk_full_error(err) -> bool:
    """Whether ``err`` (or an exception it was raised from) is a full drive."""
    seen = set()
    while err is not None and id(err) not in seen:
        seen.add(id(err))
        if isinstance(err, OSError) and (
            err.errno == errno.ENOSPC or getattr(err, "winerror", None) in _DISK_FULL_WINERRORS
        ):
            return True
        if any(p in str(err).lower() for p in _DISK_FULL_PATTERNS):
            return True
        err = err.__cause__ or err.__context__
    return False


ANALYZER_TEMP_PREFIXES = ("nightingale_", "nightingale_parakeet_")
"""``tempfile.TemporaryDirectory`` prefixes of the analyzer's work folders."""

STALE_TEMP_SECONDS = 3 * 3600
_TEMP_NAME_TAIL = re.compile(r"[a-z0-9_]{8}")


def sweep_stale_temp_dirs(prefixes=ANALYZER_TEMP_PREFIXES, max_age=STALE_TEMP_SECONDS,
                          root=None, now=None) -> int:
    """Delete our own temp work folders that a killed run left behind.

    Cancelling an analysis ends the process without running its cleanup, and
    each such folder holds hundreds of MB of decoded WAV stems. Only folders
    named exactly like ``TemporaryDirectory(prefix=...)`` makes them and untouched
    for ``max_age`` seconds are removed. Returns how many were removed.
    """
    root = root or tempfile.gettempdir()
    now = time.time() if now is None else now
    removed = 0
    try:
        entries = list(os.scandir(root))
    except OSError:
        return 0
    for entry in entries:
        if not any(
            entry.name.startswith(prefix) and _TEMP_NAME_TAIL.fullmatch(entry.name[len(prefix):])
            for prefix in prefixes
        ):
            continue
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            if now - entry.stat(follow_symlinks=False).st_mtime < max_age:
                continue
        except OSError:
            continue
        shutil.rmtree(entry.path, ignore_errors=True)
        if not os.path.exists(entry.path):
            removed += 1
    if removed:
        print(f"[nightingale:LOG] Removed {removed} leftover temp folder(s) from {root}", flush=True)
    return removed


ALIGNMENT_SAMPLE_RATE = 16000
"""The sample rate (Hz) the analyzer's alignment side runs at throughout --
transcription, forced alignment, language detection, and pause/vocal-region
detection. Matches ``whisperx.audio.SAMPLE_RATE``, which ``whisperx.load_audio``
always resamples to regardless of a song's source rate. Stem separation is a
separate concern with its own rate (see ``stems.py``); it has no reason to
share this constant.
"""

DEFAULT_VOCAL_THRESHOLD_PCT = 0.15
_vocal_threshold_pct = DEFAULT_VOCAL_THRESHOLD_PCT


def set_vocal_threshold_pct(pct) -> None:
    """Set the RMS threshold (fraction of peak) used to detect the vocal region.

    Lower values keep more quiet audio at the song's edges (less aggressive
    trimming); higher values trim harder. Invalid/None values are ignored so the
    default stays in effect.
    """
    global _vocal_threshold_pct
    if pct is None:
        return
    try:
        pct = float(pct)
    except (TypeError, ValueError):
        return
    _vocal_threshold_pct = min(max(pct, 0.0), 1.0)


def get_vocal_threshold_pct() -> float:
    return _vocal_threshold_pct


def _windowed_rms(audio, sr: int, win_secs: float) -> list[float]:
    """RMS (root-mean-square) energy for each non-overlapping ``win_secs`` window
    across the song. Used as an indication for "loudness" which can detect pauses
    """
    window_samples = int(win_secs * sr)
    return [
        float(np.sqrt(np.mean(audio[start_idx : start_idx + window_samples] ** 2)))
        for start_idx in range(0, len(audio), window_samples)
    ]


SILENT_GAP_SECONDS = 3.0
"""A pause in the vocal stem at least this long is an interlude, not a breath."""


def detect_vocal_region(audio, sr: int = ALIGNMENT_SAMPLE_RATE, win_secs: float = 0.5,
                        threshold_pct=None, min_consecutive: int = 4,
                        padding: float = 1.0) -> tuple[float, float]:
    """Detect where vocals start and end using RMS energy analysis.

    From the first to the last sustained singing, and the short phrases around
    it that no silent gap cuts off ("사랑해", a breath, the rest of the line).
    Returns (vocal_start, vocal_end) in seconds. When ``threshold_pct`` is
    ``None`` the module-level configurable threshold is used.
    """
    if threshold_pct is None:
        threshold_pct = _vocal_threshold_pct
    rms_values = _windowed_rms(audio, sr, win_secs)

    duration_secs = len(audio) / sr

    if not rms_values:
        return 0.0, duration_secs

    peak_rms = max(rms_values)
    threshold = peak_rms * threshold_pct
    active = [rms >= threshold for rms in rms_values]
    active_count = sum(active)
    print(f"[nightingale:LOG] Vocal detection: peak_rms={peak_rms:.5f}, threshold({threshold_pct*100:.0f}%)={threshold:.5f}, windows={len(rms_values)}, active={active_count}", flush=True)

    top_windows = sorted(enumerate(rms_values), key=lambda x: x[1], reverse=True)[:10]
    for rank, (idx, rms) in enumerate(top_windows):
        t = idx * win_secs
        print(f"[nightingale:LOG]   RMS top {rank+1}: t={t:.1f}s rms={rms:.5f} {'<<ACTIVE>>' if active[idx] else ''}", flush=True)

    vocal_start_win = 0
    for i in range(len(active) - min_consecutive + 1):
        if all(active[i : i + min_consecutive]):
            vocal_start_win = i
            break

    vocal_end_win = len(rms_values) - 1
    for i in range(len(active) - 1, min_consecutive - 2, -1):
        start_check = max(i - min_consecutive + 1, 0)
        if all(active[start_check : start_check + min_consecutive]):
            vocal_end_win = i
            break

    vocal_start_win = _reach_out(active, vocal_start_win, -1, int(SILENT_GAP_SECONDS / win_secs))
    vocal_end_win = _reach_out(active, vocal_end_win, 1, int(SILENT_GAP_SECONDS / win_secs))

    vocal_start = vocal_start_win * win_secs
    vocal_end = min((vocal_end_win + 1) * win_secs, duration_secs)
    print(f"[nightingale:LOG] Sustained activity (>={min_consecutive} consecutive): first at win={vocal_start_win} ({vocal_start:.1f}s), last at win={vocal_end_win} ({vocal_end:.1f}s)", flush=True)

    vocal_start = max(vocal_start - padding, 0.0)
    vocal_end = min(vocal_end + padding, duration_secs)
    print(f"[nightingale:LOG] Vocal region (with {padding}s padding): {vocal_start:.1f}s - {vocal_end:.1f}s (song duration: {duration_secs:.1f}s)", flush=True)

    return vocal_start, vocal_end


def _reach_out(active: list[bool], window: int, step: int, most: int) -> int:
    """The last active window from ``window`` on, going by ``step``, with less
    than ``most`` silent ones in a row on the way."""
    reached = window
    while 0 <= window < len(active) and abs(window - reached) <= most:
        if active[window]:
            reached = window
        window += step
    return reached


def detect_pause_chunks(audio, vocal_start: float, vocal_end: float, sr: int = ALIGNMENT_SAMPLE_RATE,
                        win_secs: float = 0.5, threshold_pct=None,
                        min_pause_secs: float = 0.6) -> list[tuple[float, float]]:
    """Split ``[vocal_start, vocal_end]`` into chunks at detected silence gaps.

    ``sr`` is ``audio``'s sample rate in Hz, used (with ``win_secs``) to turn
    each RMS window into a sample count; it defaults to ``ALIGNMENT_SAMPLE_RATE``, this
    module's own alignment-wide constant (see its definition above).
    ``vocal_start``/``vocal_end`` bound the region to split (seconds, as returned
    by ``detect_vocal_region``) -- only pauses strictly inside that range produce
    a cut.

    Reuses the same windowed-RMS/threshold logic as ``detect_vocal_region``,
    but to find every *internal* run of ``>= min_pause_secs`` consecutive
    low-RMS windows rather than just the first/last active one. Cuts at the
    midpoint of each such run. A song with no internal pause long enough
    returns a single chunk covering the whole vocal region.
    """
    if threshold_pct is None:
        threshold_pct = _vocal_threshold_pct
    rms_values = _windowed_rms(audio, sr, win_secs)
    if not rms_values:
        return [(vocal_start, vocal_end)]

    peak_rms = max(rms_values)
    threshold = peak_rms * threshold_pct
    active = [rms >= threshold for rms in rms_values]
    min_pause_windows = max(1, int(min_pause_secs / win_secs))

    pauses = []
    window_idx, num_windows = 0, len(active)
    while window_idx < num_windows:
        if not active[window_idx]:
            run_end = window_idx
            while run_end < num_windows and not active[run_end]:
                run_end += 1
            if run_end - window_idx >= min_pause_windows:
                pauses.append((window_idx, run_end))
            window_idx = run_end
        else:
            window_idx += 1

    cut_points = sorted(
        cut_time
        for cut_time in (
            ((pause_start + pause_end) / 2) * win_secs for pause_start, pause_end in pauses
        )
        if vocal_start < cut_time < vocal_end
    )
    bounds = [vocal_start, *cut_points, vocal_end]
    chunks = [(bounds[bound_idx], bounds[bound_idx + 1]) for bound_idx in range(len(bounds) - 1)]
    print(
        f"[nightingale:LOG] Pause-detected chunks: {len(chunks)} chunk(s), "
        f"max={max(e - s for s, e in chunks):.1f}s",
        flush=True,
    )
    return chunks


def silent_gaps(audio, sr: int = ALIGNMENT_SAMPLE_RATE, win_secs: float = 0.5,
                min_gap_secs: float = SILENT_GAP_SECONDS, threshold_pct=None) -> list[tuple[float, float]]:
    """Return ``(start, end)`` seconds of stretches of at least ``min_gap_secs``
    where the vocal stem's RMS stays under the vocal-detection threshold."""
    if threshold_pct is None:
        threshold_pct = _vocal_threshold_pct
    window_samples = int(win_secs * sr)
    rms_values = [
        float(np.sqrt(np.mean(audio[i : i + window_samples] ** 2)))
        for i in range(0, len(audio), window_samples)
    ]
    if not rms_values:
        return []

    threshold = max(rms_values) * threshold_pct
    gaps: list[tuple[float, float]] = []
    run_start = None
    for i, rms in enumerate(rms_values + [threshold]):
        if rms < threshold:
            if run_start is None:
                run_start = i
            continue
        if run_start is not None and (i - run_start) * win_secs >= min_gap_secs:
            gaps.append((run_start * win_secs, min(i * win_secs, len(audio) / sr)))
        run_start = None
    return gaps


VOICE_HOP_SECONDS = 0.02
"""Frame length (s) of :func:`vocal_activity`, fine enough to place a word's
sung edges within a frame or two."""


def vocal_activity(audio, sr: int = ALIGNMENT_SAMPLE_RATE, hop_secs: float = VOICE_HOP_SECONDS,
                   threshold_pct=None, sensitivity: float = 3.0):
    """Per-frame "is the singer sounding" flags for the vocal stem.

    The threshold is the vocal-detection one (a share of the loudest 0.5 s
    window, see :func:`silent_gaps`) divided by ``sensitivity``: a single word's
    tail is quieter than the loudest half-second of the song, and the stem's
    leftover bleed sits far below either. Returns a bool numpy array, one entry
    per ``hop_secs`` frame.
    """
    if threshold_pct is None:
        threshold_pct = _vocal_threshold_pct
    samples = np.asarray(audio, dtype=np.float64)
    hop = max(1, int(hop_secs * sr))
    frames = len(samples) // hop
    if frames == 0:
        return np.zeros(0, dtype=bool)
    framed = samples[: frames * hop].reshape(frames, hop)
    rms = np.sqrt(np.mean(framed ** 2, axis=1))
    window = max(1, int(0.5 * sr) // hop)
    usable = (frames // window) * window
    if usable:
        peak = float(np.sqrt(np.mean(rms[:usable].reshape(-1, window) ** 2, axis=1)).max())
    else:
        peak = float(np.sqrt(np.mean(rms ** 2)))
    if peak <= 0:
        return np.zeros(frames, dtype=bool)
    return rms >= peak * threshold_pct / sensitivity


def highpass_filter(audio, sr: int = ALIGNMENT_SAMPLE_RATE, cutoff_hz: float = 80.0):
    """Apply a simple highpass filter to remove sub-bass rumble from stems."""
    from scipy.signal import butter, sosfilt
    sos = butter(5, cutoff_hz, btype="high", fs=sr, output="sos")
    filtered = sosfilt(sos, audio.astype(np.float64)).astype(audio.dtype)
    print(f"[nightingale:LOG] Applied highpass filter at {cutoff_hz}Hz", flush=True)
    return filtered


def normalize_rms(audio, target_rms: float = 0.1, max_gain: float = 10.0):
    """Boost audio volume to a target RMS level. Returns normalized audio."""
    raw_rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2)))
    if raw_rms > 0:
        gain = min(target_rms / raw_rms, max_gain)
        audio = (audio * gain).astype(audio.dtype)
        print(f"[nightingale:LOG] Normalized vocals: rms {raw_rms:.5f} -> {target_rms} (gain {gain:.2f}x)", flush=True)
    return audio
