"""Tests for analyzer I/O that broke on Korean Windows: subprocess output
decoding, cache files written in place, and temp folders left behind.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``.
"""

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ANALYZER = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from _stubs import load  # noqa: E402

import audio  # noqa: E402

FFMPEG = os.environ.get("FFMPEG_PATH", "ffmpeg")

# pipeline imports the speech/GPU stages at module level: give it fakes.
pipeline = load("pipeline", fakes={
    **{name: {} for name in ("gpu", "language", "whisper_compat", "key_detect", "transcribe", "align")},
    "stems": {"separation_limit": lambda: 30 * 60},
})


class RunFfmpegDecodingTest(unittest.TestCase):
    def test_utf8_error_survives_a_non_utf8_locale(self):
        """ffmpeg's stderr is UTF-8; a cp949 (here: ASCII) locale must not
        turn the real error into a UnicodeDecodeError."""
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "ffmpeg")
            with open(fake, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent("""\
                    #!/bin/sh
                    printf '%s\\n' 'C:\\노래\\아이유 - 좋은 날.m4a: No such file or directory' >&2
                    exit 1
                    """))
            os.chmod(fake, 0o755)
            script = textwrap.dedent(f"""\
                import sys
                sys.path.insert(0, {ANALYZER!r})
                import locale, audio
                print(locale.getpreferredencoding(False), file=sys.stderr)
                try:
                    audio.run_ffmpeg(["-i", "x"], "Audio decode")
                except RuntimeError as e:
                    sys.stdout.buffer.write(str(e).encode("utf-8"))
                """)
            env = dict(os.environ, FFMPEG_PATH=fake, LC_ALL="C", LANG="C",
                       PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
            proc = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            out = proc.stdout.decode("utf-8")
            self.assertIn("Audio decode failed (ffmpeg exit 1)", out)
            self.assertIn("아이유 - 좋은 날.m4a", out)


class AtomicWriteTest(unittest.TestCase):
    def test_failed_json_write_keeps_the_old_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h_transcript.json")
            audio.write_json_atomic(path, {"lines": ["좋은 날"]})
            with self.assertRaises(TypeError):
                audio.write_json_atomic(path, {"lines": ["x"], "bad": object()})
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read().count("좋은 날"), 1)
            self.assertEqual(os.listdir(tmp), ["h_transcript.json"])

    def test_replace_waits_out_a_windows_lock(self):
        real = os.replace
        calls = []

        def flaky(src, dest):
            calls.append(src)
            if len(calls) < 3:
                raise PermissionError(13, "The process cannot access the file")
            real(src, dest)

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.json")
            with mock.patch.object(audio.os, "replace", flaky), mock.patch.object(audio.time, "sleep"):
                audio.write_json_atomic(path, {"ok": True})
            self.assertEqual(len(calls), 3)
            self.assertEqual(os.listdir(tmp), ["t.json"])

    def test_mp3_is_written_whole_or_not_at_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "보컬 원본.wav")
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1", src], check=True)
            dest = os.path.join(tmp, "h_vocals_C_1.0.mp3")
            pipeline.convert_to_mp3(src, dest)
            self.assertTrue(os.path.getsize(dest) > 0)
            self.assertFalse(os.path.exists(src))
            self.assertFalse(os.path.exists(dest + ".part"))

            missing = os.path.join(tmp, "없는 파일.wav")
            dest2 = os.path.join(tmp, "h_instrumental_C_1.0.mp3")
            with self.assertRaises(RuntimeError):
                pipeline.convert_to_mp3(missing, dest2)
            self.assertFalse(os.path.exists(dest2))
            self.assertFalse(os.path.exists(dest2 + ".part"))

    def test_ffmpeg_output_is_on_disk_before_it_takes_the_final_name(self):
        # A power cut right after the rename must not leave a zero-filled
        # stem under the final name, which later analyses reuse as it is.
        events = []

        def fake_ffmpeg(args, what):
            with open(args[-1], "wb") as f:
                f.write(b"mp3")

        def fsync(fd):
            events.append(("fsync", os.fstat(fd).st_ino))

        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "h_vocals_C_1.0.mp3")
            real_replace = audio.replace_file

            def replace(src, target):
                events.append(("replace", os.stat(src).st_ino))
                real_replace(src, target)

            with mock.patch.object(audio, "run_ffmpeg", fake_ffmpeg), \
                    mock.patch.object(audio.os, "fsync", fsync), \
                    mock.patch.object(audio, "replace_file", replace):
                audio.run_ffmpeg_atomic(["-i", "x"], dest, "Stem copy", "mp3")
            self.assertEqual([kind for kind, _ in events], ["fsync", "replace"])
            self.assertEqual(events[0][1], events[1][1])

    def test_locked_source_does_not_fail_a_written_mp3(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "vocals.wav")
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1", src], check=True)
            dest = os.path.join(tmp, "h_vocals_C_1.0.mp3")
            locked = PermissionError(32, "The process cannot access the file")
            with mock.patch.object(pipeline.os, "remove", side_effect=locked):
                pipeline.convert_to_mp3(src, dest)
            self.assertTrue(os.path.getsize(dest) > 0)


