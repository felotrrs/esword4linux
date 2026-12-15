"""Application entry point."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from . import APP_NAME, __version__, i18n
from .config import ConfigError, Settings, SettingsError, asset
from .core.context import AppContext
from .core.legacy import detect_legacy
from .core.profiles import ProfileError, registry_for
from .core.transition import build_plan, create_profile_from_plan, transition_pending
from .core.updates import check_update, mark_notes_seen, record_transition
from .core.runtime import detect_environment
from .ui.checkstyle import install as install_check_style
from .ui.first_run import FirstRunDialog
from .ui.setup_profile import ProfileSetupDialog
from .ui.transition_wizard import TransitionWizard
from .ui.whats_new import WhatsNewDialog
from .ui.main_window import MainWindow
from .ui.theme import ui_stylesheet


def desktop_file_name(profile: str) -> str:
    """Desktop/Wayland ID: PROD keeps the package ID, DEV/TEST do not collide."""
    return APP_NAME if profile == "prod" else f"{APP_NAME}-{profile}"


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)

    raw_profile = os.environ.get("ESWORD4LINUX_PROFILE")
    if raw_profile is not None and raw_profile.strip().lower() not in (
        "prod", "dev", "test"
    ):
        print(
            f"{APP_NAME}: cannot load configuration: invalid "
            f"ESWORD4LINUX_PROFILE={raw_profile!r}; expected prod, dev or test",
            file=sys.stderr,
        )
        return 1

    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    app = QApplication(argv)

    icon = asset("esword4linux.png")
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))

    try:
        environment = detect_environment()
    except Exception as exc:  # noqa: BLE001 - startup diagnostic
        QMessageBox.critical(None, APP_NAME, f"Could not detect the runtime environment:\n{exc}")
        return 1
    if environment.is_ambiguous:
        QMessageBox.critical(
            None, APP_NAME,
            "This installation could not be verified as PROD or DEV.\n\n"
            f"{environment.reason}\n\n"
            "Persistent writes are disabled. Run from the source checkout "
            "with run.sh or install the official package.",
        )
        return 1
    try:
        registry = registry_for(environment)
        key = registry.active
        if key is None and registry.profiles:
            key = registry.profiles[0]["uuid"]
        legacy = detect_legacy(environment)
        if key is None and legacy:
            wizard = TransitionWizard(environment, registry, legacy[0])
            if wizard.exec() != QDialog.DialogCode.Accepted:
                return 0
            name, modules, database, rebuild = wizard.selected()
            plan = build_plan(
                environment, registry, legacy[0], name=name,
                modules_dir=modules, database_path=database,
                regenerate_now=rebuild,
            )
            profile = create_profile_from_plan(registry, plan)
            record_transition(
                profile, previous=legacy[0].version_hint, current=__version__,
                result="completed" if not transition_pending(profile) else "catalog_imported",
            )
        elif key is None:
            dialog = ProfileSetupDialog(environment, registry)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return 0
            name, modules, database = dialog.selected()
            profile = registry.create(
                name=name, modules_dir=modules, database_path=database
            )
        else:
            profile = registry.open(key)
        settings = Settings.from_profile(profile, registry)
        if not profile.preferences:
            settings.locale = i18n.detect()
        if not settings.has_resources:
            dialog = FirstRunDialog(initial=settings.resources_dir)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return 0
            settings.resources_dir = dialog.selected_path()
            settings.save()
            profile.modules_dir = settings.resources_dir
        if not profile.database_path.exists():
            QMessageBox.critical(
                None, APP_NAME,
                f"library.db is not available:\n{profile.database_path}\n\n"
                "It will not be replaced by an empty database.",
            )
            return 1
    except (ProfileError, SettingsError, ConfigError) as exc:
        QMessageBox.critical(None, APP_NAME, str(exc))
        return 1

    i18n.set_locale(settings.locale)
    try:
        update = check_update(profile, __version__, settings.locale)
        if update.state in ("new", "upgrade"):
            if update.notes:
                WhatsNewDialog(update.notes).exec()
            mark_notes_seen(
                profile, __version__,
                (update.notes or {}).get("actions") or [],
            )
    except Exception:
        pass
    app.setApplicationName(desktop_file_name(settings.profile))
    app.setApplicationDisplayName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(APP_NAME)
    app.setDesktopFileName(desktop_file_name(settings.profile))
    app.setStyle("Fusion")
    app.setFont(QFont(settings.ui_font_family, settings.ui_font_size))
    install_check_style(app, settings.theme)
    app.setStyleSheet(ui_stylesheet(settings))

    try:
        ctx = AppContext(settings, preflight=False)
    except Exception as exc:  # noqa: BLE001
        QMessageBox.critical(
            None,
            APP_NAME,
            f"Could not open the catalog:\n{exc}\n\n"
            f"Cache path: {settings.cache_dir}",
        )
        return 1

    window = MainWindow(ctx)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
