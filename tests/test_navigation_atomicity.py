"""A failed navigation must not leave partial tabs or replaced resources."""

from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from esword4linux.config import Settings
from esword4linux.core.books import Reference
from esword4linux.core.catalog import Catalog
from esword4linux.core.context import AppContext
from esword4linux.core.store import ContentStore
from esword4linux.i18n import tr
from esword4linux.ui.bible_view import BiblePane
from esword4linux.ui.main_window import MainWindow
from esword4linux.ui.workspace import Workspace


def _app():
    return QApplication.instance() or QApplication([])


def _bible(path, title):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        f"INSERT INTO Details VALUES('{title}','{title}','test',1);"
        "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
        "INSERT INTO Bible VALUES(1,1,1,'In the beginning');"
        "INSERT INTO Bible VALUES(43,3,16,'For God so loved the world');"
        "INSERT INTO Bible VALUES(43,3,17,'For God sent not his Son');"
    )
    conn.commit()
    conn.close()


def _dictionary(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Dictionary','D','test',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
        "INSERT INTO Dictionary VALUES('Alpha','First');"
        "INSERT INTO Dictionary VALUES('Beta','Second');"
    )
    conn.commit()
    conn.close()


@pytest.fixture
def window(tmp_path):
    _app()
    modules = tmp_path / "modules"
    modules.mkdir()
    _bible(modules / "bible_a.bblx", "A")
    _bible(modules / "bible_b.bblx", "B")
    _dictionary(modules / "dict.dctx")
    settings = Settings(
        resources_dir=str(modules), cache_dir=str(tmp_path / "cache")
    )
    settings.bible_module = "bible_a.bblx"
    catalog = Catalog(settings.catalog_db)
    catalog.scan(modules)
    catalog.close()
    ContentStore(settings.content_db).close()
    win = MainWindow(AppContext(settings))
    win.resize(1100, 800)
    win.show()
    _app().processEvents()
    yield win
    win.close()
    win.deleteLater()
    _app().processEvents()


def _row(window, rel):
    row = window.ctx.catalog.by_rel_path(rel)
    assert row is not None
    return row


def _dict_workspace(window):
    ws = window._active_workspace()
    ws.set_main(_row(window, "dict.dctx"))
    window._refresh_open_targets()
    window.tabs.setCurrentWidget(ws)
    _app().processEvents()
    return ws


def _fail_navigation(monkeypatch):
    monkeypatch.setattr(
        BiblePane, "navigate_reference",
        lambda self, ref, **kwargs: False,
    )


def test_open_hit_rolls_back_after_navigation_failure(window, monkeypatch):
    ws = window._active_workspace()
    ws.bible.navigate(Reference(43, 3, 16))
    before = (ws.main_rel, ws.bible._current, len(window._workspaces),
              window.tabs.currentIndex())
    _fail_navigation(monkeypatch)

    window._open_hit(_row(window, "bible_b.bblx")["id"], "43:3:17", "bible")
    _app().processEvents()

    assert (ws.main_rel, ws.bible._current, len(window._workspaces),
            window.tabs.currentIndex()) == before
    assert window.statusBar().currentMessage() == tr("reference.not_found")


def test_open_hit_without_a_bible_does_not_leave_a_tab(window, monkeypatch):
    ws = _dict_workspace(window)
    before = (len(window._workspaces), window.tabs.currentIndex(),
              ws.main_rel, ws.main_kind)
    _fail_navigation(monkeypatch)

    window._open_hit(_row(window, "bible_b.bblx")["id"], "43:3:17", "bible")
    _app().processEvents()

    assert (len(window._workspaces), window.tabs.currentIndex(),
            ws.main_rel, ws.main_kind) == before


def test_navigate_bible_failure_does_not_create_a_tab(window, monkeypatch):
    ws = _dict_workspace(window)
    before = (len(window._workspaces), window.tabs.currentIndex(),
              ws.main_rel, ws.main_kind)
    _fail_navigation(monkeypatch)

    window._navigate_bible(Reference(43, 3, 16))
    _app().processEvents()

    assert (len(window._workspaces), window.tabs.currentIndex(),
            ws.main_rel, ws.main_kind) == before


def test_new_workspace_failure_discards_the_copy(window, monkeypatch):
    before = len(window._workspaces)
    _fail_navigation(monkeypatch)

    window._open_reference_target(Reference(43, 3, 17), "new")
    _app().processEvents()

    assert len(window._workspaces) == before
    assert window.statusBar().currentMessage() == tr("reference.not_found")


def test_open_hit_rolls_back_when_set_main_raises(window, monkeypatch):
    ws = window._active_workspace()
    ws.bible.navigate(Reference(43, 3, 16))
    before = (ws.main_rel, ws.bible._current, len(window._workspaces))
    original = Workspace.set_main

    def flaky(self, row, ref=None):
        if row is not None and row.get("rel_path") == "bible_b.bblx":
            raise RuntimeError("module vanished")
        return original(self, row, ref)

    monkeypatch.setattr(Workspace, "set_main", flaky)
    window._open_hit(_row(window, "bible_b.bblx")["id"], "43:3:17", "bible")
    _app().processEvents()

    assert (ws.main_rel, ws.bible._current, len(window._workspaces)) == before


def test_new_workspace_keep_copy_when_navigation_raises(window, monkeypatch):
    """A raising navigate must not orphan the duplicated tab."""
    before = len(window._workspaces)
    before_active = window.settings.workspace_active

    def boom(self, ref, **kwargs):
        raise RuntimeError("navigation exploded")

    monkeypatch.setattr(BiblePane, "navigate_reference", boom)
    window._open_reference_target(Reference(43, 3, 17), "new")
    _app().processEvents()

    assert len(window._workspaces) == before
    assert window.settings.workspace_active == before_active
    assert window.statusBar().currentMessage() == tr("reference.not_found")


def test_open_hit_creation_failure_preserves_the_dictionary(window, monkeypatch):
    ws = _dict_workspace(window)
    before = (len(window._workspaces), window.tabs.currentIndex(),
              ws.main_rel, ws.main_kind)

    def broken(*_args, **_kwargs):
        raise RuntimeError("cannot create")

    monkeypatch.setattr(MainWindow, "_add_workspace", broken)
    window._open_hit(_row(window, "bible_b.bblx")["id"], "43:3:17", "bible")
    _app().processEvents()

    assert (len(window._workspaces), window.tabs.currentIndex(),
            ws.main_rel, ws.main_kind) == before
    assert window.statusBar().currentMessage() == tr("reference.not_found")
