"""Application settings and execution profiles.

All writable state lives under the XDG directories. No file inside the
user-selected modules folder is ever modified.

The process has exactly one execution profile, resolved before any settings,
catalog or index path is used:

``prod``
    The installed runtime. It keeps the historical XDG paths.
``dev``
    A source checkout or editable install. It uses ``*-dev`` paths.
``test``
    A temporary test run. It requires an exclusive temporary session.
``ambiguous``
    An installed runtime that cannot be classified safely; it never selects
    PROD silently.

Profile selection is intentionally explicit. ``ESWORD4LINUX_PROFILE`` wins;
without it, a source checkout defaults to ``dev``, a clearly installed runtime
to ``prod``, and an ambiguous runtime to ``dev``. Invalid values are rejected.
PROD is rejected from source/editable/ambiguous origins. There is no silent
fallback to PROD.

A TEST session is a small filesystem contract, not merely "a directory under
``/tmp``". ``create_test_session()`` creates a private root, writes an exclusive
session marker and a TEST profile marker, and exports
``ESWORD4LINUX_TEST_ROOT``/``ESWORD4LINUX_TEST_SESSION``. Every TEST process
validates those values against the marker before using any path. A subprocess
that inherits the environment is part of the same session; an unrelated
session that happens to reuse the same XDG directories is rejected.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Mapping

from . import APP_NAME

PROFILE_ENV = "ESWORD4LINUX_PROFILE"
RUNTIME_ROOT_ENV = "ESWORD4LINUX_ROOT"
TEST_SESSION_ENV = "ESWORD4LINUX_TEST_SESSION"
TEST_ROOT_ENV = "ESWORD4LINUX_TEST_ROOT"
VALID_PROFILES = ("prod", "dev", "test")
PROFILE_MARKER = ".esword4linux-profile"
TEST_SESSION_MARKER = ".esword4linux-test-session"
ORIGIN_SOURCE = "source"
ORIGIN_INSTALLED = "installed"
ORIGIN_AMBIGUOUS = "ambiguous"

_TEST_TOKEN = re.compile(r"^[0-9a-f]{32}$")
_PERSISTENT_NAMES = (
    "catalog.db",
    "catalog.db-wal",
    "catalog.db-shm",
    "content.db",
    "content.db-wal",
    "content.db-shm",
    "settings.json",
)


class ConfigError(RuntimeError):
    """Invalid runtime configuration."""


class SettingsError(ConfigError):
    """A settings file could not be read, validated or written."""


class SettingsConflictError(SettingsError):
    """The settings file changed after this instance loaded it."""


def _default_home() -> Path:
    raw = os.environ.get("HOME") or "~"
    return Path(raw).expanduser()


def _resolved(path: str | Path) -> Path:
    return Path(path).expanduser().resolve(strict=False)


def _expand_user(value: str | Path, home: Path) -> Path:
    """Expand ``~`` against the context's captured HOME, not os.environ."""
    raw = str(value)
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return home / raw[2:]
    return Path(raw).expanduser()


SQLITE_SIDECARS = ("-wal", "-shm", "-journal")


def sqlite_sidecar_paths(db_path: str | Path) -> tuple[Path, ...]:
    """Companion files SQLite may create next to a database."""
    path = Path(db_path)
    return tuple(Path(str(path) + suffix) for suffix in SQLITE_SIDECARS)


def _validate_sqlite_family(
    db_path: Path,
    cache_dir: Path,
    context: RuntimeContext,
) -> Path:
    """Validate the main database and every effective sidecar destination.

    SQLite 3.45.1 creates ``-wal``/``-shm``/``-journal`` next to the *resolved*
    database target, not next to a symlink. The main target and all sidecars
    must stay inside the profile cache (and TEST session). Existing sidecars
    may not be symlinks or non-regular files.
    """
    main = _resolved(db_path)
    cache = _resolved(cache_dir)
    if not _is_inside(main, cache):
        raise SettingsError(
            f"SQLite database target {main} is outside the cache {cache}"
        )
    if context.profile == "test":
        _ensure_test_within_session(main, context, "SQLite database target")
    candidates = {main, *sqlite_sidecar_paths(main)}
    # Also inspect stale sidecars next to the opened path when it is a symlink.
    candidates.update(sqlite_sidecar_paths(Path(db_path)))
    for candidate in candidates:
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise SettingsError(
                f"cannot inspect SQLite auxiliary {candidate}: {exc}"
            ) from exc
        if not stat.S_ISREG(info.st_mode):
            raise SettingsError(
                f"SQLite auxiliary is not a regular file: {candidate}"
            )
        resolved = _resolved(candidate)
        if not _is_inside(resolved, cache):
            raise SettingsError(
                f"SQLite auxiliary target {resolved} is outside the cache {cache}"
            )
        if context.profile == "test":
            _ensure_test_within_session(resolved, context, "SQLite auxiliary")
    return main


def _overlaps(left: Path, right: Path) -> bool:
    """True when two resolved paths are equal or contain one another."""
    return left == right or left in right.parents or right in left.parents


def _is_inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


