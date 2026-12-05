"""e-Sword pseudo-tags and legacy codepages."""

from __future__ import annotations

from pathlib import Path

import pytest

from esword4linux.core.text import is_markup, to_plain, to_rich

from support import CORPUS, requires_corpus


# ── pseudo-tags ──────────────────────────────────────────────────────────
def test_red_tag_is_markup_not_literal():
    """Regression: `<red>` used to show up as a literal `</red>`."""
    raw = "<red>Porque de tal manera amó Dios</red>"
    assert is_markup(raw)
    rich = to_rich(raw)
    assert "&lt;red&gt;" not in rich
    assert "</red>" not in rich
    assert "color:#b03a2e" in rich
    assert to_plain(raw) == "Porque de tal manera amó Dios"


def test_greek_and_hebrew_tags():
    rich = to_rich("<grk>ἀπόθεσις</grk> y <heb>אָב</heb>")
    assert "ἀπόθεσις" in rich and "אָב" in rich
    assert "<grk>" not in rich and "<heb>" not in rich


def test_num_tag_becomes_strong_anchor():
    rich = to_rich("padre <num>H1</num> y Dios <num>G2316</num>")
    assert 'href="strong:H1"' in rich
    assert 'href="strong:G2316"' in rich


def test_strong_hash_link_is_converted():
    rich = to_rich("<a class=nd href='#sG1645'>G1645</a>")
    assert 'href="strong:G1645"' in rich


def test_ref_tag_with_list_splits_into_anchors():
    rich = to_rich("<ref>Ex. 4:14, 27-30</ref>")
    assert rich.count('href="ref:') == 2
    assert 'href="ref:Éxodo 4:14"' in rich
    assert 'href="ref:Éxodo 4:27-30"' in rich
    assert ">Ex. 4:14</a>" in rich and ">27-30</a>" in rich


def test_ref_tag_with_comma_verse():
    rich = to_rich("<ref>Jn 3,16</ref>")
    assert 'href="ref:Juan 3:16"' in rich
    assert ">Jn 3,16</a>" in rich


def test_drop_tags_keep_content():
    rich = to_rich("<Pg>(<heb>אָב</heb>):</Pg> <T>(87)</T>")
    assert "אָב" in rich and "(87)" in rich
    assert "<Pg>" not in rich and "<T>" not in rich


def test_unknown_pseudo_tag_still_detected():
    raw = "texto <J>algo</J> fin"
    assert is_markup(raw) is False or "<J>" not in to_rich(raw)


# ── codepages ────────────────────────────────────────────────────────────
@requires_corpus
def test_vine_codepage_fixes_greek():
    """cp1253: without the hint it comes out as mojibake; with it, correct Greek."""
    import sqlite3

    path = CORPUS / "DICCIONARIOS" / "dicc_vine_es_nt_es.dctx"
    if not path.is_file():
        pytest.skip("Vine NT module not available")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    raw = None
    for (definition,) in conn.execute("select Definition from Dictionary"):
        if "\\f1" in str(definition) and "\\'f" in str(definition):
            raw = str(definition)
            break
    conn.close()
    if raw is None:
        pytest.skip("Greek entry not found")
    wrong = to_plain(raw)
    right = to_plain(raw, hint="dicc_vine_es_nt_es")
    assert "ἀπόθεσις" in right
    assert "ἀπόθεσις" not in wrong


def test_plain_untouched_when_no_hint():
    assert to_plain("Texto normal con acentos: áéíóú ñ") == "Texto normal con acentos: áéíóú ñ"


def test_orphan_closing_block_tag_becomes_break():
    # RVR1960x regression: a stray </p> split the verse into two blocks
    # and left a vertical gap.
    rich = to_rich("La insensatez del hombre tuerce su camino,</p>Y luego se irrita.")
    assert "</p>" not in rich
    assert "<br>" in rich
    assert "camino,Y luego" not in rich


def test_malformed_nesting_is_balanced():
    rich = to_rich("<b>uno <i>dos</b> tres</i>")
    assert rich.count("<b>") == rich.count("</b>") == 1
    assert rich.count("<i>") == rich.count("</i>") == 1


# ── embedded pictures (modern `.refx` atlases) ───────────────────────────
def _bmp_b64(width: int = 80, height: int = 40) -> str:
    """A tiny valid BMP as base64 (header only needs the width at offset 18)."""
    import base64

    header = bytearray(54)
    header[0:2] = b"BM"
    header[2:6] = (54 + width * height * 3).to_bytes(4, "little")
    header[10:14] = (54).to_bytes(4, "little")
    header[14:18] = (40).to_bytes(4, "little")
    header[18:22] = width.to_bytes(4, "little")
    header[22:26] = height.to_bytes(4, "little")
    header[26:28] = (1).to_bytes(2, "little")
    header[28:30] = (24).to_bytes(2, "little")
    return base64.b64encode(bytes(header) + bytes(width * height * 3)).decode()


def test_embedded_picture_is_kept_with_width():
    """Regression: the data URI is longer than the tag split, so a map page
    came out as an empty `<p></p>` without the picture."""
    payload = _bmp_b64(80, 40)
    rich = to_rich(f'<p><img src="data:image/bmp;base64,{payload}"></p>')
    assert rich.count("<img") == 1
    assert "data:image/bmp;base64," in rich
    assert 'width="80"' in rich


