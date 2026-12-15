"""Citations inside a commentary or lexicon open in the main Bible pane.

Regression: the commentary and Strong panes rendered `<ref>` links but only
handled their own `full:` links, so clicking a reference (Treasury of
Scripture Knowledge and every other commentary) did nothing.

The tests drive the real widgets: a `QTest` click on the anchor text, not a
direct call to the handler, so a broken `anchorClicked` connection fails here.
"""

from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from esword4linux.config import Settings
from esword4linux.core.books import Reference, parse_reference
from esword4linux.core.catalog import Catalog
from esword4linux.core.context import AppContext
from esword4linux.core.store import ContentStore
from esword4linux.core.reflinks import reference_for_url
from esword4linux.i18n import tr


def _app():
    return QApplication.instance() or QApplication([])


def _click_href(browser, href: str, expected: Reference | None = None) -> None:
    """Click the middle of the fragment whose anchor resolves to `expected`.

    This is the real path: `QTest` presses the viewport, Qt resolves the link
    and `anchorClicked` fires. Matching the parsed reference (instead of the
    visible text) keeps a caption such as "John 3:16" from stealing the click,
    and tolerates the localised href that `link_references` writes.
    """
    _app().processEvents()
    document = browser.document()
    block = document.begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            anchor = fragment.charFormat().anchorHref() if fragment.isValid() else ""
            matched = anchor == href or (
                expected is not None and reference_for_url(anchor) == expected
            )
            if fragment.isValid() and matched:
                cursor = QTextCursor(document)
                cursor.setPosition(fragment.position() + max(0, fragment.length() // 2))
                rect = browser.cursorRect(cursor)
                assert rect.isValid(), f"no layout rectangle for {href!r}"
                QTest.mouseClick(
                    browser.viewport(),
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                    rect.center(),
                )
                _app().processEvents()
                return
            iterator += 1
        block = block.next()
    raise AssertionError(f"anchor not found in the document: {href!r}")


# ── shared parser ────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "href, expected",
    [
        ("ref:John 3:16", (43, 3, 16)),
        ("John 3:16", (43, 3, 16)),
        ("  ref:Jn 3:16  ", (43, 3, 16)),
        ("ref:Génesis 1", (1, 1, None)),
        ("ref:Genesis 1-3", (1, 1, None)),
        ("ref:1 Cor 13:4-7", (46, 13, 4)),
        ("ref:John 3", (43, 3, None)),
        ("ref:John 3:16-17", (43, 3, 16)),
    ],
)
def test_reference_for_url_accepts_valid_references(href, expected):
    ref = reference_for_url(href)
    assert ref is not None
    assert (ref.book, ref.chapter, ref.verse) == expected


@pytest.mark.parametrize(
    "href, expected",
    [
        ("ref:Juan%203%3A16", (43, 3, 16)),
        ("ref:G%C3%A9nesis%201", (1, 1, None)),
        ("ref:1%20Cor%2013%3A4", (46, 13, 4)),
    ],
)
def test_reference_for_url_decodes_percent_encoding(href, expected):
    ref = reference_for_url(href)
    assert ref is not None
    assert (ref.book, ref.chapter, ref.verse) == expected


@pytest.mark.parametrize(
    "href",
    [
        None,
        "",
        "ref:",
        "   ",
        "John",
        "not a reference",
        "full:43:3:16",
        "ref:John 0:1",
        "ref:John 201",
        "ref:John 3:0",
        "ref:Genesis 3-1",
        "ref:John 3:16-12",
    ],
)
def test_reference_for_url_rejects_malformed_or_out_of_range(href):
    assert reference_for_url(href) is None


@pytest.mark.parametrize("href", [42, 3.14, b"ref:John 3:16", object(), ["John 3:16"]])
def test_reference_for_url_rejects_non_strings(href):
    assert reference_for_url(href) is None


def test_reference_for_url_does_not_touch_the_full_scheme():
    assert reference_for_url("full:43:3:16") is None


@pytest.mark.parametrize(
    "text",
    [
        "ref:Juan 3:abc",
        "ref:Juan 3:16-",
        "cit:43:3:abc",
        "Ver Juan 3:abc",
        "Ver Juan 3:16-",
    ],
)
def test_parse_any_reference_does_not_fall_back_to_a_malformed_prefix(text):
    from esword4linux.core.reflinks import parse_any_reference

    assert parse_any_reference(text) is None


def test_parse_any_reference_keeps_ranges_from_prose():
    from esword4linux.core.reflinks import parse_any_reference

    verse_range = parse_any_reference("Ver Juan 3:16-17.")
    assert verse_range is not None
    assert (verse_range.book, verse_range.chapter,
            verse_range.verse, verse_range.verse_end) == (43, 3, 16, 17)
    chapter_range = parse_any_reference("Génesis 1-3")
    assert chapter_range is not None
    assert (chapter_range.book, chapter_range.chapter,
            chapter_range.chapter_end) == (1, 1, 3)


# ── synthetic modules ────────────────────────────────────────────────────
def _commentary(tmp_path, note: str):
    path = tmp_path / "comment_rvr1960x_es.cmti"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Commentary','TC','test',1);"
        "CREATE TABLE VerseCommentary(Book INT, ChapterBegin INT, VerseBegin INT, "
        "ChapterEnd INT, VerseEnd INT, Comments TEXT);"
    )
    conn.execute(
        "INSERT INTO VerseCommentary VALUES(43, 3, 16, 3, 16, ?)", (note,)
    )
    conn.commit()
    conn.close()
    return path


