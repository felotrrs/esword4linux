"""Catalog of the resources folder.

Scans the selectable folder, classifies each module by its SQL structure and
stores metadata in `catalog.db`. The scan is incremental: if a file has not
changed (mtime + size) it is not opened again.

Nothing is ever written to the resources folder.
"""

from __future__ import annotations

import hashlib
import html as _html
import os
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .esword.module import ESWORD_EXTS, EswordModule
from .identity import (
    FileChangedDuringRead,
    FileSnapshot,
    canonical_path,
    legacy_uid,
    new_uid,
    quick_signature,
    sha256_file,
)
from .library import LibraryDB, SchemaVersionError


KIND_LABELS = {
    "bible": ("Biblias", "Bibles"),
    "commentary": ("Comentarios", "Commentaries"),
    "dictionary": ("Diccionarios", "Dictionaries"),
    "lexicon": ("Léxicos", "Lexicons"),
    "book": ("Libros", "Books"),
    "devotion": ("Devocionales", "Devotionals"),
    "topic": ("Tópicos", "Topics"),
    "reference": ("Referencias", "References"),
    "harmony": ("Armonías", "Harmonies"),
    "maps": ("Mapas", "Maps"),
    "twm": ("TWM", "TWM"),
    "unknown": ("Sin clasificar", "Unclassified"),
}

# Folders that are never indexed (duplicate quarantine, VCS, junk).
EXCLUDED_DIRS = {
    "_duplicados", ".git", "__pycache__", ".cache", ".trash", ".Trash-1000",
    "System Volume Information", "$RECYCLE.BIN", "lost+found",
}

# e-Sword system/localization files that are not study modules:
# `headings.*` are Bible headings and `localize.lanx` the language tables of
# the e-Sword application. They have no navigable content.
EXCLUDED_FILES = {
    "headings.es", "headings_en.en", "headings_fr.fr", "headings_pt.pt",
    "localize.lanx",
}

KIND_ORDER = [
    "bible", "commentary", "dictionary", "lexicon", "book", "devotion", "topic",
    "reference", "harmony", "maps", "twm", "unknown",
]

# Role of a module within a work (for the "By work" view).
ROLE_LABELS = {
    "bible": ("Texto", "Text"),
    "commentary": ("Notas", "Notes"),
    "dictionary": ("Diccionario", "Dictionary"),
    "lexicon": ("Léxico", "Lexicon"),
    "book": ("Libro", "Book"),
    "devotion": ("Devocional", "Devotional"),
    "topic": ("Tópicos", "Topics"),
    "reference": ("Referencia", "Reference"),
    "harmony": ("Armonía", "Harmony"),
    "maps": ("Mapas", "Maps"),
    "twm": ("TWM", "TWM"),
    "unknown": ("Otro", "Other"),
}


def work_key(title: str) -> str:
    """Base key for grouping by work (normalized title, without year or accents)."""
    text = unicodedata.normalize("NFD", (title or "").lower())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    text = re.sub(r"\(\s*\d{4}\s*\)", " ", text)
    text = re.sub(r"\b(1[89]\d{2}|20\d{2})\b", " ", text)
    text = re.sub(r"[^a-z0-9ñ]+", " ", text).strip()
    return re.sub(r"\s+", " ", text)


def work_year(title: str) -> str:
    match = re.search(r"\b(1[89]\d{2}|20\d{2})\b", title or "")
    return match.group(1) if match else ""

# Version of the metadata block that depends on language and type detection.
# Changing it makes the next scan reprocess all modules (without touching
# content indexes).
METADATA_VERSION = "2026-11-15-clasificacion"

LANGUAGE_ORDER = ["es", "en", "fr", "pt", "de", "it", "la", "grc", "hbo", "und"]

_FILENAME_LANG = {
    "es": "es", "spa": "es",
    "en": "en", "eng": "en",
    "fr": "fr", "fra": "fr",
    "pt": "pt", "por": "pt",
    "grc": "grc", "greek": "grc",
    "hbo": "hbo", "hebrew": "hbo",
}

