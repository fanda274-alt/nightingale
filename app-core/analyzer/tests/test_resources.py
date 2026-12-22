"""Tests for low-memory analysis settings (resources.py), bounded-memory
alignment emissions, the out-of-memory retry path and the vectorized key
profile.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``. Only
numpy is needed; torch/whisperx and the GPU helpers are stubbed, and every
stub is removed again so other test modules see the real modules.
"""

import importlib
import math
import os
import sys
import types
import unittest
from contextlib import contextmanager, nullcontext
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from _stubs import enter, load, stubbed  # noqa: E402

import resources  # noqa: E402
from resources import MachineInfo  # noqa: E402

I3_8GB = MachineInfo(total_gb=7.7, available_gb=4.0, physical_cores=4, logical_cores=8)


@contextmanager
def clean_env():
    with mock.patch.dict(os.environ):
        os.environ.pop("NIGHTINGALE_RESOURCE_TIER", None)
        os.environ.pop("NIGHTINGALE_THREADS", None)
        yield


class SelectProfileTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(resources.set_active_profile, None)
        enter(self, clean_env())

    def test_i3_8gb_cpu_with_app_defaults_is_low_tier(self):
        p = resources.select_profile(
            "cpu", model_name="large-v3", beam_size=8, batch_size=8,
            separator="karaoke", machine=I3_8GB,
        )
        self.assertEqual(p.tier, "low")
        self.assertEqual(p.threads, 4)  # physical cores, not 8 hyper-threads
        # Loading large-v3 reads its 3.1 GB float16 file whole: not with 4 GB free.
        self.assertEqual(p.whisper_model, "large-v3-turbo")
        self.assertEqual(p.beam_size, 5)
        self.assertEqual(p.batch_size, 2)
        self.assertEqual(p.separator, "karaoke")
        self.assertEqual(p.demucs_shifts, 0)
        self.assertEqual(p.demucs_overlap, 0.1)
        self.assertEqual(p.mdxc_overlap, 2)
        self.assertEqual(p.align_chunk_secs, 30.0)
        self.assertEqual(p.qwen_batch, 2)

    def test_low_tier_turbo_across_typical_free_memory(self):
        # Windows 10 with the app open on an 8 GB PC: ~3-4.5 GB available.
        for free in (2.6, 3.0, 3.5, 4.0, 4.5, 5.9, None):
            machine = MachineInfo(total_gb=7.7, available_gb=free, physical_cores=4, logical_cores=8)
            p = resources.select_profile("cpu", model_name="large-v3", machine=machine)
            self.assertEqual((p.tier, p.whisper_model), ("low", "large-v3-turbo"), free)

    def test_low_tier_keeps_large_model_with_room(self):
        roomy = MachineInfo(total_gb=11.7, available_gb=7.5, physical_cores=4, logical_cores=8)
        for name in ("large-v3", "large-v2"):
            p = resources.select_profile("cpu", model_name=name, machine=roomy)
            self.assertEqual((p.tier, p.whisper_model), ("low", name))
        p = resources.select_profile("cpu", model_name="medium", machine=I3_8GB)
        self.assertEqual(p.whisper_model, "medium")

    def test_cpu_batch_shrinks_as_threads_grow(self):
        # Whisper's threads ran out of stack on Windows (0xC00000FD in
        # ctranslate2.dll) on an i7-13700 (16 cores) with batch 16.
        for cores, most in ((2, 4), (4, 4), (8, 4), (12, 4), (16, 3), (24, 2), (32, 1), (96, 1)):
            machine = MachineInfo(total_gb=31.75, available_gb=16.6, physical_cores=cores, logical_cores=cores)
            profile = resources.select_profile("cpu", batch_size=16, machine=machine)
            with self.subTest(cores=cores), resources.using_profile(profile):
                self.assertEqual(resources.cpu_whisper_batch(16), most)
                self.assertEqual(resources.cpu_whisper_batch(1), 1)

    def test_full_tier_keeps_the_saved_beam_and_batch(self):
        i7 = MachineInfo(total_gb=31.75, available_gb=16.6, physical_cores=16, logical_cores=24)
        for device in ("cpu", "cuda"):
            p = resources.select_profile(
                device, model_name="large-v3", beam_size=16, batch_size=16, machine=i7,
            )
            self.assertEqual((p.tier, p.whisper_model), ("full", "large-v3"))
            self.assertEqual((p.beam_size, p.batch_size), (16, 16))

    def test_light_defaults_are_kept(self):
        p = resources.select_profile(
            "cpu", model_name="large-v3-turbo", beam_size=2, batch_size=1,
            separator="demucs", machine=I3_8GB,
        )
        self.assertEqual(
            (p.whisper_model, p.beam_size, p.batch_size, p.separator),
            ("large-v3-turbo", 2, 1, "demucs"),
        )

    def test_low_tier_drops_roformer_without_room_for_its_peak(self):
        # The Roformer karaoke model peaks ~3.3 GB on CPU; with a song playing
        # an 8 GB PC often has only 2.5-3.5 GB free, and paging does not raise
        # an out-of-memory error for the retry to catch.
        for free in (2.5, 2.9, 3.3, 3.79, None):
            machine = MachineInfo(total_gb=7.7, available_gb=free, physical_cores=4, logical_cores=8)
            with mock.patch.object(resources, "log") as log:
                p = resources.select_profile("cpu", separator="karaoke", machine=machine)
            self.assertEqual((p.tier, p.separator), ("low", "demucs"), free)
            self.assertIn("karaoke", log.call_args[0][0])
        for free in (3.8, 4.0, 6.5):
            machine = MachineInfo(total_gb=7.7, available_gb=free, physical_cores=4, logical_cores=8)
            p = resources.select_profile("cpu", separator="karaoke", machine=machine)
            self.assertEqual((p.tier, p.separator), ("low", "karaoke"), free)
        # Demucs is never swapped, and the full tier keeps the user's choice.
        tight = MachineInfo(total_gb=7.7, available_gb=2.6, physical_cores=4, logical_cores=8)
        p = resources.select_profile("cpu", separator="demucs", machine=tight)
        self.assertEqual(p.separator, "demucs")
        os.environ["NIGHTINGALE_RESOURCE_TIER"] = "full"
        p = resources.select_profile("cpu", separator="karaoke", machine=tight)
        self.assertEqual((p.tier, p.separator), ("full", "karaoke"))

    def test_separator_is_chosen_from_free_memory_at_each_song(self):
        # The server picks a profile per song; free memory read then (e.g.
        # while another song plays) decides, not the reading at startup.
        readings = [
            MachineInfo(total_gb=7.7, available_gb=4.5, physical_cores=4, logical_cores=8),
            MachineInfo(total_gb=7.7, available_gb=2.8, physical_cores=4, logical_cores=8),
        ]
        with mock.patch.object(resources, "detect_machine", side_effect=readings), \
                mock.patch.object(resources, "log"):
            first = resources.select_profile("cpu", separator="karaoke")
            second = resources.select_profile("cpu", separator="karaoke")
        self.assertEqual(first.separator, "karaoke")
        self.assertEqual(second.separator, "demucs")

    def test_memory_retry_is_minimal(self):
        p = resources.select_profile(
            "cpu", model_name="large-v3", beam_size=8, batch_size=8,
            separator="karaoke", memory_retry=True, machine=I3_8GB,
        )
        self.assertEqual(p.tier, "minimal")
        self.assertEqual(p.whisper_model, "large-v3-turbo")
        self.assertEqual((p.beam_size, p.batch_size), (2, 1))
        self.assertEqual(p.separator, "demucs")
        self.assertEqual(p.demucs_overlap, 0.1)
        self.assertEqual(p.align_chunk_secs, 20.0)
        self.assertEqual(p.qwen_batch, 1)

    def test_low_memory_tiers_cap_the_song_length_for_separation(self):
        # A 20-30 minute recording needs 5-8.5 GB to separate: on an 8 GB PC
        # Windows pages to a standstill instead of running out of memory.
        low = resources.select_profile("cpu", machine=I3_8GB)
        minimal = resources.select_profile("cpu", memory_retry=True, machine=I3_8GB)
        self.assertEqual((low.tier, low.max_separation_secs), ("low", 12 * 60))
        self.assertEqual((minimal.tier, minimal.max_separation_secs), ("minimal", 12 * 60))
        big = MachineInfo(total_gb=31.8, available_gb=20.0, physical_cores=8, logical_cores=16)
        self.assertIsNone(resources.select_profile("cpu", machine=big).max_separation_secs)
        self.assertIsNone(resources.select_profile("cuda", machine=I3_8GB).max_separation_secs)

    def test_little_free_memory_steps_down(self):
        busy = MachineInfo(total_gb=7.7, available_gb=1.8, physical_cores=4, logical_cores=8)
        self.assertEqual(resources.choose_tier(busy, "cpu"), "minimal")

    def test_small_models_are_not_upgraded(self):
        p = resources.select_profile("cpu", model_name="small", memory_retry=True, machine=I3_8GB)
        self.assertEqual(p.whisper_model, "small")

    def test_big_cpu_machine_keeps_requested_settings(self):
        big = MachineInfo(total_gb=31.8, available_gb=20.0, physical_cores=8, logical_cores=16)
        p = resources.select_profile(
            "cpu", model_name="large-v3", beam_size=8, batch_size=4,
            separator="karaoke", machine=big,
        )
        self.assertEqual(p.tier, "full")
        self.assertEqual(
            (p.whisper_model, p.beam_size, p.batch_size, p.separator, p.demucs_shifts),
            ("large-v3", 8, 4, "karaoke", 1),
        )
        self.assertIsNone(p.align_chunk_secs)
        self.assertIsNone(p.mdxc_overlap)
        self.assertEqual(p.demucs_overlap, 0.25)
        self.assertEqual(p.threads, 8)

    def test_gpu_keeps_settings_even_on_retry(self):
        for device in ("cuda", "mps"):
            p = resources.select_profile(
                device, model_name="large-v3", beam_size=8, batch_size=8,
                memory_retry=True, machine=I3_8GB,
            )
            self.assertEqual(p.tier, "full")
            self.assertEqual((p.whisper_model, p.batch_size), ("large-v3", 8))

    def test_unknown_memory_is_treated_as_low(self):
        unknown = MachineInfo(total_gb=None, available_gb=None, physical_cores=4, logical_cores=8)
        self.assertEqual(resources.choose_tier(unknown, "cpu"), "low")

    def test_env_overrides(self):
        os.environ["NIGHTINGALE_RESOURCE_TIER"] = "full"
        os.environ["NIGHTINGALE_THREADS"] = "6"
        p = resources.select_profile("cpu", model_name="large-v3", batch_size=4, machine=I3_8GB)
        self.assertEqual((p.tier, p.threads, p.batch_size), ("full", 6, 4))

    def test_memory_retry_beats_env_override_on_cpu(self):
        # Retrying an OOM with the overridden tier would repeat the same settings.
        os.environ["NIGHTINGALE_RESOURCE_TIER"] = "low"
        self.assertEqual(resources.choose_tier(I3_8GB, "cpu"), "low")
        self.assertEqual(resources.choose_tier(I3_8GB, "cpu", memory_retry=True), "minimal")
        self.assertEqual(resources.choose_tier(I3_8GB, "cuda", memory_retry=True), "low")

    def test_module_knobs_follow_active_profile(self):
        self.assertEqual(resources.demucs_shifts(), 1)
        self.assertEqual(resources.demucs_overlap(), 0.25)
        self.assertIsNone(resources.mdxc_params())
        self.assertIsNone(resources.align_chunk_secs())
        self.assertEqual(resources.qwen_batch(8), 8)
        self.assertIsNone(resources.max_separation_secs())
        p = resources.select_profile("cpu", machine=I3_8GB)
        with resources.using_profile(p):
            self.assertEqual(resources.max_separation_secs(), 12 * 60)
            self.assertEqual(resources.demucs_shifts(), 0)
            self.assertEqual(resources.demucs_overlap(), 0.1)
            params = resources.mdxc_params()
            self.assertEqual(params["overlap"], 2)
            self.assertEqual(params["segment_size"], 256)
            self.assertEqual(resources.whisper_threads(), 4)
            with resources.smaller_align_chunks() as secs:
                self.assertEqual(secs, 15.0)
                self.assertEqual(resources.align_chunk_secs(), 15.0)
            self.assertEqual(resources.align_chunk_secs(), 30.0)
        self.assertIsNone(resources.active_profile())


