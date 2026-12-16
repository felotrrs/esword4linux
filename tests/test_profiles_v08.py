"""v0.8.0 runtime detection, profile registry and storage moves."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import esword4linux.core.runtime as runtime
from esword4linux.config import Settings
from esword4linux.core.profiles import ProfileError, ProfileRegistry
from esword4linux.core.runtime import (
    AMBIGUOUS,
    DEV,
    PROD,
    TEST,
    RuntimeEnvironment,
    detect_environment,
)
from esword4linux.core.storage import StorageError, move_database


def _env(tmp_path: Path, kind: str = PROD) -> RuntimeEnvironment:
    return RuntimeEnvironment(
        kind=kind,
        registry_root=tmp_path / kind,
        home=tmp_path / "home",
        xdg_config_home=tmp_path / "xdg-config",
        xdg_data_home=tmp_path / "xdg-data",
        xdg_cache_home=tmp_path / "xdg-cache",
    )


def _registry(tmp_path: Path, kind: str = PROD) -> ProfileRegistry:
    return ProfileRegistry(_env(tmp_path, kind)).load()


def _modules(tmp_path: Path) -> str:
    path = tmp_path / "modules"
    path.mkdir(exist_ok=True)
    return str(path)


def test_runtime_source_checkout_is_dev(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime.config, "_source_checkout", lambda: tmp_path / "repo")
    monkeypatch.setattr(runtime, "find_install_marker", lambda values=None: None)
    env = detect_environment({
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    })
    assert env.kind == DEV
    assert env.registry_root == (tmp_path / "repo" / ".esword4linux").resolve()
    assert env.default_profile_name.endswith("-dev")


def test_runtime_install_marker_is_prod(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    root.mkdir()
    (root / "install.json").write_text(json.dumps({
        "format": 1, "app": "esword4linux", "environment": "prod",
        "origin": "deb", "version": "0.8.0-3",
    }))
    monkeypatch.setattr(runtime.config, "_source_checkout", lambda: None)
    monkeypatch.setattr(
        runtime, "_package_file",
        lambda: root / "app" / "esword4linux" / "core" / "runtime.py",
    )
    env = detect_environment({
        "HOME": str(tmp_path / "home"),
        "ESWORD4LINUX_ROOT": str(root),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    })
    assert env.kind == PROD
    assert env.marker == root / "install.json"
    assert env.registry_root == (tmp_path / "home" / ".esword4linux").resolve()


def test_runtime_ambiguous_is_not_writable(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime.config, "_source_checkout", lambda: None)
    monkeypatch.setattr(runtime.config, "runtime_origin", lambda: "ambiguous")
    monkeypatch.setattr(runtime.sys, "prefix", runtime.sys.base_prefix)
    monkeypatch.setattr(runtime, "find_install_marker", lambda values=None: None)
    env = detect_environment({
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    })
    assert env.kind == AMBIGUOUS
    assert env.writable is False


def test_runtime_test_session_is_ephemeral():
    from esword4linux.config import current_context, session_environ

    context = current_context()
    env = detect_environment(session_environ(context))
    assert env.kind == TEST
    assert context.session_root is not None
    assert env.registry_root.is_relative_to(context.session_root)


def test_profile_registry_create_reload_and_preferences(tmp_path):
    registry = _registry(tmp_path)
    profile = registry.create(
        name="felipe", modules_dir=_modules(tmp_path)
    )
    assert profile.config_path.is_file()
    assert profile.database_path.is_file()
    assert registry.active == profile.uuid
    db = sqlite3.connect(profile.database_path)
    try:
        meta = dict(db.execute("SELECT key,value FROM meta"))
        assert meta["profile_uuid"] == profile.uuid
        assert meta["environment"] == PROD
    finally:
        db.close()
    settings = Settings.from_profile(profile, registry)
    settings.theme = "dark"
    settings.resources_dir = _modules(tmp_path)
    settings.save()
    again = _registry(tmp_path).open(profile.uuid)
    assert again.preferences["theme"] == "dark"
    assert again.modules_dir == _modules(tmp_path)
    assert Settings.from_profile(again, registry).library_db == profile.database_path


def test_profile_name_collision_is_stable(tmp_path):
    registry = _registry(tmp_path)
    registry.create(name="felipe", modules_dir=_modules(tmp_path))
    assert registry.propose_name("felipe") == "felipe-2"
    assert registry.propose_name("felipe") == "felipe-2"


def test_profile_uuid_or_environment_mismatch_is_rejected(tmp_path):
    registry = _registry(tmp_path)
    profile = registry.create(name="felipe", modules_dir=_modules(tmp_path))
    db = sqlite3.connect(profile.database_path)
    try:
        db.execute("UPDATE meta SET value='dev' WHERE key='environment'")
        db.commit()
    finally:
        db.close()
    with pytest.raises(ProfileError):
        registry.open(profile.uuid)


def test_profile_config_uuid_mismatch_is_rejected(tmp_path):
    registry = _registry(tmp_path)
    profile = registry.create(name="felipe", modules_dir=_modules(tmp_path))
    data = json.loads(profile.config_path.read_text())
    data["profile_uuid"] = "00000000-0000-0000-0000-000000000000"
    profile.config_path.write_text(json.dumps(data))
    with pytest.raises(ProfileError):
        registry.open(profile.uuid)


def test_move_database_keeps_source_and_updates_registry(tmp_path):
    registry = _registry(tmp_path)
    profile = registry.create(name="felipe", modules_dir=_modules(tmp_path))
    source = profile.database_path
    destination = tmp_path / "other" / "felipe" / "library.db"
    moved = move_database(
        source, destination, profile_uuid=profile.uuid, environment=PROD
    )
    assert moved == destination.resolve()
    assert source.is_file()
    assert destination.is_file()
    registry.update_database(profile, destination)
    assert _registry(tmp_path).open(profile.uuid).database_path == destination.resolve()


def test_move_database_refuses_existing_destination(tmp_path):
    registry = _registry(tmp_path)
    profile = registry.create(name="felipe", modules_dir=_modules(tmp_path))
    destination = tmp_path / "copy.db"
    destination.write_bytes(b"keep")
    with pytest.raises(StorageError):
        move_database(
            profile.database_path, destination,
            profile_uuid=profile.uuid, environment=PROD,
        )
    assert destination.read_bytes() == b"keep"


def test_ambiguous_environment_cannot_create_registry(tmp_path):
    with pytest.raises(ProfileError):
        ProfileRegistry(_env(tmp_path, AMBIGUOUS))


def test_shared_storage_uses_independent_databases(tmp_path):
    registry = _registry(tmp_path)
    modules = _modules(tmp_path)
    shared = tmp_path / "shared" / ".esword4linux"
    one = registry.create(
        name="felipe", modules_dir=modules,
        database_path=shared / "felipe" / "library.db",
    )
    two = registry.create(
        name="felipe-dev", modules_dir=modules,
        database_path=shared / "felipe-dev" / "library.db",
    )
    assert one.database_path != two.database_path
    assert one.uuid != two.uuid
    assert one.database_path.is_file() and two.database_path.is_file()
    assert registry.open(one.uuid).database_path == one.database_path
    assert registry.open(two.uuid).database_path == two.database_path


def test_prod_and_dev_can_share_modules_without_sharing_database(tmp_path):
    modules = _modules(tmp_path)
    prod = _registry(tmp_path, PROD)
    dev = _registry(tmp_path, DEV)
    p = prod.create(name="felipe", modules_dir=modules)
    d = dev.create(name="felipe-dev", modules_dir=modules)
    assert p.database_path != d.database_path
    assert prod.open(p.uuid).modules_dir == modules
    assert dev.open(d.uuid).modules_dir == modules


def test_missing_profile_database_is_not_created(tmp_path):
    registry = _registry(tmp_path)
    profile = registry.create(name="felipe", modules_dir=_modules(tmp_path))
    profile.database_path.unlink()
    with pytest.raises(ProfileError):
        registry.open(profile.uuid)
    assert not profile.database_path.exists()