def _ctx(tmp_path, note: str):
    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    _commentary(tmp_path, note)
    Catalog(settings.catalog_db).scan(tmp_path)
    ContentStore(settings.content_db).close()
    return AppContext(settings)


def _lexicon(tmp_path, definition: str):
    path = tmp_path / "lexicon_test.lexi"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Lexicon','TL','test',1);"
        "CREATE TABLE Lexicon(Topic TEXT, Definition TEXT);"
    )
    # A lexicon is recognised when its topics are Strong numbers.
    for code in ("G25", "G26", "G27"):
        conn.execute("INSERT INTO Lexicon VALUES(?, ?)",
                     (code, definition if code == "G25" else f"entry {code}"))
    conn.commit()
    conn.close()
    return path


def _bible(tmp_path, extra_books: bool = False):
    path = tmp_path / "bible_test.bblx"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Bible','TB','test',1);"
        "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
    )
    conn.execute("INSERT INTO Bible VALUES(43, 3, 16, 'For God so loved the world')")
    conn.execute("INSERT INTO Bible VALUES(43, 3, 17, 'For God sent not his Son')")
    if extra_books:
        conn.execute("INSERT INTO Bible VALUES(1, 1, 1, 'In the beginning')")
    conn.commit()
    conn.close()
    return path


def _commentary_pane(tmp_path, note: str):
    from esword4linux.ui.commentary_pane import CommentaryPane

    _app()
    ctx = _ctx(tmp_path, note)
    pane = CommentaryPane(ctx)
    pane.resize(900, 500)
    pane.show()
    pane.reload_modules()
    pane.set_commentary_rel("comment_rvr1960x_es.cmti")
    pane.set_chapter(43, 3, "John 3")
    _app().processEvents()
    return pane


# ── commentary pane ──────────────────────────────────────────────────────
def test_commentary_real_click_opens_the_verse(tmp_path):
    pane = _commentary_pane(tmp_path, "See <ref>John 3:17</ref> for the explanation.")
    seen = []
    pane.open_reference.connect(seen.append)

    _click_href(pane.browser, "ref:John 3:17", parse_reference("John 3:17"))

    assert seen and seen[0] == parse_reference("John 3:17")
    assert (seen[0].book, seen[0].chapter, seen[0].verse) == (43, 3, 17)


def test_commentary_real_click_decodes_percent_encoded_href(tmp_path):
    pane = _commentary_pane(tmp_path, "note")
    seen = []
    pane.open_reference.connect(seen.append)
    pane.browser.setHtml('<p><a href="ref:Juan%203%3A16">Juan 3:16</a></p>')
    _app().processEvents()

    _click_href(pane.browser, "ref:Juan%203%3A16", parse_reference("Juan 3:16"))

    assert seen and (seen[0].book, seen[0].chapter, seen[0].verse) == (43, 3, 16)