class DetectionParsingTest(unittest.TestCase):
    def test_meminfo(self):
        total, avail = resources._memory_proc_meminfo(
            "MemTotal:        8070000 kB\nMemFree:  100000 kB\nMemAvailable:    4194304 kB\n"
        )
        self.assertAlmostEqual(total, 8070000 / 1024 / 1024, places=3)
        self.assertAlmostEqual(avail, 4.0, places=3)

    def test_cpuinfo_counts_physical_cores(self):
        blocks = []
        for cpu in range(8):  # 4 cores x 2 hyper-threads
            blocks.append(f"processor\t: {cpu}\nphysical id\t: 0\ncore id\t\t: {cpu % 4}\n")
        self.assertEqual(resources._physical_cores_cpuinfo("\n".join(blocks)), 4)

    def test_detect_cores_is_sane(self):
        physical, logical = resources.detect_cores()
        self.assertGreaterEqual(physical, 1)
        self.assertLessEqual(physical, logical)

    def test_thread_env_keeps_user_values(self):
        with mock.patch.dict(os.environ, {"OMP_NUM_THREADS": "3"}):
            os.environ.pop("MKL_NUM_THREADS", None)
            resources.configure_thread_env(4)
            self.assertEqual(os.environ["OMP_NUM_THREADS"], "3")
            self.assertEqual(os.environ["MKL_NUM_THREADS"], "4")


