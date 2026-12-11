# Native crypto backend selector (PR5-A/PR5-B)

The encrypted-module reader and the multi-process indexer use the optional
libgcrypt Twofish-128-ECB engine automatically when it is available. The
vendored pure-Python implementation remains the reference and the emergency
fallback.

## Modes

```text
ESWORD4LINUX_NATIVE_CRYPTO=off|auto|required
```

| Mode | Behaviour |
|---|---|
| `auto` (default) | Native when the compatibility probe passes. A missing/incompatible library, an initialisation failure or a native-operation failure falls back to Python with a counter. Content errors do not fall back. No user configuration is required. |
| `required` | Native only on every migrated production route. A missing/failing backend raises a controlled error; there is no silent fallback. |
| `off` | Vendored Python only. libgcrypt is never initialised. This is the technical diagnostic/recovery mode and the immediate rollback. |

The value is read once per process. Switching backends requires starting a new
process; there is no dynamic switch during an active operation. An undefined
value means `auto`; unknown or empty values also resolve to `auto` with a
warning, so a misconfiguration cannot silently disable the native backend.

## What is migrated

All production cryptographic routes use the dispatcher:

- `EswordModule._decode()` — full content columns through
  `decrypt_payload()`;
- `Indexer._decrypt_chunk()` — encrypted Bibles in the real
  `ProcessPoolExecutor` workers;
- `EswordModule._picture_text_prefix()` — the bounded atlas header/prefix
  probe through `decrypt_blocks()` (PR5-B01);
- `_decode_uncompressed_sqliteplus()` — the uncompressed `.mapx` legend
  through `decrypt_blocks()` (PR5-B02).

The dispatcher only centralizes the **block engine**. Each route keeps its
own format logic:

- `decrypt_payload()` interprets the SQLitePlus header and zlib stream;
- the atlas prefix decrypts only the ciphertext needed for its existing
  256 KiB/4 MiB scan budgets and never inflates the whole entry;
- the legend route interprets the existing 5-byte uncompressed header and
  UTF-16LE payload without adding zlib.

No production consumer imports libgcrypt, `native_crypto` or `Twofish128`
directly. `required` now covers every migrated route; `intentional_python`
remains available in diagnostics for a future, explicitly documented
exception, but is empty for the normal PR5-B routes.

## Safety properties

- The native engine is accepted only after the official pre-certification
  vector and a cross-check against `twofish.py`, with a 16-byte block length.
- Handles are per thread, per key and per PID. A handle inherited through
  `fork()` is discarded by the child, never reused.
- Native handles in a worker thread are released when the thread ends.
- SQLitePlus Twofish-ECB has no authentication. Neither backend provides
  integrity or authenticity guarantees; a wrong key is detected by the
  existing header/zlib checks only.
- Image limits, MIME/signature/dimension validation, early rejection and
  worker shutdown are unchanged.

Concurrency hardening (PR5-B):

- after `fork()`, the child replaces the policy, probe, initialisation and
  statistics locks; a lock held by a parent thread that no longer exists
  cannot block it;
- the library-load publication flag is set only after a complete success or
  failure state is stored, so a concurrent consumer never sees a
  half-initialised library;
- `CryptoBackendError` is picklable across the real `ProcessPoolExecutor` and
  preserves `reason`, `policy` and `detail`; it is not retried as a pool
  infrastructure failure.

## Diagnostics

No telemetry is sent anywhere. Counters are lightweight and process-local.

```bash
ESWORD4LINUX_NATIVE_CRYPTO=auto .venv/bin/python tools/crypto_diagnose.py
ESWORD4LINUX_NATIVE_CRYPTO=required .venv/bin/python tools/crypto_diagnose.py
```

`backend_report()` (and `Indexer.last_decrypt_report` for pool workers) reports:

- policy requested/effective and probe status;
- native operations, Python operations and intentional Python routes;
- per-route counters (`full`, `index`, `atlas_prefix`, `mapx_legend`) with
  the backend actually used;
- fallback reasons (`missing`, `load_failed`, `init_failed`, `incompatible`,
  `operation_failed`, `degraded`);
- required-mode failures per route;
- worker PIDs and per-process counters.

It never records keys, payloads, decrypted text, module names or private
paths. `tools/bench_crypto.py` uses synthetic modules only.

## Manual comparison (isolated profile/cache)

Never compare against the real profile or cache directly. Copy them first:

```bash
cd /mnt/StorageC/esword4linux-pr1-pr2-pr3-pr4-pr5-final
mkdir -p /tmp/esw-pr5a/config
cp -a ~/.config/esword4linux /tmp/esw-pr5a/config/esword4linux
for mode in off auto required; do
  mkdir -p /tmp/esw-pr5a/cache-$mode
  cp -a ~/.cache/esword4linux/. /tmp/esw-pr5a/cache-$mode/ 2>/dev/null || true
done
```

Then launch one mode at a time:

```bash
ESWORD4LINUX_NATIVE_CRYPTO=off \
  XDG_CONFIG_HOME=/tmp/esw-pr5a/config \
  XDG_CACHE_HOME=/tmp/esw-pr5a/cache-off ./run.sh

ESWORD4LINUX_NATIVE_CRYPTO=auto \
  XDG_CONFIG_HOME=/tmp/esw-pr5a/config \
  XDG_CACHE_HOME=/tmp/esw-pr5a/cache-auto ./run.sh

ESWORD4LINUX_NATIVE_CRYPTO=required \
  XDG_CONFIG_HOME=/tmp/esw-pr5a/config \
  XDG_CACHE_HOME=/tmp/esw-pr5a/cache-required ./run.sh
```

Use separate caches so the comparison does not reuse an index built by another
backend. In `required`, opening an encrypted module on a machine without
libgcrypt must show the controlled backend message, not crash or go blank.

Startup evidence:

```bash
XDG_CONFIG_HOME=/tmp/esw-pr5a/config \
XDG_CACHE_HOME=/tmp/esw-pr5a/cache-auto \
.venv/bin/python tools/startup_diagnose.py \
  --cache-dir /tmp/esw-pr5a/cache-auto --out /tmp/esw-pr5a/startup-auto.json
```

The JSON now contains a `crypto` section. Do not share the real profile/cache
paths or module names.

## Rollback

```bash
ESWORD4LINUX_NATIVE_CRYPTO=off ./run.sh
```

This restores the original Python behaviour on the selectable routes without
reverting files, commits, modules or indexes. It takes effect in a new
process; no operation is switched mid-flight.

## Distribution compatibility

- The `.deb` declares `libgcrypt20`; on supported Debian/Ubuntu derivatives the
  `required` mode is expected to find it.
- On distributions or non-Debian formats where libgcrypt is absent, `off` and
  `auto` work; `required` fails explicitly.
- The dependency policy and packaging were not changed in PR5-A/PR5-B. No
  package was built or published.

## Known limitations

- The atlas prefix and legend routes still perform their own bounded-format
  logic and zlib/UTF-16 interpretation; only the block engine is shared.
- Search with an existing index and plain-module reads do not benefit from the
  block engine.
- REG-05 real-library measurements remain pending; the synthetic benchmark and
  the manual procedure above are the PR5 evidence.
- Per-module indexing cancellation is pre-existing technical debt, not changed
  here. Pool failure recovery is covered; it is not a new cancellation API.
- SQLitePlus Twofish-ECB remains an unauthenticated legacy format; the native
  backend does not add integrity or authenticity.
