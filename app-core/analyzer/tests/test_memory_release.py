"""Models are freed when their stage ends, not whenever Python's cyclic GC
next happens to run.

On an 8 GB CPU-only PC the next stage's model (Whisper, wav2vec2, Qwen) must
not load while the previous one is still resident. ``gpu.gpu_model`` runs
``gc.collect`` and a heap trim on exit, but that only helps if the caller's
own frame no longer references the model at that point. A model that sits in
a reference cycle (common for torch modules with hooks, HF models, wrapper
objects) is otherwise only freed by a later automatic GC pass.

These tests use a fake model in a reference cycle that holds a few hundred
MB, with automatic GC switched off, and check it is gone (and, on Linux,
that VmRSS dropped) once the stage returns.
"""

import gc
import importlib
import os
import sys
import types
import unittest
import weakref
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import enter, stubbed  # noqa: E402

import resources  # noqa: E402

MODEL_MB = 300


class CyclicModel:
    """Holds ``MODEL_MB`` of touched memory and references itself."""

    def __init__(self):
        self.weights = np.ones(MODEL_MB * 1024 * 1024 // 8, dtype=np.float64)
        self.me = self  # a cycle: refcounting alone never frees it

    def modules(self):
        return ()


def _rss_mib():
    return resources.process_memory().get("rss")


def _torch_fake():
    return {
        "load": lambda *a, **k: None,
        "Tensor": object,
        "cuda": types.SimpleNamespace(is_available=lambda: False),
        "backends": types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: False)),
    }


class GcDisabled:
    def __enter__(self):
        gc.collect()
        self.was_enabled = gc.isenabled()
        gc.disable()
        return self

    def __exit__(self, *exc):
        if self.was_enabled:
            gc.enable()
        gc.collect()


class RunAlignReleaseTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(resources.set_active_profile, None)
        self.loaded = []

        def load_align_model(language_code, device, model_name=None):
            model = CyclicModel()
            self.loaded.append(weakref.ref(model))
            return model, {"type": "torchaudio", "language": language_code}

        def align(segments, model, metadata, audio, device, return_char_alignments=False):
            self.rss_with_model = _rss_mib()
            return {"segments": [], "word_segments": []}

        whisperx = {"load_align_model": load_align_model, "align": align}
        enter(self, stubbed({"torch": _torch_fake(), "whisperx": whisperx},
                            fresh=("gpu", "whisper_compat", "chunked_emissions")))
        self.wc = importlib.import_module("whisper_compat")
        self.wc.set_align_backend("whisperx")
        # Keep the test's log quiet.
        enter(self, mock.patch.object(self.wc, "log_vram", lambda *a, **k: None))
        enter(self, mock.patch.object(sys.modules["gpu"], "log_vram", lambda *a, **k: None))

    def test_align_model_is_freed_when_the_stage_returns(self):
        with GcDisabled():
            result = self.wc._run_align([], np.zeros(16000, np.float32), "en", "cpu")
            self.assertEqual(result["segments"], [])
            self.assertEqual(len(self.loaded), 1)
            self.assertIsNone(self.loaded[0](), "align model still alive after _run_align")
            rss_after = _rss_mib()
        if rss_after is not None and self.rss_with_model is not None and sys.platform.startswith("linux"):
            self.assertGreater(self.rss_with_model - rss_after, MODEL_MB * 0.6)

    def test_align_model_is_freed_with_chunked_emissions_on_low_tier(self):
        profile = resources.select_profile(
            "cpu", machine=resources.MachineInfo(7.7, 4.0, 4, 8),
        )
        with GcDisabled(), resources.using_profile(profile):
            self.wc._run_align([], np.zeros(16000, np.float32), "en", "cpu")
            self.assertIsNone(self.loaded[0](), "align model still alive after _run_align")


    def test_only_the_cpu_runs_the_first_stage_in_windows(self):
        bounded = []
        enter(self, mock.patch.object(self.wc, "bound_feature_encoder", bounded.append))
        for device in ("cpu", "cuda"):
            self.wc._run_align([], np.zeros(16000, np.float32), "en", device)
        self.assertEqual(len(bounded), 1)


class SeparatorReleaseTest(unittest.TestCase):
    """The Roformer separator (~3 GB peak) is gone before the stems are encoded."""

    def setUp(self):
        self.made = []
        test = self

        class Separator:
            def __init__(self, **_kwargs):
                self.model = CyclicModel()
                self.model.owner = self  # the separator sits in the cycle too
                test.made.append(weakref.ref(self.model))

            def load_model(self, _name):
                pass

            def separate(self, _path):
                return [os.path.join(self.work_dir, n) for n in ("a_(Vocals).wav", "a_(Instrumental).wav")]

        self.Separator = Separator
        enter(self, stubbed({"torch": _torch_fake(), "audio_separator.separator": {"Separator": Separator}},
                            fresh=("gpu", "whisper_compat", "chunked_emissions", "stems")))
        self.stems = importlib.import_module("stems")
        gpu = sys.modules["gpu"]
        enter(self, mock.patch.object(gpu, "log_vram", lambda *a, **k: None))
        enter(self, mock.patch.object(self.stems, "progress", lambda *a, **k: None))
        enter(self, mock.patch.object(self.stems, "_ensure_wav", lambda src, work: src))

    def test_separator_is_freed_when_separation_returns(self):
        import tempfile

        with tempfile.TemporaryDirectory() as work:
            self.Separator.work_dir = work
            for name in ("a_(Vocals).wav", "a_(Instrumental).wav"):
                with open(os.path.join(work, name), "wb"):
                    pass
            with GcDisabled():
                vocals, instrumental = self.stems.separate_stems_uvr("in.wav", work, work)
                self.assertTrue(vocals.endswith("(Vocals).wav"))
                self.assertTrue(instrumental.endswith("(Instrumental).wav"))
                self.assertIsNone(self.made[0](), "separator model still alive after separation")


class HeapTrimTest(unittest.TestCase):
    def setUp(self):
        enter(self, stubbed({"torch": _torch_fake()}, fresh=("gpu",)))
        self.gpu = importlib.import_module("gpu")

    def test_trim_never_raises_and_disables_itself_on_failure(self):
        self.gpu._heap_trim = None
        with mock.patch.object(self.gpu, "_load_heap_trim", side_effect=OSError("no libc")):
            self.gpu._trim_host_heap()
        self.assertIs(self.gpu._heap_trim, False)
        self.gpu._trim_host_heap()  # stays a no-op

    @unittest.skipUnless(sys.platform.startswith("linux"), "glibc only")
    def test_trim_returns_freed_small_blocks_on_linux(self):
        self.gpu._heap_trim = None
        # Many blocks below glibc's mmap threshold stay mapped after free
        # until malloc_trim hands them back.
        blocks = [bytearray(64 * 1024) for _ in range(3000)]
        for b in blocks:
            b[::4096] = b"\x01" * len(b[::4096])
        before = _rss_mib()
        del blocks, b
        self.gpu._trim_host_heap()
        after = _rss_mib()
        self.assertIsNot(self.gpu._heap_trim, False)
        if before is not None and after is not None:
            self.assertGreater(before - after, 100)


if __name__ == "__main__":
    unittest.main()
