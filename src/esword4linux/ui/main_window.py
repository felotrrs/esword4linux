"""Main window: sidebar + view tabs (workspaces)."""

from __future__ import annotations

import base64
import string
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QByteArray, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction, QColor, QFont, QIcon, QKeySequence, QPainter, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QMainWindow, QMenu, QMessageBox, QProgressBar, QSizePolicy, QSplitter,
    QTabBar, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from .. import __version__, i18n
from ..config import SettingsError, asset
from ..core.books import Reference
from ..core.reflinks import parse_any_reference
from ..core.catalog import KIND_ORDER, Catalog
from ..core.context import AppContext
from ..core.esword.module import EswordModule
from ..core.indexer import Indexer
from ..core.store import ContentStore
from ..i18n import tr
from .checkstyle import set_theme as set_check_style_theme
from .search_view import SearchView
from .sidebar import Sidebar
from .rich_browser import RichBrowser
from .tab_bar import ColoredTabBar
from .tasks import DEFAULT_SHUTDOWN_TIMEOUT_MS, Worker
from .theme import palette, ui_stylesheet
from .workspace import Workspace
from .entry_dialog import EntryDialog
from .first_run import count_modules
from .preferences_dialog import PreferencesDialog
from .about_dialog import AboutDialog

# Tab 0 is "Search" (fixed). View tabs start at 1.
FIXED_TABS = 1
SIDEBAR_MIN_WIDTH = 240
SIDEBAR_HANDLE_WIDTH = 15
#: Bound for interrupting workers while the window closes.  A worker that
#: ignores the request is detached instead of being destroyed in flight.
WORKER_SHUTDOWN_TIMEOUT_MS = DEFAULT_SHUTDOWN_TIMEOUT_MS

TAB_COLORS = [
    "#c9973f", "#4a7fb5", "#5f9a6b", "#b5564a",
    "#8a6aa8", "#4a9a9a", "#c97a3f", "#7a7568",
]


def color_dot(color: str, size: int = 12) -> QIcon:
    pm = QPixmap(QSize(size, size))
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor(color))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pm)


