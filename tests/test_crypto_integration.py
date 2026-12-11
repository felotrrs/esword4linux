"""PR5-A integration: module types, images, indexing/search and processes."""

from __future__ import annotations

import hashlib
import os
import sqlite3

import pytest

from esword4linux.config import Settings
from esword4linux.core.catalog import Catalog
from esword4linux.core.context import AppContext
from esword4linux.core.esword import native_crypto
from esword4linux.core.esword.crypto_policy import ENV_VAR
from esword4linux.core.esword.decrypt import (
    CryptoBackendError,
    backend_report,
    reset_for_tests,
)
from esword4linux.core.esword.module import EswordModule
from esword4linux.core.indexer import Indexer, _parallel_decrypt
from esword4linux.core.store import ContentStore

from crypto_support import (
    KEY,
    make_atlas,
    make_bible,
    make_commentary,
    make_dictionary,
    make_map,
    make_reference,
    wrap_sqliteplus,
)


def _mode(monkeypatch, mode: str) -> None:
    monkeypatch.setenv(ENV_VAR, mode)
    reset_for_tests()


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_module(path) -> dict:
    with EswordModule(path) as mod:
        return {
            "structure": mod.structure,
            "kind": mod.kind,
            "entries": [(ref, title) for ref, title in mod.list_entries(limit=100)],
            "pages": [(page.ref, page.title, page.raw) for page in mod.iter_pages()],
        }


def _atlas_read(path) -> dict:
    with EswordModule(path) as mod:
        ref = mod.list_entries(limit=10)[0][0]
        return {
            "prefix": _digest(mod.entry_picture(ref, full=False)),
            "full": _digest(mod.entry_picture(ref, full=True)),
        }


def _map_read(path) -> dict:
    with EswordModule(path) as mod:
        ref = mod.list_entries(limit=10)[0][0]
        page = mod.page_by_ref(ref)
        picture = mod.map_picture(ref)
        return {
            "text": page.raw if page is not None else None,
            "picture": _digest(picture),
        }


@pytest.mark.parametrize("backend", ["auto", "required"])
def test_all_module_types_are_equivalent(tmp_path, monkeypatch, backend):
    if backend != "off" and not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    modules = tmp_path / "modules"
    modules.mkdir()
    bible = make_bible(modules / "synth.bblx")
    commentary = make_commentary(modules / "synth.cmtx")
    dictionary = make_dictionary(modules / "synth.dctx")
    book = make_reference(modules / "synth.refx")
    atlas = make_atlas(modules / "synth-atlas.refx")
    maps = make_map(modules / "synth.mapx")

    _mode(monkeypatch, "off")
    baseline = {
        "bible": _read_module(bible),
        "commentary": _read_module(commentary),
        "dictionary": _read_module(dictionary),
        "book": _read_module(book),
        "atlas": _atlas_read(atlas),
        "maps": _map_read(maps),
    }
    off_report = backend_report()
    assert off_report["native_ops"] == 0
    assert off_report["intentional_python"] == {}
    assert off_report["route_python"]["atlas_prefix"] >= 1
    assert off_report["route_python"]["mapx_legend"] >= 1

    _mode(monkeypatch, backend)
    results = {
        "bible": _read_module(bible),
        "commentary": _read_module(commentary),
        "dictionary": _read_module(dictionary),
        "book": _read_module(book),
        "atlas": _atlas_read(atlas),
        "maps": _map_read(maps),
    }
    assert results == baseline
    report = backend_report()
    assert report["native_ops"] > 0, "the selected native path must actually run"
    assert report["route_native"]["atlas_prefix"] > 0
    assert report["route_native"]["mapx_legend"] > 0
    assert report["required_failures"] == 0
    if backend == "auto":
        assert report["fallback"] == {}


@pytest.mark.parametrize("backend", ["off", "auto", "required"])
def test_plain_modules_are_unaffected(tmp_path, monkeypatch, backend):
    modules = tmp_path / "modules"
    modules.mkdir()
    bible = make_bible(modules / "plain.bblx", encrypted=False)
    book = make_reference(modules / "plain.refx", encrypted=False)
    atlas = make_atlas(modules / "plain-atlas.refx", encrypted=False)

    _mode(monkeypatch, "off")
    baseline = {
        "bible": _read_module(bible),
        "book": _read_module(book),
        "atlas": _atlas_read(atlas),
    }
    _mode(monkeypatch, backend)
    assert {
        "bible": _read_module(bible),
        "book": _read_module(book),
        "atlas": _atlas_read(atlas),
    } == baseline
    report = backend_report()
    assert report["native_ops"] == 0
    assert report["python_ops"] == 0, "plain modules must not touch the dispatcher"


