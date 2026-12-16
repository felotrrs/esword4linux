# Changelog

## 0.8.0 — 2026-12-14

- Replaced the coordinated `catalog.db`/`content.db` pair with one
  `library.db` per profile. Catalog state, pages, FTS and the indexed revision
  are committed in one SQLite transaction; pair IDs, generations and the
  cache-state/installation JSON markers were removed.
- Added automatic local profiles with UUID identity: PROD in
  `~/.esword4linux`, DEV in `<repo>/.esword4linux`, TEST in an exclusive
  temporary session. Profile creation uses the Linux user name; advanced
  storage options keep `library.db` in the profile, next to the modules or in
  another folder.
- Added provenance-based environment detection. An installation marker
  identifies the Debian/portable PROD runtime; a source checkout or venv is
  DEV; ambiguous provenance blocks persistent writes and shows a diagnostic.
- Added the 0.5–0.7 transition wizard. It detects known XDG settings/caches,
  preserves preferences and workspaces, imports compatible catalog metadata
  and regenerates indexes with the normal engine. Old data is preserved until
  the user explicitly removes it.
- Added **Manage storage**, an inventory-based cleanup that only offers
  reconstructible indexes for deletion; old configuration, backups and unknown
  files remain protected. No recursive deletion or symlink following.
- Added offline bilingual **What's New** notes and a small per-profile
  `updates.json` log. Notes are packaged with the application and never execute
  remote content or scripts.
- Preserved the useful identity work from Phase 5B: stable module UIDs,
  selective hashing, path aliases, explicit availability and individual
  reindexing. The unpublished 5B pair/migration machinery was archived, not
  kept as a parallel implementation.
- Preserved the Phase 4C TEST session contract and the atomic settings writes;
  `make clean` still does not remove profiles, databases or modules.
- Hardened the v0.8.0 transition before production validation: cleanup stays
  disabled until the effective `library.db` is validated with all required
  indexes ready; legacy indexes are verified by schema, owner, identity, open
  handles and grouped SQLite sidecars before deletion; historical SQLite is
  read with read-only connections (including committed WAL frames); preferences
  can be migrated without a catalog and the catalog can be rebuilt from the
  modules; cleanup reports trash/permanent/failed bytes separately.
- Restored editable-install metadata to 0.8.0 in the existing development
  `.venv` without changing dependencies.
- Hardened validation and cleanup: legitimately non-indexable modules are
  reported without blocking validation, ready rows require coherent pages and
  revisions, cleanup revalidates authorization/identity/sidecars/open handles
  immediately before deletion and protects data under `/proc` limits, and a
  fresh scan deduplicates symlinked aliases before inserting module rows.
