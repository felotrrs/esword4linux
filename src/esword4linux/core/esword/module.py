"""e-Sword module reader (SQLite, readonly).

Design: the module type is decided by STRUCTURE (tables present), not by the
extension. Real-world collections contain `.refx` files that are Topics and
`.cmtx` files that use the old commentary schema, so the extension lies.

The module is never modified: it is opened with `mode=ro`.
"""

from __future__ import annotations

import re
import sqlite3
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ..legacy_scripts import codepages_from_samples
from .decrypt import (
    CryptoBackendError,
    DEFAULT_SQLITEPLUS_KEY,
    SQLitePlusError,
    decrypt_blocks,
    decrypt_payload,
)
from .font_codepages import font_codepages_for

# kind → (main table, content column)
CONTENT_COLUMNS: dict[str, str] = {
    "Bible": "Scripture",
    "Verses": "Comments",
    "Books": "Comments",
    "Chapters": "Comments",
    "VerseCommentary": "Comments",
    "ChapterCommentary": "Comments",
    "BookCommentary": "Comments",
    "Dictionary": "Definition",
    "Lexicon": "Definition",
    "Devotions": "Devotion",
    "Devotional": "Devotion",
    "Topics": "Notes",
    "Reference": "Content",
    "Parts": "Reference",
    "Graphics": "Details",
    "content": "data",
}

ESWORD_EXTS = {
    ".bblx", ".bbli", ".cmtx", ".cmti", ".dctx", ".dcti", ".devx", ".topx",
    ".topi", ".refx", ".refi", ".harx", ".mapx", ".twm", ".lexi", ".lexx",
    ".lanx", ".en", ".es", ".fr", ".pt",
}


@dataclass
class Page:
    """A logical module entry (verse, article, topic, map...)."""

    ref: str
    title: str
    raw: str = ""
    book: int | None = None
    chapter: int | None = None
    verse: int | None = None
    order: int = 0


def _uri(path: Path) -> str:
    quoted = urllib.parse.quote(str(path.resolve()), safe="/")
    return f"file:{quoted}?mode=ro"


class ModuleError(Exception):
    pass


