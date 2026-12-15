"""A reference can be opened here, in a new workspace, or in a given one.

The middle button and the right-click menu of `RichBrowser` report a target;
`MainWindow` decides where the reference lands. The copy path keeps the source
workspace where it was (its reference must not move).
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sqlite3

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from esword4linux.config import Settings
from esword4linux.core.books import Reference
from esword4linux.core.context import AppContext
from esword4linux.core.store import ContentStore
from esword4linux.i18n import tr
from esword4linux.ui.main_window import MainWindow
from esword4linux.ui.rich_browser import RichBrowser


def _app():
    return QApplication.instance() or QApplication([])


def _bible(tmp_path):
    """A tiny Bible so the workspace is a Bible workspace."""
    path = tmp_path / "bible_test.bblx"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Bible','TB','test',1);"
        "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
        "INSERT INTO Bible VALUES(1,1,1,'In the beginning');"
        "INSERT INTO Bible VALUES(43,3,16,'For God so loved the world');"
        "INSERT INTO Bible VALUES(45,8,28,'And we know that all things work together');"
    )
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def window(tmp_path):
    """A MainWindow over a tiny Bible; Qt widgets do not outlive the test."""
    w = _window(tmp_path)
    yield w
    w.close()
    w.deleteLater()
    _app().processEvents()


def _window(tmp_path):
    _app()
    _bible(tmp_path)
    from esword4linux.core.catalog import Catalog

    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(tmp_path)
    settings.bible_module = "bible_test.bblx"
    catalog.close()
    ContentStore(settings.content_db).close()
    return MainWindow(AppContext(settings))


def test_new_workspace_copies_the_layout(window):
    w = window
    source = w._active_workspace()
    source.bible.navigate(Reference(43, 3, 3))
    before = source.state()

    w._open_reference_target(Reference(43, 3, 16), "new")

    assert len(w._workspaces) == 2
    copy = w.tabs.currentWidget()
    assert copy is not source
    # the reference moved only in the copy
    assert (copy.bible._current.book, copy.bible._current.chapter,
            copy.bible._current.verse) == (43, 3, 16)
    assert (source.bible._current.book, source.bible._current.chapter,
            source.bible._current.verse) == (43, 3, 3)
    # the layout came along
    assert copy.state()["main_rel"] == before["main_rel"]
    assert copy.state()["commentary"] == before["commentary"]
    assert copy.state()["parallel"] == before["parallel"]
    # an explicit, distinct name, so it does not get renamed as "workspace A"
    assert copy.name_auto is False
    assert copy.name != source.name


def test_current_target_uses_the_existing_pane(window):
    w = window
    ws = w._active_workspace()
    ws.bible.navigate(Reference(43, 3, 3))
    w._open_reference_target(Reference(1, 1, None), "current")
    assert len(w._workspaces) == 1
    assert ws.bible._current.book == 1


def test_specific_workspace_receives_the_reference(window):
    w = window
    first = w._active_workspace()
    second = w._add_workspace()
    w.tabs.setCurrentWidget(first)

    w._open_reference_target(Reference(45, 8, 28), w._workspace_id(second))

    assert (second.bible._current.book, second.bible._current.chapter,
            second.bible._current.verse) == (45, 8, 28)
    assert first.bible._current.book != 45


def test_open_targets_are_offered_to_workspaces(window):
    w = window
    w._add_workspace()
    names = [label for _id, label in w._workspaces[0].bible.primary._open_targets]
    assert len(names) == len(w._workspaces) >= 2


def test_commentary_browser_middle_click_reaches_the_window(window):
    """The commentary owns its browser; the pane must wire it to MainWindow."""
    _app()
    seen = []
    window._active_workspace().reference_target.connect(
        lambda ref, target: seen.append((ref.book, ref.chapter, ref.verse, target))
    )
    browser = window._active_workspace().bible.commentary.browser
    browser.anchor_middle_clicked.emit("ref:Juan 3:16")
    _app().processEvents()
    assert seen and seen[0] == (43, 3, 16, "new")


def test_middle_click_on_a_citation_asks_for_a_new_workspace(tmp_path):
    _app()
    browser = RichBrowser()
    browser.resize(600, 400)
    browser.setHtml('<p><a href="ref:Juan 3:16">Juan 3:16</a></p>')
    browser.show()
    _app().processEvents()
    # MainWindow forwards the browser event; the pane turns it into a target.
    points = []
    browser.anchor_target_chosen.connect(lambda href, target: points.append((href, target)))
    browser.anchor_middle_clicked.connect(lambda href: browser.anchor_target_chosen.emit(href, "new"))
    # Press on a point that really is over the anchor
    pos = QPoint(8, 8)
    assert browser.anchorAt(pos) == "ref:Juan 3:16"
    event = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress, pos, browser.mapToGlobal(pos),
        Qt.MouseButton.MiddleButton, Qt.MouseButton.MiddleButton,
        Qt.KeyboardModifier.NoModifier,
    )
    browser.mousePressEvent(event)
    assert points == [("ref:Juan 3:16", "new")]


def test_middle_click_outside_a_link_is_ignored(tmp_path):
    _app()
    browser = RichBrowser()
    browser.resize(600, 400)
    browser.setHtml("<p>plain text without links</p>")
    browser.show()
    _app().processEvents()
    seen = []
    browser.anchor_middle_clicked.connect(seen.append)
    pos = QPoint(300, 300)
    event = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress, pos, browser.mapToGlobal(pos),
        Qt.MouseButton.MiddleButton, Qt.MouseButton.MiddleButton,
        Qt.KeyboardModifier.NoModifier,
    )
    browser.mousePressEvent(event)
    assert not seen


def test_current_target_from_a_non_bible_workspace_is_refused(window, tmp_path):
    """`Open here` must not silently move a different workspace's Bible."""
    dic = tmp_path / "dict_current.dctx"
    conn = sqlite3.connect(dic)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('D','D','t',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
        "INSERT INTO Dictionary VALUES('Ab','x');"
    )
    conn.commit()
    conn.close()
    from esword4linux.core.catalog import Catalog

    Catalog(window.ctx.settings.catalog_db).scan(tmp_path)
    row = window.ctx.catalog.by_rel_path("dict_current.dctx")

    reading = window._active_workspace()
    reading.bible.navigate(Reference(43, 3, 3))
    before = reading.bible._current
    dictionary = window._add_workspace()
    dictionary.set_main(row)
    window.tabs.setCurrentIndex(window._workspace_index(dictionary))

    window._open_reference_target(Reference(43, 3, 16), "current")

    assert reading.bible._current == before
    assert window.statusBar().currentMessage() == tr("workspace.not_bible")


