"""Local profiles: registry, config and library database binding.

A profile is a local configuration/storage space, not an operating-system
account.  The registry (``profiles.json``) is the authoritative index of
profile UUIDs, names, config paths and database paths.  ``config.json`` owns
the modules folder and personal preferences; ``library.db`` owns its own
profile UUID/environment binding.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import tempfile
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .library import LibraryDB, LibraryError
from .runtime import DEV, PROD, TEST, RuntimeEnvironment, linux_user_name

REGISTRY_FORMAT = 1
CONFIG_FORMAT = 1
PROFILES_DIR = "profiles"
REGISTRY_NAME = "profiles.json"
CONFIG_NAME = "config.json"
UPDATES_NAME = "updates.json"
LOCK_NAME = ".profiles.lock"
BAD_NAME = re.compile(r"[^a-z0-9._-]+")


class ProfileError(RuntimeError):
    """A profile cannot be loaded, created or trusted."""


@dataclass
class Profile:
    uuid: str
    name: str
    environment: str
    config_path: Path
    database_path: Path
    modules_dir: str = ""
    preferences: dict = field(default_factory=dict)
    transition: dict = field(default_factory=dict)

    @property
    def directory(self) -> Path:
        return self.config_path.parent

    @property
    def updates_path(self) -> Path:
        return self.directory / UPDATES_NAME


def _slug(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.strip().lower().replace(" ", "-")
    text = BAD_NAME.sub("-", text)
    text = re.sub(r"-+", "-", text).strip("-._")
    if not text or text in (".", ".."):
        text = f"profile-{os.getuid()}"
    return text[:64]


def _atomic_json(path: Path, data: dict, *, backup: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        if backup and path.exists():
            try:
                shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
            except OSError:
                pass
        os.replace(tmp, path)
        try:
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _read_json(path: Path, kind: str) -> dict | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ProfileError(f"cannot read {kind} {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ProfileError(f"invalid JSON in {kind} {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProfileError(f"{kind} {path} must contain an object")
    return data


def _read_json_with_backup(path: Path, kind: str) -> dict | None:
    try:
        return _read_json(path, kind)
    except ProfileError:
        backup = path.with_suffix(path.suffix + ".bak")
        try:
            return _read_json(backup, f"{kind} backup")
        except ProfileError:
            raise


class ProfileRegistry:
    """The small, permanent registry for one environment."""

    def __init__(self, environment: RuntimeEnvironment):
        if environment.kind not in (PROD, DEV, TEST):
            raise ProfileError(
                f"cannot open a profile registry in an {environment.kind} runtime"
            )
        self.environment = environment
        self.root = Path(environment.registry_root)
        self.path = self.root / REGISTRY_NAME
        self._profiles: list[dict] = []
        self._active: str | None = None
        self._format = REGISTRY_FORMAT
        self._loaded = False

    # ── loading / saving ─────────────────────────────────────────────────
    def load(self) -> "ProfileRegistry":
        data = _read_json_with_backup(self.path, "profile registry")
        if data is None:
            self._profiles = []
            self._active = None
            self._loaded = True
            return self
        if int(data.get("format", 0)) != REGISTRY_FORMAT:
            raise ProfileError(
                f"unsupported profile registry format in {self.path}"
            )
        if data.get("environment") != self.environment.kind:
            raise ProfileError(
                f"profile registry {self.path} belongs to "
                f"{data.get('environment')!r}, not {self.environment.kind!r}"
            )
        profiles = data.get("profiles")
        if not isinstance(profiles, list):
            raise ProfileError(f"profiles must be a list in {self.path}")
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        for item in profiles:
            if not isinstance(item, dict):
                raise ProfileError(f"invalid profile entry in {self.path}")
            pid = str(item.get("uuid") or "")
            name = str(item.get("name") or "")
            if not pid or not name:
                raise ProfileError(f"profile without uuid/name in {self.path}")
            if pid in seen_ids:
                raise ProfileError(f"duplicate profile uuid {pid} in {self.path}")
            if name.casefold() in seen_names:
                raise ProfileError(f"duplicate profile name {name!r} in {self.path}")
            seen_ids.add(pid)
            seen_names.add(name.casefold())
        self._profiles = [dict(item) for item in profiles]
        self._active = str(data.get("active") or "") or None
        self._loaded = True
        return self

    def save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        lock_path = self.root / LOCK_NAME
        lock = lock_path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            _atomic_json(self.path, {
                "format": REGISTRY_FORMAT,
                "environment": self.environment.kind,
                "active": self._active,
                "profiles": self._profiles,
            })
        finally:
            try:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            finally:
                lock.close()

    # ── access ───────────────────────────────────────────────────────────
    @property
    def profiles(self) -> list[dict]:
        return [dict(item) for item in self._profiles]

    @property
    def active(self) -> str | None:
        return self._active

    def get(self, key: str) -> dict | None:
        key = (key or "").strip()
        for item in self._profiles:
            if item.get("uuid") == key or item.get("name", "").casefold() == key.casefold():
                return dict(item)
        return None

    def by_uuid(self, profile_uuid: str) -> dict | None:
        item = self._item(profile_uuid)
        return dict(item) if item is not None else None

    def _item(self, profile_uuid: str) -> dict | None:
        for item in self._profiles:
            if item.get("uuid") == profile_uuid:
                return item
        return None

    def set_active(self, profile_uuid: str) -> None:
        if self.by_uuid(profile_uuid) is None:
            raise ProfileError(f"unknown profile uuid: {profile_uuid}")
        self._active = profile_uuid
        self.save()

    def resolve_config(self, item: dict) -> Path:
        raw = str(item.get("config") or "")
        if not raw:
            raise ProfileError("profile config path is empty")
        path = (self.root / raw).resolve(strict=False)
        if self.root.resolve(strict=False) not in path.parents:
            raise ProfileError(f"profile config escapes the registry: {raw}")
        return path

    def resolve_database(self, item: dict) -> Path:
        raw = str(item.get("database") or "")
        if not raw:
            raise ProfileError("profile database path is empty")
        path = Path(raw).expanduser()
        if not path.is_absolute():
            raise ProfileError(f"profile database path must be absolute: {raw}")
        return path.resolve(strict=False)

    def open(self, key: str) -> Profile:
        item = self.get(key)
        if item is None:
            raise ProfileError(f"unknown profile: {key}")
        config_path = self.resolve_config(item)
        database_path = self.resolve_database(item)
        data = _read_json_with_backup(config_path, "profile config")
        if data is None:
            raise ProfileError(f"profile config is missing: {config_path}")
        if int(data.get("format", 0)) != CONFIG_FORMAT:
            raise ProfileError(f"unsupported profile config format: {config_path}")
        if str(data.get("profile_uuid") or "") != item["uuid"]:
            raise ProfileError(
                f"profile config UUID does not match the registry: {config_path}"
            )
        if not database_path.is_file():
            raise ProfileError(f"profile database is missing: {database_path}")
        try:
            db = LibraryDB(database_path, create=False, read_only=True)
            try:
                if db.profile_uuid != item["uuid"]:
                    raise ProfileError(
                        f"profile UUID mismatch in {database_path}"
                    )
                if db.environment != self.environment.kind:
                    raise ProfileError(
                        f"profile environment mismatch in {database_path}: "
                        f"{db.environment!r}"
                    )
            finally:
                db.close()
        except LibraryError as exc:
            raise ProfileError(f"cannot verify profile database: {exc}") from exc
        modules_dir = str(data.get("modules_dir") or "")
        preferences = data.get("preferences")
        if not isinstance(preferences, dict):
            preferences = {}
        transition = data.get("transition")
        if not isinstance(transition, dict):
            transition = {}
        return Profile(
            uuid=item["uuid"],
            name=item["name"],
            environment=self.environment.kind,
            config_path=config_path,
            database_path=database_path,
            modules_dir=modules_dir,
            preferences=preferences,
            transition=transition,
        )

    # ── creation ─────────────────────────────────────────────────────────
    def propose_name(self, base: str | None = None) -> str:
        base = base or linux_user_name()
        if self.environment.kind == DEV and not base.endswith("-dev"):
            base = f"{base}-dev"
        candidate = base
        n = 1
        while self.get(candidate) is not None:
            n += 1
            candidate = f"{base}-{n}"
        return candidate

    def create(
        self,
        *,
        name: str,
        modules_dir: str,
        database_path: str | Path | None = None,
        preferences: dict | None = None,
        profile_uuid: str | None = None,
    ) -> Profile:
        if self.get(name) is not None:
            raise ProfileError(f"profile name already exists: {name}")
        pid = profile_uuid or str(uuid.uuid4())
        if self.by_uuid(pid) is not None:
            raise ProfileError(f"profile uuid already exists: {pid}")
        slug = _slug(name)
        if self.get(slug) is not None:
            slug = f"{slug}-{pid[:8]}"
        profile_dir = self.root / PROFILES_DIR / slug
        if profile_dir.exists():
            raise ProfileError(f"profile directory already exists: {profile_dir}")
        config_path = profile_dir / CONFIG_NAME
        if database_path is None:
            database_path = profile_dir / "library.db"
        db_path = Path(database_path).expanduser()
        if not db_path.is_absolute():
            raise ProfileError("profile database path must be absolute")
        db_path = db_path.resolve(strict=False)
        if db_path.exists():
            raise ProfileError(f"profile database already exists: {db_path}")
        config = {
            "format": CONFIG_FORMAT,
            "profile_uuid": pid,
            "modules_dir": modules_dir,
            "preferences": preferences or {},
            "transition": {},
        }
        created_dir = False
        try:
            profile_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
            created_dir = True
            _atomic_json(config_path, config, backup=False)
            db = LibraryDB(
                db_path, create=True, profile_uuid=pid,
                environment=self.environment.kind,
            )
            db.quick_check()
            db.close()
            item = {
                "uuid": pid,
                "name": name,
                "config": str(config_path.relative_to(self.root)),
                "database": str(db_path),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "last_used_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            self._profiles.append(item)
            self._active = pid
            self.save()
            return Profile(
                uuid=pid, name=name, environment=self.environment.kind,
                config_path=config_path, database_path=db_path,
                modules_dir=modules_dir, preferences=preferences or {},
            )
        except Exception:
            self._profiles = [p for p in self._profiles if p.get("uuid") != pid]
            if created_dir:
                shutil.rmtree(profile_dir, ignore_errors=True)
            raise

    def save_profile(self, profile: Profile, *, preferences: dict | None = None,
                     modules_dir: str | None = None,
                     transition: dict | None = None) -> None:
        item = self._item(profile.uuid)
        if item is None:
            raise ProfileError(f"unknown profile: {profile.uuid}")
        data = _read_json_with_backup(profile.config_path, "profile config")
        if data is None:
            data = {
                "format": CONFIG_FORMAT,
                "profile_uuid": profile.uuid,
            }
        data["format"] = CONFIG_FORMAT
        data["profile_uuid"] = profile.uuid
        if modules_dir is not None:
            data["modules_dir"] = modules_dir
        else:
            data.setdefault("modules_dir", profile.modules_dir)
        if preferences is not None:
            data["preferences"] = preferences
        elif "preferences" not in data:
            data["preferences"] = profile.preferences
        if transition is not None:
            data["transition"] = transition
        elif "transition" not in data:
            data["transition"] = profile.transition
        _atomic_json(profile.config_path, data)
        item["last_used_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.save()

    def update_database(self, profile: Profile, database_path: str | Path) -> None:
        item = self._item(profile.uuid)
        if item is None:
            raise ProfileError(f"unknown profile: {profile.uuid}")
        path = Path(database_path).expanduser().resolve(strict=False)
        item["database"] = str(path)
        self.save()
        profile.database_path = path

    def rename(self, profile: Profile, name: str) -> None:
        if not name.strip():
            raise ProfileError("profile name cannot be empty")
        other = self.get(name)
        if other is not None and other["uuid"] != profile.uuid:
            raise ProfileError(f"profile name already exists: {name}")
        item = self._item(profile.uuid)
        if item is None:
            raise ProfileError(f"unknown profile: {profile.uuid}")
        item["name"] = name
        profile.name = name
        self.save()


def registry_for(environment: RuntimeEnvironment) -> ProfileRegistry:
    return ProfileRegistry(environment).load()