_LANG_WORDS = {
    # Function words and distinctive editorial vocabulary. Book and author
    # names are excluded: they are shared proper nouns and added noise
    # (e.g. «John Strange» looked English).
    "es": frozenset("""
        el la los las de del que y a en un una unos unas al se con por para su
        sus lo como mas pero este esta estos estas entre cuando muy sin sobre
        tambien me hasta hay donde quien desde todo todos nos durante uno les ni
        contra otros ese eso ante ellos esto mi mis tu tus ella estar estoy estas
        estamos estan nuestro nuestra nuestros nuestras vuestro vuestra vuestros
        vuestras esos esas aquel aquella atlas mapa mapas biblia comentario
        diccionario testamento version reina valera espanol sagrada escritura
        evangelio cristo cristiano cristiana iglesia senor dios jesus espiritu
        gracia fe amor vida muerte pecado salvacion doctrina teologia sermon
        sermones bosquejo bosquejos estudio expositor auxiliar biblico devocional
        oracion codigo analisis morfologico glosario nombres notas traduccion
        texto original nuevo nueva antiguo antigua palabra palabras lengua lenguas
        hebreo griego
    """.split()),
    "en": frozenset("""
        the and of to in is that it for with as was on be by this are or from at
        not have had but they you we he she his her their which will would can
        could should may might must about into through these those there what
        when where who how all any both each few more most other some such no nor
        only own same so than too very just holy bible king james english new old
        testament version standard american revised international living amplified
        commentary dictionary lexicon concordance atlas maps devotion daily morning
        evening through gospel christ christian church lord god jesus spirit grace
        faith love life death sin salvation doctrine theology sermon sermons
        study expositor biblical devotional prayer
    """.split()),
    "fr": frozenset("""
        le la les de des du un une et en est que qui dans pour pas sur au aux
        avec ce cette ces il elle ils elles nous vous je tu son sa ses leur leurs
        plus mais ou comme tout tous etre avoir fait dit bible commentaire
        dictionnaire testament version segond ostervald martineau francais sainte
        ecriture evangile christ chretien eglise seigneur dieu jesus esprit grace
        foi amour vie mort peche salut doctrine theologie sermon etude
    """.split()),
    "pt": frozenset("""
        o a os as de do da dos das um uma uns umas e em no na nos nas por para
        com que se ao aos seu sua seus suas ele ela eles elas nos vos eu tu nao
        mais mas como quando onde muito tambem ja foi ser ter esta sao biblia
        comentario dicionario testamento versao almeida portugues sagrada
        escritura evangelho cristo cristao igreja senhor deus jesus espirito
        graca fe amor vida morte pecado salvacao doutrina teologia sermao estudo
        devocional oracao
    """.split()),
    "de": frozenset("""
        der die das und in den von zu mit sich des auf fur ist im dem nicht ein
        eine als auch an werden aus er hat dass sie nach wird bei einer um am
        sind noch wie einem uber einen so zum war haben nur oder aber vor zur bis
        mehr durch man sein wurde sei welche bibel kommentar worterbuch testament
        version luther elberfelder schlachter deutsch heilige schrift evangelium
        christ christlich kirche herr gott jesus geist gnade glaube liebe leben
        tod sunde erlosung lehre theologie predigt studie
    """.split()),
    "it": frozenset("""
        il lo la i gli le di del della dei delle un uno una e ed in nel nella per
        con su che chi non piu ma come quando dove molto anche gia fu essere avere
        questo questa questi queste suo sua loro bibbia commentario dizionario
        testamento versione riveduta luzzi diodati italiano sacra scrittura
        vangelo cristo cristiano chiesa signore dio gesu spirito grazia fede
        amore vita morte peccato salvezza dottrina teologia sermone studio
    """.split()),
    "la": frozenset("""
        et in est non ad de cum per qui quae quod ut si sed a ab ex hoc haec id
        eius eorum christus deus dominus spiritus sanctus biblia testamentum
        vulgata latin latina
    """.split()),
}


def _filename_language(filename: str) -> str:
    """Last language marker in the filename (``_es``, ``_en``…)."""
    suffix = Path(filename).suffix.lower().lstrip(".")
    if suffix in _FILENAME_LANG:
        return _FILENAME_LANG[suffix]
    tokens = [t for t in re.split(r"[_\-. ]+", Path(filename).stem.lower()) if t]
    for token in reversed(tokens):
        if token in _FILENAME_LANG:
            return _FILENAME_LANG[token]
    return ""


def _language_counts(text: str) -> dict[str, int]:
    counts = {code: 0 for code in LANGUAGE_ORDER}
    # e-Sword descriptions may carry HTML with lang="es-ES"; their
    # attributes are not content text.
    clean = _html.unescape(re.sub(r"(?is)<[^>]+>", " ", text or ""))
    clean = unicodedata.normalize("NFD", clean)
    clean = "".join(ch for ch in clean if unicodedata.category(ch) != "Mn")
    low = clean.lower()
    # 1–2 letter words overlap between languages ("a", "de", "es"…).
    tokens = [t for t in re.findall(r"[^\W\d_]+", low, flags=re.UNICODE)
              if len(t) >= 3]
    token_set = set(tokens)
    for code, words in _LANG_WORDS.items():
        hits = token_set & words
        if hits:
            counts[code] += sum(tokens.count(word) for word in hits)
    # Typographic marks and alphabets.
    if re.search(r"[áéíóúñ¿¡]", low):
        counts["es"] += 2
    if re.search(r"[ãõç]", low):
        counts["pt"] += 2
    if re.search(r"[œ]", low):
        counts["fr"] += 2
    if re.search(r"[äöüß]", low):
        counts["de"] += 2
    letters = [ch for ch in text if ch.isalpha()]
    if letters:
        greek = sum(1 for ch in letters if "\u0370" <= ch <= "\u03ff"
                    or "\u1f00" <= ch <= "\u1fff")
        hebrew = sum(1 for ch in letters if "\u0590" <= ch <= "\u05ff")
        if greek / len(letters) >= 0.25:
            counts["grc"] += 20
        if hebrew / len(letters) >= 0.25:
            counts["hbo"] += 20
    return counts


