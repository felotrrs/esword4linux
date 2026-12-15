"""Indexer: e-Sword module → flat pages → FTS5.

Indexing is **on demand per category**. Reading a Bible or an entry never
depends on the index: the viewer queries the module directly and decrypts only
the records it displays. The index exists solely for searching.

Encrypted modules (SQLitePlus/Twofish) are the only real cost; for Bibles they
are decrypted in parallel with a process pool.
"""

from __future__ import annotations

import functools
import logging
import math
import multiprocessing
import os
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from .catalog import KIND_ORDER, Catalog
from .esword.module import EswordModule
from .identity import FileChangedDuringRead, FileSnapshot, new_uid, sha256_file
from .store import ContentStore
from .text import to_plain

_LOG = logging.getLogger(__name__)

#: Start methods that create workers from a clean interpreter. ``fork`` is
#: deliberately excluded: the child inherits the parent's already-resolved
#: crypto policy (``crypto_policy._after_fork`` keeps the cached value) and
#: native process state, so it cannot guarantee that a ``required`` worker
#: resolves the policy and backend independently. ``forkserver`` is clean
#: (its server is started with spawn and preloads no application modules) and
#: remains available as a fallback.
_POOL_START_METHODS = ("spawn", "forkserver")
#: Only failures of the pool infrastructure trigger another start method or
#: the sequential fallback. Worker errors (including CryptoBackendError and
#: programming errors) must propagate unchanged.
_POOL_INFRASTRUCTURE_ERRORS = (BrokenProcessPool, OSError, EOFError)


# ── decryption worker (module level: must be picklable) ──────────────────
def _decrypt_chunk(args: tuple[list[bytes], str]) -> tuple[list[str], dict]:
    """Decrypt one chunk and report the backend actually used in this process.

    The import happens inside the worker so a forked process resolves the
    policy and initialises its own native state; handles are never inherited
    from the parent pool.  Content errors keep the historical behaviour (an
    empty string for that record).  A backend failure is never swallowed: it
    must reach `Indexer.index_module`, which records the module as failed.
    """
    from .esword.decrypt import CryptoBackendError, backend_report, decrypt_payload

    blobs, key = args
    out: list[str] = []
    for blob in blobs:
        try:
            out.append(
                decrypt_payload(
                    bytes(blob), key, route="index"
                ).decode("utf-8", "replace")
            )
        except CryptoBackendError:
            raise
        except Exception:
            out.append("")
    return out, backend_report()


def _pool_contexts() -> list[multiprocessing.context.BaseContext]:
    """Start methods to try, in order, from a clean worker interpreter."""
    methods = multiprocessing.get_all_start_methods()
    return [
        multiprocessing.get_context(name)
        for name in _POOL_START_METHODS
        if name in methods
    ]


class _WorkerError(Exception):
    """Mark an exception raised by the worker job, not by the pool itself."""

    def __init__(self, error: BaseException):
        self.error = error
        super().__init__(f"{type(error).__name__}: {error}")

    def __reduce__(self):
        return (type(self), (self.error,))


def _run_worker(fn, args):
    """Run one worker job and tag its own exceptions for the parent."""
    try:
        return fn(args)
    except Exception as exc:
        raise _WorkerError(exc) from exc


def _run_pool(chunks: list, key: str, workers: int, context) -> list:
    """Decrypt the chunks in a process pool using one start method."""
    worker = functools.partial(_run_worker, _decrypt_chunk)
    with ProcessPoolExecutor(
        max_workers=min(workers, len(chunks)), mp_context=context
    ) as ex:
        return list(ex.map(worker, [(c, key) for c in chunks]))


