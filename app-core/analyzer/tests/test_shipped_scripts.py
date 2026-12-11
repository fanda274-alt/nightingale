"""Every analyzer module that the shipped scripts import must be shipped too.

``app-core/src/vendor_scripts.rs`` writes a fixed list of analyzer files next
to the vendored Python; a module missing from that list works in a source
checkout but fails with ModuleNotFoundError on an installed app (pipeline.py
imports tj_transcript at module level, so the whole analyzer would not start).
"""

import ast
import os
import re
import unittest

ANALYZER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_SCRIPTS = os.path.join(os.path.dirname(ANALYZER), "src", "vendor_scripts.rs")


def shipped_files() -> set[str]:
    with open(VENDOR_SCRIPTS, encoding="utf-8") as f:
        text = f.read()
    return set(re.findall(r'\("([A-Za-z0-9_]+\.py)",\s*[A-Z0-9_]+\)', text))


def local_imports(path: str, local: set[str]) -> set[str]:
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module.split(".")[0]]
        else:
            continue
        found.update(n for n in names if n in local)
    return found


class ShippedScriptsTest(unittest.TestCase):
    def test_imports_of_shipped_modules_are_shipped(self):
        local = {
            name[:-3] for name in os.listdir(ANALYZER)
            if name.endswith(".py") and os.path.isfile(os.path.join(ANALYZER, name))
        }
        shipped = shipped_files()
        self.assertIn("server.py", shipped)
        missing = {}
        for name in sorted(shipped):
            for module in local_imports(os.path.join(ANALYZER, name), local):
                if f"{module}.py" not in shipped:
                    missing.setdefault(f"{module}.py", []).append(name)
        self.assertEqual(missing, {}, "imported but not listed in vendor_scripts.rs")

    def test_shipped_files_exist(self):
        for name in shipped_files():
            self.assertTrue(os.path.isfile(os.path.join(ANALYZER, name)), name)


if __name__ == "__main__":
    unittest.main()
