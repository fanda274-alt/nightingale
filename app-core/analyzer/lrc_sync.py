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
that lines them up, checks that the fit holds in every part of the song (no
run of lines before or after any cut fits clearly better at another shift: an
LRC of another cut or another song fails this; a correct LRC of a song built on
a bar grid, which fits almost as well one bar off, does not), and returns the
corrected windows -- or ``None`` when the LRC doesn't fit, so the
caller aligns the song without windows instead. :func:`follow_placed_lines`
then compares the LRC once more with the lines that alignment placed.

Only numpy is used; the work is a few hundred dot products over a 0.1 s grid.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

# Coarse grid for the search (s). Fine enough for the window placement, which
# only needs to be right to a few tenths of a second (windows are padded).
FIT_HOP = 0.1
# Largest shift between LRC and audio that is searched for (s).
MAX_SHIFT_SECONDS = 25.0
# Tempo ratios tried (audio time = scale * LRC time + shift).
SCALES = tuple(round(1.0 + 0.0025 * k, 4) for k in range(-12, 13))
# Below this correlation the LRC pattern does not describe these vocals.
MIN_FIT_R = 0.35
# A shift or tempo change is applied only when it fits clearly better than the
# LRC at its own tempo, or as written (moved at most NEAR_AS_IS_EARLY_SECONDS
# earlier, for stamps tapped late, or NEAR_AS_IS_LATE_SECONDS later); otherwise
# the LRC is kept as it is.
MIN_GAIN_R = 0.03
NEAR_AS_IS_EARLY_SECONDS = 0.6
NEAR_AS_IS_LATE_SECONDS = 0.2
# A larger shift or a tempo change must stand out from the fits at all other
# shifts (distance above their median in standard deviations), or, for a shift
# at the LRC's own tempo, beat every fit more than AMBIGUOUS_SECONDS away by
# CLEAR_LEAD_R: the regular lines of a slow song fit fairly well at many
# shifts, so the best one can't stand that far above the median...
MIN_PEAK_Z = 3.5
CLEAR_LEAD_R = 0.2
# ...and always beat those by AMBIGUITY_R...
AMBIGUITY_R = 0.03
AMBIGUOUS_SECONDS = 2.0
# ...and every run of SECTION_LINES lines must agree with it: its own best
# shift within SECTION_SEARCH_SECONDS may be more than SECTION_TOLERANCE_SECONDS
# away only if it beats the global one by less than SECTION_GAIN_R. (Noisy in a
# run of near-continuous lines, so not asked of the LRC as written.)
SECTION_LINES = 8
MAX_SECTIONS = 8
SECTION_TOLERANCE_SECONDS = 1.0
SECTION_SEARCH_SECONDS = 4.0
SECTION_GAIN_R = 0.1
# Every part of the song must agree with the global fit. A part is the lines
# before or after a cut (at least PART_LINES lines): an LRC of another cut of
# the song (an extra or missing intro, verse, dance break) fits one part at one
# shift and the rest at another, and so does an LRC of another song. The part's
# own best shift, more than PART_TOLERANCE_SECONDS from the global one (and up
# to PART_SEARCH_SECONDS away), may beat the global one by at most
# PART_GAIN_R * sqrt(PART_LINES / lines in the part): a short part's
# correlation is noisier, a long part's disagreement is real.
#
# The part must also fit at its own shift at least as well as the whole LRC
# fits at the global one: a part of another cut, put where it is sung, fits
# as well as the rest. A correct LRC's repeated chorus can fit somewhat better
# a few bars off (another chorus is sung there) but still worse than the song
# as a whole; rejecting it threw away correct line timings, and the whole-song
# alignment then squeezed or misplaced the repeated lines.
PART_LINES = 8
PART_TOLERANCE_SECONDS = 0.7
PART_GAIN_R = 0.05
# A part's own shift is searched this far either side of the global one (an
# extra 8-bar break in a ballad is longer than MAX_SHIFT_SECONDS).
PART_SEARCH_SECONDS = 40.0
# A line is roughly this long per sung syllable, for the expected-voice mask.
SECONDS_PER_UNIT = 0.3
# A slow song holds its notes up to twice as long. Its lines then fit nowhere
# clearly, and are tried once more at the pace the LRC gives them: the syllables
# take about SUNG_SHARE of a line's time, the rest is a breath.
HELD_SECONDS_PER_UNIT = 0.6
SUNG_SHARE = 0.9
MIN_SUNG_SECONDS = 0.6
# Lines starting this close to (or after) the end of the audio are not sung in it.
END_MARGIN_SECONDS = 0.3
# More than this share of lines outside the audio means another version.
MAX_DROPPED_SHARE = 0.15
# A voice that hardly pauses (held notes, reverb, a second voice) looks the same
# wherever the lines go, so a correct LRC can be rejected above. The whole-song
# alignment that follows then tells: it loses some lines, but puts most where
# they are sung. A line agrees with the LRC when it is placed within
# PLACED_TOLERANCE_SECONDS of the offset most of the PLACED_NEAR_LINES lines on
# either side of it have; the LRC is right when at least MIN_PLACED_SHARE of the
# lines agree. On 20 test songs with such a voice, 14 of the correct LRCs pass and
# 4 of 420 LRCs of other songs.
PLACED_TOLERANCE_SECONDS = 0.5
PLACED_NEAR_LINES = 6
MIN_PLACED_SHARE = 0.5
MIN_PLACED_LINES = 10
# Two misplaced lines can be off by the same time by chance; an offset moves
# lines only when this many share it.
MIN_ANCHOR_LINES = 3
# An aligner starts a line late more often than early, and a window that opens
# late cuts the line off: the lines move by the earlier of those offsets.
PLACED_OFFSET_PERCENTILE = 25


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
    # The worst disagreeing part: its gain over the global fit, its own best
    # shift (s, relative to the global one) and its line count.
    part_gain: float = 0.0
    part_shift: float = 0.0
    part_lines: int = 0
    # How well that part fits at its own shift.
    part_r: float = 0.0
    # Rejected because the lines fit nowhere clearly, not because they disagree.
    unclear: bool = False


