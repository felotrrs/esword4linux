#!/usr/bin/env python3
"""Opt-in startup diagnosis for esword4linux.

This tool launches one real MainWindow with the configured profile and writes
phase timings and counters as JSON.  It is not used by the application and is
disabled unless the owner invokes it explicitly.  It never records module
text, keys or private content.

Recommended use with an exclusive TEST session and a copied cache:

    SESSION=/tmp/esw-session
    mkdir -m 700 "$SESSION"
    eval "$(.venv/bin/python tools/test_session.py \
      --root "$SESSION" --adopt-existing)"
    mkdir -p "$XDG_CONFIG_HOME/esword4linux-test" \
      "$XDG_CACHE_HOME/esword4linux-test"
    cp -a ~/.config/esword4linux/settings.json \
      "$XDG_CONFIG_HOME/esword4linux-test/settings.json"
    cp -a ~/.cache/esword4linux/. "$XDG_CACHE_HOME/esword4linux-test/"
    # Edit the copied settings.json so cache_dir points at the copied cache.
    .venv/bin/python tools/startup_diagnose.py \
      --cache-dir "$XDG_CACHE_HOME/esword4linux-test" \
      --out /tmp/esw-startup.json

The tool requires the TEST session and refuses a cache outside its authorized
root or the real PROD cache. Run it several times, alternating cold/warm cache
copies, and share only the JSON. The normal application path still runs, and
the window is closed through the safe worker shutdown before the report is
written.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

STARTED = time.perf_counter()


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--cache-dir", type=Path, required=True,
        help="copied cache directory (never the real ~/.cache/esword4linux)",
    )
    parser.add_argument(
        "--resources-dir", type=Path,
        help="override the modules folder from the copied profile",
    )
    parser.add_argument(
        "--timeout", type=float, default=120.0,
        help="maximum seconds waiting for the bootstrap worker",
    )
    args = parser.parse_args()

    reply: dict = {"phases": {}, "counters": {}}
    t = time.perf_counter()
    from esword4linux.config import ConfigError, Settings, current_context

    def fail(message: str) -> int:
        reply["error"] = message
        args.out.write_text(json.dumps(reply, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(reply, indent=2))
        return 2

    try:
        context = current_context()
    except ConfigError as exc:
        return fail(str(exc))
    if context.profile != "test":
        return fail(
            "startup_diagnose requires an exclusive TEST session; use "
            "tools/test_session.py and export its environment"
        )
    if context.session_root is None:
        return fail("startup_diagnose requires a TEST session root")
    real_cache = (Path.home() / ".cache" / "esword4linux").resolve()
    cache_arg = args.cache_dir.expanduser().resolve()
    session_root = Path(context.session_root).resolve()
    if cache_arg != session_root and session_root not in cache_arg.parents:
        return fail(
            "the cache directory must be inside the TEST session root "
            f"{session_root}"
        )
    if cache_arg == real_cache or real_cache in cache_arg.parents:
        return fail("refusing the real cache; use a copied cache directory")
    try:
        settings = Settings.load()
    except ConfigError as exc:
        return fail(str(exc))
    settings.cache_dir = str(cache_arg)
    if args.resources_dir is not None:
        settings.resources_dir = str(args.resources_dir)
    reply["phases"]["settings_ms"] = _ms(t)
    if not settings.has_resources:
        reply["error"] = "no modules folder configured"
        args.out.write_text(json.dumps(reply, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(reply, indent=2))
        return 2
    t = time.perf_counter()
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    reply["phases"]["qt_ms"] = _ms(t)

    from esword4linux.core.catalog import Catalog
    from esword4linux.core.context import AppContext
    from esword4linux.ui.main_window import MainWindow

    # ── counters ─────────────────────────────────────────────────────────
    counters = {
        "module_opens": 0,
        "module_evictions": 0,
        "workspaces": 0,
        "restored_workspaces": 0,
        "library_loads": 0,
        "bible_loads": 0,
        "strong_probes": 0,
        "catalog_scans": 0,
    }
    phase_totals: dict[str, float] = {}

    def add_phase(name: str, seconds: float) -> None:
        phase_totals[name] = phase_totals.get(name, 0.0) + seconds * 1000

    # `_start_scan()` creates a fresh Catalog inside the worker, so the scan
    # wrapper must be on the class, not on the context instance.
    original_scan_class = Catalog.scan

    def timed_scan_class(self, *a, **kw):
        counters["catalog_scans"] += 1
        t0 = time.perf_counter()
        try:
            return original_scan_class(self, *a, **kw)
        finally:
            add_phase("catalog_scan", time.perf_counter() - t0)

    Catalog.scan = timed_scan_class

    # ── AppContext / catalog instrumentation ─────────────────────────────
    t = time.perf_counter()
    ctx = AppContext(settings)
    reply["phases"]["context_ms"] = _ms(t)

    original_module = ctx.module

    def timed_module(module):
        before = set(ctx._open)
        t0 = time.perf_counter()
        result = original_module(module)
        add_phase("module_open", time.perf_counter() - t0)
        after = set(ctx._open)
        if after - before:
            counters["module_opens"] += len(after - before)
        if before - after:
            counters["module_evictions"] += len(before - after)
        return result

    ctx.module = timed_module

    # ── MainWindow / workspace instrumentation ───────────────────────────
    original_restore = MainWindow._restore_state
    original_add = MainWindow._add_workspace
    original_bootstrap = MainWindow._bootstrap
    original_ensure = MainWindow._ensure_workspace_resource
    original_reload = MainWindow._reload_workspaces

    def timed_restore(self):
        counters["restored_workspaces"] = len(getattr(self.settings, "workspaces", []) or [])
        t0 = time.perf_counter()
        try:
            return original_restore(self)
        finally:
            add_phase("restore_state", time.perf_counter() - t0)
            counters["workspaces"] = len(self._workspaces)

    def timed_add(self, *a, **kw):
        t0 = time.perf_counter()
        try:
            return original_add(self, *a, **kw)
        finally:
            add_phase("add_workspace", time.perf_counter() - t0)
            counters["workspaces"] = len(self._workspaces)

    def timed_bootstrap(self):
        t0 = time.perf_counter()
        try:
            return original_bootstrap(self)
        finally:
            add_phase("bootstrap", time.perf_counter() - t0)

    def timed_ensure(self):
        t0 = time.perf_counter()
        try:
            return original_ensure(self)
        finally:
            add_phase("ensure_resource", time.perf_counter() - t0)

    def timed_reload(self):
        t0 = time.perf_counter()
        try:
            return original_reload(self)
        finally:
            add_phase("reload_workspaces", time.perf_counter() - t0)

    MainWindow._restore_state = timed_restore
    MainWindow._add_workspace = timed_add
    MainWindow._bootstrap = timed_bootstrap
    MainWindow._ensure_workspace_resource = timed_ensure
    MainWindow._reload_workspaces = timed_reload

    from esword4linux.ui.workspace import Workspace
    from esword4linux.ui.bible_view import BiblePane
    from esword4linux.ui.library_view import LibraryView
    from esword4linux.core.strong import StrongIndex

    original_apply = Workspace.apply_state
    original_ws_reload = Workspace.reload_modules
    original_bible_load = BiblePane.load_module
    original_bible_reload = BiblePane.reload_modules
    original_library_load = LibraryView._load_entries
    original_strong_candidates = StrongIndex.candidates

    def timed_apply(self, data):
        t0 = time.perf_counter()
        try:
            return original_apply(self, data)
        finally:
            add_phase("workspace_apply_state", time.perf_counter() - t0)

    def timed_ws_reload(self):
        t0 = time.perf_counter()
        try:
            return original_ws_reload(self)
        finally:
            add_phase("workspace_reload_modules", time.perf_counter() - t0)

    def timed_bible_load(self, row):
        counters["bible_loads"] += 1
        t0 = time.perf_counter()
        try:
            return original_bible_load(self, row)
        finally:
            add_phase("bible_load_module", time.perf_counter() - t0)

    def timed_bible_reload(self):
        t0 = time.perf_counter()
        try:
            return original_bible_reload(self)
        finally:
            add_phase("bible_reload_modules", time.perf_counter() - t0)

    def timed_library_load(self, *a, **kw):
        counters["library_loads"] += 1
        t0 = time.perf_counter()
        try:
            return original_library_load(self, *a, **kw)
        finally:
            add_phase("library_load_entries", time.perf_counter() - t0)

    def timed_strong_candidates(self, *a, **kw):
        counters["strong_probes"] += 1
        t0 = time.perf_counter()
        try:
            return original_strong_candidates(self, *a, **kw)
        finally:
            add_phase("strong_candidates", time.perf_counter() - t0)

    Workspace.apply_state = timed_apply
    Workspace.reload_modules = timed_ws_reload
    BiblePane.load_module = timed_bible_load
    BiblePane.reload_modules = timed_bible_reload
    LibraryView._load_entries = timed_library_load
    StrongIndex.candidates = timed_strong_candidates

    t = time.perf_counter()
    window = MainWindow(ctx)
    reply["phases"]["window_ms"] = _ms(t)
    counters["workspaces"] = len(window._workspaces)

    t = time.perf_counter()
    window.show()
    app.processEvents()
    reply["phases"]["show_ms"] = _ms(t)
    reply["phases"]["first_visible_ms"] = round(
        (time.perf_counter() - STARTED) * 1000, 1
    )

    t = time.perf_counter()
    window._bootstrap()
    t_bootstrap = t
    deadline = time.monotonic() + args.timeout
    while getattr(window, "_worker", None) is not None and window._worker.isRunning():
        app.processEvents()
        if time.monotonic() > deadline:
            reply["bootstrap_timeout"] = True
            break
        time.sleep(0.01)
    app.processEvents()
    reply["phases"]["bootstrap_total_ms"] = _ms(t_bootstrap)
    reply["phases"]["bootstrap_complete_ms"] = round(
        (time.perf_counter() - STARTED) * 1000, 1
    )
    reply["phases"]["initialization_ms"] = reply["phases"]["bootstrap_complete_ms"]

    reply["counters"] = {
        **counters,
        "open_modules": len(ctx._open),
        "visible": bool(window.isVisible()),
        "phase_totals_ms": {
            key: round(value, 1) for key, value in sorted(phase_totals.items())
        },
    }

    # Close through MainWindow.closeEvent so foreground/auxiliary workers get
    # the normal safe shutdown.  The profile/cache are copies by construction.
    t = time.perf_counter()
    try:
        window.close()
        app.processEvents()
        closed = True
    except Exception as exc:  # noqa: BLE001 - report only the type, no paths
        closed = False
        reply["close_error"] = type(exc).__name__
    reply["phases"]["close_ms"] = _ms(t)
    reply["closed"] = closed

    reply["phases"]["total_process_ms"] = round((time.perf_counter() - STARTED) * 1000, 1)

    # Backend evidence only: counters, policy and PIDs.  It never includes
    # keys, payloads, module names, private paths or decrypted text.
    try:
        from esword4linux.core.esword.decrypt import backend_report

        reply["crypto"] = backend_report()
    except Exception as exc:  # noqa: BLE001 - diagnostics must not break startup
        reply["crypto"] = {"error": type(exc).__name__}

    # Nested phase totals can overlap; only the cumulative values above are
    # end-to-end timings.
    text = json.dumps(reply, indent=2, sort_keys=True) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
