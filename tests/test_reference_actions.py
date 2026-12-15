"""Every pane offers the same three reference actions, and the menu is safe.

The review found that the middle click and the menu worked on the main text
but not in the comparison table, the citation pane or the dictionary/book
viewer, that "Open here" was dead outside the main text, and that menu targets
could go stale. These tests drive the real widgets and the real signals.
"""

from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from esword4linux.config import Settings
from esword4linux.core.catalog import Catalog
from esword4linux.core.context import AppContext
from esword4linux.core.store import ContentStore
from esword4linux.core.books import Reference
from esword4linux.ui.rich_browser import RichBrowser


def _app():
    return QApplication.instance() or QApplication([])


def _bible(tmp_path, name="bible_test.bblx", label="TB"):
    path = tmp_path / name
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        f"INSERT INTO Details VALUES('{label}','{label}','test',1);"
        "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
        "INSERT INTO Bible VALUES(1,1,1,'In the beginning');"
        "INSERT INTO Bible VALUES(43,3,16,'For God so loved the world');"
        "INSERT INTO Bible VALUES(43,3,17,'For God sent not his Son');"
    )
    conn.commit()
    conn.close()
    return path


def _window(tmp_path, name="bible_test.bblx"):
    _app()
    _bible(tmp_path, name=name)
    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(tmp_path)
    catalog.close()
    ContentStore(settings.content_db).close()
    settings.bible_module = name
    from esword4linux.ui.main_window import MainWindow

    return MainWindow(AppContext(settings))


@pytest.fixture
def window(tmp_path):
    w = _window(tmp_path)
    yield w
    w.close()
    w.deleteLater()
    _app().processEvents()


def _middle_click(browser, pos=QPoint(8, 8)):
    event = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress, pos, browser.mapToGlobal(pos),
        Qt.MouseButton.MiddleButton, Qt.MouseButton.MiddleButton,
        Qt.KeyboardModifier.NoModifier,
    )
    browser.mousePressEvent(event)


def _link_browser():
    from esword4linux.ui.rich_browser import RichBrowser

    browser = RichBrowser()
    browser.resize(600, 120)
    browser.setHtml('<p><a href="ref:Juan 3:16">Juan 3:16</a></p>')
    browser.show()
    _app().processEvents()
    return browser


# ── menu scope ───────────────────────────────────────────────────────────
def test_menu_is_only_offered_for_reference_links():
    from esword4linux.ui.rich_browser import is_reference_href

    assert is_reference_href("ref:Juan 3:16")
    assert not is_reference_href("http://example.com")
    assert not is_reference_href("strong:G2316")


# ── middle click / menu on each surface ──────────────────────────────────
def _middle_emits(browser) -> list:
    seen = []
    browser.anchor_middle_clicked.connect(lambda href: seen.append(href))
    _middle_click(browser)
    return seen


def test_main_browser_middle_click(window):
    browser = window._active_workspace().bible.primary
    browser.setHtml('<p><a href="ref:Juan 3:16">Juan 3:16</a></p>')
    _app().processEvents()
    assert _middle_emits(browser) == ["ref:Juan 3:16"]


def test_comparison_table_middle_click_reaches_the_window(window):
    """CompareView creates its own browsers: they must be wired too."""
    pane = window._active_workspace().bible
    pane.set_compare_columns(["bible_test.bblx"])
    _app().processEvents()
    seen = []
    pane.reference_target.connect(lambda ref, target: seen.append((ref.verse, target)))
    band = pane.compare_view._bands[0]
    band.browser.setHtml('<p><a href="ref:Juan 3:16">Juan 3:16</a></p>')
    _app().processEvents()
    band.browser.anchor_middle_clicked.emit("ref:Juan 3:16")
    _app().processEvents()
    assert seen == [(16, "new")]


def test_strong_pane_click_navigates(window):
    """Left click opens the verse; middle click must emit exactly once."""
    pane = window._active_workspace().bible
    pane.navigate(Reference(43, 3, 1))
    pane.strong.browser.anchorClicked.emit(QUrl("ref:Juan 3:16"))
    _app().processEvents()
    assert pane._current.verse == 16

    seen = []
    pane.reference_target.connect(lambda ref, target: seen.append((ref.verse, target)))
    pane.strong.browser.anchor_middle_clicked.emit("ref:Juan 3:16")
    _app().processEvents()
    assert seen == [(16, "new")], "the Strong browser must be wired exactly once"


