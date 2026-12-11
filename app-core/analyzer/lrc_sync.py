"""Check LRC line timings against the vocal stem before trusting them.

LRCLIB's synced lyrics give each line a start time, which lets alignment search
each line only near where it is sung (more accurate, and far less CPU and RAM
than aligning the whole song at once). But the LRC may come from another
release of the song: a music-video cut with a longer intro, a radio edit, a
slightly faster master. Used as-is, every window would then sit in the wrong
place and the aligner, which always places every character somewhere inside
its window, would time the whole song wrong without any sign of failure.

:func:`fit_line_windows` compares where the LRC says lines are sung with where
the vocal stem actually sounds, finds the shift (and small tempo difference)
that lines them up, checks that the fit holds in every part of the song, and
returns the corrected windows -- or ``None`` when the LRC doesn't fit, so the
caller aligns the song without windows instead.

Only numpy is used; the work is a few hundred dot products over a 0.1 s grid.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

# Coarse grid for the search (s). Fine enough for the window placement, which
# only needs to be right to a few tenths of a second (windows are padded).
FIT_HOP = 0.1
# Largest shift between LRC and audio that is searched for (s).
MAX_SHIFT_SECONDS = 25.0
# Tempo ratios tried (audio time = scale * LRC time + shift).
SCALES = tuple(round(1.0 + 0.0025 * k, 4) for k in range(-12, 13))
# Below this correlation the LRC pattern does not describe these vocals.
MIN_FIT_R = 0.35
# The best fit must also stand out from the fits at other shifts: its distance
# above their median, in standard deviations. A shifted or re-timed LRC needs
# MIN_PEAK_Z; the LRC as written (the usual case, since the lyrics search
# already matched title, artist and length) only MIN_PEAK_Z_AS_IS.
MIN_PEAK_Z = 3.5
MIN_PEAK_Z_AS_IS = 2.5
# A shift/tempo change is applied only when it fits clearly better than the
# LRC as written; otherwise the LRC is kept as it is.
MIN_GAIN_R = 0.03
# Another fit this close to the best, but more than AMBIGUOUS_SECONDS away,
# makes the best one ambiguous (e.g. a shift by one repeated phrase).
AMBIGUITY_R = 0.03
AMBIGUOUS_SECONDS = 2.0
# Each part of the song must agree with the global fit to within this (s)...
SECTION_TOLERANCE_SECONDS = 1.0
# ...searched this far around it (s)...
SECTION_SEARCH_SECONDS = 4.0
# ...and only counts as disagreeing when its own best fit beats the global one
# by this much (a part with little vocal structure has no clear best).
SECTION_GAIN_R = 0.1
SECTION_LINES = 8
MAX_SECTIONS = 8
# A line is roughly this long per sung syllable, for the expected-voice mask.
SECONDS_PER_UNIT = 0.3
MIN_SUNG_SECONDS = 0.6
# Lines starting this close to (or after) the end of the audio are not sung in it.
END_MARGIN_SECONDS = 0.3
# More than this share of lines outside the audio means another version.
MAX_DROPPED_SHARE = 0.15


@dataclass
class LrcFit:
    """Outcome of :func:`fit_line_windows`.

    ``windows`` is ``None`` when the LRC was rejected. Otherwise it has one
    entry per input line: the corrected ``(start, end)``, or ``None`` for a
    line that falls outside the audio (not sung in this recording).
    """

    windows: list[tuple[float, float] | None] | None
    scale: float = 1.0
    shift: float = 0.0
    r: float = 0.0
    reason: str = ""
    section_shifts: list[float] = field(default_factory=list)


_HANGUL = re.compile(r"[가-힣]")
_CJK = re.compile(r"[぀-ヿ㐀-鿿]")
_VOWEL_RUN = re.compile(r"[aeiouyàáâãäåèéêëìíîïòóôõöùúûüý]+", re.IGNORECASE)


def sung_units(text: str) -> int:
    """Rough count of sung syllables in a lyric line (at least 1)."""
    units = len(_HANGUL.findall(text)) + len(_CJK.findall(text))
    units += len(_VOWEL_RUN.findall(_CJK.sub("", _HANGUL.sub("", text))))
    return max(1, units)


def _expected_voice(
    windows: list[tuple[float, float]], units: list[int], scale: float, frames: int, hop: float,
) -> np.ndarray:
    """1.0 where the LRC says singing is heard (on the audio grid, shift 0)."""
    x = np.zeros(frames, dtype=np.float64)
    for (start, end), n in zip(windows, units):
        sung = min(end - start, max(MIN_SUNG_SECONDS, n * SECONDS_PER_UNIT))
        a = int(round(start * scale / hop))
        b = int(round((start + sung) * scale / hop))
        a, b = max(0, a), min(frames, max(b, a + 1))
        if a < frames:
            x[a:b] = 1.0
    return x


def _pearson(x: np.ndarray, a: np.ndarray) -> float:
    if x.size < 2:
        return 0.0
    xs, as_ = x.std(), a.std()
    if xs <= 1e-9 or as_ <= 1e-9:
        return 0.0
    return float(((x - x.mean()) * (a - a.mean())).mean() / (xs * as_))


def _r_at(x: np.ndarray, a: np.ndarray, lag: int, lo: int, hi: int) -> float:
    """Correlation of expected ``x[lo:hi]`` with the audio shifted by ``lag`` frames.

    Frames that land outside the audio are left out; when more than a tenth
    of the region does, the fit is not counted.
    """
    i0, i1 = max(lo, -lag), min(hi, len(a) - lag)
    if i1 - i0 < 0.9 * (hi - lo) or i1 - i0 < 10:
        return -1.0
    return _pearson(x[i0:i1], a[i0 + lag:i1 + lag])


def _downsample(active: np.ndarray, hop: float, fit_hop: float) -> np.ndarray:
    step = max(1, int(round(fit_hop / hop)))
    usable = (len(active) // step) * step
    if usable == 0:
        return np.zeros(0)
    return active[:usable].astype(np.float64).reshape(-1, step).mean(axis=1)


def fit_line_windows(
    windows: list[tuple[float, float]],
    texts: list[str],
    active: np.ndarray,
    hop: float,
    duration: float,
) -> LrcFit:
    """Fit LRC line windows to the vocal stem's voice-activity flags.

    ``active`` is :func:`audio.vocal_activity` (one bool per ``hop`` seconds),
    ``duration`` the audio length. See the module docstring.
    """
    if not windows:
        return LrcFit(None, reason="no line timings")
    a = _downsample(np.asarray(active), hop, FIT_HOP)
    if a.size < 20 or a.std() <= 1e-9:
        return LrcFit(None, reason="no usable vocal activity")
    units = [sung_units(t) for t in texts]

    first = min(s for s, _ in windows)
    last = max(e for _, e in windows)
    max_lag = int(MAX_SHIFT_SECONDS / FIT_HOP)

    def region(scale: float) -> tuple[int, int]:
        lo = max(0, int((first - 3.0) * scale / FIT_HOP))
        hi = int(math.ceil((last + 1.0) * scale / FIT_HOP))
        return lo, hi

    # Coarse search over tempo and shift.
    best = (-2.0, 1.0, 0)
    scored: dict[float, tuple[np.ndarray, np.ndarray]] = {}
    for scale in SCALES:
        lo, hi = region(scale)
        x = _expected_voice(windows, units, scale, hi + 1, FIT_HOP)
        lags = np.arange(-max_lag, max_lag + 1)
        rs = np.array([_r_at(x, a, int(k), lo, hi) for k in lags])
        scored[scale] = (lags, rs)
        k = int(np.argmax(rs))
        if rs[k] > best[0]:
            best = (float(rs[k]), scale, int(lags[k]))

    r_best, scale, lag = best
    lags1, rs1 = scored[1.0]
    r_identity = float(rs1[max_lag])

    if r_best < MIN_FIT_R:
        return LrcFit(None, r=r_best, reason=f"line timings don't follow the vocals (r={r_best:.2f})")

    lags_s, rs_s = scored[scale]
    far = np.abs(lags_s - lag) * FIT_HOP > AMBIGUOUS_SECONDS
    ambiguous = bool(far.any() and rs_s[far].max() >= r_best - AMBIGUITY_R)

    valid = rs_s[rs_s > -1.0]
    spread = float(valid.std()) if valid.size > 2 else 0.0
    z_best = (r_best - float(np.median(valid))) / spread if spread > 1e-9 else 0.0
    if r_identity >= r_best - MIN_GAIN_R and r_identity >= MIN_FIT_R:
        valid1 = rs1[rs1 > -1.0]
        spread1 = float(valid1.std()) if valid1.size > 2 else 0.0
        z_identity = (r_identity - float(np.median(valid1))) / spread1 if spread1 > 1e-9 else 0.0
        if z_identity < MIN_PEAK_Z_AS_IS:
            return LrcFit(None, r=r_identity, reason=f"line timings barely fit the vocals (z={z_identity:.1f})")
        scale, lag, r_fit = 1.0, 0, r_identity
    elif ambiguous:
        return LrcFit(None, r=r_best, reason="line timings fit the vocals at several shifts")
    elif z_best < MIN_PEAK_Z:
        return LrcFit(None, r=r_best, reason=f"no clear shift fits the vocals (z={z_best:.1f})")
    else:
        r_fit = r_best
    shift = lag * FIT_HOP

    # Every part of the song must agree with the global fit; an LRC from a cut
    # with an extra or missing part fits at one shift early and another later.
    order = sorted(range(len(windows)), key=lambda i: windows[i][0])
    n_sections = min(MAX_SECTIONS, len(order) // SECTION_LINES)
    lo_all, hi_all = region(scale)
    x = _expected_voice(windows, units, scale, hi_all + 1, FIT_HOP)
    span = int(SECTION_SEARCH_SECONDS / FIT_HOP)
    section_shifts: list[float] = []
    for part in np.array_split(np.array(order), max(1, n_sections)) if n_sections >= 2 else []:
        s0 = min(windows[i][0] for i in part)
        s1 = max(windows[i][1] for i in part)
        lo = max(0, int((s0 - 2.0) * scale / FIT_HOP))
        hi = min(len(x), int(math.ceil((s1 + 1.0) * scale / FIT_HOP)))
        # Compare every shift on the same frames: those inside the audio at all of them.
        lo, hi = max(lo, span - lag), min(hi, len(a) - lag - span)
        if hi - lo < int(5.0 / FIT_HOP):
            continue
        local = [(_r_at(x, a, lag + d, lo, hi), d) for d in range(-span, span + 1)]
        r_here = _r_at(x, a, lag, lo, hi)
        r_local, d_best = max(local)
        section_shifts.append(round(shift + d_best * FIT_HOP, 2))
        if abs(d_best) * FIT_HOP > SECTION_TOLERANCE_SECONDS and r_local - r_here > SECTION_GAIN_R:
            return LrcFit(
                None, scale=scale, shift=shift, r=r_fit, section_shifts=section_shifts,
                reason=(
                    f"part of the song is off by {d_best * FIT_HOP:+.1f}s from the rest "
                    "(another version of the song)"
                ),
            )

    shift = _refine_shift(windows, units, np.asarray(active), hop, scale, shift, lo_all, hi_all)

    fitted: list[tuple[float, float] | None] = []
    dropped = 0
    for start, end in windows:
        s = scale * start + shift
        e = scale * end + shift
        if e <= 0.0 or s >= duration - END_MARGIN_SECONDS:
            fitted.append(None)
            dropped += 1
            continue
        fitted.append((round(max(0.0, s), 3), round(min(duration, e), 3)))
    if dropped > MAX_DROPPED_SHARE * len(windows):
        return LrcFit(
            None, scale=scale, shift=shift, r=r_fit,
            reason=f"{dropped} of {len(windows)} lines fall outside the audio",
        )
    return LrcFit(fitted, scale=scale, shift=round(shift, 3), r=r_fit, section_shifts=section_shifts)


def _refine_shift(
    windows: list[tuple[float, float]], units: list[int], active: np.ndarray, hop: float,
    scale: float, shift: float, lo: int, hi: int,
) -> float:
    """Refine a non-zero shift to the activity frame size around the coarse result."""
    if shift == 0.0:
        return 0.0
    step = max(1, int(round(FIT_HOP / hop)))
    lo, hi = lo * step, hi * step
    x = _expected_voice(windows, units, scale, hi + 1, hop)
    a = active.astype(np.float64)
    base = int(round(shift / hop))
    best = (-2.0, base)
    for d in range(-step, step + 1):
        r = _r_at(x, a, base + d, lo, hi)
        if r > best[0]:
            best = (r, base + d)
    return best[1] * hop
