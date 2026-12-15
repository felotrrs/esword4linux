"""Isolated offscreen GUI session for the DEV/TEST profile contract.

These tests build a real ``AppContext`` from a synthetic module and a real
``MainWindow``. They do not use the owner's modules, settings or cache: the
autouse profile fixture gives every test a temporary TEST context.
"""

from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from esword4linux import config as config_module  # noqa: E402
from esword4linux import i18n  # noqa: E402
from esword4linux.config import (  # noqa: E402
    Settings,
    SettingsConflictError,
    context_for,
)
from esword4linux.core.catalog import Catalog  # noqa: E402
from esword4linux.core.context import AppContext  # noqa: E402
from esword4linux.core.store import ContentStore  # noqa: E402
from esword4linux.ui.main_window import MainWindow  # noqa: E402
from esword4linux.ui.preferences_dialog import PreferencesDialog  # noqa: E402


def _synthetic_bible(path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            "CREATE TABLE Details(Title TEXT, Abbreviation TEXT);"
            "INSERT INTO Details VALUES('Synthetic GUI','SGU');"
            "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
            "INSERT INTO Bible VALUES(1, 1, 1, 'In the beginning');"
            "INSERT INTO Bible VALUES(1, 1, 2, 'And the earth was without form');"
        )
        conn.commit()
    finally:
        conn.close()


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _settings(tmp_path) -> Settings:
    modules = tmp_path / "modules"
    modules.mkdir()
    _synthetic_bible(modules / "synthetic.bblx")
    settings = Settings(
        resources_dir=str(modules),
        cache_dir=str(tmp_path / "cache"),
    )
    catalog = Catalog(settings.catalog_db)
    try:
        catalog.scan(modules)
    finally:
        catalog.close()
    ContentStore(settings.content_db).close()
    return settings


def _window(app: QApplication, settings: Settings, monkeypatch=None) -> MainWindow:
    if monkeypatch is not None:
        monkeypatch.setattr(MainWindow, "_bootstrap", lambda self: None)
    ctx = AppContext(settings)
    window = MainWindow(ctx)
    window.show()
    for _ in range(4):
        app.processEvents()
    if monkeypatch is None:
        window._bootstrap()
        app.processEvents()
        assert window._worker is None
    return window


def test_offscreen_preferences_workspaces_geometry_and_reopen(
    tmp_path, monkeypatch
):
    app = _app()
    original_font = app.font()
    settings = _settings(tmp_path)
    module = tmp_path / "modules" / "synthetic.bblx"
    before = (module.stat().st_size, module.stat().st_mtime_ns, module.read_bytes())

    window = _window(app, settings)
    try:
        assert window.tabs.count() >= 2
        assert window.sidebar.tree.topLevelItemCount() >= 1
        assert window._workspaces
        first = window._workspaces[0]
        assert first.main_kind == "bible"
        assert first.main_rel == "synthetic.bblx"

        def accept_preferences(dialog):
            dialog.theme.setCurrentIndex(dialog.theme.findData("dark"))
            dialog.language.setCurrentIndex(dialog.language.findData("es"))
            dialog._accept()
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(PreferencesDialog, "exec", accept_preferences)
        window._open_preferences()
        assert window.settings.theme == "dark"
        assert window.settings.locale == "es"

        window._add_workspace(name="Synthetic second")
        window.resize(1234, 777)
        window._save_state()
        assert len(window._workspaces) == 2
        saved_geometry = window.settings.window_geometry
        assert saved_geometry
    finally:
        window.close()
        app.processEvents()
        # Language and the application font are process-global; do not leak
        # them into the next widget test. The settings are isolated per test.
        i18n.set_locale("en")
        app.setFont(original_font)

    after = (module.stat().st_size, module.stat().st_mtime_ns, module.read_bytes())
    assert before == after

    reopened = Settings.load()
    assert reopened.profile == "test"
    assert reopened.theme == "dark"
    assert reopened.locale == "es"
    assert reopened.window_geometry == saved_geometry
    names = [ws.get("name") for ws in reopened.workspaces]
    assert len(names) >= 2
    assert "Synthetic second" in names

    second = _window(app, reopened)
    try:
        assert second.settings.theme == "dark"
        assert second.settings.locale == "es"
        assert len(second._workspaces) == 2
        assert second._workspaces[1].name == "Synthetic second"
        # The offscreen platform clamps the requested 1234 px to its virtual
        # screen, but the saved geometry must still be applied (not 1400).
        assert 900 <= second.width() < 1400
    finally:
        second.close()
        app.processEvents()


def test_dev_profile_offscreen_persistence(tmp_path, monkeypatch):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "dev-config"),
        "XDG_CACHE_HOME": str(tmp_path / "dev-cache"),
    }
    dev = context_for("dev", environ=env)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(config_module, "_CURRENT_CONTEXT", dev, raising=False)

    modules = tmp_path / "modules"
    modules.mkdir()
    _synthetic_bible(modules / "synthetic.bblx")
    settings = Settings(
        resources_dir=str(modules),
        cache_dir=str(dev.cache_dir),
    )
    catalog = Catalog(settings.catalog_db)
    try:
        catalog.scan(modules)
    finally:
        catalog.close()
    ContentStore(settings.content_db).close()

    app = _app()
    window = _window(app, settings)
    try:
        assert window.settings.profile == "dev"
        window._set_theme("dark")
        window._add_workspace(name="DEV second")
        window._save_state()
    finally:
        window.close()
        app.processEvents()

    loaded = Settings.load(context=dev)
    assert loaded.profile == "dev"
    assert loaded.settings_file.parent.name == "esword4linux-dev"
    assert loaded.theme == "dark"
    assert "DEV second" in [ws.get("name") for ws in loaded.workspaces]


def test_settings_conflict_does_not_escape_the_window(tmp_path, monkeypatch):
    app = _app()
    settings = _settings(tmp_path)
    window = _window(app, settings, monkeypatch)
    try:
        def conflict():
            raise SettingsConflictError("simulated stale settings")

        monkeypatch.setattr(window.settings, "save", conflict)
        assert window._persist_settings() is False
        # closeEvent must still complete; the previous file is untouched.
        window.close()
        app.processEvents()
    finally:
        window.deleteLater()
        app.processEvents()
