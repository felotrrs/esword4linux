"""Bounded validation of pictures on the atlas and generic library paths.

The fixtures are generated in the test; they exercise the same validation the
reader applies to a real `.refx`/`.mapx` picture without depending on a corpus.
"""

from __future__ import annotations

import base64
import os
import sqlite3
import struct

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from esword4linux.core import images, pictures
from esword4linux.core.esword.module import EswordModule, _decode_data_picture

GIF_1PX = base64.b64decode(
    "R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
)


def _gif(width: int, height: int) -> bytes:
    return b"GIF89a" + struct.pack("<HH", width, height)


def _bmp(width: int = 8, height: int = 6) -> bytes:
    data = bytearray(54)
    data[0:2] = b"BM"
    data[2:6] = (54).to_bytes(4, "little")
    data[10:14] = (54).to_bytes(4, "little")
    data[14:18] = (40).to_bytes(4, "little")
    data[18:22] = width.to_bytes(4, "little", signed=True)
    data[22:26] = height.to_bytes(4, "little", signed=True)
    data[26:28] = (1).to_bytes(2, "little")
    data[28:30] = (24).to_bytes(2, "little")
    return bytes(data)


def _png(width: int, height: int) -> bytes:
    data = bytearray(29)
    data[0:8] = images.PNG_SIGNATURE
    data[8:12] = struct.pack(">I", 13)
    data[12:16] = b"IHDR"
    data[16:24] = struct.pack(">II", width, height)
    return bytes(data)


def _jpeg(width: int, height: int) -> bytes:
    payload = b"\x08" + struct.pack(">HH", height, width) + b"\x00" * 10
    return (
        b"\xff\xd8\xff\xc2" + struct.pack(">H", len(payload) + 2) + payload
    )


def _webp_vp8x(width: int, height: int) -> bytes:
    payload = (
        b"\x00" * 4
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )
    body = b"WEBP" + b"VP8X" + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _data_uri(data: bytes, declared: str = "gif") -> str:
    return f"data:image/{declared};base64,{base64.b64encode(data).decode()}"


def test_header_readers_cover_the_supported_formats():
    assert images.sniff_mime(_png(10, 20)) == "image/png"
    assert images.image_size(_png(10, 20)) == (10, 20)
    assert images.sniff_mime(_jpeg(30, 40)) == "image/jpeg"
    assert images.image_size(_jpeg(30, 40)) == (30, 40)
    assert images.sniff_mime(_gif(50, 60)) == "image/gif"
    assert images.image_size(_gif(50, 60)) == (50, 60)
    assert images.sniff_mime(_bmp(70, 80)) == "image/bmp"
    assert images.image_size(_bmp(70, 80)) == (70, 80)
    assert images.sniff_mime(_webp_vp8x(90, 100)) == "image/webp"
    assert images.image_size(_webp_vp8x(90, 100)) == (90, 100)


def test_valid_picture_is_accepted_with_its_signature():
    picture = pictures.decode_picture_payload(
        base64.b64encode(GIF_1PX).decode(), declared_mime="image/gif"
    )
    assert picture is not None
    assert picture.data == GIF_1PX
    assert picture.mime == "image/gif"
    assert (picture.width, picture.height) == (1, 1)


def test_wrapped_base64_is_still_accepted():
    encoded = base64.b64encode(GIF_1PX).decode()
    wrapped = "\n".join(encoded[i:i + 4] for i in range(0, len(encoded), 4))
    picture = pictures.decode_picture_payload(wrapped)
    assert picture is not None
    assert picture.data == GIF_1PX


def test_declared_mime_does_not_override_the_signature():
    picture = pictures.decode_picture_payload(
        base64.b64encode(_bmp()).decode(), declared_mime="image/png"
    )
    assert picture is not None
    assert picture.mime == "image/bmp"


def test_invalid_base64_is_rejected():
    assert pictures.decode_picture_payload("not*base64!!") is None
    assert pictures.decode_picture_payload("AAAA===") is None
    assert pictures.decode_picture_payload("") is None


