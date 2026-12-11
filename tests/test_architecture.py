"""Architecture guards: what `core/` may and may not import.

`docs/ARCHITECTURE.md` describes `core/` as the Qt-free layer so it can be
used without a display (CLI tools, tests, indexers). A convenience import of
PySide6 for something like a picture size would silently defeat that.
"""

from __future__ import annotations

import ast
import re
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


def test_production_uses_the_explicit_decrypt_dispatcher():
    """All production crypto routes go through `decrypt.py`.

    This guard is updated with PR5-B, not removed: the reader, the indexer
    and the special prefix/legend routes must not import the vendored entry
    point or Twofish128 directly.
    """
    module = (CORE / "esword" / "module.py").read_text(encoding="utf-8")
    indexer = (CORE / "indexer.py").read_text(encoding="utf-8")
    assert "from .decrypt import" in module
    assert "decrypt_payload" in module
    assert "decrypt_blocks" in module
    assert "from .esword.decrypt import" in indexer
    assert "from .esword.sqliteplus import decrypt_payload" not in indexer
    assert "from .sqliteplus import DEFAULT_SQLITEPLUS_KEY" not in module
    assert "from .sqliteplus import decrypt_payload" not in module


def test_direct_decrypt_payload_imports_stay_in_the_dispatcher():
    """Only the dispatcher may select the vendored entry point.

    `sqliteplus.py` defines it; `decrypt.py` is the one production consumer.
    Any other core file would bypass the policy and the diagnostics.
    """
    allowed = {CORE / "esword" / "decrypt.py", CORE / "esword" / "sqliteplus.py"}
    offenders = []
    for path in CORE.rglob("*.py"):
        if path in allowed:
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(
            r"from\s+\.(?:esword\.)?sqliteplus\s+import[^\n]*\bdecrypt_payload\b",
            text,
        ):
            offenders.append(str(path.relative_to(CORE)))
        if "sqliteplus.decrypt_payload" in text:
            offenders.append(str(path.relative_to(CORE)))
    assert not offenders, (
        "production code must call decrypt.py, not sqliteplus.decrypt_payload:\n"
        + "\n".join(sorted(offenders))
    )


def test_native_backend_is_imported_only_by_the_dispatcher():
    """Keep the dispatcher/backend boundary explicit."""
    allowed = {CORE / "esword" / "decrypt.py", CORE / "esword" / "native_crypto.py"}
    offenders = []
    for path in CORE.rglob("*.py"):
        if path in allowed:
            continue
        text = path.read_text(encoding="utf-8")
        if "native_crypto" in text:
            offenders.append(str(path.relative_to(CORE)))
    assert not offenders, (
        "native_crypto.py must stay behind decrypt.py:\n" + "\n".join(offenders)
    )


def test_direct_twofish_is_limited_to_the_backend_layer():
    """Consumers use the dispatcher; only the backend layer may call Twofish."""
    allowed = {
        CORE / "esword" / "twofish.py",
        CORE / "esword" / "sqliteplus.py",
        CORE / "esword" / "native_crypto.py",
    }
    offenders = []
    for path in CORE.rglob("*.py"):
        if path in allowed:
            continue
        if "Twofish128" in path.read_text(encoding="utf-8"):
            offenders.append(str(path.relative_to(CORE)))
    assert not offenders, (
        "only the vendored core, the probe and the documented special routes "
        "may use Twofish128 directly:\n" + "\n".join(offenders)
    )
