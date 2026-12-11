"""Semantic reference validation must match the module's actual entries.

A MAX(Chapter)/MAX(Verse) check accepts gaps.  Navigation validates against
``EswordModule.contains_reference()``; these fixtures contain real gaps so a
numeric-only implementation fails the test.
"""

from __future__ import annotations

import sqlite3

from esword4linux.core.books import Reference
from esword4linux.core.esword.module import EswordModule


def _bible(path, rows):
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, Version INT);"
        "INSERT INTO Details VALUES('Gapped','G','test',1);"
        "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
    )
    conn.executemany(
        "INSERT INTO Bible VALUES(?,?,?,?)",
        [(book, chapter, verse, f"text {book}:{chapter}:{verse}")
         for book, chapter, verse in rows],
    )
    conn.commit()
    conn.close()
    return path


def _gapped(tmp_path):
    return _bible(
        tmp_path / "gapped.bblx",
        [
            (1, 1, 1), (1, 1, 3),      # chapter 2 is absent; verse 2 is absent
            (1, 3, 1),
            (43, 3, 16), (43, 3, 17),
        ],
    )


def _assert_coherent(mod, ref):
    accepted = mod.contains_reference(ref)
    page = mod.bible_verse(ref.book, ref.chapter, ref.verse) \
        if ref.verse is not None else None
    if ref.verse is not None:
        assert accepted is (page is not None), ref
    return accepted


def test_absent_book_is_rejected(tmp_path):
    with EswordModule(_gapped(tmp_path)) as mod:
        assert _assert_coherent(mod, Reference(2, 1, 1)) is False


def test_missing_chapter_is_rejected_even_below_the_maximum(tmp_path):
    with EswordModule(_gapped(tmp_path)) as mod:
        assert mod.chapter_count(1) == 3
        assert _assert_coherent(mod, Reference(1, 2, 1)) is False
        assert _assert_coherent(mod, Reference(1, 2, None)) is False
        assert _assert_coherent(mod, Reference(1, 3, None)) is True


def test_missing_verse_is_rejected_even_below_the_maximum(tmp_path):
    with EswordModule(_gapped(tmp_path)) as mod:
        assert mod.verse_count(1, 1) == 3
        assert _assert_coherent(mod, Reference(1, 1, 2)) is False
        assert _assert_coherent(mod, Reference(1, 1, 3)) is True
        assert _assert_coherent(mod, Reference(1, 1, None)) is True


def test_range_endpoints_must_exist(tmp_path):
    with EswordModule(_gapped(tmp_path)) as mod:
        assert mod.contains_reference(
            Reference(1, 1, 1, verse_end=3)
        ) is True
        assert mod.contains_reference(
            Reference(1, 1, 1, verse_end=2)
        ) is False
        assert mod.contains_reference(
            Reference(1, 1, None, chapter_end=3)
        ) is True
        assert mod.contains_reference(
            Reference(1, 1, None, chapter_end=2)
        ) is False


def test_intermediate_discontinuity_does_not_invent_content(tmp_path):
    with EswordModule(_gapped(tmp_path)) as mod:
        # Chapters 1 and 3 exist; the range endpoint is valid, but navigation
        # only opens chapter 1.  No missing chapter is fabricated.
        assert mod.contains_reference(Reference(1, 1, None, chapter_end=3))
        assert mod.bible_verse(1, 2, 1) is None


def test_complete_verse_still_works(tmp_path):
    with EswordModule(_gapped(tmp_path)) as mod:
        assert mod.contains_reference(Reference(43, 3, 16)) is True
        assert mod.contains_reference(Reference(43, 3, 18)) is False


def test_direct_reference_order_is_enforced(tmp_path):
    """Directly constructed Reference objects bypass parse_reference()."""
    with EswordModule(_gapped(tmp_path)) as mod:
        assert mod.contains_reference(Reference(1, 3, None, chapter_end=1)) is False
        assert mod.contains_reference(Reference(1, 1, 3, verse_end=1)) is False
        assert mod.contains_reference(Reference(1, 1, None, verse_end=2)) is False
        assert mod.contains_reference(Reference(1, 1, 1, None, 3)) is False
        assert mod.contains_reference(Reference(1, 1, 1, verse_end=3)) is True
        assert mod.contains_reference(Reference(1, 1, None, chapter_end=3)) is True
