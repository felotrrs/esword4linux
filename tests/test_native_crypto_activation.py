"""PR5-A policy, dispatcher, fallback and block-equivalence tests."""

from __future__ import annotations

import multiprocessing
import os
import threading

import pytest

from esword4linux.core.esword import native_crypto
from esword4linux.core.esword.crypto_policy import ENV_VAR, CryptoMode, resolve_policy
from esword4linux.core.esword.module import EswordModule
from esword4linux.core.indexer import _parallel_decrypt
from esword4linux.core.esword.decrypt import (
    CryptoBackendError,
    backend_report,
    decrypt_payload,
    note_intentional_python,
    reset_for_tests,
)
from esword4linux.core.esword.sqliteplus import SQLitePlusError
from esword4linux.core.esword.sqliteplus import decrypt_payload as vendored_decrypt
from esword4linux.core.esword.sqliteplus import _derive_key
from esword4linux.core.esword.twofish import Twofish128

from crypto_support import (
    KEY,
    make_atlas,
    make_bible,
    make_map,
    wrap_sqliteplus,
)


def _pure(blob: bytes, key: str = KEY) -> bytes:
    tf = Twofish128(_derive_key(key))
    out = bytearray()
    for offset in range(0, len(blob), 16):
        out += tf.decrypt_block(blob[offset:offset + 16].ljust(16, b"\x00"))
    return bytes(out)


def _child_handle_state(queue) -> None:
    """Run in a forked child: inherited handles must not be reused."""
    from esword4linux.core.esword import native_crypto

    before = native_crypto.thread_handle_count()
    result = native_crypto.decrypt_blocks_strict(_VECTOR_CIPHER, bytes(16))
    after = native_crypto.thread_handle_count()
    queue.put((before, after, result))


_VECTOR_CIPHER = bytes.fromhex("9F589F5CF6122C32B6BFEC2F2AE8C35A")


@pytest.fixture(autouse=True)
def _clean_policy(monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)
    reset_for_tests()
    yield
    reset_for_tests()


def _set_mode(monkeypatch, mode: str) -> None:
    monkeypatch.setenv(ENV_VAR, mode)
    reset_for_tests()


def _missing_probe():
    return native_crypto.ProbeResult(False, "missing", None, "test")


def _ready_probe():
    return native_crypto.ProbeResult(True, "ready", "test", "")


def test_policy_defaults_to_auto():
    resolution = resolve_policy({})
    assert resolution.mode is CryptoMode.AUTO
    assert resolution.requested == "auto"
    assert resolution.warning is None


def test_unknown_policy_is_auto_with_a_warning(monkeypatch, caplog):
    monkeypatch.setenv(ENV_VAR, "bogus")
    reset_for_tests()
    report = backend_report()
    assert report["policy_mode"] == "auto"
    assert report["policy_requested"] == "bogus"
    assert report["policy_warning"]
    assert "bogus" in caplog.text


def test_empty_policy_is_auto_with_a_warning(monkeypatch, caplog):
    monkeypatch.setenv(ENV_VAR, "   ")
    reset_for_tests()
    report = backend_report()
    assert report["policy_mode"] == "auto"
    assert report["policy_warning"]
    assert "empty" in caplog.text


def test_default_uses_native_in_all_four_routes(tmp_path, monkeypatch):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    monkeypatch.delenv(ENV_VAR, raising=False)
    reset_for_tests()
    bible = make_bible(tmp_path / "bible.bblx")
    atlas = make_atlas(tmp_path / "atlas.refx")
    maps = make_map(tmp_path / "maps.mapx")
    with EswordModule(bible) as mod:
        assert mod.bible_verse(1, 1, 1).raw
    with EswordModule(atlas) as mod:
        ref = mod.list_entries(limit=1)[0][0]
        assert mod.entry_picture(ref, full=False)
    with EswordModule(maps) as mod:
        page = mod.page_by_ref("Map 1")
        assert page is not None and page.raw
    texts, reports = _parallel_decrypt(
        [wrap_sqliteplus(b"x") for _ in range(2001)], KEY, workers=2
    )
    assert len(texts) == 2001
    assert reports and all(r["policy_mode"] == "auto" for r in reports)
    report = backend_report()
    assert report["policy_mode"] == "auto"
    for route in ("full", "atlas_prefix", "mapx_legend"):
        assert report["route_native"][route] > 0, route
    assert any(r["route_native"].get("index", 0) > 0 for r in reports)


def test_off_never_initialises_libgcrypt(monkeypatch):
    _set_mode(monkeypatch, "off")
    monkeypatch.setattr(
        native_crypto,
        "_load_library",
        lambda: (_ for _ in ()).throw(AssertionError("off must not load libgcrypt")),
    )
    plain = b"<p>off path</p>"
    assert decrypt_payload(wrap_sqliteplus(plain)) == plain
    report = backend_report()
    assert report["native_ops"] == 0
    assert report["python_ops"] == 1
    assert report["probe"] is None