def test_non_image_payload_is_rejected():
    payload = base64.b64encode(b"this is not an image").decode()
    assert pictures.decode_picture_payload(payload) is None


def test_unsupported_declared_mime_is_rejected_before_decoding(monkeypatch):
    called = []
    original = pictures.base64.b64decode

    def spy(*args, **kwargs):
        called.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(pictures.base64, "b64decode", spy)
    payload = base64.b64encode(GIF_1PX).decode()
    assert pictures.decode_picture_payload(
        payload, declared_mime="image/svg+xml"
    ) is None
    assert called == []


def test_encoded_limit_is_checked_before_decoding(monkeypatch):
    called = []
    original = pictures.base64.b64decode

    def spy(*args, **kwargs):
        called.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(pictures.base64, "b64decode", spy)
    monkeypatch.setattr(pictures, "MAX_PICTURE_ENCODED", 4)
    payload = base64.b64encode(GIF_1PX).decode()
    assert pictures.decode_picture_payload(payload) is None
    assert called == []


def test_estimated_decoded_limit_is_checked_before_decoding(monkeypatch):
    called = []
    original = pictures.base64.b64decode

    def spy(*args, **kwargs):
        called.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(pictures.base64, "b64decode", spy)
    monkeypatch.setattr(pictures, "MAX_PICTURE_BYTES", 10)
    payload = base64.b64encode(GIF_1PX).decode()
    assert pictures.decode_picture_payload(payload) is None
    assert called == []


def test_pixel_limit_is_checked_from_the_header():
    accepted = _gif(8000, 5000)
    rejected = _gif(8000, 5001)
    assert pictures.validate_picture_bytes(accepted) is not None
    assert pictures.validate_picture_bytes(rejected) is None


def test_invalid_dimensions_and_truncated_headers_are_rejected():
    assert pictures.validate_picture_bytes(_gif(0, 10)) is None
    assert pictures.validate_picture_bytes(_gif(10, 0)) is None
    assert pictures.validate_picture_bytes(b"\x89PNG\r\n\x1a\n") is None
    assert pictures.validate_picture_bytes(b"\xff\xd8\xff\xe0\x00\x02") is None
    assert pictures.validate_picture_bytes(_bmp(0, 0)) is None


def test_unknown_signature_and_non_webp_riff_are_rejected():
    assert images.sniff_mime(b"not an image") == ""
    assert images.sniff_mime(b"RIFF\x00\x00\x00\x00WAVE") == ""
    assert pictures.validate_picture_bytes(b"RIFF\x00\x00\x00\x00WAVE") is None


def test_over_pixel_payload_is_rejected_before_the_full_decode(monkeypatch):
    """A large payload with absurd dimensions must not be decoded in full."""
    from esword4linux.core import pictures

    huge = _gif(8000, 5001) + b"\x00" * (2 * 1024 * 1024)
    payload = base64.b64encode(huge).decode()
    calls = []
    original = pictures.base64.b64decode

    def spy(data, *args, **kwargs):
        calls.append(len(data))
        return original(data, *args, **kwargs)

    monkeypatch.setattr(pictures.base64, "b64decode", spy)
    assert pictures.decode_picture_payload(payload, declared_mime="image/gif") is None
    assert calls, "the bounded header probe should still decode a prefix"
    assert max(calls) <= pictures._HEADER_PROBE_CHARS


