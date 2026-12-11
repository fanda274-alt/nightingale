"""song_finder.py on a slow, dropping car Wi-Fi: yt-dlp network options,
resuming a download after a drop or an app kill, smaller video downloads,
search retries and error codes.

yt-dlp is not installed here (and YouTube is unreachable), so fake ``yt_dlp``
modules stand in for it.
"""

import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import stubbed  # noqa: E402

import song_finder as sf  # noqa: E402

URL = "https://www.youtube.com/watch?v=abcdefghijk"
DROP = "ERROR: unable to download video data: <urlopen error [WinError 10060] connection attempt failed>"


def make_fake(script):
    """A fake yt_dlp whose YoutubeDL runs ``script(opts, tmp, call_no)`` for each
    extract_info call; the script returns the info dict or raises."""
    module = types.ModuleType("yt_dlp")
    calls = []

    class YoutubeDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            tmp = Path(os.path.dirname(self.opts["outtmpl"]["default"]))
            calls.append((tmp, sorted(p.name for p in tmp.iterdir()), self.opts))
            return script(self.opts, tmp, len(calls))

        def urlopen(self, url):
            raise OSError("offline")

    module.YoutubeDL = YoutubeDL
    module.calls = calls
    return module


def finish(opts, tmp, data=b"m" * 64):
    path = tmp / "abcdefghijk.m4a"
    path.write_bytes(data)
    for hook in opts["progress_hooks"]:
        hook({"status": "finished", "info_dict": {}})
    return {"id": "abcdefghijk", "title": "아이유 - 좋은 날", "channel": "아이유",
            "extractor_key": "Youtube", "requested_downloads": [{"filepath": str(path)}]}


def drop_after(opts, tmp, total, upto):
    """Writes ``upto`` bytes of a ``total``-byte download into a .part, then drops."""
    part = tmp / "abcdefghijk.m4a.part"
    have = part.stat().st_size if part.exists() else 0
    with open(part, "ab") as f:
        f.write(b"d" * max(0, upto - have))
    for hook in opts["progress_hooks"]:
        hook({"status": "downloading", "downloaded_bytes": upto, "total_bytes": total,
              "filename": str(tmp / "abcdefghijk.m4a"), "info_dict": {}})
    raise RuntimeError(DROP)


