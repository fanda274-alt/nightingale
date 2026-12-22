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

  song_finder.py search --query Q --mode audio|video|karaoke [--duration S]
  song_finder.py download --url U --mode audio|video|karaoke --folder F --ffmpeg PATH

karaoke는 TJ노래방 채널의 노래방 영상(반주 + 화면 가사)입니다.
  song_finder.py recognize --pcm FILE   (16kHz mono s16le)
  song_finder.py tj --title T --artist A [--duration S] --out PATH --ffmpeg PATH
    (가사 타이밍용 TJ 영상을 찾아 작게 받기; 못 찾으면 code "tj_not_found")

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


# 말로 찾을 때 끝에 붙는 부탁 ('틀어줘', '불러 주세요', '재생', '찾아봐')
_VOICE_ENDINGS = (r"(?:줘요|줘라|줘봐|줘|주세요|주실래요|주실래|주시겠어요|줄래요|줄래|주라|줄\s*수\s*있어요?"
                  r"|봐줘|봐요|봐|볼래)")
# 곡 제목 끝에 잘 오지 않는 말은 붙여 말해도('좋은날틀어줘') 떼고, 끝맺음 없이('좋은 날 틀어')도 떼요.
_VOICE_VERBS_GLUED = r"(?:틀어|재생해|검색해|다운받아|다운로드해|들려|플레이해)"
# 제목에도 흔한 말('날 찾아줘', '사랑해줘')은 띄어 말했고 끝맺음이 있을 때만 떼요.
_VOICE_VERBS_SPACED = r"(?:찾아|받아|불러|해|켜|보여|노래\s*해|재생\s*해|검색\s*해|틀어)"
VOICE_SUFFIX_RE = re.compile(
    rf"\s*(?:{_VOICE_VERBS_GLUED}\s*{_VOICE_ENDINGS}?|(?:^|(?<=\s))(?P<spaced>{_VOICE_VERBS_SPACED})\s*{_VOICE_ENDINGS}"
    rf"|(?:^|(?<=\s))(?:재생|플레이|검색))\s*[.!?~]*\s*$"
)
# 부탁처럼 들려도 바로 앞이 목적어('나를', '이름을')면 제목의 일부예요: '나를 찾아줘', '내 이름을 불러줘'.
# '노래를 찾아줘'·'곡을 틀어줘'처럼 노래를 가리키는 말은 부탁이에요.
_VOICE_NOT_OBJECTS = ("노래를", "곡을", "거를", "것을", "걸")
# 부탁 앞의 군말: '좀', '노래', '곡', '노래를', 'X라는 노래'
_VOICE_PLEASE_RE = re.compile(r"(?:^|\s)좀\s*$")
# '노래' 앞에 오면 '이 노래'·'옛 노래'처럼 그 자체가 제목일 만한 말
_SONG_MODIFIERS = {"이", "그", "저", "내", "네", "새", "옛", "첫", "이런", "그런", "저런", "우리", "사랑", "슬픈",
                   "아픈", "작은", "너의", "나의", "아무"}
_VOICE_SONG_RE = re.compile(r"(?:^|(?<=\s)|(?P<quote>이?라는)\s*)(?:노래|곡)(?:을|를)?\s*$")


def _has_final_consonant(ch: str) -> bool:
    o = ord(ch)
    return 0xAC00 <= o <= 0xD7A3 and (o - 0xAC00) % 28 != 0


def _strip_song_word(text: str) -> str:
    """'좋은 날 노래' → '좋은 날', '밤편지라는 곡' → '밤편지'. '이 노래'·'너의 노래'처럼
    제목일 만한 것과 '노래' 하나뿐인 것은 그대로 둬요."""
    m = _VOICE_SONG_RE.search(text)
    if not m:
        return text
    head = text[:m.start()]
    quote = m.group("quote")
    if quote:
        # '좋은 날이라는'(받침 뒤 '이라는'), '밤편지라는'(받침 없으면 '라는'), '아이라는' → '아이'
        if quote == "이라는" and not (head and _has_final_consonant(head[-1])):
            head += "이"
        return head.rstrip() or text
    head = head.rstrip()
    words = head.split()
    if not words:
        return text
    last = words[-1]
    # '이 노래', '너의 노래', '아무 노래', '내가 부르던 노래'·'그대에게 바치는 노래'(꾸미는 말 뒤)
    if last in _SONG_MODIFIERS or (len(last) > 1 and last[-1] in "의는던"):
        return text
    return head


def _is_object_word(word: str) -> bool:
    """'나를'·'이름을'처럼 목적어 토씨가 붙은 말인지. '을'은 받침 뒤, '를'은 받침 없는 글자 뒤에만
    토씨라서 '가을'·'마을' 같은 낱말은 목적어로 보지 않아요."""
    if len(word) < 2 or word in _VOICE_NOT_OBJECTS or word.endswith("노래를"):
        return False
    before = word[-2]
    if not 0xAC00 <= ord(before) <= 0xD7A3:
        return False
    if word[-1] == "을":
        return _has_final_consonant(before)
    if word[-1] == "를":
        return not _has_final_consonant(before)
    return False


def _strip_voice_suffix(text: str) -> str:
    m = VOICE_SUFFIX_RE.search(text)
    if not m:
        return text
    head = text[:m.start()]
    if m.group("spaced") and head.split() and _is_object_word(head.split()[-1]):
        return text  # '나를 찾아줘', '내 이름을 불러줘'는 제목
    return head


def clean_voice_text(text: str) -> str:
    """말로 한 검색어에서 부탁하는 말과 군말을 떼요.

    '아이유 좋은 날 틀어줘' → '아이유 좋은 날', '아이유 좋은 날 노래 좀 불러 줄래' → '아이유 좋은 날',
    '밤편지라는 노래 재생' → '밤편지'. 다 떼면 아무것도 안 남는 말('노래 틀어줘')은 '노래'만 남겨요."""
    original = (text or "").strip()
    cleaned = original
    prev = None
    while cleaned != prev:
        prev = cleaned
        cleaned = re.sub(r"[\s.!?~]+$", "", _strip_voice_suffix(cleaned))
        cleaned = _VOICE_PLEASE_RE.sub("", cleaned).strip() or cleaned
        cleaned = _strip_song_word(cleaned).strip()
        if len(normalize(cleaned)) < 2:  # '날 찾아줘'의 '날'처럼 한 글자만 남으면 제목째 말한 것
            return prev
    return cleaned or original


TAG_WORDS = [
    "mv", "m/v", "official", "audio", "video", "lyric", "lyrics", "가사", "4k", "hd", "hq",
    "color coded", "eng", "sub", "subs", "자막", "뮤직비디오", "teaser", "티저", "visualizer",
    "performance", "clip", "음원", "공식",
]
_BRACKETS = r"\[\({【「『<〈《"
_CLOSERS = r"\]\)}】」』>〉》"
BRACKET_RE = re.compile(rf"[{_BRACKETS}]([^{_BRACKETS}{_CLOSERS}]*)[{_CLOSERS}]")

# 가사 채널이 제목 끝에 붙이는 말: '… / Lyrics / 가사', '… | K-pop', '…ㅣLyrics/가사' ('ㅣ'는 한글 모음).
# 파일 이름에는 '/'를 쓸 수 없어 받은 영상의 제목은 '… Lyrics 가사'로 남아요.
_TRAIL_WORD = r"(?:가사(?:\s*해석)?|(?:한글\s*)?자막|lyrics?|k-?pop)"
_TRAIL_WORDS_RE = re.compile(
    rf"(?:\s*[|/ㅣᅵ·]\s*{_TRAIL_WORD})+\s*$|\s+(?:lyrics\s+가사|가사\s+lyrics)\s*$", re.I)


def strip_tags(title: str) -> str:
    """'[MV] IU(아이유) _ Good Day(좋은 날) (Official Video)' → 'IU(아이유) _ Good Day(좋은 날)'"""

    def repl(m: re.Match[str]) -> str:
        inner = m.group(1).lower()
        return " " if any(_has_word(inner, w) for w in TAG_WORDS) else m.group(0)

    t = BRACKET_RE.sub(repl, title or "")
    t = _TRAIL_WORDS_RE.sub("", t)
    t = re.sub(r"^\s*(?:m/?v|mv)\s*[:\-_|]?\s+", "", t, flags=re.I)
    t = re.sub(
        r"[\s\-_|/]*(?<![a-z0-9])(?:(?:official\s+)?(?:music\s+)?(?:m/?v|뮤직비디오)"
        r"|official\s+(?:music\s+)?(?:video|audio)|music\s+video|lyrics?\s+video|lyrics?)\s*$",
        "",
        t,
        flags=re.I,
    )
    t = re.sub(r"\s{2,}", " ", t).strip(" -_|·/ㅣᅵ")
    return _strip_repeated_title(t) or (title or "").strip()


def _strip_repeated_title(text: str) -> str:
    """'KISS ME (Feat. BIG Naughty) [KISS ME]' → 'KISS ME (Feat. BIG Naughty)'"""
    m = re.match(r"^(.*\S)\s*\[([^\[\]]+)\]$", text)
    if m:
        name = re.split(r"[(\[]", re.split(r"\s[-–—]\s", m.group(1))[-1])[0]
        if normalize(name) and normalize(name) == normalize(m.group(2)):
            return m.group(1)
    return text


