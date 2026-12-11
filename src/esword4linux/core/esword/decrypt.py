"""SQLitePlus decryption with an explicit, diagnosable backend policy.

This is the canonical entry point for the selectable production routes
(`module.py:_decode` and `indexer._decrypt_chunk`).  It chooses the block
engine, then reuses the vendored header/zlib interpreter so both backends
cannot drift on format interpretation.

Policy (`crypto_policy.py`):

- ``off``: vendored Python only; libgcrypt is never initialised.
- ``auto``: native when the compatibility probe passes; a controlled fallback
  to Python when the library is missing, incompatible, fails to initialise or
  fails during an operation.
- ``required``: the native engine must be used.  A missing or failing backend
  raises `CryptoBackendError`; there is no silent fallback.

Content errors (`SQLitePlusError`: bad header, wrong key, broken zlib) are not
backend failures and never trigger a fallback.  A cryptographic difference is
therefore visible instead of being hidden by the Python path.

`sqliteplus.py` remains the vendored reference and is byte-identical for
`make drift`; this module only supplies an alternative block engine.
"""

from __future__ import annotations

import os
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from . import native_crypto
from .crypto_policy import CryptoMode, current_policy, reset_policy_cache
from .sqliteplus import (
    DEFAULT_SQLITEPLUS_KEY,
    SQLitePlusError,
    _decompress_sqliteplus,
    decrypt_payload as _vendored_decrypt_payload,
)

__all__ = [
    "CryptoBackendError",
    "DEFAULT_SQLITEPLUS_KEY",
    "SQLitePlusError",
    "backend_report",
    "close_thread_backend",
    "decrypt_blocks",
    "decrypt_payload",
    "note_intentional_python",
    "reset_for_tests",
]

#: After this many consecutive native operation failures, ``auto`` stops
#: attempting the native engine for the rest of the process.  This avoids
#: retrying a broken library on every payload while preserving the documented
#: fallback.  ``required`` never degrades.
_DEGRADE_AFTER = 3


class CryptoBackendError(RuntimeError):
    """The native backend was required and is missing or failed.

    This is deliberately *not* a `SQLitePlusError`: content errors must keep
    their existing decoding path, while a backend failure must be visible.
    The message never contains keys, payloads or module paths.
    """

    def __init__(self, reason: str, policy: str, detail: str = ""):
        self.reason = reason
        self.policy = policy
        self.detail = detail
        super().__init__(
            f"native crypto backend {reason} (policy={policy})"
        )

    def __reduce__(self):
        """Keep the full reason/policy/detail across ProcessPoolExecutor."""
        return (type(self), (self.reason, self.policy, self.detail))


@dataclass
class _Stats:
    native_ops: int = 0
    python_ops: int = 0
    intentional: Counter[str] = field(default_factory=Counter)
    fallback: Counter[str] = field(default_factory=Counter)
    route_ops: Counter[str] = field(default_factory=Counter)
    route_native: Counter[str] = field(default_factory=Counter)
    route_python: Counter[str] = field(default_factory=Counter)
    route_fallback: Counter[str] = field(default_factory=Counter)
    route_required_failures: Counter[str] = field(default_factory=Counter)
    native_failures: int = 0
    consecutive_native_failures: int = 0
    required_failures: int = 0
    degraded: bool = False


_stats_lock = threading.Lock()
_stats = _Stats()


def _snapshot_stats() -> dict[str, Any]:
    with _stats_lock:
        return {
            "native_ops": _stats.native_ops,
            "python_ops": _stats.python_ops,
            "intentional_python": dict(_stats.intentional),
            "fallback": dict(_stats.fallback),
            "route_ops": dict(_stats.route_ops),
            "route_native": dict(_stats.route_native),
            "route_python": dict(_stats.route_python),
            "route_fallback": dict(_stats.route_fallback),
            "route_required_failures": dict(_stats.route_required_failures),
            "native_failures": _stats.native_failures,
            "consecutive_native_failures": _stats.consecutive_native_failures,
            "required_failures": _stats.required_failures,
            "degraded": _stats.degraded,
        }


def _record_native_success(route: str) -> None:
    with _stats_lock:
        _stats.native_ops += 1
        _stats.route_ops[route] += 1
        _stats.route_native[route] += 1
        _stats.consecutive_native_failures = 0


def _record_native_failure() -> None:
    with _stats_lock:
        _stats.native_failures += 1
        _stats.consecutive_native_failures += 1
        if _stats.consecutive_native_failures >= _DEGRADE_AFTER:
            _stats.degraded = True


def _record_python(route: str) -> None:
    with _stats_lock:
        _stats.python_ops += 1
        _stats.route_ops[route] += 1
        _stats.route_python[route] += 1


def _record_fallback(route: str, reason: str) -> None:
    with _stats_lock:
        _stats.fallback[reason] += 1
        _stats.python_ops += 1
        _stats.route_ops[route] += 1
        _stats.route_python[route] += 1
        _stats.route_fallback[route] += 1


def _record_required_failure(route: str) -> None:
    with _stats_lock:
        _stats.required_failures += 1
        _stats.route_ops[route] += 1
        _stats.route_required_failures[route] += 1