class ParakeetTempCleanupTest(unittest.TestCase):
    def test_locked_temp_wav_does_not_fail_the_transcription(self):
        """Like the stem work folder: a Windows lock on the temp WAV must not
        turn a finished transcription into an error."""
        parakeet = load("parakeet", fakes={name: {} for name in ("gpu", "whisper_compat")})
        made = []
        real = tempfile.TemporaryDirectory

        def recording(*a, **kw):
            made.append(kw)
            return real(*a, **kw)

        class Model:
            def recognize(self, path, timestamps=True):
                return {"words": [{"word": "hi", "start": 0.0, "end": 0.5}]}

        with mock.patch.object(parakeet.tempfile, "TemporaryDirectory", recording), \
                mock.patch.object(parakeet, "gpu_model", mock.MagicMock()), \
                mock.patch.object(parakeet, "_load_onnx", return_value=Model()), \
                mock.patch.object(parakeet, "_ensure_wav_16k_mono", return_value="x.wav"):
            words = parakeet._transcribe_onnx("v.mp3")
        self.assertEqual(words, [{"word": "hi", "start": 0.0, "end": 0.5}])
        self.assertTrue(made and all(kw.get("ignore_cleanup_errors") for kw in made), made)


class TruncatedTranscriptTest(unittest.TestCase):
    def _run(self, transcript_text):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h_transcript.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write(transcript_text)
            with mock.patch.object(pipeline, "progress", lambda *a: None), \
                    mock.patch.object(pipeline, "hard_free_gpu", lambda *a: None), \
                    mock.patch.object(pipeline, "log_vram", lambda *a: None), \
                    mock.patch.object(pipeline, "detect_key_or_none", lambda p: "Am"), \
                    mock.patch.object(pipeline, "separate_and_cache", lambda *a, **k: "v.mp3"), \
                    mock.patch.object(pipeline, "transcribe_or_align",
                                      lambda *a, **k: {"segments": [{"text": "다시"}]}) as _:
                pipeline.run_pipeline("song.m4a", tmp, "h", "cpu")
            with open(path, encoding="utf-8") as f:
                return json.load(f)

    def test_truncated_transcript_is_analyzed_again(self):
        out = self._run('{"segments": [{"text": "좋')
        self.assertEqual(out["segments"][0]["text"], "다시")
        self.assertEqual(out["key"], "Am")

    def test_complete_transcript_is_kept(self):
        out = self._run('{"segments": [], "key": "C"}')
        self.assertEqual(out, {"segments": [], "key": "C"})


