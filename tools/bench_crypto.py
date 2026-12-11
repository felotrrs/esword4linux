#!/usr/bin/env python3
"""Benchmark the vendored and native Twofish paths under one policy.

The tool is intentionally opt-in and uses only synthetic modules.  It writes
timings and counters, never module text, keys or private paths.

Examples:
    ESWORD4LINUX_NATIVE_CRYPTO=off .venv/bin/python tools/bench_crypto.py \
        --mode off --out /tmp/bench-off.json
    ESWORD4LINUX_NATIVE_CRYPTO=auto .venv/bin/python tools/bench_crypto.py \
        --mode auto --out /tmp/bench-auto.json
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

ENV_VAR = "ESWORD4LINUX_NATIVE_CRYPTO"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAQAAAADCAIAAAA7ljmRAAAACXBIWXMAAA9hAAAPYQGoP6dp"
    "AAAAGUlEQVQIHWPUiFqgwcAAQSwMDI8YYACFAwBWfgNoDYDJDwAAAABJRU5ErkJggg=="
)


def _measure(fn, repeats: int) -> dict:
    # Warm-up: page cache, cipher handle, FTS prepared statements.
    fn()
    samples: list[float] = []
    for _ in range(repeats):
        started = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - started) * 1000.0)
    median = statistics.median(samples)
    return {
        "median_ms": round(median, 3),
        "min_ms": round(min(samples), 3),
        "max_ms": round(max(samples), 3),
        "stdev_ms": round(statistics.pstdev(samples), 3)
        if len(samples) > 1 else 0.0,
        "samples": len(samples),
    }


def _throughput(result: dict, size: int) -> dict:
    seconds = result["median_ms"] / 1000.0
    result["mb_s"] = round((size / 1_000_000) / seconds, 3) if seconds else None
    return result


def _micro(repeats: int) -> dict:
    from esword4linux.core.esword import native_crypto
    from esword4linux.core.esword.sqliteplus import _derive_key
    from esword4linux.core.esword.twofish import Twofish128

    native = native_crypto.available()
    key = _derive_key("Heb_4:12")
    out: dict = {"sizes": {}}
    for size in (16, 1024, 65_536, 262_144):
        blob = os.urandom(size)

        def pure() -> bytes:
            tf = Twofish128(key)
            chunks = bytearray()
            for offset in range(0, len(blob), 16):
                chunks += tf.decrypt_block(blob[offset:offset + 16].ljust(16, b"\x00"))
            return bytes(chunks)

        item = {
            "python": _throughput(_measure(pure, repeats), size),
            "native": None,
        }
        if native:
            item["native"] = _throughput(
                _measure(lambda: native_crypto.decrypt_blocks_strict(blob, key), repeats),
                size,
            )
            item["speedup"] = round(
                item["python"]["median_ms"] / item["native"]["median_ms"], 2
            )
        out["sizes"][str(size)] = item
    return out


def _sqliteplus(repeats: int) -> dict:
    from esword4linux.core.esword.decrypt import decrypt_payload
    from esword4linux.core.esword.sqliteplus import decrypt_payload as vendored
    from qa.sqliteplus import wrap_sqliteplus

    out: dict = {"sizes": {}}
    for size in (1024, 65_536, 262_144):
        # Incompressible data keeps the ciphertext (and therefore the crypto
        # cost) proportional to the reported size.
        plain = os.urandom(size)
        blob = wrap_sqliteplus(plain)
        item = {
            "vendored": _throughput(_measure(lambda: vendored(blob), repeats), size),
            "dispatch": _throughput(_measure(lambda: decrypt_payload(blob), repeats), size),
        }
        item["dispatcher_overhead_ms"] = round(
            item["dispatch"]["median_ms"] - item["vendored"]["median_ms"], 3
        )
        item["dispatch_speedup_vs_vendored"] = round(
            item["vendored"]["median_ms"] / item["dispatch"]["median_ms"], 2
        )
        out["sizes"][str(size)] = item
    return out


def _make_reference(path: Path, body: bytes, encrypted: bool) -> None:
    import sqlite3

    from qa.sqliteplus import wrap_sqliteplus

    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, "
            "Information TEXT, Version INT)"
        )
        conn.execute(
            "INSERT INTO Details VALUES('Synthetic benchmark','BEN','synthetic',1)"
        )
        kind = "BLOB" if encrypted else "TEXT"
        conn.execute(f"CREATE TABLE Reference(Chapter NVARCHAR(100), Content {kind})")
        if encrypted:
            conn.execute("CREATE TABLE sqliteplus_license(Name TEXT)")
            conn.execute("INSERT INTO sqliteplus_license VALUES('e-Sword')")
            value = wrap_sqliteplus(body)
        else:
            value = body.decode("utf-8", "replace")
        conn.execute("INSERT INTO Reference VALUES('Chapter 1',?)", (value,))
        conn.commit()
    finally:
        conn.close()


def _make_atlas(path: Path, prefix: bytes, encrypted: bool) -> None:
    import sqlite3

    from qa.sqliteplus import wrap_sqliteplus

    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, "
            "Information TEXT, Version INT, Graphics BOOL)"
        )
        conn.execute(
            "INSERT INTO Details VALUES('Synthetic atlas','BEN','synthetic',1,1)"
        )
        kind = "BLOB" if encrypted else "TEXT"
        conn.execute(f"CREATE TABLE Reference(Chapter NVARCHAR(100), Content {kind})")
        if encrypted:
            conn.execute("CREATE TABLE sqliteplus_license(Name TEXT)")
            conn.execute("INSERT INTO sqliteplus_license VALUES('e-Sword')")
        image = base64.b64encode(PNG).decode("ascii")
        for index in (1, 2):
            body = (
                prefix + str(index).encode()
                + f'<p><img src="data:image/png;base64,{image}"></p>'.encode()
            )
            value = (
                wrap_sqliteplus(body) if encrypted
                else body.decode("utf-8", "replace")
            )
            conn.execute(
                "INSERT INTO Reference VALUES(?,?)", (f"Map {index}", value)
            )
        conn.commit()
    finally:
        conn.close()


def _make_map(path: Path, legend: str) -> None:
    import sqlite3

    from qa.sqliteplus import wrap_uncompressed

    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE Details(Description TEXT, Abbreviation TEXT, "
            "Comments TEXT, Version INT)"
        )
        conn.execute(
            "INSERT INTO Details VALUES('Synthetic map','BEN','synthetic',1)"
        )
        conn.execute("CREATE TABLE Graphics(Title TEXT, Details BLOB, Picture BLOB)")
        conn.execute(
            "INSERT INTO Graphics VALUES(?,?,?)",
            ("Map 1", wrap_uncompressed(legend), PNG),
        )
        conn.commit()
    finally:
        conn.close()


def _functional(repeats: int) -> dict:
    from esword4linux.config import Settings
    from esword4linux.core.catalog import Catalog
    from esword4linux.core.context import AppContext
    from esword4linux.core.esword.module import EswordModule
    from esword4linux.core.indexer import Indexer
    from esword4linux.core.search import SearchEngine
    from esword4linux.core.store import ContentStore

    # Incompressible synthetic bytes keep the crypto cost proportional to the
    # size while remaining content-free.
    payload = os.urandom(262_144)
    prefix = os.urandom(262_144)
    legend = "Map legend " * 5000
    work = Path(tempfile.mkdtemp(prefix="pr5b-bench-"))
    try:
        modules = work / "modules"
        modules.mkdir()
        encrypted = modules / "bench.refx"
        plain = modules / "bench-plain.refx"
        atlas = modules / "bench-atlas.refx"
        maps = modules / "bench.mapx"
        _make_reference(encrypted, payload, encrypted=True)
        _make_reference(plain, payload, encrypted=False)
        _make_atlas(atlas, prefix, encrypted=True)
        _make_map(maps, legend)

        out: dict = {}
        with EswordModule(encrypted) as mod:
            out["encrypted_reference_read"] = _measure(
                lambda: mod.page_by_ref("Chapter 1"), repeats
            )
        with EswordModule(plain) as mod:
            out["plain_reference_read"] = _measure(
                lambda: mod.page_by_ref("Chapter 1"), repeats
            )
        with EswordModule(atlas) as mod:
            refs = [ref for ref, _label in mod.list_entries(limit=2)]
            out["atlas_full"] = _measure(
                lambda: mod.entry_picture(refs[0], full=True), repeats
            )
            out["atlas_prefix"] = _measure(
                lambda: mod.entry_picture(refs[0], full=False), repeats
            )

            def switch() -> None:
                for ref in refs:
                    mod.entry_picture(ref, full=True)

            out["atlas_switch"] = _measure(switch, repeats)
        with EswordModule(maps) as mod:
            out["map_legend"] = _measure(
                lambda: mod.page_by_ref("Map 1"), repeats
            )

        cache = work / "cache"
        settings = Settings(resources_dir=str(modules), cache_dir=str(cache))
        cache.mkdir(parents=True, exist_ok=True)
        catalog = Catalog(settings.catalog_db)
        catalog.scan(modules)
        store = ContentStore(settings.content_db)
        indexer = Indexer(catalog, store)
        row = catalog.by_rel_path(encrypted.name)
        out["index_encrypted_reference"] = _measure(
            lambda: indexer.index_module(row), repeats
        )
        engine = SearchEngine(catalog, store)
        out["search_indexed"] = _measure(lambda: engine.search("synthetic"), repeats)
        out["index_pages"] = store.total_pages()
        out["index_report"] = indexer.last_decrypt_report
        catalog.close()
        store.close()
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("off", "auto", "required"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--micro-repeats", type=int, default=5)
    parser.add_argument("--functional-repeats", type=int, default=3)
    args = parser.parse_args()
    if args.mode:
        os.environ[ENV_VAR] = args.mode

    from esword4linux.core.esword import native_crypto
    from esword4linux.core.esword.decrypt import backend_report

    report: dict = {
        "mode": os.environ.get(ENV_VAR, "auto"),
        "python": sys.version.split()[0],
        "native_probe": {
            "available": native_crypto.available(),
            "status": native_crypto.backend_status(),
        },
        "micro": _micro(max(1, args.micro_repeats)),
        "sqliteplus": _sqliteplus(max(1, args.micro_repeats)),
        "functional": _functional(max(1, args.functional_repeats)),
    }

    # Initialisation cost after a clean state, then the cached probe.
    native_crypto.reset_for_tests()
    t0 = time.perf_counter()
    native_crypto.probe()
    init_ms = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    native_crypto.probe()
    cached_ms = (time.perf_counter() - t0) * 1000
    report["init"] = {
        "first_probe_ms": round(init_ms, 3),
        "cached_probe_ms": round(cached_ms, 3),
    }
    report["backend_report"] = backend_report()

    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
