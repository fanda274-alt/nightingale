"""Lightweight key detection for pitch-class output (e.g. C, F#m)."""

import math

import numpy as np
import whisperx

from audio import ALIGNMENT_SAMPLE_RATE

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
KRUMHANSL_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
KRUMHANSL_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


# Frames per FFT batch in _pc_profile: 256 x 4096 float64 ~ 8 MB at a time.
_FRAME_BATCH = 256


def _pitch_class_bins(frame: int, sr: int, min_hz: float = 40.0, max_hz: float = 5000.0):
    """(bin indices, pitch class per bin) for FFT bins within [min_hz, max_hz]."""
    freqs = np.fft.rfftfreq(frame, 1.0 / sr)
    idx = np.nonzero((freqs >= min_hz) & (freqs <= max_hz))[0]
    midi = np.array([int(round(69 + 12 * math.log2(freqs[i] / 440.0))) for i in idx])
    return idx, midi % 12


def _pc_profile(audio: np.ndarray, sr: int = ALIGNMENT_SAMPLE_RATE) -> np.ndarray:
    """Normalized 12-bin chroma: FFT magnitudes summed per pitch class.

    Vectorized in frame batches; the per-bin Python loop it replaces took
    several seconds per song on a 4-core CPU.
    """
    frame = 4096
    hop = 1024
    if len(audio) < frame:
        return np.zeros(12, dtype=np.float64)

    audio = np.asarray(audio, dtype=np.float32)
    win = np.hanning(frame)
    bins, pitch_class = _pitch_class_bins(frame, sr)
    chroma = np.zeros(12, dtype=np.float64)

    starts = np.arange(0, len(audio) - frame, hop)
    offsets = np.arange(frame)
    for b in range(0, len(starts), _FRAME_BATCH):
        batch = starts[b:b + _FRAME_BATCH]
        frames = audio[batch[:, None] + offsets[None, :]] * win
        mags = np.abs(np.fft.rfft(frames, axis=1))[:, bins]
        chroma += np.bincount(pitch_class, weights=mags.sum(axis=0), minlength=12)

    total = float(chroma.sum())
    if total > 0:
        chroma /= total
    return chroma


DEFAULT_KEY = "C"
"""What :func:`detect_key` answers when no key could be found."""


def detect_key_or_none(audio_path: str):
    """The song's key (e.g. ``"C"``, ``"F#m"``), or ``None`` when it could not
    be found: the audio did not load, was silent or too short."""
    try:
        audio = whisperx.load_audio(audio_path)
        if audio is None or len(audio) == 0:
            return None

        profile = _pc_profile(audio)
        if not profile.sum() > 0:
            return None

        best_score = float("-inf")
        best_key = None

        for i, note in enumerate(NOTE_NAMES):
            score_major = float(np.dot(profile, np.roll(KRUMHANSL_MAJOR, i)))
            if score_major > best_score:
                best_score = score_major
                best_key = note

            score_minor = float(np.dot(profile, np.roll(KRUMHANSL_MINOR, i)))
            if score_minor > best_score:
                best_score = score_minor
                best_key = f"{note}m"

        return best_key
    except Exception as e:
        print(f"[nightingale:LOG] Key detection failed: {e!r}", flush=True)
        return None


def detect_key(audio_path: str) -> str:
    """Like :func:`detect_key_or_none`, but ``DEFAULT_KEY`` when no key was found."""
    return detect_key_or_none(audio_path) or DEFAULT_KEY