class TranscriptKeyAndNanTest(unittest.TestCase):
    """Key-only / stems-only passes, a failed key detection, and NaN in a transcript."""

    def _run(self, existing, key="Am", **kw):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "h_transcript.json")
            if existing is not None:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(existing)
            transcribed = {"segments": [{"text": "다시", "start": float("nan"),
                                         "end": float("inf"), "words": []}]}
            with mock.patch.object(pipeline, "progress", lambda *a: None), \
                    mock.patch.object(pipeline, "hard_free_gpu", lambda *a: None), \
                    mock.patch.object(pipeline, "log_vram", lambda *a: None), \
                    mock.patch.object(pipeline, "detect_key_or_none", lambda p: key), \
                    mock.patch.object(pipeline, "separate_and_cache", lambda *a, **k: "v.mp3"), \
                    mock.patch.object(pipeline, "transcribe_or_align", lambda *a, **k: transcribed):
                pipeline.run_pipeline("song.m4a", tmp, "h", "cpu", **kw)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("NaN", text)
            self.assertNotIn("Infinity", text)
            return json.loads(text)

    def test_key_pass_without_a_transcript_fails_instead_of_writing_a_stub(self):
        for kw in ({"skip_transcription": True, "skip_separation": True},
                   {"skip_transcription": True}):
            for existing in (None, '{"segments": [', "[]"):
                with self.subTest(kw=kw, existing=existing), self.assertRaises(RuntimeError):
                    self._run(existing, **kw)

    def test_key_pass_keeps_the_provided_lyrics(self):
        out = self._run('{"segments": [{"text": "가사"}], "key": null}',
                        skip_transcription=True, skip_separation=True)
        self.assertEqual(out, {"segments": [{"text": "가사"}], "key": "Am", "tempo": 1.0})

    def test_failed_key_detection_is_not_a_c(self):
        # Key only: nothing is named after the key, so it stays unknown.
        out = self._run('{"segments": [{"text": "가사"}], "key": null}', key=None,
                        skip_transcription=True, skip_separation=True)
        self.assertIsNone(out["key"])
        self.assertNotIn("key_detected", out)
        # With stems: they are named "C" as before, and marked as a default.
        out = self._run('{"segments": [{"text": "가사"}]}', key=None, skip_transcription=True)
        self.assertEqual((out["key"], out["key_detected"]), ("C", False))
        out = self._run(None, key=None)
        self.assertEqual((out["key"], out["key_detected"]), ("C", False))
        out = self._run(None)
        self.assertEqual(out["key"], "Am")
        self.assertNotIn("key_detected", out)

    def test_nan_is_written_as_null(self):
        out = self._run(None)
        self.assertEqual(out["segments"][0]["start"], None)
        self.assertEqual(out["segments"][0]["end"], None)
        self.assertEqual(out["segments"][0]["text"], "다시")

    def test_transcript_with_nan_is_analyzed_again(self):
        for bad in ('{"segments": [{"start": NaN}]}', '{"segments": [], "tempo": Infinity}'):
            with self.subTest(bad=bad):
                out = self._run(bad)
                self.assertEqual(out["segments"][0]["text"], "다시")

    def test_non_finite_tempo_is_one(self):
        for value in (float("nan"), float("inf"), "nan"):
            self.assertEqual(pipeline.normalize_tempo(value), 1.0)


class DetectKeyFailureTest(unittest.TestCase):
    def test_failure_is_none_and_detect_key_still_answers_c(self):
        import numpy as np

        whisperx = mock.MagicMock()
        key_detect = load("key_detect")
        patcher = mock.patch.object(key_detect, "whisperx", whisperx)
        patcher.start()
        self.addCleanup(patcher.stop)
        whisperx.load_audio.side_effect = RuntimeError("Audio decode failed")
        self.assertIsNone(key_detect.detect_key_or_none("x.m4a"))
        self.assertEqual(key_detect.detect_key("x.m4a"), "C")
        whisperx.load_audio.side_effect = None
        whisperx.load_audio.return_value = np.zeros(16000 * 2, dtype=np.float32)  # silence
        self.assertIsNone(key_detect.detect_key_or_none("x.m4a"))
        t = np.arange(16000 * 2) / 16000
        whisperx.load_audio.return_value = sum(np.sin(2 * np.pi * f * t) for f in (261.63, 329.63, 392.0))
        self.assertEqual(key_detect.detect_key_or_none("x.m4a"), "C")


