"""Single SQLite library database.

One ``library.db`` per profile holds the catalog, module identity, extracted
pages and the FTS5 index.  SQLite therefore owns the atomicity of an indexing
operation: catalog state, pages and FTS are committed together.

The database is opened by a :class:`LibraryDB`; :class:`Catalog` and
:class:`ContentStore` are thin facades over the same object.  Each thread or
unit of work may open its own connection to the same file, as long as writes
are serialised by SQLite and by the profile writer lock.
"""

from __future__ import annotations

import fcntl
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

APPLICATION_ID = 0x45535744  # "ESWD"
SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS library (
    uid                TEXT PRIMARY KEY,
    root_real          TEXT NOT NULL UNIQUE,
    root_display       TEXT,
    status             TEXT NOT NULL DEFAULT 'unknown',
    created_at         REAL,
    last_seen_at       REAL,
    last_scan_complete REAL
);

CREATE TABLE IF NOT EXISTS module (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    uid                 TEXT UNIQUE,
    library_uid         TEXT REFERENCES library(uid),
    path                TEXT NOT NULL,
    rel_path            TEXT NOT NULL,
    filename            TEXT NOT NULL,
    ext                 TEXT,
    structure           TEXT,
    kind                TEXT NOT NULL DEFAULT 'unknown',
    title               TEXT,
    abbreviation        TEXT,
    language            TEXT DEFAULT 'und',
    encrypted           INTEGER NOT NULL DEFAULT 0,
    entries             INTEGER NOT NULL DEFAULT 0,
    size                INTEGER NOT NULL DEFAULT 0,
    mtime               REAL DEFAULT 0,
    mtime_ns            INTEGER,
    ctime_ns            INTEGER,
    fingerprint         TEXT,
    quick_sig           TEXT,
    revision_hash       TEXT,
    availability        TEXT NOT NULL DEFAULT 'available',
    availability_at     REAL,
    identity_state      TEXT NOT NULL DEFAULT 'provisional',
    identity_evidence   TEXT,
    duplicate_of        INTEGER REFERENCES module(id),
    index_status        TEXT NOT NULL DEFAULT 'pending',
    index_error         TEXT,
    index_verified      INTEGER NOT NULL DEFAULT 0,
    index_revision_hash TEXT,
    pages               INTEGER NOT NULL DEFAULT 0,
    indexed_at          REAL,
    last_seen_at        REAL,
    UNIQUE(library_uid, path)
);

CREATE INDEX IF NOT EXISTS idx_module_kind         ON module(kind);
CREATE INDEX IF NOT EXISTS idx_module_status       ON module(index_status);
CREATE INDEX IF NOT EXISTS idx_module_availability ON module(availability);
CREATE INDEX IF NOT EXISTS idx_module_uid          ON module(uid);
CREATE INDEX IF NOT EXISTS idx_module_library      ON module(library_uid);
CREATE INDEX IF NOT EXISTS idx_module_revision     ON module(revision_hash);
CREATE INDEX IF NOT EXISTS idx_module_duplicate    ON module(duplicate_of);

CREATE TABLE IF NOT EXISTS module_alias (
    module_id   INTEGER NOT NULL REFERENCES module(id) ON DELETE CASCADE,
    library_uid TEXT,
    path        TEXT NOT NULL,
    rel_path    TEXT NOT NULL,
    kind        TEXT NOT NULL,
    first_seen  REAL,
    last_seen   REAL,
    UNIQUE(library_uid, path, module_id)
);
CREATE INDEX IF NOT EXISTS idx_alias_module ON module_alias(module_id);
CREATE INDEX IF NOT EXISTS idx_alias_rel    ON module_alias(library_uid, rel_path);

