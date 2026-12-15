"""Shared application context (one library database and open modules)."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

from .catalog import Catalog
from .esword.module import EswordModule
from .indexer import Indexer
from .library import LibraryDB
from .refresolver import RefResolver
from .search import SearchEngine
from .store import ContentStore
from .strong import StrongIndex


class AppContext:
    MAX_OPEN_MODULES = 12

    def __init__(self, settings, *, preflight: bool = True):
        self.settings = settings
        self.library = LibraryDB(
            settings.library_db, create=preflight
        )
        self.catalog = Catalog(self.library)
        self.store = ContentStore(self.library)
        self.indexer = Indexer(self.catalog, self.store)
        self.search = SearchEngine(self.catalog, self.store)
        self.strong = StrongIndex(self)
        self.refs = RefResolver(self)
        self._open: "OrderedDict[int, EswordModule]" = OrderedDict()
        # Set by `MainWindow`: runs a slow call on a background thread that
        # opens its own module (see `ui/tasks.py:Worker`).
        self.run_auxiliary = None

    # ── modules ──────────────────────────────────────────────────────────
    def module(self, module: int | dict) -> EswordModule | None:
        row = module if isinstance(module, dict) else self.catalog.module(module)
        if not row:
            return None
        mid = row["id"]
        mod = self._open.get(mid)
        if mod is not None:
            self._open.move_to_end(mid)
            return mod
        try:
            mod = EswordModule(row["path"])
        except Exception:
            return None
        self._open[mid] = mod
        while len(self._open) > self.MAX_OPEN_MODULES:
            _, old = self._open.popitem(last=False)
            old.close()
        return mod

    def close_all(self) -> None:
        for mod in self._open.values():
            mod.close()
        self._open.clear()
        self.catalog.close()
        self.store.close()
        self.library.close()

    # ── convenience ──────────────────────────────────────────────────────
    def bibles(self) -> list[dict]:
        return self.catalog.modules(kind="bible")

    def commentaries(self) -> list[dict]:
        return self.catalog.modules(kind="commentary")

    def settings_path(self) -> Path:
        return Path(self.library.path).parent
