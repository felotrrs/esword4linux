"""QTextBrowser with custom bubbles for internal anchors.

Qt would show the `title` of an `<a>` with its native tooltip (same background
as the panels and no width limit). Here the `title` is **extracted** into an
internal map, removed from the HTML and shown with `TipBubble`, which does have
a max width and its own color.

Anchors without precomputed text (Strong numbers) are resolved on hover, with
a 150 ms delay and a cache.
"""

from __future__ import annotations

import html as _html
import re
import weakref

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QMenu, QTextBrowser

from ..core.reflinks import reference_for_url
from ..i18n import tr
from .tooltip import TipBubble

RESOLVABLE = ("strong:", "ref:", "note:", "hit:", "#")
def is_reference_href(href: str) -> bool:
    """True when the href really parses as a reference.

    A malformed ``ref:`` link keeps the stock menu instead of offering an
    action that would silently do nothing.
    """
    return reference_for_url(href) is not None
HOVER_MS = 150

_ANCHOR_RE = re.compile(r"(<a\b[^>]*>)", re.I)
_HREF_RE = re.compile(r'href="([^"]*)"', re.I)
_TITLE_RE = re.compile(r"""\s+title\s*=\s*(["\'])(.*?)\1""", re.I | re.S)


class RichBrowser(QTextBrowser):
    _instances: weakref.WeakSet = weakref.WeakSet()
    # Middle click on an anchor (href): open it without leaving the view.
    anchor_middle_clicked = Signal(str)
    # A reference chosen from the right-click menu: (href, target) where target
    # is "current", "new" or a workspace id from `set_open_targets`.
    anchor_target_chosen = Signal(str, object)

    def __init__(self, resolver=None, parent=None):
        super().__init__(parent)
        type(self)._instances.add(self)
        self._resolver = resolver
        self._cache: dict[str, str] = {}
        self._titles: dict[str, str] = {}
        self._hover_href = ""
        self._hover_pos = QPoint()
        self._open_targets: list[tuple[int, str]] = []
        self._bubble = TipBubble()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(HOVER_MS)
        self._timer.timeout.connect(self._show_tooltip)
        self.setMouseTracking(True)
        # Reference Bible of this viewer (workspace). If set, it is passed to
        # the resolver so citations use this workspace translation instead of
        # the global one.
        self.bible_rel: str | None = None

    # ── HTML ─────────────────────────────────────────────────────────────
    def setHtml(self, html: str) -> None:  # noqa: N802
        if not html:
            super().setHtml(html)
            return
        super().setHtml(self._harvest_titles(html))

    def _harvest_titles(self, html: str) -> str:
        """Extract `title=` from each `<a>` into the internal map and remove it from the HTML."""
        self._titles.clear()

        def fix(match: re.Match) -> str:
            tag = match.group(1)
            href = _HREF_RE.search(tag)
            title = _TITLE_RE.search(tag)
            if title:
                if href:
                    key = _html.unescape(href.group(1))
                    self._titles.setdefault(key, _html.unescape(title.group(2)))
                # Always removed: Qt must not show its native tooltip.
                return _TITLE_RE.sub("", tag)
            return tag

        return _ANCHOR_RE.sub(fix, html)

    # ── introspection ────────────────────────────────────────────────────
    def anchor_info(self, pos: QPoint) -> tuple[str, str]:
        cursor = self.cursorForPosition(pos)
        fmt = cursor.charFormat()
        href = fmt.anchorHref()
        if not href:
            probe = QTextCursor(cursor)
            probe.movePosition(QTextCursor.Right)
            href = probe.charFormat().anchorHref()
            if href:
                fmt = probe.charFormat()
        return href or "", fmt.toolTip() or ""

    def title_for(self, href: str) -> str:
        return self._titles.get(href, "")

    # ── events ───────────────────────────────────────────────────────────
    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        super().mouseMoveEvent(event)
        pos = event.position().toPoint()
        href, _title = self.anchor_info(pos)
        self._hover_pos = event.globalPosition().toPoint()
        if href != self._hover_href:
            self._hover_href = href
            self._timer.stop()
            self._bubble.hide()
            if href and href.startswith(RESOLVABLE):
                self._timer.start()

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        self._hover_href = ""
        self._bubble.hide()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        self._bubble.hide()
        if event.button() == Qt.MouseButton.MiddleButton:
            href, _title = self.anchor_info(event.position().toPoint())
            if href:
                self.anchor_middle_clicked.emit(href)
                event.accept()
                return
        super().mousePressEvent(event)

    def set_open_targets(self, targets: list[tuple[str, str]]) -> None:
        """Workspaces offered by the reference context menu (id, label)."""
        self._open_targets = list(targets)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        href, _title = self.anchor_info(event.pos())
        if not href or not is_reference_href(href):
            # Not a reference: keep the standard menu (Copy, Select All…).
            super().contextMenuEvent(event)
            return
        menu = QMenu(self)
        standard = self.createStandardContextMenu()
        # Keep every stock entry (Copy, Copy Link Location, Select All…).
        # The first three are not Copy/Select All: Qt inserts a separator and
        # "Copy Link Location" when the click is over a link, so a slice
        # silently dropped Select All.
        for action in standard.actions():
            if action.isSeparator():
                continue
            menu.addAction(action)
        menu.addSeparator()
        open_here = menu.addAction(tr("menu.reference.open_here"))
        new_here = menu.addAction(tr("menu.reference.open_new_workspace"))
        by_action = {}
        if getattr(self, "_open_targets", None):
            sub = menu.addMenu(tr("menu.reference.open_in_workspace"))
            for ws_id, label in self._open_targets:
                by_action[sub.addAction(label)] = ws_id
        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if chosen is open_here:
            self.anchor_target_chosen.emit(href, "current")
        elif chosen is new_here:
            self.anchor_target_chosen.emit(href, "new")
        elif chosen in by_action:
            self.anchor_target_chosen.emit(href, by_action[chosen])

    def wheelEvent(self, event) -> None:  # noqa: N802
        self._bubble.hide()
        super().wheelEvent(event)

    # ── resolution ───────────────────────────────────────────────────────
    def _show_tooltip(self) -> None:
        href = self._hover_href
        if not href:
            return
        # Cache key that includes this viewer reference Bible, so two
        # workspaces with different translations do not overwrite each other.
        cache_key = f"{self.bible_rel or ''}::{href}" if self.bible_rel else href
        text = self._titles.get(href) or self._cache.get(cache_key)
        if not text:
            if self._resolver is None:
                return
            try:
                text = self._resolver(href, self.bible_rel) or ""
            except TypeError:
                # Legacy resolver that does not accept rel_path.
                text = self._resolver(href) or ""
            except Exception:
                text = ""
            self._cache[cache_key] = text
        if text:
            self._bubble.show_html(self._hover_pos, text)

    def clear_cache(self) -> None:
        self._cache.clear()
        self._bubble.hide()

    @classmethod
    def clear_all_caches(cls) -> None:
        """Invalidate resolved bubbles in all open viewers."""
        for browser in list(cls._instances):
            browser.clear_cache()
