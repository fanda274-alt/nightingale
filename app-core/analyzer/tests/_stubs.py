"""Shared module stubs for the analyzer tests.

torch, whisperx, soundfile and friends are not installed where the tests run,
and several tests also want to replace an analyzer module (``gpu``,
``whisper_compat``, ...) with a fake. Every stub here is installed for the
length of a ``with`` block and removed afterwards: on exit ``sys.meta_path``
and every entry ``sys.modules`` had before are restored, and every stub, fake
or analyzer module imported inside the block is dropped, so no test can leave
a stub (or a real module that was imported against a stub) behind for another
test module to trip over.

* :func:`stubbed` - context manager: heavy third-party packages become
  permissive stubs, chosen analyzer modules become fakes.
* :func:`load` - import analyzer modules for real against those stubs and
  hand them back; ``sys.modules`` is unchanged afterwards.
* :func:`enter` - keep a :func:`stubbed` block open for one test (setUp).

Analyzer modules with no heavy dependencies (``PURE``) are imported for real
once, up front, so every test module shares the same ``audio``/``resources``
objects (module state such as the active resource profile stays consistent).

A fake analyzer module is built from the real source file: every top-level
function becomes a no-op and every other top-level name exists (``None``), so
``from whisper_compat import <anything it defines>`` keeps working when a
merged branch adds a new import. Pass a dict to override names.
"""

import ast
import importlib
import importlib.abc
import importlib.machinery
import os
import sys
import types
from contextlib import contextmanager
from unittest import mock

TESTS = os.path.dirname(os.path.abspath(__file__))
ANALYZER = os.path.dirname(TESTS)
if ANALYZER not in sys.path:
    sys.path.insert(0, ANALYZER)

# Third-party packages that are heavy or missing in the test environment.
# Inside ``stubbed()`` any import of these (and their submodules) gets a
# permissive stub, installed or not, so the tests behave the same everywhere.
HEAVY = frozenset({
    "audio_separator", "demucs", "huggingface_hub", "jieba", "mutagen", "nemo", "nltk",
    "onnx_asr", "pandas", "soundfile", "speech_recognition", "torch", "torchaudio",
    "transformers", "whisperx", "yt_dlp",
})

# Analyzer modules that import nothing heavy at module level.
PURE = ("resources", "ai_models", "audio", "cjk", "hallucination", "lrc_sync", "chunked_emissions",
        "tj_timing", "song_finder")

for _name in PURE:
    importlib.import_module(_name)


def analyzer_modules() -> list[str]:
    """Names of every analyzer module (non-test ``.py`` next to tests/)."""
    return sorted(f[:-3] for f in os.listdir(ANALYZER) if f.endswith(".py"))


ANALYZER_NAMES = frozenset(analyzer_modules())


def _noop(*_args, **_kwargs):
    return None


