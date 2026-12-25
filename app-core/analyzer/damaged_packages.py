"""Names the Python packages in a folder that a power cut left damaged.

Setup runs this file with a bare Python, not with the analyzer's packages:

    python damaged_packages.py <a venv, or uv's cache>

uv does not flush what it unpacks, neither into a venv nor into its cache. After
a power cut files are missing or full of zeros although their package counts as
installed, and a venv made anew gets the same files from the cache again.
"""

import base64
import csv
import hashlib
import sys
from pathlib import Path

# Where packages lie in a venv (Windows, elsewhere) and in uv's cache.
PLACES = ("Lib/site-packages", "lib/python*/site-packages", "archive-v*/*")
TAIL = 512


def is_whole(path: Path, sha256: str) -> bool:
    try:
        with open(path, "rb") as f:
            f.seek(max(0, f.seek(0, 2) - TAIL))
            if f.read().strip(b"\0"):
                return True
            # Empty, or zeros at the end: a few files are meant to be so.
            f.seek(0)
            digest = hashlib.sha256()
            while block := f.read(1 << 20):
                digest.update(block)
    except OSError:
        return False
    return base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=") == sha256


def is_damaged(info: Path) -> bool:
    """Checks the package of a ``.dist-info`` folder against its file list."""
    try:
        rows = list(csv.reader((info / "RECORD").read_text("utf-8").splitlines()))
    except (OSError, ValueError, csv.Error):
        return True
    files = [(row[0], row[1][len("sha256="):]) for row in rows if len(row) > 1 and row[1].startswith("sha256=")]
    return not files or not all(
        name.startswith("..") or is_whole(info.parent / name, sha256) for name, sha256 in files
    )


def damaged_packages(root: Path) -> set[str]:
    infos = {info.resolve() for place in PLACES for info in root.glob(f"{place}/*.dist-info")}
    return {info.name.split("-")[0] for info in infos if is_damaged(info)}


if __name__ == "__main__":
    print("\n".join(sorted(damaged_packages(Path(sys.argv[1])))))