def test_commentary_invalid_link_is_ignored(tmp_path):
    pane = _commentary_pane(tmp_path, "note")
    seen = []
    pane.open_reference.connect(seen.append)
    pane.browser.setHtml('<p><a href="ref:Not A Book 1">Not A Book 1</a></p>')
    _app().processEvents()

    _click_href(pane.browser, "ref:Not A Book 1")

    assert not seen


def test_commentary_full_link_still_works(tmp_path):
    """The existing `full:` behaviour must not be shadowed by the new branch."""
    pane = _commentary_pane(tmp_path, "note")
    opened, refs = [], []
    pane.open_module.connect(lambda mid, ref: opened.append((mid, ref)))
    pane.open_reference.connect(refs.append)

    pane._on_anchor(QUrl("full:43:3:16"))

    assert opened and opened[0][1] == "43:3:16"
    assert not refs


# ── Strong pane ──────────────────────────────────────────────────────────
def _strong_pane(tmp_path, definition: str):
    from esword4linux.ui.strong_pane import StrongPane

    _app()
    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    _lexicon(tmp_path, definition)
    Catalog(settings.catalog_db).scan(tmp_path)
    ContentStore(settings.content_db).close()
    pane = StrongPane(AppContext(settings))
    pane.resize(900, 500)
    pane.show()
    pane.refresh_lexicons()
    pane.show_code("G25")
    _app().processEvents()
    return pane


def test_strong_real_click_opens_the_verse(tmp_path):
    pane = _strong_pane(tmp_path, "Beloved (Jn 3:16); see Génesis 1:1.")
    seen = []
    pane.open_reference.connect(seen.append)

    _click_href(pane.browser, "ref:Jn 3:16", parse_reference("Jn 3:16"))

    assert seen and (seen[0].book, seen[0].chapter, seen[0].verse) == (43, 3, 16)


def test_strong_localised_chapter_citation(tmp_path):
    pane = _strong_pane(tmp_path, "First book: Génesis 1.")
    seen = []
    pane.open_reference.connect(seen.append)

    _click_href(pane.browser, "ref:Génesis 1", parse_reference("Génesis 1"))

    assert seen and (seen[0].book, seen[0].chapter, seen[0].verse) == (1, 1, None)


# ── integration through BiblePane ────────────────────────────────────────
def _bible_pane(tmp_path, *, note: str, extra_books: bool = False):
    from esword4linux.ui.bible_view import BiblePane

    _app()
    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    _commentary(tmp_path, note)
    _bible(tmp_path, extra_books=extra_books)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(tmp_path)
    catalog.close()
    ContentStore(settings.content_db).close()
    settings.bible_module = "bible_test.bblx"
    pane = BiblePane(AppContext(settings))
    pane.resize(1000, 800)
    pane.show()
    pane.commentary.reload_modules()
    pane.commentary.set_commentary_rel("comment_rvr1960x_es.cmti")
    pane._set_bottom_page("commentary", show=True)
    pane._refresh_commentary()
    pane.navigate(Reference(43, 3, 16))
    _app().processEvents()
    return pane


def test_bible_pane_click_in_commentary_navigates(tmp_path):
    pane = _bible_pane(tmp_path, note="See <ref>John 3:17</ref>.")

    _click_href(pane.commentary.browser, "ref:John 3:17", parse_reference("John 3:17"))

    assert (pane._current.book, pane._current.chapter, pane._current.verse) == (43, 3, 17)


def test_bible_pane_click_in_strong_navigates(tmp_path):
    from esword4linux.ui.bible_view import BiblePane

    _app()
    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    _lexicon(tmp_path, "Beloved (Jn 3:16).")
    _bible(tmp_path)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(tmp_path)
    catalog.close()
    ContentStore(settings.content_db).close()
    settings.bible_module = "bible_test.bblx"
    pane = BiblePane(AppContext(settings))
    pane.resize(1000, 800)
    pane.show()
    pane.strong.refresh_lexicons()
    pane.strong.show_code("G25")
    pane._set_bottom_page("strong", show=True)
    pane.navigate(Reference(43, 3, 16))
    _app().processEvents()

    _click_href(pane.strong.browser, "ref:Jn 3:16", parse_reference("Jn 3:16"))

    assert (pane._current.book, pane._current.chapter, pane._current.verse) == (43, 3, 16)


