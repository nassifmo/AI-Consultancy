"""Reviewed fixtures are recognised by exact bytes, so generation must not depend on the platform."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRITERS = [ROOT / "datagen", ROOT / "qa"]


def _text_writes_without_newline(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        keywords = {keyword.arg for keyword in node.keywords}
        if node.func.attr == "write_text" and "newline" not in keywords:
            yield node.lineno
        mode = node.args[0] if node.args and isinstance(node.args[0], ast.Constant) else None
        if node.func.attr == "open" and mode is not None and "w" in str(mode.value) and "b" not in str(mode.value) \
                and "newline" not in keywords:
            yield node.lineno


def test_generators_write_platform_independent_bytes():
    offenders = [f"{path.relative_to(ROOT)}:{line}" for folder in WRITERS for path in folder.rglob("*.py")
                 if "tests" not in path.parts for line in _text_writes_without_newline(path)]
    assert not offenders, "Text writes must set newline= so Windows writes the same bytes: " + ", ".join(offenders)


def test_fixture_line_endings_are_pinned_in_git():
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")
    assert "datagen/datasets/** -text" in attributes
