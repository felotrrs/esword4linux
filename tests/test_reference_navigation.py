"""Citations inside a commentary or lexicon open in the main Bible pane.

Regression: the commentary and Strong panes rendered `<ref>` links but only
handled their own `full:` links, so clicking a reference (Treasury of
Scripture Knowledge and every other commentary) did nothing.
"""

from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication

from esword4linux.config import Settings
from esword4linux.core.catalog import Catalog
from esword4linux.core.context import AppContext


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
    return AppContext(settings)


def _app():
    return QApplication.instance() or QApplication([])


def test_commentary_reference_opens_in_the_main_pane(tmp_path):
    _app()
    from esword4linux.core.books import parse_reference
    from esword4linux.ui.commentary_pane import CommentaryPane

    ctx = _ctx(
        tmp_path,
        "See <ref>John 3:17</ref> for the explanation, and <ref>Jn 3:16</ref>.",
    )
    pane = CommentaryPane(ctx)
    pane.reload_modules()
    pane.set_commentary_rel("comment_rvr1960x_es.cmti")
    seen = []
    pane.open_reference.connect(seen.append)

    pane.set_chapter(43, 3, "John 3")
    # The first citation link in the rendered commentary, as Qt delivers it.
    html = pane.browser.toHtml()
    assert "ref:" in html, "the citation must be rendered as a link"

    pane._on_anchor(QUrl("ref:John 3:17"))
    assert seen and seen[0] == parse_reference("John 3:17")
    assert (seen[0].book, seen[0].chapter, seen[0].verse) == (43, 3, 17)


def test_commentary_reference_follows_the_dominating_citation(tmp_path):
    """A chapter-level citation opens the chapter, not a wrong verse."""
    _app()
    from esword4linux.ui.commentary_pane import CommentaryPane

    ctx = _ctx(tmp_path, "The whole <ref>Genesis 1</ref> chapter.")
    pane = CommentaryPane(ctx)
    pane.reload_modules()
    pane.set_commentary_rel("comment_rvr1960x_es.cmti")
    seen = []
    pane.open_reference.connect(seen.append)
    pane.set_chapter(1, 1, "Genesis 1")
    pane._on_anchor(QUrl("ref:Genesis 1"))
    assert seen and (seen[0].book, seen[0].chapter) == (1, 1)
    assert seen[0].verse is None


def test_commentary_full_link_still_works(tmp_path):
    """The existing `full:` behaviour must not be shadowed by the new branch."""
    _app()
    from esword4linux.ui.commentary_pane import CommentaryPane

    ctx = _ctx(tmp_path, "note")
    pane = CommentaryPane(ctx)
    pane.reload_modules()
    pane.set_commentary_rel("comment_rvr1960x_es.cmti")
    opened, refs = [], []
    pane.open_module.connect(lambda mid, ref: opened.append((mid, ref)))
    pane.open_reference.connect(refs.append)
    pane._on_anchor(QUrl("full:43:3:16"))
    assert opened and opened[0][1] == "43:3:16"
    assert not refs


def test_unknown_scheme_is_ignored(tmp_path):
    _app()
    from esword4linux.ui.commentary_pane import CommentaryPane

    ctx = _ctx(tmp_path, "note")
    pane = CommentaryPane(ctx)
    pane.reload_modules()
    pane.set_commentary_rel("comment_rvr1960x_es.cmti")
    seen = []
    pane.open_reference.connect(seen.append)
    pane._on_anchor(QUrl("strong:G2316"))
    assert not seen


# ── Strong pane ──────────────────────────────────────────────────────────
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


def test_strong_entry_renders_clickable_citations(tmp_path):
    """A lexicon entry used to be escaped as one string: no links at all."""
    _app()
    from esword4linux.ui.strong_pane import StrongPane

    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    _lexicon(tmp_path, "Beloved (Jn 3:16); see Génesis 1:1.")
    Catalog(settings.catalog_db).scan(tmp_path)
    pane = StrongPane(AppContext(settings))
    pane.refresh_lexicons()
    pane.show_code("G25")

    html = pane.browser.document().toHtml()
    seen = []
    pane.open_reference.connect(seen.append)
    pane._on_anchor(QUrl("ref:Jn 3:16"))
    assert seen and (seen[0].book, seen[0].chapter, seen[0].verse) == (43, 3, 16), \
        "a citation in the lexicon must reach open_reference"
    assert 'href="ref:' in html, "the citation must be rendered as a link"


def test_strong_localised_chapter_citation(tmp_path):
    _app()
    from esword4linux.ui.strong_pane import StrongPane

    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    _lexicon(tmp_path, "First book.")
    Catalog(settings.catalog_db).scan(tmp_path)
    pane = StrongPane(AppContext(settings))
    pane.refresh_lexicons()
    pane.show_code("G25")
    seen = []
    pane.open_reference.connect(seen.append)
    pane._on_anchor(QUrl("ref:Génesis 1"))
    assert seen and (seen[0].book, seen[0].chapter, seen[0].verse) == (1, 1, None)


# ── integration through BiblePane ────────────────────────────────────────
def _bible(tmp_path, text_value: str = "For God so loved the world"):
    path = tmp_path / "bible_test.bblx"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Test Bible','TB','test',1);"
        "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
    )
    conn.execute("INSERT INTO Bible VALUES(43, 3, 16, ?)", (text_value,))
    conn.execute("INSERT INTO Bible VALUES(1, 1, 1, 'In the beginning')")
    conn.commit()
    conn.close()
    return path


def test_bible_pane_wires_commentary_citations(tmp_path):
    """The real `anchorClicked` path, not a direct `_on_anchor` call.

    Regression guard for the wiring in `BiblePane`: if the connection between
    `CommentaryPane.open_reference` and `BiblePane._open_citation_reference`
    is lost, the previous unit tests still passed.
    """
    _app()
    from esword4linux.ui.bible_view import BiblePane

    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    _commentary(tmp_path, "See <ref>John 3:16</ref>.")
    _bible(tmp_path)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(tmp_path)
    catalog.close()
    settings.bible_module = "bible_test.bblx"
    pane = BiblePane(AppContext(settings))
    pane.commentary.reload_modules()
    pane.commentary.set_commentary_rel("comment_rvr1960x_es.cmti")
    pane._refresh_commentary()

    # A citation in the commentary, delivered by the browser signal itself.
    pane.commentary.browser.anchorClicked.emit(QUrl("ref:John 3:16"))
    assert (pane._current.book, pane._current.chapter, pane._current.verse) == (43, 3, 16)


def test_bible_pane_wires_strong_citations(tmp_path):
    _app()
    from esword4linux.ui.bible_view import BiblePane

    settings = Settings()
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    _lexicon(tmp_path, "Beloved (Jn 3:16).")
    _bible(tmp_path)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(tmp_path)
    catalog.close()
    settings.bible_module = "bible_test.bblx"
    pane = BiblePane(AppContext(settings))
    pane.strong.refresh_lexicons()
    pane.strong.show_code("G25")

    pane.strong.browser.anchorClicked.emit(QUrl("ref:Jn 3:16"))
    assert (pane._current.book, pane._current.chapter, pane._current.verse) == (43, 3, 16)
