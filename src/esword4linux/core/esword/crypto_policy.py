"""Explicit selection of the SQLitePlus crypto backend.

The only supported selector is the environment variable
``ESWORD4LINUX_NATIVE_CRYPTO``:

``auto``
    Default.  Use libgcrypt when it is present and passes the compatibility
    probe; otherwise (or after a native-operation failure) fall back to
    Python.
``required``
    Require libgcrypt for every migrated production route.  A missing or
    failing native backend is reported as a controlled error; there is no
    silent fallback.
``off``
    Use the vendored pure-Python implementation exclusively.  This is a
    technical diagnostic/recovery mode and the immediate rollback mechanism.

The policy is resolved once per process.  A new value takes effect only in a
new process (or after an explicit test reset), never in the middle of a
decryption operation.

An unknown or empty value resolves to ``auto`` with a warning: the normal
user must benefit from libgcrypt without configuration, while a misconfigured
value must not silently disable the native backend.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from enum import Enum
from typing import Mapping

ENV_VAR = "ESWORD4LINUX_NATIVE_CRYPTO"
DEFAULT_MODE = "auto"

_LOG = logging.getLogger(__name__)


class CryptoMode(str, Enum):
    """Supported backend policies."""

    OFF = "off"
    AUTO = "auto"
    REQUIRED = "required"


@dataclass(frozen=True)
class PolicyResolution:
    """The requested value and the effective, safe policy."""

    requested: str
    mode: CryptoMode
    warning: str | None = None


def resolve_policy(environ: Mapping[str, str] | None = None) -> PolicyResolution:
    """Parse a selector value without touching process-global state."""
    values = os.environ if environ is None else environ
    raw = values.get(ENV_VAR)
    if raw is None:
        return PolicyResolution(DEFAULT_MODE, CryptoMode.AUTO)
    if not raw.strip():
        return PolicyResolution(
            "",
            CryptoMode.AUTO,
            warning=f"empty {ENV_VAR} value; using {DEFAULT_MODE!r}",
        )
    requested = raw.strip().lower()
    try:
        mode = CryptoMode(requested)
    except ValueError:
        return PolicyResolution(
            requested,
            CryptoMode.AUTO,
            warning=(
                f"unknown {ENV_VAR} value {requested!r}; "
                f"using {DEFAULT_MODE!r}"
            ),
        )
    return PolicyResolution(requested, mode)


_lock = threading.Lock()
_cached: PolicyResolution | None = None


def current_policy() -> PolicyResolution:
    """Return the process-wide policy, resolving it once.

    A warning for an unknown value is emitted once, when the value is first
    resolved, so a misconfigured worker cannot flood the log.
    """
    global _cached
    with _lock:
        if _cached is None:
            _cached = resolve_policy()
            if _cached.warning:
                _LOG.warning("%s", _cached.warning)
        return _cached


def reset_policy_cache() -> None:
    """Forget the resolved policy; intended for tests and diagnostics."""
    global _cached
    with _lock:
        _cached = None


def _after_fork() -> None:
    """Give the child a fresh lock; keep the already resolved policy value."""
    global _lock
    _lock = threading.Lock()


os.register_at_fork(after_in_child=_after_fork)