class ProcessMemoryTest(unittest.TestCase):
    def test_proc_status_parsing(self):
        text = "Name:\tpython\nVmHWM:\t 3145728 kB\nVmRSS:\t  1048576 kB\n"
        self.assertEqual(resources._process_memory_proc_status(text),
                         {"rss": 1024, "peak_rss": 3072})

    def test_this_process(self):
        mem = resources.process_memory()
        if os.name == "nt" or os.path.exists("/proc/self/status"):
            self.assertGreater(mem["rss"], 0)
            self.assertGreaterEqual(mem["peak_rss"], mem["rss"])


class LowerPriorityTest(unittest.TestCase):
    def _lower(self, current_class):
        kernel32 = mock.Mock()
        kernel32.GetPriorityClass.return_value = current_class
        kernel32.SetPriorityClass.return_value = 1
        windll = types.SimpleNamespace(kernel32=kernel32)
        with mock.patch.object(resources.os, "name", "nt"), \
                mock.patch("ctypes.windll", windll, create=True):
            self.assertTrue(resources.lower_process_priority())
        return kernel32

    def test_normal_priority_is_lowered_to_below_normal(self):
        kernel32 = self._lower(0x20)
        self.assertEqual(kernel32.SetPriorityClass.call_args.args[1], 0x4000)

    def test_idle_set_by_the_app_is_kept(self):
        kernel32 = self._lower(0x40)
        kernel32.SetPriorityClass.assert_not_called()


