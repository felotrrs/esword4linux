"""Architecture guards: what `core/` may and may not import.

`docs/ARCHITECTURE.md` describes `core/` as the Qt-free layer so it can be
used without a display (CLI tools, tests, indexers). A convenience import of
PySide6 for something like a picture size would silently defeat that.
"""

from __future__ import annotations

import ast
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "src" / "esword4linux" / "core"


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module.split(".")[0])
            elif node.level:
                # `from .images import ...` inside core/ is fine.
                names.update(alias.name.split(".")[0] for alias in node.names)
    return names


def test_core_does_not_import_pyside6():
    offenders = sorted(
        f"{path.relative_to(CORE)}: {sorted(names & {'PySide6', 'shiboken6'})}"
        for path in CORE.rglob("*.py")
        if (names := _imports(path)) & {"PySide6", "shiboken6"}
    )
    assert not offenders, (
        "core/ must stay Qt-free (see docs/ARCHITECTURE.md); "
        "move the Qt-dependent part to ui/ or read the bytes instead:\n"
        + "\n".join(offenders)
    )
