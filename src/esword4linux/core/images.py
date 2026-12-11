"""Header readers for embedded pictures (no Qt, no decoding).

`core/` must not import PySide6 (docs/ARCHITECTURE.md), and the picture
limit has to be applied *before* a payload is decoded, so the dimensions come
from the few bytes each format declares up front. Only the first bytes of the
payload are needed, which also means the caller does not have to keep a
whole picture in memory to size it.

The strict header parsing follows the Phase 1 bounded-image work in this same
repository; the public API (`sniff_mime`, `image_size`) stays unchanged so the
consolidated reader and its tests keep working.
"""

from __future__ import annotations

import struct

ALLOWED_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/bmp", "image/webp"})
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
GIF_SIGNATURES = (b"GIF87a", b"GIF89a")
#: A JPEG may carry large application segments before its SOF marker.  Cap the
#: header scan so a malformed picture cannot make validation walk forever.
MAX_JPEG_HEADER_SCAN_BYTES = 1 * 1024 * 1024
_JPEG_SOF_MARKERS = frozenset(
    (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF)
)
_JPEG_STANDALONE_MARKERS = frozenset((0xD8, 0xD9, 0x01)) | frozenset(range(0xD0, 0xD8))


def sniff_mime(data: bytes) -> str:
    """MIME type from the magic bytes, or "" when it is not a known image."""
    if not data:
        return ""
    if data.startswith(PNG_SIGNATURE):
        return "image/png"
    if data.startswith(GIF_SIGNATURES):
        return "image/gif"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def image_size(data: bytes) -> tuple[int, int]:
    """(width, height) declared by the header, or (0, 0) when unknown.

    Never decodes pixels: a bogus header yields zeros, the caller then drops
    the picture instead of trusting it.
    """
    if not data:
        return 0, 0
    try:
        if data.startswith(PNG_SIGNATURE):
            size = _png_size(data)
        elif data.startswith(GIF_SIGNATURES):
            size = _gif_size(data)
        elif data.startswith(b"BM"):
            size = _bmp_size(data)
        elif len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            size = _webp_size(data)
        elif data.startswith(b"\xff\xd8\xff"):
            size = _jpeg_size(data, MAX_JPEG_HEADER_SCAN_BYTES)
        else:
            size = None
    except (IndexError, struct.error, ValueError):
        return 0, 0
    return size or (0, 0)


def _positive(width: int, height: int) -> tuple[int, int] | None:
    if width <= 0 or height <= 0:
        return None
    return int(width), int(height)


def _png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return _positive(width, height)


def _gif_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 10:
        return None
    width, height = struct.unpack("<HH", data[6:10])
    return _positive(width, height)


def _bmp_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 26:
        return None
    width, height = struct.unpack("<ii", data[18:26])
    return _positive(width, abs(int(height)))


def _webp_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 20:
        return None
    riff_size = struct.unpack("<I", data[4:8])[0]
    if riff_size + 8 > len(data):
        return None
    offset = 12
    while offset + 8 <= len(data):
        chunk = data[offset:offset + 4]
        size = struct.unpack("<I", data[offset + 4:offset + 8])[0]
        payload = offset + 8
        end = payload + size
        if end > len(data):
            return None

        if chunk == b"VP8X":
            if size < 10:
                return None
            width = int.from_bytes(data[payload + 4:payload + 7], "little") + 1
            height = int.from_bytes(data[payload + 7:payload + 10], "little") + 1
            return _positive(width, height)

        if chunk == b"VP8L":
            if size < 5 or data[payload] != 0x2F:
                return None
            bits = int.from_bytes(data[payload + 1:payload + 5], "little")
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return _positive(width, height)

        if chunk == b"VP8 ":
            if size < 10:
                return None
            width, height = struct.unpack("<HH", data[payload + 6:payload + 10])
            return _positive(width & 0x3FFF, height & 0x3FFF)

        # Metadata/unknown chunks may precede the image chunk. Skip them
        # (RIFF chunks are word-aligned).
        offset = end + (size & 1)
    return None


def _jpeg_size(data: bytes, scan_limit: int) -> tuple[int, int] | None:
    if len(data) < 4 or data[0:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 1 < len(data):
        if i > scan_limit:
            return None
        if data[i] != 0xFF:
            return None
        while i < len(data) and data[i] == 0xFF:
            i += 1
        if i >= len(data):
            return None
        marker = data[i]
        i += 1
        if marker in _JPEG_STANDALONE_MARKERS:
            if marker == 0xD9:  # EOI before SOF
                return None
            continue
        if marker == 0xDA:  # SOS before SOF
            return None
        if i + 2 > len(data):
            return None
        segment_size = struct.unpack(">H", data[i:i + 2])[0]
        if segment_size < 2:
            return None
        segment_end = i + segment_size
        if segment_end > len(data):
            return None
        if marker in _JPEG_SOF_MARKERS:
            if segment_size < 7:
                return None
            height, width = struct.unpack(">HH", data[i + 3:i + 7])
            return _positive(width, height)
        i = segment_end
    return None
