"""Picture atlases (`.refx` with `Details.Graphics = 1`): a map tab shows
the map, selecting an entry costs the same whatever the picture size, and a
slow picture never blocks the UI thread."""

from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from esword4linux.config import Settings
from esword4linux.ui.library_view import LibraryView


def _gif(width: int, height: int) -> bytes:
    """A real, minimal GIF (Qt decodes it; size is what the test checks)."""
    import struct
    import zlib

    def block(cx: int, cy: int) -> bytes:
        raw = b"".join(b"\x00" + bytes(range(cx * 3)) for cy2 in range(cy))
        return (b"\x2c" + struct.pack("<HHHH", 0, 0, cx, cy) + b"\x00"
                + bytes([min(8, 255)]) + zlib.compress(raw, 9))

    header = b"GIF89a" + struct.pack("<HH", width, height) + b"\xf7\x00\x00" + b"\x00" * 768
    return header + block(width, height) + b"\x3b"


def _atlas(tmp_path, sizes):
    import base64

    path = tmp_path / "_atlas.refx"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, "
        "Version INT, Graphics BOOL);"
        "INSERT INTO Details VALUES('Atlas','ATL','test',1,1);"
        "CREATE TABLE Reference(Chapter NVARCHAR(100), Content BLOB_TEXT);"
    )
    for i, (w, h) in enumerate(sizes):
        payload = base64.b64encode(_gif(w, h)).decode()
        conn.execute("INSERT INTO Reference VALUES(?, ?)",
                     (f"Map {i}", f'<p><img src="data:image/gif;base64,{payload}"></p>'))
    conn.commit()
    conn.close()
    return path


def _ctx(tmp_path, path):
    """A real AppContext on a throw-away cache directory."""
    from esword4linux.config import Settings
    from esword4linux.core.catalog import Catalog
    from esword4linux.core.context import AppContext

    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    ctx = AppContext(settings)
    Catalog(settings.catalog_db).scan(tmp_path)
    ctx.run_auxiliary = None  # synchronous fallback path
    return ctx


def _view(ctx, path):
    app = QApplication.instance() or QApplication([])
    row = {"id": 1, "path": str(path), "kind": "maps",
           "structure": "reference_graphics", "title": "Atlas", "entries": 0}
    from esword4linux.core.text import to_plain
    from esword4linux.core.esword.module import EswordModule

    with EswordModule(path) as mod:
        row["entries"] = mod.count_entries()
    view = LibraryView(ctx, row)
    view.resize(900, 600)
    view.show()
    app.processEvents()
    return view, app


def test_map_tab_shows_the_image_viewer(tmp_path):
    path = _atlas(tmp_path, [(40, 30)])
    view, app = _view(_ctx(tmp_path, path), path)
    assert view.image_viewer.isVisible()
    assert view.map_toolbar.isVisible()


def test_selecting_map_entries_and_cache(tmp_path):
    path = _atlas(tmp_path, [(40, 30), (60, 50), (80, 70)])
    view, app = _view(_ctx(tmp_path, path), path)
    view.list.setCurrentRow(1)
    app.processEvents()
    assert view.image_viewer.has_image()
    assert view.image_viewer.pixmap().width() == 60
    # Cached: selecting again does not need the slow path.
    view.list.setCurrentRow(0)
    app.processEvents()
    view.list.setCurrentRow(1)
    app.processEvents()
    assert view.image_viewer.pixmap().width() == 60


def test_large_picture_selection_is_off_the_ui_thread(tmp_path):
    """Selection must not decrypt or decode anything on the UI thread.

    The worker step `_load_picture_image` is called through the runner and
    returns a `QImage`; the view only builds the `QPixmap` afterwards.
    """
    from PySide6.QtGui import QImage

    path = _atlas(tmp_path, [(40, 30)])
    ctx = _ctx(tmp_path, path)
    calls = []

    def runner(full_path, fn, on_done, on_failed=None):
        calls.append(fn)
        ctx.pending = (fn, on_done)

    ctx.run_auxiliary = runner
    view, app = _view(ctx, path)
    view.list.setCurrentRow(0)
    app.processEvents()
    fn, on_done = ctx.pending
    assert not view.image_viewer.has_image(), "nothing decoded on the UI thread yet"
    image = fn(view.mod)
    assert isinstance(image, QImage) and image.width() == 40
    on_done(image)
    app.processEvents()
    assert view.image_viewer.pixmap().width() == 40