def test_large_over_pixel_atlas_entry_skips_the_full_decrypt(tmp_path, monkeypatch):
    """The atlas BLOB path probes the header before decrypting the whole entry."""
    import esword4linux.core.esword.module as module
    from qa.sqliteplus import wrap_sqliteplus

    path = tmp_path / "big_atlas.refx"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, Information TEXT, "
        "Version INT, Graphics BOOL);"
        "INSERT INTO Details VALUES('Big','B','t',1,1);"
        "CREATE TABLE Reference(Chapter TEXT, Content BLOB);"
    )
    filler = bytes((index * 37 + 11) % 256 for index in range(4096))
    payload = base64.b64encode(_gif(8000, 5001) + filler).decode()
    text = f'<p><img src="data:image/gif;base64,{payload}"></p>'
    conn.execute(
        "INSERT INTO Reference VALUES('Map', ?)",
        (wrap_sqliteplus(text.encode("utf-8")),),
    )
    conn.commit()
    conn.close()

    decodes = []
    original = module.EswordModule._decode

    def spy(self, *args, **kwargs):
        decodes.append(args)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(module, "_PICTURE_HEADER_PROBE_INPUT", 512)
    monkeypatch.setattr(module.EswordModule, "_decode", spy)
    with module.EswordModule(path) as mod:
        assert mod.entry_picture("Map", full=True) == b""
    assert decodes == [], "the full decryption must not run for a rejected header"


def test_decode_data_picture_applies_the_same_limits(monkeypatch):
    assert _decode_data_picture(f'<img src="{_data_uri(GIF_1PX)}">') == GIF_1PX
    assert _decode_data_picture(
        '<img src="data:image/gif;base64,!!!!">'
    ) == b""
    assert _decode_data_picture(
        f'<img src="{_data_uri(_gif(8000, 5001))}">'
    ) == b""
    assert _decode_data_picture(
        f'<img src="{_data_uri(GIF_1PX, declared="svg+xml")}">'
    ) == b""

    called = []
    original = pictures.base64.b64decode

    def spy(*args, **kwargs):
        called.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(pictures.base64, "b64decode", spy)
    monkeypatch.setattr(pictures, "MAX_PICTURE_ENCODED", 4)
    assert _decode_data_picture(f'<img src="{_data_uri(GIF_1PX)}">') == b""
    assert called == []


def test_embedded_picture_helper_validates_and_bounds(monkeypatch):
    from esword4linux.ui.library_view import _embedded_picture

    html = f'<p><img src="{_data_uri(GIF_1PX)}"></p>'
    assert _embedded_picture(html) == GIF_1PX
    assert _embedded_picture(
        '<p><img src="data:image/gif;base64,!!!!"></p>'
    ) == b""

    called = []
    original = pictures.base64.b64decode

    def spy(*args, **kwargs):
        called.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(pictures.base64, "b64decode", spy)
    monkeypatch.setattr(pictures, "MAX_PICTURE_ENCODED", 4)
    assert _embedded_picture(html) == b""
    assert called == []


def test_map_picture_rejects_invalid_blobs(tmp_path):
    path = tmp_path / "pictures.mapx"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE Graphics(Title TEXT, Details TEXT, Picture BLOB);"
    )
    conn.execute("INSERT INTO Graphics VALUES('Good', '', ?)", (GIF_1PX,))
    conn.execute("INSERT INTO Graphics VALUES('Bad', '', ?)", (b"not an image",))
    conn.commit()
    conn.close()

    with EswordModule(path) as mod:
        assert mod.map_picture("Good") == GIF_1PX
        assert mod.map_picture("Bad") is None


def test_worker_image_decode_validates_before_qt():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from esword4linux.ui.library_view import LibraryView

    QApplication.instance() or QApplication([])

    class FakeModule:
        def __init__(self, data: bytes):
            self.data = data

        def entry_picture(self, _ref: str, full: bool = True) -> bytes:
            return self.data

    image = LibraryView._load_picture_image(FakeModule(GIF_1PX), "Map")
    assert image is not None and image.width() == 1
    assert LibraryView._load_picture_image(FakeModule(b"not an image"), "Map") is None
    assert LibraryView._load_picture_image(
        FakeModule(_gif(8000, 5001)), "Map"
    ) is None


def test_image_viewer_rejects_invalid_bytes():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    from esword4linux.ui.image_viewer import ImageViewer

    QApplication.instance() or QApplication([])
    viewer = ImageViewer()
    assert viewer.set_image_bytes(GIF_1PX, "valid")
    assert viewer.has_image()
    assert not viewer.set_image_bytes(b"not an image", "invalid")
