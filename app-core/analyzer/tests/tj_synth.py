"""A made-up song rendered two ways, for testing and timing ``tj_timing``.

* the "original recording": chords, bass, drums and a sung melody;
* a TJ-style karaoke video of it: a re-recorded backing track (other
  instruments, a little slower, a few seconds of title card first) and the
  lyrics drawn in two rows on a moving background, each line wiped from white
  to blue syllable by syllable.

The true time of every syllable in the original recording is known, so the
timing read back from the video can be scored. Needs numpy, Pillow (only for
real glyphs, otherwise every syllable is drawn as a block) and ffmpeg.
"""

from __future__ import annotations

import math
import os
import subprocess
from dataclasses import dataclass, field

import numpy as np

SR = 22050
BEAT = 0.625  # 96 bpm
TJ_RATE = 1.02  # TJ's video runs 2 % slower than the original...
TJ_OFFSET = 3.0  # ...and starts with 3 s of title card

LYRICS = [
    "오늘도 나는 창가에 앉아",
    "멀리 지나가는 구름을 봐",
    "바람이 불어오는 저녁에",
    "작은 노래를 불러 보네",
    "우리 함께 걷던 그 길 위에",
    "아직 남아 있는 발자국",
    "하나 둘 세어 보다가",
    "어느새 별이 떠오르네",
    "괜찮아 천천히 가도 돼",
    "내일은 또 다른 하루니까",
    "손을 잡고 노래해 봐",
    "환한 햇살 아래서",
    "기억 속의 작은 정원에",
    "꽃이 피고 또 지는 동안",
    "나는 여기 서 있을게",
    "언제라도 돌아와 줘",
    "괜찮아 천천히 가도 돼",
    "내일은 또 다른 하루니까",
    "손을 잡고 노래해 봐",
    "환한 햇살 아래서",
]


def tj_time(t_orig: float) -> float:
    return t_orig * TJ_RATE + TJ_OFFSET


def orig_time(t_tj: float) -> float:
    return (t_tj - TJ_OFFSET) / TJ_RATE


@dataclass
class Syllable:
    char: str
    start: float  # original-recording seconds
    end: float
    pitch: int  # midi


@dataclass
class Score:
    lines: list[str]
    syllables: list[list[Syllable]]  # per line, spaces left out
    chords: list[tuple[float, int, bool]]  # (start, root midi, minor)
    end: float
    vocal_start: float = 0.0
    char_index: list[list[int]] = field(default_factory=list)  # position of each syllable in its line


def make_score(seed: int = 1, lines: list[str] | None = None, held: bool = False) -> Score:
    """``held``: every third line ends on a long held note (its last syllable
    is wiped much more slowly than the rest of the line)."""
    rng = np.random.default_rng(seed)
    lines = lines or LYRICS
    t = 10.0
    syllables: list[list[Syllable]] = []
    char_index: list[list[int]] = []
    roots = [60, 57, 53, 55, 62, 64, 59, 52]
    for li, line in enumerate(lines):
        if li and li % 8 == 0:
            t += 8 * BEAT  # instrumental break
        out, idx = [], []
        last_ci = max(ci for ci, ch in enumerate(line) if ch != " ")
        for ci, ch in enumerate(line):
            if ch == " ":
                continue
            beats = rng.choice([0.5, 0.5, 0.5, 1.0, 1.0, 1.5])
            if held and li % 3 == 2 and ci == last_ci:
                beats = 4.0
            dur = beats * BEAT
            out.append(Syllable(ch, round(t, 4), round(t + 0.85 * dur, 4), int(rng.choice([60, 62, 64, 65, 67, 69]))))
            idx.append(ci)
            t += dur
        syllables.append(out)
        char_index.append(idx)
        t += rng.choice([1, 2]) * BEAT
    end = t + 6.0
    chords = []
    c = 0.0
    while c < end:
        chords.append((c, int(rng.choice(roots)), bool(rng.random() < 0.4)))
        c += 4 * BEAT
    return Score(lines, syllables, chords, end, syllables[0][0].start, char_index)


SECTIONS = {
    "A": ["오늘도 나는 창가에 앉아", "멀리 지나가는 구름을 봐"],
    "B": ["우리 함께 걷던 그 길 위에", "아직 남아 있는 발자국"],
    "C": ["괜찮아 천천히 가도 돼", "내일은 또 다른 하루니까"],
    "D": ["기억 속의 작은 정원에", "꽃이 피고 또 지는 동안"],
}