_QUOTED = r"'(.+)'|\"(.+)\"|‘(.+)’|“(.+)”"
# 따옴표 뒤에는 괄호나 MV 표시만 올 수 있어요: "'Ditto' Official MV (side A)"
_AFTER_QUOTE = r"(?:\s+(?:official|m/?v|music\s+video))*(?:\s*[(\[].*[)\]])?\s*$"
QUOTED_TITLE_RE = re.compile(
    rf"^(.+?)(?:\s+(?:{_QUOTED})|\s*(?:「(.+)」|『(.+)』)){_AFTER_QUOTE}", re.I)
QUOTED_ONLY_RE = re.compile(rf"^(?:{_QUOTED}|「(.+)」|『(.+)』){_AFTER_QUOTE}", re.I)
_SEPARATORS = (" - ", " – ", " — ", " _ ", " | ")


def split_artist_title(clean: str) -> tuple[str, str] | None:
    quoted = QUOTED_TITLE_RE.match(clean)
    if quoted:
        artist = quoted.group(1).strip(" -_|")
        if not any(sep in artist for sep in _SEPARATORS):
            title = next(g for g in quoted.groups()[1:] if g is not None)
            return artist, title.strip()
    for sep in _SEPARATORS:
        if sep in clean:
            artist, title = (part.strip() for part in clean.split(sep, 1))
            if artist and title:
                title = strip_tags(title)
                # "'소주 한 잔' (Soju Hanjan) - 임창정": 따옴표로 묶인 쪽이 제목
                named = QUOTED_ONLY_RE.match(artist)
                if named:
                    return title, next(g for g in named.groups() if g is not None).strip()
                return artist, title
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
    # 짝 잃은 서로게이트(유튜브가 이모지 중간에서 자른 제목)는 파일 이름으로 쓸 수 없어요.
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\ud800-\udfff]', " ", name)
    name = re.sub(r"\s{2,}", " ", name).strip().rstrip(". ")
    name = name[:limit].rstrip(". ") or "노래"
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name):
        name = f"_{name}"
    return name


# 윈도우에서 백신이 막 받은 파일을 검사하는 동안이나 앱이 이전 파일을 열어 둔 동안은
# 옮기기·이름 바꾸기가 PermissionError로 실패해요. 그런 잠금은 금방 풀려서 잠깐 기다려요.
LOCKED_FILE_ATTEMPTS = 20
LOCKED_FILE_DELAY = 0.25


def retry_locked(fn: Callable[[], object]) -> None:
    for attempt in range(LOCKED_FILE_ATTEMPTS):
        try:
            fn()
            return
        except PermissionError:
            if attempt == LOCKED_FILE_ATTEMPTS - 1:
                raise
            time.sleep(LOCKED_FILE_DELAY)


def move_into_place(src: Path, part: Path, dest: Path) -> None:
    """src를 dest로 옮깁니다. 임시 폴더가 다른 드라이브일 수 있어, 옮기다 끊겨도 반쪽 파일이
    곡으로 잡히지 않게 같은 폴더에 .part로 먼저 옮긴 뒤 이름만 바꿔요."""
    try:
        retry_locked(lambda: shutil.move(str(src), str(part)))
        _flush_to_disk(part)
        retry_locked(lambda: os.replace(part, dest))
    except BaseException:
        part.unlink(missing_ok=True)
        raise


def _flush_to_disk(path: Path) -> None:
    """파일 내용을 디스크에 다 쓴 뒤에 이름을 바꾸게 합니다. 차 시동을 끄며 전원이 끊기면
    이름만 바뀌고 내용은 덜 써진(0으로 채워진) 파일이 다 받은 파일처럼 남을 수 있어요.
    잠깐 잠겨 있는 등 실패하면 그냥 넘어가요 (전처럼 옮기기만 해요)."""
    try:
        with open(path, "r+b") as f:
            os.fsync(f.fileno())
    except OSError:
        pass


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
    ("cover", 45, ["cover", "커버", "불러봄", "불러보았", "불러봤", "covered by", "부르기", "여자키", "남자키",
                   "여자 버전", "남자 버전"]),
    ("live", 30, ["live", "라이브", "직캠", "fancam", "콘서트", "concert", "무대", "stage",
                    "음악중심", "인기가요", "뮤직뱅크", "엠카운트다운", "m countdown", "busking", "버스킹",
                    "music bank", "inkigayo", "show champion", "music core", "the show", "더쇼",
                    "불후의 명곡", "복면가왕", "열린음악회", "유희열의 스케치북", "kbs kpop",
                    # 교차편집(여러 무대를 이어 붙인 영상), 라이브 콘텐츠, 경연·트로트 프로그램
                    "교차편집", "stage mix", "스테이지 믹스", "킬링보이스", "killing voice", "리무진서비스",
                    "더 시즌즈", "the seasons", "스케치북", "비긴어게인", "begin again", "히든싱어",
                    "놀면 뭐하니", "미스트롯", "미스터트롯", "불타는 트롯맨", "현역가왕", "사랑의 콜센타",
                    "뽕숭아학당", "전국노래자랑", "앵콜", "encore", "팬미팅", "라디오", "idol radio"]),
    ("karaoke", 50, ["karaoke", "노래방", "mr", "inst", "instrumental", "반주", "tj", "금영", "ky",
                       "off vocal", "backing track", "멜로디 제거"]),
    ("edited", 45, ["remix", "리믹스", "sped up", "speed up", "slowed", "nightcore", "8d", "reverb", "1시간",
                    "1 hour", "loop", "반복", "playlist", "플레이리스트", "모음", "연속 듣기", "연속듣기",
                    "연속재생", "연속 재생", "full album", "medley", "메들리", "mashup", "배속", "가속"]),
    ("other_video", 40, ["reaction", "리액션", "teaser", "티저", "dance practice", "안무", "behind",
                       "비하인드", "piano", "피아노", "guitar", "기타 커버", "drum", "드럼", "tutorial",
                       "강좌", "레슨", "해석", "shorts", "#shorts", "making film", "메이킹"]),
]

# 무대 영상만 올리는 방송사·라이브 콘텐츠 채널 (제목에 프로그램 이름이 없어도 라이브)
LIVE_CHANNELS = ["kbs kpop", "mbckpop", "sbs kpop", "mnet k-pop", "kbs world tv", "kbs 레전드",
                 "dingo music", "딩고 뮤직", "it's live", "tv chosun", "mbn entertainment"]

# '3시간 연속', '10 hours' 같은 몇 시간짜리 반복 영상
HOURS_RE = re.compile(r"(?<![0-9])(?:[1-9]|1[0-2])\s*(?:시간|hours?|hrs?)(?![a-z])")

# 원곡이 아니라는 표시 (Nightingale의 NOT_THE_MUSIC_VIDEO와 같은 목록)
OFF_NOTES = {"cover", "live", "karaoke", "edited", "other_video", "too_short", "too_long", "live_stream"}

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
    # 곡 제목이 맞는 정도 (title_coverage). 순위 매길 때만 쓰고 내보내지 않아요.
    title_coverage: float | None = field(default=None, repr=False, compare=False)
    # Topic 채널 공식 음원 가산점 (순위 매길 때만 씀)
    topic_bonus: float = field(default=0.0, repr=False, compare=False)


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


def title_coverage(query: str, title: str, channel: str) -> float | None:
    """채널 이름에 없는 검색어 낱말(대개 곡 제목)이 영상 제목에 들어 있는 비율 (0~1).

    '아이유 좋은 날'로 찾았는데 '아이유 - Topic'의 '너랑 나'가 나오면 0이에요.
    비교할 낱말이 없으면(가수 이름뿐이거나 'IU Good Day' ↔ '좋은 날') None.

    검색어에 '노래'·'가사'·'원곡' 같은 낱말이 더 있어도 맞는 곡을 놓치지 않게, 영상
    제목의 낱말이 검색어에 다 들어 있으면('아이유 밤편지 노래' ↔ '밤편지') 그 비율도 봐요."""
    hay_title = normalize(title)
    hay_channel = normalize(channel)
    rest = [tok for tok in query.split() if normalize(tok) and normalize(tok) not in hay_channel]
    # 제목과 글자 종류가 다른 낱말('IU' ↔ '좋은 날')은 비교할 수 없으니 빼요.
    title_scripts = _scripts(title)
    rest = [tok for tok in rest if not _scripts(tok) or _scripts(tok) & title_scripts]
    if not rest:
        return None
    query_side = sum(1 for tok in rest if normalize(tok) in hay_title) / len(rest)

    hay_query = normalize(query)
    query_tokens = {normalize(tok) for tok in query.split()}
    query_scripts = _scripts(query)
    title_tokens = [
        tok for tok in (normalize(w) for w in re.split(r"[\W_]+", unicodedata.normalize("NFKC", title or "")))
        if tok and (not _scripts(tok) or _scripts(tok) & query_scripts)
    ]
    # 한 글자 낱말('날')은 검색어 낱말과 같을 때만, 나머지는 붙여 쓴 검색어('좋은날')에 들어 있으면 맞아요.
    # 제목 낱말이 다 들어 있을 때만 봐요: 'IU Love wins all'에 같은 가수의 다른 곡 'Love poem'이
    # 반쯤 맞는다고 공식 음원 가산점을 받으면 안 돼요.
    title_named = bool(title_tokens) and all(
        tok in query_tokens if len(tok) < 2 else tok in hay_query for tok in title_tokens
    )
    return 1.0 if title_named else query_side


