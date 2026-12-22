"""End-to-end tests: the real analyzer server driven over its socket.

``e2e_fakes.py`` starts ``server.py`` in a subprocess with torch, whisperx and
the stem separators replaced by fast fakes, and these tests talk to it the way
``app-core/src/analyzer.rs`` does (stdout handshake, token, NDJSON commands,
socket shutdown + kill to cancel). Everything between the socket and the cache
folder is the real analyzer: profiles, separation caching, key detection,
transcription/alignment, LRC windows, TJ video timing, atomic writes, the OOM
retry. The outputs are checked against what the app reads
(``client/src/types/Transcript.ts``, ``song.rs`` ``read_transcript_meta``,
``cache.rs`` stem names).

Needs numpy and ffmpeg (skipped otherwise); the TJ test also needs Pillow and
libx264. Run on its own: ``python -m unittest tests.test_e2e_server``.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
FAKES = os.path.join(HERE, "e2e_fakes.py")
sys.path.insert(0, HERE)  # tj_synth

HAVE_FFMPEG = shutil.which(os.environ.get("FFMPEG_PATH", "ffmpeg")) is not None
try:
    import PIL  # noqa: F401

    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

SR = 22050
# A made-up song: one tone burst per sung syllable, irregular gaps between
# lines so LRC line timings can only fit one way.
LINES = [
    "Morning light is on the floor",
    "I walk along the empty road",
    "Every window holds a song",
    "Nobody knows the way back home",
    "Slowly turning in the rain",
    "Hold the line until the dawn",
    "Rain is falling on the city",
    "Sing it louder one more time",
]
KO_LINES = [
    "바람이 불어오는 언덕 위에 서서",
    "너를 기다리던 그 밤을 기억해",
    "별빛이 내리는 거리를 걸으면",
    "아직도 너의 목소리가 들려와",
    "눈물이 흘러도 나는 웃을게",
    "다시 만나는 날까지 안녕",
    "사랑했던 기억만 남아서",
    "오늘도 이 노래를 불러",
]
FIRST_LINE = 2.0
GAPS = [0.9, 3.5, 1.1, 4.2, 0.7, 2.8, 1.6]
SYLLABLE = 0.3
TAIL = 1.5

WORD_KEYS = {"word", "start", "end", "score", "estimated", "reading", "fill", "lead"}
SEGMENT_KEYS = {"text", "start", "end", "words"}


def _units(line: str) -> int:
    sys.path.insert(0, os.path.dirname(HERE))
    try:
        import lrc_sync  # numpy only
    finally:
        sys.path.pop(0)
    return lrc_sync.sung_units(line)


def song_timeline() -> list[tuple[float, float]]:
    """(start, end) of each line in the synthetic song."""
    out, t = [], FIRST_LINE
    for i, line in enumerate(LINES):
        end = t + _units(line) * SYLLABLE
        out.append((round(t, 3), round(end, 3)))
        if i < len(GAPS):
            t = end + GAPS[i]
    return out


def write_song(path: str) -> list[tuple[float, float]]:
    timeline = song_timeline()
    total = timeline[-1][1] + TAIL
    rng = np.random.default_rng(7)
    buf = (rng.normal(0, 0.004, int(total * SR))).astype(np.float32)
    pitches = [220, 247, 262, 294, 330, 349, 392]
    for (start, end), line in zip(timeline, LINES):
        for k in range(_units(line)):
            a = int((start + k * SYLLABLE) * SR)
            n = int((SYLLABLE - 0.04) * SR)
            tt = np.arange(n) / SR
            f = pitches[(k * 3 + len(line)) % len(pitches)]
            tone = 0.5 * np.sin(2 * np.pi * f * tt) + 0.2 * np.sin(4 * np.pi * f * tt)
            buf[a:a + n] += (tone * np.minimum(1, tt / 0.02)).astype(np.float32)
    pcm = (np.clip(buf / np.abs(buf).max() * 0.8, -1, 1) * 32767).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return timeline


def write_lyrics(path: str, lines, windows=None) -> str:
    data = {"lines": list(lines)}
    if windows is not None:
        data["windows"] = [{"start": s, "end": e} for s, e in windows]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return path


class Server:
    """One analyzer server process, spoken to like analyzer.rs does."""

    def __init__(self, workdir: str, fakes: dict, heartbeat: float | None = None, env=None):
        self.workdir = workdir
        self.fakes_path = os.path.join(workdir, "fakes.json")
        self.calls_path = os.path.join(workdir, "calls.jsonl")
        self.log_path = os.path.join(workdir, "server.log")
        self.tmp = os.path.join(workdir, "tmp")
        os.makedirs(self.tmp, exist_ok=True)
        self.set_fakes(fakes)
        extra_env = env or {}
        env = dict(os.environ)
        env.update(
            NIGHTINGALE_E2E_FAKES=self.fakes_path,
            NIGHTINGALE_E2E_CALLS=self.calls_path,
            TMPDIR=self.tmp, TEMP=self.tmp, TMP=self.tmp,
            TORCH_HOME=os.path.join(workdir, "models", "torch"),
            PYTHONIOENCODING="utf-8",
        )
        env.pop("NIGHTINGALE_RESOURCE_TIER", None)
        env.update(extra_env)
        if heartbeat is not None:
            env["NIGHTINGALE_E2E_HEARTBEAT"] = str(heartbeat)
        self.log = open(self.log_path, "a", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, FAKES], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self.log, env=env, text=True, encoding="utf-8",
        )
        ready = None
        while ready is None:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("server exited before handshake:\n" + self.read_log())
            try:
                value = json.loads(line)
            except ValueError:
                self.log.write(line)
                continue
            if value.get("event") == "ready":
                ready = value
        self.device = ready["device"]
        self.drain = threading.Thread(target=self._drain, daemon=True)
        self.drain.start()
        self.sock = socket.create_connection(("127.0.0.1", ready["port"]), timeout=10)
        self.rfile = self.sock.makefile("r", encoding="utf-8", newline="\n")
        self.wfile = self.sock.makefile("w", encoding="utf-8", newline="\n")
        self.send({"type": "hello", "token": ready["token"]})
        ack = self.recv(10)
        assert ack == {"type": "hello_ack"}, ack
        self.sock.settimeout(None)

    def _drain(self):
        for line in self.proc.stdout:
            self.log.write(line)
            self.log.flush()

    def set_fakes(self, fakes: dict) -> None:
        with open(self.fakes_path, "w", encoding="utf-8") as f:
            json.dump(fakes, f)

    def send(self, payload) -> None:
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        self.wfile.write(text + "\n")
        self.wfile.flush()

    def recv(self, timeout: float):
        self.sock.settimeout(timeout)
        line = self.rfile.readline()
        if not line:
            return None
        return json.loads(line)

    def run(self, cmd, timeout: float = 60.0) -> list[dict]:
        """Send one command; return every message up to its done/error."""
        self.send(cmd)
        messages = []
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(f"no done/error within {timeout}s; got {messages}\n{self.read_log()}")
            msg = self.recv(left)
            if msg is None:
                raise AssertionError(f"server closed the connection; got {messages}\n{self.read_log()}")
            check_event(msg)
            messages.append(msg)
            if msg["type"] in ("done", "error"):
                return messages

    def calls(self, fn: str | None = None) -> list[dict]:
        if not os.path.isfile(self.calls_path):
            return []
        with open(self.calls_path, encoding="utf-8") as f:
            entries = [json.loads(line) for line in f if line.strip()]
        return [e for e in entries if fn is None or e["fn"] == fn]

    def clear_calls(self) -> None:
        if os.path.isfile(self.calls_path):
            os.remove(self.calls_path)

    def read_log(self) -> str:
        self.log.flush()
        with open(self.log_path, encoding="utf-8", errors="replace") as f:
            return f.read()

    def cancel(self) -> None:
        """What cancel_analysis + dropping ServerProcess do in analyzer.rs."""
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.kill()

    def kill(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(10)

    def close(self) -> None:
        try:
            if self.proc.poll() is None:
                self.send({"type": "quit"})
                self.proc.stdin.close()
                self.proc.wait(10)
        except Exception:
            pass
        self.kill()
        self.drain.join(5)
        for f in (self.rfile, self.wfile, self.sock, self.proc.stdin, self.proc.stdout):
            try:
                f.close()
            except Exception:
                pass
        self.log.close()


def check_event(msg: dict) -> None:
    """Every message must parse as analyzer.rs ``ServerEvent``."""
    kind = msg.get("type")
    assert kind in ("progress", "done", "error"), msg
    if kind == "progress":
        assert isinstance(msg["pct"], int) and 0 <= msg["pct"] <= 100, msg
        assert isinstance(msg.get("msg", ""), str), msg
    elif kind == "error":
        assert msg.get("kind") in ("oom", "oom_final", "generic"), msg
        assert isinstance(msg.get("msg"), str) and msg["msg"], msg


def _finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


class E2EBase(unittest.TestCase):
    MACHINE = {"total_gb": 32.0, "available_gb": 20.0, "physical_cores": 4, "logical_cores": 8}

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(prefix="ng_e2e_")
        cls.song = os.path.join(cls.root, "song.wav")
        cls.timeline = write_song(cls.song)
        cls.duration = cls.timeline[-1][1] + TAIL

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="case_", dir=self.root)
        self.cache = os.path.join(self.work, "cache")
        os.makedirs(self.cache)
        self.servers = []

    def tearDown(self):
        for server in self.servers:
            server.close()

    def start(self, env=None, **fakes) -> Server:
        fakes.setdefault("machine", self.MACHINE)
        server = Server(self.work, fakes, env=env)
        self.servers.append(server)
        return server

    def analyze_cmd(self, song_hash: str, **extra) -> dict:
        # The fields analyzer.rs process_song always sends.
        cmd = {
            "type": "analyze",
            "audio_path": self.song,
            "cache_path": self.cache,
            "hash": song_hash,
            "model": "large-v3",
            "beam_size": 8,
            "batch_size": 8,
            "separator": "karaoke",
            "engine": "whisper",
            "align_backend": "whisperx",
            "vocal_detection_threshold_pct": 0.15,
        }
        cmd.update(extra)
        return cmd

    # ─── output checks ──────────────────────────────────────────────

    def assert_done(self, messages, song_hash):
        last = messages[-1]
        self.assertEqual(last, {"type": "done", "hash": song_hash}, messages[-3:])
        pcts = [m["pct"] for m in messages if m["type"] == "progress" and m["msg"]]
        self.assertTrue(pcts, "no progress reported")

    def load_transcript(self, song_hash) -> dict:
        path = os.path.join(self.cache, f"{song_hash}_transcript.json")
        self.assertTrue(os.path.isfile(path), os.listdir(self.cache))
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    def check_cache(self, song_hash, *, source, words_within=None) -> dict:
        """The cache holds what finalize_song/playback need, in the client's shape."""
        transcript = self.load_transcript(song_hash)
        # song.rs read_transcript_meta
        self.assertEqual(transcript.get("source"), source)
        # lyrics.rs lyrics_timing: how aligned lyrics were timed
        if source == "lyrics":
            self.assertIn(transcript.get("timing"), ("tj", "lrc_sync", "ai"))
        else:
            self.assertNotIn("timing", transcript)
        self.assertIsInstance(transcript.get("language"), str)
        self.assertTrue(transcript["language"])
        self.assertIsInstance(transcript.get("key"), str)
        self.assertEqual(transcript.get("tempo"), 1.0)
        # cache.rs variant stem names, keyed by the transcript's key
        key = transcript["key"].replace("-", "_").replace(" ", "_")
        for stem in ("vocals", "instrumental"):
            path = os.path.join(self.cache, f"{song_hash}_{stem}_{key}_1.0.mp3")
            self.assertTrue(os.path.isfile(path), (path, os.listdir(self.cache)))
            self.assertGreater(os.path.getsize(path), 10_000)
        leftovers = [n for n in os.listdir(self.cache) if n.endswith(".part")]
        self.assertEqual(leftovers, [])
        # client/src/types/Transcript.ts
        segments = transcript["segments"]
        self.assertTrue(segments)
        prev_start = -1.0
        for seg in segments:
            self.assertLessEqual(set(seg), SEGMENT_KEYS | {"timing"}, seg.keys())
            self.assertIsInstance(seg["text"], str)
            self.assertTrue(_finite(seg["start"]) and _finite(seg["end"]), seg)
            self.assertLessEqual(seg["start"], seg["end"])
            self.assertGreaterEqual(seg["start"], prev_start - 1e-6, "segments out of order")
            prev_start = seg["start"]
            self.assertTrue(seg["words"], seg)
            for w in seg["words"]:
                self.assertLessEqual(set(w), WORD_KEYS, w)
                self.assertIsInstance(w["word"], str)
                self.assertTrue(w["word"].strip())
                self.assertTrue(_finite(w["start"]) and _finite(w["end"]), w)
                self.assertLessEqual(w["start"], w["end"], w)
                self.assertGreaterEqual(w["start"], 0.0)
                self.assertLessEqual(w["end"], self.duration + 0.5)
                for name in ("score", "lead"):
                    if name in w:
                        self.assertTrue(_finite(w[name]), w)
                if "estimated" in w:
                    self.assertIsInstance(w["estimated"], bool)
                if "reading" in w:
                    self.assertIsInstance(w["reading"], str)
                if "fill" in w:
                    for pair in w["fill"]:
                        self.assertEqual(len(pair), 2)
                        self.assertTrue(all(0.0 <= v <= 1.0 for v in pair), w)
        if words_within is not None:
            for seg in segments:
                for w in seg["words"]:
                    self.assertTrue(
                        any(s - 0.6 <= w["start"] <= e + 0.6 for s, e in words_within),
                        f"{w} outside every sung line",
                    )
        return transcript

    def assert_no_temp_dirs(self, server):
        left = [n for n in os.listdir(server.tmp) if n.startswith("nightingale_")]
        self.assertEqual(left, [])


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class AnalyzeTest(E2EBase):
    def test_whisper_transcription(self):
        server = self.start(transcribe_lines=LINES, detect_language="en")
        messages = server.run(self.analyze_cmd("whisper1"))
        self.assert_done(messages, "whisper1")
        transcript = self.check_cache("whisper1", source="generated", words_within=self.timeline)
        self.assertEqual(transcript["language"], "en")
        text = " ".join(seg["text"] for seg in transcript["segments"])
        self.assertIn("Morning light", text)
        # Full tier: the requested settings reach Whisper, the batch no larger
        # than its CPU threads can take.
        load = server.calls("whisperx.load_model")
        self.assertEqual({c["model"] for c in load}, {"large-v3"})
        self.assertTrue(all(c["beam_size"] == 8 for c in load), load)
        self.assertEqual({c["batch_size"] for c in server.calls("whisper.transcribe")}, {4})
        self.assertEqual(len(server.calls("Separator.separate")), 1)
        self.assert_no_temp_dirs(server)

    def test_parakeet_transcription(self):
        server = self.start(transcribe_lines=LINES, detect_language="en")
        messages = server.run(self.analyze_cmd("parakeet1", engine="parakeet"))
        self.assert_done(messages, "parakeet1")
        transcript = self.check_cache("parakeet1", source="generated", words_within=self.timeline)
        self.assertEqual(transcript["language"], "en")
        self.assertEqual([c["model"] for c in server.calls("whisperx.load_model")], ["tiny"])
        self.assertEqual(len(server.calls("onnx_asr.recognize")), 1)
        self.assertEqual(server.calls("whisperx.align"), [], "Parakeet words need no alignment")

    def test_internet_lyrics_are_searched_only_when_allowed(self):
        server = self.start(transcribe_lines=KO_LINES, detect_language="ko")
        messages = server.run(self.analyze_cmd("web1", song_title="언덕 위의 노래", song_artist="가수"))
        self.assert_done(messages, "web1")
        self.check_cache("web1", source="generated", words_within=self.timeline)
        searched = [c["url"] for c in server.calls("lyrics_fallback.http")]
        self.assertEqual(searched, ["https://lrclib.net/api/search"], "offline, one failed request ends the search")

        server.clear_calls()
        messages = server.run(self.analyze_cmd("web2", song_title="언덕 위의 노래", skip_internet_lyrics=True))
        self.assert_done(messages, "web2")
        self.assertEqual(server.calls("lyrics_fallback.http"), [], "transcribe only stays offline")

        server.set_fakes({"machine": self.MACHINE, "transcribe_lines": LINES, "detect_language": "en"})
        server.clear_calls()
        messages = server.run(self.analyze_cmd("web3", song_title="Morning Light", song_artist="Someone"))
        self.assert_done(messages, "web3")
        self.assertEqual(server.calls("lyrics_fallback.http"), [], "words heard in English are not searched")

    def test_lyrics_without_timing(self):
        lyrics = write_lyrics(os.path.join(self.work, "plain_lyrics.json"),
                              ["[Verse 1]", "Lyrics by Somebody: Someone"] + LINES)
        server = self.start()
        messages = server.run(self.analyze_cmd("plain1", lyrics=lyrics, language="en"))
        self.assert_done(messages, "plain1")
        transcript = self.check_cache("plain1", source="lyrics", words_within=self.timeline)
        self.assertEqual([s["text"] for s in transcript["segments"]], LINES)
        self.assertEqual(transcript["timing"], "ai")
        self.assertEqual(server.calls("whisperx.load_model"), [], "language was given")
        aligns = server.calls("whisperx.align")
        self.assertEqual([a["segments"] for a in aligns], [1])

    def test_lyrics_with_lrc_windows(self):
        windows = [(s, (self.timeline[i + 1][0] if i + 1 < len(LINES) else e + 2.0))
                   for i, (s, e) in enumerate(self.timeline)]
        lyrics = write_lyrics(os.path.join(self.work, "lrc_lyrics.json"), LINES, windows)
        server = self.start()
        messages = server.run(self.analyze_cmd("lrc1", lyrics=lyrics, language="en"))
        self.assert_done(messages, "lrc1")
        transcript = self.check_cache("lrc1", source="lyrics")
        self.assertIn("LRC line timings fit the vocals", server.read_log())
        self.assertEqual(transcript["timing"], "lrc_sync")
        self.assertEqual([a["segments"] for a in server.calls("whisperx.align")], [len(LINES)])
        self.assertEqual([s["text"] for s in transcript["segments"]], LINES)
        for seg, (start, _end) in zip(transcript["segments"], self.timeline):
            self.assertAlmostEqual(seg["start"], start, delta=0.4, msg=seg)

    def test_unreadable_tj_video_with_lrc_windows_is_labelled_lrc_sync(self):
        # The label names what ran instead of the video, not the video.
        bad = os.path.join(self.work, "broken.mp4")
        with open(bad, "wb") as f:
            f.write(b"\x00not a video" * 100)
        windows = [(s, (self.timeline[i + 1][0] if i + 1 < len(LINES) else e + 2.0))
                   for i, (s, e) in enumerate(self.timeline)]
        lyrics = write_lyrics(os.path.join(self.work, "lrc_lyrics.json"), LINES, windows)
        server = self.start()
        messages = server.run(self.analyze_cmd("lrctj1", lyrics=lyrics, language="en", tj_video=bad))
        self.assert_done(messages, "lrctj1")
        transcript = self.check_cache("lrctj1", source="lyrics")
        log = server.read_log()
        self.assertIn("TJ transcript: not used", log)
        self.assertIn("LRC line timings fit the vocals", log)
        self.assertEqual(transcript["timing"], "lrc_sync")
        self.assertEqual([a["segments"] for a in server.calls("whisperx.align")], [len(LINES)])

    def test_lrc_windows_that_do_not_fit_are_not_used(self):
        # Timings of another cut: every line 1.6x later than it is sung.
        windows = [(s * 1.6 + 3.0, e * 1.6 + 4.0) for s, e in self.timeline]
        lyrics = write_lyrics(os.path.join(self.work, "bad_lrc_lyrics.json"), LINES, windows)
        server = self.start()
        messages = server.run(self.analyze_cmd("lrc2", lyrics=lyrics, language="en"))
        self.assert_done(messages, "lrc2")
        transcript = self.check_cache("lrc2", source="lyrics", words_within=self.timeline)
        self.assertIn("Not using LRC line timings", server.read_log())
        self.assertEqual([a["segments"] for a in server.calls("whisperx.align")], [1])
        self.assertEqual(transcript["timing"], "ai")

    def test_language_detected_when_not_given(self):
        lyrics = write_lyrics(os.path.join(self.work, "lyrics.json"), LINES)
        server = self.start(detect_language="en")
        messages = server.run(self.analyze_cmd("detect1", lyrics=lyrics, language="unknown"))
        self.assert_done(messages, "detect1")
        self.assertEqual(self.check_cache("detect1", source="lyrics")["language"], "en")
        self.assertEqual(len(server.calls("whisperx.load_model")), 1)

    def test_stems_only_keeps_the_provided_transcript(self):
        # analyzer.rs "stems only": an LRC transcript is already in the cache.
        provided = {"language": "en", "source": "lrc", "segments": [
            {"text": "Morning light", "start": 2.0, "end": 3.0,
             "words": [{"word": "Morning", "start": 2.0, "end": 2.5},
                       {"word": "light", "start": 2.5, "end": 3.0}]}]}
        with open(os.path.join(self.cache, "stems1_transcript.json"), "w", encoding="utf-8") as f:
            json.dump(provided, f)
        server = self.start()
        messages = server.run(self.analyze_cmd("stems1", skip_transcription=True))
        self.assert_done(messages, "stems1")
        transcript = self.check_cache("stems1", source="lrc")
        self.assertEqual(transcript["segments"], provided["segments"])
        self.assertEqual(server.calls("whisperx.align"), [])
        self.assertEqual(server.calls("whisperx.load_model"), [])

    def test_realign_reuses_stems(self):
        server = self.start(transcribe_lines=LINES, detect_language="en")
        self.assert_done(server.run(self.analyze_cmd("realign1", language="en")), "realign1")
        # analyzer.rs realign_one: lyrics from the transcript's lines, transcript removed.
        transcript = self.load_transcript("realign1")
        lyrics = write_lyrics(os.path.join(self.cache, "realign1_lyrics.json"),
                              [seg["text"].strip() for seg in transcript["segments"]])
        os.remove(os.path.join(self.cache, "realign1_transcript.json"))
        server.clear_calls()
        messages = server.run(self.analyze_cmd("realign1", lyrics=lyrics, language="en"))
        self.assert_done(messages, "realign1")
        self.check_cache("realign1", source="lyrics", words_within=self.timeline)
        self.assertEqual(server.calls("Separator"), [])
        self.assertEqual(len(server.calls("whisperx.align")), 1)

    def test_already_analyzed_is_skipped(self):
        server = self.start(transcribe_lines=LINES)
        server.run(self.analyze_cmd("again1", language="en"))
        server.clear_calls()
        messages = server.run(self.analyze_cmd("again1", language="en"))
        self.assert_done(messages, "again1")
        self.assertEqual(server.calls("whisperx.align"), [])
        self.assertEqual(server.calls("Separator.separate"), [])


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class MemoryTest(E2EBase):
    LOW_MACHINE = {"total_gb": 7.7, "available_gb": 4.0, "physical_cores": 4, "logical_cores": 8}

    def test_aligner_oom_on_low_tier_retries_at_minimal(self):
        lyrics = write_lyrics(os.path.join(self.work, "lyrics.json"), LINES)
        server = self.start(machine=self.LOW_MACHINE, align_oom_tiers=["low"], detect_language="en")
        messages = server.run(self.analyze_cmd("oom1", lyrics=lyrics))
        self.assert_done(messages, "oom1")
        self.check_cache("oom1", source="lyrics", words_within=self.timeline)
        self.assertTrue(any("retrying with lighter settings" in m.get("msg", "") for m in messages))
        aligns = server.calls("whisperx.align")
        # low tier: 30 s windows, then halved after the OOM; minimal: 20 s.
        self.assertEqual([(a["tier"], a["chunk_secs"]) for a in aligns],
                         [("low", 30.0), ("low", 15.0), ("minimal", 20.0)])
        models = [(c["tier"], c["model"], c["threads"]) for c in server.calls("whisperx.load_model")]
        self.assertEqual(models, [("low", "large-v3-turbo", 4), ("minimal", "large-v3-turbo", 4)])
        seps = server.calls("Separator")
        self.assertEqual(len(seps), 1, "stems from the first attempt are reused")
        self.assertEqual(seps[0]["mdxc_params"]["overlap"], 2)
        self.assertEqual(server.calls("demucs.separate"), [])
        self.assertEqual({c["threads"] for c in server.calls("torch.set_num_threads")}, {4})

    def test_retry_gets_lighter_despite_tier_override(self):
        lyrics = write_lyrics(os.path.join(self.work, "lyrics.json"), LINES)
        server = self.start(env={"NIGHTINGALE_RESOURCE_TIER": "low"}, align_oom_tiers=["low"])
        messages = server.run(self.analyze_cmd("ovr1", lyrics=lyrics, language="en"))
        self.assert_done(messages, "ovr1")
        self.assertEqual([a["tier"] for a in server.calls("whisperx.align")], ["low", "low", "minimal"])

    def test_separation_oom_retries_with_demucs(self):
        server = self.start(machine=self.LOW_MACHINE, separate_oom_tiers=["low"], transcribe_lines=LINES)
        messages = server.run(self.analyze_cmd("oomsep", language="en"))
        self.assert_done(messages, "oomsep")
        self.check_cache("oomsep", source="generated")
        self.assertEqual([c["tier"] for c in server.calls("Separator")], ["low"])
        demucs = server.calls("demucs.separate")
        self.assertEqual([(c["tier"], c["shifts"]) for c in demucs], [("minimal", 0)])
        self.assertEqual([c["batch_size"] for c in server.calls("whisper.transcribe")], [1])
        self.assert_no_temp_dirs(server)

    def test_low_tier_separator_follows_free_memory_at_each_song(self):
        # Room for the Roformer model's ~3.3 GB peak: the user's choice runs.
        server = self.start(machine=self.LOW_MACHINE, transcribe_lines=LINES)
        messages = server.run(self.analyze_cmd("roomy", language="en"))
        self.assert_done(messages, "roomy")
        self.assertEqual([c["tier"] for c in server.calls("Separator")], ["low"])
        self.assertEqual(server.calls("demucs.separate"), [])
        # Next song, same server, a song now playing: 3 GB free uses htdemucs.
        server.set_fakes({"machine": dict(self.LOW_MACHINE, available_gb=3.0),
                          "transcribe_lines": LINES})
        server.clear_calls()
        messages = server.run(self.analyze_cmd("tight", language="en"))
        self.assert_done(messages, "tight")
        self.assertEqual(server.calls("Separator"), [])
        self.assertEqual([c["tier"] for c in server.calls("demucs.separate")], ["low"])

    def test_gpu_aligner_oom_falls_back_to_cpu(self):
        server = self.start(device="cuda", align_oom_devices=["cuda"], transcribe_lines=LINES)
        self.assertEqual(server.device, "cuda")
        messages = server.run(self.analyze_cmd("gpu1", language="en"))
        self.assert_done(messages, "gpu1")
        self.check_cache("gpu1", source="generated", words_within=self.timeline)
        self.assertEqual([a["device"] for a in server.calls("whisperx.align")], ["cuda", "cuda", "cpu"])
        load = server.calls("whisperx.load_model")
        self.assertEqual([(c["tier"], c["device"], c["compute_type"]) for c in load],
                         [("full", "cuda", "float16")])

    def test_gpu_oom_is_left_to_the_app_to_retry(self):
        # analyzer.rs restarts the server on kind "oom" and resends with memory_retry.
        server = self.start(device="cuda", separate_oom_tiers=["full"])
        messages = server.run(self.analyze_cmd("gpu2", language="en"))
        self.assertEqual(messages[-1]["type"], "error")
        self.assertEqual(messages[-1]["kind"], "oom")
        self.assertEqual(len(server.calls("Separator.separate")), 1, "no in-process retry on a GPU")
        self.assert_no_temp_dirs(server)

    def test_internet_lyrics_saved_before_an_oom_are_aligned_on_the_retry(self):
        reply = [{"id": 4242, "trackName": "언덕 위의 노래", "artistName": "가수", "duration": None,
                  "instrumental": False, "syncedLyrics": None, "plainLyrics": "\n".join(KO_LINES)}]
        server = self.start(machine=self.LOW_MACHINE, transcribe_lines=KO_LINES, detect_language="ko",
                            http_replies=[["lrclib.net", reply]], align_oom_chars_tiers=["low"])
        messages = server.run(self.analyze_cmd("weboom", song_title="언덕 위의 노래", song_artist="가수"))
        self.assert_done(messages, "weboom")
        transcript = self.check_cache("weboom", source="lyrics", words_within=self.timeline)
        self.assertEqual(transcript["language"], "ko")
        self.assertEqual([s["text"] for s in transcript["segments"]], KO_LINES)
        self.assertTrue(any("retrying with lighter settings" in m.get("msg", "") for m in messages))
        self.assertEqual([c["tier"] for c in server.calls("whisper.transcribe")], ["low"],
                         "the retry does not transcribe the vocals again")
        self.assertEqual([c for c in server.calls("lyrics_fallback.http") if c["tier"] == "minimal"], [],
                         "the retry does not search again")

    def test_oom_at_minimal_is_a_readable_error_then_next_song_works(self):
        lyrics = write_lyrics(os.path.join(self.work, "lyrics.json"), LINES)
        server = self.start(machine=self.LOW_MACHINE, align_oom_tiers=["low", "minimal"])
        messages = server.run(self.analyze_cmd("oom2", lyrics=lyrics, language="en", memory_retry=True))
        err = messages[-1]
        self.assertEqual(err["type"], "error")
        # oom_final: the lightest settings already failed here, so the app
        # must not restart the server for another attempt.
        self.assertEqual(err["kind"], "oom_final")
        self.assertTrue(err["msg"].startswith("Not enough memory"), err["msg"][:200])
        self.assertFalse(os.path.isfile(os.path.join(self.cache, "oom2_transcript.json")))
        # Same server, next song, memory back: nothing of the failed song sticks.
        server.set_fakes({"machine": self.MACHINE})
        server.clear_calls()
        messages = server.run(self.analyze_cmd("oom3", lyrics=lyrics, language="en"))
        self.assert_done(messages, "oom3")
        self.check_cache("oom3", source="lyrics")
        self.assertEqual({a["tier"] for a in server.calls("whisperx.align")}, {"full"})
        self.assertEqual([a["chunk_secs"] for a in server.calls("whisperx.align")], [None])


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class ProtocolTest(E2EBase):
    def test_malformed_commands_get_errors_and_server_keeps_working(self):
        server = self.start(transcribe_lines=LINES)
        msgs = server.run("{not json")
        self.assertEqual(msgs[-1]["kind"], "generic")
        self.assertIn("Invalid JSON", msgs[-1]["msg"])
        for not_an_object in ("[1, 2]", "null", '"analyze"'):
            msgs = server.run(not_an_object)
            self.assertEqual(msgs[-1]["kind"], "generic", not_an_object)
        msgs = server.run({"type": "frobnicate"})
        self.assertIn("Unknown command", msgs[-1]["msg"])
        msgs = server.run({"type": "analyze", "hash": "x"})
        self.assertEqual(msgs[-1]["type"], "error")
        missing = self.analyze_cmd("missing1", audio_path=os.path.join(self.work, "nope.mp3"))
        msgs = server.run(missing)
        self.assertEqual(msgs[-1]["type"], "error")
        self.assertEqual(msgs[-1]["kind"], "generic")
        self.assertEqual(sorted(os.listdir(self.cache)), [])
        self.assert_no_temp_dirs(server)
        msgs = server.run(self.analyze_cmd("ok1", language="en"))
        self.assert_done(msgs, "ok1")
        self.check_cache("ok1", source="generated")

    def test_two_songs_in_a_row_share_no_state(self):
        lyrics = write_lyrics(os.path.join(self.work, "lyrics.json"), LINES)
        server = self.start(transcribe_lines=LINES, detect_language="en",
                            machine=MemoryTest.LOW_MACHINE)
        first = self.analyze_cmd("pair1", lyrics=lyrics, language="en", memory_retry=True,
                                 align_backend="ctc", separator="demucs",
                                 vocal_detection_threshold_pct=0.6)
        self.assert_done(server.run(first), "pair1")
        self.assertEqual({a["tier"] for a in server.calls("whisperx.align")}, {"minimal"})
        server.set_fakes({"machine": self.MACHINE, "transcribe_lines": LINES, "detect_language": "en"})
        server.clear_calls()
        second = self.analyze_cmd("pair2")
        messages = server.run(second)
        self.assert_done(messages, "pair2")
        transcript = self.check_cache("pair2", source="generated", words_within=self.timeline)
        self.assertEqual(transcript["language"], "en")
        self.assertEqual({c["tier"] for c in server.calls("whisperx.align")}, {"full"})
        self.assertEqual([c["model"] for c in server.calls("whisperx.load_model")], ["large-v3"])
        self.assertEqual(len(server.calls("Separator.separate")), 1)
        self.assertEqual(server.calls("demucs.separate"), [])
        first_pct = next(m for m in messages if m["type"] == "progress")
        self.assertLessEqual(first_pct["pct"], 5, messages[:3])

    def test_heartbeat_repeats_last_progress(self):
        work = self.work
        server = Server(work, {"machine": self.MACHINE, "transcribe_lines": LINES,
                               "separate_delay": 1.0}, heartbeat=0.3)
        self.servers.append(server)
        messages = server.run(self.analyze_cmd("beat1", language="en"))
        self.assert_done(messages, "beat1")
        beats = [m for m in messages if m["type"] == "progress" and m["msg"] == ""]
        self.assertTrue(beats, "no heartbeat during the slow separation")

    def test_cancel_mid_job_then_reanalyze(self):
        server = self.start(transcribe_lines=LINES, separate_delay=30.0)
        server.send(self.analyze_cmd("cancel1", language="en"))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            msg = server.recv(20)
            if msg and msg["type"] == "progress" and msg["pct"] >= 20:
                break
        else:
            self.fail("separation never started")
        server.cancel()
        self.assertNotEqual(server.proc.returncode, 0)
        names = os.listdir(self.cache)
        self.assertFalse(any(n.endswith("_transcript.json") for n in names), names)
        self.assertFalse(any(n.endswith(".mp3") for n in names), names)
        # The killed job's work folder stays behind until it is old enough
        # for the startup sweep (another analysis might still be using it).
        left = [n for n in os.listdir(server.tmp) if n.startswith("nightingale_")]
        self.assertEqual(len(left), 1, left)
        old = time.time() - 4 * 3600
        os.utime(os.path.join(server.tmp, left[0]), (old, old))
        # The app starts a fresh server for the next job (same hash here).
        server2 = self.start(transcribe_lines=LINES)
        self.assert_no_temp_dirs(server2)
        messages = server2.run(self.analyze_cmd("cancel1", language="en"))
        self.assert_done(messages, "cancel1")
        self.check_cache("cancel1", source="generated")