def make_form_score(form: list[str], sections: dict[str, list[str]] | None = None, seed: int = 1) -> Score:
    """A song built from sections (``form`` like ``["A", "C", "B", "C", "C"]``).

    Every repetition of a section is the same music: the same chords, rhythm
    and melody, and the same words, as a real chorus. Sections start on a bar
    line; a 4-bar intro of other chords comes first (10 s, as ``make_score``).
    """
    rng = np.random.default_rng(seed)
    sections = sections or SECTIONS
    roots = [60, 57, 53, 55, 62, 64, 59, 52]

    def chord():
        return int(rng.choice(roots)), bool(rng.random() < 0.4)

    plans = {}
    for name in sorted(set(form)):
        b = 0.0
        plan = []
        for line in sections[name]:
            sy = []
            for ci, ch in enumerate(line):
                if ch == " ":
                    continue
                beats = float(rng.choice([0.5, 0.5, 0.5, 1.0, 1.0, 1.5]))
                sy.append((ci, ch, b, beats, int(rng.choice([60, 62, 64, 65, 67, 69]))))
                b += beats
            plan.append(sy)
            b += float(rng.choice([1, 2]))
        bars = int(math.ceil(b / 4.0))
        plans[name] = (plan, bars, [chord() for _ in range(bars)])
    bar = 4 * BEAT
    chords = [(k * bar,) + chord() for k in range(4)]
    t = 4 * bar
    lines, syllables, char_index = [], [], []
    for name in form:
        plan, bars, ch = plans[name]
        for li, sy in enumerate(plan):
            lines.append(sections[name][li])
            syllables.append([Syllable(c, round(t + b0 * BEAT, 4), round(t + (b0 + 0.85 * nb) * BEAT, 4), p)
                              for _, c, b0, nb, p in sy])
            char_index.append([ci for ci, *_ in sy])
        chords += [(t + k * bar, r, m) for k, (r, m) in enumerate(ch)]
        t += bars * bar
    end = t + 6.0
    c = t
    while c < end:
        chords.append((c,) + chord())
        c += bar
    return Score(lines, syllables, chords, end, syllables[0][0].start, char_index)


def _tone(freq, dur, sr, harmonics):
    n = max(1, int(dur * sr))
    tt = np.arange(n) / sr
    sig = np.zeros(n, dtype=np.float32)
    for k, amp in harmonics:
        if freq * k < sr / 2:
            sig += amp * np.sin(2 * np.pi * freq * k * tt).astype(np.float32)
    env = np.minimum(1.0, tt / 0.02) * np.exp(-tt * 1.5)
    return (sig * env).astype(np.float32)


def _midi(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def _add(buf, start, sig):
    i = int(start * SR)
    if i >= len(buf):
        return
    j = min(len(buf), i + len(sig))
    buf[i:j] += sig[: j - i]


def render_audio(score: Score, karaoke: bool, seed: int = 2, key_shift: int = 0) -> np.ndarray:
    """The original mix, or (``karaoke``) TJ's backing track on TJ's timeline,
    transposed by ``key_shift`` semitones."""
    rng = np.random.default_rng(seed)
    ks = key_shift if karaoke else 0
    warp = tj_time if karaoke else (lambda x: x)
    stretch = TJ_RATE if karaoke else 1.0
    total = warp(score.end) + 1.0
    buf = np.zeros(int(total * SR), dtype=np.float32)
    saw = [(k, 1.0 / k) for k in range(1, 7)]
    organ = [(1, 1.0), (2, 0.5), (3, 0.6), (4, 0.2), (6, 0.3)]
    square = [(k, 1.0 / k) for k in (1, 3, 5, 7)]
    bar = 4 * BEAT * stretch
    for start, root, minor in score.chords:
        notes = [root, root + (3 if minor else 4), root + 7]
        for n in notes:
            if karaoke:
                _add(buf, warp(start), 0.10 * _tone(_midi(n + 12 + ks), bar, SR, organ))
            else:
                _add(buf, warp(start), 0.10 * _tone(_midi(n), bar, SR, saw))
        _add(buf, warp(start), 0.18 * _tone(_midi(root - 12 + ks), bar, SR, square if karaoke else [(1, 1.0), (2, 0.3)]))
    # drums
    b = 0.0
    while b < score.end:
        kick = np.sin(2 * np.pi * 55 * np.arange(int(0.15 * SR)) / SR) * np.exp(-np.arange(int(0.15 * SR)) / (0.04 * SR))
        _add(buf, warp(b), 0.3 * kick.astype(np.float32))
        noise = rng.normal(0, 1, int(0.05 * SR)).astype(np.float32) * np.exp(-np.arange(int(0.05 * SR)) / (0.01 * SR)).astype(np.float32)
        _add(buf, warp(b + BEAT / 2), (0.05 if karaoke else 0.08) * noise)
        b += BEAT
    # melody: the singer, or TJ's guide melody
    for line in score.syllables:
        for s in line:
            dur = (s.end - s.start) * stretch
            f = _midi(s.pitch + (12 + ks if karaoke else 0))
            if karaoke:
                sig = _tone(f, dur, SR, [(1, 1.0), (3, 0.11), (5, 0.04)])
            else:
                tt = np.arange(int(dur * SR)) / SR
                vib = np.sin(2 * np.pi * 5.5 * tt) * 0.004
                ph = 2 * np.pi * f * np.cumsum(1 + vib) / SR
                sig = sum(a * np.sin(k * ph) for k, a in ((1, 1.0), (2, 0.5), (3, 0.25))).astype(np.float32)
                sig *= np.minimum(1, tt / 0.03).astype(np.float32)
            _add(buf, warp(s.start), 0.22 * sig)
    if karaoke:
        buf[: int(TJ_OFFSET * SR)] *= 0.0
    peak = float(np.abs(buf).max()) or 1.0
    return (0.8 * buf / peak).astype(np.float32)


def write_wav(path: str, audio: np.ndarray, sr: int = SR) -> None:
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()
    import wave

    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm)


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------

