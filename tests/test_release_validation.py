"""CI/CD release validation, artifact and workflow security tests."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tools.release import launchpad, validate_release, verify_artifacts
from tools.release.gpg_tools import GpgError, normalize_fingerprint

# Release tests depend on separate Debian tools.  Missing one must skip only
# the tests that actually need it, not every release-validation test.
needs_dpkg = pytest.mark.skipif(
    shutil.which("dpkg") is None,
    reason="needs dpkg (Debian version comparison)",
)
needs_dpkg_parsechangelog = pytest.mark.skipif(
    shutil.which("dpkg-parsechangelog") is None,
    reason="needs dpkg-parsechangelog (Debian changelog parsing)",
)


def test_stable_tag_validation():
    assert validate_release.parse_tag("v0.7.0") == "0.7.0"
    for invalid in (
        "0.7.0", "v0.7", "v0.7.0-rc1", "v0.7.0+1",
        "v0.7.0;rm -rf /", "v0.7.0\n", " --upload", "",
    ):
        with pytest.raises(validate_release.ValidationError):
            validate_release.parse_tag(invalid)


def test_debian_version_matches_tag():
    assert validate_release.parse_deb_version("0.7.0", "0.7.0-1") == "0.7.0-1"
    for invalid in ("0.7.1-1", "0.7.0", "0.7.0-0", "0.7.0-1-2"):
        with pytest.raises(validate_release.ValidationError):
            validate_release.parse_deb_version("0.7.0", invalid)


@pytest.mark.parametrize(
    "event,auto,publish_input,expected",
    [
        ("release", "true", "false", True),
        ("release", "false", "true", False),
        ("release", "", "true", False),
        ("workflow_dispatch", "true", "true", True),
        ("workflow_dispatch", "true", "false", False),
        ("workflow_dispatch", "false", "true", False),
        ("workflow_dispatch", "yes", "true", False),
    ],
)
def test_publish_switch(event, auto, publish_input, expected):
    assert validate_release.effective_publish(event, auto, publish_input) is expected


def test_destination_is_exact():
    validate_release.validate_destination(
        "ppa:felotrrs/esword4linux", "noble", "esword4linux"
    )
    for ppa, series, package in (
        ("ppa:other/esword4linux", "noble", "esword4linux"),
        ("ppa:felotrrs/other", "noble", "esword4linux"),
        ("ppa:felotrrs/esword4linux", "jammy", "esword4linux"),
        ("ppa:felotrrs/esword4linux", "noble", "other"),
    ):
        with pytest.raises(validate_release.ValidationError):
            validate_release.validate_destination(ppa, series, package)


def test_release_event_rejects_draft_and_prerelease(tmp_path):
    source = _source_tree(tmp_path)
    base = [
        "--repo-root", str(tmp_path), "--source-root", str(source),
        "--tag", "v0.7.0", "--event", "release",
        "--publish-input", "false", "--auto-publish", "true",
        "--ppa", "ppa:felotrrs/esword4linux", "--series", "noble",
    ]
    assert validate_release.main(base + ["--draft", "true"]) == 2
    assert validate_release.main(base + ["--prerelease", "true"]) == 2


def _launchpad_entry(version="0.7.0-1", status="Published", signer=None):
    entry = {
        "source_package_name": "esword4linux",
        "source_package_version": version,
        "status": status,
    }
    if signer is not None:
        entry["package_signer_link"] = signer
    return entry


def _inspect(monkeypatch, sources, builds, binaries=None):
    monkeypatch.setattr(launchpad, "get_sources", lambda *a, **k: sources)
    monkeypatch.setattr(launchpad, "get_builds", lambda *a, **k: builds)
    monkeypatch.setattr(launchpad, "get_binaries", lambda *a, **k: binaries or [])
    return launchpad.inspect(
        launchpad.Archive("felotrrs", "esword4linux"), "0.7.0-1", "noble"
    )


@needs_dpkg
def test_launchpad_pending_with_failed_build_blocks(monkeypatch):
    result = _inspect(
        monkeypatch,
        [_launchpad_entry(status="Pending", signer=launchpad.expected_signer())],
        [{"source_package_name": "esword4linux",
          "source_package_version": "0.7.0-1", "buildstate": "Failed to build"}],
    )
    assert result["action"] == "block"


@needs_dpkg
def test_launchpad_unknown_signer_blocks(monkeypatch):
    result = _inspect(
        monkeypatch,
        [_launchpad_entry(status="Published")],
        [],
    )
    assert result["action"] == "block"
    assert result["provenance"] == "unknown"


@needs_dpkg
def test_launchpad_conflicting_signer_blocks(monkeypatch):
    result = _inspect(
        monkeypatch,
        [_launchpad_entry(status="Published", signer="https://api.launchpad.net/1.0/~other")],
        [],
    )
    assert result["action"] == "block"
    assert result["provenance"] == "conflict"


@needs_dpkg
def test_launchpad_expected_published_version_skips(monkeypatch):
    result = _inspect(
        monkeypatch,
        [_launchpad_entry(status="Published", signer=launchpad.expected_signer())],
        [{"source_package_name": "esword4linux",
          "source_package_version": "0.7.0-1", "buildstate": "Successfully built"}],
    )
    assert result["action"] == "skip"


def test_launchpad_api_error_is_fatal(monkeypatch):
    monkeypatch.setattr(
        launchpad, "_get",
        lambda *a, **k: (_ for _ in ()).throw(launchpad.LaunchpadError("offline")),
    )
    with pytest.raises(launchpad.LaunchpadError):
        launchpad.get_sources(
            launchpad.Archive("felotrrs", "esword4linux"), "noble"
        )


@needs_dpkg
def test_launchpad_lower_revision_blocks(monkeypatch):
    result = _inspect(
        monkeypatch,
        [_launchpad_entry(version="0.7.0-1", status="Published",
                          signer=launchpad.expected_signer())],
        [],
    )
    # Candidate is the same version, not absent; this asserts skip, then a
    # lower candidate is checked explicitly.
    assert result["action"] == "skip"
    monkeypatch.setattr(launchpad, "get_sources", lambda *a, **k: [
        _launchpad_entry(version="0.7.0-1", status="Published",
                         signer=launchpad.expected_signer())
    ])
    monkeypatch.setattr(launchpad, "get_builds", lambda *a, **k: [])
    monkeypatch.setattr(launchpad, "get_binaries", lambda *a, **k: [])
    lower = launchpad.inspect(
        launchpad.Archive("felotrrs", "esword4linux"), "0.6.0-1", "noble"
    )
    assert lower["action"] == "block"


def _source_tree(tmp_path: Path, version: str = "0.7.0") -> Path:
    root = tmp_path / "source"
    (root / "src" / "esword4linux").mkdir(parents=True)
    (root / "src" / "esword4linux" / "__init__.py").write_text(
        f'__version__ = "{version}"\n', encoding="utf-8"
    )
    (root / "debian" / "source").mkdir(parents=True)
    (root / "debian" / "changelog").write_text(
        f"esword4linux ({version}-1) noble; urgency=medium\n\n"
        f"  * test\n\n -- Test <test@example.invalid>  Fri, 11 Dec 2026 00:00:00 +0000\n",
        encoding="utf-8",
    )
    (root / "debian" / "control").write_text(
        "Source: esword4linux\nMaintainer: Test <test@example.invalid>\n",
        encoding="utf-8",
    )
    (root / "debian" / "source" / "format").write_text("3.0 (quilt)\n", encoding="utf-8")
    (root / "packaging").mkdir()
    (root / "packaging" / "runtime-manifest.yaml").write_text(
        f"app_version: \"{version}\"\n"
        f"verified:\n  deb_version: \"{version}-1\"\n"
        "native_crypto:\n  default_mode: \"auto\"\n",
        encoding="utf-8",
    )
    return root


@needs_dpkg_parsechangelog
def test_release_identity_is_consistent(tmp_path):
    root = _source_tree(tmp_path)
    result = validate_release.validate_identity(root, "0.7.0")
    assert result["version"] == "0.7.0"
    assert result["deb_version"] == "0.7.0-1"


def test_release_identity_rejects_wrong_version(tmp_path):
    root = _source_tree(tmp_path, version="0.7.1")
    with pytest.raises(validate_release.ValidationError):
        validate_release.validate_identity(root, "0.7.0")


def test_launchpad_reports_missing_dpkg(monkeypatch):
    real_which = shutil.which

    def missing_dpkg(name, *args, **kwargs):
        if name == "dpkg":
            return None
        return real_which(name, *args, **kwargs)

    def no_run(*_args, **_kwargs):
        raise AssertionError("dpkg must not be invoked when it is missing")

    monkeypatch.setattr(shutil, "which", missing_dpkg)
    monkeypatch.setattr(launchpad.subprocess, "run", no_run)
    with pytest.raises(launchpad.LaunchpadError, match="dpkg"):
        launchpad.deb_version_compare("0.7.1-1", "0.7.0-1")


def test_release_changelog_reports_missing_dpkg_parsechangelog(tmp_path, monkeypatch):
    root = _source_tree(tmp_path)
    real_which = shutil.which

    def missing_parsechangelog(name, *args, **kwargs):
        if name == "dpkg-parsechangelog":
            return None
        return real_which(name, *args, **kwargs)

    def no_run(*_args, **_kwargs):
        raise AssertionError(
            "dpkg-parsechangelog must not be invoked when it is missing"
        )

    monkeypatch.setattr(shutil, "which", missing_parsechangelog)
    monkeypatch.setattr(validate_release.subprocess, "run", no_run)
    with pytest.raises(validate_release.ValidationError, match="dpkg-parsechangelog"):
        validate_release.validate_identity(root, "0.7.0")


def test_launchpad_ppa_and_status_classification():
    archive = launchpad.parse_ppa("ppa:felotrrs/esword4linux")
    assert archive.owner == "felotrrs"
    with pytest.raises(launchpad.LaunchpadError):
        launchpad.parse_ppa("ppa:felotrrs/other")
    published = [{"source_package_name": "esword4linux",
                  "source_package_version": "0.7.0-1", "status": "Published"}]
    assert launchpad.classify_sources(published, "0.7.0-1") == "published"
    pending = [{"source_package_name": "esword4linux",
                "source_package_version": "0.7.0-1", "status": "Pending"}]
    assert launchpad.classify_sources(pending, "0.7.0-1") == "pending"
    assert launchpad.classify_sources([], "0.7.0-1") == "absent"
    builds = [{"source_package_name": "esword4linux",
               "source_package_version": "0.7.0-1",
               "buildstate": "Failed to build"}]
    assert launchpad.classify_builds(builds, "0.7.0-1") == "failed"


def _checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _control(files: dict[str, bytes], *, changes: bool) -> str:
    lines = [
        "Format: 1.8", "Source: esword4linux", "Version: 0.7.0-1",
        "Distribution: noble" if changes else "Format: 3.0 (quilt)",
        "Checksums-Sha256:",
    ]
    for name, data in files.items():
        lines.append(f" {_checksum(data)} {len(data)} {name}")
    lines.append("Files:")
    for name, data in files.items():
        md5 = hashlib.md5(data).hexdigest()
        if changes:
            lines.append(f" {md5} {len(data)} text optional {name}")
        else:
            lines.append(f" {md5} {len(data)} {name}")
    return "\n".join(lines) + "\n"


def _artifact_bundle(tmp_path: Path) -> Path:
    root = tmp_path / "artifacts"
    root.mkdir()
    version, deb = "0.7.0", "0.7.0-1"
    files = {
        f"esword4linux_{version}.orig.tar.xz": b"orig",
        f"esword4linux_{deb}.debian.tar.xz": b"debian",
        f"esword4linux_{deb}_source.buildinfo": b"buildinfo",
    }
    for name, data in files.items():
        (root / name).write_bytes(data)
    dsc = _control(
        {name: data for name, data in files.items() if "buildinfo" not in name},
        changes=False,
    )
    (root / f"esword4linux_{deb}.dsc").write_text(dsc, encoding="utf-8")
    changes = _control(
        {**files, f"esword4linux_{deb}.dsc": dsc.encode()},
        changes=True,
    )
    (root / f"esword4linux_{deb}_source.changes").write_text(
        changes, encoding="utf-8"
    )
    return root


def test_artifact_manifest_and_tamper_detection(tmp_path):
    root = _artifact_bundle(tmp_path)
    verify_artifacts.create_manifest(
        root, version="0.7.0", deb_version="0.7.0-1", tag="v0.7.0",
        tag_commit="a" * 40, series="noble", ppa="ppa:felotrrs/esword4linux",
    )
    verify_artifacts.verify_bundle(
        root, version="0.7.0", deb_version="0.7.0-1", tag="v0.7.0",
        tag_commit="a" * 40, series="noble", ppa="ppa:felotrrs/esword4linux",
    )
    (root / "esword4linux_0.7.0.orig.tar.xz").write_bytes(b"tampered")
    with pytest.raises(verify_artifacts.ArtifactError):
        verify_artifacts.verify_bundle(
            root, version="0.7.0", deb_version="0.7.0-1", tag="v0.7.0",
            tag_commit="a" * 40, series="noble", ppa="ppa:felotrrs/esword4linux",
        )


def test_artifact_rejects_symlink(tmp_path):
    root = _artifact_bundle(tmp_path)
    target = root / "esword4linux_0.7.0-1.dsc"
    target.unlink()
    target.symlink_to(root / "esword4linux_0.7.0-1_source.changes")
    with pytest.raises(verify_artifacts.ArtifactError):
        verify_artifacts.create_manifest(
            root, version="0.7.0", deb_version="0.7.0-1", tag="v0.7.0",
            tag_commit="a" * 40, series="noble", ppa="ppa:felotrrs/esword4linux",
        )


def test_artifact_rejects_extra_file(tmp_path):
    root = _artifact_bundle(tmp_path)
    (root / "unexpected.txt").write_text("unexpected", encoding="utf-8")
    with pytest.raises(verify_artifacts.ArtifactError):
        verify_artifacts.create_manifest(
            root, version="0.7.0", deb_version="0.7.0-1", tag="v0.7.0",
            tag_commit="a" * 40, series="noble", ppa="ppa:felotrrs/esword4linux",
        )


def _git(repo: Path, *args: str) -> str:
    import subprocess
    result = subprocess.run(
        ["git", "-C", str(repo), *args], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    )
    return result.stdout.strip()


def test_tag_must_be_on_main(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ci@example.invalid")
    _git(repo, "config", "user.name", "CI")
    (repo / "README").write_text("main\n", encoding="utf-8")
    _git(repo, "add", "README")
    _git(repo, "commit", "-m", "main")
    main_commit = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "v0.7.0")
    assert validate_release.resolve_tag(repo, "v0.7.0", "main") == main_commit
    _git(repo, "checkout", "-b", "feature")
    (repo / "feature").write_text("feature\n", encoding="utf-8")
    _git(repo, "add", "feature")
    _git(repo, "commit", "-m", "feature")
    _git(repo, "tag", "v0.7.1")
    with pytest.raises(validate_release.ValidationError):
        validate_release.resolve_tag(repo, "v0.7.1", "main")


def test_tracked_module_is_rejected(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ci@example.invalid")
    _git(repo, "config", "user.name", "CI")
    (repo / "sample.bblx").write_bytes(b"not a real module")
    _git(repo, "add", "sample.bblx")
    _git(repo, "commit", "-m", "fixture")
    with pytest.raises(validate_release.ValidationError):
        validate_release.validate_tracked_content(repo)


def test_fingerprint_validation():
    assert normalize_fingerprint(
        "5780B579 0FE70A65 5E229E13 B8C52F98 9011D8CD"
    ) == "5780B5790FE70A655E229E13B8C52F989011D8CD"
    with pytest.raises(GpgError):
        normalize_fingerprint("not-a-fingerprint")


def _fake_gpg(monkeypatch, returncode: int, lines: list[str]):
    from tools.release import gpg_tools
    monkeypatch.setattr(
        gpg_tools, "_gpg",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=[], returncode=returncode, stdout="\n".join(lines) + "\n",
            stderr="",
        ),
    )


def test_gpg_valid_signature_and_subkey(monkeypatch, tmp_path):
    from tools.release import gpg_tools
    primary = "A" * 40
    signing = "B" * 40
    sig = tmp_path / "file.dsc"
    sig.write_text("signed", encoding="utf-8")
    _fake_gpg(monkeypatch, 0, [
        "[GNUPG:] GOODSIG 1234567890ABCDEF Test <test@example.invalid>",
        f"[GNUPG:] VALIDSIG {signing} 2026-12-11 1790000000 0 4 0 1 8 00 {primary}",
    ])
    result = gpg_tools.verify_signature(sig, primary, "/tmp/gnupg")
    assert result["signing_fingerprint"] == signing
    assert result["fingerprint"] == primary


def test_gpg_rejects_nonzero_return_even_with_valid_status(monkeypatch, tmp_path):
    from tools.release import gpg_tools
    sig = tmp_path / "file.dsc"
    sig.write_text("signed", encoding="utf-8")
    _fake_gpg(monkeypatch, 1, [
        "[GNUPG:] GOODSIG 1234567890ABCDEF Test <test@example.invalid>",
        f"[GNUPG:] VALIDSIG {'A' * 40} 2026-12-11 1790000000 0 4 0 1 8 00 {'A' * 40}",
    ])
    with pytest.raises(GpgError):
        gpg_tools.verify_signature(sig, "A" * 40, "/tmp/gnupg")


@pytest.mark.parametrize("status", ["BADSIG", "ERRSIG", "REVKEYSIG", "EXPKEYSIG", "EXPSIG", "NO_PUBKEY"])
def test_gpg_rejects_unacceptable_status(monkeypatch, tmp_path, status):
    from tools.release import gpg_tools
    sig = tmp_path / "file.dsc"
    sig.write_text("signed", encoding="utf-8")
    _fake_gpg(monkeypatch, 0, [
        "[GNUPG:] GOODSIG 1234567890ABCDEF Test <test@example.invalid>",
        f"[GNUPG:] VALIDSIG {'A' * 40} 2026-12-11 1790000000 0 4 0 1 8 00 {'A' * 40}",
        f"[GNUPG:] {status} 1234567890ABCDEF",
    ])
    with pytest.raises(GpgError):
        gpg_tools.verify_signature(sig, "A" * 40, "/tmp/gnupg")


def test_gpg_rejects_wrong_primary_fingerprint(monkeypatch, tmp_path):
    from tools.release import gpg_tools
    sig = tmp_path / "file.dsc"
    sig.write_text("signed", encoding="utf-8")
    _fake_gpg(monkeypatch, 0, [
        "[GNUPG:] GOODSIG 1234567890ABCDEF Test <test@example.invalid>",
        f"[GNUPG:] VALIDSIG {'B' * 40} 2026-12-11 1790000000 0 4 0 1 8 00 {'B' * 40}",
    ])
    with pytest.raises(GpgError):
        gpg_tools.verify_signature(sig, "A" * 40, "/tmp/gnupg")


def test_gpg_rejects_multiple_signatures(monkeypatch, tmp_path):
    from tools.release import gpg_tools
    sig = tmp_path / "file.dsc"
    sig.write_text("signed", encoding="utf-8")
    line = f"[GNUPG:] VALIDSIG {'A' * 40} 2026-12-11 1790000000 0 4 0 1 8 00 {'A' * 40}"
    _fake_gpg(monkeypatch, 0, [
        "[GNUPG:] GOODSIG 1234567890ABCDEF Test <test@example.invalid>",
        line, line,
    ])
    with pytest.raises(GpgError):
        gpg_tools.verify_signature(sig, "A" * 40, "/tmp/gnupg")


def _workflow(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_publish_workflow_security_shape():
    root = Path(__file__).resolve().parents[1]
    data = _workflow(root / ".github" / "workflows" / "publish-ppa.yml")
    assert data["permissions"] == {"contents": "read"}
    assert data["concurrency"]["cancel-in-progress"] is False
    assert "pull_request_target" not in (root / ".github/workflows/publish-ppa.yml").read_text()
    jobs = data["jobs"]
    assert set(jobs) == {"validate", "sign", "verify"}
    assert "secrets." not in yaml.safe_dump(jobs["validate"])
    assert "environment" not in jobs["validate"]
    assert "LAUNCHPAD_PPA" in yaml.safe_dump(jobs["validate"])
    assert "LAUNCHPAD_SERIES" in yaml.safe_dump(jobs["validate"])
    assert "LAUNCHPAD_AUTO_PUBLISH" in yaml.safe_dump(jobs["validate"])
    assert "secrets." in yaml.safe_dump(jobs["sign"])
    assert jobs["sign"]["environment"] == "launchpad-production"
    assert jobs["sign"]["permissions"] == {"contents": "read"}
    text = (root / ".github/workflows/publish-ppa.yml").read_text()
    assert "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683" in text
    assert "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02" in text
    assert "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093" in text
    assert "release:\n    types: [published]" in text
    assert "workflow_dispatch:" in text
    assert "LAUNCHPAD_AUTO_PUBLISH" in text
    assert "ref: ${{ github.workflow_sha }}" in text
    assert "github.ref_name == github.event.repository.default_branch" in text
    assert "INFRA_COMMIT_SHA" in text
    assert "Reassert publication authorization" in text
    assert "missing LAUNCHPAD_GPG_PRIVATE_KEY" in text
    for workflow in (root / ".github" / "workflows").glob("*.yml"):
        for line in workflow.read_text().splitlines():
            if "uses:" in line:
                assert re.search(r"uses:\s+\S+@[0-9a-f]{40}(\s|$)", line), line
    assert "missing LAUNCHPAD_GPG_PASSPHRASE" in text
    assert "missing LAUNCHPAD_GPG_FINGERPRINT" in text
