"""Every analyzer module imports, and every name one analyzer module imports
from another exists.

Branches are merged separately; this catches a ``from x import name`` whose
``name`` was renamed or never landed, and import cycles between analyzer
modules. Only the heavy third-party packages (torch, whisperx, ...) are
stubbed; the analyzer modules themselves are all real here.
"""

import ast
import importlib
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _stubs import ANALYZER, HEAVY, analyzer_modules, stubbed  # noqa: E402

MODULES = analyzer_modules()


def _imports_from_analyzer(name):
    """(line, module, imported name) for every ``from <analyzer module> import x``
    in ``name``, at module level or inside functions."""
    path = os.path.join(ANALYZER, name + ".py")
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), path)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module in MODULES:
            for alias in node.names:
                yield node.lineno, node.module, alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in MODULES:
                    yield node.lineno, alias.name, None


class ImportEveryModuleTest(unittest.TestCase):
    def test_modules_found(self):
        for name in ("align", "pipeline", "server", "song_finder", "tj_timing", "whisper_compat"):
            self.assertIn(name, MODULES)

    def test_each_module_imports_on_its_own(self):
        """Import each module first, in a clean slate: an import cycle only
        fails when it is entered from a particular module."""
        for name in MODULES:
            with self.subTest(module=name), stubbed(fresh=MODULES):
                importlib.import_module(name)

    def test_all_modules_import_together(self):
        with stubbed(fresh=MODULES):
            for name in MODULES:
                importlib.import_module(name)

    def test_names_imported_between_modules_exist(self):
        """Also covers imports inside functions, which only run later."""
        with stubbed(fresh=MODULES):
            loaded = {name: importlib.import_module(name) for name in MODULES}
            for name in MODULES:
                for line, source, attr in _imports_from_analyzer(name):
                    if attr is None or attr == "*":
                        continue
                    with self.subTest(module=name, line=line, name=f"{source}.{attr}"):
                        self.assertTrue(hasattr(loaded[source], attr),
                                        f"{name}.py:{line} imports {attr!r} from {source}, "
                                        f"which does not define it")


class NoStubLeftBehindTest(unittest.TestCase):
    def test_stubs_are_removed(self):
        before = dict(sys.modules)
        meta_path = list(sys.meta_path)
        with stubbed({"gpu": {}, "whisper_compat": {}}, fresh=MODULES):
            align = importlib.import_module("align")
            import torch  # noqa: F401  (a stub here)
        self.assertEqual(sys.meta_path, meta_path)
        for name, module in before.items():
            self.assertIs(sys.modules.get(name), module, name)
        added = set(sys.modules) - set(before)
        for name in added:
            self.assertNotIn(name, MODULES)
            self.assertNotIn(name.partition(".")[0], HEAVY)
        self.assertNotIn("align", added)
        self.assertIsNotNone(align.align_lyrics)


if __name__ == "__main__":
    unittest.main()
