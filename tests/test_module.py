"""Structure detection, metadata and pages per module type."""

from __future__ import annotations

from pathlib import Path

import pytest

from esword4linux.core.esword.module import EswordModule

from support import CORPUS, requires_corpus

CASES = [
    ("BIBLIAS/bible_rv1960_es_2.bblx", "bible"),
    ("COMENTARIOS/comment_rvr1960x_es.cmti", "commentary"),
    ("DICCIONARIOS/dicc_camr_es.dctx", "dictionary"),
    ("lexicon_de_vine_es.lexi", "lexicon"),
    ("devotion_afc_es.devx", "devotion"),
    ("harmony_bdv_es.harx", "harmony"),
    ("map_nasa_es.mapx", "maps"),
    ("twm_diccionario_de_nombres_biblicos_es.twm", "twm"),
]



@pytest.mark.parametrize("rel,structure", CASES)
@requires_corpus
def test_structure_detection(rel, structure):
    path = CORPUS / rel
    if not path.is_file():
        pytest.skip(f"module not available: {rel}")
    with EswordModule(path) as mod:
        assert mod.structure == structure
        assert mod.title
        assert mod.count_entries() > 0


@requires_corpus
def test_extension_lies_topics():
    """A `.refx` with a Topics table is a Topic, not a Reference."""
    path = CORPUS / "topic_antiguedades_i_f_josefo_es.topx"
    if not path.is_file():
        pytest.skip("module not available")
    with EswordModule(path) as mod:
        assert mod.structure == "topic"
        assert mod.kind == "topic"


@requires_corpus
def test_bible_chapter_and_books():
    path = CORPUS / "BIBLIAS" / "bible_rv1960_es_2.bblx"
    if not path.is_file():
        pytest.skip("module not available")
    with EswordModule(path) as mod:
        assert len(mod.books()) == 73  # 66 + deuterocanonical books
        chapter = mod.bible_chapter(43, 3)
        assert len(chapter) >= 36
        assert chapter[0].verse == 1
        assert mod.verse_count(43, 3) == len(chapter)


@requires_corpus
def test_commentary_for_chapter():
    path = CORPUS / "COMENTARIOS" / "comment_rvr1960x_es.cmti"
    if not path.is_file():
        pytest.skip("module not available")
    with EswordModule(path) as mod:
        comments = mod.chapter_comments(43, 3)
        assert comments, "the RV1960x commentary must have notes in John 3"


@requires_corpus
def test_commentary_modern_cmtx_range_schema():
    """Modern `.cmtx`: Verses(ChapterBegin, ChapterEnd, VerseBegin, VerseEnd).

    Regression: reading it as (Book, Chapter, Verse) used to fail with
    «no such column: Chapter» and left the module empty.
    """
    path = CORPUS / "COMENTARIOS" / "comment_wesley_en.cmtx"
    if not path.is_file():
        pytest.skip("module not available")
    with EswordModule(path) as mod:
        specs = dict(mod._comment_specs())
        assert specs.get("Verses") == "range"
        comments = mod.chapter_comments(43, 3)
        assert comments, "Wesley must have comments in John 3"
        assert any(page.raw for entries in comments.values() for page in entries)
        assert sum(1 for _ in mod.iter_pages()) > 1000


@requires_corpus
def test_commentary_old_cmti_schema():
    path = CORPUS / "COMENTARIOS" / "comment_rvr1960x_es.cmti"
    if not path.is_file():
        pytest.skip("module not available")
    with EswordModule(path) as mod:
        specs = dict(mod._comment_specs())
        assert specs.get("VerseCommentary") == "range"
        page = mod.page_by_ref("43:3:16")
        assert page is not None and page.raw


@requires_corpus
def test_page_by_ref_dictionary():
    path = CORPUS / "lexicon_de_vine_es.lexi"
    if not path.is_file():
        pytest.skip("module not available")
    with EswordModule(path) as mod:
        entries = mod.list_entries(limit=5)
        assert entries
        page = mod.page_by_ref(entries[0][0])
        assert page is not None
        assert page.ref == entries[0][0]


