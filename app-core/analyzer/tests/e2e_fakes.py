"""Fast stand-ins for the analyzer's ML dependencies, for end-to-end tests.

Run as a script, this installs the fakes and starts the real ``server.py``
(handshake on stdout, NDJSON over TCP), so ``test_e2e_server`` can drive a
whole analysis -- server -> pipeline -> stems/transcribe/align/tj -> cache --
in seconds. Only torch, whisperx, audio-separator, demucs (via
``pipeline.separate_stems``) and a few optional libraries are replaced; the
analyzer's own modules all run for real.

Behaviour is read from the JSON file named by ``NIGHTINGALE_E2E_FAKES`` on
every call, so a test can change it between commands sent to one server:

* ``device``: ``"cuda"`` makes the fake torch report a GPU (read at startup).
* ``machine``: ``{"total_gb", "available_gb", "physical_cores", "logical_cores"}``
  replaces RAM/CPU detection (picks the resource tier).
* ``transcribe_lines``: what the fake Whisper "hears", spread over the audio.
* ``detect_language``: language the fake Whisper detects (default ``en``).
* ``separate_delay``: seconds the fake separator takes (for cancel tests).
* ``vocals_file``: audio the separators return as the vocal stem (default:
  the input mix itself).
* ``align_oom_tiers`` / ``separate_oom_tiers``: resource tiers in which the
  fake aligner / stem separators run out of memory; ``align_oom_devices``:
  devices on which the aligner does; ``align_oom_chars_tiers``: tiers in which
  only an alignment asking for character timings (Korean lyrics) does.
* ``http_replies``: ``[[url substring, JSON reply], ...]`` answers matching
  internet lyrics requests.

The internet lyrics search (LRCLIB/NetEase) never reaches the network: every
other request fails as if offline, so a song without lyrics keeps its
transcript.

Every fake call is appended as one JSON line to ``NIGHTINGALE_E2E_CALLS``.
Needs numpy and ffmpeg. Keep this file Python 3.10-compatible.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ANALYZER = os.path.dirname(HERE)
SR = 16000


def config() -> dict:
    path = os.environ.get("NIGHTINGALE_E2E_FAKES")
    if not path or not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def record(fn: str, **fields) -> None:
    path = os.environ.get("NIGHTINGALE_E2E_CALLS")
    if not path:
        return
    entry = {"fn": fn, **fields}
    try:
        import resources

        profile = resources.active_profile()
        entry.setdefault("tier", profile.tier if profile else None)
    except Exception:
        pass
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")


def _ffmpeg(args) -> None:
    subprocess.run([os.environ.get("FFMPEG_PATH", "ffmpeg"), "-v", "error", "-y", *args], check=True)


def load_audio(path, sr: int = SR) -> np.ndarray:
    """whisperx.load_audio: any file -> mono float32 at ``sr`` (via ffmpeg)."""
    out = subprocess.run(
        [os.environ.get("FFMPEG_PATH", "ffmpeg"), "-v", "error", "-nostdin", "-i", str(path),
         "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"],
        capture_output=True, check=True,
    )
    return np.frombuffer(out.stdout, dtype=np.float32).copy()


def _voiced_span(audio, start: float, end: float) -> tuple[float, float]:
    """First and last loud 50 ms frame inside ``start..end`` (or the span itself)."""
    a, b = max(0, int(start * SR)), min(len(audio), int(end * SR))
    seg = np.asarray(audio[a:b], dtype=np.float32)
    hop = SR // 20
    if len(seg) < hop:
        return start, end
    frames = len(seg) // hop
    rms = np.sqrt((seg[: frames * hop].reshape(frames, hop) ** 2).mean(axis=1))
    loud = np.nonzero(rms > 0.25 * float(rms.max() or 1.0))[0]
    if len(loud) == 0:
        return start, end
    return a / SR + loud[0] * hop / SR, a / SR + (loud[-1] + 1) * hop / SR


def _place_words(audio, start: float, end: float, words: list[str]) -> list[tuple[float, float]]:
    """Spread ``words`` over the loud audio in ``start..end`` (skipping pauses),
    each taking time in proportion to its length: a crude forced aligner."""
    hop = SR // 20
    a, b = max(0, int(start * SR)), min(len(audio), int(end * SR))
    seg = np.asarray(audio[a:b], dtype=np.float32)
    frames = len(seg) // hop
    if frames == 0:
        step = max(0.0, end - start) / len(words)
        return [(start + k * step, start + (k + 1) * step) for k in range(len(words))]
    rms = np.sqrt((seg[: frames * hop].reshape(frames, hop) ** 2).mean(axis=1))
    loud = np.nonzero(rms > 0.25 * float(rms.max() or 1.0))[0]
    if len(loud) == 0:
        loud = np.arange(frames)
    if end - start <= 12.0:
        # A line window: the line is the main burst of singing in it (the
        # padding may catch the ends of the neighbouring lines).
        runs = np.split(loud, np.nonzero(np.diff(loud) > 6)[0] + 1)
        loud = max(runs, key=len)
    weights = np.array([max(1, len(w)) for w in words], dtype=np.float64)
    bounds = np.concatenate([[0.0], np.cumsum(weights) / weights.sum() * len(loud)])
    out = []
    for k in range(len(words)):
        i0 = min(len(loud) - 1, int(bounds[k]))
        i1 = min(len(loud) - 1, max(i0, int(math.ceil(bounds[k + 1])) - 1))
        out.append((a / SR + loud[i0] * hop / SR, a / SR + (loud[i1] + 1) * hop / SR))
    return out


def _out_of_memory():
    raise RuntimeError(
        "[enforce fail at alloc_cpu.cpp:117] DefaultCPUAllocator: not enough memory: "
        "you tried to allocate 1073741824 bytes."
    )


# ─── torch ───────────────────────────────────────────────────────────


def _make_torch():
    torch = types.ModuleType("torch")
    torch.__fake__ = True
    torch.float32 = "float32"
    torch.bfloat16 = "bfloat16"
    torch.Tensor = np.ndarray
    cuda = config().get("device") == "cuda"
    zero = lambda *a, **k: 0  # noqa: E731
    torch.cuda = types.SimpleNamespace(
        is_available=lambda: cuda,
        OutOfMemoryError=type("OutOfMemoryError", (RuntimeError,), {}),
        get_device_capability=lambda *a: (8, 6),
        synchronize=zero, empty_cache=zero, ipc_collect=zero, reset_peak_memory_stats=zero,
        memory_allocated=zero, memory_reserved=zero,
        max_memory_allocated=zero, max_memory_reserved=zero,
    )
    torch.backends = types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: False))
    torch.load = lambda *a, **k: None
    torch.device = lambda name: name
    torch.from_numpy = lambda arr: arr
    torch.cat = lambda pieces, dim=0: np.concatenate(pieces, axis=dim)
    torch.OutOfMemoryError = torch.cuda.OutOfMemoryError
    threads = [1]
    torch.get_num_threads = lambda: threads[0]

    def set_num_threads(n):
        threads[0] = n
        record("torch.set_num_threads", threads=n)

    torch.set_num_threads = set_num_threads
    return torch


def torch_module():
    return sys.modules["torch"]


# ─── whisperx ────────────────────────────────────────────────────────


class FakeWhisper:
    def __init__(self, name, device, compute_type, kwargs):
        self.name = name
        self.language = kwargs.get("language")
        self.model = types.SimpleNamespace(
            feat_kwargs={"feature_size": 128},
            encode=lambda segment: None,
            model=types.SimpleNamespace(detect_language=self._detect),
        )

    def _detect(self, _encoded):
        lang = config().get("detect_language", "en")
        return [[(f"<|{lang}|>", 0.97)]]

    def transcribe(self, audio, batch_size=None, task=None, language=None, chunk_size=None, **kw):
        record("whisper.transcribe", model=self.name, batch_size=batch_size, language=language,
               seconds=round(len(audio) / SR, 2))
        lines = config().get("transcribe_lines") or []
        duration = len(audio) / SR
        if not lines:
            return {"segments": [], "language": language}
        step = duration / len(lines)
        segments = []
        for i, text in enumerate(lines):
            s, e = _voiced_span(audio, i * step, (i + 1) * step)
            segments.append({"text": " " + text, "start": round(s, 3), "end": round(e, 3)})
        return {"segments": segments, "language": language}


def load_model(whisper_arch, device, device_index=0, compute_type="float16", asr_options=None,
               language=None, vad_model=None, vad_options=None, model=None, task="transcribe",
               download_root=None, local_files_only=False, threads=4, **kwargs):
    record("whisperx.load_model", model=whisper_arch, device=device, compute_type=compute_type,
           threads=threads, language=language,
           beam_size=(asr_options or {}).get("beam_size"))
    return FakeWhisper(whisper_arch, device, compute_type, {"language": language})


class FakeAlignModel:
    def __init__(self, language):
        self.language = language

    def to(self, _device):
        return self

    def modules(self):
        return ()


def load_align_model(language_code, device, model_name=None, model_dir=None):
    record("whisperx.load_align_model", language=language_code, device=device, model_name=model_name)
    return FakeAlignModel(language_code), {"language": language_code, "dictionary": {}, "type": "torchaudio"}


def align(transcript, model, align_model_metadata, audio, device, interpolate_method="nearest",
          return_char_alignments=False, print_progress=False, combined_progress=False):
    chunk = getattr(model, "chunk_samples", None)
    record("whisperx.align", segments=len(transcript), device=device,
           chunk_secs=(chunk / SR) if chunk else None, chars=bool(return_char_alignments))
    import resources

    profile = resources.active_profile()
    if profile is not None and profile.tier in (config().get("align_oom_tiers") or []):
        _out_of_memory()
    if (return_char_alignments and profile is not None
            and profile.tier in (config().get("align_oom_chars_tiers") or [])):
        _out_of_memory()
    if device in (config().get("align_oom_devices") or []):
        raise torch_module().cuda.OutOfMemoryError("CUDA out of memory. Tried to allocate 2.00 GiB")

    out_segments, word_segments = [], []
    for seg in transcript:
        text = str(seg.get("text", "")).strip()
        words = text.split()
        if not words:
            continue
        timed = [
            {"word": w, "start": round(s, 3), "end": round(e, 3), "score": 0.9}
            for w, (s, e) in zip(words, _place_words(audio, float(seg["start"]), float(seg["end"]), words))
        ]
        entry = {"text": text, "start": timed[0]["start"], "end": timed[-1]["end"], "words": timed}
        if return_char_alignments:
            chars = []
            for k, w in enumerate(timed):
                if k:
                    chars.append({"char": " "})
                n = len(w["word"])
                span = (w["end"] - w["start"]) / n
                for j, ch in enumerate(w["word"]):
                    chars.append({"char": ch, "start": round(w["start"] + j * span, 3),
                                  "end": round(w["start"] + (j + 1) * span, 3), "score": 0.9})
            entry["chars"] = chars
        out_segments.append(entry)
        word_segments.extend(timed)
    return {"segments": out_segments, "word_segments": word_segments}


def _make_whisperx():
    wx = types.ModuleType("whisperx")
    wx.__fake__ = True
    wx.load_audio = load_audio
    wx.load_model = load_model
    wx.load_align_model = load_align_model
    wx.align = align
    audio = types.ModuleType("whisperx.audio")
    audio.SAMPLE_RATE = SR
    audio.load_audio = load_audio
    audio.log_mel_spectrogram = lambda chunk, n_mels=80, padding=0: np.zeros((n_mels, 3000), np.float32)
    wx.audio = audio
    utils = types.ModuleType("whisperx.utils")
    utils.PUNKT_LANGUAGES = {}
    utils.interpolate_nans = lambda x, method="nearest": x
    wx.utils = utils
    return {"whisperx": wx, "whisperx.audio": audio, "whisperx.utils": utils}


# ─── stem separation ─────────────────────────────────────────────────


def _write_stems(source, vocals_path, instrumental_path):
    import resources

    profile = resources.active_profile()
    if profile is not None and profile.tier in (config().get("separate_oom_tiers") or []):
        _out_of_memory()
    delay = float(config().get("separate_delay") or 0)
    if delay:
        time.sleep(delay)
    # Mono 22 kHz keeps the MP3 encoding of the stems quick.
    _ffmpeg(["-i", config().get("vocals_file") or source, "-ac", "1", "-ar", "22050", vocals_path])
    _ffmpeg(["-i", source, "-ac", "1", "-ar", "22050", "-af", "volume=0.3", instrumental_path])


class FakeSeparator:
    def __init__(self, log_level=None, model_file_dir=None, output_dir=None, mdxc_params=None,
                 use_soundfile=False, **kwargs):
        self.output_dir = output_dir
        record("Separator", model_file_dir=model_file_dir, mdxc_params=mdxc_params,
               use_soundfile=use_soundfile)

    def load_model(self, model_filename=None):
        self.model = model_filename

    def separate(self, audio_file):
        base = os.path.splitext(os.path.basename(audio_file))[0]
        vocals = f"{base}_(Vocals)_{self.model}.wav"
        inst = f"{base}_(Instrumental)_{self.model}.wav"
        record("Separator.separate", input=os.path.basename(audio_file))
        _write_stems(audio_file, os.path.join(self.output_dir, vocals),
                     os.path.join(self.output_dir, inst))
        return [inst, vocals]


def fake_separate_stems(audio_path, work_dir, device):
    """Stand-in for demucs ``stems.separate_stems`` (needs real torch tensors)."""
    import resources
    from whisper_compat import progress

    record("demucs.separate", device=device, shifts=resources.demucs_shifts())
    progress(15, "Separating vocals from instrumentals...")
    vocals = os.path.join(work_dir, "vocals.wav")
    inst = os.path.join(work_dir, "instrumental.wav")
    _write_stems(audio_path, vocals, inst)
    progress(50, "Stem separation complete")
    return vocals, inst


def fake_http(url, data=None, headers=None, timeout=None):
    """Stand-in for ``lyrics_fallback._http``: the e2e tests stay offline."""
    record("lyrics_fallback.http", url=url.split("?")[0])
    for needle, reply in config().get("http_replies") or []:
        if needle in url:
            return reply
    raise OSError("no network in the e2e fakes")


def _make_separator():
    pkg = types.ModuleType("audio_separator")
    sep = types.ModuleType("audio_separator.separator")
    sep.Separator = FakeSeparator
    pkg.separator = sep
    return {"audio_separator": pkg, "audio_separator.separator": sep}


# ─── Parakeet (onnx-asr, the CPU backend) ────────────────────────────


class FakeOnnxAsr:
    def recognize(self, wav_path, timestamps=False, **kw):
        audio = load_audio(wav_path)
        words = " ".join(config().get("transcribe_lines") or []).split()
        record("onnx_asr.recognize", seconds=round(len(audio) / SR, 2), timestamps=timestamps)
        if not words:
            return {"text": "", "words": []}
        spans = _place_words(audio, 0.0, len(audio) / SR, words)
        return {"text": " ".join(words),
                "words": [{"word": w, "start": s, "end": e} for w, (s, e) in zip(words, spans)]}


def _make_onnx_asr():
    mod = types.ModuleType("onnx_asr")

    def load_model(model_id, quantization=None, providers=None, **kw):
        record("onnx_asr.load_model", model=model_id, quantization=quantization)
        return FakeOnnxAsr()

    mod.load_model = load_model
    return {"onnx_asr": mod}


# ─── small optional libraries ────────────────────────────────────────


def _optional_fakes() -> dict:
    fakes = {}
    try:
        import scipy.signal  # noqa: F401
    except ImportError:
        scipy = types.ModuleType("scipy")
        signal = types.ModuleType("scipy.signal")
        signal.butter = lambda *a, **k: None
        signal.sosfilt = lambda sos, x: np.asarray(x)
        scipy.signal = signal
        fakes.update({"scipy": scipy, "scipy.signal": signal})
    try:
        import soundfile  # noqa: F401
    except ImportError:
        sf = types.ModuleType("soundfile")

        def _unused(*a, **k):
            raise RuntimeError("soundfile is not available in the e2e fakes")

        sf.read = sf.write = _unused
        fakes["soundfile"] = sf
    return fakes


def fake_modules() -> dict:
    ct2 = types.ModuleType("ctranslate2")
    ct2.get_cuda_device_count = lambda: 1
    mods = {"torch": _make_torch(), "ctranslate2": ct2}
    mods.update(_make_whisperx())
    mods.update(_make_separator())
    mods.update(_make_onnx_asr())
    mods.update(_optional_fakes())
    return mods


def _fake_machine():
    import resources

    real = resources.detect_machine

    def detect():
        m = config().get("machine")
        if not m:
            return real()
        return resources.MachineInfo(
            m.get("total_gb"), m.get("available_gb"),
            int(m.get("physical_cores", 4)), int(m.get("logical_cores", 8)),
        )

    resources.detect_machine = detect


def install() -> None:
    """Put the fakes in ``sys.modules`` (for a server subprocess only)."""
    for name, module in fake_modules().items():
        sys.modules[name] = module
    sys.path.insert(0, ANALYZER)
    _fake_machine()


def main() -> None:
    install()
    import server
    import pipeline
    import lyrics_fallback

    pipeline.separate_stems = fake_separate_stems
    lyrics_fallback._http = fake_http
    server.HEARTBEAT_SECS = float(os.environ.get("NIGHTINGALE_E2E_HEARTBEAT", server.HEARTBEAT_SECS))
    server.main()


if __name__ == "__main__":
    main()
