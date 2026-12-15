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


def _marker_candidates(values: Mapping[str, str]) -> list[Path]:
    roots: list[Path] = []
    raw = values.get(config.RUNTIME_ROOT_ENV)
    if raw:
        roots.append(Path(raw).expanduser())
    roots.append(Path("/usr/share/esword4linux"))
    return [root / INSTALL_MARKER for root in roots]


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


def detect_environment(values: Mapping[str, str] | None = None) -> RuntimeEnvironment:
    """Classify the running application without creating any directory."""
    values = os.environ if values is None else values
    home = Path(values.get("HOME") or "~").expanduser()
    if not home.is_absolute():
        home = Path.home()
    xdg_config = _xdg("XDG_CONFIG_HOME", home / ".config", values)
    xdg_data = _xdg("XDG_DATA_HOME", home / ".local" / "share", values)
    xdg_cache = _xdg("XDG_CACHE_HOME", home / ".cache", values)

    explicit = (
        values.get("ESWORD4LINUX_ENVIRONMENT")
        or values.get(config.PROFILE_ENV)
        or ""
    ).strip().lower()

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

    marker = find_install_marker(values)
    if marker is not None:
        path, data = marker
        kind = str(data["environment"])
        registry = home / ".esword4linux" if kind == PROD else _dev_registry(
            home, values
        )
        return _environment(
            kind, registry, home=home, xdg_config=xdg_config, xdg_data=xdg_data,
            xdg_cache=xdg_cache, source=str(data.get("origin") or "installed"),
            marker=path, reason=f"installation marker {path}",
        )

    source_root = _source_root()
    if source_root is not None:
        return _environment(
            DEV, source_root / ".esword4linux", home=home,
            xdg_config=xdg_config, xdg_data=xdg_data, xdg_cache=xdg_cache,
            source="source", reason=f"source checkout {source_root}",
        )

    if sys.prefix != sys.base_prefix and _package_under(Path(sys.prefix)):
        return _environment(
            DEV, _dev_registry(home, values), home=home,
            xdg_config=xdg_config, xdg_data=xdg_data, xdg_cache=xdg_cache,
            source="venv", reason=f"virtual environment {sys.prefix}",
        )

    if explicit == DEV:
        return _environment(
            DEV, _dev_registry(home, values), home=home,
            xdg_config=xdg_config, xdg_data=xdg_data, xdg_cache=xdg_cache,
            source="explicit", reason="explicit DEV environment",
        )
    if explicit == PROD:
        return _environment(
            AMBIGUOUS, home / ".esword4linux", home=home,
            xdg_config=xdg_config, xdg_data=xdg_data, xdg_cache=xdg_cache,
            source="ambiguous", reason="PROD requested without installation marker",
            writable=False,
        )

    origin = config.runtime_origin()
    return _environment(
        AMBIGUOUS, home / ".esword4linux", home=home,
        xdg_config=xdg_config, xdg_data=xdg_data, xdg_cache=xdg_cache,
        source=origin, reason=f"unverified runtime origin: {origin}",
        writable=False,
    )


def _dev_registry(home: Path, values: Mapping[str, str]) -> Path:
    source = _source_root()
    if source is not None:
        return source / ".esword4linux"
    # A non-editable venv has no repository root; keep DEV out of PROD.
    return home / ".esword4linux-dev"