@requires_corpus
def test_map_picture_utf16_titles():
    """Clarence Larkin: UTF-16LE BLOB titles after entry 9."""
    path = CORPUS / "MAPAS" / "map_larkin_es.mapx"
    if not path.is_file():
        pytest.skip("module not available")
    with EswordModule(path) as mod:
        entries = mod.list_entries(limit=1000)
        assert len(entries) >= 10
        # Every entry, including those that store the title as a blob.
        for ref, _label in entries:
            picture = mod.map_picture(ref)
            assert picture, f"no image for {ref!r}"
            assert picture.startswith(b"GIF8")
        ref = entries[9][0]
        page = mod.page_by_ref(ref)
        assert page is not None and page.title == ref


@requires_corpus
def test_map_picture_unwraps_lt_header():
    """Some `.mapx` files prepend ``lt\\0\\0`` + size to a BMP."""
    path = CORPUS / "MAPAS" / "map_usos_y_costumbres_de_las_tierras_es.mapx"
    if not path.is_file():
        pytest.skip("module not available")
    with EswordModule(path) as mod:
        entries = mod.list_entries(limit=1000)
        assert entries
        for ref, _label in entries:
            picture = mod.map_picture(ref)
            assert picture, f"no image for {ref!r}"
            assert picture.startswith(b"BM")
            assert not picture.startswith(b"lt\x00\x00")


@requires_corpus
def test_map_details_uncompressed_sqliteplus_text():
    """Larkin encrypts `Graphics.Details` without zlib; no garbage must be shown."""
    path = CORPUS / "MAPAS" / "map_larkin_es.mapx"
    if not path.is_file():
        pytest.skip("module not available")
    from esword4linux.core.text import to_plain

    with EswordModule(path) as mod:
        page = mod.page_by_ref(" 3 - The Perspective of Prophecy")
        assert page is not None
        plain = to_plain(page.raw, hint=mod.stem)
        assert "THE PERSPECTIVE OF PROPHECY" in plain
        assert "\ufffd" not in plain
        assert not plain.startswith("Ä")


BOOK_ONLY_COMMENTARIES = [
    "COMENTARIOS/Nuevo Auxiliar Biblico Manley.cmti",
    "COMENTARIOS/A Traves de la Biblia - Myer Pearlman.cmti",
    "COMENTARIOS/Auxiliar Biblico Portavoz.cmti",
]


@pytest.mark.parametrize("rel", BOOK_ONLY_COMMENTARIES)
@requires_corpus
def test_commentary_with_only_book_entries(rel):
    """Commentaries that only carry `BookCommentary`: entries and reading."""
    path = CORPUS / rel
    if not path.is_file():
        pytest.skip(f"module not available: {rel}")
    with EswordModule(path) as mod:
        assert mod.count_entries() > 0
        entries = mod.list_entries(limit=1000)
        assert entries
        assert len(entries) == mod.count_entries()
        ref, label = entries[0]
        page = mod.page_by_ref(ref)
        assert page is not None
        assert page.ref == ref
        assert page.title == label
        assert page.raw.strip()


@requires_corpus
def test_harmony_entries_grouped_by_section():
    """Harmonies are browsed by section, with no `Parts` duplicates."""
    path = CORPUS / "ARMONIAS" / "harmony_bdv_es.harx"
    if not path.is_file():
        pytest.skip("module not available")
    with EswordModule(path) as mod:
        entries = mod.list_entries(limit=10000)
        refs = [ref for ref, _label in entries]
        assert refs
        assert len(refs) == len(set(refs))
        assert len(entries) == mod.count_entries()
        assert sum(1 for _ in mod.iter_pages()) == len(entries)
        ref, label = entries[2]
        page = mod.page_by_ref(ref)
        assert page is not None
        assert page.ref == ref
        assert page.title == label
        assert "{\\" not in page.title  # the Section.Title RTF has already been cleaned
        assert "Mat 1:1-17" in page.raw
        assert "Luc 3:23-38" in page.raw


@requires_corpus
def test_dictionary_schema_commentary_is_classified_as_commentary(tmp_path):
    """Commentaries with a dictionary schema are catalogued as commentaries."""
    from esword4linux.core.catalog import Catalog

    path = CORPUS / "DICCIONARIOS" / "Comentario Biblico Siglo 21.dcti"
    if not path.is_file():
        pytest.skip("module not available")
    cat = Catalog(tmp_path / "catalog.db")
    try:
        meta = cat._probe(path)
    finally:
        cat.close()
    assert meta["structure"] == "dictionary"
    assert meta["kind"] == "commentary"
    assert meta["entries"] > 0


