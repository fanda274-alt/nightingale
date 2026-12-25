"""Models that are on the PC load without asking the internet, and a dead
connection is waited for only so long.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``.
"""

import os
import sys
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import load, stubbed  # noqa: E402

import resources  # noqa: E402

server = load("server", fakes={"gpu": {}, "pipeline": {}, "whisper_compat": {}})


class CachedFirstTest(unittest.TestCase):
    def load(self, on_this_pc, error=OSError("not in the cache")):
        asked = []

        def load(local_only):
            asked.append(local_only)
            if local_only and not on_this_pc:
                raise error
            return "model"

        return resources.cached_first(load), asked

    def test_a_model_on_this_pc_is_not_looked_up(self):
        self.assertEqual(self.load(on_this_pc=True), ("model", [True]))

    def test_a_missing_one_is_downloaded(self):
        self.assertEqual(self.load(on_this_pc=False), ("model", [True, False]))

    def test_out_of_memory_is_not_a_missing_model(self):
        with self.assertRaises(MemoryError):
            self.load(on_this_pc=False, error=MemoryError())

    def test_the_word_aligner_is_loaded_from_this_pc(self):
        asked = []

        def load_align_model(language_code, device, model_name=None, model_dir=None, model_cache_only=False):
            asked.append(model_cache_only)
            return "model", {}

        def older(language_code, device, model_name=None, model_dir=None):
            asked.append("older")
            return "model", {}

        whisper_compat = load("whisper_compat", fakes={"gpu": {}})
        for whisperx in (load_align_model, older):
            with stubbed({"whisperx": {"load_align_model": whisperx}}):
                whisper_compat.load_align_model("ko", "cpu")
        self.assertEqual(asked, [True, "older"])


class HubWaitTest(unittest.TestCase):
    def test_a_silent_connection_is_given_up(self):
        made = []
        http = types.ModuleType("huggingface_hub.utils._http")
        http.default_client_factory = lambda: types.SimpleNamespace(event_hooks={"request": ["theirs"]})
        hub = types.ModuleType("huggingface_hub")
        hub.set_client_factory = made.append
        utils = types.ModuleType("huggingface_hub.utils")
        modules = {"huggingface_hub": hub, "huggingface_hub.utils": utils, "huggingface_hub.utils._http": http}
        with mock.patch.dict(sys.modules, modules):
            resources.limit_hub_waits()
            theirs, limit = made[0]().event_hooks["request"]
        self.assertEqual(theirs, "theirs")
        for asked, waits in ((None, resources.HUB_WAIT_SECS), (3, 3)):
            request = types.SimpleNamespace(extensions={"timeout": dict.fromkeys(("connect", "read"), asked)})
            limit(request)
            self.assertEqual(request.extensions["timeout"]["read"], waits)
            self.assertEqual(request.extensions["timeout"]["write"], resources.HUB_WAIT_SECS)

    def test_a_model_whisperx_could_not_fetch_is_a_network_error(self):
        lost = ValueError('The chosen align_model "a/b" could not be found in huggingface (https://…)')
        self.assertTrue(server.is_network_error(lost))
        self.assertFalse(server.is_network_error(ValueError("No default align-model for language: xx")))


if __name__ == "__main__":
    unittest.main()
