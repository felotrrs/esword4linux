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
    raise_eof_error_in_child,
    raise_os_error_in_child,
    raise_programming_error,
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
        ContentStore(settings.content_db).close()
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
    ContentStore(settings.content_db).close()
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


@pytest.fixture(scope="module")
def distinct_pool_blobs():
    return [wrap_sqliteplus(f"record {i}".encode()) for i in range(2001)]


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
        assert report["pool_context"] == "spawn"
        assert "pool_failures" not in report
    if backend == "off":
        assert all(report["native_ops"] == 0 for report in reports)
        assert all(report["python_ops"] > 0 for report in reports)
    else:
        assert all(report["native_ops"] > 0 for report in reports)
        assert all(report["required_failures"] == 0 for report in reports)


def test_process_pool_preserves_order_and_content(monkeypatch, distinct_pool_blobs):
    _mode(monkeypatch, "off")
    texts, reports = _parallel_decrypt(distinct_pool_blobs, KEY, workers=2)
    assert texts == [f"record {i}" for i in range(2001)]
    assert len(reports) == 2
    assert all(report["pool_context"] == "spawn" for report in reports)


def test_pool_contexts_never_use_fork():
    import esword4linux.core.indexer as indexer_module

    methods = [context.get_start_method() for context in indexer_module._pool_contexts()]
    assert "spawn" in methods
    assert "fork" not in methods


def test_spawn_workers_resolve_policy_independently_of_parent_cache(
    monkeypatch, pool_blobs
):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    monkeypatch.setenv(ENV_VAR, "auto")
    reset_for_tests()
    assert backend_report()["policy_mode"] == "auto"
    monkeypatch.setenv(ENV_VAR, "required")
    # No reset here: the parent keeps its cached 'auto' resolution, while a
    # clean spawn worker must resolve the environment's 'required'.
    assert backend_report()["policy_mode"] == "auto"
    texts, reports = _parallel_decrypt(pool_blobs, KEY, workers=2)
    assert len(texts) == len(pool_blobs)
    assert len(reports) == 2
    for report in reports:
        assert report["policy_requested"] == "required"
        assert report["policy_mode"] == "required"
        assert report["native_ops"] > 0
        assert report["required_failures"] == 0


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
    failures = reports[0]["pool_failure"].split(",")
    assert failures and all(entry.endswith(":OSError") for entry in failures), failures
    assert reports[0]["pool_failures"] == failures
    assert reports[0]["pool_context"] == "sequential"
    assert reports[0]["native_ops"] == 0
    assert reports[0]["python_ops"] > 0


def test_pool_failure_on_spawn_records_diagnosis_when_fallback_succeeds(
    monkeypatch, pool_blobs, caplog
):
    import esword4linux.core.indexer as indexer_module

    contexts = indexer_module._pool_contexts()
    if len(contexts) < 2:
        pytest.skip("only one clean multiprocessing start method is available")
    _mode(monkeypatch, "off")
    real_run = indexer_module._run_pool

    def flaky_run(chunks, key, workers, context):
        if context.get_start_method() == "spawn":
            raise OSError("simulated spawn infrastructure failure")
        return real_run(chunks, key, workers, context)

    monkeypatch.setattr(indexer_module, "_run_pool", flaky_run)
    with caplog.at_level("WARNING"):
        texts, reports = _parallel_decrypt(pool_blobs, KEY, workers=2)
    assert len(texts) == len(pool_blobs)
    assert len(reports) == 2
    for report in reports:
        assert report["pool_context"] == contexts[1].get_start_method()
        assert report["pool_failures"] == ["spawn:OSError"]
        assert report["policy_mode"] == "off"
        assert report["python_ops"] > 0
    assert "spawn start method failed" in caplog.text
    assert "simulated spawn infrastructure failure" in caplog.text


def test_pool_programming_error_is_not_retried(monkeypatch):
    import esword4linux.core.indexer as indexer_module

    _mode(monkeypatch, "off")
    calls: list[str] = []
    real_run = indexer_module._run_pool

    def counting_run(chunks, key, workers, context):
        calls.append(context.get_start_method())
        return real_run(chunks, key, workers, context)

    monkeypatch.setattr(indexer_module, "_decrypt_chunk", raise_programming_error)
    monkeypatch.setattr(indexer_module, "_run_pool", counting_run)
    with pytest.raises(TypeError, match="synthetic worker programming error"):
        _parallel_decrypt([b"x"] * 2001, KEY, workers=2)
    assert calls == ["spawn"]