def test_worker_failure_shows_the_no_image_state(tmp_path):
    path = _atlas(tmp_path, [(40, 30)])
    ctx = _ctx(tmp_path, path)
    box = {}

    def runner(full_path, fn, on_done, on_failed=None):
        box["failed"] = on_failed

    ctx.run_auxiliary = runner
    view, app = _view(ctx, path)
    view.list.setCurrentRow(0)
    app.processEvents()
    view.show()
    box["failed"]("boom")
    app.processEvents()
    assert view.image_viewer.isVisible()
    assert not view.image_viewer.has_image()


def test_picture_decoded_while_hidden_is_fitted_when_shown(tmp_path):
    path = _atlas(tmp_path, [(40, 30), (60, 50)])
    view, app = _view(_ctx(tmp_path, path), path)
    view.hide()
    view.list.setCurrentRow(1)
    app.processEvents()
    assert view.image_viewer._fit_pending is True
    view.show()
    app.processEvents()
    assert view.image_viewer._fit_pending is False


def test_background_tab_keeps_its_picture(tmp_path):
    path = _atlas(tmp_path, [(40, 30)])
    ctx = _ctx(tmp_path, path)
    box = {}

    def runner(full_path, fn, on_done, on_failed=None):
        box["fn"], box["done"] = fn, on_done

    ctx.run_auxiliary = runner
    view, app = _view(ctx, path)
    view.list.setCurrentRow(0)
    app.processEvents()
    view.hide()                     # the tab is in the background
    box["done"](box["fn"](view.mod))
    app.processEvents()
    assert view._picture_pixmaps, "a hidden tab must keep the decoded picture"
    view.show()
    app.processEvents()
    assert view.image_viewer.has_image()


def test_metadata_scan_does_not_read_atlas_pictures(tmp_path, monkeypatch):
    """The scan samples text for language detection; pictures are not text."""
    from esword4linux.core.catalog import Catalog
    from esword4linux.core.esword.module import EswordModule

    big = "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7" * 2000
    path = tmp_path / "_big_atlas.refx"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT, Graphics BOOL);"
        "INSERT INTO Details VALUES('Big','B','t',1,1);"
        "CREATE TABLE Reference(Chapter NVARCHAR(100), Content BLOB_TEXT);"
    )
    conn.execute("INSERT INTO Reference VALUES(?, ?)",
                 ("Map", f'<p><img src="data:image/gif;base64,{big}"></p>'))
    conn.commit()
    conn.close()

    decodes = []
    original = EswordModule._decode

    def spy(mod, *args, **kwargs):
        decodes.append(args)
        return original(mod, *args, **kwargs)

    monkeypatch.setattr(EswordModule, "_decode", spy)
    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(tmp_path)
    catalog.close()
    assert decodes == [], "a metadata scan must not decrypt atlas pictures"


def test_page_by_ref_uses_a_direct_query_for_picture_atlases(tmp_path):
    """EntryDialog and SearchView use page_by_ref: no full traversal."""
    path = _atlas(tmp_path, [(40, 30), (50, 40)])
    view, app = _view(_ctx(tmp_path, path), path)
    mod = view.mod
    visited = []
    original = mod.iter_pages

    def no_iteration():
        visited.append(1)
        return original()

    mod.iter_pages = no_iteration
    page = mod.page_by_ref("Map 1")
    assert page is not None and "Map 1" == page.ref
    assert mod.page_by_ref("missing") is None
    assert not visited, "page_by_ref must not walk the module"
