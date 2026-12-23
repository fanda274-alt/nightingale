"""Centralized GPU lifecycle helpers for the analyzer.

Every model load in the analyzer goes through ``gpu_model`` so its weights are
guaranteed to be evicted from VRAM regardless of how the call exits, and so the
VRAM cost of each phase is logged for visibility.
"""

from __future__ import annotations

import gc
import sys
from contextlib import contextmanager

import torch


def _cuda_available() -> bool:
    try:
        return torch.cuda.is_available()
    except Exception:
        return False


def _mps_available() -> bool:
    try:
        return torch.backends.mps.is_available()
    except Exception:
        return False


def vram_snapshot() -> dict:
    """Return current/peak GPU memory usage in MiB, or empty dict if neither CUDA nor MPS."""
    mib = 1024 * 1024
    if _cuda_available():
        try:
            torch.cuda.synchronize()
        except Exception:
            pass
        return {
            "allocated": torch.cuda.memory_allocated() // mib,
            "reserved": torch.cuda.memory_reserved() // mib,
            "peak_alloc": torch.cuda.max_memory_allocated() // mib,
            "peak_reserved": torch.cuda.max_memory_reserved() // mib,
        }
    if _mps_available():
        try:
            return {
                "allocated": torch.mps.current_allocated_memory() // mib,
                "reserved": torch.mps.driver_allocated_memory() // mib,
            }
        except Exception:
            pass
    return {}


def log_vram(tag: str) -> None:
    snap = vram_snapshot()
    if not snap:
        # CPU-only: log this process's RAM instead, so the stage that sets
        # the peak on a low-memory PC can be read from the analyzer log.
        import resources

        mem = resources.process_memory()
        if mem:
            parts = [f"{key}={value}MiB" for key, value in mem.items()]
            print(f"[nightingale:LOG] [ram:{tag}] " + " ".join(parts), flush=True)
        return
    parts = [f"{key}={value}MiB" for key, value in snap.items()]
    print(f"[nightingale:LOG] [vram:{tag}] " + " ".join(parts), flush=True)


def reset_peak_stats() -> None:
    if not _cuda_available():
        return
    try:
        torch.cuda.reset_peak_memory_stats()
    except Exception:
        pass


def hard_free_gpu(tag: str = "") -> None:
    """Aggressively free GPU memory: gc x2, sync, empty_cache, (ipc_collect on CUDA)."""
    for _ in range(2):
        gc.collect()
    if _cuda_available():
        try:
            torch.cuda.synchronize()
        except Exception:
            pass
        try:
            torch.cuda.empty_cache()
        except Exception:
            pass
        try:
            torch.cuda.ipc_collect()
        except Exception:
            pass
    elif _mps_available():
        # MPS's caching allocator holds freed buffers until emptied; on Apple
        # Silicon's unified memory that cache shows up directly as process RSS.
        try:
            torch.mps.synchronize()
        except Exception:
            pass
        try:
            torch.mps.empty_cache()
        except Exception:
            pass
    else:
        _trim_host_heap()
    if tag:
        log_vram(f"after_free:{tag}")


_heap_trim = None


def _load_heap_trim():
    """The C runtime's "give free heap pages back" call, or None."""
    import ctypes

    if sys.platform.startswith("linux"):
        malloc_trim = ctypes.CDLL("libc.so.6").malloc_trim
        malloc_trim.argtypes = (ctypes.c_size_t,)
        malloc_trim.restype = ctypes.c_int
        return lambda: malloc_trim(0)
    if sys.platform == "win32":
        # _heapmin is HeapCompact on the UCRT heap, which decommits free ranges
        # the heap keeps after large frees. Torch for Windows has an allocator
        # of its own that this does not reach.
        heapmin = ctypes.CDLL("ucrtbase")._heapmin
        heapmin.argtypes = ()
        heapmin.restype = ctypes.c_int
        return heapmin
    return None


def _trim_host_heap() -> None:
    """CPU-only: hand freed heap pages back to the OS.

    Model weights and whole-song tensors are freed between phases, but glibc
    keeps the pages mapped (and the Windows heap keeps blocks below its
    ~1 MB direct-allocation threshold committed), so the next model's load
    grows the process instead of reusing them.
    """
    global _heap_trim
    if _heap_trim is False:
        return
    try:
        if _heap_trim is None:
            _heap_trim = _load_heap_trim() or False
            if _heap_trim is False:
                return
        _heap_trim()
    except Exception:
        _heap_trim = False


def move_to_cpu(model) -> None:
    """Best-effort eviction of model weights from VRAM to host RAM.

    Handles torch modules (``.to``), ctranslate2 models (``unload_model``), and
    the wrapper objects whisperx and the VAD use (recurses into their known
    model-bearing attributes). ctranslate2 does not respond to ``.to()``; its
    weights are freed with ``unload_model()``, so missing that call leaves the
    Whisper model resident on the GPU until the Python object is garbage
    collected, which is too late for the next analysis phase.
    """
    if model is None:
        return
    unload = getattr(model, "unload_model", None)
    if callable(unload):
        try:
            unload()
        except Exception:
            pass
        return
    for attr in ("model", "model_run_obj", "separator", "vad_model", "vad_pipeline", "segmentation"):
        inner = getattr(model, attr, None)
        if inner is not None and inner is not model:
            try:
                move_to_cpu(inner)
            except Exception:
                pass
    try:
        to = getattr(model, "to", None)
        if callable(to):
            to("cpu")
            return
    except Exception:
        pass
    try:
        cpu = getattr(model, "cpu", None)
        if callable(cpu):
            cpu()
    except Exception:
        pass


def release(model, name: str = "") -> None:
    """Move ``model`` to CPU, drop the reference, and free GPU memory."""
    try:
        move_to_cpu(model)
    except Exception:
        pass
    del model
    hard_free_gpu(name)


@contextmanager
def gpu_model(name: str):
    """Context manager that guarantees GPU cleanup for the model(s) it holds.

    Usage:
        with gpu_model("demucs") as held:
            model = load_demucs()
            held.append(model)
            ...

    On exit (success or exception), every model in ``held`` is moved to CPU,
    references are dropped, and GPU memory is forcibly reclaimed.
    """
    log_vram(f"before_load:{name}")
    holder: list = []
    try:
        yield holder
    finally:
        # pop() rather than a for loop: the loop variable still referenced
        # the last model while hard_free_gpu ran, so a model in a reference
        # cycle survived the gc.collect and heap trim meant to free it.
        while holder:
            try:
                move_to_cpu(holder.pop())
            except Exception:
                pass
        hard_free_gpu(name)


def end_of_song_cleanup() -> None:
    """Best-effort full reset between queued songs.

    Calls into per-backend free hooks (kept for backwards compat) and then runs
    the bulletproof free pass. Safe to call repeatedly.
    """
    try:
        import parakeet
        parakeet.free_models()
    except Exception:
        pass
    hard_free_gpu("end_of_song")
