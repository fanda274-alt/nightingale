"""PyTorch / device compatibility helpers for Nightingale analyzer."""

import torch

import ai_models
import resources
from chunked_emissions import bound_feature_encoder, maybe_chunk
from gpu import hard_free_gpu, log_vram, reset_peak_stats, vram_snapshot, gpu_model

_original_torch_load = torch.load


def _patched_torch_load(*args, **kwargs):
    kwargs["weights_only"] = False
    return _original_torch_load(*args, **kwargs)


torch.load = _patched_torch_load


def _default_progress_sink(pct: int, msg: str):
    print(f"[nightingale:PROGRESS:{pct}] {msg}", flush=True)


_progress_sink = _default_progress_sink


def set_progress_sink(fn):
    global _progress_sink
    _progress_sink = fn or _default_progress_sink


def progress(pct: int, msg: str):
    _progress_sink(pct, msg)


_align_backend = "whisperx"


def set_align_backend(name):
    """Select the forced-alignment backend:

    - ``"whisperx"`` (default): pure-Python CTC Viterbi.
    - ``"ctc"``: torchaudio ``forced_align`` C++/CUDA kernel.
    - ``"qwen"``: Qwen3-ForcedAligner token-classification model. Handled
      directly by the transcribe/align callers (see ``qwen_align``); when a song
      falls outside its support (unsupported language, over-length audio, or any
      failure) the callers fall through to the wav2vec2 path, where ``_run_align``
      treats any non-``"ctc"`` backend as ``whisperx``.
    - ``"wav2vec2_bert_2pass"``: handled directly by ``align.py``, same as
      ``"qwen"`` above -- a cheap WhisperX pass locates natural pauses'
      line boundaries, then Wav2Vec2-BERT refines each pause-bounded chunk.
      Falls back to the plain WhisperX pass alone (never attempts the
      Wav2Vec2-BERT pass) when no chunk-safe pause structure is found; see
      ``wav2vec2_bert_2pass.py``.
    """
    global _align_backend
    _align_backend = name if name in (
        "whisperx", "ctc", "qwen", "wav2vec2_bert_2pass",
    ) else "whisperx"


def get_align_backend() -> str:
    return _align_backend


def detect_device() -> str:
    if torch.cuda.is_available():
        return "cuda"
    if torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def align_device_for(device: str) -> str:
    return "cpu" if device == "mps" else device


def compute_type_for(device: str) -> str:
    if device != "cuda":
        # Whisper runs on CPU for cpu/mps (see transcribe.py), where float32
        # large-v3 costs ~6 GB RAM and is several times slower than int8.
        # ctranslate2 int8 is the standard CPU fast path.
        return "int8"
    major, _ = torch.cuda.get_device_capability()
    if major >= 7:
        return "float16"
    return "int8"


def whisper_device_for(device: str) -> str:
    """The device Whisper runs on when the analyzer uses ``device``.

    CTranslate2 has no MPS backend, and its PyPI wheels on aarch64 are
    CPU-only, so asking for "cuda" raises "not compiled with CUDA support"
    even when torch itself has CUDA.
    """
    if device == "cuda":
        import ctranslate2

        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda"
    return "cpu"


WHISPER_ROLES = {"large-v3": "whisper_large", "large-v3-turbo": "whisper_turbo"}


def load_whisper_model(model_name, device, compute_type, **kwargs):
    """whisperx.load_model, falling back to CPU when CTranslate2 lacks CUDA."""
    import whisperx

    if device == "cuda" and whisper_device_for(device) == "cpu":
        print(
            "[nightingale:LOG] CTranslate2 has no CUDA support; running Whisper on CPU (int8)",
            flush=True,
        )
        device, compute_type = "cpu", "int8"
    if device == "cpu" and "threads" not in kwargs:
        threads = resources.whisper_threads()
        if threads and _accepts_kwarg(whisperx.load_model, "threads"):
            # whisperx defaults to 4 CTranslate2 threads regardless of the CPU.
            kwargs["threads"] = threads

    def load(model):
        return whisperx.load_model(model, device, compute_type=compute_type, **kwargs)

    return ai_models.load(WHISPER_ROLES.get(model_name), load, lambda: load(model_name))


def load_align_model(language, device, model_name=None):
    """whisperx.load_align_model, from the models folder when it is there."""
    import whisperx

    def load(model_name, local_only=False):
        return whisperx.load_align_model(
            language_code=language, device=device, model_name=model_name,
            **({"model_cache_only": True} if local_only else {}),
        )

    def built_in():
        if not _accepts_kwarg(whisperx.load_align_model, "model_cache_only"):
            return load(model_name)
        return resources.cached_first(lambda local_only: load(model_name, local_only))

    replaces_default = language == "ko" and model_name is None
    return ai_models.load("korean_aligner" if replaces_default else None, load, built_in)


