# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "yt-dlp[default]",
#   "deno",
#   "mutagen",
#   "SpeechRecognition",
# ]
# ///
"""노래 찾기 (Nightingale 안에서 실행되는 유튜브 검색·받기·음성 인식 명령)

Nightingale이 노래 찾기 전용 venv의 Python으로 하위 명령을 실행하고,
결과는 stdout에 한 줄에 JSON 하나(UTF-8)로 받습니다.

  song_finder.py search --query Q --mode audio|video|karaoke
  song_finder.py download --url U --mode audio|video|karaoke --folder F --ffmpeg PATH

karaoke는 TJ노래방 채널의 노래방 영상(반주 + 화면 가사)입니다.
  song_finder.py recognize --pcm FILE   (16kHz mono s16le)

실패하면 {"event":"error","code":...,"message":...}를 쓰고 종료 코드 1로 끝납니다.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TextIO

SEARCH_COUNT = 12


def find_deno() -> str | None:
    """유튜브 접속에 필요한 자바스크립트 실행기(deno) 위치."""
    try:
        from deno import find_deno_bin

        return find_deno_bin()
    except Exception:
        return shutil.which("deno")


# ---------------------------------------------------------------------------
# 글자 다듬기
# ---------------------------------------------------------------------------


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[\W_]+", "", text)


def _has_word(haystack: str, word: str) -> bool:
    """영문 짧은 단어는 단어 경계로, 한글은 포함 여부로 판단."""
    if word == "mr":  # 'Mr. Chu' 같은 제목의 Mr.는 MR(반주)이 아님
        return re.search(r"(?<![a-z0-9])mr(?![a-z0-9.])", haystack) is not None
    if re.fullmatch(r"[a-z0-9/ .'!]+", word):
        return re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", haystack) is not None
    return word in haystack


VOICE_SUFFIX_RE = re.compile(
    r"\s*(?:좀\s*)?(?:틀어|찾아|검색해|받아|불러|들려|재생해|다운받아|다운로드해)\s*(?:줘|주세요|줄래|줘요|봐)?\s*[.!?]*\s*$"
)


def clean_voice_text(text: str) -> str:
    """'아이유 좋은 날 틀어줘' → '아이유 좋은 날'"""
    cleaned = VOICE_SUFFIX_RE.sub("", text.strip())
    return cleaned.strip() or text.strip()


TAG_WORDS = [
    "mv", "m/v", "official", "audio", "video", "lyric", "lyrics", "가사", "4k", "hd", "hq",
    "color coded", "eng", "sub", "subs", "자막", "뮤직비디오", "teaser", "티저", "visualizer",
    "performance", "clip", "음원", "공식",
]
_BRACKETS = r"\[\(【「『<〈《"
_CLOSERS = r"\]\)】」』>〉》"
BRACKET_RE = re.compile(rf"[{_BRACKETS}]([^{_BRACKETS}{_CLOSERS}]*)[{_CLOSERS}]")


def strip_tags(title: str) -> str:
    """'[MV] IU(아이유) _ Good Day(좋은 날) (Official Video)' → 'IU(아이유) _ Good Day(좋은 날)'"""

    def repl(m: re.Match[str]) -> str:
        inner = m.group(1).lower()
        return " " if any(_has_word(inner, w) for w in TAG_WORDS) else m.group(0)

    t = BRACKET_RE.sub(repl, title or "")
    t = re.sub(r"^\s*(?:m/?v|mv)\s*[:\-_|]?\s+", "", t, flags=re.I)
    t = re.sub(
        r"[\s\-_|/]*(?<![a-z0-9])(?:(?:official\s+)?(?:music\s+)?(?:m/?v|뮤직비디오)"
        r"|official\s+(?:music\s+)?(?:video|audio)|music\s+video|lyric\s+video|lyrics?)\s*$",
        "",
        t,
        flags=re.I,
    )
    t = re.sub(r"\s{2,}", " ", t).strip(" -_|·/")
    return t or (title or "").strip()


QUOTED_TITLE_RE = re.compile(
    r"^(.+?)(?:\s+(?:'(.+)'|\"(.+)\"|‘(.+)’|“(.+)”)|\s*(?:「(.+)」|『(.+)』))\s*$"
)


def split_artist_title(clean: str) -> tuple[str, str] | None:
    quoted = QUOTED_TITLE_RE.match(clean)
    if quoted:
        title = next(g for g in quoted.groups()[1:] if g is not None)
        return quoted.group(1).strip(" -_|"), title.strip()
    for sep in (" - ", " – ", " — ", " _ ", " | "):
        if sep in clean:
            artist, title = clean.split(sep, 1)
            if artist.strip() and title.strip():
                return artist.strip(), strip_tags(title).strip()
    return None


def derive_meta(info: dict) -> tuple[str, str, str]:
    """유튜브 정보에서 (가수, 제목, 앨범) 뽑기. Nightingale이 이 태그로 가사(LRCLIB)를 찾습니다."""
    title = info.get("title") or ""
    album = info.get("album") or ""
    channel = info.get("channel") or info.get("uploader") or ""
    track = info.get("track")
    artists = info.get("artists") or ([info["artist"]] if info.get("artist") else [])
    if track and artists:
        return ", ".join(artists), track, album

    topic = re.match(r"^(.+?)\s*-\s*(?:topic|주제)\s*$", channel, flags=re.I)
    if topic:
        return topic.group(1).strip(), strip_tags(title), album

    clean = strip_tags(title)
    split = split_artist_title(clean)
    if split:
        return split[0], split[1], album

    artist = re.sub(r"\s*(?:official|vevo|공식|채널|channel)\s*$", "", channel, flags=re.I).strip()
    return artist, clean, album


def safe_filename(name: str, limit: int = 120) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
    name = re.sub(r"\s{2,}", " ", name).strip().rstrip(". ")
    name = name[:limit].rstrip(". ") or "노래"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name):
        name = f"_{name}"
    return name


def unique_path(folder: Path, stem: str, ext: str) -> Path:
    candidate = folder / f"{stem}.{ext}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{stem} ({n}).{ext}"
        n += 1
    return candidate


def fmt_duration(sec: float | None) -> str:
    if not sec:
        return "-"
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


# ---------------------------------------------------------------------------
# 검색 결과 고르기 (원곡 음원을 앞으로, 커버·라이브·MR은 뒤로)
# ---------------------------------------------------------------------------

PENALTIES: list[tuple[str, int, list[str]]] = [
    ("cover", 45, ["cover", "커버", "불러봄", "불러보았", "covered by", "부르기"]),
    ("live", 30, ["live", "라이브", "직캠", "fancam", "콘서트", "concert", "무대", "stage",
                    "음악중심", "인기가요", "뮤직뱅크", "엠카운트다운", "m countdown", "busking", "버스킹",
                    "music bank", "inkigayo", "show champion", "music core", "the show", "더쇼",
                    "불후의 명곡", "복면가왕", "열린음악회", "유희열의 스케치북", "kbs kpop"]),
    ("karaoke", 50, ["karaoke", "노래방", "mr", "inst", "instrumental", "반주", "tj", "금영", "ky",
                       "off vocal", "backing track"]),
    ("edited", 45, ["remix", "sped up", "speed up", "slowed", "nightcore", "8d", "reverb", "1시간",
                    "1 hour", "loop", "반복", "playlist", "플레이리스트", "모음", "연속 듣기", "연속듣기",
                    "full album", "medley", "메들리", "mashup"]),
    ("other_video", 40, ["reaction", "리액션", "teaser", "티저", "dance practice", "안무", "behind",
                       "비하인드", "piano", "피아노", "guitar", "기타 커버", "drum", "드럼", "tutorial",
                       "강좌", "레슨", "해석", "shorts", "#shorts", "making film", "메이킹"]),
]

SAME_MEANING = [
    {"live", "라이브", "concert", "콘서트", "stage", "무대"}, {"cover", "커버"}, {"karaoke", "노래방"},
    {"mr", "inst", "instrumental", "반주"}, {"remix", "리믹스"}, {"piano", "피아노"}, {"drum", "드럼"},
    {"teaser", "티저"}, {"reaction", "리액션"}, {"medley", "메들리"},
]


def _asked_for(query: str, word: str) -> bool:
    """검색어에 그 단어(또는 같은 뜻의 한/영 단어)가 있으면 감점하지 않음."""
    group = next((g for g in SAME_MEANING if word in g), {word})
    return any(_has_word(query, w) for w in group)


AUDIO_WORDS = ["official audio", "audio", "공식 음원", "음원"]
MV_WORDS = ["official mv", "official m/v", "mv", "m/v", "music video", "뮤직비디오", "official video"]
LABEL_HINTS = ["official", "vevo", "1thek", "stone music", "genie", "kakao", "smtown", "jyp",
               "hybe", "big hit", "ygentertainment", "starship", "loen", "mnet", "wakeone"]


@dataclass
class Candidate:
    id: str
    url: str
    title: str
    channel: str
    duration: float | None
    views: int | None
    score: float = 0.0
    notes: list[str] = field(default_factory=list)
    artist: str = ""
    song_title: str = ""


def entry_url(entry: dict) -> str:
    vid = entry.get("id") or ""
    url = entry.get("url") or entry.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}"
    if url and not url.startswith("http"):
        url = f"https://www.youtube.com/watch?v={vid}"
    return url


def query_match(query: str, title: str, channel: str) -> float:
    """검색어 낱말이 제목·채널에 들어 있는 비율 (0~1)."""
    tokens = [normalize(tok) for tok in query.split() if normalize(tok)]
    if not tokens:
        return 0.0
    hay = normalize(title + " " + channel)
    return sum(1 for tok in tokens if tok in hay) / len(tokens)


def score_candidate(entry: dict, query: str, video_mode: bool, rank: int) -> Candidate:
    title = entry.get("title") or ""
    channel = entry.get("channel") or entry.get("uploader") or ""
    duration = entry.get("duration")
    views = entry.get("view_count")
    vid = entry.get("id") or ""
    url = entry_url(entry)

    t = unicodedata.normalize("NFKC", title).lower()
    ch = unicodedata.normalize("NFKC", channel).lower()
    q = unicodedata.normalize("NFKC", query).lower()
    score = max(0, 12 - 2 * rank)
    notes: list[str] = []

    is_topic = re.search(r"-\s*(?:topic|주제)\s*$", ch) is not None
    if is_topic:
        score += -10 if video_mode else 45
        notes.append("official_audio")
    if any(_has_word(t, w) for w in AUDIO_WORDS):
        score += 5 if video_mode else 25
        if "official_audio" not in notes:
            notes.append("audio")
    if any(_has_word(t, w) for w in MV_WORDS):
        score += 30 if video_mode else 8
        notes.append("music_video")
    if _has_word(t, "lyrics") or _has_word(t, "lyric") or "가사" in t:
        score += -5 if video_mode else 4
        notes.append("lyric_video")
    if entry.get("channel_is_verified"):
        score += 8
    if any(h in ch for h in LABEL_HINTS):
        score += 5

    for label, penalty, words in PENALTIES:
        if any(_has_word(t, w) and not _asked_for(q, w) for w in words):
            score -= penalty
            notes.append(label)

    if duration:
        if duration < 75:
            score -= 40
            notes.append("too_short")
        elif duration > 600:
            score -= 30
            notes.append("too_long")
        elif 100 <= duration <= 420:
            score += 5
    if views:
        score += min(18.0, 2 * math.log10(max(1, views)))

    score += 15 * query_match(query, title, channel)

    if entry.get("live_status") in ("is_live", "is_upcoming"):
        score -= 100
        notes.append("live_stream")

    artist, song_title, _album = derive_meta(entry)
    return Candidate(vid, url, title, channel, duration, views, round(score, 1), notes, artist, song_title)


def rank_candidates(entries: list[dict], query: str, video_mode: bool) -> list[Candidate]:
    seen: set[str] = set()
    cands: list[Candidate] = []
    for rank, entry in enumerate(entries):
        if not isinstance(entry, dict) or not entry.get("id") or entry["id"] in seen:
            continue
        seen.add(entry["id"])
        cands.append(score_candidate(entry, query, video_mode, rank))
    cands.sort(key=lambda c: c.score, reverse=True)
    return cands


# ---------------------------------------------------------------------------
# TJ노래방 (노래방 영상: 반주 + 화면에 그려진 가사)
# ---------------------------------------------------------------------------

TJ_CHANNEL_SEARCH = "https://www.youtube.com/@TJ%EB%85%B8%EB%9E%98%EB%B0%A9TJKaraoke/search?query="
TJ_NAME = "TJ노래방"
TJ_SUFFIX_RE = re.compile(r"[\s/|·\-]*tj\s*karaoke\s*$", re.I)


def karaoke_meta(title: str) -> tuple[str, str]:
    """'[TJ노래방] 좋은날 - 아이유 / TJ Karaoke' → ('아이유', '좋은날'). TJ 제목은 '곡명 - 가수' 순서입니다."""

    def repl(m: re.Match[str]) -> str:
        inner = unicodedata.normalize("NFKC", m.group(1)).lower()
        return " " if "tj" in inner or "노래방" in inner else m.group(0)

    t = BRACKET_RE.sub(repl, title or "")
    t = TJ_SUFFIX_RE.sub("", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -_|·/")
    if " - " in t:
        song, artist = t.split(" - ", 1)
        if song.strip() and artist.strip():
            return artist.strip(), song.strip()
    return "", t or (title or "").strip()


def is_tj_upload(entry: dict) -> bool:
    title = normalize(entry.get("title") or "")
    channel = unicodedata.normalize("NFKC", entry.get("channel") or entry.get("uploader") or "").lower()
    return "tj노래방" in title or ("tj" in channel and ("노래방" in channel or "karaoke" in channel))


def score_karaoke(entry: dict, query: str, rank: int) -> Candidate:
    title = entry.get("title") or ""
    channel = entry.get("channel") or entry.get("uploader") or TJ_NAME
    duration = entry.get("duration")
    score = max(0, 12 - 2 * rank) + 15 * query_match(query, title, "")
    notes: list[str] = []
    if duration and duration < 60:
        score -= 40
        notes.append("too_short")
    if entry.get("live_status") in ("is_live", "is_upcoming"):
        score -= 100
        notes.append("live_stream")
    artist, song_title = karaoke_meta(title)
    return Candidate(entry.get("id") or "", entry_url(entry), title, channel, duration,
                     entry.get("view_count"), round(score, 1), notes, artist, song_title)


VIDEO_ID_RE = re.compile(r"[\w-]{11}")


def is_video_entry(entry: dict) -> bool:
    """채널 검색 결과에 섞인 재생목록·채널을 빼고 영상만 남깁니다."""
    return entry.get("ie_key") in (None, "Youtube") and bool(VIDEO_ID_RE.fullmatch(entry.get("id") or ""))


def rank_karaoke(entries: list[dict], query: str) -> list[Candidate]:
    seen: set[str] = set()
    cands: list[Candidate] = []
    for rank, entry in enumerate(entries):
        if not isinstance(entry, dict) or not is_video_entry(entry) or entry["id"] in seen:
            continue
        seen.add(entry["id"])
        cands.append(score_karaoke(entry, query, rank))
    cands.sort(key=lambda c: c.score, reverse=True)
    return cands


# ---------------------------------------------------------------------------
# yt-dlp
# ---------------------------------------------------------------------------


class _YtLogger:
    def __init__(self, log: Callable[[str], None]):
        self.log = log

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        # 경고는 화면을 어지럽히지 않게 콘솔에만 남깁니다.
        print(f"[yt-dlp 경고] {msg}", file=sys.stderr)

    def error(self, msg: str) -> None:
        self.log(f"오류: {msg}")


@dataclass
class Tools:
    ffmpeg: str | None
    deno: str | None


def ydl_base_opts(tools: Tools, log: Callable[[str], None]) -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "logger": _YtLogger(log),
        "noplaylist": True,
        "remote_components": {"ejs:github"},
    }
    if tools.deno:
        opts["js_runtimes"] = {"deno": {"path": tools.deno}}
    if tools.ffmpeg:
        opts["ffmpeg_location"] = tools.ffmpeg
    return opts


def search_youtube(query: str, video_mode: bool, tools: Tools, log: Callable[[str], None]) -> list[Candidate]:
    from yt_dlp import YoutubeDL

    opts = ydl_base_opts(tools, log) | {"skip_download": True, "extract_flat": "in_playlist"}
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{SEARCH_COUNT}:{query}", download=False)
    entries = list((info or {}).get("entries") or [])
    return rank_candidates(entries, query, video_mode)


def search_karaoke(query: str, tools: Tools, log: Callable[[str], None]) -> list[Candidate]:
    """TJ노래방 채널 안에서 찾고, 안 되면 유튜브 전체에서 TJ노래방 영상만 골라 찾습니다."""
    from urllib.parse import quote

    from yt_dlp import YoutubeDL

    opts = ydl_base_opts(tools, log) | {"skip_download": True, "extract_flat": "in_playlist"}
    entries: list = []
    try:
        with YoutubeDL(opts | {"playlistend": SEARCH_COUNT}) as ydl:
            info = ydl.extract_info(TJ_CHANNEL_SEARCH + quote(query), download=False)
        entries = list((info or {}).get("entries") or [])
    except Exception as exc:
        print(f"[song_finder] TJ channel search failed: {exc}", file=sys.stderr)
    if not entries:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{SEARCH_COUNT}:{TJ_NAME} {query}", download=False)
        entries = [e for e in (info or {}).get("entries") or [] if isinstance(e, dict) and is_tj_upload(e)]
    return rank_karaoke(entries, query)


def download_formats(mode: str) -> dict:
    if mode == "karaoke":
        # 화면 가사만 읽히면 되니 720p로 받아 용량과 메모리를 아낍니다.
        return {
            "format": "bv*[height<=720]+ba/b[height<=720]/b",
            "format_sort": ["vcodec:h264", "res:720", "acodec:aac"],
            "merge_output_format": "mp4",
        }
    if mode == "video":
        return {
            "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
            "format_sort": ["vcodec:h264", "res:1080", "acodec:aac"],
            "merge_output_format": "mp4",
        }
    return {
        "format": "bestaudio[ext=m4a]/bestaudio/best",
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}],
    }


def tag_mp4(path: Path, artist: str, title: str, album: str, source_url: str, cover: bytes | None) -> None:
    from mutagen.mp4 import MP4, MP4Cover

    f = MP4(str(path))
    if f.tags is None:
        f.add_tags()
    f.tags["\xa9nam"] = [title]
    if artist:
        f.tags["\xa9ART"] = [artist]
    if album:
        f.tags["\xa9alb"] = [album]
    if source_url:
        f.tags["\xa9cmt"] = [source_url]
    if cover:
        fmt = MP4Cover.FORMAT_PNG if cover[:4] == b"\x89PNG" else MP4Cover.FORMAT_JPEG
        f.tags["covr"] = [MP4Cover(cover, imageformat=fmt)]
    f.save()


def part_share(info: dict, video_mode: bool) -> float:
    """영상과 소리를 따로 받을 때 이 부분이 전체 진행률에서 차지하는 몫."""
    if not video_mode:
        return 1.0
    if info.get("acodec") == "none":
        return 0.85
    if info.get("vcodec") == "none":
        return 0.15
    return 1.0


def song_meta(info: dict, mode: str) -> tuple[str, str, str]:
    """받은 영상의 (가수, 제목, 앨범)."""
    if mode == "karaoke":
        artist, title = karaoke_meta(info.get("title") or "")
        return artist, title, TJ_NAME
    return derive_meta(info)


FETCH_TEMP_PREFIX = "nightingale-fetch-"
STALE_FETCH_SECONDS = 3 * 3600
_TEMP_NAME_TAIL = re.compile(r"[a-z0-9_]{8}")


def sweep_stale_fetch_dirs(root: str | None = None, now: float | None = None) -> int:
    """취소(강제 종료)된 받기가 남긴 임시 폴더를 지웁니다.

    취소하면 프로세스가 바로 끝나 정리 코드가 돌지 않아, 받다 만 영상(수백 MB)이
    임시 폴더에 쌓였어요. 이름이 우리 TemporaryDirectory 형식이고 몇 시간 동안
    손대지 않은 폴더만 지웁니다 (동시에 받는 중인 폴더는 건드리지 않음).
    """
    root = root or tempfile.gettempdir()
    now = time.time() if now is None else now
    removed = 0
    try:
        entries = list(os.scandir(root))
    except OSError:
        return 0
    for entry in entries:
        name = entry.name
        if not name.startswith(FETCH_TEMP_PREFIX) or not _TEMP_NAME_TAIL.fullmatch(name[len(FETCH_TEMP_PREFIX):]):
            continue
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            if now - entry.stat(follow_symlinks=False).st_mtime < STALE_FETCH_SECONDS:
                continue
        except OSError:
            continue
        shutil.rmtree(entry.path, ignore_errors=True)
        if not os.path.exists(entry.path):
            removed += 1
    return removed


def download_song(
    url: str,
    mode: str,
    folder: Path,
    tools: Tools,
    log: Callable[[str], None],
    progress: Callable[[float | None, str], None],
    extra_opts: dict | None = None,
) -> tuple[Path, dict]:
    """곡을 받아 태그를 붙이고 folder 안에 '가수 - 제목.m4a(mp4)'로 저장한 뒤 (경로, 영상 정보)를 돌려줍니다."""
    from yt_dlp import YoutubeDL

    video_mode = mode != "audio"
    folder.mkdir(parents=True, exist_ok=True)

    finished_share = [0.0]

    def hook(d: dict) -> None:
        share = part_share(d.get("info_dict") or {}, video_mode)
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            if not total:
                progress(None, "받는 중")
                return
            fraction = finished_share[0] + share * min(1.0, done / total)
            progress(min(100.0, fraction * 100), "받는 중")
        elif d.get("status") == "finished":
            finished_share[0] += share
            if finished_share[0] >= 0.999:
                progress(100.0, "변환 중")
            else:
                progress(finished_share[0] * 100, "받는 중")

    try:
        if sweep_stale_fetch_dirs():
            log("(참고) 이전에 취소된 받기의 임시 파일을 지웠어요.")
    except Exception:
        pass
    # ignore_cleanup_errors: 윈도우에서는 백신 검사 등이 방금 만든 파일을 잠깐
    # 잡고 있어 임시 폴더 삭제가 실패할 수 있어요. 곡은 이미 옮겼으니 실패로 치지 않아요.
    with tempfile.TemporaryDirectory(prefix=FETCH_TEMP_PREFIX, ignore_cleanup_errors=True) as tmp:
        opts = ydl_base_opts(tools, log) | download_formats(mode) | {
            "outtmpl": {"default": str(Path(tmp) / "%(id)s.%(ext)s")},
            "progress_hooks": [hook],
            "overwrites": True,
        }
        if extra_opts:
            opts |= extra_opts
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info is None:
                raise RuntimeError("영상을 받지 못했어요.")
            downloads = info.get("requested_downloads") or []
            src = Path(downloads[0]["filepath"]) if downloads and downloads[0].get("filepath") else None
            if src is None or not src.exists():
                files = [p for p in Path(tmp).iterdir() if p.is_file()]
                if not files:
                    raise RuntimeError("받은 파일을 찾지 못했어요.")
                src = max(files, key=lambda p: p.stat().st_size)

            cover = None
            vid = info.get("id")
            if vid and info.get("extractor_key", "").lower().startswith("youtube"):
                try:
                    cover = ydl.urlopen(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg").read()
                except Exception:
                    cover = None

        artist, title, album = song_meta(info, mode)
        ext = src.suffix.lstrip(".").lower() or ("mp4" if video_mode else "m4a")
        if ext in ("m4a", "mp4"):
            try:
                tag_mp4(src, artist, title, album, info.get("webpage_url") or url, cover)
            except Exception as exc:  # 태그는 없어도 재생엔 지장 없음
                log(f"(참고) 태그를 쓰지 못했어요: {exc}")
        if video_mode:
            # Nightingale은 영상 파일의 곡 제목을 파일 이름에서 읽어요 (가수는 태그에서).
            stem = safe_filename(title or f"{artist} - {title}")
        else:
            stem = safe_filename(f"{artist} - {title}" if artist else title)
        dest = unique_path(folder, stem, ext)
        # 임시 폴더가 다른 드라이브일 수 있어요. 옮기다 끊겨도 반쪽 파일이 곡으로
        # 잡히지 않게, 같은 폴더에 .part로 먼저 옮긴 뒤 이름만 바꿔요.
        part = dest.with_name(dest.name + ".part")
        try:
            shutil.move(str(src), str(part))
            os.replace(part, dest)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
    return dest, info


# ---------------------------------------------------------------------------
# Nightingale과 주고받기 (JSON 줄)
# ---------------------------------------------------------------------------


def emit(obj: dict, stream: TextIO | None = None) -> None:
    """JSON 한 줄을 UTF-8로 씁니다. 콘솔 인코딩(cp949 등)과 상관없이 항상 UTF-8입니다."""
    target = stream if stream is not None else sys.stdout
    target.flush()
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n"
    target.buffer.write(data)
    target.buffer.flush()


_ERROR_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("rate_limited", ("try again later", "too many requests", "http error 429", "not a bot")),
    ("age_restricted", ("confirm your age", "age-restricted", "age restricted", "inappropriate for some users")),
    ("geo_blocked", ("in your country", "geo restriction", "geo-restricted", "geoblocked")),
    ("unavailable", ("unavailable", "removed", "private video", "terminated", "does not exist")),
    ("network", ("getaddrinfo", "timed out", "connection", "network is unreachable", "name resolution",
                 "temporary failure")),
]


def classify_error(message: str, fallback: str = "download_failed") -> str:
    """yt-dlp 오류 문장을 Nightingale이 번역해 보여 줄 코드로 바꿉니다."""
    text = (message or "").lower()
    for code, needles in _ERROR_PATTERNS:
        if any(n in text for n in needles):
            return code
    return fallback


# ---------------------------------------------------------------------------
# 음성 인식 (녹음은 Nightingale 화면이 하고, 여기서는 글자로 바꾸기만)
# ---------------------------------------------------------------------------


def recognize_korean(pcm: bytes, rate: int = 16000) -> str:
    import speech_recognition as speech

    recognizer = speech.Recognizer()
    # 응답이 없을 때 화면이 계속 '듣는 중'에 머물지 않게 기다리는 시간을 정해 둬요.
    recognizer.operation_timeout = 20
    audio = speech.AudioData(pcm, rate, 2)
    return recognizer.recognize_google(
        audio, language="ko-KR", endpoint="https://www.google.com/speech-api/v2/recognize"
    )


# ---------------------------------------------------------------------------
# 명령줄
# ---------------------------------------------------------------------------


def _candidate_json(c: Candidate) -> dict:
    return {
        "id": c.id,
        "url": c.url,
        "title": c.title,
        "channel": c.channel,
        "duration": float(c.duration) if c.duration else None,
        "views": int(c.views) if c.views else None,
        "score": c.score,
        "notes": c.notes,
        "artist": c.artist,
        "songTitle": c.song_title,
    }


def _stderr_log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def cmd_search(args: argparse.Namespace) -> int:
    tools = Tools(None, find_deno())
    if args.mode == "karaoke":
        cands = search_karaoke(args.query, tools, _stderr_log)
    else:
        cands = search_youtube(args.query, args.mode == "video", tools, _stderr_log)
    if not cands:
        emit({"event": "error", "code": "no_results", "message": f"no results for {args.query!r}"})
        return 1
    emit({"event": "result", "candidates": [_candidate_json(c) for c in cands]})
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    tools = Tools(args.ffmpeg or None, find_deno())
    last: list[float] = [-10.0]

    def on_progress(pct: float | None, label: str) -> None:
        stage = "converting" if label == "변환 중" else "downloading"
        # 1% 단위로만 알려서 줄 수를 줄입니다.
        if pct is not None and stage == "downloading" and abs(pct - last[0]) < 1.0 and pct < 100.0:
            return
        if pct is not None:
            last[0] = pct
        emit({"event": "progress", "stage": stage, "percent": pct})

    dest, info = download_song(args.url, args.mode, Path(args.folder), tools, _stderr_log, on_progress)
    artist, title, _album = song_meta(info, args.mode)
    emit({"event": "done", "path": str(dest), "artist": artist, "title": title, "videoId": info.get("id") or ""})
    return 0


def cmd_recognize(args: argparse.Namespace) -> int:
    import speech_recognition as speech

    pcm = Path(args.pcm).read_bytes()
    try:
        text = clean_voice_text(recognize_korean(pcm, args.rate))
    except speech.UnknownValueError:
        emit({"event": "error", "code": "not_understood", "message": "speech not understood"})
        return 1
    except speech.RequestError as exc:
        emit({"event": "error", "code": "network", "message": str(exc)})
        return 1
    if not text:
        emit({"event": "error", "code": "not_understood", "message": "empty transcript"})
        return 1
    emit({"event": "result", "text": text})
    return 0


MODES = ("audio", "video", "karaoke")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Nightingale song finder")
    sub = parser.add_subparsers(dest="command", required=True)
    search = sub.add_parser("search")
    search.add_argument("--query", required=True)
    search.add_argument("--mode", choices=MODES, default="audio")
    download = sub.add_parser("download")
    download.add_argument("--url", required=True)
    download.add_argument("--mode", choices=MODES, default="audio")
    download.add_argument("--folder", required=True)
    download.add_argument("--ffmpeg", default="")
    recognize = sub.add_parser("recognize")
    recognize.add_argument("--pcm", required=True)
    recognize.add_argument("--rate", type=int, default=16000)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handlers = {"search": cmd_search, "download": cmd_download, "recognize": cmd_recognize}
    try:
        return handlers[args.command](args)
    except Exception as exc:  # 어떤 실패든 Nightingale이 읽을 수 있는 한 줄로
        message = str(exc) or type(exc).__name__
        _stderr_log(f"[song_finder] {args.command} failed: {message}")
        fallback = {"search": "search_failed", "recognize": "voice_failed"}.get(args.command, "download_failed")
        emit({"event": "error", "code": classify_error(message, fallback), "message": message})
        return 1


if __name__ == "__main__":
    sys.exit(main())
