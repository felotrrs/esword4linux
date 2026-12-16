"""Effective runtime environment: PROD, DEV, TEST or ambiguous.

The environment is decided from the provenance of the imported package and
from an explicit, read-only installation marker, not from the working
directory, the executable name or a modifiable environment variable alone.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .. import APP_NAME
from .. import config

PROD = "prod"
DEV = "dev"
TEST = "test"
AMBIGUOUS = "ambiguous"
VALID = (PROD, DEV, TEST, AMBIGUOUS)

INSTALL_MARKER = "install.json"
MARKER_APP = "esword4linux"
MARKER_FORMAT = 1
# Debian/portable runtime contract: the launcher sets ESWORD4LINUX_ROOT and the
# installed package lives under <root>/app.  The system marker belongs only to
# the canonical Debian runtime root; it is never evidence about an arbitrary
# source checkout or another runtime on the same host.
SYSTEM_RUNTIME_ROOT = Path("/opt/esword4linux")
SYSTEM_MARKER_ROOT = Path("/usr/share/esword4linux")


class RuntimeError_(RuntimeError):
    """The runtime environment cannot be resolved safely."""


@dataclass(frozen=True)
class RuntimeEnvironment:
    kind: str
    registry_root: Path
    home: Path
    xdg_config_home: Path
    xdg_data_home: Path
    xdg_cache_home: Path
    source: str = ""
    marker: Path | None = None
    reason: str = ""
    writable: bool = True

    @property
    def is_prod(self) -> bool:
        return self.kind == PROD

    @property
    def is_dev(self) -> bool:
        return self.kind == DEV

    @property
    def is_test(self) -> bool:
        return self.kind == TEST

    @property
    def is_ambiguous(self) -> bool:
        return self.kind == AMBIGUOUS

    @property
    def default_profile_name(self) -> str:
        user = linux_user_name()
        return f"{user}-dev" if self.is_dev else user


def _xdg(name: str, default: Path, values: Mapping[str, str]) -> Path:
    raw = values.get(name)
    path = Path(raw).expanduser() if raw else default
    if not path.is_absolute():
        raise RuntimeError_(f"{name} must be absolute: {raw!r}")
    return path


def linux_user_name() -> str:
    """Reliable local user name; environment variables are only a fallback."""
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        try:
            import getpass

            return getpass.getuser()
        except Exception:
            return f"user-{os.getuid()}"


def _package_file() -> Path:
    return Path(__file__).resolve()


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _installed_runtime_root(values: Mapping[str, str]) -> Path | None:
    """Return the declared runtime root only when this package belongs to it.

    The launcher exports ESWORD4LINUX_ROOT.  A source checkout that merely
    inherits that variable is not an installed runtime, and an arbitrary root
    without the package under <root>/app is not this runtime's marker either.
    """
    raw = values.get(config.RUNTIME_ROOT_ENV)
    if raw is None or not raw.strip():
        return None
    root = Path(raw).expanduser()
    if not root.is_absolute():
        raise RuntimeError_(
            f"{config.RUNTIME_ROOT_ENV} must be absolute: {raw!r}"
        )
    root = root.resolve(strict=False)
    app = (root / "app").resolve(strict=False)
    here = _package_file()
    if _is_under(here, app):
        return root
    return None


def _marker_candidates(values: Mapping[str, str]) -> list[Path]:
    root = _installed_runtime_root(values)
    if root is None:
        return []
    candidates: list[Path] = []
    if root == SYSTEM_RUNTIME_ROOT.resolve(strict=False):
        candidates.append(SYSTEM_MARKER_ROOT.resolve(strict=False) / INSTALL_MARKER)
    candidates.append(root / INSTALL_MARKER)
    unique: list[Path] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique


def read_install_marker(path: str | Path) -> dict | None:
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if data.get("app") != MARKER_APP:
        return None
    if int(data.get("format", 0)) != MARKER_FORMAT:
        return None
    if data.get("environment") not in (PROD, DEV):
        return None
    return data


def find_install_marker(values: Mapping[str, str] | None = None) -> tuple[Path, dict] | None:
    values = os.environ if values is None else values
    for candidate in _marker_candidates(values):
        data = read_install_marker(candidate)
        if data is not None:
            return candidate, data
    return None


def _source_root() -> Path | None:
    return config._source_checkout()


def _package_under(prefix: Path) -> bool:
    try:
        here = Path(__file__).resolve()
        return here == prefix or prefix in here.parents
    except OSError:
        return False


def _environment(
    kind: str,
    registry_root: Path,
    *,
    home: Path,
    xdg_config: Path,
    xdg_data: Path,
    xdg_cache: Path,
    source: str,
    marker: Path | None = None,
    reason: str = "",
    writable: bool = True,
) -> RuntimeEnvironment:
    return RuntimeEnvironment(
        kind=kind,
        registry_root=registry_root,
        home=home,
        xdg_config_home=xdg_config,
        xdg_data_home=xdg_data,
        xdg_cache_home=xdg_cache,
        source=source,
        marker=marker,
        reason=reason,
        writable=writable,
    )


def _explicit_selection(values: Mapping[str, str]) -> tuple[str, str]:
    environment = str(values.get("ESWORD4LINUX_ENVIRONMENT") or "").strip().lower()
    profile = str(values.get(config.PROFILE_ENV) or "").strip().lower()
    if environment and profile and environment != profile:
        return "", (
            "conflicting environment selectors: ESWORD4LINUX_ENVIRONMENT="
            f"{environment!r} and {config.PROFILE_ENV}={profile!r}"
        )
    explicit = environment or profile
    if explicit and explicit not in (PROD, DEV, TEST):
        return "", (
            f"invalid profile selector {explicit!r}; expected prod, dev, test"
        )
    return explicit, ""


def detect_environment(values: Mapping[str, str] | None = None) -> RuntimeEnvironment:
    """Classify the running application without creating any directory.

    Source/editable code is DEV even when a PROD marker exists on the same
    host.  An installation marker is consulted only for the installed runtime
    whose ``<root>/app`` actually contains the imported package.  Contradictory
    or unverified combinations are read-only ``ambiguous`` environments.
    """
    values = os.environ if values is None else values
    home = Path(values.get("HOME") or "~").expanduser()
    if not home.is_absolute():
        home = Path.home()
    xdg_config = _xdg("XDG_CONFIG_HOME", home / ".config", values)
    xdg_data = _xdg("XDG_DATA_HOME", home / ".local" / "share", values)
    xdg_cache = _xdg("XDG_CACHE_HOME", home / ".cache", values)

    def ambiguous(reason: str, source: str = "ambiguous") -> RuntimeEnvironment:
        return _environment(
            AMBIGUOUS, home / ".esword4linux", home=home,
            xdg_config=xdg_config, xdg_data=xdg_data, xdg_cache=xdg_cache,
            source=source, reason=reason, writable=False,
        )

    explicit, selector_error = _explicit_selection(values)
    if selector_error:
        return ambiguous(selector_error)

    # TEST is a validated temporary session, never a persistent profile.
    if explicit == TEST:
        try:
            context = config.context_for(TEST, values)
        except Exception as exc:
            raise RuntimeError_(f"invalid TEST session: {exc}") from exc
        root = Path(context.session_root or context.config_dir) / ".esword4linux"
        return _environment(
            TEST, root, home=home, xdg_config=xdg_config, xdg_data=xdg_data,
            xdg_cache=xdg_cache, source="test", reason="exclusive test session",
        )

    source_root = _source_root()
    if source_root is not None:
        if explicit in ("", DEV):
            return _environment(
                DEV, source_root / ".esword4linux", home=home,
                xdg_config=xdg_config, xdg_data=xdg_data,
                xdg_cache=xdg_cache, source="source",
                reason=f"source checkout {source_root}",
            )
        return ambiguous(
            f"source checkout {source_root} cannot select {explicit.upper()}",
            source="source",
        )

    installed_root = _installed_runtime_root(values)
    if installed_root is not None:
        marker = find_install_marker(values)
        if marker is None:
            return ambiguous(
                f"installed runtime {installed_root} has no verified "
                f"installation marker {installed_root / INSTALL_MARKER}",
                source="installed",
            )
        path, data = marker
        kind = str(data["environment"])
        if kind not in (PROD, DEV):
            return ambiguous(
                f"installation marker {path} declares unknown environment "
                f"{kind!r}",
                source="installed",
            )
        if explicit and explicit != kind:
            return ambiguous(
                f"requested {explicit.upper()} contradicts {kind.upper()} "
                f"installation marker {path}",
                source=str(data.get("origin") or "installed"),
            )
        registry = home / ".esword4linux" if kind == PROD else _dev_registry(
            home, values
        )
        return _environment(
            kind, registry, home=home, xdg_config=xdg_config,
            xdg_data=xdg_data, xdg_cache=xdg_cache,
            source=str(data.get("origin") or "installed"),
            marker=path,
            reason=f"installation marker {path} for runtime {installed_root}",
        )

    if sys.prefix != sys.base_prefix and _package_under(Path(sys.prefix)):
        if explicit in ("", DEV):
            return _environment(
                DEV, _dev_registry(home, values), home=home,
                xdg_config=xdg_config, xdg_data=xdg_data,
                xdg_cache=xdg_cache, source="venv",
                reason=f"virtual environment {sys.prefix}",
            )
        return ambiguous(
            f"virtual environment {sys.prefix} cannot select "
            f"{explicit.upper()}",
            source="venv",
        )

    origin = config.runtime_origin()
    reason = f"unverified runtime origin: {origin}"
    if explicit:
        reason += f"; requested {explicit.upper()}"
    return ambiguous(reason, source=origin)


def _dev_registry(home: Path, values: Mapping[str, str]) -> Path:
    source = _source_root()
    if source is not None:
        return source / ".esword4linux"
    # A non-editable venv has no repository root; keep DEV out of PROD.
    return home / ".esword4linux-dev"
