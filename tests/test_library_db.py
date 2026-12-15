"""Single library.db: schema, transactions, FTS and recovery regressions."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from esword4linux.core.catalog import Catalog
from esword4linux.core.indexer import Indexer
from esword4linux.core.library import (
    APPLICATION_ID,
    SCHEMA_VERSION,
    LibraryDB,
    LibraryError,
    SchemaVersionError,
)
from esword4linux.core.store import ContentStore


def _bible(path: Path, title: str = "A", body: str = "In the beginning") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            "CREATE TABLE Details(Title TEXT, Abbreviation TEXT);"
            f"INSERT INTO Details VALUES('{title}','{title}');"
            "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
            f"INSERT INTO Bible VALUES(1,1,1,'{body}');"
        )
        conn.commit()
    finally:
        conn.close()


def _setup(tmp_path: Path):
    library = tmp_path / "modules"
    library.mkdir()
    db = LibraryDB(tmp_path / "library.db", create=True)
    catalog = Catalog(db)
    store = ContentStore(db)
    return library, db, catalog, store


def _insert_module(catalog: Catalog, module_id: int, path: Path,
                   rel: str = "a.bblx") -> None:
    catalog.conn.execute(
        "INSERT INTO module(id, path, rel_path, filename, ext, kind, title, "
        "abbreviation, index_status) VALUES(?,?,?,?,?,?,?,?, 'pending')",
        (module_id, str(path), rel, path.name, path.suffix.lstrip("."),
         "bible", "A", "A"),
    )
    catalog.conn.commit()


def test_schema_identity_and_foreign_keys(tmp_path):
    db = LibraryDB(tmp_path / "library.db", create=True,
                   profile_uuid="uuid-1", environment="prod")
    try:
        assert db.conn.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
        assert db.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert db.profile_uuid == "uuid-1"
        assert db.environment == "prod"
        assert db.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):
            db.conn.execute(
                "INSERT INTO page(module_id, kind, ref, body) VALUES(999,'bible','1','x')"
            )
            db.conn.commit()
        db.conn.rollback()
    finally:
        db.close()


def test_missing_database_is_never_created_implicitly(tmp_path):
    path = tmp_path / "missing.db"
    with pytest.raises(SchemaVersionError):
        LibraryDB(path, create=False)
    assert not path.exists()


def test_unknown_schema_is_rejected(tmp_path):
    path = tmp_path / "library.db"
    db = LibraryDB(path, create=True)
    db.conn.execute("PRAGMA user_version=99")
    db.conn.commit()
    db.close()
    with pytest.raises(SchemaVersionError):
        LibraryDB(path, create=False)


def test_transaction_rolls_back_pages_and_catalog_state(tmp_path):
    library, db, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = catalog.by_rel_path("a.bblx")
        assert row is not None
        store.add_pages(row["id"], "bible", [{"ref": "1:1:1", "body": "old"}])
        with pytest.raises(RuntimeError):
            with db.transaction():
                store.replace_module(
                    row["id"], "bible", [{"ref": "1:1:1", "body": "new"}]
                )
                catalog.set_status(row["id"], "ready")
                raise RuntimeError("abort")
        assert store.page(row["id"], "1:1:1")["body"] == "old"
        assert catalog.module(row["id"])["index_status"] == "pending"
    finally:
        db.close()


def test_indexer_commits_catalog_pages_and_fts_together(tmp_path):
    library, db, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "A", "alpha beta")
        catalog.scan(library)
        row = catalog.by_rel_path("a.bblx")
        n = Indexer(catalog, store).index_module(row)
        assert n == 1
        assert catalog.module(row["id"])["index_status"] == "ready"
        assert store.page(row["id"], "1:1:1")["body"] == "alpha beta"
        assert store.search("alpha", [row["id"]])[0]["module_id"] == row["id"]
        store.verify_fts()
    finally:
        db.close()


def test_fts_can_be_rebuilt_from_page_rows(tmp_path):
    library, db, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "A", "rebuild me")
        catalog.scan(library)
        row = catalog.by_rel_path("a.bblx")
        Indexer(catalog, store).index_module(row)
        db.conn.execute("INSERT INTO page_fts(page_fts) VALUES('delete-all')")
        db.conn.commit()
        assert store.search("rebuild", [row["id"]]) == []
        db.conn.execute("INSERT INTO page_fts(page_fts) VALUES('rebuild')")
        db.conn.commit()
        assert store.search("rebuild", [row["id"]])[0]["module_id"] == row["id"]
    finally:
        db.close()


def test_reader_sees_previous_snapshot_during_write(tmp_path):
    library, db, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "A", "before")
        catalog.scan(library)
        row = catalog.by_rel_path("a.bblx")
        Indexer(catalog, store).index_module(row)
        reader = LibraryDB(db.path, create=False, read_only=True)
        try:
            assert reader.conn.execute(
                "SELECT body FROM page WHERE module_id=?", (row["id"],)
            ).fetchone()[0] == "before"
            with pytest.raises(RuntimeError):
                with db.transaction():
                    db.conn.execute(
                        "UPDATE page SET body='after' WHERE module_id=?", (row["id"],)
                    )
                    # The reader's WAL snapshot remains the old committed value.
                    assert reader.conn.execute(
                        "SELECT body FROM page WHERE module_id=?", (row["id"],)
                    ).fetchone()[0] == "before"
                    raise RuntimeError("rollback")
        finally:
            reader.close()
    finally:
        db.close()


def test_interrupted_indexing_is_normalized_on_open(tmp_path):
    library, db, catalog, store = _setup(tmp_path)
    _bible(library / "a.bblx")
    catalog.scan(library)
    row = catalog.by_rel_path("a.bblx")
    catalog.set_status(row["id"], "indexing")
    db.close()
    reopened = LibraryDB(db.path, create=False)
    try:
        again = Catalog(reopened).module(row["id"])
        assert again["index_status"] == "pending"
        assert "interrupted" in (again["index_error"] or "")
    finally:
        reopened.close()


def test_missing_storage_does_not_purge_records(tmp_path):
    library, db, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = catalog.by_rel_path("a.bblx")
        with pytest.raises(FileNotFoundError):
            catalog.scan(tmp_path / "disconnected")
        assert catalog.module(row["id"]) is not None
    finally:
        db.close()


def test_indexing_never_modifies_the_module(tmp_path):
    library, db, catalog, store = _setup(tmp_path)
    try:
        module = library / "a.bblx"
        _bible(module, "A", "immutable")
        before = hashlib.sha256(module.read_bytes()).hexdigest()
        catalog.scan(library)
        row = catalog.by_rel_path("a.bblx")
        Indexer(catalog, store).index_module(row)
        assert hashlib.sha256(module.read_bytes()).hexdigest() == before
    finally:
        db.close()


def test_writer_lock_serialises_two_connections(tmp_path):
    db = LibraryDB(tmp_path / "library.db", create=True)
    other = LibraryDB(db.path, create=False)
    try:
        with db.writer_lock():
            with pytest.raises(LibraryError):
                with other.writer_lock():
                    pass
    finally:
        other.close()
        db.close()


def test_scanner_ignores_reserved_esword4linux_directory(tmp_path):
    library, db, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        _bible(library / ".esword4linux" / "internal.bblx")
        result = catalog.scan(library)
        assert result.total == 1
        assert catalog.by_rel_path("a.bblx") is not None
        assert catalog.by_rel_path(".esword4linux/internal.bblx") is None
    finally:
        db.close()


def test_corrupt_database_is_reported(tmp_path):
    path = tmp_path / "library.db"
    path.write_bytes(b"not sqlite")
    with pytest.raises((sqlite3.DatabaseError, LibraryError)):
        LibraryDB(path, create=False)
