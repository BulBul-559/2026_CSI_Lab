"""Check dependency direction without importing any experimental scripts."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_production_does_not_import_experiment_or_tool_entry_points():
    forbidden = {"tests", "tools", "experiments"} | {p.stem for p in ROOT.glob("*.py")}
    for path in (ROOT / "csi_lab").rglob("*.py"):
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [item.name for item in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                modules = [node.module]
            else:
                continue
            assert not {name.split(".")[0] for name in modules} & forbidden, (
                path,
                node.lineno,
            )


def test_tools_do_not_need_test_modules():
    for path in (ROOT / "tools").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(("test_", "tests.")), path
            if isinstance(node, ast.Import):
                assert not any(
                    m.name.startswith(("test_", "tests.")) for m in node.names
                ), path
