"""Phase 5B identity, revision and selective reindex regressions (I01-I20/A)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from esword4linux.core.catalog import Catalog
from esword4linux.core.identity import FileSnapshot, sha256_file
from esword4linux.core.indexer import Indexer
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
    library = tmp_path / "library"
    library.mkdir()
    catalog = Catalog(tmp_path / "library.db")
    store = ContentStore(catalog.library)
    return library, catalog, store


def _index(catalog: Catalog, store: ContentStore, rel: str) -> int:
    row = catalog.by_rel_path(rel)
    assert row is not None
    return Indexer(catalog, store).index_module(row)


def _row(catalog: Catalog, rel: str) -> dict:
    row = catalog.by_rel_path(rel)
    assert row is not None
    return row


# I01
def test_i01_equivalent_root_paths_keep_identity(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        alias = tmp_path / "alias"
        alias.symlink_to(library, target_is_directory=True)
        result = catalog.scan(alias)
        again = _row(catalog, "a.bblx")
        assert result.added == 0
        assert (again["id"], again["uid"]) == (row["id"], row["uid"])
    finally:
        catalog.close(); store.close()


# I02
def test_i02_symlinked_file_keeps_identity(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        before = _row(catalog, "a.bblx")
        (library / "alias.bblx").symlink_to(library / "a.bblx")
        catalog.scan(library)
        rows = catalog.modules(include_duplicates=True)
        assert len(rows) == 1
        assert (rows[0]["id"], rows[0]["uid"]) == (before["id"], before["uid"])
    finally:
        catalog.close(); store.close()


# I03
def test_i03_rename_preserves_id_uid_and_content(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        _index(catalog, store, "a.bblx")
        (library / "a.bblx").rename(library / "b.bblx")
        catalog.scan(library)
        moved = _row(catalog, "b.bblx")
        assert (moved["id"], moved["uid"]) == (row["id"], row["uid"])
        assert moved["index_status"] == "ready"
        assert catalog.by_rel_path("a.bblx")["id"] == row["id"]
        assert store.count_pages(row["id"]) == 1
    finally:
        catalog.close(); store.close()


# I04
def test_i04_move_within_library_preserves_identity(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        (library / "sub").mkdir()
        (library / "a.bblx").rename(library / "sub" / "a.bblx")
        catalog.scan(library)
        moved = _row(catalog, "sub/a.bblx")
        assert (moved["id"], moved["uid"]) == (row["id"], row["uid"])
    finally:
        catalog.close(); store.close()


# I05
def test_i05_moved_library_preserves_module_and_library_identity(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        moved = tmp_path / "moved"
        moved.mkdir()
        (library / "a.bblx").rename(moved / "a.bblx")
        library.rmdir()
        catalog.scan(moved)
        again = _row(catalog, "a.bblx")
        assert (again["id"], again["uid"]) == (row["id"], row["uid"])
        assert again["library_uid"] == row["library_uid"]
    finally:
        catalog.close(); store.close()


# I06
def test_i06_identical_duplicates_keep_separate_ids(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        _bible(library / "b.bblx")
        catalog.scan(library)
        rows = catalog.modules(include_duplicates=True)
        assert len(rows) == 2
        assert len({r["id"] for r in rows}) == 2
        assert len({r["uid"] for r in rows}) == 2
        assert any(r["duplicate_of"] is not None for r in rows)
    finally:
        catalog.close(); store.close()


# I07
def test_i07_same_filename_different_content_stays_separate(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "one" / "x.bblx", "One", "one")
        _bible(library / "two" / "x.bblx", "Two", "two")
        catalog.scan(library)
        rows = catalog.modules(include_duplicates=True)
        assert len(rows) == 2
        assert len({r["uid"] for r in rows}) == 2
    finally:
        catalog.close(); store.close()


# I08
def test_i08_same_title_different_content_stays_separate(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "Same", "one")
        _bible(library / "b.bblx", "Same", "two")
        catalog.scan(library)
        rows = catalog.modules(include_duplicates=True)
        assert len(rows) == 2
        assert len({r["uid"] for r in rows}) == 2
    finally:
        catalog.close(); store.close()


# I09 / I10 / I11
def test_i09_content_change_is_a_new_revision_and_only_that_module_reindexes(
    tmp_path,
):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "A", "alpha")
        _bible(library / "b.bblx", "B", "beta")
        catalog.scan(library)
        _index(catalog, store, "a.bblx")
        _index(catalog, store, "b.bblx")
        a = _row(catalog, "a.bblx")
        b = _row(catalog, "b.bblx")
        old_a = store.page(a["id"], "1:1:1")["body"]
        old_b_pages = store.count_pages(b["id"])
        _bible(library / "a.bblx", "A", "changed")
        catalog.scan(library)
        changed = _row(catalog, "a.bblx")
        assert (changed["id"], changed["uid"]) == (a["id"], a["uid"])
        assert changed["revision_hash"] != a["revision_hash"]
        assert changed["index_status"] == "stale"
        assert store.page(a["id"], "1:1:1")["body"] == old_a
        assert store.count_pages(b["id"]) == old_b_pages
        _index(catalog, store, "a.bblx")
        assert store.page(a["id"], "1:1:1")["body"] == "changed"
        assert _row(catalog, "a.bblx")["index_status"] == "ready"
        assert store.count_pages(b["id"]) == old_b_pages
        from esword4linux.core.search import SearchEngine
        hits = SearchEngine(catalog, store).search("changed").hits
        assert any(hit.module_id == a["id"] for hit in hits)
    finally:
        catalog.close(); store.close()


# I12
def test_i12_historical_alias_resolves_for_persisted_rel_path(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "old.bblx")
        catalog.scan(library)
        row = _row(catalog, "old.bblx")
        (library / "old.bblx").rename(library / "new.bblx")
        catalog.scan(library)
        assert catalog.by_rel_path("old.bblx")["id"] == row["id"]
        assert catalog.by_rel_path("new.bblx")["id"] == row["id"]
    finally:
        catalog.close(); store.close()


# I13
def test_i13_repeated_scan_is_idempotent(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        result = catalog.scan(library)
        again = _row(catalog, "a.bblx")
        assert result.added == 0
        assert result.skipped == 1
        assert (again["id"], again["uid"]) == (row["id"], row["uid"])
    finally:
        catalog.close(); store.close()


# I14 / I15 / I16 / I17
def test_i14_i17_incomplete_and_partial_scans_preserve_identity(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        _bible(library / "b.bblx", "B", "beta")
        catalog.scan(library)
        a = _row(catalog, "a.bblx")
        b = _row(catalog, "b.bblx")
        (library / "b.bblx").unlink()
        catalog.scan(library)
        missing = _row(catalog, "b.bblx")
        assert missing["id"] == b["id"]
        assert missing["availability"] == "missing"
        assert store.count_pages(b["id"]) == 0
        # Reconnect restores availability without changing identity.
        _bible(library / "b.bblx", "B", "beta")
        catalog.scan(library)
        assert _row(catalog, "b.bblx")["id"] == b["id"]
        assert _row(catalog, "b.bblx")["availability"] == "available"
        assert _row(catalog, "a.bblx")["id"] == a["id"]
    finally:
        catalog.close(); store.close()


def test_i14_empty_scan_does_not_purge(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        empty = tmp_path / "empty"
        empty.mkdir()
        result = catalog.scan(empty)
        assert result.removed == 0
        assert catalog.module(row["id"]) is not None
        assert catalog.module(row["id"])["availability"] != "missing"
    finally:
        catalog.close(); store.close()


def test_i15_disconnected_library_raises_without_purge(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        with pytest.raises(FileNotFoundError):
            catalog.scan(tmp_path / "missing")
        assert catalog.module(row["id"]) is not None
    finally:
        catalog.close(); store.close()


# I18
def test_i18_permission_error_is_incomplete_and_does_not_purge(tmp_path):
    library, catalog, store = _setup(tmp_path)
    blocked = library / "blocked"
    blocked.mkdir()
    _bible(blocked / "b.bblx")
    try:
        catalog.scan(library)
        blocked.chmod(0o000)
        result = catalog.scan(library)
        assert result.errors >= 1
        assert catalog.module(_row(catalog, "blocked/b.bblx")["id"]) is not None
    finally:
        blocked.chmod(0o700)
        catalog.close(); store.close()


# I19
def test_i19_full_hash_detects_middle_change_even_with_same_size(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "A", "In the beginning")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        before = row["revision_hash"]
        snapshot = FileSnapshot.capture(library / "a.bblx")
        conn = sqlite3.connect(library / "a.bblx")
        conn.execute(
            "UPDATE Bible SET Scripture='In the beginNing' "
            "WHERE Book=1 AND Chapter=1 AND Verse=1"
        )
        conn.commit(); conn.close()
        assert sha256_file(library / "a.bblx") != before
        catalog.scan(library)
        assert _row(catalog, "a.bblx")["revision_hash"] != before
        assert _row(catalog, "a.bblx")["index_status"] in ("pending", "stale")
    finally:
        catalog.close(); store.close()


# A01
def test_a01_reused_path_is_not_called_confirmed_revision(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "A", "old")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        (library / "a.bblx").unlink()
        _bible(library / "a.bblx", "Replacement", "new")
        catalog.scan(library)
        again = _row(catalog, "a.bblx")
        assert again["id"] == row["id"]
        assert again["identity_state"] in ("revision_unverified", "ambiguous")
    finally:
        catalog.close(); store.close()


# A02
def test_a02_name_swap_is_ambiguous_not_silent(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "A", "aaa")
        _bible(library / "b.bblx", "B", "bbb")
        catalog.scan(library)
        before = {r["rel_path"]: r for r in catalog.modules()}
        tmp = library / "tmp.bblx"
        (library / "a.bblx").rename(tmp)
        (library / "b.bblx").rename(library / "a.bblx")
        tmp.rename(library / "b.bblx")
        catalog.scan(library)
        after = {r["rel_path"]: r for r in catalog.modules(include_duplicates=True)}
        assert after["a.bblx"]["id"] == before["a.bblx"]["id"]
        assert after["b.bblx"]["id"] == before["b.bblx"]["id"]
        assert after["a.bblx"]["identity_state"] == "ambiguous"
        assert after["b.bblx"]["identity_state"] == "ambiguous"
    finally:
        catalog.close(); store.close()


# A03
def test_a03_alias_with_multiple_hash_candidates_is_ambiguous(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "A", "same")
        _bible(library / "b.bblx", "A", "same")
        catalog.scan(library)
        _bible(library / "c.bblx", "A", "same")
        catalog.scan(library)
        row = _row(catalog, "c.bblx")
        assert row["identity_state"] == "ambiguous"
        assert len(catalog.modules(include_duplicates=True)) == 3
    finally:
        catalog.close(); store.close()


# A04
def test_a04_change_with_preserved_mtime_is_detected(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx", "A", "In the beginning")
        catalog.scan(library)
        old = _row(catalog, "a.bblx")
        st = (library / "a.bblx").stat()
        conn = sqlite3.connect(library / "a.bblx")
        conn.execute(
            "UPDATE Bible SET Scripture='In the beginNing' "
            "WHERE Book=1 AND Chapter=1 AND Verse=1"
        )
        conn.commit(); conn.close()
        import os
        os.utime(library / "a.bblx", ns=(st.st_atime_ns, st.st_mtime_ns))
        catalog.scan(library)
        new = _row(catalog, "a.bblx")
        assert new["revision_hash"] != old["revision_hash"]
        assert new["index_status"] in ("pending", "stale")
    finally:
        catalog.close(); store.close()


# A05
def test_a05_ctime_change_is_persisted_and_rechecked(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "a.bblx")
        catalog.scan(library)
        row = _row(catalog, "a.bblx")
        quick = row["quick_sig"]
        ctime = row["ctime_ns"]
        import os
        st = (library / "a.bblx").stat()
        os.utime(library / "a.bblx", ns=(st.st_atime_ns, st.st_mtime_ns + 1))
        catalog.scan(library)
        again = _row(catalog, "a.bblx")
        assert again["quick_sig"] == quick
        assert again["ctime_ns"] != ctime
        assert again["revision_hash"] == row["revision_hash"]
    finally:
        catalog.close(); store.close()


# A09
def test_a09_failed_replace_preserves_previous_content(tmp_path):
    _library, catalog, store = _setup(tmp_path)
    try:
        catalog.conn.execute(
            "INSERT INTO module(id, path, rel_path, filename, ext, kind, title, "
            "abbreviation, index_status) VALUES(1, ?, 'x.bblx', 'x.bblx', "
            "'bblx', 'bible', 'X', 'X', 'ready')",
            (str(tmp_path / "x.bblx"),),
        )
        catalog.conn.commit()
        store.add_pages(1, "bible", [{"ref": "1", "body": "old"}])
        with pytest.raises(Exception):
            store.replace_module(1, "bible", [{"body": "missing ref"}])
        assert store.page(1, "1")["body"] == "old"
    finally:
        catalog.close(); store.close()


# A12
def test_a12_duplicate_refs_store_real_page_count(tmp_path):
    _library, catalog, store = _setup(tmp_path)
    try:
        catalog.conn.execute(
            "INSERT INTO module(id, path, rel_path, filename, ext, kind, title, "
            "abbreviation, index_status) VALUES(1, ?, 'x.bblx', 'x.bblx', "
            "'bblx', 'bible', 'X', 'X', 'ready')",
            (str(tmp_path / "x.bblx"),),
        )
        catalog.conn.commit()
        count = store.add_pages(
            1, "bible",
            [{"ref": "1", "body": "one"}, {"ref": "1", "body": "two"}],
        )
        assert count == 1
        row = store.conn.execute(
            "SELECT pages FROM module WHERE id=1"
        ).fetchone()
        assert row[0] == 1
        assert store.total_pages() == 1
    finally:
        catalog.close(); store.close()


def test_i02b_symlink_alias_and_target_in_initial_scan_are_one_module(tmp_path):
    library, catalog, store = _setup(tmp_path)
    try:
        _bible(library / "BIBLIAS" / "kjv.bblx", "KJV", "In the beginning")
        (library / "kjv.bblx").symlink_to(library / "BIBLIAS" / "kjv.bblx")
        catalog.scan(library)
        rows = catalog.modules(include_duplicates=True)
        assert len(rows) == 1
        assert rows[0]["rel_path"] == "BIBLIAS/kjv.bblx"
        assert catalog.by_rel_path("BIBLIAS/kjv.bblx")["id"] == rows[0]["id"]
    finally:
        catalog.close(); store.close()
