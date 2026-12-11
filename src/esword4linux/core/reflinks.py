"""Reference links shared by the panes, and one parser for all of them.

Citations are rendered with the name the module uses ("Juan 3:16",
"Génesis 1"), sometimes as a list ("Ex. 4:14, 27-30"). A click can carry a
`ref:` URL, the citation pane carries a `cit:book:chapter:verse` URL, and the
resource tree or a search result can send the same text as a plain string.
All of them must end up as the same `Reference`, otherwise one click opens a
verse and another does nothing.

The conversion is deliberately strict: a link that is not a reference yields
``None`` and the click is ignored. Navigating to an arbitrary book/chapter
because a malformed link was "close enough" is worse than doing nothing.
"""

from __future__ import annotations

import re
from urllib.parse import unquote

from .books import BOOKS, Reference, parse_reference

REF_SCHEME = "ref:"
CIT_SCHEME = "cit:"

_BOOK_IDS = frozenset(book[0] for book in BOOKS)
#: Last-resort match for references that arrive as plain prose ("see Juan 3:16").
#: It deliberately captures the whole fragment, including ranges, and refuses a
#: match that is followed by reference punctuation.  Without the look-ahead a
#: malformed link such as ``ref:Juan 3:abc`` would silently navigate to Juan 3.
_LOOSE = re.compile(
    r"(?<![\w])([1-3]?\s*[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+)\s+(\d{1,3})"
    r"(?:\s*[-–—]\s*\d{1,3})?"
    r"(?:\s*[:.,]\s*\d{1,3}(?:\s*[-–—]\s*\d{1,3})?)?"
    r"(?![\w:\-–—])"
)


def reference_for_url(href: object) -> Reference | None:
    """`Reference` for a `ref:`/`cit:` href (or a bare reference text).

    Accepts a plain ``str`` only: Qt always hands the handler a ``QUrl``, whose
    ``toString()`` is a string, but a helper or a test may pass anything. A
    non-string, an empty link, a percent-encoded link (``ref:Juan%203%3A16``)
    and a malformed reference all resolve to ``None`` instead of raising.
    """
    if not isinstance(href, str):
        return None
    text = href.strip()
    if not text:
        return None
    lowered = text.lower()
    if lowered.startswith(CIT_SCHEME):
        return _reference_from_cit(text[len(CIT_SCHEME):])
    if lowered.startswith(REF_SCHEME):
        text = text[len(REF_SCHEME):]
    text = unquote(text).strip()
    if not text:
        return None
    ref = parse_reference(text)
    return _sane(ref) if ref is not None else None


def parse_any_reference(text: str | None) -> Reference | None:
    """`Reference` for a link href or plain text, or None.

    Accepts a `ref:` URL, a `cit:` URL, a bare reference ("Juan 3:16"), and the
    loosely written forms that arrive from module text.  A link that already
    carries a scheme is parsed strictly: if ``ref:Juan 3:abc`` is malformed, the
    loose fallback must not turn it into ``ref:Juan 3``.  Only genuine prose
    reaches the fallback. Navigation from the resource tree, the search results
    and the reference menus all go through here.
    """
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    lowered = stripped.lower()
    if lowered.startswith(REF_SCHEME) or lowered.startswith(CIT_SCHEME):
        return reference_for_url(stripped)
    ref = reference_for_url(stripped)
    if ref is not None:
        return ref
    match = _LOOSE.search(stripped)
    if not match:
        return None
    return reference_for_url(match.group(0))


def _reference_from_cit(payload: str) -> Reference | None:
    """`cit:book:chapter:verse` from `CitationPane` (verse 0 = whole chapter)."""
    parts = payload.split(":")
    if len(parts) != 3:
        return None
    try:
        book = int(parts[0])
        chapter = int(parts[1])
        # `CitationPane` writes 0 for a whole-chapter row.
        verse = int(parts[2]) if parts[2] else 0
    except ValueError:
        return None
    return _sane(Reference(book, chapter, verse or None))


def _sane(ref: Reference) -> Reference | None:
    """Reject ranges that would navigate to a non-existent verse/chapter."""
    if ref.book not in _BOOK_IDS or ref.chapter < 1:
        return None
    if ref.chapter_end is not None and ref.chapter_end < ref.chapter:
        return None
    if ref.verse is not None:
        if ref.verse < 1:
            return None
        if ref.verse_end is not None and ref.verse_end < ref.verse:
            return None
    return ref
