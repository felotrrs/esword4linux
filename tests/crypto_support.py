"""Synthetic encrypted modules and SQLitePlus payloads for PR5-A tests."""

from __future__ import annotations

import base64
import sqlite3
import struct
import zlib
from pathlib import Path

from esword4linux.core.esword.sqliteplus import DEFAULT_SQLITEPLUS_KEY, _derive_key
from esword4linux.core.esword.twofish import Twofish128

KEY = DEFAULT_SQLITEPLUS_KEY

#: A real 4x3 PNG (same harmless control used by the QA fixtures).
PNG_4X3 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAQAAAADCAIAAAA7ljmRAAAACXBIWXMAAA9hAAAPYQGoP6dp"
    "AAAAGUlEQVQIHWPUiFqgwcAAQSwMDI8YYACFAwBWfgNoDYDJDwAAAABJRU5ErkJggg=="
)


def wrap_sqliteplus(plain: bytes, key: str | bytes = KEY) -> bytes:
    """Return a valid SQLitePlus blob for *plain*."""
    raw = bytes(plain)
    compressed = zlib.compress(raw)
    compressed_size = len(compressed) + 4
    if compressed_size > 0xFFFFFF:
        raise ValueError("fixture exceeds the SQLitePlus u24 size field")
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


def wrap_uncompressed(text: str, key: str | bytes = KEY) -> bytes:
    """Encrypt a `.mapx` legend: 5-byte header + UTF-16LE, no zlib."""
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


def _details(conn: sqlite3.Connection, title: str, *, graphics: int | None = None) -> None:
    if graphics is None:
        conn.execute(
            "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, "
            "Information TEXT, Version INT)"
        )
        conn.execute(
            "INSERT INTO Details VALUES(?,?,?,?)",
            (title, "SYN", "synthetic PR5-A fixture", 1),
        )
    else:
        conn.execute(
            "CREATE TABLE Details(Title TEXT, Abbreviation TEXT, "
            "Information TEXT, Version INT, Graphics BOOL)"
        )
        conn.execute(
            "INSERT INTO Details VALUES(?,?,?,?,?)",
            (title, "SYN", "synthetic PR5-A fixture", 1, graphics),
        )


