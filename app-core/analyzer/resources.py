"""Pick analysis settings that fit the machine's memory and CPU.

The analyzer was tuned for NVIDIA GPUs. On a CPU-only PC with 8 GB of RAM
(e.g. Intel i3-12100, Windows 10, ~4 GB left once Windows and the app's
WebView are running) the GPU-oriented defaults either run out of memory or
take far longer than needed. This module:

- detects total/available RAM and physical/logical cores without third-party
  packages (``psutil`` is used when it happens to be installed);
- maps them to a *tier* (``full`` / ``low`` / ``minimal``) and a
  :class:`ResourceProfile` holding every resource knob the pipeline uses;
- caps thread pools at the physical core count before torch is imported;
- recognises out-of-memory errors from torch, numpy, onnxruntime, ctranslate2
  and Windows (paging file) so the server can retry once with ``minimal``.

GPU machines (``cuda``/``mps``) and CPU machines with >= 15 GB RAM get the
``full`` tier, which keeps every requested setting exactly as before.

Overrides (environment variables, read on every song):
  NIGHTINGALE_RESOURCE_TIER  full | low | minimal (on CPU an out-of-memory
                             retry still drops to minimal)
  NIGHTINGALE_THREADS        compute threads (default: physical cores)

This module must stay free of heavy imports (torch, whisperx...): server.py
calls :func:`configure_thread_env` before torch is loaded.
"""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sys
from contextlib import contextmanager
from dataclasses import dataclass, replace

GIB = 1024 ** 3

TIERS = ("full", "low", "minimal")

# A CPU machine below this much RAM is treated as low-memory. Machines sold as
# 16 GB report ~15.7 GB; 8 GB machines with an iGPU report ~7.7 GB.
LOW_TOTAL_GB = 15.0
# Below this much RAM there is not enough room for the low tier either.
MINIMAL_TOTAL_GB = 6.0
# If less than this is free when a song starts, step one tier down.
LOW_AVAILABLE_GB = 2.5

# Whisper models replaced with large-v3-turbo on low-memory CPU machines.
# CTranslate2 reads the whole float16 model.bin into RAM before converting it
# to int8 (models/model.cc: Model::load reads every variable, then calls
# set_compute_type), so loading large-v3 peaks at ~3.1 GB for the file alone,
# on top of the ~1.6 GB int8 result being built. large-v3-turbo's file is
# ~1.6 GB (4 decoder layers instead of 32) and decodes several times faster.
_LARGE_WHISPER = {"large", "large-v1", "large-v2", "large-v3"}
TURBO_WHISPER = "large-v3-turbo"
# In the low tier, keep a large Whisper model only with this much RAM free:
# the ~3.1 GB load peak plus the analyzer process itself (~1 GB with torch,
# whisperx and the VAD model) and some room for the app and Windows.
LARGE_WHISPER_MIN_AVAILABLE_GB = 6.0
# Most 30 s windows Whisper gets at once on the CPU, and most windows x
# threads. On CPUs with AVX2 but no AVX-512 (most home PCs) MKL keeps about
# 24 KB + 23.4 KB x windows x threads on one thread's stack, and a Windows
# Python thread has 1953 KB: a batch of 16 on 16 threads died with a stack
# overflow (0xC00000FD in ctranslate2.dll). 48 takes about 1.15 MB, and a
# larger batch is no faster on a CPU.
CPU_MAX_BATCH = 4
CPU_MAX_BATCH_THREADS = 48
WHISPERX_DEFAULT_THREADS = 4

# Measured peak RSS of the analyzer process on CPU while separating a song
# (tools/measure_sep.py, low-tier settings).
HTDEMUCS_PEAK_GB = 2.1
ROFORMER_PEAK_GB = 3.3
# Room kept on top of a model's peak for the app, playback and Windows, which
# keep allocating while a song analyzes.
PEAK_MARGIN_GB = 0.5
# In the low tier, run the user's Roformer ("karaoke") separator only with
# this much RAM free when the song starts; otherwise use htdemucs. Paging
# raises no out-of-memory error, so the OOM retry would not catch it: on an
# 8 GB PC playing a song, Windows just pages the player and the UI.
ROFORMER_MIN_AVAILABLE_GB = ROFORMER_PEAK_GB + PEAK_MARGIN_GB
# Longest song (seconds) the low and minimal tiers separate. Separation peaks
# at about one model window (1.4 GB for htdemucs) plus 3-4 MB per second of
# song (2.1 GB for a 4-minute song): about 3.5-4.3 GB at 12 minutes, what an
# 8 GB PC has free, but 5-8.5 GB for a 20-30 minute recording, which pages
# Windows to a standstill without an out-of-memory error. A fixed length, not
# one worked out from the RAM free at the start of each song: that moves by
# a GB or more between songs, so the same song would be refused one time and
# separated the next.
LOW_MEMORY_MAX_SEPARATION_SECS = 12 * 60