@pytest.mark.parametrize(
    ("worker", "expected"),
    [
        (raise_os_error_in_child, OSError),
        (raise_eof_error_in_child, EOFError),
    ],
)
def test_worker_oserror_or_eoferror_is_not_a_pool_failure(
    monkeypatch, worker, expected
):
    import esword4linux.core.indexer as indexer_module

    _mode(monkeypatch, "off")
    monkeypatch.setenv("ESWORD_TEST_PARENT_PID", str(os.getpid()))
    calls: list[str] = []
    real_run = indexer_module._run_pool

    def counting_run(chunks, key, workers, context):
        calls.append(context.get_start_method())
        return real_run(chunks, key, workers, context)

    monkeypatch.setattr(indexer_module, "_decrypt_chunk", worker)
    monkeypatch.setattr(indexer_module, "_run_pool", counting_run)
    with pytest.raises(expected, match="synthetic worker"):
        _parallel_decrypt([b"x"] * 2001, KEY, workers=2)
    assert calls == ["spawn"]


@pytest.mark.parametrize(
    "fault, expected_reason",
    [("missing", "missing"), ("operation_failed", "operation_failed")],
)
def test_required_native_failure_in_spawn_workers_never_uses_python(
    tmp_path, fault, expected_reason
):
    import json
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    site = tmp_path / "sitecustomize.py"
    site.write_text(
        "import os\n"
        "_fault = os.environ.get('ESWORD_TEST_CRYPTO_FAULT')\n"
        "if _fault:\n"
        "    from esword4linux.core.esword import native_crypto\n"
        "    if _fault == 'missing':\n"
        "        native_crypto.probe = lambda: native_crypto.ProbeResult(\n"
        "            False, 'missing', None, 'simulated missing backend')\n"
        "    elif _fault == 'operation_failed':\n"
        "        native_crypto.probe = lambda: native_crypto.ProbeResult(\n"
        "            True, 'ready', 'test', '')\n"
        "        def _fail(_blob, _key):\n"
        "            raise native_crypto.NativeCryptoOperationError('simulated')\n"
        "        native_crypto.decrypt_blocks_strict = _fail\n"
        "    def _forbid_python(*_args, **_kwargs):\n"
        "        raise AssertionError('required mode called Python decryption')\n"
        "    native_crypto.decrypt_blocks_python = _forbid_python\n",
        encoding="utf-8",
    )
    script = tmp_path / "probe.py"
    script.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "import esword4linux\n"
        "from crypto_support import KEY, wrap_sqliteplus\n"
        "from esword4linux.core.esword.decrypt import CryptoBackendError\n"
        "from esword4linux.core.indexer import _parallel_decrypt\n"
        "\n"
        "def main():\n"
        "    blob = wrap_sqliteplus(b'pool child payload')\n"
        "    try:\n"
        "        _parallel_decrypt([blob] * 2001, KEY, workers=2)\n"
        "    except CryptoBackendError as exc:\n"
        "        result = {'error': type(exc).__name__, 'reason': exc.reason,\n"
        "                  'policy': exc.policy, 'module': esword4linux.__file__}\n"
        "    else:\n"
        "        result = {'unexpected_success': True}\n"
        "    print(json.dumps(result))\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["ESWORD4LINUX_NATIVE_CRYPTO"] = "required"
    env["ESWORD_TEST_CRYPTO_FAULT"] = fault
    env["PYTHONPATH"] = os.pathsep.join(
        [str(tmp_path), str(root / "src"), str(root / "tests")]
    )
    result = subprocess.run(
        [sys.executable, "-B", str(script)],
        cwd=tmp_path, env=env, text=True, capture_output=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload["error"] == "CryptoBackendError"
    assert payload["reason"] == expected_reason
    assert payload["policy"] == "required"
    assert Path(payload["module"]).is_relative_to(root / "src")


def test_required_missing_backend_marks_the_index_failed(tmp_path, monkeypatch):
    modules = tmp_path / "modules"
    modules.mkdir()
    path = make_bible(modules / "synth.bblx", count=4)
    _mode(monkeypatch, "required")
    monkeypatch.setattr(
        native_crypto,
        "probe",
        lambda: native_crypto.ProbeResult(False, "missing", None, "test"),
    )
    settings = Settings(resources_dir=str(modules), cache_dir=str(tmp_path / "cache"))
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(modules)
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

    modules = tmp_path / "modules"
    modules.mkdir()
    path = make_dictionary(modules / "synth.dctx")
    _mode(monkeypatch, "required")
    monkeypatch.setattr(
        native_crypto,
        "probe",
        lambda: native_crypto.ProbeResult(False, "missing", None, "test"),
    )
    settings = Settings(resources_dir=str(modules), cache_dir=str(tmp_path / "cache"))
    settings.cache_dir = str(tmp_path / "cache")
    (tmp_path / "cache").mkdir(exist_ok=True)
    catalog = Catalog(settings.catalog_db)
    catalog.scan(modules)
    ContentStore(settings.content_db).close()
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
