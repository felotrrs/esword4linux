#!/usr/bin/env python3
"""Probe the generated QA modules through the reader's public behaviour.

The script is deliberately core-only so it can run against both the hardened
tree and an isolated baseline archive. It records what the production code
actually did; it does not infer a result from source inspection.

Usage:
    .venv/bin/python qa/audit.py --modules qa/modules --out /tmp/qa-current.json
    PYTHONPATH=/tmp/baseline/src .venv/bin/python qa/audit.py \
        --modules qa/modules --out /tmp/qa-baseline.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qa.cases import (  # noqa: E402
    ATLAS_CASES,
    CRYPTO_CASES,
    MAP_CASES,
    TEXT_CASES,
    ImageCase,
    MapCase,
    TextCase,
)

HREF_RE = re.compile(r'href\s*=\s*"([^"]+)"', re.I)


def _entry_refs(mod) -> dict[str, str]:
    """Map QA ID (the text before the first ``|``) to its stored reference."""
    out: dict[str, str] = {}
    for ref, title in mod.list_entries(limit=5000):
        case_id = str(title).split("|", 1)[0].strip()
        if case_id:
            out.setdefault(case_id, ref)
    return out


def _probe_picture(mod, ref: str) -> tuple[str, str, int]:
    started = time.monotonic()
    try:
        data = mod.entry_picture(ref, full=True)
    except Exception as exc:  # noqa: BLE001 — the observation is the point
        return "error", f"{type(exc).__name__}: {exc}", int((time.monotonic() - started) * 1000)
    elapsed = int((time.monotonic() - started) * 1000)
    if data:
        return "bytes", f"{len(data)} bytes", elapsed
    return "empty", "no picture returned", elapsed


def _probe_map(mod, ref: str) -> tuple[str, str, int]:
    started = time.monotonic()
    try:
        data = mod.map_picture(ref)
    except Exception as exc:  # noqa: BLE001
        return "error", f"{type(exc).__name__}: {exc}", int((time.monotonic() - started) * 1000)
    elapsed = int((time.monotonic() - started) * 1000)
    if data:
        return "bytes", f"{len(data)} bytes", elapsed
    return "empty", "no picture returned", elapsed


def _reference_observation(bible, html: str) -> tuple[str, str]:
    """Classify all ``ref:`` links in rendered HTML against the QA Bible."""
    hrefs = [href for href in HREF_RE.findall(html) if href.startswith("ref:")]
    if not hrefs:
        return "none", "no ref: link rendered"
    from esword4linux.core.reflinks import reference_for_url

    observations: list[str] = []
    for href in hrefs:
        ref = reference_for_url(href)
        if ref is None:
            observations.append(f"{href}: no-reference")
            continue
        if ref.book not in bible.books():
            observations.append(f"{href}: missing-book")
            continue
        if ref.chapter is None:
            observations.append(f"{href}: incomplete")
            continue
        if ref.chapter not in bible.chapters(ref.book):
            observations.append(f"{href}: missing-chapter")
            continue
        if ref.verse is None:
            observations.append(f"{href}: chapter")
            continue
        page = bible.bible_verse(ref.book, ref.chapter, ref.verse)
        observations.append(f"{href}: " + ("verse" if page else "missing-verse"))
    return "links", "; ".join(observations)


def _expected_bool(value: bool | None) -> str:
    if value is None:
        return "n/a"
    return "yes" if value else "no"


def _result(
    case_id: str,
    module: str,
    expected: str,
    observed: str,
    detail: str,
    elapsed_ms: int,
) -> dict:
    return {
        "case_id": case_id,
        "module": module,
        "expected": expected,
        "observed": observed,
        "detail": detail,
        "elapsed_ms": elapsed_ms,
        "status": "match" if expected == observed else "mismatch",
    }


def probe_atlas(modules: Path, filename: str, cases: list[ImageCase]) -> list[dict]:
    from esword4linux.core.esword.module import EswordModule

    results: list[dict] = []
    with EswordModule(modules / filename) as mod:
        refs = _entry_refs(mod)
        for case in cases:
            ref = refs.get(case.case_id)
            if ref is None:
                results.append(_result(
                    case.case_id, filename, _expected_bool(case.expected_picture),
                    "missing", "entry not found", 0,
                ))
                continue
            observed, detail, elapsed = _probe_picture(mod, ref)
            expected = "bytes" if case.expected_picture else "no-picture"
            if observed in ("empty", "error") and not case.expected_picture:
                observed = "no-picture"
            results.append(_result(
                case.case_id, filename, expected, observed, detail, elapsed,
            ))
    return results


def probe_maps(modules: Path, cases: list[MapCase]) -> list[dict]:
    from esword4linux.core.esword.module import EswordModule

    results: list[dict] = []
    filename = "esword4linux-QA-Maps.mapx"
    with EswordModule(modules / filename) as mod:
        refs = _entry_refs(mod)
        for case in cases:
            ref = refs.get(case.case_id)
            if ref is None:
                results.append(_result(
                    case.case_id, filename, _expected_bool(case.expected_picture),
                    "missing", "entry not found", 0,
                ))
                continue
            observed, detail, elapsed = _probe_map(mod, ref)
            expected = "bytes" if case.expected_picture else "no-picture"
            if observed in ("empty", "error") and not case.expected_picture:
                observed = "no-picture"
            results.append(_result(
                case.case_id, filename, expected, observed, detail, elapsed,
            ))
    return results


def probe_text(modules: Path, bible_path: Path, cases: list[TextCase]) -> list[dict]:
    from esword4linux.core.esword.module import EswordModule
    from esword4linux.core.text import to_rich

    results: list[dict] = []
    filename = "esword4linux-QA-References.refx"
    with EswordModule(modules / filename) as mod, EswordModule(bible_path) as bible:
        for case in cases:
            started = time.monotonic()
            try:
                page = mod.page_by_ref(case.case_id)
                rich = to_rich(page.raw if page is not None else "", hint=mod.stem)
            except Exception as exc:  # noqa: BLE001
                results.append(_result(
                    case.case_id, filename, "renders", "error",
                    f"{type(exc).__name__}: {exc}",
                    int((time.monotonic() - started) * 1000),
                ))
                continue
            elapsed = int((time.monotonic() - started) * 1000)
            images = rich.count("<img")
            observed = "renders"
            detail = f"{images} image(s), {len(rich)} chars"
            if images != case.expected_images:
                observed = "image-count-mismatch"
            if case.expected_reference is not None:
                ref_kind, ref_detail = _reference_observation(bible, rich)
                detail += f"; refs={ref_kind}: {ref_detail}"
                expected_ref = "yes" if case.expected_reference else "no"
                observed_ref = "yes" if any(
                    part.endswith((": verse", ": chapter")) for part in ref_detail.split("; ")
                ) else "no"
                if expected_ref != observed_ref:
                    observed = "reference-mismatch"
            results.append(_result(
                case.case_id, filename, "renders", observed, detail, elapsed,
            ))
    return results


def probe_bible(modules: Path) -> list[dict]:
    from esword4linux.core.esword.module import EswordModule

    filename = "esword4linux-QA-Reference-Bible.bblx"
    results: list[dict] = []
    with EswordModule(modules / filename) as mod:
        for label, args, expected in (
            ("John 3:16", (43, 3, 16), True),
            ("Genesis 1:1", (1, 1, 1), True),
            ("John 99:1", (43, 99, 1), False),
            ("John 3:99", (43, 3, 99), False),
        ):
            observed = mod.bible_verse(*args) is not None
            results.append(_result(
                f"QA-BIBLE-{label}", filename,
                "present" if expected else "absent",
                "present" if observed else "absent",
                "bible_verse()", 0,
            ))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modules", type=Path, default=ROOT / "qa" / "modules")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--label", default="")
    args = parser.parse_args()

    results: list[dict] = []
    results.extend(probe_atlas(args.modules, "esword4linux-QA-Stress-Test.refx", ATLAS_CASES))
    results.extend(probe_atlas(args.modules, "esword4linux-QA-Stress-Test-Plain.refx", ATLAS_CASES))
    results.extend(probe_atlas(args.modules, "esword4linux-QA-Crypto-Faults.refx", CRYPTO_CASES))
    results.extend(probe_text(
        args.modules, args.modules / "esword4linux-QA-Reference-Bible.bblx", TEXT_CASES,
    ))
    results.extend(probe_maps(args.modules, MAP_CASES))
    results.extend(probe_bible(args.modules))

    import esword4linux

    payload = {
        "label": args.label or os.environ.get("QA_AUDIT_LABEL", ""),
        "source": str(esword4linux.__file__),
        "modules": str(args.modules),
        "results": results,
        "summary": {
            "total": len(results),
            "match": sum(1 for row in results if row["status"] == "match"),
            "mismatch": sum(1 for row in results if row["status"] != "match"),
        },
    }
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text)
    return 0 if payload["summary"]["mismatch"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
