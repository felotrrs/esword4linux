# ADR 0006 — Optional native Twofish through libgcrypt

- Status: **active; default `auto` since v0.7.0**
- Date: 2026-12-04
- Implementation status reviewed: 2026-12-11 (PR5-A activation, PR5-B unification)
- Supersedes: nothing. Complements `docs/adr/0001-native-stack.md` (the
  vendored pure-Python core stays the reference implementation).

## Context

The vendored `core/esword/twofish.py` is pure Python: about **0.2 MB/s**, or
0.4 ms per 16-byte block. For verse-sized columns that is invisible. For a
current e-Sword picture atlas (`.refx`), where one `Reference` row holds a
2.5–4 MB SQLitePlus blob containing a map, it is the difference between a map
that opens in 40 ms and one that takes 12–20 s. Measured on Ubuntu 26.04
(AMD64): a 2400×1800 entry took **12 s** with the vendored core and **37 ms**
through libgcrypt; a whole 18-entry atlas went from **197 s** to **0.66 s**.

## Decision

1. **Optional.** The app keeps working on the vendored implementation. No
   dependency is added to `pyproject.toml`; the wheel and the source install
   install nothing new.
2. **libgcrypt at runtime, declared as a package dependency.** libgcrypt ships
   the original Twofish (algorithm 10), which matches e-Sword. nettle ships
   the NIST-submission variant and does **not** match, so it is not an option.
   `debian/control` declares `libgcrypt20` in `Depends` rather than
   `Recommends` or `Suggests`, because the difference for encrypted pictures is
   a 120× slowdown and a `Recommends` is silently skipped in many setups;
   `debian/policy` allows a hard dependency for an optional-but-strongly
   wanted feature as long as the package still works without it, which it
   does. Versions: 1.10.3 in noble (24.04), 1.12.0 in resolute (26.04).
3. **Verified before use.** A backend is used only after the official
   pre-certification vector and a cross-check against the vendored
   implementation pass; a library with the other Twofish variant is rejected
   instead of producing garbage.
4. **Thread-safe by construction.** libgcrypt is initialised lazily once under
   a process-wide lock; the cipher handle is per thread, per key and per PID
   (`threading.local`), because the `decrypt.py` dispatcher runs both in
   `Worker` threads and in `ProcessPoolExecutor` workers, and a libgcrypt
   context must not be shared between them or inherited through `fork()`.
5. **Outside the vendored files.** The backend lives in
   `core/esword/native_crypto.py`. `sqliteplus.py` itself is untouched, so
   `make drift` keeps detecting changes to the vendored core exactly as
   before; the native path is selected only by `core/esword/decrypt.py`, not
   by editing the port.
6. **Explicit, process-wide selector with `auto` by default.**
   `ESWORD4LINUX_NATIVE_CRYPTO` accepts `off`, `auto` or `required`; an
   undefined value means `auto`, and unknown/empty values also resolve to
   `auto` with a warning. `auto` uses native when the probe passes and falls
   back to Python for missing/incompatible/initialisation or operation
   failures, with counters. `off` never initialises libgcrypt and is the
   technical rollback. `required` never falls back and reports a controlled
   `CryptoBackendError`. The policy is resolved once per process; there is no
   dynamic switch during an operation.
7. **Fork safety.** Handles are per thread, per key and per owning PID. A
   child process discards the inherited handle mapping and reprobes; it never
   reuses a parent handle as if it belonged to the child. `ProcessPoolExecutor`
   and the existing worker-thread architecture are unchanged.

## Activation status (2026-12-11, PR5-A/PR5-B)

All production cryptographic routes now call `core/esword/decrypt.py`:

- `EswordModule._decode` uses `decrypt_payload()` for full content columns.
- `Indexer._decrypt_chunk` uses `decrypt_payload(route="index")` inside each
  process-pool worker and returns a privacy-safe backend report per worker.
- PR5-B01: the bounded atlas prefix (`_picture_text_prefix`) calls
  `decrypt_blocks(route="atlas_prefix")`; it still decrypts only the
  ciphertext required by the existing scan budget and never inflates the
  whole entry.
- PR5-B02: the uncompressed `.mapx` legend
  (`_decode_uncompressed_sqliteplus`) calls
  `decrypt_blocks(route="mapx_legend")`; its 5-byte header and UTF-16LE
  interpretation remain local and no zlib is introduced.

The dispatcher centralizes only block-engine selection, fallback and
diagnostics. Format interpretation remains separated per route. `required`
now covers all four migrated routes; `intentional_python` is empty for the
normal PR5-B paths.

Concurrency hardening in PR5-B:

- CRYPTO-01: the child resets its process-wide locks after `fork()`; a lock
  held by a parent thread that no longer exists cannot block the child.
- CRYPTO-02: `_load_library()` publishes `_load_finished` only after the
  complete success or failure state is stored; consumers cannot observe a
  half-initialised library.
- CRYPTO-03: `CryptoBackendError` defines `__reduce__`, so a real
  `ProcessPoolExecutor` worker preserves `reason`, `policy` and `detail`; it
  is not retried as pool infrastructure.

The backend self-check requires the official vector, the Python cross-check,
a 16-byte block length and a compatible libgcrypt version. libgcrypt 1.10.3
exposes no `gcry_cipher_test_algo` symbol; the probe uses the supported
`gcry_cipher_open`/`gcry_cipher_get_algo_blklen`/vector path instead.
`debian/control` keeps `libgcrypt20` as a hard dependency. The code still
works without it in `off`/`auto`; `required` fails explicitly. The packaging
policy was not changed.

The speed figures above are development measurements, not a claim that every
application path improves. PR5-B removes the previous Python probe cost from
atlas prefix/full and `.mapx` legends; see the PR5-B report and
`docs/NATIVE-CRYPTO.md`.

## Consequences

- Encrypted atlases and large encrypted articles are fast on systems with
  libgcrypt; elsewhere they stay correct, only slower.
- A new C dependency enters the `.deb` (LGPL-2.1+, dynamic linking only, no
  code vendored), which must be listed in `debian/copyright` and in the
  runtime manifest.
- The fallback path remains the one tested by `test_decrypt.py`; the native
  path is tested for equivalence, including concurrent use.

## Alternatives considered

- **Bundle a C Twofish** (MIT, small): no new system dependency, but a
  compiled extension has to be built per platform in the `.deb`, the PPA and
  the source package, and the project has no C build step today.
- **nettle**: present everywhere, but implements the other Twofish variant;
  unusable without the original S-boxes.
- **Unroll the Python implementation**: measured at most ~2–3× for this
  table-heavy design; does not address a 120× gap.
