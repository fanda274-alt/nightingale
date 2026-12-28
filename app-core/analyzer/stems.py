"""Stem separation: lead vocals + instrumental."""

import os
import wave

import numpy as np
import soundfile as sf
import torch

import ai_models
import resources
from audio import run_ffmpeg
from gpu import gpu_model
from whisper_compat import progress

KARAOKE_MODEL = "mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt"


MAX_SEPARATION_SECONDS = 30 * 60
"""Longest song stem separation takes on. Both separators hold the whole song
in memory several times over (input, scaled copies, every separated source),
about 4 MB per second of audio on CPU: a 2-hour recording needs ~30 GB and on
an 8 GB PC paged Windows to a standstill for hours instead of failing, since
paging raises no out-of-memory error. Low-memory PCs take on less (see
:func:`separation_limit`)."""


def separation_limit() -> float:
    """Longest song (seconds) separation takes on with the active resource profile."""
    cap = resources.max_separation_secs()
    return MAX_SEPARATION_SECONDS if cap is None else min(cap, MAX_SEPARATION_SECONDS)


def _check_decoded_length(wav_path: str, max_seconds: float) -> None:
    """Raise a plain error when the decoded song is empty or too long to separate.

    A WAV whose data is empty (or a corrupt file ffmpeg decoded to nothing)
    otherwise failed deep inside the separator with an unrelated tensor error.
    """
    with wave.open(wav_path, "rb") as w:
        frames, rate = w.getnframes(), w.getframerate()
    if frames == 0:
        raise RuntimeError("The file has no audio that could be decoded (empty or damaged)")
    if frames > max_seconds * rate:
        raise RuntimeError(
            f"The song is too long to separate (over {max_seconds / 60:.0f} minutes); "
            "trim it to the part you want to sing"
        )