def detect_language(title: str, abbreviation: str, filename: str,
                    description: str = "", sample: str = "",
                    allow_original: bool = True) -> str:
    """Module language: metadata + filename and, if needed, a sample.

    The order of the signals is deliberate: a title such as «Spanish
    Reina-Valera» is in Spanish even if it contains English words. Author names
    («Smith», «Strong») are **not** a language signal.
    """
    # e-Sword's description may be a huge license HTML in another language; it
    # is not a reliable signal of the content. Title + abbreviation are.
    meta = f"{title} {abbreviation}"
    counts = _language_counts(meta)
    low_meta = _html.unescape(re.sub(r"(?is)<[^>]+>", " ", meta)).lower()
    marker = _filename_language(filename)
    if marker:
        # Secondary hint: it must not override a title clearly in another language.
        counts[marker] += 1
    sample_counts = _language_counts(sample) if sample else {}
    if sample:
        for code, value in sample_counts.items():
            counts[code] += min(value, 60)
    # Original languages: the title is the only signal in encrypted modules
    # (a sample cannot be read without decrypting them). If the sample is already
    # clearly Spanish/English/etc., Greek/Hebrew is not forced by the title.
    if allow_original:
        if re.search(r"\b(greek|griego|septuagint|lxx|textus receptus|byzantine|gnt)\b",
                     low_meta):
            counts["grc"] += 24
        if re.search(r"\b(hebrew|hebreo|tanach|tanakh|masoretic|bhs|biblia hebraica)\b",
                     low_meta):
            counts["hbo"] += 24
    best = max(LANGUAGE_ORDER, key=lambda code: (counts.get(code, 0),
                                                -LANGUAGE_ORDER.index(code)))
    if counts.get(best, 0) <= 0:
        return marker or "und"
    return best


def _fingerprint(path: Path, size: int) -> str:
    h = hashlib.sha1(str(size).encode())
    try:
        with open(path, "rb") as fh:
            h.update(fh.read(65536))
    except OSError:
        pass
    return h.hexdigest()


@dataclass
class ScanResult:
    total: int = 0
    added: int = 0
    updated: int = 0
    skipped: int = 0
    errors: int = 0
    removed: int = 0
    seconds: float = 0.0
    complete: bool = True


