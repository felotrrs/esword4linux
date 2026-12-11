"""The native Twofish backend must be optional, equivalent and thread-safe."""

from __future__ import annotations

import os
import struct
import threading
import zlib

import pytest

from esword4linux.core.esword import native_crypto
from esword4linux.core.esword.decrypt import decrypt_payload
from esword4linux.core.esword.sqliteplus import _derive_key
from esword4linux.core.esword.twofish import Twofish128

KEY = "Heb_4:12"


def _pure(blob: bytes, key: str = KEY) -> bytes:
    tf = Twofish128(_derive_key(key))
    out = bytearray()
    for i in range(0, len(blob), 16):
        out += tf.decrypt_block(blob[i:i + 16].ljust(16, b"\x00"))
    return bytes(out)


def _sqliteplus(plain: bytes, key: str = KEY) -> bytes:
    """A SQLitePlus blob as the reader parses it (header + zlib)."""
    compressed = zlib.compress(plain)
    body = bytearray(9) + compressed
    body[4] = 0x1F
    body[5:9] = struct.pack("<I", len(plain))
    body[1:4] = len(compressed).to_bytes(3, "little")
    body += bytes((-len(body)) % 16)
    tf = Twofish128(_derive_key(key))
    return b"".join(tf.encrypt_block(bytes(body[i:i + 16])) for i in range(0, len(body), 16))


@pytest.fixture(autouse=True)
def _auto_policy(monkeypatch):
    """These tests exercise the dispatcher; auto is the meaningful baseline."""
    monkeypatch.setenv("ESWORD4LINUX_NATIVE_CRYPTO", "auto")
    from esword4linux.core.esword import decrypt

    decrypt.reset_for_tests()
    yield
    decrypt.reset_for_tests()


@pytest.fixture
def native_available():
    if not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    return True


def _disable_native(monkeypatch):
    monkeypatch.setattr(
        native_crypto,
        "probe",
        lambda: native_crypto.ProbeResult(False, "missing", None, "test"),
    )


@pytest.mark.parametrize("backend", ["native", "vendored"])
def test_decrypt_payload_agrees_with_the_vendored_path(backend, monkeypatch):
    if backend == "native" and not native_crypto.available():
        pytest.skip("libgcrypt is not available on this machine")
    if backend == "vendored":
        _disable_native(monkeypatch)
    plain = b"<p>" + os.urandom(5000) + b"</p>"
    blob = _sqliteplus(plain)
    assert decrypt_payload(blob) == plain
    # and both backends agree with the raw block decryption
    assert native_crypto.decrypt_blocks(blob[:16], KEY) == _pure(blob[:16])


def test_large_record_uses_the_24_bit_size_field(monkeypatch):
    plain = b"<p>" + os.urandom(200_000) + b"</p>"
    blob = _sqliteplus(plain)
    assert len(zlib.compress(plain)) > 65536
    assert decrypt_payload(blob) == plain


def test_without_native_backend_everything_still_works(monkeypatch):
    _disable_native(monkeypatch)
    assert native_crypto.backend_name() is None
    plain = b"plain text" * 100
    assert decrypt_payload(_sqliteplus(plain)) == plain
    # the fallback is the vendored implementation, byte for byte
    blob = _sqliteplus(plain)
    assert native_crypto.decrypt_blocks(blob[:32], KEY) == _pure(blob[:32])


def test_wrong_key_is_reported_identically(monkeypatch):
    from esword4linux.core.esword.sqliteplus import SQLitePlusError

    blob = _sqliteplus(b"secret", key="Heb_4:12")
    with pytest.raises(SQLitePlusError):
        decrypt_payload(blob, "otra_clave")


def test_concurrent_decryption(native_available):
    """Handles are per thread: 8 threads interleaved must agree."""
    payload = bytes(range(256)) * 400
    tf = Twofish128(_derive_key(KEY))
    cipher = b"".join(tf.encrypt_block(payload[i:i + 16])
                      for i in range(0, len(payload), 16))
    results: list[bool] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for _ in range(10):
                results.append(native_crypto.decrypt_blocks(cipher, KEY) == payload)
        except BaseException as exc:  # noqa: BLE001 — reported below
            errors.append(exc)
        finally:
            native_crypto.close_thread_handles()

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors
    assert results and all(results)


def test_concurrent_decryption_with_different_keys(native_available):
    """One handle per (thread, key): two keys in parallel must not interfere."""
    payload = bytes(range(256)) * 200
    keys = ("Heb_4:12", "another-16-byte!")
    cipher = {}
    for key in keys:
        tf = Twofish128(_derive_key(key))
        cipher[key] = b"".join(
            tf.encrypt_block(payload[offset:offset + 16])
            for offset in range(0, len(payload), 16)
        )
    results: list[bool] = []
    errors: list[BaseException] = []

    def worker(key: str) -> None:
        try:
            for _ in range(10):
                results.append(
                    native_crypto.decrypt_blocks(cipher[key], key) == payload
                )
        except BaseException as exc:  # noqa: BLE001 — reported below
            errors.append(exc)
        finally:
            native_crypto.close_thread_handles()

    threads = [
        threading.Thread(target=worker, args=(key,))
        for key in keys
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not errors
    assert results and all(results)


def test_incompatible_library_is_rejected(monkeypatch):
    """A library implementing the other Twofish variant must not be used."""
    real_decrypt = native_crypto._decrypt_with

    def wrong_variant(lib, handle, data):
        out = real_decrypt(lib, handle, data)
        return bytes(b ^ 0xFF for b in out)

    # The vector/self-check runs through `_decrypt_with`; a wrong variant
    # must make the probe fail instead of producing garbage.
    monkeypatch.setattr(native_crypto, "_decrypt_with", wrong_variant)
    native_crypto.reset_for_tests()
    assert native_crypto._is_compatible() is False
    monkeypatch.setattr(
        native_crypto,
        "probe",
        lambda: native_crypto.ProbeResult(False, "incompatible", None, "test"),
    )
    assert native_crypto.backend_name() is None
    assert native_crypto.decrypt_blocks(b"\x00" * 16, KEY) == _pure(b"\x00" * 16)
