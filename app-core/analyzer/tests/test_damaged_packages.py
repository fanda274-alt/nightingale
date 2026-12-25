"""Packages a power cut left with missing or zeroed files are found.

Run from ``app-core/analyzer``: ``python -m unittest discover tests``.
"""

import base64
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from damaged_packages import damaged_packages  # noqa: E402

FILES = {"code.py": b"print('hi')\n" * 100, "__init__.py": b"", "table.bin": b"\1" + bytes(4096)}


def install(folder: Path, name: str) -> Path:
    package, info = folder / name, folder / f"{name}-1.0.dist-info"
    package.mkdir(parents=True)
    info.mkdir()
    rows = []
    for file, data in FILES.items():
        (package / file).write_bytes(data)
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        rows.append(f"{name}/{file},sha256={digest},{len(data)}")
    rows += [f"../../bin/{name},sha256=abc,3", f"{name}-1.0.dist-info/RECORD,,"]
    (info / "RECORD").write_text("\n".join(rows))
    return package


class DamagedPackagesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_whole_packages_are_not_named(self):
        for place in ("lib/python3.10/site-packages", "archive-v0/abc"):
            install(self.root / place, "whole_one")
        self.assertEqual(damaged_packages(self.root), set())

    def test_missing_emptied_and_zeroed_files_are_damage(self):
        site = self.root / "Lib" / "site-packages"
        install(site, "whole")
        (install(site, "missing") / "code.py").unlink()
        (install(site, "emptied") / "code.py").write_bytes(b"")
        (install(site, "zeroed") / "code.py").write_bytes(bytes(1200))
        (install(site, "zero_tail") / "code.py").write_bytes(FILES["code.py"][:600] + bytes(600))
        self.assertEqual(damaged_packages(self.root), {"missing", "emptied", "zeroed", "zero_tail"})

    def test_a_file_list_that_is_gone_is_damage(self):
        cache = self.root / "archive-v0"
        for number, record in enumerate((None, b"", bytes(300))):
            install(cache / str(number), f"package{number}")
            path = cache / str(number) / f"package{number}-1.0.dist-info" / "RECORD"
            path.unlink() if record is None else path.write_bytes(record)
        self.assertEqual(damaged_packages(self.root), {"package0", "package1", "package2"})


if __name__ == "__main__":
    unittest.main()
