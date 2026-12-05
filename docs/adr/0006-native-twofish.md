# ADR 0006 — Optional native Twofish through libgcrypt

- Status: proposed
- Date: 2026-12-04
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
4. **Thread-safe by construction.** libgcrypt is initialised once before any
   worker exists; the cipher handle is per thread **and** per key
   (`threading.local`), because `decrypt_payload` runs both in
   `Worker` threads and in `ProcessPoolExecutor` workers, and a libgcrypt
   context must not be shared between them.
5. **Outside the vendored files.** The backend lives in
   `core/esword/native_crypto.py`. `sqliteplus.py` itself is untouched, so
   `make drift` keeps detecting changes to the vendored core exactly as
   before; the native path is selected by callers (`decrypt_payload`'s
   caller-facing helper), not by editing the port.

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
