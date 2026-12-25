"""Which language a song without lyrics is taken to be sung in.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``. Whisper
is faked.
"""

import os
import sys
import types
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import language  # noqa: E402

SR = 16000


def detected(*windows):
    """The language of a song whose 30 s windows Whisper hears as ``windows``."""
    heard = iter(windows)
    whisper = types.SimpleNamespace(
        feat_kwargs={}, encode=lambda segment: None,
        model=types.SimpleNamespace(detect_language=lambda _: [[(f"<|{lang}|>", prob)]
                                                               for lang, prob in [next(heard)]]),
    )
    audio = types.ModuleType("whisperx.audio")
    audio.log_mel_spectrogram = lambda chunk, n_mels, padding: None
    with mock.patch.dict(sys.modules, {"whisperx": types.ModuleType("whisperx"), "whisperx.audio": audio}):
        return language.detect_language_multiwindow(
            types.SimpleNamespace(model=whisper), np.zeros(int(90 * SR), dtype=np.float32))


class SongLanguageTest(unittest.TestCase):
    def test_a_korean_song_with_an_english_chorus_is_korean(self):
        # As English, Whisper leaves the Korean verses out.
        self.assertEqual(detected(("ko", 0.92), ("en", 1.0), ("en", 0.87), ("en", 1.0)), "ko")
        self.assertEqual(detected(("en", 1.0), ("en", 0.8), ("en", 0.79), ("ja", 0.91)), "ja")

    def test_an_english_song_stays_english(self):
        self.assertEqual(detected(("en", 1.0), ("en", 0.9), ("en", 0.9), ("en", 0.9)), "en")
        # Humming or a guitar solo that Whisper makes little of.
        self.assertEqual(detected(("ko", 0.45), ("en", 0.9), ("en", 0.9), ("en", 0.9)), "en")
        self.assertEqual(detected(("fr", 0.9), ("en", 0.9), ("en", 0.9), ("en", 0.9)), "en")

    def test_other_languages_go_by_all_windows(self):
        self.assertEqual(detected(("ja", 0.8), ("ko", 0.8), ("ko", 0.8), ("ko", 0.8)), "ko")


if __name__ == "__main__":
    unittest.main()
