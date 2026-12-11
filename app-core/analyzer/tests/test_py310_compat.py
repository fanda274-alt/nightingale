"""The analyzer ships with a Python 3.10 venv, while the tests may run on a
newer Python. These checks read the analyzer source and fail on syntax or
standard-library names that 3.10 does not have.

It is a static check (no 3.10 interpreter needed), so it covers the common
cases, not every API change: new modules and names, new keyword arguments of
a few functions, 3.11 regex syntax, PEP 701 f-strings and string
annotations joined with ``|`` (evaluated at import on 3.10).
"""

import ast
import io
import os
import re
import sys
import tokenize
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _stubs import ANALYZER, analyzer_modules  # noqa: E402

TARGET = (3, 10)

NEW_MODULES = {"tomllib", "wsgiref.types"}

# module -> names added after 3.10
NEW_NAMES = {
    "typing": {"Self", "LiteralString", "Never", "assert_never", "assert_type", "reveal_type",
               "Required", "NotRequired", "TypeVarTuple", "Unpack", "clear_overloads",
               "get_overloads", "dataclass_transform", "override", "TypeAliasType",
               "get_protocol_members", "is_protocol", "ReadOnly", "TypeIs", "NoDefault"},
    "datetime": {"UTC"},
    "enum": {"StrEnum", "ReprEnum", "EnumCheck", "FlagBoundary", "verify", "member", "nonmember",
             "global_enum", "show_flag_values", "EnumType"},
    "asyncio": {"TaskGroup", "timeout", "timeout_at", "Runner", "Barrier"},
    "contextlib": {"chdir"},
    "hashlib": {"file_digest"},
    "math": {"cbrt", "exp2", "sumprod", "fma"},
    "itertools": {"batched"},
    "operator": {"call"},
    "os": {"process_cpu_count"},
    "os.path": {"splitroot"},
    "sys": {"exception", "set_int_max_str_digits", "get_int_max_str_digits", "monitoring",
            "activate_stack_trampoline", "_is_gil_enabled"},
    "logging": {"getLevelNamesMapping", "getHandlerByName", "getHandlerNames"},
    "copy": {"replace"},
    "warnings": {"deprecated"},
    "re": {"NOFLAG", "PatternError"},
    "statistics": {"kde", "kde_random"},
    "inspect": {"markcoroutinefunction", "getasyncgenstate", "BufferFlags"},
    "pathlib": {"UnsupportedOperation"},
}
NEW_BUILTINS = {"ExceptionGroup", "BaseExceptionGroup", "PythonFinalizationError"}
# Methods added after 3.10 (checked by name, whatever the object).
NEW_METHODS = {"add_note", "is_junction", "with_segments", "full_match", "from_uri"}
# Keyword arguments added after 3.10, by the name of the function called.
NEW_KEYWORDS = {
    "run": {"process_group"}, "Popen": {"process_group"}, "call": {"process_group"},
    "check_call": {"process_group"}, "check_output": {"process_group"},
    "rmtree": {"onexc"},
    "NamedTemporaryFile": {"delete_on_close"},
    "TemporaryDirectory": {"delete"},
    "glob": {"include_hidden", "case_sensitive"}, "iglob": {"include_hidden"},
    "rglob": {"case_sensitive", "recurse_symlinks"}, "match": {"case_sensitive"},
    "relative_to": {"walk_up"},
    "fmean": {"weights"},
    "dataclass": {"weakref_slot"},
}
RE_FUNCS = {"compile", "search", "match", "fullmatch", "sub", "subn", "split", "findall", "finditer"}


def _sources():
    for name in analyzer_modules():
        path = os.path.join(ANALYZER, name + ".py")
        with open(path, encoding="utf-8") as f:
            yield f"{name}.py", f.read()


def _dotted(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _regex_problem(pattern: str):
    """3.11 regex syntax: atomic groups and possessive quantifiers."""
    plain = re.sub(r"\\.", "x", pattern)  # escapes and classes become one plain atom
    plain = re.sub(r"\[\^?\]?[^\]]*\]", "x", plain)
    if "(?>" in plain:
        return "atomic group (?>...)"
    if re.search(r"(?:[*+?]|\{\d*,?\d*\})\+", plain):
        return "possessive quantifier"
    return None


def _fstring_problems(source: str):
    """PEP 701 f-strings (3.12): the enclosing quote reused inside a
    replacement field, a backslash or a comment in an expression part."""
    if not hasattr(tokenize, "FSTRING_START"):  # tokenizer < 3.12 rejects them anyway
        return
    stack = []  # (quote, line)
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.FSTRING_START:
            quote = tok.string.lstrip("rRfFbB")
            if stack and stack[-1][0][0] == quote[0]:
                yield tok.start[0], "f-string reuses its enclosing quote"
            stack.append((quote, tok.start[0]))
        elif tok.type == tokenize.FSTRING_END:
            stack.pop()
        elif stack and tok.type == tokenize.STRING:
            body = tok.string.lstrip("rRbBuU")
            if body[:1] == stack[-1][0][0]:
                yield tok.start[0], "string in f-string reuses its enclosing quote"
            if "\\" in tok.string:
                yield tok.start[0], "backslash inside an f-string expression"
        elif stack and tok.type == tokenize.COMMENT:
            yield tok.start[0], "comment inside an f-string"


def _string_union_annotations(tree):
    """``"Foo" | None`` in an annotation that is evaluated at import."""
    if any(isinstance(n, ast.ImportFrom) and n.module == "__future__"
           and any(a.name == "annotations" for a in n.names) for n in tree.body):
        return
    annotations = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for arg in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]:
                if arg is not None and arg.annotation is not None:
                    annotations.append(arg.annotation)
            if node.returns is not None:
                annotations.append(node.returns)
    for parent in [tree] + [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
        annotations += [n.annotation for n in parent.body if isinstance(n, ast.AnnAssign)]
    for ann in annotations:
        for node in ast.walk(ann):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr) and any(
                    isinstance(side, ast.Constant) and isinstance(side.value, str)
                    for side in (node.left, node.right)):
                yield node.lineno, "string annotation joined with | fails at import on 3.10"