def test_bible_pane_chapter_citation_does_not_invent_a_verse(tmp_path):
    pane = _bible_pane(tmp_path, note="The whole <ref>John 3</ref> chapter.")
    seen = []
    pane.reference_changed.connect(seen.append)

    _click_href(pane.commentary.browser, "ref:John 3", parse_reference("John 3"))

    assert (pane._current.book, pane._current.chapter) == (43, 3)
    assert pane._current.verse is None


def test_bible_pane_rejects_unknown_book_without_moving(tmp_path):
    pane = _bible_pane(tmp_path, note="note")
    before = pane._current
    chapter_before = pane.chapter.text()

    pane.commentary._on_anchor(QUrl("ref:Genesis 1:1"))

    assert pane._current == before
    assert pane.chapter.text() == chapter_before
    assert pane.book.currentData() == 43


def test_bible_pane_rejects_out_of_range_chapter_without_clamping(tmp_path):
    pane = _bible_pane(tmp_path, note="note")
    before = pane._current

    pane.commentary._on_anchor(QUrl("ref:John 99:1"))

    assert pane._current == before
    assert pane.chapter.text() == "3"


def test_bible_pane_rejects_out_of_range_verse_without_moving(tmp_path):
    pane = _bible_pane(tmp_path, note="note")
    before = pane._current

    pane.commentary._on_anchor(QUrl("ref:John 3:99"))

    assert pane._current == before
    assert pane.chapter.text() == "3"


def test_bible_pane_rejects_malformed_reference_without_moving(tmp_path):
    pane = _bible_pane(tmp_path, note="note")
    before = pane._current

    pane.commentary._on_anchor(QUrl("ref:John"))

    assert pane._current == before


def test_bible_pane_accepts_localised_reference(tmp_path):
    pane = _bible_pane(tmp_path, note="note", extra_books=True)

    pane.commentary._on_anchor(QUrl("ref:Génesis 1:1"))

    assert (pane._current.book, pane._current.chapter, pane._current.verse) == (1, 1, 1)


def test_bible_pane_ignores_non_reference_scheme(tmp_path):
    pane = _bible_pane(tmp_path, note="note")
    before = pane._current

    pane.commentary._on_anchor(QUrl("strong:G2316"))

    assert pane._current == before


# ── citation-chain box ───────────────────────────────────────────────────
def test_citation_chain_valid_reference_navigates(tmp_path):
    pane = _bible_pane(tmp_path, note="note")
    pane.citation_input.setText("John 3:16")

    pane._show_citations()
    _app().processEvents()

    assert pane._current == Reference(43, 3, 16)
    assert pane._citation_mode is True


def test_citation_chain_out_of_range_chapter_is_rejected(tmp_path):
    pane = _bible_pane(tmp_path, note="note")
    before = pane._current
    pane.citation_input.setText("John 99:1")

    pane._show_citations()
    _app().processEvents()

    assert pane._current == before
    text = pane.citations.browser.toPlainText()
    assert "John 99" in text
    assert tr("bible.citations_missing") in text


def test_citation_chain_out_of_range_verse_is_rejected(tmp_path):
    pane = _bible_pane(tmp_path, note="note")
    before = pane._current
    pane.citation_input.setText("John 3:99")

    pane._show_citations()
    _app().processEvents()

    assert pane._current == before
    text = pane.citations.browser.toPlainText()
    assert "John 3:99" in text
    assert tr("bible.citations_missing") in text


def test_citation_chain_uses_first_available_reference(tmp_path):
    pane = _bible_pane(tmp_path, note="note")
    pane.citation_input.setText("John 99:1; John 3:17")

    pane._show_citations()
    _app().processEvents()

    assert pane._current == Reference(43, 3, 17)
    text = pane.citations.browser.toPlainText()
    assert "John 99" in text
    assert tr("bible.citations_missing") in text


def test_citation_chain_without_bible_does_not_move(tmp_path):
    from esword4linux.ui.bible_view import BiblePane

    _app()
    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    _commentary(tmp_path, "note")
    Catalog(settings.catalog_db).scan(tmp_path)
    ContentStore(settings.content_db).close()
    pane = BiblePane(AppContext(settings))
    pane.resize(1000, 800)
    pane.show()
    before = pane._current
    pane.citation_input.setText("John 3:16")

    pane._show_citations()
    _app().processEvents()

    assert pane._current == before
    assert tr("main.no_resource") in pane.citations.browser.toPlainText()
