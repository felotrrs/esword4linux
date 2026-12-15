"""Manage Storage: explicit inventory of residual legacy data."""

from __future__ import annotations

from pathlib import Path

import shutil

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QLabel, QMessageBox, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..core.cleanup import CleanupItem, delete_items, inventory
from ..core.legacy import LegacyData
from ..core.profiles import Profile, ProfileRegistry
from ..core.transition import validate_transition
from ..core.updates import record_cleanup
from ..i18n import tr


def _fmt(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} GB"


class CleanupDialog(QDialog):
    def __init__(self, legacy: LegacyData | None, profile: Profile | None,
                 registry: ProfileRegistry, parent: QWidget | None = None):
        super().__init__(parent)
        self.legacy = legacy
        self.profile = profile
        self.registry = registry
        self.setWindowTitle(tr("cleanup.title"))
        self.setModal(True)
        self.resize(820, 560)
        if profile is not None and profile.transition:
            try:
                validate_transition(profile, registry, persist=True)
            except Exception:
                pass
        self.inventory = inventory(legacy, profile, registry) if legacy else None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 14)
        layout.setSpacing(10)
        title = QLabel(tr("cleanup.title"))
        title.setObjectName("appTitle")
        layout.addWidget(title)
        intro = QLabel(tr("cleanup.intro"))
        intro.setWordWrap(True)
        intro.setObjectName("appSubtitle")
        layout.addWidget(intro)
        if legacy:
            path = QLabel(tr("cleanup.source", path=legacy.cache_dir or "—"))
            path.setWordWrap(True)
            path.setTextInteractionFlags(Qt.TextSelectableByMouse)
            layout.addWidget(path)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([
            tr("cleanup.item"), tr("cleanup.category"),
            tr("cleanup.size"), tr("cleanup.status"),
        ])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        layout.addWidget(self.tree, 1)

        self.summary = QLabel("")
        self.summary.setObjectName("appSubtitle")
        layout.addWidget(self.summary)
        self.use_trash = QCheckBox(tr("cleanup.use_trash"))
        self.use_trash.setChecked(bool(shutil.which("gio")))
        self.use_trash.setEnabled(bool(shutil.which("gio")))
        self.use_trash.setToolTip(tr("cleanup.trash_note"))
        layout.addWidget(self.use_trash)
        self._fill()
        buttons = QDialogButtonBox(self)
        self.delete_btn = buttons.addButton(
            tr("cleanup.delete"), QDialogButtonBox.ButtonRole.AcceptRole
        )
        self.delete_btn.setEnabled(bool(
            self.inventory and self.inventory.authorized
            and self.inventory.recoverable_bytes
        ))
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel).setText(
            tr("common.cancel")
        )
        buttons.rejected.connect(self.reject)
        self.delete_btn.clicked.connect(self._delete)
        layout.addWidget(buttons)

    def _fill(self) -> None:
        self.tree.clear()
        if not self.inventory:
            self.summary.setText(tr("cleanup.none"))
            return
        labels = {
            "index": tr("cleanup.category.index"),
            "config": tr("cleanup.category.config"),
            "backup": tr("cleanup.category.backup"),
            "unknown": tr("cleanup.category.unknown"),
        }
        for item in self.inventory.items:
            row = QTreeWidgetItem([
                str(item.path), labels.get(item.category, item.category),
                _fmt(item.size),
                tr("cleanup.selectable") if item.deletable else tr("cleanup.protected"),
            ])
            row.setToolTip(0, item.reason)
            row.setData(0, Qt.UserRole, str(item.path))
            if item.deletable:
                row.setFlags(row.flags() | Qt.ItemIsUserCheckable)
                row.setCheckState(0, Qt.Checked)
            else:
                row.setFlags(row.flags() & ~Qt.ItemIsUserCheckable)
            self.tree.addTopLevelItem(row)
        text = tr(
            "cleanup.summary",
            recoverable=_fmt(self.inventory.recoverable_bytes),
            total=_fmt(self.inventory.total_bytes),
        )
        if not self.inventory.authorized:
            text += " " + tr("cleanup.disabled")
        validation = (self.profile.transition or {}).get("validation", {}) if self.profile else {}
        if validation.get("non_indexable"):
            text += " " + tr(
                "cleanup.non_indexable", n=validation["non_indexable"]
            )
        if self.inventory.proc_limited:
            text += " " + tr("cleanup.proc_limited")
        self.summary.setText(text)

    def _selected(self) -> list[CleanupItem]:
        if not self.inventory:
            return []
        selected = []
        for i in range(self.tree.topLevelItemCount()):
            row = self.tree.topLevelItem(i)
            if row.checkState(0) == Qt.Checked:
                path = Path(row.data(0, Qt.UserRole))
                selected.extend(
                    item for item in self.inventory.items if item.path == path
                )
        return selected

    def _delete(self) -> None:
        items = self._selected()
        if not items:
            return
        if QMessageBox.question(
            self, tr("cleanup.title"),
            tr("cleanup.confirm", count=len(items),
               size=_fmt(sum(item.size for item in items))),
        ) != QMessageBox.StandardButton.Yes:
            return
        result = delete_items(
            items, profile=self.profile, registry=self.registry,
            modules_dir=self.profile.modules_dir if self.profile else "",
            allowed_root=self.legacy.cache_dir if self.legacy else None,
            legacy=self.legacy,
            use_trash=self.use_trash.isChecked(),
        )
        if self.profile is not None:
            try:
                record_cleanup(self.profile, result)
            except Exception:
                pass
        QMessageBox.information(
            self, tr("cleanup.title"),
            tr("cleanup.result2",
               trashed=len(result.get("trashed", [])),
               trash_size=_fmt(result.get("trash_bytes", 0)),
               permanent=len(result.get("permanently_deleted", [])),
               permanent_size=_fmt(result.get("permanent_bytes", 0)),
               failed=len(result.get("failed", []))),
        )
        self.inventory = inventory(
            self.legacy, self.profile, self.registry
        ) if self.legacy else None
        self._fill()