def problems(filename: str, source: str):
    try:
        tree = ast.parse(source, filename, feature_version=TARGET)
    except SyntaxError as e:
        yield e.lineno, f"syntax newer than 3.10: {e.msg}"
        tree = ast.parse(source, filename)

    aliases = {}  # local name -> module it refers to
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in NEW_MODULES:
                    yield node.lineno, f"module {a.name} is new after 3.10"
                if a.asname:
                    aliases[a.asname] = a.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if node.module in NEW_MODULES:
                yield node.lineno, f"module {node.module} is new after 3.10"
            for a in node.names:
                if a.name in NEW_NAMES.get(node.module, ()):
                    yield node.lineno, f"{node.module}.{a.name} is new after 3.10"
                if f"{node.module}.{a.name}" in NEW_NAMES or f"{node.module}.{a.name}" in NEW_MODULES:
                    aliases[a.asname or a.name] = f"{node.module}.{a.name}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            dotted = _dotted(node.value)
            if dotted is not None:
                head, _, rest = dotted.partition(".")
                module = aliases.get(head, head) + ("." + rest if rest else "")
                if node.attr in NEW_NAMES.get(module, ()):
                    yield node.lineno, f"{module}.{node.attr} is new after 3.10"
            if node.attr in NEW_METHODS:
                yield node.lineno, f".{node.attr}() is new after 3.10"
        elif isinstance(node, ast.Name) and node.id in NEW_BUILTINS:
            yield node.lineno, f"{node.id} is new after 3.10"
        elif isinstance(node, ast.Call):
            func = node.func
            fname = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
            for kw in node.keywords:
                if kw.arg in NEW_KEYWORDS.get(fname, ()):
                    yield node.lineno, f"{fname}({kw.arg}=...) is new after 3.10"
            if (isinstance(func, ast.Attribute) and _dotted(func.value) in ("re", "regex")
                    and func.attr in RE_FUNCS and node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                problem = _regex_problem(node.args[0].value)
                if problem:
                    yield node.lineno, f"regex {problem} is new in 3.11"

    yield from _fstring_problems(source)
    yield from _string_union_annotations(tree)


class Python310CompatTest(unittest.TestCase):
    def test_analyzer_source_runs_on_python_310(self):
        found = []
        for filename, source in _sources():
            for line, message in problems(filename, source):
                found.append(f"{filename}:{line}: {message}")
        self.assertEqual(found, [], "\n" + "\n".join(found))

    def test_checker_catches_newer_code(self):
        samples = {
            "try:\n    pass\nexcept* ValueError:\n    pass\n": "syntax",
            "type Pair = tuple[int, int]\n": "syntax",
            "def first[T](xs: list[T]) -> T:\n    return xs[0]\n": "syntax",
            "import tomllib\n": "tomllib",
            "from typing import Self\n": "typing.Self",
            "import datetime\nnow = datetime.datetime.now(datetime.UTC)\n": "datetime.UTC",
            "from datetime import UTC\n": "datetime.UTC",
            "import itertools as it\nit.batched([], 2)\n": "itertools.batched",
            "raise ExceptionGroup('x', [])\n": "ExceptionGroup",
            "try:\n    pass\nexcept Exception as e:\n    e.add_note('x')\n": "add_note",
            "import subprocess\nsubprocess.run(['x'], process_group=0)\n": "process_group",
            "import re\nre.compile(r'a*+b')\n": "possessive",
            "import re\nre.compile(r'(?>ab)c')\n": "atomic",
            "x = {'a': 1}\ns = f\"{x[\"a\"]}\"\n": "f-string",
            "def f(x: 'Foo' | None):\n    pass\n": "string annotation",
        }
        for source, expected in samples.items():
            with self.subTest(source=source):
                found = [m for _, m in problems("sample.py", source)]
                self.assertTrue(any(expected in m for m in found), found)

    def test_checker_allows_310_code(self):
        source = (
            "from __future__ import annotations\n"
            "import re, subprocess, itertools, statistics\n"
            "from dataclasses import dataclass\n"
            "@dataclass(slots=True, kw_only=True)\n"
            "class A:\n    x: int | None = None\n"
            "def f(x: 'Foo' | None) -> list[int] | None:\n"
            "    match x:\n        case None:\n            pass\n"
            "    with (open('a') as a, open('b') as b):\n        pass\n"
            "    re.compile(r'[*+]+\\++(?:x)')\n"
            "    subprocess.run(['x'], check=True)\n"
            "    itertools.pairwise([])\n"
            "    s = f\"{'a'} {x!r:>10}\"\n"
            "    return [n for n in zip([1], [2], strict=True)]\n"
        )
        self.assertEqual(list(problems("sample.py", source)), [])


if __name__ == "__main__":
    unittest.main()
