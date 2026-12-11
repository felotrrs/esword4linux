#!/usr/bin/env python3
"""Offscreen UI probe for the atlas/reference QA modules.

This complements `qa/audit.py`: it drives the real `LibraryView` selection
path, including the worker callback contract, but never replaces the owner's
manual GUI validation. Heavy atlas entries (`QA-ATL-08`, `QA-ATL-10`) are
skipped here and covered by the core audit / isolated memory tests.

Usage:
    QT_QPA_PLATFORM=offscreen .venv/bin/python qa/ui_audit.py \
        --modules qa/modules --out /tmp/qa-ui-current.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# A manual QA probe must never touch the owner's normal profile.
os.environ.setdefault("XDG_CONFIG_HOME", "/tmp/esword-qa-ui-config")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/esword-qa-ui-cache-home")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QTextCursor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from qa.cases import ATLAS_CASES, TEXT_CASES  # noqa: E402

SKIP_ATLAS = {"QA-ATL-08", "QA-ATL-10"}


def _app():
    return QApplication.instance() or QApplication([])


def _sync_runner(path: str, fn, on_done, on_failed=None):
    """Run the worker callback synchronously, preserving the failure contract."""
    from esword4linux.core.esword.module import EswordModule

    try:
        with EswordModule(path) as mod:
            result = fn(mod)
    except Exception as exc:  # noqa: BLE001 — this is the observation
        if on_failed is not None:
            on_failed(f"{type(exc).__name__}: {exc}")
        return
    on_done(result)


def _context(modules: Path, cache: Path):
    from esword4linux.config import Settings
    from esword4linux.core.catalog import Catalog
    from esword4linux.core.context import AppContext

    settings = Settings(resources_dir=str(modules), cache_dir=str(cache))
    cache.mkdir(parents=True, exist_ok=True)
    _scan_catalog(settings, modules)
    ctx = AppContext(settings)
    ctx.run_auxiliary = _sync_runner
    return ctx


def _scan_catalog(settings, modules: Path) -> None:
    from esword4linux.core.catalog import Catalog

    catalog = Catalog(settings.catalog_db)
    catalog.scan(modules)
    catalog.close()


def _find_row(view, case_id: str) -> int:
    for row in range(view.list.count()):
        item = view.list.item(row)
        text = item.text() if item is not None else ""
        if text.split("|", 1)[0].strip() == case_id:
            return row
    return -1


def _probe_atlas(ctx, filename: str, cases) -> list[dict]:
    from esword4linux.ui.library_view import LibraryView

    row = ctx.catalog.by_rel_path(filename)
    if row is None:
        return [{"case_id": case.case_id, "module": filename,
                 "status": "missing-module"} for case in cases]
    view = LibraryView(ctx, row)
    view.resize(1000, 700)
    view.show()
    _app().processEvents()
    results: list[dict] = []
    for case in cases:
        if case.case_id in SKIP_ATLAS:
            results.append({
                "case_id": case.case_id, "module": filename,
                "status": "core-only", "observed": "not driven offscreen",
            })
            continue
        index = _find_row(view, case.case_id)
        if index < 0:
            results.append({"case_id": case.case_id, "module": filename,
                            "status": "missing-entry"})
            continue
        started = time.monotonic()
        try:
            view.list.setCurrentRow(index)
            _app().processEvents()
            has_image = view.image_viewer.has_image()
            pixmap = view.image_viewer.pixmap()
            detail = view.detail.toPlainText()[:120].replace("\n", " ")
            status = "image" if has_image else "no-image"
            results.append({
                "case_id": case.case_id,
                "module": filename,
                "status": status,
                "observed": detail,
                "image_width": pixmap.width(),
                "image_height": pixmap.height(),
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            })
        except Exception as exc:  # noqa: BLE001
            results.append({
                "case_id": case.case_id,
                "module": filename,
                "status": "exception",
                "observed": f"{type(exc).__name__}: {exc}",
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            })
    view.close()
    view.deleteLater()
    _app().processEvents()
    return results


def _probe_text(ctx, filename: str, cases) -> list[dict]:
    from esword4linux.ui.library_view import LibraryView

    row = ctx.catalog.by_rel_path(filename)
    if row is None:
        return [{"case_id": case.case_id, "module": filename,
                 "status": "missing-module"} for case in cases]
    view = LibraryView(ctx, row)
    view.resize(1000, 700)
    view.show()
    _app().processEvents()
    results: list[dict] = []
    for case in cases:
        index = _find_row(view, case.case_id)
        if index < 0:
            results.append({"case_id": case.case_id, "module": filename,
                            "status": "missing-entry"})
            continue
        try:
            view.list.setCurrentRow(index)
            _app().processEvents()
            html = view.detail.toHtml()
            widths = [
                int(value) for value in re.findall(
                    r'<img\b[^>]*\bwidth="(\d+)"', html, re.I
                )
            ]
            results.append({
                "case_id": case.case_id,
                "module": filename,
                "status": "rendered",
                "images": html.count("<img"),
                "image_widths": widths,
                "chars": len(view.detail.toPlainText()),
            })
        except Exception as exc:  # noqa: BLE001
            results.append({
                "case_id": case.case_id,
                "module": filename,
                "status": "exception",
                "observed": f"{type(exc).__name__}: {exc}",
            })
    view.close()
    view.deleteLater()
    _app().processEvents()
    return results


def _wait_until(predicate, timeout: float = 15.0) -> bool:
    app = _app()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _anchor_center(browser, href: str) -> QPoint | None:
    document = browser.document()
    block = document.begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if (fragment.isValid()
                    and fragment.charFormat().anchorHref() == href):
                cursor = QTextCursor(document)
                cursor.setPosition(
                    fragment.position() + max(0, fragment.length() // 2)
                )
                rect = browser.cursorRect(cursor)
                return rect.center() if rect.isValid() else None
            iterator += 1
        block = block.next()
    return None


def _state(window, ws) -> dict:
    return {
        "workspaces": len(window._workspaces),
        "active_index": window.tabs.currentIndex(),
        "main_rel": ws.main_rel,
        "status": window.statusBar().currentMessage(),
    }


def _probe_reference_actions(modules: Path, cache: Path) -> list[dict]:
    """Click every rendered ref: link and record the complete UI state."""
    from esword4linux.config import Settings
    from esword4linux.core.catalog import Catalog
    from esword4linux.core.context import AppContext
    from esword4linux.ui.main_window import MainWindow

    probe_cache = cache / "reference-actions"
    probe_cache.mkdir(parents=True, exist_ok=True)
    settings = Settings(resources_dir=str(modules), cache_dir=str(probe_cache))
    settings.bible_module = "esword4linux-QA-Reference-Bible.bblx"
    _scan_catalog(settings, modules)
    window = MainWindow(AppContext(settings))
    window.resize(1100, 800)
    window.show()
    _app().processEvents()

    row = window.ctx.catalog.by_rel_path("esword4linux-QA-References.refx")
    if row is None:
        window.close()
        return [{"status": "missing-module", "module": "references"}]
    ws = window._active_workspace()
    ws.set_main(row)
    window._refresh_open_targets()
    window.tabs.setCurrentIndex(window._workspace_index(ws))
    _app().processEvents()

    results: list[dict] = []
    for case in TEXT_CASES:
        if case.expected_reference is None:
            continue
        # A previous valid click may have replaced this workspace in a broken
        # tree; start every case from the references module.
        ws.set_main(row)
        window._refresh_open_targets()
        window.tabs.setCurrentWidget(ws)
        _app().processEvents()
        index = _find_row(ws._library, case.case_id)
        if index < 0:
            results.append({"case_id": case.case_id, "status": "missing-entry"})
            continue
        ws._library.list.setCurrentRow(index)
        _app().processEvents()
        browser = ws._library.detail
        hrefs = []
        block = browser.document().begin()
        while block.isValid():
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                if fragment.isValid():
                    href = fragment.charFormat().anchorHref()
                    if href.startswith("ref:") and href not in hrefs:
                        hrefs.append(href)
                iterator += 1
            block = block.next()
        if not hrefs:
            results.append({
                "case_id": case.case_id,
                "status": "no-ref-link",
                "expected_reference": case.expected_reference,
            })
            continue
        for href in hrefs[:2]:
            pos = _anchor_center(browser, href)
            if pos is None:
                results.append({
                    "case_id": case.case_id, "href": href,
                    "status": "no-anchor-rect",
                })
                continue
            before = _state(window, ws)
            QTest.mouseClick(
                browser.viewport(), Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier, pos,
            )
            _app().processEvents()
            after = _state(window, ws)
            material_before = {
                key: value for key, value in before.items() if key != "status"
            }
            material_after = {
                key: value for key, value in after.items() if key != "status"
            }
            results.append({
                "case_id": case.case_id,
                "href": href,
                "expected_reference": case.expected_reference,
                "before": before,
                "after": after,
                "material_unchanged": material_before == material_after,
                "unchanged": before == after,
            })
            window.tabs.setCurrentWidget(ws)
            _app().processEvents()
    window.close()
    window.deleteLater()
    _app().processEvents()
    return results


def _restore_modules(modules: Path) -> Path:
    """A temporary library with the QA modules plus one dictionary."""
    import sqlite3

    target = Path(tempfile.mkdtemp(prefix="esword-qa-restore-"))
    # The catalog scanner does not follow symlinks, so use real copies here.
    for source in modules.glob("esword4linux-QA-*"):
        shutil.copy2(source, target / source.name)
    dict_path = target / "QA-Restore.dctx"
    conn = sqlite3.connect(dict_path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('QA Restore Dictionary','QA-R','synthetic',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
        "INSERT INTO Dictionary VALUES('Alpha','First definition');"
        "INSERT INTO Dictionary VALUES('Beta','Second definition');"
    )
    conn.commit()
    conn.close()
    return target


def _probe_restore(modules: Path, cache: Path) -> dict:
    """Restore a dictionary and an atlas, then change their content."""
    from esword4linux.config import Settings
    from esword4linux.core.catalog import Catalog
    from esword4linux.core.context import AppContext
    from esword4linux.ui.main_window import MainWindow

    library = _restore_modules(modules)
    probe_cache = cache / "session-restore"
    probe_cache.mkdir(parents=True, exist_ok=True)
    settings = Settings(resources_dir=str(library), cache_dir=str(probe_cache))
    settings.bible_module = "esword4linux-QA-Reference-Bible.bblx"
    _scan_catalog(settings, library)

    first = MainWindow(AppContext(settings))
    _app().processEvents()
    dict_row = first.ctx.catalog.by_rel_path("QA-Restore.dctx")
    atlas_row = first.ctx.catalog.by_rel_path("esword4linux-QA-Stress-Test.refx")
    first_ws = first._active_workspace()
    first_ws.set_main(dict_row)
    atlas_ws = first._add_workspace()
    atlas_ws.set_main(atlas_row)
    first._save_state()
    first.close()
    first.deleteLater()
    _app().processEvents()

    second = MainWindow(AppContext(settings))
    second.resize(1100, 800)
    second.show()
    _app().processEvents()
    restored = {
        "workspaces": [ws.main_rel for ws in second._workspaces],
    }
    dict_ws = next(
        (ws for ws in second._workspaces if ws.main_rel == "QA-Restore.dctx"),
        None,
    )
    atlas_ws = next(
        (ws for ws in second._workspaces
         if ws.main_rel == "esword4linux-QA-Stress-Test.refx"),
        None,
    )
    if dict_ws is not None:
        second.tabs.setCurrentWidget(dict_ws)
        _app().processEvents()
        before = dict_ws._library.detail.toPlainText()
        index = next(
            (i for i in range(dict_ws._library.list.count())
             if dict_ws._library.list.item(i).text() == "Beta"),
            -1,
        )
        if index >= 0:
            dict_ws._library.list.setCurrentRow(index)
            _app().processEvents()
        restored["dictionary"] = {
            "before": before[:80],
            "after": dict_ws._library.detail.toPlainText()[:80],
            "changed": "Second definition" in dict_ws._library.detail.toPlainText(),
        }
    if atlas_ws is not None:
        second.tabs.setCurrentWidget(atlas_ws)
        _app().processEvents()
        index = _find_row(atlas_ws._library, "QA-ATL-01")
        if index >= 0:
            atlas_ws._library.list.setCurrentRow(index)
            _wait_until(
                lambda: (
                    atlas_ws._library._picture_pending is None
                    and atlas_ws._library.image_viewer.has_image()
                ),
                timeout=20,
            )
        pixmap = atlas_ws._library.image_viewer.pixmap()
        restored["atlas"] = {
            "width": pixmap.width(),
            "height": pixmap.height(),
            "has_image": not pixmap.isNull(),
        }
    second.close()
    second.deleteLater()
    _app().processEvents()
    return restored


def _probe_restore_stress(modules: Path, cache: Path) -> dict:
    """Restore more workspaces than the module cache can keep open."""
    import sqlite3

    from esword4linux.config import Settings
    from esword4linux.core.catalog import Catalog
    from esword4linux.core.context import AppContext
    from esword4linux.ui.main_window import MainWindow

    library = _restore_modules(modules)
    dictionary_rels = ["QA-Restore.dctx"]
    for index in range(1, 15):
        rel = f"QA-Restore-{index}.dctx"
        dictionary_rels.append(rel)
        conn = sqlite3.connect(library / rel)
        conn.executescript(
            "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
            f"INSERT INTO Details VALUES('QA Restore {index}','QR{index}','synthetic',1);"
            "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
            "INSERT INTO Dictionary VALUES('Alpha','First definition');"
            "INSERT INTO Dictionary VALUES('Beta','Second definition');"
        )
        conn.commit()
        conn.close()

    probe_cache = cache / "session-restore-stress"
    probe_cache.mkdir(parents=True, exist_ok=True)
    settings = Settings(resources_dir=str(library), cache_dir=str(probe_cache))
    settings.bible_module = "esword4linux-QA-Reference-Bible.bblx"
    _scan_catalog(settings, library)

    first = MainWindow(AppContext(settings))
    _app().processEvents()
    first_ws = first._active_workspace()
    first_ws.set_main(first.ctx.catalog.by_rel_path(dictionary_rels[0]))
    first._refresh_open_targets()
    # The map is deliberately old enough to be evicted by the later workspaces
    # and the Strong/commentary probes performed while restoring a Bible tab.
    maps_row = first.ctx.catalog.by_rel_path("esword4linux-QA-Maps.mapx")
    maps_ws = first._add_workspace()
    maps_ws.set_main(maps_row)
    for rel in dictionary_rels[1:]:
        row = first.ctx.catalog.by_rel_path(rel)
        ws = first._add_workspace()
        ws.set_main(row)
        first._refresh_open_targets()
    atlas_row = first.ctx.catalog.by_rel_path("esword4linux-QA-Stress-Test.refx")
    atlas_ws = first._add_workspace()
    atlas_ws.set_main(atlas_row)
    first._save_state()
    first.close()
    first.deleteLater()
    _app().processEvents()

    second = MainWindow(AppContext(settings))
    second.resize(1100, 800)
    second.show()
    _app().processEvents()
    result = {
        "workspaces": len(second._workspaces),
        "dictionary": {"changed": False},
        "atlas": {"has_image": False},
    }
    dict_ws = next(
        (ws for ws in second._workspaces if ws.main_rel == dictionary_rels[0]),
        None,
    )
    if dict_ws is not None:
        second.tabs.setCurrentWidget(dict_ws)
        _app().processEvents()
        index = next(
            (i for i in range(dict_ws._library.list.count())
             if dict_ws._library.list.item(i).text() == "Beta"),
            -1,
        )
        if index >= 0:
            dict_ws._library.list.setCurrentRow(index)
            _app().processEvents()
        result["dictionary"] = {
            "changed": "Second definition" in dict_ws._library.detail.toPlainText(),
            "observed": dict_ws._library.detail.toPlainText()[:80],
        }
    atlas_ws = next(
        (ws for ws in second._workspaces
         if ws.main_rel == "esword4linux-QA-Stress-Test.refx"),
        None,
    )
    if atlas_ws is not None:
        second.tabs.setCurrentWidget(atlas_ws)
        _app().processEvents()
        index = _find_row(atlas_ws._library, "QA-ATL-01")
        if index >= 0:
            atlas_ws._library.list.setCurrentRow(index)
            _wait_until(
                lambda: (
                    atlas_ws._library._picture_pending is None
                    and atlas_ws._library.image_viewer.has_image()
                ),
                timeout=20,
            )
        pixmap = atlas_ws._library.image_viewer.pixmap()
        result["atlas"] = {
            "has_image": not pixmap.isNull(),
            "width": pixmap.width(),
            "height": pixmap.height(),
        }
    maps_ws = next(
        (ws for ws in second._workspaces
         if ws.main_rel == "esword4linux-QA-Maps.mapx"),
        None,
    )
    if maps_ws is not None:
        second.tabs.setCurrentWidget(maps_ws)
        _app().processEvents()
        index = _find_row(maps_ws._library, "QA-MAP-04")
        if index >= 0:
            maps_ws._library.list.setCurrentRow(index)
            _wait_until(
                lambda: (
                    maps_ws._library._picture_pending is None
                    and "QA-MAP-04" in maps_ws._library.detail.toPlainText()
                ),
                timeout=20,
            )
        pixmap = maps_ws._library.image_viewer.pixmap()
        result["map"] = {
            "has_image": not pixmap.isNull(),
            "width": pixmap.width(),
            "height": pixmap.height(),
            "current_ref": maps_ws._library._current_ref,
            "detail": maps_ws._library.detail.toPlainText()[:80],
        }
    second.close()
    second.deleteLater()
    _app().processEvents()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modules", type=Path, default=ROOT / "qa" / "modules")
    parser.add_argument("--cache", type=Path, default=Path("/tmp/esword-qa-ui-cache"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--label", default="")
    args = parser.parse_args()
    _app()
    ctx = _context(args.modules, args.cache)
    results = []
    results.extend(_probe_atlas(ctx, "esword4linux-QA-Stress-Test.refx", ATLAS_CASES))
    results.extend(_probe_atlas(ctx, "esword4linux-QA-Stress-Test-Plain.refx", ATLAS_CASES))
    results.extend(_probe_text(ctx, "esword4linux-QA-References.refx", TEXT_CASES))
    interactions = _probe_reference_actions(args.modules, args.cache)
    restore = _probe_restore(args.modules, args.cache)
    restore_stress = _probe_restore_stress(args.modules, args.cache)
    payload = {
        "label": args.label or os.environ.get("QA_AUDIT_LABEL", ""),
        "results": results,
        "interactions": interactions,
        "restore": restore,
        "restore_stress": restore_stress,
    }
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
