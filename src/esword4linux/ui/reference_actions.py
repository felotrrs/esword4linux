"""One place that connects a browser's reference actions to a target signal.

Every pane that renders citations (main text, comparison table, commentary,
Strong, citation pane, dictionary/book viewer) exposes the same
`reference_target(reference, target)` signal, where `target` is
`"current"`, `"new"` or a workspace id. This module wires a `RichBrowser` to
such a signal: middle click, and the three entries of the right-click menu.
Each pane calls it for each of its browsers, so a new pane cannot forget one
of the actions.
"""

from __future__ import annotations

from ..core.reflinks import reference_for_url

CURRENT = "current"
NEW = "new"


def wire_browser(browser, emit_target) -> None:
    """Connect `browser` middle click and menu to `emit_target(ref, target)`.

    `emit_target` is a callable taking `(Reference, target)`, usually a bound
    method that forwards to the pane's `reference_target` signal.
    """
    if browser is None or not hasattr(browser, "anchor_middle_clicked"):
        return  # not a RichBrowser (some panes use a plain QTextBrowser)

    def middle(href: str) -> None:
        ref = reference_for_url(href)
        if ref is not None:
            emit_target(ref, NEW)

    def chosen(href: str, target) -> None:
        ref = reference_for_url(href)
        if ref is not None:
            emit_target(ref, target)

    browser.anchor_middle_clicked.connect(middle)
    browser.anchor_target_chosen.connect(chosen)


def wire_all(browsers, emit_target) -> None:
    for browser in browsers:
        wire_browser(browser, emit_target)