class StaleTempSweepTest(unittest.TestCase):
    def test_removes_only_old_folders_of_ours(self):
        with tempfile.TemporaryDirectory() as root:
            now = 1_000_000.0
            old, fresh = now - 4 * 3600, now - 60

            def make(name, mtime, is_dir=True):
                path = os.path.join(root, name)
                if is_dir:
                    os.mkdir(path)
                    with open(os.path.join(path, "input.wav"), "wb") as f:
                        f.write(b"x" * 10)
                else:
                    with open(path, "wb") as f:
                        f.write(b"x")
                os.utime(path, (mtime, mtime))
                return path

            leaked = make("nightingale_ab1_cd2e", old)
            leaked_parakeet = make("nightingale_parakeet_zz9_0000", old)
            running = make("nightingale_q1w2e3r4", fresh)
            other_app = make("nightingale_models", old)  # not a TemporaryDirectory name
            other_file = make("nightingale_abcdefgh", old, is_dir=False)
            unrelated = make("other_abcdefgh", old)

            removed = audio.sweep_stale_temp_dirs(root=root, now=now)
            self.assertEqual(removed, 2)
            self.assertFalse(os.path.exists(leaked))
            self.assertFalse(os.path.exists(leaked_parakeet))
            for kept in (running, other_app, other_file, unrelated):
                self.assertTrue(os.path.exists(kept), kept)

    def test_missing_temp_root_is_harmless(self):
        self.assertEqual(audio.sweep_stale_temp_dirs(root="/nonexistent/없는 폴더"), 0)


class EnsureWavTest(unittest.TestCase):
    def test_mono_wav_is_converted_to_stereo_44k(self):
        import wave

        stems = load("stems", fakes={"gpu": {}, "whisper_compat": {}})

        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "녹음 (모노).wav")
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1:sample_rate=48000",
                            "-ac", "1", src], check=True)
            out = stems._ensure_wav(src, tmp)
            self.assertNotEqual(out, src)
            with wave.open(out) as w:
                self.assertEqual((w.getnchannels(), w.getframerate()), (2, 44100))


