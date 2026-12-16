# esword4linux architecture

## Public release

esword4linux distributes **no e-Sword module content**: no Bibles, commentaries,
dictionaries, lexicons, maps or any other module is bundled with the application
or downloaded on its behalf. The user selects a folder containing modules they
already own, and that folder is treated as strictly **read-only**: every module
is opened with `mode=ro`, and no file inside it is ever written, renamed or
normalised. The catalog and the search index live outside the modules folder,
in the user's cache directory.

## Problem

e-Sword is a Win32 application that requires Wine on Linux, and its UI groups
the library into fixed tabs by type, which makes hundreds of modules awkward to
navigate. esword4linux addresses both issues:

1. **Native module reading** — there is no emulation: the modules are SQLite
   databases and are opened directly.
2. **A reorganised experience** — a single modules folder, automatic
   classification, a collapsible sidebar and freely arranged central panels.

## Layers

```
src/esword4linux/ui/          PySide6. Presentation and coordination only.
  main_window · sidebar · workspace · bible_view ·
  commentary_pane · library_view · search_view ·
  entry_dialog · preferences_dialog · first_run
──────────────────────────────────────────────────────────────
src/esword4linux/core/        Pure logic, no Qt. Testable headless.
  library · profiles · runtime · storage · legacy · transition · cleanup ·
  updates · catalog · indexer · store · search · books · text · context
──────────────────────────────────────────────────────────────
src/esword4linux/core/esword/ Format access; SQLite module boundary.
  module · decrypt · native_crypto · crypto_policy · sqliteplus · twofish ·
  rtf · font_codepages
──────────────────────────────────────────────────────────────
Modules folder (read-only)
```

`core/` does not import PySide6 anywhere. That makes it possible to run the
engine from the CLI (`tools/bootstrap.py`) and to test it without a graphical
server.

## Startup flow

```
RuntimeEnvironment.detect()          # PROD / DEV / TEST / ambiguous
   │
   ├─ ProfileRegistry.load()          # ~/.esword4linux or <repo>/.esword4linux
   │    ├─ active profile → open
   │    ├─ old 0.5–0.7 data → TransitionWizard
   │    └─ no profile → ProfileSetupDialog
   │
   ├─ Profile.config.json            # preferences + modules folder
   ├─ library.db                     # catalog + pages + FTS5
   │
   ├─ MainWindow
   │    ├─ Sidebar.refresh()
   │    ├─ first workspace resource
   │    └─ QTimer 200 ms → _bootstrap()
   │           └─ catalog empty or metadata stale → Worker: Catalog.scan()
   │
   └─ app.exec()
```

On first run the profile setup dialog asks for the modules folder, a profile
name (proposed from the Linux user) and where `library.db` should live. Cancelling
exits with status 0. The window is shown before any scan and reading works from
the first instant.

The profile registry is authoritative for the profile UUID, name, config path
and database path. `config.json` owns the modules folder and preferences;
`library.db` stores its own profile UUID and environment in `meta`. An
ambiguous runtime never writes to a PROD profile.

## Reading and searching

| | Reading | Search |
|---|---|---|
| Source | SQLite module | `library.db` FTS5 |
| Cost | 1 `SELECT` (+ decryption of 1 record) | index query |
| Depends on the index | **no** | **yes** |
| Blocks the UI | no | no |

Reading is direct and independent from the index. Indexing is explicit; a
profile can be used immediately after the metadata scan, before any page is
indexed. The search view explains when a module still needs indexing.

## Tab model

```
QTabWidget
 ├── [0] Search            (fixed)
 └── [1..] Workspace       (one per study group)
       ├── main resource (Bible | dictionary | commentary | ...)
       ├── if a Bible: parallel Bible (horizontal split)
       └── if a Bible: commentary (bottom vertical split)
```

Selecting a resource in the sidebar does **not** create a tab: it replaces the
main resource of the active tab. Creating a new group is explicit (`＋` /
`Ctrl+T`). This prevents tab proliferation and preserves reading context.

## Scanning

