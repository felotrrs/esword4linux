# Testing — conventions for the suite

The suite must be **hermetic**: no real modules, no real user configuration, no
network, no writes outside `tmp_path`. It runs with `make test` on a machine
that has never opened an e-Sword module.

## Structure

| Area | File |
|---|---|
| Books, references, pairing, Strong | `tests/test_books.py`, `test_matching.py`, `test_refchain.py` |
| Modules, decryption, text | `test_module.py`, `test_decrypt.py`, `test_text.py`, `test_rich_text.py` |
| Search engine and index | `test_pipeline.py`, `test_search_filters.py` |
| UI (offscreen Qt) | `test_ui_layout.py`, `test_main_window.py`, `test_commentary_selector.py`, `test_compare_ui.py`, `test_gui_isolation.py` |
| Isolation (Phase 4C) | `test_isolation_4c.py` (R01–R15, real subprocess/race) |
| Identity and single library | `test_identity_5b.py` (I01–I20/A), `test_library_db.py` |
| Profiles and storage (5R) | `test_profiles_v08.py`, `test_cleanup_v08.py`, `test_updates_v08.py`, `test_transition_v08.py` |
| Packaging, licensing, icons | `test_licensing.py`, `test_about_license.py`, `test_icons.py` |
| Release CI/security | `test_release_validation.py` (tags, destination, artifacts, workflow permissions) |

## Hermetic rules

1. **Never touch the user's configuration.** `tests/conftest.py` creates an
   exclusive TEST session before any `Settings` object. The session root is the
   test's private `tmp_path` (verified empty and 0700), carries
   `.esword4linux-test-session` with a random token and a TEST profile marker in
   its XDG config/cache roots, and exports `ESWORD4LINUX_TEST_ROOT` /
   `ESWORD4LINUX_TEST_SESSION`. The autouse `isolated_user_config` fixture gives
   every test its own session and cleans it up with `cleanup_test_session()`.
   Subprocesses inherit the same environment deliberately; an unrelated
   process that reuses the paths without the token is rejected. Keep the
   fixture autouse. Standalone harnesses use `create_test_session()` /
   `temporary_test_context()` and `session_environ()`; never invent a bare
   temporary XDG root.
2. **Synthetic modules only.** Build them in `tmp_path` with `sqlite3` (see
   `_make_bible()` in `test_search_filters.py` and `test_compare_sqlite.py`).
   They are never committed and never written to the user's modules folder.
   `.gitignore` blocks the real extensions on purpose.
3. **Real corpora are opt-in.** Tests that need a real library use the
   `corpus_context` / `corpus_catalog` fixtures and `requires_corpus`, which
   **skip** when `ESWORD4LINUX_TEST_CORPUS` is unset. Never read the
   developer's cache from a test.
4. **A synthetic catalog row is enough** for metadata tests: insert into the
   `module` table (see `populated_settings` in `conftest.py`); use
   `ContentStore.add_pages()` to fill the FTS5 index with controlled bodies.

## Qt tests

```python
pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

@pytest.fixture()
def app():
    return QApplication.instance() or QApplication([])
```

- Show the widget (`resize` + `show`) before asserting visibility or geometry;
  `isVisible()` is false while the parent chain is hidden.
- `app.processEvents()` does not fire `QTimer`s: wait explicitly.
- **Workers:** a `QThread` result arrives asynchronously. Use the explicit
  `_wait_lists(view, app)` loop (bounded, `processEvents` + a short sleep) or a
  `QSignalSpy`; never a fixed `sleep` as the only synchronisation.
- **Count what matters:** to prove that typing does not search, monkeypatch the
  engine and assert the call list (`counted_search` fixture) instead of
  inspecting the UI text only.
- **Prefer widget state over pixels.** Assert `isEnabled()`, `currentData()`,
  object names and layout membership. Geometric checks are fine when they are
  *relative* (same line, same order, same width) and not absolute coordinates.
- **A full-window test must restore process-global Qt/i18n state.** The
  application font, the active i18n locale and the check-style theme outlive a
  `MainWindow`. `test_gui_isolation.py` saves/restores them so later widget
  geometry tests are not affected by theme or label-width changes.

