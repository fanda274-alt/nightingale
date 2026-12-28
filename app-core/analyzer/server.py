#!/usr/bin/env python3
"""Persistent analyzer server for Nightingale.

Binds a TCP loopback socket and exchanges newline-delimited JSON with the
Rust client. Stdout/stderr are reserved for plain logs aside from one
handshake line emitted on startup.

Handshake (stdout, single line):
  {"event":"ready","port":N,"token":"...","device":"..."}

Wire protocol (NDJSON over TCP, one JSON object per line):
  Client -> server:
    {"type":"hello","token":"..."}
    {"type":"analyze","hash":"...","audio_path":"...","cache_path":"...", ...}
    {"type":"quit"}
  Server -> client:
    {"type":"hello_ack"}
    {"type":"progress","pct":N,"msg":"..."}   (msg "" = heartbeat during a long step)
    {"type":"done","hash":"..."}
    {"type":"error","kind":"oom"|"oom_final"|"generic","msg":"..."}
      ("oom": retry in a fresh process with memory_retry; "oom_final": out of
      memory even with the lightest settings, show msg and do not retry)

Stdin is not a command channel: the server exits when its parent dies.
"""

import json
import os
import secrets
import socket
import sys
import threading
import traceback

if os.name == "nt":
    import huggingface_hub.file_download as _hf_dl
    _hf_dl.are_symlinks_supported = lambda *_a, **_kw: False

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Must run before torch is imported (via gpu.py): OpenMP/MKL read these once.
import ai_models
import resources
resources.utf8_stdio()
resources.configure_thread_env()

from gpu import end_of_song_cleanup, hard_free_gpu, log_vram, reset_peak_stats, vram_snapshot
from whisper_compat import detect_device, is_oom, progress as set_progress, set_align_backend, set_progress_sink
from audio import NotEnoughDiskSpace, is_disk_full_error, set_vocal_threshold_pct, sweep_stale_temp_dirs
from pipeline import run_pipeline


class AnalysisMemoryError(RuntimeError):
    """Analysis ran out of memory even with the lightest settings."""


def _profile_for(cmd, device, memory_retry):
    return resources.select_profile(
        device,
        model_name=cmd.get("model", "large-v3"),
        beam_size=cmd.get("beam_size", 8),
        batch_size=cmd.get("batch_size", 8),
        separator=cmd.get("separator", "karaoke"),
        memory_retry=memory_retry,
    )


def _run_with_profile(cmd, device, profile):
    audio_path = os.path.abspath(cmd["audio_path"])
    output_dir = os.path.abspath(cmd["cache_path"])
    resources.log(profile.describe())
    resources.apply_torch_threads(profile.threads)
    with resources.using_profile(profile):
        run_pipeline(
            audio_path, output_dir, cmd["hash"], device,
            model_name=profile.whisper_model,
            beam_size=profile.beam_size,
            batch_size=profile.batch_size,
            separator=profile.separator,
            engine=cmd.get("engine", "whisper"),
            lyrics_path=cmd.get("lyrics"),
            language_override=cmd.get("language"),
            whisper_model=None,
            pre_align_cleanup=end_of_song_cleanup,
            free_gpu_fn=hard_free_gpu,
            skip_transcription=bool(cmd.get("skip_transcription", False)),
            skip_separation=bool(cmd.get("skip_separation", False)),
            tj_video=cmd.get("tj_video") or None,
            internet_lyrics=not bool(cmd.get("skip_internet_lyrics", False)),
            song_title=cmd.get("song_title") or "",
            song_artist=cmd.get("song_artist") or "",
        )


def process_song(cmd, device):
    """Analyze one song with settings that fit this machine.

    If it runs out of memory, free everything and retry once with the
    ``minimal`` profile (stems already written are reused). A second
    out-of-memory raises :class:`AnalysisMemoryError` with a readable message.
    ``memory_retry`` in the command (set by the app after a crash/OOM) starts
    directly at ``minimal``.
    """
    ai_models.use(cmd.get("ai_models"))
    set_align_backend(cmd.get("align_backend", "whisperx"))
    set_vocal_threshold_pct(cmd.get("vocal_detection_threshold_pct"))

    profile = _profile_for(cmd, device, bool(cmd.get("memory_retry", False)))
    reset_peak_stats()
    log_vram("song_start")
    try:
        try:
            _run_with_profile(cmd, device, profile)
            return
        except Exception as e:
            if not resources.is_memory_error(e) or profile.tier == "full":
                raise
            if profile.tier == "minimal":
                raise AnalysisMemoryError(resources.memory_error_message()) from e
            traceback.print_exc(file=sys.stderr)
        # Outside the except block so the failed attempt's frames (and the
        # tensors they hold) are released before retrying.
        end_of_song_cleanup()
        retry = _profile_for(cmd, device, True)
        resources.log(f"Out of memory with tier={profile.tier}; retrying with tier={retry.tier}")
        set_progress(0, "Low on memory, retrying with lighter settings...")
        try:
            _run_with_profile(cmd, device, retry)
        except Exception as e:
            if resources.is_memory_error(e):
                raise AnalysisMemoryError(resources.memory_error_message()) from e
            raise
    finally:
        end_of_song_cleanup()
        log_vram("song_end")