def _ensure_wav(audio_path: str, work_dir: str) -> str:
    """Convert input audio to 44.1 kHz stereo WAV so plain `soundfile` can decode it.

    We deliberately avoid `torchaudio.load`/`torchaudio.save` here: in
    torchaudio >= 2.9 those go through `torchcodec`, which `dlopen`s the
    FFmpeg shared libraries (`libavcodec.so.X`, ...). Our vendor dir only
    ships a static `ffmpeg` binary, and target machines aren't guaranteed to
    have the FFmpeg shared libs installed, so torchcodec fails to load.
    """
    # A .wav is converted too: Demucs needs exactly stereo 44.1 kHz, and a mono
    # or 48 kHz WAV from the user's library crashed or skewed separation.
    wav_path = os.path.join(work_dir, "input.wav")
    # Decoding stops a second past the limit, so a recording hours long is
    # neither decoded whole nor written as a multi-GB WAV just to be refused.
    limit = separation_limit()
    run_ffmpeg(["-y", "-i", audio_path, "-t", str(limit + 1),
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", wav_path], "Audio decode")
    _check_decoded_length(wav_path, limit)
    return wav_path


def _load_wav_as_tensor(path: str) -> tuple[torch.Tensor, int]:
    """Load a WAV file as a (channels, frames) float32 tensor via soundfile."""
    data, sr = sf.read(path, dtype="float32", always_2d=True)
    tensor = torch.from_numpy(np.ascontiguousarray(data.T))
    return tensor, sr


def _save_wav_pcm16(wav: torch.Tensor, path: str, samplerate: int) -> None:
    """Save a (channels, frames) tensor as 16-bit PCM WAV with rescale clipping."""
    wav = wav.detach().cpu().to(torch.float32)
    peak = float(wav.abs().max().item())
    if peak > 1.0:
        wav = wav / (1.01 * peak)
    sf.write(path, wav.numpy().T, samplerate, subtype="PCM_16")


def separate_stems(audio_path: str, work_dir: str, device: str) -> tuple[str, str]:
    """Run Demucs to separate vocals and instrumental stems.

    Returns (vocals_path, instrumental_path).
    """
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    vocals_path = os.path.join(work_dir, "vocals.wav")
    instrumental_path = os.path.join(work_dir, "instrumental.wav")
    actual_device = torch.device(device if device != "mps" else "cpu")

    with gpu_model("demucs") as held:
        progress(5, "Loading Demucs model...")
        model = get_model("htdemucs")
        held.append(model)
        model.to(actual_device)

        progress(10, "Loading audio file...")
        load_path = _ensure_wav(audio_path, work_dir)
        wav, sr = _load_wav_as_tensor(load_path)
        wav = wav.to(actual_device)

        ref = wav.mean(0)
        wav_centered = wav - ref.mean()
        wav_scaled = wav_centered / ref.abs().max().clamp(min=1e-8)

        progress(15, "Separating vocals from instrumentals...")
        # shifts=1 is one randomly offset pass, not an average; shifts=0 gives
        # the same quality without padding/copying the whole song again, which
        # matters on low-memory CPU machines (see resources.py). CPU tiers
        # also overlap the windows less, which saves ~16% of the work.
        sources = apply_model(
            model, wav_scaled[None], device=actual_device,
            shifts=resources.demucs_shifts(), overlap=resources.demucs_overlap(),
        )[0]

        source_names = model.sources
        vocals_idx = source_names.index("vocals")
        # Drop this frame's reference so gpu_model's cleanup frees the model.
        del model

        vocals = sources[vocals_idx] * ref.abs().max() + ref.mean()
        instrumental = wav - vocals

        progress(45, "Saving separated stems...")
        vocals_cpu = vocals.detach().cpu()
        instrumental_cpu = instrumental.detach().cpu()

        del wav, sources, wav_centered, wav_scaled, ref, vocals, instrumental

        _save_wav_pcm16(vocals_cpu, vocals_path, sr)
        _save_wav_pcm16(instrumental_cpu, instrumental_path, sr)
        del vocals_cpu, instrumental_cpu

    progress(50, "Stem separation complete")
    return vocals_path, instrumental_path


def _resolve_separator_output(output_files: list[str], work_dir: str, stem_tag: str) -> str | None:
    """Find an output file matching the given stem tag (e.g. '(Vocals)')."""
    for f in output_files:
        full = f if os.path.isabs(f) else os.path.join(work_dir, f)
        if os.path.isfile(full) and stem_tag in f:
            return full
    return None


def _separator_kwargs(separator_cls, models_dir: str, work_dir: str) -> dict:
    """Constructor kwargs for audio-separator, adding low-memory/CPU options
    only when the installed version accepts them."""
    kwargs = {"model_file_dir": models_dir, "output_dir": work_dir}
    try:
        import inspect

        params = inspect.signature(separator_cls.__init__).parameters
    except (TypeError, ValueError):
        params = {}
    accepted = set(params)
    default_mdxc = params["mdxc_params"].default if "mdxc_params" in params else None
    mdxc = resources.mdxc_params(default_mdxc)
    if mdxc is not None:
        # The Roformer karaoke model runs every chunk/overlap samples; the
        # library default overlap=8 makes it 4x slower on CPU than overlap=2.
        if "mdxc_params" in accepted:
            kwargs["mdxc_params"] = mdxc
        # Writes stems with soundfile instead of pydub, which keeps another
        # full copy of the song in memory.
        if "use_soundfile" in accepted:
            kwargs["use_soundfile"] = True
    return kwargs


def _separator_files(folder: str) -> tuple[str, str]:
    """The weights in ``folder`` and the path of their settings."""
    names = sorted(os.listdir(folder))
    weights = next(name for name in names if name.endswith(".ckpt"))
    config = next(name for name in names if name.endswith(".yaml"))
    return weights, os.path.join(folder, config)


def separate_stems_uvr(audio_path: str, work_dir: str, models_dir: str) -> tuple[str, str]:
    """Separate lead vocals from everything else using the UVR karaoke model.

    The karaoke model isolates lead vocals, leaving backing vocals in the
    instrumental stem — ideal for karaoke playback and cleaner alignment.

    Returns (vocals_path, instrumental_path).
    """
    from audio_separator.separator import Separator

    with gpu_model("uvr-karaoke") as held:
        progress(5, "Loading karaoke separation model...")

        def load(folder, model=KARAOKE_MODEL, config=None):
            separator = Separator(**_separator_kwargs(Separator, folder, work_dir))
            if config:
                # It only knows the models of its own list, which it gets from
                # the internet.
                separator.download_model_files = lambda _: (
                    model, "MDXC", model, os.path.join(folder, model), config,
                )
            separator.load_model(model)
            return separator

        separator = ai_models.load(
            "karaoke_separator",
            lambda folder: load(folder, *_separator_files(folder)),
            lambda: load(models_dir),
        )
        held.append(separator)

        progress(15, "Preparing audio for stem separation...")
        load_path = _ensure_wav(audio_path, work_dir)
        progress(20, "Separating vocals from instrumentals...")
        output_files = separator.separate(load_path)
        # Drop this frame's reference so gpu_model's cleanup frees the model
        # (~3 GB peak with Roformer) before the stems are encoded and the
        # next stage loads its own model.
        del separator

    print(f"[nightingale:LOG] Separator outputs: {output_files}", flush=True)

    vocals = _resolve_separator_output(output_files, work_dir, "(Vocals)")
    instrumental = _resolve_separator_output(output_files, work_dir, "(Instrumental)")

    if not vocals or not instrumental:
        raise RuntimeError(f"Expected Vocals and Instrumental stems, got: {output_files}")

    progress(50, "Stem separation complete")
    return vocals, instrumental
