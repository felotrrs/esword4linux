"""Restored views must recover when AppContext evicts their module.

``AppContext`` keeps a bounded LRU of open modules and closes the evicted
``EswordModule``.  A dictionary or atlas tab restored from a session can
outlive that eviction; the view must ask for the module again instead of
silently operating on a closed SQLite connection.  These tests force the
eviction deterministically with a tiny cache limit.
"""

from __future__ import annotations

import base64
import os
import sqlite3
import struct
import zlib

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from esword4linux.config import Settings
from esword4linux.core.catalog import Catalog
from esword4linux.core.context import AppContext
from esword4linux.core.store import ContentStore
from esword4linux.i18n import tr
from esword4linux.ui.library_view import LibraryView
from esword4linux.ui.main_window import MainWindow
from esword4linux.ui.workspace import Workspace


def _app():
    return QApplication.instance() or QApplication([])


def _dictionary(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Dictionary','TD','test',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
        "INSERT INTO Dictionary VALUES('Alpha','First definition');"
        "INSERT INTO Dictionary VALUES('Beta','Second definition');"
    )
    conn.commit()
    conn.close()


def _bible(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Bible','TB','test',1);"
        "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
        "INSERT INTO Bible VALUES(43,3,16,'For God so loved the world');"
    )
    conn.commit()
    conn.close()


def _gif(width: int, height: int) -> bytes:
    """A real, minimal GIF (Qt decodes it; size is what the test checks)."""

    def block(cx: int, cy: int) -> bytes:
        raw = b"".join(b"\x00" + bytes(range(cx * 3)) for _cy in range(cy))
        return (
            b"\x2c" + struct.pack("<HHHH", 0, 0, cx, cy) + b"\x00"
            + bytes([min(8, 255)]) + zlib.compress(raw, 9)
        )

    header = (
        b"GIF89a" + struct.pack("<HH", width, height)
        + b"\xf7\x00\x00" + b"\x00" * 768
    )
    return header + block(width, height) + b"\x3b"


def _mapx(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Description TEXT, Abbreviation TEXT, "
        "Comments TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Maps','TM','test',1);"
        "CREATE TABLE Graphics(Title TEXT, Details TEXT, Picture BLOB);"
    )
    conn.execute("INSERT INTO Graphics VALUES('Map A','',?)", (_gif(40, 30),))
    conn.execute("INSERT INTO Graphics VALUES('Map B','',?)", (_gif(60, 50),))
    conn.commit()
    conn.close()


def _atlas(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, "
        "Version INT, Graphics BOOL);"
        "INSERT INTO Details VALUES('Test Atlas','TA','test',1,1);"
        "CREATE TABLE Reference(Chapter TEXT, Content TEXT);"
    )
    for title, size in (("Image A", (40, 30)), ("Image B", (60, 50))):
        payload = base64.b64encode(_gif(*size)).decode()
        conn.execute(
            "INSERT INTO Reference VALUES(?,?)",
            (title, f'<p><img src="data:image/gif;base64,{payload}"></p>'),
        )
    conn.commit()
    conn.close()


def _ctx(tmp_path):
    modules = tmp_path / "modules"
    modules.mkdir()
    _dictionary(modules / "dict_a.dctx")
    _dictionary(modules / "dict_b.dctx")
    _bible(modules / "bible_test.bblx")
    _mapx(modules / "maps_test.mapx")
    _atlas(modules / "atlas_test.refx")
    settings = Settings(
        resources_dir=str(modules), cache_dir=str(tmp_path / "cache")
    )
    settings.bible_module = "bible_test.bblx"
    catalog = Catalog(settings.catalog_db)
    catalog.scan(modules)
    catalog.close()
    ContentStore(settings.content_db).close()
    return AppContext(settings)


def _row(ctx, rel):
    row = ctx.catalog.by_rel_path(rel)
    assert row is not None, rel
    return row


def _evict(ctx, rel="dict_b.dctx"):
    """Open another module so the view's held module leaves the tiny cache."""
    mod = ctx.module(_row(ctx, rel))
    assert mod is not None
    return mod


def _select(view, ref):
    for index in range(view.list.count()):
        item = view.list.item(index)
        if item is not None and item.data(0x0100) == ref:  # Qt.UserRole
            view.list.setCurrentRow(index)
            _app().processEvents()
            return
    raise AssertionError(f"entry not found: {ref!r}")


def test_dictionary_view_recovers_after_eviction(tmp_path):
    _app()
    ctx = _ctx(tmp_path)
    ctx.MAX_OPEN_MODULES = 1
    view = LibraryView(ctx, _row(ctx, "dict_a.dctx"))
    assert "First definition" in view.detail.toPlainText()
    stale = view.mod

    _evict(ctx)
    assert stale not in ctx._open.values()

    _select(view, "Beta")

    assert "Second definition" in view.detail.toPlainText()
    assert view.mod is not stale


def test_filter_reload_restores_signals_after_eviction(tmp_path):
    _app()
    ctx = _ctx(tmp_path)
    ctx.MAX_OPEN_MODULES = 1
    view = LibraryView(ctx, _row(ctx, "dict_a.dctx"))
    _evict(ctx)

    view._filter_timer.stop()
    view._load_entries(prefix="B", contains=False)

    assert view.list.signalsBlocked() is False
    assert view.list.count() == 1
    view.list.setCurrentRow(0)
    _app().processEvents()
    assert "Second definition" in view.detail.toPlainText()


