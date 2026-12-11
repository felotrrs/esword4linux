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
import re

from .images import ALLOWED_MIMES, image_size, sniff_mime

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
_WHITESPACE_RE = re.compile(r"\s+")
_SUPPORTED_MIME_NAMES = frozenset(("png", "jpeg", "jpg", "gif", "bmp", "webp"))
#: Enough Base64 characters to read the declared dimensions of a supported
#: image header.  JPEG may hide its SOF behind large metadata segments, so the
#: probe follows the same 1 MiB cap as ``images.MAX_JPEG_HEADER_SCAN_BYTES``.
_HEADER_PROBE_CHARS = ((1 * 1024 * 1024 + 2) // 3) * 4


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
        # Do not normalise the Base64 here: `_decode_picture` rejects an
        # oversized raw payload before it allocates the whitespace-free copy.
        picture = _decode_picture(mime, uri.group(2))
        out.append(html[last:match.start()])
        if picture is not None:
            out.append(f"\x01{len(pictures)}\x02")
            pictures.append(picture)
        last = match.end()
    if not pictures and last == 0:
        return html, []
    out.append(html[last:])
    return "".join(out), pictures


def _normalised_mime(mime: str | None) -> str | None:
    """Normalise a declared data-URI MIME, or ``None`` when unsupported."""
    if not mime:
        return None
    name = mime.strip().lower()
    if name.startswith("image/"):
        name = name[6:]
    if name == "jpg":
        name = "jpeg"
    if name not in _SUPPORTED_MIME_NAMES:
        return None
    return f"image/{name}"


def validate_picture_bytes(
    data: bytes,
    *,
    max_decoded: int | None = None,
    max_pixels: int | None = None,
) -> Picture | None:
    """Validate already-decoded image bytes without decoding pixels.

    This is the single validation path for atlas pictures: it bounds the byte
    size, derives the effective format from the signature, reads the declared
    dimensions from the header and enforces the pixel budget.  ``None`` means
    the payload must be rejected; it never falls back to a partial image.

    The limits are read at call time so tests (and a future policy change) can
    lower them without duplicating the constants.
    """
    if not isinstance(data, (bytes, bytearray)) or not data:
        return None
    raw = bytes(data)
    decoded_limit = MAX_PICTURE_BYTES if max_decoded is None else max_decoded
    pixel_limit = MAX_PICTURE_PIXELS if max_pixels is None else max_pixels
    if len(raw) > decoded_limit:
        return None
    real = sniff_mime(raw)
    if real not in ALLOWED_MIMES:
        return None
    width, height = image_size(raw)
    if width <= 0 or height <= 0:
        return None
    if width * height > pixel_limit:
        return None
    return Picture(real, raw, width, height)


def probe_picture_dimensions(
    payload: str,
    *,
    declared_mime: str | None = None,
    max_encoded: int | None = None,
) -> tuple[int, int] | None:
    """Dimensions declared by the first bounded slice of an encoded picture.

    The caller uses this to reject an over-pixel payload *before* paying for
    the full Base64 decode.  ``None`` means "not enough information here"
    (truncated header, unknown format or invalid prefix); it is not a verdict,
    so the normal full validation still runs.
    """
    if not isinstance(payload, str) or not payload:
        return None
    if _normalised_mime(declared_mime) is None and declared_mime:
        return None
    encoded_limit = MAX_PICTURE_ENCODED if max_encoded is None else max_encoded
    if len(payload) > encoded_limit * 2:
        return None
    head = _WHITESPACE_RE.sub("", payload[:_HEADER_PROBE_CHARS])
    head = head[: len(head) // 4 * 4]
    if not head:
        return None
    try:
        data = base64.b64decode(head, validate=True)
    except (binascii.Error, ValueError, TypeError):
        return None
    if sniff_mime(data) not in ALLOWED_MIMES:
        return None
    width, height = image_size(data)
    if width <= 0 or height <= 0:
        return None
    return int(width), int(height)


def decode_picture_payload(
    payload: str,
    *,
    declared_mime: str | None = None,
    max_encoded: int | None = None,
    max_decoded: int | None = None,
    max_pixels: int | None = None,
    allow_partial_quantum: bool = False,
) -> Picture | None:
    """Validate a Base64 data-URI payload before any image decode.

    The encoded length and the estimated decoded size are checked *before*
    the whitespace-free copy and before ``b64decode``.  The declared MIME must
    be one of the formats the reader supports, but the signature remains
    authoritative: a module that declares PNG over GIF bytes still renders,
    while a ``data:image/svg+xml`` URI is rejected because Qt cannot load it
    from a data URI.

    ``allow_partial_quantum`` is for `entry_picture(full=False)`, where the
    scan budget can cut the Base64 stream in the middle of a four-character
    quantum; only complete groups are decoded.
    """
    if _normalised_mime(declared_mime) is None and declared_mime:
        return None
    if not isinstance(payload, str) or not payload:
        return None
    encoded_limit = MAX_PICTURE_ENCODED if max_encoded is None else max_encoded
    decoded_limit = MAX_PICTURE_BYTES if max_decoded is None else max_decoded
    # A wrapped data URI carries a little whitespace.  Reject an absurd raw
    # payload before making the whitespace-free copy, then enforce the real
    # limit on the cleaned string.
    if len(payload) > encoded_limit * 2:
        return None
    cleaned = _WHITESPACE_RE.sub("", payload)
    if allow_partial_quantum:
        cleaned = cleaned[: len(cleaned) // 4 * 4]
    if not cleaned or len(cleaned) > encoded_limit:
        return None
    # Reject the decoded size before allocating it: base64 grows 4/3.
    if len(cleaned) // 4 * 3 > decoded_limit:
        return None
    # A large payload may declare impossible dimensions in its header.  Read a
    # bounded prefix first so the full Base64 decode is never paid for a picture
    # that the pixel budget rejects anyway.  Small payloads skip the probe.
    if len(cleaned) > _HEADER_PROBE_CHARS:
        dimensions = probe_picture_dimensions(
            cleaned,
            declared_mime=declared_mime,
            max_encoded=encoded_limit,
        )
        pixel_limit = MAX_PICTURE_PIXELS if max_pixels is None else max_pixels
        if dimensions is not None and dimensions[0] * dimensions[1] > pixel_limit:
            return None
    try:
        data = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError, TypeError):
        return None
    if len(data) > decoded_limit:
        return None
    return validate_picture_bytes(
        data,
        max_decoded=decoded_limit,
        max_pixels=max_pixels,
    )


def _decode_picture(mime: str, payload: str) -> Picture | None:
    """Decode within the limits, then validate the bytes and build the tag."""
    picture = decode_picture_payload(payload, declared_mime=mime)
    if picture is None:
        return None
    # Re-encode the validated bytes (the source may carry padding).
    tag = base64.b64encode(picture.data).decode("ascii")
    picture.img_tag = (
        f'<img src="data:{picture.mime};base64,{tag}"'
        f' width="{picture.width}">'
    )
    return picture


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
