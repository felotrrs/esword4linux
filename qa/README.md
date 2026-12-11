# QA adversarial permanente

This directory contains a reproducible generator and the canonical case list
for a **synthetic adversarial e-Sword library**. It is QA infrastructure, not
application code, and it is never installed by the Debian package.

The generated files are synthetic and redistributable. They contain no
commercial module content, private paths, scripts, executable payloads,
network resources or credentials.

The 4×3 fixtures are kept for header/limit tests.  The positive controls that a
human must inspect use 240×180 synthetic images with four colour bars and a
large PNG/JPEG label (`qa/control_images.py`), so a valid picture cannot be
confused with an inline text glyph.

## Generate

From the repository root, with the project virtual environment:

```bash
.venv/bin/python qa/generate.py --output qa/modules
```

The command prints every generated file, its size and its SHA-256. To verify
an existing output directory:

```bash
.venv/bin/python qa/generate.py --output qa/modules --check
```

To print the complete case matrix:

```bash
.venv/bin/python qa/generate.py --matrix
```

The generator uses the real limits from
`esword4linux.core.pictures`: `MAX_PICTURE_ENCODED`, `MAX_PICTURE_BYTES` and
`MAX_PICTURE_PIXELS`. It does not copy arbitrary numeric limits into the QA
definition.

## Artifacts

| File | Purpose |
|---|---|
| `esword4linux-QA-Stress-Test.refx` | Picture atlas, SQLitePlus-encrypted; all image cases |
| `esword4linux-QA-Stress-Test-Plain.refx` | Same atlas cases, plain content |
| `esword4linux-QA-Crypto-Faults.refx` | Encrypted-only empty/truncated/wrong-key cases; use for failure checks, not search quality |
| `esword4linux-QA-References.refx` | Plain reference/book with the index, text controls, references and text-image cases |
| `esword4linux-QA-Maps.mapx` | Valid, corrupt and over-limit `.mapx` pictures |
| `esword4linux-QA-Reference-Bible.bblx` | Small plain Bible for deterministic reference targets |
| `MANIFEST.json` / `MANIFEST.sha256` | Sizes, hashes and case list |

The requested encrypted/plain atlas pair is the first two files. The extra
fixtures exist for technical reasons:

- A `.refx` with `Details.Graphics = 1` is a picture atlas; its entry list uses
  the image path, so the detailed text instructions cannot be displayed there.
  The readable index and reference cases therefore live in
  `QA-References.refx`.
- Truncated or wrong-key encrypted records make a whole module fail indexing.
  They are isolated in `QA-Crypto-Faults.refx` so the main encrypted atlas
  remains indexable.
- `.mapx` stores its image in `Graphics.Picture`, not in a `.refx` data URI;
  `QA-Maps.mapx` exercises that separate path.

The generated modules are Git-ignored and are not part of the Debian package or
the distribution archive.

SQLitePlus uses Twofish-128-ECB with a fixed key and a header/zlib structure; it
does **not** provide authenticated encryption. The wrong-key and truncated
cases test the reader's documented header/zlib rejection path, not a MAC or an
authenticity guarantee.

## Atlas and worker stress sequence

After opening the atlas, exercise this sequence manually:

1. Navigate quickly through `QA-ATL-01`, `QA-ATL-03`, `QA-ATL-07`,
   `QA-ATL-09`, then `QA-ATL-11`.
2. Open `QA-ATL-08` and close its tab while the entry is loading; the
   application must remain alive and the other tab must keep working.
3. Reopen the atlas and repeat the valid entry.
4. Open `QA-ATL-10` only in a session you are prepared to close; it is the
   exact 40-megapixel boundary and can allocate the largest pixel buffer the
   reader permits.
5. Close the application while a slow atlas entry is loading, then reopen the
   module. The deterministic worker tests remain the authoritative coverage for
   the timeout path; this manual sequence complements them.

The atlas modules use `Details.Graphics = 1`, so they exercise the
`entry_picture(full=True)` / `LibraryView` atlas route. The `.mapx` fixture uses
the separate `Graphics.Picture` / `map_picture` route.

## Install manually in a QA library

Never copy these files into the owner's normal e-Sword library. Use a dedicated
folder, for example:

```text
~/eSword-QA/
```

1. Generate the artifacts.
2. Copy the six files listed above plus `MANIFEST.*` into that folder.
3. Start esword4linux, choose that folder as the modules folder, and select
   `esword4linux-QA-Reference-Bible.bblx` as the active/reference Bible.
4. Open `esword4linux-QA-References.refx` first: it contains the index and the
   full manual instructions. Use it alongside the atlas.
5. For the atlas, open `esword4linux-QA-Stress-Test.refx`. The entry titles
   carry the QA ID, a short instruction and the expected result.
6. For encrypted-read checks, open the same atlas without indexing; reading
   works without an index. Index it only if you want to test search.
7. `QA-Crypto-Faults.refx` is for controlled-failure checks, not for judging
   search quality. Its broken records may be skipped or indexed as empty; do
   not treat that as content from the module.

For a fully isolated profile, set `XDG_CONFIG_HOME` and `XDG_CACHE_HOME` to
temporary directories before launching the app. This avoids touching the
owner's normal catalog and settings.

## Manual case matrix

### Controls

