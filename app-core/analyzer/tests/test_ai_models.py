"""Models the user updated to inside the app are used, and never in the way.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``.
"""

import contextlib
import importlib
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import load, stubbed  # noqa: E402

import ai_models  # noqa: E402
import resources  # noqa: E402

BROKEN = OSError("not a model")


class UpdatedModel(unittest.TestCase):
    """A folder with an updated model for each role."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(ai_models.use, None)
        quiet = mock.patch.object(resources, "log")
        self.log = quiet.start()
        self.addCleanup(quiet.stop)
        self.folder = folder.name

    def update(self, role):
        ai_models.use({role: self.folder})


class LoadTest(UpdatedModel):
    def load(self, error=None):
        def updated(folder):
            if error:
                raise error
            return folder

        return ai_models.load("qwen_aligner", updated, lambda: "built-in")

    def test_the_updated_model_is_used(self):
        self.assertEqual(self.load(), "built-in")
        self.update("qwen_aligner")
        self.assertEqual(self.load(), self.folder)
        self.update("korean_aligner")
        self.assertEqual(self.load(), "built-in")

    def test_a_folder_that_is_gone_is_not(self):
        ai_models.use({"qwen_aligner": os.path.join(self.folder, "gone")})
        self.assertEqual(self.load(), "built-in")

    def test_one_that_does_not_load_gives_way_to_the_built_in_one(self):
        self.update("qwen_aligner")
        self.assertEqual(self.load(BROKEN), "built-in")
        self.assertIn("qwen_aligner", self.log.call_args.args[0])

    def test_out_of_memory_is_not_a_broken_model(self):
        self.update("qwen_aligner")
        with self.assertRaises(MemoryError):
            self.load(MemoryError())


class WhisperTest(UpdatedModel):
    def loaded(self, name, broken=False):
        asked = []

        def load_model(model, device, compute_type, **_):
            asked.append(model)
            if broken and model == self.folder:
                raise BROKEN

        whisper_compat = load("whisper_compat", fakes={"gpu": {}})
        with stubbed({"whisperx": {"load_model": load_model}}):
            whisper_compat.load_whisper_model(name, "cpu", "int8")
        return asked

    def test_only_the_size_it_replaces(self):
        self.update("whisper_turbo")
        self.assertEqual(self.loaded("large-v3-turbo"), [self.folder])
        for name in ("large-v3", "tiny"):
            self.assertEqual(self.loaded(name), [name])
        self.update("whisper_large")
        self.assertEqual(self.loaded("large-v3"), [self.folder])
        self.assertEqual(self.loaded("large-v3", broken=True), [self.folder, "large-v3"])


class KoreanAlignerTest(UpdatedModel):
    def loaded(self, language, model_name=None, broken=False):
        asked = []

        def load_align_model(language_code, device, model_name=None, model_dir=None, model_cache_only=False):
            asked.append(model_name)
            if broken and model_name == self.folder:
                raise BROKEN
            return "model", {}

        whisper_compat = load("whisper_compat", fakes={"gpu": {}})
        with stubbed({"whisperx": {"load_align_model": load_align_model}}):
            whisper_compat.load_align_model(language, "cpu", model_name)
        return asked

    def test_only_for_korean(self):
        self.update("korean_aligner")
        self.assertEqual(self.loaded("ko"), [self.folder])
        self.assertEqual(self.loaded("en"), [None])
        self.assertEqual(self.loaded("ko", "picked/by-the-analyzer"), ["picked/by-the-analyzer"])
        self.assertEqual(self.loaded("ko", broken=True)[-1], None)


class QwenTest(UpdatedModel):
    def loaded(self, weights, broken=False):
        """What the aligner is loaded from when the file holds ``weights``."""
        asked = []

        class Processor:
            def prepare_forced_aligner_inputs(self, audio, transcript, language):
                return mock.MagicMock(), transcript

            def decode_forced_alignment(self, word_lists, **_):
                return [[{"text": text, "start_time": 0.1, "end_time": 0.5}] for text in word_lists]

        model = mock.MagicMock()
        model.to.return_value = model

        def from_pretrained(source, **kwargs):
            asked.append((source, kwargs.get("key_mapping")))
            if broken and source == self.folder:
                raise BROKEN
            return model

        opened = contextlib.nullcontext(mock.Mock(keys=lambda: weights))
        fakes = {
            "transformers": {
                "AutoProcessor": mock.Mock(from_pretrained=lambda *a, **k: Processor()),
                "AutoModelForTokenClassification": mock.Mock(from_pretrained=from_pretrained),
            },
            "safetensors": {"safe_open": lambda *a, **k: opened},
            "torch": {"is_tensor": lambda x: False, "inference_mode": contextlib.nullcontext,
                      "bfloat16": "bfloat16", "float32": "float32"},
            "gpu": {"gpu_model": lambda label: contextlib.nullcontext([])},
            "whisper_compat": {"detect_device": None},
        }
        with stubbed(fakes, fresh=["qwen_align"]):
            qwen_align = importlib.import_module("qwen_align")
            result = qwen_align.qwen_align(
                [{"text": "la", "start": 0, "end": 1}], np.zeros(32000, np.float32), "ko", "cpu",
            )
        self.assertEqual([w["word"] for w in result["word_segments"]], ["la"])
        return asked, qwen_align

    def test_the_updated_aligner_is_used(self):
        self.update("qwen_aligner")
        self.assertEqual(self.loaded(["model.audio_tower.x"])[0], [(self.folder, None)])

    def test_weights_named_as_their_makers_do_are_renamed(self):
        self.update("qwen_aligner")
        asked, qwen_align = self.loaded(["thinker.audio_tower.x"])
        self.assertEqual(asked, [(self.folder, qwen_align.ORIGINAL_WEIGHT_NAMES)])

    def test_the_built_in_one_stays_as_it_was(self):
        asked, qwen_align = self.loaded([])
        self.assertEqual(asked, [(qwen_align.QWEN_MODEL_ID, None)])
        self.update("qwen_aligner")
        asked, qwen_align = self.loaded(["model.audio_tower.x"], broken=True)
        self.assertEqual([source for source, _ in asked], [self.folder, qwen_align.QWEN_MODEL_ID])


class SeparatorTest(UpdatedModel):
    def separated(self, broken=False):
        """The folder and the model file the stems were made with, each try."""
        made = []

        class Separator:
            def __init__(self, model_file_dir, output_dir):
                self.models, self.out = model_file_dir, output_dir

            def download_model_files(self, name):
                return name, "MDXC", name, os.path.join(self.models, name), "from-the-internet.yaml"

            def load_model(self, name):
                _, kind, _, path, config = self.download_model_files(name)
                made.append((kind, path, config))
                if broken and len(made) == 1:
                    raise BROKEN

            def separate(self, _path):
                names = [os.path.join(self.out, n) for n in ("a_(Vocals).wav", "a_(Instrumental).wav")]
                for name in names:
                    open(name, "wb").close()
                return names

        fakes = {
            "audio_separator.separator": {"Separator": Separator},
            "gpu": {"gpu_model": lambda label: contextlib.nullcontext([])},
            "whisper_compat": {"progress": lambda *a: None},
        }
        with tempfile.TemporaryDirectory() as work, stubbed(fakes, fresh=["stems"]):
            stems = importlib.import_module("stems")
            with mock.patch.object(stems, "_ensure_wav", lambda src, work: src):
                stems.separate_stems_uvr("in.wav", work, "models")
        return made, os.path.join("models", stems.KARAOKE_MODEL)

    def test_the_updated_separator_needs_no_list_from_the_internet(self):
        made, built_in = self.separated()
        self.assertEqual([path for _, path, _ in made], [built_in])
        for name in ("new.ckpt", "new.yaml"):
            open(os.path.join(self.folder, name), "wb").close()
        self.update("karaoke_separator")
        weights, config = (os.path.join(self.folder, name) for name in ("new.ckpt", "new.yaml"))
        self.assertEqual(self.separated()[0], [("MDXC", weights, config)])
        made, built_in = self.separated(broken=True)
        self.assertEqual([path for _, path, _ in made], [weights, built_in])


class RequestTest(UpdatedModel):
    def test_each_song_says_which_models_to_use(self):
        used = []
        server = load("server", fakes={"gpu": {}, "pipeline": {}, "whisper_compat": {}})
        with mock.patch.object(server, "_run_with_profile", lambda *a: used.append(ai_models.folder("qwen_aligner"))):
            for request in ({"ai_models": {"qwen_aligner": self.folder}}, {}):
                server.process_song(request, "cpu")
        self.assertEqual(used, [self.folder, None])


if __name__ == "__main__":
    unittest.main()
