"""Generic module viewer: dictionaries, lexicons, commentaries, maps, etc."""

from __future__ import annotations

from collections import OrderedDict
import html as _html
import re

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QSplitter, QStackedWidget, QToolButton, QVBoxLayout, QWidget,
)

from ..core.context import AppContext
from ..core.esword.decrypt import CryptoBackendError
from ..core.esword.module import ModuleError
from ..core.refs import link_references
from ..core.text import to_rich
from ..i18n import tr
from .bible_view import fill_bible_combo
from .image_viewer import ImageViewer
from .reference_actions import wire_all
from .rich_browser import RichBrowser
from .theme import document_css_for

MAX_ENTRIES = 3000
# Decoded map pictures kept in memory per view (about 12 MB each).
PICTURE_CACHE = 6
LIST_MIN_WIDTH = 220
DETAIL_MIN_WIDTH = 240
HANDLE_WIDTH = 15

def _qt_destroyed(widget) -> bool:
    """True when the C++ side of `widget` is gone (its tab was closed)."""
    try:
        widget.objectName()
    except RuntimeError:
        return True
    return False


_DATA_PICTURE = re.compile(
    r'<img\b[^>]*src="data:image/([a-z0-9.+-]+);base64,([A-Za-z0-9+/=]+)"',
    re.I,
)


def _embedded_picture(html: str) -> bytes:
    """First validated picture embedded in rendered HTML, or b"".

    ``to_rich`` has already validated the data URI, but this second check is
    deliberate: it also covers callers that pass rendered HTML from another
    source, and it keeps the UI from decoding an unbounded Base64 string.
    """
    from ..core.pictures import decode_picture_payload

    match = _DATA_PICTURE.search(html)
    if not match:
        return b""
    picture = decode_picture_payload(
        match.group(2),
        declared_mime=f"image/{match.group(1).lower()}",
    )
    return picture.data if picture is not None else b""


