"""Optional native Twofish-128-ECB, when the distribution provides one.

The vendored `twofish.py` is pure Python: roughly 0.2 MB/s, about 0.4 ms per
16-byte block. libgcrypt ships Twofish (algorithm 10, the original
pre-certification variant e-Sword uses; nettle ships the NIST-submission
variant, which does not match) and nearly every desktop distribution has it.

See `docs/adr/0006-native-twofish.md` for the decision, the dependency choice
and why this lives outside the vendored files.

Threading: libgcrypt is initialised once, before any worker exists, and the
cipher handle is **per thread and per key** (`threading.local`). `decrypt_payload`
runs in `ProcessPoolExecutor` workers and in `Worker` threads, so a handle
must never be shared between them.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import threading
from functools import lru_cache

from .sqliteplus import _derive_key
from .twofish import Twofish128

_GCRY_CIPHER_TWOFISH = 10
_GCRY_CIPHER_MODE_ECB = 1
# Official pre-certification vector (128-bit zero key, zero plaintext).
_VECTOR = bytes.fromhex("9F589F5CF6122C32B6BFEC2F2AE8C35A")

_lib: ctypes.CDLL | None = None
_init_lock = threading.Lock()
_local = threading.local()


def _load_library() -> ctypes.CDLL | None:
    """Load libgcrypt once and initialise it (thread-safe, idempotent)."""
    global _lib
    if _lib is not None:
        return _lib
    with _init_lock:
        if _lib is not None:
            return _lib
        path = ctypes.util.find_library("gcrypt")
        if not path:
            return None
        try:
            lib = ctypes.CDLL(path)
            lib.gcry_check_version.argtypes = [ctypes.c_char_p]
            lib.gcry_check_version.restype = ctypes.c_char_p
            if lib.gcry_check_version(None) is None:
                return None
            lib.gcry_cipher_open.argtypes = [
                ctypes.POINTER(ctypes.c_void_p), ctypes.c_int, ctypes.c_int, ctypes.c_uint
            ]
            lib.gcry_cipher_setkey.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
            lib.gcry_cipher_decrypt.argtypes = [
                ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t,
                ctypes.c_char_p, ctypes.c_size_t,
            ]
            lib.gcry_cipher_close.argtypes = [ctypes.c_void_p]
        except (OSError, AttributeError):
            return None
        _lib = lib
        return _lib


class _ThreadHandles:
    """Cipher handles for one thread, one per key."""

    def __init__(self) -> None:
        self.handles: dict[bytes, ctypes.c_void_p] = {}


def _handles_for_thread() -> _ThreadHandles:
    got = getattr(_local, "handles", None)
    if got is None:
        got = _ThreadHandles()
        _local.handles = got
    return got


def _open(lib: ctypes.CDLL, key: bytes):
    handle = ctypes.c_void_p()
    if lib.gcry_cipher_open(
        ctypes.byref(handle), _GCRY_CIPHER_TWOFISH, _GCRY_CIPHER_MODE_ECB, 0
    ) != 0:
        raise OSError("gcry_cipher_open failed")
    if lib.gcry_cipher_setkey(handle, key, len(key)) != 0:
        lib.gcry_cipher_close(handle)
        raise OSError("gcry_cipher_setkey failed")
    return handle


def _decrypt_with(lib: ctypes.CDLL, handle, data: bytes) -> bytes:
    out = ctypes.create_string_buffer(len(data))
    if lib.gcry_cipher_decrypt(handle, out, len(data), data, len(data)) != 0:
        raise OSError("gcry_cipher_decrypt failed")
    return out.raw


def _decrypt(key: str | bytes, blob: bytes) -> bytes | None:
    lib = _load_library()
    if lib is None:
        return None
    derived = _derive_key(key)
    handles = _handles_for_thread()
    handle = handles.handles.get(derived)
    try:
        if handle is None:
            handle = _open(lib, derived)
            handles.handles[derived] = handle
        return _decrypt_with(lib, handle, blob)
    except OSError:
        if handle is not None:
            handles.handles.pop(derived, None)
            lib.gcry_cipher_close(handle)
        return None


def _is_compatible() -> bool:
    """The library must implement e-Sword's Twofish variant and agree with us."""
    lib = _load_library()
    if lib is None:
        return False
    try:
        if _decrypt(b"\x00" * 16, _VECTOR) != b"\x00" * 16:
            return False
    except Exception:  # noqa: BLE001 — any failure means "not usable"
        return False
    probe = _ThreadHandles()
    saved = getattr(_local, "handles", None)
    _local.handles = probe
    try:
        reference = Twofish128(_derive_key("Heb_4:12"))
        import os

        for _ in range(8):
            block = os.urandom(16)
            native = _decrypt("Heb_4:12", reference.encrypt_block(block))
            if native != block:
                return False
        return True
    finally:
        _local.handles = saved if saved is not None else _ThreadHandles()
        for handle in probe.handles.values():
            lib.gcry_cipher_close(handle)


@lru_cache(maxsize=1)
def available() -> bool:
    """Whether the native backend is present, compatible and self-checked."""
    return _is_compatible()


def backend_name() -> str | None:
    """`"libgcrypt"` when the native path is active, else `None`."""
    return "libgcrypt" if available() else None


def decrypt_blocks(blob: bytes, crypt_key: str | bytes) -> bytes:
    """Decrypt 16-byte ECB blocks, native when available.

    Input with a partial trailing block is zero-padded, as the reference C++
    does. Falls back to the vendored implementation when libgcrypt is absent
    or refuses a call.
    """
    if blob and available():
        padded = blob if len(blob) % 16 == 0 else blob + bytes(16 - len(blob) % 16)
        native = _decrypt(crypt_key, padded)
        if native is not None:
            return native
    tf = Twofish128(_derive_key(crypt_key))
    out = bytearray()
    for offset in range(0, len(blob), 16):
        out += tf.decrypt_block(blob[offset:offset + 16].ljust(16, b"\x00"))
    return bytes(out)


def close_thread_handles() -> None:
    """Release this thread's handles (called when a worker thread ends)."""
    lib = _lib
    handles = getattr(_local, "handles", None)
    if lib is None or handles is None:
        return
    for handle in handles.handles.values():
        lib.gcry_cipher_close(handle)
    handles.handles.clear()
