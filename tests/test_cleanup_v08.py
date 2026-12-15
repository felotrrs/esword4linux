"""Inventory-based cleanup: verified old indexes only, with strong guards."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import types
from pathlib import Path

import pytest

from esword4linux.core.cleanup import (
    CleanupError,
    CleanupItem,
    delete_items,
    inventory,
    validate_item,
)
from esword4linux.core.legacy import LegacyData
from esword4linux.core.profiles import ProfileRegistry
from esword4linux.core.runtime import RuntimeEnvironment
from esword4linux.core.transition import cleanup_authorized


def _env(tmp_path: Path) -> RuntimeEnvironment:
    return RuntimeEnvironment(
        kind="prod",
        registry_root=tmp_path / "registry",
        home=tmp_path / "home",
        xdg_config_home=tmp_path / "config",
        xdg_data_home=tmp_path / "data",
        xdg_cache_home=tmp_path / "cache",
    )


def _old_db(path: Path, kind: str) -> None:
    conn = sqlite3.connect(path)
    try:
        if kind == "catalog":
            conn.executescript(
                """
                CREATE TABLE module(
                  id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE NOT NULL,
                  rel_path TEXT NOT NULL, filename TEXT NOT NULL, ext TEXT,
                  structure TEXT, kind TEXT, title TEXT, abbreviation TEXT,
                  language TEXT DEFAULT 'es', encrypted INTEGER DEFAULT 0,
                  entries INTEGER DEFAULT 0, size INTEGER DEFAULT 0,
                  mtime REAL DEFAULT 0, fingerprint TEXT, duplicate_of INTEGER,
                  index_status TEXT DEFAULT 'pending', index_error TEXT,
                  indexed_at REAL
                );
                CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
                """
            )
        else:
            conn.executescript(
                """
                CREATE TABLE page(
                  id INTEGER PRIMARY KEY, module_id INTEGER NOT NULL,
                  kind TEXT NOT NULL, ref TEXT NOT NULL, title TEXT, body TEXT,
                  book INTEGER, chapter INTEGER, verse INTEGER, ord INTEGER
                );
                CREATE VIRTUAL TABLE page_fts USING fts5(
                  body, title, content='page', content_rowid='id'
                );
                CREATE TABLE index_meta(
                  module_id INTEGER PRIMARY KEY, pages INTEGER DEFAULT 0,
                  built_at REAL
                );
                """
            )
        conn.commit()
    finally:
        conn.close()


def _legacy(tmp_path: Path) -> tuple[LegacyData, Path]:
    cache = tmp_path / "old-cache"
    cache.mkdir()
    _old_db(cache / "catalog.db", "catalog")
    _old_db(cache / "content.db", "content")
    (cache / "unknown.txt").write_text("unknown")
    settings = tmp_path / "old-settings.json"
    settings.write_text("{}")
    legacy = LegacyData(
        environment="prod",
        settings_path=settings,
        cache_dir=cache,
        modules_dir=str(tmp_path / "modules"),
        catalog_db=cache / "catalog.db",
        content_db=cache / "content.db",
        schema_version=0,
        version_hint="0.7",
    )
    return legacy, cache


def _profile(tmp_path: Path):
    env = _env(tmp_path)
    registry = ProfileRegistry(env).load()
    modules = tmp_path / "modules"
    modules.mkdir(exist_ok=True)
    profile = registry.create(name="felipe", modules_dir=str(modules))
    db = sqlite3.connect(profile.database_path)
    try:
        db.execute(
            "INSERT INTO module(id,path,rel_path,filename,ext,kind,title,"
            "abbreviation,index_status,pages,revision_hash,"
            "index_revision_hash,index_verified) "
            "VALUES(1,?,?,?,?,?,?,?,?,1,'rev','rev',1)",
            (str(modules / "a.bblx"), "a.bblx", "a.bblx", "bblx", "bible",
             "A", "A", "ready"),
        )
        db.execute(
            "INSERT INTO page(module_id,kind,ref,body) VALUES(1,'bible','1','text')"
        )
        db.commit()
    finally:
        db.close()
    profile.transition = {
        "status": "validated", "indexes_pending": False,
        "completed_at": "2026-12-14T00:00:00",
    }
    registry.save_profile(profile, transition=profile.transition)
    return registry, profile


def test_inventory_classifies_and_selects_only_indexes(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    by_name = {item.path.name: item for item in inv.items}
    assert by_name["catalog.db"].category == "index"
    assert by_name["content.db"].category == "index"
    assert by_name["catalog.db"].deletable is True
    assert by_name["old-settings.json"].category == "config"
    assert by_name["old-settings.json"].deletable is False
    assert by_name["unknown.txt"].category == "unknown"
    assert by_name["unknown.txt"].deletable is False
    assert inv.recoverable_bytes == (
        (cache / "catalog.db").stat().st_size
        + (cache / "content.db").stat().st_size
    )


def test_delete_only_indexes_and_preserve_unknown_and_active_db(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    indexes = [item for item in inv.items if item.category == "index"]
    result = delete_items(
        indexes, profile=profile, registry=registry,
        modules_dir=legacy.modules_dir, allowed_root=cache,
    )
    assert len(result["removed"]) == 2
    assert result["permanent_bytes"] == result["selected_bytes"]
    assert result["recovered_bytes"] == result["permanent_bytes"]
    assert not (cache / "catalog.db").exists()
    assert not (cache / "content.db").exists()
    assert (cache / "unknown.txt").exists()
    assert (tmp_path / "old-settings.json").exists()
    assert profile.database_path.exists()


def test_completed_at_with_pending_indexes_disables_cleanup(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    # This is the V080-01 contradiction: a completed date with pending work.
    profile.transition = {
        "status": "catalog_imported", "indexes_pending": True,
        "completed_at": "2026-12-14T00:00:00",
    }
    registry.save_profile(profile, transition=profile.transition)
    assert cleanup_authorized(profile) is False
    inv = inventory(legacy, profile, registry)
    assert all(not item.deletable for item in inv.items if item.category == "index")


def test_failed_index_disables_cleanup_even_with_validated_config(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    db = sqlite3.connect(profile.database_path)
    try:
        db.execute("UPDATE module SET index_status='failed' WHERE id=1")
        db.commit()
    finally:
        db.close()
    assert cleanup_authorized(profile) is False
    inv = inventory(legacy, profile, registry)
    assert all(not item.deletable for item in inv.items if item.category == "index")


def test_foreign_catalog_db_is_protected(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    _old_db(cache / "catalog.db", "catalog")
    legacy = LegacyData(
        environment="prod", settings_path=None, cache_dir=cache,
        modules_dir="", catalog_db=None, content_db=None,
        schema_version=None, version_hint="unknown",
    )
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    item = next(item for item in inv.items if item.path.name == "catalog.db")
    assert item.category == "unknown"
    assert item.deletable is False


def test_other_profile_database_is_protected(tmp_path):
    registry, profile = _profile(tmp_path)
    other = registry.create(
        name="otro", modules_dir=profile.modules_dir,
        database_path=tmp_path / "other" / "library.db",
    )
    item = CleanupItem(
        other.database_path, "index", 1, "other", True,
        identity={str(other.database_path): (
            os.lstat(other.database_path).st_dev,
            os.lstat(other.database_path).st_ino,
            os.lstat(other.database_path).st_size,
            os.lstat(other.database_path).st_mtime_ns,
            os.lstat(other.database_path).st_ctime_ns,
            os.lstat(other.database_path).st_uid,
        )},
        allowed_root=tmp_path / "other",
    )
    with pytest.raises(CleanupError):
        validate_item(
            item, profile=profile, registry=registry,
            allowed_root=tmp_path / "other",
        )


def test_historical_backup_file_is_protected(tmp_path):
    legacy, cache = _legacy(tmp_path)
    backup = cache / "catalog.db.bak"
    shutil.copy2(cache / "catalog.db", backup)
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    item = next(i for i in inv.items if i.path.name == "catalog.db.bak")
    assert item.category == "backup"
    assert item.deletable is False


def test_file_replaced_after_inventory_is_not_deleted(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    item = next(i for i in inv.items if i.path.name == "catalog.db")
    replacement = cache / "replacement.tmp"
    _old_db(replacement, "catalog")
    replacement.replace(item.path)
    result = delete_items(
        [item], profile=profile, registry=registry,
        modules_dir=legacy.modules_dir, allowed_root=cache,
    )
    assert result["removed"] == []
    assert result["failed"]
    assert result["selected_bytes"] == item.size
    assert result["permanent_bytes"] == 0
    assert result["failed_bytes"] > 0
    assert item.path.exists()


def test_old_base_open_by_another_process_is_protected(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    holder = subprocess.Popen(
        [
            sys.executable, "-c",
            "import sqlite3, sys, time; c=sqlite3.connect(sys.argv[1]); "
            "print('ready', flush=True); time.sleep(30)",
            str(legacy.catalog_db),
        ],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ready"
        inv = inventory(legacy, profile, registry)
        item = next(i for i in inv.items if i.path.name == "catalog.db")
        assert item.deletable is False
        with pytest.raises(CleanupError):
            validate_item(
                item, profile=profile, registry=registry,
                modules_dir=legacy.modules_dir, allowed_root=cache,
            )
    finally:
        holder.terminate()
        holder.wait(timeout=10)


def test_wal_sidecar_is_part_of_the_base_group(tmp_path):
    legacy, cache = _legacy(tmp_path)
    writer = sqlite3.connect(legacy.catalog_db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO meta(key,value) VALUES('x','y')")
        writer.commit()
        wal = Path(str(legacy.catalog_db) + "-wal")
        assert wal.exists()
        registry, profile = _profile(tmp_path)
        inv = inventory(legacy, profile, registry)
        item = next(i for i in inv.items if i.path.name == "catalog.db")
        assert wal in item.related
        writer.close()
    except Exception:
        writer.close()
        raise
    # Now the group can be deleted together; no orphan sidecar remains.
    inv = inventory(legacy, profile, registry)
    item = next(i for i in inv.items if i.path.name == "catalog.db")
    result = delete_items(
        [item], profile=profile, registry=registry,
        modules_dir=legacy.modules_dir, allowed_root=cache,
    )
    assert result["removed"]
    assert not legacy.catalog_db.exists()
    assert not Path(str(legacy.catalog_db) + "-wal").exists()


def test_cleanup_refuses_config_unknown_and_active_paths(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    config = next(item for item in inv.items if item.category == "config")
    with pytest.raises(CleanupError):
        validate_item(config, profile=profile, registry=registry)
    active = CleanupItem(profile.database_path, "index", 1, "active", True)
    with pytest.raises(CleanupError):
        validate_item(active, profile=profile, registry=registry)
    module = tmp_path / "modules" / "a.bblx"
    module.write_text("module")
    module_item = CleanupItem(module, "index", 1, "module", True)
    with pytest.raises(CleanupError):
        validate_item(
            module_item, profile=profile, registry=registry,
            modules_dir=legacy.modules_dir,
        )


def test_cleanup_refuses_symlinks(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    link = cache / "linked.db"
    link.symlink_to(profile.database_path)
    item = CleanupItem(link, "index", 1, "symlink", True)
    with pytest.raises(CleanupError):
        validate_item(item, profile=profile, registry=registry)


def test_transition_not_validated_keeps_indexes_unselectable(tmp_path):
    legacy, _cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    profile.transition = {}
    registry.save_profile(profile, transition={})
    inv = inventory(legacy, profile, registry)
    assert all(not item.deletable for item in inv.items)


def test_trash_reports_space_separately_from_permanent_deletion(tmp_path, monkeypatch):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    items = [i for i in inv.items if i.category == "index"]
    selected = sum(i.size for i in items)

    def fake_gio(args, **kwargs):
        assert args[:3] == ["gio", "trash", "--"]
        for path in args[3:]:
            os.unlink(path)
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/gio" if name == "gio" else None)
    monkeypatch.setattr("esword4linux.core.cleanup.subprocess.run", fake_gio)
    result = delete_items(
        items, profile=profile, registry=registry,
        modules_dir=legacy.modules_dir, allowed_root=cache, use_trash=True,
    )
    assert result["selected_bytes"] == selected
    assert result["trash_bytes"] == selected
    assert result["permanent_bytes"] == 0
    assert result["recovered_bytes"] == 0
    assert len(result["trashed"]) == 2
    assert all(not path.exists() for path in cache.glob("*.db"))


def test_inventory_from_a_different_legacy_cache_is_not_authorised(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    profile.transition["old_cache"] = str(tmp_path / "different-cache")
    registry.save_profile(profile, transition=profile.transition)
    inv = inventory(legacy, profile, registry)
    assert all(not item.deletable for item in inv.items)


def test_delete_revalidates_transition_authorization_after_inventory(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    items = [i for i in inv.items if i.category == "index"]
    profile.transition["status"] = "catalog_imported"
    result = delete_items(
        items, profile=profile, registry=registry,
        modules_dir=legacy.modules_dir, allowed_root=cache,
    )
    assert result["removed"] == []
    assert result["failed"]
    assert all(item.path.exists() for item in items)


def test_new_sqlite_sidecar_after_inventory_is_protected(tmp_path):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    item = next(i for i in inv.items if i.path.name == "catalog.db")
    sidecar = Path(str(item.path) + "-wal")
    sidecar.write_text("new sidecar")
    result = delete_items(
        [item], profile=profile, registry=registry,
        modules_dir=legacy.modules_dir, allowed_root=cache,
    )
    assert result["removed"] == []
    assert item.path.exists()
    assert sidecar.exists()


def test_proc_unavailable_protects_cleanup(tmp_path, monkeypatch):
    legacy, cache = _legacy(tmp_path)
    registry, profile = _profile(tmp_path)
    monkeypatch.setattr("esword4linux.core.cleanup._PROC_ROOT", tmp_path / "no-proc")
    inv = inventory(legacy, profile, registry)
    assert inv.proc_checked is False
    items = [i for i in inv.items if i.category == "index"]
    assert items and all(not item.deletable for item in items)
    with pytest.raises(CleanupError):
        validate_item(
            items[0], profile=profile, registry=registry,
            modules_dir=legacy.modules_dir, allowed_root=cache,
        )


def test_partial_group_failure_reports_affected_and_remaining(tmp_path, monkeypatch):
    legacy, cache = _legacy(tmp_path)
    sidecar = Path(str(legacy.catalog_db) + "-wal")
    sidecar.write_text("wal")
    registry, profile = _profile(tmp_path)
    inv = inventory(legacy, profile, registry)
    item = next(i for i in inv.items if i.path.name == "catalog.db")
    assert sidecar in item.related
    real_unlink = os.unlink
    calls = {"n": 0}

    def fail_second(path):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("simulated unlink failure")
        return real_unlink(path)

    monkeypatch.setattr("esword4linux.core.cleanup.os.unlink", fail_second)
    result = delete_items(
        [item], profile=profile, registry=registry,
        modules_dir=legacy.modules_dir, allowed_root=cache,
    )
    assert result["removed"] == []
    assert result["partial"]
    detail = result["partial"][0]
    assert str(legacy.catalog_db) in detail["affected"]
    assert str(sidecar) in detail["remaining"]
    assert sidecar.exists()