| ID | Case | Expected |
|---|---|---|
| QA-CTRL-01 | Plain text | Complete text, no literal tags or mojibake |
| QA-CTRL-02 | Valid RTF | Rich text, no `\par`/`\b` literals |
| QA-CTRL-03 | Unicode | Greek, Hebrew, accents and symbols render |
| QA-CTRL-04 | Valid references | Each link navigates once; no duplicate tabs |
| QA-CTRL-05 | Valid PNG | A 240×180 PNG with four colour bars and a PNG label is visible |
| QA-CTRL-06 | Valid JPEG | A 240×180 JPEG with four colour bars and a JPEG label is visible |
| QA-CTRL-07 | Two valid images | Both 240×180 controls visible, separated by text. The JPEG Base64 contains `2P8`, which is also a reference-looking fragment; `link_references()` must never edit the data URI. |

### References

| ID | Case | Expected |
|---|---|---|
| QA-REF-01 | Nonexistent book | No navigation, no new tab, controlled status |
| QA-REF-02 | Chapter out of range | No navigation, no new tab |
| QA-REF-03 | Verse out of range | No navigation, no new tab |
| QA-REF-04 | Book without chapter | No invented passage; stable UI |
| QA-REF-05 | Empty `ref:` | No navigation or exception |
| QA-REF-06 | Malformed verse | No navigation or exception |
| QA-REF-07 | Percent-encoded | Decodes and navigates to Juan 3:16 |
| QA-REF-08 | Chained references | Independent links for both references |
| QA-REF-09 | Invalid workspace action | Middle click/menu does not create or move a workspace |
| QA-REF-10 | Valid after invalid | Normal navigation recovers |
| QA-REF-11 | Chapter only | Opens the chapter, invents no verse |
| QA-REF-12 | Malformed range | No navigation or exception |

### Text renderer images

| ID | Case | Expected |
|---|---|---|
| QA-IMG-TXT-01 | Valid PNG | 240×180 control visible, description preserved |
| QA-IMG-TXT-02 | Invalid Base64 | Image tag dropped, no exception |
| QA-IMG-TXT-03 | Over pixel limit | Rejected before drawing, text remains |
| QA-IMG-TXT-04 | Corrupt/truncated PNG | No broken image or exception |
| QA-IMG-TXT-05 | Valid after rejected | 240×180 control visible, recovery correct |

### Atlas

| ID | Case | Expected |
|---|---|---|
| QA-000-INDEX | Atlas index image | Valid 240×180 control shown |
| QA-ATL-01 | Valid PNG | 240×180 PNG control visible |
| QA-ATL-02 | Valid JPEG | 240×180 JPEG control visible |
| QA-ATL-03 | Invalid Base64 | No image, controlled error |
| QA-ATL-04 | Truncated Base64 | No image, controlled error |
| QA-ATL-05 | Declared PNG over JPEG bytes | Signature wins; 240×180 JPEG control shown |
| QA-ATL-06 | Unsupported SVG MIME | No image, controlled error |
| QA-ATL-07 | Corrupt PNG | No image, no exception |
| QA-ATL-08 | Over `MAX_PICTURE_BYTES` | Rejected before pixel decode; heavy entry |
| QA-ATL-09 | Over `MAX_PICTURE_PIXELS` | Rejected before drawing |
| QA-ATL-10 | Exactly `MAX_PICTURE_PIXELS` | Validation accepts; decoding may be memory-heavy |
| QA-ATL-11 | Valid after rejected | 240×180 control visible, atlas recovers |

`QA-ATL-08` and `QA-ATL-10` are intentionally heavy. Validate them first in an
isolated process with memory/time limits; do not run them against the normal
library.

### Encrypted faults (only `QA-Crypto-Faults.refx`)

| ID | Case | Expected |
|---|---|---|
| QA-CRYPTO-01 | Valid encrypted record | Image decrypted and shown |
| QA-CRYPTO-02 | Empty decrypted payload | Controlled empty/error state |
| QA-CRYPTO-03 | Truncated ciphertext | Controlled decryption failure |
| QA-CRYPTO-04 | Wrong key | Controlled failure, no garbage |
| QA-CRYPTO-05 | Valid encryption + invalid image | Image rejected, module stable |
| QA-CRYPTO-06 | Valid after faults | Decryption recovers |

### Maps

| ID | Case | Expected |
|---|---|---|
| QA-MAP-01 | Valid map image | 240×180 PNG control shown and size in the list |
| QA-MAP-02 | Corrupt map image | No image, no exception |
| QA-MAP-03 | Over pixel limit | Controlled rejection |
| QA-MAP-04 | Valid after rejected | 240×180 control shown; map viewer recovers |

## Reproducibility

The generator writes deterministic SQLite files with fixed page/encoding
settings and deterministic SQLitePlus encryption. Regenerating twice in
different output directories produces byte-identical module files (the
manifest intentionally omits the destination path). File hashes can differ only
if the Python/SQLite/zlib versions change; the logical case definition and
structure remain the same.

## Maintenance

Keep the generator and case definition together. When a production limit
changes, the generator follows it automatically; update the expected prose and
the audit baseline only when the behavior intentionally changes. Re-run the
QA tests and regenerate the hashes. Do not commit the generated modules.
