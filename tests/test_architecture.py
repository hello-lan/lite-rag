"""项目分层边界：共享层、RAG 核心、工作流和服务层不能形成反向依赖。"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IMPORTS = {
    "common": {"app", "lite_rag", "workflow"},
    "lite_rag": {"app", "workflow"},
    "workflow": {"app"},
}


def imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".", 1)[0])
    return roots


class LayerBoundaryTests(unittest.TestCase):
    def test_packages_do_not_import_upper_layers(self) -> None:
        violations: list[str] = []
        for package, forbidden in FORBIDDEN_IMPORTS.items():
            for path in sorted((ROOT / package).rglob("*.py")):
                for imported in sorted(imported_roots(path) & forbidden):
                    violations.append(
                        f"{path.relative_to(ROOT).as_posix()} imports {imported}"
                    )
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
