"""Offline release notes and the per-profile update log."""

from __future__ import annotations

from pathlib import Path

from esword4linux.core.profiles import ProfileRegistry
from esword4linux.core.runtime import RuntimeEnvironment
from esword4linux.core.updates import (
    UpdateLog,
    check_update,
    compare_versions,
    load_log,
    load_notes,
    mark_notes_seen,
    record_transition,
    set_pending_actions,
)


def _profile(tmp_path: Path):
    env = RuntimeEnvironment(
        kind="prod",
        registry_root=tmp_path / "registry",
        home=tmp_path / "home",
        xdg_config_home=tmp_path / "config",
        xdg_data_home=tmp_path / "data",
        xdg_cache_home=tmp_path / "cache",
    )
    registry = ProfileRegistry(env).load()
    return registry, registry.create(
        name="felipe", modules_dir=str(tmp_path / "modules")
    )


def test_notes_are_bilingual_offline_and_structured():
    es = load_notes("0.8.0", "es")
    en = load_notes("0.8.0", "en")
    assert es and en
    assert es["title"].startswith("Novedades")
    assert en["title"].startswith("What's new")
    assert es["sections"] and en["sections"]
    assert "<script" not in str(es).lower()
    assert load_notes("9.9.9", "en") is None


def test_version_comparison():
    assert compare_versions("0.8.0", "") == "new"
    assert compare_versions("0.8.0", "0.7.0") == "upgrade"
    assert compare_versions("0.7.0", "0.8.0") == "downgrade"
    assert compare_versions("0.8.0", "0.8.0") == "same"


def test_update_log_is_per_profile_and_bounded(tmp_path):
    registry, profile = _profile(tmp_path)
    check = check_update(profile, "0.8.0", "en")
    assert check.state == "new"
    mark_notes_seen(profile, "0.8.0", check.notes["actions"])
    log = load_log(profile)
    assert log.last_version == "0.8.0"
    assert log.pending_actions
    for i in range(30):
        record_transition(
            profile, previous=f"0.{i}.0", current="0.8.0", result="ok"
        )
    log = load_log(profile)
    assert len(log.history) <= 20
    assert log.last_version == "0.8.0"


def test_downgrade_does_not_show_notes(tmp_path):
    registry, profile = _profile(tmp_path)
    mark_notes_seen(profile, "0.8.0")
    check = check_update(profile, "0.7.0", "en")
    assert check.state == "downgrade"
    assert check.notes is None


def test_pending_actions_are_independent_from_notes(tmp_path):
    registry, profile = _profile(tmp_path)
    set_pending_actions(profile, ["Finish transition"])
    mark_notes_seen(profile, "0.8.0")
    log = load_log(profile)
    assert log.pending_actions == ["Finish transition"]