class DiskSpaceTest(unittest.TestCase):
    MB = 1024 * 1024

    def _usage(self, free_by_dir):
        def usage(path):
            return types.SimpleNamespace(free=free_by_dir[path])
        return usage

    def test_length_comes_from_ffmpeg(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "노래 3초.mp3")
            subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=3", src], check=True)
            self.assertAlmostEqual(audio.audio_duration_secs(src), 3.0, delta=0.2)
            self.assertIsNone(audio.audio_duration_secs(os.path.join(tmp, "없는 파일.mp3")))

    def test_nearly_full_drive_is_refused_with_a_readable_message(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as out:
            # A 4-minute song needs about 190 MB for its WAVs.
            usage = self._usage({tmp: 120 * self.MB, out: 10_000 * self.MB})
            with mock.patch.object(audio, "_same_volume", return_value=False):
                with self.assertRaises(audio.NotEnoughDiskSpace) as ctx:
                    audio.check_stem_space("song.mp3", tmp, out, duration=240, disk_usage=usage)
                message = str(ctx.exception)
                self.assertEqual(len(message.split(" / ")), 2)
                self.assertIn("120 MB", message)
                self.assertTrue(audio.is_disk_full_error(ctx.exception))

                # Enough room on both drives: nothing is raised.
                roomy = self._usage({tmp: 400 * self.MB, out: 50 * self.MB})
                audio.check_stem_space("song.mp3", tmp, out, duration=240, disk_usage=roomy)
                # The MP3s alone do not fit on the cache drive.
                full_cache = self._usage({tmp: 400 * self.MB, out: 5 * self.MB})
                with self.assertRaises(audio.NotEnoughDiskSpace):
                    audio.check_stem_space("song.mp3", tmp, out, duration=240, disk_usage=full_cache)

    def test_need_is_capped_at_what_separation_decodes(self):
        # A header that claims hours (a long recording, or a VBR MP3 whose
        # length ffmpeg estimates from its first frame's bitrate): separation
        # decodes at most 30 min + 1 s, about 1 GB of WAVs, and refuses the
        # rest as too long; asking for 5.7 GB blocked it on a roomy drive.
        usage = self._usage({"T:/": 1_200 * self.MB})
        with mock.patch.object(audio, "_same_volume", return_value=True):
            audio.check_stem_space("song.mp3", "T:/", "T:/", duration=3 * 3600,
                                   disk_usage=usage, max_secs=30 * 60 + 1)
            with self.assertRaises(audio.NotEnoughDiskSpace):
                audio.check_stem_space("song.mp3", "T:/", "T:/", duration=3 * 3600, disk_usage=usage)

    def test_separation_plans_for_the_decoded_length_only(self):
        with tempfile.TemporaryDirectory() as out:
            started = mock.Mock(side_effect=RuntimeError("separation started"))
            roomy = types.SimpleNamespace(free=1_200 * self.MB)
            with mock.patch.object(pipeline, "separate_stems_uvr", started), \
                    mock.patch.object(audio, "audio_duration_secs", return_value=3 * 3600.0), \
                    mock.patch.object(audio.shutil, "disk_usage", return_value=roomy):
                with self.assertRaisesRegex(RuntimeError, "separation started"):
                    pipeline.separate_and_cache(os.path.join(out, "긴 녹음.mp3"), out, "h",
                                                "karaoke", "cpu", "C", 1.0)

    def test_unreadable_free_space_is_not_a_refusal(self):
        def usage(path):
            raise PermissionError(5, "Access is denied")
        audio.check_stem_space("song.mp3", "T:/", "U:/", duration=240, disk_usage=usage)

    def test_separation_does_not_start_on_a_full_drive(self):
        with tempfile.TemporaryDirectory() as out:
            separate = mock.Mock(side_effect=AssertionError("separation started"))
            full = types.SimpleNamespace(free=1 * self.MB)
            with mock.patch.object(pipeline, "separate_stems_uvr", separate), \
                    mock.patch.object(pipeline, "separate_stems", separate), \
                    mock.patch.object(audio.shutil, "disk_usage", return_value=full):
                with self.assertRaises(audio.NotEnoughDiskSpace):
                    pipeline.separate_and_cache(os.path.join(out, "없는 곡.mp3"), out, "h",
                                                "karaoke", "cpu", "C", 1.0)
            separate.assert_not_called()
            self.assertEqual(os.listdir(out), [])

    def test_disk_full_errors_are_recognized(self):
        self.assertTrue(audio.is_disk_full_error(OSError(28, "No space left on device")))
        ffmpeg = RuntimeError("MP3 conversion failed (ffmpeg exit 1):\nav_interleaved_write_frame(): "
                              "No space left on device")
        self.assertTrue(audio.is_disk_full_error(ffmpeg))
        winerr = OSError(28, "디스크 공간이 부족합니다")
        try:
            try:
                raise winerr
            except OSError as inner:
                raise RuntimeError("stem write failed") from inner
        except RuntimeError as outer:
            self.assertTrue(audio.is_disk_full_error(outer))
        self.assertFalse(audio.is_disk_full_error(PermissionError(13, "Access is denied")))
        self.assertFalse(audio.is_disk_full_error(MemoryError()))


def _load_server():
    return load("server", fakes={"gpu": {}, "whisper_compat": {}, "pipeline": {}})


class HeartbeatTest(unittest.TestCase):
    def test_long_silent_step_still_sends_messages(self):
        import io
        import time

        server = _load_server()
        out = io.StringIO()
        with mock.patch.object(server, "HEARTBEAT_SECS", 0.05):
            def job():
                server._send_progress(out, 20, "Separating vocals from instrumentals...")
                time.sleep(0.4)
                return "ok"

            self.assertEqual(server._run_with_heartbeat(out, job), "ok")
            sent_at_end = out.getvalue()
            time.sleep(0.2)
        self.assertEqual(out.getvalue(), sent_at_end, "heartbeat must stop with the job")
        events = [json.loads(line) for line in sent_at_end.splitlines()]
        self.assertEqual(events[0], {"type": "progress", "pct": 20,
                                     "msg": "Separating vocals from instrumentals..."})
        beats = events[1:]
        self.assertGreaterEqual(len(beats), 3)
        self.assertTrue(all(e == {"type": "progress", "pct": 20, "msg": ""} for e in beats))

    def test_heartbeat_stops_when_the_job_fails(self):
        import io
        import threading

        server = _load_server()
        before = threading.active_count()
        with mock.patch.object(server, "HEARTBEAT_SECS", 0.05):
            with self.assertRaises(RuntimeError):
                server._run_with_heartbeat(io.StringIO(), lambda: (_ for _ in ()).throw(RuntimeError("x")))
        self.assertEqual(threading.active_count(), before)


class SendLoneSurrogateTest(unittest.TestCase):
    def test_lone_surrogate_does_not_crash_the_socket_writer(self):
        import socket

        server = _load_server()
        a, b = socket.socketpair()
        try:
            # Built like main()'s writer: UTF-8, strict.
            wfile = a.makefile("w", encoding="utf-8", newline="\n")
            with mock.patch.object(server.os, "_exit", side_effect=AssertionError("exited")):
                server._send(wfile, {"type": "error", "kind": "generic", "msg": "C:\\노래\udcff.m4a"})
                server._send(wfile, {"type": "done", "hash": "h"})
            rfile = b.makefile("rb")
            first = json.loads(rfile.readline().decode("utf-8"))
            self.assertEqual(first["msg"], "C:\\노래?.m4a")
            self.assertEqual(json.loads(rfile.readline().decode("utf-8")), {"type": "done", "hash": "h"})
        finally:
            a.close()
            b.close()


def _load_real_whisper_compat():
    """whisper_compat itself, with torch (a stub) and gpu (a fake) stood in."""
    return load("whisper_compat", fakes={"gpu": {}})


class CpuOutOfMemoryTest(unittest.TestCase):
    def test_ram_exhaustion_counts_as_oom(self):
        is_oom = _load_real_whisper_compat().is_oom
        self.assertTrue(is_oom(MemoryError()))
        self.assertTrue(is_oom(RuntimeError(
            "[enforce fail at alloc_cpu.cpp:114] data. DefaultCPUAllocator: not enough memory: "
            "you tried to allocate 1073741824 bytes.")))
        self.assertTrue(is_oom(RuntimeError("DefaultCPUAllocator: can't allocate memory")))
        self.assertTrue(is_oom("CUDA out of memory. Tried to allocate 2.00 GiB"))
        self.assertTrue(is_oom(RuntimeError("std::bad_alloc")))
        self.assertFalse(is_oom(RuntimeError("Audio decode failed (ffmpeg exit 1)")))
        self.assertFalse(is_oom(ValueError("")))


class Utf8StdioTest(unittest.TestCase):
    def test_logs_are_utf8_and_never_raise_in_a_non_utf8_locale(self):
        """Without PYTHONIOENCODING (cp949 on Korean Windows, ASCII here) a
        log line with an unencodable character must not raise."""
        script = textwrap.dedent(f"""\
            import sys
            sys.path.insert(0, {ANALYZER!r})
            import resources
            resources.utf8_stdio()
            print("[nightingale:LOG] 日本語 アイユ \\udc80 done", flush=True)
            print("err 노래", file=sys.stderr, flush=True)
            """)
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        env.update(LC_ALL="C", LANG="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
        with tempfile.TemporaryDirectory() as tmp:
            # A file, not -c: a non-ASCII command line does not decode in the C locale.
            path = os.path.join(tmp, "log.py")
            with open(path, "w", encoding="utf-8") as f:
                f.write(script)
            proc = subprocess.run([sys.executable, path], env=env, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        self.assertEqual(proc.stdout.decode("utf-8"), "[nightingale:LOG] 日本語 アイユ ? done\n")
        self.assertEqual(proc.stderr.decode("utf-8"), "err 노래\n")


if __name__ == "__main__":
    unittest.main()
