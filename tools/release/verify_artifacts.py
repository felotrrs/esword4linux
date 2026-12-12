#!/usr/bin/env python3
"""Create and verify the source-package artifact bundle passed between jobs.

The sign job must never execute application code from the artifact.  This
checker only parses Debian control files and hashes regular files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Iterable

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+-\d+$")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


class ArtifactError(Exception):
    """Artifact bundle is incomplete, altered or contains unexpected files."""


def expected_names(version: str, deb_version: str) -> set[str]:
    upstream = version
    return {
        f"esword4linux_{upstream}.orig.tar.xz",
        f"esword4linux_{deb_version}.debian.tar.xz",
        f"esword4linux_{deb_version}.dsc",
        f"esword4linux_{deb_version}_source.changes",
        f"esword4linux_{deb_version}_source.buildinfo",
    }


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_control(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    current: str | None = None
    for raw in text.splitlines():
        if raw.startswith((" ", "\t")) and current:
            fields[current] += "\n" + raw.strip()
            continue
        if not raw.strip():
            current = None
            continue
        if ":" not in raw:
            continue
        key, value = raw.split(":", 1)
        current = key.strip()
        fields[current] = value.strip()
    return fields


def parse_checksums(value: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in value.splitlines():
        parts = line.split()
        if not parts:
            continue
        # .dsc/.buildinfo use "digest size name"; .changes Files may add
        # section and priority before the filename.
        if len(parts) not in (3, 5):
            raise ArtifactError("malformed checksum line")
        digest, name = parts[0], parts[-1]
        if not SAFE_NAME_RE.fullmatch(name):
            raise ArtifactError(f"unsafe checksum filename: {name!r}")
        if name in entries:
            raise ArtifactError(f"duplicate checksum entry: {name}")
        entries[name] = digest.lower()
    return entries


def _regular_files(directory: Path) -> set[str]:
    names: set[str] = set()
    for entry in directory.iterdir():
        if entry.is_symlink():
            raise ArtifactError(f"symlink is not allowed: {entry.name}")
        if not entry.is_file():
            raise ArtifactError(f"non-regular artifact: {entry.name}")
        if not SAFE_NAME_RE.fullmatch(entry.name):
            raise ArtifactError(f"unsafe artifact name: {entry.name!r}")
        names.add(entry.name)
    return names


def _check_control_file(
    directory: Path,
    filename: str,
    *,
    version: str,
    deb_version: str,
    distribution: str | None = None,
) -> None:
    path = directory / filename
    fields = parse_control(path.read_text(encoding="utf-8", errors="replace"))
    if fields.get("Source") != "esword4linux":
        raise ArtifactError(f"{filename}: Source is not esword4linux")
    if fields.get("Version") != deb_version:
        raise ArtifactError(f"{filename}: Version is not {deb_version}")
    if distribution is not None and fields.get("Distribution") != distribution:
        raise ArtifactError(f"{filename}: Distribution is not {distribution}")
    for key in ("Checksums-Sha256", "Files"):
        if key not in fields:
            raise ArtifactError(f"{filename}: missing {key}")
    checksums = parse_checksums(fields["Checksums-Sha256"])
    files = parse_checksums(fields["Files"])
    if set(checksums) != set(files):
        raise ArtifactError(f"{filename}: Files and Checksums-Sha256 disagree")
    expected = expected_names(version, deb_version)
    for name, digest in checksums.items():
        if name not in expected:
            raise ArtifactError(f"{filename}: unexpected referenced file {name}")
        target = directory / name
        if not target.is_file() or target.is_symlink():
            raise ArtifactError(f"{filename}: missing referenced file {name}")
        if sha256(target) != digest:
            raise ArtifactError(f"{filename}: checksum mismatch for {name}")


def create_manifest(
    directory: Path,
    *,
    version: str,
    deb_version: str,
    tag: str,
    tag_commit: str,
    series: str,
    ppa: str,
) -> dict:
    files = expected_names(version, deb_version)
    present = _regular_files(directory)
    if present != files:
        missing = sorted(files - present)
        extra = sorted(present - files)
        raise ArtifactError(f"artifact set mismatch; missing={missing} extra={extra}")
    checksums = {name: sha256(directory / name) for name in sorted(files)}
    lines = [f"{digest}  {name}\n" for name, digest in checksums.items()]
    (directory / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")
    meta = {
        "tag": tag,
        "tag_commit": tag_commit,
        "version": version,
        "deb_version": deb_version,
        "series": series,
        "ppa": ppa,
        "files": checksums,
    }
    (directory / "release-meta.json").write_text(
        json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return meta


def verify_bundle(
    directory: Path,
    *,
    version: str,
    deb_version: str,
    tag: str,
    tag_commit: str,
    series: str,
    ppa: str,
) -> dict:
    expected = expected_names(version, deb_version)
    present = _regular_files(directory)
    allowed = expected | {"SHA256SUMS", "release-meta.json"}
    if present - allowed:
        raise ArtifactError(f"unexpected artifact files: {sorted(present - allowed)}")
    if expected - present:
        raise ArtifactError(f"missing artifact files: {sorted(expected - present)}")
    manifest_path = directory / "SHA256SUMS"
    manifest: dict[str, str] = {}
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) != 2:
            raise ArtifactError("malformed SHA256SUMS")
        digest, name = parts
        if not SAFE_NAME_RE.fullmatch(name):
            raise ArtifactError("unsafe SHA256SUMS filename")
        manifest[name] = digest.lower()
    if set(manifest) != expected:
        raise ArtifactError("SHA256SUMS does not list exactly the source artifacts")
    for name, digest in manifest.items():
        if sha256(directory / name) != digest:
            raise ArtifactError(f"SHA256SUMS mismatch for {name}")
    meta = json.loads((directory / "release-meta.json").read_text(encoding="utf-8"))
    expected_meta = {
        "tag": tag,
        "tag_commit": tag_commit,
        "version": version,
        "deb_version": deb_version,
        "series": series,
        "ppa": ppa,
        "files": manifest,
    }
    if meta != expected_meta:
        raise ArtifactError("release-meta.json does not match the workflow identity")
    _check_control_file(
        directory, f"esword4linux_{deb_version}.dsc",
        version=version, deb_version=deb_version,
    )
    _check_control_file(
        directory, f"esword4linux_{deb_version}_source.changes",
        version=version, deb_version=deb_version, distribution=series,
    )
    return meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "verify"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--dir", type=Path, required=True)
        cmd.add_argument("--version", required=True)
        cmd.add_argument("--deb-version", required=True)
        cmd.add_argument("--tag", required=True)
        cmd.add_argument("--tag-commit", required=True)
        cmd.add_argument("--series", default="noble")
        cmd.add_argument("--ppa", default="ppa:felotrrs/esword4linux")
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            create_manifest(
                args.dir, version=args.version, deb_version=args.deb_version,
                tag=args.tag, tag_commit=args.tag_commit,
                series=args.series, ppa=args.ppa,
            )
        else:
            verify_bundle(
                args.dir, version=args.version, deb_version=args.deb_version,
                tag=args.tag, tag_commit=args.tag_commit,
                series=args.series, ppa=args.ppa,
            )
        return 0
    except (ArtifactError, OSError, ValueError) as exc:
        print(f"artifact validation failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