class LibraryView(QWidget):
    open_reference = Signal(str)
    # (reference text, target): "current", "new" or a workspace id.
    reference_target = Signal(object, object)
    # Emitted when the user changes the reference Bible of this workspace
    ref_bible_changed = Signal(str)

    def __init__(self, ctx: AppContext, module: dict, initial_ref: str | None = None,
                 ref_bible_rel: str = "", parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.settings = ctx.settings
        self.module_row = module
        self.mod = ctx.module(module)
        # Modern picture atlases are `.refx` files classified as maps by
        # structure; the map panel must appear for them too.
        self._pictures = bool(self.mod and self.mod.kind == "maps")
        # Decoded pictures by entry (bounded: a large atlas is browsed for a
        # while) and the entries currently being decrypted in the background.
        self._picture_pixmaps: "OrderedDict[str, QPixmap]" = OrderedDict()
        self._picture_pending: str | None = None
        self._current_ref: str | None = None
        self.initial_ref = initial_ref
        self._ref_bible_rel = (
            ref_bible_rel or self.settings.reference_bible
            or self.settings.bible_module or ""
        )
        if not self._ref_bible_rel:
            bibles = self.ctx.bibles()
            self._ref_bible_rel = bibles[0]["rel_path"] if bibles else ""
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(180)
        self._filter_timer.timeout.connect(self._load_entries)
        self._build_ui()
        self._load_entries()

    def _current_module(self):
        """The module this view must use *now*.

        ``AppContext`` keeps a bounded LRU and closes the evicted
        ``EswordModule``.  A view restored from a session can outlive that
        eviction; asking the context again reopens the module instead of
        silently operating on a closed SQLite connection (``page_by_ref``
        returns ``None`` in that case, so the selection looked stuck).
        """
        mod = self.ctx.module(self.module_row)
        if mod is not None:
            self.mod = mod
        return mod

    # ── UI ───────────────────────────────────────────────────────────────
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        head = QWidget()
        head_row = QHBoxLayout(head)
        head_row.setContentsMargins(12, 8, 12, 8)
        self.title_label = QLabel(self.module_row.get("title") or "")
        self.title_label.setObjectName("appTitle")
        self.sub_label = QLabel(self._subtitle())
        self.sub_label.setObjectName("appSubtitle")
        box = QVBoxLayout()
        box.setSpacing(0)
        box.addWidget(self.title_label)
        box.addWidget(self.sub_label)
        head_row.addLayout(box)

        # ── image size (maps/illustrations) ──────────────────────────────
        self.lbl_map_size = QLabel("")
        self.lbl_map_size.setObjectName("mapSize")
        self.lbl_map_size.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_map_size.hide()
        head_row.addWidget(self.lbl_map_size)

        head_row.addStretch(1)

        # ── image viewer (created before its header controls) ────────────
        self.image_viewer = ImageViewer(self)
        self.image_viewer.legend_toggled.connect(self._toggle_legend)
        self.image_viewer.image_size.connect(self._on_image_size)

        # ── map/image controls (same row as the Bible combo) ─────────────
        self.map_toolbar = QWidget()
        self.map_toolbar.setObjectName("mapToolbar")
        map_row = QHBoxLayout(self.map_toolbar)
        map_row.setContentsMargins(0, 0, 0, 0)
        map_row.setSpacing(4)

        self.btn_zoom_in = QToolButton()
        self.btn_zoom_in.setText("+")
        self.btn_zoom_in.setToolTip(tr("image.zoom_in"))
        self.btn_zoom_in.clicked.connect(self.image_viewer.zoom_in)
        map_row.addWidget(self.btn_zoom_in)

        self.btn_zoom_out = QToolButton()
        self.btn_zoom_out.setText("-")
        self.btn_zoom_out.setToolTip(tr("image.zoom_out"))
        self.btn_zoom_out.clicked.connect(self.image_viewer.zoom_out)
        map_row.addWidget(self.btn_zoom_out)

        self.btn_reset = QToolButton()
        self.btn_reset.setText("1:1")
        self.btn_reset.setToolTip(tr("image.zoom_real"))
        self.btn_reset.clicked.connect(self.image_viewer.reset_zoom)
        map_row.addWidget(self.btn_reset)

        self.btn_fit = QToolButton()
        self.btn_fit.setText(tr("image.fit"))
        self.btn_fit.setToolTip(tr("image.fit"))
        self.btn_fit.clicked.connect(self.image_viewer.fit_to_window)
        map_row.addWidget(self.btn_fit)

        self.btn_legend = QToolButton()
        self.btn_legend.setText(tr("image.legend"))
        self.btn_legend.setToolTip(tr("image.legend"))
        self.btn_legend.setCheckable(True)
        self.btn_legend.setChecked(True)
        self.btn_legend.clicked.connect(self.image_viewer.set_legend_visible)
        self.image_viewer.legend_toggled.connect(self.btn_legend.setChecked)
        map_row.addWidget(self.btn_legend)

        # The magnifier and hand buttons were removed: the mouse handles both
        # (left click = pan, wheel = zoom) without needing buttons.

        self.map_toolbar.hide()
        head_row.addWidget(self.map_toolbar)

        # ── reference Bible selector (always on the right) ───────────────
        # The row is kept so the selector can also be created later: on the
        # first launch this view may be built before the metadata scan, when
        # the catalog still has no Bible at all.
        self._head_row = head_row
        self._bible_lbl = None
        self._bible_combo = None
        self._build_bible_combo()

        layout.addWidget(head)

        self.split = QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.splitterMoved.connect(self._on_split_moved)
        left = QWidget()
        self.left = left
        left.setMinimumWidth(LIST_MIN_WIDTH)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)

        self.filter = QLineEdit()
        self.filter.setPlaceholderText(tr("lib.filter_placeholder"))
        self.filter.setToolTip(tr("lib.filter_help"))
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(lambda _=0: self._filter_timer.start())
        left_layout.addWidget(self.filter)

        if self.mod and self.mod.structure in ("dictionary", "lexicon", "reference", "topic"):
            alpha = QWidget()
            alpha_row = QHBoxLayout(alpha)
            alpha_row.setContentsMargins(6, 2, 6, 2)
            alpha_row.setSpacing(0)
            small = alpha.font()
            small.setPointSizeF(8.5)
            for letter in "ABCDEFGHIJKLMNÑOPQRSTUVWXYZ":
                btn = QLabel(f'<a href="{letter}" style="text-decoration:none">{letter}</a>')
                btn.setTextFormat(Qt.RichText)
                btn.setAlignment(Qt.AlignCenter)
                btn.setFixedWidth(12)
                btn.setFont(small)
                btn.setCursor(Qt.PointingHandCursor)
                btn.linkActivated.connect(self._jump_letter)
                alpha_row.addWidget(btn)
            alpha_row.addStretch(1)
            left_layout.addWidget(alpha)

        self.list = QListWidget()
        self.list.setUniformItemSizes(True)
        self.list.setAlternatingRowColors(True)
        self.list.currentItemChanged.connect(self._on_select)
        left_layout.addWidget(self.list, 1)

        self.count_label = QLabel("")
        self.count_label.setObjectName("appSubtitle")
        self.count_label.setContentsMargins(10, 4, 10, 4)
        left_layout.addWidget(self.count_label)

        self.detail = RichBrowser(resolver=self.ctx.refs.tooltip)
        self.detail.bible_rel = self._ref_bible_rel or None
        self.detail.setOpenLinks(False)
        self.detail.setOpenExternalLinks(False)
        self.detail.anchorClicked.connect(self._on_anchor)
        wire_all([self.detail],
                 lambda ref, target: self.reference_target.emit(ref, target))
        self.detail.document().setDefaultStyleSheet(
            document_css_for(self.settings)
        )

        self.detail.setMinimumWidth(DETAIL_MIN_WIDTH)
        self.right_split = QSplitter(Qt.Vertical)
        self.right_split.setChildrenCollapsible(False)
        self.right_split.setMinimumWidth(DETAIL_MIN_WIDTH)
        self.right_split.addWidget(self.image_viewer)
        self.right_split.addWidget(self.detail)
        self.right_split.setStretchFactor(0, 3 if self._pictures else 0)
        self.right_split.setStretchFactor(1, 1)
        self.image_viewer.setVisible(self._pictures)
        self._legend_visible = True

        self.left_dock = QWidget()
        dock_row = QHBoxLayout(self.left_dock)
        dock_row.setContentsMargins(0, 0, 0, 0)
        dock_row.setSpacing(0)
        dock_row.addWidget(left, 1)
        self.handle = QToolButton()
        self.handle.setObjectName("sidebarHandle")
        self.handle.setFixedSize(HANDLE_WIDTH, 26)
        self.handle.setCursor(Qt.PointingHandCursor)
        self.handle.clicked.connect(self._toggle_list)
        dock_row.addWidget(self.handle, 0, Qt.AlignTop)
        self.split.addWidget(self.left_dock)
        self.split.addWidget(self.right_split)
        self.split.setStretchFactor(0, 0)
        self.split.setStretchFactor(1, 1)
        self._apply_list_constraints(self.settings.library_list_visible)
        self._apply_list_sizes(self.settings.library_list_visible)
        self._update_handle()
        layout.addWidget(self.split, 1)

    def _subtitle(self) -> str:
        kind = tr(f"kind.{self.module_row.get('kind', 'unknown')}")
        entries = self.module_row.get("entries") or 0
        extra = " · " + tr("badge.encrypted") if self.module_row.get("encrypted") else ""
        return f"{kind} · {entries} {tr('lib.entries').lower()}{extra}"

    # ── reference Bible ──────────────────────────────────────────────────
    def _build_bible_combo(self) -> None:
        """Create the reference Bible selector once the catalog has a Bible."""
        bibles = self.ctx.bibles()
        if not bibles or self._bible_combo is not None:
            return
        self._bible_lbl = QLabel(tr("workspace.bible") + ":")
        self._bible_lbl.setObjectName("appSubtitle")
        self._bible_combo = QComboBox()
        # Reuse the existing function in bible_view
        fill_bible_combo(self._bible_combo, bibles,
                         self._ref_bible_rel, editable=False)
        # If nothing is selected, select the first available one
        self._sync_combo_to_rel(self._ref_bible_rel)
        self._bible_combo.setToolTip(tr("workspace.bible_help"))
        self._bible_combo.currentIndexChanged.connect(self._on_bible_changed)
        self._head_row.addWidget(self._bible_lbl)
        self._head_row.addWidget(self._bible_combo)
        detail = getattr(self, "detail", None)
        if detail is None:
            return          # still inside _build_ui(): nothing to notify yet
        detail.bible_rel = self._ref_bible_rel or None
        # The workspace kept an empty reference Bible; announce the one the
        # catalog has just provided so its bubbles resolve too.
        self.ref_bible_changed.emit(self._ref_bible_rel)

    def _sync_combo_to_rel(self, rel: str) -> None:
        """Select in the combo the item whose UserRole == rel."""
        if self._bible_combo is None:
            return
        self._bible_combo.blockSignals(True)
        model = self._bible_combo.model()
        target = -1
        first_selectable = -1
        for i in range(model.rowCount()):
            item_rel = model.item(i).data(Qt.UserRole) if model.item(i) else None
            if item_rel is not None:
                if first_selectable < 0:
                    first_selectable = i
                if item_rel == rel:
                    target = i
                    break
        if target >= 0:
            self._bible_combo.setCurrentIndex(target)
        elif first_selectable >= 0:
            self._bible_combo.setCurrentIndex(first_selectable)
            # Update _ref_bible_rel to the first available one
            first_item = model.item(first_selectable)
            if first_item:
                self._ref_bible_rel = first_item.data(Qt.UserRole) or ""
        self._bible_combo.blockSignals(False)

    def _on_bible_changed(self, index: int) -> None:
        if self._bible_combo is None:
            return
        rel = self._bible_combo.currentData(Qt.UserRole)
        if rel and rel != self._ref_bible_rel:
            self._ref_bible_rel = rel
            self.detail.bible_rel = rel or None
            self.ref_bible_changed.emit(rel)

    def set_reference_bible(self, rel: str) -> None:
        """Update the selector when the workspace changes the Bible externally."""
        self._ref_bible_rel = rel or ""
        self._sync_combo_to_rel(self._ref_bible_rel)
        if self.detail is not None:
            self.detail.bible_rel = self._ref_bible_rel or None

    def reload_modules(self) -> None:
        """Re-read the reference Bible selector from the catalog.

        The catalog is filled by the first metadata scan, after this view may
        already exist; the selector must follow it without reopening the work.
        If the view was built while the catalog had no Bible at all, this also
        creates the selector that ``_build_ui`` could not create.
        """
        if self.mod is None:
            # The view may have been built while the module could not be
            # opened (cold catalog or a transient read error).  Retry once the
            # catalog is complete instead of leaving an empty panel forever.
            if self._current_module() is not None:
                self._load_entries()
        bibles = self.ctx.bibles()
        if not bibles:
            return
        if self._bible_combo is None:
            self._build_bible_combo()
            return
        fill_bible_combo(self._bible_combo, bibles, self._ref_bible_rel,
                         editable=False)
        self._sync_combo_to_rel(self._ref_bible_rel)

    def _apply_list_constraints(self, visible: bool) -> None:
        if visible:
            self.left.show()
            self.left_dock.setMinimumWidth(LIST_MIN_WIDTH + HANDLE_WIDTH)
            self.left_dock.setMaximumWidth(16777215)
        else:
            self.left.hide()
            self.left_dock.setMinimumWidth(HANDLE_WIDTH)
            self.left_dock.setMaximumWidth(HANDLE_WIDTH + 1)

    def _apply_list_sizes(self, visible: bool) -> None:
        """Splitter sizes matched to the panel visibility from one place.

        The splitter keeps its own copy of the sizes: clamping the dock without
        calling ``setSizes`` again leaves an empty band where the list was.
        """
        if visible:
            total = max(
                self.width(), LIST_MIN_WIDTH + DETAIL_MIN_WIDTH + HANDLE_WIDTH
            )
            width = min(
                max(LIST_MIN_WIDTH, int(self.settings.library_list_width or 300)),
                max(LIST_MIN_WIDTH, total - DETAIL_MIN_WIDTH - HANDLE_WIDTH),
            )
            self.split.setSizes([
                width + HANDLE_WIDTH,
                max(DETAIL_MIN_WIDTH, total - width - HANDLE_WIDTH),
            ])
        else:
            self.split.setSizes([
                HANDLE_WIDTH,
                max(DETAIL_MIN_WIDTH, self.width() - HANDLE_WIDTH),
            ])

    def _update_handle(self) -> None:
        visible = self.settings.library_list_visible
        self.handle.setText("‹" if visible else "›")
        self.handle.setToolTip(
            tr("lib.hide_list" if visible else "lib.show_list")
        )

    def _toggle_list(self) -> None:
        visible = not self.settings.library_list_visible
        if not visible and self.left.isVisible():
            self.settings.library_list_width = max(LIST_MIN_WIDTH, self.left.width())
        self._apply_list_constraints(visible)
        self._apply_list_sizes(visible)
        self.settings.library_list_visible = visible
        self.settings.save()
        self._update_handle()

    def _on_split_moved(self, _pos: int, _index: int) -> None:
        if self.left.isVisible():
            self.settings.library_list_width = max(LIST_MIN_WIDTH, self.left.width())

    # ── data ─────────────────────────────────────────────────────────────
    def _load_entries(self, prefix: str | None = None, contains: bool = True) -> None:
        mod = self._current_module()
        entries: list[tuple[str, str]] = []
        # If the module was evicted, `list_entries` used to raise with the
        # signals still blocked: after that every click on the list was dead.
        # Always restore the signal state, and show the failure instead of
        # leaving an empty or frozen panel.
        self.list.blockSignals(True)
        try:
            self.list.clear()
            if mod is None:
                self.detail.setHtml(f'<p class="muted">{tr("lib.empty")}</p>')
                return
            if prefix is None:
                prefix = self.filter.text().strip()
            try:
                entries = mod.list_entries(
                    prefix=prefix, limit=MAX_ENTRIES, contains=contains
                )
            except (ModuleError, OSError, ValueError):
                self.detail.setHtml(f'<p class="muted">{tr("lib.error")}</p>')
                return
            for ref, label in entries:
                # For maps/illustrations, show the pixel size next to the title
                # in the entry list.
                if self._pictures:
                    picture = mod.map_picture(ref)
                    if picture:
                        # Read the declared dimensions from the header; a full
                        # Qt decode for every entry would put the map list (and
                        # a restored map tab at startup) on the UI thread.
                        from ..core.images import image_size

                        width, height = image_size(picture)
                        if width and height:
                            label = f"{label} ({width} × {height} px)"
                item = QListWidgetItem(label or ref)
                item.setData(Qt.UserRole, ref)
                self.list.addItem(item)
            total = self.module_row.get("entries") or 0
            self.count_label.setText(f"{len(entries)} / {total}")
            if not entries:
                self.detail.setHtml(f'<p class="muted">{tr("lib.empty")}</p>')
        except (ModuleError, OSError, ValueError):
            self.detail.setHtml(f'<p class="muted">{tr("lib.error")}</p>')
            return
        finally:
            self.list.blockSignals(False)
        if entries:
            target = 0
            if self.initial_ref:
                for i in range(self.list.count()):
                    if self.list.item(i).data(Qt.UserRole) == self.initial_ref:
                        target = i
                        break
                self.initial_ref = None
            self.list.setCurrentRow(target)

    def _jump_letter(self, letter: str) -> None:
        self.filter.setText(letter)
        self._filter_timer.stop()
        self._load_entries(prefix=letter, contains=False)

    def _on_select(self, current: QListWidgetItem | None, _previous=None) -> None:
        mod = self._current_module()
        if current is None or mod is None:
            return
        ref = current.data(Qt.UserRole)
        self._current_ref = ref
        if self._pictures and mod.kind == "maps" and mod.structure not in ("maps",):
            # Picture atlases store the image inside a huge entry: cached
            # pictures swap instantly, the rest are decrypted and decoded in
            # a worker that reports back to `_on_decoded_picture`.
            if self._picture_pixmaps.get(ref) is not None:
                # A decode for another entry may still be in flight.  Drop its
                # result instead of letting it overwrite this cached picture.
                self._picture_pending = None
                self._show_picture(ref)
                return
            self._request_picture(ref)
            return
        try:
            page = mod.page_by_ref(ref)
        except CryptoBackendError as exc:
            self.detail.setHtml(
                f'<p class="muted">{tr(self._backend_error_key(exc))}</p>'
            )
            if self._pictures:
                self._show_picture_error(ref)
            return
        if page is None:
            self.detail.setHtml(f'<p class="muted">{tr("lib.no_selection")}</p>')
            if self._pictures:
                self._show_picture_error(ref)
            return
        self._show_page(page)

    @staticmethod
    def _backend_error_key(exc: CryptoBackendError) -> str:
        if exc.reason == "operation_failed":
            return "error.backend_failed"
        return "error.backend_required"

    def _request_picture(self, ref: str) -> None:
        """Decrypt and decode an atlas picture off the UI thread.

        Both steps run in the worker: decryption (`entry_picture(full=True)`)
        and the JPEG decode, which is where the cost is for a 2400x1800 map.
        The worker returns an already decoded `QImage` (thread-safe); the UI
        thread only turns it into a `QPixmap`, which is cheap.
        """
        path = (self.module_row or {}).get("path") or ""
        runner = getattr(self.ctx, "run_auxiliary", None)
        if not path or runner is None:
            # Tests and the CLI context: synchronously, without a worker.
            mod = self._current_module()
            image = self._load_picture_image(mod, ref) if mod else None
            if image is not None:
                self._remember_picture(ref, QPixmap.fromImage(image))
                self._show_picture(ref)
            else:
                self._show_picture_error(ref)
            self._set_picture_state("")
            return

        self._picture_pending = ref
        self._set_picture_state("loading")
        runner(str(path), lambda mod: self._load_picture_image(mod, ref),
               lambda image: self._on_decoded_picture(ref, image),
               lambda _message: self._on_decoded_picture(ref, None))

    def _on_decoded_picture(self, ref: str, image) -> None:
        if ref != getattr(self, "_picture_pending", None):
            return  # another entry was selected meanwhile
        if _qt_destroyed(self):
            return  # the tab was closed while the picture was decoding
        self._set_picture_state("")
        if image is None or image.isNull():
            self._show_picture_error(ref)
            return
        self._remember_picture(ref, QPixmap.fromImage(image))
        self._show_picture(ref)

    def _show_picture_error(self, ref: str) -> None:
        """The worker failed or the entry has no readable picture."""
        self._set_picture_state("")
        self.image_viewer.show()
        self.map_toolbar.show()
        self.image_viewer.set_pixmap(QPixmap(), ref)

    def _set_picture_state(self, state: str) -> None:
        if state == "loading":
            self.image_viewer.set_loading(True)
        else:
            self.image_viewer.set_loading(False)

    @staticmethod
    def _load_picture_image(mod, ref: str):
        """Worker step: decrypt the entry and decode the picture.

        ``entry_picture`` already validates the source bytes; validating again
        here is the last gate before Qt allocates the pixel buffer.
        """
        from PySide6.QtCore import QByteArray
        from PySide6.QtGui import QImage

        from ..core.pictures import validate_picture_bytes

        picture = mod.entry_picture(ref, full=True) if mod is not None else b""
        validated = validate_picture_bytes(picture)
        if validated is None:
            return None
        image = QImage()
        image.loadFromData(QByteArray(validated.data))
        return image

    def _remember_picture(self, ref: str, pixmap: QPixmap) -> None:
        self._picture_pixmaps[ref] = pixmap
        self._picture_pixmaps.move_to_end(ref)
        while len(self._picture_pixmaps) > PICTURE_CACHE:
            self._picture_pixmaps.popitem(last=False)

    def showEvent(self, event) -> None:  # noqa: N802
        """A background tab does not lose the picture it finished decoding."""
        super().showEvent(event)
        ref = getattr(self, "_current_ref", None)
        if (ref is not None and self._pictures
                and ref in self._picture_pixmaps
                and not self.image_viewer.has_image()):
            self._show_picture(ref)

    def _show_picture(self, ref: str) -> None:
        """Show a cached atlas picture (the image panel replaces the text)."""
        pixmap = self._picture_pixmaps.get(ref)
        if pixmap is None:
            return
        self.image_viewer.show()
        self.map_toolbar.show()
        self.image_viewer.set_pixmap(pixmap, ref)
        css = document_css_for(self.settings)
        self.detail.setHtml(
            f"<style>{css}</style>"
            f'<div class="entry-title">{_html.escape(ref)}</div>'
        )
        self.detail.setVisible(self._legend_visible)
        self.detail.verticalScrollBar().setValue(0)

    def _show_page(self, page) -> None:
        mod = self._current_module()
        if mod is None:
            self.detail.setHtml(f'<p class="muted">{tr("lib.error")}</p>')
            return
        css = document_css_for(self.settings)
        parts = [f"<style>{css}</style>"]
        parts.append(f'<div class="entry-title">{_html.escape(page.title)}</div>')
        if page.book and mod.structure == "commentary":
            parts.append(
                f'<p class="muted"><a href="ref:'
                f'{_html.escape(page.title, quote=True)}">{tr("common.open")} →</a></p>'
            )
        body = link_references(to_rich(
            page.raw,
            hint=mod.stem,
            codepages=mod.codepages,
        ))
        is_maps = self._pictures
        has_img = False
        if is_maps:
            pixmap = mod.map_picture(page.ref)
            if not pixmap:
                # `.refx` atlases keep the picture as a base64 data URI in the
                # page text (the sanitizer already accepted it).
                pixmap = _embedded_picture(body)
            self.image_viewer.show()
            self.map_toolbar.show()
            if pixmap:
                from PySide6.QtCore import QByteArray

                img = QPixmap()
                if img.loadFromData(QByteArray(pixmap)):
                    has_img = True
                    self.image_viewer.set_pixmap(img, page.title)
            if not has_img:
                self.image_viewer.set_pixmap(QPixmap(), page.title)
                parts.append(f'<p class="muted">{tr("map.no_image")}</p>')
        else:
            self.image_viewer.hide()
            self.map_toolbar.hide()
            self.lbl_map_size.hide()
        if has_img:
            # The picture is in the map viewer; the detail shows only the
            # title and any text/legend that follows it.
            body = re.sub(r"<img\b[^>]*>", "", body)
        parts.append(body)
        self.detail.setHtml("".join(parts))
        # The map legend (Details text) can be hidden with its button.
        # If there is no image, the detail must still be shown to display the
        # warning instead of leaving the whole panel blank.
        if is_maps:
            self.detail.setVisible(self._legend_visible or not has_img)
        else:
            self.detail.setVisible(True)
        self.detail.verticalScrollBar().setValue(0)

    def _toggle_legend(self, checked: bool) -> None:
        """Hide or show the legend (Details text) of a map/illustration."""
        self._legend_visible = bool(checked)
        if self._pictures:
            self.detail.setVisible(self._legend_visible)

    def _on_image_size(self, text: str) -> None:
        """Show or hide the pixel size next to the Bible combo."""
        if self._pictures and text:
            self.lbl_map_size.setText(text)
            self.lbl_map_size.show()
        else:
            self.lbl_map_size.hide()

    def retranslate(self) -> None:
        self.title_label.setText(self.module_row.get("title") or "")
        self.sub_label.setText(self._subtitle())
        self.filter.setPlaceholderText(tr("lib.filter_placeholder"))
        self.filter.setToolTip(tr("lib.filter_help"))
        self._update_handle()
        if self._bible_lbl is not None:
            self._bible_lbl.setText(tr("workspace.bible") + ":")
        if self._bible_combo is not None:
            self._bible_combo.setToolTip(tr("workspace.bible_help"))
        current = self.list.currentItem()
        if current is not None:
            self._on_select(current, None)

    def reload_theme(self) -> None:
        """Reapply the style sheet without recreating the tab."""
        self.detail.document().setDefaultStyleSheet(
            document_css_for(self.ctx.settings)
        )
        current = self.list.currentItem()
        if current is not None:
            self._on_select(current, None)

    def _on_anchor(self, url) -> None:
        if url.scheme() == "ref":
            # Keep the scheme: `parse_any_reference` must parse a link strictly
            # instead of falling back to a loose prefix of a malformed href.
            self.open_reference.emit(url.toString())

    def set_open_targets(self, targets) -> None:
        """Workspaces offered by the reference menu of the entry view."""
        self.detail.set_open_targets(targets)