class MemoryErrorTest(unittest.TestCase):
    def test_recognises_backends(self):
        for err in (
            MemoryError(),
            RuntimeError("[enforce fail at alloc_cpu.cpp:117] data. DefaultCPUAllocator: "
                         "not enough memory: you tried to allocate 7516192768 bytes."),
            RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB"),
            Exception("[ONNXRuntimeError] : 6 : RUNTIME_EXCEPTION : Failed to allocate memory "
                      "for requested buffer of size 1048576"),
            OSError("[WinError 1455] The paging file is too small for this operation to complete"),
            ValueError("Unable to allocate 1.2 GiB for an array with shape (2, 160000000)"),
            RuntimeError("std::bad_alloc"),
            "out of memory",
        ):
            self.assertTrue(resources.is_memory_error(err), repr(err))

    def test_follows_exception_chain(self):
        try:
            try:
                raise MemoryError()
            except MemoryError as inner:
                raise RuntimeError("alignment failed") from inner
        except RuntimeError as outer:
            self.assertTrue(resources.is_memory_error(outer))

    def test_other_errors(self):
        self.assertFalse(resources.is_memory_error(ValueError("bad lyrics")))
        self.assertFalse(resources.is_memory_error(None))

    def test_message_is_readable(self):
        msg = resources.memory_error_message(I3_8GB)
        self.assertIn("7.7 GB", msg)
        self.assertIn("메모리", msg)


class FakeTorchaudioModel:
    """Conv-like model with wav2vec2 framing: frame t covers samples
    [320 t, 320 t + 400); its emission depends only on those samples."""

    def __init__(self):
        self.calls = []

    def frames(self, waveform):
        n = waveform.shape[-1]
        count = (n - 400) // 320 + 1
        out = np.stack([
            [waveform[0, 320 * t:320 * t + 400].sum(), waveform[0, 320 * t:320 * t + 400].max()]
            for t in range(count)
        ])
        return out[None]

    def __call__(self, waveform, lengths=None):
        self.calls.append(waveform.shape[-1])
        return self.frames(waveform), None


class FakeHFModel(FakeTorchaudioModel):
    def __call__(self, waveform):
        self.calls.append(waveform.shape[-1])
        return types.SimpleNamespace(logits=self.frames(waveform))


