"""Canonical definition of the synthetic adversarial QA cases.

This module is intentionally data-oriented: the generator, the automated audit
and the manual README all consume the same case list. It imports only the
project's real limits, never a production writer or a commercial module.
"""

from __future__ import annotations

import base64
import binascii
import html as _html
import struct
import zlib
from dataclasses import dataclass
from functools import lru_cache

from esword4linux.core import pictures

from .control_images import JPEG_CONTROL_240X180, PNG_CONTROL_240X180

MAX_PICTURE_BYTES = pictures.MAX_PICTURE_BYTES
MAX_PICTURE_PIXELS = pictures.MAX_PICTURE_PIXELS
MAX_PICTURE_ENCODED = pictures.MAX_PICTURE_ENCODED

#: Fixed 4x3 PNG and JPEG controls (generated locally; no external content).
PNG_4X3 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAQAAAADCAIAAAA7ljmRAAAACXBIWXMAAA9hAAAPYQGoP6dp"
    "AAAAGUlEQVQIHWPUiFqgwcAAQSwMDI8YYACFAwBWfgNoDYDJDwAAAABJRU5ErkJggg=="
)
JPEG_4X3 = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAZABkAAD/2wBDAAUDBAQEAwUEBAQFBQUGBwwIBwcHBw8LCwkMEQ8SEhEP"
    "ERETFhwXExQaFRERGCEYGh0dHx8fExciJCIeJBweHx7/2wBDAQUFBQcGBw4ICA4eFBEUHh4eHh4e"
    "Hh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh7/wAARCAADAAQDASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
    "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
    "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
    "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
    "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
    "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDmdCd/"
    "7Nj+Y0UUVFatU537z+8+qy9L6rT9Ef/Z"
)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", binascii.crc32(kind + payload) & 0xFFFFFFFF)
    )


def _png_header(width: int, height: int) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    return PNG_SIGNATURE + _png_chunk(b"IHDR", ihdr)


@lru_cache(maxsize=1)
def boundary_png() -> bytes:
    """A valid 40,000,000-pixel PNG (exactly MAX_PICTURE_PIXELS).

    Bit depth 1 keeps generation compact; Qt still allocates the full pixel
    buffer when the owner opens this case, so it is marked as the heavy case.
    """
    width = 10_000
    height = MAX_PICTURE_PIXELS // width
    if width * height != MAX_PICTURE_PIXELS:
        width, height = 8_000, 5_000
        if width * height != MAX_PICTURE_PIXELS:
            raise ValueError("MAX_PICTURE_PIXELS has no friendly 10000-column factor")
    row_bytes = (width + 7) // 8
    raw = (b"\x00" + bytes(row_bytes)) * height
    ihdr = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


@lru_cache(maxsize=1)
def over_pixel_png() -> bytes:
    """A compact PNG header one pixel row above the pixel limit."""
    width = 10_000
    height = MAX_PICTURE_PIXELS // width + 1
    return _png_header(width, height)


