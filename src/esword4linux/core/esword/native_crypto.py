"""Optional native Twofish-128-ECB, when the distribution provides one.

The vendored `twofish.py` is pure Python: roughly 0.2 MB/s, about 0.4 ms per
16-byte block. libgcrypt ships Twofish (algorithm 10, the original
pre-certification variant e-Sword uses; nettle ships the NIST-submission
variant, which does not match) and nearly every desktop distribution has it.

See `docs/adr/0006-native-twofish.md` for the decision, the dependency choice
and why this lives outside the vendored files.  Backend selection and the
SQLitePlus dispatcher live in `crypto_policy.py` and `decrypt.py`.

Threading: libgcrypt is initialised lazily, once, under a process-wide lock;
the cipher handle is **per thread and per key** (`threading.local`).  The
dispatcher runs in `ProcessPoolExecutor` workers and in `Worker` threads, so a
handle must never be shared between them.  Each thread-local state records the
PID that opened it: a handle inherited through `fork()` is discarded, never
reused as if it belonged to the child process.  The parent's handles are not
closed from the child.
"""

from __future__ import annotations

import atexit
import ctypes
import ctypes.util
import os
import threading
from dataclasses import dataclass
from functools import lru_cache

from .sqliteplus import _derive_key
from .twofish import Twofish128

_GCRY_CIPHER_TWOFISH = 10
_GCRY_CIPHER_MODE_ECB = 1
#: Oldest libgcrypt that provides the versioned symbols and Twofish used here.
_MIN_VERSION = (1, 6, 0)
#: Official pre-certification vector (128-bit zero key, zero plaintext).
_VECTOR = bytes.fromhex("9F589F5CF6122C32B6BFEC2F2AE8C35A")
#: Fixed blocks used for the Python cross-check; reproducible, no secrets.
_SELF_CHECK_BLOCKS = tuple(
    bytes((offset + index) % 256 for index in range(16))
    for offset in range(0, 64, 8)
)


class NativeCryptoError(RuntimeError):
    """Base class for native-backend failures (never content errors)."""

    reason = "native_error"


class NativeCryptoUnavailable(NativeCryptoError):
    """The native backend is missing, incompatible or failed to initialise."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"native Twofish unavailable ({reason})")


class NativeCryptoOperationError(NativeCryptoError):
    """A native cipher call failed after the backend passed its probe."""

    reason = "operation_failed"

    def __init__(self, detail: str = ""):
        self.detail = detail
        super().__init__("native Twofish operation failed")


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of the compatibility probe."""

    ok: bool
    reason: str
    version: str | None = None
    detail: str = ""


_lib: ctypes.CDLL | None = None
_lib_version: str | None = None
#: Set only after a complete success *or* a complete failure.  Consumers must
#: never observe a partially initialised library.
_load_finished = False
_load_reason = "missing"
_load_detail = ""
_init_lock = threading.Lock()
_local = threading.local()
_probe_lock = threading.Lock()


class _ThreadHandles:
    """Cipher handles for one thread, one per key, owned by one PID."""

    def __init__(self, pid: int):
        self.pid = pid
        self.handles: dict[bytes, ctypes.c_void_p] = {}


def _configure(lib: ctypes.CDLL) -> None:
    lib.gcry_check_version.argtypes = [ctypes.c_char_p]
    lib.gcry_check_version.restype = ctypes.c_char_p
    lib.gcry_cipher_open.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    lib.gcry_cipher_open.restype = ctypes.c_int
    lib.gcry_cipher_setkey.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_size_t,
    ]
    lib.gcry_cipher_setkey.restype = ctypes.c_int
    lib.gcry_cipher_decrypt.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_size_t,
        ctypes.c_char_p,
        ctypes.c_size_t,
    ]
    lib.gcry_cipher_decrypt.restype = ctypes.c_int
    lib.gcry_cipher_close.argtypes = [ctypes.c_void_p]
    lib.gcry_cipher_close.restype = None
    lib.gcry_cipher_get_algo_blklen.argtypes = [ctypes.c_int]
    lib.gcry_cipher_get_algo_blklen.restype = ctypes.c_uint
    lib.gcry_strerror.argtypes = [ctypes.c_int]
    lib.gcry_strerror.restype = ctypes.c_char_p