class ChunkedEmissionTest(unittest.TestCase):
    def setUp(self):
        # chunked_emissions imports torch when it runs, so keep the stub up.
        enter(self, stubbed({"torch": {"cat": lambda pieces, dim: np.concatenate(pieces, axis=dim)}}))
        import chunked_emissions
        self.ce = chunked_emissions

    def _audio(self, seconds):
        rng = np.random.default_rng(1)
        return rng.normal(0, 1, (1, int(seconds * 16000) + 123)).astype(np.float32)

    def test_torchaudio_matches_single_pass_exactly(self):
        audio = self._audio(95.3)
        model = FakeTorchaudioModel()
        full, _ = model(audio)
        wrapped = self.ce.maybe_chunk(FakeTorchaudioModel(), "torchaudio", 20.0)
        chunked, lengths = wrapped(audio)
        self.assertIsNone(lengths)
        self.assertEqual(chunked.shape, full.shape)
        np.testing.assert_array_equal(chunked, full)
        # Every forward pass stays near the chunk size (20 s + 2 s context each side).
        self.assertLessEqual(max(wrapped.model.calls), 24 * 16000)
        self.assertGreater(len(wrapped.model.calls), 3)

    def test_huggingface_matches_single_pass_exactly(self):
        audio = self._audio(61.0)
        full = FakeHFModel()(audio).logits
        chunked = self.ce.maybe_chunk(FakeHFModel(), "huggingface", 15.0)(audio).logits
        np.testing.assert_array_equal(chunked, full)

    def test_short_audio_is_one_pass(self):
        audio = self._audio(10.0)
        wrapped = self.ce.maybe_chunk(FakeTorchaudioModel(), "torchaudio", 30.0)
        wrapped(audio)
        self.assertEqual(wrapped.model.calls, [audio.shape[-1]])

    def test_disabled_without_chunk_length(self):
        model = FakeTorchaudioModel()
        self.assertIs(self.ce.maybe_chunk(model, "torchaudio", None), model)
        self.assertIs(self.ce.maybe_chunk(model, "unknown", 20.0), model)

    def test_windows_cover_audio_without_gaps(self):
        wrapper = self.ce.ChunkedEmissionModel(object(), "torchaudio", 30.0)
        n = 16000 * 241 + 77
        windows = wrapper.windows(n)
        self.assertEqual(windows[0][2], 0)
        self.assertEqual(windows[-1][3], n)
        for (_, _, _, end), (_, _, start, _) in zip(windows, windows[1:]):
            self.assertEqual(end, start)
        for win_start, win_end, core_start, core_end in windows:
            self.assertEqual(win_start % 320, 0)
            self.assertLessEqual(win_start, core_start)
            self.assertGreaterEqual(win_end, min(n, core_end + 80))


def _gpu_stub():
    return {
        "gpu_model": None, "hard_free_gpu": lambda *a, **k: None,
        "log_vram": lambda *a, **k: None, "reset_peak_stats": lambda: None,
        "vram_snapshot": lambda: {}, "end_of_song_cleanup": lambda: None,
    }


class FrameSecondsTest(unittest.TestCase):
    def test_frames_sit_on_the_encoder_grid(self):
        import chunked_emissions as ce

        for seconds in (0.5, 3.0, 5.0, 7.31, 12.9):
            n = int(seconds * 16000)
            frames = FakeTorchaudioModel().frames(np.zeros((1, n), np.float32)).shape[1]
            self.assertEqual(ce.frame_seconds(n, frames), 0.02)
            # The last frame starts where the encoder put it, not stretched to
            # the end of the line (up to 25 ms late with duration / frames).
            self.assertAlmostEqual((frames - 1) * ce.frame_seconds(n, frames), (frames - 1) * 320 / 16000)

    def test_other_frame_counts_keep_the_input_length(self):
        import chunked_emissions as ce

        self.assertAlmostEqual(ce.frame_seconds(16000, 40), 1.0 / 40)
        self.assertEqual(ce.frame_seconds(16000, 0), 0.0)


class AlignRetryTest(unittest.TestCase):
    """whisper_compat.align_with_fallback on CPU retries with smaller windows."""

    def setUp(self):
        self.addCleanup(resources.set_active_profile, None)
        enter(self, stubbed({"torch": {"load": lambda *a, **k: None}, "gpu": _gpu_stub()},
                            fresh=("whisper_compat",)))
        self.wc = importlib.import_module("whisper_compat")

    def test_cpu_oom_retries_once_with_smaller_chunks(self):
        seen = []

        def fake_run_align(*args, **kwargs):
            seen.append(resources.align_chunk_secs())
            if len(seen) == 1:
                raise RuntimeError("DefaultCPUAllocator: not enough memory")
            return {"segments": ["ok"]}

        profile = resources.select_profile("cpu", machine=I3_8GB)
        with resources.using_profile(profile), mock.patch.object(self.wc, "_run_align", fake_run_align):
            result = self.wc.align_with_fallback([], None, "ko", "cpu")
        self.assertEqual(result, {"segments": ["ok"]})
        self.assertEqual(seen, [30.0, 15.0])

    def test_cpu_oom_twice_propagates(self):
        def always_oom(*args, **kwargs):
            raise MemoryError()

        with mock.patch.object(self.wc, "_run_align", always_oom):
            with self.assertRaises(MemoryError):
                self.wc.align_with_fallback([], None, "ko", "cpu")

    def test_whisper_gets_physical_core_threads(self):
        calls = {}

        def load_model(name, device, device_index=0, compute_type="float16", threads=4, **kw):
            calls.update(name=name, device=device, compute_type=compute_type, threads=threads)
            return "model"

        with stubbed({"whisperx": {"load_model": load_model}}):
            with resources.using_profile(resources.select_profile("cpu", machine=I3_8GB)):
                self.wc.load_whisper_model("large-v3", "cpu", "int8")
        self.assertEqual(calls["threads"], 4)
        self.assertEqual(calls["compute_type"], "int8")


