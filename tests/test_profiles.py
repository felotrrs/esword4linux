"""Regression tests for execution profiles and DEV/PROD isolation (T01-T28)."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

import pytest

import esword4linux.config as config
from esword4linux.config import (
    ConfigError,
    RuntimeContext,
    Settings,
    SettingsConflictError,
    SettingsError,
    cleanup_test_session,
    context_for,
    create_test_session,
    current_context,
    selected_profile,
    session_environ,
)

REPO = Path(__file__).resolve().parents[1]
PYTHON = REPO / ".venv" / "bin" / "python"


def _clean_env(**updates: str) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("ESWORD4LINUX_PROFILE", None)
    env.update(updates)
    return env


def _copy_source_tree(root: Path) -> None:
    """A minimal real checkout: launcher, pyproject and the package source."""
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO / "run.sh", root / "run.sh")
    (root / "run.sh").chmod(0o755)
    shutil.copy2(REPO / "pyproject.toml", root / "pyproject.toml")
    shutil.copytree(
        REPO / "src" / "esword4linux",
        root / "src" / "esword4linux",
        ignore=shutil.ignore_patterns("__pycache__"),
    )


def _source_python(path: Path) -> None:
    """Wrapper that answers the profile with the copied real source tree."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/bin/sh\n"
        "ROOT=$(CDPATH= cd -- \"$(dirname \"$0\")/../..\" && pwd)\n"
        f"REAL={PYTHON}\n"
        "for arg in \"$@\"; do\n"
        "  if [ \"$arg\" = \"-m\" ]; then\n"
        "    exec env PYTHONPATH=\"$ROOT/src\" \"$REAL\" -c "
        "'from esword4linux.config import Settings; "
        "s=Settings.load(); print(s.profile); print(s.settings_file)'\n"
        "  fi\n"
        "done\n"
        "exec \"$REAL\" \"$@\"\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def _installed_python(path: Path, real: Path = Path("/usr/bin/python3")) -> None:
    """Wrapper for the packaged runtime; delegates to the system Python."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/bin/sh\n"
        f"REAL={real}\n"
        "for arg in \"$@\"; do\n"
        "  if [ \"$arg\" = \"esword4linux\" ]; then\n"
        "    exec \"$REAL\" -c "
        "'from esword4linux.config import Settings; "
        "s=Settings.load(); print(s.profile); print(s.settings_file)'\n"
        "  fi\n"
        "done\n"
        "exec \"$REAL\" \"$@\"\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


def _run_python(
    code: str,
    *,
    cwd: Path,
    env: dict[str, str],
    include_pythonpath: bool = True,
    pythonpath: str | Path | None = None,
) -> subprocess.CompletedProcess:
    run_env = env.copy()
    if pythonpath is not None:
        run_env["PYTHONPATH"] = str(pythonpath)
    elif include_pythonpath:
        run_env["PYTHONPATH"] = str(REPO / "src")
    else:
        run_env.pop("PYTHONPATH", None)
    return subprocess.run(
        [str(PYTHON), "-B", "-c", code],
        cwd=cwd,
        env=run_env,
        text=True,
        capture_output=True,
        timeout=30,
    )


def _session_cache(name: str = "cache") -> str:
    """A writable cache path inside the current TEST session.

    It lives under ``writable/`` so it does not overlap the standard TEST,
    DEV or PROD cache roots that share the session's XDG parent.
    """
    root = current_context().session_root
    assert root is not None
    return str(root / "writable" / name)


def _test_env() -> dict[str, str]:
    """Environment for a subprocess that deliberately joins this TEST session."""
    return session_environ(current_context())


def _synthetic_context(
    profile: str,
    env: dict[str, str],
    source: str | None = None,
) -> RuntimeContext:
    """Explicit isolated runtime context for tests; never a real profile."""
    suffix = config.APP_NAME if profile == "prod" else f"{config.APP_NAME}-{profile}"
    config_dir = Path(env["XDG_CONFIG_HOME"]) / suffix
    cache_dir = Path(env["XDG_CACHE_HOME"]) / suffix
    origin = source or ("installed" if profile == "prod" else "source")
    return RuntimeContext(
        profile=profile,
        config_dir=config_dir,
        settings_file=config_dir / "settings.json",
        cache_dir=cache_dir,
        source=origin,
    )


# T01
def test_dev_launcher_selects_dev(tmp_path):
    root = tmp_path / "checkout"
    _copy_source_tree(root)
    _source_python(root / ".venv" / "bin" / "python")
    xdg = tmp_path / "xdg"
    env = _clean_env(
        HOME=str(tmp_path / "home"),
        ESWORD4LINUX_PROFILE="prod",
        XDG_CONFIG_HOME=str(xdg / "config"),
        XDG_CACHE_HOME=str(xdg / "cache"),
    )
    result = subprocess.run(
        [str(root / "run.sh")], env=env, text=True, capture_output=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "dev"
    assert lines[1].startswith(str(xdg / "config" / "esword4linux-dev"))


# T02
def _installed_runtime(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "runtime"
    shutil.copytree(
        REPO / "src" / "esword4linux",
        root / "app" / "esword4linux",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    (root / "python" / "PySide6").mkdir(parents=True)
    launcher = tmp_path / "esword4linux"
    shutil.copy2(REPO / "packaging" / "esword4linux.launcher", launcher)
    launcher.chmod(0o755)
    python = tmp_path / "runtime-python"
    _installed_python(python)
    return root, launcher, python


def test_debian_launcher_defaults_to_prod(tmp_path):
    root, launcher, python = _installed_runtime(tmp_path)
    xdg = tmp_path / "xdg"
    env = _clean_env(
        ESWORD4LINUX_ROOT=str(root),
        ESWORD4LINUX_PYTHON=str(python),
        XDG_CONFIG_HOME=str(xdg / "config"),
        XDG_CACHE_HOME=str(xdg / "cache"),
        DISPLAY=":0",
    )
    result = subprocess.run(
        [str(launcher)], env=env, text=True, capture_output=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "prod"
    assert lines[1].startswith(str(xdg / "config" / "esword4linux"))
    assert not lines[1].startswith(str(xdg / "config" / "esword4linux-dev"))


def test_debian_launcher_honours_explicit_test_profile(tmp_path):
    root, launcher, python = _installed_runtime(tmp_path)
    env = _clean_env(
        ESWORD4LINUX_ROOT=str(root),
        ESWORD4LINUX_PYTHON=str(python),
        DISPLAY=":0",
        **_test_env(),
    )
    result = subprocess.run(
        [str(launcher)], env=env, text=True, capture_output=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "test"


# T03
def test_direct_source_execution_does_not_use_prod(
    tmp_path, independent_root
):
    real = Path.home() / ".config" / "esword4linux" / "settings.json"
    before = real.read_bytes() if real.exists() else None
    env = _clean_env(
        XDG_CONFIG_HOME=str(independent_root / "xdg-config"),
        XDG_CACHE_HOME=str(independent_root / "xdg-cache"),
    )
    modules = independent_root / "modules"
    modules.mkdir()
    result = _run_python(
        "from pathlib import Path; import os; "
        "from esword4linux.config import Settings; "
        "base=Path(os.environ['XDG_CONFIG_HOME']).parent; "
        "s=Settings(resources_dir=str(base/'modules'), "
        "cache_dir=str(Path(os.environ['XDG_CACHE_HOME'])/'cache')); "
        "s.save(); loaded=Settings.load(); print(s.profile); "
        "print(s.settings_file); print(loaded.resources_dir)",
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "dev"
    assert lines[1].startswith(str(independent_root / "xdg-config"))
    assert lines[2] == str(modules)
    after = real.read_bytes() if real.exists() else None
    assert before == after


def test_source_cannot_request_prod_context(tmp_path):
    env = _clean_env(
        ESWORD4LINUX_PROFILE="prod",
        XDG_CONFIG_HOME=str(tmp_path / "xdg-config"),
        XDG_CACHE_HOME=str(tmp_path / "xdg-cache"),
    )
    result = _run_python(
        "from esword4linux.config import ConfigError, context_for; "
        "\ntry:\n"
        "    context_for('prod')\n"
        "except ConfigError as exc:\n"
        "    print('blocked')\n"
        "else:\n"
        "    print('allowed')\n",
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "blocked"
    assert not (tmp_path / "xdg-config" / "esword4linux").exists()


# T04
def test_editable_install_uses_source_profile(tmp_path):
    env = _clean_env(
        XDG_CONFIG_HOME=str(tmp_path / "xdg-config"),
        XDG_CACHE_HOME=str(tmp_path / "xdg-cache"),
    )
    result = _run_python(
        "import esword4linux, esword4linux.config as c; "
        "ctx=c.current_context(); print(esword4linux.__file__); "
        "print(ctx.profile); print(ctx.settings_file)",
        cwd=tmp_path,
        env=env,
        include_pythonpath=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].startswith(str(REPO / "src"))
    assert lines[1] == "dev"
    assert lines[2].startswith(str(tmp_path / "xdg-config" / "esword4linux-dev"))


# T05
def test_pytest_uses_test_profile(tmp_path):
    context = current_context()
    assert context.profile == "test"
    assert str(tmp_path) in str(context.settings_file)


# T06
def test_pytest_subprocess_keeps_isolation(tmp_path):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO / "src")
    result = subprocess.run(
        [
            str(PYTHON),
            "-B",
            "-c",
            "import esword4linux.config as c; "
            "ctx=c.current_context(); print(ctx.profile); print(ctx.cache_dir)",
        ],
        cwd=tmp_path,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "test"
    assert str(tmp_path) in lines[1]


# T07
def test_external_harness_cannot_write_real_settings(tmp_path):
    session_root = current_context().session_root
    assert session_root is not None
    env = _clean_env(**_test_env())
    result = _run_python(
        "from esword4linux.config import Settings; "
        "s=Settings(); s.save(); print(s.settings_file)",
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    written = Path(result.stdout.strip())
    assert written.is_relative_to(session_root)
    assert written.exists()
    assert not str(written).startswith(str(Path.home() / ".config"))


def test_external_harness_without_profile_stays_in_dev(tmp_path):
    xdg = tmp_path / "harness-xdg"
    env = _clean_env(
        HOME=str(tmp_path / "home"),
        XDG_CONFIG_HOME=str(xdg / "config"),
        XDG_CACHE_HOME=str(xdg / "cache"),
    )
    result = _run_python(
        "from esword4linux.config import Settings; "
        "s=Settings(); s.save(); print(s.profile); print(s.settings_file)",
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "dev"
    assert lines[1].startswith(str(xdg))


def test_external_harness_inherited_prod_is_rejected(tmp_path):
    real = Path.home() / ".config" / "esword4linux" / "settings.json"
    before = real.read_bytes() if real.exists() else None
    env = _clean_env(
        ESWORD4LINUX_PROFILE="prod",
        XDG_CONFIG_HOME=str(tmp_path / "xdg-config"),
        XDG_CACHE_HOME=str(tmp_path / "xdg-cache"),
    )
    result = _run_python(
        "from esword4linux.config import Settings; Settings().save()",
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode != 0
    assert "PROD" in result.stderr or "prod" in result.stderr
    after = real.read_bytes() if real.exists() else None
    assert before == after


def test_external_harness_without_xdg_uses_dev_home(tmp_path):
    home = tmp_path / "home"
    env = _clean_env(HOME=str(home))
    env.pop("XDG_CONFIG_HOME", None)
    env.pop("XDG_CACHE_HOME", None)
    result = _run_python(
        "from esword4linux.config import Settings; "
        "s=Settings(); s.save(); print(s.settings_file)",
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    written = Path(result.stdout.strip())
    assert written == home / ".config" / "esword4linux-dev" / "settings.json"
    assert written.exists()


def test_external_harness_rejects_other_profile_cache(tmp_path):
    xdg = tmp_path / "harness-xdg"
    env = _clean_env(
        ESWORD4LINUX_PROFILE="dev",
        XDG_CONFIG_HOME=str(xdg / "config"),
        XDG_CACHE_HOME=str(xdg / "cache"),
    )
    code = (
        "from pathlib import Path; from esword4linux.config import Settings, SettingsError; "
        "s=Settings(cache_dir=str(Path(__import__('os').environ['XDG_CACHE_HOME'])/'esword4linux')); "
        "\ntry:\n"
        "    s.cache_path\n"
        "except SettingsError:\n"
        "    print('blocked')\n"
        "else:\n"
        "    print('wrote')\n"
    )
    result = _run_python(code, cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "blocked"
    assert not (xdg / "cache" / "esword4linux").exists()


# T08
def test_settings_save_uses_the_effective_profile(tmp_path):
    context = current_context()
    settings = Settings(cache_dir=_session_cache())
    settings.resources_dir = str(tmp_path / "modules")
    settings.save()
    assert settings.settings_file == context.settings_file
    assert context.settings_file.exists()
    assert json.loads(context.settings_file.read_text())["resources_dir"] == str(
        tmp_path / "modules"
    )


# T09
def test_invalid_profile_never_falls_back_to_prod():
    with pytest.raises(ConfigError):
        selected_profile({"ESWORD4LINUX_PROFILE": "bogus"})
    with pytest.raises(ConfigError):
        context_for(profile="bogus")


# T10
def test_dev_cannot_adopt_prod_cache(tmp_path, monkeypatch):
    test_ctx = current_context()
    dev = context_for(
        "dev",
        environ={
            "XDG_CONFIG_HOME": str(test_ctx.xdg_config_home),
            "XDG_CACHE_HOME": str(test_ctx.xdg_cache_home),
        },
    )
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", dev, raising=False)
    prod_cache = test_ctx.xdg_cache_home / "esword4linux"
    prod_cache.mkdir(parents=True)
    settings = Settings(cache_dir=str(prod_cache))
    with pytest.raises(SettingsError):
        _ = settings.cache_path


# T11
def test_test_cannot_adopt_dev_or_prod_cache(tmp_path, monkeypatch):
    test_ctx = current_context()
    for profile in ("dev", "prod"):
        suffix = "esword4linux-dev" if profile == "dev" else "esword4linux"
        other = test_ctx.xdg_cache_home / suffix
        other.mkdir(parents=True, exist_ok=True)
        with pytest.raises(SettingsError):
            _ = Settings(cache_dir=str(other)).cache_path


# T12
def test_symlink_cannot_bypass_profile_checks(tmp_path, monkeypatch):
    test_ctx = current_context()
    prod = test_ctx.xdg_cache_home / "esword4linux"
    prod.mkdir(parents=True)
    link = test_ctx.session_root / "prod-cache-link"
    link.symlink_to(prod)
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(link)).cache_path


# T13
def test_invalid_json_is_not_overwritten(tmp_path):
    context = current_context()
    context.settings_file.parent.mkdir(parents=True, exist_ok=True)
    context.settings_file.write_text('{"resources_dir": "broken"', encoding="utf-8")
    before = context.settings_file.read_bytes()
    with pytest.raises(SettingsError):
        Settings.load()
    assert context.settings_file.read_bytes() == before


# T14
def test_write_failure_preserves_previous_settings(tmp_path, monkeypatch):
    settings = Settings(cache_dir=_session_cache())
    settings.save()
    path = settings.settings_file
    before = path.read_bytes()
    settings.resources_dir = "changed"

    def fail_replace(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(config.os, "replace", fail_replace)
    with pytest.raises(SettingsError):
        settings.save()
    assert path.read_bytes() == before


# T15
def test_missing_custom_cache_does_not_initialize_empty_index(tmp_path):
    root = current_context().session_root
    assert root is not None
    missing = root / "disconnected" / "cache"
    settings = Settings(cache_dir=str(missing))
    settings.save()
    loaded = Settings.load()
    with pytest.raises(SettingsError):
        _ = loaded.cache_path
    assert not missing.exists()


# T16
def test_custom_prod_cache_remains_compatible(tmp_path, monkeypatch):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "ESWORD4LINUX_PROFILE": "prod",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    prod = _synthetic_context("prod", env)
    custom = tmp_path / "custom-prod-cache"
    custom.mkdir()
    (custom / "catalog.db").write_bytes(b"synthetic-index")
    prod.settings_file.parent.mkdir(parents=True, exist_ok=True)
    prod.settings_file.write_text(
        json.dumps(
            {
                "cache_dir": str(custom),
                "resources_dir": str(tmp_path / "synthetic-modules"),
                "workspaces": [{"name": "Synthetic"}],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", prod, raising=False)
    settings = Settings.load()
    assert settings.cache_path == custom.resolve()
    updated = str(tmp_path / "updated-synthetic-modules")
    settings.resources_dir = updated
    settings.save()
    reopened = Settings.load()
    assert reopened.resources_dir == updated
    assert reopened.workspaces == [{"name": "Synthetic"}]
    assert custom.is_dir()


# T17
def test_workspaces_survive_save_and_load(tmp_path):
    settings = Settings(cache_dir=_session_cache())
    settings.workspaces = [{"name": "My Workspace", "main_rel": "bible/b.bblx"}]
    settings.save()
    loaded = Settings.load()
    assert loaded.workspaces == settings.workspaces


# T18
def test_temporary_test_path_is_not_persisted_in_prod(tmp_path, monkeypatch):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "ESWORD4LINUX_PROFILE": "prod",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    installed = _synthetic_context("prod", env, source="installed")
    installed.settings_file.parent.mkdir(parents=True, exist_ok=True)
    installed.settings_file.write_text(
        json.dumps({"cache_dir": str(tmp_path / "prod-cache")}), encoding="utf-8"
    )
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", installed, raising=False)
    settings = Settings.load()
    before = settings.settings_file.read_bytes()
    settings.cache_dir = str(tmp_path / "temporary-cache")
    with pytest.raises(SettingsError):
        settings.save()
    assert settings.settings_file.read_bytes() == before


# T19
def test_make_clean_preserves_persistent_data():
    result = subprocess.run(
        ["make", "-n", "clean"],
        cwd=REPO,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    output = result.stdout
    assert "rm -rf .pytest_cache" in output
    assert "rm -rf .venv" not in output
    assert "rm -rf .cache" not in output


def test_make_clean_synthetic_tree_keeps_venv_and_cache(tmp_path):
    shutil.copy2(REPO / "Makefile", tmp_path / "Makefile")
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "sentinel").write_text("keep", encoding="utf-8")
    (tmp_path / ".cache").mkdir()
    (tmp_path / ".cache" / "catalog.db").write_text("keep", encoding="utf-8")
    (tmp_path / ".pytest_cache").mkdir()
    (tmp_path / ".pytest_cache" / "sentinel").write_text("drop", encoding="utf-8")
    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__pycache__").mkdir()
    (pkg / "__pycache__" / "x.pyc").write_text("drop", encoding="utf-8")
    result = subprocess.run(
        ["make", "clean"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".venv" / "bin" / "sentinel").exists()
    assert (tmp_path / ".cache" / "catalog.db").exists()
    assert not (tmp_path / ".pytest_cache").exists()
    assert not (pkg / "__pycache__").exists()


# T20
def test_profile_does_not_depend_on_cwd(tmp_path):
    env = _clean_env(
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
    )
    code = "import esword4linux.config as c; print(c.current_context().cache_dir)"
    a = _run_python(code, cwd=REPO, env=env)
    b = _run_python(code, cwd=tmp_path, env=env)
    assert a.returncode == 0, a.stderr
    assert b.returncode == 0, b.stderr
    assert a.stdout == b.stdout
    assert a.stdout.strip().endswith("esword4linux-dev")


# T21
def test_profile_is_stable_during_execution(monkeypatch):
    context = current_context()
    monkeypatch.setenv("ESWORD4LINUX_PROFILE", "prod")
    assert current_context() is context
    assert current_context().profile == "test"


# T22
def test_reading_and_scanning_do_not_modify_modules(tmp_path):
    import sqlite3

    from esword4linux.core.catalog import Catalog

    modules = tmp_path / "modules"
    modules.mkdir()
    module = modules / "synthetic.bblx"
    conn = sqlite3.connect(module)
    try:
        conn.executescript(
            "CREATE TABLE Details(Title TEXT, Abbreviation TEXT);"
            "INSERT INTO Details VALUES('Synthetic','SYN');"
            "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT);"
            "INSERT INTO Bible VALUES(1, 1, 1, 'In the beginning');"
        )
        conn.commit()
    finally:
        conn.close()
    before = (module.stat().st_size, module.stat().st_mtime_ns, module.read_bytes())
    settings = Settings(resources_dir=str(modules), cache_dir=_session_cache())
    assert settings.has_resources
    catalog = Catalog(settings.catalog_db)
    try:
        result = catalog.scan(modules)
        assert result.total == 1
    finally:
        catalog.close()
    after = (module.stat().st_size, module.stat().st_mtime_ns, module.read_bytes())
    assert before == after


# T23
def test_dev_and_prod_contexts_coexist(tmp_path, monkeypatch):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    dev = context_for("dev", environ=env)
    prod = _synthetic_context("prod", env)

    monkeypatch.setattr(config, "_CURRENT_CONTEXT", dev, raising=False)
    dev_settings = Settings(
        resources_dir=str(tmp_path / "dev-modules"),
        cache_dir=str(dev.cache_dir),
    )
    dev_settings.save()

    monkeypatch.setattr(config, "_CURRENT_CONTEXT", prod, raising=False)
    prod.settings_file.parent.mkdir(parents=True, exist_ok=True)
    prod.settings_file.write_text(
        json.dumps(
            {
                "resources_dir": str(tmp_path / "prod-modules"),
                "cache_dir": str(prod.cache_dir),
            }
        ),
        encoding="utf-8",
    )
    prod_settings = Settings.load(context=prod)
    prod_settings.save()

    assert dev_settings.settings_file != prod_settings.settings_file
    assert dev_settings.settings_file.parent.name == "esword4linux-dev"
    assert prod_settings.settings_file.parent.name == "esword4linux"
    assert Settings.load(context=dev).resources_dir == str(tmp_path / "dev-modules")
    assert Settings.load(context=prod).resources_dir == str(
        tmp_path / "prod-modules"
    )


# T24
def test_first_run_is_not_a_missing_file_error():
    context = current_context()
    if context.settings_file.exists():
        context.settings_file.unlink()
    settings = Settings.load()
    assert not settings.settings_file.exists()
    assert settings.cache_dir == str(context.cache_dir)


# T25
def test_existing_but_unreadable_config_is_not_a_first_run(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can read a 000 directory")
    context = current_context()
    context.settings_file.parent.mkdir(parents=True, exist_ok=True)
    context.settings_file.write_text("{}", encoding="utf-8")
    old_mode = context.config_dir.stat().st_mode
    try:
        context.config_dir.chmod(0o000)
        with pytest.raises(SettingsError):
            Settings.load()
    finally:
        context.config_dir.chmod(old_mode)


# T26
def test_custom_xdg_paths_are_respected(tmp_path):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "ESWORD4LINUX_PROFILE": "dev",
    }
    context = context_for("dev", environ=env)
    assert context.config_dir == tmp_path / "cfg" / "esword4linux-dev"
    assert context.settings_file == context.config_dir / "settings.json"
    assert context.cache_dir == tmp_path / "cache" / "esword4linux-dev"


# T27
def test_auxiliary_tool_respects_test_profile(tmp_path):
    root = current_context().session_root
    assert root is not None
    env = _clean_env(**_test_env())
    env["PYTHONPATH"] = str(REPO / "src")
    empty = tmp_path / "modules"
    empty.mkdir()
    result = subprocess.run(
        [
            str(PYTHON),
            "-B",
            str(REPO / "tools" / "bootstrap.py"),
            "--resources",
            str(empty),
        ],
        cwd=REPO,
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    ctx = current_context()
    assert ctx.cache_dir.exists()
    assert ctx.config_dir.is_relative_to(root)


# T28
def test_profile_selection_is_independent_of_import_order(tmp_path):
    env = _clean_env(**_test_env())
    app_first = _run_python(
        "import esword4linux.app; import esword4linux.config as c; "
        "print(c.current_context().profile)",
        cwd=tmp_path,
        env=env,
    )
    assert app_first.returncode == 0, app_first.stderr
    assert app_first.stdout.strip() == "test"

    frozen = _run_python(
        "import os; import esword4linux.config as c; "
        "ctx=c.current_context(); "
        "os.environ['ESWORD4LINUX_PROFILE']='prod'; "
        "print(c.current_context() is ctx); print(c.current_context().profile)",
        cwd=tmp_path,
        env=env,
    )
    assert frozen.returncode == 0, frozen.stderr
    assert frozen.stdout.splitlines() == ["True", "test"]


# ── origin detection (F4-08) ─────────────────────────────────────────────
def test_source_origin_is_detected():
    assert config.runtime_origin() == config.ORIGIN_SOURCE


def test_ambiguous_origin_defaults_to_dev_and_never_prod(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config, "runtime_origin", lambda: config.ORIGIN_AMBIGUOUS
    )
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    assert selected_profile(env) == "dev"
    with pytest.raises(ConfigError):
        selected_profile({**env, "ESWORD4LINUX_PROFILE": "prod"})
    with pytest.raises(ConfigError):
        context_for("prod", environ=env)
    ctx = context_for(environ=env)
    assert ctx.profile == "dev"
    assert ctx.source == config.ORIGIN_AMBIGUOUS


def test_installed_origin_defaults_to_prod(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config, "runtime_origin", lambda: config.ORIGIN_INSTALLED
    )
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    assert selected_profile(env) == "prod"
    ctx = context_for(environ=env)
    assert ctx.profile == "prod"
    assert ctx.source == config.ORIGIN_INSTALLED
    assert ctx.config_dir.name == "esword4linux"


def test_installed_package_outside_system_prefix_is_ambiguous(tmp_path):
    package_root = tmp_path / "portable"
    shutil.copytree(
        REPO / "src" / "esword4linux",
        package_root / "esword4linux",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    env = _clean_env(
        HOME=str(tmp_path / "home"),
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
    )
    env.pop("ESWORD4LINUX_ROOT", None)
    result = _run_python(
        "import esword4linux.config as c; "
        "print(c.runtime_origin()); print(c.selected_profile({}))",
        cwd=tmp_path,
        env=env,
        pythonpath=package_root,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["ambiguous", "dev"]


# ── TEST self-initialisation and XDG validation (F4-04/F4-11) ────────────
def test_test_profile_rejects_missing_or_home_xdg(tmp_path):
    with pytest.raises(ConfigError):
        context_for("test", environ={"ESWORD4LINUX_PROFILE": "test"})
    with pytest.raises(ConfigError):
        context_for(
            "test",
            environ={
                "ESWORD4LINUX_PROFILE": "test",
                "XDG_CONFIG_HOME": str(Path.home() / ".config"),
                "XDG_CACHE_HOME": str(tmp_path / "cache"),
            },
        )
    with pytest.raises(ConfigError):
        context_for(
            "test",
            environ={
                "ESWORD4LINUX_PROFILE": "test",
                "XDG_CONFIG_HOME": tempfile.gettempdir(),
                "XDG_CACHE_HOME": str(tmp_path / "cache"),
            },
        )
    ctx = current_context()
    assert ctx.profile == "test"
    assert ctx.session_root is not None
    assert ctx.config_dir.is_relative_to(ctx.session_root)


def test_temporary_test_context_is_unique_and_temporary(tmp_path):
    env = _clean_env(
        HOME=str(tmp_path / "home"),
        XDG_CONFIG_HOME=str(tmp_path / "ignored-config"),
        XDG_CACHE_HOME=str(tmp_path / "ignored-cache"),
    )
    result = _run_python(
        "from esword4linux.config import ("
        "temporary_test_context, cleanup_test_session); "
        "a=temporary_test_context(); b=temporary_test_context(); "
        "print(a.profile); print(a.session_root != b.session_root); "
        "print(a.config_dir != b.config_dir); "
        "print(str(a.session_root)); "
        "cleanup_test_session(a); cleanup_test_session(b)",
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:3] == ["test", "True", "True"]
    assert lines[3].startswith(str(Path(tempfile.gettempdir()).resolve()))


def test_relative_xdg_paths_are_rejected(tmp_path):
    with pytest.raises(ConfigError):
        context_for(
            "dev",
            environ={
                "XDG_CONFIG_HOME": "relative-config",
                "XDG_CACHE_HOME": str(tmp_path / "cache"),
            },
        )
    with pytest.raises(ConfigError):
        context_for(
            "dev",
            environ={
                "XDG_CONFIG_HOME": str(tmp_path / "config"),
                "XDG_CACHE_HOME": "relative-cache",
            },
        )


def test_home_relative_xdg_paths_are_expanded(tmp_path):
    home = tmp_path / "home"
    ctx = context_for(
        "dev",
        environ={
            "HOME": str(home),
            "XDG_CONFIG_HOME": "~/cfg",
            "XDG_CACHE_HOME": "~/cache",
        },
    )
    assert ctx.config_dir == home / "cfg" / "esword4linux-dev"
    assert ctx.cache_dir == home / "cache" / "esword4linux-dev"


# ── path protection (F4-02/F4-03) ────────────────────────────────────────
def test_custom_cache_from_another_profile_is_protected(tmp_path, monkeypatch):
    base = current_context()
    assert base.session_root is not None
    custom = base.session_root / "dev-custom-cache"
    custom.mkdir()
    sentinel = custom / "catalog.db"
    sentinel.write_bytes(b"dev-index")
    dev_config = base.xdg_config_home / "esword4linux-dev"
    dev_config.mkdir(parents=True)
    (dev_config / "settings.json").write_text(
        json.dumps({"cache_dir": str(custom)}), encoding="utf-8"
    )
    # Recompute the TEST context after the DEV settings exist so its captured
    # protection roots include the custom cache.
    test_ctx = context_for("test", environ=session_environ(base))
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", test_ctx, raising=False)
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(custom)).cache_path
    assert sentinel.read_bytes() == b"dev-index"


def test_cache_marker_protects_across_xdg_variants(
    tmp_path, independent_root, monkeypatch
):
    test_ctx = current_context()
    assert test_ctx.session_root is not None
    dev_env = {
        "XDG_CONFIG_HOME": str(independent_root / "dev-config"),
        "XDG_CACHE_HOME": str(independent_root / "dev-cache"),
    }
    for key, value in dev_env.items():
        monkeypatch.setenv(key, value)
    dev = context_for("dev", environ=dev_env)
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", dev, raising=False)
    custom = independent_root / "custom-dev-cache"
    assert not custom.is_relative_to(test_ctx.session_root)
    settings = Settings(
        resources_dir=str(tmp_path / "modules"),
        cache_dir=str(custom),
    )
    assert settings.cache_path == custom.resolve()
    assert (custom / config.PROFILE_MARKER).read_text().strip() == "dev"

    monkeypatch.setattr(config, "_CURRENT_CONTEXT", test_ctx, raising=False)
    with pytest.raises(SettingsError):
        _ = Settings(cache_dir=str(custom)).cache_path
    assert not (custom / "catalog.db").exists()


def test_modules_folder_cannot_be_used_as_cache(tmp_path, monkeypatch):
    modules = tmp_path / "modules"
    modules.mkdir()
    (modules / "synthetic.bblx").write_bytes(b"module")
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        config, "_CURRENT_CONTEXT", context_for("dev", environ=env), raising=False
    )
    settings = Settings(
        resources_dir=str(modules),
        cache_dir=str(modules),
    )
    with pytest.raises(SettingsError):
        settings.save()
    assert (modules / "synthetic.bblx").read_bytes() == b"module"
    assert not (modules / ".esword4linux-profile").exists()


def test_resources_folder_cannot_be_another_profile_cache(tmp_path, monkeypatch):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    prod = _synthetic_context("prod", env)
    prod.cache_dir.mkdir(parents=True)
    (prod.cache_dir / "catalog.db").write_bytes(b"prod-index")
    monkeypatch.setattr(
        config, "_CURRENT_CONTEXT", context_for("dev", environ=env), raising=False
    )
    settings = Settings(
        resources_dir=str(prod.cache_dir),
        cache_dir=str(tmp_path / "dev-cache"),
    )
    with pytest.raises(SettingsError):
        settings.save()
    assert (prod.cache_dir / "catalog.db").read_bytes() == b"prod-index"


def test_symlinked_catalog_db_to_another_profile_is_rejected(
    tmp_path, monkeypatch
):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    prod = _synthetic_context("prod", env)
    prod.cache_dir.mkdir(parents=True)
    prod_db = prod.cache_dir / "catalog.db"
    prod_db.write_bytes(b"prod-index")
    dev = context_for("dev", environ=env)
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", dev, raising=False)
    dev.cache_dir.mkdir(parents=True)
    link = dev.cache_dir / "catalog.db"
    link.symlink_to(prod_db)
    settings = Settings(
        resources_dir=str(tmp_path / "modules"),
        cache_dir=str(dev.cache_dir),
    )
    with pytest.raises(SettingsError):
        _ = settings.catalog_db
    assert prod_db.read_bytes() == b"prod-index"


# ── startup behavior matrix (F4-06) ──────────────────────────────────────
def test_missing_standard_cache_is_created_on_demand(tmp_path, monkeypatch):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    ctx = context_for("dev", environ=env)
    monkeypatch.setattr(config, "_CURRENT_CONTEXT", ctx, raising=False)
    settings = Settings(resources_dir=str(tmp_path / "modules"))
    assert not ctx.cache_dir.exists()
    assert settings.cache_path == ctx.cache_dir.resolve()
    assert ctx.cache_dir.is_dir()


def test_missing_catalog_and_content_are_recreated_empty(tmp_path, monkeypatch):
    from esword4linux.core.catalog import Catalog
    from esword4linux.core.store import ContentStore

    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        config, "_CURRENT_CONTEXT", context_for("dev", environ=env), raising=False
    )
    custom = tmp_path / "custom-cache"
    custom.mkdir()
    settings = Settings(
        resources_dir=str(tmp_path / "modules"),
        cache_dir=str(custom),
    )
    settings.save()
    assert settings.cache_path == custom.resolve()
    assert not settings.catalog_db.exists()
    assert not settings.content_db.exists()
    catalog = Catalog(settings.catalog_db)
    try:
        assert catalog.is_empty()
    finally:
        catalog.close()
    store = ContentStore(settings.content_db)
    try:
        assert store.total_pages() == 0
    finally:
        store.close()
    assert settings.catalog_db.is_file()
    assert settings.content_db.is_file()


def test_missing_modules_folder_keeps_cache_and_reports_scan_error(
    tmp_path, monkeypatch
):
    from esword4linux.core.context import AppContext

    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        config, "_CURRENT_CONTEXT", context_for("dev", environ=env), raising=False
    )
    missing = tmp_path / "disconnected" / "modules"
    settings = Settings(
        resources_dir=str(missing),
        cache_dir=str(tmp_path / "app-cache"),
    )
    assert not settings.has_resources
    ctx = AppContext(settings)
    try:
        assert ctx.catalog.is_empty()
        with pytest.raises(FileNotFoundError):
            ctx.catalog.scan(missing)
        assert settings.catalog_db.is_file()
    finally:
        ctx.close_all()


def test_disconnected_custom_cache_is_not_reinitialized(tmp_path, monkeypatch):
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        config, "_CURRENT_CONTEXT", context_for("dev", environ=env), raising=False
    )
    mount = tmp_path / "mnt"
    custom = mount / "cache"
    custom.mkdir(parents=True)
    (custom / "catalog.db").write_bytes(b"index")
    (custom / config.PROFILE_MARKER).write_text("dev\n", encoding="utf-8")
    (custom / config.PROFILE_MARKER).chmod(0o600)
    settings = Settings(
        resources_dir=str(tmp_path / "modules"),
        cache_dir=str(custom),
    )
    settings.save()
    shutil.rmtree(mount)
    loaded = Settings.load()
    with pytest.raises(SettingsError):
        _ = loaded.cache_path
    assert not custom.exists()


# ── settings concurrency (F4-07) ─────────────────────────────────────────
def test_first_save_refuses_file_created_by_another_instance(tmp_path):
    settings = Settings(
        resources_dir=str(tmp_path / "modules"),
        cache_dir=_session_cache(),
    )
    settings.settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings.settings_file.write_text('{"resources_dir": "other"}', encoding="utf-8")
    before = settings.settings_file.read_bytes()
    with pytest.raises(SettingsConflictError):
        settings.save()
    assert settings.settings_file.read_bytes() == before


def test_stale_instance_cannot_overwrite_newer_settings(tmp_path):
    first = Settings(
        resources_dir=str(tmp_path / "modules-a"),
        cache_dir=_session_cache(),
    )
    first.save()
    second = Settings.load()
    first.resources_dir = str(tmp_path / "modules-b")
    first.save()
    second.resources_dir = str(tmp_path / "modules-c")
    with pytest.raises(SettingsConflictError):
        second.save()
    assert json.loads(first.settings_file.read_text())["resources_dir"] == str(
        tmp_path / "modules-b"
    )


def test_settings_lock_is_reported_without_overwriting(tmp_path):
    settings = Settings(
        resources_dir=str(tmp_path / "modules-a"),
        cache_dir=_session_cache(),
    )
    settings.save()
    before = settings.settings_file.read_bytes()
    lock_path = settings.settings_file.with_name(
        settings.settings_file.name + ".lock"
    )
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            settings.resources_dir = str(tmp_path / "modules-b")
            with pytest.raises(SettingsConflictError):
                settings.save()
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    assert settings.settings_file.read_bytes() == before


# ── launcher/maintenance behavior (F4-10) ────────────────────────────────
def test_run_sh_diagnoses_missing_venv_without_creating_it(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    shutil.copy2(REPO / "run.sh", checkout / "run.sh")
    (checkout / "run.sh").chmod(0o755)
    env = _clean_env(HOME=str(tmp_path / "home"))
    result = subprocess.run(
        [str(checkout / "run.sh")],
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "make install" in result.stderr
    assert not (checkout / ".venv").exists()


def test_run_sh_diagnoses_incomplete_venv_without_updating_it(tmp_path):
    checkout = tmp_path / "checkout"
    (checkout / ".venv" / "bin").mkdir(parents=True)
    shutil.copy2(REPO / "run.sh", checkout / "run.sh")
    (checkout / "run.sh").chmod(0o755)
    python = checkout / ".venv" / "bin" / "python"
    python.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    python.chmod(0o755)
    env = _clean_env(HOME=str(tmp_path / "home"))
    result = subprocess.run(
        [str(checkout / "run.sh")],
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "make deps" in result.stderr
    assert "pip install" not in (checkout / "run.sh").read_text(encoding="utf-8")


def test_app_reports_invalid_profile_without_traceback(tmp_path):
    env = _clean_env(
        ESWORD4LINUX_PROFILE="bogus",
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
    )
    result = _run_python(
        "from esword4linux.app import main; raise SystemExit(main([]))",
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 1
    assert "cannot load configuration" in result.stderr
    assert "Traceback" not in result.stderr


def test_startup_diagnose_requires_test_profile(tmp_path):
    env = _clean_env(
        ESWORD4LINUX_PROFILE="dev",
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
    )
    env["PYTHONPATH"] = str(REPO / "src")
    out = tmp_path / "diagnose.json"
    result = subprocess.run(
        [
            str(PYTHON),
            "-B",
            str(REPO / "tools" / "startup_diagnose.py"),
            "--cache-dir",
            str(tmp_path / "cache" / "esword4linux-dev"),
            "--out",
            str(out),
        ],
        cwd=REPO,
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 2
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert "TEST session" in payload["error"]


# ── desktop identity (F4-12) ─────────────────────────────────────────────
def test_desktop_file_name_is_profile_specific():
    from esword4linux.app import desktop_file_name

    assert desktop_file_name("prod") == "esword4linux"
    assert desktop_file_name("dev") == "esword4linux-dev"
    assert desktop_file_name("test") == "esword4linux-test"


def test_dev_desktop_template_does_not_collide_with_prod():
    prod = (REPO / "packaging" / "esword4linux.desktop.in").read_text(
        encoding="utf-8"
    )
    dev = (REPO / "packaging" / "esword4linux-dev.desktop.in").read_text(
        encoding="utf-8"
    )
    assert "Name=esword4linux\n" in prod
    assert "Name=esword4linux DEV\n" in dev
    assert "StartupWMClass=esword4linux\n" in prod
    assert "StartupWMClass=esword4linux-dev\n" in dev


def test_make_desktop_installs_only_the_dev_entry(tmp_path):
    home = tmp_path / "home"
    env = _clean_env(HOME=str(home))
    result = subprocess.run(
        ["make", "desktop"],
        cwd=REPO,
        env=env,
        text=True,
        capture_output=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    applications = home / ".local" / "share" / "applications"
    assert (applications / "esword4linux-dev.desktop").is_file()
    assert not (applications / "esword4linux.desktop").exists()