_HANGUL = re.compile(r"[가-힣]")
_CJK = re.compile(r"[぀-ヿ㐀-鿿]")
_DIGIT = re.compile(r"[0-9]")
_VOWEL_RUN = re.compile(r"[aeiouyàáâãäåèéêëìíîïòóôõöùúûüý]+", re.IGNORECASE)


def sung_units(text: str) -> int:
    """Rough count of sung syllables in a lyric line (at least 1).

    A digit counts as about one syllable (2002년 is sung 이천이년)."""
    units = len(_HANGUL.findall(text)) + len(_CJK.findall(text)) + len(_DIGIT.findall(text))
    units += len(_VOWEL_RUN.findall(_CJK.sub("", _HANGUL.sub("", text))))
    return max(1, units)


def _expected_voice(
    windows: list[tuple[float, float]], lengths: list[float], scale: float, frames: int, hop: float,
) -> np.ndarray:
    """1.0 where the LRC says singing is heard (on the audio grid, shift 0)."""
    x = np.zeros(frames, dtype=np.float64)
    for (start, end), length in zip(windows, lengths):
        sung = min(end - start, max(MIN_SUNG_SECONDS, length))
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


def _r_curve(x: np.ndarray, a: np.ndarray, lags: np.ndarray, lo: int, hi: int) -> np.ndarray:
    """:func:`_r_at` for every lag in ``lags`` at once (same values)."""
    n = hi - lo
    lags = np.asarray(lags, dtype=np.int64)
    out = np.full(len(lags), -1.0)
    if n < 10 or len(lags) == 0:
        return out
    i0 = np.maximum(lo, -lags)
    i1 = np.minimum(hi, len(a) - lags)
    ok = ((i1 - i0) >= 0.9 * n) & ((i1 - i0) >= 10)
    if not ok.any():
        return out
    lags, i0, i1 = lags[ok], i0[ok], i1[ok]
    # Audio zero-padded on both sides: frames outside it add nothing to the
    # cross term, so the sum over the whole region is the sum over the overlap.
    pad = int(np.abs(lags).max()) + 1
    ap = np.concatenate([np.zeros(pad), a, np.zeros(pad + hi)])
    sxa = sliding_window_view(ap, n)[lo + lags + pad] @ x[lo:hi]
    cx, cx2 = np.concatenate([[0.0], np.cumsum(x)]), np.concatenate([[0.0], np.cumsum(x * x)])
    ca, ca2 = np.concatenate([[0.0], np.cumsum(a)]), np.concatenate([[0.0], np.cumsum(a * a)])
    m = (i1 - i0).astype(np.float64)
    sx, sxx = cx[i1] - cx[i0], cx2[i1] - cx2[i0]
    sa, saa = ca[i1 + lags] - ca[i0 + lags], ca2[i1 + lags] - ca2[i0 + lags]
    vx = sxx / m - (sx / m) ** 2
    va = saa / m - (sa / m) ** 2
    cov = sxa / m - sx * sa / (m * m)
    good = (vx > 1e-18) & (va > 1e-18)
    r = np.zeros(len(lags))
    r[good] = cov[good] / np.sqrt(vx[good] * va[good])
    out[ok] = r
    return out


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
    fit = _fit_lengths(windows, [n * SECONDS_PER_UNIT for n in units], a, active, hop, duration)
    if not fit.unclear:
        return fit
    given = float(np.median([(end - start) / n for (start, end), n in zip(windows, units)]))
    pace = min(HELD_SECONDS_PER_UNIT, SUNG_SHARE * given)
    if pace <= SECONDS_PER_UNIT:
        return fit
    return _fit_lengths(windows, [n * pace for n in units], a, active, hop, duration)


