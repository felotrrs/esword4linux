"""Reference clicks must not mutate the UI when the destination is invalid.

These tests drive the real ``LibraryView``/``RichBrowser`` path with a real
``MainWindow`` and a synthetic library.  They assert the complete navigation
state, not only the parser or the rendered HTML: a malformed or out-of-range
link must not replace a dictionary, switch tabs or create a workspace.
"""

from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QContextMenuEvent, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from esword4linux.config import Settings
from esword4linux.core.books import Reference
from esword4linux.core.catalog import Catalog
from esword4linux.core.context import AppContext
from esword4linux.core.store import ContentStore
from esword4linux.i18n import tr
from esword4linux.ui.main_window import MainWindow

INVALID_HREFS = [
    "ref:NoSuchBook 1:1",
    "ref:Juan 99:1",
    "ref:Juan 3:99",
    "ref:Juan 3:abc",
    "ref:Juan 3:16-",
    "ref:Juan",
    "ref:",
]


def _app():
    return QApplication.instance() or QApplication([])


def _bible(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Bible','TB','test',1);"
        "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
        "INSERT INTO Bible VALUES(1,1,1,'In the beginning');"
        "INSERT INTO Bible VALUES(43,3,16,'For God so loved the world');"
        "INSERT INTO Bible VALUES(43,3,17,'For God sent not his Son');"
        "INSERT INTO Bible VALUES(45,8,28,'And we know that all things work together');"
    )
    conn.commit()
    conn.close()


LINKS_HTML = (
    '<p><a href="ref:NoSuchBook 1:1">NoSuchBook</a> · '
    '<a href="ref:Juan 99:1">Juan 99</a> · '
    '<a href="ref:Juan 3:99">Juan 3:99</a> · '
    '<a href="ref:Juan 3:abc">Juan 3:abc</a> · '
    '<a href="ref:Juan 3:16-">Juan 3:16-</a> · '
    '<a href="ref:Juan">Juan</a> · '
    '<a href="ref:">empty</a> · '
    '<a href="ref:Juan 3:16">Juan 3:16</a></p>'
)


def _reference_book(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, "
        "Version INT, Graphics BOOL);"
        "INSERT INTO Details VALUES('Test References','TR','test',1,0);"
        "CREATE TABLE Reference(Chapter TEXT, Content TEXT);"
    )
    conn.execute("INSERT INTO Reference VALUES('LINKS', ?)", (LINKS_HTML,))
    conn.commit()
    conn.close()


def _dictionary(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Dictionary','TD','test',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
    )
    conn.execute("INSERT INTO Dictionary VALUES('Alpha', ?)", (LINKS_HTML,))
    conn.execute("INSERT INTO Dictionary VALUES('Beta', 'Second definition')")
    conn.commit()
    conn.close()


@pytest.fixture
def window(tmp_path):
    _app()
    modules = tmp_path / "modules"
    modules.mkdir()
    _bible(modules / "bible_test.bblx")
    _dictionary(modules / "dict_test.dctx")
    _reference_book(modules / "refs_test.refx")

    settings = Settings(
        resources_dir=str(modules), cache_dir=str(tmp_path / "cache")
    )
    settings.bible_module = "bible_test.bblx"
    catalog = Catalog(settings.catalog_db)
    catalog.scan(modules)
    catalog.close()
    ContentStore(settings.content_db).close()
    ctx = AppContext(settings)
    win = MainWindow(ctx)
    win.resize(1100, 800)
    win.show()
    _app().processEvents()
    yield win
    win.close()
    win.deleteLater()
    _app().processEvents()


def _open_library(window, rel: str):
    row = window.ctx.catalog.by_rel_path(rel)
    assert row is not None, rel
    ws = window._active_workspace()
    ws.set_main(row)
    window._refresh_open_targets()
    window.tabs.setCurrentIndex(window._workspace_index(ws))
    _app().processEvents()
    assert ws._library is not None
    return ws


def _select(view, ref: str):
    for index in range(view.list.count()):
        item = view.list.item(index)
        if item is not None and item.data(Qt.UserRole) == ref:
            view.list.setCurrentRow(index)
            _app().processEvents()
            return
    raise AssertionError(f"entry not found: {ref!r}")


def _anchor_center(browser, href: str) -> QPoint:
    document = browser.document()
    block = document.begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().anchorHref() == href:
                cursor = QTextCursor(document)
                cursor.setPosition(
                    fragment.position() + max(0, fragment.length() // 2)
                )
                rect = browser.cursorRect(cursor)
                assert rect.isValid(), f"no layout rectangle for {href!r}"
                return rect.center()
            iterator += 1
        block = block.next()
    raise AssertionError(f"anchor not found: {href!r}")


def _click(browser, href: str, button=Qt.MouseButton.LeftButton):
    QTest.mouseClick(
        browser.viewport(), button, Qt.KeyboardModifier.NoModifier,
        _anchor_center(browser, href),
    )
    _app().processEvents()


def _choose_context_menu(browser, href: str, label: str):
    def choose():
        menu = QApplication.activePopupWidget()
        if menu is None:
            return
        for action in menu.actions():
            if action.text() == label:
                menu.setActiveAction(action)
                QTest.keyClick(menu, Qt.Key.Key_Return)
                return

    QTimer.singleShot(0, choose)
    pos = _anchor_center(browser, href)
    browser.contextMenuEvent(
        QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, pos, browser.mapToGlobal(pos)
        )
    )
    _app().processEvents()


