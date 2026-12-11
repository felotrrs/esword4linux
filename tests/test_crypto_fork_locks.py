"""PR5-B concurrency hardening: fork locks, init publication and pickle."""

from __future__ import annotations

import ctypes.util
import multiprocessing
import os
import pickle
import threading
import time
from concurrent.futures import ProcessPoolExecutor

import pytest

from esword4linux.core.esword import crypto_policy, native_crypto
from esword4linux.core.esword.decrypt import (
    CryptoBackendError,
    backend_report,
    decrypt_payload,
    reset_for_tests,
)

from crypto_support import raise_crypto_backend_error, wrap_sqliteplus

ENV_VAR = "ESWORD4LINUX_NATIVE_CRYPTO"


def _child_decrypt(conn, blob: bytes) -> None:
    """Forked child: the parent may still hold every relevant lock."""
    try:
        from esword4linux.core.esword.decrypt import decrypt_payload

        plain = decrypt_payload(blob)
        conn.send({"ok": True, "plain": plain, "report": backend_report()})
    except BaseException as exc:  # noqa: BLE001
        conn.send({"ok": False, "error": type(exc).__name__, "text": str(exc)})
    finally:
        conn.close()


@pytest.mark.skipif(not hasattr(os, "fork"), reason="fork is not available")
def test_child_does_not_inherit_held_locks(monkeypatch):
    """A lock held by a parent thread must not block the forked child."""
    monkeypatch.setenv(ENV_VAR, "auto")
    reset_for_tests()
    blob = wrap_sqliteplus(b"PR5-B fork locks")
    # Populate the parent's policy/stats before the fork, then hold every lock
    # the child could need.  Without an at-fork reset the child would block
    # forever on a lock owned by the parent's now-dead holder thread.
    assert decrypt_payload(blob) == b"PR5-B fork locks"
    parent_route_ops = backend_report()["route_ops"].copy()

    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with crypto_policy._lock:
            with native_crypto._probe_lock:
                with native_crypto._init_lock:
                    from esword4linux.core.esword import decrypt

                    with decrypt._stats_lock:
                        held.set()
                        release.wait(10)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert held.wait(5)

    context = multiprocessing.get_context("fork")
    parent_conn, child_conn = context.Pipe(duplex=False)
    process = context.Process(target=_child_decrypt, args=(child_conn, blob))
    try:
        process.start()
        release.set()
        process.join(10)
        if process.is_alive():
            process.terminate()
            process.join(5)
            pytest.fail("the child blocked on a lock inherited from the parent")
        assert process.exitcode == 0
        result = parent_conn.recv()
    finally:
        release.set()
        thread.join(5)
        parent_conn.close()
        child_conn.close()
        if process.is_alive():
            process.terminate()

    assert result["ok"] is True, result
    assert result["plain"] == b"PR5-B fork locks"
    # The child's diagnostics start from zero, not from the parent's counts.
    assert result["report"]["route_ops"]["full"] == 1
    assert backend_report()["route_ops"] == parent_route_ops


@pytest.mark.skipif(
    ctypes.util.find_library("gcrypt") is None,
    reason="libgcrypt is not available on this machine",
)
def test_initialisation_state_is_published_only_when_complete(monkeypatch):
    """A second consumer must not observe `_load_attempted` before the result."""
    native_crypto.reset_for_tests()
    entered = threading.Event()
    release = threading.Event()
    real_configure = native_crypto._configure

    def blocking_configure(lib):
        entered.set()
        release.wait(10)
        real_configure(lib)

    monkeypatch.setattr(native_crypto, "_configure", blocking_configure)
    first: list[tuple] = []
    second: list[tuple] = []
    second_done = threading.Event()

    def load_first() -> None:
        first.append(native_crypto._load_library())

    def load_second() -> None:
        second.append(native_crypto._load_library())
        second_done.set()

    t1 = threading.Thread(target=load_first, daemon=True)
    t1.start()
    assert entered.wait(5), "the first loader did not enter initialisation"
    t2 = threading.Thread(target=load_second, daemon=True)
    t2.start()
    try:
        # With the old early-publication flag this would already be set and
        # the second loader would receive a half-initialised state.
        assert not second_done.wait(0.25), (
            "a consumer observed the library before initialisation finished"
        )
    finally:
        release.set()
        t1.join(10)
        t2.join(10)
    assert second_done.is_set()
    assert first and second
    assert first[0][0] is not None
    assert second[0] == first[0]
    native_crypto.reset_for_tests()


def test_initialisation_failure_is_coherent_and_cached(monkeypatch):
    native_crypto.reset_for_tests()
    calls = {"n": 0}

    def fail(_lib):
        calls["n"] += 1
        raise AttributeError("simulated incompatible library")

    monkeypatch.setattr(native_crypto, "_configure", fail)
    first = native_crypto._load_library()
    second = native_crypto._load_library()
    assert first[0] is None
    assert first[1] == "load_failed"
    assert second == first
    assert calls["n"] == 1, "a failed initialisation must not be retried per call"
    native_crypto.reset_for_tests()


def test_crypto_backend_error_pickle_round_trip():
    original = CryptoBackendError(
        "operation_failed", "required", "synthetic worker detail"
    )
    restored = pickle.loads(pickle.dumps(original))
    assert isinstance(restored, CryptoBackendError)
    assert restored.reason == "operation_failed"
    assert restored.policy == "required"
    assert restored.detail == "synthetic worker detail"


def test_process_pool_propagates_crypto_backend_error(monkeypatch):
    """A real worker exception must not be retried as pool infrastructure."""
    import esword4linux.core.indexer as indexer

    monkeypatch.setattr(indexer, "_decrypt_chunk", raise_crypto_backend_error)
    with pytest.raises(CryptoBackendError) as caught:
        indexer._parallel_decrypt([b"x"] * 2001, "Heb_4:12", workers=2)
    assert caught.value.reason == "operation_failed"
    assert caught.value.policy == "required"
    assert caught.value.detail == "synthetic worker failure"
