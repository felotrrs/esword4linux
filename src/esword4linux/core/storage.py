"""Safe storage selection and library.db moves."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from pathlib import Path

from .library import APPLICATION_ID, SCHEMA_VERSION, LibraryDB, LibraryError

NETWORK_FS = {
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "sshfs", "fuse.sshfs",
    "9p", "ceph", "glusterfs", "davfs", "fuse.davfs2",
}


class StorageError(RuntimeError):
    """The selected storage is not safe or is unavailable."""


def _mounts() -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    try:
        for line in Path("/proc/self/mounts").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 3:
                result.append((parts[1], parts[2]))
    except OSError:
        pass
    return result


def filesystem_type(path: str | Path) -> str:
    target = Path(path).expanduser().resolve(strict=False)
    best = ""
    fstype = ""
    for mount, kind in _mounts():
        try:
            mount_path = Path(mount)
            if target == mount_path or mount_path in target.parents:
                if len(str(mount_path)) >= len(best):
                    best, fstype = str(mount_path), kind
        except OSError:
            continue
    return fstype


def validate_storage_path(
    path: str | Path,
    *,
    for_create: bool = False,
    minimum_free: int = 64 << 20,
) -> Path:
    target = Path(path).expanduser()
    if not target.is_absolute():
        raise StorageError(f"storage path must be absolute: {target}")
    target = target.resolve(strict=False)
    parent = target.parent
    if not parent.exists():
        if not for_create:
            raise StorageError(f"storage directory is unavailable: {parent}")
        try:
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageError(f"cannot create storage directory {parent}: {exc}") from exc
    if not parent.is_dir():
        raise StorageError(f"storage parent is not a directory: {parent}")
    if not os.access(parent, os.W_OK | os.X_OK):
        raise StorageError(f"storage directory is not writable: {parent}")
    fstype = filesystem_type(parent)
    if fstype in NETWORK_FS:
        raise StorageError(
            f"SQLite storage on {fstype} is not supported for the active library: {parent}"
        )
    try:
        free = shutil.disk_usage(parent).free
    except OSError as exc:
        raise StorageError(f"cannot check free space for {parent}: {exc}") from exc
    if free < minimum_free:
        raise StorageError(
            f"not enough free space in {parent}: {free} bytes available, "
            f"{minimum_free} required"
        )
    return target


def _verify(path: Path, profile_uuid: str, environment: str) -> None:
    db = LibraryDB(path, create=False, read_only=True)
    try:
        db.quick_check()
        if db.conn.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise StorageError(f"not an esword4linux database: {path}")
        if db.conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise StorageError(f"unsupported library schema: {path}")
        if db.profile_uuid != profile_uuid:
            raise StorageError(
                f"profile UUID mismatch in {path}: "
                f"{db.profile_uuid!r} != {profile_uuid!r}"
            )
        if db.environment != environment:
            raise StorageError(
                f"environment mismatch in {path}: "
                f"{db.environment!r} != {environment!r}"
            )
    finally:
        db.close()


def move_database(
    source: str | Path,
    destination: str | Path,
    *,
    profile_uuid: str,
    environment: str,
) -> Path:
    """Copy a consistent library.db with SQLite's backup API.

    The source is kept intact.  The destination is created under a temporary
    name, verified and only then renamed.
    """
    src = Path(source).expanduser().resolve(strict=False)
    dst = Path(destination).expanduser().resolve(strict=False)
    if not src.is_file():
        raise StorageError(f"source library.db does not exist: {src}")
    if dst.exists():
        raise StorageError(f"destination already exists: {dst}")
    if src == dst:
        raise StorageError("source and destination are the same database")
    validate_storage_path(dst, for_create=True, minimum_free=max(src.stat().st_size + (64 << 20), 64 << 20))
    _verify(src, profile_uuid, environment)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent
    )
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        source_db = LibraryDB(src, create=False)
        try:
            with source_db.writer_lock():
                source_db.checkpoint()
                dest = sqlite3.connect(str(tmp))
                try:
                    source_db.conn.backup(dest)
                    dest.commit()
                finally:
                    dest.close()
        finally:
            source_db.close()
        _verify(tmp, profile_uuid, environment)
        with open(tmp, "rb") as handle:
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
        try:
            dir_fd = os.open(dst.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
        return dst
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
