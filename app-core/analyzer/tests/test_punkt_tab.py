"""NLTK's punkt_tab data is fetched before alignment, and a failed fetch
fails the song with a plain message instead of a bare LookupError.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``. nltk is
replaced by a fake for each test.
"""

import os
import sys
import tempfile
import types
import unittest
import zipfile
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import resources  # noqa: E402


def fake_nltk(installed: bool, download_works: bool, damaged: bool = False,
              files_damaged: bool = False):
    state = {"installed": installed, "files_damaged": files_damaged, "downloads": []}

    def find(name):
        if not state["installed"]:
            if damaged:
                raise zipfile.BadZipFile("File is not a zip file")
            raise LookupError(name)
        return name

    def load(name):
        find(name)
        if state["files_damaged"]:
            raise ValueError("not enough values to unpack (expected 2, got 1)")
        return object()

    def download(package, download_dir=None, quiet=False, raise_on_error=False):
        old = os.path.join(download_dir or "", "tokenizers", "punkt_tab")
        state["downloads"].append((package, download_dir, os.path.exists(old)))
        if not download_works:
            raise ValueError("no connection")
        # Like nltk, files of the right size count as installed.
        if not os.path.exists(old):
            state["files_damaged"] = False
        state["installed"] = True
        return True

    module = types.ModuleType("nltk")
    module.data = types.SimpleNamespace(find=find, load=load)
    module.download = download
    return module, state


class EnsurePunktTabTest(unittest.TestCase):
    def run_with(self, nltk, env=None):
        with mock.patch.dict(sys.modules, {"nltk": nltk}), \
                mock.patch.dict(os.environ, env or {}, clear=False), \
                mock.patch("builtins.print"):
            resources.ensure_punkt_tab()

    def test_installed_data_is_not_fetched_again(self):
        nltk, state = fake_nltk(installed=True, download_works=True)
        self.run_with(nltk)
        self.assertEqual(state["downloads"], [])

    def test_missing_data_is_fetched_into_nltk_data(self):
        nltk, state = fake_nltk(installed=False, download_works=True)
        self.run_with(nltk, {"NLTK_DATA": "/models/nltk_data"})
        self.assertEqual(state["downloads"], [("punkt_tab", "/models/nltk_data", False)])

    def test_data_cut_short_by_a_power_cut_is_fetched_again(self):
        nltk, state = fake_nltk(installed=False, download_works=True, damaged=True)
        self.run_with(nltk, {"NLTK_DATA": "/models/nltk_data"})
        self.assertEqual(state["downloads"], [("punkt_tab", "/models/nltk_data", False)])

    def test_files_a_power_cut_left_empty_are_fetched_again(self):
        with tempfile.TemporaryDirectory() as data:
            english = os.path.join(data, "tokenizers", "punkt_tab", "english")
            os.makedirs(english)
            with open(os.path.join(english, "collocations.tab"), "wb") as f:
                f.write(b"\0" * 64)
            nltk, state = fake_nltk(installed=True, download_works=True, files_damaged=True)
            self.run_with(nltk, {"NLTK_DATA": data})
            self.assertEqual(state["downloads"], [("punkt_tab", data, False)])

    def test_failed_fetch_says_what_is_wrong(self):
        nltk, _ = fake_nltk(installed=False, download_works=False)
        with self.assertRaisesRegex(RuntimeError, "punkt_tab.*internet connection"):
            self.run_with(nltk)


if __name__ == "__main__":
    unittest.main()