@lru_cache(maxsize=1)
def over_byte_bmp() -> bytes:
    """A BMP one byte over MAX_PICTURE_BYTES (zero-filled, bounded)."""
    target = MAX_PICTURE_BYTES + 1
    width, height = 100, 100
    row = ((width * 3 + 3) // 4) * 4
    data = bytearray(target)
    data[0:2] = b"BM"
    data[2:6] = struct.pack("<I", target)
    data[10:14] = struct.pack("<I", 54)
    data[14:18] = struct.pack("<I", 40)
    data[18:22] = struct.pack("<i", width)
    data[22:26] = struct.pack("<i", height)
    data[26:28] = struct.pack("<H", 1)
    data[28:30] = struct.pack("<H", 24)
    data[34:38] = struct.pack("<I", row * height)
    return bytes(data)


def _data_uri(data: bytes, declared: str = "png") -> str:
    return f"data:image/{declared};base64,{base64.b64encode(data).decode()}"


def _img(data: bytes, declared: str = "png", *, attrs: str = "") -> str:
    return f'<img src="{_data_uri(data, declared)}"{attrs}>'


def _meta(
    case_id: str,
    description: str,
    instructions: str,
    expected: str,
    element: str,
) -> str:
    return (
        f'<div class="qa-case"><p><b>{_html.escape(case_id)}</b> · '
        f"{_html.escape(description)}</p>"
        f"<p><b>Instrucción:</b> {_html.escape(instructions)}</p>"
        f"<p><b>Resultado esperado:</b> {_html.escape(expected)}</p>"
        f"<p><b>Elemento:</b> {_html.escape(element)}</p></div>"
    )


@dataclass(frozen=True)
class ImageCase:
    """A picture-atlas entry and the same case rendered as embedded HTML."""

    case_id: str
    description: str
    instructions: str
    expected: str
    element: str
    payload: bytes | None = None
    payload_factory: str | None = None
    declared_mime: str = "png"
    raw_html: str | None = None
    expected_picture: bool = True
    encrypt_mode: str = "normal"  # normal | empty | truncated | wrong-key
    include_in_text: bool = False

    def image_bytes(self) -> bytes:
        if self.payload is not None:
            return self.payload
        if self.payload_factory == "boundary":
            return boundary_png()
        if self.payload_factory == "over-pixel":
            return over_pixel_png()
        if self.payload_factory == "over-byte":
            return over_byte_bmp()
        raise ValueError(f"{self.case_id}: no payload")

    @property
    def html(self) -> str:
        if self.raw_html is not None:
            return self.raw_html
        return f"<p>{_img(self.image_bytes(), self.declared_mime)}</p>"

    @property
    def atlas_title(self) -> str:
        return (
            f"{self.case_id} | {self.description} | "
            f"{self.instructions} | esperado: {self.expected} | "
            f"elemento: {self.element}"
        )


@dataclass(frozen=True)
class TextCase:
    """A readable reference/book entry with a full manual description."""

    case_id: str
    description: str
    instructions: str
    expected: str
    element: str
    payload_html: str = ""
    raw_content: bool = False
    expected_images: int = 0
    expected_reference: bool | None = None

    @property
    def html(self) -> str:
        if self.raw_content:
            return self.payload_html
        return (
            _meta(
                self.case_id,
                self.description,
                self.instructions,
                self.expected,
                self.element,
            )
            + self.payload_html
        )


@dataclass(frozen=True)
class MapCase:
    case_id: str
    description: str
    instructions: str
    expected: str
    element: str
    payload: bytes | None
    expected_picture: bool


# ── controls ─────────────────────────────────────────────────────────────
TEXT_CASES: list[TextCase] = [
    TextCase(
        "QA-CTRL-01",
        "Texto plano normal",
        "Abrir esta entrada y leerla.",
        "Se muestra el texto completo, sin mojibake ni etiquetas literales.",
        "Renderizador de texto plano.",
        "<p>Texto plano válido: acentos, números 123 y signos &amp; &lt; &gt;.</p>",
    ),
    TextCase(
        "QA-CTRL-02",
        "RTF válido",
        "Abrir esta entrada.",
        "El RTF se convierte a texto enriquecido; no aparecen \\par ni \\b.",
        "Conversor RTF.",
        (
            r"{\rtf1\ansi\deff0{\fonttbl{\f0 Arial;}}"
            r"\b QA-CTRL-02\b0  RTF válido.\par "
            r"Descripción: entrada RTF sintética.\par "
            r"Instrucción: abrir y comprobar que no hay marcas RTF literales.\par "
            r"Resultado esperado: texto legible y énfasis aplicado.\par}"
        ),
        raw_content=True,
    ),
    TextCase(
        "QA-CTRL-03",
        "Unicode y caracteres especiales",
        "Abrir esta entrada.",
        "Se muestran griego, hebreo, acentos y símbolos sin excepciones.",
        "Decodificación UTF-8 y renderizado.",
        "<p>Español: áéíóú ñ ü · Griego: ἀπόθεσις · Hebreo: אָב · "
        "Símbolos: ✓ → ☧ · Emoji: 🕮</p>",
    ),
    TextCase(
        "QA-CTRL-04",
        "Referencias bíblicas válidas",
        "Pulsar los enlaces; si se usa la Biblia QA, Juan 3:16 y Génesis 1:1 deben abrir.",
        "Cada referencia válida navega al pasaje correcto; no se crean pestañas duplicadas.",
        "Detección y navegación de referencias.",
        '<p><a href="ref:Juan 3:16">Juan 3:16</a> · '
        '<a href="ref:Génesis 1:1">Génesis 1:1</a> · '
        "<ref>Romanos 8:28</ref></p>",
        expected_reference=True,
    ),
    TextCase(
        "QA-CTRL-05",
        "Imagen PNG válida",
        "Abrir esta entrada.",
        "Se ve una imagen 240×180 con cuatro franjas (roja, amarilla, verde, azul) y el rótulo PNG; no aparece el texto crudo del data URI.",
        "Imagen embebida PNG 240×180.",
        f"<p>{_img(PNG_CONTROL_240X180, 'png')}</p>",
        expected_images=1,
    ),
    TextCase(
        "QA-CTRL-06",
        "Imagen JPEG válida",
        "Abrir esta entrada.",
        "Se ve una imagen 240×180 con cuatro franjas y el rótulo JPEG; no aparece el texto crudo del data URI.",
        "Imagen embebida JPEG 240×180.",
        f"<p>{_img(JPEG_CONTROL_240X180, 'jpeg')}</p>",
        expected_images=1,
    ),
    TextCase(
        "QA-CTRL-07",
        "Dos imágenes válidas en la misma entrada",
        "Abrir esta entrada.",
        "Se ven dos imágenes 240×180 identificables (PNG y JPEG) separadas por texto.",
        "Extracción y restauración de varias imágenes.",
        f"<p>Primera: {_img(PNG_CONTROL_240X180, 'png')}</p>"
        f"<p>Texto entre imágenes.</p><p>Segunda: {_img(JPEG_CONTROL_240X180, 'jpeg')}</p>",
        expected_images=2,
    ),
]

# ── references ───────────────────────────────────────────────────────────
TEXT_CASES += [
    TextCase(
        "QA-REF-01",
        "Libro inexistente",
        "Pulsar el enlace rojo.",
        "No navega; no se crea una pestaña; se muestra un mensaje controlado.",
        "Referencia a un libro que no existe en books.yaml.",
        '<p><a href="ref:NoSuchBook 1:1">NoSuchBook 1:1</a></p>',
        expected_reference=False,
    ),
    TextCase(
        "QA-REF-02",
        "Capítulo fuera de rango",
        "Pulsar el enlace; usar la Biblia QA si está disponible.",
        "No navega a otro capítulo ni crea pestañas; mensaje controlado.",
        "Capítulo 99 de Juan.",
        '<p><a href="ref:Juan 99:1">Juan 99:1</a></p>',
        expected_reference=False,
    ),
    TextCase(
        "QA-REF-03",
        "Versículo fuera de rango",
        "Pulsar el enlace; usar la Biblia QA.",
        "No navega ni crea pestañas; mensaje controlado.",
        "Juan 3:99.",
        '<p><a href="ref:Juan 3:99">Juan 3:99</a></p>',
        expected_reference=False,
    ),
    TextCase(
        "QA-REF-04",
        "Referencia incompleta (libro sin capítulo)",
        "Pulsar el enlace.",
        "No se abre un pasaje inventado; la aplicación permanece estable.",
        "Referencia de solo libro.",
        '<p><a href="ref:Juan">Juan</a></p>',
        expected_reference=False,
    ),
    TextCase(
        "QA-REF-05",
        "Referencia vacía",
        "Pulsar el enlace vacío.",
        "No navega, no lanza excepción y no abre pestañas.",
        "Href ref: sin contenido.",
        '<p><a href="ref:">referencia vacía</a></p>',
        expected_reference=False,
    ),
    TextCase(
        "QA-REF-06",
        "Referencia malformada",
        "Pulsar el enlace.",
        "No navega ni crea pestañas; mensaje controlado.",
        "Versículo no numérico.",
        '<p><a href="ref:Juan 3:abc">Juan 3:abc</a></p>',
        expected_reference=False,
    ),
    TextCase(
        "QA-REF-07",
        "Referencia percent-encoded",
        "Pulsar el enlace.",
        "Se decodifica y navega a Juan 3:16 con la Biblia QA.",
        "Percent-encoding en href.",
        '<p><a href="ref:Juan%203%3A16">Juan%203%3A16</a></p>',
        expected_reference=True,
    ),
    TextCase(
        "QA-REF-08",
        "Referencias encadenadas",
        "Pulsar cada enlace generado.",
        "Se generan enlaces independientes para Génesis 1:1 y Juan 3:16.",
        "Cadena de referencias.",
        "<ref>Génesis 1:1; Juan 3:16</ref>",
        expected_reference=True,
    ),
    TextCase(
        "QA-REF-09",
        "Referencia inválida desde acciones de workspace",
        "Hacer clic central y usar el menú contextual sobre el enlace.",
        "No se crea un workspace nuevo ni se mueve otro workspace.",
        "Acción de workspace con destino inválido.",
        '<p><a href="ref:NoSuchBook 1:1">NoSuchBook 1:1</a></p>',
        expected_reference=False,
    ),
    TextCase(
        "QA-REF-10",
        "Referencia válida después de las inválidas",
        "Pulsar el enlace.",
        "La navegación normal sigue funcionando.",
        "Recuperación tras referencias inválidas.",
        '<p><a href="ref:Juan 3:16">Juan 3:16</a></p>',
        expected_reference=True,
    ),
    TextCase(
        "QA-REF-11",
        "Referencia de capítulo (sin versículo)",
        "Pulsar el enlace.",
        "Navega al capítulo 3 de Juan; no inventa un versículo.",
        "Capítulo sin versículo.",
        '<p><a href="ref:Juan 3">Juan 3</a></p>',
        expected_reference=True,
    ),
    TextCase(
        "QA-REF-12",
        "Rango de referencia malformado",
        "Pulsar el enlace.",
        "No navega ni lanza una excepción.",
        "Rango sin versículo final.",
        '<p><a href="ref:Juan 3:16-">Juan 3:16-</a></p>',
        expected_reference=False,
    ),
]

# ── image cases for the text renderer ────────────────────────────────────
TEXT_CASES += [
    TextCase(
        "QA-IMG-TXT-01",
        "Imagen PNG válida (texto enriquecido)",
        "Abrir esta entrada.",
        "Se ve la imagen 240×180 (franjas y rótulo PNG) y la descripción permanece visible.",
        "Extracción de imagen en to_rich().",
        f"<p>{_img(PNG_CONTROL_240X180, 'png')}</p>",
        expected_images=1,
    ),
    TextCase(
        "QA-IMG-TXT-02",
        "Base64 inválido",
        "Abrir esta entrada.",
        "La etiqueta de imagen se descarta; no hay excepción ni texto de data URI.",
        "Base64 inválido.",
        '<p><img src="data:image/png;base64,!!!!"></p>',
        expected_images=0,
    ),
    TextCase(
        "QA-IMG-TXT-03",
        "Dimensiones por encima del límite",
        "Abrir esta entrada.",
        "La imagen se rechaza antes de dibujarse; el texto sigue visible.",
        "Cabecera PNG de 10000x4001.",
        f"<p>{_img(over_pixel_png(), 'png')}</p>",
        expected_images=0,
    ),
    TextCase(
        "QA-IMG-TXT-04",
        "Imagen corrupta/truncada",
        "Abrir esta entrada.",
        "No se muestra imagen rota ni se lanza una excepción.",
        "Firma PNG seguida de datos insuficientes.",
        '<p><img src="data:image/png;base64,iVBORw0KGgo="></p>',
        expected_images=0,
    ),
    TextCase(
        "QA-IMG-TXT-05",
        "Imagen válida posterior a rechazadas",
        "Abrir esta entrada.",
        "Se ve la imagen 240×180; la recuperación es correcta.",
        "PNG 240×180 válido después de casos inválidos.",
        f"<p>{_img(PNG_CONTROL_240X180, 'png')}</p>",
        expected_images=1,
    ),
]

# ── atlas image cases ────────────────────────────────────────────────────
ATLAS_CASES: list[ImageCase] = [
    ImageCase(
        "QA-000-INDEX",
        "Índice del atlas adversarial",
        "Ver QA-References para las instrucciones completas.",
        "Se muestra una imagen válida 240×180 de índice.",
        "Índice inicial.",
        payload=PNG_CONTROL_240X180,
    ),
    ImageCase(
        "QA-ATL-01",
        "PNG válido",
        "Seleccionar esta entrada.",
        "Se ve la imagen 240×180 con franjas y rótulo PNG.",
        "PNG 240×180.",
        payload=PNG_CONTROL_240X180,
    ),
    ImageCase(
        "QA-ATL-02",
        "JPEG válido",
        "Seleccionar esta entrada.",
        "Se ve la imagen 240×180 con franjas y rótulo JPEG.",
        "JPEG 240×180.",
        payload=JPEG_CONTROL_240X180,
        declared_mime="jpeg",
    ),
    ImageCase(
        "QA-ATL-03",
        "Base64 inválido",
        "Seleccionar esta entrada.",
        "Sin imagen; estado de error controlado, sin excepción.",
        "Data URI con base64 no válido.",
        raw_html='<p><img src="data:image/png;base64,!!!!"></p>',
        expected_picture=False,
    ),
    ImageCase(
        "QA-ATL-04",
        "Base64 truncado",
        "Seleccionar esta entrada.",
        "Sin imagen; estado de error controlado.",
        "Solo la firma PNG codificada.",
        raw_html='<p><img src="data:image/png;base64,iVBORw0KGgo="></p>',
        expected_picture=False,
    ),
    ImageCase(
        "QA-ATL-05",
        "MIME incompatible con el formato efectivo",
        "Seleccionar esta entrada.",
        "La firma JPEG manda: se ve la imagen JPEG 240×180, sin confiar en el MIME declarado.",
        "JPEG 240×180 declarado como image/png.",
        payload=JPEG_CONTROL_240X180,
        declared_mime="png",
    ),
    ImageCase(
        "QA-ATL-06",
        "MIME no soportado",
        "Seleccionar esta entrada.",
        "Sin imagen; SVG no se acepta desde data URI.",
        "PNG declarado como image/svg+xml.",
        raw_html=f'<p><img src="data:image/svg+xml;base64,{base64.b64encode(PNG_4X3).decode()}"></p>',
        expected_picture=False,
    ),
    ImageCase(
        "QA-ATL-07",
        "Imagen corrupta",
        "Seleccionar esta entrada.",
        "Sin imagen; sin excepción.",
        "Firma PNG y basura.",
        payload=PNG_SIGNATURE + b"not-a-png",
        declared_mime="png",
        expected_picture=False,
    ),
    ImageCase(
        "QA-ATL-08",
        "Payload por encima de MAX_PICTURE_BYTES",
        "Seleccionar esta entrada; es el caso pesado del atlas.",
        "Rechazo antes de decodificar píxeles; sin excepción.",
        f"BMP de {MAX_PICTURE_BYTES + 1} bytes.",
        payload_factory="over-byte",
        declared_mime="bmp",
        expected_picture=False,
    ),
    ImageCase(
        "QA-ATL-09",
        "Dimensiones por encima de MAX_PICTURE_PIXELS",
        "Seleccionar esta entrada.",
        "Rechazo por píxeles antes de dibujar; sin excepción.",
        "Cabecera PNG de 10000x4001.",
        payload_factory="over-pixel",
        declared_mime="png",
        expected_picture=False,
    ),
    ImageCase(
        "QA-ATL-10",
        "Exactamente MAX_PICTURE_PIXELS",
        "Seleccionar esta entrada; puede consumir memoria por el límite permitido.",
        "La validación la acepta; la decodificación puede ser pesada.",
        "PNG 1-bit de 10000x4000 (40.000.000 píxeles).",
        payload_factory="boundary",
        declared_mime="png",
    ),
    ImageCase(
        "QA-ATL-11",
        "Imagen válida posterior a los rechazos",
        "Seleccionar esta entrada.",
        "Se ve la imagen 240×180; el atlas se recupera.",
        "PNG 240×180 válido después de casos inválidos.",
        payload=PNG_CONTROL_240X180,
    ),
]

# ── encrypted-only crypto faults ─────────────────────────────────────────
CRYPTO_CASES: list[ImageCase] = [
    ImageCase(
        "QA-CRYPTO-01",
        "Registro cifrado válido",
        "Abrir este módulo y seleccionar esta entrada.",
        "La imagen 240×180 se descifra y se muestra.",
        "SQLitePlus + PNG 240×180 válido.",
        payload=PNG_CONTROL_240X180,
    ),
    ImageCase(
        "QA-CRYPTO-02",
        "Payload cifrado vacío",
        "Seleccionar esta entrada.",
        "Sin imagen; el fallo se presenta de forma controlada.",
        "SQLitePlus que descifra a cadena vacía.",
        raw_html="",
        encrypt_mode="empty",
        expected_picture=False,
    ),
    ImageCase(
        "QA-CRYPTO-03",
        "Registro cifrado truncado",
        "Seleccionar esta entrada.",
        "Error de descifrado controlado; no se destruye la ventana.",
        "Cifrado truncado en bloques completos.",
        payload=PNG_4X3,
        encrypt_mode="truncated",
        expected_picture=False,
    ),
    ImageCase(
        "QA-CRYPTO-04",
        "Registro cifrado con clave incorrecta",
        "Seleccionar esta entrada.",
        "Error de cabecera/clave controlado; no se muestra basura.",
        "SQLitePlus cifrado con otra clave.",
        payload=PNG_4X3,
        encrypt_mode="wrong-key",
        expected_picture=False,
    ),
    ImageCase(
        "QA-CRYPTO-05",
        "Imagen malformada dentro de cifrado válido",
        "Seleccionar esta entrada.",
        "El descifrado es válido, pero la imagen se rechaza de forma controlada.",
        "SQLitePlus válido con base64 inválido.",
        raw_html='<p><img src="data:image/png;base64,!!!!"></p>',
        expected_picture=False,
    ),
    ImageCase(
        "QA-CRYPTO-06",
        "Imagen válida posterior a fallos criptográficos",
        "Seleccionar esta entrada.",
        "La imagen 240×180 se muestra; el módulo sigue estable.",
        "SQLitePlus válido después de fallos.",
        payload=PNG_CONTROL_240X180,
    ),
]

# ── maps (.mapx) image cases ─────────────────────────────────────────────
MAP_CASES: list[MapCase] = [
    MapCase(
        "QA-MAP-01",
        "Imagen de mapa válida",
        "Abrir el módulo y seleccionar esta entrada.",
        "Se ve la imagen 240×180 y el tamaño se indica en la lista.",
        "PNG 240×180 en Graphics.Picture.",
        PNG_CONTROL_240X180,
        True,
    ),
    MapCase(
        "QA-MAP-02",
        "Imagen de mapa corrupta",
        "Seleccionar esta entrada.",
        "Sin imagen; sin excepción ni imagen rota.",
        "Bytes que no son una imagen.",
        b"not an image",
        False,
    ),
    MapCase(
        "QA-MAP-03",
        "Imagen de mapa por encima del límite de píxeles",
        "Seleccionar esta entrada.",
        "Rechazo controlado; sin asignación desproporcionada.",
        "Cabecera PNG 10000x4001.",
        over_pixel_png(),
        False,
    ),
    MapCase(
        "QA-MAP-04",
        "Imagen de mapa válida posterior a rechazos",
        "Seleccionar esta entrada.",
        "Se ve la imagen 240×180; el visor se recupera.",
        "PNG 240×180 válido después de fallos.",
        PNG_CONTROL_240X180,
        True,
    ),
]


def index_html() -> str:
    """Readable index for the text module and the manual QA guide."""
    rows = []
    for case in TEXT_CASES:
        rows.append(
            f"<tr><td>{_html.escape(case.case_id)}</td>"
            f"<td>{_html.escape(case.description)}</td>"
            f"<td>{_html.escape(case.expected)}</td></tr>"
        )
    for case in ATLAS_CASES:
        rows.append(
            f"<tr><td>{_html.escape(case.case_id)}</td>"
            f"<td>{_html.escape(case.description)}</td>"
            f"<td>{_html.escape(case.expected)}</td></tr>"
        )
    return (
        "<h1>esword4linux — QA adversarial sintético</h1>"
        "<p><b>Contenido sintético y redistribuible.</b> No contiene módulos "
        "comerciales, scripts, recursos remotos ni datos privados.</p>"
        "<p>Este módulo es el libro de instrucciones. El atlas "
        "<code>QA-Stress-Test</code> contiene las imágenes; "
        "<code>QA-References</code> contiene las referencias y el texto; "
        "<code>QA-Maps</code> contiene las pruebas de .mapx.</p>"
        "<table><tr><th>ID</th><th>Caso</th><th>Esperado</th></tr>"
        + "".join(rows)
        + "</table>"
    )


INDEX_CASE = TextCase(
    "QA-000-INDEX",
    "Índice e instrucciones",
    "Leer esta entrada antes de ejecutar los casos.",
    "El índice se muestra completo; sirve de referencia para el resto.",
    "Documentación del módulo QA.",
    index_html(),
)

# Keep the index first and a valid final entry after all defects.
TEXT_CASES.insert(0, INDEX_CASE)
TEXT_CASES.append(
    TextCase(
        "QA-ZZZ-END",
        "Entrada final válida",
        "Abrir esta entrada.",
        "La aplicación sigue operativa después de todos los casos.",
        "Recuperación final.",
        "<p>Fin del QA-adversarial. La aplicación debe seguir navegable.</p>",
    )
)
