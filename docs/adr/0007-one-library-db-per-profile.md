# ADR 0007 — One `library.db` per profile

## Status

Accepted for v0.8.0.

## Context

The 0.5–0.7 releases kept catalog metadata in `catalog.db` and pages/FTS in
`content.db`. Phase 5B tried to coordinate the pair with `pair_id`,
generations, JSON state and recoverable migrations. That machinery is
disproportionate for indexes that can be rebuilt from the original modules.

## Decision

Each local profile owns one SQLite database, `library.db`, containing the
catalog, module identity, availability, pages and FTS5 index. An indexing
operation updates the module row, pages, FTS triggers and indexed revision in
one transaction. Profiles are registered in `profiles.json`; personal
preferences and the modules folder live in `config.json`; `library.db` carries
its own profile UUID and environment in `meta`.

## Consequences

- SQLite supplies atomicity, WAL concurrency and recovery; no pair protocol is
  needed.
- Old `catalog.db`/`content.db` files are read-only transition inputs and are
  never modified.
- Indexes remain reconstructible; configuration survives a lost database.
- The database may be moved with SQLite's backup API; the old file is kept
  until the move is verified.
