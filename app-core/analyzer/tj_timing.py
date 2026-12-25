"""Lyric timing from a TJ노래방 karaoke video of the same song.

TJ karaoke videos already colour each lyric line in time with the music: the
text is drawn in one colour and a second colour wipes across it, left to
right, as it is sung. This module reads that wipe from the picture and turns
it into the analyzer's transcript words:

1. ``learn_palette`` watches a low-frame-rate pass for pixels that switch from
   one steady colour to another steady colour. The commonest switch is the
   wipe (unsung colour -> sung colour) and the rows where it happens are the
   lyric lines on screen.
2. ``read_wipes`` decodes only those rows at the full frame rate, finds where
   the wipe front is in every frame, cuts each screen row into the lines shown
   one after another, and splits each line into words at the gaps between
   them. Every pixel column of a line gets the time the wipe reached it.
3. ``match_lines`` finds which fetched lyric words each screen line shows by
   its width (a Hangul syllable is about as wide as any other) and by where
   the gaps between words are, so no text recognition model is needed. Words
   inside a line are placed in proportion to their width, snapped to the
   gaps seen on screen.
4. ``sync_map`` maps the video's time onto the original recording: TJ records
   its own backing track, so the intro and tempo can differ a little. Both
   soundtracks are compared by their chroma (which notes sound) with dynamic
   time warping.

Everything here is numpy and ffmpeg on the CPU. Any step that does not look
right raises :class:`TjTimingError`, and the caller falls back to the usual
speech-model alignment.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from lrc_sync import SECONDS_PER_UNIT, sung_units

# ---------------------------------------------------------------------------
# Errors and logging
# ---------------------------------------------------------------------------


class TjTimingError(RuntimeError):
    """The video could not give trustworthy timing; use another method."""


def _log(msg: str) -> None:
    print(f"[nightingale:LOG] TJ timing: {msg}", flush=True)


def _ffmpeg() -> str:
    return os.environ.get("FFMPEG_PATH", "ffmpeg")


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------

_VIDEO_RE = re.compile(r"Stream #\S+.*Video:.*?(\d{2,5})x(\d{2,5})")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?) fps")
_TBR_RE = re.compile(r"(\d+(?:\.\d+)?)(k?) tbr")
_DURATION_RE = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")


@dataclass
class VideoInfo:
    width: int
    height: int
    fps: float  # average frame rate
    duration: float
    tbr: float = 0.0  # ffmpeg's guess of the base frame rate (0: not given)
    has_audio: bool = True  # the file has a soundtrack (needed to sync to the song)

    @property
    def variable(self) -> bool:
        """Frames are not evenly spaced (dropped or held frames): the average
        frame rate is below the base rate the timestamps are laid out on."""
        return self.fps > 0 and self.tbr > 0 and abs(self.fps - self.tbr) > VFR_TOLERANCE * self.tbr


def probe_video(path: str) -> VideoInfo:
    """Size, frame rate and length from ffmpeg's own header dump (no ffprobe needed)."""
    proc = subprocess.run(
        [_ffmpeg(), "-hide_banner", "-i", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    text = proc.stderr
    if _access_denied(text):
        # Held open by another program (an antivirus scanning the new file):
        # says nothing about the video, which may be read on a later try.
        raise PermissionError(f"the karaoke video could not be opened: {os.path.basename(path)}")
    size = None
    fps = 30.0
    tbr = 0.0
    for line in text.splitlines():
        if "Video:" in line and size is None:
            m = _VIDEO_RE.search(line)
            if m:
                size = (int(m.group(1)), int(m.group(2)))
                f = _FPS_RE.search(line)
                if f:
                    fps = float(f.group(1))
                r = _TBR_RE.search(line)
                if r:
                    tbr = float(r.group(1)) * (1000.0 if r.group(2) else 1.0)
    if size is None:
        raise TjTimingError("no video stream in the karaoke video")
    dur = 0.0
    m = _DURATION_RE.search(text)
    if m:
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    has_audio = any("Audio:" in line and line.lstrip().startswith("Stream #") for line in text.splitlines())
    return VideoInfo(size[0], size[1], fps, dur, tbr, has_audio)


def _access_denied(stderr: str) -> bool:
    """ffmpeg could not open the file at all because access to it was denied."""
    return "Stream #" not in stderr and "Permission denied" in stderr


VFR_TOLERANCE = 0.005  # average frame rate this far (share) below the base rate: variable frame rate
_SHOWINFO_RE = re.compile(r"\bn:\s*(\d+)\s+pts:\s*-?\d+\s+pts_time:\s*(-?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)")


def _read_frame_times(stream, times: list[float]) -> None:
    """Collect showinfo's ``pts_time`` of each frame (in order) from ffmpeg's log."""
    for raw in iter(stream.readline, b""):
        if b"pts_time:" not in raw:
            continue
        m = _SHOWINFO_RE.search(raw.decode("utf-8", "replace"))
        if m and int(m.group(1)) == len(times):
            times.append(float(m.group(2)))


def iter_frames(path: str, fps: float, out_w: int, out_h: int, crop: tuple[int, int, int, int] | None = None,
                packed: bool = False, times: list[float] | None = None):
    """Yield RGB frames (``out_h x out_w x 3`` uint8) at a fixed ``fps``.

    ``crop`` is ``(x, y, w, h)`` in source pixels, applied before scaling. The
    i-th frame shows the picture at ``i / fps`` seconds. With ``packed`` the
    frames are ``out_h x out_w`` uint16 RGB565 instead (a third less to pipe,
    and one table lookup classifies a pixel, see :func:`classify_packed`).

    With ``times`` (a list, filled in as frames are read; complete once the
    frames run out) the video's own frames are given as they are, at most
    ``fps`` of them a second, and ``times[i]`` is the time the i-th one is
    shown, from its timestamp. For variable frame rate videos, where evenly
    spaced frames would be up to a frame interval off.
    """
    filters = [] if times is not None else [f"fps={fps}"]
    if times is not None:
        # Thin a fast base rate (keeping each frame's own time), not a slower one.
        filters.append(f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{0.95 / fps:.6f})'")
    if crop is not None:
        cx, cy, cw, ch = crop
        filters.append(f"crop={cw}:{ch}:{cx}:{cy}")
    filters.append(f"scale={out_w}:{out_h}:flags=area")
    if times is not None:
        filters.append("showinfo")
    cmd = [_ffmpeg(), "-v", "info" if times is not None else "error", "-nostats", "-nostdin", "-i", path,
           "-an", "-sn", "-vf", ",".join(filters)]
    if times is not None:
        cmd += ["-fps_mode", "passthrough"]
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgb565le" if packed else "rgb24", "-"]
    bpp = 2 if packed else 3
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE if times is not None else subprocess.DEVNULL,
                            bufsize=out_w * out_h * bpp * 8)
    reader = None
    if times is not None:
        reader = threading.Thread(target=_read_frame_times, args=(proc.stderr, times), daemon=True)
        reader.start()
    size = out_w * out_h * bpp
    try:
        assert proc.stdout is not None
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            if packed:
                yield np.frombuffer(buf, dtype="<u2").reshape(out_h, out_w)
            else:
                yield np.frombuffer(buf, dtype=np.uint8).reshape(out_h, out_w, 3)
    finally:
        if proc.stdout:
            proc.stdout.close()
        proc.kill()
        proc.wait()
        if reader is not None:
            reader.join(timeout=10)
            if proc.stderr:
                proc.stderr.close()


def load_audio(path: str, sr: int = 22050, on_video_clock: bool = False) -> np.ndarray:
    """Mono float32 audio through ffmpeg.

    ``on_video_clock``: sample 0 is time 0 of the file, as frame 0 of
    :func:`iter_frames` is. ffmpeg pads the video to that time (constant frame
    rate output) but starts the audio at its own first sample, so a soundtrack
    whose stream starts later (an edit list, a muxer delay) would otherwise
    sit that much early against the picture.
    """
    cmd = [_ffmpeg(), "-v", "error", "-nostdin", "-i", path, "-vn", "-ac", "1", "-ar", str(sr)]
    if on_video_clock:
        cmd += ["-af", "aresample=async=1:first_pts=0"]
    cmd += ["-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        if _access_denied((proc.stderr or b"").decode("utf-8", "replace")):
            # As in probe_video: a file held by another program is not unreadable.
            raise PermissionError(f"could not open {os.path.basename(path)} to read its audio")
        raise TjTimingError(f"could not read audio from {os.path.basename(path)}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


class _Background:
    """``fn(*args)`` in a thread; :meth:`result` waits and returns or raises.

    For the soundtrack decodes: ffmpeg runs in its own process, so they
    overlap with the frame-by-frame reading of the video at no cost to it.
    """

    def __init__(self, fn, *args):
        self._value = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, args=(fn, args), daemon=True,
                                        name="nightingale_tj_audio")
        self._thread.start()

    def _run(self, fn, args) -> None:
        try:
            self._value = fn(*args)
        except BaseException as e:  # re-raised in the caller's thread
            self._error = e

    def result(self):
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._value


# ---------------------------------------------------------------------------
# Colour classes
# ---------------------------------------------------------------------------

HUE_BINS = 24
WHITE = 1
_FIRST_HUE = 2
N_CLASSES = _FIRST_HUE + HUE_BINS


def classify(frame: np.ndarray) -> np.ndarray:
    """Per-pixel colour class: 0 other (dark, grey, dull), 1 white, 2.. hue bins."""
    rgb = frame.astype(np.int16)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    chroma = mx - mn
    out = np.zeros(frame.shape[:2], dtype=np.uint8)
    out[(mx >= 195) & (chroma <= 50)] = WHITE
    # chroma / mx >= 90 / 255 (= 6 / 17); chroma * 255 would overflow int16.
    sat = (chroma >= 70) & (mx >= 90) & (chroma * 17 >= mx * 6)
    if sat.any():
        rs, gs, bs = r[sat].astype(np.float32), g[sat].astype(np.float32), b[sat].astype(np.float32)
        mxs, cs = mx[sat].astype(np.float32), chroma[sat].astype(np.float32)
        hue = np.where(
            mxs == rs, ((gs - bs) / cs) % 6,
            np.where(mxs == gs, (bs - rs) / cs + 2, (rs - gs) / cs + 4),
        )
        bins = (hue * (HUE_BINS / 6.0)).astype(np.int32) % HUE_BINS
        out[sat] = (bins + _FIRST_HUE).astype(np.uint8)
    return out


OUTLINE_REACH = 3  # px (at the measuring size) from a text pixel to its outline


def near_outline(frame: np.ndarray, reach: int = OUTLINE_REACH) -> np.ndarray:
    """Pixels lying between dark outline on both sides.

    Karaoke text is drawn with a dark outline, so each letter stroke is a thin
    line with dark on both sides (left and right, or above and below). A
    bright patch of background, even one touching the outline, is not.
    """
    return _near_dark(frame.max(axis=2) < 100, reach)


def _near_dark(dark: np.ndarray, reach: int = OUTLINE_REACH) -> np.ndarray:
    left = np.zeros_like(dark)
    right = np.zeros_like(dark)
    up = np.zeros_like(dark)
    down = np.zeros_like(dark)
    for d in range(1, reach + 1):
        left[:, d:] |= dark[:, :-d]
        right[:, :-d] |= dark[:, d:]
        up[d:, :] |= dark[:-d, :]
        down[:-d, :] |= dark[d:, :]
    return (left & right) | (up & down)


_PACKED: tuple[np.ndarray, np.ndarray] | None = None


def _packed_tables() -> tuple[np.ndarray, np.ndarray]:
    """Colour class and "dark" for every RGB565 value."""
    global _PACKED
    if _PACKED is None:
        v = np.arange(65536, dtype=np.uint32)
        r5, g6, b5 = v >> 11, (v >> 5) & 63, v & 31
        rgb = np.stack([(r5 << 3) | (r5 >> 2), (g6 << 2) | (g6 >> 4), (b5 << 3) | (b5 >> 2)], axis=1)
        rgb = rgb.astype(np.uint8).reshape(1, 65536, 3)
        _PACKED = (classify(rgb)[0], rgb.max(axis=2)[0] < 100)
    return _PACKED


def classify_packed(frame: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Colour classes (as :func:`classify`) and the dark mask of an RGB565 frame."""
    cls_t, dark_t = _packed_tables()
    return np.take(cls_t, frame), np.take(dark_t, frame)


def _class_group(c: int) -> set[int]:
    """A class and its neighbouring hue bins (compression smears hue a little)."""
    if c < _FIRST_HUE:
        return {c}
    h = c - _FIRST_HUE
    return {_FIRST_HUE + (h + d) % HUE_BINS for d in (-1, 0, 1)}


def _lut(group: set[int]) -> np.ndarray:
    lut = np.zeros(256, dtype=bool)
    for c in group:
        lut[c] = True
    return lut


# ---------------------------------------------------------------------------
# 1. Palette and lyric rows
# ---------------------------------------------------------------------------

LEARN_FPS = 5.0
LEARN_WIDTH = 640
LEARN_TOP = 0.35  # lyrics are looked for below this fraction of the picture height
LEARN_HOLD = 3  # a colour switch counts when each side holds this many frames
# Karaoke text is drawn white until it is sung: a switch away from white is
# far more likely to be the wipe than any switch in the background picture.
WHITE_PRIOR = 3.0
SECOND_COLOUR_SHARE = 0.12  # a duet colour needs this share of the main wipe's switches
EXTRA_UNSUNG_SHARE = 0.03  # a second unsung colour (yellow backing parts) needs this share
EXTRA_UNSUNG_FRONT_SHARE = 0.08  # ...and this share of the main wipe's switches made at the wipe's front


WIPE_STEP_SPREAD = 0.25  # a wipe recolours at most this share of the picture width in one learning step
WIDE_SHARE = 0.5  # a colour pair switched this much all across at once is not a wipe


def _mostly_wide(pair_wide: np.ndarray, counts: np.ndarray, src: set[int], dst: set[int]) -> bool:
    wide = sum(int(pair_wide[x, y]) for x in src for y in dst)
    total = sum(int(counts[x, y]) for x in src for y in dst)
    return wide > WIDE_SHARE * max(1, total)


HUE_CLUSTER_FLOOR = 0.1  # a colour's hue bins: falling away from its peak, down to this share of it


def _hue_clusters(hist: np.ndarray) -> list[list[int]]:
    """Group hue bins (circular) into colours: each peak with the bins that
    fall away from it on either side, tallest peaks first."""
    n = len(hist)
    owner = [-1] * n
    out: list[list[int]] = []
    for p in sorted(range(n), key=lambda i: -hist[i]):
        if hist[p] <= 0 or owner[p] >= 0:
            continue
        if hist[(p - 1) % n] > hist[p] or hist[(p + 1) % n] > hist[p]:
            continue  # on the slope of a taller peak whose bins stopped short of it
        cl = [p]
        owner[p] = len(out)
        for step in (-1, 1):
            prev, j = p, (p + step) % n
            while (owner[j] < 0 and hist[j] > 0 and hist[j] <= hist[prev]
                   and hist[j] >= HUE_CLUSTER_FLOOR * hist[p]):
                owner[j] = len(out)
                cl.append(j)
                prev, j = j, (j + step) % n
        out.append(sorted(cl))
    return out


@dataclass
class Palette:
    unsung: set[int]
    sung: set[int]
    bands: list[tuple[float, float]]  # lyric text rows as fractions of the frame height
    events: int


def learn_palette(path: str, info: VideoInfo) -> Palette:
    """Find the wipe's two colours and the screen rows where lyrics are wiped."""
    # Full measuring width: at half size thin coloured strokes blur into
    # their outline and stop looking coloured. Only the lower part of the
    # picture, where karaoke lyrics always are, is searched.
    w = min(LEARN_WIDTH, info.width)
    y0 = int(info.height * LEARN_TOP) // 2 * 2
    crop_h = info.height - y0
    h = max(2, int(round(crop_h * w / info.width / 2)) * 2)
    pair_rows = np.zeros((N_CLASSES, N_CLASSES, h), dtype=np.int64)
    pair_wide = np.zeros((N_CLASSES, N_CLASSES), dtype=np.int64)  # switches made all across the picture at once
    buf: list[np.ndarray] = []
    hold = LEARN_HOLD
    for frame in iter_frames(path, LEARN_FPS, w, h, crop=(0, y0, info.width, crop_h), packed=True):
        cls, dark = classify_packed(frame)
        cls *= _near_dark(dark)  # class 0 away from a dark outline
        buf.append(cls)
        if len(buf) < 2 * hold:
            continue
        if len(buf) > 2 * hold:
            buf.pop(0)
        before, after = buf[:hold], buf[hold:]
        a = before[-1]
        b = after[0]
        hit = (a != b) & (a != 0) & (b != 0)
        for f in before[:-1]:
            hit &= f == a
        for f in after[1:]:
            hit &= f == b
        if hit.any():
            ys, xs = np.nonzero(hit)
            ah, bh = a[hit], b[hit]
            np.add.at(pair_rows, (ah, bh, ys), 1)
            # How far across the picture each colour pair switched in this one
            # step: a wipe recolours text just at its front, a cut or a
            # recoloured caption box everywhere at once.
            key = ah.astype(np.int32) * N_CLASSES + bh
            uk, inv = np.unique(key, return_inverse=True)
            lo = np.full(uk.size, w, dtype=np.int64)
            hi = np.zeros(uk.size, dtype=np.int64)
            np.minimum.at(lo, inv, xs)
            np.maximum.at(hi, inv, xs)
            wide = (hi - lo) > WIPE_STEP_SPREAD * w
            if wide.any():
                n_k = np.bincount(inv, minlength=uk.size)
                pair_wide.reshape(-1)[uk[wide]] += n_k[wide]

    counts = pair_rows.sum(axis=2)
    best = None
    cands: list[tuple[float, int, int, np.ndarray]] = []
    for a in range(1, N_CLASSES):
        for b in range(1, N_CLASSES):
            if a == b or counts[a, b] == 0:
                continue
            if a >= _FIRST_HUE and b >= _FIRST_HUE:
                d = abs(a - b) % HUE_BINS
                if min(d, HUE_BINS - d) < 4:
                    continue  # a slow drift of the background's hue, not a wipe
            ga, gb = _class_group(a), _class_group(b)
            if ga & gb:
                continue
            rows = sum(pair_rows[x, y] for x in ga for y in gb)
            # Wipe switches pile up in a few text rows; background motion is spread out.
            top = np.sort(rows)[::-1][: max(1, h // 8)].sum()
            if a == WHITE:
                top = top * WHITE_PRIOR
            cands.append((float(top), a, b, rows))
            if best is None or top > best[0]:
                best = (top, a, b, rows)
    if best is None or best[0] < 200:
        raise TjTimingError("no lyric wipe found in the video")
    _, a, b, rows = best
    unsung, sung = _class_group(a), _class_group(b)
    # Duets wipe the same white text in a second (or third) colour: TJ uses
    # blue for him, red/pink for her and purple for both, only 60 degrees of
    # hue apart. Such a colour switches away from the same unsung colour, in
    # the same rows, and shows as its own peak in the hue of those switches.
    text_rows = rows >= 0.2 * rows.max()
    picked = [b]
    if b >= _FIRST_HUE:
        ga = _class_group(a)
        hist = np.array([sum(int(counts[x, _FIRST_HUE + hb]) for x in ga) for hb in range(HUE_BINS)],
                        dtype=np.float64)
        clusters = _hue_clusters(hist)
        main = next((cl for cl in clusters if b - _FIRST_HUE in cl), [b - _FIRST_HUE])
        main_mass = hist[main].sum()
        for hb in main:
            sung |= _class_group(_FIRST_HUE + hb)
        rows = sum(pair_rows[x, y] for x in ga for y in sung)
        text_rows = rows >= 0.2 * rows.max()
        for cl in clusters:
            if cl is main or hist[cl].sum() < SECOND_COLOUR_SHARE * main_mass:
                continue
            classes = {_FIRST_HUE + hb for hb in cl}
            if classes & unsung:
                continue
            rows2 = sum(pair_rows[x, y] for x in ga for y in classes)
            if rows2[text_rows].sum() < 0.6 * rows2.sum():
                continue  # spread over the picture: background, not lyrics
            if _mostly_wide(pair_wide, counts, ga, classes):
                continue  # recoloured all across at once: not a wipe
            picked.append(_FIRST_HUE + max(cl, key=lambda hb: hist[hb]))
            for c in classes:
                sung |= _class_group(c)
            rows = rows + rows2

    # TJ draws backing parts (추임새) in yellow rather than white; they are
    # wiped into the same sung colour. Another colour that switches into a
    # sung colour in the lyric rows is such a second unsung colour.
    raw_best = best[0] / (WHITE_PRIOR if a == WHITE else 1.0)
    main_total = sum(int(counts[x, y]) for x in _class_group(a) for y in sung)
    extra = []
    for top, a2, b2, rows2 in sorted(cands, key=lambda c: -c[0]):
        if a2 == a or a2 < _FIRST_HUE or b2 not in sung or top < EXTRA_UNSUNG_SHARE * raw_best:
            continue
        if a2 in sung or any(min(abs(a2 - p) % HUE_BINS, HUE_BINS - abs(a2 - p) % HUE_BINS) < 4
                             for p in picked + extra):
            continue
        if rows2[text_rows].sum() < 0.7 * rows2.sum():
            continue
        # Text being wiped switches at the wipe's front, a few syllables at a
        # time. A caption box behind the lyrics that changes colour switches
        # all across at once, and text edges tinted by the box (chroma bleed)
        # are few: neither makes a second unsung colour.
        g2 = _class_group(a2)
        front_like = sum(int(counts[x, y]) - int(pair_wide[x, y]) for x in g2 for y in sung)
        if front_like < EXTRA_UNSUNG_FRONT_SHARE * main_total:
            continue
        extra.append(a2)
        unsung |= _class_group(a2)

    smooth = np.convolve(rows.astype(np.float64), np.ones(3) / 3, mode="same")
    thr = 0.15 * smooth.max()
    bands: list[list[int]] = []
    for y in range(h):
        if smooth[y] < thr:
            continue
        if bands and y - bands[-1][1] <= max(2, h // 60):
            bands[-1][1] = y
        else:
            bands.append([y, y])
    total = smooth.sum()
    kept = [(y0, y1) for y0, y1 in bands
            if smooth[y0:y1 + 1].sum() >= 0.05 * total and (y1 - y0 + 1) >= max(3, h // 40)]
    if not kept:
        raise TjTimingError("no lyric rows found")
    out = [((y0 + ya / h * crop_h) / info.height, (y0 + (yb + 1) / h * crop_h) / info.height) for ya, yb in kept]
    _log(
        f"wipe colours {sorted(unsung)} -> {sorted(sung)}, "
        f"{len(out)} lyric rows at {[(round(a0, 3), round(a1, 3)) for a0, a1 in out]}, "
        f"{int(best[0])} switches"
    )
    return Palette(unsung, sung, out, int(best[0]))


# ---------------------------------------------------------------------------
# 2. Wipe reading
# ---------------------------------------------------------------------------

MEASURE_WIDTH = 640
STEADY_WHITE_S = 0.1  # unsung text must hold still this long before its wipe counts
SUNG_MEMORY_S = 12.0  # a text pixel stays sung this long after it was last seen unsung
MAX_MEASURE_FPS = 30.0


@dataclass
class TjWord:
    x0: int
    x1: int
    line: int  # index of the TjLine it belongs to


@dataclass
class TjLine:
    band: int
    start: float          # first frame time the line's wipe moved
    end: float            # time the wipe reached the right edge
    x0: int
    x1: int
    xs: np.ndarray        # columns, ascending
    ts: np.ndarray        # time the wipe reached each column in ``xs``
    words: list[tuple[int, int]] = field(default_factory=list)
    text_height: float = 0.0
    profile: np.ndarray | None = None  # columns x0..x1 that hold text

    def time_at(self, x: float) -> float:
        return float(np.interp(x, self.xs, self.ts))


@dataclass
class WipeReading:
    lines: list[TjLine]
    fps: float
    width: int
    space_units: float = 0.3  # width of a space in syllable widths, set by match_lines


FRONT_COLUMN_COST = 0.1


def _front(s: np.ndarray, u: np.ndarray) -> int:
    """How many columns from the left are wiped: sung colour to the left of
    the front, unsung to its right. 0 when nothing is wiped yet."""
    # Every column costs a little, so stray sung-coloured pixels in the
    # background (or in the gaps between letters) cannot pull the front ahead.
    score = np.cumsum(s.astype(np.float32) - u.astype(np.float32) - FRONT_COLUMN_COST)
    best = int(np.argmax(score))
    return best + 1 if score[best] > 0 else 0


def read_wipes(path: str, info: VideoInfo, palette: Palette) -> WipeReading:
    fps = min(MAX_MEASURE_FPS, info.fps if info.fps > 0 else MAX_MEASURE_FPS)
    width = min(MEASURE_WIDTH, info.width)
    scale = width / info.width
    pad = 0.25
    rows_src = []
    for f0, f1 in palette.bands:
        hgt = (f1 - f0) * info.height
        rows_src.append((max(0, int((f0 * info.height) - pad * hgt)),
                         min(info.height, int(math.ceil(f1 * info.height + pad * hgt)))))
    y_top = min(r[0] for r in rows_src)
    y_bot = max(r[1] for r in rows_src)
    crop_h = y_bot - y_top
    out_h = max(2, int(round(crop_h * scale / 2)) * 2)
    yscale = out_h / crop_h
    band_rows = [(int((a - y_top) * yscale), max(int((a - y_top) * yscale) + 1, int(math.ceil((b - y_top) * yscale))))
                 for a, b in rows_src]
    text_heights = [(f1 - f0) * info.height * yscale for f0, f1 in palette.bands]

    lut_u, lut_s = _lut(palette.unsung), _lut(palette.sung)
    memory = int(round(SUNG_MEMORY_S * fps))
    steady = max(2, int(round(STEADY_WHITE_S * fps)))
    cls_t, dark_t = _packed_tables()
    # One table lookup per frame gives all three masks: bit 0 dark, 1 unsung, 2 sung.
    code_t = (dark_t.astype(np.uint8) | (lut_u[cls_t].astype(np.uint8) << 1)
              | (lut_s[cls_t].astype(np.uint8) << 2))

    def measure(times: list[float] | None) -> tuple[list[list[np.ndarray]], list[list[np.ndarray]]]:
        per_band_u: list[list[np.ndarray]] = [[] for _ in band_rows]
        per_band_s: list[list[np.ndarray]] = [[] for _ in band_rows]
        # A pixel only counts as sung when it was seen unsung (lyric text) not
        # long before: the wipe recolours text, while sung-coloured patches of
        # the background were never white text in that spot.
        # Lyrics sit still, so a white pixel only counts as unsung text when it
        # holds a text colour (unsung, then maybe sung) for a few frames in a
        # row; a moving background rarely does. Each frame is decided a few
        # frames late, once the frames after it are known: a line wiped right
        # after it appears is white only for a frame or two where the wipe
        # starts, and those columns would otherwise never count as text.
        last_unsung = np.full((out_h, width), -(10 ** 6), dtype=np.int32)
        since = np.empty((out_h, width), dtype=np.int32)
        code = np.empty((out_h, width), dtype=np.uint8)
        bit = np.empty((out_h, width), dtype=np.uint8)
        texts: deque[np.ndarray] = deque(maxlen=steady)  # text-coloured masks of the latest frames
        held_runs: deque[np.ndarray] = deque(maxlen=steady)  # text colour held from that frame on
        pending: deque[tuple[np.ndarray, np.ndarray]] = deque()  # (unsung, sung) of frames not yet decided
        done = [0]

        def decide() -> None:
            j = done[0]
            done[0] += 1
            um, sm = pending.popleft()
            run_any = held_runs[0].copy()
            for r in list(held_runs)[1:]:
                run_any |= r
            held = um & run_any
            # last_unsung[held] = j, without boolean indexing (slow on speckled masks).
            np.subtract(np.int32(j), last_unsung, out=since)
            np.multiply(since, held, out=since)
            last_unsung[...] += since
            sm &= last_unsung >= j - memory  # j - last_unsung <= memory
            for k, (r0, r1) in enumerate(band_rows):
                per_band_u[k].append(held[r0:r1].view(np.uint8).sum(axis=0, dtype=np.uint16))
                per_band_s[k].append(sm[r0:r1].view(np.uint8).sum(axis=0, dtype=np.uint16))

        # Own frame times: every frame, up to the most the reading needs a second.
        rate = MAX_MEASURE_FPS if times is not None else fps
        for frame in iter_frames(path, rate, width, out_h, crop=(0, y_top, info.width, crop_h), packed=True,
                                 times=times):
            np.take(code_t, frame, out=code, mode="clip")  # every uint16 is in range
            near = _near_dark(np.bitwise_and(code, 1, out=bit).view(bool))
            um = np.bitwise_and(np.right_shift(code, 1, out=bit), 1, out=bit).astype(bool)
            um &= near
            sm = np.right_shift(code, 2, out=bit).astype(bool)
            sm &= near
            texts.append(um | sm)
            pending.append((um, sm))
            if len(texts) == steady:
                run = texts[0].copy()
                for t in list(texts)[1:]:
                    run &= t
                held_runs.append(run)
                decide()
        while pending:  # the last frames: nothing after them
            held_runs.append(np.zeros((out_h, width), dtype=bool))
            decide()
        return per_band_u, per_band_s

    frame_times = None
    if info.variable and info.fps < MAX_MEASURE_FPS:
        # Evenly spaced frames at the average rate would each be up to a frame
        # interval off. (At or above the measuring rate the evenly spaced
        # frames are each the one nearest their time, and close enough.)
        times: list[float] = []
        per_band_u, per_band_s = measure(times)
        n = len(per_band_u[0]) if per_band_u else 0
        if n and len(times) == n and bool(np.all(np.diff(times) > 0)):
            frame_times = np.asarray(times, dtype=np.float64)
        else:
            _log(f"no frame times ({len(times)} for {n} frames): read at the average {fps:g} fps")
    if frame_times is None:
        per_band_u, per_band_s = measure(None)

    lines: list[TjLine] = []
    for k in range(len(band_rows)):
        if not per_band_u[k]:
            continue
        U = np.stack(per_band_u[k])
        S = np.stack(per_band_s[k])
        lines.extend(_band_lines(k, U, S, fps, text_heights[k], frame_times))
    lines.sort(key=lambda ln: ln.start)
    if not lines:
        raise TjTimingError("the wipe never crossed a lyric line")
    _split_words(lines)
    rate = f"{len(frame_times) / max(1e-6, frame_times[-1] - frame_times[0]):.3g} fps (variable)" \
        if frame_times is not None and len(frame_times) > 1 else f"{fps:g} fps"
    _log(f"read {len(lines)} wiped lines, {sum(len(ln.words) for ln in lines)} words at {rate}")
    return WipeReading(lines, fps, width)


MAX_FRAME_JUMP = 3.5  # text heights (about syllables) the front may move from one frame to the next
TEXT_SEEN = 0.1  # share of a line's frames a column must show unsung text to count as text
SPLIT_CHANGE = 0.3  # share of text columns that must change at once for a new line


def _dilate(x: np.ndarray, r: int = 2) -> np.ndarray:
    y = x.copy()
    for d in range(1, r + 1):
        y[d:] |= x[:-d]
        y[:-d] |= x[d:]
    return y


def _band_lines(band: int, U: np.ndarray, S: np.ndarray, fps: float, text_h: float,
                times: np.ndarray | None = None) -> list[TjLine]:
    """``times``: when each frame is shown (default: ``i / fps``)."""
    n, w = U.shape
    tot = U.sum(axis=1).astype(np.float64) + S.sum(axis=1)
    s_tot = S.sum(axis=1).astype(np.float64)
    present_thr = max(4.0, 0.12 * np.percentile(tot, 95)) if n else 0
    occ = (U + S) >= 2
    present = tot >= present_thr

    # Cut the frames into runs that show one line of text. A new line shows
    # up as text in other columns than the last few frames had (compared with
    # a little slack, so the wipe changing how many outline pixels classify
    # does not count), or as the sung colour suddenly dropping away.
    runs: list[tuple[int, int]] = []
    start = None
    for t in range(n):
        if not present[t]:
            if start is not None:
                runs.append((start, t))
                start = None
            continue
        if start is None:
            start = t
            continue
        ref = np.logical_or.reduce(occ[max(start, t - 3):t], axis=0)
        new_cols = np.count_nonzero(occ[t] & ~_dilate(ref)) / max(1, np.count_nonzero(occ[t]))
        gone_cols = np.count_nonzero(ref & ~_dilate(occ[t])) / max(1, np.count_nonzero(ref))
        prev_s = s_tot[max(start, t - 3):t].max()
        reset = prev_s > 0.2 * present_thr * 3 and s_tot[t] < 0.4 * prev_s
        if max(new_cols, gone_cols) > SPLIT_CHANGE or reset:
            runs.append((start, t))
            start = t
    if start is not None:
        runs.append((start, n))

    out: list[TjLine] = []
    for r0, r1 in runs:
        if r1 - r0 < 3:
            continue
        # Lyrics show up unsung first and only then get wiped, so a column only
        # counts as sung once it has been seen unsung in this run. Sung-coloured
        # background (a patch of the same colour next to something dark) never
        # was, and is dropped here.
        u_run = U[r0:r1]
        was_unsung = np.maximum.accumulate(u_run >= 2, axis=0)
        s_run = np.where(was_unsung, S[r0:r1], 0)
        # Text columns: seen as steady unsung text, or sung after that, for a
        # while. (Sung colour alone would also pick up background patches
        # beside the line.) Sung counts too: a line wiped soon after it
        # appears shows its first syllables unsung only for a moment.
        seen = ((u_run >= 2) | (s_run >= 2)).sum(axis=0)
        text_thr = max(3, TEXT_SEEN * (r1 - r0))
        cols = np.nonzero(seen >= text_thr)[0]
        cols = _drop_unwiped_ends(cols, u_run, s_run, text_h)
        if cols.size < 4:
            continue
        x0, x1 = int(cols[0]), int(cols[-1]) + 1
        fx = _front_track(s_run, u_run, x0, x1)
        ft = times[r0:r1] if times is not None else np.arange(r0, r1, dtype=np.float64) / fps
        span = x1 - x0
        if fx[-1] - x0 < 0.6 * span or fx[0] - x0 > 0.3 * span:
            continue  # not a sung line (title card, preview that never got wiped)
        if text_h > 0 and fx.size >= 2 and np.diff(fx).max() > MAX_FRAME_JUMP * text_h:
            # Many syllables turned sung from one frame to the next: no one
            # sings that fast. A cut or a page change, not a wipe; leave the
            # line for the lyrics to fill in rather than time it wrong.
            continue
        xs = np.arange(x0, x1 + 1, dtype=np.float64)
        ts = _crossing_times(fx, ft, xs)
        profile = seen[x0:x1] >= text_thr
        out.append(TjLine(band, float(ts[0]), float(ts[-1]), x0, x1, xs, ts,
                          text_height=text_h, profile=profile))
    return out


UNWIPED_SHARE = 0.1  # a piece of text this little sung (of its unsung count) was never wiped
UNWIPED_TRAIL_GAP = 1.5  # text heights between a line and an unwiped piece after it


def _drop_unwiped_ends(cols: np.ndarray, u_run: np.ndarray, s_run: np.ndarray, text_h: float) -> np.ndarray:
    """Leave out steady white text beside a line that the wipe never crosses.

    TJ marks duets with a small note holding a white 남/여 just left of the
    line, and a logo or caption may sit in the row too. Such a piece stays
    white while the line next to it is wiped: the wipe runs left to right, so
    text left of wiped text that never turned sung is not part of the line.
    Pieces after the line are dropped only when well apart from it (a line
    taken off the screen before its last word is wiped keeps that word).
    """
    if cols.size < 2:
        return cols
    cut = np.nonzero(np.diff(cols) >= 3)[0] + 1
    pieces = np.split(cols, cut)
    if len(pieces) < 2:
        return cols

    def wiped(p: np.ndarray) -> bool:
        # Sung colour that is there from the start and never grows (the
        # marker's own coloured note) is not a wipe.
        su = s_run[:, p[0]:p[-1] + 1].sum(axis=1).astype(np.int64)
        uu = u_run[:, p[0]:p[-1] + 1].sum(axis=1).max()
        return su.max() - su[0] > UNWIPED_SHARE * max(1, uu)

    flags = [wiped(p) for p in pieces]
    if not any(flags):
        return cols
    first = flags.index(True)
    last = len(flags) - 1 - flags[::-1].index(True)
    while last < len(pieces) - 1 and pieces[last + 1][0] - pieces[last][-1] < UNWIPED_TRAIL_GAP * text_h:
        last += 1  # close behind the wiped text: the line's own end, not yet wiped
    return np.concatenate(pieces[first:last + 1])


def _front_track(s_run: np.ndarray, u_run: np.ndarray, x0: int, x1: int) -> np.ndarray:
    """The (only ever rising) wipe front in columns ``x0..x1``, per frame."""
    raw = np.array([x0 + _front(s_run[t, x0:x1], u_run[t, x0:x1]) for t in range(len(s_run))],
                   dtype=np.float64)
    if raw.size >= 3:
        # A single noisy frame must not push the (only ever rising) front ahead.
        med = raw.copy()
        med[1:-1] = np.median(np.stack([raw[:-2], raw[1:-1], raw[2:]]), axis=0)
        raw = med
    return np.maximum.accumulate(raw)


def _crossing_times(fx: np.ndarray, ft: np.ndarray, xs: np.ndarray) -> np.ndarray:
    """Time the (rising) wipe front ``fx`` at times ``ft`` passes each of ``xs``.

    Between two frames the front is taken to move at a steady speed. When it
    starts moving after standing still (a new syllable or word after a pause),
    the start inside that frame interval is estimated from the speed over the
    following frame instead, which removes most of the frame-step error.
    """
    ts = np.empty_like(xs)
    n = len(fx)
    for i, x in enumerate(xs):
        b = int(np.searchsorted(fx, x, side="right"))
        if b >= n:
            # Past where the front stopped (outline columns): done when it stopped.
            ts[i] = ft[int(np.searchsorted(fx, fx[-1], side="left"))]
            continue
        if b == 0:
            ts[i] = ft[0]
            continue
        a = b - 1
        fa, fb, ta, tb = fx[a], fx[b], ft[a], ft[b]
        t = ta + (tb - ta) * (x - fa) / (fb - fa)
        if a >= 1 and fx[a - 1] == fa and b + 1 < n and fx[b + 1] > fb:
            # The front stood at fa and set off during (ta, tb): extrapolate back
            # from its speed over the next interval.
            speed = (fx[b + 1] - fb) / (ft[b + 1] - tb)
            t = min(tb, max(ta, tb - (fb - x) / speed))
        ts[i] = t
    return np.maximum.accumulate(ts)


def _zero_runs(profile: np.ndarray) -> list[tuple[int, int]]:
    runs = []
    start = None
    for i, v in enumerate(profile):
        if not v:
            if start is None:
                start = i
        elif start is not None:
            runs.append((start, i))
            start = None
    return runs


def _split_words(lines: list[TjLine]) -> None:
    """Record the gaps inside each line that are wide enough to be spaces.

    Fonts and outlines vary, so these are only candidates: the lyrics decide
    which of them are spaces (see :func:`match_lines`).
    """
    for ln in lines:
        prof = _text_profile(ln)
        min_gap = max(2.0, 0.08 * ln.text_height)
        ln.words = [
            (ln.x0 + a, ln.x0 + b)
            for a, b in _zero_runs(prof)
            if a > 0 and b < len(prof) and (b - a) >= min_gap
        ]


def _text_profile(ln: TjLine) -> np.ndarray:
    if ln.profile is None:
        return np.ones(ln.x1 - ln.x0, dtype=bool)
    return ln.profile


# ---------------------------------------------------------------------------
# 3. Matching on-screen lines to the fetched lyrics
# ---------------------------------------------------------------------------

SPACE_UNITS = 0.3


# Latin letters and digits are proportional: widths in em of a common sans
# (Arial/Helvetica metrics); a Hangul syllable is about one em.
_LATIN_EM = dict(zip(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    [0.556, 0.556, 0.5, 0.556, 0.556, 0.278, 0.556, 0.556, 0.222, 0.222, 0.5, 0.222, 0.833,
     0.556, 0.556, 0.556, 0.556, 0.333, 0.5, 0.278, 0.556, 0.5, 0.722, 0.5, 0.5, 0.5,
     0.667, 0.667, 0.722, 0.722, 0.667, 0.611, 0.778, 0.722, 0.278, 0.5, 0.667, 0.556, 0.833,
     0.722, 0.778, 0.667, 0.778, 0.722, 0.667, 0.611, 0.722, 0.667, 0.944, 0.667, 0.667, 0.611]
    + [0.556] * 10,
))
# Bold karaoke fonts and their outline narrow the gap between thin and wide
# letters: blend the proportional width with the average one.
_LATIN_BLEND = 0.8


def char_units(text: str) -> float:
    """Rough on-screen width of ``text`` in Hangul-syllable widths."""
    total = 0.0
    for ch in text:
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7A3 or 0x3040 <= o <= 0x30FF or 0x4E00 <= o <= 0x9FFF or 0x3130 <= o <= 0x318F:
            total += 1.0
        elif ch in _LATIN_EM:
            avg = 0.68 if ch.isupper() else (0.55 if ch.isdigit() else 0.52)
            total += _LATIN_BLEND * _LATIN_EM[ch] * (avg / (0.68 if ch.isupper() else (0.556 if ch.isdigit() else 0.5))) + (1 - _LATIN_BLEND) * avg
        elif ch.isupper():
            total += 0.68
        elif ch.isalpha():
            total += 0.52
        elif ch.isdigit():
            total += 0.55
        else:
            total += SPACE_UNITS
    return total


@dataclass
class LyricWord:
    text: str
    line: int
    units: float
    spaced: bool = True  # a space separates it from the word before (not so inside CJK lines)


@dataclass
class LineMatch:
    tj_line: int
    w0: int  # lyric words [w0, w1) shown on this screen line
    w1: int
    ratio: float  # measured width / expected width


MAX_WORDS_PER_LINE = 24
RATIO_SIGMA = 0.07
MAX_RATIO_COST = 25.0
SKIP_LINE_COST = 8.0
SKIP_UNIT_COST = 0.9
GAP_BONUS = 5.0
LINE_EDGE_COST = 1.5
UNIT_PER_HEIGHT = (0.75, 1.6)  # syllable width / lyric text height
K_GRID = 9  # scales tried to start the matcher
GOOD_RATIO = 0.08  # |log(width ratio)| for a line to count as fitting...
GOOD_GAP = 0.7  # ...and how well its spaces must sit on gaps
LINE_JOIN_COST = 1.5
FIT_RATIO = 0.1  # |log(width ratio)| of the lines the font's widths are fitted on


class _Spans:
    def __init__(self, words: list[LyricWord], space: float = SPACE_UNITS):
        self.space = space
        self.cum = np.concatenate(([0.0], np.cumsum([w.units for w in words])))
        self.spc = np.concatenate(([0.0], np.cumsum([1.0 if w.spaced else 0.0 for w in words])))
        self.spaced = [w.spaced for w in words]
        # Plain-float copies: the matcher asks for spans hundreds of thousands
        # of times, and numpy scalar arithmetic is several times slower (the
        # float64 values and sums are the same).
        self._cum = self.cum.tolist()
        self._spc = self.spc.tolist()
        self._bounds: dict[tuple[int, int], list[float]] = {}

    def n_spaces(self, a: int, b: int) -> float:
        return float(self._spc[b] - self._spc[a + 1]) if b > a + 1 else 0.0

    def units(self, a: int, b: int) -> float:
        return float(self._cum[b] - self._cum[a]) + self.space * self.n_spaces(a, b)

    def cuts(self, a: int, b: int) -> list[tuple[float, bool]]:
        """Each word boundary between words a..b as (fraction of the span at the
        middle of the space, or where the characters meet; whether it is a space)."""
        total = self.units(a, b)
        out = []
        for w in range(a + 1, b):
            left = float(self._cum[w] - self._cum[a]) + self.space * self.n_spaces(a, w)
            if self.spaced[w]:
                out.append(((left + self.space / 2) / total, True))
            else:
                out.append((left / total, False))
        return out

    def boundaries(self, a: int, b: int) -> list[float]:
        """Where each space between words a..b falls, as a fraction of the span
        (a shared list: do not change it)."""
        got = self._bounds.get((a, b))
        if got is None:
            got = self._bounds[(a, b)] = [f for f, sp in self.cuts(a, b) if sp]
        return got


GAP_TOL = 0.5  # how far (in syllable widths) a space may sit from where the lyrics predict it
SPACE_REF = 0.45  # a typical space between words, in syllable widths


def _pick_gaps(ln: TjLine, fracs: list[float], unit_px: float) -> list[tuple[int, int] | None]:
    """The gap on screen that each predicted space (fraction of the line) falls on.

    Spaces between words are wider than the gaps between syllables, so among
    the gaps near the predicted spot the widest wins, closer ones a little
    preferred. Gaps are used once each and stay in order.
    """
    width = ln.x1 - ln.x0
    tol = GAP_TOL * unit_px
    out: list[tuple[int, int] | None] = []
    last = -1
    for f in fracs:
        p = ln.x0 + f * width
        best = None
        for gi, (a, b) in enumerate(ln.words):
            if gi <= last:
                continue
            d = abs((a + b) / 2 - p)
            if d > tol:
                continue
            score = (b - a) * (1.0 - 0.6 * d / tol)
            if best is None or score > best[0]:
                best = (score, gi)
        if best is None:
            out.append(None)
        else:
            last = best[1]
            out.append(ln.words[best[1]])
    return out


def _gap_widths(ln: TjLine) -> list[int]:
    return sorted((b - a for a, b in ln.words), reverse=True)


def _gap_score(ln: TjLine, fracs: list[float], unit_px: float, widths: list[int] | None = None) -> float:
    """How well the spaces the lyrics predict line up with the widest gaps on screen.

    1 when every predicted space sits on one of the widest gaps and no other
    gap is as wide as a space; lower otherwise (can go a little negative).
    ``widths`` is :func:`_gap_widths` of ``ln`` when the caller has it already.
    """
    if widths is None:
        widths = _gap_widths(ln)
    n = len(fracs)
    if n == 0:
        if not widths:
            return 1.0
        return 1.0 - min(1.0, max(0.0, (widths[0] / (SPACE_REF * unit_px) - 0.6) / 0.4))
    picked = _pick_gaps(ln, fracs, unit_px)
    top = widths[:n]
    if not top:
        return 0.0
    explained = sum(b - a for g in picked if g is not None for a, b in [g]) / max(1e-6, sum(top))
    ref = sum(top) / len(top)
    extra = widths[n] if len(widths) > n else 0.0
    extra_pen = min(1.0, max(0.0, (extra / max(1e-6, ref) - 0.6) / 0.4))
    return explained - extra_pen


def match_lines(reading: WipeReading, lyric_words: list[LyricWord]) -> tuple[list[LineMatch], float, float]:
    """Find which lyric words each wiped screen line shows.

    Screen lines are matched to runs of lyric words by width (dynamic
    programming in order), with a bonus when the predicted spaces sit on gaps
    seen on screen. Screen lines or lyric words with no counterpart are
    skipped at a cost. Returns the matches, the share of the lyrics matched
    well (width and spaces both fit), and pixels per Hangul syllable. The
    width of a space is learnt from the video and left in
    ``reading.space_units``.
    """
    lines = reading.lines
    if not lines or not lyric_words:
        raise TjTimingError("nothing to match")
    n_words = len(lyric_words)
    raw_widths = np.array([ln.x1 - ln.x0 for ln in lines], dtype=np.float64)
    # A Hangul syllable is about as wide as the text is tall: that bounds the
    # scale, so a song read with half its lines missing (say, a duet colour
    # not recognised) cannot be fitted by squeezing two lyric lines into one.
    th = float(np.median([ln.text_height for ln in lines])) or 1.0
    k_lo, k_hi = UNIT_PER_HEIGHT[0] * th, UNIT_PER_HEIGHT[1] * th
    space, edge = SPACE_UNITS, 0.0
    spans = _Spans(lyric_words, space)
    # Start from the scale that explains the screen best: lyrics with extra
    # lines or screens with extra text make a plain width ratio misleading.
    grid = np.geomspace(k_lo, k_hi, K_GRID)
    k = float(min(grid, key=lambda kk: _line_dp(lines, list(raw_widths), lyric_words, spans, kk)[1]))
    matches: list[LineMatch] = []
    for it in range(6):
        widths = list(raw_widths + edge)
        matches, _ = _line_dp(lines, widths, lyric_words, spans, k)
        if not matches:
            break
        old = (k, space, edge)
        fit = _fit_scale(matches, raw_widths, spans) if it >= 1 else None
        if fit is not None:
            k, space, edge = fit
            spans = _Spans(lyric_words, space)
        else:
            k *= float(np.median([m.ratio for m in matches]))
        k = min(k_hi, max(k_lo, k))
        if abs(k - old[0]) / old[0] < 0.003 and abs(space - old[1]) < 0.01 and abs(edge - old[2]) < 0.3:
            break
    widths = list(raw_widths + edge)
    matches, _ = _line_dp(lines, widths, lyric_words, spans, k)
    reading.space_units = space
    matches = [_trim_extra(reading, m, spans, k, edge) for m in matches]
    good = 0.0
    for m in matches:
        gs = _gap_score(lines[m.tj_line], spans.boundaries(m.w0, m.w1), k)
        if abs(math.log(m.ratio)) < GOOD_RATIO and gs >= GOOD_GAP:
            good += spans.units(m.w0, m.w1)
    coverage = good / max(1e-6, spans.units(0, n_words))
    _log(f"matched {len(matches)} of {len(lines)} screen lines to the lyrics, "
         f"{coverage:.0%} of the lyrics fit ({k:.1f} px per syllable, space {space:.2f}, edge {edge:.1f} px)")
    return matches, coverage, k


def _trim_line(ln: TjLine, x0: int, x1: int) -> TjLine:
    prof = _text_profile(ln)[x0 - ln.x0:x1 - ln.x0]
    words = [(a, b) for a, b in ln.words if a > x0 and b < x1]
    return TjLine(ln.band, ln.time_at(x0), ln.time_at(x1), x0, x1, ln.xs, ln.ts, words, ln.text_height, prof)


TRIM_PAUSE_S = 0.3  # the wipe stands this long at a gap between a line and text beside it


def _trim_confirmed(reading: WipeReading, ln: TjLine, drop_edge: int, keep_edge: int, k: float) -> bool:
    """Whether the wipe shows the text beyond ``drop_edge`` (cut off at the gap
    ending at ``keep_edge``) is not one of the line's words.

    The width alone cannot tell: a word whose letters are wider than the
    width model says (Latin in a Hangul line, an unusual font) also leaves a
    line too wide that fits once that word is cut off, and every word of the
    line would then be timed a word off. A sung word is wiped on into the
    next one. A marker beside the line is coloured all at once (or never),
    and countdown dots are done with well before the first word: the wipe
    stands still at the gap.
    """
    if drop_edge < keep_edge:  # text cut off on the left
        span = ln.time_at(drop_edge) - ln.time_at(ln.x0)
    else:
        span = ln.time_at(ln.x1) - ln.time_at(drop_edge)
    if span <= 1.5 / reading.fps:
        return True
    lo, hi = min(drop_edge, keep_edge) - 0.5 * k, max(drop_edge, keep_edge) + 0.5 * k
    ts = ln.ts[(ln.xs >= lo) & (ln.xs <= hi)]
    return ts.size >= 2 and float(np.diff(ts).max()) >= TRIM_PAUSE_S


def _trim_extra(reading: WipeReading, m: LineMatch, spans: _Spans, k: float, edge: float) -> LineMatch:
    """A matched line clearly wider than its words: drop text beyond a gap at
    either end when what is left fits the words well.

    Countdown dots filling in the row just before the first word, or a mark
    beside the line, can be wiped too and read as part of the line; timing
    its words across that extra width would put the first word far too
    early. Lines that cannot be trimmed to fit keep their match (the
    coverage check then counts them as not fitting).
    """
    if m.ratio <= math.exp(GOOD_RATIO):
        return m
    ln = reading.lines[m.tj_line]
    units = spans.units(m.w0, m.w1)
    fracs = spans.boundaries(m.w0, m.w1)
    min_gap = max(3.0, 0.15 * k)
    best = None
    # (kept columns, the gap's edge on the dropped side, its edge on the kept side)
    cands = [(b, ln.x1, a, b) for a, b in ln.words if b - a >= min_gap]
    cands += [(ln.x0, a, b, a) for a, b in ln.words if b - a >= min_gap]
    for x0, x1, drop_edge, keep_edge in cands:
        r = (x1 - x0 + edge) / (k * units)
        if abs(math.log(r)) >= GOOD_RATIO or (x1 - x0) < 0.5 * (ln.x1 - ln.x0):
            continue
        if not _trim_confirmed(reading, ln, drop_edge, keep_edge, k):
            continue
        cut = _trim_line(ln, x0, x1)
        if _gap_score(cut, fracs, k) < GOOD_GAP:
            continue
        if best is None or abs(math.log(r)) < abs(math.log(best[0])):
            best = (r, cut)
    if best is None:
        return m
    _log(f"line at {ln.start:.1f}s: left out columns {ln.x0}-{best[1].x0} / {best[1].x1}-{ln.x1} "
         "that are not its words")
    reading.lines[m.tj_line] = best[1]
    return LineMatch(m.tj_line, m.w0, m.w1, best[0])


def _fit_scale(matches: list[LineMatch], raw_widths: np.ndarray, spans: _Spans):
    """Least-squares ``width = k * syllables + k * space * spaces - edge`` over
    the matched lines: the font's syllable width, its space width and how much
    narrower the visible text is than its advance (side bearings, outline)."""
    # Lines that fit badly (a marker or logo read as part of the line, a
    # wrong match) would pull the fit: only the ones that already fit count.
    matches = [m for m in matches if abs(math.log(m.ratio)) < FIT_RATIO]
    if len(matches) < 6:
        return None
    U = np.array([spans.cum[m.w1] - spans.cum[m.w0] for m in matches])
    N = np.array([spans.n_spaces(m.w0, m.w1) for m in matches])
    W = raw_widths[[m.tj_line for m in matches]]
    if np.ptp(N) < 1 or np.ptp(U) < 2:
        return None
    A = np.stack([U, N, -np.ones_like(U)], axis=1)
    sol, *_ = np.linalg.lstsq(A, W, rcond=None)
    k, ks, edge = (float(v) for v in sol)
    clamped = min(0.4 * k, max(0.0, edge)) if k > 0 else 0.0
    if not k > 0 or clamped != edge:
        # Lines of similar length leave the edge poorly pinned down, and an
        # edge out of range drags the syllable width with it: fit the two
        # widths again with the edge held where it may be.
        A2 = np.stack([U, N], axis=1)
        sol2, *_ = np.linalg.lstsq(A2, W + clamped, rcond=None)
        k, ks = (float(v) for v in sol2)
        edge = clamped
        if not k > 0:
            return None
        edge = min(0.4 * k, max(0.0, edge))
    space = min(0.9, max(0.15, ks / k))
    return k, space, edge


def _line_dp(lines, widths, words, spans: _Spans, k: float) -> tuple[list[LineMatch], float]:
    n, m = len(lines), len(words)
    INF = float("inf")
    back: dict[tuple[int, int], tuple[int, int, int]] = {}
    unit_cost = [SKIP_UNIT_COST * w.units for w in words]
    gap_widths = [_gap_widths(ln) for ln in lines]
    line_of = [w.line for w in words]

    def edge_cost(j0: int, j1: int) -> float:
        # A screen line nearly always starts and ends where a lyric line does;
        # other cuts happen (lyric sites join or split lines differently) but
        # must earn their place.
        c = 0.0
        if j0 > 0 and line_of[j0 - 1] == line_of[j0]:
            c += LINE_EDGE_COST
        if j1 < m and line_of[j1 - 1] == line_of[j1]:
            c += LINE_EDGE_COST
        return c + LINE_JOIN_COST * (line_of[j1 - 1] - line_of[j0])
    # Spans whose width is off by more than this cost as much as skipping
    # them, so they are not even looked at.
    max_log = RATIO_SIGMA * math.sqrt(MAX_RATIO_COST)
    Dl = [[INF] * (m + 1) for _ in range(n + 1)]
    Dl[0][0] = 0.0
    for i in range(n + 1):
        row = Dl[i]
        prev_row = Dl[i - 1] if i > 0 else None
        for j in range(m + 1):
            best = row[j]
            arg = back.get((i, j))
            if j > 0 and row[j - 1] + unit_cost[j - 1] < best:
                best, arg = row[j - 1] + unit_cost[j - 1], (i, j - 1, 0)
            if prev_row is not None:
                if prev_row[j] + SKIP_LINE_COST < best:
                    best, arg = prev_row[j] + SKIP_LINE_COST, (i - 1, j, 0)
                w = widths[i - 1]
                u_lo = w / (k * math.exp(max_log))
                u_hi = w / (k * math.exp(-max_log))
                for j0 in range(j - 1, max(0, j - MAX_WORDS_PER_LINE) - 1, -1):
                    u = spans.units(j0, j)
                    if u > u_hi:
                        break
                    if u < u_lo:
                        continue
                    prev = prev_row[j0]
                    if prev == INF:
                        continue
                    r = math.log(w / (k * u))
                    c = min(MAX_RATIO_COST, (r / RATIO_SIGMA) ** 2)
                    if c < 9.0:
                        c -= GAP_BONUS * _gap_score(lines[i - 1], spans.boundaries(j0, j), k, gap_widths[i - 1])
                    c += edge_cost(j0, j)
                    if prev + c < best:
                        best, arg = prev + c, (i - 1, j0, 1)
            row[j] = best
            if arg is not None:
                back[(i, j)] = arg
    D = np.array(Dl)
    out: list[LineMatch] = []
    i, j = n, m
    while (i, j) != (0, 0):
        pi, pj, kind = back[(i, j)]
        if kind == 1:
            ratio = widths[i - 1] / (k * spans.units(pj, j))
            if abs(math.log(ratio)) < 0.35:
                out.append(LineMatch(i - 1, pj, j, ratio))
        i, j = pi, pj
    out.reverse()
    return out, float(D[n, m])


# ---------------------------------------------------------------------------
# 4. Video time -> original recording time
# ---------------------------------------------------------------------------

SYNC_SR = 22050
SYNC_HOP = 0.1
SYNC_WIN = 4096
MAX_SYNC_COST = 0.4  # mean chroma distance along the sync path
MAX_SYNC_CONTRAST = 0.5  # ... relative to the typical distance (made-up TJ tracks 0.08-0.2, unrelated 0.52-0.6)
SYNC_SPEED_RANGE = (0.75, 1.33)  # local tempo (10th, 90th percentile) the sync must stay within


def chroma(audio: np.ndarray, sr: int = SYNC_SR, hop_s: float = SYNC_HOP) -> np.ndarray:
    """12-bin chroma, smoothed over half a second and unit-length per frame."""
    hop = int(round(sr * hop_s))
    n = max(1, 1 + (len(audio) - SYNC_WIN) // hop) if len(audio) >= SYNC_WIN else 1
    if len(audio) < SYNC_WIN:
        audio = np.pad(audio, (0, SYNC_WIN - len(audio)))
    freqs = np.fft.rfftfreq(SYNC_WIN, 1.0 / sr)
    keep = (freqs >= 60) & (freqs <= 2500)
    pc = (np.round(12 * np.log2(freqs[keep] / 440.0)).astype(int) + 9) % 12
    proj = np.zeros((keep.sum(), 12), dtype=np.float32)
    proj[np.arange(len(pc)), pc] = 1.0
    window = np.hanning(SYNC_WIN).astype(np.float32)
    out = np.zeros((n, 12), dtype=np.float32)
    step = 128  # frames per FFT batch: about 15 MB of scratch whatever the song length
    for s0 in range(0, n, step):
        idx = np.arange(s0, min(n, s0 + step))
        frames = np.stack([audio[i * hop:i * hop + SYNC_WIN] for i in idx])
        if frames.shape[1] < SYNC_WIN:
            frames = np.pad(frames, ((0, 0), (0, SYNC_WIN - frames.shape[1])))
        mag = np.abs(np.fft.rfft(frames * window, axis=1))[:, keep]
        out[idx] = np.log1p(100.0 * (mag ** 2) @ proj / SYNC_WIN)
    kernel = np.ones(5, dtype=np.float32) / 5
    out = np.stack([np.convolve(out[:, c], kernel, mode="same") for c in range(12)], axis=1)
    norm = np.linalg.norm(out, axis=1, keepdims=True)
    silent = norm[:, 0] < 1e-3 * max(1e-9, float(norm.max()))
    out = out / np.maximum(norm, 1e-9)
    out[silent] = 0.0
    return out


def dtw_path(cost: np.ndarray) -> np.ndarray:
    """Global DTW path (steps (1,1), (1,0), (0,1), each weighted by the cell cost).

    Rows use a vectorised min-plus scan: within a row,
    ``D[j] = min(a[j], D[j-1]) + C[j]`` is ``S[j] + cummin(a[k] - S[k-1])``.
    """
    n, m = cost.shape
    D = np.empty((n, m), dtype=np.float64)
    D[0] = np.cumsum(cost[0])
    for i in range(1, n):
        prev = D[i - 1]
        a = np.empty(m)
        a[0] = prev[0]
        a[1:] = np.minimum(prev[1:], prev[:-1])
        S = np.cumsum(cost[i])
        S_prev = np.concatenate(([0.0], S[:-1]))
        D[i] = S + np.minimum.accumulate(a - S_prev)
    i, j = n - 1, m - 1
    path = [(i, j)]
    while i > 0 or j > 0:
        if i == 0:
            j -= 1
        elif j == 0:
            i -= 1
        else:
            choices = (D[i - 1, j - 1], D[i - 1, j], D[i, j - 1])
            c = int(np.argmin(choices))
            if c == 0:
                i, j = i - 1, j - 1
            elif c == 1:
                i -= 1
            else:
                j -= 1
        path.append((i, j))
    path.reverse()
    return np.array(path, dtype=np.int64)


SYNC_COARSE = 10  # chroma frames pooled into one for the first, coarse alignment (1 s)
MAX_COARSE_CELLS = 1_500_000  # the coarse pass pools more frames for very long songs
SYNC_BAND_S = 10.0  # the fine path is searched this far (s) either side of the coarse one


def _pool_chroma(X: np.ndarray, f: int) -> np.ndarray:
    """Mean of every ``f`` frames, unit length again (silent stays zero)."""
    n = len(X)
    pad = (-n) % f
    if pad:
        X = np.concatenate([X, np.zeros((pad, X.shape[1]), dtype=X.dtype)])
    P = X.reshape(-1, f, X.shape[1]).mean(axis=1)
    norm = np.linalg.norm(P, axis=1, keepdims=True)
    P = P / np.maximum(norm, 1e-9)
    P[norm[:, 0] < 1e-6] = 0.0
    return P.astype(np.float32)


def _chroma_cost(X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    """1 - cosine, with 0.5 wherever either side is silent."""
    cost = 1.0 - X @ Y.T
    cost[~X.any(axis=1), :] = 0.5
    cost[:, ~Y.any(axis=1)] = 0.5
    return cost


def _band_from_path(path: np.ndarray, f: int, n: int, m: int, radius: int) -> tuple[np.ndarray, np.ndarray]:
    """Per fine row ``i``, the columns ``[lo[i], hi[i])`` within ``radius`` frames of a coarse path."""
    nc = int(path[:, 0].max()) + 1
    jmin = np.full(nc, np.iinfo(np.int64).max, dtype=np.int64)
    jmax = np.full(nc, -1, dtype=np.int64)
    np.minimum.at(jmin, path[:, 0], path[:, 1])
    np.maximum.at(jmax, path[:, 0], path[:, 1])
    rows = np.arange(n) // f
    lo = np.clip(jmin[rows] * f - radius, 0, m)
    hi = np.clip((jmax[rows] + 1) * f + radius, 0, m)
    lo[0] = 0
    hi[-1] = m
    lo = np.maximum.accumulate(lo)
    hi = np.maximum.accumulate(hi)
    # every row must reach the one before it, or no path could pass
    lo[1:] = np.minimum(lo[1:], hi[:-1])
    return lo, hi


def dtw_path_banded(X: np.ndarray, Y: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """``dtw_path`` of the chroma cost between ``X`` and ``Y``, only inside a band.

    Row ``i`` keeps the columns ``[lo[i], hi[i])``; cells outside cost infinity.
    Memory grows with the band's area, not with both lengths.
    """
    n, m = len(X), len(Y)
    silent_x = ~X.any(axis=1)
    silent_y = ~Y.any(axis=1)
    width = hi - lo
    off = np.concatenate(([0], np.cumsum(width)))
    D = np.empty(int(off[-1]), dtype=np.float64)
    inf = np.inf
    for i in range(n):
        l, h = int(lo[i]), int(hi[i])
        if silent_x[i]:
            c = np.full(h - l, 0.5)
        else:
            c = 1.0 - (Y[l:h] @ X[i]).astype(np.float64)
            c[silent_y[l:h]] = 0.5
        S = np.cumsum(c)
        if i == 0:
            D[off[0]:off[1]] = S
            continue
        pl, ph = int(lo[i - 1]), int(hi[i - 1])
        prev = D[off[i - 1]:off[i]]
        ext = np.full(h - l + 1, inf)  # previous row at columns l-1 .. h-1
        a0, a1 = max(pl, l - 1), min(ph, h)
        if a1 > a0:
            ext[a0 - (l - 1):a1 - (l - 1)] = prev[a0 - pl:a1 - pl]
        a = np.minimum(ext[1:], ext[:-1])
        S_prev = np.concatenate(([0.0], S[:-1]))
        D[off[i]:off[i + 1]] = S + np.minimum.accumulate(a - S_prev)

    def at(i: int, j: int) -> float:
        if lo[i] <= j < hi[i]:
            return float(D[off[i] + j - lo[i]])
        return inf

    i, j = n - 1, m - 1
    path = [(i, j)]
    while i > 0 or j > 0:
        if i == 0:
            j -= 1
        elif j == 0:
            i -= 1
        else:
            choices = (at(i - 1, j - 1), at(i - 1, j), at(i, j - 1))
            k = int(np.argmin(choices))
            if k == 0:
                i, j = i - 1, j - 1
            elif k == 1:
                i -= 1
            else:
                j -= 1
        path.append((i, j))
    path.reverse()
    return np.array(path, dtype=np.int64)


def sync_path(X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    """DTW path between two chroma sequences in bounded memory.

    A coarse pass over 1 s means of the chroma finds the overall alignment
    (the full cost matrix is small there); the fine pass then only looks
    ``SYNC_BAND_S`` either side of it. A 10-minute song against a 10-minute
    video needs a few tens of MB instead of about 0.7 GB.
    """
    n, m = len(X), len(Y)
    f = max(SYNC_COARSE, int(math.ceil(math.sqrt(n * m / MAX_COARSE_CELLS))))
    if n <= 2 * f or m <= 2 * f:
        return dtw_path(_chroma_cost(X, Y).astype(np.float64))
    coarse = dtw_path(_chroma_cost(_pool_chroma(X, f), _pool_chroma(Y, f)).astype(np.float64))
    lo, hi = _band_from_path(coarse, f, n, m, int(round(SYNC_BAND_S / SYNC_HOP)))
    return dtw_path_banded(X, Y, lo, hi)


@dataclass
class SyncMap:
    knots_tj: np.ndarray
    knots_orig: np.ndarray
    key_shift: int
    mean_cost: float
    offset: float
    tempo: float
    contrast: float = 0.0  # path distance / typical distance between the soundtracks

    def __call__(self, t: float) -> float:
        return float(np.interp(t, self.knots_tj, self.knots_orig,
                               left=self.knots_orig[0] + (t - self.knots_tj[0]) * self.tempo,
                               right=self.knots_orig[-1] + (t - self.knots_tj[-1]) * self.tempo))


def _key_shift(X: np.ndarray, Y: np.ndarray) -> int:
    """Semitones to roll the karaoke chroma by so it lines up with the song.

    The overall chroma profiles alone can look alike two semitones apart, so
    the few best-looking shifts are each aligned coarsely (1 s frames, cheap)
    and the one with the closest path wins; no shift is kept unless another
    is clearly closer.
    """
    mx, my = X.mean(axis=0), Y.mean(axis=0)
    scores = np.array([float(np.dot(np.roll(mx, r), my)) for r in range(12)])
    cands = [int(r) for r in np.argsort(-scores)[:4]]
    if 0 not in cands:
        cands.append(0)
    n, m = len(X), len(Y)
    f = max(SYNC_COARSE, int(math.ceil(math.sqrt(n * m / MAX_COARSE_CELLS))))
    Yc = _pool_chroma(Y, f)
    costs = {}
    for r in cands:
        cost = _chroma_cost(_pool_chroma(np.roll(X, r, axis=1), f), Yc)
        path = dtw_path(cost.astype(np.float64))
        costs[r] = float(cost[path[:, 0], path[:, 1]].mean())
    best = min(costs, key=lambda r: costs[r])
    return 0 if costs[0] <= costs[best] + 0.01 else best


def sync_map(tj_audio: np.ndarray, orig_audio: np.ndarray, sr: int = SYNC_SR,
             region: tuple[float, float] | None = None) -> SyncMap:
    """Map times in the karaoke video's soundtrack onto the original recording."""
    X = chroma(tj_audio, sr)
    Y = chroma(orig_audio, sr)
    shift = _key_shift(X, Y)
    if shift:
        X = np.roll(X, shift, axis=1)
    silent_x = ~X.any(axis=1)
    silent_y = ~Y.any(axis=1)
    path = sync_path(X, Y)
    pi, pj = path[:, 0], path[:, 1]
    tt, to = pi * SYNC_HOP, pj * SYNC_HOP
    path_cost = 1.0 - np.einsum("ij,ij->i", X[pi], Y[pj])
    path_cost[silent_x[pi] | silent_y[pj]] = 0.5

    lo, hi = (region if region else (0.0, len(X) * SYNC_HOP))
    in_region = (tt >= lo) & (tt <= hi)
    mean_cost = float(path_cost[in_region].mean()) if in_region.any() else 1.0
    # DTW always finds some cheap path; compare it with how far apart the two
    # soundtracks are on average, which unrelated music also has to beat.
    rows = np.unique(pi[in_region]) if in_region.any() else np.arange(len(X))
    sound_x = rows[~silent_x[rows]]
    typical = (float(np.median(1.0 - X[sound_x[::5]] @ Y[np.nonzero(~silent_y)[0][::5]].T))
               if sound_x.size else 1.0)
    contrast = mean_cost / max(1e-6, typical)

    # Local straight-line fits over +-8 s give the overall tempo (and a
    # first, smooth map).
    grid = np.arange(0.0, len(X) * SYNC_HOP + 1e-9, 0.5)
    vals = np.empty_like(grid)
    slopes = np.empty_like(grid)
    for g, t in enumerate(grid):
        sel = np.abs(tt - t) <= 8.0
        if sel.sum() < 10:
            sel = np.argsort(np.abs(tt - t))[:40]
        A = np.stack([tt[sel] - t, np.ones(np.size(tt[sel]))], axis=1)
        coef, *_ = np.linalg.lstsq(A, to[sel], rcond=None)
        slopes[g], vals[g] = coef
    reg = (grid >= lo) & (grid <= hi)
    tempo = float(np.median(slopes[reg])) if reg.any() else 1.0
    offset = float(np.median(vals[reg] - grid[reg] * tempo)) if reg.any() else 0.0
    # A smooth fit smears a jump in the path (TJ's arrangement cut or added
    # a few bars) over +-8 s, which puts the words next to it seconds off.
    # Refit, each time only from the path points on the same piece of the
    # path: those whose offset at the overall tempo matches the running
    # median offset there (a median keeps steps sharp).
    vals = _piecewise_map(tt, to, grid, tempo, vals)
    # The chroma path moves in whole 0.1 s frames, so where both soundtracks
    # run at the same speed the map sits up to half a frame (50 ms) off;
    # line the note onsets up to remove that.
    fine = _onset_correction(grid, vals, onset_envelope(tj_audio, sr), onset_envelope(orig_audio, sr),
                             (lo, hi))
    vals = np.maximum.accumulate(vals + fine)
    _log(f"soundtrack sync: key shift {shift}, tempo x{tempo:.3f}, offset {offset:+.2f}s, "
         f"onset fine-tune {1000 * float(np.median(fine)):+.0f} ms, "
         f"mean distance {mean_cost:.3f} ({contrast:.2f} of typical)")
    if mean_cost > MAX_SYNC_COST or contrast > MAX_SYNC_CONTRAST:
        raise TjTimingError(f"the karaoke soundtrack does not match the song (distance {mean_cost:.2f}, "
                            f"{contrast:.2f} of typical)")
    if reg.any():
        s = slopes[reg]
        if np.percentile(s, 10) < SYNC_SPEED_RANGE[0] or np.percentile(s, 90) > SYNC_SPEED_RANGE[1]:
            raise TjTimingError("the karaoke soundtrack runs at a very different speed")
    return SyncMap(grid, vals, shift, mean_cost, offset, tempo, contrast)


ONSET_HOP = 0.005  # s between onset-envelope frames
ONSET_WIN = 1024  # samples per onset-envelope frame (46 ms at 22.05 kHz)
ONSET_MAX_LAG = SYNC_HOP  # the chroma map is within one chroma frame of the truth
ONSET_SPAN_S = 6.0  # seconds of the video compared around each map knot
ONSET_SMOOTH_S = 8.0  # half-width of the running median over the knots' corrections
ONSET_MIN_SCORE = 0.2  # normalised onset correlation at the best lag
ONSET_MIN_PEAK = 0.1  # ... above the median over all lags
ONSET_MIN_SHARE = 0.3  # share of knots in the region that must show a clear lag
ONSET_MAX_IQR = 0.04  # s: spread (interquartile) of those lags; chance peaks spread over the whole range


def onset_envelope(audio: np.ndarray, sr: int = SYNC_SR) -> np.ndarray:
    """Spectral flux every ``ONSET_HOP`` s (frame i starts at sample i * hop),
    less its running mean over half a second, so only note onsets stand out."""
    hop = int(round(sr * ONSET_HOP))
    audio = np.asarray(audio, dtype=np.float32)
    if len(audio) < ONSET_WIN:
        audio = np.pad(audio, (0, ONSET_WIN - len(audio)))
    n = 1 + (len(audio) - ONSET_WIN) // hop
    frames = np.lib.stride_tricks.sliding_window_view(audio, ONSET_WIN)[::hop]
    window = np.hanning(ONSET_WIN).astype(np.float32)
    out = np.zeros(n, dtype=np.float32)
    prev = None
    step = 2048  # frames per FFT batch: about 8 MB of scratch
    for s0 in range(0, n, step):
        mag = np.log1p(1000.0 * np.abs(np.fft.rfft(frames[s0:s0 + step] * window, axis=1)))
        first = mag[:1] if prev is None else prev[None]
        rise = np.maximum(np.diff(mag, axis=0, prepend=first), 0.0)
        out[s0:s0 + len(mag)] = rise.sum(axis=1)
        prev = mag[-1]
    k = int(round(0.25 / ONSET_HOP))
    base = np.convolve(out, np.ones(2 * k + 1, dtype=np.float32) / (2 * k + 1), mode="same")
    return np.maximum(out - base, 0.0)


def _onset_correction(grid: np.ndarray, vals: np.ndarray, x_on: np.ndarray, y_on: np.ndarray,
                      region: tuple[float, float]) -> np.ndarray:
    """Seconds to add to ``vals`` (original time at video time ``grid``) so the
    onsets of the video's soundtrack land on the original's.

    Around every knot the video's onsets are compared with the original's at
    the mapped time plus each lag within one chroma frame; the best lag
    (to a fraction of a frame) of the knots that show a clear peak, smoothed
    by a running median, is the correction. Zero everywhere when too few
    knots show one or their lags disagree, so a song without clear onsets
    keeps the chroma map.
    """
    lags = np.arange(-ONSET_MAX_LAG, ONSET_MAX_LAG + 1e-9, ONSET_HOP)
    half = int(round(ONSET_SPAN_S / 2 / ONSET_HOP))
    y_idx = np.arange(len(y_on), dtype=np.float64)
    found = np.full(len(grid), np.nan)
    for g, t in enumerate(grid):
        c = int(round(t / ONSET_HOP))
        i0, i1 = max(0, c - half), min(len(x_on), c + half)
        if i1 - i0 < half:
            continue
        xs = x_on[i0:i1].astype(np.float64)
        x_norm = float(np.sqrt((xs ** 2).sum()))
        if x_norm <= 0:
            continue
        to = np.interp(np.arange(i0, i1) * ONSET_HOP, grid, vals)
        ys = np.interp((to[None, :] + lags[:, None]) / ONSET_HOP, y_idx, y_on, left=0.0, right=0.0)
        score = (ys @ xs) / (np.sqrt((ys ** 2).sum(axis=1)) * x_norm + 1e-12)
        b = int(np.argmax(score))
        if (b == 0 or b == len(lags) - 1 or score[b] < ONSET_MIN_SCORE
                or score[b] - float(np.median(score)) < ONSET_MIN_PEAK):
            continue
        a, m, z = score[b - 1], score[b], score[b + 1]
        curve = a - 2 * m + z
        found[g] = lags[b] + (0.5 * (a - z) / curve * ONSET_HOP if curve < 0 else 0.0)
    lo, hi = region
    in_region = (grid >= lo) & (grid <= hi)
    ok = ~np.isnan(found)
    if not in_region.any() or (ok & in_region).sum() < ONSET_MIN_SHARE * in_region.sum():
        return np.zeros(len(grid))
    q1, overall, q3 = (float(v) for v in np.percentile(found[ok & in_region], [25, 50, 75]))
    if q3 - q1 > ONSET_MAX_IQR:
        return np.zeros(len(grid))
    reach = ONSET_SMOOTH_S
    out = np.empty(len(grid))
    for g, t in enumerate(grid):
        near = ok & (np.abs(grid - t) <= reach)
        out[g] = float(np.median(found[near])) if near.sum() >= 5 else overall
    return out


SYNC_PIECE_TOL = 0.3  # s: path points this close to the running median offset are on the same piece
SYNC_MEDIAN_S = 2.0  # half-width of the running median along the path


def _running_median(x: np.ndarray, half: int) -> np.ndarray:
    if x.size == 0:
        return x.copy()
    pad = np.pad(x, half, mode="edge")
    win = np.lib.stride_tricks.sliding_window_view(pad, 2 * half + 1)
    return np.median(win, axis=1)


def _piecewise_map(tt: np.ndarray, to: np.ndarray, grid: np.ndarray, tempo: float,
                   smooth: np.ndarray) -> np.ndarray:
    """Video time -> original time at ``grid``, following steps in the DTW path.

    ``smooth`` is the +-8 s straight-line map, used where too few path points
    agree with the local offset."""
    off = to - tempo * tt
    med = _running_median(off, max(1, int(round(SYNC_MEDIAN_S / SYNC_HOP))))
    vals = np.empty_like(grid)
    for g, t in enumerate(grid):
        k = int(np.clip(np.searchsorted(tt, t), 0, len(tt) - 1))
        ref = med[k]
        sel = (np.abs(tt - t) <= 8.0) & (np.abs(off - ref) <= SYNC_PIECE_TOL)
        # Only the points of the stretch around t: a later piece at the same
        # offset (after a cut and a matching insert) is a different stretch.
        idx = np.nonzero(sel)[0]
        if idx.size >= 10:
            # keep the run of selected indices that contains (or is nearest) k
            breaks = np.nonzero(np.diff(idx) > int(round(1.0 / SYNC_HOP)))[0]
            starts = np.concatenate(([0], breaks + 1))
            ends = np.concatenate((breaks + 1, [idx.size]))
            best = min(range(len(starts)), key=lambda r: 0 if idx[starts[r]] <= k < idx[ends[r] - 1] + 1
                       else min(abs(idx[starts[r]] - k), abs(idx[ends[r] - 1] - k)))
            idx = idx[starts[best]:ends[best]]
        if idx.size >= 10 and np.ptp(tt[idx]) >= 1.0:
            A = np.stack([tt[idx] - t, np.ones(idx.size)], axis=1)
            coef, *_ = np.linalg.lstsq(A, to[idx], rcond=None)
            vals[g] = coef[1]
        elif idx.size:
            vals[g] = ref + tempo * t
        else:
            vals[g] = smooth[g]
    return np.maximum.accumulate(vals)


# ---------------------------------------------------------------------------
# Building transcript words
# ---------------------------------------------------------------------------

FILL_KNOTS = 8
MIN_COVERAGE = 0.7
MIN_LINES = 3


def split_lyric_words(lines: list[str]) -> list[LyricWord]:
    words: list[LyricWord] = []
    for li, line in enumerate(lines):
        tokens = line.split()
        if len(tokens) == 1 and not any(c.isspace() for c in line) and _is_spaceless(line):
            tokens = list(line)
        joined = len(tokens) > 1 and len(tokens) == len(line)  # characters of a spaceless line
        for ti, tok in enumerate(tokens):
            words.append(LyricWord(tok, li, max(0.25, char_units(tok)), spaced=not (joined and ti > 0)))
    return words


def _is_spaceless(text: str) -> bool:
    """Japanese/Chinese lines carry no spaces; time them character by character."""
    cjk = sum(1 for c in text if 0x3040 <= ord(c) <= 0x30FF or 0x4E00 <= ord(c) <= 0x9FFF)
    return len(text) > 6 and cjk >= 0.6 * len(text)


def _word_spans(ln: TjLine, words: list[LyricWord], spans: _Spans, w0: int, w1: int,
                unit_px: float) -> list[tuple[float, float]]:
    """Screen columns of each lyric word on a matched line.

    Words are laid out in proportion to their widths; a predicted space that
    sits near a gap seen on screen snaps to that gap.
    """
    width = ln.x1 - ln.x0
    all_cuts = spans.cuts(w0, w1)
    fracs = [f for f, sp in all_cuts if sp]
    total = spans.units(w0, w1)
    half_space = 0.5 * spans.space / total * width
    picked = iter(_pick_gaps(ln, fracs, unit_px))
    cuts: list[tuple[float, float]] = []
    for f, sp in all_cuts:
        p = ln.x0 + f * width
        g = next(picked) if sp else None
        if g is not None:
            cuts.append((float(g[0]), float(g[1])))
        elif sp:
            cuts.append((p - half_space, p + half_space))
        else:
            cuts.append((p, p))
    out = []
    left = float(ln.x0)
    for a, b in cuts:
        out.append((left, max(left, a)))
        left = b
    out.append((left, float(ln.x1)))
    return out


# The wipe colours a syllable's whole box, but only the fill inside the dark
# outline is measured: the box starts a little left of the first fill column
# and ends a little right of the last one (outline plus side bearing), in
# syllable widths.
BOX_LEAD = 0.10
BOX_TRAIL = 0.15
START_INSET = 0.1  # syllable widths in from the first fill column where the start is measured
END_INSET = 0.15  # syllable widths in from the last fill column where the end is measured
EDGE_FIT = 0.45  # syllable widths at each end of a word fitted for its start and end


def _edge_fit(ln: TjLine, x_lo: float, x_hi: float):
    """Robust straight line ``t = c + slope * x`` through the wipe times of the
    text columns in ``[x_lo, x_hi]`` (Theil-Sen, so a few late or early
    columns do not tilt it). None when there are too few columns."""
    cols = np.arange(math.ceil(x_lo), math.floor(x_hi) + 1)
    prof = _text_profile(ln)
    idx = cols - ln.x0
    ok = (idx >= 0) & (idx < len(prof))
    text = cols[ok][prof[idx[ok]]]
    if text.size >= 3:
        cols = text
    if cols.size < 2:
        return None
    xs = cols.astype(np.float64)
    ts = np.interp(xs, ln.xs, ln.ts)
    i, j = np.triu_indices(len(xs), 1)
    slope = float(np.median((ts[j] - ts[i]) / (xs[j] - xs[i])))
    slope = max(0.0, slope)
    c = float(np.median(ts - slope * xs))
    return c, slope


def _box_times(ln: TjLine, a: float, b: float, unit_px: float, lo: float, hi: float):
    """Wipe time at a word's box edges and a function giving the time at any
    fraction of the box. ``a``/``b`` are the word's first fill column and the
    column after its last; ``lo``/``hi`` bound the result (neighbouring words).

    The very first and last columns of a word are the least reliable (a stray
    pixel at the edge, thin final strokes that only turn sung once the wipe is
    already in the next word), so each edge is fitted over the first or last
    part of the word and carried out to the box edge at the wipe's speed there.
    """
    last = max(a, b - 1.0)
    reach = EDGE_FIT * unit_px
    lead = BOX_LEAD * unit_px
    trail = BOX_TRAIL * unit_px
    t_in = ln.time_at(min(last, a + START_INSET * unit_px))
    t_out = ln.time_at(max(a, last - END_INSET * unit_px))
    fs = _edge_fit(ln, a, min(last, a + reach))
    fe = _edge_fit(ln, max(a, last - reach), last)
    start = fs[0] + fs[1] * (a - lead) if fs else t_in
    end = fe[0] + fe[1] * (last + trail) if fe else t_out
    start = min(max(start, lo), t_in)
    end = min(end, hi)
    if end <= start:
        end = min(hi, max(t_out, start + 0.05))
    box0, box1 = a - lead, last + trail
    split_in, split_out = min(last, a + reach), max(a, last - reach)

    def at(f: float) -> float:
        x = box0 + f * (box1 - box0)
        if x <= split_in and fs:
            t = fs[0] + fs[1] * x
        elif x >= split_out and fe:
            t = fe[0] + fe[1] * x
        else:
            t = ln.time_at(min(max(x, a), last))
        return min(end, max(start, t))

    return start, end, at


def word_timings(reading: WipeReading, lyric_words: list[LyricWord], matches: list[LineMatch],
                 unit_px: float, to_orig) -> list[dict | None]:
    """Start, end and fill knots (original-recording seconds) for each lyric word."""
    out: list[dict | None] = [None] * len(lyric_words)
    spans = _Spans(lyric_words, reading.space_units)
    for m in matches:
        ln = reading.lines[m.tj_line]
        cols = _word_spans(ln, lyric_words, spans, m.w0, m.w1, unit_px)
        prev_end = -math.inf
        for n_w, (j, (a, b)) in enumerate(zip(range(m.w0, m.w1), cols)):
            # The next word's box starts where the wipe leaves this gap.
            nxt = ln.time_at(cols[n_w + 1][0]) if n_w + 1 < len(cols) else math.inf
            s_tj, e_tj, at = _box_times(ln, a, b, unit_px, prev_end, nxt)
            prev_end = e_tj
            start = to_orig(s_tj)
            end = to_orig(e_tj)
            if end <= start:
                end = start + 0.05
            kt = np.maximum.accumulate([at(kk / FILL_KNOTS) for kk in range(1, FILL_KNOTS)])
            knots = [(round(to_orig(float(t)), 3), kk / FILL_KNOTS) for kk, t in zip(range(1, FILL_KNOTS), kt)]
            out[j] = {"start": round(start, 3), "end": round(end, 3), "_syl": knots}
    return out


def time_lyrics(video_path: str, audio_path: str, lines: list[str], *,
                sync_audio: np.ndarray | None = None) -> tuple[list[dict], dict]:
    """Lyric segments timed from a TJ karaoke video.

    ``lines`` are the lyric lines as displayed (markup already removed).
    Returns ``(segments, stats)``; segments use the transcript word shape
    with ``_syl`` fill knots still in absolute seconds.
    """
    stats: dict = {}
    t0 = time.perf_counter()
    # Both soundtracks are only needed for the sync at the end: decode them
    # while the video is read.
    tj_audio_job = _Background(load_audio, video_path, SYNC_SR, True)
    orig_job = _Background(load_audio, audio_path, SYNC_SR) if sync_audio is None else None
    info = probe_video(video_path)
    if not info.has_audio:
        # Checked now rather than when the soundtrack is needed for the sync:
        # reading the wipes first would take minutes on a slow CPU for nothing.
        raise TjTimingError("the karaoke video has no soundtrack to sync with the song")
    palette = learn_palette(video_path, info)
    stats["palette_s"] = time.perf_counter() - t0

    t1 = time.perf_counter()
    reading = read_wipes(video_path, info, palette)
    stats["wipe_s"] = time.perf_counter() - t1

    t2 = time.perf_counter()
    lyric_words = split_lyric_words(lines)
    matches, coverage, unit_px = match_lines(reading, lyric_words)
    stats["match_s"] = time.perf_counter() - t2
    stats["coverage"] = coverage
    if coverage < MIN_COVERAGE:
        raise TjTimingError(f"only {coverage:.0%} of the lyrics fit the words on screen")
    if len(matches) < MIN_LINES:
        raise TjTimingError(f"only {len(matches)} lyric lines were found on screen")

    t3 = time.perf_counter()
    # Lines are in start order; one in the other row may end after the last to start.
    region = (reading.lines[0].start - 5.0, max(ln.end for ln in reading.lines) + 5.0)
    tj_audio = tj_audio_job.result()
    orig = sync_audio if orig_job is None else orig_job.result()
    smap = sync_map(tj_audio, orig, SYNC_SR, region)
    stats["sync_s"] = time.perf_counter() - t3
    stats.update(tempo=smap.tempo, offset=smap.offset, key_shift=smap.key_shift, sync_cost=smap.mean_cost,
                 sync_contrast=smap.contrast)

    _check_line_spans(reading, matches, smap)
    _check_repeat_choice(reading, lyric_words, matches, smap)
    timings = word_timings(reading, lyric_words, matches, unit_px, smap)
    segments = _segments(lines, lyric_words, timings)
    stats["total_s"] = time.perf_counter() - t0
    stats["lines"] = len(reading.lines)
    return segments, stats


LINE_SPAN_RATIO = (0.6, 1.6)  # a sung line's length in the song / its length on screen (at the tempo)


def _check_line_spans(reading: WipeReading, matches: list[LineMatch], smap) -> None:
    """Every line wiped on screen must last about as long in the song.

    When TJ's arrangement has a part the song does not (an extra chorus, a
    longer bridge), the sync squeezes that part into a moment of the song and
    the lines shown in it would all be timed on top of each other.
    """
    tempo = float(getattr(smap, "tempo", 1.0)) or 1.0
    for m in matches:
        ln = reading.lines[m.tj_line]
        d_tj = ln.end - ln.start
        if d_tj < 1.0:
            continue
        ratio = (smap(ln.end) - smap(ln.start)) / (d_tj * tempo)
        if not LINE_SPAN_RATIO[0] <= ratio <= LINE_SPAN_RATIO[1]:
            raise TjTimingError(
                f"the karaoke arrangement differs from the song around {ln.start:.0f}s of the video "
                f"(a line lasting {d_tj:.1f}s there maps to {ratio * d_tj * tempo:.1f}s of the song)")


SKIP_MIN_S = 3.0  # the sync skipping this much of the song (within a few seconds of video)...
SKIP_WINDOW_S = 3.0  # ...counts as a part of the song the karaoke arrangement leaves out


def _skipped_song(reading: WipeReading, smap) -> float:
    """Longest stretch of the song (s) the karaoke video jumps over while its lyrics run."""
    kt = np.asarray(getattr(smap, "knots_tj", []), dtype=float)
    ko = np.asarray(getattr(smap, "knots_orig", []), dtype=float)
    if kt.size < 2 or not reading.lines:
        return 0.0
    tempo = float(getattr(smap, "tempo", 1.0)) or 1.0
    sel = (kt >= reading.lines[0].start - 1.0) & (kt <= max(ln.end for ln in reading.lines) + 1.0)
    kt, off = kt[sel], ko[sel] - tempo * kt[sel]
    if kt.size < 2:
        return 0.0
    step = max(1, int(round(SKIP_WINDOW_S / max(1e-6, float(np.median(np.diff(kt)))))))
    if kt.size <= step:
        return float(off[-1] - off[0])
    return float(np.max(off[step:] - off[:-step]))


def _check_repeat_choice(reading: WipeReading, lyric_words: list[LyricWord], matches: list[LineMatch],
                         smap) -> None:
    """Reject when a repeated part may have been matched to the wrong repetition.

    When the karaoke arrangement plays a repeated part (a chorus sung again
    with the same music and words) fewer times than the song, the lyrics have
    a copy that is not on screen, and the sync jumps over one repetition of
    the song. Nothing ties the copy the screen lines were matched to to the
    repetition the sync kept: the copies are the same text and the same music.
    If they disagree, a whole chorus is timed one repetition off and its own
    words are squeezed in elsewhere, so this combination is not trusted.
    """
    shown = np.zeros(len(lyric_words), dtype=bool)
    for m in matches:
        shown[m.w0:m.w1] = True
    texts: dict[int, list[str]] = {}
    line_shown: dict[int, bool] = {}
    for w, on in zip(lyric_words, shown):
        texts.setdefault(w.line, []).append(w.text)
        line_shown[w.line] = line_shown.get(w.line, False) or bool(on)
    key = {li: re.sub(r"[\W_]+", "", " ".join(ws).lower()) for li, ws in texts.items()}
    on_screen = {key[li] for li, on in line_shown.items() if on and key[li]}
    if not any(key[li] in on_screen for li, on in line_shown.items() if not on and key[li]):
        return
    skipped = _skipped_song(reading, smap)
    if skipped >= SKIP_MIN_S:
        raise TjTimingError(
            f"the karaoke video leaves out {skipped:.0f}s of the song while the lyrics repeat lines it does "
            "not show: cannot tell which repetition it plays")


MIN_EST_UNITS = 4.0  # estimated words wider than this (in syllables)...
MIN_EST_S_PER_UNIT = 0.08  # ...need at least this much time per syllable in their gap
MAX_EST_S_PER_UNIT = 1.0  # a gap with more time per syllable has an interlude in it


def _edge_words(words: list[LyricWord], anchor: float, before: bool) -> list[dict]:
    """Estimated entries for untimed ``words`` right before (or after) ``anchor``.

    They take about as long as they are sung, shared by syllable count, and
    do not start before the song.
    """
    syllables = [sung_units(w.text) for w in words]
    total = sum(syllables)
    length = SECONDS_PER_UNIT * total
    start, end = (max(min(0.0, anchor), anchor - length), anchor) if before else (anchor, anchor + length)
    out: list[dict] = []
    t = start
    for w, n in zip(words, syllables):
        e = t + (end - start) * n / total
        out.append({"word": w.text, "start": round(t, 3), "end": round(e, 3), "estimated": True})
        t = e
    return out


def _segments(lines: list[str], lyric_words: list[LyricWord], timings: list[dict | None]) -> list[dict]:
    # Words the screen did not show get times between their timed neighbours.
    timed = [i for i, t in enumerate(timings) if t is not None]
    if not timed:
        raise TjTimingError("no lyric word got a time")
    # Unless there is no room for them: then the lyrics have words that are
    # not sung there (a chorus repeated once more than in the song, a verse
    # of another version), and the ones around them may be matched wrong too.
    for p, q in zip(timed, timed[1:]):
        if q - p < 2:
            continue
        units = sum(w.units for w in lyric_words[p + 1:q])
        gap = timings[q]["start"] - timings[p]["end"]  # type: ignore[index]
        if units >= MIN_EST_UNITS and gap < MIN_EST_S_PER_UNIT * units:
            raise TjTimingError(
                f"{q - p - 1} lyric words ({lyric_words[p + 1].text!r}...) were not on screen and have "
                f"only {max(0.0, gap):.1f}s between their neighbours")
    entries: list[dict | None] = []
    for i, w in enumerate(lyric_words):
        t = timings[i]
        if t is not None:
            entries.append({"word": w.text, **t})
            continue
        prev = max((p for p in timed if p < i), default=None)
        nxt = min((p for p in timed if p > i), default=None)
        if prev is None or nxt is None:
            entries.append(None)
            continue
        a, b = timings[prev]["end"], timings[nxt]["start"]  # type: ignore[index]
        span_words = nxt - prev - 1
        pos = i - prev - 1
        step = max(0.0, b - a) / max(1, span_words)
        s = a + step * pos
        entries.append({"word": w.text, "start": round(s, 3), "end": round(s + step, 3), "estimated": True})

    # Words before the first timed word or after the last one, on the same
    # line (an opening "Yeah", a closing ad-lib), take about their sung length
    # just before or after it. Lines with no timed word stay out here: the
    # transcript spreads those over their gap.
    first, last = timed[0], timed[-1]
    lead = [i for i in range(first) if lyric_words[i].line == lyric_words[first].line]
    tail = [i for i in range(last + 1, len(lyric_words)) if lyric_words[i].line == lyric_words[last].line]
    edges = [(lead, timings[first]["start"], True), (tail, timings[last]["end"], False)]  # type: ignore[index]
    # So do words next to an interlude, instead of being spread all over it:
    # the ones that open the line after it before that line, others after the
    # word before them.
    for p, q in zip(timed, timed[1:]):
        run = range(p + 1, q)
        start, end = timings[p]["end"], timings[q]["start"]  # type: ignore[index]
        if run and end - start > MAX_EST_S_PER_UNIT * sum(sung_units(lyric_words[i].text) for i in run):
            opening = [i for i in run if lyric_words[p].line != lyric_words[i].line == lyric_words[q].line]
            edges += [([i for i in run if i not in opening], start, False), (opening, end, True)]
    for run, anchor, before in edges:
        for i, e in zip(run, _edge_words([lyric_words[i] for i in run], anchor, before)):
            entries[i] = e

    segments: list[dict] = []
    by_line: dict[int, list[dict]] = {}
    for w, e in zip(lyric_words, entries):
        if e is not None:
            by_line.setdefault(w.line, []).append(e)
    for li, text in enumerate(lines):
        words = by_line.get(li)
        if not words:
            continue
        for a, b in zip(words, words[1:]):
            if b["start"] < a["start"]:
                b["start"] = a["start"]
            if a["end"] > b["start"]:
                a["end"] = max(a["start"], b["start"])
        for w in words:
            if w["end"] < w["start"]:
                w["end"] = w["start"]
        # "_line": the index in ``lines`` (repeated lines have the same text).
        segments.append({"text": text, "start": words[0]["start"], "end": words[-1]["end"], "words": words,
                         "_line": li})
    return segments


def _main(argv: list[str]) -> int:
    import argparse

    p = argparse.ArgumentParser(description="Time lyrics from a TJ karaoke video")
    p.add_argument("video")
    p.add_argument("audio")
    p.add_argument("lyrics", help="lyrics JSON with a 'lines' list")
    args = p.parse_args(argv)
    with open(args.lyrics, encoding="utf-8") as f:
        lines = [str(x).strip() for x in json.load(f).get("lines", []) if str(x).strip()]
    try:
        segments, stats = time_lyrics(args.video, args.audio, lines)
    except TjTimingError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False))
        return 1
    print(json.dumps({"stats": stats, "segments": segments}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
