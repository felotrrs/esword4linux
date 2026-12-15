"""Stable module identity helpers: file signals, quick signatures and hashes.

The fast path uses cheap metadata. A full SHA-256 is intentionally selective:
new/moved/ambiguous files, changed signals, or an explicit verification. The
hash function checks the file metadata before and after reading so a concurrent
modification cannot be mistaken for a revision.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

QUICK_WINDOW = 64 * 1024
IDENTITY_NAMESPACE = uuid.UUID("6f0f2a5e-6f6a-4d3f-9c2f-6f7c5c9b3a11")


class FileChangedDuringRead(RuntimeError):
    """The file changed while its signature/hash was being computed."""


@dataclass(frozen=True)
class FileSnapshot:
    path: Path
    size: int
    mtime_ns: int
    ctime_ns: int

    @classmethod
    def capture(cls, path: str | Path) -> "FileSnapshot":
        p = Path(path)
        st = p.stat()
        return cls(p, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

    def matches(self, path: str | Path | None = None) -> bool:
        target = Path(path) if path is not None else self.path
        try:
            st = target.stat()
        except OSError:
            return False
        return (
            st.st_size == self.size
            and st.st_mtime_ns == self.mtime_ns
            and st.st_ctime_ns == self.ctime_ns
        )

    def assert_unchanged(self, path: str | Path | None = None) -> None:
        if not self.matches(path):
            raise FileChangedDuringRead(
                f"file changed while reading: {Path(path or self.path)}"
            )


def new_uid() -> str:
    """Opaque logical identity for a newly discovered module."""
    return str(uuid.uuid4())


def legacy_uid(installation_id: str, module_id: int, rel_path: str) -> str:
    """Deterministic UID for a legacy row; does not change its integer ID."""
    return str(
        uuid.uuid5(
            IDENTITY_NAMESPACE,
            f"{installation_id}:{module_id}:{rel_path}",
        )
    )


def _read_window(handle, offset: int, size: int) -> bytes:
    handle.seek(offset)
    return handle.read(size)


def quick_signature(path: str | Path, snapshot: FileSnapshot | None = None) -> str:
    """Cheap non-cryptographic revision hint: size + first/last window.

    This is an optimization only. A match is not proof that the file is
    unchanged; callers must use the full hash when a strong decision matters.
    """
    target = Path(path)
    snap = snapshot or FileSnapshot.capture(target)
    h = hashlib.blake2b(digest_size=16)
    h.update(str(snap.size).encode("ascii"))
    try:
        with open(target, "rb") as handle:
            h.update(_read_window(handle, 0, QUICK_WINDOW))
            if snap.size > QUICK_WINDOW:
                offset = max(QUICK_WINDOW, snap.size - QUICK_WINDOW)
                h.update(_read_window(handle, offset, QUICK_WINDOW))
    except OSError as exc:
        raise FileChangedDuringRead(
            f"cannot read quick signature: {target}: {exc}"
        ) from exc
    return h.hexdigest()


def sha256_file(path: str | Path, snapshot: FileSnapshot | None = None) -> str:
    """Full SHA-256 with before/after metadata verification.

    ``snapshot`` should be captured immediately before extraction/indexing so a
    change during that work is detected even if the final hash is computed
    later.
    """
    target = Path(path)
    before = snapshot or FileSnapshot.capture(target)
    if not before.matches(target):
        raise FileChangedDuringRead(f"file changed before hashing: {target}")
    h = hashlib.sha256()
    try:
        with open(target, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                h.update(chunk)
    except OSError as exc:
        raise FileChangedDuringRead(f"cannot hash {target}: {exc}") from exc
    before.assert_unchanged(target)
    return h.hexdigest()


def canonical_path(path: str | Path) -> Path:
    """Canonical location used for aliases and filesystem comparisons."""
    return Path(path).expanduser().resolve(strict=False)


def inode_hint(path: str | Path) -> tuple[int, int]:
    """Ephemeral filesystem hint; never persisted as logical identity."""
    st = Path(path).stat()
    return int(st.st_dev), int(st.st_ino)


def is_same_file(left: str | Path, right: str | Path) -> bool:
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False