def test_mapx_view_changes_image_after_eviction(tmp_path):
    _app()
    ctx = _ctx(tmp_path)
    ctx.MAX_OPEN_MODULES = 1
    view = LibraryView(ctx, _row(ctx, "maps_test.mapx"))
    assert view.image_viewer.pixmap().width() == 40

    _evict(ctx)

    _select(view, "Map B")

    assert view.image_viewer.pixmap().width() == 60


def test_cached_atlas_picture_wins_over_an_older_pending_decode(tmp_path):
    _app()
    ctx = _ctx(tmp_path)
    view = LibraryView(ctx, _row(ctx, "atlas_test.refx"))
    # Construction selected row 0 and used the synchronous fallback; start the
    # race with an empty cache and an explicit worker contract.
    view._picture_pixmaps.clear()
    view._picture_pending = None
    requests = []

    def runner(_path, _fn, on_done, _on_failed=None):
        requests.append((view._picture_pending, on_done))

    ctx.run_auxiliary = runner
    view._request_picture("Image A")       # pending A
    _select(view, "Image B")               # pending B
    pending_b, done_b = requests[-1]
    assert pending_b == "Image B"
    done_b(QImage(60, 50, QImage.Format.Format_RGB32))
    _app().processEvents()
    assert view.image_viewer.pixmap().width() == 60

    # A decode for A is requested, then a cached B is shown while A is still
    # pending.  A's late result must not replace B.
    _select(view, "Image A")
    pending_a, done_a = requests[-1]
    assert pending_a == "Image A"
    _select(view, "Image B")
    done_a(QImage(40, 30, QImage.Format.Format_RGB32))
    _app().processEvents()

    assert view.image_viewer.pixmap().width() == 60
    view.deleteLater()
    _app().processEvents()


def test_restored_dictionary_is_interactive(tmp_path):
    _app()
    modules = tmp_path / "modules"
    modules.mkdir()
    _dictionary(modules / "dict_a.dctx")
    _bible(modules / "bible_test.bblx")
    settings = Settings(
        resources_dir=str(modules), cache_dir=str(tmp_path / "cache")
    )
    settings.bible_module = "bible_test.bblx"
    catalog = Catalog(settings.catalog_db)
    catalog.scan(modules)
    catalog.close()
    ContentStore(settings.content_db).close()

    first = MainWindow(AppContext(settings))
    _app().processEvents()
    ws = first._active_workspace()
    ws.set_main(_row(first.ctx, "dict_a.dctx"))
    first._save_state()
    first.close()
    first.deleteLater()
    _app().processEvents()

    second = MainWindow(AppContext(settings))
    _app().processEvents()
    restored = second._active_workspace()
    assert restored.main_rel == "dict_a.dctx"
    assert restored._library is not None
    _select(restored._library, "Beta")
    assert "Second definition" in restored._library.detail.toPlainText()
    second.close()
    second.deleteLater()
    _app().processEvents()


def test_reload_modules_skips_a_hidden_bible_pane(tmp_path, monkeypatch):
    _app()
    ctx = _ctx(tmp_path)
    ws = Workspace(ctx, "Workspace A", "#4a7fb5")
    ws.set_main(_row(ctx, "dict_a.dctx"))
    calls = []
    monkeypatch.setattr(
        ws.bible, "reload_modules", lambda: calls.append("bible")
    )
    monkeypatch.setattr(
        ws._library, "reload_modules", lambda: calls.append("library")
    )
    ws.reload_modules()
    assert calls == ["library"]


def test_reload_modules_reloads_a_visible_bible_pane(tmp_path, monkeypatch):
    _app()
    ctx = _ctx(tmp_path)
    ws = Workspace(ctx, "Workspace A", "#4a7fb5")
    ws.set_main(_row(ctx, "bible_test.bblx"))
    calls = []
    monkeypatch.setattr(
        ws.bible, "reload_modules", lambda: calls.append("bible")
    )
    ws.reload_modules()
    assert calls == ["bible"]


def test_deferred_restore_waits_for_the_catalog_scan(tmp_path):
    _app()
    modules = tmp_path / "modules"
    modules.mkdir()
    _dictionary(modules / "dict_a.dctx")
    settings = Settings(
        resources_dir=str(modules), cache_dir=str(tmp_path / "cold")
    )
    ctx = AppContext(settings)              # empty catalog
    ws = Workspace(ctx, "Workspace A", "#4a7fb5")
    ws.apply_state({"name": "Workspace A", "main_rel": "dict_a.dctx"})

    assert ws.main_rel == "dict_a.dctx"
    assert ws._library is None
    assert ws._pending_state is not None

    ctx.catalog.scan(modules)
    ws.reload_modules()

    assert ws.main_rel == "dict_a.dctx"
    assert ws.main_kind == "dictionary"
    assert ws._library is not None
    assert ws._pending_state is None
    ws.deleteLater()
    ctx.close_all()
    _app().processEvents()