@dataclass(frozen=True)
class RuntimeContext:
    """The effective profile, captured environment and persistent paths.

    ``home``, ``xdg_config_home`` and ``xdg_cache_home`` are captured when the
    context is created. ``protection_roots`` is derived from those values (and
    from the read-only settings of the other profiles) at the same moment.
    Later changes to ``os.environ`` cannot silently change the isolation rules
    of the active context. Filesystem checks (markers, symlinks, existence)
    remain dynamic.
    """

    profile: str
    config_dir: Path
    settings_file: Path
    cache_dir: Path
    source: str
    home: Path = field(default_factory=_default_home)
    xdg_config_home: Path | None = None
    xdg_cache_home: Path | None = None
    session_root: Path | None = None
    session_token: str = ""
    protection_roots: tuple[tuple[str, tuple[Path, ...]], ...] = ()

    def __post_init__(self) -> None:
        if self.profile not in VALID_PROFILES:
            raise ConfigError(
                f"invalid profile {self.profile!r}; expected one of "
                f"{', '.join(VALID_PROFILES)}"
            )
        if self.profile == "prod" and self.source != ORIGIN_INSTALLED:
            raise ConfigError(
                "the PROD profile is only valid for an installed runtime; "
                f"this process is {self.source}"
            )
        home = _resolved(self.home)
        object.__setattr__(self, "home", home)
        config_home = (
            _resolved(self.xdg_config_home)
            if self.xdg_config_home is not None
            else _resolved(self.config_dir.parent)
        )
        cache_home = (
            _resolved(self.xdg_cache_home)
            if self.xdg_cache_home is not None
            else _resolved(self.cache_dir.parent)
        )
        object.__setattr__(self, "xdg_config_home", config_home)
        object.__setattr__(self, "xdg_cache_home", cache_home)
        object.__setattr__(self, "config_dir", _resolved(self.config_dir))
        object.__setattr__(self, "settings_file", _resolved(self.settings_file))
        object.__setattr__(self, "cache_dir", _resolved(self.cache_dir))

        if self.profile == "test":
            if not self.session_root or not self.session_token:
                raise ConfigError(
                    "TEST requires ESWORD4LINUX_TEST_ROOT and "
                    "ESWORD4LINUX_TEST_SESSION; use create_test_session()"
                )
            _validate_test_context(
                self.config_dir,
                self.cache_dir,
                self.session_root,
                self.session_token,
            )
            object.__setattr__(self, "session_root", _resolved(self.session_root))
            object.__setattr__(
                self, "session_token", self.session_token.strip().lower()
            )
        elif self.session_root or self.session_token:
            raise ConfigError("session fields are only valid for TEST")

        values = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(config_home),
            "XDG_CACHE_HOME": str(cache_home),
        }
        if self.profile == "test":
            values[TEST_ROOT_ENV] = str(self.session_root)
            values[TEST_SESSION_ENV] = self.session_token
        roots = _all_profile_roots(values)
        # Protection roots are always derived from the captured environment;
        # a caller cannot inject a weaker set through the constructor.
        object.__setattr__(
            self,
            "protection_roots",
            tuple(
                (name, tuple(sorted(paths, key=str)))
                for name, paths in sorted(roots.items())
            ),
        )


def _xdg(env: str, default: str, environ: Mapping[str, str] | None = None) -> Path:
    """Return an absolute XDG directory; empty means the XDG default.

    ``~`` is expanded with the mapping's ``HOME`` when one is supplied, so an
    explicit environment mapping behaves like a real process environment.
    """
    values = os.environ if environ is None else environ
    raw = values.get(env)
    if raw is None or raw == "":
        raw = default
    if raw == "~" or raw.startswith("~/"):
        home = values.get("HOME")
        if home:
            raw = str(Path(home) / raw[2:]) if raw != "~" else home
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ConfigError(f"{env} must be an absolute path, got {raw!r}")
    return path


def _source_checkout() -> Path | None:
    """Return a verified source root, or ``None``."""
    here = Path(__file__).resolve()
    package_init = (here.parent / "__init__.py").resolve()
    for parent in here.parents:
        candidate = (parent / "src" / APP_NAME / "__init__.py").resolve()
        if (
            (parent / "pyproject.toml").is_file()
            and candidate.is_file()
            and candidate == package_init
        ):
            return parent
    return None


def _installed_roots() -> list[Path]:
    """Directories that make an import a real installation, not a checkout."""
    roots: list[Path] = []
    try:
        roots.append(Path(sys.base_prefix).resolve())
    except OSError:
        pass
    runtime_root = os.environ.get(RUNTIME_ROOT_ENV)
    if runtime_root:
        try:
            roots.append((Path(runtime_root).expanduser() / "app").resolve())
        except OSError:
            pass
    return roots


def runtime_origin() -> str:
    """Classify the running package without owner-specific absolute paths."""
    if _source_checkout() is not None:
        return ORIGIN_SOURCE
    here = Path(__file__).resolve()
    for root in _installed_roots():
        if here == root or root in here.parents:
            return ORIGIN_INSTALLED
    return ORIGIN_AMBIGUOUS


def _normalise_profile(value: str) -> str:
    profile = (value or "").strip().lower()
    if profile not in VALID_PROFILES:
        raise ConfigError(
            f"invalid {PROFILE_ENV}={value!r}; expected one of "
            f"{', '.join(VALID_PROFILES)}"
        )
    return profile