- Encrypted-Bible indexing now starts decryption workers from a clean
  interpreter (`spawn`, with `forkserver` as a clean fallback; `fork` is
  excluded so workers cannot inherit a parent's cached crypto policy). Only
  pool infrastructure failures try the next start method or the sequential
  fallback; worker crypto/programming errors propagate unchanged, and worker
  reports retain `pool_context` and `pool_failures` so a successful fallback
  keeps the earlier diagnosis.
  Adapted from PR #7 by @danielmusician (Daniel Bearden).
- Fixed transition validation for hidden exact duplicates: valid duplicate
  rows are excluded from independent indexing, counted separately, and checked
  against their canonical module; invalid, missing or circular canonical
  references still block validation and cleanup authorization. Debian
  revision 0.8.0-2 packages this correction while the application version
  remains 0.8.0.
- Fixed DEV/PROD isolation on hosts that also have the installed package: a
  source checkout or editable venv remains DEV and never adopts the host
  `install.json` marker. The marker applies only to the matching installed
  runtime; contradictory environment requests and unverified provenance block
  writes with a diagnostic, while valid TEST sessions remain isolated. Debian
  revision 0.8.0-3 packages this correction while the application version
  remains 0.8.0.

- Worker-originated `OSError`/`EOFError` are tagged as worker failures rather
  than pool infrastructure failures, so they propagate immediately instead of
  retrying another start method or being hidden by a sequential fallback.
- Release validation now reports a missing `dpkg` or `dpkg-parsechangelog`
  prerequisite explicitly, and the release tests skip only the tests that
  need the missing Debian tool instead of skipping all of them.

## 0.7.0 — 2026-12-11

### Highlights

- Native libgcrypt Twofish acceleration on all encrypted-module routes:
  full reads, multi-process indexing, bounded atlas prefixes and `.mapx`
  legends. `ESWORD4LINUX_NATIVE_CRYPTO=auto` is now the default and requires
  no user configuration; Python remains an observable fallback and `off` is
  the technical rollback.
- Hardened image validation, reference navigation, workspace restoration and
  worker shutdown. Added a reproducible adversarial QA library, encrypted
  equivalence/concurrency coverage and crypto/startup diagnostics.
- Synthetic benchmarks on the development machine measured ~53× faster atlas
  prefixes, ~24× faster atlas full reads, ~376× faster `.mapx` legends and
  ~21× faster encrypted reference indexing; results depend on the module,
  payload and machine and are not universal guarantees.

- Added PR5-B: the bounded atlas prefix and uncompressed `.mapx` legend also
  use the shared block dispatcher, so `off/auto/required` now govern every
  production cryptographic route. Format bounds and interpretation are
  unchanged. After-fork locks and initialisation publication were hardened,
  and `CryptoBackendError` now survives a real `ProcessPoolExecutor` worker
  with `reason`, `policy` and `detail` intact. Route diagnostics distinguish
  `full`, `index`, `atlas_prefix` and `mapx_legend`; no keys, payloads or
  module content are recorded.

- Added PR5-A: the encrypted-module reader and the multi-process indexer now
  use the explicit crypto dispatcher. `ESWORD4LINUX_NATIVE_CRYPTO=off|auto|required`
  selects the vendored Python engine, the optional libgcrypt Twofish engine
  with controlled fallback, or native-only with an explicit error. During
  PR5-A the default remained `off` and the bounded atlas prefix/`.mapx`
  legends stayed on Python; v0.7.0 completes both migrations and changes the
  default to `auto`. Diagnostics distinguish native operations, intentional
  Python routes, fallbacks, worker PIDs and required-mode failures without
  logging keys, payloads or module content.

- Hardened: `link_references()` now keeps malformed/unclosed tag-like tails
  opaque and only recognises a tag when `<` starts a real tag name; ordinary
  `1 < 2` prose still links its citations. Reference ranges enforce ascending
  endpoints even when `Reference` is constructed directly, without passing
  through `parse_reference()`.

- Hardened: the new-workspace path keeps the duplicated workspace reference
  when navigation raises, so the rollback can close it; rollback failures are
  printed for diagnosis instead of being silently swallowed.

- Diagnostics: `tools/startup_diagnose.py` requires a copied `--cache-dir`,
  refuses the real profile/cache, records no workspace/module names or paths,
  closes the window through the normal worker shutdown, and separates
  `first_visible_ms`, `bootstrap_complete_ms` and initialization time.

- Fixed: **QA-CTRL-07 showed the second image corrupt with Base64 text
  behind it.** `link_references()` only recognised tags up to 400 characters,
  so the long `<img src="data:image/jpeg;base64,…">` was treated as prose and
  a reference-looking fragment inside its Base64 (`2P8`) was wrapped in an
  anchor, breaking the data URI. Tags are now tokenised as a whole (including
  quoted attribute values); the two 240×180 controls survive byte-for-byte.

- Fixed: **reference validation now checks the real entry, not a numeric
  maximum.** A Bible with chapters 1 and 3 no longer accepts chapter 2, and a
  chapter with verses 1 and 3 no longer accepts verse 2; range endpoints are
  checked exactly. The distinction between syntactically invalid, absent in
  this module, chapter-only and range references is covered by tests.

- Fixed: **failed navigation no longer leaves a partial tab.** `_open_hit()`,
  new-workspace creation and the search-hit path validate first and roll back
  the created tab or the previous Bible/layout if navigation fails. The
  owner-approved policy is unchanged: reuse a suitable Bible, create one when
  none exists, preserve the original material and do nothing on an invalid
  reference.

- Diagnostics: added `tools/startup_diagnose.py`, an opt-in phase timing tool
  for the real library (no content or keys are recorded). Startup restoration
  now skips hidden Bible panes for non-Bible workspaces and refreshes the
  reference menus once after all restored tabs; a 36-workspace synthetic
  cold run improved from ~2530 ms to ~2100 ms. The real ~15 s scenario still
  needs the owner's diagnostic JSON.

- Fixed: **an invalid reference from a dictionary, commentary or reference
  book could replace its material and/or switch tabs.** The loose parser no
  longer turns `ref:Juan 3:abc` or `ref:Juan 3:16-` into a shorter valid
  reference, and navigation now resolves and validates the destination Bible
  before changing the active tab, replacing a resource or creating a
  workspace. When no Bible workspace exists, a valid citation opens a new
  reading workspace (the owner-approved policy) and preserves the original
  tab; an invalid citation only shows the controlled status message.

- Fixed: **restored dictionaries and atlases stopped responding after
  `AppContext` evicted their module from the bounded cache.** `LibraryView`
  now re-acquires its module on demand, the term list always restores its
  signal state after a load error, a cached atlas picture is no longer
  overwritten by an older pending decode, and a picture decoded while its tab
  was hidden is fitted when the tab appears. A restored workspace whose
  module is not in the catalog yet stays pending until the metadata scan and
  then reopens instead of being replaced by a Bible.

- QA: the positive image controls are now synthetic 240×180 PNG/JPEG pictures
  with colour bars and a large label, while the 4×3 fixtures remain for
  header/limit tests. The core and UI audits record image dimensions,
  reference-click state and a dictionary/atlas session restore.

- Images: a bounded header probe rejects over-pixel payloads before the full
  Base64 decode, and a large encrypted atlas entry is probed before its whole
  BLOB is decrypted. The existing limits and the vendored crypto path are
  unchanged.

- QA: added a permanent, reproducible synthetic adversarial library under
  `qa/` (encrypted/plain atlases, reference cases, `.mapx` cases, a synthetic
  Bible, an audit script and a case matrix). The generated modules are
  Git-ignored and are not installed by the Debian package.

- Added (inactive): the optional libgcrypt Twofish backend, its self-check and
  equivalence/concurrency tests, plus the proposed `core/esword/decrypt.py`
  entry point. The reader and the indexer still use the vendored SQLitePlus
  path, so this is **not** an application speed-up yet; wiring the backend is
  a separate decision (ADR 0006).

- Fixed: **a citation inside a commentary or a lexicon entry did nothing when
  clicked.** Both panes rendered `<ref>` links but only handled their own
  `full:` links, so clicking `John 3:16` in a commentary (for example the
  Treasury of Scripture Knowledge) or in a Strong entry was silently ignored.
  It now opens the verse in the main Bible pane of the workspace, as e-Sword
  does; a chapter-level citation opens the chapter. A citation that names a
  book, chapter or verse the active Bible does not contain is ignored instead
  of being clamped onto a different passage.

- **Open a reference in a new workspace.** Middle-clicking a citation, or
  right-clicking it and choosing *Open in a new workspace*, copies the current
  layout (Bible, parallel, comparison and commentary) into a new tab and moves
  only that copy to the verse: the original workspace stays where it was. The
  menu also lists the open workspaces, so a reference can be sent straight to
  another tab, next to *Open here*. The same menu and middle click work on the
  main pane, the comparison table, the commentary, the Strong pane and the
  dictionary/book viewer.

- Fixed: **current e-Sword atlases (`.refx`) showed no map.** They are
  `Reference` modules with `Details.Graphics = 1`; they are now classified as
  maps by structure, so the map panel, entry count and A-Z list work.
- Fixed: an embedded picture (`<img src="data:image/…;base64,…">`) is kept in
  rendered text. Its data URI is longer than the tag split, so it used to be
  dropped and a map page came out empty.
- Fixed: rendering a page with an embedded picture took ~50 s. `_tidy` used
  repeated-group regexes that are quadratic on megabytes of base64, and
  `is_markup` ran two regexes over the whole value; both are now linear, and
  `decode_raw` samples 512 bytes instead of the whole value for UTF-16LE.

- Fixed: closing a tab while its picture was still loading raised
  `RuntimeError: Internal C++ object already deleted` from the queued
  `fit_to_window`.

## 0.6.0 — 2026-11-22

- Fixed: on the **first launch** the commentary selector was empty until the
  application was restarted. The panes are built before the asynchronous
  metadata scan, and only the translation combo was re-read afterwards. Every
  workspace now re-reads its module lists after a scan (`Ctrl+R` and a new
  modules folder included), so the commentary selector, the Strong lexicon
  selector and the reference-Bible selector show the catalog immediately and
  never accumulate duplicates. A library view opened before the catalog had a
  Bible also gains its reference-Bible selector on the next refresh.
- **Advanced search filters:** type, specific work, and — for Bibles — book and
  chapter. The Bible selectors are dependent (work → book → chapter), the book
  list is the union of every indexed Bible in scope (or only the selected work),
  and the chapter list uses the actual chapter numbers of the modules, never a
  maximum. Filters combine, can be reset, and apply as SQL predicates on the
  existing index: no schema change and no reindex.
- **Bible ranges** behind *Filter by ranges*: testament, canonical group, book
  range and chapter range, built from `books.yaml` and limited to what the
  indexed Bibles actually contain (the Apocrypha appears only when a Bible
  carries it). The filters follow a hierarchy — an exact value and a range are
  mutually exclusive, a book range disables the chapter dimension, and ranges
  are forward-only — so the search never receives a contradictory selection.
- **Four search modes:** *All of the words* (strict, no silent OR fallback),
  *Any of the words*, *Exact phrase* and *Regular expression*. FTS5 has no
  regex, so the expression seeds the index with its literal words and the
  engine filters the candidates in Python; an invalid pattern shows an explicit
  message instead of an empty list.
- **Search on demand:** the query is committed with Enter or the *Search*
  button. Typing no longer queries the index (a typo no longer costs a
  whole-library search); filter and mode changes re-run the committed query.
- **Result previews:** result citations are underlined links and hovering one
  shows the whole passage of the version the hit came from in the toast card.
- **Library hints:** the search view explains an empty library or a category
  that is not indexed, so an empty selector never looks like a broken feature.
- **Responsive tool areas:** the search filters and the Bible toolbar wrap to
  the next line when the window narrows (`FlowLayout`) instead of hiding
  controls behind a horizontal scroller, and disabled controls stay visible
  with a clear inactive style.
- Documentation: the README shows real screenshots of the application and
  documents installation from the public Launchpad PPA
  (`ppa:felotrrs/esword4linux`).

## 0.5.2 — 2026-11-20

- The comparison table can be **split into two stacked bands** (`Dividir` /
  *Split* button in the header strip, enabled from four versions on). The
  translations are balanced between the bands (5 → 3 + 2), both bands show the
  same verses and their vertical scrolls follow each other by verse. The verse
  column repeats in each band so every band is readable on its own. The state
  is persisted per workspace.
- In a split view both bands keep the **same number of columns**: when one half
  has fewer translations the remaining cells are empty columns, so the vertical
  grid stays aligned.
- The table-header band uses its own `header` palette token, always darker than
  the zebra rows, so it cannot be confused with the table body in either theme.
- Fixed: the widget tests could overwrite the user's real
  `~/.config/esword4linux/settings.json` (a `MainWindow` test calls
  `Settings.save()`); `tests/conftest.py` now redirects the settings path to a
  temporary directory.

## 0.5.1 — 2026-11-19

- The Bible **Parallel view** now opens a verse-aligned comparison table of
  installed translations, with zebra rows, add/remove columns and explicit
  missing book/chapter/verse states. Traditional single-version reading is
  unchanged.
- The comparison header is now the table's **column model**: one pixel
  geometry (`column_metrics`) feeds both the native header cells and the HTML
  table, so every caption sits exactly over its column with one version or
  with many. Captions fill their column, stay flat until hover/focus, and the
  header follows the horizontal scrollbar when many versions do not fit.
  **Agregar Biblia** is now **Agregar versión** and lives in its own white top
  strip, separate from the tinted table header.
- The version dropdown is a floating card whose width no longer depends on the
  column: translation names are readable, rows are normal weight (the closed
  caption keeps the bold), language headings stay bold, and the list sits on a
  page-coloured background with an accent border.
- Adding a version scrolls the table to the new right-most column before the
  dropdown opens, so the new column and its menu are never off-screen.
- Closing the app with the resources panel collapsed no longer leaves an empty
  band on the next start, and showing the panel no longer raises the window's
  minimum width above the screen (which disabled *maximise*): the band is
  sized from one place and the Bible toolbar scrolls horizontally instead of
  dictating the window minimum.
- The comparison header strip no longer turns its own width into a hard
  minimum for the view. It is a free child positioned by `_place_bands()`
  instead of a fixed-width layout item, which used to make the window grow on
  every sidebar toggle and kept the panel from being resized. The dictionary
  term list got the same single-source sizing at startup.

## 0.5.0 — 2026-11-16

- Restore the original application/window icon and the distinct illustrated
  About artwork; the hicolor 16–512 px set returns to the published icon set.
- Restore the runtime icon assets `esword4linux2.webp` and
  `esword4linux3.jpeg`; they remain in the source tree and are never deleted.
- Native Debian package (`0.5.0-1`) for Ubuntu 24.04 and Linux Mint 22.x: private
  PySide6/Qt runtime under `/opt/esword4linux`, X11 and Wayland client plugins,
  desktop entry, hicolor icons, man page and license texts. The system Python
  environment is not modified and user data remains in the XDG directories.
- Debian source package support: `make deb-src` embeds the pinned wheels in a
  deterministic `.orig.tar.xz` without tracking them in Git, so Launchpad can
  build without PyPI. Marked PPA-only; `make deb-src-verify` rebuilds offline.
- Added the LGPL/PySide6/Qt runtime inventory and source-correspondence audit;
  the Debian package installs `LGPL-COMPLIANCE.md` with the license notices and
  the tested private-library replacement mechanism.
- The About dialog now displays the Qt/PySide6 LGPL-3.0 notice, the GNU LGPL
  link and the installed compliance-document path in Spanish and English.
- Declared the confirmed MPL-2.0 public-suffix component and LGPL-2.1-or-later
  Wayland protocol in `debian/copyright`; published the Qt/PySide6 source
  archives in the `v0.5.0-lgpl-sources` GitHub Release and verified the
  round-trip hashes.
- The installed launcher/hicolor icon set is now generated from
  `src/esword4linux/assets/esword4linux.png`, while the About dialog keeps the
  separate `esword4linux-about.png`; the Debian build validates the mapping.
- Adopted `packaging/runtime-manifest.yaml` as the shared runtime inventory for
  the `.deb`, the planned Flatpak and the future AppImage.
- Removed the unused `libadwaita` Wayland decoration plugin after Weston
  validation; `libbradient` remains as the generic client-side fallback.
- Verified that the private ICU 73 under `/opt` is used even when the system
  has ICU 74 installed.
- Renamed the project and Python package to esword4linux.
- No modules or Bibles are bundled or hardcoded; first run asks for the user's modules folder before opening the window.
- First scan builds metadata only. Indexing and decryption are always explicit.
- Settings and cache moved to XDG paths (`~/.config/esword4linux`, `~/.cache/esword4linux`).
- Documentation, skills, AGENTS.md and code comments are English-first; the UI remains Spanish/English. Documentation now lives under `docs/`.
- Tests no longer depend on a developer machine: optional corpus via `ESWORD4LINUX_TEST_CORPUS`.
- Public repository hygiene: module extensions are gitignored and generated duplicate reports stay outside version control.

## 0.4.7 — 2026-11-15

### Added

- **Edit → Preferences**: typography suite with font family and size for the
  interface, the biblical text and body text (commentaries, dictionaries,
  lexicon and search). Includes live preview and "Reset".
- Preferences are stored in `Settings` (`ui_font_*`, `font_*`,
  `content_font_*`) and applied to the QSS and `document_css` without a
  restart.
- **Tabbed Preferences**: "Appearance" gathers the theme and the three
  typographic roles; "Language" switches the interface live on save. The
  **View** menu keeps only view options (panel, unclassified and lexicon).
- Font selectors are non-editable combos listing every installed family;
  before, `QFontComboBox` showed an editable text box.

### Fixed

- **Official icon**: `esword4linux3.jpeg` becomes the app's actual icon.
  `tools/make_icons.py` crops the rounded card from the JPEG (removing the
  painted checkerboard) and generates a transparent `esword4linux.png`, used by
  the window, "About" and the hicolor sizes 16–512 px.
- **Sidebar filters**: "type" and "language" sit together and left-aligned;
  the intermediate `stretch` is removed.
- **"Paired with…"**: the badge no longer opens a pop-up; it switches the
  commentary in the bottom panel and scrolls to the current verse.

## 0.4.6 — 2026-11-15

### Fixed

- **Map legend encrypted without zlib**: a map module stores
  `Graphics.Details` with SQLitePlus encryption but uncompressed UTF-16LE RTF.
  The 5-byte header is recognized (magic `0x1F`) and the text decoded, instead
  of showing random bytes as garbage characters.
- **Map and illustration images**: UTF-16LE BLOB titles are decoded so that the
  list, `page_by_ref` and `map_picture` find every entry, and the `lt\0\0` +
  size wrapper that some `.mapx` files prepend to the BMP is stripped.
- **Visible map controls**: the toolbar with `+`, `-`, `1:1`, "Fit" and
  "Legend" is shown again when a map entry is selected. The legend respects its
  button, and if the image is missing the notice is shown in the panel.
- **"Paired with…" badge**: clickable again, opening the paired commentary; it
  now keeps the module path when painting the badge.
- **Book-only commentaries**: some commentaries ship an empty
  `VerseCommentary` table and keep all their text in `BookCommentary`.
  `count_entries()` sums the real tables (it used to return 0, so the catalog
  hid them) and `page_by_ref()` accepts book references (`"43"`), so their
  entries now display text.
- **Commentaries with a dictionary schema**: commentary modules distributed as
  `.dcti` and `.dctx` move from the Dictionaries category to Commentaries
  without altering the module.
- **Harmonies**: the navigable unit is the section. Each entry groups all the
  references in `Parts` (no duplicate records), cleans the RTF from
  `Section.Title` and uses a single section `ref`. The FTS5 index no longer
  keeps only the last reference of each `(section, part)`.
- **Reindexing on metadata changes**: if a scan changes a module's type,
  structure or entry count, its content index is left `pending` so it can be
  rebuilt with the new indexable unit.

## 0.4.5 — 2026-11-12

### Added

- **Interactive map and illustration viewer (`ImageViewer`)**: smooth
  mouse-wheel zoom, hand drag (pan), floating buttons for zoom in/out/100%/fit
  to window, and full-screen display in a dialog.
- **Book category and detection (`book`)**: a heuristic that distinguishes
  `Reference` tables containing cross-references (`reference`) from literary
  works and treatises with sequential chapters (`book`).
- **Heuristic classification of TWM modules**: `.twm` modules are reclassified
  according to their real content as dictionaries, books or topics, ending
  their status as an outcast category.
- **Magnifier icon on the Search tab**: crisp vector rendering in
  `ColoredTabBar` that adapts to the theme palette.
- **Hiding of system/empty modules**: modules without entries or UI modules
  (`headings`, `localize`) are not shown in the sidebar by default, with an
  option under *View → Show files without content / unclassified*.

### Changed

- **Visual consistency in filters**: the Type and Language buttons now sit
  together in the layout with the same style, typography, padding and borders
  as the Group selectors.
- **Semantic theme tokens**: `Palette` gains `success`, `error` and `strong` to
  unify state colors in the resource tree and biblical text while respecting
  the light and dark themes.
- **Compact close buttons**: the Commentary and Lexicon panels use discreet
  circular ✕ buttons (`#closeButton`).

## 0.4.4 — 2026-11-12

### Fixed

- **Tooltips**: the inner `QTextBrowser` is replaced by a widget that paints a
  `QTextDocument` directly. The global QSS padding no longer clips the
  viewport, height is measured against the real width, and a safety bottom
  margin keeps the last line (including descenders) from being cut off or
  half-visible.
- **Hebrew in lexicon tooltips**: `StrongIndex.tooltip()` preserves the
  module's line breaks (Hebrew word, transliteration and definition). Each line
  is an independent block and the Hebrew word is shown at heading size, without
  RTL dragging the rest of the text.
- **Citations**: enabling the collection no longer hides the book/chapter
  combos or the navigation arrows. The Bible can always be restored with them
  or with ↩.
- **Parallel view**: the checkbox shows a checkmark drawn by `CheckMarkStyle`,
  in addition to the accent color when checked.
- **Default icon**: the icon from the "About" dialog
  (`esword4linux-about.png`) is used, and `esword4linux.png` plus the hicolor
  16–512 sizes are regenerated.

### Changed

- The **Strong** button and panel are renamed to **Lexicon**.
- **Resources**: "Filter" is now a full-width section title, like "Group", with
  vertical spacing separating both control blocks.
- **Default resources folder**: updated to follow the renamed corpus folder.
  This affects the initial `Settings` value and the corpus-dependent tests.

### Tests

- 175 tests collected: 169 passing and 6 skipped because the current corpus
  does not include those modules. Widget coverage is added in `offscreen` mode
  for tooltips (height, Hebrew, lines), checkmark, the Resources organizer and
  citation mode, without depending on `pytest-qt`.

## 0.4.3 — 2026-11-11

### Fixed

- **Standardized tooltips**: body without empty lines or HTML remnants, one
  line per verse, height measured from the real layout and last line not cut
  off. Residual native tooltips were removed.
- **Orphan tags**: stray `</p>` tags in some Bible modules no longer split a
  verse into two blocks (they caused the vertical gap).
- **Recoverable panels**: the dictionary term list uses a vertical `‹/›` handle
  like Resources, with a minimum width and persisted state.
- **Strong/commentaries** apply the material change instantly, without pressing
  "Open".
- **Search**: Enter on a reference navigates directly to the Bible.
- **Bible**: no vertical chapter arrows; the parallel combo is hidden when the
  parallel view is unchecked; the checkbox has contrast in dark mode. The
  "Citations" button and the panel-hide arrow were removed; search uses the
  selection or, failing that, the current reference.
- **Translation combo**: non-editable drop-down; opening it shows all versions
  grouped by language.
- **"Tab A"**: automatic names are recalculated when the language changes and
  menus are retranslated live.
- **Icon**: the checkerboard/card background is removed from the WebP and a PNG
  with real transparency is generated; hicolor is regenerated from the clean
  icon.

### Added

- **Resources organizer**: up to three grouping levels (type/language/work) and
  multiple filters by type and language, persisted.
- **Multiple-citation box** in the Bible toolbar itself: pressing Enter makes
  the collection replace the chapter view (also in the parallel view), and the
  Bible can be restored with ↩.
- Help tooltips on the main controls.

## 0.4.2 — 2026-11-11

### Fixed

- **Tooltip height**: calculated from the document's real layout plus the
  frame's margins/borders; the last line is no longer cut off.
- **Unrecoverable side panels**: the resources panel has a 240 px minimum plus
  a handle, and its splitter is not collapsible. The dictionary/lexicon term
  list has a 220 px minimum and an always-visible `☰` button to hide/restore it
  (state and width persisted).
- **Stale Strong/commentary tooltips**: switching lexicon or commentary
  invalidates the `RichBrowser` and `_comments_cache` caches, regenerates the
  chapter notes and applies the change without pressing "Open".
- **Language detection**: title/abbreviation, file marker, content sample and
  native alphabets are prioritized; author names that confused Spanish with
  English were removed. `METADATA_VERSION` forces a metadata rescan to update
  the existing catalog.
- **Dark theme contrast**: stronger background steps, more visible borders and
  alternating rows in trees/lists.

### Added

- **Third "By language" view** in Resources, with i18n labels and groups by
  `module.language`.
- **Translation combo grouped by language and sorted**; opening it shows every
  version. The parallel view uses the same grouping.
- **New default icon** `esword4linux2.webp`; `make desktop` generates the
  hicolor PNGs from that WebP. The "About" dialog keeps its logo.
- Tests for tooltip height, contrast, languages, translation filtering and
  recoverable panels.

## 0.4.1 — 2026-11-11

### Fixed

- **Bibliography tooltips**: width now adapts to the text (up to 600 px) and
  the header shows only the reference or lexicon abbreviation, not the work's
  long title. Passages show the full text (no `snippet`) and chapters/ranges
  are capped at **10 verses** with a notice about the rest. Strong entries are
  capped at 2500 characters, with a notice to open the full entry in the Strong
  panel.
- **The Bible uses the full horizontal width**: the side `stretch` spacers that
  left ~17% of the panel as margin were removed.
- **Book and passage normalization**: the book and alias table moves to
  `core/books.yaml` (Spanish/English/French/Portuguese names). It recognizes
  `I/II/III`, `Primera/Segunda/Tercera`, `1ª/1a/1ra` prefixes, abbreviations
  such as `Luk`, `Jhn`, `Deu`, `Pro`, `Amo`, `Rth`, `Ezk`, `Mrk`, separators
  like `Jn 3,16` and lists like `Ex. 4:14, 27-30` / `He. 5.4; 7.11`. `<ref>`
  elements with lists are split into per-sub-reference links. Books missing
  from the 1–73 numbering (`1 Esdras`, `3 Macc`) are not linked to another
  book.

### Added

- `PyYAML>=6` and ADR-0002; `skills/book-aliases.md` documents the schema.
- Tests for formats, continuations, multi-word names, the verse cap and tooltip
  width.

## 0.4.0 — 2026-11-10

### Added

- **Sidebar with two views** (`By type` / `By work`), persisted: the
  by-type view helps find a lexicon without knowing which work it belongs to;
  the by-work view groups modules that belong to the same work (text + notes +
  lexicon). The year separates editions, so a 1960 edition is not merged with a
  1995 revision.
- **Custom tooltip** (`TipBubble`): dark card independent of the theme, accent
  border, **maximum width 380 px** and a gold header. It replaces the native
  tooltip, which inherited the panel colors and did not limit width.
- **Tooltips across the whole bibliography**: dictionaries, lexicons and
  commentaries link their citations — both `<ref>` and **plain text**
  (`Neh. 8:15`, `2Co 4:6`) — and show the verse on hover.
- **Selectable default Strong lexicon**: the Strong panel combo lists the
  available Strong lexicons (★ = active) and fixes the one used for tooltips;
  also under **View → Default Strong lexicon**. If the chosen lexicon does not
  cover the requested language (for example a Hebrew-only lexicon when
  `G2316` is requested), it resolves through **automatic fallback** to the
  first candidate containing the entry, and the tooltip indicates which
  lexicon it came from.
- **Automatic legacy codepage detection** (`core/legacy_scripts.py`):
  recognizes cp1253/cp1255 from runs of RTF escapes and fixes Greek in modules
  outside the vendored registry (for example a Greek dictionary module goes
  from `èåïäßäáêôïò` to `θεοδίδακτος`).
- **`tools/deduplicate.py`** plus a duplicates report: a complete report of
  exact duplicates (sha256) and of "same work, different files", with a
  retention policy and reversible quarantine.
- **`make dedup`**.

### Fixed

- **The sidebar would not grow**: it had `setMaximumWidth(460)`; the tree now
  takes all the width it is given.
- **Tabs would not grow when the panel was hidden**: the dock kept its 290 px.
  It is now capped at 16 px and the content recovers the space.
- **Panel handle at half height**: now a fixed size (15×26) aligned to the top.
- **The Bible would not grow horizontally**: the 980 px cap was removed; it now
  fills the width like the commentary area.

### Library

- **Duplicate copies moved to quarantine** with a manifest in
  `_duplicados/manifest-*.json`. The move is reversible.
- The scan **excludes `_duplicados/`**, VCS and hidden folders, and **purges
  from the catalog** modules that no longer exist on disk
  (`ScanResult.removed`).
- Modules whose text had literal pseudo-tags or mojibake in the FTS5 index were
  reindexed.

## 0.3.0 — 2026-11-10

### Added

- **e-Sword pseudo-tags** (`<red>`, `<blu>`, `<grk>`, `<heb>`, `<num>`, `<Pg>`,
  `<T>`, `<trn>`, `<Hebr>`, `<SHE…>`…) converted to semantic HTML. They used to
  appear literally as `</red>` because HTML detection did not recognize them.
- **Legacy Greek/Hebrew**: `font_codepages.py` (cp1253/cp1255) and
  `legacy_translit.py` are wired to the module stem. A Greek dictionary module
  goes from `ἀðüèåóéò` to `ἀπόθεσις`. The vendored files are not touched.
- **Tooltips**: notes and references resolve their text when painted (native
  `title` attribute tooltip); Strong numbers are resolved on hover with a cache
  (`RichBrowser`, 180 ms).
- **Clicking a note marker** opens the commentary if it was closed, jumps to
  the module paired with that Bible, scrolls to the note and keeps focus on the
  verse.
- **Clicking a Strong number** switches the bottom panel to **Strong** with the
  full entry (lexeme, transliteration, morphology).
- **Stacked bottom panel**: `Commentary ⇄ Strong` with a selector in the bar.
- **Automatic, visible Bible↔commentary pairing**: identity
  (tokens/year/abbreviation) plus the **real coverage** of the text's markers.
  When there is no match it does not invent one.
- **Full-color tabs**: `ColoredTabBar` paints the background, bold text when
  selected, a pale tint when not, a padded close button and a browser-style
  **＋** button behind the last tab.
- **Collapsible sidebar** with a handle on its own border (`‹`/`›`).

### Fixed

- False references: `_abbrev()` returned spaces and the substring bonus matched
  any commentary.
- Render cost: notes and references are resolved from the chapter data already
  loaded (zero extra queries per verse).

## 0.2.0 — 2026-11-10

### Changed (UI model)

- **Workspace tabs (`Workspace`)** instead of one tab per module. Each tab
  groups a main resource and, if it is a Bible, its own parallel Bible and its
  own commentary. Automatic names "Tab A/B/C…", assignable color and renaming
  from the context menu. Full persistence of the group (translation, parallel,
  commentary, heights).
- **Commentary in its own panel**, at the bottom with a vertical split (~28%),
  instead of embedded between verses.
- **Selecting a resource no longer opens a tab**: it loads as the main resource
  of the active tab. Creating a tab is explicit (`＋`, `Ctrl+T`).
- **Parallel and commentary only with Bibles.** A dictionary no longer shows
  Bible controls (the "dictionary parallel view" is gone).
- **"Read in full" opens a dialog**, not a tab.

### Added

- **A single click loads the resource** in the sidebar; clicking a category
  collapses/expands it.
- **Hideable resources panel**: `Ctrl+B`, *View → Resources panel* menu and a
  `☰` button next to the tabs; the state is persisted.
- **Application icons**: flat icon (window, launcher, hicolor 16–512 px) and
  illustrated icon (*About* dialog). Installation with `make desktop`.
- **`make encrypted` / Index menu**: decrypts and indexes all encrypted modules
  at once so they are ready to use.
- **Commentaries with the modern schema**: support for `.cmtx` with
  `Verses(ChapterBegin, ChapterEnd, VerseBegin, VerseEnd)` in addition to the
  old `VerseCommentary`. It used to fail with "no such column: Chapter".
- Regression tests for both commentary schemas (50 in total).

### Fixed

- The commentary panel did not refresh because `isVisible()` is false before
  the window is shown; it now depends on the toggle.
- The fixed "Search" tab no longer shows an inert close button.

## 0.1.0 — 2026-11-10

First working version.

### Added

- **Native e-Sword module reader** (`core/esword/module.py`): SQLite
  `mode=ro`, structure detection by tables (11 types), normalized metadata,
  pages by type and direct queries (`bible_chapter`, `page_by_ref`,
  `chapter_comments`).
- **SQLitePlus decryption** with Twofish-128-ECB (vendored core, GPL-3.0).
  Verified against an encrypted Bible module.
- **Catalog** (`core/catalog.py`): incremental scan of the resources folder,
  classification by structure, sha1 fingerprint and duplicate detection,
  persistent indexing state.
- **FTS5 index** (`core/store.py`, `core/indexer.py`): `page` table with
  external content, `remove_diacritics 2`, synchronization triggers, prefix
  search and AND→OR fallback. Indexing on demand by category.
- **Parallel decryption** with `ProcessPoolExecutor` for encrypted Bibles:
  109 s → ~13 s for a large encrypted Bible.
- **Unified search** (`core/search.py`): reference (`John 3:16`), Strong
  (`G2316`) and free text, with intent detection.
- **PySide6 UI**: collapsible category sidebar, closable and reorderable tabs,
  Bible with book/chapter navigation, parallel view of two translations,
  commentaries inline under each verse, generic viewer for 10 module types,
  search with grouped results and highlighting.
- **Light/dark themes** and serif typography for Scripture.
- **es/en i18n** through JSON catalogs, Spanish by default.
- **Persistence** of geometry, open tabs, translation and theme.
- **Base pre-index** on first start: a reference Bible, a second translation
  and its commentary in about 20 s.
- **Packaging**: `run.sh`, `Makefile`, `.desktop`, `pyproject.toml`.
- **48 tests** (`make test`).
- **Documentation**: `AGENTS.md`, 7 skills, architecture, e-Sword format.

### Notes

- A resources folder can mix encrypted modules with plain SQLite ones; the app
  opens both.
- `content.db` is regenerable; `catalog.db` can be rebuilt with a rescan.