def _fit_lengths(
    windows: list[tuple[float, float]], lengths: list[float], a: np.ndarray, active: np.ndarray, hop: float,
    duration: float,
) -> LrcFit:
    """:func:`fit_line_windows` for lines sung for ``lengths`` seconds each.

    ``a`` is ``active`` on the coarse grid.
    """
    first = min(s for s, _ in windows)
    last = max(e for _, e in windows)
    max_lag = int(MAX_SHIFT_SECONDS / FIT_HOP)

    def region(scale: float) -> tuple[int, int]:
        lo = max(0, int((first - 3.0) * scale / FIT_HOP))
        hi = int(math.ceil((last + 1.0) * scale / FIT_HOP))
        return lo, hi

    # Coarse search over tempo and shift.
    lags = np.arange(-max_lag, max_lag + 1)
    best = (-2.0, 1.0, 0)
    scored: dict[float, np.ndarray] = {}
    for scale in SCALES:
        lo, hi = region(scale)
        x = _expected_voice(windows, lengths, scale, hi + 1, FIT_HOP)
        rs = _r_curve(x, a, lags, lo, hi)
        scored[scale] = rs
        k = int(np.argmax(rs))
        if rs[k] > best[0]:
            best = (float(rs[k]), scale, int(lags[k]))

    r_best, scale, lag = best
    k = int(np.argmax(scored[1.0]))
    if scored[1.0][k] >= r_best - MIN_GAIN_R:
        r_best, scale, lag = float(scored[1.0][k]), 1.0, int(lags[k])
    # The LRC as written, give or take the lag of hand-tapped stamps, is the
    # usual case (the lyrics search already matched title, artist and length).
    near = (lags * FIT_HOP >= -NEAR_AS_IS_EARLY_SECONDS - 1e-9) & (lags * FIT_HOP <= NEAR_AS_IS_LATE_SECONDS + 1e-9)
    k_near = int(np.argmax(np.where(near, scored[1.0], -2.0)))
    r_near, lag_near = float(scored[1.0][k_near]), int(lags[k_near])

    if r_near >= r_best - MIN_GAIN_R and r_near >= MIN_FIT_R:
        scale, lag, r_fit = 1.0, lag_near, r_near
    elif r_best < MIN_FIT_R:
        return LrcFit(None, r=r_best, unclear=True, reason=f"line timings don't follow the vocals (r={r_best:.2f})")
    else:
        # Moving or re-timing the LRC needs more: the fit must stand out from
        # the fits at all other shifts, and clearly beat those far from it (in
        # a song built on a bar grid a shift by whole bars fits almost as well,
        # and a tempo change can absorb an extra bar or two).
        rs_s = scored[scale]
        far = np.abs(lags - lag) * FIT_HOP > AMBIGUOUS_SECONDS
        lead = r_best - float(rs_s[far].max())
        if lead <= AMBIGUITY_R:
            return LrcFit(None, r=r_best, unclear=True, reason="line timings fit the vocals at several shifts")
        valid = rs_s[rs_s > -1.0]
        spread = float(valid.std()) if valid.size > 2 else 0.0
        z_best = (r_best - float(np.median(valid))) / spread if spread > 1e-9 else 0.0
        if z_best < MIN_PEAK_Z and not (scale == 1.0 and lead >= CLEAR_LEAD_R):
            return LrcFit(None, r=r_best, unclear=True, reason=f"no clear shift fits the vocals (z={z_best:.1f})")
        off = _section_off(windows, lengths, a, scale, lag)
        if off is not None:
            return LrcFit(
                None, scale=scale, shift=lag * FIT_HOP, r=r_best,
                reason=f"part of the song is off by {off:+.1f}s from the rest (another version of the song)",
            )
        r_fit = r_best
    shift = lag * FIT_HOP

    # Every part of the song must agree with the global fit; an LRC from a cut
    # with an extra or missing part fits at one shift early and another later.
    lo_all, hi_all = region(scale)
    part_lags = lag + np.arange(-int(PART_SEARCH_SECONDS / FIT_HOP), int(PART_SEARCH_SECONDS / FIT_HOP) + 1)
    part_gain, part_d, part_lines, part_r = _worst_part(windows, lengths, a, scale, lag, part_lags, hi_all)
    if part_gain > PART_GAIN_R and part_r >= r_fit:
        return LrcFit(
            None, scale=scale, shift=shift, r=r_fit,
            part_gain=part_gain, part_shift=part_d * FIT_HOP, part_lines=part_lines, part_r=part_r,
            reason=(
                f"part of the song ({part_lines} lines) fits {part_d * FIT_HOP:+.1f}s off the rest "
                "(another version of the song)"
            ),
        )

    shift = _refine_shift(windows, lengths, np.asarray(active), hop, scale, shift, lo_all, hi_all)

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
    return LrcFit(
        fitted, scale=scale, shift=round(shift, 3), r=r_fit,
        part_gain=part_gain, part_shift=part_d * FIT_HOP, part_lines=part_lines, part_r=part_r,
    )


