"""Strong panel: lexicon entry opened when a number is clicked."""

from __future__ import annotations

import html as _html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

from ..core.context import AppContext
from ..core.esword.decrypt import CryptoBackendError
from ..core.reflinks import reference_for_url
from ..core.refs import link_references
from ..core.text import to_plain
from ..i18n import tr
from .reference_actions import wire_all
from .rich_browser import RichBrowser
from .theme import document_css_for, palette


class StrongPane(QWidget):
    """Show the Strong entry for the selected number."""

    open_module = Signal(int, str)
    open_reference = Signal(object)
    reference_target = Signal(object, object)
    lexicon_changed = Signal(str)

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.settings = ctx.settings
        self._code = ""
        self.setMinimumHeight(120)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        head = QWidget()
        row = QHBoxLayout(head)
        row.setContentsMargins(12, 5, 10, 5)
        row.setSpacing(8)

        self.title_label = QLabel(tr("strong.title"))
        self.title_label.setObjectName("sectionTitle")
        row.addWidget(self.title_label)

        self.badge = QLabel("")
        self.badge.setObjectName("strongBadge")
        row.addWidget(self.badge)

        row.addStretch(1)

        self.lexicon = QComboBox()
        self.lexicon.setMinimumWidth(260)
        self.lexicon.setToolTip(tr("strong.default_label"))
        self.lexicon.currentIndexChanged.connect(self._on_lexicon_changed)
        row.addWidget(self.lexicon)

        self.btn_open = QPushButton(tr("common.open"))
        self.btn_open.clicked.connect(self._open_full)
        row.addWidget(self.btn_open)

        self.btn_hide = QPushButton("✕")
        self.btn_hide.setObjectName("closeButton")
        self.btn_hide.setFixedSize(24, 24)
        self.btn_hide.setCursor(Qt.PointingHandCursor)
        self.btn_hide.clicked.connect(self._hide)
        row.addWidget(self.btn_hide)

        layout.addWidget(head)

        # A RichBrowser like the other panes: the same hover bubbles and the
        # same middle-click / reference menu (see `reference_actions`).
        self.browser = RichBrowser(resolver=self.ctx.refs.tooltip)
        self.browser.setOpenLinks(False)
        self.browser.setOpenExternalLinks(False)
        self.browser.anchorClicked.connect(self._on_anchor)
        wire_all([self.browser],
                 lambda ref, target: self.reference_target.emit(ref, target))
        self.browser.document().setDefaultStyleSheet(
            document_css_for(self.settings)
        )
        layout.addWidget(self.browser, 1)

    # ── API ──────────────────────────────────────────────────────────────
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.lexicon.count() == 0:
            self._fill_lexicons()

    def show_code(self, code: str) -> None:
        self._code = (code or "").upper()
        self._fill_lexicons()
        self._rerender()

    @property
    def code(self) -> str:
        return self._code

    def reload_theme(self) -> None:
        self.browser.document().setDefaultStyleSheet(
            document_css_for(self.settings)
        )
        self._rerender()

    def retranslate(self) -> None:
        self.title_label.setText(tr("strong.title"))
        self.lexicon.setToolTip(tr("strong.default_label"))
        self.btn_open.setText(tr("common.open"))
        self._fill_lexicons()
        self._rerender()

    # ── internals ────────────────────────────────────────────────────────
    def _fill_lexicons(self) -> None:
        """List all Strong lexicons; the choice sets the default one."""
        row = self.ctx.strong.module()
        current = row["rel_path"] if row else ""
        self.lexicon.blockSignals(True)
        self.lexicon.clear()
        self.lexicon.addItem(tr("strong.auto"), "__auto__")
        for mod in self.ctx.strong.candidates():
            mark = "★ " if mod["rel_path"] == current else ""
            label = f"{mark}{mod['abbreviation']} — {mod['title'][:48]}"
            self.lexicon.addItem(label, mod["rel_path"])
        idx = self.lexicon.findData(current)
        self.lexicon.setCurrentIndex(idx if idx >= 0 else 0)
        self.lexicon.blockSignals(False)

    def refresh_lexicons(self) -> None:
        self._fill_lexicons()
        self._rerender()

    def _on_lexicon_changed(self, _index: int) -> None:
        rel = self.lexicon.currentData() or ""
        if rel == "__auto__":
            self.ctx.strong.set_default("")
        elif rel:
            self.ctx.strong.set_default(rel)
        self._fill_lexicons()
        self._rerender()
        self.lexicon_changed.emit("" if rel == "__auto__" else rel)

    def _rerender(self) -> None:
        self.browser.document().setDefaultStyleSheet(
            document_css_for(self.settings)
        )
        if not self._code:
            self.browser.setHtml(f'<p class="muted">{tr("strong.hint")}</p>')
            return
        try:
            title, body = self.ctx.strong.entry(self._code)
        except CryptoBackendError as exc:
            key = (
                "error.backend_failed"
                if exc.reason == "operation_failed"
                else "error.backend_required"
            )
            self.browser.setHtml(f'<p class="muted">{tr(key)}</p>')
            return
        if not body:
            self.browser.setHtml(
                f'<p class="muted">{tr("strong.not_found", code=_html.escape(self._code))}</p>'
            )
            return
        pal = palette(self.settings.theme)
        self.badge.setText(self._code)
        self.badge.setStyleSheet(
            f"color:{pal.accent_text}; background:{pal.accent}; border-radius:6px;"
            f" padding:1px 8px; font-weight:700;"
        )
        self.browser.setHtml(
            f'<div class="entry-title">{_html.escape(title)}</div>'
            f'<div style="color:{pal.muted}; font-size:{max(9, self.settings.font_size-4)}px;'
            f' margin-bottom:8px;">{_html.escape(self.ctx.strong.label())}</div>'
            # `to_plain` dropped the markup, so citations are turned into
            # links here (the same `ref:` scheme as every other panel).
            f'<div class="strong-body">'
            f'{link_references(_html.escape(body)).replace(chr(10), "<br>")}</div>'
        )
        self.browser.verticalScrollBar().setValue(0)

    def _open_full(self) -> None:
        row = self.ctx.strong.module()
        if row is not None and self._code:
            self.open_module.emit(row["id"], self._code)

    def _hide(self) -> None:
        parent = self.parent()
        while parent is not None and not hasattr(parent, "_on_strong_closed"):
            parent = parent.parent()
        if parent is not None:
            parent._on_strong_closed()

    def _on_anchor(self, url) -> None:
        if url.scheme() == "ref":
            # A citation in a lexicon entry opens in the main Bible pane.
            ref = reference_for_url(url.toString())
            if ref is not None:
                self.open_reference.emit(ref)