class Env(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._music = tempfile.TemporaryDirectory()
        self.tmp_root = self._tmp.name
        self.music = Path(self._music.name, "노래")
        patcher = mock.patch.object(sf.tempfile, "tempdir", self.tmp_root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self._music.cleanup)
        pause = mock.patch.object(sf, "RESUME_ROUND_PAUSE", 0.0)
        pause.start()
        self.addCleanup(pause.stop)

    def download(self, fake, mode="audio", progress=None):
        with stubbed({"yt_dlp": fake}):
            return sf.download_song(URL, mode, self.music, sf.Tools(None, None), lambda m: None,
                                    progress or (lambda *a: None))

    def resume_dir(self, mode="audio"):
        return Path(self.tmp_root, sf.resume_dir_name(URL, mode))


class NetworkOptionsTest(unittest.TestCase):
    def test_retry_and_resume_options_use_yt_dlp_names(self):
        opts = sf.ydl_base_opts(sf.Tools(None, None), lambda m: None)
        # The yt-dlp API (unlike its command line) retries nothing by default.
        self.assertGreaterEqual(opts["retries"], 5)
        self.assertGreaterEqual(opts["fragment_retries"], 5)
        self.assertGreaterEqual(opts["file_access_retries"], 5)
        self.assertEqual(opts["extractor_retries"], 3)
        self.assertTrue(opts["continuedl"])
        self.assertEqual(opts["concurrent_fragment_downloads"], 1)
        self.assertEqual(opts["socket_timeout"], 20)
        self.assertEqual(opts["http_chunk_size"], 10 << 20)
        self.assertNotIn("throttledratelimit", opts)
        self.assertEqual(set(opts["retry_sleep_functions"]), {"http", "fragment", "extractor", "file_access"})

    def test_backoff_grows_and_is_capped(self):
        sleeps = [sf._backoff(n) for n in range(10)]
        self.assertEqual(sleeps[:5], [1.0, 2.0, 4.0, 8.0, 10.0])
        self.assertEqual(max(sleeps), 10.0)
        # The ten retries ride out roughly a minute and a half of dead zone
        # (plus up to 20 s of socket timeout per try).
        self.assertTrue(60 <= sum(sleeps) <= 120, sum(sleeps))
        self.assertLessEqual(max(sf._file_access_backoff(n) for n in range(10)), 3.0)

    def test_base_options_are_not_shared_between_calls(self):
        a = sf.ydl_base_opts(sf.Tools(None, None), lambda m: None)
        a["retry_sleep_functions"]["http"] = None
        b = sf.ydl_base_opts(sf.Tools(None, None), lambda m: None)
        self.assertIs(b["retry_sleep_functions"]["http"], sf._backoff)

    def test_song_video_is_capped_at_720p(self):
        video = sf.download_formats("video")
        self.assertIn("height<=720", video["format"])
        self.assertNotIn("1080", video["format"])
        self.assertIn("res:720", video["format_sort"])
        self.assertEqual(sf.download_formats("karaoke")["format_sort"][1], "res:720")
        self.assertNotIn("height", sf.download_formats("audio")["format"])


class ResumeTest(Env):
    def test_a_killed_download_resumes_from_its_part_file(self):
        total = 3 * sf.PART_TRIM_BYTES

        def first(opts, tmp, n):
            # Drops without any new bytes after the start: no second round here,
            # the process ends like an app kill would leave it.
            part = tmp / "abcdefghijk.m4a.part"
            part.write_bytes(b"d" * (2 * sf.PART_TRIM_BYTES) + b"\0" * 4096)
            raise RuntimeError(DROP)

        fake = make_fake(first)
        with self.assertRaises(RuntimeError):
            self.download(fake)
        self.assertEqual(len(fake.calls), 1)
        work = self.resume_dir()
        self.assertTrue((work / "abcdefghijk.m4a.part").is_file(), "partial kept for the next try")

        seen = {}

        def second(opts, tmp, n):
            seen["dir"] = tmp
            seen["part"] = (tmp / "abcdefghijk.m4a.part").stat().st_size
            seen["opts"] = opts
            return finish(opts, tmp, b"m" * total)

        dest, _info = self.download(make_fake(second))
        self.assertEqual(seen["dir"], work)
        # Unflushed zeros and a safety margin are cut before yt-dlp continues.
        self.assertEqual(seen["part"], sf.PART_TRIM_BYTES)
        self.assertIsNone(seen["opts"]["overwrites"])
        self.assertTrue(seen["opts"]["continuedl"])
        self.assertTrue(dest.is_file())
        self.assertFalse(work.exists(), "finished downloads leave no work folder")
        self.assertEqual(os.listdir(self.tmp_root), [])

    def test_a_drop_mid_download_is_resumed_in_the_same_run(self):
        progress = []

        def script(opts, tmp, n):
            if n == 1:
                drop_after(opts, tmp, 1000, 400)
            self.assertTrue((tmp / "abcdefghijk.m4a.part").is_file())
            return finish(opts, tmp)

        fake = make_fake(script)
        dest, _ = self.download(fake, progress=lambda pct, label: progress.append((pct, label)))
        self.assertEqual(len(fake.calls), 2)
        self.assertTrue(dest.is_file())
        self.assertIn((40.0, "받는 중"), progress)
        self.assertEqual(progress[-1], (100.0, "변환 중"))

    def test_rounds_stop_when_nothing_more_arrives(self):
        def script(opts, tmp, n):
            drop_after(opts, tmp, 1000, min(1000, 100 * n) if n < 3 else 200)

        fake = make_fake(script)
        with self.assertRaises(RuntimeError):
            self.download(fake)
        # Round 3 got no further than round 2, so it gives up and keeps the part.
        self.assertEqual(len(fake.calls), 3)
        self.assertTrue((self.resume_dir() / "abcdefghijk.m4a.part").is_file())

    def test_rounds_are_limited(self):
        def script(opts, tmp, n):
            drop_after(opts, tmp, 10_000, 100 * n)

        fake = make_fake(script)
        with self.assertRaises(RuntimeError):
            self.download(fake)
        self.assertEqual(len(fake.calls), sf.MAX_RESUME_ROUNDS)

    def test_a_final_error_removes_the_partial(self):
        def script(opts, tmp, n):
            (tmp / "abcdefghijk.m4a.part").write_bytes(b"d" * 10)
            raise RuntimeError("ERROR: [youtube] abcdefghijk: Private video")

        fake = make_fake(script)
        with self.assertRaises(RuntimeError):
            self.download(fake)
        self.assertEqual(len(fake.calls), 1)
        self.assertFalse(self.resume_dir().exists())

    def test_modes_use_separate_work_folders(self):
        self.assertNotEqual(sf.resume_dir_name(URL, "audio"), sf.resume_dir_name(URL, "video"))
        self.assertEqual(sf.resume_dir_name(URL, "audio"), sf.resume_dir_name(URL + " ", "audio"))

    def test_a_folder_in_use_falls_back_to_a_fresh_temp_folder(self):
        work = self.resume_dir()
        work.mkdir()
        held = sf._try_lock(work)
        self.assertIsNotNone(held)
        try:
            fake = make_fake(lambda opts, tmp, n: finish(opts, tmp))
            dest, _ = self.download(fake)
        finally:
            sf._unlock(held)
        used = fake.calls[0][0]
        self.assertTrue(used.name.startswith(sf.FETCH_TEMP_PREFIX), used.name)
        self.assertTrue(dest.is_file())
        self.assertTrue(work.exists())


class TrimTest(unittest.TestCase):
    def test_trailing_zeros_and_margin_are_cut(self):
        with tempfile.TemporaryDirectory() as d:
            big = Path(d, "a.f137.mp4.part")
            big.write_bytes(b"\x01" * 5000 + b"\0" * 70_000)
            small = Path(d, "a.f140.m4a.part")
            small.write_bytes(b"\x01" * 50)
            done = Path(d, "a.f140.m4a")
            done.write_bytes(b"\0" * 10)
            self.assertEqual(sf.trim_partials(Path(d), margin=1000), 2)
            self.assertEqual(big.stat().st_size, 4000)
            self.assertFalse(small.exists())
            self.assertEqual(done.stat().st_size, 10)

    def test_fragment_downloads_restart_instead_of_losing_fragments(self):
        # yt-dlp appends fragment n+1 to the .part and keeps n in the .ytdl file;
        # cutting the .part alone would leave a hole in the finished file.
        with tempfile.TemporaryDirectory() as d:
            part = Path(d, "a.f234.mp4.part")
            part.write_bytes(b"\x01" * 5000)
            ytdl = Path(d, "a.f234.mp4.ytdl")
            ytdl.write_text('{"downloader": {"current_fragment": {"index": 7}}}')
            plain = Path(d, "a.f140.m4a.part")
            plain.write_bytes(b"\x01" * 5000)
            self.assertEqual(sf.trim_partials(Path(d), margin=1000), 2)
            self.assertFalse(part.exists())
            self.assertFalse(ytdl.exists())
            self.assertEqual(plain.stat().st_size, 4000)


class SweepTest(unittest.TestCase):
    def test_old_resume_folders_go_and_recent_or_busy_ones_stay(self):
        with tempfile.TemporaryDirectory() as root:
            now = time.time()

            def make(name, age):
                path = Path(root, name)
                path.mkdir()
                part = path / "x.m4a.part"
                part.write_bytes(b"x")
                os.utime(part, (now - age, now - age))
                os.utime(path, (now - age, now - age))
                return path

            old = make(sf.RESUME_PREFIX + "0123456789abcdef", sf.RESUME_KEEP_SECONDS + 60)
            recent = make(sf.RESUME_PREFIX + "fedcba9876543210", 3600)
            busy = make(sf.RESUME_PREFIX + "00000000000000aa", sf.RESUME_KEEP_SECONDS + 60)
            not_ours = make(sf.RESUME_PREFIX + "notahexname!", sf.RESUME_KEEP_SECONDS + 60)
            held = sf._try_lock(busy)
            try:
                self.assertEqual(sf.sweep_stale_fetch_dirs(root, now), 1)
            finally:
                sf._unlock(held)
            self.assertFalse(old.exists())
            self.assertTrue(recent.exists())
            self.assertTrue(busy.exists())
            self.assertTrue(not_ours.exists())

    def test_a_part_written_lately_keeps_an_old_folder(self):
        with tempfile.TemporaryDirectory() as root:
            now = time.time()
            path = Path(root, sf.RESUME_PREFIX + "0123456789abcdef")
            path.mkdir()
            (path / "x.m4a.part").write_bytes(b"x")
            old = now - sf.RESUME_KEEP_SECONDS - 60
            os.utime(path, (old, old))
            self.assertEqual(sf.sweep_stale_fetch_dirs(root, now), 0)
            self.assertTrue(path.exists())


class ErrorCodeTest(unittest.TestCase):
    def test_codes(self):
        cases = {
            "ERROR: Unable to download API page: <urlopen error [Errno 11001] getaddrinfo failed>": "network",
            DROP: "network",
            "Failed to resolve 'www.youtube.com' ([Errno -3] Temporary failure in name resolution)": "network",
            "ERROR: unable to download video data: HTTP Error 503: Service Unavailable": "network",
            "Got error: The read operation timed out. Giving up after 10 retries": "network",
            "[WinError 10054] An existing connection was forcibly closed by the remote host": "network",
            "ERROR: [youtube] x: Video unavailable": "unavailable",
            "ERROR: [youtube] x: Private video. Sign in if you've been granted access": "unavailable",
            "HTTP Error 429: Too Many Requests": "rate_limited",
            "Sign in to confirm you're not a bot. Giving up after 3 retries": "rate_limited",
            "something odd": "download_failed",
        }
        for message, code in cases.items():
            self.assertEqual(sf.classify_error(message), code, message)


class SearchRetryTest(unittest.TestCase):
    def test_retries_once_on_a_network_error(self):
        calls = []

        def work():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("<urlopen error timed out>")
            return ["ok"]

        self.assertEqual(sf.with_network_retry(work, lambda m: None, pause=0), ["ok"])
        self.assertEqual(len(calls), 2)

    def test_second_failure_and_rate_limits_are_not_retried_again(self):
        calls = []

        def offline():
            calls.append(1)
            raise RuntimeError("getaddrinfo failed")

        with self.assertRaises(RuntimeError):
            sf.with_network_retry(offline, lambda m: None, pause=0)
        self.assertEqual(len(calls), 2)

        calls.clear()

        def blocked():
            calls.append(1)
            raise RuntimeError("HTTP Error 429: Too Many Requests")

        with self.assertRaises(RuntimeError):
            sf.with_network_retry(blocked, lambda m: None, pause=0)
        self.assertEqual(len(calls), 1)

    def test_offline_search_reports_network(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(sf, "search_youtube", side_effect=RuntimeError("getaddrinfo failed")), \
                mock.patch.object(sf, "SEARCH_RETRY_PAUSE", 0.0), \
                mock.patch.object(sf, "find_deno", return_value=None), \
                mock.patch.object(sf.sys, "stdout", out), \
                mock.patch.object(sf, "_stderr_log"):
            code = sf.main(["search", "--query", "아이유 좋은 날", "--mode", "audio"])
        out.flush()
        events = [json.loads(line) for line in out.buffer.getvalue().decode("utf-8").splitlines()]
        self.assertEqual(code, 1)
        self.assertEqual(events[-1]["event"], "error")
        self.assertEqual(events[-1]["code"], "network")


class HeartbeatTest(unittest.TestCase):
    def test_slow_downloads_still_report_every_few_seconds(self):
        clock = [1000.0]

        def fake_download(url, mode, folder, tools, log, progress, extra_opts=None):
            for step in range(6):
                clock[0] += 10.0
                progress(12.3 + step * 0.01, "받는 중")  # less than 1 % each time
            return Path(folder, "a.m4a"), {"id": "abcdefghijk", "title": "a"}

        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.object(sf, "download_song", side_effect=fake_download), \
                mock.patch.object(sf, "find_deno", return_value=None), \
                mock.patch.object(sf.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(sf.sys, "stdout", out):
            code = sf.main(["download", "--url", URL, "--mode", "audio", "--folder", "/x"])
        out.flush()
        events = [json.loads(line) for line in out.buffer.getvalue().decode("utf-8").splitlines()]
        self.assertEqual(code, 0)
        progress = [e for e in events if e["event"] == "progress"]
        # First report, then one every 15 s or more (at 30, 50 s) instead of none.
        self.assertEqual(len(progress), 3)
        self.assertEqual(events[-1]["event"], "done")


if __name__ == "__main__":
    unittest.main()