# ── TEST session contract ────────────────────────────────────────────────
def _read_marker(
    path: Path,
    *,
    kind: str,
    required: bool,
    error: type[Exception] = ConfigError,
) -> str | None:
    """Read a regular marker, rejecting links, invalid modes and garbage."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        if required:
            raise error(f"{kind} marker is missing: {path}")
        return None
    except OSError as exc:
        raise error(f"cannot inspect {kind} marker {path}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise error(f"{kind} marker is not a regular file: {path}")
    if info.st_mode & 0o022:
        raise error(f"{kind} marker is group/world writable: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise error(f"cannot read {kind} marker {path}: {exc}") from exc
    if len(text) > 128:
        raise error(f"{kind} marker is too large: {path}")
    return text.strip()


def _validate_test_context(
    config_dir: Path,
    cache_dir: Path,
    session_root: Path,
    session_token: str,
) -> None:
    """Validate a TEST root and its session marker before any write."""
    token = (session_token or "").strip().lower()
    if not _TEST_TOKEN.fullmatch(token):
        raise ConfigError("invalid TEST session token")
    root = Path(session_root).expanduser()
    if not root.is_absolute():
        raise ConfigError(
            f"{TEST_ROOT_ENV} must be an absolute path, got {str(session_root)!r}"
        )
    if root.is_symlink():
        raise ConfigError(f"TEST session root must not be a symlink: {root}")
    root = _resolved(root)
    temp_root = _resolved(tempfile.gettempdir())
    if temp_root not in root.parents:
        raise ConfigError(
            f"TEST session root must be a per-run directory under "
            f"{temp_root}, got {root}"
        )
    config = _resolved(config_dir)
    cache = _resolved(cache_dir)
    for label, path in (("config", config), ("cache", cache)):
        if not _is_inside(path, root):
            raise ConfigError(
                f"TEST {label} directory {path} is outside session root {root}"
            )
    if config == cache or _overlaps(config, cache):
        raise ConfigError("TEST config and cache directories must be separate")
    session_marker = _read_marker(
        root / TEST_SESSION_MARKER,
        kind="TEST session",
        required=True,
    )
    if session_marker != token:
        raise ConfigError("TEST session marker does not match the active session")
    # A session root may sit below a profile-marked directory. It must never
    # be inside another profile's writable space. The root itself does not
    # carry a profile marker: the XDG config/cache roots do, so unrelated
    # development paths that happen to be siblings of the session are not
    # forced to belong to TEST.
    for directory in (root, *root.parents):
        marker = directory / PROFILE_MARKER
        try:
            marker.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ConfigError(
                f"cannot inspect profile marker {marker}: {exc}"
            ) from exc
        value = _read_marker(
            marker, kind="profile", required=True, error=ConfigError
        )
        if value not in VALID_PROFILES:
            raise ConfigError(f"invalid profile marker {marker}: {value!r}")
        if value != "test":
            raise ConfigError(
                f"TEST session root {root} is inside a {value} profile ({marker})"
            )


def _test_session(
    values: Mapping[str, str],
) -> tuple[Path, Path, Path, str]:
    """Return ``(config_home, cache_home, session_root, token)`` for TEST."""
    raw_config = values.get("XDG_CONFIG_HOME")
    raw_cache = values.get("XDG_CACHE_HOME")
    raw_root = values.get(TEST_ROOT_ENV)
    raw_token = values.get(TEST_SESSION_ENV)
    if not raw_config or not raw_cache or not raw_root or not raw_token:
        raise ConfigError(
            "TEST requires XDG_CONFIG_HOME, XDG_CACHE_HOME, "
            f"{TEST_ROOT_ENV} and {TEST_SESSION_ENV}; use create_test_session()"
        )
    config_home = _xdg("XDG_CONFIG_HOME", "~/.config", values)
    cache_home = _xdg("XDG_CACHE_HOME", "~/.cache", values)
    root = Path(raw_root).expanduser()
    if not root.is_absolute():
        raise ConfigError(
            f"{TEST_ROOT_ENV} must be an absolute path, got {raw_root!r}"
        )
    token = raw_token.strip().lower()
    config_dir = config_home / f"{APP_NAME}-test"
    cache_dir = cache_home / f"{APP_NAME}-test"
    _validate_test_context(config_dir, cache_dir, root, token)
    return config_home, cache_home, _resolved(root), token


def _write_exclusive_marker(path: Path, value: str, *, kind: str) -> None:
    """Create a marker atomically; never replace an existing one."""
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        existing = _read_marker(path, kind=kind, required=True)
        if existing != value:
            raise ConfigError(
                f"{kind} marker already exists with a different owner: {path}"
            )
        return
    except OSError as exc:
        raise ConfigError(f"cannot create {kind} marker {path}: {exc}") from exc
    try:
        os.write(fd, (value + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def create_test_session(
    root: str | Path | None = None,
    *,
    prefix: str = "esword4linux-test-",
    adopt_existing: bool = False,
    config_name: str = "config",
    cache_name: str = "cache",
) -> RuntimeContext:
    """Create an exclusive TEST session and make it the active context.

    ``root`` is normally created exclusively. ``adopt_existing`` exists for a
    harness such as pytest that already owns a private, empty ``tmp_path``
    (mode 0700): it verifies the directory is real, empty and not
    group/world-writable before writing the session markers. The caller owns
    the root; ``cleanup_test_session()`` removes it only after verifying the
    markers. Subprocesses inherit the exported root and token and therefore
    share the session deliberately; an unrelated process that reuses the same
    paths without the token is rejected.
    """
    if not re.fullmatch(r"[A-Za-z0-9._-]+", config_name) or config_name in (".", ".."):
        raise ConfigError(f"invalid TEST config directory name: {config_name!r}")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", cache_name) or cache_name in (".", ".."):
        raise ConfigError(f"invalid TEST cache directory name: {cache_name!r}")
    temp_root = _resolved(tempfile.gettempdir())
    created = root is None
    if root is None:
        session_root = Path(tempfile.mkdtemp(prefix=prefix))
    else:
        session_root = Path(root).expanduser()
        if not session_root.is_absolute():
            raise ConfigError("TEST session root must be absolute")
        session_root = _resolved(session_root)
        if temp_root not in session_root.parents:
            raise ConfigError(
                f"TEST session root must be under {temp_root}: {session_root}"
            )
        if adopt_existing:
            if session_root.is_symlink() or not session_root.is_dir():
                raise ConfigError(
                    f"TEST session root is not a real directory: {session_root}"
                )
            if session_root.stat().st_mode & 0o022:
                raise ConfigError(
                    f"TEST session root is group/world writable: {session_root}"
                )
            try:
                if any(session_root.iterdir()):
                    raise ConfigError(
                        f"TEST session root is not empty: {session_root}"
                    )
            except OSError as exc:
                raise ConfigError(
                    f"cannot inspect TEST session root {session_root}: {exc}"
                ) from exc
            created = False
        else:
            try:
                session_root.mkdir(mode=0o700, parents=False, exist_ok=False)
            except FileExistsError as exc:
                raise ConfigError(
                    f"TEST session root already exists: {session_root}"
                ) from exc
            except OSError as exc:
                raise ConfigError(
                    f"cannot create TEST session root {session_root}: {exc}"
                ) from exc
            created = True

    token = secrets.token_hex(16)
    try:
        _write_exclusive_marker(
            session_root / TEST_SESSION_MARKER, token, kind="TEST session"
        )
        config_home = session_root / config_name
        cache_home = session_root / cache_name
        config_home.mkdir(mode=0o700, exist_ok=False)
        cache_home.mkdir(mode=0o700, exist_ok=False)
        _write_exclusive_marker(
            config_home / PROFILE_MARKER, "test", kind="TEST profile"
        )
        _write_exclusive_marker(
            cache_home / PROFILE_MARKER, "test", kind="TEST profile"
        )
        values = dict(os.environ)
        values.update(
            {
                PROFILE_ENV: "test",
                "XDG_CONFIG_HOME": str(config_home),
                "XDG_CACHE_HOME": str(cache_home),
                TEST_ROOT_ENV: str(session_root),
                TEST_SESSION_ENV: token,
            }
        )
        _test_session(values)
    except Exception:
        if created:
            shutil.rmtree(session_root, ignore_errors=True)
        raise

    os.environ.update(
        {
            PROFILE_ENV: "test",
            "XDG_CONFIG_HOME": str(config_home),
            "XDG_CACHE_HOME": str(cache_home),
            TEST_ROOT_ENV: str(session_root),
            TEST_SESSION_ENV: token,
        }
    )
    reset_context_for_tests()
    return current_context()


def temporary_test_context(prefix: str = "esword4linux-test-") -> RuntimeContext:
    """Create a unique temporary TEST context; the caller must clean it."""
    return create_test_session(prefix=prefix)


def session_environ(context: RuntimeContext) -> dict[str, str]:
    """Environment that lets a subprocess join exactly this TEST session."""
    if context.profile != "test" or not context.session_root:
        raise ConfigError("not a TEST context")
    return {
        PROFILE_ENV: "test",
        "XDG_CONFIG_HOME": str(context.xdg_config_home),
        "XDG_CACHE_HOME": str(context.xdg_cache_home),
        TEST_ROOT_ENV: str(context.session_root),
        TEST_SESSION_ENV: context.session_token,
    }


def cleanup_test_session(context: RuntimeContext) -> None:
    """Remove a TEST session root only when its markers still match.

    The check makes it safe to call from a fixture or QA teardown: a directory
    that was not created by this session (or whose marker changed) is never
    deleted.
    """
    if context.profile != "test" or not context.session_root:
        raise ConfigError("not a TEST context")
    root = Path(context.session_root).expanduser()
    if not root.is_absolute() or root.is_symlink():
        raise SettingsError(f"refusing to clean an unsafe TEST root: {root}")
    root = _resolved(root)
    temp_root = _resolved(tempfile.gettempdir())
    if temp_root not in root.parents:
        raise SettingsError(f"refusing to clean a non-temporary root: {root}")
    if not root.exists():
        return
    marker = _read_marker(
        root / TEST_SESSION_MARKER,
        kind="TEST session",
        required=True,
        error=SettingsError,
    )
    if marker != context.session_token:
        raise SettingsError(f"TEST session marker changed; refusing to clean {root}")
    shutil.rmtree(root)


def reset_context_for_tests() -> None:
    """Forget the cached context; only for test process setup."""
    global _CURRENT_CONTEXT
    _CURRENT_CONTEXT = None


# ── profile selection ───────────────────────────────────────────────────
def _paths_for_profile(
    name: str,
    values: Mapping[str, str],
    *,
    validate_test: bool = True,
) -> tuple[Path, Path]:
    if name == "test" and validate_test:
        config_home, cache_home, _root, _token = _test_session(values)
    else:
        config_home = _xdg("XDG_CONFIG_HOME", "~/.config", values)
        cache_home = _xdg("XDG_CACHE_HOME", "~/.cache", values)
    suffix = APP_NAME if name == "prod" else f"{APP_NAME}-{name}"
    return config_home / suffix, cache_home / suffix


def selected_profile(environ: Mapping[str, str] | None = None) -> str:
    """Return the explicit profile, or a safe source/install default."""
    values = os.environ if environ is None else environ
    origin = runtime_origin()
    raw = values.get(PROFILE_ENV)
    if raw is not None:
        profile = _normalise_profile(raw)
        if profile == "prod" and origin != ORIGIN_INSTALLED:
            raise ConfigError(
                "refusing PROD from a non-installed runtime "
                f"({origin}); use dev or test"
            )
        if profile == "dev" and origin == ORIGIN_INSTALLED:
            raise ConfigError(
                "refusing DEV from an installed runtime "
                f"({origin}); use prod or test"
            )
        return profile
    if origin == ORIGIN_INSTALLED:
        return "prod"
    return "dev"


def context_for(
    profile: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> RuntimeContext:
    """Build an immutable context without creating any directory."""
    values = os.environ if environ is None else environ
    origin = runtime_origin()
    name = _normalise_profile(profile) if profile is not None else selected_profile(values)
    if name == "prod" and origin != ORIGIN_INSTALLED:
        raise ConfigError(
            "refusing a PROD context from a non-installed runtime "
            f"({origin})"
        )
    if name == "dev" and origin == ORIGIN_INSTALLED:
        raise ConfigError(
            "refusing a DEV context from an installed runtime "
            f"({origin})"
        )
    if name == "test":
        config_home, cache_home, session_root, token = _test_session(values)
    else:
        config_home = _xdg("XDG_CONFIG_HOME", "~/.config", values)
        cache_home = _xdg("XDG_CACHE_HOME", "~/.cache", values)
        session_root, token = None, ""
    suffix = APP_NAME if name == "prod" else f"{APP_NAME}-{name}"
    config_dir = config_home / suffix
    cache_dir = cache_home / suffix
    return RuntimeContext(
        profile=name,
        config_dir=config_dir,
        settings_file=config_dir / "settings.json",
        cache_dir=cache_dir,
        source=origin,
        home=Path(values.get("HOME") or "~").expanduser(),
        xdg_config_home=config_home,
        xdg_cache_home=cache_home,
        session_root=session_root,
        session_token=token,
    )


_CURRENT_CONTEXT: RuntimeContext | None = None


def current_context() -> RuntimeContext:
    """Return the single context for this process."""
    global _CURRENT_CONTEXT
    if _CURRENT_CONTEXT is None:
        _CURRENT_CONTEXT = context_for()
    return _CURRENT_CONTEXT


# ── protection roots and ownership markers ──────────────────────────────
def _settings_data(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _all_profile_roots(
    environ: Mapping[str, str] | None = None,
) -> dict[str, set[Path]]:
    """Return profile roots and configured custom paths/libraries.

    The mapping is captured when a ``RuntimeContext`` is created, so later
    changes to ``os.environ`` cannot alter the active isolation rules.
    """
    values = os.environ if environ is None else environ
    roots: dict[str, set[Path]] = {name: set() for name in VALID_PROFILES}
    roots["library"] = set()
    for name in VALID_PROFILES:
        if name == "test":
            try:
                config_home, cache_home, root, _token = _test_session(values)
            except ConfigError:
                continue
            config_dir = config_home / f"{APP_NAME}-test"
            cache_dir = cache_home / f"{APP_NAME}-test"
            roots["test"].update(
                {_resolved(config_dir), _resolved(cache_dir), _resolved(root)}
            )
        else:
            try:
                config_dir, cache_dir = _paths_for_profile(
                    name, values, validate_test=False
                )
            except ConfigError:
                continue
            roots[name].update({_resolved(config_dir), _resolved(cache_dir)})
        data = _settings_data(config_dir / "settings.json")
        custom_cache = data.get("cache_dir")
        if isinstance(custom_cache, str) and custom_cache.strip():
            roots[name].add(_resolved(custom_cache))
        library = data.get("resources_dir")
        if isinstance(library, str) and library.strip():
            roots["library"].add(_resolved(library))

    home = _resolved(Path(values.get("HOME") or "~").expanduser())
    historical_config = home / ".config" / APP_NAME
    roots["prod"].add(_resolved(historical_config))
    roots["prod"].add(_resolved(home / ".cache" / APP_NAME))
    historical = _settings_data(historical_config / "settings.json")
    if isinstance(historical.get("cache_dir"), str) and historical["cache_dir"].strip():
        roots["prod"].add(_resolved(historical["cache_dir"]))
    if isinstance(historical.get("resources_dir"), str) and historical["resources_dir"].strip():
        roots["library"].add(_resolved(historical["resources_dir"]))
    return roots


def _ancestor_markers(path: Path, context: RuntimeContext) -> bool:
    """Check every profile marker on the path's ancestor chain.

    Any incompatible or invalid marker is a hard error. A compatible marker
    establishes ownership. The function never creates anything.
    """
    try:
        is_dir = path.is_dir()
    except OSError:
        is_dir = False
    start = path if is_dir else path.parent
    owned = False
    for directory in (start, *start.parents):
        marker = directory / PROFILE_MARKER
        try:
            marker.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise SettingsError(
                f"cannot inspect profile marker {marker}: {exc}"
            ) from exc
        value = _read_marker(
            marker, kind="profile", required=True, error=SettingsError
        )
        if value not in VALID_PROFILES:
            raise SettingsError(f"invalid profile marker {marker}: {value!r}")
        if value != context.profile:
            raise SettingsError(
                f"path {path} is under a {value} marker ({marker}); "
                f"refusing to use it in {context.profile}"
            )
        owned = True
    return owned


def _has_persistent_data(directory: Path) -> bool:
    for name in _PERSISTENT_NAMES:
        candidate = directory / name
        if candidate.exists() or candidate.is_symlink():
            return True
    return False


def _create_profile_marker(directory: Path, context: RuntimeContext) -> None:
    """Create the local profile marker atomically, or accept a matching one."""
    marker = directory / PROFILE_MARKER
    try:
        fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        value = _read_marker(
            marker, kind="profile", required=True, error=SettingsError
        )
        if value != context.profile:
            raise SettingsError(
                f"profile marker {marker} belongs to {value!r}, not "
                f"{context.profile!r}"
            )
        return
    except OSError as exc:
        raise SettingsError(
            f"cannot create profile marker {marker}: {exc}"
        ) from exc
    try:
        os.write(fd, (context.profile + "\n").encode("utf-8"))
        os.fsync(fd)
    except OSError as exc:
        raise SettingsError(
            f"cannot write profile marker {marker}: {exc}"
        ) from exc
    finally:
        os.close(fd)


def _ensure_ownership(
    directory: Path,
    context: RuntimeContext,
    *,
    strict: bool,
) -> None:
    """Establish ownership of a writable directory before using it.

    ``strict`` applies to caches: a pre-existing directory with recognizable
    e-Sword data but no ownership marker is refused for DEV/TEST. PROD keeps
    compatibility with its historical unmarked indexes and is never marked.
    """
    if context.profile == "test":
        _ensure_test_within_session(directory, context, "directory")
    if not directory.is_dir():
        raise SettingsError(f"ownership target is not a directory: {directory}")
    if _ancestor_markers(directory, context):
        return
    if context.profile == "prod":
        return
    if strict and _has_persistent_data(directory):
        raise SettingsError(
            f"directory {directory} contains existing e-Sword data without an "
            f"ownership marker; refusing to adopt it as {context.profile}"
        )
    _create_profile_marker(directory, context)


def _check_existing_cache_ownership(path: Path, context: RuntimeContext) -> None:
    """Reject an existing unmarked cache before loading or saving settings."""
    if not path.exists() or not path.is_dir():
        return
    if _ancestor_markers(path, context):
        return
    if context.profile in ("dev", "test") and _has_persistent_data(path):
        raise SettingsError(
            f"cache directory {path} contains existing e-sword data without an "
            f"ownership marker; refusing to adopt it as {context.profile}"
        )


# ── path validation ─────────────────────────────────────────────────────
def validate_path_for_profile(
    value: str | Path,
    kind: str,
    context: RuntimeContext | None = None,
) -> Path:
    """Validate a path against the context's captured protection roots.

    The roots are captured by ``RuntimeContext``; filesystem checks (markers
    and symlink resolution) are performed now, so a marker or symlink created
    after context resolution is still honoured.
    """
    ctx = context or current_context()
    path = _expand_user(value, ctx.home)
    if not path.is_absolute():
        raise SettingsError(f"{kind} path must be absolute, got {str(value)!r}")
    resolved = path.resolve(strict=False)
    roots = dict(ctx.protection_roots)
    for other, other_roots in roots.items():
        if other == ctx.profile:
            continue
        for root in other_roots:
            if _overlaps(resolved, root):
                raise SettingsError(
                    f"{kind} path {resolved} belongs to the protected "
                    f"{other} profile ({root}); refusing to use it in "
                    f"{ctx.profile}"
                )
    _ancestor_markers(resolved, ctx)
    return resolved


def _ensure_test_within_session(path: Path, context: RuntimeContext, kind: str) -> None:
    """Every TEST write must stay inside the session's authorized root."""
    if context.profile != "test":
        return
    if not context.session_root:
        raise SettingsError("TEST session root is missing")
    root = _resolved(context.session_root)
    resolved = _resolved(path)
    if not _is_inside(resolved, root):
        raise SettingsError(
            f"TEST {kind} {resolved} is outside the authorized session root "
            f"{root}"
        )


