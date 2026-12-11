"""The permanent QA library must be reproducible, bounded and self-consistent.

These tests generate the synthetic modules into a temporary directory, never
into the owner's modules folder, and never use a commercial module.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qa import cases as qa_cases  # noqa: E402
from qa.generate import (  # noqa: E402
    ARTIFACT_NAMES,
    MAX_ARTIFACT_BYTES,
    check_manifest,
    generate_all,
)

HREF_RE = re.compile(r'href\s*=\s*"([^"]+)"', re.I)


@pytest.fixture(scope="module")
def qa_output(tmp_path_factory):
    output = tmp_path_factory.mktemp("qa-modules")
    generate_all(output)
    return output


def _open_refx(path: Path):
    from esword4linux.core.esword.module import EswordModule

    return EswordModule(path)


def _refs(mod) -> dict[str, str]:
    return {
        title.split("|", 1)[0].strip(): ref
        for ref, title in mod.list_entries(limit=5000)
    }


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_visual_controls_are_large_and_identifiable():
    """Positive image controls must be human-inspectable, not 4x3 dots."""
    from esword4linux.core.images import image_size, sniff_mime

    assert sniff_mime(qa_cases.PNG_CONTROL_240X180) == "image/png"
    assert sniff_mime(qa_cases.JPEG_CONTROL_240X180) == "image/jpeg"
    assert image_size(qa_cases.PNG_CONTROL_240X180) == (240, 180)
    assert image_size(qa_cases.JPEG_CONTROL_240X180) == (240, 180)
    assert qa_cases.PNG_CONTROL_240X180 != qa_cases.JPEG_CONTROL_240X180


def test_artifacts_and_manifest(qa_output):
    for name in ARTIFACT_NAMES:
        path = qa_output / name
        assert path.is_file(), name
        assert path.stat().st_size <= MAX_ARTIFACT_BYTES, name

    manifest = json.loads((qa_output / "MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["synthetic"] is True
    assert manifest["limits"]["MAX_PICTURE_BYTES"] == qa_cases.MAX_PICTURE_BYTES
    assert manifest["limits"]["MAX_PICTURE_PIXELS"] == qa_cases.MAX_PICTURE_PIXELS
    assert check_manifest(qa_output) == []

    names = {item["name"] for item in manifest["artifacts"]}
    assert names == set(ARTIFACT_NAMES)
    for item in manifest["artifacts"]:
        path = qa_output / item["name"]
        assert item["size"] == path.stat().st_size
        assert item["sha256"] == _sha(path)


def test_generated_modules_are_byte_reproducible(qa_output, tmp_path):
    other = tmp_path / "regenerated"
    generate_all(other)
    for name in ARTIFACT_NAMES + ("MANIFEST.json", "MANIFEST.sha256"):
        assert (qa_output / name).read_bytes() == (other / name).read_bytes(), name


def test_encrypted_and_plain_atlas_have_the_same_cases(qa_output):
    with _open_refx(qa_output / "esword4linux-QA-Stress-Test.refx") as encrypted, \
            _open_refx(qa_output / "esword4linux-QA-Stress-Test-Plain.refx") as plain:
        assert encrypted.encrypted is True
        assert plain.encrypted is False
        assert encrypted.count_entries() == plain.count_entries()
        assert encrypted.list_entries(limit=5000) == plain.list_entries(limit=5000)


def test_atlas_cases_match_their_expected_picture_status(qa_output):
    for filename in (
        "esword4linux-QA-Stress-Test.refx",
        "esword4linux-QA-Stress-Test-Plain.refx",
    ):
        with _open_refx(qa_output / filename) as mod:
            refs = _refs(mod)
            for case in qa_cases.ATLAS_CASES:
                ref = refs[case.case_id]
                try:
                    data = mod.entry_picture(ref, full=True)
                except Exception as exc:  # noqa: BLE001
                    assert not case.expected_picture, (case.case_id, exc)
                    continue
                assert bool(data) is case.expected_picture, case.case_id


def test_crypto_faults_are_controlled(qa_output):
    with _open_refx(qa_output / "esword4linux-QA-Crypto-Faults.refx") as mod:
        refs = _refs(mod)
        for case in qa_cases.CRYPTO_CASES:
            ref = refs[case.case_id]
            try:
                data = mod.entry_picture(ref, full=True)
            except Exception:  # noqa: BLE001 — a valid failure mode here
                assert not case.expected_picture, case.case_id
                continue
            assert bool(data) is case.expected_picture, case.case_id


def test_map_cases_match_their_expected_status(qa_output):
    with _open_refx(qa_output / "esword4linux-QA-Maps.mapx") as mod:
        refs = _refs(mod)
        for case in qa_cases.MAP_CASES:
            data = mod.map_picture(refs[case.case_id])
            assert bool(data) is case.expected_picture, case.case_id


def test_ctrl07_both_images_survive_reference_linking(qa_output):
    """QA-CTRL-07: the JPEG Base64 contains ``2P8``; linking must not edit it."""
    from esword4linux.core.refs import link_references
    from esword4linux.core.text import to_rich

    with _open_refx(qa_output / "esword4linux-QA-References.refx") as mod:
        page = mod.page_by_ref("QA-CTRL-07")
        assert page is not None
        linked = link_references(to_rich(page.raw, hint=mod.stem))
    tags = re.findall(r'<img\b[^>]*>', linked, re.I)
    assert len(tags) == 2
    assert not any("<a " in tag for tag in tags)
    decoded = []
    for tag in tags:
        match = re.search(r'base64,([A-Za-z0-9+/=]+)', tag)
        assert match is not None
        decoded.append(base64.b64decode(match.group(1)))
    assert decoded[0] == qa_cases.PNG_CONTROL_240X180
    assert decoded[1] == qa_cases.JPEG_CONTROL_240X180


def test_text_cases_render_and_keep_image_recovery(qa_output):
    from esword4linux.core.text import to_rich

    with _open_refx(qa_output / "esword4linux-QA-References.refx") as mod:
        for case in qa_cases.TEXT_CASES:
            page = mod.page_by_ref(case.case_id)
            assert page is not None, case.case_id
            rich = to_rich(page.raw, hint=mod.stem)
            assert rich.count("<img") == case.expected_images, case.case_id
            assert case.case_id in rich or case.raw_content, case.case_id


def test_reference_cases_target_the_qa_bible(qa_output):
    from esword4linux.core.reflinks import reference_for_url
    from esword4linux.core.text import to_rich

    with _open_refx(qa_output / "esword4linux-QA-References.refx") as mod, \
            _open_refx(qa_output / "esword4linux-QA-Reference-Bible.bblx") as bible:
        for case in qa_cases.TEXT_CASES:
            if case.expected_reference is None:
                continue
            page = mod.page_by_ref(case.case_id)
            rich = to_rich(page.raw if page is not None else "", hint=mod.stem)
            hrefs = [href for href in HREF_RE.findall(rich) if href.startswith("ref:")]
            valid = []
            for href in hrefs:
                ref = reference_for_url(href)
                valid.append(
                    ref is not None
                    and ref.book in bible.books()
                    and ref.chapter in bible.chapters(ref.book)
                    and (ref.verse is None
                         or bible.bible_verse(ref.book, ref.chapter, ref.verse) is not None)
                )
            assert any(valid) is case.expected_reference, case.case_id


def test_qa_content_has_no_remote_or_private_resources(qa_output):
    forbidden = ("http://", "https://", "file:", "/home/", "C:\\", "<script")
    for name in ("esword4linux-QA-References.refx", "esword4linux-QA-Maps.mapx"):
        with _open_refx(qa_output / name) as mod:
            for _ref, title in mod.list_entries(limit=5000):
                assert not any(token in title for token in forbidden)
            for row in mod.conn.execute(
                "SELECT Content FROM Reference" if name.endswith(".refx")
                else "SELECT Details FROM Graphics"
            ):
                text = str(row[0] or "")
                assert not any(token in text for token in forbidden)


def test_qa_bible_controls_reference_ranges(qa_output):
    with _open_refx(qa_output / "esword4linux-QA-Reference-Bible.bblx") as mod:
        assert mod.bible_verse(43, 3, 16) is not None
        assert mod.bible_verse(1, 1, 1) is not None
        assert mod.bible_verse(43, 99, 1) is None
        assert mod.bible_verse(43, 3, 99) is None


def test_qa_artifacts_are_not_installed_by_the_debian_package():
    install = (ROOT / "debian" / "install").read_text(encoding="utf-8")
    assert "qa/" not in install
    assert "QA-Stress" not in install