def note_intentional_python(route: str) -> None:
    """Record a future route deliberately kept on Python.

    PR5-B migrates every current production route, so this is empty in normal
    operation; the mechanism remains for an explicitly documented exception.
    """
    with _stats_lock:
        _stats.intentional[route] += 1


def _probe_payload() -> dict | None:
    """Probe only when the policy asks for the native backend.

    ``off`` must not initialise libgcrypt even for a diagnostic report.
    """
    policy = current_policy()
    if policy.mode is CryptoMode.OFF:
        return None
    result = native_crypto.probe()
    return {
        "name": "libgcrypt" if result.ok else None,
        "available": result.ok,
        "reason": result.reason,
        "version": result.version,
        "pid": os.getpid(),
    }


def backend_report() -> dict[str, Any]:
    """Privacy-safe snapshot for tests, tools and worker evidence."""
    policy = current_policy()
    report = {
        "pid": os.getpid(),
        "policy_requested": policy.requested,
        "policy_mode": policy.mode.value,
        "policy_warning": policy.warning,
        "probe": _probe_payload(),
    }
    report.update(_snapshot_stats())
    return report


def close_thread_backend() -> None:
    """Release per-thread native handles (worker-thread lifecycle hook)."""
    native_crypto.close_thread_handles()


def reset_for_tests() -> None:
    """Reset policy, counters and native caches.  Tests and tools only."""
    global _stats, _stats_lock
    reset_policy_cache()
    _stats_lock = threading.Lock()
    with _stats_lock:
        _stats = _Stats()
    native_crypto.reset_for_tests()


def _after_fork() -> None:
    """The child gets fresh diagnostics state and a lock it actually owns.

    Inherited counters would make a worker report include the parent's
    operations; inherited locks could be held forever by a thread that does
    not exist in the child.
    """
    global _stats, _stats_lock
    _stats_lock = threading.Lock()
    _stats = _Stats()


os.register_at_fork(after_in_child=_after_fork)


def _backend_unavailable(
    policy_mode: CryptoMode, reason: str, detail: str, route: str
) -> None:
    """Handle a failed probe: raise for required, otherwise record a fallback."""
    if policy_mode is CryptoMode.REQUIRED:
        _record_required_failure(route)
        raise CryptoBackendError(reason, policy_mode.value, detail)
    _record_fallback(route, reason)


def _decrypt_blocks_controlled(
    blob: bytes, crypt_key: str | bytes, route: str
) -> bytes:
    """Select the block engine for *route* and apply the policy once."""
    if not blob:
        return b""

    policy = current_policy()
    if policy.mode is CryptoMode.OFF:
        _record_python(route)
        return native_crypto.decrypt_blocks_python(blob, crypt_key)

    if policy.mode is CryptoMode.AUTO:
        with _stats_lock:
            degraded = _stats.degraded
        if degraded:
            _record_fallback(route, "degraded")
            return native_crypto.decrypt_blocks_python(blob, crypt_key)

    result = native_crypto.probe()
    if not result.ok:
        _backend_unavailable(policy.mode, result.reason, result.detail, route)
        return native_crypto.decrypt_blocks_python(blob, crypt_key)

    try:
        decrypted = native_crypto.decrypt_blocks_strict(bytes(blob), crypt_key)
    except native_crypto.NativeCryptoUnavailable as exc:
        _record_native_failure()
        _backend_unavailable(policy.mode, exc.reason, exc.detail, route)
        return native_crypto.decrypt_blocks_python(blob, crypt_key)
    except native_crypto.NativeCryptoError as exc:
        _record_native_failure()
        if policy.mode is CryptoMode.REQUIRED:
            _record_required_failure(route)
            raise CryptoBackendError(
                "operation_failed", policy.mode.value, str(exc)
            ) from exc
        _record_fallback(route, "operation_failed")
        return native_crypto.decrypt_blocks_python(blob, crypt_key)

    _record_native_success(route)
    return decrypted


def decrypt_blocks(
    blob: bytes,
    crypt_key: str | bytes = DEFAULT_SQLITEPLUS_KEY,
    route: str = "blocks",
) -> bytes:
    """Decrypt ECB blocks without interpreting the SQLitePlus format.

    Used by the bounded atlas prefix and the uncompressed `.mapx` legend:
    those routes keep their own format logic, but select the block engine
    through this single policy dispatcher.  Empty input returns ``b""``.
    """
    return _decrypt_blocks_controlled(blob, crypt_key, route)


def decrypt_payload(
    blob: bytes,
    crypt_key: str | bytes = DEFAULT_SQLITEPLUS_KEY,
    route: str = "full",
) -> bytes:
    """Decrypt a SQLitePlus blob and return the inflated payload.

    Same input/output contract and content-error semantics as the vendored
    `sqliteplus.decrypt_payload`.  ``route`` is diagnostic only and never
    changes the format interpretation.
    """
    if not blob:
        raise SQLitePlusError("blob vacío: no hay datos que descifrar")
    decrypted = _decrypt_blocks_controlled(blob, crypt_key, route)
    # Format interpretation is the vendored one for both engines.
    return _decompress_sqliteplus(decrypted)