def _accepts_kwarg(fn, name: str) -> bool:
    try:
        import inspect

        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is p.VAR_KEYWORD for p in params.values())


def is_oom(err):
    """Out-of-memory from CUDA, the CPU allocators, onnxruntime or Windows."""
    return resources.is_memory_error(err)


def free_gpu():
    """Backwards-compatible alias for :func:`gpu.hard_free_gpu`."""
    hard_free_gpu()


def _run_align(raw_segments, audio, language, device, model_name=None, return_chars=False):
    # Before the model loads: a missing punkt_tab fails here with a plain
    # message instead of inside whisperx.align after a minute of work.
    resources.ensure_punkt_tab()
    key_suffix = model_name or language
    with gpu_model(f"wav2vec2:{key_suffix}:{device}") as held:
        # The model is loaded and used in a helper so its locals are gone when
        # gpu_model's cleanup (gc + heap trim) runs; a local here would keep
        # the align model (~1.2 GB for wav2vec2-large) alive past that point.
        return _align_with_loaded_model(
            held, raw_segments, audio, language, device, model_name, return_chars,
        )


def _align_with_loaded_model(held, raw_segments, audio, language, device, model_name, return_chars):
    import whisperx

    if model_name:
        print(
            f"[nightingale:LOG] Loading align model '{model_name}' for "
            f"language='{language}' on device='{device}'",
            flush=True,
        )
    else:
        print(
            f"[nightingale:LOG] Loading align model for language='{language}' on device='{device}'",
            flush=True,
        )
    align_model, metadata = load_align_model(language, device, model_name)
    held.append(align_model)
    # A whole-song segment otherwise needs many GB (chunked_emissions.py).
    if device == "cpu":
        bound_feature_encoder(align_model)
        align_model = maybe_chunk(align_model, metadata.get("type"), resources.align_chunk_secs())

    if get_align_backend() == "ctc":
        try:
            import ctc_align
            print(
                f"[nightingale:LOG] Aligning with torchaudio forced_align (ctc) on {device}",
                flush=True,
            )
            return ctc_align.ctc_align(
                raw_segments, align_model, metadata, audio, device,
                return_char_alignments=return_chars,
            )
        except Exception as e:
            if is_oom(e):
                # Let align_with_fallback's OOM handling retry (it re-enters
                # _run_align, keeping the fast ctc path, and finally drops to
                # CPU) instead of silently switching to the slow whisperx path.
                raise
            print(
                f"[nightingale:LOG] ctc align backend failed ({e}); "
                f"falling back to whisperx.align",
                flush=True,
            )

    return whisperx.align(
        raw_segments, align_model, metadata, audio, device,
        return_char_alignments=return_chars,
    )


def align_with_fallback(
    raw_segments, audio, language, device, pre_align_cleanup=None, model_name=None,
    return_chars=False,
):
    """Run whisperx.align with OOM fallback: retry after cleanup, then CPU.

    ``model_name`` overrides the default WhisperX align model for the given
    language (e.g. swap in slplab's hiragana CTC for ``ja``). ``return_chars``
    also returns each segment's per-character timings under ``"chars"`` (used
    for Korean, where every Hangul block is one sung syllable).
    """
    try:
        return _run_align(raw_segments, audio, language, device, model_name=model_name, return_chars=return_chars)
    except Exception as e:
        if not is_oom(e):
            raise
        log_vram("oom:align_attempt1")
    # (The exception and its frames, which may hold large tensors, are
    # released here before retrying.)

    if device == "cpu":
        # Already on CPU: "falling back to CPU" would repeat the same pass.
        # Retry once with smaller audio windows, then let the server's
        # low-memory retry take over.
        print("[nightingale:LOG] Alignment ran out of memory on CPU; retrying with smaller windows", flush=True)
        if pre_align_cleanup:
            try:
                pre_align_cleanup()
            except Exception:
                pass
        hard_free_gpu("align_cpu_oom")
        with resources.smaller_align_chunks():
            return _run_align(raw_segments, audio, language, device, model_name=model_name, return_chars=return_chars)

    if pre_align_cleanup:
        print(
            f"[nightingale:LOG] Alignment OOM, freeing other models and retrying on {device}",
            flush=True,
        )
        try:
            pre_align_cleanup()
        except Exception:
            pass
        try:
            return _run_align(raw_segments, audio, language, device, model_name=model_name, return_chars=return_chars)
        except Exception as e2:
            if not is_oom(e2):
                raise
            log_vram("oom:align_attempt2")

    print("[nightingale:LOG] Alignment OOM, falling back to CPU", flush=True)
    return _run_align(raw_segments, audio, language, "cpu", model_name=model_name, return_chars=return_chars)