def test_citation_pane_middle_click_reaches_the_window(window):
    """Citation rows use `cit:`, not `ref:`; both must be understood."""
    from esword4linux.core.reflinks import reference_for_url

    ref = reference_for_url("cit:43:3:16")
    assert ref is not None
    assert (ref.book, ref.chapter, ref.verse) == (43, 3, 16)
    assert reference_for_url("cit:43:3:0") == Reference(43, 3, None)

    pane = window._active_workspace().bible
    seen = []
    pane.reference_target.connect(lambda ref, target: seen.append((ref.verse, target)))
    pane.citations.browser.anchor_middle_clicked.emit("cit:43:3:16")
    _app().processEvents()
    assert seen == [(16, "new")]


def test_open_here_navigates_from_every_pane(window):
    """\"Open here\" must not be dead outside the main text."""
    pane = window._active_workspace().bible
    for label, browser, href in (
        ("main", pane.primary, "ref:Juan 3:16"),
        ("commentary", pane.commentary.browser, "ref:Juan 3:16"),
        ("strong", pane.strong.browser, "ref:Juan 3:16"),
        ("citation", pane.citations.browser, "cit:43:3:16"),
        ("compare", pane.compare_view._bands[0].browser, "ref:Juan 3:16"),
    ):
        pane.navigate(Reference(43, 3, 1))
        browser.anchor_target_chosen.emit(href, "current")
        _app().processEvents()
        assert pane._current.verse == 16, label


def test_library_view_middle_click_reaches_the_workspace(window, tmp_path):
    from esword4linux.ui.library_view import LibraryView

    dic = tmp_path / "dict.dctx"
    conn = sqlite3.connect(dic)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('D','D','t',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
        "INSERT INTO Dictionary VALUES('Ab','See Jn 3:16.');"
    )
    conn.commit()
    conn.close()
    catalog = window.ctx.catalog
    settings = window.ctx.settings
    Catalog(settings.catalog_db).scan(tmp_path)
    row = catalog.by_rel_path("dict.dctx") or Catalog(settings.catalog_db).by_rel_path("dict.dctx")
    view = LibraryView(window.ctx, row)
    seen = []
    view.reference_target.connect(lambda ref, target: seen.append((ref.verse, target)))
    view.detail.anchor_middle_clicked.emit("ref:Jn 3:16")
    _app().processEvents()
    assert seen == [(16, "new")]


# ── workspace targets ────────────────────────────────────────────────────
def test_targets_use_stable_ids_and_follow_rename(window):
    first = window._active_workspace()
    second = window._add_workspace()
    wid = window._workspace_id(second)
    assert wid.startswith("ws")
    assert wid in dict(first.bible.primary._open_targets)

    second.name = "Estudio"
    window._refresh_open_targets()
    labels = dict(first.bible.primary._open_targets)
    assert labels[wid] == "Estudio"
    assert window._workspace_id(second) == wid, "rename must not change the id"


def test_closing_a_workspace_removes_it_from_the_menu(window):
    first = window._active_workspace()
    second = window._add_workspace()
    wid = window._workspace_id(second)
    assert wid in dict(first.bible.primary._open_targets)

    index = window._workspace_index(second)
    window._close_tab(index)
    _app().processEvents()
    assert wid not in dict(first.bible.primary._open_targets)


def test_non_bible_workspace_is_not_offered(window, tmp_path):
    """Destinations that cannot show a verse are not listed."""
    dic = tmp_path / "dict2.dctx"
    conn = sqlite3.connect(dic)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('D','D','t',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
        "INSERT INTO Dictionary VALUES('Ab','x');"
    )
    conn.commit()
    conn.close()
    Catalog(window.ctx.settings.catalog_db).scan(tmp_path)
    row = window.ctx.catalog.by_rel_path("dict2.dctx")
    ws = window._add_workspace()
    ws.set_main(row)
    window._refresh_open_targets()
    bible = window._active_workspace()
    labels = [t[1] for t in bible.bible.primary._open_targets]
    assert ws.name not in labels