# Demucs ``apply_model`` default overlap between its 7.8 s windows.
DEMUCS_OVERLAP = 0.25
# CPU tiers: the stride grows from 5.85 s to 7.02 s, so a 4-minute song runs
# 36 instead of 43 windows (~16% less work, same peak memory). Demucs' own
# README suggests 0.1 for speed; the 0.78 s crossfade still hides the seams.
DEMUCS_OVERLAP_CPU = 0.1

# audio-separator's default mdxc_params; only "overlap" is changed on CPU.
MDXC_DEFAULTS = {
    "segment_size": 256,
    "override_model_segment_size": False,
    "batch_size": 1,
    "overlap": 8,
    "pitch_shift": 0,
}


@dataclass(frozen=True)
class MachineInfo:
    total_gb: float | None
    available_gb: float | None
    physical_cores: int
    logical_cores: int


@dataclass(frozen=True)
class ResourceProfile:
    tier: str
    device: str
    threads: int
    whisper_model: str
    beam_size: int
    batch_size: int
    separator: str
    # Demucs ``apply_model(shifts=...)``. shifts=1 is a single randomly offset
    # pass (no averaging) that pads and copies the whole song; 0 is the same
    # quality with less memory.
    demucs_shifts: int
    # audio-separator MDXC/Roformer overlap: chunks are processed every
    # chunk/overlap samples, so CPU time scales linearly with it. None keeps
    # the library default (8).
    mdxc_overlap: int | None
    # Longest audio (seconds) fed to a wav2vec2 aligner in one forward pass.
    # A whole-song pass on a 4-minute song needs several GB on CPU. None =
    # unlimited (previous behaviour).
    align_chunk_secs: float | None
    # Segments per Qwen forced-aligner forward pass.
    qwen_batch: int
    # Demucs ``apply_model(overlap=...)``: fraction of each 7.8 s window
    # shared with the next; CPU time scales with 1 / (1 - overlap).
    demucs_overlap: float = DEMUCS_OVERLAP
    # Longest song (seconds) stem separation takes on. None keeps the
    # separator's own limit (stems.MAX_SEPARATION_SECONDS).
    max_separation_secs: float | None = None

    def describe(self) -> str:
        return (
            f"tier={self.tier} device={self.device} threads={self.threads} "
            f"model={self.whisper_model} beam={self.beam_size} batch={self.batch_size} "
            f"separator={self.separator} demucs_shifts={self.demucs_shifts} "
            f"mdxc_overlap={self.mdxc_overlap} align_chunk={self.align_chunk_secs} "
            f"qwen_batch={self.qwen_batch}"
        )


# ─── Machine detection ───────────────────────────────────────────────


def _memory_windows() -> tuple[float | None, float | None]:
    import ctypes
    from ctypes import wintypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return None, None
    total = stat.ullTotalPhys / GIB
    avail = stat.ullAvailPhys / GIB
    # The commit limit (RAM + paging file) is what "paging file is too small"
    # errors hit; if it is the tighter bound, report that.
    commit_avail = stat.ullAvailPageFile / GIB
    if commit_avail > 0:
        avail = min(avail, commit_avail)
    return total, avail


def _memory_proc_meminfo(text: str) -> tuple[float | None, float | None]:
    values: dict[str, float] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith(":"):
            try:
                values[parts[0][:-1]] = int(parts[1]) * 1024 / GIB
            except ValueError:
                continue
    total = values.get("MemTotal")
    avail = values.get("MemAvailable")
    if avail is None and "MemFree" in values:
        avail = values["MemFree"] + values.get("Cached", 0.0)
    return total, avail