def _section_off(
    windows: list[tuple[float, float]], lengths: list[float], a: np.ndarray, scale: float, lag: int,
) -> float | None:
    """How far (s) a run of lines is off from a moved or re-timed fit, if any is."""
    order = sorted(range(len(windows)), key=lambda i: windows[i][0])
    n_sections = min(MAX_SECTIONS, len(order) // SECTION_LINES)
    if n_sections < 2:
        return None
    hi_all = int(math.ceil((max(e for _, e in windows) + 1.0) * scale / FIT_HOP))
    x = _expected_voice(windows, lengths, scale, hi_all + 1, FIT_HOP)
    span = int(SECTION_SEARCH_SECONDS / FIT_HOP)
    ds = np.arange(-span, span + 1)
    for part in np.array_split(np.array(order), n_sections):
        s0 = min(windows[i][0] for i in part)
        s1 = max(windows[i][1] for i in part)
        lo = max(0, int((s0 - 2.0) * scale / FIT_HOP))
        hi = min(len(x), int(math.ceil((s1 + 1.0) * scale / FIT_HOP)))
        # Compare every shift on the same frames: those inside the audio at all of them.
        lo, hi = max(lo, span - lag), min(hi, len(a) - lag - span)
        if hi - lo < int(5.0 / FIT_HOP):
            continue
        rs = _r_curve(x, a, lag + ds, lo, hi)
        k = int(np.argmax(rs))
        if abs(ds[k]) * FIT_HOP > SECTION_TOLERANCE_SECONDS and rs[k] - rs[span] > SECTION_GAIN_R:
            return float(ds[k] * FIT_HOP)
    return None


def _worst_part(
    windows: list[tuple[float, float]], lengths: list[float], a: np.ndarray, scale: float, lag: int,
    lags: np.ndarray, frames: int,
) -> tuple[float, int, int, float]:
    """The part (lines before or after a cut) that most prefers another shift.

    Returns ``(gain, d, lines, r)``: how much better the part fits at its own
    best shift ``lag + d`` (``|d|`` above PART_TOLERANCE_SECONDS) than at
    ``lag``, scaled to a PART_LINES-line part (see PART_GAIN_R), and its
    correlation there; ``(0.0, 0, 0, 0.0)`` when the song is too short to split.
    """
    order = sorted(range(len(windows)), key=lambda i: windows[i][0])
    least = min(PART_LINES, len(order) // 2)
    worst = (0.0, 0, 0, 0.0)
    if least < 4:
        return worst
    near = np.abs(lags - lag) <= 1
    far = np.abs(lags - lag) * FIT_HOP > PART_TOLERANCE_SECONDS
    # Every line as a cut up to ~32 cuts (a cut a line off still finds the shift).
    for cut in range(least, len(order) - least + 1, max(1, len(order) // 32)):
        for part in (order[:cut], order[cut:]):
            s0 = min(windows[i][0] for i in part)
            s1 = max(windows[i][1] for i in part)
            lo = max(0, int((s0 - 2.0) * scale / FIT_HOP))
            hi = min(frames, int(math.ceil((s1 + 1.0) * scale / FIT_HOP)))
            x = _expected_voice([windows[i] for i in part], [lengths[i] for i in part], scale, frames + 1, FIT_HOP)
            rs = _r_curve(x, a, lags, lo, hi)
            if rs[near].max() <= -1.0:
                continue
            alt = int(np.argmax(np.where(far, rs, -2.0)))
            gain = (float(rs[alt]) - float(rs[near].max())) * math.sqrt(len(part) / PART_LINES)
            if gain > worst[0]:
                worst = (gain, int(lags[alt]) - lag, len(part), float(rs[alt]))
    return worst


def _refine_shift(
    windows: list[tuple[float, float]], lengths: list[float], active: np.ndarray, hop: float,
    scale: float, shift: float, lo: int, hi: int,
) -> float:
    """Refine a non-zero shift to the activity frame size around the coarse result."""
    if shift == 0.0:
        return 0.0
    step = max(1, int(round(FIT_HOP / hop)))
    lo, hi = lo * step, hi * step
    x = _expected_voice(windows, lengths, scale, hi + 1, hop)
    a = active.astype(np.float64)
    base = int(round(shift / hop))
    best = (-2.0, base)
    for d in range(-step, step + 1):
        r = _r_at(x, a, base + d, lo, hi)
        if r > best[0]:
            best = (r, base + d)
    return best[1] * hop


def follow_placed_lines(
    windows: list[tuple[float, float]], placed: dict[int, float], duration: float,
) -> list[tuple[float, float]] | None:
    """The LRC ``windows`` moved to where an alignment of the whole song put the lines.

    ``placed`` maps a line to the start the alignment gave it. A line that agrees
    with enough lines around it moves with them. Any other (misplaced, or not in
    ``placed``) moves with the nearest line that does, on its side of the longest
    pause between two: another cut's extra time is an interlude's.
    ``None`` when too few lines agree: the LRC is not of this recording, or the
    alignment is no better.
    """
    lines = sorted(placed)
    if len(lines) < MIN_PLACED_LINES:
        return None
    offs = np.array([placed[i] - windows[i][0] for i in lines])
    agreed = 0
    anchors: dict[int, float] = {}
    for k, line in enumerate(lines):
        near = offs[max(0, k - PLACED_NEAR_LINES):k + PLACED_NEAR_LINES + 1]
        close = np.abs(near[:, None] - near) <= PLACED_TOLERANCE_SECONDS
        common = near[close[close.sum(axis=1).argmax()]]
        if abs(offs[k] - np.median(common)) <= PLACED_TOLERANCE_SECONDS:
            agreed += 1
            if len(common) >= MIN_ANCHOR_LINES:
                anchors[line] = float(np.percentile(common, PLACED_OFFSET_PERCENTILE))
    if not anchors or agreed < MIN_PLACED_SHARE * len(windows):
        return None

    known = sorted(anchors)
    offsets = []
    for i in range(len(windows)):
        before = max((k for k in known if k <= i), default=known[0])
        after = min((k for k in known if k >= i), default=known[-1])
        split = max(range(before, after), key=lambda k: windows[k + 1][0] - windows[k][0], default=before)
        offsets.append(anchors[before if i <= split else after])
    starts = [max(0.0, start + offset) for (start, _), offset in zip(windows, offsets)]
    starts = np.maximum.accumulate(starts).tolist()
    if starts[-1] >= duration - END_MARGIN_SECONDS:
        return None
    moved = []
    for start, following, (lrc_start, lrc_end) in zip(starts, starts[1:] + [duration], windows):
        end = min(duration, start + lrc_end - lrc_start)
        if following > start:
            end = min(end, following)
        moved.append((round(start, 3), round(end, 3)))
    return moved
