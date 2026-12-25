"""Model downloads that carry on where they were cut off.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``.
huggingface_hub is faked.
"""

import errno
import hashlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import resources  # noqa: E402

MODEL = os.urandom(1 << 20) * 24
SHA = hashlib.sha256(MODEL).hexdigest()


class ResumeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.blobs = Path(folder.name)
        self.sent = []
        self.cut_after = None
        self.disk_full = False

        def http_get(url, temp_file, *, resume_size=0, headers=None, expected_size=None, tqdm_class=None):
            data = MODEL[resume_size:]
            if self.disk_full:
                temp_file.write(data[:1 << 20])
                raise OSError(errno.ENOSPC, "No space left on device")
            if self.cut_after is not None:
                temp_file.write(data[:self.cut_after])
                temp_file.flush()
                raise ConnectionError("cut off")
            self.sent.append(len(data))
            temp_file.write(data)

        def theirs(incomplete_path, destination_path, url_to_download, headers, expected_size, filename,
                   force_download, etag, xet_file_data, tqdm_class=None):
            self.sent.append("theirs")

        hub = types.ModuleType("huggingface_hub.file_download")
        hub.http_get = http_get
        hub._download_to_tmp_and_move = theirs
        hub._check_disk_space = lambda *args: None
        hub._chmod_and_move = os.replace
        package = types.ModuleType("huggingface_hub")
        package.file_download = hub
        package.constants = types.ModuleType("huggingface_hub.constants")
        patched = mock.patch.dict(sys.modules, {
            "huggingface_hub": package, "huggingface_hub.file_download": hub,
            "huggingface_hub.constants": package.constants,
        })
        patched.start()
        self.addCleanup(patched.stop)
        self.hub = hub
        resources.keep_partial_models()

    def download(self, size=len(MODEL), force=False, **more):
        self.hub._download_to_tmp_and_move(
            incomplete_path=self.blobs / f"{SHA}.incomplete", destination_path=self.blobs / SHA,
            url_to_download="https://example/model.bin", headers={}, expected_size=size, filename="model.bin",
            force_download=force, etag=SHA, xet_file_data=None, **more,
        )

    def names(self):
        return sorted(p.name for p in self.blobs.iterdir())

    def test_a_download_cut_off_carries_on(self):
        self.cut_after = 10 << 20
        for _ in range(2):
            with self.assertRaises(ConnectionError):
                self.download()
        self.cut_after = None
        self.download()
        self.assertEqual(self.sent, [4 << 20])
        self.assertEqual((self.blobs / SHA).read_bytes(), MODEL)
        self.assertEqual(self.names(), [SHA])

    def test_a_part_damaged_by_a_power_cut_is_fetched_again(self):
        (self.blobs / f"{SHA}.incomplete").write_bytes(MODEL[:5 << 20] + bytes(1 << 20))
        self.download()
        self.assertEqual(self.sent, [18 << 20, 24 << 20])
        self.assertEqual((self.blobs / SHA).read_bytes(), MODEL)

    def test_a_part_that_filled_the_disk_is_not_kept(self):
        self.disk_full = True
        with self.assertRaises(OSError):
            self.download()
        self.assertEqual(self.names(), [])

    def test_older_hubs_take_no_progress_bar_class(self):
        newer = self.hub.http_get

        def http_get(url, temp_file, *, resume_size=0, headers=None, expected_size=None):
            newer(url, temp_file, resume_size=resume_size)

        self.hub.http_get = http_get
        self.download()
        self.assertEqual((self.blobs / SHA).read_bytes(), MODEL)
        self.hub.http_get = newer
        (self.blobs / SHA).unlink()
        self.download(tqdm_class=None)
        self.assertEqual((self.blobs / SHA).read_bytes(), MODEL)

    def test_parts_that_can_not_be_resumed_are_removed(self):
        (self.blobs / f"{SHA}.0a1b2c3d.incomplete").write_bytes(b"old")
        (self.blobs / "other.0a1b2c3d.incomplete").write_bytes(b"another model")
        self.download()
        self.assertEqual(self.names(), [SHA, "other.0a1b2c3d.incomplete"])

    def test_small_files_and_files_already_there_are_left_to_the_hub(self):
        self.download(size=1000)
        (self.blobs / SHA).write_bytes(MODEL)
        self.download()
        self.assertEqual(self.sent, ["theirs", "theirs"])

    def test_another_hub_version_downloads_as_before(self):
        def theirs(url, path):
            pass

        self.hub._download_to_tmp_and_move = theirs
        resources.keep_partial_models()
        self.assertIs(self.hub._download_to_tmp_and_move, theirs)


if __name__ == "__main__":
    unittest.main()