W, H = 640, 360  # the reference size; other sizes scale everything
FPS = 30
FONT_SIZE = 30
ROW_TOP = (232, 284)  # top of each lyric row
UNSUNG = (255, 255, 255)
SUNG = (40, 110, 255)
PINK = (255, 70, 150)
OUTLINE = (12, 18, 60)


@dataclass
class Style:
    """How the karaoke video looks; the defaults are the plain test video."""

    width: int = W
    height: int = H
    fps: int = FPS
    crf: int = 30
    sung: tuple[int, int, int] = SUNG
    duet: tuple[int, int, int] | None = None  # second singer's colour (every other pair of lines)
    background: str = "pan"  # "pan": slow colourful pan; "busy": fast, wipe-coloured clutter
    title_in_rows: bool = False  # title card text drawn where the lyrics go
    ending_card: bool = False  # white text over the lyric rows after the song
    countdown: bool = False  # four dots counting in each line after a break
    instant_swap: bool = False  # next line replaces a finished one at once (no blank frames)
    lead: float = 3.0  # s a line appears (at most) before its wipe starts
    # Variants of how real TJ videos may look (see docs/tj_video_layout.md).
    gradient: bool = False  # sung fill shades from light (top) to dark (bottom), unsung white to pale grey
    soft_edge: float = 0.0  # px (reference size) over which the wipe front blends sung into unsung
    outline: float = 2.0  # outline width (reference px)
    shadow: bool = False  # dark drop shadow down-right of the text
    trio: tuple[int, int, int] | None = None  # third colour (both singers, purple) on every third pair
    marker: bool = False  # a duet marker (coloured note with a white 남/여) left of each line
    interlude: bool = False  # white "간주중" in the top row during instrumental breaks
    ruby: bool = False  # small reading under each syllable (furigana / pronunciation), wiped with it
    logo: str = ""  # "corner": static TJ logo bottom right; "pulse": the logo flashes white/red
    tilde: bool = False  # TJ draws "~" after a held last syllable; the lyrics do not have it
    chorus_yellow: bool = False  # the last word of every other line is a yellow backing part, wiped too
    countdown_inline: bool = False  # the countdown dots sit in the lyric row left of the line, filling left to right
    flash_back: bool = False  # a finished line turns white again for a moment before it goes
    # Latin letters drawn in this (wider) font: their on-screen widths then
    # differ from the matcher's width model (mixed Latin/Hangul lines).
    latin_font: str = ""
    # A steady coloured box behind both lyric rows (a caption panel), filled
    # with this colour, or shading to ``lyric_box_to`` from left to right.
    lyric_box: tuple[int, int, int] | None = None
    lyric_box_to: tuple[int, int, int] | None = None
    lyric_box_cut: float = 0.0  # instead of shading: the box cuts between its two colours every this many s

    @property
    def scale(self) -> float:
        return self.height / H

    def line_colour(self, li: int) -> tuple[int, int, int]:
        if self.trio is not None and (li // 2) % 3 == 2:
            return self.trio
        if self.duet is not None and (li // 2) % 2 == 1:
            return self.duet
        return self.sung


def find_font() -> str | None:
    for p in (
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
        "C:/Windows/Fonts/malgunbd.ttf",
        "C:/Windows/Fonts/malgun.ttf",
    ):
        if os.path.isfile(p):
            return p
    return None


@dataclass
class LineLayout:
    row: int
    x0: float
    char_x: list[tuple[float, float]]  # per character of the line
    sung: np.ndarray  # RGBA strip (h x W x 4)
    unsung: np.ndarray
    top: int
    appear: float  # TJ seconds
    vanish: float
    syl: list[tuple[float, float, float, float]]  # (tj start, tj end, x0, x1)

    def front(self, t: float) -> float:
        """Wipe position at TJ time ``t``."""
        x = -1.0
        for s0, s1, a, b in self.syl:
            if t < s0:
                break
            x = b if t >= s1 else a + (b - a) * (t - s0) / (s1 - s0)
        return x

    def time_at(self, x: float) -> float:
        """TJ time the wipe reaches column ``x`` (inverse of :meth:`front`)."""
        for s0, s1, a, b in self.syl:
            if x <= a:
                return s0
            if x <= b:
                return s0 + (s1 - s0) * (x - a) / (b - a)
        return self.syl[-1][1]


YELLOW = (255, 214, 40)
PURPLE = (160, 70, 230)
RUBY_ROW_TOP = (196, 268)  # rows moved up to make room for the reading under each line


def _char_font(ch: str, font, latin_font):
    return latin_font if (latin_font is not None and ch.isascii() and ch != " ") else font


def _strip(text: str, x0: float, font, fill, char_x, width: int, strip_h: int, sc: float, stroke: int,
           st: Style | None = None, fills: list | None = None, ruby_font=None, latin_font=None) -> np.ndarray:
    """One lyric line drawn in one colour state (RGBA, ``strip_h x width``).

    ``fills`` gives each character its own colour (backing parts); ``st``
    adds the shading, shadow and reading under the line that a style asks for.
    """
    from PIL import Image, ImageDraw

    st = st or Style()
    fills = fills or [fill] * len(text)
    img = Image.new("RGBA", (width, strip_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    y_text = int(4 * sc)
    if font is not None:
        if st.shadow:
            off = max(2, int(round(3 * sc)))
            d.text((x0 + off, y_text + off), text, font=font, fill=(0, 0, 0, 200), stroke_width=stroke,
                   stroke_fill=(0, 0, 0, 200))
        # Outline first, then each character's fill on top (one colour per character).
        if latin_font is None:
            d.text((x0, y_text), text, font=font, fill=OUTLINE + (255,), stroke_width=stroke,
                   stroke_fill=OUTLINE + (255,))
        else:
            for (a, _), ch in zip(char_x, text):
                if ch != " ":
                    d.text((a, y_text), ch, font=_char_font(ch, font, latin_font), fill=OUTLINE + (255,),
                           stroke_width=stroke, stroke_fill=OUTLINE + (255,))
        for (a, _), ch, f in zip(char_x, text, fills):
            if ch != " ":
                d.text((a, y_text), ch, font=_char_font(ch, font, latin_font), fill=f + (255,))
        if ruby_font is not None:
            ry = y_text + int(round((FONT_SIZE + 3) * sc))
            for (a, b), ch, f in zip(char_x, text, fills):
                if ch == " ":
                    continue
                rw = ruby_font.getlength(ch)
                d.text(((a + b) / 2 - rw / 2, ry), ch, font=ruby_font, fill=f + (255,),
                       stroke_width=max(1, stroke // 2), stroke_fill=OUTLINE + (255,))
    else:
        # No Korean font: every syllable is a made-up glyph of outlined strokes
        # (two uprights and two bars), shaped by the character so that lines
        # differ, much like real letters.
        sw = 3 * sc
        for (a, b), ch, f in zip(char_x, text, fills):
            if ch == " ":
                continue
            top, bot = 8 * sc, (8 + FONT_SIZE - 6) * sc
            l, r = a + 3 * sc, b - 3 * sc
            k = ord(ch)
            xs = [l, l + (r - l) * (0.45 + 0.1 * (k % 3))]
            ys = [top + (bot - top) * (0.2 + 0.1 * (k % 2)), top + (bot - top) * 0.75]
            rects = [(x, top, x + sw, bot) for x in xs] + [(l, y, r, y + sw) for y in ys]
            for x0_, y0, x1, y1 in rects:
                d.rectangle([x0_ - stroke, y0 - stroke, x1 + stroke, y1 + stroke], fill=OUTLINE + (255,))
            for x0_, y0, x1, y1 in rects:
                d.rectangle([x0_, y0, x1, y1], fill=f + (255,))
    arr = np.asarray(img).copy()
    if st.gradient:
        # Shade the fill (not the outline) from light at the top to dark at the bottom.
        rgb = arr[..., :3].astype(np.float32)
        is_fill = (arr[..., 3] > 0) & (rgb.max(axis=2) > 110)
        ramp = np.linspace(0.0, 1.0, strip_h, dtype=np.float32)[:, None, None]
        light = rgb + (255 - rgb) * 0.5 * np.clip(1 - 2 * ramp, 0, 1)
        whiteish = (rgb.min(axis=2, keepdims=True) > 200).astype(np.float32)
        shaded = light * (1.0 - (0.4 - 0.25 * whiteish) * ramp)
        arr[..., :3] = np.where(is_fill[..., None], np.clip(shaded, 0, 255), rgb).astype(np.uint8)
    return arr


def layout_lines(score: Score, font_path: str | None, style: Style | None = None) -> list[LineLayout]:
    from PIL import ImageFont

    st = style or Style()
    sc = st.scale
    fs = int(round(FONT_SIZE * sc))
    font = ImageFont.truetype(font_path, fs) if font_path else None
    latin_font = ImageFont.truetype(st.latin_font, fs) if (font_path and st.latin_font) else None
    ruby_font = ImageFont.truetype(font_path, int(round(13 * sc))) if (font_path and st.ruby) else None
    strip_h = int(round((FONT_SIZE + 16 + (17 if ruby_font else 0)) * sc))
    stroke = max(2, int(round(st.outline * sc)))
    margin = (110.0 if (st.marker or st.countdown_inline) else 40.0) * st.width / W
    row_top = RUBY_ROW_TOP if ruby_font else ROW_TOP
    out: list[LineLayout] = []
    for li, line in enumerate(score.lines):
        row = li % 2
        shown = line + "~" if (st.tilde and li % 3 == 2) else line
        if font is not None and latin_font is not None:
            widths = [0.0]
            for ch in shown:
                widths.append(widths[-1] + _char_font(ch, font, latin_font).getlength(ch))
        elif font is not None:
            widths = [font.getlength(shown[:k]) for k in range(len(shown) + 1)]
        else:
            widths, x = [0.0], 0.0
            for ch in shown:
                x += (9.0 if ch == " " else 30.0) * sc
                widths.append(x)
        total = widths[-1]
        x0 = margin if row == 0 else st.width - margin - total
        char_x = [(x0 + widths[k], x0 + widths[k + 1]) for k in range(len(shown))]
        colour = st.line_colour(li)
        yellow_from = len(shown)
        if st.chorus_yellow and li % 2 == 1:
            yellow_from = line.rfind(" ") + 1
        unsung_fills = [YELLOW if ci >= yellow_from else UNSUNG for ci in range(len(shown))]
        layers = [_strip(shown, x0, font, colour, char_x, st.width, strip_h, sc, stroke, st, None, ruby_font,
                         latin_font),
                  _strip(shown, x0, font, UNSUNG, char_x, st.width, strip_h, sc, stroke, st, unsung_fills,
                         ruby_font, latin_font)]
        syl = []
        for s, ci in zip(score.syllables[li], score.char_index[li]):
            a, b = char_x[ci]
            syl.append((tj_time(s.start), tj_time(s.end), a, b))
        if shown != line:
            a, b = char_x[-1]
            syl.append((syl[-1][1], syl[-1][1] + 0.25, a, b))  # the tilde is wiped right after the held note
        out.append(LineLayout(row, x0, char_x, layers[0], layers[1], int(round((row_top[row] - 4) * sc)),
                              0.0, 0.0, syl))
    for li, ln in enumerate(out):
        start = ln.syl[0][0]
        if st.instant_swap:
            # TJ style: a line is replaced the moment it has been sung.
            prev_same = out[li - 2].syl[-1][1] + 0.05 if li >= 2 else 0.0
        else:
            prev_same = out[li - 2].syl[-1][1] + 0.3 if li >= 2 else 0.0
        ln.appear = max(prev_same, start - st.lead, TJ_OFFSET + 0.5)
        ln.vanish = ln.syl[-1][1] + (1.2 if st.flash_back else 0.4)
        if li + 2 < len(out):
            nxt = out[li + 2].syl[0][0]
            ln.vanish = min(ln.vanish, nxt - 0.2)
    for li, ln in enumerate(out):
        if li + 2 < len(out):
            ln.vanish = min(ln.vanish, out[li + 2].appear)  # never two lines in one row at once
    return out


def _background(rng, frames_hint: int, style: Style | None = None):
    """A colourful texture panned slowly, with white and blue patches in it."""
    from PIL import Image

    st = style or Style()
    if st.background == "busy":
        # Fine-grained clutter in the wipe's own colours, white and near-black,
        # so that sung- and unsung-coloured pixels sit next to dark ones.
        small = rng.random((40, 70, 3))
        pick = rng.random((40, 70))
        cols = [np.array(st.sung) / 255, np.array(st.duet or PINK) / 255, np.array([0.97, 0.97, 0.97]),
                np.array([0.05, 0.05, 0.1])]
        for ci, c in enumerate(cols):
            sel = (pick >= 0.12 * ci) & (pick < 0.12 * (ci + 1))
            small[sel] = c
        tex = Image.fromarray((small * 255).astype(np.uint8)).resize(
            (st.width + int(400 * st.scale), st.height + int(200 * st.scale)), Image.BILINEAR)
        return np.asarray(tex).astype(np.float32)
    if st.background == "cuts":
        # Bright scenes (sky, snow, sea) that cut from one to the next every few seconds.
        scenes = []
        for _ in range(5):
            small = 0.55 + 0.45 * rng.random((9, 16, 3))
            small[rng.random((9, 16)) < 0.25] = [0.97, 0.97, 0.98]
            small[rng.random((9, 16)) < 0.2] = np.array(st.sung) / 255
            small[rng.random((9, 16)) < 0.1] = [0.05, 0.05, 0.1]
            scenes.append(np.asarray(Image.fromarray((small * 255).astype(np.uint8)).resize(
                (st.width + int(400 * st.scale), st.height + int(200 * st.scale)), Image.BICUBIC)).astype(np.float32))
        return scenes
    small = rng.random((12, 20, 3))
    small[..., 2] = np.maximum(small[..., 2], 0.3)
    small[2:4, 5:8] = [0.95, 0.95, 0.97]
    small[7:9, 12:15] = [0.2, 0.45, 1.0]
    tex = Image.fromarray((small * 255).astype(np.uint8)).resize(
        (st.width + int(400 * st.scale), st.height + int(200 * st.scale)), Image.BICUBIC)
    return np.asarray(tex).astype(np.float32) * 0.75


def _card(lines_xy: list[tuple[str, float, float]], font_path: str | None, size: int, st: Style,
          fill=(255, 255, 255)) -> np.ndarray:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGBA", (st.width, st.height), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    font = ImageFont.truetype(font_path, size) if font_path else None
    stroke = max(2, int(round(2 * st.scale)))
    for text, x, y in lines_xy:
        if font is not None:
            d.text((x, y), text, font=font, fill=fill + (255,), stroke_width=stroke, stroke_fill=OUTLINE + (255,))
        else:
            d.rectangle([x, y, x + size * len(text) * 0.8, y + size], fill=fill + (255,), outline=OUTLINE + (255,),
                        width=stroke)
    return np.asarray(img)


def _paste(frame: np.ndarray, layer: np.ndarray, y0: int = 0) -> None:
    a = layer[..., 3:4].astype(np.float32) / 255
    region = frame[y0:y0 + layer.shape[0]]
    frame[y0:y0 + layer.shape[0]] = region * (1 - a) + layer[..., :3] * a


def render_video(score: Score, path: str, audio: np.ndarray, font_path: str | None = None,
                 crf: int | None = None, seed: int = 3, style: Style | None = None) -> list[LineLayout]:
    """Write the karaoke video (with ``audio`` as its soundtrack) to ``path``."""
    from PIL import Image, ImageDraw, ImageFont

    st = style or Style()
    if crf is not None:
        st = Style(**{**st.__dict__, "crf": crf})
    sc = st.scale
    Wd, Hd, fps = st.width, st.height, st.fps
    rng = np.random.default_rng(seed)
    layouts = layout_lines(score, font_path, st)
    tex = _background(rng, 0, st)
    duration = len(audio) / SR
    nframes = int(duration * fps)
    wav = path + ".wav"
    write_wav(wav, audio)
    title_items = [("작은 노래 - 시험 가수", 150 * Wd / W, 140 * sc)]
    if st.title_in_rows:
        title_items += [("작사 김작사  작곡 이작곡", 60 * Wd / W, (ROW_TOP[0] - 4) * sc),
                        ("편곡 박편곡  노래 시험 가수", 200 * Wd / W, (ROW_TOP[1] - 4) * sc)]
    title = _card(title_items, font_path, int(round(36 * sc)), st) if (font_path or st.title_in_rows) else None
    if title is not None and st.title_in_rows:
        # The smaller credit lines sit in the lyric rows, in the font size of the lyrics.
        title = np.maximum(title, _card(title_items[1:], font_path, int(round(FONT_SIZE * sc)), st))
    last_end = max(ln.syl[-1][1] for ln in layouts)
    ending = None
    if st.ending_card:
        ending = _card([("반주 끝  감사합니다", 120 * Wd / W, (ROW_TOP[0] - 4) * sc),
                        ("TJ 노래방 시험 영상", 220 * Wd / W, (ROW_TOP[1] - 4) * sc)],
                       font_path, int(round(FONT_SIZE * sc)), st)
    # Countdown dots before the first line and each line after a break.
    counts = []
    if st.countdown or st.countdown_inline:
        for li, ln in enumerate(layouts):
            if li == 0 or (li % 8 == 0):
                counts.append((ln, ln.syl[0][0], st.line_colour(li)))
    dot_r = 6 * sc
    soft = st.soft_edge * sc
    interlude, breaks = None, []
    if st.interlude:
        interlude = _card([("간주중", (W / 2 - 45) * Wd / W, (ROW_TOP[0] - 4) * sc)], font_path,
                          int(round(FONT_SIZE * sc)), st)
        # Wherever no lyric line is on screen for a while between two lines.
        spans = sorted((ln.appear, ln.vanish) for ln in layouts)
        reach = spans[0][1]
        for a, b in spans[1:]:
            if a - reach > 2.0:
                breaks.append((reach + 0.3, a - 0.3))
            reach = max(reach, b)
    markers = None
    if st.marker:
        markers = []
        mfont = ImageFont.truetype(font_path, int(round(16 * sc))) if font_path else None
        for li, ln in enumerate(layouts):
            img = Image.new("RGBA", (Wd, ln.sung.shape[0]), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            cx, cy, r = ln.x0 - 30 * sc, 20 * sc, 13 * sc
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=st.line_colour(li) + (255,), outline=OUTLINE + (255,),
                      width=max(2, int(2 * sc)))
            d.rectangle([cx + r - 3 * sc, cy - 2.4 * r, cx + r, cy], fill=OUTLINE + (255,))  # the note's stem
            label = "여" if st.line_colour(li) != st.sung else "남"
            if mfont is not None:
                d.text((cx - 8 * sc, cy - 10 * sc), label, font=mfont, fill=UNSUNG + (255,),
                       stroke_width=max(1, int(sc)), stroke_fill=OUTLINE + (255,))
            markers.append(np.asarray(img))
    logo = None
    if st.logo:
        variants = []
        for col in ((235, 30, 50), UNSUNG):
            img = Image.new("RGBA", (Wd, Hd), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            x0, y0 = Wd - 78 * sc, Hd - 30 * sc
            d.rounded_rectangle([x0, y0, x0 + 64 * sc, y0 + 24 * sc], radius=int(5 * sc), fill=col + (255,),
                                outline=OUTLINE + (255,), width=max(2, int(2 * sc)))
            lf = ImageFont.truetype(font_path, int(round(18 * sc))) if font_path else None
            if lf is not None:
                d.text((x0 + 8 * sc, y0 + 2 * sc), "TJ", font=lf, fill=(UNSUNG if col != UNSUNG else (235, 30, 50)) + (255,),
                       stroke_width=1, stroke_fill=OUTLINE + (255,))
            variants.append(np.asarray(img))
        logo = variants
    box = None
    if st.lyric_box is not None:
        # Both rows and a margin round them, steady on screen the whole song.
        b0, b1 = int((ROW_TOP[0] - 14) * sc), int((ROW_TOP[1] + FONT_SIZE + 16) * sc)
        c0 = np.array(st.lyric_box, dtype=np.float32)
        c1 = np.array(st.lyric_box_to or st.lyric_box, dtype=np.float32)
        if st.lyric_box_cut > 0:
            box = (b0, [np.broadcast_to(c, (b1 - b0, Wd, 3)).astype(np.float32) for c in (c0, c1)])
        else:
            ramp = np.linspace(0.0, 1.0, Wd, dtype=np.float32)[None, :, None]
            box = (b0, [np.broadcast_to(c0 + (c1 - c0) * ramp, (b1 - b0, Wd, 3)).astype(np.float32)])
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{Wd}x{Hd}", "-r", str(fps),
           "-i", "-", "-i", wav, "-c:v", "libx264", "-preset", "veryfast", "-crf", str(st.crf), "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "96k", "-shortest", path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    busy = st.background == "busy"
    pad_x, pad_y = int(400 * sc), int(200 * sc)
    try:
        for fi in range(nframes):
            t = fi / fps
            if busy:
                ox = int(pad_x / 2 + (pad_x / 2 - 1) * math.sin(t * 1.3))
                oy = int(pad_y / 2 + (pad_y / 2 - 1) * math.sin(t * 0.9))
            else:
                ox = int(pad_x / 2 + 180 * sc * math.sin(t / 7.0))
                oy = int(pad_y / 2 + 90 * sc * math.sin(t / 5.0))
            if isinstance(tex, list):
                frame = tex[int(t / 2.7) % len(tex)][oy:oy + Hd, ox:ox + Wd].copy()
            else:
                frame = tex[oy:oy + Hd, ox:ox + Wd].copy()
            if box is not None:
                fill = box[1][int(t / st.lyric_box_cut) % 2] if st.lyric_box_cut > 0 else box[1][0]
                frame[box[0]:box[0] + fill.shape[0]] = 0.1 * frame[box[0]:box[0] + fill.shape[0]] + 0.9 * fill
            if t < TJ_OFFSET and title is not None:
                _paste(frame, title)
            if ending is not None and t > last_end + 1.0:
                _paste(frame, ending)
            for ln, start, colour in counts:
                if start - 4.5 * BEAT * TJ_RATE <= t < start:
                    left = int((start - t) / (BEAT * TJ_RATE)) + 1  # dots still to go
                    y = ln.top - 8 * sc
                    x_dots = ln.x0
                    if st.countdown_inline:
                        y = ln.top + 30 * sc  # in the row, beside the text
                        x_dots = ln.x0 - 15 * dot_r
                    img = Image.new("RGBA", (Wd, int(20 * sc)), (0, 0, 0, 0))
                    d = ImageDraw.Draw(img)
                    for k in range(4):
                        cx = x_dots + dot_r + k * 3 * dot_r
                        if st.countdown_inline:
                            fill = colour if k < 4 - left + 1 else UNSUNG  # fills left to right, like a wipe
                        else:
                            fill = colour if k >= left else UNSUNG
                        d.ellipse([cx - dot_r, 2 * sc, cx + dot_r, 2 * sc + 2 * dot_r], fill=fill + (255,),
                                  outline=OUTLINE + (255,), width=max(2, int(2 * sc)))
                    _paste(frame, np.asarray(img), max(0, int(y - 20 * sc)))
            if interlude is not None and any(a <= t < b for a, b in breaks):
                _paste(frame, interlude)
            for li, ln in enumerate(layouts):
                if not (ln.appear <= t < ln.vanish):
                    continue
                front = ln.front(t)
                if st.flash_back and t > ln.syl[-1][1] + 0.15:
                    front = -1.0  # shown white again before it goes
                if soft > 0:
                    mix = np.clip((front - np.arange(Wd)) / soft + 0.5, 0, 1).astype(np.float32)[None, :, None]
                    strip = (ln.sung * mix + ln.unsung * (1 - mix)).astype(np.uint8)
                else:
                    strip = np.where((np.arange(Wd) < front)[None, :, None], ln.sung, ln.unsung)
                _paste(frame, strip, ln.top)
                if markers is not None:
                    _paste(frame, markers[li], ln.top)
            if logo is not None:
                lg = logo[1] if (st.logo == "pulse" and int(t * 2) % 2) else logo[0]
                _paste(frame, lg)
            proc.stdin.write(np.clip(frame, 0, 255).astype(np.uint8).tobytes())
    finally:
        proc.stdin.close()
        proc.wait()
        os.remove(wav)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg failed to write the test video")
    return layouts


def youtube_like(src: str, dst: str, height: int = 360, kbps: int = 250) -> None:
    """Re-encode ``src`` the way a YouTube 360p stream looks: scaled down,
    4:2:0 chroma (half the already-small picture) and a low H.264 bitrate."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-vf", f"scale=-2:{height}:flags=bilinear",
                    "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{kbps}k", "-maxrate", f"{kbps}k",
                    "-bufsize", f"{2 * kbps}k", "-pix_fmt", "yuv420p", "-c:a", "copy", dst], check=True)


def truth_words(score: Score, layouts: list[LineLayout]):
    """Ground truth per screen word: (text, start, end, x0, x1, line) in original seconds."""
    out = []
    for li, line in enumerate(score.lines):
        sy = {ci: s for s, ci in zip(score.syllables[li], score.char_index[li])}
        ci = 0
        for word in line.split(" "):
            idx = [ci + k for k in range(len(word))]
            ss = [sy[i] for i in idx if i in sy]
            ln = layouts[li]
            out.append((word, ss[0].start, ss[-1].end, ln.char_x[idx[0]][0], ln.char_x[idx[-1]][1], li))
            ci += len(word) + 1
    return out