def test_index_and_search_are_logically_equal(tmp_path, monkeypatch):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    modules = tmp_path / "modules"
    modules.mkdir()
    make_bible(modules / "synth.bblx", count=12)
    make_dictionary(modules / "synth.dctx")

    def build(mode: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]]:
        _mode(monkeypatch, mode)
        settings = Settings(
            resources_dir=str(modules), cache_dir=str(tmp_path / f"cache-{mode}")
        )
        catalog = Catalog(settings.catalog_db)
        catalog.scan(modules)
        ctx = AppContext(settings)
        reports: dict[str, dict | None] = {}
        try:
            # Build, then rebuild from scratch: the logical index content must
            # not depend on the backend or on an already-populated cache.
            for _round in range(2):
                for row in ctx.catalog.modules():
                    if row["kind"] != "unknown":
                        ctx.indexer.index_module(row)
                        reports[row["rel_path"]] = ctx.indexer.last_decrypt_report
            pages = [
                (str(row["ref"]), str(row["body"]))
                for row in ctx.store.conn.execute(
                    "SELECT ref, body FROM page ORDER BY ref, body"
                )
            ]
            hits = [
                (hit.kind, hit.ref, hit.snippet)
                for hit in ctx.search.search("synthetic").hits
            ]
            report = reports["synth.bblx"]
        finally:
            ctx.close_all()
        # The index must still be readable after reopening the database.
        store = ContentStore(settings.content_db)
        try:
            reopened = [
                (str(row["ref"]), str(row["body"]))
                for row in store.conn.execute(
                    "SELECT ref, body FROM page ORDER BY ref, body"
                )
            ]
        finally:
            store.close()
        assert reopened == pages
        return pages, sorted(hits), report

    off_pages, off_hits, off_report = build("off")
    assert off_report["chunks"][0]["native_ops"] == 0
    assert off_report["chunks"][0]["python_ops"] > 0
    assert off_report["chunks"][0]["route_python"]["index"] > 0

    auto_pages, auto_hits, auto_report = build("auto")
    assert auto_pages == off_pages
    assert auto_hits == off_hits
    assert auto_report["chunks"][0]["native_ops"] > 0
    assert auto_report["chunks"][0]["route_native"]["index"] > 0

    required_pages, required_hits, required_report = build("required")
    assert required_pages == off_pages
    assert required_hits == off_hits
    assert required_report["chunks"][0]["native_ops"] > 0
    assert required_report["chunks"][0]["route_native"]["index"] > 0
    assert required_report["chunks"][0]["required_failures"] == 0


def test_index_built_with_auto_remains_readable_with_off(tmp_path, monkeypatch):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    modules = tmp_path / "modules"
    modules.mkdir()
    make_bible(modules / "synth.bblx", count=20)
    cache = tmp_path / "cache"
    settings = Settings(resources_dir=str(modules), cache_dir=str(cache))
    cache.mkdir(exist_ok=True)

    _mode(monkeypatch, "auto")
    catalog = Catalog(settings.catalog_db)
    catalog.scan(modules)
    ctx = AppContext(settings)
    try:
        for row in ctx.catalog.modules():
            if row["kind"] != "unknown":
                ctx.indexer.index_module(row)
        auto_hits = sorted(
            (hit.kind, hit.ref) for hit in ctx.search.search("synthetic").hits
        )
    finally:
        ctx.close_all()

    # Rollback is just a new process/policy: the same cache and index remain.
    _mode(monkeypatch, "off")
    ctx = AppContext(settings)
    try:
        off_hits = sorted(
            (hit.kind, hit.ref) for hit in ctx.search.search("synthetic").hits
        )
        assert off_hits == auto_hits
        row = ctx.catalog.by_rel_path("synth.bblx")
        page = ctx.module(row).bible_verse(1, 1, 1)
        assert page is not None and "synthetic verse 1" in page.raw
        report = backend_report()
        assert report["native_ops"] == 0
        assert report["python_ops"] > 0
    finally:
        ctx.close_all()


