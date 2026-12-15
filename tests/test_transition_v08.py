"""Legacy XDG detection, catalog import and index regeneration."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from esword4linux.core.catalog import Catalog
from esword4linux.core.indexer import Indexer
from esword4linux.core.legacy import detect_legacy, non_indexable_modules
from esword4linux.core.profiles import ProfileRegistry
from esword4linux.core.store import ContentStore
from esword4linux.core.runtime import RuntimeEnvironment
from esword4linux.core.transition import (
    TransitionError,
    build_plan,
    cleanup_authorized,
    create_profile_from_plan,
    regenerate_indexes,
    validate_library_state,
)


def _env(tmp_path: Path) -> RuntimeEnvironment:
    return RuntimeEnvironment(
        kind="prod",
        registry_root=tmp_path / "registry",
        home=tmp_path / "home",
        xdg_config_home=tmp_path / "config",
        xdg_data_home=tmp_path / "data",
        xdg_cache_home=tmp_path / "cache",
    )


def _bible(path: Path, title: str = "A", body: str = "In the beginning") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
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


def _old_data(tmp_path: Path) -> tuple[RuntimeEnvironment, Path, Path]:
    env = _env(tmp_path)
    modules = tmp_path / "modules"
    modules.mkdir(parents=True)
    _bible(modules / "a.bblx")
    cache = env.xdg_cache_home / "esword4linux"
    cache.mkdir(parents=True)
    settings = env.xdg_config_home / "esword4linux" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({
        "resources_dir": str(modules),
        "cache_dir": str(cache),
        "locale": "es",
        "theme": "dark",
        "workspaces": [{"name": "Estudio", "main_rel": "a.bblx"}],
        "search_scope": [7],
    }), encoding="utf-8")
    cat = sqlite3.connect(cache / "catalog.db")
    cat.executescript(
        """
        CREATE TABLE module(
          id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE NOT NULL,
          rel_path TEXT NOT NULL, filename TEXT NOT NULL, ext TEXT,
          structure TEXT, kind TEXT, title TEXT, abbreviation TEXT,
          language TEXT DEFAULT 'es', encrypted INTEGER DEFAULT 0,
          entries INTEGER DEFAULT 0, size INTEGER DEFAULT 0, mtime REAL DEFAULT 0,
          fingerprint TEXT, duplicate_of INTEGER,
          index_status TEXT DEFAULT 'pending', index_error TEXT, indexed_at REAL
        );
        CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
        """
    )
    cat.execute(
        "INSERT INTO module(id,path,rel_path,filename,ext,structure,kind,title,"
        "abbreviation,language,entries,size,index_status) VALUES(7,?,?,?,?,?,?,?,?,?,?,?,?)",
        (str(modules / "a.bblx"), "a.bblx", "a.bblx", "bblx", "bible",
         "bible", "A", "A", "es", 1, 100, "ready"),
    )
    cat.commit(); cat.close()
    (cache / "content.db").write_bytes(b"old content")
    return env, modules, cache


def test_detects_published_xdg_data_and_custom_cache(tmp_path):
    env, _modules, cache = _old_data(tmp_path)
    found = detect_legacy(env)
    assert found
    assert found[0].catalog_db == cache / "catalog.db"
    assert found[0].schema_version == 0
    assert found[0].modules_dir.endswith("modules")


def test_prepublic_detection_is_portable_and_uses_declared_cache(tmp_path):
    env, _modules, cache = _old_data(tmp_path)
    settings = env.xdg_config_home / "esword4linux" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    legacy_cache = env.home / "legacy-cache"
    legacy_cache.parent.mkdir(parents=True, exist_ok=True)
    cache.rename(legacy_cache)
    data["cache_dir"] = "~/legacy-cache"
    settings.unlink()
    prepublic_settings = env.xdg_config_home / "linuxesword" / "settings.json"
    prepublic_settings.parent.mkdir(parents=True, exist_ok=True)
    prepublic_settings.write_text(json.dumps(data), encoding="utf-8")

    found = detect_legacy(env)
    assert [item.version_hint for item in found] == ["pre-public linuxesword"]
    legacy = found[0]
    assert legacy.settings_path == prepublic_settings
    assert legacy.cache_dir == legacy_cache.resolve()
    assert legacy.catalog_db == legacy_cache.resolve() / "catalog.db"
    assert legacy.content_db == legacy_cache.resolve() / "content.db"

    other = RuntimeEnvironment(
        kind="prod",
        registry_root=tmp_path / "other-registry",
        home=tmp_path / "other-home",
        xdg_config_home=tmp_path / "other-config",
        xdg_data_home=tmp_path / "other-data",
        xdg_cache_home=tmp_path / "other-cache",
    )
    assert detect_legacy(other) == []
    source = (
        Path(__file__).resolve().parents[1]
        / "src" / "esword4linux" / "core" / "legacy.py"
    ).read_text(encoding="utf-8")
    assert ("/" + "mnt/" + "Storage") not in source
    assert ("/" + "home/" + "felipe") not in source


def test_prepublic_settings_without_declared_cache_do_not_invent_location(tmp_path):
    env = _env(tmp_path)
    modules = tmp_path / "modules"
    modules.mkdir(parents=True)
    _bible(modules / "a.bblx")
    settings = env.xdg_config_home / "linuxesword" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({
        "resources_dir": str(modules), "locale": "es", "theme": "dark",
    }), encoding="utf-8")

    found = detect_legacy(env)
    assert len(found) == 1
    legacy = found[0]
    assert legacy.settings_path == settings
    assert legacy.cache_dir is None
    assert legacy.catalog_db is None
    assert legacy.content_db is None
    assert legacy.modules_dir == str(modules)


def test_transition_imports_catalog_and_preserves_preferences(tmp_path):
    env, _modules, cache = _old_data(tmp_path)
    before = hashlib.sha256((cache / "content.db").read_bytes()).hexdigest()
    legacy = detect_legacy(env)[0]
    registry = ProfileRegistry(env).load()
    plan = build_plan(env, registry, legacy)
    profile = create_profile_from_plan(registry, plan)
    assert profile.database_path.is_file()
    assert profile.preferences["theme"] == "dark"
    assert profile.preferences["locale"] == "es"
    assert profile.preferences["search_scope"] == [7]
    assert profile.preferences["workspaces"][0]["name"] == "Estudio"
    assert profile.transition["catalog_imported"] is True
    assert profile.transition["indexes_pending"] is True
    db = sqlite3.connect(profile.database_path)
    try:
        assert db.execute("SELECT COUNT(*) FROM page").fetchone()[0] == 0
    finally:
        db.close()
    assert hashlib.sha256((cache / "content.db").read_bytes()).hexdigest() == before
    assert (cache / "catalog.db").is_file()


def test_transition_regenerates_indexes_without_old_content(tmp_path):
    env, _modules, _cache = _old_data(tmp_path)
    legacy = detect_legacy(env)[0]
    registry = ProfileRegistry(env).load()
    plan = build_plan(env, registry, legacy)
    profile = create_profile_from_plan(registry, plan)
    result = regenerate_indexes(profile, registry)
    assert result["indexed"] == 1
    db = sqlite3.connect(profile.database_path)
    try:
        row = db.execute(
            "SELECT index_status, pages FROM module WHERE id=7"
        ).fetchone()
        assert row[0] == "ready"
        assert row[1] == 1
        assert db.execute("SELECT COUNT(*) FROM page").fetchone()[0] == 1
    finally:
        db.close()
    again = registry.open(profile.uuid)
    assert again.transition["indexes_pending"] is False


@pytest.mark.parametrize("hint", ["0.5.0", "0.5.2", "0.6.0", "0.7.0"])
def test_transition_accepts_each_published_format(tmp_path, hint):
    root = tmp_path / hint
    env, _modules, _cache = _old_data(root)
    legacy = detect_legacy(env)[0]
    legacy.version_hint = hint
    registry = ProfileRegistry(env).load()
    plan = build_plan(env, registry, legacy)
    profile = create_profile_from_plan(registry, plan)
    assert profile.transition["from"] == hint
    assert profile.transition["catalog_imported"] is True


def test_transition_resumes_after_partial_indexing(tmp_path, monkeypatch):
    env, modules, _cache = _old_data(tmp_path)
    _bible(modules / "b.bblx", "B", "second")
    legacy = detect_legacy(env)[0]
    # Add the second module to the old catalog.
    cat = sqlite3.connect(legacy.catalog_db)
    cat.execute(
        "INSERT INTO module(id,path,rel_path,filename,ext,structure,kind,title,"
        "abbreviation,language,entries,size,index_status) VALUES(8,?,?,?,?,?,?,?,?,?,?,?,?)",
        (str(modules / "b.bblx"), "b.bblx", "b.bblx", "bblx", "bible",
         "bible", "B", "B", "es", 1, 100, "ready"),
    )
    cat.commit(); cat.close()
    registry = ProfileRegistry(env).load()
    plan = build_plan(env, registry, legacy)
    profile = create_profile_from_plan(registry, plan)
    original = Indexer.index_module
    calls = {"n": 0}

    def fail_second(self, module, progress=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("simulated interruption")
        return original(self, module, progress=progress)

    monkeypatch.setattr(Indexer, "index_module", fail_second)
    with pytest.raises(RuntimeError):
        regenerate_indexes(profile, registry)
    assert registry.open(profile.uuid).transition["indexes_pending"] is True
    monkeypatch.setattr(Indexer, "index_module", original)
    result = regenerate_indexes(profile, registry)
    assert result["indexed"] == 1
    again = registry.open(profile.uuid)
    assert again.transition["indexes_pending"] is False
    assert len(registry.profiles) == 1


def test_detects_historical_settings_through_a_symlink(tmp_path):
    env, _modules, _cache = _old_data(tmp_path)
    settings = env.xdg_config_home / "esword4linux" / "settings.json"
    real = tmp_path / "real-settings.json"
    settings.replace(real)
    settings.symlink_to(real)
    found = detect_legacy(env)
    assert found
    assert found[0].settings_path == settings
    assert found[0].catalog_db is not None


def test_transition_not_validated_while_indexes_pending(tmp_path):
    env, _modules, _cache = _old_data(tmp_path)
    legacy = detect_legacy(env)[0]
    registry = ProfileRegistry(env).load()
    profile = create_profile_from_plan(registry, build_plan(env, registry, legacy))
    assert profile.transition["status"] == "catalog_imported"
    assert profile.transition["indexes_pending"] is True
    assert "completed_at" not in profile.transition
    assert cleanup_authorized(profile) is False
    regenerate_indexes(profile, registry)
    validated = registry.open(profile.uuid)
    assert validated.transition["status"] == "validated"
    assert validated.transition["indexes_pending"] is False
    assert validated.transition["completed_at"]
    assert cleanup_authorized(validated) is True


def test_failed_indexing_keeps_transition_unvalidated(tmp_path, monkeypatch):
    env, _modules, _cache = _old_data(tmp_path)
    legacy = detect_legacy(env)[0]
    registry = ProfileRegistry(env).load()
    profile = create_profile_from_plan(registry, build_plan(env, registry, legacy))
    monkeypatch.setattr(Indexer, "index_module", lambda self, row, progress=None: 0)
    with pytest.raises(TransitionError):
        regenerate_indexes(profile, registry)
    failed = registry.open(profile.uuid)
    assert failed.transition["status"] == "indexing_failed"
    assert failed.transition["indexes_pending"] is True
    assert cleanup_authorized(failed) is False


def test_wal_committed_row_is_read_without_modifying_old_db(tmp_path):
    env = _env(tmp_path)
    modules = tmp_path / "modules"; modules.mkdir()
    _bible(modules / "a.bblx")
    cache = env.xdg_cache_home / "esword4linux"; cache.mkdir(parents=True)
    settings = env.xdg_config_home / "esword4linux" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({
        "resources_dir": str(modules), "cache_dir": str(cache),
        "locale": "es", "theme": "dark",
    }))
    catalog = cache / "catalog.db"
    writer = sqlite3.connect(catalog)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.executescript(
            """
            CREATE TABLE module(
              id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE NOT NULL,
              rel_path TEXT NOT NULL, filename TEXT NOT NULL, ext TEXT,
              structure TEXT, kind TEXT, title TEXT, abbreviation TEXT,
              language TEXT DEFAULT 'es', encrypted INTEGER DEFAULT 0,
              entries INTEGER DEFAULT 0, size INTEGER DEFAULT 0, mtime REAL DEFAULT 0,
              fingerprint TEXT, duplicate_of INTEGER, index_status TEXT DEFAULT 'pending',
              index_error TEXT, indexed_at REAL
            );
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            """
        )
        writer.execute(
            "INSERT INTO module(id,path,rel_path,filename,ext,structure,kind,title,"
            "abbreviation,language,entries,size,index_status) VALUES(7,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(modules / "a.bblx"), "a.bblx", "a.bblx", "bblx", "bible",
             "bible", "A", "A", "es", 1, 100, "ready"),
        )
        writer.commit()
        assert Path(str(catalog) + "-wal").exists()
        before = catalog.read_bytes()
        found = detect_legacy(env)
        assert found and found[0].schema_version == 0
        registry = ProfileRegistry(env).load()
        profile = create_profile_from_plan(
            registry, build_plan(env, registry, found[0])
        )
        assert catalog.read_bytes() == before
        db = sqlite3.connect(profile.database_path)
        try:
            assert db.execute("SELECT id FROM module").fetchone()[0] == 7
        finally:
            db.close()
    finally:
        writer.close()


def test_settings_without_catalog_migrates_and_rebuilds_from_modules(tmp_path):
    env = _env(tmp_path)
    modules = tmp_path / "modules"; modules.mkdir()
    _bible(modules / "a.bblx")
    missing_cache = env.xdg_cache_home / "esword4linux"
    settings = env.xdg_config_home / "esword4linux" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({
        "resources_dir": str(modules), "cache_dir": str(missing_cache),
        "locale": "es", "theme": "dark", "reference_bible": "a.bblx",
    }))
    legacy = detect_legacy(env)[0]
    assert legacy.catalog_db is None
    registry = ProfileRegistry(env).load()
    plan = build_plan(env, registry, legacy)
    profile = create_profile_from_plan(registry, plan)
    assert profile.preferences["theme"] == "dark"
    assert profile.preferences["reference_bible"] == "a.bblx"
    assert profile.transition["catalog_imported"] is False
    assert profile.transition["catalog_rebuilt"] is True
    db = sqlite3.connect(profile.database_path)
    try:
        assert db.execute("SELECT COUNT(*) FROM module").fetchone()[0] == 1
    finally:
        db.close()
    assert cleanup_authorized(profile) is False


def test_settings_with_disconnected_modules_does_not_silently_validate(tmp_path):
    env = _env(tmp_path)
    settings = env.xdg_config_home / "esword4linux" / "settings.json"
    settings.parent.mkdir(parents=True)
    missing_modules = tmp_path / "missing-modules"
    missing_cache = tmp_path / "missing-cache"
    settings.write_text(json.dumps({
        "resources_dir": str(missing_modules), "cache_dir": str(missing_cache),
        "theme": "dark",
    }))
    legacy = detect_legacy(env)[0]
    registry = ProfileRegistry(env).load()
    profile = create_profile_from_plan(registry, build_plan(env, registry, legacy))
    assert profile.transition["modules_available"] is False
    assert profile.transition["status"] == "waiting_for_modules"
    assert cleanup_authorized(profile) is False


def test_incompatible_catalog_is_not_imported_and_modules_rebuild_catalog(tmp_path):
    env = _env(tmp_path)
    modules = tmp_path / "modules"; modules.mkdir()
    _bible(modules / "a.bblx")
    cache = env.xdg_cache_home / "esword4linux"; cache.mkdir(parents=True)
    settings = env.xdg_config_home / "esword4linux" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({
        "resources_dir": str(modules), "cache_dir": str(cache), "theme": "dark",
    }))
    bad = sqlite3.connect(cache / "catalog.db")
    bad.execute("PRAGMA user_version=2")
    bad.execute("CREATE TABLE something(x)")
    bad.commit(); bad.close()
    before = (cache / "catalog.db").read_bytes()
    legacy = detect_legacy(env)[0]
    assert legacy.catalog_db is not None
    registry = ProfileRegistry(env).load()
    plan = build_plan(env, registry, legacy)
    assert plan.import_catalog is False
    profile = create_profile_from_plan(registry, plan)
    assert profile.transition["catalog_imported"] is False
    assert profile.transition["catalog_rebuilt"] is True
    assert (cache / "catalog.db").read_bytes() == before


def test_damaged_settings_are_not_overwritten_and_catalog_still_imports(tmp_path):
    env, _modules, _cache = _old_data(tmp_path)
    settings = env.xdg_config_home / "esword4linux" / "settings.json"
    settings.write_text("{not json")
    before = settings.read_text()
    legacy = detect_legacy(env)[0]
    assert legacy.settings_damaged is True
    registry = ProfileRegistry(env).load()
    profile = create_profile_from_plan(registry, build_plan(env, registry, legacy))
    assert settings.read_text() == before
    assert profile.transition["settings_damaged"] is True
    assert profile.transition["catalog_imported"] is True


def test_historical_readers_never_use_immutable_flag():
    root = Path(__file__).resolve().parents[1] / "src" / "esword4linux" / "core"
    for name in ("legacy.py", "transition.py", "cleanup.py"):
        text = (root / name).read_text()
        assert "immutable=1" not in text.replace('``immutable=1``', '')


def test_legitimately_non_indexable_module_does_not_block_transition(tmp_path):
    env, modules, cache = _old_data(tmp_path)
    legacy = detect_legacy(env)[0]
    cat = sqlite3.connect(legacy.catalog_db)
    cat.execute(
        "INSERT INTO module(id,path,rel_path,filename,ext,structure,kind,title,"
        "abbreviation,language,entries,size,index_status) VALUES(8,?,?,?,?,?,?,?,?,?,?,?,?)",
        (str(modules / "b.bblx"), "b.bblx", "b.bblx", "bblx", "unknown",
         "unknown", "Unknown", "U", "und", 0, 10, "pending"),
    )
    cat.commit(); cat.close()
    assert non_indexable_modules(legacy)[0]["rel_path"] == "b.bblx"
    registry = ProfileRegistry(env).load()
    profile = create_profile_from_plan(registry, build_plan(env, registry, legacy))
    result = regenerate_indexes(profile, registry)
    assert result["indexed"] == 1
    validated = registry.open(profile.uuid)
    assert validated.transition["status"] == "validated"
    assert validated.transition["validation"]["non_indexable"] == 1
    assert cleanup_authorized(validated) is True


def test_arbitrary_skipped_or_incoherent_ready_blocks_validation(tmp_path):
    env, _modules, _cache = _old_data(tmp_path)
    legacy = detect_legacy(env)[0]
    registry = ProfileRegistry(env).load()
    profile = create_profile_from_plan(registry, build_plan(env, registry, legacy))
    regenerate_indexes(profile, registry)
    db = sqlite3.connect(profile.database_path)
    try:
        db.execute(
            "UPDATE module SET index_status='skipped', index_error='boom' "
            "WHERE id=7"
        )
        db.commit()
    finally:
        db.close()
    validation = validate_library_state(profile)
    assert validation.valid is False
    assert any("skipped without" in e for e in validation.errors)
    # A ready row without pages/revision must also fail.
    db = sqlite3.connect(profile.database_path)
    try:
        db.execute(
            "UPDATE module SET index_status='ready', index_error=NULL, "
            "pages=0, revision_hash=NULL, index_revision_hash=NULL, "
            "index_verified=0 WHERE id=7"
        )
        db.commit()
    finally:
        db.close()
    validation = validate_library_state(profile)
    assert validation.valid is False
    assert any("ready index lacks" in e for e in validation.errors)



def _add_duplicate(cache: Path, modules: Path, *, dup_id: int = 8,
                   duplicate_of: int = 7, rel: str = "dup.bblx",
                   kind: str = "bible", status: str = "pending") -> None:
    cat = sqlite3.connect(cache / "catalog.db")
    try:
        cat.execute(
            "INSERT INTO module(id,path,rel_path,filename,ext,structure,kind,"
            "title,abbreviation,language,entries,size,index_status,duplicate_of) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (dup_id, str(modules / rel), rel, rel, rel.rsplit(".", 1)[-1],
             kind, kind, rel, rel, "es", 1, 100, status, duplicate_of),
        )
        cat.commit()
    finally:
        cat.close()


def _duplicate_profile(tmp_path):
    env, modules, cache = _old_data(tmp_path)
    _add_duplicate(cache, modules)
    legacy = detect_legacy(env)[0]
    registry = ProfileRegistry(env).load()
    profile = create_profile_from_plan(registry, build_plan(env, registry, legacy))
    return env, modules, cache, legacy, registry, profile


def test_hidden_duplicate_does_not_require_indexing_or_block_validation(tmp_path):
    env, _modules, _cache, _legacy, registry, profile = _duplicate_profile(tmp_path)
    # Pending canonical still fails validation even though the hidden duplicate
    # is excluded from independent indexing.
    validation = validate_library_state(profile)
    assert validation.valid is False
    assert validation.duplicates == 1
    assert validation.indexable == 1
    assert validation.pending == 1
    profile.transition = {"status": "validated", "indexes_pending": False,
                          "migration_errors": []}
    assert cleanup_authorized(profile) is False

    db = sqlite3.connect(profile.database_path)
    try:
        cat = Catalog(profile.database_path)
        store = ContentStore(cat.library)
        pending = Indexer(cat, store).pending_modules()
        assert [row["id"] for row in pending] == [7]
        cat.close(); store.close()
    finally:
        db.close()
    result = regenerate_indexes(profile, registry)
    assert result["indexed"] == 1
    assert result["pages"] == 1
    assert result["failed"] == 0

    validated = registry.open(profile.uuid)
    state = validate_library_state(validated)
    assert state.valid is True
    assert state.indexable == 1
    assert state.ready == 1
    assert state.duplicates == 1
    assert state.errors == []
    assert state.duplicate_resources[0]["valid"] is True
    assert validated.transition["status"] == "validated"
    assert validated.transition["validation"]["duplicates"] == 1
    assert cleanup_authorized(validated) is True

    conn = sqlite3.connect(validated.database_path)
    try:
        dup = conn.execute(
            "SELECT index_status,pages,index_verified,duplicate_of FROM module WHERE id=8"
        ).fetchone()
        canonical = conn.execute(
            "SELECT index_status,pages,index_verified FROM module WHERE id=7"
        ).fetchone()
        dup_pages = conn.execute(
            "SELECT COUNT(*) FROM page WHERE module_id=8"
        ).fetchone()[0]
    finally:
        conn.close()
    assert dup == ("pending", 0, 0, 7)
    assert canonical[0] == "ready" and canonical[1] == 1 and canonical[2] == 1
    assert dup_pages == 0


def test_hidden_duplicate_canonical_failure_is_not_validated(tmp_path):
    env, modules, cache, legacy, registry, profile = _duplicate_profile(tmp_path)
    regenerate_indexes(profile, registry)
    validated = registry.open(profile.uuid)
    assert validate_library_state(validated).valid is True
    conn = sqlite3.connect(validated.database_path)
    try:
        conn.execute(
            "UPDATE module SET index_status='failed', index_error='boom' WHERE id=7"
        )
        conn.commit()
    finally:
        conn.close()
    state = validate_library_state(validated)
    assert state.valid is False
    assert state.failed == 1
    assert any("failed" in e for e in state.errors)
    assert cleanup_authorized(validated) is False


@pytest.mark.parametrize("case", ["missing", "self", "circular", "revision"])
def test_invalid_duplicate_canonical_reference_blocks_validation(tmp_path, case):
    env, modules, cache, legacy, registry, profile = _duplicate_profile(tmp_path)
    regenerate_indexes(profile, registry)
    validated = registry.open(profile.uuid)
    assert validate_library_state(validated).valid is True
    conn = sqlite3.connect(validated.database_path)
    try:
        if case == "missing":
            conn.execute("UPDATE module SET duplicate_of=999 WHERE id=8")
        elif case == "self":
            conn.execute("UPDATE module SET duplicate_of=8 WHERE id=8")
        elif case == "circular":
            conn.execute("UPDATE module SET duplicate_of=NULL WHERE id=7")
            conn.execute("UPDATE module SET duplicate_of=9 WHERE id=8")
            conn.execute(
                "INSERT INTO module(id,uid,library_uid,path,rel_path,filename,ext,"
                "structure,kind,title,abbreviation,index_status,duplicate_of) "
                "VALUES(9,'u9',(SELECT library_uid FROM module WHERE id=7),"
                "'/tmp/dup2.bblx','dup2.bblx','dup2.bblx','bblx','bible','bible',"
                "'dup2','dup2','pending',8)"
            )
            conn.execute("UPDATE module SET duplicate_of=9 WHERE id=8")
            conn.execute(
                "UPDATE module SET duplicate_of=8 WHERE id=7"
            )
            # Make id 8 point to 9 and id 9 point to 8 (circular pair).
            conn.execute("UPDATE module SET duplicate_of=9 WHERE id=8")
        elif case == "revision":
            conn.execute("UPDATE module SET revision_hash='other-revision' WHERE id=8")
        conn.commit()
    finally:
        conn.close()
    state = validate_library_state(validated)
    assert state.valid is False
    assert state.errors
    assert cleanup_authorized(validated) is False