def _topic_name_parts(entry: dict) -> tuple[str, str] | None:
    """Topic 채널 결과의 (가수 이름, 곡 제목). 곡 제목은 괄호와 ' - ' 뒤(판 표시)를 뺀 것."""
    channel = unicodedata.normalize("NFKC", entry.get("channel") or entry.get("uploader") or "").lower()
    m = re.match(r"^(.*?)\s*-\s*(?:topic|주제)\s*$", channel)
    if not m:
        return None
    title = BRACKET_RE.sub(" ", unicodedata.normalize("NFKC", entry.get("title") or "").lower())
    title = re.split(r"\s+[-–—]\s+", title, maxsplit=1)[0]
    return m.group(1).strip(), re.sub(r"\s+", " ", title).strip()


def name_phrases(entries: list[dict], query: str) -> list[str]:
    """검색어 속 판 낱말(MR·라이브·리믹스·노래방 등) 중 가수 이름·곡 제목의 일부인 것.

    'Mr Children Sign'의 'Mr'는 Topic 채널 'Mr.Children - Topic'의 이름이고,
    '장범준 노래방에서'의 '노래방'은 Topic 곡 '노래방에서'의 제목이라 그 판을 찾는 게 아니에요.
    Topic 결과의 가수 이름이나 (괄호·판 표시를 뺀) 곡 제목이 검색어에 그대로 들어 있고 그 안에
    판 낱말이 있으면 그 이름을 돌려줘요. 이름이 판 낱말 하나뿐이면('Live' 밴드) 같은 결과의
    나머지 이름(곡 제목·가수)도 검색어에 있어야 해요."""
    q = unicodedata.normalize("NFKC", query or "").lower()
    words = [w for _label, _penalty, ws in PENALTIES for w in ws if _has_word(q, w)]
    if not words:
        return []
    nq = normalize(q)
    out: list[str] = []
    for entry in entries:
        parts = _topic_name_parts(entry) if isinstance(entry, dict) else None
        if not parts:
            continue
        for phrase, other in (parts, parts[::-1]):
            n_phrase = normalize(phrase)
            if not n_phrase or n_phrase not in nq or phrase in out:
                continue
            inside = [w for w in words if normalize(w) and normalize(w) in n_phrase]
            if not inside:
                continue
            only_the_word = any(normalize(w) == n_phrase for w in inside)
            if only_the_word and not (normalize(other) and normalize(other) in nq.replace(n_phrase, "", 1)):
                continue
            out.append(phrase)
    return out


def _without_names(text: str, names: list[str] | tuple[str, ...]) -> str:
    """text(소문자)에서 이름을 한 번씩 지워요. 띄어쓰기·문장부호 차이는 무시('mr.children' ↔ 'Mr Children')."""
    for name in names:
        tokens = re.findall(r"[^\W_]+", name)
        if tokens:
            text = re.sub(r"[\W_]*".join(re.escape(t) for t in tokens), " ", text, count=1)
    return text


def _asked_categories(query: str) -> set[str]:
    """검색어가 일부러 찾는 판(라이브·MR·리믹스 등)의 종류."""
    q = unicodedata.normalize("NFKC", query).lower()
    asked = {label for label, _penalty, words in PENALTIES if any(_has_word(q, w) for w in words)}
    if HOURS_RE.search(q):  # '24시간이 모자라'처럼 곡 제목에 시간이 있는 경우
        asked.add("edited")
    return asked


def _has_category(text: str, label: str) -> bool:
    words = next(words for name, _penalty, words in PENALTIES if name == label)
    return any(_has_word(text, w) for w in words) or (label == "edited" and HOURS_RE.search(text) is not None)


TOPIC_BONUS = 45
OTHER_SONG_TOPIC_BONUS = 10


def score_candidate(entry: dict, query: str, video_mode: bool, rank: int,
                    names: list[str] | tuple[str, ...] = ()) -> Candidate:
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
    # 가수 이름·곡 제목 속 판 낱말('Mr.Children', '노래방에서')은 판을 찾는 것도, 판 표시도 아니에요.
    q_ver, t_ver, ch_ver = (_without_names(x, names) for x in (q, t, ch))
    # 라이브·MR 등을 일부러 찾는데 그 판이 아닌 영상: 공식 음원(원곡 녹음) 가산점 없이 감점.
    asked = _asked_categories(q_ver)
    missing = {label for label in asked if not _has_category(t_ver, label)}
    coverage = title_coverage(query, title, channel)
    official_bonus = not missing
    is_topic = re.search(r"-\s*(?:topic|주제)\s*$", ch) is not None
    topic_bonus = 0.0
    if is_topic:
        if video_mode:
            score -= 10
        elif official_bonus:
            # 같은 가수의 다른 곡(Topic 채널)이면 공식 음원이어도 크게 올리지 않아요.
            topic_bonus = OTHER_SONG_TOPIC_BONUS if coverage is not None and coverage < 0.5 else TOPIC_BONUS
            score += topic_bonus
        notes.append("official_audio")
    if any(_has_word(t, w) for w in AUDIO_WORDS):
        if official_bonus:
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
        hit = any(_has_word(t_ver, w) and not _asked_for(q_ver, w) for w in words)
        if label == "live" and not hit and "live" not in asked:
            hit = any(c in ch_ver for c in LIVE_CHANNELS)
        if label == "edited" and not hit and not HOURS_RE.search(q_ver):
            hit = HOURS_RE.search(t_ver) is not None
        if hit:
            score -= penalty
            notes.append(label)
        elif label in missing:
            # '좋은 날 라이브'로 찾았는데 라이브가 아닌 영상
            score -= penalty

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
    cand = Candidate(vid, url, title, channel, duration, views, round(score, 1), notes, artist, song_title)
    cand.title_coverage = coverage
    cand.topic_bonus = topic_bonus
    return cand


# 곡 길이 맞추기: 기준 길이와 이만큼(초) 안이면 같은 녹음으로 보고, 이보다 많이 다르면
# (뮤직비디오 앞 드라마·인트로, 잘린 가사 영상, 빠르게 돌린 영상) 가사 시간이 어긋나요.
SAME_LENGTH_SECONDS = 3.0
OTHER_LENGTH_SECONDS = 12.0
SAME_LENGTH_BONUS = 8.0
OTHER_LENGTH_PENALTY = 20.0


def _is_clean(c: Candidate) -> bool:
    """원곡 그대로일 만한 영상: 감점 표시가 없고, 곡 제목이 맞고, 길이가 노래다움."""
    return (not (set(c.notes) & OFF_NOTES) and bool(c.duration) and 75 <= float(c.duration) <= 600
            and (c.title_coverage is None or c.title_coverage >= 0.5))