def test_auto_falls_back_when_the_library_is_missing(monkeypatch):
    _set_mode(monkeypatch, "auto")
    monkeypatch.setattr(native_crypto, "probe", _missing_probe)
    plain = b"fallback payload"
    blob = wrap_sqliteplus(plain)
    assert decrypt_payload(blob) == plain
    report = backend_report()
    assert report["fallback"]["missing"] == 1
    assert report["native_ops"] == 0
    assert report["python_ops"] == 1


@pytest.mark.parametrize(
    "reason", ["missing", "load_failed", "init_failed", "incompatible"]
)
def test_auto_falls_back_for_every_probe_failure(monkeypatch, reason):
    _set_mode(monkeypatch, "auto")
    monkeypatch.setattr(
        native_crypto,
        "probe",
        lambda: native_crypto.ProbeResult(False, reason, None, "test"),
    )
    plain = b"probe failure fallback"
    assert decrypt_payload(wrap_sqliteplus(plain)) == plain
    report = backend_report()
    assert report["fallback"][reason] == 1
    assert report["native_ops"] == 0


@pytest.mark.parametrize(
    "reason", ["missing", "load_failed", "init_failed", "incompatible"]
)
def test_required_raises_for_every_probe_failure(monkeypatch, reason):
    _set_mode(monkeypatch, "required")
    monkeypatch.setattr(
        native_crypto,
        "probe",
        lambda: native_crypto.ProbeResult(False, reason, None, "test"),
    )
    monkeypatch.setattr(
        "esword4linux.core.esword.decrypt._vendored_decrypt_payload",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("silent fallback")),
    )
    with pytest.raises(CryptoBackendError) as caught:
        decrypt_payload(wrap_sqliteplus(b"required"))
    assert caught.value.reason == reason


def test_auto_falls_back_on_a_native_operation_failure(monkeypatch):
    _set_mode(monkeypatch, "auto")
    monkeypatch.setattr(native_crypto, "probe", _ready_probe)

    def fail(_blob, _key):
        raise native_crypto.NativeCryptoOperationError("simulated")

    monkeypatch.setattr(native_crypto, "decrypt_blocks_strict", fail)
    plain = b"operation fallback"
    blob = wrap_sqliteplus(plain)
    assert decrypt_payload(blob) == plain
    report = backend_report()
    assert report["fallback"]["operation_failed"] == 1
    assert report["native_failures"] == 1
    assert report["native_ops"] == 0
    assert report["python_ops"] == 1


def test_auto_degrades_after_repeated_native_failures(monkeypatch):
    _set_mode(monkeypatch, "auto")
    monkeypatch.setattr(native_crypto, "probe", _ready_probe)
    calls = {"n": 0}

    def fail(_blob, _key):
        calls["n"] += 1
        raise native_crypto.NativeCryptoOperationError("simulated")

    monkeypatch.setattr(native_crypto, "decrypt_blocks_strict", fail)
    blob = wrap_sqliteplus(b"degrade")
    for _ in range(3):
        assert decrypt_payload(blob) == b"degrade"
    assert backend_report()["degraded"] is True
    assert decrypt_payload(blob) == b"degrade"
    assert calls["n"] == 3, "a degraded auto backend must not retry native calls"
    assert backend_report()["fallback"]["degraded"] == 1


def test_required_missing_never_calls_the_vendored_path(monkeypatch):
    _set_mode(monkeypatch, "required")
    monkeypatch.setattr(native_crypto, "probe", _missing_probe)
    monkeypatch.setattr(
        "esword4linux.core.esword.decrypt._vendored_decrypt_payload",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("silent fallback")),
    )
    with pytest.raises(CryptoBackendError) as caught:
        decrypt_payload(wrap_sqliteplus(b"required"))
    assert caught.value.reason == "missing"
    assert backend_report()["required_failures"] == 1


def test_required_operation_failure_is_explicit(monkeypatch):
    _set_mode(monkeypatch, "required")
    monkeypatch.setattr(native_crypto, "probe", _ready_probe)

    def fail(_blob, _key):
        raise native_crypto.NativeCryptoOperationError("simulated")

    monkeypatch.setattr(native_crypto, "decrypt_blocks_strict", fail)
    with pytest.raises(CryptoBackendError) as caught:
        decrypt_payload(wrap_sqliteplus(b"required"))
    assert caught.value.reason == "operation_failed"
    assert backend_report()["required_failures"] == 1


def test_required_content_error_is_not_a_backend_error(monkeypatch):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    _set_mode(monkeypatch, "required")
    # The blob is valid but encrypted with a different key: the native engine
    # succeeds, and the vendored header/zlib interpreter reports the content
    # error.  That must not become a backend/fallback event.
    blob = wrap_sqliteplus(b"secret", key="another-key")
    with pytest.raises(SQLitePlusError):
        decrypt_payload(blob, KEY)
    report = backend_report()
    assert report["native_ops"] == 1
    assert report["required_failures"] == 0
    assert report["fallback"] == {}