class WhisperBatchTest(unittest.TestCase):
    """The batch cap follows the device Whisper really runs on."""

    I7 = MachineInfo(total_gb=31.75, available_gb=16.6, physical_cores=16, logical_cores=24)

    def batch_sent(self, device, ct2_cuda_devices=0):
        sent = []

        class Pipeline:
            def __init__(self, device):
                self.device = device

            def transcribe(self, audio, batch_size, **kwargs):
                sent.append((self.device, batch_size))
                return {"segments": []}

        whisperx = {
            "load_audio": lambda path: np.zeros(16000 * 60, dtype=np.float32),
            "load_model": lambda name, device, compute_type=None, **kwargs: Pipeline(device),
        }
        cuda = types.SimpleNamespace(get_device_capability=lambda: (8, 6))
        fakes = {
            "torch": {"load": lambda *a, **k: None, "cuda": cuda},
            "gpu": {**_gpu_stub(), "gpu_model": lambda name: nullcontext([])},
            "language": {},
            "whisperx": whisperx,
            "ctranslate2": {"get_cuda_device_count": lambda: ct2_cuda_devices},
        }
        profile = resources.select_profile(device, batch_size=16, machine=self.I7)
        with stubbed(fakes, fresh=("whisper_compat", "transcribe")), resources.using_profile(profile):
            transcribe = importlib.import_module("transcribe")
            with mock.patch.object(transcribe, "highpass_filter", lambda audio: audio):
                transcribe.transcribe_vocals(
                    "vocals.wav", "song.mp3", device,
                    batch_size=profile.batch_size, language_override="ko",
                )
        return sent

    def test_every_way_to_the_cpu_is_capped(self):
        for device in ("cpu", "mps", "cuda"):
            with self.subTest(device=device):
                self.assertEqual(self.batch_sent(device), [("cpu", 3)])

    def test_an_nvidia_card_gets_the_whole_batch(self):
        self.assertEqual(self.batch_sent("cuda", ct2_cuda_devices=1), [("cuda", 16)])


