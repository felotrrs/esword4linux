"""Explicit, inventory-based cleanup of residual legacy data.

Cleanup never recurses, never follows symlinks and never removes modules,
active databases, registries, configs, other profiles, backups or unknown data.
An item is authorised only after verifying the legacy provenance, the expected
SQLite schema, the owner, the current file identity and the absence of open
handles.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .legacy import LegacyData, read_only_connection
from .profiles import Profile, ProfileRegistry
from .transition import cleanup_authorized


class CleanupError(RuntimeError):
    """A cleanup item is not safe to remove."""


@dataclass
class CleanupItem:
    path: Path
    category: str          # index | config | backup | unknown
    size: int
    reason: str
    deletable: bool = False
    related: list[Path] = field(default_factory=list)
    identity: dict[str, tuple] = field(default_factory=dict)
    allowed_root: Path | None = None
    schema: str = ""

    @property
    def label(self) -> str:
        return self.path.name


@dataclass
class CleanupInventory:
    items: list[CleanupItem] = field(default_factory=list)
    authorized: bool = False
    status: str = ""
    proc_checked: bool = True
    proc_limited: bool = False

    @property
    def total_bytes(self) -> int:
        return sum(item.size for item in self.items)

    @property
    def recoverable_bytes(self) -> int:
        return sum(item.size for item in self.items if item.deletable)

    def selected(self, paths: list[Path] | None = None) -> list[CleanupItem]:
        selected = paths if paths is not None else [
            item.path for item in self.items if item.deletable
        ]
        return [item for item in self.items if item.path in selected]


def _size(path: Path) -> int:
    try:
        return path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0


def _identity(path: Path) -> tuple:
    st = os.lstat(path)
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_uid)


def _sidecars(base: Path) -> list[Path]:
    return [
        Path(str(base) + suffix) for suffix in ("-wal", "-shm", "-journal")
        if Path(str(base) + suffix).exists()
    ]


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _backup_path(path: Path) -> bool:
    lower = [part.lower() for part in path.parts]
    return (
        path.name.endswith(".bak")
        or any("backup" in part or "backups" in part for part in lower)
    )


_PROC_ROOT = Path("/proc")


def _same_uid(pid: Path) -> bool | None:
    try:
        for line in (pid / "status").read_text(encoding="utf-8").splitlines():
            if line.startswith("Uid:"):
                return int(line.split()[1]) == os.getuid()
    except FileNotFoundError:
        return False
    except (OSError, ValueError, IndexError):
        return None
    return None


def _process_access(pid: Path) -> tuple[bool, bool]:
    """Return (must_block, limited) for an inaccessible same-UID process."""
    owner = _same_uid(pid)
    if owner is None:
        return True, False
    if owner is False:
        return False, False
    if pid.name == str(os.getpid()):
        return True, False
    try:
        raw = (pid / "cmdline").read_bytes()
        argv = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    except OSError:
        return True, False
    program = ""
    if argv:
        program = Path(argv[0]).name.lower()
        if program.startswith("python") and len(argv) > 1:
            candidate = Path(argv[1]).name.lower()
            if candidate.endswith((".py", ".sh")):
                program = candidate
    if program in (
        "esword4linux", "python", "python3", "sqlite", "sqlite3", "gio",
        "nautilus", "dolphin", "thunar", "pcmanfm", "run.sh",
    ):
        return True, False
    # An unrelated protected process (e.g. the desktop session manager or a
    # shell runner) whose fd table is hidden limits inspection but is not a
    # plausible holder of the legacy cache.
    return False, True


def _open_targets() -> tuple[set[Path], bool, bool]:
    """Open descriptors, safety and whether low-level inspection was limited.

    /proc is best effort. A process that is clearly unrelated but whose fd
    table is hidden (e.g. sd-pam/systemd user) sets ``limited``; a process
    that could plausibly open the cache (Python/esword/sqlite) or an
    unreadable self fd table makes ``complete`` false and protects the data.
    """
    targets: set[Path] = set()
    complete = True
    limited = False
    proc = _PROC_ROOT
    if not proc.is_dir():
        return targets, False, False
    try:
        pids = [p for p in proc.iterdir() if p.name.isdigit()]
    except OSError:
        return targets, False, False
    for pid in pids:
        fd_dir = pid / "fd"
        try:
            fds = list(fd_dir.iterdir())
        except OSError as exc:
            if getattr(exc, "errno", None) == 2:  # process exited mid-scan
                continue
            block, lim = _process_access(pid)
            complete = complete and not block
            limited = limited or lim
            continue
        for fd in fds:
            try:
                raw = os.readlink(fd)
            except OSError as exc:
                if getattr(exc, "errno", None) == 2:  # ENOENT: fd closed mid-scan
                    continue
                block, lim = _process_access(pid)
                complete = complete and not block
                limited = limited or lim
                continue
            if raw.endswith(" (deleted)"):
                raw = raw[: -len(" (deleted)")]
            if not raw.startswith("/"):
                continue
            try:
                targets.add(Path(raw).resolve(strict=False))
            except OSError:
                block, lim = _process_access(pid)
                complete = complete and not block
                limited = limited or lim
    return targets, complete, limited

def _old_sqlite_kind(path: Path, kind: str) -> bool:
    """Validate the published 0.5–0.7 catalog/content schema, read-only."""
    try:
        conn = read_only_connection(path)
        try:
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) != 0:
                return False
            tables = {
                str(row[0]) for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if kind == "catalog":
                if not {"module", "meta"}.issubset(tables):
                    return False
                cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(module)")}
                return {"id", "path", "rel_path", "kind", "index_status"}.issubset(cols)
            if kind == "content":
                return {"page", "page_fts", "index_meta"}.issubset(tables)
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return False
    return False


def _known_path(path: Path, allowed_root: Path | None, open_targets: set[Path]) -> bool:
    try:
        real = path.resolve(strict=True)
    except OSError:
        return False
    if real in open_targets:
        return False
    return True


def inventory(
    legacy: LegacyData,
    profile: Profile | None,
    registry: ProfileRegistry,
) -> CleanupInventory:
    """List known residual files; unknown files are shown but never selected."""
    authorized = cleanup_authorized(profile)
    status = str((profile.transition or {}).get("status") or "") if profile else ""
    transition = (profile.transition or {}) if profile else {}
    old_cache = str(transition.get("old_cache") or "")
    if old_cache and legacy.cache_dir:
        if Path(old_cache).expanduser().resolve(strict=False) != Path(
            legacy.cache_dir
        ).expanduser().resolve(strict=False):
            authorized = False
            status = "legacy_mismatch"
    allowed_root = (
        Path(legacy.cache_dir).expanduser().resolve(strict=False)
        if legacy.cache_dir else None
    )
    if legacy:
        open_targets, proc_checked, proc_limited = _open_targets()
    else:
        open_targets, proc_checked, proc_limited = set(), True, False
    items: list[CleanupItem] = []
    seen: set[Path] = set()

    def add(path: Path, category: str, reason: str, *,
            deletable: bool = False, related: list[Path] | None = None,
            root: Path | None = None, schema: str = "") -> None:
        try:
            key = path.resolve(strict=True)
        except OSError:
            key = path.resolve(strict=False)
        if key in seen:
            return
        seen.add(key)
        related = list(related or [])
        for rel in related:
            try:
                seen.add(Path(rel).resolve(strict=True))
            except OSError:
                pass
        identities: dict[str, tuple] = {}
        total = 0
        try:
            identities[str(path)] = _identity(path)
            total += _size(path)
        except OSError:
            pass
        for rel in related:
            try:
                identities[str(rel)] = _identity(rel)
                total += _size(rel)
            except OSError:
                pass
        items.append(CleanupItem(
            path=path, category=category, size=total, reason=reason,
            deletable=deletable, related=related, identity=identities,
            allowed_root=root, schema=schema,
        ))

    if legacy.settings_path:
        add(Path(legacy.settings_path), "config",
            "Old personal configuration; never selected by default.")

    for base, kind in (
        (legacy.catalog_db, "catalog"),
        (legacy.content_db, "content"),
    ):
        if base is None:
            continue
        base = Path(base)
        if not base.exists():
            continue
        base_real = base.resolve(strict=False)
        valid_root = allowed_root is not None and _inside(base_real, allowed_root)
        valid_file = (
            base.is_file() and not base.is_symlink()
            and valid_root and not _backup_path(base_real)
            and os.lstat(base).st_uid == os.getuid()
        )
        valid_schema = valid_file and _old_sqlite_kind(base, kind)
        related = _sidecars(base) if valid_file else []
        related_ok = all(
            rel.is_file() and not rel.is_symlink()
            and os.lstat(rel).st_uid == os.getuid()
            and not _backup_path(rel.resolve(strict=False))
            for rel in related
        )
        if not valid_schema:
            category = "backup" if _backup_path(base_real) else "unknown"
            add(base, category,
                "Not a verified published-format legacy index; preserved.")
            continue
        active = any(
            _known_path(p, allowed_root, open_targets) is False
            for p in [base, *related]
        )
        deletable = bool(authorized and related_ok and not active and proc_checked)
        if active:
            reason = "The old index is still open or in use; preserved."
        elif not proc_checked:
            reason = "Cannot verify that no old process has the index open; preserved."
        elif not related_ok:
            reason = "An auxiliary SQLite file is unsafe; the whole group is preserved."
        elif not authorized:
            reason = (
                "Legacy index; cleanup is disabled until the transition and "
                "effective library.db are validated."
            )
        else:
            reason = "Verified reconstructible legacy index, authorised for cleanup."
        add(base, "index", reason, deletable=deletable,
            related=related, root=allowed_root, schema=kind)

    if allowed_root and allowed_root.is_dir():
        try:
            children = sorted(allowed_root.iterdir())
        except OSError:
            children = []
        for child in children:
            if not child.is_file():
                continue
            if any(child.resolve(strict=False) == p.resolve(strict=False)
                   for p in seen):
                continue
            if child.is_symlink() or _backup_path(child.resolve(strict=False)):
                add(child, "backup" if _backup_path(child) else "unknown",
                    "Symlink or backup; preserved.")
            elif child.name.endswith("settings.json") or child.name.endswith("settings.json.bak"):
                add(child, "config", "Old personal configuration; preserved.")
            elif child.name in (
                "catalog.db", "content.db", "catalog.db-wal", "catalog.db-shm",
                "catalog.db-journal", "content.db-wal", "content.db-shm",
                "content.db-journal",
            ):
                add(child, "unknown",
                    "Unverified file with a legacy database name; preserved.")
            else:
                add(child, "unknown", "Unrecognised file; never removed automatically.")

    return CleanupInventory(
        items=items, authorized=authorized, status=status,
        proc_checked=proc_checked, proc_limited=proc_limited,
    )


def _active_paths(profile: Profile | None, registry: ProfileRegistry) -> set[Path]:
    paths = {
        registry.path.resolve(strict=False),
        registry.root.resolve(strict=False),
    }
    for item in registry.profiles:
        try:
            paths.add(registry.resolve_config(item))
            paths.add(registry.resolve_database(item))
        except Exception:
            continue
    if profile is not None:
        paths.update({
            profile.database_path.resolve(strict=False),
            profile.config_path.resolve(strict=False),
            profile.directory.resolve(strict=False),
        })
    return paths


def validate_item(
    item: CleanupItem,
    *,
    profile: Profile | None,
    registry: ProfileRegistry,
    modules_dir: str = "",
    allowed_root: str | Path | None = None,
    open_targets: set[Path] | None = None,
) -> Path:
    path = Path(item.path).expanduser()
    if path.is_symlink():
        raise CleanupError(f"refusing to delete a symlink: {path}")
    try:
        real = path.resolve(strict=True)
    except OSError as exc:
        raise CleanupError(f"cannot resolve cleanup item {path}: {exc}") from exc
    if not real.is_file():
        raise CleanupError(f"cleanup item is not a regular file: {real}")
    if not item.deletable or item.category != "index":
        raise CleanupError(f"cleanup item is not authorised: {real}")
    root = Path(allowed_root).expanduser().resolve(strict=False) if allowed_root else item.allowed_root
    if root is None:
        raise CleanupError(f"cleanup item has no authorised root: {real}")
    if not _inside(real, root) or _backup_path(real):
        raise CleanupError(f"cleanup item is outside the authorised legacy cache: {real}")
    st = os.lstat(real)
    if st.st_uid != os.getuid():
        raise CleanupError(f"cleanup item belongs to another user: {real}")
    expected = item.identity.get(str(path)) or item.identity.get(str(real))
    if expected is None or tuple(expected) != _identity(real):
        raise CleanupError(f"cleanup item changed since the inventory: {real}")
    actual_sidecars = {Path(p).resolve(strict=False) for p in _sidecars(real)}
    expected_sidecars = {
        Path(p).resolve(strict=False) for p in item.related
    }
    if actual_sidecars != expected_sidecars:
        raise CleanupError(
            f"SQLite auxiliary set changed since the inventory: {real}"
        )
    if open_targets is None:
        open_targets, complete, _limited = _open_targets()
        if not complete:
            raise CleanupError(
                "cannot verify that no process has the legacy index open"
            )
    if real in open_targets:
        raise CleanupError(f"cleanup item is open or in use: {real}")
    for active in _active_paths(profile, registry):
        if real == active or _inside(real, active):
            raise CleanupError(f"refusing to delete active data: {real}")
    if modules_dir:
        modules = Path(modules_dir).expanduser().resolve(strict=False)
        if real == modules or _inside(real, modules):
            raise CleanupError(f"refusing to delete a modules file: {real}")
    for rel in item.related:
        rel = Path(rel)
        if rel.is_symlink():
            raise CleanupError(f"refusing to delete symlink auxiliary: {rel}")
        if not rel.is_file():
            raise CleanupError(f"auxiliary SQLite file is missing: {rel}")
        rel_real = rel.resolve(strict=True)
        if not _inside(rel_real, root) or _backup_path(rel_real):
            raise CleanupError(f"auxiliary SQLite file is outside the cache: {rel_real}")
        if os.lstat(rel).st_uid != os.getuid():
            raise CleanupError(f"auxiliary belongs to another user: {rel}")
        exp = item.identity.get(str(rel)) or item.identity.get(str(rel_real))
        if exp is None or tuple(exp) != _identity(rel):
            raise CleanupError(f"auxiliary changed since the inventory: {rel}")
        if rel_real in open_targets:
            raise CleanupError(f"auxiliary SQLite file is in use: {rel_real}")
        for active in _active_paths(profile, registry):
            if rel_real == active or _inside(rel_real, active):
                raise CleanupError(f"refusing to delete active data: {rel_real}")
    return real


def delete_items(
    items: list[CleanupItem],
    *,
    profile: Profile | None,
    registry: ProfileRegistry,
    modules_dir: str = "",
    allowed_root: str | Path | None = None,
    legacy: LegacyData | None = None,
    use_trash: bool = False,
) -> dict:
    """Delete an explicit inventory; revalidate everything immediately before each item."""
    selected_bytes = sum(item.size for item in items)
    removed: list[Path] = []
    trashed: list[Path] = []
    permanently_deleted: list[Path] = []
    failed: list[tuple[Path, str]] = []
    partial: list[dict] = []
    trash_bytes = 0
    permanent_bytes = 0
    failed_bytes = 0
    root = Path(allowed_root).expanduser().resolve(strict=False) if allowed_root else (
        Path(legacy.cache_dir).expanduser().resolve(strict=False)
        if legacy is not None and legacy.cache_dir else None
    )
    transition = (profile.transition or {}) if profile else {}
    old_cache = str(transition.get("old_cache") or "")

    def check_authorized() -> None:
        if not cleanup_authorized(profile):
            raise CleanupError("the transition or library.db is no longer validated")
        if root is None:
            raise CleanupError("no authorised legacy cache root")
        if legacy is not None and legacy.cache_dir:
            if Path(legacy.cache_dir).expanduser().resolve(strict=False) != root:
                raise CleanupError("the legacy cache provenance does not match")
        if old_cache and Path(old_cache).expanduser().resolve(strict=False) != root:
            raise CleanupError("the transition old_cache does not match the inventory")

    for item in items:
        try:
            check_authorized()
            real = validate_item(
                item, profile=profile, registry=registry,
                modules_dir=modules_dir, allowed_root=root,
            )
            paths = [real]
            for rel in item.related:
                paths.append(Path(rel).resolve(strict=True))
            size = sum(_size(path) for path in paths)
            if use_trash:
                if not shutil.which("gio"):
                    raise CleanupError(
                        "desktop trash is not available; nothing was deleted"
                    )
                result = subprocess.run(
                    ["gio", "trash", "--", *[str(path) for path in paths]],
                    text=True, capture_output=True, timeout=60,
                )
                if result.returncode != 0:
                    affected = [p for p in paths if not p.exists()]
                    remaining = [p for p in paths if p.exists()]
                    partial.append({
                        "path": str(item.path),
                        "affected": [str(p) for p in affected],
                        "remaining": [str(p) for p in remaining],
                        "error": result.stderr.strip() or "gio trash failed",
                    })
                    failed_bytes += sum(_size(p) for p in affected)
                    raise CleanupError(result.stderr.strip() or "gio trash failed")
                trash_bytes += size
                trashed.append(real)
                removed.append(real)
            else:
                affected: list[Path] = []
                try:
                    for path in paths:
                        os.unlink(path)
                        affected.append(path)
                except OSError as exc:
                    remaining = [p for p in paths if p.exists()]
                    partial.append({
                        "path": str(item.path),
                        "affected": [str(p) for p in affected],
                        "remaining": [str(p) for p in remaining],
                        "error": str(exc),
                    })
                    failed_bytes += sum(_size(p) for p in affected)
                    raise CleanupError(str(exc)) from exc
                permanent_bytes += size
                permanently_deleted.append(real)
                removed.append(real)
        except Exception as exc:  # noqa: BLE001 - reported to the UI
            failed.append((item.path, str(exc)))
            if not any(p.get("path") == str(item.path) for p in partial):
                try:
                    failed_bytes += sum(
                        _size(Path(p)) for p in [item.path, *item.related]
                    )
                except OSError:
                    pass
    return {
        "removed": removed,
        "trashed": trashed,
        "permanently_deleted": permanently_deleted,
        "failed": failed,
        "partial": partial,
        "selected_bytes": selected_bytes,
        "trash_bytes": trash_bytes,
        "permanent_bytes": permanent_bytes,
        "recovered_bytes": permanent_bytes,
        "failed_bytes": failed_bytes,
        "bytes": trash_bytes + permanent_bytes,
    }
