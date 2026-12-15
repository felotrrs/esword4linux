"""Offscreen construction of the v0.8.0 profile/transition/cleanup/notes UI."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from esword4linux import i18n  # noqa: E402
from esword4linux.core.legacy import LegacyData  # noqa: E402
from esword4linux.core.profiles import ProfileRegistry  # noqa: E402
from esword4linux.core.runtime import RuntimeEnvironment  # noqa: E402
from esword4linux.core.updates import load_notes  # noqa: E402
from esword4linux.ui.cleanup_dialog import CleanupDialog  # noqa: E402
from esword4linux.ui.setup_profile import ProfileSetupDialog  # noqa: E402
from esword4linux.ui.transition_wizard import TransitionWizard  # noqa: E402
from esword4linux.ui.whats_new import WhatsNewDialog  # noqa: E402


@pytest.fixture()
def app():
    return QApplication.instance() or QApplication([])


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
    import sqlite3
    conn = sqlite3.connect(path)
    try:
        if kind == "catalog":
            conn.executescript(
                "CREATE TABLE module(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "path TEXT UNIQUE NOT NULL, rel_path TEXT NOT NULL, filename TEXT NOT NULL, "
                "ext TEXT, structure TEXT, kind TEXT, title TEXT, abbreviation TEXT, "
                "language TEXT DEFAULT 'es', encrypted INTEGER DEFAULT 0, "
                "entries INTEGER DEFAULT 0, size INTEGER DEFAULT 0, mtime REAL DEFAULT 0, "
                "fingerprint TEXT, duplicate_of INTEGER, index_status TEXT DEFAULT 'pending', "
                "index_error TEXT, indexed_at REAL);"
                "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);"
            )
        else:
            conn.executescript(
                "CREATE TABLE page(id INTEGER PRIMARY KEY, module_id INTEGER NOT NULL, "
                "kind TEXT NOT NULL, ref TEXT NOT NULL, title TEXT, body TEXT, book INTEGER, "
                "chapter INTEGER, verse INTEGER, ord INTEGER);"
                "CREATE VIRTUAL TABLE page_fts USING fts5(body, title, content='page', "
                "content_rowid='id');"
                "CREATE TABLE index_meta(module_id INTEGER PRIMARY KEY, pages INTEGER DEFAULT 0, "
                "built_at REAL);"
            )
        conn.commit()
    finally:
        conn.close()


def _legacy(tmp_path: Path, modules: Path) -> LegacyData:
    cache = tmp_path / "old-cache"
    cache.mkdir()
    _old_db(cache / "catalog.db", "catalog")
    _old_db(cache / "content.db", "content")
    return LegacyData(
        environment="prod",
        settings_path=tmp_path / "settings.json",
        cache_dir=cache,
        modules_dir=str(modules),
        catalog_db=cache / "catalog.db",
        content_db=cache / "content.db",
        schema_version=0,
        version_hint="0.7.0",
    )


def test_profile_setup_dialog_constructs(app, tmp_path):
    modules = tmp_path / "modules"
    modules.mkdir()
    env = _env(tmp_path)
    registry = ProfileRegistry(env).load()
    dialog = ProfileSetupDialog(env, registry)
    try:
        assert dialog.name_edit.text()
        dialog._modules = str(modules)
        dialog.modules_edit.setText(str(modules))
        dialog._update_path()
        assert dialog._database_path() is not None
    finally:
        dialog.close()


def test_transition_wizard_constructs(app, tmp_path):
    modules = tmp_path / "modules"
    modules.mkdir()
    env = _env(tmp_path)
    registry = ProfileRegistry(env).load()
    legacy = _legacy(tmp_path, modules)
    dialog = TransitionWizard(env, registry, legacy)
    try:
        assert dialog.modules_edit.text() == str(modules)
        assert dialog.selected()[0]
    finally:
        dialog.close()


def test_cleanup_dialog_constructs_and_lists_items(app, tmp_path):
    modules = tmp_path / "modules"
    modules.mkdir()
    env = _env(tmp_path)
    registry = ProfileRegistry(env).load()
    profile = registry.create(name="felipe", modules_dir=str(modules))
    import sqlite3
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
    legacy = _legacy(tmp_path, modules)
    dialog = CleanupDialog(legacy, profile, registry)
    try:
        assert dialog.tree.topLevelItemCount() >= 2
        assert dialog.delete_btn.isEnabled()
    finally:
        dialog.close()


@pytest.mark.parametrize("locale", ["es", "en"])
def test_whats_new_dialog_constructs(app, locale):
    i18n.set_locale(locale)
    notes = load_notes("0.8.0", locale)
    dialog = WhatsNewDialog(notes)
    try:
        assert dialog.windowTitle()
    finally:
        dialog.close()


def test_cancel_setup_leaves_no_profile(app, tmp_path):
    modules = tmp_path / "modules"; modules.mkdir()
    env = _env(tmp_path)
    registry = ProfileRegistry(env).load()
    dialog = ProfileSetupDialog(env, registry)
    dialog.reject()
    assert registry.profiles == []
    legacy = _legacy(tmp_path, modules)
    wizard = TransitionWizard(env, registry, legacy)
    wizard.reject()
    assert registry.profiles == []
