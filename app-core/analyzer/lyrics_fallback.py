"""Internet lyrics for a song the app found none for, checked against the vocals.

The app looks lyrics up on LRCLIB/NetEase before analysis. When it finds
nothing (tags such as "IM CHANG JUNG | K-pop", a title and artist swapped,
an entry only NetEase lists under another name), the song used to be
transcribed by speech recognition alone, which hallucinates on choruses and
leaves whole sections without lyrics.

Here the search is tried again more widely: name variants from the library
title/artist, the file's own tags and the file name, swapped title/artist,
both sites. Each result is then compared (대조) with what speech recognition
heard in the vocals, and only a result that really holds the sung words is
used: its lyrics are saved as the song's ``<hash>_lyrics.json`` and aligned.
When none matches, the speech-recognition transcript is kept, as before.

Nothing here raises: every failure ends in that transcript.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib

LOG_PREFIX = "[nightingale:LOG] [lyrics-fallback]"
USER_AGENT = "Nightingale/1.0 (lyrics fallback)"
HTTP_TIMEOUT = 8.0
# The internet may be a phone hotspot that drops out: one song's requests take
# SEARCH_BUDGET seconds at most in all, and a reply over MAX_REPLY_BYTES is
# refused.
SEARCH_BUDGET = 30.0
MAX_REPLY_BYTES = 1_000_000
MAX_QUERIES = 14
# A result this much longer or shorter than the file is another cut of the
# song at best; one up to MAX_OTHER_CUT_DELTA off is kept only on a strong
# name match, without its line timings, and must match more of the sung words.
MAX_DURATION_DELTA = 15.0
MAX_OTHER_CUT_DELTA = 150.0
# Share of the sung text's character bigrams that must appear in a result's
# lyrics for it to count as this song. Measured on Korean songs: the song's
# own lyrics 0.54-1.00 (even with a hallucinated chorus), another song of the
# same title or artist 0.02-0.25. Only Hangul, kana and Han bigrams count:
# unrelated English lyrics share 0.57-0.79 of their letter pairs.
MIN_COVERAGE = 0.40
MIN_COVERAGE_OTHER_CUT = 0.60
# Coverage of fewer distinct sung bigrams than this is no evidence: "사랑해
# 사랑해" is in many songs. With too little heard to compare, an exact name
# and length match is trusted.
MIN_HEARD_BIGRAMS = 20
# Less heard than this (normalized characters) is too little to tell the song
# by its words: only an exact name and length match is used then.
FEW_HEARD_CHARS = 40
TRUSTED_DURATION_DELTA = 4.0


def log(msg: str) -> None:
    print(f"{LOG_PREFIX} {msg}", flush=True)


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

# Words that name the upload, not the song. Latin ones count as whole words
# only, Hangul ones when not part of a longer word ("가사리" holds no "가사").
_JUNK_LATIN = [
    r"official\s*(?:music\s*)?(?:video|audio|mv|m/v|lyric\s*video|visualizer)?",
    r"lyrics?\s*video", r"lyrics?", r"m\s*/\s*v", r"mv", r"music\s*video", r"video", r"audio",
    r"hd", r"hq", r"4k", r"1080p", r"live", r"k-?pop", r"mr", r"inst\.?", r"instrumental",
    r"full\s*ver(?:sion)?\.?", r"cover", r"topic", r"vevo",
]
_JUNK_HANGUL = [
    r"가사\s*포함", r"가사", r"자막", r"라이브", r"노래방", r"반주", r"풀버전", r"고음질", r"음원", r"듣기", r"커버",
]
_JUNK_RE = re.compile(
    r"\b(?:" + "|".join(_JUNK_LATIN) + r")(?!\w)"
    + r"|(?<![가-힣])(?:" + "|".join(_JUNK_HANGUL) + r")(?![가-힣])",
    re.IGNORECASE,
)
_FEAT_RE = re.compile(r"[\(\[]?\s*\b(?:feat\.?|ft\.?|featuring)\s+[^\)\]]*[\)\]]?", re.IGNORECASE)
_SPLIT_RE = re.compile(r"\s*(?:[|/｜／·•]|\s-\s|\s–\s|\s—\s)\s*")
_BRACKET_RE = re.compile(r"[\(\[\{（【「『<]([^\)\]\}）】」』>]*)[\)\]\}）】」』>]")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[\W_]+", "", text)


def _bigrams(text: str) -> set[str]:
    return {text[i:i + 2] for i in range(len(text) - 1)}


_CJK_RUN_RE = re.compile(
    "[\u1100-\u11ff\u3005-\u3007\u3040-\u30ff\u3130-\u318f"
    "\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]+"
)


def _cjk_bigrams(text: str) -> set[str]:
    """Bigrams inside runs of Hangul, kana or Han characters of ``text``."""
    return {b for run in _CJK_RUN_RE.findall(normalize(text)) for b in _bigrams(run)}


def _tidy(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    text = re.sub(r"[\"'“”‘’`#~!?？！]+", " ", text)
    return re.sub(r"\s+", " ", text).strip(" -_.,:;|/")


def _strip_junk(text: str) -> str:
    text = _FEAT_RE.sub(" ", text)
    text = _JUNK_RE.sub(" ", text)
    text = re.sub(r"[\(\[\{（【「『<]\s*[\)\]\}）】」』>]", " ", text)
    return _tidy(text)


def name_variants(raw: str) -> list[str]:
    """Plausible names in a messy title/artist tag, best first; the name as
    written comes second, or alone when it is all junk ("Topic").

    "꿈꾸던 어른이 되었나요? / Lyrics / 가사" -> ["꿈꾸던 어른이 되었나요",
    "꿈꾸던 어른이 되었나요 / Lyrics / 가사"]; "Mr. Chu" -> ["Chu", "Mr. Chu"];
    "Good Day (좋은 날)" -> ["Good Day (좋은 날)", "Good Day", "좋은 날"].
    """
    out: list[str] = []

    def add(s: str, clean: bool = True) -> None:
        if clean:
            s = _strip_junk(s)
        if s and normalize(s) and s.lower() not in (o.lower() for o in out):
            out.append(s)

    raw = unicodedata.normalize("NFKC", raw or "")
    pieces = [p for p in _SPLIT_RE.split(raw) if _strip_junk(p)]
    add(" ".join(_strip_junk(p) for p in pieces))
    add(_tidy(raw), clean=False)
    for piece in pieces:
        add(piece)
        add(_BRACKET_RE.sub(" ", piece))
        for inner in _BRACKET_RE.findall(piece):
            add(inner)
    return out


def _name_match(a: str, b: str) -> float:
    """1.0 when one name contains the other, else their bigram overlap."""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na in nb or nb in na:
        return 1.0
    ba, bb = _bigrams(na), _bigrams(nb)
    if not ba or not bb:
        return 0.0
    return len(ba & bb) / min(len(ba), len(bb))


def _extend(out: list[str], names: list[str]) -> None:
    for n in names:
        if n.lower() not in (o.lower() for o in out):
            out.append(n)


# ---------------------------------------------------------------------------
# File facts
# ---------------------------------------------------------------------------

def read_tags(audio_path: str) -> tuple[dict, float | None]:
    """(lower-case tags, duration in seconds) of the file, via ffmpeg."""
    ff = os.environ.get("FFMPEG_PATH", "ffmpeg")
    flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
    try:
        res = subprocess.run(
            [ff, "-hide_banner", "-i", audio_path, "-f", "ffmetadata", "-"],
            capture_output=True, timeout=30, creationflags=flags,
        )
    except Exception as e:
        log(f"ffmpeg failed: {e}")
        return {}, None
    tags: dict[str, str] = {}
    for line in res.stdout.decode("utf-8", "replace").splitlines():
        if "=" in line and not line.startswith(";"):
            k, v = line.split("=", 1)
            tags.setdefault(k.strip().lower(), v.replace("\\", "").strip())
    duration = None
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res.stderr.decode("utf-8", "replace"))
    if m:
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return tags, duration


def search_terms(audio_path: str, tags: dict, title: str = "", artist: str = "") -> tuple[list[str], list[str]]:
    """(title variants, artist variants) from the library, tags and file name."""
    titles: list[str] = []
    artists: list[str] = []
    _extend(titles, name_variants(title))
    _extend(artists, name_variants(artist))
    _extend(titles, name_variants(tags.get("title", "")))
    _extend(artists, name_variants(tags.get("artist", "") or tags.get("album_artist", "")))
    stem = os.path.splitext(os.path.basename(audio_path))[0]
    parts = re.split(r"\s+-\s+", stem, maxsplit=1)
    if len(parts) == 2:  # "Artist - Title ..."
        _extend(artists, name_variants(parts[0]))
        _extend(titles, name_variants(parts[1]))
    else:
        _extend(titles, name_variants(stem))
    # A content hash is no name (remote songs are cached under one).
    titles = [t for t in titles if not re.fullmatch(r"[0-9a-f]{16,}", t)]
    artists = [a for a in artists if normalize(a) not in ("unknownartist", "unknown", "알수없음")]
    return titles, artists


# ---------------------------------------------------------------------------
# Online sources
# ---------------------------------------------------------------------------

_clock = time.monotonic


def _http(url: str, data: bytes | None = None, headers: dict | None = None, timeout: float = HTTP_TIMEOUT):
    """The JSON reply; ValueError when it is over MAX_REPLY_BYTES, sent or unzipped."""
    h = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read(MAX_REPLY_BYTES + 1)
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip" and len(body) <= MAX_REPLY_BYTES:
            body = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(body, MAX_REPLY_BYTES + 1)
    if len(body) > MAX_REPLY_BYTES:
        raise ValueError(f"reply over {MAX_REPLY_BYTES} bytes")
    return json.loads(body.decode("utf-8", "replace"))


class _Sites:
    """One song's requests: SEARCH_BUDGET seconds in all, and none after the
    first one that got no answer (offline, or the hotspot dropped)."""

    def __init__(self) -> None:
        self.deadline = _clock() + SEARCH_BUDGET
        self.stopped = False

    def ask(self, what: str, parse, url: str, data: bytes | None = None, headers: dict | None = None):
        """``parse`` of the JSON reply, or None when there is none."""
        if self.stopped:
            return None
        left = self.deadline - _clock()
        if left <= 0:
            self.stopped = True
            log(f"{SEARCH_BUDGET:.0f} s spent; no more requests for this song")
            return None
        try:
            return parse(_http(url, data, headers, timeout=min(HTTP_TIMEOUT, left)))
        except urllib.error.HTTPError as e:
            log(f"{what} failed: {e}")
        except OSError as e:
            self.stopped = True
            log(f"{what} failed: {e}; no more requests for this song")
        except Exception as e:
            log(f"{what} failed: {e!r}")
        return None


def _lrclib_results(res) -> list[dict]:
    out = []
    for r in res if isinstance(res, list) else []:
        if r.get("instrumental"):
            continue
        out.append({
            "source": "LRCLIB", "id": r.get("id"),
            "title": r.get("trackName") or "", "artist": r.get("artistName") or "",
            "duration": r.get("duration"),
            "synced": r.get("syncedLyrics") or "", "plain": r.get("plainLyrics") or "",
        })
    return out


def _lrclib(sites: _Sites, params: dict) -> list[dict]:
    return sites.ask(f"LRCLIB {params}", _lrclib_results,
                     "https://lrclib.net/api/search?" + urllib.parse.urlencode(params)) or []


def _netease_songs(res) -> list[dict]:
    # An encrypted reply holds a string here: no results.
    result = res.get("result") if isinstance(res, dict) else None
    songs = result.get("songs") if isinstance(result, dict) else None
    out = []
    for s in songs if isinstance(songs, list) else []:
        dur = s.get("duration")
        out.append({
            "source": "NetEase", "id": s.get("id"),
            "title": s.get("name") or "",
            "artist": ", ".join(a.get("name", "") for a in s.get("artists") or []),
            "duration": dur / 1000.0 if dur else None,
            "synced": None, "plain": "",
        })
    return out


def _netease_search(sites: _Sites, query: str) -> list[dict]:
    body = urllib.parse.urlencode({"s": query, "type": 1, "limit": 10, "offset": 0}).encode()
    return sites.ask(f"NetEase search '{query}'", _netease_songs, "https://music.163.com/api/search/get",
                     body, {"Referer": "https://music.163.com"}) or []


def _netease_lyric(res) -> str:
    lrc = res.get("lrc") if isinstance(res, dict) else None
    lyric = lrc.get("lyric") if isinstance(lrc, dict) else None
    return lyric if isinstance(lyric, str) else ""


def _netease_lyrics(sites: _Sites, cand: dict) -> None:
    if cand.get("synced") is not None:
        return
    cand["synced"] = sites.ask(f"NetEase lyrics {cand['id']}", _netease_lyric,
                               f"https://music.163.com/api/song/lyric?id={cand['id']}&lv=1&kv=1&tv=-1",
                               headers={"Referer": "https://music.163.com"}) or ""


def _unique(queries: list) -> list:
    out = []
    for q in queries:
        if q not in out:
            out.append(q)
    return out


def find_candidates(titles: list[str], artists: list[str], duration: float | None) -> list[dict]:
    lrclib: list[dict] = []
    for t in titles[:4]:
        for a in artists[:3]:
            lrclib.append({"track_name": t, "artist_name": a})
    for t in titles[:3]:
        lrclib.append({"q": f"{artists[0]} {t}" if artists else t})
        lrclib.append({"track_name": t})
    # Title and artist swapped in the tags ("배치기" / "눈물샤워 (feat. 에일리)").
    for a in artists[:2]:
        lrclib.append({"track_name": a})
    netease: list[str] = []
    for t in titles[:2]:
        netease.append(f"{artists[0]} {t}" if artists else t)
        netease.append(t)
    for a in artists[:1]:
        for t in titles[:1]:
            netease.append(f"{t} {a}")
    # NetEase keeps its share of the requests however many names LRCLIB is asked.
    netease = _unique(netease)
    queries = ([("lrclib", q) for q in _unique(lrclib)][:max(MAX_QUERIES - len(netease), 0)]
               + [("netease", q) for q in netease])

    sites = _Sites()
    seen_c: set = set()
    cands: list[dict] = []
    for kind, q in queries[:MAX_QUERIES]:
        found = _lrclib(sites, q) if kind == "lrclib" else _netease_search(sites, q)
        for c in found:
            ck = (c["source"], c["id"])
            if ck not in seen_c:
                seen_c.add(ck)
                cands.append(c)

    names = titles + artists
    kept = []
    for c in cands:
        delta = abs(c["duration"] - duration) if duration and c.get("duration") else None
        c["delta"] = delta
        c["name_score"] = (max([_name_match(c["title"], n) for n in names] or [0.0])
                           + 0.5 * max([_name_match(c["artist"], n) for n in names] or [0.0]))
        c["other_cut"] = delta is not None and delta > MAX_DURATION_DELTA
        if c["other_cut"] and (delta > MAX_OTHER_CUT_DELTA or c["name_score"] < 1.4):
            continue
        kept.append(c)
    kept.sort(key=lambda c: (c["other_cut"], -c["name_score"],
                             c["delta"] if c["delta"] is not None else 99))
    kept = kept[:8]
    for c in kept:
        if c["source"] == "NetEase":
            _netease_lyrics(sites, c)
    log(f"{len(cands)} results, {len(kept)} kept: " + "; ".join(
        f"{c['source']} '{c['artist']} - {c['title']}' ({c['duration']}s)" for c in kept))
    return [c for c in kept if (c.get("synced") or c.get("plain"))]


# ---------------------------------------------------------------------------
# Lyrics text
# ---------------------------------------------------------------------------

_TS_RE = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")
# Word times in enhanced LRC: "[00:10.00]<00:10.00>바람이 <00:10.60>불어오는".
_WORD_TS_RE = re.compile(r"<\d+:\d+(?:[.:]\d+)?>")
_CREDIT_RE = re.compile(r"^\s*([^\s:：]{1,8})\s*[:：]")
# Whole-line labels: "[Verse 1]", "[머무르 "꿈꾸던 어른이 되었나요?" 가사]".
_LABEL_RE = re.compile(r"^\s*\[[^\]]*\]\s*$")


def _line_text(raw: str) -> str:
    """A synced line's text as the app's LRC parser shows it: word times
    dropped and the words between them joined by one space."""
    text = _TS_RE.sub("", raw)
    if _WORD_TS_RE.search(text):
        return " ".join(_WORD_TS_RE.sub(" ", text).split())
    return text.strip()


def _sung_lines(texts: list[str]) -> list[bool]:
    """Which of a song's lines are sung, and not credits or section labels.

    What is before a colon on two or more lines ("남: …", "여: …") tells who
    sings them. (Credits are listed once, and alignment drops the usual ones.)
    """
    keys = [m.group(1) if (m := _CREDIT_RE.match(text)) else None for text in texts]
    return [bool(text) and (key is None or keys.count(key) > 1) and not _LABEL_RE.match(text)
            for text, key in zip(texts, keys)]


def parse_lyrics(cand: dict, duration: float | None) -> tuple[list[str], list[dict] | None]:
    """(lines, line windows or None), in the shape of the app's lyrics file."""
    synced = cand.get("synced") or ""
    stamped: list[tuple[float, str]] = []
    for raw in synced.splitlines():
        stamps = _TS_RE.findall(raw)
        if not stamps:
            continue
        text = _line_text(raw)
        for mm, ss in stamps:
            stamped.append((int(mm) * 60 + float(ss.replace(":", ".")), text))
    stamped.sort(key=lambda x: x[0])
    if len(stamped) >= 4 and not cand.get("other_cut"):
        lines, windows = [], []
        sung = _sung_lines([text for _, text in stamped])
        for i, (t, text) in enumerate(stamped):
            if not sung[i]:
                continue
            # As the app's LRC parser: a line lasts until the next later stamp
            # (a romanized or translated line may share its own), the last 4 s.
            end = next((s for s, _ in stamped[i + 1:] if s > t), t + 4.0)
            if duration:
                end = min(end, duration)
            if end <= t:
                end = t + 0.5
            lines.append(text)
            windows.append({"start": round(t, 2), "end": round(end, 2)})
        if lines:
            return lines, windows
    plain = cand.get("plain") or "\n".join(_line_text(ln) for ln in synced.splitlines())
    texts = [ln.strip() for ln in plain.splitlines()]
    return [text for text, sung in zip(texts, _sung_lines(texts)) if sung], None


