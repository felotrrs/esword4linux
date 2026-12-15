#!/usr/bin/env python3
"""Check and verify eSword4Linux in the official Launchpad PPA.

Only the public Launchpad API is used.  No credentials are read and no upload
is performed here.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

API_ROOT = "https://api.launchpad.net/1.0"
EXPECTED_PPA = "ppa:felotrrs/esword4linux"
EXPECTED_OWNER = "felotrrs"
EXPECTED_ARCHIVE = "esword4linux"
EXPECTED_SERIES = "noble"
EXPECTED_SOURCES = {
    "Published": "published",
    "Pending": "pending",
    "Superseded": "superseded",
    "Deleted": "removed",
    "Removed": "removed",
    "Obsolete": "removed",
}


class LaunchpadError(RuntimeError):
    """Launchpad API or destination validation failure."""


@dataclass(frozen=True)
class Archive:
    owner: str
    name: str

    @property
    def api_url(self) -> str:
        return f"{API_ROOT}/~{self.owner}/+archive/ubuntu/{self.name}"


def parse_ppa(value: str) -> Archive:
    if value != EXPECTED_PPA:
        raise LaunchpadError(
            f"unsupported PPA {value!r}; only {EXPECTED_PPA} is authorized"
        )
    prefix = "ppa:"
    owner, _, name = value[len(prefix):].partition("/")
    if owner != EXPECTED_OWNER or name != EXPECTED_ARCHIVE:
        raise LaunchpadError("PPA owner/archive does not match the authorized target")
    return Archive(owner, name)


def _get(url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "esword4linux-release-ci/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise LaunchpadError(f"Launchpad API request failed: {exc}") from exc


def get_sources(archive: Archive, series: str, source_name: str = "esword4linux") -> list[dict]:
    data = _get(
        archive.api_url,
        {
            "ws.op": "getPublishedSources",
            "source_name": source_name,
            "exact_match": "true",
            "distro_series": f"{API_ROOT}/ubuntu/{series}",
        },
    )
    return list(data.get("entries") or [])


def get_builds(archive: Archive, series: str, source_name: str = "esword4linux") -> list[dict]:
    data = _get(
        archive.api_url,
        {
            "ws.op": "getBuildRecords",
            "source_name": source_name,
        },
    )
    entries = list(data.get("entries") or [])
    return [
        entry for entry in entries
        if str(entry.get("distro_series_link") or "").endswith(f"/{series}")
    ]


def get_binaries(archive: Archive, series: str, binary_name: str = "esword4linux") -> list[dict]:
    data = _get(
        archive.api_url,
        {
            "ws.op": "getPublishedBinaries",
            "binary_name": binary_name,
            "exact_match": "true",
        },
    )
    entries = list(data.get("entries") or [])
    return [
        entry for entry in entries
        if str(entry.get("distro_arch_series_link") or "").startswith(
            f"{API_ROOT}/ubuntu/{series}/"
        )
    ]


def classify_sources(entries: list[dict], version: str) -> str:
    """Return absent/published/pending/superseded/removed for one version."""
    statuses = [
        str(entry.get("status") or "")
        for entry in entries
        if entry.get("source_package_version") == version
        and entry.get("source_package_name") == "esword4linux"
    ]
    if not statuses:
        return "absent"
    if "Published" in statuses:
        return "published"
    if "Pending" in statuses:
        return "pending"
    if "Superseded" in statuses:
        return "superseded"
    for status in statuses:
        if status in ("Deleted", "Removed", "Obsolete"):
            return "removed"
    return "unknown"


def classify_builds(entries: list[dict], version: str) -> str:
    states = [
        str(entry.get("buildstate") or "")
        for entry in entries
        if entry.get("source_package_version") == version
        and entry.get("source_package_name") == "esword4linux"
    ]
    if not states:
        return "absent"
    if any("failed" in state.lower() for state in states):
        return "failed"
    if any(state.lower() in ("needs building", "currently building", "gathering build output")
           for state in states):
        return "building"
    if all("successfully built" in state.lower() for state in states):
        return "built"
    return "unknown"


def classify_binaries(entries: list[dict], version: str) -> str:
    states = [
        str(entry.get("status") or "")
        for entry in entries
        if entry.get("binary_package_version") == version
        and entry.get("binary_package_name") == "esword4linux"
    ]
    if not states:
        return "absent"
    if "Published" in states:
        return "published"
    return "pending"


def expected_signer() -> str:
    return f"{API_ROOT}/~{EXPECTED_OWNER}"


def dpkg_available(*programs: str) -> bool:
    """Whether the Debian tools this module needs are installed.

    Release validation runs on Debian/Ubuntu (and on CI images); on other
    distributions the tools are simply absent, which is a prerequisite
    problem to report, not a validation result.
    """
    return all(shutil.which(name) for name in (programs or ("dpkg",)))


def deb_version_compare(candidate: str, existing: str) -> bool:
    """True when candidate is strictly newer than existing (dpkg semantics)."""
    if not dpkg_available("dpkg"):
        raise LaunchpadError(
            "missing prerequisite dpkg: Debian version comparison needs dpkg"
        )
    result = subprocess.run(
        ["dpkg", "--compare-versions", candidate, "gt", existing],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode not in (0, 1):
        raise LaunchpadError(
            f"cannot compare Debian versions {candidate!r} and {existing!r}"
        )
    return result.returncode == 0


def web_url(entry: dict) -> str | None:
    link = entry.get("web_link")
    if link:
        return str(link)
    self_link = str(entry.get("self_link") or "")
    if self_link.startswith(API_ROOT):
        return "https://launchpad.net" + self_link[len(API_ROOT):]
    return None


def source_signer(entries: list[dict], version: str) -> str:
    for entry in entries:
        if (entry.get("source_package_version") == version
                and entry.get("source_package_name") == "esword4linux"):
            return str(entry.get("package_signer_link") or "")
    return ""


def inspect(archive: Archive, version: str, series: str) -> dict[str, Any]:
    sources = get_sources(archive, series)
    builds = get_builds(archive, series)
    binaries = get_binaries(archive, series)
    state = classify_sources(sources, version)
    build_state = classify_builds(builds, version)
    binary_state = classify_binaries(binaries, version)
    signer = source_signer(sources, version)
    if state == "absent":
        provenance = "not_applicable"
        provenance_ok = None
    elif signer == expected_signer():
        provenance = "expected"
        provenance_ok = True
    elif not signer:
        provenance = "unknown"
        provenance_ok = False
    else:
        provenance = "conflict"
        provenance_ok = False
    other_versions = sorted({
        str(entry.get("source_package_version") or "")
        for entry in sources
        if entry.get("source_package_name") == "esword4linux"
        and entry.get("source_package_version")
    })
    newer_than_existing = all(
        deb_version_compare(version, existing) for existing in other_versions
    )
    if state == "removed":
        action = "block"
    elif state == "unknown":
        action = "block"
    elif state == "absent":
        if build_state == "failed" or not newer_than_existing:
            action = "block"
        else:
            action = "upload"
    else:
        if not provenance_ok or build_state in ("failed", "unknown"):
            action = "block"
        else:
            action = "skip"
    source_entries = [
        entry for entry in sources
        if entry.get("source_package_version") == version
        and entry.get("source_package_name") == "esword4linux"
    ]
    build_entries = [
        entry for entry in builds
        if entry.get("source_package_version") == version
        and entry.get("source_package_name") == "esword4linux"
    ]
    binary_entries = [
        entry for entry in binaries
        if entry.get("binary_package_version") == version
        and entry.get("binary_package_name") == "esword4linux"
    ]
    return {
        "ppa": f"ppa:{archive.owner}/{archive.name}",
        "series": series,
        "version": version,
        "source_state": state,
        "build_state": build_state,
        "binary_state": binary_state,
        "provenance": provenance,
        "provenance_ok": provenance_ok,
        "signer": signer,
        "published_versions": other_versions,
        "newer_than_existing": newer_than_existing,
        "action": action,
        "source_links": [web_url(entry) for entry in source_entries],
        "build_links": [web_url(entry) for entry in build_entries],
        "binary_links": [web_url(entry) for entry in binary_entries],
    }


def _write_output(path: Path | None, values: dict[str, str]) -> None:
    if path is None:
        return
    with path.open("a", encoding="utf-8") as handle:
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise LaunchpadError(f"unsafe GitHub output value for {key}")
            handle.write(f"{key}={value}\n")


def _print_summary(result: dict, json_out: Path | None) -> None:
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if json_out:
        json_out.write_text(text, encoding="utf-8")
    print(text, end="")


def command_check(args: argparse.Namespace) -> int:
    archive = parse_ppa(args.ppa)
    result = inspect(archive, args.version, args.series)
    _write_output(args.output, {
        "action": result["action"],
        "source_state": result["source_state"],
        "build_state": result["build_state"],
        "binary_state": result["binary_state"],
        "published": "true" if result["source_state"] == "published" else "false",
    })
    _print_summary(result, args.json_out)
    if result["action"] == "block":
        print("Launchpad destination has conflicting or failed provenance", file=sys.stderr)
        return 3
    return 0


def command_verify(args: argparse.Namespace) -> int:
    archive = parse_ppa(args.ppa)
    deadline = time.monotonic() + args.timeout
    last: dict[str, Any] | None = None
    while True:
        last = inspect(archive, args.version, args.series)
        if (last["source_state"] == "published"
                and last["build_state"] == "built"
                and last["binary_state"] == "published"):
            last["published"] = True
            _write_output(args.output, {"published": "true", "state": "published"})
            _print_summary(last, args.json_out)
            return 0
        if last["action"] == "block" and last["source_state"] != "absent":
            last["published"] = False
            _write_output(args.output, {"published": "false", "state": "blocked"})
            _print_summary(last, args.json_out)
            print("Launchpad publication provenance or state is unsafe", file=sys.stderr)
            return 3
        if last["build_state"] == "failed":
            last["published"] = False
            _write_output(args.output, {"published": "false", "state": "failed"})
            _print_summary(last, args.json_out)
            print("Launchpad build failed", file=sys.stderr)
            return 1
        if time.monotonic() >= deadline:
            last["published"] = False
            last["pending"] = True
            _write_output(args.output, {"published": "false", "state": "pending"})
            _print_summary(last, args.json_out)
            if args.allow_pending:
                print(
                    "Launchpad publication is still pending; use the verify "
                    "workflow or rerun this command later",
                    file=sys.stderr,
                )
                return 0
            return 2
        time.sleep(args.interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "verify"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--version", required=True)
        cmd.add_argument("--series", default=EXPECTED_SERIES)
        cmd.add_argument("--ppa", default=EXPECTED_PPA)
        cmd.add_argument("--output", type=Path)
        cmd.add_argument("--json-out", type=Path)
        if name == "verify":
            cmd.add_argument("--timeout", type=int, default=2400)
            cmd.add_argument("--interval", type=int, default=30)
            cmd.add_argument("--allow-pending", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            return command_check(args)
        return command_verify(args)
    except LaunchpadError as exc:
        print(f"Launchpad check failed: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