MAX_ERROR_MSG_CHARS = 4000


def _clip_error(msg):
    """Keep the tail of a traceback: that is where the actual error sits."""
    if len(msg) <= MAX_ERROR_MSG_CHARS:
        return msg
    return "… (truncated)\n" + msg[-MAX_ERROR_MSG_CHARS:]


NETWORK_ERROR_MESSAGE = (
    "Could not download a model this analysis needs: there is no internet connection. "
    "Connect to the internet once, then analyze the song again. / "
    "분석에 필요한 모델을 받지 못했어요(인터넷 연결 없음). "
    "인터넷에 한 번 연결한 뒤 다시 분석해 주세요."
)
"""Lead line for a failure to download a model (first use of a model with no
internet, e.g. in a car): the bare traceback ends in an English library error
such as ``LocalEntryNotFoundError`` that does not say what to do."""

DISK_FULL_MESSAGE = (
    "The drive ran out of free space while analyzing this song. "
    "Free up space on the drive, then analyze the song again. / "
    "디스크 공간이 부족해 이 곡을 분석하지 못했어요. "
    "드라이브의 공간을 비운 뒤 다시 분석해 주세요."
)
"""Lead line for a write that failed on a full drive (cache drive, USB music
drive or the temp folder): the bare traceback ends in ``[Errno 28]`` or an
ffmpeg error that does not say what to do."""

# Class names (anywhere in the exception's MRO) of the errors that
# huggingface_hub, requests/urllib3, httpx, urllib and sockets raise when the
# network is down or too slow. Names, so no library has to be imported to check.
_NETWORK_ERROR_NAMES = frozenset({
    "ConnectionError",  # builtin (resets, refused) and requests'
    "TimeoutError", "timeout", "gaierror", "URLError",
    "ConnectTimeout", "ReadTimeout", "MaxRetryError", "NewConnectionError",
    "NameResolutionError", "ProtocolError",
    "NetworkError", "TimeoutException",  # httpx
    "LocalEntryNotFoundError", "OfflineModeIsEnabled",
})

# hf_xet, huggingface_hub's default download path, reports a dropped
# connection as a bare RuntimeError carrying its Rust HTTP client's text.
_NETWORK_ERROR_TEXTS = ("CAS Client Error", "error sending request")

# whisperx says this of a word aligner it could not download, whatever the
# reason was. The app only asks for ones that exist.
_NO_ALIGNER_TEXT = "could not be found in huggingface"


def is_network_error(err):
    """Whether ``err`` (or an exception it was raised from) is a network failure."""
    seen = set()
    while err is not None and id(err) not in seen:
        seen.add(id(err))
        if any(cls.__name__ in _NETWORK_ERROR_NAMES for cls in type(err).__mro__):
            return True
        if isinstance(err, RuntimeError) and any(text in str(err) for text in _NETWORK_ERROR_TEXTS):
            return True
        if isinstance(err, ValueError) and _NO_ALIGNER_TEXT in str(err):
            return True
        err = err.__cause__ or err.__context__
    return False


def _error_payload(err, device, trace):
    """The ``error`` message for a failed song.

    ``kind`` ``"oom"`` makes the app kill this process and retry once with
    ``memory_retry`` (the lightest settings). After
    :class:`AnalysisMemoryError` this process has already run the song with
    those settings, so a third attempt would only repeat it: ``"oom_final"``
    is reported to the user like any other error.
    """
    if isinstance(err, AnalysisMemoryError):
        kind = "oom_final"
    elif is_oom(err):
        kind = "oom"
    else:
        kind = "generic"
    msg = _clip_error(trace)
    if kind == "oom_final":
        # The app shows this text as the failure reason; lead with a
        # readable line instead of a traceback.
        msg = str(err) + "\n\n" + msg
    elif kind == "generic" and isinstance(err, NotEnoughDiskSpace):
        msg = str(err) + "\n\n" + msg
    elif kind == "generic" and is_disk_full_error(err):
        msg = DISK_FULL_MESSAGE + "\n\n" + msg
    elif kind == "generic" and is_network_error(err):
        msg = NETWORK_ERROR_MESSAGE + "\n\n" + msg
    return {"type": "error", "kind": kind, "msg": msg}


_send_lock = threading.Lock()


def _send(wfile, payload):
    # A lone surrogate (a file name decoded with surrogateescape, a broken
    # library message) cannot be encoded as UTF-8: the strict socket writer
    # would raise, and the app could not read it either. Send "?" instead.
    line = json.dumps(payload, ensure_ascii=False).encode("utf-8", "replace").decode("utf-8")
    with _send_lock:
        try:
            wfile.write(line + "\n")
            wfile.flush()
        except (BrokenPipeError, OSError) as e:
            print(f"[nightingale:LOG] Failed to send message: {e}", file=sys.stderr, flush=True)
            os._exit(1)