def coverage(sung: str, lyrics: str) -> float:
    """Share of the sung text's Hangul/kana/Han bigrams found in the lyrics."""
    bs, bl = _cjk_bigrams(sung), _cjk_bigrams(lyrics)
    if not bs:
        return 0.0
    return len(bs & bl) / len(bs)


def _needed_coverage(cand: dict) -> float:
    return MIN_COVERAGE_OTHER_CUT if cand["other_cut"] else MIN_COVERAGE


def _sung(transcript: dict) -> str:
    return " ".join(s.get("text", "") for s in (transcript or {}).get("segments") or [])


def could_choose(transcript: dict) -> bool:
    """Whether :func:`choose` can take any result for ``transcript``: enough
    Korean, Japanese or Chinese words to compare, or too little heard to tell."""
    sung = _sung(transcript)
    return len(_cjk_bigrams(sung)) >= MIN_HEARD_BIGRAMS or len(normalize(sung)) < FEW_HEARD_CHARS


def choose(cands: list[dict], sung: str, duration: float | None) -> dict | None:
    """The result whose lyrics hold the sung words, or None."""
    heard = len(_cjk_bigrams(sung))
    compared = heard >= MIN_HEARD_BIGRAMS
    if not compared:
        log(f"only {heard} sung-word pairs heard, too few to compare; "
            "only an exact name and length match is used")
    best, best_score = None, -1e9
    for c in cands:
        lines, _ = parse_lyrics(c, duration)
        cov = coverage(sung, " ".join(lines))
        c["coverage"] = cov
        needed = _needed_coverage(c)
        # Coverage decides; among near-equal ones (all, when too little was
        # heard) prefer the right name, line timings and the closest length.
        score = (0.15 * min(c["name_score"], 1.5)
                 + (0.03 if (c.get("synced") and not c["other_cut"]) else 0.0)
                 - 0.002 * min(c["delta"] if c["delta"] is not None else 15.0, MAX_OTHER_CUT_DELTA))
        if compared:
            score += cov - (1.0 if cov < needed else 0.0)
        delta_txt = f"{c['delta']:.1f}" if c["delta"] is not None else "?"
        log(f"대조 {c['source']} '{c['artist']} - {c['title']}': sung-word coverage "
            f"{cov:.2f} (needs {needed:.2f}), name {c['name_score']:.2f}, length delta {delta_txt}s")
        if score > best_score:
            best, best_score = c, score
    if best is None:
        return None
    if compared and best["coverage"] >= _needed_coverage(best):
        return best
    if (len(normalize(sung)) < FEW_HEARD_CHARS and best["name_score"] >= 1.4
            and best["delta"] is not None and best["delta"] <= TRUSTED_DURATION_DELTA):
        return best
    return None