## What every change needs

- A **regression test** for the behaviour, not for the implementation.
- A **bug** gets a test that fails before the fix (reproduce, then fix).
- **New filters/modes:** engine tests with a synthetic index, plus UI tests for
  the enablement, the mutual exclusion and the `SearchFilters` payload.
- **New UI areas:** the narrow-window behaviour (everything visible, wrapped in
  reading order) and the disabled state.
- **New path/profile/TEST behavior:** add a negative test, not only a happy
  path. Use a real subprocess for session inheritance and a real
  `multiprocessing` barrier for marker races. `test_isolation_4c.py` is the
  reference (R01–R15): foreign session reuse, cache confinement, symlinked DB
  targets, unmarked historical indexes, incompatible ancestor markers, marker
  creation failure, concurrent ownership, captured environment, explicit
  contexts and PROD historical compatibility.
- **New identity/persistence behavior:** use `test_identity_5b.py` and `test_library_db.py` as the reference. Cover rename/move/alias, path reuse/name swap/ambiguity, selective hashes,
  transactional replacement, interruption/recovery, sidecars and captured HOME. Never
  certify a legacy index as verified without evidence; never use a global ID
  offset for orphans.
- The **full suite** stays green: at the time of writing (2026-12-14),
  `803 passed, 36 skipped, 12 warnings` without a corpus. The warnings are the
  pre-existing multiprocessing `fork()` `DeprecationWarning`s in the crypto
  tests; they remain pending classification. Of the passes, 56 are the
  remediation regression tests for reference navigation, module-cache
  recovery, session restore, early image rejection, semantic reference
  validation, navigation atomicity and HTML tokenisation; the PR5 tests add
  policy/fallback/equivalence/concurrency coverage in
  `test_native_crypto_activation.py`, `test_crypto_integration.py` and
  `test_crypto_fork_locks.py` (fork-lock reset, initialisation publication and
  process-pool exception propagation).
- Run the suite with each crypto policy:
  `ESWORD4LINUX_NATIVE_CRYPTO=off|auto|required make test`. The autouse
  `isolated_crypto_policy` fixture resets the process cache between tests;
  tests that simulate a missing/incompatible library set their policy
  explicitly and never count a skip as a pass.
- Reference and session regressions live in
  `tests/test_reference_ui_state.py`, `tests/test_module_cache_recovery.py`,
  `tests/test_reference_semantics.py` and
  `tests/test_navigation_atomicity.py`; they drive real clicks/selection and
  assert the complete state, not only the renderer output.
- `tools/startup_diagnose.py` is the opt-in real-library startup probe; it
  records phase timings/counters only, never content or keys.

## QA adversarial library

The permanent synthetic QA library lives in `qa/`:

- `qa/cases.py` is the canonical case definition (controls, references,
  images, encrypted faults and `.mapx` cases).
- `qa/generate.py` writes deterministic `.refx`, `.mapx` and `.bblx` fixtures
  into `qa/modules/` (Git-ignored).
- `tests/test_qa_modules.py` checks reproducibility, limit boundaries, expected
  image/reference outcomes and that the Debian package does not install them.
- `qa/audit.py` / `qa/ui_audit.py` compare the same fixtures against a baseline
  and the hardened tree without using the owner's library.

Keep generated modules out of Git and out of packaging. The QA library is
manual-testing infrastructure, not a substitute for the deterministic worker
tests.

## Naming

- One sentence docstring per test file, one line per test when the name is not
  enough.
- `test_<behaviour>_<condition>`: `test_typing_does_not_search`,
  `test_book_range_restricts_the_search`, `test_first_launch_populates_the_commentary_selector`.
- Fixtures that build data are named after what they build (`env`, `view`,
  `make_window`, `corpus_context`).

## Related

- `skills/design.md` — what the UI tests must assert.
- `skills/search-index.md` — the engine and filter semantics.
- `skills/performance.md` — measuring instead of assuming.
