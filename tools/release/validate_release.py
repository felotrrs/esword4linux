#!/usr/bin/env python3
"""Validate a GitHub release tag before building or publishing to Launchpad.

This script is intentionally independent of the release tag's application
code: the workflow calls it from the trusted default branch, while
``--source-root`` points at a detached worktree of the exact tag being built.

It never reads credentials and never contacts Launchpad.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

TAG_RE = re.compile(r"^v(?P<version>\d+\.\d+\.\d+)$")
DEB_VERSION_RE = re.compile(r"^(?P<upstream>\d+\.\d+\.\d+)-(?P<revision>[1-9]\d*)$")
PPA_RE = re.compile(
    r"^ppa:(?P<owner>[a-z0-9][a-z0-9._-]*)/(?P<archive>[a-z0-9][a-z0-9._-]*)$"
)
SERIES_RE = re.compile(r"^[a-z][a-z0-9]*$")
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")

EXPECTED_PPA = "ppa:felotrrs/esword4linux"
EXPECTED_SERIES = "noble"
EXPECTED_PACKAGE = "esword4linux"
EXPECTED_OWNER = "felotrrs"
MODULE_SUFFIXES = (
    ".bbl", ".bbli", ".bblx", ".cmt", ".cmti", ".cmtx", ".dct", ".dcti",
    ".dctx", ".lex", ".lexi", ".lexx", ".top", ".topi", ".topx", ".dev",
    ".devx", ".ref", ".refi", ".refx", ".har", ".harx", ".map", ".mapx",
    ".twm", ".lanx", ".ocx",
)


class ValidationError(Exception):
    """A release is not eligible for the requested operation."""


def parse_bool(value: str | bool | None) -> bool:
    """Strict opt-in: only the literal true/1 enables an action."""
    return str(value).strip().lower() in {"true", "1"}


def parse_tag(tag: str) -> str:
    """Return the upstream version for a stable ``vX.Y.Z`` tag."""
    if not tag or tag != tag.strip():
        raise ValidationError("release tag is empty or has surrounding whitespace")
    match = TAG_RE.fullmatch(tag)
    if not match:
        raise ValidationError(
            "release tag must be a stable vX.Y.Z tag (no prerelease/build suffix)"
        )
    return match.group("version")


def parse_deb_version(upstream: str, deb_version: str) -> str:
    """Validate ``X.Y.Z-N`` and that X.Y.Z matches the tag."""
    match = DEB_VERSION_RE.fullmatch(deb_version)
    if not match:
        raise ValidationError("Debian version must be X.Y.Z-N with N >= 1")
    if match.group("upstream") != upstream:
        raise ValidationError(
            f"Debian upstream {match.group('upstream')} does not match tag {upstream}"
        )
    return deb_version


def validate_destination(ppa: str, series: str, package: str) -> None:
    if ppa != EXPECTED_PPA:
        raise ValidationError(
            f"unsupported PPA {ppa!r}; only {EXPECTED_PPA} is authorized"
        )
    if series != EXPECTED_SERIES:
        raise ValidationError(
            f"unsupported series {series!r}; only {EXPECTED_SERIES} is authorized"
        )
    if package != EXPECTED_PACKAGE:
        raise ValidationError(f"unexpected source package {package!r}")
    match = PPA_RE.fullmatch(ppa)
    if not match or match.group("owner") != EXPECTED_OWNER:
        raise ValidationError("PPA owner does not match the authorized owner")


def effective_publish(event: str, auto_publish: str, publish_input: str) -> bool:
    """Resolve the publication switch without trusting shell text."""
    if event == "release":
        return parse_bool(auto_publish)
    if event == "workflow_dispatch":
        return parse_bool(auto_publish) and parse_bool(publish_input)
    raise ValidationError(f"unsupported event {event!r}")


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0:
        raise ValidationError(
            f"git {' '.join(args)} failed: {result.stderr.strip()}"
        )
    return result.stdout.strip()


def _read_version(source_root: Path) -> str:
    path = source_root / "src" / "esword4linux" / "__init__.py"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValidationError(f"cannot read {path}: {exc}") from exc
    match = re.search(r'^__version__ = "([^"]+)"$', text, re.MULTILINE)
    if not match:
        raise ValidationError("__version__ not found in src/esword4linux/__init__.py")
    return match.group(1)


def _changelog_field(source_root: Path, field: str) -> str:
    if shutil.which("dpkg-parsechangelog") is None:
        raise ValidationError(
            "missing prerequisite dpkg-parsechangelog: reading debian/changelog "
            "needs the dpkg-dev tools (Debian/Ubuntu)"
        )
    result = subprocess.run(
        ["dpkg-parsechangelog", "-l", str(source_root / "debian/changelog"),
         "-S", field],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0:
        raise ValidationError(
            f"dpkg-parsechangelog failed: {result.stderr.strip()}"
        )
    return result.stdout.strip()


def validate_identity(source_root: Path, tag_version: str) -> dict[str, str]:
    version = _read_version(source_root)
    if version != tag_version:
        raise ValidationError(
            f"internal version {version!r} does not match tag {tag_version!r}"
        )
    deb_version = _changelog_field(source_root, "Version")
    parse_deb_version(tag_version, deb_version)
    distribution = _changelog_field(source_root, "Distribution")
    source = _changelog_field(source_root, "Source")
    if distribution != EXPECTED_SERIES:
        raise ValidationError(
            f"Debian distribution {distribution!r} is not {EXPECTED_SERIES!r}"
        )
    if source != EXPECTED_PACKAGE:
        raise ValidationError(f"unexpected Debian source name {source!r}")
    format_file = source_root / "debian" / "source" / "format"
    if format_file.read_text(encoding="utf-8").strip() != "3.0 (quilt)":
        raise ValidationError("debian/source/format must be exactly 3.0 (quilt)")
    control = (source_root / "debian" / "control").read_text(encoding="utf-8")
    if not re.search(r"^Source:\s*esword4linux\s*$", control, re.MULTILINE):
        raise ValidationError("debian/control does not declare Source: esword4linux")
    manifest = yaml.safe_load(
        (source_root / "packaging" / "runtime-manifest.yaml").read_text(
            encoding="utf-8"
        )
    )
    if manifest.get("app_version") != tag_version:
        raise ValidationError("runtime manifest app_version does not match the tag")
    verified = manifest.get("verified") or {}
    if verified.get("deb_version") != deb_version:
        raise ValidationError("runtime manifest verified.deb_version is inconsistent")
    native = manifest.get("native_crypto") or {}
    if native.get("default_mode") != "auto":
        raise ValidationError("release manifest must keep native crypto default auto")
    return {
        "version": version,
        "deb_version": deb_version,
        "distribution": distribution,
        "source": source,
    }


def validate_tracked_content(repo: Path) -> None:
    tracked = _git(repo, "ls-files").splitlines()
    for path in tracked:
        lowered = path.lower()
        if lowered.endswith(MODULE_SUFFIXES):
            raise ValidationError(f"an e-Sword module is tracked: {path}")
        if path.endswith(".whl"):
            raise ValidationError(f"a wheel is tracked: {path}")
        if path.startswith(".build/") or path.startswith("dist/"):
            raise ValidationError(f"build output is tracked: {path}")


def resolve_tag(repo: Path, tag: str, main_ref: str) -> str:
    """Resolve the tag and require the tagged commit to be on main."""
    _git(repo, "rev-parse", "--verify", f"refs/tags/{tag}")
    commit = _git(repo, "rev-parse", f"{tag}^{{commit}}")
    _git(repo, "merge-base", "--is-ancestor", commit, main_ref)
    return commit


def _write_output(path: Path | None, values: dict[str, str]) -> None:
    if path is None:
        return
    with path.open("a", encoding="utf-8") as handle:
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise ValidationError(f"unsafe GitHub output value for {key}")
            handle.write(f"{key}={value}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--event", choices=("release", "workflow_dispatch"),
                        required=True)
    parser.add_argument("--draft", default="false")
    parser.add_argument("--prerelease", default="false")
    parser.add_argument("--publish-input", default="false")
    parser.add_argument("--auto-publish", default="false")
    parser.add_argument("--ppa", required=True)
    parser.add_argument("--series", required=True)
    parser.add_argument("--package", default=EXPECTED_PACKAGE)
    parser.add_argument("--main-ref", default="origin/main")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--json-out", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.event == "release":
            if parse_bool(args.draft):
                raise ValidationError("draft releases are not publishable")
            if parse_bool(args.prerelease):
                raise ValidationError("prerelease versions are not publishable")
        version = parse_tag(args.tag)
        validate_destination(args.ppa, args.series, args.package)
        tag_commit = resolve_tag(args.repo_root, args.tag, args.main_ref)
        validate_tracked_content(args.repo_root)
        identity = validate_identity(args.source_root, version)
        publish = effective_publish(
            args.event, args.auto_publish, args.publish_input
        )
        result: dict[str, Any] = {
            "tag": args.tag,
            "tag_commit": tag_commit,
            "version": identity["version"],
            "deb_version": identity["deb_version"],
            "distribution": identity["distribution"],
            "source": identity["source"],
            "series": args.series,
            "ppa": args.ppa,
            "event": args.event,
            "publish": publish,
            "dry_run": not publish,
            "auto_publish": parse_bool(args.auto_publish),
            "publish_input": parse_bool(args.publish_input),
        }
        if not publish:
            result["reason"] = (
                "publication disabled by LAUNCHPAD_AUTO_PUBLISH"
                if not parse_bool(args.auto_publish)
                else "dry-run requested"
            )
        _write_output(args.output, {
            "tag": result["tag"],
            "tag_commit": result["tag_commit"],
            "version": result["version"],
            "deb_version": result["deb_version"],
            "distribution": result["distribution"],
            "series": result["series"],
            "ppa": result["ppa"],
            "publish": "true" if publish else "false",
            "dry_run": "true" if not publish else "false",
        })
        text = json.dumps(result, indent=2, sort_keys=True) + "\n"
        if args.json_out:
            args.json_out.write_text(text, encoding="utf-8")
        print(text, end="")
        return 0
    except ValidationError as exc:
        print(f"release validation failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