def _validate_cache_value(cache_dir: str, context: RuntimeContext) -> Path:
    if not cache_dir or not str(cache_dir).strip():
        raise SettingsError("cache_dir cannot be empty")
    path = validate_path_for_profile(cache_dir, "cache directory", context)
    if context.profile == "test":
        _ensure_test_within_session(path, context, "cache directory")
    return path


def _validate_cache_vs_resources(
    cache: Path,
    resources_dir: str,
    context: RuntimeContext,
) -> None:
    """The cache and the read-only modules folder must never overlap."""
    if not resources_dir:
        return
    resources = validate_resources_path(resources_dir, context)
    if _overlaps(cache, resources):
        raise SettingsError(
            f"cache directory {cache} overlaps the resources folder "
            f"{resources}; refusing to write indexes into modules"
        )


def validate_resources_path(
    value: str | Path,
    context: RuntimeContext | None = None,
) -> Path:
    """Reject a modules folder that is another profile's writable state."""
    ctx = context or current_context()
    path = _expand_user(value, ctx.home)
    if not path.is_absolute():
        raise SettingsError(
            f"resources folder must be absolute, got {str(value)!r}"
        )
    resolved = path.resolve(strict=False)
    roots = dict(ctx.protection_roots)
    for other in VALID_PROFILES:
        if other == ctx.profile:
            continue
        for root in roots.get(other, ()):
            if _is_inside(resolved, root):
                raise SettingsError(
                    f"resources folder {resolved} is inside the protected "
                    f"{other} profile ({root}); refusing to use it in "
                    f"{ctx.profile}"
                )
    _ancestor_markers(resolved, ctx)
    return resolved


