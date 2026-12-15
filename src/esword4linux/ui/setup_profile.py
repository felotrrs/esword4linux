"""First-run profile setup: modules folder, name and library storage."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout,
    QWidget,
)

from ..config import asset
from ..core.profiles import ProfileRegistry, _slug
from ..core.runtime import RuntimeEnvironment
from ..i18n import tr
from .first_run import count_modules


class ProfileSetupDialog(QDialog):
    """Transparent first-run setup; advanced fields are optional."""

    def __init__(self, environment: RuntimeEnvironment,
                 registry: ProfileRegistry, parent: QWidget | None = None):
        super().__init__(parent)
        self.environment = environment
        self.registry = registry
        self.setWindowTitle(tr("setup.title"))
        self.setModal(True)
        self.setMinimumWidth(660)
        icon = asset("esword4linux.png")
        if icon.is_file():
            self.setWindowIcon(QIcon(str(icon)))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 16)
        layout.setSpacing(10)
        title = QLabel(tr("setup.title"))
        title.setObjectName("appTitle")
        layout.addWidget(title)
        intro = QLabel(tr("setup.intro", environment=environment.kind.upper()))
        intro.setWordWrap(True)
        intro.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(intro)

        form = QFormLayout()
        form.setSpacing(8)
        self.name_edit = QLineEdit(registry.propose_name())
        self.name_edit.setToolTip(tr("setup.name_help"))
        self.name_edit.textChanged.connect(self._name_changed)
        form.addRow(tr("setup.name"), self.name_edit)

        folder_row = QHBoxLayout()
        self.modules_edit = QLineEdit()
        self.modules_edit.setReadOnly(True)
        self.modules_edit.setPlaceholderText(tr("first_run.folder_placeholder"))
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
        self.custom_edit.setPlaceholderText(tr("setup.storage.custom_placeholder"))
        custom_browse = QPushButton(tr("first_run.browse"))
        custom_browse.clicked.connect(self._browse_custom)
        custom_row.addWidget(self.custom_edit, 1)
        custom_row.addWidget(custom_browse)
        self.custom_widget = QWidget()
        self.custom_widget.setLayout(custom_row)
        form.addRow("", self.custom_widget)
        self.custom_widget.setVisible(False)

        self.path_label = QLabel("")
        self.path_label.setWordWrap(True)
        self.path_label.setObjectName("appSubtitle")
        form.addRow(tr("setup.database"), self.path_label)
        layout.addLayout(form)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setObjectName("appSubtitle")
        layout.addWidget(self.status)

        buttons = QDialogButtonBox(self)
        self.quit_btn = buttons.addButton(
            tr("first_run.quit"), QDialogButtonBox.ButtonRole.RejectRole
        )
        self.continue_btn = buttons.addButton(
            tr("first_run.continue"), QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.continue_btn.setEnabled(False)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._accept)
        layout.addWidget(buttons)

        self._modules = ""
        self._custom = ""
        self._update_path()

    # ── selection ───────────────────────────────────────────────────────
    def _browse_modules(self) -> None:
        start = self._modules or str(Path.home())
        folder = QFileDialog.getExistingDirectory(
            self, tr("first_run.folder_dialog"), start
        )
        if not folder:
            return
        root = Path(folder).expanduser()
        found = count_modules(root)
        if not found:
            QMessageBox.warning(
                self, tr("setup.title"), tr("first_run.no_modules")
            )
            return
        self._modules = str(root)
        self.modules_edit.setText(str(root))
        self.status.setText(tr("first_run.found", n=found))
        self._update_path()
        self._validate()

    def _browse_custom(self) -> None:
        start = self._custom or str(Path.home())
        folder = QFileDialog.getExistingDirectory(
            self, tr("setup.storage.custom_dialog"), start
        )
        if folder:
            self._custom = folder
            self.custom_edit.setText(folder)
            self._update_path()
            self._validate()

    def _name_changed(self, _text: str) -> None:
        self._update_path()
        self._validate()

    def _storage_changed(self, _index: int) -> None:
        self.custom_widget.setVisible(self.storage.currentData() == "custom")
        self._update_path()
        self._validate()

    def _database_path(self) -> Path | None:
        if not self._modules:
            return None
        name = _slug(self.name_edit.text().strip() or "profile")
        mode = self.storage.currentData()
        if mode == "modules":
            return Path(self._modules) / ".esword4linux" / name / "library.db"
        if mode == "custom":
            if not self._custom:
                return None
            return Path(self._custom) / name / "library.db"
        return self.registry.root / "profiles" / name / "library.db"

    def _update_path(self) -> None:
        path = self._database_path()
        self.path_label.setText(str(path) if path else tr("setup.database.pending"))

    def _validate(self) -> None:
        ok = bool(self._modules) and bool(self.name_edit.text().strip())
        path = self._database_path()
        if path is not None:
            ok = ok and not path.exists()
        self.continue_btn.setEnabled(ok)

    def _accept(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            return
        if self.registry.get(name) is not None:
            QMessageBox.warning(
                self, tr("setup.title"), tr("setup.name_taken", name=name)
            )
            return
        path = self._database_path()
        if path is not None and path.exists():
            QMessageBox.warning(
                self, tr("setup.title"), tr("setup.database_exists", path=path)
            )
            return
        self.accept()

    def selected(self) -> tuple[str, str, Path | None]:
        mode = self.storage.currentData()
        path = None if mode == "personal" else self._database_path()
        return self.name_edit.text().strip(), self._modules, path
