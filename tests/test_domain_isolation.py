from __future__ import annotations

import ast
from pathlib import Path

FORBIDDEN_PREFIXES = ("slipcase", "corkboard", "docket", "homestead", "reference_app")
PKG_ROOT = Path(__file__).resolve().parent.parent / "packages" / "python" / "src" / "joinery"


def test_joinery_never_imports_consumer_domains() -> None:
    violations: list[str] = []
    for py_file in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in FORBIDDEN_PREFIXES:
                        violations.append(f"{py_file}: import {alias.name}")
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.split(".")[0] in FORBIDDEN_PREFIXES
            ):
                violations.append(f"{py_file}: from {node.module} import ...")
    assert not violations, "Domain imports found in joinery:\n" + "\n".join(violations)