HEARTBEAT_SECS = 120.0
"""How often a running job repeats its last progress. The app gives up on the
server after an hour without a message, and on a CPU-only PC one step (stem
separation, Whisper transcription of a long song) can run that long without
reporting progress."""

_last_pct = [0]


def _send_progress(wfile, pct, msg):
    _last_pct[0] = int(pct)
    _send(wfile, {"type": "progress", "pct": int(pct), "msg": str(msg)})


def _run_with_heartbeat(wfile, job):
    """Run ``job()``; meanwhile resend the last progress (with an empty, unlogged
    message) every ``HEARTBEAT_SECS`` so the client knows the server is alive."""
    _last_pct[0] = 0
    stop = threading.Event()

    def beat():
        while not stop.wait(HEARTBEAT_SECS):
            _send(wfile, {"type": "progress", "pct": _last_pct[0], "msg": ""})

    thread = threading.Thread(target=beat, name="heartbeat", daemon=True)
    thread.start()
    try:
        return job()
    finally:
        stop.set()
        thread.join()


SYNCHRONIZE = 0x00100000
WAIT_INFINITE = 0xFFFFFFFF


def _exit_with_parent():
    if os.name == "nt":
        # Waiting on the parent process keeps the inherited stdin pipe free: a
        # pending read on it blocks other users of that handle, and DLLs probing
        # the standard handles during load would deadlock on the loader lock.
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        parent = kernel32.OpenProcess(SYNCHRONIZE, False, os.getppid())
        if not parent:
            os._exit(0)
        kernel32.WaitForSingleObject(wintypes.HANDLE(parent), WAIT_INFINITE)
        os._exit(0)
    try:
        sys.stdin.buffer.read()
    finally:
        os._exit(0)


def main():
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    try:
        sweep_stale_temp_dirs()
    except Exception as e:
        print(f"[nightingale:LOG] Temp folder cleanup failed: {e}", file=sys.stderr, flush=True)
    resources.keep_partial_models()
    resources.limit_hub_waits()
    device = detect_device()
    machine = resources.detect_machine()
    resources.log(
        f"machine: ram_total={machine.total_gb} ram_free={machine.available_gb} "
        f"cores={machine.physical_cores}/{machine.logical_cores} device={device} "
        f"omp_threads={os.environ.get('OMP_NUM_THREADS')}"
    )
    if device == "cpu" and resources.choose_tier(machine, device) != "full":
        # Keep karaoke playback and the UI smooth while songs analyze.
        resources.lower_process_priority()
    token = secrets.token_hex(16)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    print(
        json.dumps({"event": "ready", "port": port, "token": token, "device": device}),
        flush=True,
    )

    srv.settimeout(60.0)
    try:
        conn, _addr = srv.accept()
    except socket.timeout:
        print("[nightingale:LOG] Timed out waiting for client connection", file=sys.stderr, flush=True)
        return
    finally:
        srv.close()

    conn.settimeout(None)
    rfile = conn.makefile("r", encoding="utf-8", newline="\n")
    wfile = conn.makefile("w", encoding="utf-8", newline="\n")

    hello_line = rfile.readline()
    if not hello_line:
        return
    try:
        hello = json.loads(hello_line)
    except json.JSONDecodeError:
        return
    if hello.get("type") != "hello" or hello.get("token") != token:
        print("[nightingale:LOG] Auth failed, closing connection", file=sys.stderr, flush=True)
        return
    _send(wfile, {"type": "hello_ack"})

    set_progress_sink(lambda pct, msg: _send_progress(wfile, pct, msg))

    try:
        for line in rfile:
            line = line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
            except json.JSONDecodeError as e:
                _send(wfile, {"type": "error", "kind": "generic", "msg": f"Invalid JSON: {e}"})
                continue
            if not isinstance(cmd, dict):
                # A bare array/string/null would crash the loop on cmd.get().
                _send(wfile, {"type": "error", "kind": "generic", "msg": "Command must be a JSON object"})
                continue

            ctype = cmd.get("type")
            if ctype == "quit":
                break
            if ctype == "analyze":
                failed = False
                try:
                    _run_with_heartbeat(wfile, lambda: process_song(cmd, device))
                    _send(wfile, {"type": "done", "hash": cmd.get("hash", "")})
                except Exception as e:
                    failed = True
                    traceback.print_exc(file=sys.stderr)
                    if is_oom(e):
                        snap = vram_snapshot()
                        if snap:
                            print(
                                f"[nightingale:LOG] OOM in process_song; vram={snap}",
                                file=sys.stderr, flush=True,
                            )
                    _send(wfile, _error_payload(e, device, traceback.format_exc()))
                if failed:
                    # Outside the except block: until it ends, the exception's
                    # traceback keeps every frame of the failed song alive
                    # (models, whole-song audio), so cleaning up inside it (or
                    # in process_song's finally) frees nothing. The next song
                    # also reads free RAM to pick its tier.
                    end_of_song_cleanup()
            else:
                _send(wfile, {"type": "error", "kind": "generic", "msg": f"Unknown command: {ctype!r}"})
    finally:
        try:
            wfile.close()
        except Exception:
            pass
        try:
            rfile.close()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