def _error_text(lib: ctypes.CDLL, code: int) -> str:
    try:
        text = lib.gcry_strerror(code)
        return text.decode("ascii", "replace") if text else f"error {code}"
    except Exception:  # noqa: BLE001 — diagnostics must never hide the error
        return f"error {code}"


def _load_library() -> tuple[ctypes.CDLL | None, str, str]:
    """Load and initialise libgcrypt once; return (library, reason, detail).

    The publication flag is set only after the complete result (success or
    failure) is stored.  A second thread that enters while another is still
    inside the initialisation lock must wait for that result, never read a
    half-initialised ``_lib``/reason pair.
    """
    global _lib, _lib_version, _load_finished, _load_reason, _load_detail
    if _load_finished:
        return _lib, _load_reason, _load_detail
    with _init_lock:
        if _load_finished:
            return _lib, _load_reason, _load_detail
        lib: ctypes.CDLL | None = None
        version_text: str | None = None
        reason = "load_failed"
        detail = ""
        try:
            path = ctypes.util.find_library("gcrypt")
            if not path:
                reason = "missing"
                detail = "ctypes.util.find_library('gcrypt') returned None"
            else:
                candidate = ctypes.CDLL(path)
                _configure(candidate)
                version = candidate.gcry_check_version(None)
                if version is None:
                    reason = "init_failed"
                    detail = "gcry_check_version returned NULL"
                else:
                    lib = candidate
                    version_text = version.decode("ascii", "replace")
                    reason = "ok"
        except (OSError, AttributeError) as exc:
            reason = "load_failed"
            detail = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # noqa: BLE001 — keep the state coherent
            reason = "load_failed"
            detail = f"{type(exc).__name__}: {exc}"
        _lib = lib
        _lib_version = version_text
        _load_reason = reason
        _load_detail = detail
        _load_finished = True
        return _lib, _load_reason, _load_detail


def _version_tuple(text: str | None) -> tuple[int, ...]:
    if not text:
        return ()
    parts: list[int] = []
    for part in text.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if not digits:
            return ()
        parts.append(int(digits))
    return tuple(parts)


def _handles_for_thread() -> _ThreadHandles:
    pid = os.getpid()
    got = getattr(_local, "handles", None)
    if got is None or got.pid != pid:
        # A handle inherited through fork() belongs to the parent process.
        # Do not close it here: the child only drops its copy of the mapping.
        got = _ThreadHandles(pid)
        _local.handles = got
    return got


def _open(lib: ctypes.CDLL, key: bytes):
    handle = ctypes.c_void_p()
    code = lib.gcry_cipher_open(
        ctypes.byref(handle), _GCRY_CIPHER_TWOFISH, _GCRY_CIPHER_MODE_ECB, 0
    )
    if code != 0:
        raise OSError(f"gcry_cipher_open: {_error_text(lib, code)} ({code})")
    code = lib.gcry_cipher_setkey(handle, key, len(key))
    if code != 0:
        lib.gcry_cipher_close(handle)
        raise OSError(f"gcry_cipher_setkey: {_error_text(lib, code)} ({code})")
    return handle


def _decrypt_with(lib: ctypes.CDLL, handle, data: bytes) -> bytes:
    out = ctypes.create_string_buffer(len(data))
    code = lib.gcry_cipher_decrypt(handle, out, len(data), data, len(data))
    if code != 0:
        raise OSError(f"gcry_cipher_decrypt: {_error_text(lib, code)} ({code})")
    result = out.raw
    if len(result) != len(data):
        raise OSError("gcry_cipher_decrypt returned a partial buffer")
    return result