CREATE TABLE IF NOT EXISTS scan_run (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  REAL,
    finished_at REAL,
    root_real   TEXT,
    mode        TEXT,
    status      TEXT,
    files_seen  INTEGER DEFAULT 0,
    errors      INTEGER DEFAULT 0,
    complete    INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS page (
    id        INTEGER PRIMARY KEY,
    module_id INTEGER NOT NULL REFERENCES module(id) ON DELETE CASCADE,
    kind      TEXT NOT NULL,
    ref       TEXT NOT NULL,
    title     TEXT,
    body      TEXT,
    book      INTEGER,
    chapter   INTEGER,
    verse     INTEGER,
    ord       INTEGER,
    UNIQUE(module_id, ref)
);
CREATE INDEX IF NOT EXISTS idx_page_module ON page(module_id);
CREATE INDEX IF NOT EXISTS idx_page_loc    ON page(book, chapter, verse);

CREATE VIRTUAL TABLE IF NOT EXISTS page_fts USING fts5(
    body, title,
    content='page',
    content_rowid='id',
    tokenize="unicode61 remove_diacritics 2"
);

CREATE TRIGGER IF NOT EXISTS page_ai AFTER INSERT ON page BEGIN
  INSERT INTO page_fts(rowid, body, title) VALUES (new.id, new.body, new.title);
END;
CREATE TRIGGER IF NOT EXISTS page_ad AFTER DELETE ON page BEGIN
  INSERT INTO page_fts(page_fts, rowid, body, title)
    VALUES ('delete', old.id, old.body, old.title);
END;
CREATE TRIGGER IF NOT EXISTS page_au AFTER UPDATE ON page BEGIN
  INSERT INTO page_fts(page_fts, rowid, body, title)
    VALUES ('delete', old.id, old.body, old.title);
  INSERT INTO page_fts(rowid, body, title) VALUES (new.id, new.body, new.title);
END;
"""


class LibraryError(RuntimeError):
    """The library database cannot be opened or is not ours."""


class SchemaVersionError(LibraryError):
    """The database schema is newer or otherwise incompatible."""


class LibraryDB:
    """Owns one SQLite connection to ``library.db``.

    ``create=True`` creates a new database with the current schema.  A missing
    database with ``create=False`` is an error: callers must never silently
    replace a configured profile with an empty one.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        create: bool = False,
        read_only: bool = False,
        profile_uuid: str = "",
        environment: str = "",
    ):
        self.path = Path(path).expanduser()
        self.read_only = read_only
        self._owns = True
        self._explicit = 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        existed = self.path.exists() and self.path.stat().st_size > 0
        if not existed and not create:
            raise SchemaVersionError(f"library database does not exist: {self.path}")
        if read_only:
            uri = "file:" + str(self.path.resolve()) + "?mode=ro"
            self.conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        else:
            self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=5000")
        if not read_only:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        if not existed:
            if read_only:
                self.conn.close()
                raise SchemaVersionError(f"library database does not exist: {self.path}")
            self.conn.executescript(SCHEMA)
            self.conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
            self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            for key, value in (
                ("schema_version", str(SCHEMA_VERSION)),
                ("app_version", ""),
                ("profile_uuid", profile_uuid),
                ("environment", environment),
                ("created_at", time.strftime("%Y-%m-%dT%H:%M:%S")),
                ("index_format", "fts5-unicode61-2"),
            ):
                self.conn.execute(
                    "INSERT OR IGNORE INTO meta(key,value) VALUES(?,?)",
                    (key, value),
                )
            self.conn.commit()
        else:
            app_id = int(self.conn.execute("PRAGMA application_id").fetchone()[0])
            version = int(self.conn.execute("PRAGMA user_version").fetchone()[0])
            if app_id not in (0, APPLICATION_ID):
                self.conn.close()
                raise SchemaVersionError(
                    f"not an esword4linux library (application_id={app_id}): "
                    f"{self.path}"
                )
            if version > SCHEMA_VERSION:
                self.conn.close()
                raise SchemaVersionError(
                    f"library schema {version} in {self.path}; "
                    f"expected {SCHEMA_VERSION}"
                )
            if version < SCHEMA_VERSION:
                self.conn.close()
                raise SchemaVersionError(
                    f"library schema {version} in {self.path}; "
                    f"migration required to {SCHEMA_VERSION}"
                )
        self.normalize_interrupted()

    # ── identity ─────────────────────────────────────────────────────────
    def meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key=?", (key,)
        ).fetchone()
        return str(row[0]) if row else default

    def set_meta(self, key: str, value: str, *, commit: bool = True) -> None:
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        if commit:
            self.commit_if_needed()

    @property
    def profile_uuid(self) -> str:
        return self.meta("profile_uuid", "") or ""

    @property
    def environment(self) -> str:
        return self.meta("environment", "") or ""

    def normalize_interrupted(self) -> None:
        """A crash may leave a module marked ``indexing``; make it retryable."""
        if self.read_only:
            return
        try:
            self.conn.execute(
                "UPDATE module SET index_status='pending', "
                "index_error='interrupted indexing' "
                "WHERE index_status='indexing'"
            )
            self.conn.commit()
        except sqlite3.Error:
            self.conn.rollback()

    # ── transactions ─────────────────────────────────────────────────────
    @property
    def in_transaction(self) -> bool:
        return bool(self._explicit)

    def commit_if_needed(self) -> None:
        """Commit ordinary writes, but never an explicit outer transaction."""
        if self._explicit == 0:
            self.conn.commit()

    @contextmanager
    def transaction(self, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """Outer transaction; nested calls join the active transaction."""
        if self._explicit:
            self._explicit += 1
            try:
                yield self.conn
            finally:
                self._explicit -= 1
            return
        self._explicit = 1
        try:
            self.conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield self.conn
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise
        finally:
            self._explicit = 0

    @contextmanager
    def writer_lock(self, *, blocking: bool = False) -> Iterator[Path]:
        """Cooperative per-database writer lock (scan/index/move)."""
        lock_path = self.path.parent / ".library.lock"
        handle = lock_path.open("a+", encoding="utf-8")
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(handle.fileno(), flags)
        except OSError as exc:
            handle.close()
            raise LibraryError(
                f"library is locked by another writer: {lock_path}"
            ) from exc
        try:
            yield lock_path
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()

    # ── integrity / lifecycle ────────────────────────────────────────────
    def quick_check(self) -> None:
        row = self.conn.execute("PRAGMA quick_check").fetchone()
        if not row or str(row[0]).lower() != "ok":
            raise LibraryError(f"library integrity check failed: {row[0] if row else '?'}")

    def checkpoint(self) -> None:
        if self.read_only:
            return
        try:
            self.conn.execute("PRAGMA wal_checkpoint(FULL)")
        except sqlite3.Error:
            pass

    def close(self) -> None:
        if not self._owns:
            return
        try:
            self.checkpoint()
        finally:
            try:
                self.conn.close()
            except Exception:
                pass
            self._owns = False
