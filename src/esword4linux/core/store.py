"""Content index (SQLite + FTS5).

A single `content.db` file. Each indexed module stores its pages here;
`page_fts` is an external-content FTS5 table with synchronization triggers.
The stored text is ALWAYS plain (no RTF/HTML): rich rendering is read from the
original module at display time.
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

from .library import LibraryDB, SchemaVersionError


_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)

#: How the words of a query are combined. The UI offers exactly these four.
MODE_ALL = "all"        # every term must appear (default)
MODE_ANY = "any"        # one term is enough
MODE_PHRASE = "phrase"  # the exact phrase
MODE_REGEX = "regex"    # a regular expression (FTS5 seeds, Python decides)
SEARCH_MODES = (MODE_ALL, MODE_ANY, MODE_PHRASE, MODE_REGEX)


def _words(query: str) -> list[str]:
    """Tokens of a phrase: the quoted parts are kept together."""
    phrases = re.findall(r'"([^"]+)"', query or "")
    rest = re.sub(r'"[^"]+"', " ", query or "")
    tokens = [t for t in _TOKEN.findall(rest)]
    words: list[str] = []
    for phrase in phrases:
        clean = " ".join(_TOKEN.findall(phrase))
        if clean:
            words.append(clean)
    words.extend(tokens)
    return words


def build_match(query: str, mode: str = MODE_ALL) -> str:
    """User text → FTS5 MATCH expression for the selected mode.

    - ``all``: quoted terms joined with AND, the last one a prefix (the user is
      typing it). No OR fallback any more: «all of the words» means all.
    - ``any``: quoted terms joined with OR.
    - ``phrase``: the whole query as a single quoted phrase.
    - ``regex``: the literal words found in the pattern, OR-ed (a safe
      superset; :func:`regex_hit` applies the expression itself).
    """
    query = (query or "").strip()
    if not query:
        return ""
    if mode == MODE_PHRASE:
        clean = " ".join(_TOKEN.findall(query))
        return f'"{clean}"' if clean else ""
    if mode == MODE_REGEX:
        parts = []
        for word, prefix in regex_literals(query):
            term = f'"{word}"*' if prefix else f'"{word}"'
            if term not in parts:
                parts.append(term)
        return " OR ".join(parts)
    if mode == MODE_ANY:
        words = _words(query)
        return " OR ".join(f'"{w}"' for w in words) if words else ""
    # MODE_ALL — unchanged behaviour.
    phrases = re.findall(r'"([^"]+)"', query)
    rest = re.sub(r'"[^"]+"', " ", query)
    tokens = _TOKEN.findall(rest)
    parts: list[str] = []
    for phrase in phrases:
        clean = " ".join(_TOKEN.findall(phrase))
        if clean:
            parts.append(f'"{clean}"')
    for i, tok in enumerate(tokens):
        last = i == len(tokens) - 1 and not phrases
        parts.append(f'"{tok}"*' if last else f'"{tok}"')
    return " AND ".join(parts)


def build_match_or(query: str) -> str:
    """OR of the query terms (the «any of the words» shape, no prefixes)."""
    query = (query or "").strip()
    if not query:
        return ""
    tokens = _TOKEN.findall(re.sub(r'"[^"]+"', " ", query))
    if not tokens:
        return build_match(query)
    return " OR ".join(f'"{t}"' for t in tokens)


def regex_literals(pattern: str) -> list[tuple[str, bool]]:
    """(word, is_prefix) pairs found in a regular expression.

    A word is a *prefix* candidate when a quantifier follows it or when it is
    followed/preceded by ``.*``; that only widens the FTS5 seed set. The
    expression is still the final judge, so the result is exact.
    """
    out: list[tuple[str, bool]] = []
    seen: set[str] = set()
    # Escape classes (\d, \w, \b…) are not literal words: drop them before
    # tokenising so «\bpaz\b» yields «paz» and not «bpaz».
    text = re.sub(r"\\[A-Za-z]", " ", pattern or "")
    for match in _TOKEN.finditer(text):
        word = match.group(0)
        if word in seen:
            continue
        seen.add(word)
        after = text[match.end():match.end() + 1]
        following = text[match.end():match.end() + 2]
        pre = text[max(0, match.start() - 2):match.start()]
        prefix = (
            after in ("*", "+", "{")
            or following.startswith(".*") or following.startswith(".+")
            or pre.endswith(".*")
        )
        out.append((word, prefix))
    return out


def regex_hit(pattern, row: dict) -> bool:
    """True when the compiled *pattern* matches the page text."""
    for value in (row.get("body"), row.get("title")):
        if value and pattern.search(value):
            return True
    return False


class ContentStore:
    def __init__(self, db: LibraryDB | str | Path, *, create: bool = True):
        if isinstance(db, LibraryDB):
            self.library = db
            self._owns = False
        else:
            self.library = LibraryDB(db, create=create)
            self._owns = True
        self.db_path = self.library.path
        self.conn = self.library.conn

    def attach(self, library: LibraryDB) -> None:
        """Share a LibraryDB (used by Indexer for one atomic transaction)."""
        self.library = library
        self.conn = library.conn
        self.db_path = library.path
        self._owns = False

    def close(self) -> None:
        if self._owns:
            self.library.close()

    # ── writing ──────────────────────────────────────────────────────────
    def delete_module(self, module_id: int) -> None:
        with self.library.transaction():
            self.conn.execute("DELETE FROM page WHERE module_id=?", (module_id,))
            self.conn.execute(
                "UPDATE module SET pages=0, index_status='pending', "
                "index_error=NULL, index_verified=0, index_revision_hash=NULL, "
                "indexed_at=NULL WHERE id=?",
                (module_id,),
            )

    def _insert_pages(self, module_id: int, kind: str, pages: list[dict]) -> int:
        rows = [
            (module_id, kind, p["ref"], p.get("title") or "", p.get("body") or "",
             p.get("book"), p.get("chapter"), p.get("verse"), p.get("ord") or 0)
            for p in pages
        ]
        self.conn.executemany(
            "INSERT OR REPLACE INTO page "
            "(module_id, kind, ref, title, body, book, chapter, verse, ord) "
            "VALUES (?,?,?,?,?,?,?,?,?)", rows,
        )
        return int(self.conn.execute(
            "SELECT COUNT(*) FROM page WHERE module_id=?", (module_id,)
        ).fetchone()[0])

    def _write_module_index(
        self,
        module_id: int,
        pages: int,
        *,
        revision_hash: str | None = None,
        status: str = "ready",
    ) -> None:
        self.conn.execute(
            "UPDATE module SET pages=?, index_status=?, index_error=NULL, "
            "index_verified=1, index_revision_hash=?, indexed_at=? WHERE id=?",
            (pages, status, revision_hash, time.time(), module_id),
        )

    def add_pages(self, module_id: int, kind: str, pages: list[dict],
                  **meta) -> int:
        """Insert/replace a module's pages; returns the real page count."""
        with self.library.transaction():
            actual = self._insert_pages(module_id, kind, pages)
            self.conn.execute(
                "UPDATE module SET pages=? WHERE id=?", (actual, module_id)
            )
            return actual

    def replace_module(
        self,
        module_id: int,
        kind: str,
        pages: list[dict],
        *,
        module_uid: str | None = None,
        revision_hash: str | None = None,
        rel_path_snapshot: str | None = None,
        title_snapshot: str | None = None,
    ) -> int:
        """Atomically replace pages, FTS and the module's index metadata.

        The previous rows remain until COMMIT.  Nested calls join the caller's
        transaction, which is what ``Indexer`` uses to include catalog state.
        """
        with self.library.transaction():
            self.conn.execute("DELETE FROM page WHERE module_id=?", (module_id,))
            actual = self._insert_pages(module_id, kind, pages)
            self._write_module_index(
                module_id, actual, revision_hash=revision_hash, status="ready"
            )
            return actual

    def verify_fts(self) -> None:
        """Raise sqlite3.DatabaseError if the FTS5 index is inconsistent."""
        self.conn.execute(
            "INSERT INTO page_fts(page_fts) VALUES('integrity-check')"
        )

    # ── querying ─────────────────────────────────────────────────────────
    def search(self, query: str, module_ids: list[int], limit: int = 200,
               kinds: list[str] | None = None,
               book: int | None = None,
               chapter: int | None = None,
               book_range: tuple[int, int] | None = None,
               chapter_range: tuple[int, int] | None = None,
               mode: str = MODE_ALL,
               pattern=None) -> list[dict]:
        if not module_ids:
            return []
        match = build_match(query, mode)
        if not match:
            return []
        # The regex mode filters the FTS5 candidates in Python, so it needs a
        # wider window; the final list is trimmed to `limit` below.
        fetch = limit
        if mode == MODE_REGEX:
            fetch = min(2000, max(limit, limit * 10))
        rows = self._run_match(
            match, module_ids, fetch, kinds, book, chapter,
            book_range, chapter_range,
        )
        if mode == MODE_REGEX and pattern is not None:
            rows = [row for row in rows if regex_hit(pattern, row)][:limit]
        return rows

    def _run_match(self, match: str, module_ids: list[int], limit: int,
                   kinds: list[str] | None,
                   book: int | None = None,
                   chapter: int | None = None,
                   book_range: tuple[int, int] | None = None,
                   chapter_range: tuple[int, int] | None = None) -> list[dict]:
        placeholders = ",".join("?" * len(module_ids))
        sql = (
            "SELECT p.id, p.module_id, p.kind, p.ref, p.title, p.body, "
            "p.book, p.chapter, p.verse, "
            "bm25(page_fts) AS rank, "
            "snippet(page_fts, 0, '<b>', '</b>', '…', 24) AS snip "
            "FROM page_fts JOIN page p ON p.id = page_fts.rowid "
            f"WHERE page_fts MATCH ? AND p.module_id IN ({placeholders})"
        )
        params: list = [match, *module_ids]
        if kinds:
            sql += " AND p.kind IN (" + ",".join("?" * len(kinds)) + ")"
            params.extend(kinds)
        # Bible-only restrictions. The columns already exist in `page` and are
        # indexed by idx_page_loc(book, chapter, verse): no schema change and
        # no reindex. They are applied to the joined row, so they only remove
        # results, never block.
        if book is not None:
            sql += " AND p.book = ?"
            params.append(int(book))
        if book_range is not None:
            lo, hi = book_range
            sql += " AND p.book BETWEEN ? AND ?"
            params.extend((int(lo), int(hi)))
        if chapter is not None:
            sql += " AND p.chapter = ?"
            params.append(int(chapter))
        if chapter_range is not None:
            lo, hi = chapter_range
            sql += " AND p.chapter BETWEEN ? AND ?"
            params.extend((int(lo), int(hi)))
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        try:
            return [dict(r) for r in self.conn.execute(sql, params)]
        except sqlite3.OperationalError:
            return []

    def count_pages(self, module_id: int) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM page WHERE module_id=?", (module_id,)
        ).fetchone()
        return int(row[0] or 0)

    def page(self, module_id: int, ref: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM page WHERE module_id=? AND ref=?", (module_id, ref)
        ).fetchone()
        return dict(row) if row else None

    def total_pages(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM page").fetchone()[0])

    def db_size(self) -> int:
        try:
            return self.db_path.stat().st_size
        except OSError:
            return 0

    def purge_unknown(self, known_ids: set[int]) -> None:
        """Deletes pages of modules that no longer exist in the catalog."""
        if not known_ids:
            return
        rows = self.conn.execute("SELECT DISTINCT module_id FROM page").fetchall()
        for r in rows:
            if r[0] not in known_ids:
                self.delete_module(r[0])