`Catalog.scan()` walks the folder recursively, filtering by extension and
skipping hidden/reserved directories (including `.esword4linux`). For each
file:

1. `stat()` and the quick signature; if size, `mtime_ns`, `ctime_ns` and
   availability are unchanged, skip it.
2. `_probe()` opens the module, detects its structure, reads `Details` and
   counts entries.
3. Record metadata, the stable UID, the selective full SHA-256 revision and
   the path alias.
4. A complete scan marks unseen modules `missing` without deleting identity,
   pages or FTS. An empty, partial or disconnected scan never purges.

The first scan covers the entire folder. Later scans are incremental. Exact
duplicates keep independent IDs/UIDs and are related by `duplicate_of`.

## Indexing

```
Index menu action (or an explicit CLI tool)
   │
   ├─ extract pages outside the write transaction
   │      encrypted Bible → process pool
   │      everything else → sequential
   │
   ├─ hash the original before/after extraction
   │
   └─ one SQLite transaction:
          DELETE old pages
          INSERT new pages + FTS triggers
          UPDATE module pages/revision/status
          COMMIT
```

The previous pages remain until COMMIT. A failure, interruption, disk-full or
module change rolls back the transaction and leaves the previous index intact.
Catalog state, pages, FTS and the indexed revision are therefore always
consistent. The writer lock serialises indexing; WAL lets readers search the
previous committed snapshot while a new one is being written.

## Search

```
search(query, mode)
   ├─ parse_reference()  → intent=reference   (navigation; filters and mode ignored)
   ├─ regex compile      → regex_error | regex_empty
   ├─ ^[GH]\d+$          → intent=strong      (lexicons + dictionaries)
   └─ everything else    → intent=text        (FTS5 + bm25 + snippet)
```

`build_match(query, mode)` quotes each term (preventing FTS syntax injection)
and builds the FTS5 expression: **all** = AND with the last term as a prefix
(strict — there is no silent OR fallback), **any** = OR, **phrase** = one quoted
phrase, **regex** = the literal words of the pattern OR-ed and then filtered in
Python with `re.search` (FTS5 has no regex). An invalid pattern or one without a
searchable word returns an explicit note that the UI shows.

`SearchFilters` restricts the module set (type, work) and the Bible pages
(book, chapter, book_range, chapter_range) with SQL predicates on the `page` row
that is already joined to the FTS match — no schema change and no reindex. The
view enforces the activation hierarchy (an exact value and a range are mutually
exclusive, a book range disables the chapter dimension, ranges are forward-only)
and only sends values from enabled controls.

The query is committed by an explicit action (Enter, the *Search* button,
`set_query`); typing never queries the index, and filter or mode changes re-run
the committed query. Result citations are underlined links in a `RichBrowser`;
hovering one resolves the passage from its own module and shows it in the
`TipBubble` card.

## Configuration and preferences

`config.json` is the single source of personal configuration. **Edit →
Preferences** edits appearance, language and typography; a **Profiles** tab
shows the active profile, its `library.db`, a safe move action and **Manage
storage**.

The dialog preview uses the same theme functions as the window. The modules
folder can be changed later from **File → Change modules folder**; the profile
configuration remains in its fixed registry.

## Environments and profiles

The environment is detected before any persistent path is used:

| Environment | Detection | Registry |
|---|---|---|
| PROD | `install.json` bound to the matching installed runtime (`<root>/app` contains the imported package; the Debian system marker belongs only to `/opt/esword4linux`) | `~/.esword4linux/profiles.json` |
| DEV | source checkout, `run.sh`, editable/venv import; unrelated host PROD markers are ignored | `<repo>/.esword4linux/profiles.json` |
| TEST | exclusive temporary session with validated root/token/profile markers | session-local, never persisted |
| ambiguous | unknown, missing or contradictory provenance | read-only diagnostic; no persistent writes |

The presence of `/usr/share/esword4linux/install.json` on a host does not make
a source checkout or editable virtual environment PROD. Conversely, a
contradictory DEV/PROD request cannot turn an installed runtime into another
environment. Ambiguity and contradictions produce a read-only diagnostic
before any profile directory, marker or database is created.