def test_corrupt_sqliteplus_blobs_keep_the_same_error_semantics(monkeypatch):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    valid = wrap_sqliteplus(b"a valid payload")
    cases = [
        b"",
        bytes(16),
        valid[:-16],
        valid[:5],
        valid[:9],
    ]
    for blob in cases:
        _set_mode(monkeypatch, "off")
        with pytest.raises(SQLitePlusError) as off_error:
            decrypt_payload(blob)
        _set_mode(monkeypatch, "required")
        with pytest.raises(SQLitePlusError) as native_error:
            decrypt_payload(blob)
        assert type(native_error.value) is type(off_error.value)
        assert backend_report()["required_failures"] == 0
        assert backend_report()["fallback"] == {}


def test_policy_is_resolved_once_per_process(monkeypatch):
    _set_mode(monkeypatch, "off")
    decrypt_payload(wrap_sqliteplus(b"once"))
    assert backend_report()["policy_mode"] == "off"
    monkeypatch.setenv(ENV_VAR, "auto")
    assert backend_report()["policy_mode"] == "off"
    reset_for_tests()
    assert backend_report()["policy_mode"] == "auto"


def test_block_engine_is_byte_equivalent(monkeypatch):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    _set_mode(monkeypatch, "required")
    for size in (0, 1, 15, 16, 17, 63, 64, 1024):
        blob = os.urandom(size)
        assert native_crypto.decrypt_blocks_strict(blob, KEY) == _pure(blob)
    for key in ("Heb_4:12", "short", "a different 16-byte key"):
        blob = os.urandom(129)
        assert native_crypto.decrypt_blocks_strict(blob, key) == _pure(blob, key)


def test_dispatch_is_byte_identical_between_off_and_auto(monkeypatch):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    for size in (1, 31, 1024, 70_000):
        plain = os.urandom(size)
        blob = wrap_sqliteplus(plain)
        _set_mode(monkeypatch, "off")
        off = decrypt_payload(blob)
        _set_mode(monkeypatch, "auto")
        auto = decrypt_payload(blob)
        assert off == auto == plain
        assert backend_report()["native_ops"] == 1


def test_intentional_python_counter_is_separate(monkeypatch):
    _set_mode(monkeypatch, "off")
    note_intentional_python("picture_prefix")
    note_intentional_python("mapx_uncompressed")
    report = backend_report()
    assert report["intentional_python"] == {
        "picture_prefix": 1,
        "mapx_uncompressed": 1,
    }
    assert report["python_ops"] == 0


def test_concurrent_native_failure_is_controlled(monkeypatch):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    _set_mode(monkeypatch, "required")
    native_crypto.probe()  # cache a ready verdict before injecting the fault
    marker = b"\xAA" * 16
    real_decrypt = native_crypto._decrypt_with

    def flaky(lib, handle, data):
        if data == marker:
            raise OSError("simulated native operation failure")
        return real_decrypt(lib, handle, data)

    monkeypatch.setattr(native_crypto, "_decrypt_with", flaky)
    successes: list[bool] = []
    failures = 0
    lock = threading.Lock()

    def good_worker() -> None:
        try:
            for _ in range(10):
                native_crypto.decrypt_blocks_strict(bytes(16), KEY)
                successes.append(True)
        finally:
            native_crypto.close_thread_handles()

    def bad_worker() -> None:
        nonlocal failures
        try:
            for _ in range(10):
                try:
                    native_crypto.decrypt_blocks_strict(marker, KEY)
                except native_crypto.NativeCryptoOperationError:
                    with lock:
                        failures += 1
        finally:
            native_crypto.close_thread_handles()

    threads = [
        threading.Thread(target=good_worker) for _ in range(2)
    ] + [threading.Thread(target=bad_worker)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert len(successes) == 20
    assert failures == 10
    assert native_crypto.probe().ok is True


def test_fork_does_not_reuse_a_parent_handle(monkeypatch):
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    _set_mode(monkeypatch, "required")
    assert native_crypto.decrypt_blocks_strict(_VECTOR_CIPHER, bytes(16)) == bytes(16)
    assert native_crypto.thread_handle_count() == 1
    context = multiprocessing.get_context("fork")
    queue = context.Queue()
    child = context.Process(target=_child_handle_state, args=(queue,))
    child.start()
    child.join(20)
    assert child.exitcode == 0
    before, after, result = queue.get(timeout=5)
    assert before == 0, "the child must not reuse the parent's handle mapping"
    assert after == 1
    assert result == bytes(16)
    # The parent's handle is untouched.
    assert native_crypto.thread_handle_count() == 1