class _PermissiveModule(types.ModuleType):
    """A stub package: any attribute is a MagicMock, any submodule imports."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        value = mock.MagicMock(name=f"{self.__name__}.{name}")
        setattr(self, name, value)
        return value


class _HeavyFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, roots):
        self.roots = frozenset(roots)

    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition(".")[0] in self.roots:
            return importlib.machinery.ModuleSpec(fullname, self, is_package=True)
        return None

    def create_module(self, spec):
        return _PermissiveModule(spec.name)

    def exec_module(self, module):
        pass


def _top_level_names(tree: ast.Module):
    """(name, kind) for names a module defines at top level, also inside
    top-level if/try blocks."""
    def walk(body):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield node.name, "function"
            elif isinstance(node, ast.ClassDef):
                bases = [ast.unparse(b) for b in node.bases]
                yield node.name, ("exception" if any(b.endswith(("Error", "Exception")) for b in bases)
                                  else "class")
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    for sub in ast.walk(target):
                        if isinstance(sub, ast.Name):
                            yield sub.id, "value"
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    if alias.name != "*":
                        yield (alias.asname or alias.name).partition(".")[0], "value"
            elif isinstance(node, ast.If):
                yield from walk(node.body)
                yield from walk(node.orelse)
            elif isinstance(node, ast.Try):
                for block in (node.body, node.orelse, node.finalbody, *(h.body for h in node.handlers)):
                    yield from walk(block)
    return walk(tree.body)


def fake_module(name: str, attrs: dict | None = None) -> types.ModuleType:
    """A stand-in for ``name``.

    For an analyzer module, every name its source defines exists: functions
    are no-ops, classes are empty classes (exceptions stay exceptions), other
    names are ``None``. ``attrs`` then overrides or adds names. For anything
    else the module has only ``attrs``.
    """
    module = types.ModuleType(name)
    module.__file__ = f"<fake {name}>"
    path = os.path.join(ANALYZER, name + ".py")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), path)
        for attr, kind in _top_level_names(tree):
            if kind == "function":
                value = _noop
            elif kind == "exception":
                value = type(attr, (Exception,), {"__module__": name})
            elif kind == "class":
                value = type(attr, (), {"__module__": name})
            else:
                value = None
            setattr(module, attr, value)
    module.__dict__.update(attrs or {})
    return module


@contextmanager
def stubbed(fakes: dict | None = None, *, fresh=(), heavy: bool = True):
    """Run a block with stubs installed; put everything back afterwards.

    ``fakes`` maps module names to a ready module object or to a dict of
    attributes for :func:`fake_module`. ``fresh`` names are dropped from
    ``sys.modules`` first so importing them inside the block re-runs them
    against the stubs. With ``heavy`` the packages in :data:`HEAVY` that are
    not in ``fakes`` import as permissive stubs. Whatever is imported inside
    the block that is a stub, a fake or an analyzer module is gone from
    ``sys.modules`` afterwards (callers keep their own references to it).
    """
    fakes = fakes or {}
    saved = dict(sys.modules)
    with mock.patch.object(sys, "meta_path", list(sys.meta_path)):
        try:
            if heavy:
                for name in list(sys.modules):
                    if name.partition(".")[0] in HEAVY and name not in fakes:
                        del sys.modules[name]
                sys.meta_path.insert(0, _HeavyFinder(HEAVY - set(fakes)))
            for name in fresh:
                sys.modules.pop(name, None)
            for name, value in fakes.items():
                sys.modules[name] = value if isinstance(value, types.ModuleType) else fake_module(name, value)
            importlib.invalidate_caches()
            yield
        finally:
            _restore_modules(saved, set(fakes))


def _is_ours(name: str, module) -> bool:
    """A module that must not outlive a stubbed() block: a stub or fake, or
    an analyzer module (it may have bound names from a stub)."""
    if name in ANALYZER_NAMES or name.partition(".")[0] in HEAVY or isinstance(module, _PermissiveModule):
        return True
    path = getattr(module, "__file__", None)
    if not path:
        return False
    return path.startswith("<fake ") or os.path.dirname(os.path.abspath(path)) == ANALYZER


def _restore_modules(saved: dict, fakes: set) -> None:
    """Put ``sys.modules`` back as ``saved`` had it. New entries that are
    stubs, fakes or analyzer modules go; other modules imported meanwhile
    (stdlib, numpy submodules, ...) are real and stay, because some C
    extensions cannot be imported twice in one process."""
    for name in list(sys.modules):
        if name not in saved and (name in fakes or _is_ours(name, sys.modules[name])):
            del sys.modules[name]
    for name, module in saved.items():
        if sys.modules.get(name) is not module:
            sys.modules[name] = module


def load(*names, fakes: dict | None = None, heavy: bool = True):
    """Import analyzer modules ``names`` for real, against stubs.

    All of them are imported in one block (so they share the modules they
    import from each other) and returned: one module, or a tuple for several.
    ``sys.modules`` is left as it was.
    """
    with stubbed(fakes, fresh=names, heavy=heavy):
        modules = tuple(importlib.import_module(name) for name in names)
    return modules[0] if len(modules) == 1 else modules


def enter(test, context):
    """Enter ``context`` for the rest of ``test`` (call from setUp); it is
    exited by unittest's cleanup even when setUp fails half-way."""
    result = context.__enter__()
    test.addCleanup(context.__exit__, None, None, None)
    return result
