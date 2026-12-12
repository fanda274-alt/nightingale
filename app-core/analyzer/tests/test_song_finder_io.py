"""song_finder.py download plumbing: temp folders left by cancelled downloads.

yt-dlp is not installed here (and YouTube is unreachable), so a fake
``yt_dlp`` module stands in for it.
"""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import stubbed  # noqa: E402

import song_finder  # noqa: E402


def fake_yt_dlp(title="좋은 날", channel="아이유 - Topic"):
    module = types.ModuleType("yt_dlp")

    class YoutubeDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            path = self.opts["outtmpl"]["default"].replace("%(id)s", "abcdefghijk").replace("%(ext)s", "m4a")
            Path(path).write_bytes(b"\0" * 64)
            for hook in self.opts["progress_hooks"]:
                hook({"status": "finished", "info_dict": {}})
            return {"id": "abcdefghijk", "title": title, "channel": channel,
                    "extractor_key": "Generic", "requested_downloads": [{"filepath": path}]}

    module.YoutubeDL = YoutubeDL
    return module


class StaleFetchSweepTest(unittest.TestCase):
    def test_removes_only_old_fetch_folders(self):
        with tempfile.TemporaryDirectory() as root:
            now = 1_000_000.0

            def make(name, age):
                path = os.path.join(root, name)
                os.mkdir(path)
                Path(path, "abcdefghijk.f137.mp4.part").write_bytes(b"x")
                os.utime(path, (now - age, now - age))
                return path

            leaked = make("nightingale-fetch-k2j_4h1x", 5 * 3600)
            in_progress = make("nightingale-fetch-a1b2c3d4", 120)
            not_ours = make("nightingale-fetch-cache", 5 * 3600)
            self.assertEqual(song_finder.sweep_stale_fetch_dirs(root, now), 1)
            self.assertFalse(os.path.exists(leaked))
            self.assertTrue(os.path.exists(in_progress))
            self.assertTrue(os.path.exists(not_ours))


class DownloadTest(unittest.TestCase):
    def test_download_moves_file_and_leaves_no_temp(self):
        with tempfile.TemporaryDirectory() as tmp_root, tempfile.TemporaryDirectory() as music:
            logs = []
            with stubbed({"yt_dlp": fake_yt_dlp()}), \
                    mock.patch.object(song_finder.tempfile, "tempdir", tmp_root):
                dest, info = song_finder.download_song(
                    "https://example.invalid/v", "audio", Path(music, "노래 폴더"),
                    song_finder.Tools(None, None), logs.append, lambda *a: None)
            self.assertEqual(dest.name, "아이유 - 좋은 날.m4a")
            self.assertTrue(dest.is_file())
            self.assertEqual(os.listdir(tmp_root), [])
            self.assertEqual([p.name for p in dest.parent.iterdir()], [dest.name])


class LockedFileTest(unittest.TestCase):
    """On Windows an antivirus scan of the new file (or the app holding the
    previous TJ video) makes a move or rename fail with PermissionError for a
    moment; that must not fail a finished download."""

    def test_move_waits_out_a_short_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dest = Path(tmp, "a.m4a"), Path(tmp, "노래.m4a")
            src.write_bytes(b"x")
            real_replace = os.replace
            calls = []

            def flaky_replace(a, b):
                calls.append(b)
                if len(calls) < 3:
                    raise PermissionError(32, "The process cannot access the file")
                real_replace(a, b)

            with mock.patch.object(song_finder.os, "replace", flaky_replace), \
                    mock.patch.object(song_finder, "LOCKED_FILE_DELAY", 0):
                song_finder.move_into_place(src, Path(tmp, "노래.m4a.part"), dest)
            self.assertEqual(dest.read_bytes(), b"x")
            self.assertEqual(sorted(os.listdir(tmp)), ["노래.m4a"])

    def test_content_reaches_the_disk_before_the_rename(self):
        # A power cut right after the rename must not leave a zero-filled file
        # under the final name, taken later as a good download.
        with tempfile.TemporaryDirectory() as tmp:
            src, part, dest = Path(tmp, "a.mp4"), Path(tmp, "h_tj.mp4.part"), Path(tmp, "h_tj.mp4")
            src.write_bytes(b"video")
            order = []
            real_fsync, real_replace = os.fsync, os.replace

            def fsync(fd):
                order.append("fsync")
                real_fsync(fd)

            def replace(a, b):
                order.append("replace")
                real_replace(a, b)

            with mock.patch.object(song_finder.os, "fsync", fsync), \
                    mock.patch.object(song_finder.os, "replace", replace):
                song_finder.move_into_place(src, part, dest)
            self.assertEqual(order, ["fsync", "replace"])
            self.assertEqual(dest.read_bytes(), b"video")

    def test_a_failed_flush_still_moves_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, part, dest = Path(tmp, "a.mp4"), Path(tmp, "b.mp4.part"), Path(tmp, "b.mp4")
            src.write_bytes(b"video")

            def no_flush(fd):
                raise OSError(5, "I/O error")

            with mock.patch.object(song_finder.os, "fsync", no_flush):
                song_finder.move_into_place(src, part, dest)
            self.assertEqual(dest.read_bytes(), b"video")
            self.assertFalse(part.exists())

    def test_lasting_lock_fails_and_leaves_no_part(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, part, dest = Path(tmp, "a.m4a"), Path(tmp, "b.m4a.part"), Path(tmp, "b.m4a")
            src.write_bytes(b"x")

            def locked(a, b):
                raise PermissionError(32, "locked")

            with mock.patch.object(song_finder.os, "replace", locked), \
                    mock.patch.object(song_finder, "LOCKED_FILE_DELAY", 0):
                with self.assertRaises(PermissionError):
                    song_finder.move_into_place(src, part, dest)
            self.assertFalse(part.exists())
            self.assertFalse(dest.exists())


class TjDownloadTempTest(unittest.TestCase):
    """The TJ video download is killed at its deadline or on a cancel like any
    other fetch, so its work folder must be one the sweep recognises."""

    def test_tj_download_uses_a_swept_temp_folder_and_sweeps_old_ones(self):
        with tempfile.TemporaryDirectory() as tmp_root, tempfile.TemporaryDirectory() as cache:
            now = __import__("time").time()
            leaked = os.path.join(tmp_root, song_finder.FETCH_TEMP_PREFIX + "k2j_4h1x")
            os.mkdir(leaked)
            os.utime(leaked, (now - 5 * 3600, now - 5 * 3600))
            seen = []
            module = fake_yt_dlp()
            real = module.YoutubeDL

            class Recording(real):
                def extract_info(self, url, download=False):
                    seen.append(os.path.basename(os.path.dirname(self.opts["outtmpl"]["default"])))
                    return super().extract_info(url, download)

            module.YoutubeDL = Recording
            out = Path(cache, "곡_tj.mp4")
            with stubbed({"yt_dlp": module}), \
                    mock.patch.object(song_finder.tempfile, "tempdir", tmp_root):
                song_finder.download_tj_video(
                    "https://example.invalid/v", out, song_finder.Tools(None, None),
                    lambda *a: None, lambda *a: None)
            self.assertTrue(out.is_file())
            self.assertEqual(len(seen), 1)
            self.assertTrue(seen[0].startswith(song_finder.FETCH_TEMP_PREFIX), seen[0])
            self.assertEqual(os.listdir(tmp_root), [])


if __name__ == "__main__":
    unittest.main()
