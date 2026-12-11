"""Tests for analyzer I/O that broke on Korean Windows: subprocess output
decoding, cache files written in place, and temp folders left behind.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``.
"""

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ANALYZER = os.path.dirname(HERE)
sys.path.insert(0, ANALYZER)

import audio  # noqa: E402


class RunFfmpegDecodingTest(unittest.TestCase):
    def test_utf8_error_survives_a_non_utf8_locale(self):
        """ffmpeg's stderr is UTF-8; a cp949 (here: ASCII) locale must not
        turn the real error into a UnicodeDecodeError."""
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "ffmpeg")
            with open(fake, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent("""\
                    #!/bin/sh
                    printf '%s\\n' 'C:\\노래\\아이유 - 좋은 날.m4a: No such file or directory' >&2
                    exit 1
                    """))
            os.chmod(fake, 0o755)
            script = textwrap.dedent(f"""\
                import sys
                sys.path.insert(0, {ANALYZER!r})
                import locale, audio
                print(locale.getpreferredencoding(False), file=sys.stderr)
                try:
                    audio.run_ffmpeg(["-i", "x"], "Audio decode")
                except RuntimeError as e:
                    sys.stdout.buffer.write(str(e).encode("utf-8"))
                """)
            env = dict(os.environ, FFMPEG_PATH=fake, LC_ALL="C", LANG="C",
                       PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
            proc = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            out = proc.stdout.decode("utf-8")
            self.assertIn("Audio decode failed (ffmpeg exit 1)", out)
            self.assertIn("아이유 - 좋은 날.m4a", out)


if __name__ == "__main__":
    unittest.main()
