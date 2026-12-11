"""Deterministic SQLitePlus writer for synthetic QA modules.

The application only reads modules; there is no production writer. This helper
keeps QA generation in the documented on-disk format:

    9-byte header + zlib stream, zero-padded to a 16-byte boundary, encrypted
    with Twofish-128-ECB and the default SQLitePlus key.

It deliberately does not import or modify `core.esword.sqliteplus` beyond the
vendored key derivation and cipher classes.
"""

from __future__ import annotations

import struct
import zlib

from esword4linux.core.esword.sqliteplus import DEFAULT_SQLITEPLUS_KEY, _derive_key
from esword4linux.core.esword.twofish import Twofish128

#: A deliberately different 16-byte key for the wrong-key QA case.
WRONG_KEY = b"QA-wrong-key-001"


def wrap_sqliteplus(plain: bytes, key: str | bytes = DEFAULT_SQLITEPLUS_KEY) -> bytes:
    """Return a valid SQLitePlus blob for *plain* using *key*."""
    raw = bytes(plain)
    compressed = zlib.compress(raw)
    compressed_size = len(compressed) + 4  # zlib bytes + expectedSize field
    if compressed_size > 0xFFFFFF:
        raise ValueError("QA fixture exceeds the SQLitePlus u24 size field")

    body = bytearray(9) + compressed
    body[4] = 0x1F
    body[5:9] = struct.pack("<I", len(raw))
    body[1:4] = compressed_size.to_bytes(3, "little")
    body += bytes((-len(body)) % 16)

    tf = Twofish128(_derive_key(key))
    return b"".join(
        tf.encrypt_block(bytes(body[offset:offset + 16]))
        for offset in range(0, len(body), 16)
    )


def wrap_uncompressed(text: str, key: str | bytes = DEFAULT_SQLITEPLUS_KEY) -> bytes:
    """Encrypt an uncompressed `.mapx` legend (5-byte header + UTF-16LE)."""
    payload = text.encode("utf-16le")
    body = bytearray(5) + payload
    body[4] = 0x1F
    body[1:4] = len(payload).to_bytes(3, "little")
    body += bytes((-len(body)) % 16)
    tf = Twofish128(_derive_key(key))
    return b"".join(
        tf.encrypt_block(bytes(body[offset:offset + 16]))
        for offset in range(0, len(body), 16)
    )


def truncated(blob: bytes, blocks: int = 1) -> bytes:
    """Remove *blocks* complete ciphertext blocks from the end."""
    cut = max(1, blocks) * 16
    if len(blob) <= cut:
        raise ValueError("cannot truncate a QA fixture below one block")
    return blob[:-cut]
