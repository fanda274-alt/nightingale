"""The models the user updated to inside the app, in place of the built-in ones.

The app downloads each into a folder and names the folders with every song.
"""

import os

import resources

_folders: dict[str, str] = {}


def use(folders: dict[str, str] | None) -> None:
    global _folders
    _folders = dict(folders or {})


def folder(role: str | None) -> str | None:
    path = _folders.get(role)
    return path if path and os.path.isdir(path) else None


def load(role: str | None, updated, built_in):
    """``updated(folder)`` when there is an updated model for ``role``.

    One that does not load gives way to ``built_in()``: an update must not stop
    songs from being analyzed.
    """
    path = folder(role)
    if path:
        try:
            return updated(path)
        except Exception as e:
            if resources.is_memory_error(e):
                raise
            resources.log(f"{role}: the updated model does not load, using the built-in one: {e!r}")
    return built_in()
