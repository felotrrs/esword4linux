"""v0.8.0 release metadata stays coherent across the repository."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from esword4linux import __version__


ROOT = Path(__file__).resolve().parents[1]


def test_application_version_is_080():
    assert __version__ == "0.8.0"


def test_install_marker_matches_package_version():
    marker = json.loads((ROOT / "packaging" / "install.json").read_text())
    assert marker["app"] == "esword4linux"
    assert marker["environment"] == "prod"
    assert marker["origin"] == "deb"
    assert marker["version"] == "0.8.0-3"


def test_manifest_matches_version():
    manifest = yaml.safe_load((ROOT / "packaging" / "runtime-manifest.yaml").read_text())
    assert manifest["app_version"] == __version__
    assert manifest["verified"]["deb_version"] == "0.8.0-3"


def test_debian_changelog_starts_with_080():
    first = (ROOT / "debian" / "changelog").read_text().splitlines()[0]
    assert first.startswith("esword4linux (0.8.0-3)")


def test_make_clean_never_targets_profiles_or_library_db():
    text = (ROOT / "Makefile").read_text()
    clean = text.split("clean:", 1)[1]
    assert ".esword4linux" not in clean
    assert "library.db" not in clean
    assert "rm -rf .pytest_cache" in clean


def test_debian_package_has_no_destructive_maintainer_scripts():
    for name in ("postinst", "prerm", "postrm", "preinst"):
        assert not (ROOT / "debian" / name).exists()
