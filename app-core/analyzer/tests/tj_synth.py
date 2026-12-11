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


def make_score(seed: int = 1, lines: list[str] | None = None) -> Score:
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
        for ci, ch in enumerate(line):
            if ch == " ":
                continue
            beats = rng.choice([0.5, 0.5, 0.5, 1.0, 1.0, 1.5])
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


def render_audio(score: Score, karaoke: bool, seed: int = 2) -> np.ndarray:
    """The original mix, or (``karaoke``) TJ's backing track on TJ's timeline."""
    rng = np.random.default_rng(seed)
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
                _add(buf, warp(start), 0.10 * _tone(_midi(n + 12), bar, SR, organ))
            else:
                _add(buf, warp(start), 0.10 * _tone(_midi(n), bar, SR, saw))
        _add(buf, warp(start), 0.18 * _tone(_midi(root - 12), bar, SR, square if karaoke else [(1, 1.0), (2, 0.3)]))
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
            f = _midi(s.pitch + (12 if karaoke else 0))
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

W, H = 640, 360
FPS = 30
FONT_SIZE = 30
ROW_TOP = (232, 284)  # top of each lyric row
UNSUNG = (255, 255, 255)
SUNG = (40, 110, 255)
OUTLINE = (12, 18, 60)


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


def layout_lines(score: Score, font_path: str | None) -> list[LineLayout]:
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.truetype(font_path, FONT_SIZE) if font_path else None
    strip_h = FONT_SIZE + 16
    out: list[LineLayout] = []
    for li, line in enumerate(score.lines):
        row = li % 2
        if font is not None:
            widths = [font.getlength(line[:k]) for k in range(len(line) + 1)]
        else:
            widths, x = [0.0], 0.0
            for ch in line:
                x += 9.0 if ch == " " else 30.0
                widths.append(x)
        total = widths[-1]
        x0 = 40.0 if row == 0 else W - 40.0 - total
        char_x = [(x0 + widths[k], x0 + widths[k + 1]) for k in range(len(line))]
        layers = []
        for fill in (SUNG, UNSUNG):
            img = Image.new("RGBA", (W, strip_h), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            if font is not None:
                d.text((x0, 4), line, font=font, fill=fill + (255,), stroke_width=2, stroke_fill=OUTLINE + (255,))
            else:
                for (a, b), ch in zip(char_x, line):
                    if ch != " ":
                        d.rectangle([a + 3, 8, b - 3, 8 + FONT_SIZE - 6], fill=fill + (255,), outline=OUTLINE + (255,), width=2)
            layers.append(np.asarray(img).copy())
        syl = []
        for s, ci in zip(score.syllables[li], score.char_index[li]):
            a, b = char_x[ci]
            syl.append((tj_time(s.start), tj_time(s.end), a, b))
        out.append(LineLayout(row, x0, char_x, layers[0], layers[1], ROW_TOP[row] - 4, 0.0, 0.0, syl))
    for li, ln in enumerate(out):
        start = ln.syl[0][0]
        prev_same = out[li - 2].syl[-1][1] + 0.3 if li >= 2 else 0.0
        ln.appear = max(prev_same, start - 3.0, TJ_OFFSET + 0.5)
        ln.vanish = ln.syl[-1][1] + 0.4
        if li + 2 < len(out):
            ln.vanish = min(ln.vanish, out[li + 2].syl[0][0] - 0.2)
    return out


def _background(rng, frames_hint: int):
    """A colourful texture panned slowly, with white and blue patches in it."""
    small = rng.random((12, 20, 3))
    small[..., 2] = np.maximum(small[..., 2], 0.3)
    small[2:4, 5:8] = [0.95, 0.95, 0.97]
    small[7:9, 12:15] = [0.2, 0.45, 1.0]
    from PIL import Image

    tex = Image.fromarray((small * 255).astype(np.uint8)).resize((W + 400, H + 200), Image.BICUBIC)
    return np.asarray(tex).astype(np.float32) * 0.75


def render_video(score: Score, path: str, audio: np.ndarray, font_path: str | None = None,
                 crf: int = 30, seed: int = 3) -> list[LineLayout]:
    """Write the karaoke video (with ``audio`` as its soundtrack) to ``path``."""
    from PIL import Image, ImageDraw, ImageFont

    rng = np.random.default_rng(seed)
    layouts = layout_lines(score, font_path)
    tex = _background(rng, 0)
    duration = len(audio) / SR
    nframes = int(duration * FPS)
    wav = path + ".wav"
    write_wav(wav, audio)
    title = np.zeros((H, W, 4), dtype=np.uint8)
    if font_path:
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.text((150, 140), "작은 노래 - 시험 가수", font=ImageFont.truetype(font_path, 36), fill=(255, 255, 255, 255),
               stroke_width=2, stroke_fill=OUTLINE + (255,))
        title = np.asarray(img)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
           "-i", "-", "-i", wav, "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "96k", "-shortest", path]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None
    for fi in range(nframes):
        t = fi / FPS
        ox = int(200 + 180 * math.sin(t / 7.0))
        oy = int(100 + 90 * math.sin(t / 5.0))
        frame = tex[oy:oy + H, ox:ox + W].copy()
        if t < TJ_OFFSET:
            a = title[..., 3:4].astype(np.float32) / 255
            frame = frame * (1 - a) + title[..., :3] * a
        for ln in layouts:
            if not (ln.appear <= t < ln.vanish):
                continue
            front = ln.front(t)
            strip = np.where((np.arange(W) < front)[None, :, None], ln.sung, ln.unsung).astype(np.float32)
            a = strip[..., 3:4] / 255
            y0 = ln.top
            region = frame[y0:y0 + strip.shape[0]]
            frame[y0:y0 + strip.shape[0]] = region * (1 - a) + strip[..., :3] * a
        proc.stdin.write(np.clip(frame, 0, 255).astype(np.uint8).tobytes())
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