def _material(ws):
    """The workspace's own content, independent of which tab is active."""
    return (
        ws.main_rel,
        ws.main_kind,
        ws._library.detail.toPlainText(),
        ws._library.list.currentRow(),
    )


def _snapshot(window, ws):
    return (
        len(window._workspaces),
        window.tabs.currentIndex(),
        *_material(ws),
    )


@pytest.mark.parametrize("href", INVALID_HREFS)
def test_invalid_reference_does_not_touch_the_library_workspace(window, href):
    ws = _open_library(window, "dict_test.dctx")
    _select(ws._library, "Alpha")
    before = _snapshot(window, ws)

    _click(ws._library.detail, href)

    assert _snapshot(window, ws) == before
    assert window.statusBar().currentMessage() == tr("reference.not_found")


def test_invalid_reference_does_not_switch_to_an_existing_bible(window):
    bible = window._active_workspace()
    assert bible.is_bible()
    dictionary = window._add_workspace()
    row = window.ctx.catalog.by_rel_path("dict_test.dctx")
    dictionary.set_main(row)
    window._refresh_open_targets()
    window.tabs.setCurrentIndex(window._workspace_index(dictionary))
    _app().processEvents()
    before = _snapshot(window, dictionary)

    _click(dictionary._library.detail, "ref:Juan 99:1")

    assert _snapshot(window, dictionary) == before
    assert window.tabs.currentWidget() is dictionary


def test_valid_reference_without_a_bible_preserves_the_dictionary(window):
    ws = _open_library(window, "dict_test.dctx")
    original = _material(ws)
    count = len(window._workspaces)

    _click(ws._library.detail, "ref:Juan 3:16")

    assert len(window._workspaces) == count + 1
    # The original tab is still there with exactly its own material.
    assert _material(ws) == original
    current = window.tabs.currentWidget()
    assert current is not ws
    assert current.is_bible()
    assert current.bible._current == Reference(43, 3, 16)


@pytest.mark.parametrize(
    "rel,entry",
    [("dict_test.dctx", "Alpha"), ("refs_test.refx", "LINKS")],
)
def test_valid_reference_preserves_every_non_bible_material(window, rel, entry):
    ws = _open_library(window, rel)
    _select(ws._library, entry)
    original = _material(ws)
    count = len(window._workspaces)

    _click(ws._library.detail, "ref:Juan 3:16")

    assert len(window._workspaces) == count + 1
    assert _material(ws) == original
    assert window.tabs.currentWidget().is_bible()


def test_valid_reference_reuses_an_existing_bible(window):
    bible = window._active_workspace()
    dictionary = window._add_workspace()
    dictionary.set_main(window.ctx.catalog.by_rel_path("dict_test.dctx"))
    window._refresh_open_targets()
    window.tabs.setCurrentIndex(window._workspace_index(dictionary))
    _app().processEvents()
    before = _material(dictionary)
    count = len(window._workspaces)

    _click(dictionary._library.detail, "ref:Juan 3:16")

    assert len(window._workspaces) == count
    assert _material(dictionary) == before
    assert window.tabs.currentWidget() is bible
    assert bible.bible._current == Reference(43, 3, 16)


def test_invalid_middle_click_does_not_create_a_workspace(window):
    ws = _open_library(window, "dict_test.dctx")
    before = _snapshot(window, ws)

    _click(ws._library.detail, "ref:Juan 99:1", Qt.MouseButton.MiddleButton)

    assert _snapshot(window, ws) == before


def test_invalid_context_menu_new_workspace_is_refused(window):
    ws = _open_library(window, "dict_test.dctx")
    before = _snapshot(window, ws)

    _choose_context_menu(
        ws._library.detail,
        "ref:Juan 99:1",
        tr("menu.reference.open_new_workspace"),
    )

    assert _snapshot(window, ws) == before


def test_invalid_bible_search_hit_does_not_replace_a_dictionary(window):
    ws = _open_library(window, "dict_test.dctx")
    before = _snapshot(window, ws)
    row = window.ctx.catalog.by_rel_path("bible_test.bblx")

    window._open_hit(row["id"], "43:99:1", "bible")
    _app().processEvents()

    assert _snapshot(window, ws) == before
    assert tr("reference.not_found") in window.statusBar().currentMessage()
