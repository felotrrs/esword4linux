"""Phase 4C negative isolation tests (R01-R15).

These tests use real subprocesses for session inheritance and a real
multiprocessing barrier for the marker race. Synthetic modules only; the
owner's settings, caches and modules are never written.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import subprocess
import sys
from pathlib import Path

import pytest

import esword4linux.config as config
from esword4linux.config import (
    PROFILE_MARKER,
    TEST_SESSION_ENV,
    TEST_SESSION_MARKER,
    ConfigError,
    RuntimeContext,
    Settings,
    SettingsError,
    cleanup_test_session,
    context_for,
    create_test_session,
    current_context,
    session_environ,
    validate_path_for_profile,
)

REPO = Path(__file__).resolve().parents[1]


def _profile_context(
    root: Path,
    profile: str,
    *,
    source: str | None = None,
) -> RuntimeContext:
    config_home = root / "config"
    cache_home = root / "cache"
    suffix = "esword4linux" if profile == "prod" else f"esword4linux-{profile}"
    config_dir = config_home / suffix
    return RuntimeContext(
        profile=profile,
        config_dir=config_dir,
        settings_file=config_dir / "settings.json",
        cache_dir=cache_home / suffix,
        source=source or ("installed" if profile == "prod" else "source"),
        home=root / "home",
        xdg_config_home=config_home,
        xdg_cache_home=cache_home,
    )


def _write_marker(directory: Path, value: str) -> None:
    marker = directory / PROFILE_MARKER
    marker.write_text(value + "\n", encoding="utf-8")
    marker.chmod(0o600)


def _run_python(code: str, *, cwd: Path) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO / "src")
    return subprocess.run(
        [sys.executable, "-B", "-c", code],
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )


# R01
def test_r01_independent_sessions_cannot_share_roots(tmp_path):
    first = create_test_session(root=tmp_path / "first")
    second = create_test_session(root=tmp_path / "second")
    try:
        env_first = session_environ(first)
        with pytest.raises(ConfigError):
            context_for(
                "test",
                environ={**env_first, TEST_SESSION_ENV: second.session_token},
            )
        missing_token = dict(env_first)
        missing_token.pop(TEST_SESSION_ENV)
        with pytest.raises(ConfigError):
            context_for("test", environ=missing_token)
    finally:
        cleanup_test_session(first)
        cleanup_test_session(second)


# R02
def test_r02_authorized_subprocess_uses_the_session(tmp_path):
    context = current_context()
    assert context.session_root is not None
    result = _run_python(
        "from esword4linux.config import Settings; "
        "from esword4linux.core.catalog import Catalog; "
        "s=Settings(); s.save(); c=Catalog(s.catalog_db); c.close(); "
        "print(s.profile); print(s.settings_file); print(s.catalog_db)",
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "test"
    for line in lines[1:]:
        assert Path(line).is_relative_to(context.session_root)
    assert Path(lines[1]).exists()
    assert Path(lines[2]).exists()


# R03
def test_r03_cleanup_refuses_a_foreign_marker(tmp_path, independent_root):
    session = create_test_session(root=independent_root / "session")
    root = session.session_root
    assert root is not None
    marker = root / TEST_SESSION_MARKER
    marker.write_text("0" * 32 + "\n", encoding="utf-8")
    marker.chmod(0o600)
    with pytest.raises(SettingsError):
        cleanup_test_session(session)
    assert root.exists()
    marker.write_text(session.session_token + "\n", encoding="utf-8")
    marker.chmod(0o600)
    cleanup_test_session(session)
    assert not root.exists()


# R04
def test_r04_test_rejects_external_cache(tmp_path, independent_root):
    external = independent_root / "external-cache"
    settings = Settings(cache_dir=str(external))
    with pytest.raises(SettingsError):
        _ = settings.cache_path
    assert not external.exists()


# R05
def test_r05_test_rejects_symlinks_to_external_writes(
    tmp_path, independent_root
):
    context = current_context()
    assert context.session_root is not None
    external = independent_root / "external-cache"
    external.mkdir()
    (external / "catalog.db").write_bytes(b"protected")
    link = context.session_root / "linked-cache"
    link.symlink_to(external)
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(link)).cache_path
    assert (external / "catalog.db").read_bytes() == b"protected"
    assert not (external / PROFILE_MARKER).exists()

    safe = context.session_root / "safe-cache"
    safe.mkdir()
    settings = Settings(cache_dir=str(safe))
    assert settings.cache_path == safe.resolve()
    target = independent_root / "external.db"
    target.write_bytes(b"protected-db")
    (safe / "library.db").symlink_to(target)
    with pytest.raises(SettingsError):
        _ = settings.catalog_db
    assert target.read_bytes() == b"protected-db"


# R06
def test_r06_dev_rejects_unmarked_catalog(tmp_path, independent_root, monkeypatch):
    dev = _profile_context(independent_root, "dev")
    cache = independent_root / "dev-cache"
    cache.mkdir()
    (cache / "catalog.db").write_bytes(b"catalog")
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", dev, raising=False)
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(cache)).cache_path
    assert not (cache / PROFILE_MARKER).exists()
    assert (cache / "catalog.db").read_bytes() == b"catalog"


# R07
def test_r07_dev_rejects_unmarked_content(tmp_path, independent_root, monkeypatch):
    dev = _profile_context(independent_root, "dev")
    cache = independent_root / "dev-cache"
    cache.mkdir()
    (cache / "content.db").write_bytes(b"content")
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", dev, raising=False)
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(cache)).cache_path
    assert not (cache / PROFILE_MARKER).exists()
    assert (cache / "content.db").read_bytes() == b"content"


# R08
def test_r08_test_rejects_unknown_historical_indexes(
    tmp_path, independent_root
):
    historical = independent_root / "historical"
    historical.mkdir()
    (historical / "catalog.db").write_bytes(b"catalog")
    (historical / "content.db").write_bytes(b"content")
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(historical)).cache_path
    assert not (historical / PROFILE_MARKER).exists()
    assert (historical / "catalog.db").read_bytes() == b"catalog"


# R09
def test_r09_incompatible_ancestor_marker_blocks_subdirectories(
    independent_root, monkeypatch
):
    dev = _profile_context(independent_root, "dev")
    parent = independent_root / "parent"
    parent.mkdir()
    _write_marker(parent, "prod")
    child = parent / "cache"
    child.mkdir()
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", dev, raising=False)
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(child)).cache_path
    assert not (child / PROFILE_MARKER).exists()
    assert not (child / "catalog.db").exists()


def test_invalid_and_unreadable_markers_are_rejected(independent_root):
    dev = _profile_context(independent_root, "dev")
    parent = independent_root / "invalid-parent"
    parent.mkdir()
    _write_marker(parent, "not-a-profile")
    child = parent / "cache"
    child.mkdir()
    with pytest.raises(SettingsError):
        validate_path_for_profile(child, "cache directory", dev)

    parent2 = independent_root / "unreadable-parent"
    parent2.mkdir()
    _write_marker(parent2, "dev")
    (parent2 / PROFILE_MARKER).chmod(0o000)
    child2 = parent2 / "cache"
    child2.mkdir()
    with pytest.raises(SettingsError):
        validate_path_for_profile(child2, "cache directory", dev)


def test_test_rejects_symlinked_settings(tmp_path, independent_root):
    context = current_context()
    assert context.session_root is not None
    external = independent_root / "external-settings.json"
    external.write_text('{"resources_dir": ""}', encoding="utf-8")
    context.config_dir.mkdir(parents=True, exist_ok=True)
    link = context.settings_file
    link.symlink_to(external)
    with pytest.raises(SettingsError):
        Settings.load()
    assert external.read_text(encoding="utf-8") == '{"resources_dir": ""}'


# R10
def test_r10_marker_creation_failure_blocks_indexes(
    independent_root, monkeypatch
):
    dev = _profile_context(independent_root, "dev")
    cache = independent_root / "new-cache"
    cache.mkdir()
    real_open = config.os.open

    def fail_marker(path, flags, mode=0o777):
        if Path(path).name == PROFILE_MARKER:
            raise OSError("simulated marker failure")
        return real_open(path, flags, mode)

    monkeypatch.setattr(config.os, "open", fail_marker)
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", dev, raising=False)
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(cache)).cache_path
    assert not (cache / "catalog.db").exists()
    assert not (cache / "content.db").exists()


def _claim_marker(cache, context, barrier, results):
    from esword4linux.config import _ensure_ownership

    barrier.wait(timeout=10)
    try:
        _ensure_ownership(Path(cache), context, strict=True)
    except Exception as exc:  # noqa: BLE001 - report the type only
        results.put(type(exc).__name__)
    else:
        results.put("ok")


# R11
def test_r11_concurrent_marker_creation_cannot_change_owner(
    tmp_path, independent_root
):
    session = create_test_session(root=independent_root / "race-session")
    try:
        cache = session.session_root / "race-cache"
        cache.mkdir()
        dev = _profile_context(independent_root, "dev")
        ctx = mp.get_context("spawn")
        barrier = ctx.Barrier(2)
        results = ctx.Queue()
        processes = [
            ctx.Process(target=_claim_marker, args=(cache, dev, barrier, results)),
            ctx.Process(target=_claim_marker, args=(cache, session, barrier, results)),
        ]
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=20)
            assert process.exitcode == 0
        outcome = sorted([results.get(timeout=5), results.get(timeout=5)])
        assert outcome == ["SettingsError", "ok"]
        marker = (cache / PROFILE_MARKER).read_text(encoding="utf-8").strip()
        assert marker in {"dev", "test"}
        assert (cache / PROFILE_MARKER).stat().st_mode & 0o022 == 0
        assert not (cache / "catalog.db").exists()
    finally:
        cleanup_test_session(session)


# R12
def test_r12_environment_changes_do_not_change_the_active_context(
    independent_root, monkeypatch
):
    env = {
        "XDG_CONFIG_HOME": str(independent_root / "config"),
        "XDG_CACHE_HOME": str(independent_root / "cache"),
    }
    dev = context_for("dev", environ=env)
    roots = dev.protection_roots
    config_dir = dev.config_dir
    cache_dir = dev.cache_dir
    prod_cache = Path(env["XDG_CACHE_HOME"]) / "esword4linux"
    prod_cache.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(independent_root / "other-config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(independent_root / "other-cache"))
    assert dev.protection_roots == roots
    assert dev.config_dir == config_dir
    assert dev.cache_dir == cache_dir
    with pytest.raises(SettingsError):
        validate_path_for_profile(prod_cache, "cache directory", dev)


# R13
def test_r13_explicit_context_cannot_use_another_profile(
    independent_root,
):
    xdg_config = independent_root / "config"
    xdg_cache = independent_root / "cache"
    prod_cache = xdg_cache / "esword4linux"
    prod_cache.mkdir(parents=True)
    context = RuntimeContext(
        profile="dev",
        config_dir=xdg_config / "esword4linux-dev",
        settings_file=xdg_config / "esword4linux-dev" / "settings.json",
        cache_dir=xdg_cache / "esword4linux-dev",
        source="source",
        home=independent_root / "home",
        xdg_config_home=xdg_config,
        xdg_cache_home=xdg_cache,
    )
    with pytest.raises(SettingsError):
        validate_path_for_profile(prod_cache, "cache directory", context)


# R14
def test_r14_prod_keeps_historical_unmarked_cache(independent_root):
    prod = _profile_context(independent_root, "prod", source="installed")
    historical = independent_root / "historical-cache"
    historical.mkdir()
    catalog = historical / "catalog.db"
    content = historical / "content.db"
    catalog.write_bytes(b"historical-catalog")
    content.write_bytes(b"historical-content")
    prod.settings_file.parent.mkdir(parents=True)
    prod.settings_file.write_text(
        json.dumps(
            {
                "cache_dir": str(historical),
                "resources_dir": str(independent_root / "modules"),
            }
        ),
        encoding="utf-8",
    )
    loaded = Settings.load(context=prod)
    assert loaded.cache_path == historical.resolve()
    assert not (historical / PROFILE_MARKER).exists()
    assert catalog.read_bytes() == b"historical-catalog"
    assert content.read_bytes() == b"historical-content"


# R15
def test_r15_protected_data_is_never_touched(independent_root):
    protected = independent_root / "protected"
    protected.mkdir()
    files = {
        "catalog.db": b"protected-catalog",
        "content.db": b"protected-content",
        "settings.json": b'{"cache_dir": "protected"}',
    }
    for name, data in files.items():
        (protected / name).write_bytes(data)
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(protected)).cache_path
    for name, data in files.items():
        assert (protected / name).read_bytes() == data
    assert not (protected / PROFILE_MARKER).exists()


def test_test_session_tool_creates_a_valid_session(tmp_path, independent_root):
    root = independent_root / "tool-session"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(REPO / "tools" / "test_session.py"),
            "--root",
            str(root),
        ],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    env = {}
    for line in result.stdout.splitlines():
        if line.startswith("export "):
            key, value = line[len("export "):].split("=", 1)
            env[key] = value.strip("'\"")
    context = context_for("test", environ=env)
    assert context.session_root == root.resolve()
    assert context.config_dir.is_relative_to(root)
    cleanup_test_session(context)


def test_startup_diagnose_rejects_cache_outside_session(
    tmp_path, independent_root
):
    out = tmp_path / "diagnose.json"
    external = independent_root / "external"
    external.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(REPO / "tools" / "startup_diagnose.py"),
            "--cache-dir",
            str(external),
            "--out",
            str(out),
        ],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(REPO / "src")},
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 2
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert "inside the TEST session root" in payload["error"]