def _close_handle(lib: ctypes.CDLL | None, handle) -> None:
    if lib is None or not handle:
        return
    try:
        lib.gcry_cipher_close(handle)
    except Exception:  # noqa: BLE001 — closing must not mask the original error
        pass


def _run_probe() -> ProbeResult:
    lib, reason, detail = _load_library()
    if lib is None:
        return ProbeResult(False, reason, None, detail)
    version = _lib_version
    if _version_tuple(version) < _MIN_VERSION:
        return ProbeResult(
            False,
            "incompatible",
            version,
            f"libgcrypt {version} is older than {'.'.join(map(str, _MIN_VERSION))}",
        )
    try:
        if lib.gcry_cipher_get_algo_blklen(_GCRY_CIPHER_TWOFISH) != 16:
            return ProbeResult(
                False, "incompatible", version, "Twofish block length is not 16"
            )
    except Exception as exc:  # noqa: BLE001
        return ProbeResult(False, "init_failed", version, str(exc))

    probe_handles = _ThreadHandles(os.getpid())
    saved = getattr(_local, "handles", None)
    _local.handles = probe_handles
    try:
        vector_handle = _open(lib, bytes(16))
        probe_handles.handles[bytes(16)] = vector_handle
        if _decrypt_with(lib, vector_handle, _VECTOR) != bytes(16):
            return ProbeResult(
                False,
                "incompatible",
                version,
                "libgcrypt does not implement e-Sword's Twofish variant",
            )
        cross_key = _derive_key("Heb_4:12")
        cross_handle = _open(lib, cross_key)
        probe_handles.handles[cross_key] = cross_handle
        reference = Twofish128(cross_key)
        for block in _SELF_CHECK_BLOCKS:
            if _decrypt_with(
                lib, cross_handle, reference.encrypt_block(block)
            ) != block:
                return ProbeResult(
                    False,
                    "incompatible",
                    version,
                    "native and vendored backends disagree on a block",
                )
        return ProbeResult(True, "ready", version)
    except OSError as exc:
        return ProbeResult(False, "init_failed", version, str(exc))
    except Exception as exc:  # noqa: BLE001 — any failure means "not usable"
        return ProbeResult(
            False, "init_failed", version, f"{type(exc).__name__}: {exc}"
        )
    finally:
        _local.handles = saved if saved is not None else _ThreadHandles(os.getpid())
        for handle in probe_handles.handles.values():
            _close_handle(lib, handle)


@lru_cache(maxsize=4)
def _probe_for_pid(_pid: int) -> ProbeResult:
    # Keyed by PID so a fork can never reuse a parent's cached verdict.
    return _run_probe()


def probe() -> ProbeResult:
    """Return the process-local, cached compatibility verdict."""
    with _probe_lock:
        return _probe_for_pid(os.getpid())


def reset_probe_cache() -> None:
    """Forget the cached probe.  Tests only; production probes once."""
    _probe_for_pid.cache_clear()


def available() -> bool:
    """Whether the native backend is present, compatible and self-checked."""
    return probe().ok


def backend_name() -> str | None:
    """``"libgcrypt"`` when the native backend is usable, else ``None``."""
    return "libgcrypt" if available() else None


def backend_status() -> dict:
    """Privacy-safe backend status for diagnostics (no keys or payloads)."""
    result = probe()
    return {
        "name": "libgcrypt" if result.ok else None,
        "available": result.ok,
        "reason": result.reason,
        "version": result.version,
        "pid": os.getpid(),
        "handles": thread_handle_count(),
    }


def decrypt_blocks_python(blob: bytes, crypt_key: str | bytes) -> bytes:
    """Vendored block engine, exposed for the policy dispatcher."""
    tf = Twofish128(_derive_key(crypt_key))
    out = bytearray()
    for offset in range(0, len(blob), 16):
        out += tf.decrypt_block(blob[offset:offset + 16].ljust(16, b"\x00"))
    return bytes(out)