def test_reference_atlas_with_graphics_is_a_map(tmp_path):
    """Modern e-Sword atlases: a `Reference` module with `Details.Graphics = 1`
    and base64 pictures. It used to be a book whose text showed the base64."""
    import base64
    import sqlite3

    from esword4linux.core.text import to_rich

    header = bytearray(54)
    header[0:2] = b"BM"
    header[18:22] = (120).to_bytes(4, "little")
    header[22:26] = (60).to_bytes(4, "little")
    payload = base64.b64encode(bytes(header)).decode()
    path = tmp_path / "_atlas.refx"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, "
        "Version INT, Graphics BOOL);"
        "INSERT INTO Details VALUES('Atlas','ATL','test',1,1);"
        "CREATE TABLE Reference(Chapter NVARCHAR(100), Content BLOB_TEXT);"
    )
    conn.execute(
        "INSERT INTO Reference VALUES(?, ?)",
        ("Ancient Jerusalem", f'<p><img src="data:image/bmp;base64,{payload}"></p>'),
    )
    conn.commit()
    conn.close()

    with EswordModule(path) as mod:
        assert mod.structure == "reference_graphics"
        assert mod.kind == "maps"
        assert mod.count_entries() == 1
        assert mod.list_entries() == [("Ancient Jerusalem", "Ancient Jerusalem")]
        page = mod.page_by_ref("Ancient Jerusalem")
        assert page is not None
        rich = to_rich(page.raw, hint=mod.stem)
        assert rich.count("<img") == 1 and "base64," in rich


def _sqliteplus_wrap(plain: bytes) -> bytes:
    """SQLitePlus blob as the app decrypts it (docs/ESWORD-FORMAT.md §3).

    `[0] checksum | [1..3] u24 compressedSize | [4] 0x1F | [5..8] u32
    expectedSize | [9..] zlib`. This writer fixes the size field after
    compressing, so `decrypt_payload` round-trips it.
    """
    import struct
    import zlib

    from esword4linux.core.esword.sqliteplus import DEFAULT_SQLITEPLUS_KEY, _derive_key
    from esword4linux.core.esword.twofish import Twofish128

    body = bytearray(9) + zlib.compress(plain)
    body[4] = 0x1F
    body[5:9] = struct.pack("<I", len(plain))
    body[1:4] = (len(body) - 9).to_bytes(3, "little")
    body += bytes((-len(body)) % 16)
    tf = Twofish128(_derive_key(DEFAULT_SQLITEPLUS_KEY))
    return b"".join(tf.encrypt_block(bytes(body[i:i + 16])) for i in range(0, len(body), 16))


def test_encrypted_picture_atlas_entry_picture(tmp_path):
    """`entry_picture` must find the data URI in an encrypted entry without
    decrypting the whole multi-megabyte payload."""
    import base64
    import sqlite3


    # A progressive JPEG start (SOF2), like the real e-Sword atlases.
    jpeg_start = (b"\xff\xd8\xff\xe0\x00\x04\x00\x00\xff\xc2\x00\x11\x08"
                  b"\x00\x10\x00\x10\x01\x01\x11\x00")
    payload = base64.b64encode(jpeg_start + b"\x00" * 400).decode()
    wrapped = "\n".join(payload[i:i + 65] for i in range(0, len(payload), 65))
    text = f'<p><img src="data:image/jpg;base64,{wrapped}"></p>' + "x" * 200_000
    path = tmp_path / "_atlas.refx"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, "
        "Version INT, Graphics BOOL);"
        "INSERT INTO Details VALUES('Atlas','ATL','test',1,1);"
        "CREATE TABLE Reference(Chapter NVARCHAR(100), Content BLOB_TEXT);"
        "CREATE TABLE sqliteplus_license(Name TEXT);"
        "INSERT INTO sqliteplus_license VALUES('e-Sword');"
    )
    conn.execute("INSERT INTO Reference VALUES(?, ?)", ("Map One", _sqliteplus_wrap(text.encode())))
    conn.commit()
    conn.close()

    with EswordModule(path) as mod:
        assert mod.structure == "reference_graphics"
        assert mod.encrypted
        picture = mod.entry_picture("Map One")
        assert picture.startswith(b"\xff\xd8")  # JPEG, not a truncated quantum
        assert len(picture) > 300