def _license(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE sqliteplus_license(Name TEXT)")
    conn.execute("INSERT INTO sqliteplus_license VALUES('e-Sword')")


def make_bible(path: Path, count: int = 5, encrypted: bool = True) -> Path:
    conn = sqlite3.connect(path)
    try:
        _details(conn, "Synthetic Bible")
        kind = "BLOB" if encrypted else "TEXT"
        conn.execute(f"CREATE TABLE Bible(Book INT, Chapter INT, Verse INT, Scripture {kind})")
        if encrypted:
            _license(conn)
        for verse in range(1, count + 1):
            text = f"<p>Génesis 1:{verse} — synthetic verse {verse}.</p>"
            value = wrap_sqliteplus(text.encode()) if encrypted else text
            conn.execute("INSERT INTO Bible VALUES(?,?,?,?)", (1, 1, verse, value))
        conn.commit()
    finally:
        conn.close()
    return path


def make_commentary(path: Path, encrypted: bool = True) -> Path:
    conn = sqlite3.connect(path)
    try:
        _details(conn, "Synthetic Commentary")
        kind = "BLOB" if encrypted else "TEXT"
        conn.execute(
            "CREATE TABLE VerseCommentary(Book INT, Chapter INT, Verse INT, "
            f"Comments {kind})"
        )
        if encrypted:
            _license(conn)
        for verse in (1, 2, 3):
            text = f"<p>Commentary on verse {verse}.</p>"
            value = wrap_sqliteplus(text.encode()) if encrypted else text
            conn.execute("INSERT INTO VerseCommentary VALUES(?,?,?,?)", (1, 1, verse, value))
        conn.commit()
    finally:
        conn.close()
    return path


def make_dictionary(path: Path, encrypted: bool = True) -> Path:
    conn = sqlite3.connect(path)
    try:
        _details(conn, "Synthetic Dictionary")
        kind = "BLOB" if encrypted else "TEXT"
        conn.execute(f"CREATE TABLE Dictionary(Topic NVARCHAR(100), Definition {kind})")
        if encrypted:
            _license(conn)
        for topic in ("Alpha", "Beta", "Gamma"):
            text = f"<p>Definition of {topic}.</p>"
            value = wrap_sqliteplus(text.encode()) if encrypted else text
            conn.execute("INSERT INTO Dictionary VALUES(?,?)", (topic, value))
        conn.commit()
    finally:
        conn.close()
    return path


def make_reference(path: Path, encrypted: bool = True, payload: bytes | None = None) -> Path:
    conn = sqlite3.connect(path)
    try:
        _details(conn, "Synthetic Book")
        kind = "BLOB" if encrypted else "TEXT"
        conn.execute(f"CREATE TABLE Reference(Chapter NVARCHAR(100), Content {kind})")
        if encrypted:
            _license(conn)
        body = payload or b"<p>Book chapter one.</p>"
        value = wrap_sqliteplus(body) if encrypted else body.decode("utf-8", "replace")
        conn.execute("INSERT INTO Reference VALUES(?,?)", ("Chapter 1", value))
        conn.commit()
    finally:
        conn.close()
    return path


def make_atlas(path: Path, encrypted: bool = True) -> Path:
    conn = sqlite3.connect(path)
    try:
        _details(conn, "Synthetic Atlas", graphics=1)
        kind = "BLOB" if encrypted else "TEXT"
        conn.execute(f"CREATE TABLE Reference(Chapter NVARCHAR(100), Content {kind})")
        if encrypted:
            _license(conn)
        payload = base64.b64encode(PNG_4X3).decode("ascii")
        body = f'<p><img src="data:image/png;base64,{payload}"></p>'
        value = wrap_sqliteplus(body.encode()) if encrypted else body
        conn.execute("INSERT INTO Reference VALUES(?,?)", ("Map 1", value))
        conn.commit()
    finally:
        conn.close()
    return path


def raise_crypto_backend_error(_args):
    """Picklable worker that raises the real dispatcher exception."""
    from esword4linux.core.esword.decrypt import CryptoBackendError

    raise CryptoBackendError(
        "operation_failed", "required", "synthetic worker failure"
    )


def raise_programming_error(_args):
    """Picklable worker with a programming bug (must never be retried)."""
    raise TypeError("synthetic worker programming error")


def _worker_only_error(args, error: BaseException):
    import os
    from esword4linux.core.esword.decrypt import backend_report

    if os.getpid() != int(os.environ["ESWORD_TEST_PARENT_PID"]):
        raise error
    blobs, _key = args
    return ([""] * len(blobs), backend_report())


def raise_os_error_in_child(args):
    """Worker OSError that the parent would survive sequentially."""
    _worker_only_error(args, OSError("synthetic worker OSError"))


def raise_eof_error_in_child(args):
    """Worker EOFError that the parent would survive sequentially."""
    _worker_only_error(args, EOFError("synthetic worker EOFError"))


def make_map(path: Path) -> Path:
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE Details(Description TEXT, Abbreviation TEXT, "
            "Comments TEXT, Version INT)"
        )
        conn.execute(
            "INSERT INTO Details VALUES(?,?,?,?)",
            ("Synthetic Maps", "SYN", "synthetic PR5-A fixture", 1),
        )
        conn.execute("CREATE TABLE Graphics(Title TEXT, Details BLOB, Picture BLOB)")
        legend = wrap_uncompressed("Synthetic map legend")
        conn.execute("INSERT INTO Graphics VALUES(?,?,?)", ("Map 1", legend, PNG_4X3))
        conn.commit()
    finally:
        conn.close()
    return path