`profiles.json` stores the profile UUID, display name, config path and database
path. `config.json` stores the UUID check, modules folder and preferences.
`library.db` stores its own UUID/environment binding in `meta`. These are
cross-checks across separately copyable files, not duplicate editable state.

Default `library.db` is inside the profile directory. The user may choose a
shared storage directory next to the modules or any other local folder; the
config and update history always stay in the fixed registry. Moving the
database uses SQLite's backup API, verifies identity/integrity and keeps the
source until the user confirms.

### TEST session contract

A TEST run is not "any directory under `/tmp`". `create_test_session()` creates
a private root, writes `.esword4linux-test-session` with a random token, writes
`.esword4linux-profile` = `test` in the session's XDG config/cache roots, and
exports `ESWORD4LINUX_TEST_ROOT` plus `ESWORD4LINUX_TEST_SESSION`. Every TEST
process validates the token and marker before using a path. A subprocess that
inherits the environment belongs to the same session deliberately; an unrelated
process that reuses the XDG directories without the token is rejected.

`cleanup_test_session()` removes a root only after verifying its marker; a
changed marker means the directory is foreign and is left untouched. Pytest
adopts its private `tmp_path` only after checking it is empty and not
group/world-writable. QA creates the same markers in its temporary workdir.

### Writer lock and concurrency

Scanning, indexing and moving a database take a per-profile writer lock. SQLite
WAL still allows other connections to read/search the previous snapshot. The
lock is cooperative, not an OS sandbox against a same-UID process that ignores
it. Two instances of the same profile can read; the second writer receives a
clear message instead of corrupting the database.

## Persistence

| What | Where | Regenerable |
|---|---|---|
| Profile registry | `~/.esword4linux/profiles.json` (PROD) or `<repo>/.esword4linux/profiles.json` (DEV) | no; small, backed up as `.bak` |
| Preferences, modules, geometry, workspaces | `<registry>/profiles/<profile>/config.json` | no; atomic write and `.bak` |
| Catalog + identity + pages + FTS5 | `library.db` (profile folder by default, or selected storage) | yes; scan/index |
| Update history | `<registry>/profiles/<profile>/updates.json` | small, bounded, local only |
| e-Sword modules | user-selected modules folder | **no — immutable** |

Old XDG `settings.json`, `catalog.db` and `content.db` are read-only transition
inputs. They are never modified and are only offered for cleanup after the
transition is validated. `library.db` carries `application_id` and
`user_version`; there is no separate `library.db.meta` sidecar.

## Decisions (ADR summary)

| # | Decision | Reason |
|---|---|---|
| 1 | PySide6/Qt6 | `QTextDocument` renders commentary HTML well; LGPL; pip-installable. |
| 2 | Vendor `core/esword` | Keeps the app self-contained without tying its layout to an upstream repository; `make drift` reports divergence when an optional upstream is configured. |
| 3 | Index on demand | Indexing an entire library at once provides no immediate value, and reading does not require it. |
| 4 | FTS5 instead of an external engine | It ships with Python's `sqlite3` module; zero services. |
| 5 | One `library.db` per profile | Catalog, pages and FTS share SQLite transactions; the profile folder or selected storage owns the database, and no module is touched. |
| 6 | Process pool only for encrypted Bibles | Pure-Python Twofish is CPU-bound; parallelising the largest encrypted workloads pays off, while the rest does not justify it. |
| 7 | i18n via JSON, not `.ts`/`lrelease` | No build step; contributors and agents can edit JSON without friction. |
| 8 | No bundled modules; first-run folder dialog | The repository must not redistribute copyrighted content, and the user owns the library. See `docs/adr/0003-no-bundled-modules.md`. |
| 9 | Stable logical UID + content revision + aliases | A path is a location, not an identity; exact copies stay independent. Existing integer IDs and FTS pages are preserved. |
| 10 | One SQLite database per profile | Removes pair coordination, generations and distributed recovery; an indexing transaction covers catalog, pages and FTS. |
