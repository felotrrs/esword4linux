"""Header readers for embedded pictures (no Qt, no decoding).

`core/` must not import PySide6 (docs/ARCHITECTURE.md), and the picture
limit has to be applied *before* a payload is decoded, so the dimensions come
from the few bytes each format declares up front. Only the first bytes of the
payload are needed, which also means the caller does not have to keep a
whole picture in memory to size it.
"""

from __future__ import annotations

import struct

ALLOWED_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/bmp", "image/webp"})


def sniff_mime(data: bytes) -> str:
    """MIME type from the magic bytes, or "" when it is not a known image."""
    signatures = (
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"GIF87a", "image/gif"),
        (b"GIF89a", "image/gif"),
        (b"BM", "image/bmp"),
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"RIFF", "image/webp"),
    )
    for prefix, mime in signatures:
        if data.startswith(prefix):
            return mime
    return ""


def image_size(data: bytes) -> tuple[int, int]:
    """(width, height) declared by the header, or (0, 0) when unknown.

    Never decodes: a bogus header yields zeros, the caller then drops the
    picture instead of trusting it.
    """
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
            width, height = struct.unpack(">II", data[16:24])
            return int(width), int(height)
        if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
            width, height = struct.unpack("<HH", data[6:10])
            return int(width), int(height)
        if data.startswith(b"BM") and len(data) >= 26:
            width, height = struct.unpack("<ii", data[18:26])
            return int(width), abs(int(height))
        if data.startswith(b"RIFF") and data[8:12] == b"WEBP" and len(data) >= 30:
            chunk = data[12:16]
            if chunk == b"VP8 " and len(data) >= 30:
                width, height = struct.unpack("<HH", data[26:30])
                return int(width) & 0x3FFF, int(height) & 0x3FFF
            if chunk == b"VP8L" and len(data) >= 25:
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if chunk == b"VP8X" and len(data) >= 30:
                width = int.from_bytes(data[24:27], "little") + 1
                height = int.from_bytes(data[27:30], "little") + 1
                return width, height
        if data.startswith(b"\xff\xd8"):
            return _jpeg_size(data)
    except struct.error:
        return 0, 0
    return 0, 0


def _jpeg_size(data: bytes) -> tuple[int, int]:
    i = 2
    length = len(data)
    while i + 9 < length:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return int(width), int(height)
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        segment = struct.unpack(">H", data[i + 2:i + 4])[0]
        i += 2 + segment
    return 0, 0
