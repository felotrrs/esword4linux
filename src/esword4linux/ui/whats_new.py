"""Offline What's New dialog rendered from structured, escaped text."""

from __future__ import annotations

import html

from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QTextBrowser, QVBoxLayout, QWidget,
)

from ..i18n import tr


class WhatsNewDialog(QDialog):
    def __init__(self, notes: dict, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("whats_new.title"))
        self.setModal(True)
        self.resize(680, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 14)
        layout.setSpacing(10)
        title = QLabel(notes.get("title") or tr("whats_new.title"))
        title.setObjectName("appTitle")
        title.setWordWrap(True)
        layout.addWidget(title)
        if notes.get("date"):
            date = QLabel(notes["date"])
            date.setObjectName("appSubtitle")
            layout.addWidget(date)
        body = QTextBrowser()
        body.setOpenLinks(False)
        parts: list[str] = []
        for section in notes.get("sections") or []:
            heading = html.escape(str(section.get("heading") or ""))
            if heading:
                parts.append(f"<h3>{heading}</h3>")
            parts.append("<ul>")
            for item in section.get("items") or []:
                parts.append(f"<li>{html.escape(str(item))}</li>")
            parts.append("</ul>")
        actions = notes.get("actions") or []
        if actions:
            parts.append(f"<h3>{html.escape(tr('whats_new.actions'))}</h3><ul>")
            for item in actions:
                parts.append(f"<li>{html.escape(str(item))}</li>")
            parts.append("</ul>")
        body.setHtml("".join(parts))
        layout.addWidget(body, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(
            tr("common.close")
        )
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