class ServerRetryTest(unittest.TestCase):
    """server.process_song retries once with the minimal tier on CPU OOM."""

    def setUp(self):
        enter(self, clean_env())
        enter(self, stubbed(
            {
                "gpu": _gpu_stub(),
                "whisper_compat": {
                    "detect_device": lambda: "cpu",
                    "is_oom": resources.is_memory_error,
                    "progress": lambda pct, msg: None,
                    "set_align_backend": lambda name: None,
                    "set_progress_sink": lambda fn: None,
                },
                "pipeline": {},
            },
            fresh=("server",),
        ))
        self.server = importlib.import_module("server")
        self.cmd = {
            "type": "analyze", "audio_path": "song.mp3", "cache_path": "cache", "hash": "h",
            "model": "large-v3", "beam_size": 8, "batch_size": 8, "separator": "karaoke",
        }

    def _run(self, fake_pipeline, cmd=None):
        with mock.patch.object(self.server, "run_pipeline", fake_pipeline), \
                mock.patch.object(resources, "detect_machine", return_value=I3_8GB):
            self.server.process_song(cmd or self.cmd, "cpu")

    def test_retries_with_minimal_settings(self):
        calls = []

        def pipeline(*args, **kwargs):
            calls.append((kwargs, resources.active_profile().tier))
            if len(calls) == 1:
                raise RuntimeError("DefaultCPUAllocator: not enough memory")

        self._run(pipeline)
        self.assertEqual([tier for _, tier in calls], ["low", "minimal"])
        first, second = calls[0][0], calls[1][0]
        self.assertEqual((first["model_name"], first["batch_size"], first["separator"]),
                         ("large-v3-turbo", 2, "karaoke"))
        self.assertEqual((second["model_name"], second["batch_size"], second["separator"]),
                         ("large-v3-turbo", 1, "demucs"))
        self.assertIsNone(resources.active_profile())

    def test_second_oom_gives_readable_error(self):
        def pipeline(*args, **kwargs):
            raise MemoryError()

        with self.assertRaises(self.server.AnalysisMemoryError) as ctx:
            self._run(pipeline)
        self.assertIn("Not enough memory", str(ctx.exception))
        self.assertTrue(resources.is_memory_error(ctx.exception))

    def test_memory_retry_flag_starts_minimal(self):
        tiers = []
        self._run(lambda *a, **k: tiers.append(resources.active_profile().tier),
                  dict(self.cmd, memory_retry=True))
        self.assertEqual(tiers, ["minimal"])

    def test_error_kinds_sent_to_the_app(self):
        def payload(err):
            return self.server._error_payload(err, "cpu", "Traceback ...\nboom")

        # Out of memory at the first settings: the app retries in a fresh
        # process with memory_retry.
        self.assertEqual(payload(RuntimeError("DefaultCPUAllocator: not enough memory"))["kind"], "oom")
        # Already out of memory at the lightest settings: no third attempt,
        # and the readable line comes first.
        final = payload(self.server.AnalysisMemoryError(resources.memory_error_message(I3_8GB)))
        self.assertEqual(final["kind"], "oom_final")
        self.assertTrue(final["msg"].startswith("Not enough memory"))
        self.assertIn("boom", final["msg"])
        self.assertEqual(payload(ValueError("bad lyrics"))["kind"], "generic")

    def test_no_internet_for_a_model_gets_a_readable_line(self):
        def payload(err):
            return self.server._error_payload(err, "cpu", "Traceback ...\nboom")

        class LocalEntryNotFoundError(OSError):
            """huggingface_hub's error for a model that is not downloaded yet."""

        class ConnectTimeout(OSError):
            pass

        def raised_from(cause):
            try:
                try:
                    raise cause
                except Exception as inner:
                    raise RuntimeError("model load failed") from inner
            except RuntimeError as outer:
                return outer

        for err in (LocalEntryNotFoundError("cannot find the requested files in the local cache"),
                    raised_from(ConnectTimeout("huggingface.co timed out")),
                    ConnectionResetError(10054, "reset")):
            sent = payload(err)
            self.assertEqual(sent["kind"], "generic")
            self.assertTrue(sent["msg"].startswith(self.server.NETWORK_ERROR_MESSAGE), err)
            self.assertIn("boom", sent["msg"])
            # One "English / 한국어" line, as the app splits it.
            first = sent["msg"].split("\n\n")[0]
            self.assertEqual(len(first.split(" / ")), 2)
        self.assertEqual(payload(ValueError("bad lyrics"))["msg"], "Traceback ...\nboom")
        self.assertEqual(payload(FileNotFoundError("song.mp3"))["msg"], "Traceback ...\nboom")

    def test_a_model_download_cut_off_gets_the_no_internet_line(self):
        def payload(err):
            return self.server._error_payload(err, "cpu", "Traceback ...\nboom")

        # httpx (huggingface_hub 1.x and later): a dropped hotspot mid-download.
        class NetworkError(Exception):
            pass

        class ReadError(NetworkError):
            pass

        class TimeoutException(Exception):
            pass

        class WriteTimeout(TimeoutException):
            pass

        for err in (
            # hf_xet, the default download path, raises a bare RuntimeError.
            RuntimeError(
                "Task error: File reconstruction error: CAS Client Error: Request middleware "
                "error: error sending request for url (https://cas-server.xethub.hf.co/v1/x)"
            ),
            ReadError("[Errno 104] Connection reset by peer"),
            WriteTimeout("timed out"),
        ):
            sent = payload(err)
            self.assertEqual(sent["kind"], "generic")
            self.assertTrue(sent["msg"].startswith(self.server.NETWORK_ERROR_MESSAGE), err)
        self.assertEqual(payload(RuntimeError("CUDA error: invalid argument"))["msg"], "Traceback ...\nboom")

    def test_full_drive_gets_a_readable_line(self):
        import audio

        def payload(err):
            return self.server._error_payload(err, "cpu", "Traceback ...\nboom")

        for err in (OSError(28, "No space left on device"),
                    RuntimeError("MP3 conversion failed (ffmpeg exit 1):\nNo space left on device")):
            sent = payload(err)
            self.assertEqual(sent["kind"], "generic")
            self.assertTrue(sent["msg"].startswith(self.server.DISK_FULL_MESSAGE), err)
            self.assertIn("boom", sent["msg"])
            first = sent["msg"].split("\n\n")[0]
            self.assertEqual(len(first.split(" / ")), 2)
        # The check before separation already says how much space is missing.
        early = audio.NotEnoughDiskSpace("Not enough free disk space ... / 디스크 공간이 부족해 ...")
        sent = payload(early)
        self.assertEqual(sent["kind"], "generic")
        self.assertTrue(sent["msg"].startswith("Not enough free disk space ... / "))
        self.assertEqual(payload(PermissionError(13, "Access is denied"))["msg"], "Traceback ...\nboom")

    def test_other_errors_are_not_retried(self):
        calls = []

        def pipeline(*args, **kwargs):
            calls.append(1)
            raise ValueError("bad lyrics file")

        with self.assertRaises(ValueError):
            self._run(pipeline)
        self.assertEqual(len(calls), 1)


class SeparatorKwargsTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(resources.set_active_profile, None)
        enter(self, stubbed(
            {
                "torch": {"Tensor": object},
                "soundfile": {},
                "gpu": _gpu_stub(),
                "whisper_compat": {"progress": lambda pct, msg: None},
            },
            fresh=("stems",),
        ))
        self.stems = importlib.import_module("stems")

    def test_low_tier_passes_overlap_and_soundfile(self):
        class Separator:
            def __init__(self, model_file_dir=None, output_dir=None, use_soundfile=False,
                         mdxc_params=None):
                pass

        with resources.using_profile(resources.select_profile("cpu", machine=I3_8GB)):
            kwargs = self.stems._separator_kwargs(Separator, "models", "work")
        self.assertEqual(kwargs["mdxc_params"]["overlap"], 2)
        self.assertTrue(kwargs["use_soundfile"])

    def test_keeps_installed_defaults_and_new_keys(self):
        # audio-separator 0.49 defaults: batch_size/overlap None (from the
        # model's YAML); a key unknown to us must survive.
        default = {"segment_size": 256, "override_model_segment_size": False,
                   "batch_size": None, "overlap": None, "pitch_shift": 0, "new_knob": 7}

        class Separator:
            def __init__(self, model_file_dir=None, output_dir=None, use_soundfile=False,
                         mdxc_params=default):
                pass

        with resources.using_profile(resources.select_profile("cpu", machine=I3_8GB)):
            kwargs = self.stems._separator_kwargs(Separator, "models", "work")
        self.assertEqual(kwargs["mdxc_params"], dict(default, overlap=2))
        self.assertIsNone(default["overlap"])  # the library's default is not mutated

    def test_full_tier_and_old_versions_unchanged(self):
        class OldSeparator:
            def __init__(self, model_file_dir=None, output_dir=None):
                pass

        self.assertEqual(self.stems._separator_kwargs(OldSeparator, "m", "w"),
                         {"model_file_dir": "m", "output_dir": "w"})
        with resources.using_profile(resources.select_profile("cpu", machine=I3_8GB)):
            self.assertEqual(self.stems._separator_kwargs(OldSeparator, "m", "w"),
                             {"model_file_dir": "m", "output_dir": "w"})


class KeyProfileTest(unittest.TestCase):
    def test_vectorized_profile_matches_reference_loop(self):
        key_detect = load("key_detect")

        def reference(audio, sr=16000):
            frame, hop = 4096, 1024
            win = np.hanning(frame)
            freqs = np.fft.rfftfreq(frame, 1.0 / sr)
            chroma = np.zeros(12)
            for start in range(0, len(audio) - frame, hop):
                mags = np.abs(np.fft.rfft(audio[start:start + frame] * win))
                for idx, mag in enumerate(mags):
                    hz = freqs[idx]
                    if hz < 40 or hz > 5000:
                        continue
                    chroma[int(round(69 + 12 * math.log2(hz / 440.0))) % 12] += float(mag)
            return chroma / chroma.sum()

        t = np.arange(16000 * 6) / 16000
        audio = (np.sin(2 * np.pi * 261.63 * t) + 0.5 * np.sin(2 * np.pi * 392.0 * t)).astype(np.float32)
        np.testing.assert_allclose(key_detect._pc_profile(audio), reference(audio), rtol=1e-9, atol=1e-12)
        self.assertEqual(int(np.argmax(key_detect._pc_profile(audio))), 0)  # C
        np.testing.assert_array_equal(key_detect._pc_profile(audio[:100]), np.zeros(12))


if __name__ == "__main__":
    unittest.main()
