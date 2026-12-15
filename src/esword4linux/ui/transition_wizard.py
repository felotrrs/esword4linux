"""One-time transition wizard for published 0.5–0.7 data."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from ..core.legacy import LegacyData, non_indexable_modules
from ..core.profiles import ProfileRegistry, _slug
from ..core.runtime import RuntimeEnvironment
from ..i18n import tr
from .first_run import count_modules


class TransitionWizard(QDialog):
    def __init__(self, environment: RuntimeEnvironment,
                 registry: ProfileRegistry, legacy: LegacyData,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.environment = environment
        self.registry = registry
        self.legacy = legacy
        self.setWindowTitle(tr("transition.title"))
        self.setModal(True)
        self.setMinimumWidth(700)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 16)
        layout.setSpacing(10)
        title = QLabel(tr("transition.title"))
        title.setObjectName("appTitle")
        layout.addWidget(title)
        intro = QLabel(tr("transition.intro"))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        details = QLabel(tr(
            "transition.details",
            settings=legacy.settings_path or "—",
            cache=legacy.cache_dir or "—",
            modules=legacy.modules_dir or "—",
        ))
        details.setWordWrap(True)
        details.setTextInteractionFlags(Qt.TextSelectableByMouse)
        details.setObjectName("appSubtitle")
        layout.addWidget(details)
        if legacy.settings_damaged:
            damaged = QLabel(tr("transition.settings_damaged"))
            damaged.setWordWrap(True)
            damaged.setObjectName("errorText")
            layout.addWidget(damaged)
        non_indexable = non_indexable_modules(legacy)
        if non_indexable:
            names = ", ".join(item["rel_path"] for item in non_indexable[:5])
            more = f" (+{len(non_indexable) - 5})" if len(non_indexable) > 5 else ""
            note = QLabel(tr(
                "transition.non_indexable", count=len(non_indexable),
                names=names + more,
            ))
            note.setWordWrap(True)
            note.setObjectName("appSubtitle")
            layout.addWidget(note)

        form = QFormLayout()
        form.setSpacing(8)
        self.name_edit = QLineEdit(registry.propose_name())
        form.addRow(tr("setup.name"), self.name_edit)
        folder_row = QHBoxLayout()
        self.modules_edit = QLineEdit(legacy.modules_dir)
        self.modules_edit.setReadOnly(True)
        browse = QPushButton(tr("first_run.browse"))
        browse.clicked.connect(self._browse_modules)
        folder_row.addWidget(self.modules_edit, 1)
        folder_row.addWidget(browse)
        form.addRow(tr("setup.modules"), folder_row)
        self.storage = QComboBox()
        self.storage.addItem(tr("setup.storage.personal"), "personal")
        self.storage.addItem(tr("setup.storage.modules"), "modules")
        self.storage.addItem(tr("setup.storage.custom"), "custom")
        self.storage.currentIndexChanged.connect(self._storage_changed)
        form.addRow(tr("setup.storage"), self.storage)
        custom_row = QHBoxLayout()
        self.custom_edit = QLineEdit()
        self.custom_edit.setReadOnly(True)
        custom_browse = QPushButton(tr("first_run.browse"))
        custom_browse.clicked.connect(self._browse_custom)
        custom_row.addWidget(self.custom_edit, 1)
        custom_row.addWidget(custom_browse)
        self.custom_widget = QWidget()
        self.custom_widget.setLayout(custom_row)
        self.custom_widget.setVisible(False)
        form.addRow("", self.custom_widget)
        self.index_mode = QComboBox()
        self.index_mode.addItem(tr("transition.index.later"), "later")
        self.index_mode.addItem(tr("transition.index.now"), "now")
        form.addRow(tr("transition.indexes"), self.index_mode)
        layout.addLayout(form)

        note = QLabel(tr("transition.preserve_note"))
        note.setWordWrap(True)
        note.setObjectName("appSubtitle")
        layout.addWidget(note)
        buttons = QDialogButtonBox(self)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel).setText(
            tr("common.cancel")
        )
        self.start_btn = buttons.addButton(
            tr("transition.start"), QDialogButtonBox.ButtonRole.AcceptRole
        )
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._accept)
        layout.addWidget(buttons)
        self._custom = ""

    def _browse_modules(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, tr("first_run.folder_dialog"),
            self.modules_edit.text() or str(Path.home()),
        )
        if not folder:
            return
        if count_modules(Path(folder)) == 0:
            QMessageBox.warning(self, tr("transition.title"),
                                tr("first_run.no_modules"))
            return
        self.modules_edit.setText(folder)

    def _browse_custom(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, tr("setup.storage.custom_dialog"),
            self._custom or str(Path.home()),
        )
        if folder:
            self._custom = folder
            self.custom_edit.setText(folder)

    def _storage_changed(self, _index: int) -> None:
        self.custom_widget.setVisible(self.storage.currentData() == "custom")

    def database_path(self) -> Path | None:
        modules = self.modules_edit.text().strip()
        if not modules:
            return None
        name = _slug(self.name_edit.text().strip() or "profile")
        mode = self.storage.currentData()
        if mode == "modules":
            return Path(modules) / ".esword4linux" / name / "library.db"
        if mode == "custom":
            if not self._custom:
                return None
            return Path(self._custom) / name / "library.db"
        return None

    def _accept(self) -> None:
        if not self.modules_edit.text().strip():
            QMessageBox.warning(self, tr("transition.title"),
                                tr("first_run.no_modules"))
            return
        if self.registry.get(self.name_edit.text().strip()) is not None:
            QMessageBox.warning(
                self, tr("transition.title"),
                tr("setup.name_taken", name=self.name_edit.text().strip()),
            )
            return
        path = self.database_path()
        if path is not None and path.exists():
            QMessageBox.warning(
                self, tr("transition.title"),
                tr("setup.database_exists", path=path),
            )
            return
        self.accept()

    def selected(self) -> tuple[str, str, Path | None, bool]:
        return (
            self.name_edit.text().strip(),
            self.modules_edit.text().strip(),
            self.database_path(),
            self.index_mode.currentData() == "now",
        )
