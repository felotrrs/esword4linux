"""e-Sword content normalization: RTF/HTML/pseudo-tags → plain and rich.

Two representations with different purposes:

* **plain** → indexed into FTS5 (no layout).
* **rich**  → rendered in Qt (QTextDocument understands a subset of HTML).

e-Sword does not only use RTF and HTML: many modules carry **their own
pseudo-tags** (`<red>`, `<blu>`, `<grk>`, `<heb>`, `<num>`, `<Pg>`…). They are not
HTML and if treated as plain text they end up displayed literally (`</red>`),
which is exactly the defect that `_convert_pseudo()` fixes.

The source text is NEVER altered semantically: only the presentation that
e-Sword uses for display is decoded.
"""

from __future__ import annotations

import html as _html
import re

from .pictures import extract as _extract_pictures, restore as _restore_pictures
from .esword.font_codepages import font_codepages_for
from .esword.legacy_translit import apply_transliteration, transliteration_for
from .esword.rtf import _is_html, _is_rtf, _strip_html, rtf_to_rich_text, rtf_to_text

# Tags that QTextDocument renders well. The rest are dropped while keeping
# the content (text is never lost).
_ALLOWED = {
    "p", "div", "span", "br", "b", "strong", "i", "em", "u", "s", "sup", "sub",
    "a", "font", "table", "thead", "tbody", "tr", "td", "th", "ul", "ol", "li",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "hr", "center",
}
_SELF_CLOSING = {"br", "hr"}

_TAG_SPLIT = re.compile(r"(<[^>]{1,400}>)")

# ── e-Sword pseudo-tags ──────────────────────────────────────────────────
# Name → CSS style. `None` = the tag is removed and the content is preserved.
_PSEUDO_STYLE: dict[str, str | None] = {
    "red": "color:#b03a2e;",
    "blu": "color:#2f5d8a;",
    "grk": "font-family:'DejaVu Sans','Noto Sans',serif;font-style:italic;",
    "gra": "font-family:'DejaVu Sans','Noto Sans',serif;font-style:italic;",
    "heb": "font-family:'DejaVu Sans','Noto Sans',serif;",
    "H": "font-family:'DejaVu Sans','Noto Sans',serif;",
    "h": "font-family:'DejaVu Sans','Noto Sans',serif;",
    "Hebr": "font-family:'DejaVu Sans','Noto Sans',serif;",
    "lat": "font-style:italic;",
    "trn": "font-style:italic;",
    "tvm": "font-style:italic;",
    "Pg": None,
    "T": None,
    "ST": None,
    "st": None,
    "BDB": None,
    "bdb": None,
    "TWOT": None,
    "twot": None,
}

_PSEUDO_NAMES = "|".join(sorted((k for k in _PSEUDO_STYLE), key=len, reverse=True))
_PSEUDO_RE = re.compile(rf"(?is)<\s*(/?)\s*({_PSEUDO_NAMES})\s*>")
_PSEUDO_SHE_RE = re.compile(r"(?is)</?\s*SHE\d{2,5}\s*>")
_NUM_RE = re.compile(r"(?is)<num>\s*([GHgh]\d{1,5}[^<]*)\s*</num>")
_STRONG_ANCHOR_RE = re.compile(
    r"""(?is)<a\b[^>]*href\s*=\s*['"]#s([GHgh]\d{1,5}[^'"]*)['"][^>]*>.*?</a>"""
)
_STRONG_COLOR = "#8f6bc4"
_STRONG_STYLE = f"color:{_STRONG_COLOR};font-size:78%;text-decoration:none;"


def _strong_anchor(code: str) -> str:
    code = code.upper().strip()
    # Extract only the Strong code (G/H + digits), ignoring the parsing code
    # that e-Sword appends (e.g. «G2532 C», «G846 RP-DSM»).
    m = re.match(r"([GH]\d+)", code)
    if m:
        code = m.group(1)
    return f'<a href="strong:{code}" style="{_STRONG_STYLE}">{code}</a>'


