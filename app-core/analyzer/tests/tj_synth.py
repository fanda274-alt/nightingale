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

    @property
    def scale(self) -> float:
        return self.height / H

    def line_colour(self, li: int) -> tuple[int, int, int]:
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


def _strip(text: str, x0: float, font, fill, char_x, width: int, strip_h: int, sc: float, stroke: int) -> np.ndarray:
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (width, strip_h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if font is not None:
        d.text((x0, int(4 * sc)), text, font=font, fill=fill + (255,), stroke_width=stroke, stroke_fill=OUTLINE + (255,))
    else:
        # No Korean font: every syllable is a made-up glyph of outlined strokes
        # (two uprights and two bars), shaped by the character so that lines
        # differ, much like real letters.
        sw = 3 * sc
        for (a, b), ch in zip(char_x, text):
            if ch == " ":
                continue
            top, bot = 8 * sc, (8 + FONT_SIZE - 6) * sc
            l, r = a + 3 * sc, b - 3 * sc
            k = ord(ch)
            xs = [l, l + (r - l) * (0.45 + 0.1 * (k % 3))]
            ys = [top + (bot - top) * (0.2 + 0.1 * (k % 2)), top + (bot - top) * 0.75]
            rects = [(x, top, x + sw, bot) for x in xs] + [(l, y, r, y + sw) for y in ys]
            for x0, y0, x1, y1 in rects:
                d.rectangle([x0 - stroke, y0 - stroke, x1 + stroke, y1 + stroke], fill=OUTLINE + (255,))
            for x0, y0, x1, y1 in rects:
                d.rectangle([x0, y0, x1, y1], fill=fill + (255,))
    return np.asarray(img).copy()


def layout_lines(score: Score, font_path: str | None, style: Style | None = None) -> list[LineLayout]:
    from PIL import ImageFont

    st = style or Style()
    sc = st.scale
    fs = int(round(FONT_SIZE * sc))
    font = ImageFont.truetype(font_path, fs) if font_path else None
    strip_h = int(round((FONT_SIZE + 16) * sc))
    stroke = max(2, int(round(2 * sc)))
    margin = 40.0 * st.width / W
    out: list[LineLayout] = []
    for li, line in enumerate(score.lines):
        row = li % 2
        if font is not None:
            widths = [font.getlength(line[:k]) for k in range(len(line) + 1)]
        else:
            widths, x = [0.0], 0.0
            for ch in line:
                x += (9.0 if ch == " " else 30.0) * sc
                widths.append(x)
        total = widths[-1]
        x0 = margin if row == 0 else st.width - margin - total
        char_x = [(x0 + widths[k], x0 + widths[k + 1]) for k in range(len(line))]
        layers = [_strip(line, x0, font, fill, char_x, st.width, strip_h, sc, stroke)
                  for fill in (st.line_colour(li), UNSUNG)]
        syl = []
        for s, ci in zip(score.syllables[li], score.char_index[li]):
            a, b = char_x[ci]
            syl.append((tj_time(s.start), tj_time(s.end), a, b))
        out.append(LineLayout(row, x0, char_x, layers[0], layers[1], int(round((ROW_TOP[row] - 4) * sc)),
                              0.0, 0.0, syl))
    for li, ln in enumerate(out):
        start = ln.syl[0][0]
        if st.instant_swap:
            # TJ style: a line is replaced the moment it has been sung.
            prev_same = out[li - 2].syl[-1][1] + 0.05 if li >= 2 else 0.0
        else:
            prev_same = out[li - 2].syl[-1][1] + 0.3 if li >= 2 else 0.0
        ln.appear = max(prev_same, start - 3.0, TJ_OFFSET + 0.5)
        ln.vanish = ln.syl[-1][1] + 0.4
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
    from PIL import Image, ImageDraw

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
    if st.countdown:
        for li, ln in enumerate(layouts):
            if li == 0 or (li % 8 == 0):
                counts.append((ln, ln.syl[0][0], st.line_colour(li)))
    dot_r = 6 * sc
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
            frame = tex[oy:oy + Hd, ox:ox + Wd].copy()
            if t < TJ_OFFSET and title is not None:
                _paste(frame, title)
            if ending is not None and t > last_end + 1.0:
                _paste(frame, ending)
            for ln, start, colour in counts:
                if start - 4.5 * BEAT * TJ_RATE <= t < start:
                    left = int((start - t) / (BEAT * TJ_RATE)) + 1  # dots still to go
                    y = ln.top - 8 * sc
                    img = Image.new("RGBA", (Wd, int(20 * sc)), (0, 0, 0, 0))
                    d = ImageDraw.Draw(img)
                    for k in range(4):
                        cx = ln.x0 + dot_r + k * 3 * dot_r
                        fill = colour if k >= left else UNSUNG
                        d.ellipse([cx - dot_r, 2 * sc, cx + dot_r, 2 * sc + 2 * dot_r], fill=fill + (255,),
                                  outline=OUTLINE + (255,), width=max(2, int(2 * sc)))
                    _paste(frame, np.asarray(img), max(0, int(y - 20 * sc)))
            for ln in layouts:
                if not (ln.appear <= t < ln.vanish):
                    continue
                front = ln.front(t)
                strip = np.where((np.arange(Wd) < front)[None, :, None], ln.sung, ln.unsung)
                _paste(frame, strip, ln.top)
            proc.stdin.write(np.clip(frame, 0, 255).astype(np.uint8).tobytes())
    finally:
        proc.stdin.close()
        proc.wait()
        os.remove(wav)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg failed to write the test video")
    return layouts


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