class Catalog:
    def __init__(self, db: LibraryDB | str | Path, *, create: bool = True):
        if isinstance(db, LibraryDB):
            self.library = db
            self._owns = False
        else:
            self.library = LibraryDB(db, create=create)
            self._owns = True
        self.db_path = self.library.path
        self.conn = self.library.conn
        try:
            self.conn.execute(
                "UPDATE module SET kind = 'dictionary' WHERE kind = 'twm' "
                "AND (lower(title) LIKE '%diccionario%' OR lower(rel_path) LIKE '%diccionario%')"
            )
            self.conn.commit()
        except Exception:
            pass

    def close(self) -> None:
        if self._owns:
            self.library.close()

    # ── scanning ─────────────────────────────────────────────────────────
    def _ensure_library(self, root: Path, root_real: Path) -> str:
        row = self.conn.execute(
            "SELECT uid FROM library WHERE root_real=?", (str(root_real),)
        ).fetchone()
        now = time.time()
        if row is None:
            # A fully moved library (old root gone, same relative modules)
            # keeps its library identity. A second copy with the old root
            # still present remains a distinct library.
            candidates = []
            for lib in self.conn.execute(
                "SELECT uid, root_real FROM library WHERE root_real != ?",
                (str(root_real),),
            ):
                old_root = Path(lib["root_real"])
                if old_root.exists():
                    continue
                rels = [
                    r[0] for r in self.conn.execute(
                        "SELECT rel_path FROM module WHERE library_uid=?",
                        (lib["uid"],),
                    )
                ]
                if rels and all((root / rel).is_file() for rel in rels):
                    candidates.append(lib["uid"])
            if len(candidates) == 1:
                uid = candidates[0]
                self.conn.execute(
                    "UPDATE library SET root_real=?, root_display=?, "
                    "status='available', last_seen_at=? WHERE uid=?",
                    (str(root_real), str(root), now, uid),
                )
            else:
                uid = new_uid()
                self.conn.execute(
                    "INSERT INTO library(uid, root_real, root_display, status, "
                    "created_at, last_seen_at) VALUES(?,?,?,?,?,?)",
                    (uid, str(root_real), str(root), "available", now, now),
                )
        else:
            uid = row["uid"]
            self.conn.execute(
                "UPDATE library SET root_display=?, status='available', "
                "last_seen_at=? WHERE uid=?",
                (str(root), now, uid),
            )
        self.set_meta("active_library_uid", uid)
        return uid

    def scan(self, resources_dir: str | Path, progress=None) -> ScanResult:
        """Scan metadata without deleting identities or indexed content.

        A complete scan marks unseen modules unavailable. An empty, partial or
        erroring scan never purges. Content pages are never deleted here.
        """
        with self.library.writer_lock():
            return self._scan_locked(resources_dir, progress)

    def _scan_locked(self, resources_dir: str | Path, progress=None) -> ScanResult:
        root = Path(resources_dir)
        started = time.time()
        result = ScanResult()
        if not root.is_dir():
            raise FileNotFoundError(f"resources folder does not exist: {root}")
        root_real = canonical_path(root)
        library_uid = self._ensure_library(root, root_real)
        walk_errors: list[str] = []
        raw_files = sorted(self._walk_modules(root, walk_errors))
        # A symlink and its target resolve to the same canonical file. Keep a
        # single primary entry, preferring the real file when both are inside
        # the library, so a fresh scan never inserts the same path twice.
        files_by_canonical: dict[str, Path] = {}
        for candidate in raw_files:
            key = str(canonical_path(candidate))
            chosen = files_by_canonical.get(key)
            if chosen is None:
                files_by_canonical[key] = candidate
            elif chosen.is_symlink() and not candidate.is_symlink():
                files_by_canonical[key] = candidate
        files = sorted(files_by_canonical.values())
        result.errors += len(walk_errors)
        result.total = len(raw_files)
        result.skipped += len(raw_files) - len(files)
        force_meta = self.needs_metadata_refresh()
        existing = [dict(r) for r in self.conn.execute("SELECT * FROM module")]
        active_existing = [
            r for r in existing
            if r.get("library_uid") in (library_uid, None)
        ]
        by_path = {canonical_path(r["path"]): r for r in existing}
        by_revision: dict[str, list[dict]] = {}
        for row in existing:
            if row.get("revision_hash"):
                by_revision.setdefault(row["revision_hash"], []).append(row)
        alias_rows = {
            (a["path"], a["rel_path"]): a["module_id"]
            for a in self.conn.execute(
                "SELECT path, rel_path, module_id FROM module_alias "
                "WHERE library_uid=?",
                (library_uid,),
            )
        }
        seen: set[int] = set()
        stat_errors = 0
        probe_errors = 0

        def record(row: dict, path: Path, stat, meta: dict, revision: str,
                   quick: str, status: str, identity_state: str,
                   evidence: str) -> None:
            rel = str(path.relative_to(root))
            self.conn.execute(
                "UPDATE module SET path=?, rel_path=?, filename=?, ext=?, "
                "structure=?, kind=?, title=?, abbreviation=?, language=?, "
                "encrypted=?, entries=?, size=?, mtime=?, mtime_ns=?, "
                "ctime_ns=?, fingerprint=?, revision_hash=?, quick_sig=?, "
                "library_uid=?, uid=COALESCE(uid, ?), availability='available', "
                "availability_at=?, identity_state=?, identity_evidence=?, "
                "index_status=? WHERE id=?",
                (
                    str(canonical_path(path)), rel, path.name,
                    path.suffix.lower(), meta["structure"], meta["kind"],
                    meta["title"], meta["abbreviation"], meta["language"],
                    meta["encrypted"], meta["entries"], stat.st_size,
                    stat.st_mtime, stat.st_mtime_ns, stat.st_ctime_ns,
                    _fingerprint(path, stat.st_size), revision, quick,
                    library_uid, row.get("uid") or new_uid(), time.time(),
                    identity_state, evidence, status, row["id"],
                ),
            )
            self._remember_alias(row["id"], library_uid, path, root, "canonical")
            updated_row = self.conn.execute(
                "SELECT * FROM module WHERE id=?", (row["id"],)
            ).fetchone()
            if updated_row is not None:
                by_path[canonical_path(path)] = dict(updated_row)
            seen.add(row["id"])

        def create(path: Path, stat, meta: dict, revision: str, quick: str,
                   uid: str | None = None, identity_state: str = "provisional",
                   evidence: str = "") -> int:
            rel = str(path.relative_to(root))
            cur = self.conn.execute(
                "INSERT INTO module(path, rel_path, filename, ext, structure, "
                "kind, title, abbreviation, language, encrypted, entries, size, "
                "mtime, mtime_ns, ctime_ns, fingerprint, revision_hash, "
                "quick_sig, library_uid, uid, availability, availability_at, "
                "identity_state, identity_evidence, index_status) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(canonical_path(path)), rel, path.name,
                    path.suffix.lower(), meta["structure"], meta["kind"],
                    meta["title"], meta["abbreviation"], meta["language"],
                    meta["encrypted"], meta["entries"], stat.st_size,
                    stat.st_mtime, stat.st_mtime_ns, stat.st_ctime_ns,
                    _fingerprint(path, stat.st_size), revision, quick,
                    library_uid, uid or new_uid(), "available", time.time(),
                    identity_state, evidence, "pending",
                ),
            )
            module_id = int(cur.lastrowid)
            self._remember_alias(module_id, library_uid, path, root, "canonical")
            created_row = self.conn.execute(
                "SELECT * FROM module WHERE id=?", (module_id,)
            ).fetchone()
            if created_row is not None:
                by_path[canonical_path(path)] = dict(created_row)
            seen.add(module_id)
            return module_id

        for i, path in enumerate(files, 1):
            if progress and i % 25 == 0:
                progress(i, len(files), path.name)
            try:
                stat = path.stat()
                snapshot = FileSnapshot.capture(path)
            except OSError:
                result.errors += 1
                stat_errors += 1
                continue
            path_real = canonical_path(path)
            rel = str(path.relative_to(root))
            prev = by_path.get(path_real)
            if prev is None:
                alias_id = alias_rows.get((str(path_real), rel))
                if alias_id is not None:
                    prev = next(
                        (r for r in existing if r["id"] == alias_id), None
                    )
            try:
                meta = self._probe(path)
            except Exception:
                result.errors += 1
                probe_errors += 1
                if prev is not None:
                    self.conn.execute(
                        "UPDATE module SET availability='unreadable', "
                        "availability_at=? WHERE id=?",
                        (time.time(), prev["id"]),
                    )
                    seen.add(prev["id"])
                continue

            if prev is not None:
                same_path = canonical_path(prev["path"]) == path_real
                unchanged = (
                    same_path
                    and prev["size"] == stat.st_size
                    and prev.get("mtime_ns") == stat.st_mtime_ns
                    and prev.get("ctime_ns") == stat.st_ctime_ns
                    and prev.get("availability") == "available"
                    and not force_meta
                )
                if unchanged:
                    result.skipped += 1
                    seen.add(prev["id"])
                    continue
                try:
                    quick = quick_signature(path, snapshot)
                    revision = prev.get("revision_hash")
                    if (
                        not revision
                        or prev.get("quick_sig") != quick
                        or prev["size"] != stat.st_size
                        or prev.get("mtime_ns") != stat.st_mtime_ns
                        or prev.get("ctime_ns") != stat.st_ctime_ns
                    ):
                        revision = sha256_file(path, snapshot)
                except (OSError, FileChangedDuringRead):
                    result.errors += 1
                    probe_errors += 1
                    self.conn.execute(
                        "UPDATE module SET availability='unreadable', "
                        "availability_at=? WHERE id=?",
                        (time.time(), prev["id"]),
                    )
                    seen.add(prev["id"])
                    continue
                if same_path:
                    others = [
                        r for r in by_revision.get(revision, [])
                        if r["id"] != prev["id"]
                    ]
                    if others:
                        self.conn.execute(
                            "UPDATE module SET availability='available', "
                            "availability_at=?, identity_state='ambiguous', "
                            "identity_evidence=? WHERE id=?",
                            (time.time(),
                             "content hash already belongs to another module; "
                             "path reuse/name swap not resolved",
                             prev["id"]),
                        )
                        seen.add(prev["id"])
                        result.updated += 1
                        continue
                    status = prev["index_status"]
                    if revision != prev.get("revision_hash"):
                        status = "stale" if status == "ready" else "pending"
                    state = (
                        "revision_unverified"
                        if revision != prev.get("revision_hash")
                        else "confirmed"
                    )
                    record(
                        prev, path, stat, meta, revision, quick, status,
                        state,
                        "same path; strong hash differs (plausible revision)"
                        if state != "confirmed"
                        else "same path; strong revision check",
                    )
                    result.updated += 1
                    continue
                # A new location is only a move/rename when the bytes match
                # the old revision exactly and the destination is free.
                target_owner = by_path.get(path_real)
                if target_owner is not None and target_owner["id"] != prev["id"]:
                    self.conn.execute(
                        "UPDATE module SET availability='available', "
                        "availability_at=?, identity_state='ambiguous', "
                        "identity_evidence=? WHERE id=?",
                        (time.time(),
                         "destination path belongs to another module; "
                         "rename/swap not resolved",
                         prev["id"]),
                    )
                    seen.add(prev["id"])
                    result.updated += 1
                    continue
                if prev.get("revision_hash") and revision == prev["revision_hash"]:
                    old_path = prev["path"]
                    record(
                        prev, path, stat, meta, revision, quick,
                        prev["index_status"], "moved",
                        "unique exact content hash at a new location",
                    )
                    self._remember_alias(
                        prev["id"], library_uid, Path(old_path), root, "moved_from"
                    )
                    result.updated += 1
                    continue
                create(
                    path, stat, meta, revision, quick, identity_state="ambiguous",
                    evidence="new location with different content hash",
                )
                result.added += 1
                continue

            # No path/alias match: use a unique full-content match for moves,
            # never title/name/size/count.
            try:
                quick = quick_signature(path, snapshot)
                revision = sha256_file(path, snapshot)
            except (OSError, FileChangedDuringRead):
                result.errors += 1
                probe_errors += 1
                continue
            candidates = list(by_revision.get(revision, []))
            reusable = []
            for r in candidates:
                old = Path(r["path"])
                if not old.exists():
                    reusable.append(r)
                else:
                    try:
                        if os.path.samefile(old, path):
                            reusable.append(r)
                    except OSError:
                        pass
            unseen = [r for r in reusable if r["id"] not in seen]
            if len(reusable) == 1 and len(unseen) == 1:
                prev = unseen[0]
                record(
                    prev, path, stat, meta, revision, quick,
                    prev["index_status"], "moved",
                    "unique exact content hash at a new path",
                )
                self._remember_alias(
                    prev["id"], library_uid, Path(prev["path"]), root, "moved_from"
                )
                result.updated += 1
            else:
                create(
                    path, stat, meta, revision, quick,
                    identity_state="confirmed" if not candidates else "ambiguous",
                    evidence=(
                        "new content; unique full hash"
                        if not candidates
                        else "one or more existing modules share this full hash"
                    ),
                )
                result.added += 1

        complete = (
            not walk_errors
            and stat_errors == 0
            and not (not files and active_existing)
        )
        result.complete = complete
        if complete:
            for row in active_existing:
                if row["id"] in seen:
                    continue
                self.conn.execute(
                    "UPDATE module SET availability='missing', availability_at=? "
                    "WHERE id=?",
                    (time.time(), row["id"]),
                )
                result.removed += 1
            self.conn.execute(
                "UPDATE library SET status='available', last_scan_complete=? "
                "WHERE uid=?",
                (time.time(), library_uid),
            )
        else:
            self.conn.execute(
                "UPDATE library SET status=?, last_seen_at=? WHERE uid=?",
                ("incomplete" if walk_errors or stat_errors or not files else "available",
                 time.time(), library_uid),
            )
        self.conn.execute(
            "INSERT INTO scan_run(started_at, finished_at, root_real, mode, "
            "status, files_seen, errors, complete) VALUES(?,?,?,?,?,?,?,?)",
            (
                started, time.time(), str(root_real), "metadata",
                "complete" if complete else "incomplete",
                len(files), result.errors, int(complete),
            ),
        )
        self._mark_duplicates(library_uid)
        self.conn.commit()
        result.seconds = time.time() - started
        self.set_meta("last_scan", time.strftime("%Y-%m-%dT%H:%M:%S"))
        self.set_meta("resources_dir", str(root))
        self.set_meta("metadata_version", METADATA_VERSION)
        return result

    def _remember_alias(self, module_id: int, library_uid: str, path: Path,
                        root: Path, kind: str) -> None:
        try:
            rel = str(path.relative_to(root))
        except ValueError:
            rel = path.name
        self.conn.execute(
            "INSERT INTO module_alias(module_id, library_uid, path, rel_path, "
            "kind, first_seen, last_seen) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(library_uid, path, module_id) DO UPDATE SET "
            "rel_path=excluded.rel_path, kind=excluded.kind, "
            "last_seen=excluded.last_seen",
            (module_id, library_uid, str(canonical_path(path)), rel, kind,
             time.time(), time.time()),
        )

    def _walk_modules(self, root: Path, errors: list[str] | None = None) -> list[Path]:
        """Walks the folder skipping `_duplicados`, VCS and hidden folders."""
        out: list[Path] = []
        errors = errors if errors is not None else []

        def onerror(exc: OSError) -> None:
            errors.append(str(exc))

        for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
            dirnames[:] = [
                d for d in dirnames
                if d not in EXCLUDED_DIRS and not d.startswith(".")
            ]
            for fn in filenames:
                if fn in EXCLUDED_FILES:
                    continue
                path = Path(dirpath) / fn
                if path.suffix.lower() in ESWORD_EXTS and path.is_file():
                    out.append(path)
        return out

    def _purge_missing(self, existing: set[str]) -> int:
        """Legacy helper retained for explicit callers; never used by scan."""
        rows = self.conn.execute("SELECT id, path FROM module").fetchall()
        removed = 0
        for row in rows:
            if row["path"] not in existing:
                self.conn.execute("DELETE FROM module WHERE id=?", (row["id"],))
                removed += 1
        return removed

    @staticmethod
    def _language_sample(mod) -> str:
        """Short content sample to break a language tie.

        Only for readable modules: decrypting every encrypted one just for this
        would cost more than it contributes.
        """
        if mod.encrypted or mod.structure in ("maps", "reference_graphics", "unknown", "twm"):
            return ""
        from .text import to_plain

        parts: list[str] = []
        try:
            for i, page in enumerate(mod.iter_pages()):
                if i >= 2:
                    break
                text = to_plain(page.raw, hint=mod.stem, codepages=mod.codepages).strip()
                if text:
                    parts.append(text[:1200])
        except Exception:
            return ""
        return " ".join(parts)

    def _probe(self, path: Path) -> dict:
        with EswordModule(path) as mod:
            title = mod.title
            abbreviation = mod.abbreviation
            structure = mod.structure
            kind = mod.kind
            # A complete work in the LIBROS/ folder with a reference
            # structure is a book, not a loose cross-reference.
            if structure == "reference" and path.parent.name.lower() == "libros":
                kind = "book"
            # A TWM module whose title reveals that it is a dictionary is
            # cataloged as a dictionary so it does not remain an orphan category
            # (a single item under «TWM»). The module is not modified, only
            # its classification.
            if structure == "twm" and "diccionario" in f"{title} {abbreviation}".lower():
                kind = "dictionary"
            # Some commentaries are distributed with a dictionary schema
            # (one entry per chapter). The structure is still
            # `dictionary`, but in the catalog they are Commentaries.
            if structure == "dictionary":
                identidad = f"{title} {abbreviation}".lower()
                if re.search(r"\b(comentario|commentary)\b", identidad):
                    kind = "commentary"
            return {
                "structure": structure,
                "kind": kind,
                "title": title,
                "abbreviation": abbreviation,
                "language": detect_language(
                    title, mod.abbreviation, path.name,
                    description=mod.description,
                    sample=self._language_sample(mod),
                    allow_original=mod.kind in ("bible", "commentary", "harmony"),
                ),
                "encrypted": int(mod.encrypted),
                "entries": mod.count_entries(),
            }

    def _upsert(self, key, root, path, stat, meta, status) -> None:
        """Compatibility helper for callers that do not supply identity."""
        rel = str(path.relative_to(root))
        uid = new_uid()
        self.conn.execute(
            """
            INSERT INTO module (path, rel_path, filename, ext, structure, kind,
                                title, abbreviation, language, encrypted, entries,
                                size, mtime, mtime_ns, ctime_ns, fingerprint,
                                index_status, uid, availability)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(path) DO UPDATE SET
                rel_path=excluded.rel_path, filename=excluded.filename,
                ext=excluded.ext, structure=excluded.structure,
                kind=excluded.kind, title=excluded.title,
                abbreviation=excluded.abbreviation, language=excluded.language,
                encrypted=excluded.encrypted, entries=excluded.entries,
                size=excluded.size, mtime=excluded.mtime,
                mtime_ns=excluded.mtime_ns, ctime_ns=excluded.ctime_ns,
                fingerprint=excluded.fingerprint, index_status=excluded.index_status,
                availability=excluded.availability,
                uid=COALESCE(module.uid, excluded.uid)
            """,
            (key, rel, path.name, path.suffix.lower(), meta["structure"],
             meta["kind"], meta["title"], meta["abbreviation"], meta["language"],
             meta["encrypted"], meta["entries"], stat.st_size, stat.st_mtime,
             stat.st_mtime_ns, stat.st_ctime_ns, _fingerprint(path, stat.st_size),
             status, uid, "available"),
        )

    def _mark_duplicates(self, library_uid: str | None = None) -> None:
        where = " WHERE library_uid=?" if library_uid else ""
        outer = " AND module.library_uid=?" if library_uid else ""
        params = (library_uid,) if library_uid else ()
        self.conn.execute(f"UPDATE module SET duplicate_of = NULL{where}", params)
        # Exact full hash is strong evidence of equal bytes. The fallback
        # fingerprint remains only for legacy rows without a revision hash.
        self.conn.execute(
            f"""
            UPDATE module SET duplicate_of = (
                SELECT m2.id FROM module m2
                WHERE m2.id < module.id
                  AND (
                    (module.revision_hash IS NOT NULL
                     AND m2.revision_hash = module.revision_hash)
                    OR (module.revision_hash IS NULL
                        AND m2.revision_hash IS NULL
                        AND m2.fingerprint = module.fingerprint)
                  )
                  {("AND m2.library_uid = module.library_uid") if library_uid else ""}
                ORDER BY m2.id LIMIT 1
            )
            WHERE EXISTS (
                SELECT 1 FROM module m2
                WHERE m2.id < module.id
                  AND (
                    (module.revision_hash IS NOT NULL
                     AND m2.revision_hash = module.revision_hash)
                    OR (module.revision_hash IS NULL
                        AND m2.revision_hash IS NULL
                        AND m2.fingerprint = module.fingerprint)
                  )
                  {("AND m2.library_uid = module.library_uid") if library_uid else ""}
            )
            {outer}
            """,
            params,
        )

    # ── queries ──────────────────────────────────────────────────────────
    def _active_library_clause(self, column: str = "library_uid") -> tuple[str, tuple]:
        active = self.get_meta("active_library_uid")
        if active:
            return f" AND ({column}=? OR {column} IS NULL)", (active,)
        return "", ()

    def modules(self, kind: str | None = None, include_duplicates: bool = False) -> list[dict]:
        sql = "SELECT * FROM module WHERE 1=1"
        params: list = []
        active_sql, active_params = self._active_library_clause()
        sql += active_sql
        params.extend(active_params)
        if kind:
            sql += " AND kind=?"
            params.append(kind)
        if not include_duplicates:
            sql += " AND duplicate_of IS NULL"
        sql += " ORDER BY title COLLATE NOCASE"
        return [dict(r) for r in self.conn.execute(sql, params)]

    def module(self, module_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM module WHERE id=?", (module_id,)).fetchone()
        return dict(row) if row else None

    def by_rel_path(self, rel_path: str) -> dict | None:
        active = self.get_meta("active_library_uid")
        row = self.conn.execute(
            "SELECT * FROM module WHERE rel_path=? "
            "AND (library_uid=? OR library_uid IS NULL) "
            "ORDER BY CASE availability WHEN 'available' THEN 0 ELSE 1 END, id "
            "LIMIT 1",
            (rel_path, active),
        ).fetchone()
        if row is not None:
            return dict(row)
        row = self.conn.execute(
            "SELECT m.* FROM module_alias a JOIN module m ON m.id=a.module_id "
            "WHERE a.rel_path=? AND (a.library_uid=? OR a.library_uid IS NULL) "
            "ORDER BY a.last_seen DESC LIMIT 1",
            (rel_path, active),
        ).fetchone()
        return dict(row) if row else None

    def counts_by_kind(self, include_duplicates: bool = False) -> dict[str, int]:
        active_sql, active_params = self._active_library_clause()
        where = " WHERE 1=1" + active_sql
        if not include_duplicates:
            where += " AND duplicate_of IS NULL"
        return {
            r["kind"]: r["n"]
            for r in self.conn.execute(
                f"SELECT kind, COUNT(*) AS n FROM module{where} GROUP BY kind",
                active_params,
            )
        }

    def works(self) -> list[dict]:
        """Groups the visible modules by work.

        A work may have several modules: the Bible and its notes, the
        dictionary and its lexicon, two editions of the same text…

        The year in the title is used to **separate editions** (RV1960 ≠ RV1995)
        only when several years coexist within the same base title.
        """
        base_groups: dict[str, list[dict]] = {}
        for mod in self.modules():
            base_groups.setdefault(work_key(mod["title"]), []).append(mod)

        order = {kind: i for i, kind in enumerate(KIND_ORDER)}
        out: list[dict] = []

        def emit(key: str, items: list[dict]) -> None:
            items.sort(key=lambda m: (order.get(m["kind"], 99), m["title"].lower()))
            kinds = sorted({m["kind"] for m in items}, key=lambda k: order.get(k, 99))
            out.append({
                "key": key,
                "title": items[0]["title"],
                "modules": items,
                "kinds": kinds,
            })

        for base, items in base_groups.items():
            years = {work_year(m["title"]) for m in items if work_year(m["title"])}
            if len(years) <= 1:
                emit(base, items)
                continue
            subgroups: dict[str, list[dict]] = {}
            for mod in items:
                subgroups.setdefault(work_year(mod["title"]), []).append(mod)
            for year, sub in subgroups.items():
                emit(f"{base}#{year}" if year else base, sub)

        out.sort(key=lambda w: w["title"].lower())
        return out

    def status_counts(self) -> dict[str, int]:
        active_sql, active_params = self._active_library_clause()
        return {
            r["index_status"]: r["n"]
            for r in self.conn.execute(
                "SELECT index_status, COUNT(*) AS n FROM module "
                "WHERE duplicate_of IS NULL" + active_sql +
                " GROUP BY index_status",
                active_params,
            )
        }

    def set_status(
        self,
        module_id: int,
        status: str,
        error: str | None = None,
        entries: int | None = None,
        *,
        revision_hash: str | None = None,
        availability: str | None = None,
    ) -> None:
        self.conn.execute(
            "UPDATE module SET index_status=?, index_error=?, indexed_at=? "
            "WHERE id=?",
            (status, error, time.time() if status == "ready" else None, module_id),
        )
        if entries is not None:
            self.conn.execute("UPDATE module SET entries=? WHERE id=?", (entries, module_id))
        if revision_hash is not None:
            self.conn.execute(
                "UPDATE module SET revision_hash=? WHERE id=?",
                (revision_hash, module_id),
            )
        if availability is not None:
            self.conn.execute(
                "UPDATE module SET availability=?, availability_at=? WHERE id=?",
                (availability, time.time(), module_id),
            )
        self.library.commit_if_needed()

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value)
        )
        self.library.commit_if_needed()

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def needs_metadata_refresh(self) -> bool:
        return self.get_meta("metadata_version") != METADATA_VERSION

    def is_empty(self) -> bool:
        active_sql, active_params = self._active_library_clause()
        return self.conn.execute(
            "SELECT COUNT(*) FROM module WHERE 1=1" + active_sql,
            active_params,
        ).fetchone()[0] == 0