def _parallel_decrypt(
    blobs: list, key: str, workers: int | None = None
) -> tuple[list[str], list[dict]]:
    """Decrypt blobs in parallel preserving order.

    Returns ``(texts, worker_reports)``.  Workers are started from a clean
    interpreter (``spawn`` first, ``forkserver`` as a clean fallback) so each
    one resolves the crypto policy and native backend on its own.  Only a pool
    infrastructure failure moves to the next start method; if none works the
    work is done sequentially and the failure is recorded in the report.
    ``CryptoBackendError`` and programming errors propagate immediately, so a
    failed worker is never retried or hidden behind the Python backend.
    """
    from .esword.decrypt import CryptoBackendError

    if not blobs:
        return [], []
    workers = workers or max(1, min(16, (os.cpu_count() or 4) - 1))
    if workers <= 1 or len(blobs) < 2000:
        texts, report = _decrypt_chunk((blobs, key))
        return texts, [report]
    size = math.ceil(len(blobs) / workers)
    chunks = [blobs[i:i + size] for i in range(0, len(blobs), size)]
    failures: list[str] = []
    for context in _pool_contexts():
        method = context.get_start_method()
        try:
            results = _run_pool(chunks, key, workers, context)
        except _WorkerError as exc:
            raise exc.error
        except CryptoBackendError:
            raise
        except _POOL_INFRASTRUCTURE_ERRORS as exc:
            failure = f"{method}:{type(exc).__name__}"
            failures.append(failure)
            _LOG.warning(
                "parallel decryption with the %s start method failed (%s); "
                "trying the next start method", method, exc,
            )
            continue
        texts = [text for chunk, _report in results for text in chunk]
        reports = []
        for _chunk, report in results:
            report = dict(report)
            report["pool_context"] = method
            if failures:
                report["pool_failures"] = list(failures)
            reports.append(report)
        return texts, reports
    # No start method could run the pool: one sequential run, recorded.
    texts, report = _decrypt_chunk((blobs, key))
    report = dict(report)
    report["pool_context"] = "sequential"
    report["pool_failures"] = list(failures)
    report["pool_failure"] = ",".join(failures) or "unavailable"
    _LOG.warning(
        "parallel decryption unavailable (%s); decrypted sequentially",
        report["pool_failure"],
    )
    return texts, [report]


def _page_dict(page, plain: str | None = None, hint: str = "", codepages=None) -> dict:
    return {
        "ref": page.ref,
        "title": page.title,
        "body": plain if plain is not None else to_plain(page.raw, hint=hint, codepages=codepages),
        "book": page.book,
        "chapter": page.chapter,
        "verse": page.verse,
        "ord": page.order,
    }


