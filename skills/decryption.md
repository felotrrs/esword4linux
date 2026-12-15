# SQLitePlus decryption (Twofish-128)

## What is encrypted

Only modules that contain the `sqliteplus_license` table (also called
SQLitePlus). In a real-world library this is a **subset** of the modules; never
assume that every file is encrypted.

The rest is plain SQLite: there is nothing to decrypt and it must not be passed
through Twofish (useless cost).

## When decryption runs

Decryption is **explicit**, never automatic:

- `make encrypted` (`tools/prepare_encrypted.py`) decrypts and indexes every
  encrypted module that is not `ready` yet; it is idempotent.
- The *Index → Decrypt encrypted modules* menu action does the same from the UI.
- Reading a single displayed record decrypts only that record (lazy read).

A fresh scan stores metadata only. It never decrypts whole modules.

## Schema

```
encrypted blob
   │  Twofish-128-ECB, key "Heb_4:12" (16 bytes, zero padding)
   ▼
9-byte header
   [0]      checksum/bitfield (ignored)
   [1..3]   u24 LE compressedSize   ← 24 bits, not 16!
   [4]      magic 0x1F
   [5..8]   u32 LE expectedSize
   ▼
zlib stream (from byte 9, length compressedSize - 4)
   ▼
decrypted payload (RTF, HTML or plain text)
```

**Documented trap**: reading `compressedSize` as `u16` truncates records whose
zlib stream exceeds 64 KiB (for example, long dictionary articles) and makes
decryption of the whole module fail. Always read it as `u24`.

## Key

`DEFAULT_SQLITEPLUS_KEY = "Heb_4:12"`. It can be overridden per module
(`EswordModule(path, crypt_key=...)`) for third-party modules.

## Backend selector

```bash
ESWORD4LINUX_NATIVE_CRYPTO=auto     # default: native when available, controlled fallback
ESWORD4LINUX_NATIVE_CRYPTO=required # native only; explicit error otherwise
ESWORD4LINUX_NATIVE_CRYPTO=off      # vendored Python only (technical rollback)
```

- `auto` is the default and requires no user configuration. It falls back for
  a missing/incompatible library, an initialisation failure or a
  native-operation failure. Content errors (bad header, wrong key, broken
  zlib) are **not** backend failures and do not fall back. After three
  consecutive native-operation failures it stops retrying native in that
  process and records `fallback["degraded"]`.
- `required` never calls the Python path for a migrated route. A missing or
  failing native backend raises `CryptoBackendError`; the UI/indexer shows a
  controlled error and the application stays alive.
- `off` never initialises libgcrypt; it is the technical diagnostic/recovery
  mode and the immediate rollback.
- An undefined value means `auto`; unknown or empty values also resolve to
  `auto` with a warning.

The policy is resolved once per process. Switching backends always requires a
new process; there is no dynamic switch during an operation.

## Diagnostics

`decrypt.backend_report()` returns a privacy-safe snapshot: policy, probe
status, PIDs, native/Python operation counters, intentional Python routes and
fallback reasons. It never contains keys, payloads, decrypted text, module
names or private paths.

```bash
ESWORD4LINUX_NATIVE_CRYPTO=auto .venv/bin/python tools/crypto_diagnose.py
ESWORD4LINUX_NATIVE_CRYPTO=required .venv/bin/python tools/crypto_diagnose.py
```

The indexer stores worker reports in `Indexer.last_decrypt_report`; each
worker's report has its own PID and counters. `tools/bench_crypto.py` compares
the engines without printing content.

## Performance

Pure-Python Twofish: **~284 records/s per core**.

| Encrypted library | 1 core | Process pool |
|---|---|---|
| Large library | tens of minutes | minutes, scaled by CPU count |