class EswordModule:
    """An open e-Sword module."""

    def __init__(self, path: str | Path, crypt_key: str | bytes | None = None):
        self.path = Path(path)
        self.crypt_key = crypt_key or DEFAULT_SQLITEPLUS_KEY
        self.warnings: list[str] = []
        self._details: dict | None = None
        self._codepages: dict[int, str] | None = None
        self._graphics_index: dict[str, int] | None = None
        #: Diagnostic route for the dispatcher; the indexer temporarily sets
        #: this to "index" while it walks a module.
        self._crypto_route = "full"
        if not self.path.is_file():
            raise ModuleError(f"does not exist: {self.path}")
        try:
            self.conn = sqlite3.connect(_uri(self.path), uri=True, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            self.tables = {
                r[0] for r in self.conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        except sqlite3.Error as exc:
            raise ModuleError(f"could not open {self.path.name}: {exc}") from exc
        self.structure = self._detect_structure()
        self.kind = self._detect_kind()

    # ── lifecycle ────────────────────────────────────────────────────────
    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ── introspection ────────────────────────────────────────────────────
    def _detect_structure(self) -> str:
        t = self.tables
        if "Bible" in t:
            return "bible"
        if "Verses" in t or "VerseCommentary" in t or "BookCommentary" in t \
                or "ChapterCommentary" in t:
            return "commentary"
        if "Dictionary" in t:
            return "dictionary"
        if "Lexicon" in t:
            return "lexicon"
        if "Devotions" in t or "Devotional" in t:
            return "devotion"
        if "Sections" in t and "Parts" in t:
            return "harmony"
        if "Graphics" in t:
            return "maps"
        if "Reference" in t:
            if self._reference_has_graphics():
                return "reference_graphics"
            return "reference"
        if "Topics" in t:
            return "topic"
        if "topics" in t:
            return "twm"
        return "unknown"

    def _detect_kind(self) -> str:
        """Determine the logical category of the module from structure and content."""
        if self.structure == "reference":
            return self._classify_reference()
        if self.structure == "twm":
            return self._classify_twm()
        if self.structure == "topic":
            return self._classify_topic()
        return KIND_BY_STRUCTURE.get(self.structure, "unknown")

    def _reference_has_graphics(self) -> bool:
        """Modern e-Sword atlases: `Details.Graphics = 1` and pictures in `Reference`.

        They used to be classified as books, so the UI showed the raw
        `<img src="data:image/…;base64,…">` text instead of the map.
        """
        if "Details" not in self.tables or "Content" not in self._columns("Reference"):
            return False
        try:
            row = self.conn.execute("SELECT Graphics FROM Details LIMIT 1").fetchone()
        except sqlite3.Error:
            return False
        return bool(row and row[0] in (1, "1", True))

    def _classify_reference(self) -> str:
        """Distinguish cross-references from books/treatises."""
        try:
            import re
            rows = self.conn.execute("SELECT Chapter FROM Reference LIMIT 40").fetchall()
            if not rows:
                return "reference"
            verse_like = 0
            for r in rows:
                val = str(r[0] or "").strip()
                if re.match(r"^\d+:\d+(?::\d+)?$", val):
                    verse_like += 1
            if verse_like / len(rows) >= 0.4:
                return "reference"
            return "book"
        except Exception:
            return "reference"

    def _classify_twm(self) -> str:
        """Classify a TWM module by its content (dictionary, book or topic)."""
        try:
            import re
            rows = self.conn.execute(
                "SELECT name, value FROM config WHERE name IN ('title', 'type', 'description', 'subject')"
            ).fetchall()
            cfg = {str(r[0]).lower(): str(r[1] or "").lower() for r in rows}
            text = " ".join(cfg.values()) + " " + self.path.stem.lower()

            dict_keywords = (
                "diccionario", "dictionary", "lexicon", "lexico", "vocabulario",
                "glosario", "hitchcock", "strong", "concordancia", "definicion"
            )
            if any(k in text for k in dict_keywords) or cfg.get("type") in ("dict", "dictionary"):
                return "dictionary"

            book_keywords = ("libro", "book", "tratado", "manual", "historia", "comentario", "commentary")
            if any(k in text for k in book_keywords) or cfg.get("type") in ("book", "commentary"):
                return "book"

            cur = self.conn.execute("SELECT subject FROM topics LIMIT 35")
            subjects = [str(r[0] or "").strip() for r in cur.fetchall()]
            if subjects:
                avg_len = sum(len(s) for s in subjects) / len(subjects)
                if avg_len <= 16:
                    return "dictionary"
                if any(re.match(r"^(?:cap[íi]tulo|cap\.?|secci[óo]n)\s+\d+", s, re.I) for s in subjects):
                    return "book"
            return "topic"
        except Exception:
            return "topic"

    def _classify_topic(self) -> str:
        try:
            det = self.details()
            title = (det.get("Title") or det.get("Description") or self.path.stem).lower()
            if any(k in title for k in ("libro de ", "tratado de ", "manual de ", "biografía de ", "historia de ")):
                return "book"
            return "topic"
        except Exception:
            return "topic"

    @property
    def encrypted(self) -> bool:
        return "sqliteplus_license" in self.tables

    def details(self) -> dict:
        if self._details is not None:
            return self._details
        out: dict = {}
        if "Details" in self.tables:
            try:
                row = self.conn.execute("SELECT * FROM Details LIMIT 1").fetchone()
            except sqlite3.Error:
                row = None
            if row is not None:
                out = {k: row[k] for k in row.keys()}
        if "config" in self.tables:
            try:
                rows = self.conn.execute(
                    "SELECT name, value FROM config WHERE name IN ('title','abbreviation','description')"
                ).fetchall()
                for name, value in rows:
                    out.setdefault(name, value)
            except sqlite3.Error:
                pass
        self._details = out
        return out

    @property
    def codepages(self) -> dict[int, str]:
        """Legacy codepages of the module: vendored registry or detection."""
        if self._codepages is not None:
            return self._codepages
        known = font_codepages_for(self.stem)
        self._codepages = known if known else self._detect_codepages()
        return self._codepages

    def _detect_codepages(self) -> dict[int, str]:
        table = {
            "bible": "Bible", "commentary": None, "dictionary": "Dictionary",
            "lexicon": "Lexicon", "devotion": None, "topic": "Topics",
            "reference": "Reference", "reference_graphics": None,
            "maps": "Graphics", "harmony": "Parts",
        }.get(self.structure)
        if self.structure == "commentary":
            specs = self._comment_specs()
            table = specs[0][0] if specs else None
        if not table:
            return {}
        col = CONTENT_COLUMNS.get(table)
        if not col:
            return {}
        samples: list[str] = []
        try:
            rows = self.conn.execute(
                f'SELECT "{col}" FROM "{table}" WHERE "{col}" IS NOT NULL LIMIT 60'
            )
            for (value,) in rows:
                samples.append(self._decode(value, table, "?"))
        except sqlite3.Error:
            return {}
        return codepages_from_samples(samples)

    @property
    def stem(self) -> str:
        """File stem: hint for legacy codepages/transliterations."""
        return self.path.stem

    @property
    def title(self) -> str:
        d = self.details()
        for key in ("Title", "Description", "title", "description"):
            val = d.get(key)
            if val:
                return str(val).strip()
        return self.path.stem

    @property
    def abbreviation(self) -> str:
        d = self.details()
        for key in ("Abbreviation", "abbreviation"):
            val = d.get(key)
            if val:
                return str(val).strip()
        return self.path.stem[:14]

    @property
    def description(self) -> str:
        d = self.details()
        for key in ("Information", "Comments", "description"):
            val = d.get(key)
            if val:
                return str(val)
        return ""

    def count_entries(self) -> int:
        # A commentary may only have book comments (e.g. book-level
        # commentaries): picking the first existing table returned 0 and the
        # catalog hid the module. All real tables are summed instead.
        if self.structure == "commentary":
            total = 0
            for table, _level in self._comment_specs():
                try:
                    total += int(self.conn.execute(
                        f'SELECT COUNT(*) FROM "{table}"'
                    ).fetchone()[0])
                except sqlite3.Error:
                    pass
            return total
        # The navigable unit of a harmony is the section (one event with its
        # parallel passages), not each `Parts` row.
        if self.structure == "harmony":
            try:
                total = int(self.conn.execute(
                    "SELECT COUNT(DISTINCT Section) FROM Parts"
                ).fetchone()[0])
                if total:
                    return total
                return int(self.conn.execute(
                    "SELECT COUNT(*) FROM Sections"
                ).fetchone()[0])
            except sqlite3.Error:
                return 0
        table = {
            "bible": "Bible",
            "dictionary": "Dictionary",
            "lexicon": "Lexicon",
            "devotion": "Devotions" if "Devotions" in self.tables else "Devotional",
            "topic": "Topics",
            "maps": "Graphics",
            "reference": "Reference",
            "reference_graphics": "Reference",
            "twm": "topics",
        }.get(self.structure)
        if not table or table not in self.tables:
            return 0
        try:
            return int(self.conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        except sqlite3.Error:
            return 0

    # ── decryption ───────────────────────────────────────────────────────
    @staticmethod
    def _text_value(value) -> str:
        """Text of a column that may arrive as legacy bytes.

        Old `.mapx` files store the title as UTF-16LE without a BOM inside a
        BLOB column. `str(bytes)` produces ``b'1\\x000\\x00...'`` and breaks
        both the list and the later search by title.
        """
        if value is None:
            return ""
        if isinstance(value, (bytes, bytearray)):
            from ..text import decode_raw
            return decode_raw(bytes(value))
        return str(value)

    def _decode(self, value, table: str, ident) -> str:
        if value is None:
            return ""
        if isinstance(value, (bytes, bytearray)):
            try:
                return decrypt_payload(
                    bytes(value),
                    self.crypt_key,
                    route=self._crypto_route,
                ).decode("utf-8", "replace")
            except SQLitePlusError:
                # Some `.mapx` files store the legend encrypted but NOT
                # compressed (UTF-16LE RTF text). The standard SQLitePlus
                # decryptor tries to inflate with zlib and fails; it is
                # decoded separately.
                if table == "Graphics":
                    text = self._decode_uncompressed_sqliteplus(bytes(value))
                    if text is not None:
                        return text
                # Not an encrypted SQLitePlus blob: decode as plain text
                # (may be UTF-16LE, UTF-8 or latin-1).
                from ..text import decode_raw
                return decode_raw(value)
        return str(value)

    def _decode_uncompressed_sqliteplus(self, blob: bytes) -> str | None:
        """Decrypt a SQLitePlus blob without zlib (plain UTF-16LE/UTF-8 text).

        Format observed in `.mapx` files: 5-byte header (checksum, u24 size,
        ``0x1F`` magic) followed by uncompressed RTF text, padded to 16-byte
        blocks. Returns ``None`` if the blob does not follow this format.
        """
        if not blob:
            return None
        from ..text import decode_raw

        try:
            # Only the block engine is centralized; the uncompressed header
            # and UTF-16LE interpretation remain specific to `.mapx`.
            plain = bytearray(
                decrypt_blocks(blob, self.crypt_key, route="mapx_legend")
            )
            if len(plain) < 5 or plain[4] != 0x1F:
                return None
            size = plain[1] | (plain[2] << 8) | (plain[3] << 16)
            if size <= 0 or size > len(plain) - 5:
                return None
            payload = bytes(plain[5:5 + size])
            if len(payload) % 2:
                payload = payload[:-1]  # truncated UTF-16LE: drop remainder
            return decode_raw(payload)
        except CryptoBackendError:
            # `required` must not be hidden as a corrupt legend.
            raise
        except Exception:
            return None

    @staticmethod
    def _clean_title(value) -> str:
        """Title of an entry without RTF/HTML and on a single line."""
        from ..text import to_plain

        return " ".join(to_plain(value).split())

    def _rows(self, sql: str, params: tuple = ()) -> Iterator[sqlite3.Row]:
        try:
            yield from self.conn.execute(sql, params)
        except sqlite3.Error as exc:
            raise ModuleError(f"{self.path.name}: {exc}") from exc

    # ── pages (indexable unit) ───────────────────────────────────────────
    def iter_pages(self) -> Iterator[Page]:
        handler = getattr(self, f"_pages_{self.structure}", None)
        if handler is None:
            return
        yield from handler()

    def _pages_bible(self) -> Iterator[Page]:
        from ..books import book_name

        for row in self._rows(
            "SELECT Book, Chapter, Verse, Scripture FROM Bible "
            "ORDER BY Book, Chapter, Verse"
        ):
            b, c, v = row["Book"], row["Chapter"], row["Verse"]
            yield Page(
                ref=f"{b}:{c}:{v}",
                title=f"{book_name(b)} {c}:{v}",
                raw=self._decode(row["Scripture"], "Bible", f"{b}:{c}:{v}"),
                book=b, chapter=c, verse=v, order=b * 1_000_000 + c * 1_000 + v,
            )

    def _columns(self, table: str) -> set[str]:
        try:
            return {r[1] for r in self.conn.execute(f'PRAGMA table_info("{table}")')}
        except sqlite3.Error:
            return set()

    def _comment_specs(self) -> list[tuple[str, str]]:
        """Commentary tables and their level: verse | range | chapter | book.

        Table names are not enough: e-Sword uses `VerseCommentary` in the old
        schema and `Verses` in the modern one, but `Verses` can be
        (Book, Chapter, Verse) or (Book, ChapterBegin, ChapterEnd, VerseBegin,
        VerseEnd). It is decided by columns.
        """
        specs: list[tuple[str, str]] = []
        for table in ("Verses", "VerseCommentary"):
            if table in self.tables:
                cols = self._columns(table)
                if {"Book", "Chapter", "Verse", "Comments"} <= cols:
                    specs.append((table, "verse"))
                elif {"Book", "ChapterBegin", "VerseBegin", "Comments"} <= cols:
                    specs.append((table, "range"))
        for table in ("Chapters", "ChapterCommentary"):
            if table in self.tables and {"Book", "Chapter", "Comments"} <= self._columns(table):
                specs.append((table, "chapter"))
        for table in ("Books", "BookCommentary"):
            if table in self.tables and {"Book", "Comments"} <= self._columns(table):
                specs.append((table, "book"))
        return specs

    def _pages_commentary(self) -> Iterator[Page]:
        from ..books import book_name

        for table, level in self._comment_specs():
            if level == "verse":
                for row in self._rows(
                    f'SELECT Book, Chapter, Verse, Comments FROM "{table}" '
                    "ORDER BY Book, Chapter, Verse"
                ):
                    b, c, v = row["Book"], row["Chapter"], row["Verse"]
                    ref = f"{b}:{c}:{v}"
                    yield Page(
                        ref=ref, title=f"{book_name(b)} {c}:{v}",
                        raw=self._decode(row["Comments"], table, ref),
                        book=b, chapter=c, verse=v,
                        order=b * 1_000_000 + c * 1_000 + v,
                    )
            elif level == "range":
                for row in self._rows(
                    f'SELECT Book, ChapterBegin, ChapterEnd, VerseBegin, VerseEnd, Comments '
                    f'FROM "{table}" ORDER BY Book, ChapterBegin, VerseBegin'
                ):
                    b = row["Book"]
                    cb = row["ChapterBegin"]
                    vb = row["VerseBegin"] or 0
                    ce = row["ChapterEnd"] or cb
                    ve = row["VerseEnd"]
                    if ce == cb and ve and ve != vb:
                        label = f"{book_name(b)} {cb}:{vb}-{ve}"
                        ref = f"{b}:{cb}:{vb}-{ve}"
                    else:
                        label = f"{book_name(b)} {cb}:{vb}"
                        ref = f"{b}:{cb}:{vb}"
                    yield Page(
                        ref=ref, title=label,
                        raw=self._decode(row["Comments"], table, ref),
                        book=b, chapter=cb, verse=vb,
                        order=b * 1_000_000 + cb * 1_000 + vb,
                    )
            elif level == "chapter":
                for row in self._rows(
                    f'SELECT Book, Chapter, Comments FROM "{table}" ORDER BY Book, Chapter'
                ):
                    b, c = row["Book"], row["Chapter"]
                    ref = f"{b}:{c}"
                    yield Page(
                        ref=ref, title=f"{book_name(b)} {c}",
                        raw=self._decode(row["Comments"], table, ref),
                        book=b, chapter=c, verse=None,
                        order=b * 1_000_000 + c * 1_000,
                    )
            elif level == "book":
                for row in self._rows(
                    f'SELECT Book, Comments FROM "{table}" ORDER BY Book'
                ):
                    b = row["Book"]
                    yield Page(
                        ref=str(b), title=book_name(b),
                        raw=self._decode(row["Comments"], table, b),
                        book=b, order=b * 1_000_000,
                    )

    def _pages_dictionary(self) -> Iterator[Page]:
        yield from self._pages_topic_table("Dictionary", "Definition")

    def _pages_lexicon(self) -> Iterator[Page]:
        yield from self._pages_topic_table("Lexicon", "Definition")

    def _pages_topic_table(self, table: str, column: str) -> Iterator[Page]:
        for i, row in enumerate(self._rows(
            f'SELECT Topic, "{column}" FROM "{table}" ORDER BY Topic'
        )):
            topic = row["Topic"] or ""
            yield Page(
                ref=str(topic), title=str(topic),
                raw=self._decode(row[column], table, topic), order=i,
            )

    def _pages_reference(self) -> Iterator[Page]:
        for i, row in enumerate(self._rows(
            "SELECT Chapter, Content FROM Reference ORDER BY rowid"
        )):
            chapter = str(row["Chapter"] or "")
            yield Page(
                ref=chapter, title=chapter,
                raw=self._decode(row["Content"], "Reference", chapter), order=i,
            )

    def _pages_reference_graphics(self) -> Iterator[Page]:
        for i, row in enumerate(self._rows(
            "SELECT Chapter, Content FROM Reference ORDER BY rowid"
        )):
            chapter = self._text_value(row["Chapter"])
            yield Page(
                ref=chapter, title=chapter,
                raw=self._decode(row["Content"], "Reference", chapter), order=i,
            )

    def entry_picture(self, ref: str, full: bool = False) -> bytes:
        """Picture of an entry stored in its text as an `<img>` data URI.

        `page_by_ref` decrypts a whole entry; picture atlases (`.refx` with
        `Details.Graphics = 1`) embed a multi-megabyte picture in the text, so
        `full=False` decodes only the first part of the entry — enough to
        reach the end of the data URI — and never decodes, sanitises or
        renders the page. A cut progressive JPEG still decodes at its real
        size, but **only its first band has data**: Qt draws the rest grey.
        `full=True` decrypts the rest of the entry on demand, so callers must
        keep that off the UI thread. Structures whose pictures live in a
        `Picture` column (`maps`) should use `map_picture` instead.
        """
        query = {
            "reference_graphics": ("SELECT Content FROM Reference WHERE Chapter=?",),
            "topic": ("SELECT Notes FROM Topics WHERE Title=?",),
        }.get(self.structure)
        if query is None:
            return b""
        row = self.conn.execute(query[0], (ref,)).fetchone()
        if not row or row[0] is None:
            return b""
        value = row[0]
        column = "Content" if self.structure == "reference_graphics" else "Notes"
        if not isinstance(value, (bytes, bytearray)):
            return _decode_data_picture(str(value))
        blob = bytes(value)
        if not full:
            # `is_encrypted_blob()` only means "bytes": some modules store the
            # text as an unencrypted BLOB, where the short path has no
            # SQLitePlus header and must fall back to the normal decode.
            picture = _decode_data_picture(self._picture_text_prefix(blob))
            if picture:
                return picture
        elif len(blob) > _PICTURE_HEADER_PROBE_INPUT:
            # Do not decrypt a very large entry just to discover that its
            # header already declares more pixels than the policy allows.  The
            # 256 KiB prefix is enough for PNG/GIF/BMP and for ordinary JPEG
            # SOF markers; an unknown header simply falls through to the full
            # decode and the normal validation.
            from ..pictures import MAX_PICTURE_PIXELS

            prefix = self._picture_text_prefix(
                blob, scan_bytes=_PICTURE_HEADER_PROBE_INPUT,
            )
            dimensions = _data_picture_dimensions(prefix)
            if (dimensions is not None
                    and dimensions[0] * dimensions[1] > MAX_PICTURE_PIXELS):
                return b""
        return _decode_data_picture(self._decode(blob, column, ref))

    def _picture_text_prefix(self, blob: bytes,
                             scan_bytes: int | None = None) -> str:
        """Decrypted text up to the end of the first data-URI picture.

        The SQLitePlus header (first block) declares the zlib size; only the
        ciphertext needed to inflate *scan_bytes* is decrypted, and inflation
        stops as soon as the data URI is closed.  A smaller budget is used for
        the header probe of a picture, so a valid large image is not decrypted
        twice in full.
        """
        import zlib

        if len(blob) < 16:
            return ""
        limit = max(
            16, int(_PICTURE_SCAN_BYTES if scan_bytes is None else scan_bytes)
        )
        # The first block is needed to read the header; only the additional
        # blocks required by the scan budget are decrypted.  This stays a
        # bounded partial read: it is never the full SQLitePlus payload.
        plain = bytearray(
            decrypt_blocks(blob[:16], self.crypt_key, route="atlas_prefix")
        )
        if plain[4] != 0x1F:
            return ""
        compressed_size = plain[1] | (plain[2] << 8) | (plain[3] << 16)
        zlib_end = 9 + max(compressed_size - 4, 0)
        # Only the ciphertext needed for the scan budget is decrypted.
        need = min(zlib_end, len(blob), limit)
        need -= need % 16
        if len(plain) < need:
            plain += decrypt_blocks(
                blob[len(plain):need], self.crypt_key, route="atlas_prefix"
            )
        d_obj = zlib.decompressobj()
        payload = bytearray()
        feed = bytes(plain)[9:min(zlib_end, len(plain))]
        from ..text import decode_raw

        try:
            while feed and len(payload) < limit:
                payload += d_obj.decompress(feed, limit)
                feed = d_obj.unconsumed_tail
                if _PICTURE_END_RE.search(payload) or d_obj.eof:
                    break
        except zlib.error:
            return ""
        return decode_raw(payload)

    def _pages_topic(self) -> Iterator[Page]:
        for i, row in enumerate(self._rows(
            "SELECT Title, Notes FROM Topics ORDER BY Title"
        )):
            title = str(row["Title"] or "")
            yield Page(
                ref=title, title=title,
                raw=self._decode(row["Notes"], "Topics", title), order=i,
            )

    def _pages_devotion(self) -> Iterator[Page]:
        table = "Devotions" if "Devotions" in self.tables else "Devotional"
        for row in self._rows(f'SELECT Month, Day, Devotion FROM "{table}" ORDER BY Month, Day'):
            m, d = row["Month"], row["Day"]
            yield Page(
                ref=f"{m:02d}-{d:02d}", title=f"{m:02d}/{d:02d}",
                raw=self._decode(row["Devotion"], table, f"{m}-{d}"),
                order=int(m) * 100 + int(d),
            )

    def _harmony_section_key(self, value) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    def _harmony_titles(self) -> dict[str, str]:
        return {
            str(row["ID"]): self._clean_title(row["Title"])
            for row in self._rows("SELECT ID, Title FROM Sections")
        }

    def _harmony_groups(self) -> dict[str, list[str]]:
        """`Parts` references grouped by section, without duplicates.

        `Parts` has one row per reference, so several rows share
        ``(Section, Part)``. The navigable entry is the whole section;
        otherwise the list showed the same record several times and the FTS5
        index only kept the last one (the key is ``ref``).
        """
        groups: dict[str, list[str]] = {}
        for row in self._rows(
            "SELECT Section, Part, Reference FROM Parts "
            "ORDER BY CAST(Section AS INTEGER), CAST(Part AS INTEGER), rowid"
        ):
            sec = str(row["Section"])
            ref = self._decode(row["Reference"], "Parts", sec).strip()
            if not ref:
                continue
            bucket = groups.setdefault(sec, [])
            if ref not in bucket:
                bucket.append(ref)
        return groups

    def _pages_harmony(self) -> Iterator[Page]:
        titles = self._harmony_titles()
        groups = self._harmony_groups()
        for sec in sorted(groups, key=self._harmony_section_key):
            yield Page(
                ref=sec,
                title=titles.get(sec) or f"Section {sec}",
                raw="\n".join(groups[sec]),
                order=self._harmony_section_key(sec),
            )

    def _pages_maps(self) -> Iterator[Page]:
        for i, row in enumerate(self._rows(
            "SELECT Title, Details FROM Graphics ORDER BY rowid"
        )):
            title = self._text_value(row["Title"])
            yield Page(
                ref=title, title=title,
                raw=self._decode(row["Details"], "Graphics", title), order=i,
            )

    def _pages_twm(self) -> Iterator[Page]:
        sql = (
            "SELECT t.id, t.subject, c.data FROM topics t "
            "LEFT JOIN content c ON c.topic_id = t.id ORDER BY t.rel_order, t.id"
        )
        for row in self._rows(sql):
            subject = str(row["subject"] or "")
            yield Page(
                ref=str(row["id"]), title=subject,
                raw=self._decode(row["data"], "content", row["id"]),
                order=int(row["id"]),
            )

    # ── queries for the UI ───────────────────────────────────────────────
    def bible_chapter(self, book: int, chapter: int) -> list[Page]:
        """Read a chapter in the traditional order (``ORDER BY Verse``)."""
        return self._bible_pages(
            self._rows(
                "SELECT Book, Chapter, Verse, Scripture FROM Bible "
                "WHERE Book=? AND Chapter=? ORDER BY Verse",
                (book, chapter),
            ),
            book,
            chapter,
        )

    def bible_chapter_stable(self, book: int, chapter: int) -> list[Page]:
        """Read a chapter with a deterministic order for duplicate verses.

        ``rowid`` is only a tiebreaker for the current database file; it is
        not a permanent logical identifier (VACUUM, rebuilds or imports may
        change it). The comparison view needs a stable order while a module
        is open, not persistent identity.
        """
        return self._bible_pages(
            self._rows(
                "SELECT Book, Chapter, Verse, Scripture FROM Bible "
                "WHERE Book=? AND Chapter=? ORDER BY Verse, rowid",
                (book, chapter),
            ),
            book,
            chapter,
        )

    def _bible_pages(self, rows, book: int, chapter: int) -> list[Page]:
        """Build ``Page`` objects from ``Bible`` rows (shared by both readers)."""
        from ..books import book_name

        pages = []
        for row in rows:
            avg = self._decode(
                row["Scripture"], "Bible", f"{book}:{chapter}:{row['Verse']}"
            )
            pages.append(Page(
                ref=f"{book}:{chapter}:{row['Verse']}",
                title=f"{book_name(book)} {chapter}:{row['Verse']}",
                raw=avg, book=book, chapter=chapter, verse=row["Verse"],
                order=row["Verse"],
            ))
        return pages

    def bible_verse(self, book: int, chapter: int, verse: int) -> Page | None:
        rows = list(self._rows(
            "SELECT Book, Chapter, Verse, Scripture FROM Bible "
            "WHERE Book=? AND Chapter=? AND Verse=?",
            (book, chapter, verse),
        ))
        if not rows:
            return None
        row = rows[0]
        from ..books import book_name
        return Page(
            ref=f"{book}:{chapter}:{verse}",
            title=f"{book_name(book)} {chapter}:{verse}",
            raw=self._decode(row["Scripture"], "Bible", f"{book}:{chapter}:{verse}"),
            book=book, chapter=chapter, verse=verse,
        )

    def list_entries(self, prefix: str = "", limit: int = 5000,
                     contains: bool = False) -> list[tuple[str, str]]:
        """List (ref, title) without decrypting content — for the A-Z index.

        `contains=True` is used for the filter box (match at any position);
        by default the prefix drives the A-Z jump.
        """
        if self.structure == "maps":
            # The title may be a UTF-16LE BLOB: LIKE cannot compare it
            # against the text the user types. There are only a few entries
            # (dozens), so they are decoded and sorted in memory.
            needle = prefix.casefold()
            titles: list[str] = []
            for row in self._rows("SELECT Title FROM Graphics"):
                title = self._text_value(row["Title"])
                if needle:
                    haystack = title.casefold()
                    if contains:
                        if needle not in haystack:
                            continue
                    elif not haystack.startswith(needle):
                        continue
                titles.append(title)
            titles.sort(key=str.casefold)
            return [(title, title) for title in titles[:limit]]
        table = {
            "dictionary": "Dictionary", "lexicon": "Lexicon", "topic": "Topics",
            "reference": "Reference", "reference_graphics": "Reference",
        }.get(self.structure)
        if table:
            col = "Topic" if table in ("Dictionary", "Lexicon") else \
                  ("Chapter" if table == "Reference" else "Title")
            sql = f'SELECT "{col}" AS k FROM "{table}"'
            params: tuple = ()
            if prefix:
                if contains:
                    sql += f' WHERE "{col}" LIKE ? COLLATE NOCASE'
                    params = (f"%{prefix}%",)
                else:
                    sql += f' WHERE "{col}" LIKE ? COLLATE NOCASE'
                    params = (prefix + "%",)
            sql += " ORDER BY k LIMIT ?"
            params += (limit,)
            out: list[tuple[str, str]] = []
            for r in self._rows(sql, params):
                k = r["k"]
                if isinstance(k, (bytes, bytearray)):
                    from ..text import decode_raw
                    k = decode_raw(k)
                out.append((str(k or ""), str(k or "")))
            return out
        if self.structure == "devotion":
            table = "Devotions" if "Devotions" in self.tables else "Devotional"
            return [
                (f"{r['Month']:02d}-{r['Day']:02d}", f"{r['Month']:02d}/{r['Day']:02d}")
                for r in self._rows(f'SELECT Month, Day FROM "{table}" ORDER BY Month, Day')
            ]
        if self.structure == "twm":
            return [
                (str(r["id"]), str(r["subject"] or ""))
                for r in self._rows("SELECT id, subject FROM topics ORDER BY rel_order, id LIMIT ?", (limit,))
            ]
        if self.structure == "harmony":
            titles = self._harmony_titles()
            sections = sorted(
                {str(r["Section"]) for r in self._rows("SELECT Section FROM Parts")},
                key=self._harmony_section_key,
            )
            needle = prefix.casefold()
            out: list[tuple[str, str]] = []
            for sec in sections:
                title = titles.get(sec) or f"Section {sec}"
                if needle:
                    haystack = f"{title} {sec}".casefold()
                    if contains:
                        if needle not in haystack:
                            continue
                    elif not haystack.startswith(needle):
                        continue
                out.append((sec, title))
            return out[:limit]
        if self.structure == "commentary":
            from ..books import book_name

            out: list[tuple[str, str]] = []
            for table, level in self._comment_specs():
                if level == "verse":
                    out.extend(
                        (f"{r['Book']}:{r['Chapter']}:{r['Verse']}",
                         f"{book_name(r['Book'])} {r['Chapter']}:{r['Verse']}")
                        for r in self._rows(
                            f'SELECT Book, Chapter, Verse FROM "{table}" '
                            "ORDER BY Book, Chapter, Verse LIMIT ?", (limit,)
                        )
                    )
                elif level == "range":
                    out.extend(
                        (f"{r['Book']}:{r['ChapterBegin']}:{r['VerseBegin']}",
                         f"{book_name(r['Book'])} {r['ChapterBegin']}:{r['VerseBegin']}")
                        for r in self._rows(
                            f'SELECT Book, ChapterBegin, VerseBegin FROM "{table}" '
                            "ORDER BY Book, ChapterBegin, VerseBegin LIMIT ?", (limit,)
                        )
                    )
                elif level == "chapter":
                    out.extend(
                        (f"{r['Book']}:{r['Chapter']}",
                         f"{book_name(r['Book'])} {r['Chapter']}")
                        for r in self._rows(
                            f'SELECT Book, Chapter FROM "{table}" '
                            "ORDER BY Book, Chapter LIMIT ?", (limit,)
                        )
                    )
                elif level == "book":
                    out.extend(
                        (str(r["Book"]), book_name(r["Book"]))
                        for r in self._rows(
                            f'SELECT Book FROM "{table}" ORDER BY Book LIMIT ?', (limit,)
                        )
                    )
            return out[:limit]
        return []

    def get_page(self, ref: str) -> Page | None:
        """Retrieve a page by reference (for the detail viewer)."""
        gen = self.iter_pages()
        for page in gen:
            if page.ref == ref:
                return page
        return None

    def page_by_ref(self, ref: str) -> Page | None:
        """Direct lookup by reference (without walking the module)."""
        from ..books import book_name

        try:
            if self.structure == "bible":
                parts = ref.split(":")
                if len(parts) == 3:
                    return self.bible_verse(int(parts[0]), int(parts[1]), int(parts[2]))
                return None
            if self.structure in ("dictionary", "lexicon"):
                table = "Dictionary" if self.structure == "dictionary" else "Lexicon"
                row = self.conn.execute(
                    f'SELECT Topic, Definition FROM "{table}" WHERE Topic=?', (ref,)
                ).fetchone()
                if not row:
                    return None
                return Page(ref=str(row["Topic"]), title=str(row["Topic"]),
                            raw=self._decode(row["Definition"], table, ref))
            if self.structure in ("reference", "reference_graphics"):
                # Picture atlases are `Reference` too; without this branch the
                # lookup fell through to `get_page()`, which decrypts every
                # entry (EntryDialog and SearchView use this path).
                row = self.conn.execute(
                    "SELECT Chapter, Content FROM Reference WHERE Chapter=?", (ref,)
                ).fetchone()
                if not row:
                    return None
                title = self._text_value(row["Chapter"])
                return Page(ref=title, title=title,
                            raw=self._decode(row["Content"], "Reference", ref))
            if self.structure == "topic":
                row = self.conn.execute(
                    "SELECT Title, Notes FROM Topics WHERE Title=?", (ref,)
                ).fetchone()
                if not row:
                    return None
                return Page(ref=str(row["Title"]), title=str(row["Title"]),
                            raw=self._decode(row["Notes"], "Topics", ref))
            if self.structure == "devotion":
                table = "Devotions" if "Devotions" in self.tables else "Devotional"
                m, _, d = ref.partition("-")
                row = self.conn.execute(
                    f'SELECT Month, Day, Devotion FROM "{table}" WHERE Month=? AND Day=?',
                    (int(m), int(d or 0)),
                ).fetchone()
                if not row:
                    return None
                return Page(ref=ref, title=f"{row['Month']:02d}/{row['Day']:02d}",
                            raw=self._decode(row["Devotion"], table, ref))
            if self.structure == "commentary":
                parts = ref.split(":")
                if len(parts) == 1:
                    # Book comments: the ref is only the book number,
                    # without a chapter.
                    try:
                        b = int(parts[0])
                    except ValueError:
                        return None
                    for table, level in self._comment_specs():
                        if level != "book":
                            continue
                        row = self.conn.execute(
                            f'SELECT Comments FROM "{table}" WHERE Book=?', (b,)
                        ).fetchone()
                        if row:
                            return Page(
                                ref=str(b), title=book_name(b),
                                raw=self._decode(row["Comments"], table, b),
                                book=b, order=b * 1_000_000,
                            )
                    return None
                try:
                    b = int(parts[0])
                    c = int(parts[1])
                    v = int(parts[2].split("-")[0]) if len(parts) > 2 else 0
                except ValueError:
                    return None
                comments = self.chapter_comments(b, c)
                if v:
                    for page in comments.get(v, []):
                        return page
                for page in comments.get(0, []):
                    return page
                for key in sorted(comments):
                    if comments[key]:
                        return comments[key][0]
                return None
            if self.structure == "twm":
                row = self.conn.execute(
                    "SELECT t.id, t.subject, c.data FROM topics t "
                    "LEFT JOIN content c ON c.topic_id=t.id WHERE t.id=?", (int(ref),),
                ).fetchone()
                if not row:
                    return None
                return Page(ref=str(row["id"]), title=str(row["subject"] or ""),
                            raw=self._decode(row["data"], "content", ref))
            if self.structure == "maps":
                rowid = self._graphics_rowid(ref)
                if rowid is None:
                    return None
                row = self.conn.execute(
                    "SELECT Title, Details FROM Graphics WHERE rowid=?", (rowid,)
                ).fetchone()
                if not row:
                    return None
                title = self._text_value(row["Title"])
                return Page(ref=title, title=title,
                            raw=self._decode(row["Details"], "Graphics", title))
            if self.structure == "harmony":
                # Compatibility: accepts both `section` and the old
                # `section:part`; the navigable entry is the whole section.
                sec = ref.partition(":")[0].strip()
                if not sec:
                    return None
                row = self.conn.execute(
                    "SELECT ID, Title FROM Sections WHERE ID=?", (sec,)
                ).fetchone()
                groups = self._harmony_groups()
                key = str(row["ID"]) if row is not None else sec
                references = groups.get(key)
                if not references:
                    return None
                title = (
                    self._clean_title(row["Title"]) if row is not None else ""
                ) or f"Section {key}"
                return Page(
                    ref=key, title=title, raw="\n".join(references),
                    order=self._harmony_section_key(key),
                )
        except (ValueError, sqlite3.Error):
            return None
        return self.get_page(ref)

    def _graphics_rowid(self, ref: str) -> int | None:
        """rowid of a `Graphics` entry from its decoded title."""
        if self._graphics_index is None:
            index: dict[str, int] = {}
            for row in self._rows("SELECT rowid, Title FROM Graphics ORDER BY rowid"):
                title = self._text_value(row["Title"])
                index.setdefault(title, int(row["rowid"]))
            self._graphics_index = index
        return self._graphics_index.get(ref)

    @staticmethod
    def _unwrap_picture(data: bytes) -> bytes:
        """Strip the custom header of some `.mapx` files (``lt\\0\\0`` + size).

        Some modules store the image as ``lt`` + 4 bytes + BMP. Qt does not
        recognize that wrapper and the entry was shown as "no image".
        """
        if len(data) > 8 and data.startswith(b"lt\x00\x00"):
            return data[8:]
        return data

    def map_picture(self, ref: str) -> bytes | None:
        """Image of a maps entry (.mapx)."""
        if self.structure != "maps":
            return None
        rowid = self._graphics_rowid(ref)
        if rowid is None:
            return None
        try:
            row = self.conn.execute(
                "SELECT Picture FROM Graphics WHERE rowid=?", (rowid,)
            ).fetchone()
        except sqlite3.Error:
            return None
        if not row or not row["Picture"]:
            return None
        data = self._unwrap_picture(bytes(row["Picture"]))
        # The Picture column is already decoded bytes, but it still has to be
        # a bounded, supported image before the UI hands it to Qt.
        from ..pictures import validate_picture_bytes

        picture = validate_picture_bytes(data)
        return picture.data if picture is not None else None

    def pages_for_verse(self, book: int, chapter: int, verse: int) -> list[Page]:
        """Comments that apply to a verse (for display next to the text)."""
        out: list[Page] = []
        if "VerseCommentary" in self.tables:
            for row in self._rows(
                "SELECT Book, ChapterBegin, VerseBegin, ChapterEnd, VerseEnd, Comments "
                "FROM VerseCommentary WHERE Book=? AND ChapterBegin=? "
                "ORDER BY VerseBegin", (book, chapter),
            ):
                vb = row["VerseBegin"] or 0
                ve = row["VerseEnd"] or vb
                ce = row["ChapterEnd"] or row["ChapterBegin"]
                if ce != chapter:
                    continue
                if vb <= verse <= ve:
                    ref = f"{book}:{chapter}:{vb}"
                    out.append(Page(
                        ref=ref, title=f"{chapter}:{vb}",
                        raw=self._decode(row["Comments"], "VerseCommentary", ref),
                        book=book, chapter=chapter, verse=vb, order=vb,
                    ))
        if not out and "ChapterCommentary" in self.tables:
            for row in self._rows(
                "SELECT Comments FROM ChapterCommentary WHERE Book=? AND Chapter=?",
                (book, chapter),
            ):
                ref = f"{book}:{chapter}"
                out.append(Page(
                    ref=ref, title=f"Ch. {chapter}",
                    raw=self._decode(row["Comments"], "ChapterCommentary", ref),
                    book=book, chapter=chapter,
                ))
        if not out and "Verses" in self.tables:
            for row in self._rows(
                "SELECT Comments FROM Verses WHERE Book=? AND Chapter=? AND Verse=?",
                (book, chapter, verse),
            ):
                ref = f"{book}:{chapter}:{verse}"
                out.append(Page(
                    ref=ref, title=f"{chapter}:{verse}",
                    raw=self._decode(row["Comments"], "Verses", ref),
                    book=book, chapter=chapter, verse=verse,
                ))
        return out

    def books(self) -> list[int]:
        """Book IDs present in the module (canonical order)."""
        if self.structure != "bible":
            return []
        return [
            int(r[0]) for r in self.conn.execute(
                "SELECT DISTINCT Book FROM Bible ORDER BY Book"
            )
        ]

    def chapters(self, book: int) -> list[int]:
        """Actual chapter numbers present for *book*.

        Unlike ``chapter_count()`` (MAX) this never invents a chapter that the
        module does not contain: a gap in the numbering stays a gap. The query
        is answered by the module's own ``BookChapterVerseIndex`` as a covering
        index, so it does not read the (possibly encrypted) ``Scripture``
        column.
        """
        if self.structure != "bible":
            return []
        return [
            int(r[0]) for r in self.conn.execute(
                "SELECT DISTINCT Chapter FROM Bible WHERE Book=? ORDER BY Chapter",
                (book,),
            )
        ]

    def chapter_comments(self, book: int, chapter: int) -> dict[int, list[Page]]:
        """Comments of a chapter grouped by verse.

        Key 0 = chapter/book comment (applies to the whole chapter).
        A single query per table: showing a chapter must not issue N queries.
        """
        out: dict[int, list[Page]] = {}

        def push(key: int, page: Page) -> None:
            out.setdefault(key, []).append(page)

        for table, level in self._comment_specs():
            if level == "verse":
                for row in self._rows(
                    f'SELECT Chapter, Verse, Comments FROM "{table}" '
                    "WHERE Book=? AND Chapter=? ORDER BY Verse", (book, chapter),
                ):
                    v = int(row["Verse"] or 0)
                    ref = f"{book}:{chapter}:{v}"
                    push(v, Page(
                        ref=ref, title=f"{chapter}:{v}",
                        raw=self._decode(row["Comments"], table, ref),
                        book=book, chapter=chapter, verse=v, order=v,
                    ))
            elif level == "range":
                for row in self._rows(
                    f'SELECT ChapterBegin, ChapterEnd, VerseBegin, VerseEnd, Comments '
                    f'FROM "{table}" WHERE Book=? AND ChapterBegin<=? '
                    f"AND (ChapterEnd IS NULL OR ChapterEnd>=?) "
                    "ORDER BY ChapterBegin, VerseBegin", (book, chapter, chapter),
                ):
                    cb = int(row["ChapterBegin"] or 0)
                    vb = int(row["VerseBegin"] or 0)
                    key = vb if cb == chapter else 0
                    ref = f"{book}:{chapter}:{vb}" if cb == chapter else f"{book}:{chapter}"
                    push(key, Page(
                        ref=ref, title=f"{chapter}:{vb}" if cb == chapter else f"Ch. {chapter}",
                        raw=self._decode(row["Comments"], table, ref),
                        book=book, chapter=chapter, verse=vb if cb == chapter else None,
                        order=key,
                    ))
            elif level == "chapter":
                for row in self._rows(
                    f'SELECT Comments FROM "{table}" WHERE Book=? AND Chapter=?',
                    (book, chapter),
                ):
                    ref = f"{book}:{chapter}"
                    push(0, Page(
                        ref=ref, title=f"Ch. {chapter}",
                        raw=self._decode(row["Comments"], table, ref),
                        book=book, chapter=chapter, order=0,
                    ))
            elif level == "book":
                for row in self._rows(
                    f'SELECT Comments FROM "{table}" WHERE Book=?', (book,),
                ):
                    ref = str(book)
                    push(0, Page(
                        ref=ref, title=f"Book {book}",
                        raw=self._decode(row["Comments"], table, ref),
                        book=book, order=0,
                    ))
        return out

    def chapter_count(self, book: int) -> int:
        if self.structure != "bible":
            return 0
        row = self.conn.execute(
            "SELECT MAX(Chapter) FROM Bible WHERE Book=?", (book,)
        ).fetchone()
        return int(row[0] or 0)

    def verse_count(self, book: int, chapter: int) -> int:
        if self.structure != "bible":
            return 0
        row = self.conn.execute(
            "SELECT MAX(Verse) FROM Bible WHERE Book=? AND Chapter=?", (book, chapter)
        ).fetchone()
        return int(row[0] or 0)

    def has_chapter(self, book: int, chapter: int) -> bool:
        """True when the module really contains this chapter.

        ``chapter_count()`` is a MAX and therefore accepts gaps.  Navigation
        must use the actual entry, not only the numeric range.
        """
        if self.structure != "bible":
            return False
        row = self.conn.execute(
            "SELECT 1 FROM Bible WHERE Book=? AND Chapter=? LIMIT 1",
            (book, chapter),
        ).fetchone()
        return row is not None

    def has_verse(self, book: int, chapter: int, verse: int) -> bool:
        """True when the module really contains this verse."""
        if self.structure != "bible":
            return False
        row = self.conn.execute(
            "SELECT 1 FROM Bible WHERE Book=? AND Chapter=? AND Verse=? LIMIT 1",
            (book, chapter, verse),
        ).fetchone()
        return row is not None

    def contains_reference(self, ref) -> bool:
        """True when *ref* names an address this Bible can actually open.

        This is the non-mutating check every navigation surface uses before it
        switches tabs, creates a workspace or loads a page.  It checks the
        effective entry, not only a numeric maximum: a Bible with chapters 1
        and 3 does not accept chapter 2, and a chapter with verses 1 and 3 does
        not accept verse 2.  For a range, both named endpoints must exist;
        intermediate discontinuities are not traversed because navigation only
        opens the starting passage and never invents missing content.  A
        chapter-only reference is valid once that chapter exists.
        """
        from ..books import Reference

        if not isinstance(ref, Reference) or self.structure != "bible":
            return False
        if ref.book not in self.books():
            return False
        # Directly constructed Reference objects do not pass through the
        # parser's order checks, so enforce them here as well.
        if ref.chapter_end is not None:
            if ref.chapter_end < ref.chapter:
                return False
            if ref.verse is not None:
                return False
        if ref.verse_end is not None:
            if ref.verse is None or ref.verse_end < ref.verse:
                return False
        if not self.has_chapter(ref.book, ref.chapter):
            return False
        if ref.chapter_end is not None:
            if not self.has_chapter(ref.book, ref.chapter_end):
                return False
        if ref.verse is not None:
            if not self.has_verse(ref.book, ref.chapter, ref.verse):
                return False
            if ref.verse_end is not None:
                if not self.has_verse(
                    ref.book, ref.chapter, ref.verse_end
                ):
                    return False
        return True


# `<img src="data:image/…;base64,…">` inside a stored entry (`bytes` pattern).
# Wrapped base64 (e-Sword breaks the payload every 65 characters): blanks are
# part of the group and removed before decoding.
_DATA_URI_BYTES = re.compile(
    rb'data:image/([a-z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)', re.I
)
# How much plaintext `entry_picture` prepares to reach a picture. With a
# native backend enabled (ADR 0006, not active in production yet) this is a
# few milliseconds and usually covers the whole data URI; with the current
# pure-Python Twofish (0.2 MB/s) it is a safety cap, and the picture is only
# drawn up to the end of the URI (or its first band), `full=True` replacing it
# later.
_PICTURE_SCAN_BYTES = 4 * 1024 * 1024
#: Bounded plaintext prefix used only to reject an over-pixel picture before a
#: full decrypt.  It is deliberately smaller than the normal scan budget.
_PICTURE_HEADER_PROBE_INPUT = 256 * 1024
# The data URI ends at the closing quote of `src="data:image/…"`.
_PICTURE_END_RE = re.compile(rb'data:image/[a-z+]+;base64,[A-Za-z0-9+/=\s]+"', re.I)



def _data_picture_dimensions(text: str) -> tuple[int, int] | None:
    """Declared dimensions of the first data-URI picture in *text*, or None.

    Only the Base64 prefix is decoded; this is the early gate used before a
    full atlas entry is decrypted.  A truncated/unknown header returns None so
    the caller falls back to the normal full validation.
    """
    if not text:
        return None
    match = _DATA_URI_BYTES.search(text.encode("utf-8", "replace"))
    if not match:
        return None
    declared = f"image/{match.group(1).decode('ascii', 'ignore').lower()}"
    from ..pictures import probe_picture_dimensions

    return probe_picture_dimensions(
        match.group(2).decode("ascii", "ignore"),
        declared_mime=declared,
    )


def _decode_data_picture(text: str) -> bytes:
    """Bytes of the first validated `<img src="data:image/…">` in *text*.

    The atlas path reaches this function with the whole entry decrypted, so
    the Base64 limits and the image header/dimension checks must run here,
    before ``QImage.loadFromData`` ever sees the bytes.
    """
    match = _DATA_URI_BYTES.search(text.encode("utf-8", "replace"))
    if not match:
        return b""
    declared = f"image/{match.group(1).decode('ascii', 'ignore').lower()}"
    from ..pictures import decode_picture_payload

    picture = decode_picture_payload(
        match.group(2).decode("ascii", "ignore"),
        declared_mime=declared,
        # The prefix may end mid-quantum (scan budget): keep whole 4-char
        # groups instead of rejecting the truncated picture.
        allow_partial_quantum=True,
    )
    return picture.data if picture is not None else b""


KIND_BY_STRUCTURE = {
    "bible": "bible",
    "commentary": "commentary",
    "dictionary": "dictionary",
    "lexicon": "lexicon",
    "book": "book",
    "devotion": "devotion",
    "topic": "topic",
    "harmony": "harmony",
    "maps": "maps",
    "reference": "reference",
    "reference_graphics": "maps",
    "twm": "twm",
}
