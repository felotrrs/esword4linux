"""Text-based picture placeholders (no Qt, no decoding).

`to_rich()` needs a stable token that survives HTML processing: a 4 MB base64
data URI cannot go through the sanitizer, and the picture has to come back at
its original position, not appended at the end. The picture is replaced by
`\\x01{index}\\x02` *before* any transformation, which no text or markup can
produce and which no tag-splitting regex will break apart. `restore()` walks
the result again and swaps every placeholder back for the `<img>`, in place.
"""

from __future__ import annotations

import base64
import binascii
import base64
import re

from .images import sniff_mime

# The tokens are private-use control characters, never part of module text.
_PLACEHOLDER_RE = re.compile("\x01(\\d{1,6})\x02")

# Oversized pictures are dropped before anything is decoded (see `extract`).
MAX_PICTURE_ENCODED = 48 * 1024 * 1024  # base64 characters
MAX_PICTURE_BYTES = 32 * 1024 * 1024    # decoded bytes
MAX_PICTURE_PIXELS = 40_000_000         # e.g. 8000 x 5000

_DATA_IMG_TAG_RE = re.compile(r'(?is)<img\b[^>]*?\bsrc\s*=\s*(["\'])([^"\']*)\1[^>]*>')
_DATA_URI_RE = re.compile(
    r"(?is)^data:image/(png|jpeg|jpg|gif|bmp|webp|svg\+xml);base64,(.*)$"
)


class Picture:
    """One embedded picture: where it was, what it is, and its `<img>` tag."""

    __slots__ = ("mime", "data", "width", "height", "img_tag")

    def __init__(self, mime: str, data: bytes, width: int, height: int) -> None:
        self.mime = mime
        self.data = data
        self.width = width
        self.height = height
        self.img_tag = ""

    @property
    def pixels(self) -> int:
        return self.width * self.height


def extract(html: str) -> tuple[str, list[Picture]]:
    """Replace every supported embedded picture with a placeholder.

    Returns the text with the placeholders and the pictures in order, or the
    text unchanged and an empty list when there is none. A picture is dropped
    (the placeholder is not emitted) when its encoded length, decoded size or
    declared dimensions exceed the limits, when the bytes are not a known
    image, or when the MIME is SVG (Qt cannot load it from a data URI).
    """
    pictures: list[Picture] = []
    out: list[str] = []
    last = 0
    for match in _DATA_IMG_TAG_RE.finditer(html):
        uri = _DATA_URI_RE.match(match.group(2).strip())
        if not uri:
            continue  # not an embedded picture: the sanitizer drops the tag
        mime = f"image/{uri.group(1).lower()}"
        payload = re.sub(r"\s+", "", uri.group(2))
        picture = _decode_picture(mime, payload)
        out.append(html[last:match.start()])
        if picture is not None:
            out.append(f"\x01{len(pictures)}\x02")
            pictures.append(picture)
        last = match.end()
    if not pictures and last == 0:
        return html, []
    out.append(html[last:])
    return "".join(out), pictures


def _decode_picture(mime: str, payload: str) -> Picture | None:
    """Decode within the limits, then validate the bytes and build the tag."""
    if mime not in ("image/png", "image/jpeg", "image/jpg", "image/gif",
                    "image/bmp", "image/webp"):
        return None  # includes image/svg+xml: not loadable from a data URI
    # Read at call time so a test can lower the limits.
    if not payload or len(payload) > MAX_PICTURE_ENCODED:
        return None
    # Reject the decoded size before allocating it: base64 grows 4/3.
    if len(payload) // 4 * 3 > MAX_PICTURE_BYTES:
        return None
    try:
        data = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not data or len(data) > MAX_PICTURE_BYTES:
        return None
    # The type comes from the bytes: a module claiming PNG over GIF must work,
    # and a payload that is not an image at all is dropped.
    real = sniff_mime(data)
    if not real:
        return None
    picture = Picture(real, data, *_size_of(data))
    if picture.width and picture.height and picture.pixels > MAX_PICTURE_PIXELS:
        return None
    # Re-encode the validated bytes (the source may carry padding).
    tag = base64.b64encode(data).decode("ascii")
    name = {"image/webp": "webp"}.get(real, real.split("/")[-1].replace("jpeg", "jpeg"))
    size = f' width="{picture.width}"' if picture.width else ""
    picture.img_tag = f'<img src="data:image/{name};base64,{tag}"{size}>'
    return picture


def _size_of(data: bytes) -> tuple[int, int]:
    from .images import image_size

    return image_size(data)


def restore(html: str, pictures: list[Picture]) -> str:
    """Swap the placeholders back for their `<img>` tags, in place."""
    if not pictures or "\x01" not in html:
        return html

    def swap(match: re.Match) -> str:
        index = int(match.group(1))
        if 0 <= index < len(pictures):
            return pictures[index].img_tag
        return ""

    return _PLACEHOLDER_RE.sub(swap, html)