def detect_memory() -> tuple[float | None, float | None]:
    """Return ``(total_gb, available_gb)``; either may be None if unknown."""
    try:
        import psutil  # optional; not a declared dependency

        vm = psutil.virtual_memory()
        return vm.total / GIB, vm.available / GIB
    except Exception:
        pass
    try:
        if os.name == "nt":
            return _memory_windows()
        if os.path.exists("/proc/meminfo"):
            with open("/proc/meminfo", encoding="ascii", errors="ignore") as f:
                return _memory_proc_meminfo(f.read())
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        return pages * page_size / GIB, None
    except Exception:
        return None, None


def _physical_cores_windows() -> int | None:
    import ctypes
    from ctypes import wintypes

    relation_processor_core = 0
    kernel32 = ctypes.windll.kernel32
    length = wintypes.DWORD(0)
    kernel32.GetLogicalProcessorInformationEx(relation_processor_core, None, ctypes.byref(length))
    if length.value == 0:
        return None
    buf = ctypes.create_string_buffer(length.value)
    if not kernel32.GetLogicalProcessorInformationEx(
        relation_processor_core, buf, ctypes.byref(length),
    ):
        return None
    # Each SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX record starts with
    # Relationship (DWORD) and Size (DWORD); one record per physical core.
    count = 0
    offset = 0
    raw = buf.raw
    while offset + 8 <= length.value:
        size = int.from_bytes(raw[offset + 4:offset + 8], "little")
        if size <= 0:
            break
        count += 1
        offset += size
    return count or None


def _physical_cores_cpuinfo(text: str) -> int | None:
    cores: set[tuple[str, str]] = set()
    physical_id = core_id = None
    for line in text.splitlines() + [""]:
        if not line.strip():
            if core_id is not None:
                cores.add((physical_id or "0", core_id))
            physical_id = core_id = None
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        if key == "physical id":
            physical_id = value.strip()
        elif key == "core id":
            core_id = value.strip()
    return len(cores) or None


def detect_cores() -> tuple[int, int]:
    """Return ``(physical_cores, logical_cores)``."""
    logical = os.cpu_count() or 1
    physical = None
    try:
        import psutil

        physical = psutil.cpu_count(logical=False)
    except Exception:
        pass
    if not physical:
        try:
            if os.name == "nt":
                physical = _physical_cores_windows()
            elif os.path.exists("/proc/cpuinfo"):
                with open("/proc/cpuinfo", encoding="ascii", errors="ignore") as f:
                    physical = _physical_cores_cpuinfo(f.read())
        except Exception:
            physical = None
    if not physical or physical > logical:
        physical = logical
    return physical, logical


def detect_machine() -> MachineInfo:
    total, avail = detect_memory()
    physical, logical = detect_cores()
    return MachineInfo(total, avail, physical, logical)


# ─── Profile selection ───────────────────────────────────────────────