That is why `src/esword4linux/core/indexer.py` uses a `ProcessPoolExecutor` for
encrypted Bibles (`_parallel_decrypt`), starting workers from a clean
interpreter (`spawn`, `forkserver` fallback; never `fork`) and falling back to
sequential processing only on pool infrastructure failures. The failure is
recorded in the report; worker crypto and programming errors propagate. The
pool is only used for large batches (see `skills/performance.md`). With a
working native backend the block cost drops by orders of magnitude on every
migrated route, including the bounded atlas
prefix and `.mapx` legends (PR5-B). The format-specific bounds and text
interpretation remain unchanged.

**On-demand reading**: displaying one verse decrypts 1 blob (~3 ms). Decrypting
in the UI thread for a single entry is fine; a whole chapter of an encrypted
module (30–40 blobs ≈ 120 ms) is not. Cache the chapter if it becomes
noticeable.

## Rules

1. **Never invent content.** If a blob does not decrypt, it is skipped and
   recorded in `mod.warnings` / `catalog.set_status(..., "failed", ...)`.
   It is never replaced with text from another source.
2. **Do not decrypt columns that are not content.** Only those in
   `CONTENT_COLUMNS` (`Scripture`, `Comments`, `Definition`, `Notes`,
   `Content`, `Devotion`, `Details`, `data`, `Reference`). A `Picture` column
   in a `.mapx` is an image: decrypting it corrupts it.
3. **The core is vendored.** `twofish.py`, `sqliteplus.py`, `rtf.py`,
   `font_codepages.py`, `legacy_translit.py` come from an upstream shared
   library. `make drift` compares hashes when
   `ESWORD4LINUX_VENDOR_ORIGIN` (or `--origin DIR`) is set; otherwise it skips
   cleanly. If you change something, document the reason in
   `docs/CHANGELOG.md`.
4. **`sqliteplus.py` only changes the import** (`from .twofish import
   Twofish128`). Any other change is drift and must be justified.
5. **The native backend is active behind an explicit selector.** `decrypt.py`
   is the canonical entry point for every production cryptographic route:
   full content reads (`EswordModule._decode`), the multi-process indexer
   (`Indexer._decrypt_chunk`), the bounded atlas prefix
   (`_picture_text_prefix`) and the uncompressed `.mapx` legend
   (`_decode_uncompressed_sqliteplus`). `native_crypto.py` decrypts with
   libgcrypt's Twofish (algorithm 10, the variant e-Sword uses; nettle ships
   the other one) through `ctypes`, after the official vector and a
   cross-check against `twofish.py`. `sqliteplus.py` itself is unchanged, so
   `make drift` keeps working. The policy is
   `ESWORD4LINUX_NATIVE_CRYPTO=off|auto|required`; the default is **auto**.

   Format interpretation stays local: `decrypt_payload()` runs the
   SQLitePlus header/zlib interpreter, while the atlas/legend routes call
   `decrypt_blocks()` and keep their own bounded-prefix or uncompressed-header
   logic. No consumer imports `native_crypto` or `Twofish128` directly.

   Handles are per thread, per key and per PID; a handle inherited through
   `fork()` is discarded by the child, never reused. Locks and the
   library-load publication flag are reset in the child (CRYPTO-01/02). See
   `docs/NATIVE-CRYPTO.md` for the selector, diagnostics and rollback.

   Route counters distinguish `full`, `index`, `atlas_prefix` and
   `mapx_legend`, plus native/Python operations, fallback and required-mode
   failures.

   Development measurements: pure Python ~0.2 MB/s; native block decrypt
   hundreds of times faster on this machine. Real functional gains depend on
   the payload; see `docs/NATIVE-CRYPTO.md`, `skills/performance.md` and the
   PR5 activation reports.

## Verify

```bash
.venv/bin/python -c "
from esword4linux.core.esword.sqliteplus import self_test
from esword4linux.core.esword.twofish import self_test as t
assert t() and self_test(); print('vectors OK')"

.venv/bin/python -c "
from esword4linux.core.esword.module import EswordModule
m = EswordModule('<MODULES_DIR>/bible.bblx')
print(m.encrypted, m.bible_verse(1, 1, 1).raw)"
```