def test_main_pane_uses_the_shared_parser(window):
    """`ref:` links go through `reference_for_url` (percent decoding)."""
    pane = window._active_workspace().bible
    pane.navigate(Reference(43, 3, 1))
    pane.primary.anchorClicked.emit(QUrl("ref:Juan%203%3A16"))
    _app().processEvents()
    assert pane._current.verse == 16


def test_citation_pane_left_click_uses_the_shared_parser(window):
    pane = window._active_workspace().bible
    pane.navigate(Reference(43, 3, 1))
    pane.citations.browser.anchorClicked.emit(QUrl("cit:43:3:16"))
    _app().processEvents()
    assert pane._current.verse == 16


def test_middle_click_out_of_range_does_not_move_the_bible(window):
    pane = window._active_workspace().bible
    pane.navigate(Reference(43, 3, 16))
    before = pane._current

    pane.primary.anchor_middle_clicked.emit("ref:Juan 99:1")

    _app().processEvents()
    assert pane._current == before
    assert window.statusBar().currentMessage() == tr("reference.not_found")


def test_new_workspace_is_not_created_for_an_invalid_reference(window):
    count = len(window._workspaces)
    window._open_reference_target(Reference(43, 99, 1), "new")
    assert len(window._workspaces) == count
    assert window.statusBar().currentMessage() == tr("reference.not_found")


def test_specific_workspace_is_not_moved_for_an_invalid_reference(window):
    first = window._active_workspace()
    second = window._add_workspace()
    second.bible.navigate(Reference(43, 3, 16))
    before = second.bible._current

    window._open_reference_target(Reference(43, 99, 1), window._workspace_id(second))

    assert second.bible._current == before
    assert window.statusBar().currentMessage() == tr("reference.not_found")


def test_open_hit_rejects_out_of_range_reference(window):
    pane = window._active_workspace().bible
    pane.navigate(Reference(43, 3, 16))
    before = pane._current
    row = window.ctx.catalog.by_rel_path("bible_test.bblx")
    assert row is not None

    window._open_hit(row["id"], "43:99:1", "bible")
    _app().processEvents()

    assert pane._current == before
    assert window.statusBar().currentMessage() == tr("reference.not_found")