def test_new_from_a_non_bible_workspace_copies_the_reading_layout(window, tmp_path):
    dic = tmp_path / "dict3.dctx"
    conn = sqlite3.connect(dic)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('D','D','t',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
        "INSERT INTO Dictionary VALUES('Ab','x');"
    )
    conn.commit()
    conn.close()
    Catalog(window.ctx.settings.catalog_db).scan(tmp_path)
    row = window.ctx.catalog.by_rel_path("dict3.dctx")
    reading = window._active_workspace()
    dictionary = window._add_workspace()
    dictionary.set_main(row)
    window.tabs.setCurrentIndex(window._workspace_index(dictionary))

    count = len(window._workspaces)
    window._open_reference_target(Reference(43, 3, 16), "new")
    assert len(window._workspaces) == count + 1
    copy = window.tabs.currentWidget()
    assert copy.is_bible()
    assert copy.bible._current.verse == 16
    assert reading.bible._current.verse != 16


# ── context menu ─────────────────────────────────────────────────────────
def _anchor_center(browser, href: str):
    """Viewport point over the fragment whose anchor is `href`."""
    from PySide6.QtGui import QTextCursor

    document = browser.document()
    block = document.begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().anchorHref() == href:
                cursor = QTextCursor(document)
                cursor.setPosition(fragment.position() + max(0, fragment.length() // 2))
                return browser.cursorRect(cursor).center()
            iterator += 1
        block = block.next()
    raise AssertionError(f"anchor not found: {href!r}")


def _run_context_menu(browser, href: str, label: str) -> list[str]:
    """Open the real menu, choose `label` with the keyboard, return its texts."""
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QContextMenuEvent
    from PySide6.QtTest import QTest

    captured: dict[str, list[str]] = {}

    def choose() -> None:
        menu = QApplication.activePopupWidget()
        if menu is None:
            return
        captured["actions"] = [
            action.text() for action in menu.actions() if not action.isSeparator()
        ]
        for action in menu.actions():
            if action.text() == label:
                menu.setActiveAction(action)
                QTest.keyClick(menu, Qt.Key.Key_Return)
                return

    QTimer.singleShot(0, choose)
    pos = _anchor_center(browser, href)
    browser.contextMenuEvent(
        QContextMenuEvent(QContextMenuEvent.Reason.Mouse, pos, browser.mapToGlobal(pos))
    )
    return captured.get("actions", [])


def test_reference_menu_is_limited_to_reference_links():
    from esword4linux.i18n import tr
    from esword4linux.ui.rich_browser import is_reference_href

    assert is_reference_href("ref:Juan 3:16")
    assert is_reference_href("cit:43:3:16")
    assert not is_reference_href("strong:G2316")
    assert not is_reference_href("https://example.com")
    assert not is_reference_href("ref:Not A Book 1")

    _app()
    browser = RichBrowser()
    browser.resize(600, 120)
    browser.setHtml('<p><a href="ref:Juan 3:16">Juan 3:16</a></p>')
    browser.show()
    _app().processEvents()
    seen = []
    browser.anchor_target_chosen.connect(
        lambda href, target: seen.append((href, target))
    )

    actions = _run_context_menu(browser, "ref:Juan 3:16", tr("menu.reference.open_here"))

    assert seen == [("ref:Juan 3:16", "current")]
    assert tr("menu.reference.open_here") in actions
    assert tr("menu.reference.open_new_workspace") in actions
    # The stock Copy / Select All entries survive the custom menu.
    standard = [
        action.text() for action in browser.createStandardContextMenu().actions()
        if not action.isSeparator()
    ]
    for text in standard:
        assert text in actions, f"the standard menu entry was dropped: {text!r}"


def test_reference_menu_accepts_citation_links():
    from esword4linux.i18n import tr

    _app()
    browser = RichBrowser()
    browser.resize(600, 120)
    browser.setHtml('<p><a href="cit:43:3:16">16</a></p>')
    browser.show()
    _app().processEvents()
    seen = []
    browser.anchor_target_chosen.connect(
        lambda href, target: seen.append((href, target))
    )

    _run_context_menu(
        browser, "cit:43:3:16", tr("menu.reference.open_new_workspace")
    )

    assert seen == [("cit:43:3:16", "new")]


def test_changing_a_workspace_to_a_dictionary_removes_it_from_menus(window, tmp_path):
    dic = tmp_path / "dict4.dctx"
    conn = sqlite3.connect(dic)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('D','D','t',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
        "INSERT INTO Dictionary VALUES('Ab','x');"
    )
    conn.commit()
    conn.close()
    Catalog(window.ctx.settings.catalog_db).scan(tmp_path)
    row = window.ctx.catalog.by_rel_path("dict4.dctx")
    assert row is not None

    first = window._active_workspace()
    second = window._add_workspace()
    window.tabs.setCurrentIndex(window._workspace_index(second))
    wid = window._workspace_id(second)
    assert wid in dict(first.bible.primary._open_targets)

    window.open_resource(row["id"])

    assert wid not in dict(first.bible.primary._open_targets)


def test_new_from_only_a_dictionary_workspace_preserves_it(window, tmp_path):
    dic = tmp_path / "dict_only.dctx"
    conn = sqlite3.connect(dic)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('D','D','t',1);"
        "CREATE TABLE Dictionary(Topic TEXT, Definition TEXT);"
        "INSERT INTO Dictionary VALUES('Ab','x');"
    )
    conn.commit()
    conn.close()
    Catalog(window.ctx.settings.catalog_db).scan(tmp_path)
    row = window.ctx.catalog.by_rel_path("dict_only.dctx")
    assert row is not None

    original = window._active_workspace()
    original.set_main(row)
    window._refresh_open_targets()
    assert not any(ws.is_bible() for ws in window._workspaces)
    original_rel = original.main_rel
    original_index = window._workspace_index(original)
    original_tab = window.tabs.widget(original_index)
    count = len(window._workspaces)

    window._open_reference_target(Reference(43, 3, 16), "new")

    assert len(window._workspaces) == count + 1
    assert original.main_kind == "dictionary"
    assert original.main_rel == original_rel
    assert window.tabs.widget(original_index) is original_tab
    copy = window.tabs.currentWidget()
    assert copy is not original
    assert copy.is_bible()
    assert copy.bible._current == Reference(43, 3, 16)


def test_citation_pane_real_middle_click_opens_new_workspace(window):
    pane = window._active_workspace().bible
    mod = window.ctx.module(window.ctx.catalog.by_rel_path("bible_test.bblx"))
    pane.citations.show_chain([Reference(43, 3, 16)], mod)
    pane.primary_stack.setCurrentWidget(pane.citations)
    window.resize(1200, 900)
    window.show()
    _app().processEvents()
    original = window._active_workspace()
    count = len(window._workspaces)

    pos = _anchor_center(pane.citations.browser, "cit:43:3:16")
    QTest.mouseClick(
        pane.citations.browser.viewport(),
        Qt.MouseButton.MiddleButton,
        Qt.KeyboardModifier.NoModifier,
        pos,
    )
    _app().processEvents()

    assert len(window._workspaces) == count + 1
    copy = window.tabs.currentWidget()
    assert copy is not original
    assert copy.is_bible()
    assert copy.bible._current == Reference(43, 3, 16)


def test_comparison_table_real_middle_click_opens_a_new_workspace(window):
    """The compare band owns its browser: drive the real mouse path, not emit()."""
    pane = window._active_workspace().bible
    pane.set_compare_columns(["bible_test.bblx"])
    band = pane.compare_view._bands[0]
    band.browser.setHtml('<p><a href="ref:Juan 3:16">Juan 3:16</a></p>')
    window.resize(1200, 900)
    window.show()
    _app().processEvents()
    original = window._active_workspace()
    count = len(window._workspaces)

    pos = _anchor_center(band.browser, "ref:Juan 3:16")
    QTest.mouseClick(
        band.browser.viewport(),
        Qt.MouseButton.MiddleButton,
        Qt.KeyboardModifier.NoModifier,
        pos,
    )
    _app().processEvents()

    assert len(window._workspaces) == count + 1
    copy = window.tabs.currentWidget()
    assert copy is not original
    assert copy.bible._current == Reference(43, 3, 16)