def _pure_blocks(blob: bytes, crypt_key: str | bytes) -> bytes:
    return decrypt_blocks_python(blob, crypt_key)


def decrypt_blocks_strict(blob: bytes, crypt_key: str | bytes) -> bytes:
    """Decrypt 16-byte ECB blocks through libgcrypt, or raise.

    Input with a partial trailing block is zero-padded, as the reference C++
    does.  No fallback happens here: the caller decides whether a failure is
    recoverable (``auto``) or fatal (``required``).
    """
    result = probe()
    if not result.ok:
        raise NativeCryptoUnavailable(result.reason, result.detail)
    lib, _, _ = _load_library()
    if lib is None:
        raise NativeCryptoUnavailable(_load_reason, _load_detail)
    if not blob:
        return b""
    padded = blob if len(blob) % 16 == 0 else blob + bytes(16 - len(blob) % 16)
    derived = _derive_key(crypt_key)
    handles = _handles_for_thread()
    handle = handles.handles.get(derived)
    try:
        if handle is None:
            handle = _open(lib, derived)
            handles.handles[derived] = handle
        return _decrypt_with(lib, handle, padded)
    except OSError as exc:
        if handle is not None:
            handles.handles.pop(derived, None)
            _close_handle(lib, handle)
        raise NativeCryptoOperationError(str(exc)) from exc


def decrypt_blocks(blob: bytes, crypt_key: str | bytes) -> bytes:
    """Legacy convenience wrapper: native when possible, Python otherwise.

    Production callers use `decrypt.py`, which makes the policy explicit.
    This function remains for the vendored self-test, tools and tests.
    """
    try:
        return decrypt_blocks_strict(blob, crypt_key)
    except NativeCryptoError:
        return _pure_blocks(blob, crypt_key)


def thread_handle_count() -> int:
    """Handles owned by this thread in the current process."""
    state = getattr(_local, "handles", None)
    if state is None or state.pid != os.getpid():
        return 0
    return len(state.handles)


def close_thread_handles() -> None:
    """Release this thread's handles (called when a worker thread ends)."""
    state = getattr(_local, "handles", None)
    if state is None:
        return
    if state.pid != os.getpid():
        # Inherited from the parent process; the child must not close it.
        _local.handles = _ThreadHandles(os.getpid())
        return
    lib = _lib
    for handle in state.handles.values():
        _close_handle(lib, handle)
    state.handles.clear()


def _after_fork() -> None:
    # Only the forking thread survives.  A lock inherited in the "held" state
    # would never be released by the dead thread, so the child gets fresh
    # locks.  The library/load state is also forced back to "not attempted":
    # the parent may have been mid-initialisation, and a partially published
    # state must never be reused.  The parent process is untouched.
    global _init_lock, _probe_lock
    global _lib, _lib_version, _load_finished, _load_reason, _load_detail
    _init_lock = threading.Lock()
    _probe_lock = threading.Lock()
    _lib = None
    _lib_version = None
    _load_finished = False
    _load_reason = "missing"
    _load_detail = ""
    _local.handles = _ThreadHandles(os.getpid())
    _probe_for_pid.cache_clear()


def reset_for_tests() -> None:
    """Drop every cached native state.  Tests only; never used in production."""
    global _init_lock, _probe_lock
    global _lib, _lib_version, _load_finished, _load_reason, _load_detail
    close_thread_handles()
    _init_lock = threading.Lock()
    _probe_lock = threading.Lock()
    with _init_lock:
        _lib = None
        _lib_version = None
        _load_finished = False
        _load_reason = "missing"
        _load_detail = ""
    _probe_for_pid.cache_clear()


def _is_compatible() -> bool:
    """Backward-compatible test helper: the probe verdict."""
    return probe().ok


os.register_at_fork(after_in_child=_after_fork)
atexit.register(close_thread_handles)
