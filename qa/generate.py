#!/usr/bin/env python3
"""Generate the synthetic adversarial e-Sword QA library.

The generated modules are deliberately not tracked in Git and must never be
included in a Debian package or a distribution artifact. They contain only
synthetic text, PNG/JPEG controls and bounded malformed payloads.

Usage:
    .venv/bin/python qa/generate.py
    .venv/bin/python qa/generate.py --output /tmp/esword-qa --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from qa.cases import (  # noqa: E402
    ATLAS_CASES,
    CRYPTO_CASES,
    MAP_CASES,
    MAX_PICTURE_BYTES,
    MAX_PICTURE_ENCODED,
    MAX_PICTURE_PIXELS,
    TEXT_CASES,
    ImageCase,
    MapCase,
    TextCase,
)
from qa.sqliteplus import WRONG_KEY, truncated, wrap_sqliteplus  # noqa: E402

#: Hard artifact budget for the generated QA library. The byte-limit image is
#: intentionally just above MAX_PICTURE_BYTES; the plain atlas is the largest
#: artifact, so this cap leaves room for the base64 expansion.
MAX_ARTIFACT_BYTES = 64 * 1024 * 1024

ATLAS = "esword4linux-QA-Stress-Test.refx"
ATLAS_PLAIN = "esword4linux-QA-Stress-Test-Plain.refx"
CRYPTO = "esword4linux-QA-Crypto-Faults.refx"
REFERENCES = "esword4linux-QA-References.refx"
MAPS = "esword4linux-QA-Maps.mapx"
BIBLE = "esword4linux-QA-Reference-Bible.bblx"

ARTIFACT_NAMES = (ATLAS, ATLAS_PLAIN, CRYPTO, REFERENCES, MAPS, BIBLE)

QA_NOTICE = (
    "SYNTHETIC QA CONTENT - redistributable, no commercial modules, "
    "no scripts, no network, no private data."
)


@dataclass(frozen=True)
class Artifact:
    path: Path
    size: int
    sha256: str
    structure: str
    encrypted: bool
    cases: tuple[str, ...]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    # Stable page/encoding settings: the same case definition produces the
    # same bytes on the same Python/SQLite/zlib combination.
    conn.execute("PRAGMA page_size=4096")
    conn.execute("PRAGMA encoding='UTF-8'")
    conn.execute("PRAGMA journal_mode=DELETE")
    return conn


def _details(conn: sqlite3.Connection, title: str, graphics: int) -> None:
    conn.execute(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, "
        "Version INT, Graphics BOOL)"
    )
    conn.execute(
        "INSERT INTO Details VALUES(?,?,?,?,?)",
        (title, "QA", QA_NOTICE, 1, graphics),
    )


def _content_for(case: ImageCase, encrypted: bool) -> str | bytes:
    text = case.html.encode("utf-8")
    if not encrypted:
        return case.html
    mode = case.encrypt_mode
    if mode == "normal":
        return wrap_sqliteplus(text)
    if mode == "empty":
        return wrap_sqliteplus(b"")
    if mode == "truncated":
        return truncated(wrap_sqliteplus(text))
    if mode == "wrong-key":
        return wrap_sqliteplus(text, WRONG_KEY)
    raise ValueError(f"{case.case_id}: unknown encryption mode {mode!r}")


def _build_reference_module(
    path: Path,
    cases: Iterable[ImageCase] | Iterable[TextCase],
    *,
    title: str,
    graphics: int,
    encrypted: bool,
) -> Artifact:
    conn = _connect(path)
    try:
        _details(conn, title, graphics)
        content_type = "BLOB" if encrypted else "TEXT"
        conn.execute(
            f"CREATE TABLE Reference(Chapter NVARCHAR(100), Content {content_type})"
        )
        if encrypted:
            conn.execute("CREATE TABLE sqliteplus_license(Name TEXT)")
            conn.execute("INSERT INTO sqliteplus_license VALUES('e-Sword')")
        case_ids: list[str] = []
        for case in cases:
            case_ids.append(case.case_id)
            if isinstance(case, ImageCase):
                if graphics:
                    chapter = case.atlas_title
                    content = _content_for(case, encrypted)
                else:
                    chapter = case.case_id
                    content = _content_for(case, encrypted)
                conn.execute(
                    "INSERT INTO Reference VALUES(?,?)", (chapter, content)
                )
            else:
                conn.execute(
                    "INSERT INTO Reference VALUES(?,?)",
                    (case.case_id, case.html),
                )
        conn.commit()
    finally:
        conn.close()
    return _artifact(
        path,
        structure="reference_graphics" if graphics else "reference",
        encrypted=encrypted,
        cases=tuple(case_ids),
    )


def _build_maps(path: Path) -> Artifact:
    conn = _connect(path)
    try:
        conn.execute(
            "CREATE TABLE Details(Description TEXT, Abbreviation TEXT, "
            "Comments TEXT, Version INT)"
        )
        conn.execute(
            "INSERT INTO Details VALUES(?,?,?,?)",
            ("esword4linux QA Maps", "QA-MAP", QA_NOTICE, 1),
        )
        conn.execute("CREATE TABLE Graphics(Title TEXT, Details TEXT, Picture BLOB)")
        case_ids: list[str] = []
        for case in MAP_CASES:
            case_ids.append(case.case_id)
            title = (
                f"{case.case_id} | {case.description} | "
                f"{case.instructions} | esperado: {case.expected}"
            )
            conn.execute(
                "INSERT INTO Graphics VALUES(?,?,?)",
                (title, case.element, case.payload),
            )
        conn.commit()
    finally:
        conn.close()
    return _artifact(path, structure="maps", encrypted=False, cases=tuple(case_ids))


def _build_bible(path: Path) -> Artifact:
    conn = _connect(path)
    try:
        conn.execute(
            "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, "
            "Information TEXT, Version INT, OldTestament BOOL, "
            "NewTestament BOOL, Apocrypha BOOL, Strongs BOOL, RightToLeft BOOL)"
        )
        conn.execute(
            "INSERT INTO Details VALUES(?,?,?,?,?,?,?,?,?)",
            ("esword4linux QA Reference Bible", "QA-BIBLE", QA_NOTICE, 1,
             1, 1, 0, 0, 0),
        )
        conn.execute(
            "CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture TEXT)"
        )
        conn.execute(
            "CREATE INDEX BookChapterVerseIndex ON Bible(Book, Chapter, Verse)"
        )
        rows = [
            (1, 1, 1, "QA Génesis 1:1 — contenido sintético."),
            (1, 1, 2, "QA Génesis 1:2 — contenido sintético."),
            (43, 3, 16, "QA Juan 3:16 — contenido sintético."),
            (43, 3, 17, "QA Juan 3:17 — contenido sintético."),
            (45, 8, 28, "QA Romanos 8:28 — contenido sintético."),
        ]
        conn.executemany("INSERT INTO Bible VALUES(?,?,?,?)", rows)
        conn.commit()
    finally:
        conn.close()
    return _artifact(
        path,
        structure="bible",
        encrypted=False,
        cases=("QA-BIBLE-01",),
    )


def _artifact(
    path: Path,
    *,
    structure: str,
    encrypted: bool,
    cases: tuple[str, ...],
) -> Artifact:
    size = path.stat().st_size
    if size > MAX_ARTIFACT_BYTES:
        raise RuntimeError(
            f"{path.name} is {size} bytes, above the {MAX_ARTIFACT_BYTES} "
            "QA artifact cap"
        )
    return Artifact(path, size, _sha256(path), structure, encrypted, cases)


def _manifest(artifacts: list[Artifact]) -> dict:
    # The output directory is intentionally not part of the manifest: the
    # same definitions must produce identical files under any destination.
    return {
        "schema": 1,
        "generator": "qa/generate.py",
        "synthetic": True,
        "notice": QA_NOTICE,
        "limits": {
            "MAX_PICTURE_ENCODED": MAX_PICTURE_ENCODED,
            "MAX_PICTURE_BYTES": MAX_PICTURE_BYTES,
            "MAX_PICTURE_PIXELS": MAX_PICTURE_PIXELS,
        },
        "artifacts": [
            {
                "name": artifact.path.name,
                "size": artifact.size,
                "sha256": artifact.sha256,
                "structure": artifact.structure,
                "encrypted": artifact.encrypted,
                "cases": list(artifact.cases),
            }
            for artifact in artifacts
        ],
    }


def _write_manifest(artifacts: list[Artifact], output: Path) -> None:
    manifest = _manifest(artifacts)
    (output / "MANIFEST.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    lines = [
        f"{artifact.sha256}  {artifact.path.name}"
        for artifact in sorted(artifacts, key=lambda item: item.path.name)
    ]
    (output / "MANIFEST.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")


def generate_all(output: Path) -> list[Artifact]:
    """Generate every QA artifact into *output* and return their metadata."""
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    for name in ARTIFACT_NAMES:
        target = output / name
        if target.exists():
            target.unlink()

    artifacts = [
        _build_reference_module(
            output / ATLAS,
            ATLAS_CASES,
            title="esword4linux QA Stress Test (encrypted)",
            graphics=1,
            encrypted=True,
        ),
        _build_reference_module(
            output / ATLAS_PLAIN,
            ATLAS_CASES,
            title="esword4linux QA Stress Test (plain)",
            graphics=1,
            encrypted=False,
        ),
        _build_reference_module(
            output / CRYPTO,
            CRYPTO_CASES,
            title="esword4linux QA Crypto Faults (encrypted)",
            graphics=1,
            encrypted=True,
        ),
        _build_reference_module(
            output / REFERENCES,
            TEXT_CASES,
            title="esword4linux QA References and Instructions",
            graphics=0,
            encrypted=False,
        ),
        _build_maps(output / MAPS),
        _build_bible(output / BIBLE),
    ]
    _write_manifest(artifacts, output)
    return artifacts


def check_manifest(output: Path) -> list[str]:
    """Return mismatches between MANIFEST.json and the files on disk."""
    output = Path(output)
    manifest_path = output / "MANIFEST.json"
    if not manifest_path.is_file():
        return [f"missing {manifest_path}"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    mismatches: list[str] = []
    for item in manifest.get("artifacts", []):
        path = output / item["name"]
        if not path.is_file():
            mismatches.append(f"missing {path.name}")
            continue
        if path.stat().st_size != item["size"]:
            mismatches.append(f"size changed: {path.name}")
        if _sha256(path) != item["sha256"]:
            mismatches.append(f"sha256 changed: {path.name}")
    return mismatches


def print_matrix() -> None:
    print("ID\tmodule\tcase\texpected")
    for case in TEXT_CASES:
        print(f"{case.case_id}\ttext\t{case.description}\t{case.expected}")
    for case in ATLAS_CASES:
        print(f"{case.case_id}\tatlas\t{case.description}\t{case.expected}")
    for case in CRYPTO_CASES:
        print(f"{case.case_id}\tcrypto\t{case.description}\t{case.expected}")
    for case in MAP_CASES:
        print(f"{case.case_id}\tmap\t{case.description}\t{case.expected}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "qa" / "modules",
        help="directory for the generated modules (default: qa/modules)",
    )
    parser.add_argument("--check", action="store_true", help="verify an existing manifest")
    parser.add_argument("--matrix", action="store_true", help="print the case matrix")
    args = parser.parse_args()
    if args.matrix:
        print_matrix()
        return 0
    if args.check:
        mismatches = check_manifest(args.output)
        if mismatches:
            print("QA manifest check failed:")
            for mismatch in mismatches:
                print(f"  - {mismatch}")
            return 1
        print(f"QA manifest OK: {args.output}")
        return 0
    artifacts = generate_all(args.output)
    for artifact in artifacts:
        print(
            f"{artifact.path.name}: {artifact.size} bytes, "
            f"sha256 {artifact.sha256}"
        )
    print(f"Manifest: {args.output / 'MANIFEST.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
