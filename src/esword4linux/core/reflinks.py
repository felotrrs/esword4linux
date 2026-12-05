"""Reference links shared by the panes (commentary, lexicon).

`<ref>John 3:16</ref>` is rendered as an `<a href="ref:John 3:16">` by
`core.text`, with the name as it appears in the module (localised: "Juan 3:16",
"Génesis 1"). A pane that shows such a link turns it back into a `Reference`
here, so the three handlers cannot drift apart.
"""

from __future__ import annotations

from .books import Reference, parse_reference

REF_SCHEME = "ref:"


def reference_for_url(href: str | None) -> Reference | None:
    """`Reference` for a `ref:` href (or a bare reference text), else None.

    Returns None when the text is not a reference: the caller then ignores the
    click, as the panes did before, instead of navigating somewhere arbitrary.
    """
    if not href:
        return None
    text = href[len(REF_SCHEME):] if href.startswith(REF_SCHEME) else href
    text = text.strip()
    return parse_reference(text) if text else None