def _env_threads(physical: int) -> int:
    raw = os.environ.get("NIGHTINGALE_THREADS", "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return max(1, physical)


def choose_tier(machine: MachineInfo, device: str, memory_retry: bool = False) -> str:
    override = os.environ.get("NIGHTINGALE_RESOURCE_TIER", "").strip().lower()
    if memory_retry and device not in ("cuda", "mps"):
        # The override picks where a song starts; after running out of memory
        # the retry must still get lighter, or it repeats the same settings.
        return "minimal"
    if override in TIERS:
        return override
    if device in ("cuda", "mps"):
        # GPU machines keep their settings; a CUDA OOM is retried by the app
        # in a fresh process, as before.
        return "full"
    total = machine.total_gb
    if total is None:
        # Unknown memory: be careful rather than crash.
        tier = "low"
    elif total >= LOW_TOTAL_GB:
        tier = "full"
    elif total >= MINIMAL_TOTAL_GB:
        tier = "low"
    else:
        tier = "minimal"
    if machine.available_gb is not None and machine.available_gb < LOW_AVAILABLE_GB:
        tier = TIERS[min(TIERS.index(tier) + 1, len(TIERS) - 1)]
    return tier


def select_profile(
    device: str,
    *,
    model_name: str = "large-v3",
    beam_size: int = 5,
    batch_size: int = 16,
    separator: str = "karaoke",
    memory_retry: bool = False,
    machine: MachineInfo | None = None,
) -> ResourceProfile:
    """Resolve the settings to run with on this machine.

    The ``full`` tier returns the requested settings unchanged.
    """
    machine = machine or detect_machine()
    tier = choose_tier(machine, device, memory_retry)
    threads = _env_threads(machine.physical_cores)
    beam_size = max(1, int(beam_size or 1))
    batch_size = max(1, int(batch_size or 1))

    if tier == "full":
        return ResourceProfile(
            tier=tier, device=device, threads=threads,
            whisper_model=model_name, beam_size=beam_size, batch_size=batch_size,
            separator=separator, demucs_shifts=1, mdxc_overlap=None,
            align_chunk_secs=None, qwen_batch=8,
        )

    if tier == "low":
        # A large Whisper model only loads with room to spare (see
        # LARGE_WHISPER_MIN_AVAILABLE_GB); an 8 GB PC typically has 3-4.5 GB
        # free and gets turbo. Beam > 5 barely helps accuracy and costs decoder
        # time; batching windows adds encoder activations per window.
        whisper = model_name
        if model_name in _LARGE_WHISPER and (
            machine.available_gb is None
            or machine.available_gb < LARGE_WHISPER_MIN_AVAILABLE_GB
        ):
            whisper = TURBO_WHISPER
        if separator == "karaoke" and (
            machine.available_gb is None
            or machine.available_gb < ROFORMER_MIN_AVAILABLE_GB
        ):
            free = (
                f"{machine.available_gb:.1f} GB" if machine.available_gb is not None else "unknown"
            )
            log(
                f"separator karaoke -> demucs: {free} RAM free, the Roformer model "
                f"needs ~{ROFORMER_PEAK_GB} GB (+{PEAK_MARGIN_GB} GB margin)"
            )
            separator = "demucs"
        return ResourceProfile(
            tier=tier, device=device, threads=threads,
            whisper_model=whisper,
            beam_size=min(beam_size, 5),
            batch_size=min(batch_size, 2),
            separator=separator,
            demucs_shifts=0,
            demucs_overlap=DEMUCS_OVERLAP_CPU,
            mdxc_overlap=2,
            align_chunk_secs=30.0,
            qwen_batch=2,
            max_separation_secs=LOW_MEMORY_MAX_SEPARATION_SECS,
        )

    return ResourceProfile(
        tier="minimal", device=device, threads=threads,
        whisper_model=TURBO_WHISPER if model_name in _LARGE_WHISPER else model_name,
        beam_size=min(beam_size, 2),
        batch_size=1,
        # htdemucs peaks ~2.1 GB on CPU; the Roformer karaoke model ~3.3 GB.
        separator="demucs",
        demucs_shifts=0,
        demucs_overlap=DEMUCS_OVERLAP_CPU,
        mdxc_overlap=2,
        align_chunk_secs=20.0,
        qwen_batch=1,
        max_separation_secs=LOW_MEMORY_MAX_SEPARATION_SECS,
    )


_active: ResourceProfile | None = None


def set_active_profile(profile: ResourceProfile | None) -> None:
    global _active
    _active = profile


def active_profile() -> ResourceProfile | None:
    return _active


@contextmanager
def using_profile(profile: ResourceProfile):
    previous = _active
    set_active_profile(profile)
    try:
        yield profile
    finally:
        set_active_profile(previous)


def low_memory() -> bool:
    """Whether the song runs with less than the ``full`` tier's settings."""
    return _active is not None and _active.tier != "full"


def align_chunk_secs() -> float | None:
    return _active.align_chunk_secs if _active else None


def demucs_shifts() -> int:
    return _active.demucs_shifts if _active else 1


def demucs_overlap() -> float:
    return _active.demucs_overlap if _active else DEMUCS_OVERLAP


def max_separation_secs() -> float | None:
    return _active.max_separation_secs if _active else None


def mdxc_params(defaults: dict | None = None) -> dict | None:
    """Full ``mdxc_params`` dict for audio-separator, or None for its defaults.

    audio-separator uses the dict as given (no merge with its own defaults),
    so pass the installed ``Separator``'s default as ``defaults``: only the
    overlap changes and keys added by newer versions are kept.
    """
    if not _active or _active.mdxc_overlap is None:
        return None
    base = defaults if isinstance(defaults, dict) and defaults else MDXC_DEFAULTS
    return {**MDXC_DEFAULTS, **base, "overlap": _active.mdxc_overlap}


def qwen_batch(default: int) -> int:
    return _active.qwen_batch if _active else default


def whisper_threads() -> int | None:
    return _active.threads if _active else None


def cpu_whisper_batch(requested: int) -> int:
    """``requested``, or the largest batch Whisper can run on these CPU threads."""
    threads = whisper_threads() or WHISPERX_DEFAULT_THREADS
    most = max(1, min(CPU_MAX_BATCH, CPU_MAX_BATCH_THREADS // threads))
    if requested <= most:
        return requested
    log(f"batch {requested} -> {most}: the most Whisper gets at once on {threads} CPU threads")
    return most


# ─── Threads / process setup ─────────────────────────────────────────

_THREAD_VARS = ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS")


def configure_thread_env(threads: int | None = None) -> int:
    """Cap BLAS/OpenMP pools at the physical core count. Call before importing torch.

    Hyper-threads share one core's AVX2 FMA units, so GEMM/conv-bound work in
    oneDNN/MKL/CTranslate2/onnxruntime gains little from them and the extra
    OpenMP threads add barrier stalls and starve the UI and audio playback.
    Values already set by the user are kept.
    """
    if threads is None:
        threads = _env_threads(detect_cores()[0])
    for var in _THREAD_VARS:
        os.environ.setdefault(var, str(threads))
    return threads


PUNKT_TAB_MISSING = (
    "Could not get NLTK's punkt_tab sentence data, which word alignment needs "
    "(it is downloaded once, from GitHub). Check the internet connection and "
    "analyze the song again."
)


def ensure_punkt_tab() -> None:
    """Make sure NLTK's ``punkt_tab`` data is installed before alignment.

    whisperx (and ``ctc_align``) load it for every alignment and, when it is
    missing, quietly try to download it in the middle of the song; a failed
    download (no connection on a phone hotspot) then failed the song with a
    bare ``LookupError``. Fetch it here into ``NLTK_DATA`` (the app's models
    folder) and fail with a plain message when that is not possible.
    """
    import nltk

    def installed() -> bool:
        # A zip cut short by a power cut mid-download raises BadZipFile here,
        # and files it left empty or cut short fail to load as alignment loads
        # them; the download below replaces both.
        try:
            nltk.data.find("tokenizers/punkt_tab/english/")
            nltk.data.load("tokenizers/punkt_tab/english.pickle")
            return True
        except Exception:
            return False

    if installed():
        return
    target = os.environ.get("NLTK_DATA") or None
    if target:
        # nltk takes damaged files of the right size as installed.
        shutil.rmtree(os.path.join(target, "tokenizers", "punkt_tab"), ignore_errors=True)
    print("[nightingale:LOG] Downloading NLTK punkt_tab for word alignment", flush=True)
    try:
        nltk.download("punkt_tab", download_dir=target, quiet=True, raise_on_error=True)
    except Exception as e:  # any failure means "not installed"
        print(f"[nightingale:LOG] punkt_tab download failed: {e}", flush=True)
    if not installed():
        raise RuntimeError(PUNKT_TAB_MISSING)


# Files smaller than this (configs, tokenizers) are quick to fetch again.
RESUMED_MODEL_BYTES = 20 * 2 ** 20


def keep_partial_models() -> None:
    """Let a model download that was cut off carry on where it stopped.

    huggingface_hub writes each try to a file with a new name: on a slow
    connection a model of over 1 GB started from zero after every power cut or
    closed app, and each try left its part on the drive. Its plain HTTP download
    can resume, so big files go through that, into one file per model.
    """
    try:
        import inspect

        import huggingface_hub.file_download as hub
        from huggingface_hub import constants

        theirs = hub._download_to_tmp_and_move
        used = {"incomplete_path", "destination_path", "url_to_download", "headers", "expected_size",
                "force_download", "etag"}
        if not used <= set(inspect.signature(theirs).parameters):
            log("model downloads do not resume with this huggingface_hub")
            return
    except Exception as e:
        log(f"model downloads do not resume: {e!r}")
        return

    def download(**kw):
        part, destination, size = kw["incomplete_path"], kw["destination_path"], kw["expected_size"]
        there = destination.exists() and not kw["force_download"]
        if there or not size or size < RESUMED_MODEL_BYTES:
            return theirs(**kw)
        for old in part.parent.glob(f"{part.stem}.*.incomplete"):
            old.unlink(missing_ok=True)
        done = part.stat().st_size if part.exists() else 0
        if done:
            log(f"{kw.get('filename')}: resuming the download at {done >> 20} of {size >> 20} MB")
        _fetch_model(hub, kw, done)
        # A power cut can leave zeros at the end of what was downloaded before it.
        if done and _sha256(part) != kw["etag"]:
            log(f"{kw.get('filename')}: the resumed download is damaged; getting it again")
            part.unlink()
            _fetch_model(hub, kw, 0)
        hub._chmod_and_move(part, destination)

    constants.HF_HUB_DISABLE_XET = True
    hub._download_to_tmp_and_move = download


HUB_WAIT_SECS = 10.0


def limit_hub_waits() -> None:
    """Give up on a Hugging Face question nobody answers.

    huggingface_hub waits for ever: on a hotspot that was connected but passed
    nothing on, a song stayed where it asked about a model, although that model
    was on the PC. Downloads have their own limit.
    """
    try:
        import huggingface_hub
        from huggingface_hub.utils._http import default_client_factory
    except ImportError:
        return  # before 1.0, which has a limit

    def limit(request):
        # Most questions say "no limit" themselves, so the client's own does not count.
        waits = request.extensions.get("timeout") or {}
        request.extensions["timeout"] = {
            step: waits.get(step) or HUB_WAIT_SECS for step in ("connect", "read", "write", "pool")
        }

    def client():
        made = default_client_factory()
        hooks = made.event_hooks
        made.event_hooks = {**hooks, "request": [*hooks.get("request", []), limit]}
        return made

    huggingface_hub.set_client_factory(client)


def cached_first(load):
    """``load(local_only)``: a model from the models folder, else from the Hub.

    Without internet transformers repeats each question to the Hub five times
    before it takes the copy on the PC, over a minute for every song.
    """
    try:
        return load(True)
    except Exception as e:
        if is_memory_error(e):
            raise
    return load(False)


def _sha256(path) -> str:
    """The etag of a big file on Hugging Face."""
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(2 ** 20):
            digest.update(block)
    return digest.hexdigest()


def _fetch_model(hub, kw: dict, done: int) -> None:
    part, size = kw["incomplete_path"], kw["expected_size"]
    hub._check_disk_space(max(0, size - done), part.parent)
    # Hubs before 1.18 know no such argument.
    bar = {"tqdm_class": kw["tqdm_class"]} if "tqdm_class" in kw else {}
    try:
        with open(part, "ab") as f:
            hub.http_get(kw["url_to_download"], f, headers=kw["headers"], expected_size=size,
                         resume_size=done, **bar)
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        if e.errno == errno.ENOSPC:
            # Kept, it would leave the drive full for everything else.
            part.unlink(missing_ok=True)
        raise


def utf8_stdio() -> None:
    """Write stdout/stderr as UTF-8 and never fail on a character.

    The app reads both as UTF-8. Without PYTHONIOENCODING, Python on Korean
    Windows writes them as cp949, and a log line with a character cp949 lacks
    (a Japanese or emoji title, a lone surrogate) raised UnicodeEncodeError and
    failed the song; with PYTHONIOENCODING=utf-8 stdout still raises on a lone
    surrogate.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass


def apply_torch_threads(threads: int) -> None:
    try:
        import torch

        if torch.get_num_threads() != threads:
            torch.set_num_threads(threads)
    except Exception:
        pass


def lower_process_priority() -> bool:
    """Run analysis below normal priority on Windows so playback stays smooth."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        from ctypes import wintypes

        idle = 0x00000040
        below_normal = 0x00004000
        kernel32 = ctypes.windll.kernel32
        current_process = wintypes.HANDLE(-1)  # GetCurrentProcess()'s pseudo handle
        # The app drops its analyzer to idle while a song plays (process_tree.rs);
        # raising it back to below normal here would compete with playback.
        if kernel32.GetPriorityClass(current_process) == idle:
            return True
        return bool(kernel32.SetPriorityClass(current_process, below_normal))
    except Exception:
        return False


# ─── Process memory (for the logs) ───────────────────────────────────


def _process_memory_windows() -> dict:
    import ctypes
    from ctypes import wintypes

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
    psapi = ctypes.WinDLL("psapi")
    process = wintypes.HANDLE(-1)  # GetCurrentProcess()'s pseudo handle, pointer-sized
    if not psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
        return {}
    mib = 1024 * 1024
    return {
        "rss": counters.WorkingSetSize // mib,
        "peak_rss": counters.PeakWorkingSetSize // mib,
        # Private commit: what "paging file is too small" errors run out of.
        "commit": counters.PagefileUsage // mib,
        "peak_commit": counters.PeakPagefileUsage // mib,
    }


def _process_memory_proc_status(text: str) -> dict:
    out = {}
    for key, name in (("VmRSS", "rss"), ("VmHWM", "peak_rss")):
        for line in text.splitlines():
            if line.startswith(key + ":"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    out[name] = int(parts[1]) // 1024
    return out


def process_memory() -> dict:
    """This process's current and peak memory in MiB (empty if unknown).

    Peaks are since the process started, so the step between two log lines
    where ``peak_*`` grows is the stage that set the high-water mark.
    """
    try:
        if os.name == "nt":
            return _process_memory_windows()
        if os.path.exists("/proc/self/status"):
            with open("/proc/self/status", encoding="ascii", errors="ignore") as f:
                return _process_memory_proc_status(f.read())
    except Exception:
        pass
    return {}


# ─── Out-of-memory detection ─────────────────────────────────────────

_OOM_PATTERNS = (
    "out of memory",
    "outofmemoryerror",
    "not enough memory",  # torch DefaultCPUAllocator
    "defaultcpuallocator",
    "unable to allocate",  # numpy
    "cannot allocate memory",  # errno 12
    "can't allocate memory",
    "failed to allocate memory",  # onnxruntime
    "bad allocation",  # onnxruntime / MSVC std::bad_alloc
    "bad_alloc",
    "paging file is too small",  # Windows commit limit
    "winerror 1455",
    "memoryerror",
)


def is_memory_error(err) -> bool:
    """True for out-of-memory errors from any backend (exception or message)."""
    seen = 0
    while err is not None and seen < 8:
        seen += 1
        if isinstance(err, MemoryError):
            return True
        if isinstance(err, BaseException):
            text = f"{type(err).__name__}: {err}".lower()
        else:
            text = str(err).lower()
        if any(p in text for p in _OOM_PATTERNS):
            return True
        if not isinstance(err, BaseException):
            return False
        err = err.__cause__ or err.__context__
    return False


def memory_error_message(machine: MachineInfo | None = None) -> str:
    """A short, user-facing first line for an out-of-memory failure."""
    machine = machine or detect_machine()
    total = f"{machine.total_gb:.1f} GB" if machine.total_gb else "unknown"
    free = f"{machine.available_gb:.1f} GB" if machine.available_gb is not None else "unknown"
    return (
        f"Not enough memory to analyze this song (RAM {total}, free {free}), even with the "
        f"lightest settings. Close other programs and try again. / "
        f"메모리가 부족해 이 곡을 분석하지 못했습니다 (RAM {total}, 여유 {free}). "
        f"다른 프로그램을 닫고 다시 시도해 주세요."
    )


def log(msg: str) -> None:
    print(f"[nightingale:LOG] [resources] {msg}", file=sys.stdout, flush=True)


@contextmanager
def smaller_align_chunks():
    """Temporarily halve the aligner window (20 s if none was set)."""
    previous = _active
    base = previous or ResourceProfile(
        tier="full", device="cpu", threads=_env_threads(detect_cores()[0]),
        whisper_model="", beam_size=1, batch_size=1, separator="",
        demucs_shifts=1, mdxc_overlap=None, align_chunk_secs=None, qwen_batch=8,
    )
    current = base.align_chunk_secs
    smaller = max(10.0, current / 2) if current else 20.0
    set_active_profile(replace(base, align_chunk_secs=smaller))
    try:
        yield smaller
    finally:
        set_active_profile(previous)