def _convert_pseudo(text: str) -> str:
    """e-Sword pseudo-tags → semantic HTML (or removed keeping the text)."""
    text = _NUM_RE.sub(lambda m: _strong_anchor(m.group(1)), text)
    # Strong as an internal link: <a href='#sG1645'>G1645</a>
    text = _STRONG_ANCHOR_RE.sub(lambda m: _strong_anchor(m.group(1)), text)

    def _span(match: re.Match) -> str:
        closing, raw_name = match.group(1), match.group(2)
        # names may come in a different case (Hb vs hb)
        name = raw_name if raw_name in _PSEUDO_STYLE else raw_name.capitalize()
        style = _PSEUDO_STYLE.get(name, None)
        if style is None:
            return ""
        return "</span>" if closing else f'<span style="{style}">'

    text = _PSEUDO_RE.sub(_span, text)
    text = _PSEUDO_SHE_RE.sub("", text)
    return text


_HTML_START = re.compile(
    r"\s*<(p|div|span|br|table|tr|td|th|b|i|u|font|sup|sub|ref|num|grk|heb|red|blu"
    r"|h[1-6]|ul|ol|li|blockquote|center|a)\b",
    re.I,
)


def starts_with_html(text: str) -> bool:
    r"""True if the content starts with a block/inline tag.

    Breaks the tie against `_is_rtf`: some HTML contains `{\...}` later on
    (e.g. `{\Language:English}` in the Strong lexicon) and was detected as RTF.
    """
    return bool(text) and bool(_HTML_START.match(text))


def is_markup(text: str) -> bool:
    """True if the content carries real HTML or e-Sword pseudo-tags."""
    if not text:
        return False
    # `<` is the one character every markup form starts with, so content
    # without it (plain text, even megabytes of base64) is settled at once.
    if "<" not in text:
        return False
    return bool(_is_html(text) or _PSEUDO_RE.search(text) or _NUM_RE.search(text))


def decode_raw(raw) -> str:
    """bytes (UTF-8, UTF-16LE, latin-1 fallback) or str → str."""
    if raw is None:
        return ""
    if isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
        # UTF-16LE without BOM: many null bytes at odd positions
        # (typical of legacy e-Sword titles). Only a sample is examined: this
        # runs over every page, including multi-megabyte picture atlases.
        sample = data[:512]
        if len(data) >= 2 and len(sample) >= 2 and sample[1] == 0 and sum(
            1 for b in sample[::2] if b != 0
        ) > len(sample) // 4:
            try:
                return data.decode("utf-16-le")
            except UnicodeDecodeError:
                pass
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("latin-1", "replace")
    return str(raw)


def _collapse(text: str) -> str:
    text = text.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[^\S\n]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _codepages(hint: str) -> dict[int, str]:
    return font_codepages_for(hint) if hint else {}


def _legacy(text: str, hint: str) -> str:
    """Legacy per-source transliteration (e.g. Certeza)."""
    mapping = transliteration_for(hint) if hint else {}
    return apply_transliteration(text, mapping) if mapping else text


def to_plain(raw, hint: str = "", codepages: dict | None = None) -> str:
    """Plain text for indexing (no RTF, no HTML, no formatting).

    `hint` is the module stem; it activates the legacy codepages (cp1253/cp1255)
    and the per-source transliterations.
    """
    s = decode_raw(raw)
    if not s.strip():
        return ""
    cp = codepages if codepages is not None else _codepages(hint)
    if starts_with_html(s):
        return _collapse(_strip_html(_convert_pseudo(_legacy(s, hint))))
    if _is_rtf(s):
        return _collapse(_legacy(rtf_to_text(s, codepages=cp), hint))
    if is_markup(s):
        return _collapse(_strip_html(_convert_pseudo(_legacy(s, hint))))
    return _collapse(_legacy(s, hint))


def _filter_style(style: str) -> str:
    keep = []
    for decl in style.split(";"):
        if ":" not in decl:
            continue
        prop, _, val = decl.partition(":")
        prop = prop.strip().lower()
        val = val.strip()
        if prop in {
            "color", "background-color", "font-weight", "font-style",
            "text-decoration", "text-align", "font-family", "font-size",
            "text-indent", "margin-left", "margin-top", "margin-bottom",
        } and not re.search(r"url\(|expression|javascript", val, re.I):
            keep.append(f"{prop}:{val}")
    return ";".join(keep)


