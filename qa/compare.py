#!/usr/bin/env python3
"""Compare two `qa/audit.py` JSON reports into a maintainer-friendly matrix."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path


def _load(path: Path) -> dict[tuple[str, str], dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {
        (row["module"], row["case_id"]): row
        for row in payload.get("results", [])
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("hardened", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    baseline = _load(args.baseline)
    hardened = _load(args.hardened)
    keys = sorted(set(baseline) | set(hardened))
    rows = []
    for key in keys:
        before = baseline.get(key, {})
        after = hardened.get(key, {})
        rows.append({
            "module": key[0],
            "case_id": key[1],
            "expected": after.get("expected", before.get("expected", "")),
            "baseline_observed": before.get("observed", "not-run"),
            "baseline_detail": before.get("detail", ""),
            "hardened_observed": after.get("observed", "not-run"),
            "hardened_detail": after.get("detail", ""),
            "baseline_status": before.get("status", "not-run"),
            "hardened_status": after.get("status", "not-run"),
            "baseline_ms": before.get("elapsed_ms", ""),
            "hardened_ms": after.get("elapsed_ms", ""),
        })

    text = "\n".join(
        "| {case_id} | {module} | {expected} | {baseline_observed} | "
        "{hardened_observed} | {hardened_status} |".format(**row)
        for row in rows
    )
    report = (
        "| Case | Module | Expected | Baseline | Hardened | Result |\n"
        "|---|---|---|---|---|---|\n"
        + text + "\n"
    )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        if args.out.suffix.lower() == ".csv":
            with args.out.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]) if rows else [])
                writer.writeheader()
                writer.writerows(rows)
        else:
            args.out.write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