# ---------------------------------------------------------------------------
# Entry points (see pipeline.transcribe_or_align)
# ---------------------------------------------------------------------------

def search(audio_path: str, title: str = "", artist: str = "") -> tuple[list[dict], float | None]:
    """Candidates for the song, and its duration. Never raises."""
    try:
        tags, duration = read_tags(audio_path)
        titles, artists = search_terms(audio_path, tags, title, artist)
        log(f"searching again: titles {titles}, artists {artists}, length {duration}s")
        if not titles:
            return [], duration
        return find_candidates(titles, artists, duration), duration
    except Exception as e:
        log(f"search failed: {e!r}")
        return [], None


def _create(path: str, content: bytes) -> bool:
    """Write ``path`` whole unless it exists; False when it does."""
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.link(tmp, path)
        created = True
    except FileExistsError:
        created = False
    except OSError:  # no hard links on this file system
        created = not os.path.exists(path)
        if created:
            os.replace(tmp, path)
    with contextlib.suppress(OSError):
        os.remove(tmp)
    return created


def save_match(cands: list[dict], transcript: dict, duration: float | None, out_path: str) -> dict | None:
    """Compare the candidates with ``transcript``; write the match to ``out_path``
    unless lyrics are there already (saved by the user meanwhile).

    Returns the chosen candidate, or None when none matches. Never raises.
    """
    try:
        pick = choose(cands, _sung(transcript), duration)
        if pick is None:
            log("No result matches the sung words; keeping the speech-recognition transcript")
            return None
        lines, windows = parse_lyrics(pick, duration)
        if not lines:
            return None
        data: dict = {"lines": lines}
        if windows:
            data["windows"] = windows
        content = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        if not _create(out_path, content):
            log(f"Lyrics were saved to {out_path} meanwhile; keeping them")
            return None
        pick["lines"], pick["written"] = lines, content
        log(f"Using {pick['source']} lyrics '{pick['artist']} - {pick['title']}' ({len(lines)} lines, "
            f"{'synced' if windows else 'plain'}, coverage {pick['coverage']:.2f}); saved to {out_path}")
        return pick
    except Exception as e:
        log(f"could not use the internet lyrics: {e!r}")
        return None


def discard(out_path: str, pick: dict) -> None:
    """Remove the lyrics :func:`save_match` wrote for ``pick``, unless the
    file changed since (lyrics the user saved meanwhile). Never raises."""
    written = pick.get("written") or b""
    try:
        with open(out_path, "rb") as f:
            unchanged = f.read(len(written) + 1) == written
        if unchanged:
            os.remove(out_path)
        else:
            log(f"Lyrics were saved to {out_path} meanwhile; keeping them")
    except OSError:
        pass