_SAFE_SCHEMES = ("ref:", "strong:", "note:", "http://", "https://")

# Embedded images: modern e-Sword modules (e.g. atlases shipped as `.refx`)
# store the whole picture as a base64 data URI inside `<img>`. QTextDocument
# renders a data URI of an image Qt can read; any other scheme (`file:`,
# `http:`…) is still dropped by the sanitizer.
def _ref_tag(match: re.Match) -> str:
    inner = match.group(1).strip()
    if "<" in inner:
        return (f'<a href="ref:{_html.escape(inner, quote=True)}">'
                f"{match.group(1)}</a>")
    from .refs import find_reference_spans

    spans = find_reference_spans(inner)
    if not spans:
        return (f'<a href="ref:{_html.escape(inner, quote=True)}">'
                f"{match.group(1)}</a>")
    parts: list[str] = []
    last = 0
    for span in spans:
        if span.start > last:
            parts.append(_html.escape(inner[last:span.start]))
        parts.append(
            f'<a href="ref:{_html.escape(span.ref_text, quote=True)}">'
            f"{_html.escape(inner[span.start:span.end])}</a>"
        )
        last = span.end
    if last < len(inner):
        parts.append(_html.escape(inner[last:]))
    return "".join(parts)


def _sanitize(html: str) -> str:
    """Module HTML → HTML safe for QTextDocument."""
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", html)
    # <ref>Jn 3:16</ref> → clickable internal link. If the content is a
    # list («Ex. 4:14, 27-30»), several links are generated so that each
    # sub-reference has its own bubble.
    html = re.sub(r"(?is)<ref>(.*?)</ref>", _ref_tag, html)
    # Pictures are replaced by placeholders before the spec loop; they come
    # back in place in `to_rich`. A tag split can never cut a placeholder.
    html, pictures = _extract_pictures(html)
    out: list[str] = []
    open_tags: list[str] = []
    block_tags = {"p", "div", "li", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6",
                  "tr", "td", "th", "ul", "ol", "table"}
    for token in _TAG_SPLIT.split(html):
        if not token.startswith("<"):
            out.append(token)
            continue
        m = re.match(r"</?\s*([a-zA-Z][a-zA-Z0-9]*)", token)
        if not m:
            out.append(_html.escape(token))
            continue
        name = m.group(1).lower()
        closing = token.startswith("</")
        if name not in _ALLOWED:
            continue  # the tag is dropped, the content is preserved
        if closing:
            if name in open_tags:
                # Also closes badly nested intermediate tags.
                while open_tags:
                    top = open_tags.pop()
                    out.append(f"</{top}>")
                    if top == name:
                        break
            elif name in block_tags:
                # Orphan closing block tag (malformed module data):
                # do not create an empty block; keep only the break.
                out.append("<br>")
            # Orphan inline closings (</span>, </a>…) are dropped.
            continue
        attrs = ""
        style = re.search(r'style\s*=\s*"([^"]*)"', token, re.I)
        if style:
            kept = _filter_style(style.group(1))
            if kept:
                attrs += f' style="{kept}"'
        if name == "a":
            href = re.search(r'href\s*=\s*"([^"]*)"', token, re.I)
            if href:
                url = href.group(1)
                if url.startswith(_SAFE_SCHEMES):
                    attrs += f' href="{_html.escape(url, quote=True)}"'
            title = re.search(r'title\s*=\s*"([^"]*)"', token, re.I)
            if title:
                attrs += f' title="{_html.escape(title.group(1), quote=True)}"'
        if name in _SELF_CLOSING:
            out.append(f"<{name}{attrs}>")
        else:
            open_tags.append(name)
            out.append(f"<{name}{attrs}>")
    return _restore_pictures("".join(out), pictures)