TJ_LINES = ["하나 둘 세어 보다가", "어느새 별이 떠오르네", "괜찮아 천천히 가도 돼", "내일은 또 다른 하루니까"]


@unittest.skipUnless(HAVE_FFMPEG and HAVE_PIL, "needs ffmpeg and Pillow")
class TjVideoTest(E2EBase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import tj_synth as S

        score = S.make_score(4, TJ_LINES)
        cls.tj_score = score
        cls.tj_song = os.path.join(cls.root, "tj_song.wav")
        S.write_wav(cls.tj_song, S.render_audio(score, karaoke=False))
        cls.tj_video = os.path.join(cls.root, "tj.mp4")
        S.render_video(score, cls.tj_video, S.render_audio(score, karaoke=True), S.find_font())
        cls.tj_timeline = [(line[0].start, line[-1].end) for line in score.syllables]
        # The singer alone, for a separator that isolates vocals.
        vocals = np.zeros(int((score.end + 1.0) * S.SR), dtype=np.float32)
        for line in score.syllables:
            for syl in line:
                a, b = int(syl.start * S.SR), int(syl.end * S.SR)
                vocals[a:b] = 0.5 * np.sin(2 * np.pi * 440.0 * np.arange(b - a) / S.SR)
        cls.tj_vocals = os.path.join(cls.root, "tj_vocals.wav")
        S.write_wav(cls.tj_vocals, vocals)

    def setUp(self):
        super().setUp()
        self.duration = self.tj_score.end + 1.0
        self.lyrics = write_lyrics(os.path.join(self.work, "tj_lyrics.json"), ["작사: 김작사"] + TJ_LINES)

    def test_tj_video_times_the_lyrics(self):
        server = self.start()
        cmd = self.analyze_cmd("tj1", audio_path=self.tj_song, lyrics=self.lyrics, tj_video=self.tj_video)
        messages = server.run(cmd, timeout=120)
        self.assert_done(messages, "tj1")
        transcript = self.check_cache("tj1", source="lyrics", words_within=self.tj_timeline)
        self.assertEqual(transcript.get("timing"), "tj")
        self.assertEqual(transcript["language"], "ko")
        self.assertEqual([s["text"] for s in transcript["segments"]], TJ_LINES)
        self.assertTrue(all(w.get("lead") == 0.0 for s in transcript["segments"] for w in s["words"]))
        self.assertEqual(server.calls("whisperx.align"), [], "AI alignment should be skipped")

    def test_unreadable_tj_video_falls_back_to_alignment(self):
        bad = os.path.join(self.work, "broken.mp4")
        with open(bad, "wb") as f:
            f.write(b"\x00not a video" * 100)
        server = self.start(vocals_file=self.tj_vocals)
        cmd = self.analyze_cmd("tj2", audio_path=self.tj_song, lyrics=self.lyrics, tj_video=bad,
                               language="ko")
        messages = server.run(cmd)
        self.assert_done(messages, "tj2")
        transcript = self.check_cache("tj2", source="lyrics", words_within=self.tj_timeline)
        self.assertEqual(transcript["timing"], "ai")  # what ran instead of the video
        self.assertEqual([s["text"] for s in transcript["segments"]], TJ_LINES)
        aligns = server.calls("whisperx.align")
        self.assertEqual([(a["segments"], a["chars"]) for a in aligns], [(1, True)])  # Korean: char timings
        self.assertIn("TJ transcript: not used", server.read_log())

    def test_tj_video_wins_over_lrc_windows(self):
        windows = [(s - 0.3, e + 0.5) for s, e in self.tj_timeline]
        lyrics = write_lyrics(os.path.join(self.work, "tj_lrc.json"), TJ_LINES, windows)
        server = self.start()
        cmd = self.analyze_cmd("tj3", audio_path=self.tj_song, lyrics=lyrics, tj_video=self.tj_video)
        messages = server.run(cmd, timeout=120)
        self.assert_done(messages, "tj3")
        transcript = self.check_cache("tj3", source="lyrics", words_within=self.tj_timeline)
        self.assertEqual(transcript["timing"], "tj")
        self.assertEqual(server.calls("whisperx.align"), [])

    def test_realign_with_tj_after_ai_alignment_reuses_stems(self):
        # analyzer.rs: first analysis without a TJ video (none found yet),
        # then "realign with TJ": transcript removed, lyrics kept, video given.
        server = self.start(vocals_file=self.tj_vocals)
        first = self.analyze_cmd("tj5", audio_path=self.tj_song, lyrics=self.lyrics, language="ko")
        self.assert_done(server.run(first), "tj5")
        self.assertEqual(self.load_transcript("tj5")["timing"], "ai")
        os.remove(os.path.join(self.cache, "tj5_transcript.json"))
        server.clear_calls()
        messages = server.run(dict(first, tj_video=self.tj_video), timeout=120)
        self.assert_done(messages, "tj5")
        transcript = self.check_cache("tj5", source="lyrics", words_within=self.tj_timeline)
        self.assertEqual(transcript["timing"], "tj")
        self.assertEqual(server.calls("Separator"), [], "stems of the first analysis are reused")
        self.assertEqual(server.calls("whisperx.align"), [])

    def test_unreadable_tj_video_then_aligner_oom_retries_lighter(self):
        bad = os.path.join(self.work, "broken.mp4")
        with open(bad, "wb") as f:
            f.write(b"\x00not a video" * 100)
        server = self.start(machine=MemoryTest.LOW_MACHINE, align_oom_tiers=["low"],
                            vocals_file=self.tj_vocals)
        cmd = self.analyze_cmd("tj6", audio_path=self.tj_song, lyrics=self.lyrics, tj_video=bad,
                               language="ko")
        messages = server.run(cmd)
        self.assert_done(messages, "tj6")
        transcript = self.check_cache("tj6", source="lyrics", words_within=self.tj_timeline)
        self.assertEqual(transcript["timing"], "ai")
        self.assertTrue(any("retrying with lighter settings" in m.get("msg", "") for m in messages))
        self.assertEqual(server.calls("whisperx.align")[-1]["tier"], "minimal")
        self.assertEqual(len(server.calls("Separator")), 1, "stems from the first attempt are reused")


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class RestartTest(E2EBase):
    """What an app closed mid-analysis leaves in the cache."""

    def test_partial_files_of_a_killed_run_do_not_count_as_done(self):
        lyrics = write_lyrics(os.path.join(self.work, "lyrics.json"), LINES)
        # The killed run's half-written transcript (write_json_atomic's .part).
        # Other stale .part names are the app's startup sweep's (cache.rs).
        with open(os.path.join(self.cache, "restart1_transcript.json.part"), "wb") as f:
            f.write(b'{"language": "en", "segm')
        server = self.start()
        messages = server.run(self.analyze_cmd("restart1", lyrics=lyrics, language="en"))
        self.assert_done(messages, "restart1")
        # check_cache: no .part left, stems and transcript whole.
        self.check_cache("restart1", source="lyrics", words_within=self.timeline)
        self.assertEqual(len(server.calls("Separator.separate")), 1)

    def test_truncated_transcript_is_analyzed_again(self):
        # Written by an older, non-atomic build when the power was cut.
        with open(os.path.join(self.cache, "restart2_transcript.json"), "w", encoding="utf-8") as f:
            f.write('{"language": "en", "segments": [{"text": "Morn')
        server = self.start(transcribe_lines=LINES)
        messages = server.run(self.analyze_cmd("restart2", language="en"))
        self.assert_done(messages, "restart2")
        self.check_cache("restart2", source="generated", words_within=self.timeline)
        self.assertIn("Transcript unreadable, analyzing again", server.read_log())


if __name__ == "__main__":
    unittest.main()