def reference_duration(cands: list[Candidate]) -> float | None:
    """이 곡의 원래 길이 추정.

    1) 곡 제목이 맞는 공식 음원(Topic 채널, 'Official Audio')의 길이,
    2) 없으면 서로 다른 채널의 깨끗한 영상 둘 이상이 (±2초로) 같은 길이일 때 그 길이.
    가장 많이 겹치는 길이가 둘 이상이면 모르는 것으로 해요."""
    clean = [c for c in cands if _is_clean(c)]
    official = [c for c in clean if {"official_audio", "audio"} & set(c.notes)]
    if official:
        return float(max(official, key=lambda c: c.score).duration)
    groups: list[tuple[int, float]] = []
    for c in clean:
        d = float(c.duration)
        channels = {o.channel for o in clean if abs(float(o.duration) - d) <= 2.0}
        groups.append((len(channels), d))
    if not groups:
        return None
    best = max(n for n, _d in groups)
    if best < 2:
        return None
    lengths = sorted({d for n, d in groups if n == best})
    if lengths[-1] - lengths[0] > 4.0:
        return None
    return lengths[len(lengths) // 2]


# 바깥(LRCLIB)에서 알려준 곡 길이는 결과 중 하나와 이만큼(초) 안으로 맞을 때만 믿어요.
GIVEN_LENGTH_AGREE_SECONDS = 3.0


def trusted_duration(cands: list[Candidate], given: float | None) -> float | None:
    """순위에 쓸 곡 길이: 알려준 길이(given)를 결과와 맞춰 본 뒤, 못 믿으면 결과에서 추정한 길이.

    알려준 길이가 틀렸을 때(다른 곡·다른 판의 LRCLIB 항목) 맞는 녹음이 밀려나지 않게,
    결과 안의 실제 길이 하나를 고르는 데만 써요:
    1) 곡 제목이 맞는 공식 음원이 있으면 그중 하나와 ±3초 안일 때만,
    2) 공식 음원이 없으면 깨끗한 영상 하나와 ±3초 안일 때만 믿어요.
    맞는 결과가 없으면 알려준 길이는 버리고 reference_duration을 써요."""
    if given and given > 0:
        clean = [c for c in cands if _is_clean(c)]
        official = [c for c in clean if {"official_audio", "audio"} & set(c.notes)]
        pool = official or clean
        if any(abs(float(c.duration) - given) <= GIVEN_LENGTH_AGREE_SECONDS for c in pool):
            return float(given)
    return reference_duration(cands)


def apply_length_match(cands: list[Candidate], expected: float) -> None:
    """기준 길이와 맞는 영상은 올리고, 많이 다른 영상은 내리고 'other_length'로 표시."""
    for c in cands:
        if not c.duration:
            continue
        diff = abs(float(c.duration) - expected)
        if diff <= SAME_LENGTH_SECONDS:
            c.score = round(c.score + SAME_LENGTH_BONUS, 1)
        elif diff > OTHER_LENGTH_SECONDS:
            c.score = round(c.score - OTHER_LENGTH_PENALTY, 1)
            if not set(c.notes) & OFF_NOTES:  # 라이브·커버 등은 이미 표시가 있어요
                c.notes.append("other_length")


def _is_topic_channel(channel: str) -> bool:
    return re.search(r"-\s*(?:topic|주제)\s*$", unicodedata.normalize("NFKC", channel).lower()) is not None


def _song_title_key(title: str) -> str:
    """Topic 곡 제목의 비교용 표기: 괄호와 ' - ' 뒤(판 표시)를 뺀 것."""
    t = BRACKET_RE.sub(" ", unicodedata.normalize("NFKC", title or "").lower())
    return normalize(re.split(r"\s+[-–—]\s+", t, maxsplit=1)[0])


def demote_unnamed_topic_tracks(cands: list[Candidate]) -> None:
    """검색어와 글자가 달라 곡 제목을 비교하지 못한 Topic 곡('뉴진스 하입보이' ↔ 'Hype Boy',
    'Attention')이 여럿이면, 다른 결과 제목('NewJeans (뉴진스) - Hype Boy [가사]')에 나오는 곡만
    공식 음원 가산점을 그대로 두고 나머지는 같은 가수의 다른 곡처럼 낮춰요.
    다른 결과에 나오는 곡이 하나도 없으면 아무것도 바꾸지 않아요."""
    unsure = [c for c in cands if c.topic_bonus == TOPIC_BONUS and c.title_coverage is None]
    if len(unsure) < 2:
        return
    others = [normalize(c.title) for c in cands if not _is_topic_channel(c.channel)]
    named = {id(c) for c in unsure
             if len(key := _song_title_key(c.title)) >= 2 and any(key in other for other in others)}
    if not named:
        return
    for c in unsure:
        if id(c) not in named:
            c.score = round(c.score - (TOPIC_BONUS - OTHER_SONG_TOPIC_BONUS), 1)
            c.topic_bonus = OTHER_SONG_TOPIC_BONUS
            c.title_coverage = 0.0  # 곡 길이를 추정할 때도 쓰지 않아요


def rank_candidates(entries: list[dict], query: str, video_mode: bool,
                    expected_duration: float | None = None) -> list[Candidate]:
    """검색 결과를 점수 순으로. Nightingale은 사용자가 고르지 않으면 맨 앞을 받아요.

    음원으로 받을 때는 곡 길이(expected_duration을 결과와 맞춰 본 것, 아니면 결과에서
    추정한 길이: trusted_duration)와 맞는 녹음을 앞으로 보내요. 영상 모드는
    뮤직비디오를 그대로 원하니 길이를 보지 않아요."""
    seen: set[str] = set()
    cands: list[Candidate] = []
    names = name_phrases(entries, query)
    for rank, entry in enumerate(entries):
        if not isinstance(entry, dict) or not entry.get("id") or entry["id"] in seen:
            continue
        seen.add(entry["id"])
        cands.append(score_candidate(entry, query, video_mode, rank, names))
    if not video_mode:
        demote_unnamed_topic_tracks(cands)
    q_ver = _without_names(unicodedata.normalize("NFKC", query).lower(), names)
    if not video_mode and not _asked_categories(q_ver):
        expected = trusted_duration(cands, expected_duration)
        if expected:
            apply_length_match(cands, expected)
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
            return _strip_tj_trail(artist.strip()), _strip_tj_trail(song.strip())
    return "", t or (title or "").strip()


# TJ가 괄호 없이 끝에 붙이는 표시: '밤양갱 / 남자키', '좋은날 MR', '봄날 Inst.'
_TJ_TRAIL_RE = re.compile(
    r"[\s/|·]+(?:남자\s*키|여자\s*키|mr(?![a-z0-9.])|inst\.?|instrumental|멜로디(?:\s*mr)?|melody)\s*$", re.I)


def _strip_tj_trail(text: str) -> str:
    prev = None
    while prev != text:
        prev = text
        text = _TJ_TRAIL_RE.sub("", text).strip(" -_|·/")
    return text or prev


def is_tj_upload(entry: dict) -> bool:
    title = normalize(entry.get("title") or "")
    channel = unicodedata.normalize("NFKC", entry.get("channel") or entry.get("uploader") or "").lower()
    return "tj노래방" in title or ("tj" in channel and ("노래방" in channel or "karaoke" in channel))


KARAOKE_VARIANT_PENALTY = 15.0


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
    # 남자키·여자키·MR·라이브 판은 찾지 않았으면 뒤로: 맨 앞을 받을 때 원래 키의 기본 판이 오게.
    # (가수 이름 'KEY'처럼 이름 속 낱말은 판 표시가 아니에요.)
    asked = unicodedata.normalize("NFKC", query or "").lower()
    if any(not _has_word(asked, w) for w in _words_in(title.replace(artist, " ", 1) if artist else title,
                                                         _TJ_VARIANT_WORDS)):
        score -= KARAOKE_VARIANT_PENALTY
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


def _backoff(n: int) -> float:
    """재시도 사이 쉬는 시간(초): 1, 2, 4, 8, 그다음부터는 10초씩."""
    return float(min(2 ** max(0, n), 10))


def _file_access_backoff(n: int) -> float:
    """백신이 방금 만든 파일을 잡고 있을 때 잠깐 기다렸다 다시 해요."""
    return min(0.5 * (n + 1), 3.0)


# 차 안 2.4GHz Wi-Fi는 느리고, 음영 지역을 지나면 몇 초~몇십 초씩 끊겨요.
# yt-dlp를 라이브러리로 쓰면 retries·fragment_retries 기본값이 0이라(명령줄은 10)
# 한 번 끊기면 바로 실패했어요. 이름은 yt-dlp YoutubeDL/FileDownloader 매개변수 그대로예요.
#  - retries/fragment_retries: 끊기면 받은 데까지(.part) 이어서 다시 요청. 쉬는 시간이
#    점점 늘어(1→2→4→8→10초) 한 번에 약 1~4분의 끊김을 견뎌요.
#  - socket_timeout: 응답 없는 연결을 20초 뒤 포기하고 위 재시도로 넘겨요.
#  - continuedl: 앱이 꺼졌다 켜져도 같은 작업 폴더의 .part를 이어 받아요.
#  - concurrent_fragment_downloads=1: 느린 Wi-Fi에서 여러 줄로 나눠 받으면 서로 대역폭만
#    뺏고 끊길 때 한꺼번에 실패해요.
#  - http_chunk_size: 유튜브 DASH 형식은 yt-dlp가 이미 10MB로 나눠 받아요. 다른 형식도
#    같게 맞춰, 한 요청이 너무 오래 열려 있지 않게 해요.
#  - throttledratelimit은 일부러 쓰지 않아요: 차 안 Wi-Fi 자체가 느려서, '유튜브가 속도를
#    제한한다'고 잘못 보고 영상 정보를 계속 다시 받아 오게 돼요.
NET_OPTS: dict = {
    "socket_timeout": 20,
    "retries": 10,
    "fragment_retries": 10,
    "extractor_retries": 3,
    "file_access_retries": 10,
    "retry_sleep_functions": {
        "http": _backoff,
        "fragment": _backoff,
        "extractor": _backoff,
        "file_access": _file_access_backoff,
    },
    "continuedl": True,
    "concurrent_fragment_downloads": 1,
    "http_chunk_size": 10 << 20,
}


def ydl_base_opts(tools: Tools, log: Callable[[str], None]) -> dict:
    opts: dict = {
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "logger": _YtLogger(log),
        "noplaylist": True,
        "remote_components": {"ejs:github"},
        **NET_OPTS,
        "retry_sleep_functions": dict(NET_OPTS["retry_sleep_functions"]),
    }
    if tools.deno:
        opts["js_runtimes"] = {"deno": {"path": tools.deno}}
    if tools.ffmpeg:
        opts["ffmpeg_location"] = tools.ffmpeg
    return opts


def search_youtube(query: str, video_mode: bool, tools: Tools, log: Callable[[str], None],
                   expected_duration: float | None = None) -> list[Candidate]:
    from yt_dlp import YoutubeDL

    opts = ydl_base_opts(tools, log) | {"skip_download": True, "extract_flat": "in_playlist"}
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{SEARCH_COUNT}:{query}", download=False)
    entries = list((info or {}).get("entries") or [])
    return rank_candidates(entries, query, video_mode, expected_duration)


def _names_query(entry: object, query: str) -> bool:
    """채널 검색 결과 영상의 제목에 검색어 낱말이 다 들어 있는지 (띄어쓰기는 무시)."""
    return (isinstance(entry, dict) and is_video_entry(entry)
            and query_match(query, entry.get("title") or "", "") >= 1.0)


def search_karaoke(query: str, tools: Tools, log: Callable[[str], None],
                   failures: list[Exception] | None = None) -> list[Candidate]:
    """TJ노래방 채널 안에서 찾고, 찾는 곡이 없으면 유튜브 전체에서 TJ노래방 영상만 골라 더 찾습니다.

    채널 검색은 맞는 곡이 없어도 같은 가수의 다른 곡 같은 엉뚱한 영상을 돌려줄 때가 있어서,
    결과가 있어도 제목에 검색어가 다 든 영상이 없으면 넓게 한 번 더 찾아요.
    두 검색 중 하나만 실패하면 나머지 결과를 돌려주고, 그 오류는 failures에 담아요."""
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
        if failures is not None:
            failures.append(exc)
    if not any(_names_query(e, query) for e in entries):
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{SEARCH_COUNT}:{TJ_NAME} {query}", download=False)
        except Exception as exc:
            if not entries:
                raise
            print(f"[song_finder] TJ wide search failed: {exc}", file=sys.stderr)
            if failures is not None:
                failures.append(exc)
            info = None
        entries += [e for e in (info or {}).get("entries") or [] if isinstance(e, dict) and is_tj_upload(e)]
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
        # 원본 영상은 부를 때 배경으로만 나와요. 29인치 화면에는 720p면 충분하고,
        # 4분짜리 곡이 1080p면 60~100MB, 720p면 25~40MB(음원만은 4MB 남짓)라 느린
        # Wi-Fi에서 받는 시간이 절반 아래로 줄어요.
        return {
            "format": "bv*[height<=720]+ba/b[height<=720]/b",
            "format_sort": ["vcodec:h264", "res:720", "acodec:aac"],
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
        resume = name.startswith(RESUME_PREFIX) and _RESUME_NAME_TAIL.fullmatch(name[len(RESUME_PREFIX):])
        temp = name.startswith(FETCH_TEMP_PREFIX) and _TEMP_NAME_TAIL.fullmatch(name[len(FETCH_TEMP_PREFIX):])
        if not resume and not temp:
            continue
        try:
            if not entry.is_dir(follow_symlinks=False):
                continue
            if resume:
                # 이어 받을 .part에 쓰면 폴더 시각은 안 바뀌어서, 안의 파일 시각을 봐요.
                if now - _newest_mtime(entry.path) < RESUME_KEEP_SECONDS:
                    continue
            elif now - entry.stat(follow_symlinks=False).st_mtime < STALE_FETCH_SECONDS:
                continue
        except OSError:
            continue
        if resume:
            lock = _try_lock(Path(entry.path))
            if lock is None:  # 다른 받기가 지금 쓰는 중
                continue
            _unlock(lock)
        shutil.rmtree(entry.path, ignore_errors=True)
        if not os.path.exists(entry.path):
            removed += 1
    return removed


# 이어 받기용 작업 폴더: 같은 곡·같은 방식이면 늘 같은 폴더라, 앱이 꺼졌다 켜져도(차 시동을
# 끄면 앱이 그대로 꺼져요) 다시 받을 때 받다 만 .part를 이어 받아요. 다 받으면 지우고,
# 끝내 다시 받지 않은 곡의 조각은 며칠 뒤 sweep_stale_fetch_dirs가 지워요.
RESUME_PREFIX = "nightingale-resume-"
RESUME_KEEP_SECONDS = 3 * 24 * 3600
_RESUME_NAME_TAIL = re.compile(r"[0-9a-f]{16}")
_LOCK_NAME = "lock"
# 전원이 갑자기 끊기면 .part 끝부분이 디스크에 덜 써진 채(0으로 채워진 채) 남을 수 있어요.
# 이어 받기 전에 끝의 0과 그 앞 1MB를 잘라 내고 다시 받아요 (느린 Wi-Fi에서도 몇 초).
PART_TRIM_BYTES = 1 << 20
_ZERO_SCAN_LIMIT = 64 << 20
# 한 번의 yt-dlp 시도가 네트워크 오류로 끝나도, 그동안 조금이라도 더 받았으면
# (끊겼다 다시 이어지는 중이면) 받은 데서부터 다시 시도해요. 이만큼까지.
MAX_RESUME_ROUNDS = 8
RESUME_ROUND_PAUSE = 5.0


def _newest_mtime(path: str) -> float:
    newest = os.stat(path).st_mtime
    for child in os.scandir(path):
        try:
            newest = max(newest, child.stat(follow_symlinks=False).st_mtime)
        except OSError:
            pass
    return newest


def resume_dir_name(url: str, mode: str) -> str:
    import hashlib

    digest = hashlib.sha1(f"{mode}\n{url.strip()}".encode("utf-8")).hexdigest()
    return RESUME_PREFIX + digest[:16]


def _try_lock(folder: Path):
    """folder를 이 프로세스가 쓴다고 표시합니다. 다른 프로세스가 쓰는 중이면 None.

    운영체제 잠금이라 프로세스가 강제로 끝나도(시동 끔) 저절로 풀려요."""
    try:
        f = open(folder / _LOCK_NAME, "a+b")
    except OSError:
        return None
    try:
        f.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def _unlock(f) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    finally:
        f.close()


def trim_partials(folder: Path, margin: int = PART_TRIM_BYTES) -> int:
    """folder 안 .part 파일의 끝(0으로 채워진 부분과 그 앞 margin 바이트)을 잘라 냅니다.

    잘라 낸 파일 수를 돌려줍니다. 잘린 만큼은 yt-dlp가 다시 받아요."""
    trimmed = 0
    for part in folder.iterdir():
        if not part.name.endswith(".part") or not part.is_file():
            continue
        # 조각(HLS·DASH fragment)으로 받는 파일은 .ytdl에 '몇 번째 조각까지 붙였는지'를 적어 두고
        # .part 끝에 다음 조각을 이어 붙여요. .part만 자르면 그 사이 조각이 빠진 채 이어 붙어
        # 깨진 파일이 돼요. 그런 파일은 둘 다 지우고 처음부터 받아요.
        ytdl = part.with_name(part.name[: -len(".part")] + ".ytdl")
        if ytdl.exists():
            for stale in (part, ytdl):
                try:
                    stale.unlink()
                except OSError:
                    pass
            trimmed += 1
            continue
        try:
            with open(part, "r+b") as f:
                size = f.seek(0, os.SEEK_END)
                end = size
                block = 1 << 16
                while end > 0 and size - end < _ZERO_SCAN_LIMIT:
                    start = max(0, end - block)
                    f.seek(start)
                    chunk = f.read(end - start)
                    stripped = chunk.rstrip(b"\0")
                    end = start + len(stripped)
                    if stripped:
                        break
                keep = max(0, end - margin)
                if keep < size:
                    f.truncate(keep)
                    trimmed += 1
            if keep == 0:
                part.unlink()
        except OSError:
            # 읽거나 자를 수 없으면 믿지 말고 처음부터 받아요.
            try:
                part.unlink()
            except OSError:
                pass
    return trimmed


class fetch_workdir:
    """곡 하나를 받을 작업 폴더 (with 문으로 씀).

    같은 url·mode면 같은 폴더라 끊긴 받기를 이어 받아요. 같은 곡을 다른 프로세스가 받는
    중이면 이어 받지 않고 새 임시 폴더를 써요. 잘 끝나거나 다시 받아도 소용없는 오류면
    지우고, 네트워크 오류나 강제 종료면 남겨 둬요."""

    def __init__(self, url: str, mode: str, log: Callable[[str], None]):
        self.url, self.mode, self.log = url, mode, log
        self._lock = None
        self._temp: tempfile.TemporaryDirectory | None = None
        self.path = Path()
        self.resumed = False

    def __enter__(self) -> "fetch_workdir":
        folder = Path(tempfile.gettempdir()) / resume_dir_name(self.url, self.mode)
        try:
            folder.mkdir(exist_ok=True)
            self._lock = _try_lock(folder)
        except OSError:
            self._lock = None
        if self._lock is None:
            self._temp = tempfile.TemporaryDirectory(prefix=FETCH_TEMP_PREFIX, ignore_cleanup_errors=True)
            self.path = Path(self._temp.name)
            return self
        self.path = folder
        if any(p.name != _LOCK_NAME for p in folder.iterdir()):
            self.resumed = True
            trim_partials(folder)
            self.log("(참고) 지난번에 받다 만 곳부터 이어 받아요.")
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._temp is not None:
            self._temp.cleanup()
            return False
        keep = exc is not None and (
            not isinstance(exc, Exception) or classify_error(str(exc)) in RESUMABLE_ERRORS
        )
        _unlock(self._lock)
        if not keep:
            shutil.rmtree(self.path, ignore_errors=True)
        return False


RESUMABLE_ERRORS = ("network",)


def _fetch_cover(ydl, info: dict) -> bytes | None:
    """유튜브 썸네일 (앨범 그림용). 못 받아도 곡은 그대로 저장해요."""
    vid = info.get("id")
    if not vid or not info.get("extractor_key", "").lower().startswith("youtube"):
        return None
    try:
        return ydl.urlopen(f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg").read()
    except Exception:
        return None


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
    # 파일마다 지금까지 받은 가장 큰 바이트 수: 한 번의 시도가 실패해도 이게 늘었으면
    # (끊겼다 이어지는 중이면) 다시 시도할 만해요.
    best_bytes: dict[str, int] = {}
    advanced = [False]

    def hook(d: dict) -> None:
        share = part_share(d.get("info_dict") or {}, video_mode)
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            name = str(d.get("filename") or d.get("tmpfilename") or "")
            if done > best_bytes.get(name, 0):
                best_bytes[name] = done
                advanced[0] = True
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
    # 작업 폴더는 곡마다 정해져 있어 앱이 꺼졌다 켜져도 이어 받아요 (fetch_workdir).
    with fetch_workdir(url, mode, log) as work:
        tmp = str(work.path)
        opts = ydl_base_opts(tools, log) | download_formats(mode) | {
            "outtmpl": {"default": str(Path(tmp) / "%(id)s.%(ext)s")},
            "progress_hooks": [hook],
            # 다 받은 파일(영상·소리 조각, 합친 파일)은 다시 받지 않고 그대로 써요.
            # yt-dlp는 다 받은 뒤에만 이름을 바꾸니 이 이름의 파일은 온전해요.
            "overwrites": None,
        }
        if extra_opts:
            opts |= extra_opts
        rounds = 0
        while True:
            finished_share[0] = 0.0
            advanced[0] = False
            ydl = YoutubeDL(opts)
            try:
                with ydl:
                    info = ydl.extract_info(url, download=True)
                    cover = _fetch_cover(ydl, info) if info is not None else None
                break
            except Exception as exc:
                rounds += 1
                if (classify_error(str(exc)) not in RESUMABLE_ERRORS or not advanced[0]
                        or rounds >= MAX_RESUME_ROUNDS):
                    raise
                log(f"(참고) 연결이 끊겨 받은 데서부터 다시 받아요 ({rounds}/{MAX_RESUME_ROUNDS - 1}).")
                time.sleep(RESUME_ROUND_PAUSE)
        if info is None:
            raise RuntimeError("영상을 받지 못했어요.")
        downloads = info.get("requested_downloads") or []
        src = Path(downloads[0]["filepath"]) if downloads and downloads[0].get("filepath") else None
        if src is None or not src.exists():
            files = [p for p in Path(tmp).iterdir()
                     if p.is_file() and p.name != _LOCK_NAME and not p.name.endswith(".part")]
            if not files:
                raise RuntimeError("받은 파일을 찾지 못했어요.")
            src = max(files, key=lambda p: p.stat().st_size)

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
        move_into_place(src, dest.with_name(dest.name + ".part"), dest)
    return dest, info


# ---------------------------------------------------------------------------
# Nightingale과 주고받기 (JSON 줄)
# ---------------------------------------------------------------------------


def emit(obj: dict, stream: TextIO | None = None) -> None:
    """JSON 한 줄을 UTF-8로 씁니다. 콘솔 인코딩(cp949 등)과 상관없이 항상 UTF-8입니다."""
    target = stream if stream is not None else sys.stdout
    target.flush()
    # 유튜브 제목에 짝 잃은 서로게이트(이모지 반쪽)가 있으면 UTF-8로 못 바꿔 결과 전체를 잃어요: '?'로.
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8", "replace") + b"\n"
    target.buffer.write(data)
    target.buffer.flush()


# 끊김·시간 초과처럼 다시 하면 될 수 있는 오류 (윈도우·리눅스·yt-dlp 문구).
_NETWORK_NEEDLES = (
    "getaddrinfo", "timed out", "timeout", "connection", "network is unreachable", "name resolution",
    "failed to resolve", "nodename nor servname", "temporary failure", "no route to host",
    "remote end closed", "incompleteread", "incomplete read", "eof occurred", "unexpected eof",
    "did not get any data blocks", "giving up after", "winerror 10051", "winerror 10053",
    "winerror 10054", "winerror 10060", "winerror 10065", "unable to download api page",
    "http error 500", "http error 502", "http error 503", "http error 504", "service unavailable",
    "bad gateway", "gateway time",
)

_ERROR_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("rate_limited", ("try again later", "too many requests", "http error 429", "not a bot")),
    ("age_restricted", ("confirm your age", "age-restricted", "age restricted", "inappropriate for some users")),
    ("geo_blocked", ("in your country", "geo restriction", "geo-restricted", "geoblocked")),
    # 서버 쪽 잠깐 오류('503 Service Unavailable')가 '삭제된 영상'으로 읽히지 않게 먼저 봐요.
    ("network", ("service unavailable", "http error 50", "temporarily unavailable")),
    ("unavailable", ("unavailable", "removed", "private video", "terminated", "does not exist")),
    ("network", _NETWORK_NEEDLES),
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
# TJ 영상으로 가사 타이밍 (분석기가 화면 가사의 색 바뀜을 읽어 단어 시간을 정함)
#   song_finder.py tj --title T --artist A [--duration SECS] --out PATH [--ffmpeg PATH]
# ---------------------------------------------------------------------------

# 화면 가사만 읽으면 돼서 작게 받습니다 (360p 우선, 최대 480p, 소리 포함).
# 분석기는 가로 640px로 읽으니 360p(640x360)면 충분하고, 차 안 Wi-Fi에서도 금방 받아요.
# 480p 이하가 없는 영상(드물게 고화질만 있는 업로드)은 720p까지 받습니다. 그보다 크면
# 읽는 데 오래 걸리니 받지 않고 AI 정렬에 맡깁니다.
TJ_TIMING_FORMAT = {
    "format": "bv*[height<=480]+ba/b[height<=480]/bv*[height<=720]+ba/b[height<=720]",
    "format_sort": ["res:360", "vcodec:h264", "acodec:aac"],
    "merge_output_format": "mp4",
}

# 이 낱말이 괄호 안에 있으면 곡 이름의 다른 표기가 아니라 덧붙인 정보입니다.
_TJ_EXTRA_WORDS = ("feat", "ft", "featuring", "prod", "with", "from", "ost", "ver", "version", "remaster",
                   "remastered", "live", "inst", "mr", "melody", "key", "shorts", "remix", "acoustic",
                   "edit", "라이브", "멜로디", "남자키", "여자키", "리믹스", "어쿠스틱", "드라마", "영화")
# 원곡과 다른 판: 검색한 제목에 없으면 감점합니다 (평범한 판이 있으면 그쪽을 고르게).
_TJ_VARIANT_WORDS = ("live", "라이브", "mr", "멜로디", "melody", "남자키", "여자키", "key", "remix",
                     "리믹스", "acoustic", "어쿠스틱", "inst", "ver.", "version")
_TJ_REJECT_WORDS = ("shorts", "#shorts", "미리듣기", "preview", "teaser", "티저")
# 'Defeat the Night'의 'feat '처럼 낱말 속에서는 떼지 않아요 (한글에 붙은 '에잇feat.'은 떼요).
_FEAT_TAIL_RE = re.compile(r"\s*(?:\(|\[)?\s*(?<![a-z0-9])(?:feat\.?|ft\.|featuring|prod\.?\s*by|prod\.)\s.*$", re.I)
_ARTIST_SPLIT_RE = re.compile(r"\s*(?:,|&|/|\+|\s[x×]\s|\sand\s|\s그리고\s|·)\s*", re.I)

TJ_MIN_ARTIST = 0.7


def _is_extra_tag(inner: str) -> bool:
    low = unicodedata.normalize("NFKC", inner).lower()
    return any(_has_word(low, w) for w in _TJ_EXTRA_WORDS)


def _scripts(text: str) -> set[str]:
    """글자 종류: 'hangul', 'latin', 'kana', 'han'. 숫자·기호는 세지 않습니다."""
    out: set[str] = set()
    for ch in unicodedata.normalize("NFKC", text or ""):
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7A3 or 0x1100 <= o <= 0x11FF or 0x3130 <= o <= 0x318F:
            out.add("hangul")
        elif ch.isascii() and ch.isalpha():
            out.add("latin")
        elif 0x3040 <= o <= 0x30FF:
            out.add("kana")
        elif 0x4E00 <= o <= 0x9FFF:
            out.add("han")
        elif ch.isalpha():
            out.add("other")
    return out


def _canon(text: str) -> str:
    """비교용 표기: 대소문자·띄어쓰기·문장부호·전각/반각 차이를 없앱니다 ('&'는 'and')."""
    t = unicodedata.normalize("NFKC", text or "").lower()
    t = re.sub(r"\s*&\s*", " and ", t)
    # 'ROSÉ' ↔ 'ROSE', 'Beyoncé' ↔ 'Beyonce': TJ는 악센트를 빼고 적어요.
    # (NFD로 나눈 한글 자모는 NFC로 다시 붙어요.)
    # 일본어 탁점·반탁점(が의 ゛)은 악센트가 아니라 다른 글자라서 남겨요.
    t = unicodedata.normalize("NFC", "".join(
        ch for ch in unicodedata.normalize("NFD", t)
        if unicodedata.category(ch) != "Mn" or ch in "\u3099\u309a"))
    return normalize(t)


def tj_variants(text: str) -> set[str]:
    """한 이름의 비교용 표기들: '좋은날(Good Day)' → {'좋은날goodday', '좋은날', 'goodday'}.

    덧붙인 괄호((Feat. X), (Live), (MR) …)는 빼고, 이름의 다른 표기인 괄호는 따로 넣습니다.
    괄호가 다른 표기로 인정되는 건 괄호 안과 밖의 글자 종류가 다를 때(한글 ↔ 영문)뿐입니다.
    'Love (Me)'나 '봄날 (2)'처럼 같은 글자 종류의 괄호는 이름의 일부라서 통째로만 비교해요.
    """
    t = unicodedata.normalize("NFKC", text or "").lower()
    out: set[str] = set()
    # 덧붙인 괄호를 먼저 빼요: '에잇(Prod.&Feat. SUGA of BTS)'의 'Feat.'부터 지우면 '에잇(Prod.&'가 남아요.
    kept = BRACKET_RE.sub(lambda m: " " if _is_extra_tag(m.group(1)) else m.group(0), t)
    kept = _FEAT_TAIL_RE.sub("", kept)
    kept = _strip_tj_trail(kept.strip())
    out.add(_canon(kept))
    inners = [m.group(1) for m in BRACKET_RE.finditer(kept)]
    outside = BRACKET_RE.sub(" ", kept)
    if inners:
        outside_scripts = _scripts(outside)
        alt = [inner for inner in inners if _scripts(inner) and _scripts(inner) != outside_scripts]
        if alt and len(alt) == len(inners):
            out.add(_canon(outside))
            for inner in alt:
                out.add(_canon(inner))
    out.discard("")
    return out


def title_matches(query: str, cand: str) -> bool:
    """제목이 같은 곡인지: 표기 하나가 통째로 같아야 합니다.

    띄어쓰기·문장부호·대소문자·전각/반각 차이와 TJ 표시((MR), (Inst.), 키·판 표시,
    피처링)는 무시하지만, 앞부분만 같은 제목('Love' ↔ 'Love Me', '봄날' ↔ '봄날2',
    '사랑해' ↔ '사랑해요')은 다른 곡으로 봅니다.
    """
    return bool(tj_variants(query) & tj_variants(cand))


def tj_artist_variants(text: str) -> set[str]:
    """가수 이름 표기들. 여러 명이면 한 명씩도 넣습니다 ('아이유, 박명수' → 둘 다)."""
    t = unicodedata.normalize("NFKC", text or "")
    t = _FEAT_TAIL_RE.sub("", t)
    out = tj_variants(t)
    for part in _ARTIST_SPLIT_RE.split(t):
        out |= tj_variants(part)
    out.discard("")
    return out


def name_similarity(query: set[str], cand: set[str]) -> float:
    """1.0 같은 표기가 있음, 0.8 한쪽이 다른 쪽을 대부분 포함, 0.7 철자가 거의 같음, 0 다름."""
    if not query or not cand:
        return 0.0
    if query & cand:
        return 1.0
    from difflib import SequenceMatcher

    best = 0.0
    for q in query:
        for c in cand:
            short, long_ = (q, c) if len(q) <= len(c) else (c, q)
            if len(short) >= 2 and short in long_ and len(short) / len(long_) >= 0.6:
                best = max(best, 0.8)
            elif min(len(q), len(c)) >= 4 and SequenceMatcher(None, q, c).ratio() >= 0.88:
                best = max(best, 0.7)
    return best


@dataclass
class TjMatch:
    candidate: Candidate
    score: float
    title_sim: float
    artist_sim: float
    notes: list[str] = field(default_factory=list)
    # 이 영상의 가수 이름 표기들 (영상끼리 같은 가수인지 볼 때 씀)
    artists: frozenset[str] = frozenset()


def _words_in(text: str, words: tuple[str, ...]) -> list[str]:
    low = unicodedata.normalize("NFKC", text or "").lower()
    return [w for w in words if _has_word(low, w)]


# 가수를 확인하지 못한 영상(한쪽은 한글, 다른 쪽은 영문 이름만 있어서 비교할 수 없을 때)은
# 제목이 통째로 같고 길이가 이만큼 안에 들 때만 받습니다.
TJ_UNCONFIRMED_MAX_DIFF = 20.0


def _artist_from_unsplit(c_title: str, q_artists: set[str]) -> tuple[str, str]:
    """'좋은날 (아이유)'처럼 '곡 - 가수'로 나뉘지 않은 제목에서 괄호 속 가수를 떼어 냅니다."""
    for m in BRACKET_RE.finditer(c_title):
        if _canon(m.group(1)) in q_artists:
            rest = (c_title[:m.start()] + " " + c_title[m.end():]).strip()
            return m.group(1).strip(), re.sub(r"\s{2,}", " ", rest)
    return "", c_title


def judge_tj_candidate(cand: Candidate, title: str, artist: str, duration: float | None) -> TjMatch | None:
    """이 TJ 영상이 찾는 곡이 맞으면 점수와 함께, 확실하지 않으면 None.

    제목은 통째로 같아야 합니다(title_matches). 가수는 이름 표기 하나가 같으면 확인된 것이고,
    'IU' ↔ '아이유'처럼 양쪽이 서로 다른 글자로만 적혀 있어 비교할 수 없으면 길이가 가까울 때만
    'artist_unconfirmed'로 받습니다. 같은 글자 종류인데 다르면 다른 가수입니다.
    """
    if "live_stream" in cand.notes or "too_short" in cand.notes:
        return None
    if _words_in(cand.title, _TJ_REJECT_WORDS):
        return None
    c_artist, c_title = (cand.artist, cand.song_title) if (cand.artist or cand.song_title) else karaoke_meta(cand.title)
    q_title = strip_tags(title)
    q_artists = tj_artist_variants(artist)
    notes: list[str] = []
    if not c_artist and q_artists:
        c_artist, c_title = _artist_from_unsplit(c_title, q_artists)
        if c_artist:
            notes.append("artist_in_title")
    if not title_matches(q_title, c_title):
        return None
    title_sim = 1.0

    diff = abs(float(cand.duration) - float(duration)) if duration and cand.duration else None
    if q_artists:
        artist_sim = name_similarity(q_artists, tj_artist_variants(c_artist)) if c_artist else 0.0
        if artist_sim < TJ_MIN_ARTIST:
            q_scripts, c_scripts = _scripts(artist), _scripts(c_artist)
            # 한쪽이 '아이유(IU)'처럼 두 표기를 다 가졌다면 비교할 수 있었는데 다른 것이니 다른 가수.
            if (c_scripts and q_scripts and not (q_scripts & c_scripts)
                    and diff is not None and diff <= TJ_UNCONFIRMED_MAX_DIFF):
                artist_sim = 0.0
                notes.append("artist_unconfirmed")
            else:
                return None
    else:
        # 가수를 모르면 제목만 믿습니다 (이미 통째로 같음). 같은 제목의 다른 가수 곡일 수 있어
        # 길이를 알면, 가수를 확인하지 못한 영상처럼 길이가 가까워야 받아요.
        if diff is not None and diff > TJ_UNCONFIRMED_MAX_DIFF:
            return None
        artist_sim = 0.0
        notes.append("no_artist")

    score = 40 * title_sim + 30 * artist_sim + 0.2 * cand.score
    asked = unicodedata.normalize("NFKC", f"{title} {artist}").lower()
    for w in _words_in(cand.title, _TJ_VARIANT_WORDS):
        if not _has_word(asked, w):
            score -= 20
            notes.append(f"variant:{w}")
    if diff is not None:
        # TJ 영상은 시작 안내·끝맺음이 달라 길이가 조금 달라요. 너무 다르면 다른 곡(판)입니다.
        if diff > max(45.0, 0.3 * float(duration)):
            return None
        score -= diff / 5.0
    return TjMatch(cand, round(score, 1), title_sim, artist_sim, notes, frozenset(tj_artist_variants(c_artist)))


def _artist_groups(names: list[frozenset[str]]) -> int:
    """서로 다른 가수가 몇 명인지. 표기 하나라도 같으면('아이유' ↔ '아이유(IU)') 같은 가수예요.
    가수를 모르는 영상(빈 표기)은 따로 셉니다."""
    groups: list[set[str]] = []
    for name in names:
        hits = [g for g in groups if g & name]
        groups = [g for g in groups if not g & name] + [set(name).union(*hits)]
    return len(groups)


def is_unknown_artist(artist: str) -> bool:
    """태그에 가수가 없을 때 앱이 넣는 이름('Unknown Artist')이나 빈 값인지 (lyrics_search.rs와 같은 목록).
    이걸 가수로 믿으면 'NewJeans'처럼 영문 가수의 곡은 '다른 가수'로 빠지고 검색어도 흐려져요."""
    return _canon(artist) in ("", "unknownartist", "unknown", "알수없음")


def pick_tj_match(cands: list[Candidate], title: str, artist: str, duration: float | None) -> TjMatch | None:
    if is_unknown_artist(artist):
        artist = ""
    matches = [m for m in (judge_tj_candidate(c, title, artist, duration) for c in cands if c.id) if m is not None]
    if not matches:
        return None
    if not tj_artist_variants(artist):
        # 가수를 모르면 제목만 보는데, 같은 제목을 다른 가수가 불렀다면('봄날' 방탄소년단 ↔ 김연자)
        # 어느 쪽인지 알 수 없어요. 다른 곡의 타이밍이 그럴듯하게 들어가느니 AI 정렬에 맡겨요.
        if _artist_groups([m.artists for m in matches]) > 1:
            return None
        return max(matches, key=lambda m: m.score)
    confirmed = [m for m in matches if "artist_unconfirmed" not in m.notes]
    if confirmed:
        # 'IU'로 찾을 때 '아이유(IU)' 영상으로 가수가 확인되면, 같은 가수의 '아이유'만 적힌
        # 영상도 확인된 것으로 봐요. 그러지 않으면 확인된 쪽이 라이브·MR 판뿐일 때 원곡 판을 두고
        # 그 판을 골라요.
        known = frozenset().union(*(m.artists for m in confirmed))
        for m in matches:
            if "artist_unconfirmed" in m.notes and m.artists & known:
                confirmed.append(TjMatch(m.candidate, round(m.score + 30 * (1.0 - m.artist_sim), 1),
                                         m.title_sim, 1.0,
                                         [n for n in m.notes if n != "artist_unconfirmed"] + ["artist_via_other_video"],
                                         m.artists))
        return max(confirmed, key=lambda m: m.score)
    # 가수를 확인하지 못한 영상뿐이면, 그 가수가 한 명일 때만 고릅니다
    # (같은 제목을 다른 가수 둘이 불렀다면 어느 쪽인지 알 수 없어요).
    if _artist_groups([m.artists for m in matches]) > 1:
        return None
    return max(matches, key=lambda m: m.score)


def find_tj_video(title: str, artist: str, duration: float | None, tools: Tools,
                  log: Callable[[str], None],
                  search: Callable[[str, Tools, Callable[[str], None]], list[Candidate]] | None = None,
                  ) -> TjMatch | None:
    """TJ노래방 채널에서 곡을 찾습니다. '제목 가수'로 먼저, 없으면 제목만으로 한 번 더.
    그래도 없으면 찾은 영상들을 제목과 가수를 바꿔서 봐요: '눈물샤워 - 배치기'처럼 제목이
    앞에 온 영상에서 받은 곡은 이름이 뒤바뀌어 있어요. 이때는 두 이름이 다 같아야 합니다.

    못 찾았는데 그 사이 검색 하나가 연결 문제(끊김·시간 초과·유튜브의 일시 차단)로
    실패했다면 None 대신 그 오류를 올려요: None은 앱이 'TJ 영상 없음'으로 기억해
    다시 찾지 않으니, 차 안의 약한 Wi-Fi 한 번이 그렇게 정하면 안 돼요."""
    if is_unknown_artist(artist):
        artist = ""
    failures: list[Exception] = []
    if search is None:
        def search(query: str, tools: Tools, log: Callable[[str], None]) -> list[Candidate]:
            return search_karaoke(query, tools, log, failures)
    q_title = strip_tags(title).strip()
    queries = [f"{q_title} {artist}".strip()]
    if artist.strip():
        queries.append(q_title)
    found: list[Candidate] = []
    for query in queries:
        cands = search(query, tools, log)
        match = pick_tj_match(cands, title, artist, duration)
        if match is not None:
            return match
        found += cands
    if artist.strip():
        match = pick_tj_match(found, artist, title, duration)
        if match is not None and match.artist_sim == 1.0:
            return match
    passing = [e for e in failures if classify_error(str(e), "search_failed") in ("network", "rate_limited")]
    if passing:
        raise passing[-1]
    return None


def download_tj_video(url: str, out: Path, tools: Tools, log: Callable[[str], None],
                      progress: Callable[[float | None], None]) -> dict:
    """TJ 영상을 작게 받아 out에 저장합니다. 다 받은 뒤에만 이름을 바꿔서 반쪽 파일이 남지 않아요."""
    from yt_dlp import YoutubeDL

    out.parent.mkdir(parents=True, exist_ok=True)
    finished = [0.0]

    def hook(d: dict) -> None:
        share = part_share(d.get("info_dict") or {}, True)
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            if total:
                done = d.get("downloaded_bytes") or 0
                progress(min(100.0, (finished[0] + share * min(1.0, done / total)) * 100))
        elif d.get("status") == "finished":
            finished[0] += share

    # 마감 시간(180초)이나 취소로 강제 종료되면 정리 코드가 돌지 않아요: 일반 받기와
    # 같은 이름 형식을 써서 다음 받기 때 sweep_stale_fetch_dirs가 지우게 합니다.
    try:
        sweep_stale_fetch_dirs()
    except Exception:
        pass
    with tempfile.TemporaryDirectory(prefix=FETCH_TEMP_PREFIX, ignore_cleanup_errors=True) as tmp:
        opts = ydl_base_opts(tools, log) | TJ_TIMING_FORMAT | {
            "outtmpl": {"default": str(Path(tmp) / "%(id)s.%(ext)s")},
            "progress_hooks": [hook],
            "overwrites": True,
        }
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
        if info is None:
            raise RuntimeError("영상을 받지 못했어요.")
        downloads = info.get("requested_downloads") or []
        src = Path(downloads[0]["filepath"]) if downloads and downloads[0].get("filepath") else None
        if src is None or not src.exists():
            files = [p for p in Path(tmp).iterdir() if p.is_file() and not p.name.endswith(".part")]
            if not files:
                raise RuntimeError("받은 파일을 찾지 못했어요.")
            src = max(files, key=lambda p: p.stat().st_size)
        if src.stat().st_size == 0:
            raise RuntimeError("받은 파일이 비어 있어요.")
        move_into_place(src, out.with_name(out.name + ".part"), out)
    return info


def cmd_tj(args: argparse.Namespace) -> int:
    tools = Tools(args.ffmpeg or None, find_deno())
    title = (args.title or "").strip()
    artist = (args.artist or "").strip()
    if not title:
        emit({"event": "error", "code": "tj_not_found", "message": "no title to look up"})
        return 1
    duration = args.duration if args.duration and args.duration > 0 else None
    try:
        match = find_tj_video(title, artist, duration, tools, _stderr_log)
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        emit({"event": "error", "code": classify_error(message, "search_failed"), "message": message})
        return 1
    if match is None:
        emit({"event": "error", "code": "tj_not_found",
              "message": f"no TJ karaoke video matches {title!r} by {artist!r}"})
        return 1
    cand = match.candidate
    _stderr_log(f"[song_finder] TJ match: {cand.title} ({cand.id}) score={match.score} "
                f"title={match.title_sim} artist={match.artist_sim} {' '.join(match.notes)}")
    last = [-10.0]

    def on_progress(pct: float | None) -> None:
        if pct is not None and abs(pct - last[0]) < 1.0 and pct < 100.0:
            return
        if pct is not None:
            last[0] = pct
        emit({"event": "progress", "stage": "downloading", "percent": pct})

    url = f"https://www.youtube.com/watch?v={cand.id}"
    try:
        download_tj_video(url, Path(args.out), tools, _stderr_log, on_progress)
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        emit({"event": "error", "code": classify_error(message, "download_failed"), "message": message})
        return 1
    c_artist, c_title = karaoke_meta(cand.title)
    emit({
        "event": "done",
        "path": str(Path(args.out)),
        "videoId": cand.id,
        "title": c_title,
        "artist": c_artist,
        "duration": float(cand.duration) if cand.duration else None,
        "score": match.score,
    })
    return 0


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


SEARCH_RETRY_PAUSE = 3.0


def with_network_retry(work: Callable[[], list], log: Callable[[str], None],
                       pause: float | None = None) -> list:
    """work를 하고, 연결 오류(끊김·시간 초과)로 실패하면 잠깐 쉬었다 한 번만 더 해요.

    유튜브가 막은 경우(rate_limited)는 다시 하면 더 오래 막히니 바로 실패해요."""
    try:
        return work()
    except Exception as exc:
        if classify_error(str(exc)) != "network":
            raise
        log(f"[song_finder] network error, retrying once: {exc}")
    time.sleep(SEARCH_RETRY_PAUSE if pause is None else pause)
    return work()


def cmd_search(args: argparse.Namespace) -> int:
    tools = Tools(None, find_deno())
    if args.mode == "karaoke":
        cands = with_network_retry(lambda: search_karaoke(args.query, tools, _stderr_log), _stderr_log)
    else:
        cands = with_network_retry(
            lambda: search_youtube(args.query, args.mode == "video", tools, _stderr_log, args.duration or None),
            _stderr_log)
    if not cands:
        emit({"event": "error", "code": "no_results", "message": f"no results for {args.query!r}"})
        return 1
    emit({"event": "result", "candidates": [_candidate_json(c) for c in cands]})
    return 0


HEARTBEAT_SECONDS = 15.0


def cmd_download(args: argparse.Namespace) -> int:
    tools = Tools(args.ffmpeg or None, find_deno())
    last: list[float] = [-10.0]
    last_emit = [0.0]

    def on_progress(pct: float | None, label: str) -> None:
        stage = "converting" if label == "변환 중" else "downloading"
        now = time.monotonic()
        # 1% 단위로만 알려서 줄 수를 줄입니다. 아주 느릴 때도 받는 중이라는 걸
        # Nightingale이 알도록 (멈춤 감지) HEARTBEAT_SECONDS마다는 알려요.
        if (pct is not None and stage == "downloading" and abs(pct - last[0]) < 1.0 and pct < 100.0
                and now - last_emit[0] < HEARTBEAT_SECONDS):
            return
        if pct is not None:
            last[0] = pct
        last_emit[0] = now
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
    # 곡 길이(초)를 알면(예: LRCLIB) 그 길이의 녹음을 앞으로. 없으면 결과에서 추정해요.
    search.add_argument("--duration", type=float, default=0.0)
    download = sub.add_parser("download")
    download.add_argument("--url", required=True)
    download.add_argument("--mode", choices=MODES, default="audio")
    download.add_argument("--folder", required=True)
    download.add_argument("--ffmpeg", default="")
    recognize = sub.add_parser("recognize")
    recognize.add_argument("--pcm", required=True)
    recognize.add_argument("--rate", type=int, default=16000)
    tj = sub.add_parser("tj")
    tj.add_argument("--title", required=True)
    tj.add_argument("--artist", default="")
    tj.add_argument("--duration", type=float, default=0.0)
    tj.add_argument("--out", required=True)
    tj.add_argument("--ffmpeg", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handlers = {"search": cmd_search, "download": cmd_download, "recognize": cmd_recognize, "tj": cmd_tj}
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
