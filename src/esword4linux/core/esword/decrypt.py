"""SQLitePlus decryption with the optional native Twofish backend.

`core/esword/sqliteplus.py` is vendored and must stay byte-identical for
`make drift`, so the backend is chosen here instead of editing it:

- the native path decrypts the ECB blocks through libgcrypt (see
  `native_crypto.py` and ADR 0006) and then interprets the header and the
  zlib stream with the vendored helpers, so both paths agree by construction;
- without libgcrypt everything goes through the vendored `decrypt_payload`.

This module is what the reader and the indexer call; `sqliteplus` remains
importable as before for tests and for the vendored self-test.
"""

from __future__ import annotations

from .native_crypto import available, decrypt_blocks
from .sqliteplus import (
    DEFAULT_SQLITEPLUS_KEY,
    SQLitePlusError,
    _decompress_sqliteplus,
    decrypt_payload as _vendored_decrypt_payload,
)

__all__ = ["DEFAULT_SQLITEPLUS_KEY", "SQLitePlusError", "decrypt_payload"]


def decrypt_payload(blob: bytes, crypt_key: str | bytes = DEFAULT_SQLITEPLUS_KEY) -> bytes:
    """Decrypt a SQLitePlus blob and return the inflated payload.

    Same contract as the vendored `sqliteplus.decrypt_payload`: raises
    `SQLitePlusError` for a bad header, a wrong key or a broken zlib stream.
    """
    if not blob:
        raise SQLitePlusError("blob vacío: no hay datos que descifrar")
    if not available():
        return _vendored_decrypt_payload(blob, crypt_key)
    decrypted = decrypt_blocks(bytes(blob), crypt_key)
    return _decompress_sqliteplus(decrypted)