# Runs are collapsed with a linear scanner, never with a repeated-group regex:
# `(?:\s*<br\s*/?>){3,}` starts a candidate at every space of a multi-megabyte
# base64 payload and turns validation quadratic.
_ANY_P = re.compile(r"<p[^>]{0,400}>", re.I)


_BR_ONE = re.compile(r"<br\s*/?>\s*", re.I)


def _collapse_br_runs(html: str) -> str:
    """Three or more consecutive `<br>` (with their blanks) → two.

    Linear: each `<br` starts at most one run check, so neither a long run
    nor a long stretch without `<br>` is rescanned.
    """
    if "<br" not in html:
        return html
    out: list[str] = []
    last = 0
    pos = 0
    n = len(html)
    while True:
        idx = html.find("<br", pos)
        if idx < 0:
            break
        run_start = idx
        while run_start > last and html[run_start - 1] in " \t\r\n":
            run_start -= 1
        cur = idx
        count = 0
        while count < 600:
            m = _BR_ONE.match(html, cur)
            if not m:
                break
            cur = m.end()
            count += 1
        if count >= 3:
            out.append(html[last:run_start])
            out.append("<br><br>")
            last = cur
        pos = max(cur, idx + 3)
    out.append(html[last:])
    return "".join(out)


def _is_empty_p_span(html: str, start: int) -> int:
    """End of an empty `<p …></p>` run at *start* (2 or more), or 0.

    Hand-rolled linear scan: the matching regex was quadratic session data
    (the engine starts a candidate at every `<p`, so a paragraph holding
    megabytes of base64 was scanned once per character).
    """
    pos = start
    count = 0
    n = len(html)
    while count < 600:
        m = _ANY_P.match(html, pos)
        if not m:
            break
        pos = m.end()
        while pos < n and html[pos] in " \t\r\n":
            pos += 1
        if html.startswith("&nbsp;", pos):
            pos += 6
            while pos < n and html[pos] in " \t\r\n":
                pos += 1
        if not html.startswith("</p>", pos):
            return 0
        pos += 4
        while pos < n and html[pos] in " \t\r\n":
            pos += 1
        count += 1
    return pos if count >= 2 else 0


def _collapse_empty_p(html: str) -> str:
    if "<p" not in html:
        return html
    out: list[str] = []
    last = 0
    pos = 0
    while True:
        idx = html.find("<p", pos)
        if idx < 0:
            break
        end = _is_empty_p_span(html, idx)
        if end:
            out.append(html[last:idx])
            last = end
        pos = idx + 2
    out.append(html[last:])
    return "".join(out)


def _tidy_html(html: str) -> str:
    """Collapses the vertical padding that e-Sword RTF leaves between sections.

    Runs before the picture placeholders are turned back into `<img>` tags, so
    the block-level scans never walk a base64 payload.
    """
    html = _collapse_br_runs(html)
    html = _collapse_empty_p(html)
    return html.strip()


def to_rich(raw, hint: str = "", codepages: dict | None = None) -> str:
    """HTML for rendering in the UI (keeps bold, italics, colors)."""
    s = decode_raw(raw)
    if not s.strip():
        return ""
    cp = codepages if codepages is not None else _codepages(hint)
    if starts_with_html(s):
        html = _sanitize(_convert_pseudo(_legacy(s, hint)))
        return _tidy_html(html)
    if _is_rtf(s):
        rich = rtf_to_rich_text(s, codepages=cp)
        if rich:
            html = _sanitize(_convert_pseudo(rich))
            return _tidy_html(html)
        plain = _legacy(rtf_to_text(s, codepages=cp), hint)
        return _html.escape(_collapse(plain)).replace("\n", "<br>")
    if is_markup(s):
        html = _sanitize(_convert_pseudo(_legacy(s, hint)))
        return _tidy_html(html)
    return _html.escape(_legacy(s, hint)).replace("\n", "<br>")


def snippet(plain: str, max_chars: int = 260) -> str:
    """Cut for result lists."""
    text = re.sub(r"\s+", " ", plain or "").strip()
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    if " " in cut[80:]:
        cut = cut[: cut.rfind(" ")]
    return cut + "…"
