"""Detection of published 0.5–0.7 XDG data.

Only known locations and paths recorded in the old settings are inspected.
There is no filesystem-wide search.
"""

from __future__ import annotations

import json
import sqlite3
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from .runtime import DEV, PROD, RuntimeEnvironment


@dataclass
class LegacyData:
    environment: str
    settings_path: Path | None
    cache_dir: Path | None
    modules_dir: str
    catalog_db: Path | None
    content_db: Path | None
    schema_version: int | None
    version_hint: str
    details: list[str] = field(default_factory=list)
    settings_damaged: bool = False

    @property
    def has_catalog(self) -> bool:
        return bool(self.catalog_db and self.catalog_db.is_file())

    @property
    def has_content(self) -> bool:
        return bool(self.content_db and self.content_db.is_file())

    @property
    def exists(self) -> bool:
        return bool(self.settings_path and self.settings_path.is_file()) or self.has_catalog


def read_only_connection(path: str | Path) -> sqlite3.Connection:
    """Open a legacy SQLite database read-only, including committed WAL data.

    ``immutable=1`` is deliberately not used: it ignores WAL frames and can
    expose a stale view while another process still has the database open.
    """
    target = Path(path).expanduser().resolve()
    uri = "file:" + urllib.parse.quote(str(target)) + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=2000")
    return conn


def _read_settings(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _settings_damaged(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not isinstance(data, dict)


def _catalog_version(path: Path | None) -> int | None:
    if path is None or not path.is_file():
        return None
    try:
        conn = read_only_connection(path)
        try:
            return int(conn.execute("PRAGMA user_version").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def _old_modules(path: Path | None) -> str:
    if path is None or not path.is_file():
        return ""
    try:
        conn = read_only_connection(path)
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key='resources_dir'"
            ).fetchone()
            return str(row[0]) if row else ""
        finally:
            conn.close()
    except sqlite3.Error:
        return ""


def _captured_path(value: str | Path, home: Path) -> Path:
    """Expand ``~`` against the context's captured HOME, not process env."""
    raw = str(value)
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return home / raw[2:]
    return Path(raw)


def _candidate(environment: RuntimeEnvironment, settings: Path,
               default_cache: Path | None, version_hint: str) -> LegacyData:
    data = _read_settings(settings) if settings.is_file() else {}
    raw_cache = str(data.get("cache_dir") or "").strip()
    if raw_cache:
        cache: Path | None = _captured_path(raw_cache, environment.home)
    else:
        cache = default_cache
    if cache is not None:
        cache = cache.resolve(strict=False)
    catalog = cache / "catalog.db" if cache is not None else None
    content = cache / "content.db" if cache is not None else None
    modules = str(data.get("resources_dir") or "") or _old_modules(catalog)
    version = _catalog_version(catalog)
    details: list[str] = []
    if settings.is_file():
        details.append(f"settings: {settings}")
    if cache is not None and cache.is_dir():
        details.append(f"cache: {cache}")
    if version is not None:
        details.append(f"catalog schema: {version}")
    return LegacyData(
        environment=environment.kind,
        settings_path=settings if settings.is_file() else None,
        cache_dir=cache if cache is not None and cache.is_dir() else None,
        modules_dir=modules,
        catalog_db=catalog if catalog is not None and catalog.is_file() else None,
        content_db=content if content is not None and content.is_file() else None,
        schema_version=version,
        version_hint=version_hint,
        details=details,
        settings_damaged=_settings_damaged(settings),
    )


def catalog_compatible(legacy: LegacyData) -> bool:
    """True when catalog.db looks like a published 0.5–0.7 catalog."""
    if not legacy.has_catalog or legacy.schema_version != 0:
        return False
    try:
        conn = read_only_connection(legacy.catalog_db)
        try:
            tables = {
                str(row[0]) for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if not {"module", "meta"}.issubset(tables):
                return False
            columns = {
                str(row[1]) for row in conn.execute("PRAGMA table_info(module)")
            }
            return {"id", "path", "rel_path", "kind", "index_status"}.issubset(columns)
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def non_indexable_modules(legacy: LegacyData) -> list[dict]:
    """Known structural non-indexable rows from the previous catalog."""
    if not legacy.has_catalog:
        return []
    try:
        conn = read_only_connection(legacy.catalog_db)
        try:
            return [
                {"rel_path": str(row[0] or ""), "kind": str(row[1] or "unknown"),
                 "reason": str(row[2] or "unsupported structure")}
                for row in conn.execute(
                    "SELECT rel_path, kind, index_error FROM module "
                    "WHERE kind='unknown' OR (index_status='skipped' "
                    "AND index_error='no content type')"
                )
            ]
        finally:
            conn.close()
    except sqlite3.Error:
        return []


def detect_legacy(environment: RuntimeEnvironment) -> list[LegacyData]:
    """Return known previous-data candidates for this environment."""
    home = environment.home
    config_home = environment.xdg_config_home
    cache_home = environment.xdg_cache_home
    candidates: list[LegacyData] = []
    if environment.kind == PROD:
        candidates.append(_candidate(
            environment,
            config_home / "esword4linux" / "settings.json",
            cache_home / "esword4linux",
            "0.5–0.7 PROD",
        ))
        # The pre-public linuxesword settings file is a recognized historical
        # configuration. Its cache location is read from the settings file;
        # there is no portable default for the unpublished layout, so without
        # one the user can still select the configuration manually.
        candidates.append(_candidate(
            environment,
            config_home / "linuxesword" / "settings.json",
            None,
            "pre-public linuxesword",
        ))
    elif environment.kind == DEV:
        candidates.append(_candidate(
            environment,
            config_home / "esword4linux-dev" / "settings.json",
            cache_home / "esword4linux-dev",
            "0.5–0.7 DEV",
        ))
    else:
        return []
    # De-duplicate by resolved cache/settings path.
    seen: set[tuple[str, str]] = set()
    out: list[LegacyData] = []
    for item in candidates:
        key = (str(item.settings_path or ""), str(item.cache_dir or ""))
        if key in seen:
            continue
        seen.add(key)
        if item.exists or item.has_catalog:
            out.append(item)
    return out


def manual_candidate(environment: RuntimeEnvironment, settings_path: str | Path) -> LegacyData:
    path = _captured_path(settings_path, environment.home).resolve(strict=False)
    if path.is_dir():
        path = path / "settings.json"
    default_cache = environment.xdg_cache_home / "esword4linux"
    return _candidate(environment, path, default_cache, "manual selection")