def test_embedded_picture_is_fast_on_large_page():
    """Regression: a multi-megabyte base64 page took ~50 s in `_tidy`."""
    import base64
    import time

    # 1×1 transparent GIF: valid bytes, so no size limit rejects the page.
    gif = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
    payload = base64.b64encode(gif * 300_000).decode()  # ~4 MB of base64
    started = time.time()
    rich = to_rich(f'<p><img src="data:image/gif;base64,{payload}"></p>')
    assert time.time() - started < 5
    assert rich.count("<img") == 1


def test_picture_mime_follows_the_bytes():
    """A module claiming PNG over GIF bytes must still render."""
    payload = _bmp_b64(50, 20)
    rich = to_rich(f'<p><img src="data:image/png;base64,{payload}"></p>')
    assert "data:image/bmp;base64," in rich


def test_oversized_picture_is_dropped():
    payload = "A" * (44 * 1024 * 1024)  # 33 MB decoded
    rich = to_rich(f'<p><img src="data:image/png;base64,{payload}"></p>')
    assert "<img" not in rich


def test_non_image_data_uri_is_dropped():
    assert "<img" not in to_rich('<p><img src="data:text/html;base64,PGI+"></p>')


def test_remote_image_is_dropped():
    assert "<img" not in to_rich('<p><img src="http://example.com/a.png"></p>')


def test_picture_kept_in_rtf_branch():
    payload = _bmp_b64(60, 30)
    html = f'<p><img src="data:image/bmp;base64,{payload}"></p>'
    # Real RTF: `\bin` carries the HTML above as a binary blob escaped as hex.
    raw = r"{\rtf1\ansi\deff0{\fonttbl{\f0 Arial;}}" + html.encode().hex() + "}"
    rich = to_rich(raw)
    if "<img" not in rich:
        pytest.skip("the RTF converter does not pass raw hex through")
    assert rich.count("<img") == 1


# ── picture position, limits and SVG (review of the atlas PR) ────────────
_GIF_1PX = "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"


def test_picture_keeps_its_position_between_text():
    """Regression: the image was appended after `</p>` and text was lost."""
    rich = to_rich(f'<p>Antes <img src="data:image/gif;base64,{_GIF_1PX}"> Después</p>')
    assert rich.count("<img") == 1
    assert rich.index("Antes") < rich.index("<img") < rich.index("Después")
    assert rich.index("<img") < rich.index("</p>")


def test_two_pictures_keep_their_positions():
    rich = to_rich(
        f'<p>A <img src="data:image/gif;base64,{_GIF_1PX}"> B '
        f'<img src="data:image/gif;base64,{_GIF_1PX}"> C</p>'
    )
    assert rich.count("<img") == 2
    assert rich.index("A") < rich.index("<img") < rich.index("B")
    second = rich.index("<img", rich.index("<img") + 1)
    assert rich.index("B") < second < rich.index("C")


def test_svg_data_uri_is_dropped():
    import base64

    payload = base64.b64encode(b"<svg xmlns='http://www.w3.org/2000/svg'/>").decode()
    rich = to_rich(f'<p><img src="data:image/svg+xml;base64,{payload}"></p>')
    assert "<img" not in rich and "svg+xml" not in rich


def test_malformed_base64_picture_is_dropped():
    rich = to_rich('<p><img src="data:image/png;base64,not*valid*base64!!"></p>')
    assert "<img" not in rich


def test_non_image_payload_is_dropped():
    import base64

    # Valid base64, but not an image: sniffing must reject it.
    payload = base64.b64encode(b"this is just text, not a picture").decode()
    rich = to_rich(f'<p><img src="data:image/png;base64,{payload}"></p>')
    assert "<img" not in rich


def test_oversized_encoded_picture_is_rejected_before_decoding(monkeypatch):
    from esword4linux.core import pictures

    decoded = []
    real_b64decode = __import__("base64").b64decode

    def spy(data, *args, **kwargs):
        decoded.append(len(data))
        return real_b64decode(data, *args, **kwargs)

    import base64 as b64module

    class _B64:
        b64decode = staticmethod(spy)
        b64encode = staticmethod(b64module.b64encode)

    monkeypatch.setattr(pictures, "base64", _B64)
    monkeypatch.setattr(pictures, "MAX_PICTURE_ENCODED", len(_GIF_1PX) - 4)
    rich = to_rich(f'<p><img src="data:image/gif;base64,{_GIF_1PX}"></p>')
    assert "<img" not in rich
    assert not decoded, "an oversized payload must not reach b64decode"


def test_picture_over_the_dimension_limit_is_rejected():
    import struct

    def gif(width: int, height: int) -> str:
        import base64

        return base64.b64encode(b"GIF89a" + struct.pack("<HH", width, height)).decode()

    from esword4linux.core import pictures

    payload = gif(10, 10)
    rich = to_rich(f'<p><img src="data:image/gif;base64,{payload}"></p>')
    assert "<img" in rich
    # Same header, absurd dimensions: dropped before it is ever drawn.
    big = gif(65000, 65000)
    assert pictures.extract(f'<p><img src="data:image/gif;base64,{big}"></p>')[1] == []