def _digest(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _attach_context(settings: "Settings", context: RuntimeContext) -> None:
    object.__setattr__(settings, "_context", context)


def _settings_context(settings: "Settings") -> RuntimeContext:
    context = getattr(settings, "_context", None)
    return context if isinstance(context, RuntimeContext) else current_context()


@dataclass
class Settings:
    # Empty means "use the cache directory of the effective profile".
    resources_dir: str = ""
    cache_dir: str = ""
    locale: str = "en"                  # en | es
    theme: str = "light"                # light | dark
    # Typography per role: interface, Scripture and running text (commentaries,
    # dictionaries, search). Edited in Edit -> Preferences.
    ui_font_family: str = "Noto Sans"
    ui_font_size: int = 13
    font_family: str = "Noto Serif"
    font_size: int = 15
    content_font_family: str = "Noto Sans"
    content_font_size: int = 13
    # User choices. Empty means "detect from the catalog at runtime".
    bible_module: str = ""
    secondary_bible: str = ""
    commentary_modules: list[str] = field(default_factory=list)
    show_commentary_inline: bool = True
    show_strongs: bool = True
    last_reference: str = ""
    window_geometry: str = ""
    open_tabs: list[dict] = field(default_factory=list)
    search_scope: list[int] = field(default_factory=list)  # module ids

    # ── panels and workspace tabs ───────────────────────────────────────
    sidebar_visible: bool = True
    sidebar_mode: str = "kind"          # compatibility; use sidebar_grouping
    sidebar_grouping: list[str] = field(default_factory=lambda: ["kind"])
    sidebar_kind_filters: list[str] = field(default_factory=list)
    sidebar_language_filters: list[str] = field(default_factory=list)
    show_unclassified: bool = False
    library_list_visible: bool = True   # dictionary term panel
    library_list_width: int = 300
    workspaces: list[dict] = field(default_factory=list)
    workspace_active: int = 0
    commentary_split: int = 280          # commentary panel height (px)
    parallel_split: int = 640            # main Bible width
    encrypted_ready: bool = False
    strong_rel: str = ""                 # selected Strong lexicon
    reference_bible: str = ""            # Bible used for verse pop-ups ("" = active)
    bottom_page: str = "commentary"      # commentary | strong | citations

    def __post_init__(self) -> None:
        context = current_context()
        _attach_context(self, context)
        if not self.cache_dir:
            self.cache_dir = str(context.cache_dir)
        # Instance attributes deliberately not serialised.
        object.__setattr__(self, "_settings_existed", False)
        object.__setattr__(self, "_loaded_cache_dir", None)
        object.__setattr__(self, "_loaded_digest", None)

    # ── persistence ─────────────────────────────────────────────────────
    @property
    def context(self) -> RuntimeContext:
        return _settings_context(self)

    @property
    def profile(self) -> str:
        profile = getattr(self, "_profile", None)
        if profile is not None:
            return profile.environment
        return self.context.profile

    @property
    def settings_file(self) -> Path:
        profile = getattr(self, "_profile", None)
        if profile is not None:
            return profile.config_path
        return self.context.settings_file

    @property
    def profile_name(self) -> str:
        profile = getattr(self, "_profile", None)
        return profile.name if profile is not None else ""

    @classmethod
    def from_profile(cls, profile, registry=None) -> "Settings":
        """Build preferences from a local profile (5R-C)."""
        known = set(cls.__dataclass_fields__)
        data = {
            k: v for k, v in (profile.preferences or {}).items()
            if k in known and k not in ("resources_dir", "cache_dir")
        }
        settings = cls(**data)
        object.__setattr__(settings, "_profile", profile)
        object.__setattr__(settings, "_registry", registry)
        settings.resources_dir = profile.modules_dir
        settings.cache_dir = str(profile.database_path.parent)
        object.__setattr__(settings, "_settings_existed", True)
        object.__setattr__(settings, "_loaded_cache_dir", settings.cache_dir)
        object.__setattr__(settings, "_loaded_digest", None)
        return settings

    def to_preferences(self) -> dict:
        """Serializable user preferences, excluding paths and profile identity."""
        excluded = {"resources_dir", "cache_dir"}
        return {
            key: value
            for key, value in asdict(self).items()
            if key not in excluded
        }

    @classmethod
    def load(cls, *, context: RuntimeContext | None = None) -> "Settings":
        ctx = context or current_context()
        path = ctx.settings_file
        validate_path_for_profile(path, "settings file", ctx)
        if ctx.profile == "test":
            _ensure_test_within_session(path, ctx, "settings file")
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            settings = cls()
            _attach_context(settings, ctx)
            settings.cache_dir = str(ctx.cache_dir)
            object.__setattr__(settings, "_settings_existed", False)
            object.__setattr__(settings, "_loaded_cache_dir", None)
            object.__setattr__(settings, "_loaded_digest", None)
            return settings
        except OSError as exc:
            raise SettingsError(
                f"cannot read settings file {path}: {exc}"
            ) from exc

        try:
            data = json.loads(text)
        except ValueError as exc:
            raise SettingsError(
                f"invalid JSON in settings file {path}: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise SettingsError(f"settings file {path} must contain an object")

        known = set(cls.__dataclass_fields__)
        settings = cls(**{k: v for k, v in data.items() if k in known})
        _attach_context(settings, ctx)
        if not data.get("cache_dir") or not settings.cache_dir:
            settings.cache_dir = str(ctx.cache_dir)
        cache_path = _validate_cache_value(settings.cache_dir, ctx)
        _check_existing_cache_ownership(cache_path, ctx)
        if settings.resources_dir:
            validate_resources_path(settings.resources_dir, ctx)
        _validate_cache_vs_resources(cache_path, settings.resources_dir, ctx)
        object.__setattr__(settings, "_settings_existed", True)
        object.__setattr__(settings, "_loaded_cache_dir", str(settings.cache_dir))
        object.__setattr__(settings, "_loaded_digest", _digest(text))
        return settings

    def save(self) -> None:
        """Atomically write to the effective profile's settings file.

        A lock covers the stale-file check and the replace. The previous file
        remains if any step fails. There is no fallback to a temporary global
        settings location.
        """
        profile = getattr(self, "_profile", None)
        if profile is not None:
            registry = getattr(self, "_registry", None)
            if registry is None:
                raise SettingsError("profile settings have no registry")
            registry.save_profile(
                profile,
                preferences=self.to_preferences(),
                modules_dir=self.resources_dir,
            )
            profile.preferences = self.to_preferences()
            profile.modules_dir = self.resources_dir
            return
        ctx = self.context
        if not self.cache_dir:
            self.cache_dir = str(ctx.cache_dir)
        if ctx.profile == "test":
            _ensure_test_within_session(ctx.config_dir, ctx, "config directory")
            _ensure_test_within_session(ctx.settings_file, ctx, "settings file")
        cache_path = _validate_cache_value(self.cache_dir, ctx)
        _check_existing_cache_ownership(cache_path, ctx)
        validate_path_for_profile(ctx.settings_file, "settings file", ctx)
        if self.resources_dir:
            validate_resources_path(self.resources_dir, ctx)
        _validate_cache_vs_resources(cache_path, self.resources_dir, ctx)

        loaded_cache = getattr(self, "_loaded_cache_dir", None)
        if ctx.profile == "prod" and ctx.source == ORIGIN_INSTALLED:
            if _is_temporary_path(cache_path) and (
                loaded_cache is None or _resolved(loaded_cache) != cache_path
            ):
                raise SettingsError(
                    "refusing to persist a temporary cache_dir in the "
                    f"{ctx.profile} profile: {cache_path}"
                )

        try:
            ctx.config_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SettingsError(
                f"cannot create settings directory {ctx.config_dir}: {exc}"
            ) from exc
        _ensure_ownership(ctx.config_dir, ctx, strict=False)

        lock_path = ctx.config_dir / (ctx.settings_file.name + ".lock")
        if ctx.profile == "test":
            _ensure_test_within_session(lock_path, ctx, "settings lock")
        lock_file = None
        tmp_path: Path | None = None
        try:
            lock_file = lock_path.open("a+", encoding="utf-8")
            try:
                fcntl.flock(
                    lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB
                )
            except OSError as exc:
                raise SettingsConflictError(
                    f"settings file is locked by another instance: {lock_path}"
                ) from exc

            existed = bool(getattr(self, "_settings_existed", False))
            if not existed and ctx.settings_file.exists():
                raise SettingsConflictError(
                    "settings file was created by another instance after this "
                    "one started; refusing to overwrite it"
                )
            loaded_digest = getattr(self, "_loaded_digest", None)
            if existed and loaded_digest:
                try:
                    current = ctx.settings_file.read_text(encoding="utf-8")
                except FileNotFoundError as exc:
                    raise SettingsConflictError(
                        "settings file disappeared since it was loaded"
                    ) from exc
                except OSError as exc:
                    raise SettingsError(
                        f"cannot verify settings file {ctx.settings_file}: {exc}"
                    ) from exc
                if _digest(current) != loaded_digest:
                    raise SettingsConflictError(
                        "settings file changed since it was loaded; refusing "
                        "to overwrite newer data"
                    )

            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=ctx.config_dir,
                prefix=f".{ctx.settings_file.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_path = Path(handle.name)
                json.dump(asdict(self), handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, ctx.settings_file)
            written = ctx.settings_file.read_text(encoding="utf-8")
            object.__setattr__(self, "_settings_existed", True)
            object.__setattr__(self, "_loaded_cache_dir", str(self.cache_dir))
            object.__setattr__(self, "_loaded_digest", _digest(written))
        except SettingsError:
            raise
        except OSError as exc:
            raise SettingsError(
                f"cannot write settings file {ctx.settings_file}: {exc}"
            ) from exc
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            if lock_file is not None:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
                lock_file.close()

    # ── derived paths ───────────────────────────────────────────────────
    @property
    def cache_path(self) -> Path:
        profile = getattr(self, "_profile", None)
        if profile is not None:
            return Path(profile.database_path).parent
        ctx = self.context
        path = _validate_cache_value(self.cache_dir, ctx)
        _validate_cache_vs_resources(path, self.resources_dir, ctx)
        existed = bool(getattr(self, "_settings_existed", False))
        if not path.exists():
            # A configured custom cache that disappeared is not a first run.
            if existed and path != _resolved(ctx.cache_dir):
                raise SettingsError(
                    f"cache directory {path} is unavailable; refusing to "
                    "create a new empty cache"
                )
            try:
                path.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise SettingsError(
                    f"cannot create cache directory {path}: {exc}"
                ) from exc
        if not path.is_dir():
            raise SettingsError(f"cache path is not a directory: {path}")
        _ensure_ownership(path, ctx, strict=True)
        return path

    def _database_path(self, filename: str = "library.db") -> Path:
        ctx = self.context
        cache = _resolved(self.cache_path)
        path = cache / filename
        validate_path_for_profile(path, f"{filename} database", ctx)
        _validate_sqlite_family(path, cache, ctx)
        return path

    @property
    def library_db(self) -> Path:
        profile = getattr(self, "_profile", None)
        if profile is not None:
            return Path(profile.database_path)
        """Transitional 5R-B location; 5R-C moves it into the profile."""
        return self._database_path("library.db")

    @property
    def catalog_db(self) -> Path:
        """Compatibility alias while callers migrate to library_db."""
        return self.library_db

    @property
    def content_db(self) -> Path:
        """Compatibility alias while callers migrate to library_db."""
        return self.library_db

    @property
    def resources_path(self) -> Path | None:
        """Selected modules folder, or None when the user has not chosen one."""
        if not self.resources_dir:
            return None
        return _expand_user(self.resources_dir, self.context.home)

    @property
    def has_resources(self) -> bool:
        path = self.resources_path
        return path is not None and path.is_dir()


def _is_temporary_path(path: Path) -> bool:
    temp_root = _resolved(tempfile.gettempdir())
    return path == temp_root or temp_root in path.parents


def asset(name: str) -> Path:
    """Path to a bundled resource (icons)."""
    return Path(__file__).resolve().parent / "assets" / name
