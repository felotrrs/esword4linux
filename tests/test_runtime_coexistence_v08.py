"""DEV/PROD/TEST coexistence regression tests for runtime detection.

All fixtures live in temporary directories: no real profile, registry,
configuration or ``library.db`` is opened or written by these tests.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import esword4linux.config as config
from esword4linux.core.profiles import ProfileRegistry
from esword4linux.core.runtime import RuntimeEnvironment

REPO = Path(__file__).resolve().parents[1]
PYTHON = REPO / ".venv" / "bin" / "python"

_PROBE = r'''
import json
import sys
from esword4linux.core.runtime import detect_environment
from esword4linux.core.profiles import registry_for

e = detect_environment()
out = {
    "kind": e.kind,
    "writable": e.writable,
    "source": e.source,
    "reason": e.reason,
    "registry_root": str(e.registry_root),
    "marker": str(e.marker) if e.marker else None,
    "default_profile_name": e.default_profile_name,
}
if e.writable and e.kind in ("prod", "dev", "test"):
    registry = registry_for(e)
    out["registry_environment"] = registry.environment.kind
    out["active_uuid"] = registry.active
    if registry.active:
        profile = registry.open(registry.active)
        out["profile"] = {
            "name": profile.name,
            "uuid": profile.uuid,
            "environment": profile.environment,
            "config_path": str(profile.config_path),
            "database_path": str(profile.database_path),
        }
    else:
        out["profile"] = None
print(json.dumps(out, sort_keys=True))
'''


def _clean_env(**updates: str) -> dict[str, str]:
    blocked = {
        "ESWORD4LINUX_PROFILE",
        "ESWORD4LINUX_ENVIRONMENT",
        "ESWORD4LINUX_ROOT",
        "ESWORD4LINUX_TEST_ROOT",
        "ESWORD4LINUX_TEST_SESSION",
        "PYTHONPATH",
        "PYTHONHOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    }
    env = {key: value for key, value in os.environ.items() if key not in blocked}
    env.update(updates)
    return env


def _copy_source(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO / "pyproject.toml", root / "pyproject.toml")
    shutil.copy2(REPO / "run.sh", root / "run.sh")
    (root / "run.sh").chmod(0o755)
    shutil.copytree(
        REPO / "src" / "esword4linux",
        root / "src" / "esword4linux",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    return root


def _copy_installed_runtime(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        REPO / "src" / "esword4linux",
        root / "app" / "esword4linux",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    return root


def _write_marker(root: Path, environment: str = "prod") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    marker = root / "install.json"
    marker.write_text(json.dumps({
        "format": 1,
        "app": "esword4linux",
        "environment": environment,
        "origin": "deb",
        "package": "esword4linux",
        "version": "0.8.0-3",
    }), encoding="utf-8")
    return marker


def _seed_profile(
    registry_root: Path,
    kind: str,
    name: str,
    home: Path,
    modules: Path,
    *,
    xdg_root: Path | None = None,
) -> dict[str, str]:
    modules.mkdir(parents=True, exist_ok=True)
    xdg = xdg_root or (home / "xdg")
    env = RuntimeEnvironment(
        kind=kind,
        registry_root=registry_root,
        home=home,
        xdg_config_home=xdg / "config",
        xdg_data_home=xdg / "data",
        xdg_cache_home=xdg / "cache",
    )
    registry = ProfileRegistry(env).load()
    profile = registry.create(name=name, modules_dir=str(modules))
    return {
        "name": profile.name,
        "uuid": profile.uuid,
        "config_path": str(profile.config_path),
        "database_path": str(profile.database_path),
    }


def _run_probe(
    *,
    pythonpath: Path,
    env: dict[str, str],
    cwd: Path,
    open_registry: bool = True,
) -> dict:
    script = _PROBE
    if not open_registry:
        script = script.replace(
            'if e.writable and e.kind in ("prod", "dev", "test"):',
            'if False:',
        )
    run_env = env.copy()
    run_env["PYTHONPATH"] = str(pythonpath)
    result = subprocess.run(
        [str(PYTHON), "-B", "-c", script],
        cwd=cwd,
        env=run_env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _tree_bytes(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _env_for_home(home: Path, **extra: str) -> dict[str, str]:
    values = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "xdg" / "config"),
        "XDG_DATA_HOME": str(home / "xdg" / "data"),
        "XDG_CACHE_HOME": str(home / "xdg" / "cache"),
    }
    values.update(extra)
    return _clean_env(**values)


def test_source_checkout_ignores_unrelated_prod_marker(tmp_path):
    repo = _copy_source(tmp_path / "moved-source")
    home = tmp_path / "home"
    dev = _seed_profile(
        repo / ".esword4linux", "dev", "felipe-dev", home,
        tmp_path / "modules",
    )
    prod_dir = home / ".esword4linux"
    _seed_profile(prod_dir, "prod", "felipe", home, tmp_path / "modules")
    before = _tree_bytes(prod_dir)
    marker_root = tmp_path / "unrelated-prod-runtime"
    marker = _write_marker(marker_root)
    result = _run_probe(
        pythonpath=repo / "src",
        env=_env_for_home(
            home, ESWORD4LINUX_PROFILE="dev",
            ESWORD4LINUX_ROOT=str(marker_root),
        ),
        cwd=tmp_path,
    )
    assert result["kind"] == "dev"
    assert result["writable"] is True
    assert result["registry_root"] == str((repo / ".esword4linux").resolve())
    assert result["marker"] is None
    assert result["profile"]["name"] == "felipe-dev"
    assert result["profile"]["uuid"] == dev["uuid"]
    assert result["profile"]["config_path"] == str(Path(dev["config_path"]).resolve())
    assert result["profile"]["database_path"] == str(Path(dev["database_path"]).resolve())
    assert marker.is_file()
    assert _tree_bytes(prod_dir) == before


def test_source_checkout_without_marker_is_dev(tmp_path):
    repo = _copy_source(tmp_path / "source")
    home = tmp_path / "home"
    dev = _seed_profile(
        repo / ".esword4linux", "dev", "felipe-dev", home,
        tmp_path / "modules",
    )
    result = _run_probe(
        pythonpath=repo / "src",
        env=_env_for_home(home),
        cwd=tmp_path,
    )
    assert result["kind"] == "dev"
    assert result["registry_root"] == str((repo / ".esword4linux").resolve())
    assert result["marker"] is None
    assert result["profile"]["database_path"] == str(
        Path(dev["database_path"]).resolve()
    )
    assert not (home / ".esword4linux").exists()


def test_editable_venv_is_dev_with_host_prod_marker_present(tmp_path):
    home = tmp_path / "home"
    marker_root = tmp_path / "prod-marker"
    _write_marker(marker_root)
    env = _env_for_home(home, ESWORD4LINUX_ROOT=str(marker_root))
    result = subprocess.run(
        [str(PYTHON), "-B", "-c", _PROBE.replace(
            'if e.writable and e.kind in ("prod", "dev", "test"):',
            'if False:',
        )],
        cwd=tmp_path,
        env={**env, "PYTHONPATH": ""},
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["kind"] == "dev"
    assert payload["source"] == "source"
    assert payload["registry_root"] == str((REPO / ".esword4linux").resolve())
    assert payload["marker"] is None
    assert not (home / ".esword4linux").exists()


def test_run_sh_selects_dev_profile_and_paths(tmp_path):
    repo = _copy_source(tmp_path / "checkout")
    home = tmp_path / "home"
    dev = _seed_profile(
        repo / ".esword4linux", "dev", "felipe-dev", home,
        tmp_path / "modules",
    )
    marker_root = tmp_path / "prod-marker"
    _write_marker(marker_root)
    probe_file = tmp_path / "probe.py"
    probe_file.write_text(_PROBE, encoding="utf-8")
    wrapper = repo / ".venv" / "bin" / "python"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text(
        "#!/bin/sh\n"
        "for arg in \"$@\"; do\n"
        "  if [ \"$arg\" = \"-m\" ]; then\n"
        f"    exec env PYTHONPATH=\"{repo / 'src'}\" \"{PYTHON}\" -B \"{probe_file}\"\n"
        "  fi\n"
        "done\n"
        f"exec \"{PYTHON}\" \"$@\"\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    env = _env_for_home(
        home, ESWORD4LINUX_PROFILE="prod", ESWORD4LINUX_ROOT=str(marker_root)
    )
    result = subprocess.run(
        [str(repo / "run.sh")],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["kind"] == "dev"
    assert payload["source"] == "source"
    assert payload["registry_root"] == str((repo / ".esword4linux").resolve())
    assert payload["profile"]["name"] == "felipe-dev"
    assert payload["profile"]["uuid"] == dev["uuid"]
    assert Path(payload["profile"]["config_path"]) == Path(dev["config_path"]).resolve()
    assert Path(payload["profile"]["database_path"]) == Path(dev["database_path"]).resolve()
    assert not (home / ".esword4linux").exists()


def test_installed_runtime_with_matching_marker_is_prod(tmp_path):
    runtime_root = _copy_installed_runtime(tmp_path / "runtime")
    marker = _write_marker(runtime_root)
    home = tmp_path / "home"
    prod = _seed_profile(
        home / ".esword4linux", "prod", "felipe", home,
        tmp_path / "modules",
    )
    result = _run_probe(
        pythonpath=runtime_root / "app",
        env=_env_for_home(
            home, ESWORD4LINUX_ROOT=str(runtime_root),
            ESWORD4LINUX_PROFILE="prod",
        ),
        cwd=tmp_path,
    )
    assert result["kind"] == "prod"
    assert result["writable"] is True
    assert result["marker"] == str(marker.resolve())
    assert result["registry_root"] == str((home / ".esword4linux").resolve())
    assert result["profile"]["name"] == "felipe"
    assert result["profile"]["uuid"] == prod["uuid"]
    assert Path(result["profile"]["config_path"]) == Path(prod["config_path"]).resolve()
    assert Path(result["profile"]["database_path"]) == Path(prod["database_path"]).resolve()


def test_installed_runtime_rejects_contradictory_dev_request(tmp_path):
    runtime_root = _copy_installed_runtime(tmp_path / "runtime")
    _write_marker(runtime_root)
    home = tmp_path / "home"
    prod_dir = home / ".esword4linux"
    _seed_profile(prod_dir, "prod", "felipe", home, tmp_path / "modules")
    before = _tree_bytes(prod_dir)
    result = _run_probe(
        pythonpath=runtime_root / "app",
        env=_env_for_home(
            home, ESWORD4LINUX_ROOT=str(runtime_root),
            ESWORD4LINUX_PROFILE="dev",
        ),
        cwd=tmp_path,
    )
    assert result["kind"] == "ambiguous"
    assert result["writable"] is False
    assert "PROD" in result["reason"] and "DEV" in result["reason"]
    assert result["marker"] is None
    assert _tree_bytes(prod_dir) == before
    assert not (home / ".esword4linux-dev").exists()


def test_source_checkout_rejects_contradictory_prod_request(tmp_path):
    repo = _copy_source(tmp_path / "source")
    home = tmp_path / "home"
    result = _run_probe(
        pythonpath=repo / "src",
        env=_env_for_home(
            home, ESWORD4LINUX_PROFILE="prod",
            ESWORD4LINUX_ROOT=str(tmp_path / "unrelated-marker"),
        ),
        cwd=tmp_path,
    )
    assert result["kind"] == "ambiguous"
    assert result["writable"] is False
    assert "DEV" not in result["reason"] or "source checkout" in result["reason"]
    assert "source checkout" in result["reason"]
    assert not (repo / ".esword4linux").exists()
    assert not (home / ".esword4linux").exists()


def test_valid_test_session_wins_over_present_prod_marker(tmp_path):
    repo = _copy_source(tmp_path / "source")
    marker_root = tmp_path / "prod-marker"
    _write_marker(marker_root)
    session_root = tmp_path / "session"
    session = config.create_test_session(
        root=session_root, adopt_existing=False,
        config_name="config", cache_name="cache",
    )
    try:
        env = _env_for_home(
            tmp_path / "home",
            **_test_environ(session),
            ESWORD4LINUX_ROOT=str(marker_root),
        )
        test_profile = _seed_profile(
            Path(session.session_root or session.config_dir) / ".esword4linux",
            "test", "qa-test", tmp_path / "home", tmp_path / "modules",
            xdg_root=tmp_path / "session",
        )
        result = _run_probe(
            pythonpath=repo / "src", env=env, cwd=tmp_path,
        )
        assert result["kind"] == "test"
        assert result["writable"] is True
        assert result["marker"] is None
        assert result["registry_root"] == str(
            (Path(session.session_root or session.config_dir) / ".esword4linux").resolve()
        )
        assert result["profile"]["name"] == "qa-test"
        assert result["profile"]["uuid"] == test_profile["uuid"]
        assert Path(result["profile"]["database_path"]).is_relative_to(session_root)
        assert not (tmp_path / "home" / ".esword4linux").exists()
    finally:
        config.cleanup_test_session(session)


def _test_environ(context) -> dict[str, str]:
    return {
        "ESWORD4LINUX_PROFILE": "test",
        "XDG_CONFIG_HOME": str(context.xdg_config_home),
        "XDG_CACHE_HOME": str(context.xdg_cache_home),
        "ESWORD4LINUX_TEST_ROOT": str(context.session_root),
        "ESWORD4LINUX_TEST_SESSION": str(context.session_token),
    }


def test_invalid_or_non_isolated_test_session_is_rejected(tmp_path):
    home = tmp_path / "home"
    marker_root = tmp_path / "prod-marker"
    _write_marker(marker_root)
    env = _env_for_home(
        home, ESWORD4LINUX_PROFILE="test",
        ESWORD4LINUX_ROOT=str(marker_root),
    )
    result = subprocess.run(
        [str(PYTHON), "-B", "-c", _PROBE],
        cwd=tmp_path,
        env={**env, "PYTHONPATH": str(REPO / "src")},
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "invalid TEST session" in result.stderr
    assert not (home / ".esword4linux").exists()
    assert not (home / "xdg").exists()

    session_root = tmp_path / "bad-session"
    session = config.create_test_session(
        root=session_root, config_name="config", cache_name="cache",
    )
    try:
        bad = _env_for_home(
            home,
            **{**_test_environ(session), "ESWORD4LINUX_TEST_SESSION": "0" * 32},
            ESWORD4LINUX_ROOT=str(marker_root),
        )
        result = subprocess.run(
            [str(PYTHON), "-B", "-c", _PROBE],
            cwd=tmp_path,
            env={**bad, "PYTHONPATH": str(REPO / "src")},
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert result.returncode != 0
        assert "invalid TEST session" in result.stderr
    finally:
        config.cleanup_test_session(session)


@pytest.mark.parametrize("explicit", ["", "dev", "prod"])
def test_ambiguous_provenance_blocks_writes(tmp_path, explicit):
    package_root = tmp_path / "loose" / "esword4linux"
    shutil.copytree(
        REPO / "src" / "esword4linux", package_root,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    marker_root = tmp_path / "unrelated-runtime"
    _write_marker(marker_root)
    home = tmp_path / "home"
    extra = {"ESWORD4LINUX_ROOT": str(marker_root)}
    if explicit:
        extra["ESWORD4LINUX_PROFILE"] = explicit
    result = _run_probe(
        pythonpath=tmp_path / "loose",
        env=_env_for_home(home, **extra),
        cwd=tmp_path,
    )
    assert result["kind"] == "ambiguous"
    assert result["writable"] is False
    assert "unverified runtime origin" in result["reason"]
    assert result["marker"] is None
    assert not (home / ".esword4linux").exists()
    assert not (home / "xdg").exists()


def test_relocated_repository_uses_new_paths_only(tmp_path):
    moved = _copy_source(tmp_path / "another" / "place" / "esword4linux")
    home = tmp_path / "home"
    dev = _seed_profile(
        moved / ".esword4linux", "dev", "felipe-dev", home,
        tmp_path / "modules",
    )
    marker_root = tmp_path / "unrelated-prod-runtime"
    _write_marker(marker_root)
    result = _run_probe(
        pythonpath=moved / "src",
        env=_env_for_home(
            home, ESWORD4LINUX_PROFILE="dev",
            ESWORD4LINUX_ROOT=str(marker_root),
        ),
        cwd=tmp_path,
    )
    assert result["kind"] == "dev"
    assert result["registry_root"] == str((moved / ".esword4linux").resolve())
    assert result["profile"]["uuid"] == dev["uuid"]
    assert Path(result["profile"]["config_path"]).is_relative_to(moved)
    assert Path(result["profile"]["database_path"]).is_relative_to(moved)
    assert not (home / ".esword4linux").exists()


def test_config_rejects_contradictory_origin_profile_requests(monkeypatch, tmp_path):
    environ = {
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    monkeypatch.setattr(config, "runtime_origin", lambda: config.ORIGIN_INSTALLED)
    with pytest.raises(config.ConfigError):
        config.selected_profile({**environ, "ESWORD4LINUX_PROFILE": "dev"})
    with pytest.raises(config.ConfigError):
        config.context_for("dev", environ=environ)
    monkeypatch.setattr(config, "runtime_origin", lambda: config.ORIGIN_SOURCE)
    with pytest.raises(config.ConfigError):
        config.selected_profile({**environ, "ESWORD4LINUX_PROFILE": "prod"})
    with pytest.raises(config.ConfigError):
        config.context_for("prod", environ=environ)

def test_debian_system_marker_only_applies_to_canonical_runtime(tmp_path, monkeypatch):
    import esword4linux.core.runtime as runtime

    system_root = tmp_path / "opt" / "esword4linux"
    system_marker_root = tmp_path / "usr" / "share" / "esword4linux"
    system_marker = _write_marker(system_marker_root)
    monkeypatch.setattr(runtime, "SYSTEM_RUNTIME_ROOT", system_root)
    monkeypatch.setattr(runtime, "SYSTEM_MARKER_ROOT", system_marker_root)
    monkeypatch.setattr(runtime.config, "_source_checkout", lambda: None)
    monkeypatch.setattr(
        runtime, "_package_file",
        lambda: system_root / "app" / "esword4linux" / "core" / "runtime.py",
    )
    home = tmp_path / "home"
    values = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "xdg" / "config"),
        "XDG_DATA_HOME": str(home / "xdg" / "data"),
        "XDG_CACHE_HOME": str(home / "xdg" / "cache"),
        "ESWORD4LINUX_ROOT": str(system_root),
        "ESWORD4LINUX_PROFILE": "prod",
    }
    env = runtime.detect_environment(values)
    assert env.kind == "prod"
    assert env.marker == system_marker.resolve()
    assert env.registry_root == (home / ".esword4linux").resolve()

    # A different runtime root does not inherit the system marker.
    other_root = tmp_path / "other-runtime"
    monkeypatch.setattr(
        runtime, "_package_file",
        lambda: other_root / "app" / "esword4linux" / "core" / "runtime.py",
    )
    other = runtime.detect_environment({
        **values,
        "ESWORD4LINUX_ROOT": str(other_root),
    })
    assert other.kind == "ambiguous"
    assert other.writable is False
    assert other.marker is None