class Indexer:
    def __init__(self, catalog: Catalog, store: ContentStore):
        self.catalog = catalog
        self.store = store
        # A shared LibraryDB is required for the catalog + pages transaction.
        # Tests and tools that built both facades from the same path are
        # attached to the catalog's connection here.
        if self.store.library is not self.catalog.library:
            self.store.attach(self.catalog.library)
        #: Backend evidence for the last encrypted-Bible pool run.  It holds
        #: only counters/PIDs, never text, keys or module paths.
        self.last_decrypt_report: dict | None = None

    # ── one module ───────────────────────────────────────────────────────
    def index_module(self, module: dict, progress=None) -> int:
        with self.catalog.library.writer_lock():
            return self._index_module_locked(module, progress)

    def _index_module_locked(self, module: dict, progress=None) -> int:
        module_id = module["id"]
        path = Path(module["path"])
        self.last_decrypt_report = None
        self.catalog.set_status(module_id, "indexing")
        started = time.time()
        try:
            snapshot = FileSnapshot.capture(path)
            with EswordModule(path) as mod:
                if mod.kind == "unknown":
                    self.catalog.set_status(module_id, "skipped", "no content type")
                    return 0
                if mod.kind == "bible" and mod.encrypted:
                    pages = self._bible_pages_parallel(mod, progress)
                else:
                    pages = self._pages_sequential(mod, progress)
                kind = mod_kind_of(module)

            # Detect a file changed during extraction/hash before replacing
            # the previous index.
            revision = sha256_file(path, snapshot)
            snapshot.assert_unchanged(path)
            uid = module.get("uid") or new_uid()
            with self.catalog.library.transaction():
                n = self.store.replace_module(
                    module_id,
                    kind,
                    pages,
                    module_uid=uid,
                    revision_hash=revision,
                    rel_path_snapshot=module.get("rel_path"),
                    title_snapshot=module.get("title"),
                )
                self.catalog.set_status(
                    module_id, "ready", None, entries=n,
                    revision_hash=revision, availability="available",
                )
            if mod.warnings:
                self.catalog.set_meta(
                    f"warnings:{module_id}",
                    f"{len(mod.warnings)} records skipped: {mod.warnings[0]}",
                )
            return n
        except FileChangedDuringRead as exc:
            self.catalog.set_status(
                module_id, "stale", f"module changed during indexing: {exc}"
            )
            return 0
        except Exception as exc:  # noqa: BLE001 — reported in the UI
            self.catalog.set_status(module_id, "failed", str(exc)[:400])
            return 0
        finally:
            _ = time.time() - started

    def _pages_sequential(self, mod: EswordModule, progress=None) -> list[dict]:
        out: list[dict] = []
        total = 0
        previous_route = getattr(mod, "_crypto_route", "full")
        mod._crypto_route = "index"
        try:
            for i, page in enumerate(mod.iter_pages(), 1):
                out.append(_page_dict(page, hint=mod.stem, codepages=mod.codepages))
                if progress and i % 500 == 0:
                    progress(i, 0, page.title)
        finally:
            mod._crypto_route = previous_route
        return out

    def _bible_pages_parallel(self, mod: EswordModule, progress=None) -> list[dict]:
        if progress:
            progress(0, 1, "decrypting…")
        rows = list(mod.conn.execute(
            "SELECT Book, Chapter, Verse, Scripture FROM Bible ORDER BY Book, Chapter, Verse"
        ))
        from .books import book_name

        blobs = [r["Scripture"] for r in rows]
        texts, reports = _parallel_decrypt(blobs, str(mod.crypt_key))
        self.last_decrypt_report = {
            "workers": len(reports),
            "pool": len(reports) > 1,
            "chunks": reports,
        }
        if progress:
            progress(1, 1, "indexing…")
        out = []
        for row, raw in zip(rows, texts):
            b, c, v = row["Book"], row["Chapter"], row["Verse"]
            out.append({
                "ref": f"{b}:{c}:{v}",
                "title": f"{book_name(b)} {c}:{v}",
                "body": to_plain(raw, hint=mod.stem, codepages=mod.codepages),
                "book": b, "chapter": c, "verse": v,
                "ord": b * 1_000_000 + c * 1_000 + v,
            })
        if not any(out):
            # encrypted module with a different key: no content is invented
            raise RuntimeError("empty decryption (wrong SQLitePlus key?)")
        return out

    # ── categories ───────────────────────────────────────────────────────
    def index_kind(self, kind: str, progress=None) -> dict:
        mods = self.catalog.modules(kind=kind)
        result = {"kind": kind, "total": len(mods), "indexed": 0, "pages": 0,
                  "failed": 0, "errors": []}
        for i, mod in enumerate(mods, 1):
            if progress:
                progress(i, len(mods), mod["title"][:60])
            if mod["kind"] == "unknown":
                continue
            n = self.index_module(mod, progress=None)
            if n:
                result["indexed"] += 1
                result["pages"] += n
            else:
                result["failed"] += 1
                result["errors"].append(mod["rel_path"])
        return result

    def index_paths(self, rel_paths: list[str], progress=None) -> dict:
        mods = [m for p in rel_paths if (m := self.catalog.by_rel_path(p))]
        result = {"total": len(mods), "indexed": 0, "pages": 0, "failed": 0, "errors": []}
        for i, mod in enumerate(mods, 1):
            if progress:
                progress(i, len(mods), mod["title"][:60])
            n = self.index_module(mod)
            if n:
                result["indexed"] += 1
                result["pages"] += n
            else:
                result["failed"] += 1
                result["errors"].append(mod["rel_path"])
        return result

    def index_all(self, progress=None) -> dict:
        return self.index_kind_list(KIND_ORDER, progress)

    def index_kind_list(self, kinds: list[str], progress=None) -> dict:
        mods = [m for k in kinds for m in self.catalog.modules(kind=k)]
        result = {"total": len(mods), "indexed": 0, "pages": 0, "failed": 0, "errors": []}
        for i, mod in enumerate(mods, 1):
            if progress:
                progress(i, len(mods), mod["title"][:60])
            n = self.index_module(mod)
            if n:
                result["indexed"] += 1
                result["pages"] += n
            else:
                result["failed"] += 1
                result["errors"].append(mod["rel_path"])
        return result

    # ── status ───────────────────────────────────────────────────────────
    def pending_modules(self) -> list[dict]:
        return [
            m for m in self.catalog.modules()
            if m["index_status"] in ("pending", "failed") and m["kind"] != "unknown"
        ]

    def is_ready(self, module_id: int) -> bool:
        mod = self.catalog.module(module_id)
        return bool(mod and mod["index_status"] == "ready")


def mod_kind_of(module: dict) -> str:
    return module.get("kind") or "unknown"