@pytest.fixture(scope="module")
def pool_blobs():
    return [wrap_sqliteplus(b"x") for _ in range(2001)]


@pytest.mark.parametrize("backend", ["off", "auto", "required"])
def test_process_pool_uses_an_independent_backend(monkeypatch, backend, pool_blobs):
    if backend != "off" and not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    _mode(monkeypatch, backend)
    blobs = pool_blobs
    texts, reports = _parallel_decrypt(blobs, KEY, workers=2)
    assert len(texts) == len(blobs)
    assert len(reports) == 2
    assert len({report["pid"] for report in reports}) == 2
    for report in reports:
        assert report["policy_mode"] == backend
    if backend == "off":
        assert all(report["native_ops"] == 0 for report in reports)
        assert all(report["python_ops"] > 0 for report in reports)
    else:
        assert all(report["native_ops"] > 0 for report in reports)
        assert all(report["required_failures"] == 0 for report in reports)


def test_pool_failure_recovers_sequentially(monkeypatch, pool_blobs):
    _mode(monkeypatch, "off")
    import esword4linux.core.indexer as indexer_module

    monkeypatch.setattr(
        indexer_module,
        "ProcessPoolExecutor",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("simulated pool failure")),
    )
    texts, reports = _parallel_decrypt(pool_blobs, KEY, workers=2)
    assert len(texts) == len(pool_blobs)
    assert len(reports) == 1
    assert reports[0]["pool_failure"] == "OSError"
    assert reports[0]["native_ops"] == 0
    assert reports[0]["python_ops"] > 0


def test_required_missing_backend_marks_the_index_failed(tmp_path, monkeypatch):
    path = make_bible(tmp_path / "synth.bblx", count=4)
    _mode(monkeypatch, "required")
    monkeypatch.setattr(
        native_crypto,
        "probe",
        lambda: native_crypto.ProbeResult(False, "missing", None, "test"),
    )
    settings = Settings(resources_dir=str(tmp_path), cache_dir=str(tmp_path / "cache"))
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(tmp_path)
    store = ContentStore(settings.content_db)
    indexer = Indexer(catalog, store)
    row = catalog.by_rel_path("synth.bblx")
    try:
        assert indexer.index_module(row) == 0
        failed = catalog.module(row["id"])
        assert failed["index_status"] == "failed"
        assert "native crypto backend" in (failed.get("index_error") or "")
        assert store.total_pages() == 0
    finally:
        catalog.close()
        store.close()


def test_required_missing_backend_is_explicit_in_special_routes(tmp_path, monkeypatch):
    atlas = make_atlas(tmp_path / "atlas.refx")
    maps = make_map(tmp_path / "maps.mapx")
    _mode(monkeypatch, "required")
    monkeypatch.setattr(
        native_crypto,
        "probe",
        lambda: native_crypto.ProbeResult(False, "missing", None, "test"),
    )
    with EswordModule(atlas) as mod:
        ref = mod.list_entries(limit=1)[0][0]
        with pytest.raises(CryptoBackendError):
            mod.entry_picture(ref, full=False)
    with EswordModule(maps) as mod:
        with pytest.raises(CryptoBackendError):
            mod.page_by_ref("Map 1")


def test_required_missing_backend_is_a_controlled_ui_error(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from esword4linux.i18n import tr
    from esword4linux.ui.library_view import LibraryView

    path = make_dictionary(tmp_path / "synth.dctx")
    _mode(monkeypatch, "required")
    monkeypatch.setattr(
        native_crypto,
        "probe",
        lambda: native_crypto.ProbeResult(False, "missing", None, "test"),
    )
    settings = Settings(resources_dir=str(tmp_path), cache_dir=str(tmp_path / "cache"))
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(tmp_path)
    ctx = AppContext(settings)
    row = ctx.catalog.modules()[0]
    app = QApplication.instance() or QApplication([])
    view = LibraryView(ctx, row)
    view.resize(900, 600)
    view.show()
    app.processEvents()
    view.list.setCurrentRow(0)
    app.processEvents()
    text = view.detail.toPlainText()
    assert tr("error.backend_required") in text
    assert "Traceback" not in text
    view.close()
    ctx.close_all()
