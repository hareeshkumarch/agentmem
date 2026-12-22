from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOTS = ("server/src", "sdk/src", "mcp/src", "tests", "tools", "benchmark", "examples")
BANNED_MODULES = {"re", "regex"}


def _docstring_nodes(tree: ast.Module) -> list[ast.AST]:
    found: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                found.append(first)
    return found


def check(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    problems = [f"{path}:{node.lineno}: docstring" for node in _docstring_nodes(tree)]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.partition(".")[0] in BANNED_MODULES:
                    problems.append(f"{path}:{node.lineno}: imports {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.partition(".")[0] in BANNED_MODULES:
            problems.append(f"{path}:{node.lineno}: imports from {node.module}")
    return problems


def main() -> int:
    problems: list[str] = []
    for root in ROOTS:
        base = Path(root)
        if base.exists():
            for path in sorted(base.rglob("*.py")):
                problems.extend(check(path))
    for problem in problems:
        print(problem)
    print(f"checked {', '.join(ROOTS)}: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
