"""Reference links shared by the panes, and one parser for all of them.

Citations are rendered with the name the module uses ("Juan 3:16",
"Génesis 1"), sometimes as a list ("Ex. 4:14, 27-30"). A click can carry a
`ref:` URL, and the resource tree or a search result can send the same text as
a plain string. Both must end up as the same `Reference`, otherwise one click
opens a verse and another does nothing.
"""

from __future__ import annotations

import re

from .books import Reference, parse_reference

REF_SCHEME = "ref:"
_LOOSE = re.compile(r"([1-3]?\s*[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+)\s+(\d+)(?::(\d+))?")


def reference_for_url(href: str | None) -> Reference | None:
    """`Reference` for a `ref:` href (or a bare reference text), else None.

    Strict: a link that is not a reference is ignored instead of navigating
    somewhere arbitrary (that is what the panes did before).
    """
    if not href:
        return None
    text = href[len(REF_SCHEME):] if href.startswith(REF_SCHEME) else href
    text = text.strip()
    return parse_reference(text) if text else None


def parse_any_reference(text: str | None) -> Reference | None:
    """`Reference` for a link href or plain text, or None.

    Accepts a `ref:` URL, a bare reference ("Juan 3:16"), and the loosely
    written forms that arrive from module text, then falls back to the first
    reference-looking fragment. Navigation from the resource tree, the search
    results and the reference menus all go through here.
    """
    ref = reference_for_url(text)
    if ref is not None or not text:
        return ref
    match = _LOOSE.search(text)
    if not match:
        return None
    rest = f":{match.group(3)}" if match.group(3) else ""
    return parse_reference(f"{match.group(1)} {match.group(2)}{rest}")
