"""Odd audio files reach stem separation with a plain error, not a crash
deep inside the separator or hours of paging on an 8 GB PC."""

import dataclasses
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import load  # noqa: E402

HAVE_FFMPEG = shutil.which(os.environ.get("FFMPEG_PATH", "ffmpeg")) is not None


def _make(path, lavfi, seconds, rate=44100, channels=1):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", lavfi, "-t", str(seconds),
         "-ar", str(rate), "-ac", str(channels), path],
        check=True,
    )


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class DecodeForSeparationTest(unittest.TestCase):
    def setUp(self):
        self.stems = load("stems")
        self.dir = tempfile.mkdtemp(prefix="nightingale_test_")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.work = os.path.join(self.dir, "work")
        os.makedirs(self.work)

    def test_file_with_no_audio_fails_plainly(self):
        src = os.path.join(self.dir, "empty.wav")
        _make(src, "anullsrc=r=44100:cl=mono", 0)
        with self.assertRaisesRegex(RuntimeError, "no audio"):
            self.stems._ensure_wav(src, self.work)

    def test_too_long_song_is_refused_without_decoding_it_whole(self):
        src = os.path.join(self.dir, "long.flac")
        _make(src, "sine=f=440", 6)
        with mock.patch.object(self.stems, "MAX_SEPARATION_SECONDS", 2):
            with self.assertRaisesRegex(RuntimeError, "too long"):
                self.stems._ensure_wav(src, self.work)
        with wave.open(os.path.join(self.work, "input.wav"), "rb") as w:
            self.assertLessEqual(w.getnframes(), 3 * 44100 + 4096)

    def test_low_memory_settings_refuse_a_shorter_song(self):
        resources = self.stems.resources
        self.addCleanup(resources.set_active_profile, None)
        src = os.path.join(self.dir, "long.flac")
        _make(src, "sine=f=440", 6)
        with mock.patch.dict(os.environ, {"NIGHTINGALE_RESOURCE_TIER": "low"}):
            low = resources.select_profile("cpu", machine=resources.MachineInfo(7.7, 4.0, 4, 8))
        self.assertEqual(self.stems.separation_limit(), self.stems.MAX_SEPARATION_SECONDS)
        with resources.using_profile(low):
            self.assertEqual(self.stems.separation_limit(), 12 * 60)
        with resources.using_profile(dataclasses.replace(low, max_separation_secs=2)):
            with self.assertRaisesRegex(RuntimeError, "too long"):
                self.stems._ensure_wav(src, self.work)
        with wave.open(os.path.join(self.work, "input.wav"), "rb") as w:
            self.assertLessEqual(w.getnframes(), 3 * 44100 + 4096)

    def test_odd_rate_mono_song_is_decoded_for_separation(self):
        src = os.path.join(self.dir, "phone.wav")
        _make(src, "sine=f=440", 2, rate=8000)
        out = self.stems._ensure_wav(src, self.work)
        with wave.open(out, "rb") as w:
            self.assertEqual((w.getframerate(), w.getnchannels()), (44100, 2))
            self.assertGreater(w.getnframes(), 44100)


if __name__ == "__main__":
    unittest.main()
