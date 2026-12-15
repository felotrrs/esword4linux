"""Offline release notes and a small per-profile update log."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from .profiles import Profile

LOG_FORMAT = 1
MAX_HISTORY = 20


class UpdateError(RuntimeError):
    """Release notes or the local update log cannot be read."""


def version_tuple(value: str) -> tuple[int, ...]:
    parts = re.findall(r"\d+", value or "")
    return tuple(int(part) for part in parts[:4]) or (0,)


def compare_versions(current: str, previous: str) -> str:
    if not previous:
        return "new"
    a, b = version_tuple(current), version_tuple(previous)
    if a > b:
        return "upgrade"
    if a < b:
        return "downgrade"
    return "same"


def notes_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "updates"


def load_notes(version: str, locale: str = "en") -> dict | None:
    path = notes_dir() / f"{version}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    lang = "es" if locale == "es" else "en"
    payload = data.get(lang) or data.get("en")
    if not isinstance(payload, dict):
        return None
    return {
        "version": str(data.get("version") or version),
        "date": str(data.get("date") or ""),
        "title": str(payload.get("title") or ""),
        "sections": payload.get("sections") or [],
        "actions": payload.get("actions") or [],
    }


@dataclass
class UpdateLog:
    format: int = LOG_FORMAT
    last_version: str = ""
    last_successful_start: str = ""
    history: list[dict] = field(default_factory=list)
    pending_actions: list[str] = field(default_factory=list)
    cleanup: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict) -> "UpdateLog":
        return cls(
            format=int(data.get("format", LOG_FORMAT)),
            last_version=str(data.get("last_version") or ""),
            last_successful_start=str(data.get("last_successful_start") or ""),
            history=list(data.get("history") or [])[-MAX_HISTORY:],
            pending_actions=list(data.get("pending_actions") or []),
            cleanup=dict(data.get("cleanup") or {}),
        )

    def to_dict(self) -> dict:
        return {
            "format": LOG_FORMAT,
            "last_version": self.last_version,
            "last_successful_start": self.last_successful_start,
            "history": self.history[-MAX_HISTORY:],
            "pending_actions": self.pending_actions,
            "cleanup": self.cleanup,
        }


def log_path(profile: Profile) -> Path:
    return profile.updates_path


def load_log(profile: Profile) -> UpdateLog:
    path = log_path(profile)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return UpdateLog()
    except (OSError, ValueError) as exc:
        raise UpdateError(f"cannot read update log {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise UpdateError(f"update log {path} must contain an object")
    return UpdateLog.from_dict(data)


def save_log(profile: Profile, log: UpdateLog) -> None:
    path = log_path(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_text(
            json.dumps(log.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError as exc:
        raise UpdateError(f"cannot write update log {path}: {exc}") from exc


@dataclass
class UpdateCheck:
    state: str              # new | upgrade | downgrade | same
    previous: str
    current: str
    notes: dict | None = None


def check_update(profile: Profile, current_version: str,
                 locale: str = "en") -> UpdateCheck:
    log = load_log(profile)
    state = compare_versions(current_version, log.last_version)
    notes = None
    if state in ("new", "upgrade"):
        notes = load_notes(current_version, locale)
    return UpdateCheck(state, log.last_version, current_version, notes)


def mark_notes_seen(profile: Profile, version: str,
                    actions: list[str] | None = None) -> UpdateLog:
    log = load_log(profile)
    log.last_version = version
    log.last_successful_start = time.strftime("%Y-%m-%dT%H:%M:%S")
    if actions:
        for action in actions:
            if action not in log.pending_actions:
                log.pending_actions.append(str(action))
    save_log(profile, log)
    return log


def record_transition(profile: Profile, *, previous: str, current: str,
                      result: str, storage_migrated: bool = True,
                      cleanup: dict | None = None) -> UpdateLog:
    log = load_log(profile)
    log.last_successful_start = time.strftime("%Y-%m-%dT%H:%M:%S")
    log.history.append({
        "from": previous,
        "to": current,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "result": result,
        "storage_migrated": bool(storage_migrated),
    })
    log.history = log.history[-MAX_HISTORY:]
    if cleanup is not None:
        log.cleanup = dict(cleanup)
    save_log(profile, log)
    return log


def set_pending_actions(profile: Profile, actions: list[str]) -> UpdateLog:
    log = load_log(profile)
    log.pending_actions = [str(item) for item in actions]
    save_log(profile, log)
    return log


def record_cleanup(profile: Profile, result: dict) -> UpdateLog:
    log = load_log(profile)
    log.cleanup = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "removed": [str(path) for path in result.get("removed", [])],
        "trashed": [str(path) for path in result.get("trashed", [])],
        "permanently_deleted": [
            str(path) for path in result.get("permanently_deleted", [])
        ],
        "selected_bytes": int(result.get("selected_bytes", 0)),
        "trash_bytes": int(result.get("trash_bytes", 0)),
        "permanent_bytes": int(result.get("permanent_bytes", 0)),
        "recovered_bytes": int(result.get("recovered_bytes", 0)),
        "failed_bytes": int(result.get("failed_bytes", 0)),
        "failed": len(result.get("failed", [])),
        "partial": list(result.get("partial", [])),
    }
    save_log(profile, log)
    return log