def search_icon(color: str = "#8a8378", size: int = 14) -> QIcon:
    pm = QPixmap(QSize(size, size))
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), 1.7)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    d = size - 6
    painter.drawEllipse(1, 1, d, d)
    painter.drawLine(d - 1, d - 1, size - 2, size - 2)
    painter.end()
    return QIcon(pm)


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        self.settings = ctx.settings
        ctx.run_auxiliary = self.run_auxiliary
        self._worker: Worker | None = None
        self._aux_workers: list[Worker] = []
        self._workspaces: list[Workspace] = []
        self._closing = False
        self._sidebar_width = 290
        self._build_ui()
        self._build_menus()
        self._restore_state()
        self._refresh_status()
        QTimer.singleShot(200, self._bootstrap)

    # ── UI ───────────────────────────────────────────────────────────────
    def _window_title(self) -> str:
        title = tr("app.title")
        if self.settings.profile != "prod":
            name = self.settings.profile_name
            title = f"{title} DEV" + (f" — {name}" if name else "")
        return title

    def _build_ui(self) -> None:
        self.setWindowTitle(self._window_title())
        self.setWindowIcon(QIcon(str(asset("esword4linux.png"))))
        self.resize(1400, 900)

        self.sidebar = Sidebar(self.ctx)
        self.sidebar.module_activated.connect(self.open_resource)
        self.sidebar.index_module_requested.connect(self._index_single)
        self.sidebar.index_kind_requested.connect(self._index_kind)

        self.tabs = QTabWidget()
        self.tabs.setTabBar(ColoredTabBar(self.tabs))
        self.tabs.setTabsClosable(False)   # closing is painted by the custom bar
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().tabCloseRequested.connect(self._close_tab)
        self.tabs.tabBar().new_tab_requested.connect(lambda: self._add_workspace())
        self.tabs.tabBar().setContextMenuPolicy(Qt.CustomContextMenu)
        self.tabs.tabBar().customContextMenuRequested.connect(self._tab_menu)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        self.search = SearchView(self.ctx)
        self.search.open_hit.connect(self._open_hit)
        self.search.go_reference.connect(self._go_reference)
        p = palette(self.settings.theme)
        self.tabs.addTab(self.search, search_icon(p.muted), tr("search.tab"))

        self.sidebar_dock = self._build_sidebar_dock()
        self.sidebar.setVisible(self.settings.sidebar_visible)
        self._apply_tab_palette()

        split = QSplitter(Qt.Horizontal)
        split.addWidget(self.sidebar_dock)
        split.addWidget(self.tabs)
        split.setChildrenCollapsible(False)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        self._split = split
        self.setCentralWidget(split)
        self._apply_sidebar_sizes(self.settings.sidebar_visible)

        self.lbl_status = QLabel("")
        self.progress = QProgressBar()
        self.progress.setFixedWidth(220)
        self.progress.setFixedHeight(8)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.statusBar().addWidget(self.lbl_status, 1)
        self.statusBar().addPermanentWidget(self.progress)

    def _build_sidebar_dock(self) -> QWidget:
        """Sidebar + vertical handle on its top edge to collapse it."""
        dock = QWidget()
        row = QHBoxLayout(dock)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.sidebar, 1)

        self.sidebar_handle = QToolButton()
        self.sidebar_handle.setObjectName("sidebarHandle")
        self.sidebar_handle.setText("‹" if self.settings.sidebar_visible else "›")
        self.sidebar_handle.setFixedSize(15, 26)
        self.sidebar_handle.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.sidebar_handle.setToolTip(tr("sidebar.hide") + "  (Ctrl+B)")
        self.sidebar_handle.setCursor(Qt.PointingHandCursor)
        self.sidebar_handle.clicked.connect(self.toggle_sidebar)
        row.addWidget(self.sidebar_handle, 0, Qt.AlignTop)
        dock.setMinimumWidth(SIDEBAR_HANDLE_WIDTH)
        return dock

    def _apply_sidebar_constraints(self, visible: bool) -> None:
        """With the sidebar visible, the splitter cannot shrink it to nothing."""
        if visible:
            self.sidebar_dock.setMinimumWidth(
                SIDEBAR_MIN_WIDTH + SIDEBAR_HANDLE_WIDTH
            )
            self.sidebar_dock.setMaximumWidth(16777215)
        else:
            self.sidebar_dock.setMinimumWidth(SIDEBAR_HANDLE_WIDTH)
            self.sidebar_dock.setMaximumWidth(SIDEBAR_HANDLE_WIDTH + 1)

    def _apply_sidebar_sizes(self, visible: bool) -> None:
        """Dock constraints and splitter sizes from a single source.

        The splitter keeps its own copy of the sizes. Shrinking the dock with a
        maximum width alone leaves the splitter reserving the previous width,
        and an empty band appears where the sidebar used to be.
        """
        total = max(self._split.width(), self.width(), 400)
        self._apply_sidebar_constraints(visible)
        if visible:
            width = min(
                self._sidebar_width or 290,
                max(SIDEBAR_MIN_WIDTH, total - 240),
            )
        else:
            width = SIDEBAR_HANDLE_WIDTH
        self._split.setSizes([width, max(240, total - width)])

    def _apply_tab_palette(self) -> None:
        bar = self.tabs.tabBar()
        if isinstance(bar, ColoredTabBar):
            p = palette(self.settings.theme)
            bar.set_palette_colors(
                selected_bg=p.bg, panel_bg=p.panel, border=p.border,
                text=p.text, muted=p.muted,
            )

    def _build_menus(self) -> None:
        for name in ("act_find", "act_new"):
            old = getattr(self, name, None)
            if old is not None:
                self.removeAction(old)
        bar = self.menuBar()

        m_file = bar.addMenu(tr("menu.file"))
        act_scan = QAction(tr("menu.file.scan"), self)
        act_scan.setShortcut(QKeySequence("Ctrl+R"))
        act_scan.triggered.connect(self._start_scan)
        m_file.addAction(act_scan)
        act_folder = QAction(tr("menu.file.choose_folder"), self)
        act_folder.triggered.connect(lambda: self._choose_folder(first_run=False))
        m_file.addAction(act_folder)
        m_file.addSeparator()
        act_quit = QAction(tr("menu.file.quit"), self)
        act_quit.setShortcut(QKeySequence("Ctrl+Q"))
        act_quit.triggered.connect(self.close)
        m_file.addAction(act_quit)

        m_edit = bar.addMenu(tr("menu.edit"))
        act_prefs = QAction(tr("menu.edit.preferences"), self)
        act_prefs.setShortcut(QKeySequence("Ctrl+,"))
        act_prefs.triggered.connect(self._open_preferences)
        m_edit.addAction(act_prefs)

        m_view = bar.addMenu(tr("menu.view"))
        self.act_sidebar = QAction(tr("menu.view.sidebar"), self)
        self.act_sidebar.setCheckable(True)
        self.act_sidebar.setChecked(self.settings.sidebar_visible)
        self.act_sidebar.setShortcut(QKeySequence("Ctrl+B"))
        self.act_sidebar.triggered.connect(self.toggle_sidebar)
        m_view.addAction(self.act_sidebar)
        act_unclass = QAction(tr("menu.view.show_unclassified"), self)
        act_unclass.setCheckable(True)
        act_unclass.setChecked(getattr(self.settings, "show_unclassified", False))
        act_unclass.triggered.connect(self._toggle_show_unclassified)
        m_view.addAction(act_unclass)
        m_view.addSeparator()
        self.menu_strong = m_view.addMenu(tr("menu.view.strong"))
        self.menu_strong.aboutToShow.connect(self._fill_strong_menu)

        m_index = bar.addMenu(tr("menu.index"))
        act_enc = QAction(tr("menu.index.encrypted"), self)
        act_enc.triggered.connect(lambda: self._prepare_encrypted(force=True))
        m_index.addAction(act_enc)
        act_pending = QAction(tr("menu.index.pending"), self)
        act_pending.triggered.connect(self._index_pending)
        m_index.addAction(act_pending)
        act_all = QAction(tr("menu.index.all"), self)
        act_all.triggered.connect(lambda: self._index_kinds(KIND_ORDER, tr("menu.index.all")))
        m_index.addAction(act_all)
        m_index.addSeparator()
        cat_menu = m_index.addMenu(tr("menu.index.category"))
        counts = self.ctx.catalog.counts_by_kind()
        for kind in KIND_ORDER:
            if not counts.get(kind):
                continue
            act = QAction(f"{tr(f'kind.{kind}')} ({counts[kind]})", self)
            act.triggered.connect(lambda _=False, k=kind: self._index_kind(k))
            cat_menu.addAction(act)

        m_help = bar.addMenu(tr("menu.help"))
        act_about = QAction(tr("menu.help.about"), self)
        act_about.triggered.connect(self._about)
        m_help.addAction(act_about)

        self.act_find = QAction(self)
        self.act_find.setShortcut(QKeySequence("Ctrl+F"))
        self.act_find.triggered.connect(self._focus_search)
        self.addAction(self.act_find)
        self.act_new = QAction(self)
        self.act_new.setShortcut(QKeySequence("Ctrl+T"))
        self.act_new.triggered.connect(lambda: self._add_workspace())
        self.addAction(self.act_new)

    # ── view tabs ────────────────────────────────────────────────────────
    def _next_name(self) -> tuple[str, str]:
        used = {ws.name for ws in self._workspaces}
        for letter in string.ascii_uppercase:
            name = tr("workspace.default_name", letter=letter)
            if name not in used:
                return letter, name
        letter = str(len(self._workspaces) + 1)
        return letter, tr("workspace.default_name", letter=letter)

    def _add_workspace(self, name: str | None = None, color: str | None = None,
                       state: dict | None = None, activate: bool = True,
                       refresh_targets: bool = True) -> Workspace:
        auto_letter = ""
        if name is None:
            auto_letter, name = self._next_name()
        color = color or TAB_COLORS[len(self._workspaces) % len(TAB_COLORS)]
        ws = Workspace(self.ctx, name, color)
        ws.name_auto = bool(auto_letter)
        ws.auto_letter = auto_letter
        ws.reference_changed.connect(self._on_reference_changed)
        ws.search_requested.connect(self._search_for)
        ws.open_module.connect(self._open_entry_dialog)
        ws.reference_requested.connect(self._go_reference)
        ws.reference_target.connect(self._open_reference_target)

        if state:
            ws.apply_state(state)
        else:
            default = self.ctx.catalog.by_rel_path(self.settings.bible_module)
            if default is None:
                bibles = self.ctx.bibles()
                default = bibles[0] if bibles else None
            if default is None:
                modules = [m for m in self.ctx.catalog.modules()
                           if m.get("kind") != "unknown"]
                default = modules[0] if modules else None
            ws.set_main(default)

        idx = self.tabs.addTab(ws, ws.name)
        self.tabs.tabBar().set_tab_color(idx, ws.color)
        self.tabs.setTabToolTip(idx, self._workspace_tooltip(ws))
        self._workspaces.append(ws)
        if activate:
            self.tabs.setCurrentIndex(idx)
        if refresh_targets:
            self._refresh_open_targets()
        return ws

    def _workspace_id(self, ws: Workspace) -> str:
        """Stable identifier for the reference menus (not `id()`, which can
        be reused after a tab is closed)."""
        ws_id = getattr(ws, "workspace_id", "")
        if not ws_id:
            self._workspace_seq = getattr(self, "_workspace_seq", 0) + 1
            ws_id = f"ws{self._workspace_seq}"
            ws.workspace_id = ws_id
        return ws_id

    def _refresh_open_targets(self) -> None:
        """Tell every reference menu which workspaces it can open into.

        Bible workspaces are offered; the others cannot show a verse, so the
        menu lists only destinations that will work.
        """
        targets = [(self._workspace_id(ws), ws.name)
                   for ws in self._workspaces if ws.is_bible()]
        for ws in self._workspaces:
            ws.set_open_targets(targets)

    def _duplicate_workspace(self, source: Workspace) -> Workspace:
        """A new tab with the same layout, leaving `source` untouched."""
        state = dict(source.state())
        # The active tab is the first one, so "Workspace A" is often in use.
        _letter, name = self._next_name()
        state["name_auto"] = False   # the copy keeps the name it was given
        state["name"] = name
        copy = self._add_workspace(name=name, color=source.color, state=state)
        copy.name_auto = False
        idx = self._workspace_index(copy)
        if idx >= 0:
            self.tabs.setTabText(idx, copy.name)
            self.tabs.setTabToolTip(idx, self._workspace_tooltip(copy))
        return copy

    def _open_reference_target(self, ref, target) -> None:
        """Open `ref` in the current Bible pane, a copy of it, or a workspace.

        `target` is "current", "new" or a workspace id. Only Bible workspaces
        can show a verse: the menus list those only, and an unknown or
        non-Bible destination is refused explicitly (never redirected to a
        different workspace than the one the user chose).
        """
        if ref is None:
            return
        if target == "current":
            ws = self._active_workspace()
            if ws is None or not ws.is_bible():
                # "Here" is a dictionary/book workspace: it has no visible
                # Bible pane, so do not silently move another tab instead.
                self.statusBar().showMessage(tr("workspace.not_bible"), 4000)
                return
            if not ws.bible.navigate_reference(ref):
                self.statusBar().showMessage(tr("reference.not_found"), 4000)
            return
        if target == "new":
            # If a Bible workspace exists, copy its layout. If there is none,
            # create a fresh Bible workspace from the default module and leave
            # the current (possibly non-Bible) workspace untouched.  Validate
            # first: an invalid reference must not leave a new empty tab.
            source = self._existing_bible_workspace()
            if source is not None:
                if not source.bible.can_navigate(ref):
                    self.statusBar().showMessage(tr("reference.not_found"), 4000)
                    return
                copy = None
                try:
                    copy = self._duplicate_workspace(source)
                    moved = copy.bible.navigate_reference(ref)
                except Exception:
                    # Keep the reference: the duplicate may already have added
                    # its tab, and the rollback must be able to close it.
                    moved = False
            else:
                default = self._default_bible_row()
                if default is None or not self._bible_accepts(default, ref):
                    self.statusBar().showMessage(tr("reference.not_found"), 4000)
                    return
                copy = None
                try:
                    copy = self._add_workspace()
                    copy.set_main(default)
                    self._refresh_open_targets()
                    moved = copy.bible.navigate_reference(ref)
                except Exception:
                    moved = False
            if not moved:
                # Validation and navigation normally agree; close the copy if a
                # module changed underneath us so no empty tab is left behind.
                if copy is not None:
                    self._discard_workspace(copy)
                self.statusBar().showMessage(tr("reference.not_found"), 4000)
                return
            idx = self._workspace_index(copy)
            if idx >= 0:
                self.tabs.setCurrentIndex(idx)
            return
        for ws in self._workspaces:
            if self._workspace_id(ws) == target:
                if ws.is_bible():
                    if not ws.bible.navigate_reference(ref):
                        self.statusBar().showMessage(
                            tr("reference.not_found"), 4000
                        )
                        return
                    idx = self._workspace_index(ws)
                    if idx >= 0:
                        self.tabs.setCurrentIndex(idx)
                else:
                    self.statusBar().showMessage(tr("workspace.not_bible"), 4000)
                return
        self.statusBar().showMessage(tr("workspace.gone"), 4000)

    def _workspace_tooltip(self, ws: Workspace) -> str:
        row = self.ctx.catalog.by_rel_path(ws.main_rel) if ws.main_rel else None
        title = row["title"] if row else tr("main.no_resource")
        return f"{ws.name} · {title}"

    def _current_workspace(self) -> Workspace | None:
        widget = self.tabs.currentWidget()
        return widget if isinstance(widget, Workspace) else None

    def _active_workspace(self) -> Workspace:
        """Active tab; if we are on "Search", the last used one."""
        ws = self._current_workspace()
        if ws is not None:
            return ws
        idx = self.settings.workspace_active
        if 0 <= idx < len(self._workspaces):
            return self._workspaces[idx]
        return self._workspaces[0] if self._workspaces else self._add_workspace()

    def _workspace_index(self, ws: Workspace) -> int:
        return self.tabs.indexOf(ws)

    def _close_tab(self, index: int) -> None:
        if index < FIXED_TABS:
            return
        widget = self.tabs.widget(index)
        if len(self._workspaces) <= 1:
            self.statusBar().showMessage(tr("workspace.last"), 4000)
            return
        if isinstance(widget, Workspace) and widget in self._workspaces:
            self._workspaces.remove(widget)
        self.tabs.removeTab(index)
        widget.deleteLater()
        self._refresh_open_targets()   # no stale destination in the menus

    def _tab_menu(self, pos) -> None:
        index = self.tabs.tabBar().tabAt(pos)
        if index < FIXED_TABS:
            return
        widget = self.tabs.widget(index)
        if not isinstance(widget, Workspace):
            return
        ws = widget
        menu = QMenu(self)
        act_rename = QAction(tr("workspace.rename"), self)
        act_rename.triggered.connect(lambda: self._rename_workspace(ws))
        menu.addAction(act_rename)
        colors = menu.addMenu(tr("workspace.color"))
        for color in TAB_COLORS:
            act = QAction(color_dot(color, 14), color, self)
            act.triggered.connect(lambda _=False, c=color: self._set_workspace_color(ws, c))
            colors.addAction(act)
        menu.addSeparator()
        act_close = QAction(tr("workspace.close"), self)
        act_close.triggered.connect(lambda: self._close_tab(self._workspace_index(ws)))
        menu.addAction(act_close)
        menu.exec(self.tabs.tabBar().mapToGlobal(pos))

    def _rename_workspace(self, ws: Workspace) -> None:
        name, ok = QInputDialog.getText(
            self, tr("workspace.rename"), tr("workspace.rename_prompt"), text=ws.name
        )
        if ok and name.strip():
            ws.name = name.strip()
            ws.name_auto = False
            idx = self._workspace_index(ws)
            self.tabs.setTabText(idx, ws.name)
            self.tabs.setTabToolTip(idx, self._workspace_tooltip(ws))
            self._refresh_open_targets()   # menus show the new name
            self._save_state()

    def _set_workspace_color(self, ws: Workspace, color: str) -> None:
        ws.color = color
        idx = self._workspace_index(ws)
        self.tabs.tabBar().set_tab_color(idx, color)
        self._save_state()

    def _on_tab_changed(self, index: int) -> None:
        self._refresh_open_targets()
        widget = self.tabs.widget(index)
        if isinstance(widget, Workspace):
            self.settings.workspace_active = self._workspaces.index(widget) \
                if widget in self._workspaces else 0
            self._refresh_status()

    def toggle_sidebar(self) -> None:
        visible = not self.sidebar.isVisible()
        if not visible:
            # Capture the real dock width before it is clamped.
            self._sidebar_width = max(
                SIDEBAR_MIN_WIDTH,
                self.sidebar_dock.width() - SIDEBAR_HANDLE_WIDTH,
            )
        # Hiding first releases the sidebar's own minimum width.
        self.sidebar.setVisible(visible)
        self._apply_sidebar_sizes(visible)
        self.sidebar_handle.setText("‹" if visible else "›")
        self.sidebar_handle.setToolTip(
            tr("sidebar.hide" if visible else "sidebar.show") + "  (Ctrl+B)"
        )
        self.settings.sidebar_visible = visible
        self._persist_settings()
        if hasattr(self, "act_sidebar"):
            self.act_sidebar.setChecked(visible)

    def _toggle_show_unclassified(self, checked: bool) -> None:
        self.settings.show_unclassified = checked
        self._persist_settings()
        self.sidebar.refresh()

    # ── resources ────────────────────────────────────────────────────────
    def open_resource(self, module_id: int) -> None:
        """Sidebar click: load the resource into the active tab."""
        row = self.ctx.catalog.module(module_id)
        if not row:
            return
        ws = self._active_workspace()
        ws.set_main(row)
        self._refresh_open_targets()   # a non-Bible resource leaves the menus
        idx = self._workspace_index(ws)
        if idx >= 0:
            self.tabs.setTabToolTip(idx, self._workspace_tooltip(ws))
            self.tabs.setCurrentIndex(idx)
        self._refresh_status()

    def _open_module_tab(self, module_id: int, ref: str | None = None) -> None:
        """Open a module as the main resource of a new tab."""
        row = self.ctx.catalog.module(module_id)
        if not row:
            return
        ws = self._add_workspace()
        ws.set_main(row, ref=ref)
        self._refresh_open_targets()   # the new resource decides is_bible()
        idx = self._workspace_index(ws)
        if idx >= 0:
            self.tabs.setTabToolTip(idx, self._workspace_tooltip(ws))

    def _open_entry_dialog(self, module_id: int, ref: str = "") -> None:
        """Read a full entry without creating tabs."""
        row = self.ctx.catalog.module(module_id)
        if not row:
            return
        if not ref:
            ref = "1" if row.get("kind") == "bible" else ""
        dialog = EntryDialog(self.ctx, row, ref, self)
        dialog.exec()

    def _existing_bible_workspace(self) -> Workspace | None:
        """The active Bible tab, or the first one; never creates or mutates."""
        ws = self._current_workspace()
        if ws is not None and ws.is_bible():
            return ws
        for candidate in self._workspaces:
            if candidate.is_bible():
                return candidate
        return None

    def _default_bible_row(self) -> dict | None:
        """The Bible used for a new reading workspace, or None."""
        row = self.ctx.catalog.by_rel_path(self.settings.bible_module)
        if row is not None and row.get("kind") == "bible":
            return row
        bibles = self.ctx.bibles()
        return bibles[0] if bibles else None

    def _bible_accepts(self, row: dict | None, ref) -> bool:
        """Non-mutating semantic validation against a specific Bible module."""
        if row is None or row.get("kind") != "bible":
            return False
        mod = self.ctx.module(row)
        return bool(mod is not None and mod.contains_reference(ref))

    def _discard_workspace(self, ws: Workspace) -> None:
        """Remove a workspace created by an operation that then failed."""
        idx = self._workspace_index(ws)
        if idx >= FIXED_TABS and len(self._workspaces) > 1:
            self._close_tab(idx)

    def _restore_bible_workspace(self, ws: Workspace, state: dict,
                                 current) -> None:
        """Best-effort rollback of a failed tab change.

        The state carries the resource and layout; the reading reference is not
        part of ``Workspace.state()``, so it is restored explicitly.  A
        rollback failure must not hide the original controlled message.
        """
        try:
            ws.apply_state(state)
            self._refresh_open_targets()
            if current is not None and ws.is_bible():
                ws.bible.navigate(current)
        except Exception:
            # Rollback is best effort, but its failure must be diagnosable.
            traceback.print_exc()

    def _create_bible_workspace(self, row: dict, ref) -> Workspace | None:
        """Create a reading tab for `row`, or roll it back if navigation fails."""
        try:
            ws = self._add_workspace()
        except Exception:
            return None
        try:
            ws.set_main(row)
            self._refresh_open_targets()
            moved = ws.bible.navigate_reference(ref)
        except Exception:
            moved = False
        if not moved:
            self._discard_workspace(ws)
            return None
        return ws

    def _go_reference(self, ref_text: str) -> None:
        """Navigation from the resource tree / search: same parser as the links."""
        ref = parse_any_reference(ref_text)
        if ref is None:
            # A malformed link must produce a controlled message, not silence
            # and certainly not a navigation to a prefix of the bad reference.
            self.statusBar().showMessage(tr("reference.not_found"), 4000)
            return
        self._navigate_bible(ref)

    def _navigate_bible(self, ref) -> None:
        """Open `ref` in a Bible without mutating anything when it is invalid.

        Resolution and validation happen before the first side effect: no tab
        switch, no ``set_main`` and no new workspace for a bad reference.  When
        no Bible workspace exists, a new one is created (the owner-approved
        policy) and the current dictionary/commentary/atlas is left intact.
        """
        if ref is None:
            return
        ws = self._existing_bible_workspace()
        if ws is not None:
            row = self.ctx.catalog.by_rel_path(ws.main_rel) if ws.main_rel else None
            if not self._bible_accepts(row, ref):
                self.statusBar().showMessage(tr("reference.not_found"), 4000)
                return
            prior = ws.bible._current
            try:
                moved = ws.bible.navigate_reference(ref)
            except Exception:
                moved = False
            if not moved:
                if ws.bible._current != prior:
                    try:
                        ws.bible.navigate(prior)
                    except Exception:
                        pass
                self.statusBar().showMessage(tr("reference.not_found"), 4000)
                return
        else:
            default = self._default_bible_row()
            if default is None or not self._bible_accepts(default, ref):
                self.statusBar().showMessage(tr("reference.not_found"), 4000)
                return
            ws = self._create_bible_workspace(default, ref)
            if ws is None:
                self.statusBar().showMessage(tr("reference.not_found"), 4000)
                return
        idx = self._workspace_index(ws)
        if idx >= 0:
            self.tabs.setCurrentIndex(idx)

    def _open_hit(self, module_id: int, ref: str, kind: str) -> None:
        row = self.ctx.catalog.module(module_id)
        if not row:
            return
        if row["kind"] == "bible":
            book, _, rest = ref.partition(":")
            chapter, _, verse = rest.partition(":")
            try:
                target = Reference(int(book), int(chapter), int(verse) or None)
            except ValueError:
                target = None
            # Validate against the hit's own Bible before touching a tab.
            if target is None or not self._bible_accepts(row, target):
                self.statusBar().showMessage(tr("reference.not_found"), 4000)
                return
            ws = self._existing_bible_workspace()
            created = ws is None
            prior_state = None
            prior_current = None
            if created:
                try:
                    ws = self._add_workspace()
                except Exception:
                    self.statusBar().showMessage(tr("reference.not_found"), 4000)
                    return
            else:
                prior_state = ws.state()
                prior_current = ws.bible._current
            try:
                if ws.main_rel != row["rel_path"]:
                    ws.set_main(row)
                    self._refresh_open_targets()   # it may have become a Bible
                moved = ws.bible.navigate_reference(target)
            except Exception:
                moved = False
            if not moved:
                if created:
                    self._discard_workspace(ws)
                elif prior_state is not None:
                    self._restore_bible_workspace(
                        ws, prior_state, prior_current
                    )
                self.statusBar().showMessage(tr("reference.not_found"), 4000)
                return
            idx = self._workspace_index(ws)
            if idx >= 0:
                self.tabs.setCurrentIndex(idx)
            return
        ws = self._active_workspace()
        ws.set_main(row, ref=ref)
        self._refresh_open_targets()   # a dictionary is not a destination
        idx = self._workspace_index(ws)
        if idx >= 0:
            self.tabs.setCurrentIndex(idx)
            self.tabs.setTabToolTip(idx, self._workspace_tooltip(ws))

    def _focus_search(self) -> None:
        self.tabs.setCurrentIndex(0)
        self.search.query.setFocus()
        self.search.query.selectAll()

    def _search_for(self, text: str) -> None:
        self.tabs.setCurrentIndex(0)
        self.search.set_query(text)

    def _on_reference_changed(self, label: str) -> None:
        self.settings.last_reference = label
        self.lbl_status.setText(f"{tr('status.ready')} · {label}")

    # ── state ────────────────────────────────────────────────────────────
    def _restore_state(self) -> None:
        if self.settings.window_geometry:
            try:
                self.restoreGeometry(QByteArray(base64.b64decode(self.settings.window_geometry)))
            except (ValueError, TypeError):
                pass
        states = self.settings.workspaces or []
        if states:
            for state in states:
                try:
                    # Refresh the reference menus once, after every tab exists:
                    # doing it per added workspace made restoration O(n²).
                    self._add_workspace(
                        state=state, activate=False, refresh_targets=False
                    )
                except Exception:
                    continue
        if not self._workspaces:
            self._add_workspace(activate=False, refresh_targets=False)
        self._refresh_open_targets()
        idx = min(FIXED_TABS + max(0, self.settings.workspace_active),
                  self.tabs.count() - 1)
        self.tabs.setCurrentIndex(idx)

    def _persist_settings(self) -> bool:
        """Save state without letting a stale/second instance kill the UI.

        The settings file itself is protected by ``Settings.save()`` (lock and
        digest); this wrapper only keeps a refused write from escaping a Qt
        slot or ``closeEvent``. The previous file is left intact.
        """
        try:
            self.settings.save()
            return True
        except SettingsError as exc:
            print(f"esword4linux: settings were not saved: {exc}", file=sys.stderr)
            return False

    def _save_state(self) -> None:
        self.settings.window_geometry = base64.b64encode(
            bytes(self.saveGeometry())
        ).decode("ascii")
        self.settings.workspaces = [ws.state() for ws in self._workspaces]
        current = self._current_workspace()
        if current is not None and current in self._workspaces:
            self.settings.workspace_active = self._workspaces.index(current)
        self._persist_settings()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        # Never delete a QThread while it is running.  `shutdown()` discards
        # pending results, interrupts and waits; if the worker ignores the
        # request, it detaches from this window and finishes on its own.
        worker = self._worker
        self._worker = None
        if worker is not None:
            if worker.shutdown(WORKER_SHUTDOWN_TIMEOUT_MS):
                worker.deleteLater()
        # Auxiliary workers (map pictures) must not outlive the widgets that
        # receive their results; the same safe stop applies to each one.
        for worker in list(self._aux_workers):
            if worker.shutdown(WORKER_SHUTDOWN_TIMEOUT_MS):
                worker.deleteLater()
        self._aux_workers.clear()
        # The search view owns a background worker for its filter lists; it
        # must be stopped before the widgets are destroyed.
        self.search.shutdown()
        self._save_state()
        self.ctx.close_all()
        super().closeEvent(event)

    # ── preferences / theme / language ───────────────────────────────────
    def _open_preferences(self) -> None:
        """Apply the theme, language and typography chosen in Preferences."""
        old_theme, old_locale = self.settings.theme, self.settings.locale
        dialog = PreferencesDialog(self.ctx, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self.settings.theme != old_theme:
            self._set_theme(self.settings.theme)
        if self.settings.locale != old_locale:
            self._set_locale(self.settings.locale)
        self._apply_typography()

    def _apply_typography(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.setFont(QFont(self.settings.ui_font_family,
                              self.settings.ui_font_size))
        self.setStyleSheet(ui_stylesheet(self.settings))
        for ws in self._workspaces:
            ws.reload_theme()
        self.search.run_search()

    def _set_theme(self, theme: str) -> None:
        self.settings.theme = theme
        self._persist_settings()
        set_check_style_theme(theme)
        p = palette(theme)
        self.tabs.setTabIcon(0, search_icon(p.muted))
        self.setStyleSheet(ui_stylesheet(self.settings))
        self._apply_tab_palette()
        for ws in self._workspaces:
            ws.reload_theme()
        self.search.run_search()

    def _fill_strong_menu(self) -> None:
        menu = self.menu_strong
        menu.clear()
        act_auto = QAction(tr("strong.auto"), self)
        act_auto.setCheckable(True)
        act_auto.setChecked(not self.settings.strong_rel)
        act_auto.triggered.connect(lambda: self._set_strong_default(""))
        menu.addAction(act_auto)
        menu.addSeparator()
        for mod in self.ctx.strong.candidates():
            act = QAction(f"{mod['abbreviation']} — {mod['title'][:60]}", self)
            act.setCheckable(True)
            act.setChecked(self.settings.strong_rel == mod["rel_path"])
            act.triggered.connect(
                lambda _=False, rel=mod["rel_path"]: self._set_strong_default(rel)
            )
            menu.addAction(act)

    def _set_strong_default(self, rel_path: str) -> None:
        self.ctx.strong.set_default(rel_path)
        RichBrowser.clear_all_caches()
        self.ctx.refs.clear()
        for ws in self._workspaces:
            ws.bible.strong.refresh_lexicons()
        row = self.ctx.strong.module()
        label = (f"{row['abbreviation']} — {row['title'][:60]}"
                 if row else tr("strong.bubble_auto"))
        self.statusBar().showMessage(
            tr("strong.bubble_status", label=label), 8000
        )

    def _set_locale(self, code: str) -> None:
        self.settings.locale = code
        self._persist_settings()
        i18n.set_locale(code)
        self._retranslate_ui()

    def _retranslate_ui(self) -> None:
        self.setWindowTitle(self._window_title())
        self.menuBar().clear()
        self._build_menus()
        self.sidebar.retranslate()
        for ws in self._workspaces:
            ws.retranslate()
            idx = self._workspace_index(ws)
            if idx >= 0:
                self.tabs.setTabText(idx, ws.name)
                self.tabs.setTabToolTip(idx, self._workspace_tooltip(ws))
        self.tabs.setTabText(0, tr("search.tab"))
        p = palette(self.settings.theme)
        self.tabs.setTabIcon(0, search_icon(p.muted))
        self.search.retranslate()
        self._refresh_status()

    # ── scanning ─────────────────────────────────────────────────────────
    def _bootstrap(self) -> None:
        if self._closing:
            return
        if not self.settings.has_resources:
            self._choose_folder(first_run=True)
            return
        if self.ctx.catalog.is_empty() or self.ctx.catalog.needs_metadata_refresh():
            # Metadata only: indexing and decryption are always explicit.
            self._start_scan()
        else:
            self._ensure_workspace_resource()

    def _choose_folder(self, first_run: bool = False) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, tr("dialog.choose_folder"),
            self.settings.resources_dir or str(Path.home()),
        )
        if not folder:
            return
        if count_modules(Path(folder)) == 0:
            QMessageBox.warning(
                self, tr("first_run.title"), tr("first_run.no_modules")
            )
            return
        self.settings.resources_dir = folder
        self._persist_settings()
        self._start_scan()

    def _start_scan(self) -> None:
        if self._busy():
            return
        path = self.settings.resources_path
        if path is None:
            self._choose_folder(first_run=True)
            return
        self.statusBar().showMessage(tr("status.scanning"))
        self.progress.show()
        self.progress.setRange(0, 0)

        def task(progress):
            cat = Catalog(self.settings.library_db)
            try:
                return cat.scan(path, progress=progress)
            finally:
                cat.close()

        worker = Worker(task, self)
        worker.progress.connect(self._on_progress_scan)
        worker.done.connect(self._scan_done)
        worker.failed.connect(self._on_error)
        self._run(worker)

    def _on_progress_scan(self, done: int, total: int, label: str) -> None:
        if self._closing:
            return
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(done)
        self.statusBar().showMessage(f"{tr('status.scanning')} {done}/{total} {label[:40]}")

    def _scan_done(self, result) -> None:
        if self._closing:
            return
        self._idle()
        self.sidebar.refresh()
        self._refresh_status()
        counts = self.ctx.catalog.counts_by_kind()
        total = sum(counts.values())
        self.statusBar().showMessage(
            f"{tr('status.modules', n=total)} · {result.added} new · "
            f"{result.updated} updated · {result.seconds:.1f}s", 8000
        )
        if not getattr(result, "complete", True):
            self.statusBar().showMessage(tr("status.scan_incomplete"), 12000)
        if total == 0:
            QMessageBox.warning(
                self, tr("first_run.title"), tr("first_run.no_modules")
            )
            return
        # Retry the deferred main resources before the fallback: a workspace
        # restored before the scan must receive its own module, not a Bible.
        self._reload_workspaces()
        self._refresh_open_targets()   # a deferred Bible may have appeared
        self._ensure_workspace_resource()
        # The catalog changed: every module list in the window is stale now.
        # This is the only place where the catalog gains or loses modules (first
        # scan, Ctrl+R, another modules folder), so refreshing here covers every
        # path without timers or restarts.
        self.search.refresh_filters()

    def _reload_workspaces(self) -> None:
        """Re-read the module lists of every workspace after a catalog change."""
        for ws in self._workspaces:
            ws.reload_modules()

    def _ensure_workspace_resource(self) -> None:
        """Give the active workspace a real resource after the first scan."""
        if self._workspaces:
            ws = self._active_workspace()
            if ws is not None and ws.main_rel and self.ctx.catalog.by_rel_path(ws.main_rel):
                return
            if ws is not None and ws._pending_state:
                # The saved module is still missing; preserve the placeholder
                # instead of silently swapping in a different resource.
                return
        bibles = self.ctx.bibles()
        default = self.ctx.catalog.by_rel_path(self.settings.bible_module)
        if default is None:
            default = bibles[0] if bibles else None
        if default is None:
            modules = [m for m in self.ctx.catalog.modules()
                       if m.get("kind") != "unknown"]
            default = modules[0] if modules else None
        if default is None:
            return
        ws = self._active_workspace()
        ws.set_main(default)
        self._refresh_open_targets()

    # ── indexing ──────────────────────────────────────────────────────────
    def _prepare_encrypted(self, force: bool = False) -> None:
        """Decrypt and index all encrypted modules (on user request)."""
        if self._busy():
            return
        encrypted = [m for m in self.ctx.catalog.modules()
                     if m["encrypted"] and m["kind"] != "unknown"]
        if not encrypted:
            return
        pending = [m for m in encrypted if m["index_status"] != "ready"]
        if not pending:
            self.settings.encrypted_ready = True
            self._persist_settings()
            return
        if not force and self.settings.encrypted_ready:
            return
        self._index_paths(
            [m["rel_path"] for m in pending],
            tr("menu.index.encrypted"),
        )

    def _index_single(self, module_id: int) -> None:
        row = self.ctx.catalog.module(module_id)
        if row:
            self._index_paths([row["rel_path"]], row["title"])

    def _index_kind(self, kind: str) -> None:
        self._index_kinds([kind], tr(f"kind.{kind}"))

    def _index_pending(self) -> None:
        pending = self.ctx.indexer.pending_modules()
        if pending:
            self._index_paths([m["rel_path"] for m in pending], tr("menu.index.pending"))

    def _index_kinds(self, kinds: list[str], label: str) -> None:
        self._index_worker(lambda idx, cb: idx.index_kind_list(kinds, progress=cb), label)

    def _index_paths(self, rel_paths: list[str], label: str, then=None) -> None:
        def runner(idx, cb):
            result = idx.index_paths(rel_paths, progress=cb)
            if then is not None:
                result["then"] = then
            return result

        self._index_worker(runner, label)

    def _index_worker(self, fn, label: str) -> None:
        if self._busy():
            return
        self.progress.show()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.statusBar().showMessage(f"{tr('status.indexing')} {label}")

        def task(progress):
            cat = Catalog(self.settings.library_db)
            store = ContentStore(self.settings.library_db)
            try:
                indexer = Indexer(cat, store)
                return fn(indexer, progress)
            finally:
                cat.close()
                store.close()

        worker = Worker(task, self)
        worker.progress.connect(self._on_progress_index)
        worker.done.connect(self._index_done)
        worker.failed.connect(self._on_error)
        self._run(worker)

    def _on_progress_index(self, done: int, total: int, label: str) -> None:
        if self._closing:
            return
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(done)
        self.statusBar().showMessage(f"{tr('status.indexing')} {done}/{total} {label[:48]}")

    def _index_done(self, result: dict) -> None:
        if self._closing:
            return
        self._idle()
        self.sidebar.refresh()
        self._refresh_status()
        # Indexing changes which modules can be searched: the filter lists
        # (type/work) and the current result set must follow it.
        self.search.refresh_filters()
        self.search.run_search()
        msg = tr("index.done", indexed=result.get("indexed", 0), pages=result.get("pages", 0))
        if result.get("failed"):
            msg += " · " + tr("index.failed", n=result["failed"])
        self.statusBar().showMessage(msg, 12000)

        encrypted = [m for m in self.ctx.catalog.modules()
                     if m["encrypted"] and m["kind"] != "unknown"]
        if encrypted and all(m["index_status"] == "ready" for m in encrypted):
            self.settings.encrypted_ready = True
            self._persist_settings()

        then = result.get("then")
        if callable(then):
            QTimer.singleShot(400, then)

    # ── workers ──────────────────────────────────────────────────────────
    def _run(self, worker: Worker) -> None:
        self._worker = worker
        self.sidebar.setEnabled(False)
        worker.finished.connect(self._worker_finished)
        worker.start()

    def run_auxiliary(self, path: str, fn, on_done, on_failed=None) -> None:
        """Run `fn(module)` on a background thread that opens `path` itself.

        Used for slow on-demand work (decrypting a full picture atlas
        entry, decoding its JPEG) so the UI thread — and the foreground
        module — keep working. The return value is queued to `on_done` on the
        UI thread; any heavy step belongs inside `fn`, which already runs
        where it does not block painting. `on_failed(message)` is called on
        the UI thread when the task raises, so callers can show an error
        instead of leaving the view unchanged.
        """
        def task(_progress):
            if self._closing:
                return None
            with EswordModule(path) as mod:
                return fn(mod)

        worker = Worker(task, self)
        worker.done.connect(on_done)
        if on_failed is not None:
            worker.failed.connect(on_failed)
        # Keep a Python reference so the thread is not garbage-collected
        # while it is still emitting its result.
        self._aux_workers.append(worker)

        def finished():
            if worker in self._aux_workers:
                self._aux_workers.remove(worker)
            worker.deleteLater()

        worker.finished.connect(finished)
        worker.start()

    def _worker_finished(self) -> None:
        worker = self._worker
        self._worker = None
        if worker:
            worker.deleteLater()
        if not self._closing:
            self.sidebar.setEnabled(True)

    def _busy(self) -> bool:
        if self._worker and self._worker.isRunning():
            self.statusBar().showMessage(tr("status.indexing"), 3000)
            return True
        return False

    def _idle(self) -> None:
        self.progress.hide()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)

    def _on_error(self, message: str) -> None:
        if self._closing:
            return
        self._idle()
        self._worker = None
        self.sidebar.setEnabled(True)
        QMessageBox.critical(self, tr("dialog.error"), message)

    def _refresh_status(self) -> None:
        counts = self.ctx.catalog.counts_by_kind()
        total = sum(counts.values())
        status = self.ctx.catalog.status_counts()
        indexed = status.get("ready", 0)
        pages = self.ctx.store.total_pages()
        size = self.ctx.store.db_size() / 1e6
        self.lbl_status.setText(
            f"{tr('status.modules', n=total)} · {tr('status.indexed', n=indexed)} · "
            f"{tr('status.pages', n=pages)} · {size:.0f} MB"
        )

    def _about(self) -> None:
        AboutDialog(__version__, self).exec()
