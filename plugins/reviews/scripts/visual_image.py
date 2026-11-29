#!/usr/bin/env python3
"""Standard-library PNG codec, colour math and drawing helpers for visual review (issue 381).

The reviews package ships to every harness with no third-party runtime packages, so this module
reads and writes PNG with ``zlib`` and ``struct`` alone. It decodes 8-bit RGB (colour type 2),
RGBA (colour type 6) and palette (colour type 3, with ``PLTE`` and ``tRNS``) images that are not
interlaced, across all five scanline filters. Anything else fails closed with
:class:`VisualInputError`, whose exit code is 2: 16-bit samples, greyscale, Adam7 interlacing, a
bad signature or CRC, an unknown critical chunk, and image data that is truncated or longer than
the header declares. A ``tRNS`` colour key on an RGB image is ignored, so those pixels stay
opaque. Every decoded image is held as RGBA, four bytes a pixel, row by row.

Speed comes from three places. Up and Sub are undone with SWAR arithmetic: a whole row is one
Python integer and its eight-bit lanes are added without carries crossing between them, so a 1440
pixel row costs a handful of big-integer operations. Paeth and Average are sequential, so they
run byte by byte, but Paeth copies every run of zero filter bytes whose left neighbour already
equals the byte above it: in that state the predictor is the byte above, so the run is the row
above. Flat UI screenshots are mostly such runs. The encoder uses the same fact in reverse.

Drawing never paints inside a candidate unless asked to outline a box. :func:`add_rulers` puts
the 0 to 10 coordinate ticks in an outer margin and copies the image into the middle unchanged,
so a one pixel border in the capture stays visible (the UICrit finding the issue cites).

Colour math follows Björn Ottosson's public-domain sRGB to OKLab transform, and WCAG 2.1 relative
luminance and contrast ratio.
"""

from __future__ import annotations

import math
import re
import struct
import sys
import zlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SUPPORTED_FORMAT = "8-bit RGB/RGBA non-interlaced PNG (an 8-bit palette PNG is also accepted)"
#: The largest image accepted, in pixels: a guard against decompression bombs.
MAX_PIXELS = 100_000_000
#: The most text a single tEXt, zTXt or iTXt chunk may inflate to; larger chunks are ignored.
MAX_TEXT_BYTES = 1 << 16
FILTER_NONE, FILTER_SUB, FILTER_UP, FILTER_AVERAGE, FILTER_PAETH = range(5)
#: The widest image the hygiene pass analyses at full resolution; wider ones are downsampled.
ANALYSIS_MAX_WIDTH = 1440
#: ``memoryview`` format code of one packed RGBA pixel (four bytes, native byte order).
PIXEL_CODE = "I" if struct.calcsize("I") == 4 else "L"

RULER_BACKGROUND = (232, 232, 232, 255)
RULER_INK = (20, 20, 20, 255)
SHEET_BACKGROUND = (40, 40, 40, 255)
SHEET_INK = (245, 245, 245, 255)
BOX_COLORS = (
    (255, 0, 255, 255),
    (0, 229, 255, 255),
    (255, 196, 0, 255),
    (255, 64, 64, 255),
    (64, 255, 96, 255),
)
BOX_THICKNESS = 2

Box = tuple[int, int, int, int]
Color = tuple[int, int, int, int]

_COLOR_TYPE_NAMES = {0: "greyscale", 2: "RGB", 3: "palette", 4: "greyscale+alpha", 6: "RGBA"}
_NONZERO = re.compile(rb"[^\x00]")
_NONZERO_RUN = re.compile(rb"[^\x00]+")


class VisualInputError(Exception):
    """An image or input file the visual review cannot use. The CLI exits 2 for it."""

    exit_code = 2


@dataclass
class Image:
    """An RGBA image: ``data`` holds ``width * height`` pixels of four bytes, row by row."""

    width: int
    height: int
    data: bytearray
    text: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise VisualInputError(
                f"image must have a positive size, not {self.width}x{self.height}"
            )
        if len(self.data) != self.width * self.height * 4:
            raise ValueError(
                f"RGBA data holds {len(self.data)} bytes; {self.width}x{self.height} needs "
                f"{self.width * self.height * 4}"
            )

    @property
    def stride(self) -> int:
        return self.width * 4

    def pixel(self, x: int, y: int) -> Color:
        index = (y * self.width + x) * 4
        data = self.data
        return data[index], data[index + 1], data[index + 2], data[index + 3]

    def row(self, y: int) -> bytes:
        return bytes(self.data[y * self.stride : (y + 1) * self.stride])

    def copy(self) -> Image:
        return Image(self.width, self.height, bytearray(self.data), dict(self.text))


def _rgba(color: Sequence[int]) -> bytes:
    if len(color) not in (3, 4) or any(not 0 <= int(c) <= 255 for c in color):
        raise ValueError(f"colour must be three or four values from 0 to 255, not {color!r}")
    return bytes((*color, 255) if len(color) == 3 else color)


def new_image(width: int, height: int, color: Sequence[int] = (0, 0, 0, 255)) -> Image:
    return Image(width, height, bytearray(_rgba(color) * (width * height)))


# --- SWAR helpers: a row as one integer, eight-bit lanes, no carries between lanes -------------

_MASKS: dict[int, tuple[int, int, int]] = {}


def _masks(length: int) -> tuple[int, int, int]:
    masks = _MASKS.get(length)
    if masks is None:
        low = int.from_bytes(b"\x7f" * length, "little")
        high = int.from_bytes(b"\x80" * length, "little")
        masks = _MASKS[length] = (low, high, (1 << (8 * length)) - 1)
    return masks


def _add_lanes(x: int, y: int, low: int, high: int) -> int:
    return ((x & low) + (y & low)) ^ ((x ^ y) & high)


def _sub_lanes(x: int, y: int, low: int, high: int) -> int:
    return ((x | high) - (y & low)) ^ ((x ^ ~y) & high)


# --- decoding --------------------------------------------------------------------------------


def _chunk_name(kind: bytes) -> str:
    return kind.decode("ascii", "replace")


def _unsupported(detail: str) -> VisualInputError:
    return VisualInputError(f"unsupported PNG: {detail}; expected an {SUPPORTED_FORMAT}")


def read_png(path: str | Path) -> Image:
    """Read and decode the PNG at ``path``; every failure is a :class:`VisualInputError`."""
    try:
        blob = Path(path).read_bytes()
    except FileNotFoundError:
        raise VisualInputError(f"image not found: {path}") from None
    except OSError as exc:
        raise VisualInputError(f"cannot read image {path}: {exc.strerror or exc}") from None
    try:
        return decode_png(blob)
    except VisualInputError as exc:
        raise VisualInputError(f"{path}: {exc}") from None


def decode_png(blob: bytes | bytearray | memoryview) -> Image:
    """Decode a PNG into an RGBA :class:`Image`, or fail closed with :class:`VisualInputError`."""
    blob = bytes(blob)
    if not blob.startswith(PNG_SIGNATURE):
        raise VisualInputError(f"not a PNG (bad signature); expected an {SUPPORTED_FORMAT}")
    header: tuple[int, int, int] | None = None
    palette: bytes | None = None
    transparency: bytes | None = None
    idat: list[bytes] = []
    text: dict[str, str] = {}
    ended = False
    pos = len(PNG_SIGNATURE)
    size = len(blob)
    while pos < size:
        if pos + 8 > size:
            raise VisualInputError("truncated PNG: a chunk header is cut short")
        length, kind = struct.unpack_from(">I4s", blob, pos)
        if length > 0x7FFFFFFF:
            raise VisualInputError(f"corrupt PNG: {_chunk_name(kind)} chunk length out of range")
        end = pos + 12 + length
        if end > size:
            raise VisualInputError(f"truncated PNG: the {_chunk_name(kind)} chunk is cut short")
        body = blob[pos + 8 : pos + 8 + length]
        (crc,) = struct.unpack_from(">I", blob, pos + 8 + length)
        if zlib.crc32(kind + body) != crc:
            raise VisualInputError(f"corrupt PNG: CRC mismatch in the {_chunk_name(kind)} chunk")
        if header is None and kind != b"IHDR":
            raise VisualInputError("corrupt PNG: the first chunk is not IHDR")
        pos = end
        if kind == b"IHDR":
            if header is not None:
                raise VisualInputError("corrupt PNG: more than one IHDR chunk")
            header = _parse_header(body)
        elif kind == b"PLTE":
            if len(body) % 3 or not 3 <= len(body) <= 768:
                raise VisualInputError("corrupt PNG: PLTE must hold 1 to 256 RGB entries")
            palette = body
        elif kind == b"tRNS":
            transparency = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            ended = True
            break
        elif kind in (b"tEXt", b"zTXt", b"iTXt"):
            entry = _parse_text(kind, body)
            if entry is not None:
                text[entry[0]] = entry[1]
        elif not kind[0] & 0x20:
            raise _unsupported(f"unknown critical chunk {_chunk_name(kind)}")
    if header is None:
        raise VisualInputError("truncated PNG: no IHDR chunk")
    if not ended:
        raise VisualInputError("truncated PNG: no IEND chunk")
    if not idat:
        raise VisualInputError("corrupt PNG: no IDAT image data")
    width, height, color_type = header
    channels = {2: 3, 6: 4, 3: 1}[color_type]
    stride = width * channels
    raw = _inflate(b"".join(idat), height * (stride + 1))
    pixels = _unfilter(raw, height, stride, channels)
    if color_type == 6:
        rgba = pixels
    elif color_type == 2:
        rgba = _rgb_to_rgba(pixels)
    else:
        rgba = _expand_palette(pixels, palette, transparency)
    return Image(width, height, rgba, text)


def _parse_header(body: bytes) -> tuple[int, int, int]:
    if len(body) != 13:
        raise VisualInputError("corrupt PNG: IHDR must be 13 bytes")
    width, height, depth, color_type, compression, filtering, interlace = struct.unpack(
        ">IIBBBBB", body
    )
    if not 0 < width <= 0x7FFFFFFF or not 0 < height <= 0x7FFFFFFF:
        raise VisualInputError(f"corrupt PNG: image size {width}x{height} is out of range")
    if compression or filtering:
        raise VisualInputError("corrupt PNG: unknown compression or filter method")
    if interlace == 1:
        raise _unsupported("Adam7 interlaced image")
    if interlace:
        raise VisualInputError(f"corrupt PNG: unknown interlace method {interlace}")
    if color_type not in (2, 3, 6):
        name = _COLOR_TYPE_NAMES.get(color_type, "unknown")
        raise _unsupported(f"colour type {color_type} ({name})")
    if depth != 8:
        raise _unsupported(f"{depth}-bit samples")
    if width * height > MAX_PIXELS:
        raise _unsupported(f"{width}x{height} is larger than {MAX_PIXELS} pixels")
    return width, height, color_type


def _inflate(data: bytes, expected: int) -> bytes:
    inflater = zlib.decompressobj()
    try:
        raw = inflater.decompress(data, expected + 1)
    except zlib.error as exc:
        raise VisualInputError(f"corrupt PNG: the image data does not inflate ({exc})") from None
    if len(raw) > expected:
        raise VisualInputError("corrupt PNG: more image data than IHDR declares")
    if len(raw) < expected:
        raise VisualInputError(
            f"truncated PNG: image data ends after {len(raw)} of {expected} bytes"
        )
    if not inflater.eof:
        raise VisualInputError("truncated PNG: the compressed image stream is cut short")
    return raw


def _inflate_text(data: bytes) -> bytes | None:
    inflater = zlib.decompressobj()
    out = inflater.decompress(data, MAX_TEXT_BYTES + 1)
    if len(out) > MAX_TEXT_BYTES or not inflater.eof:
        return None
    return out


def _parse_text(kind: bytes, body: bytes) -> tuple[str, str] | None:
    """Parse one text chunk; a malformed or oversized ancillary chunk is ignored."""
    if len(body) > MAX_TEXT_BYTES:
        return None
    key, sep, rest = body.partition(b"\0")
    if not sep or not 1 <= len(key) <= 79:
        return None
    try:
        if kind == b"tEXt":
            return key.decode("latin-1"), rest.decode("latin-1")
        if kind == b"zTXt":
            if not rest or rest[0] != 0:
                return None
            value = _inflate_text(rest[1:])
            return None if value is None else (key.decode("latin-1"), value.decode("latin-1"))
        if len(rest) < 2 or rest[1] != 0:
            return None
        compressed = rest[0]
        _language, sep_lang, rest = rest[2:].partition(b"\0")
        _translated, sep_kw, value = rest.partition(b"\0")
        if not sep_lang or not sep_kw:
            return None
        if compressed:
            value = _inflate_text(value)
            if value is None:
                return None
        return key.decode("latin-1"), value.decode("utf-8")
    except (UnicodeDecodeError, zlib.error):
        return None


def _unfilter(raw: bytes, height: int, stride: int, bpp: int) -> bytearray:
    out = bytearray(height * stride)
    prior = bytes(stride)
    low, high, _mask = _masks(stride)
    pos = 0
    for y in range(height):
        kind = raw[pos]
        line = raw[pos + 1 : pos + 1 + stride]
        pos += stride + 1
        if kind == FILTER_NONE:
            cur = line
        elif kind == FILTER_SUB:
            cur = _unsub(line, bpp)
        elif kind == FILTER_UP:
            total = _add_lanes(
                int.from_bytes(line, "little"), int.from_bytes(prior, "little"), low, high
            )
            cur = total.to_bytes(stride, "little")
        elif kind == FILTER_AVERAGE:
            cur = bytes(_unaverage(line, prior, bpp))
        elif kind == FILTER_PAETH:
            cur = bytes(_unpaeth(line, prior, bpp))
        else:
            raise VisualInputError(f"corrupt PNG: row {y} uses unknown filter type {kind}")
        out[y * stride : (y + 1) * stride] = cur
        prior = cur
    return out


def _unsub(line: bytes, bpp: int) -> bytes:
    """Undo Sub: a prefix sum per channel lane, by Hillis-Steele doubling on one integer."""
    length = len(line)
    low, high, mask = _masks(length)
    total = int.from_bytes(line, "little")
    step = bpp
    while step < length:
        total = _add_lanes(total, (total << (8 * step)) & mask, low, high)
        step <<= 1
    return total.to_bytes(length, "little")


def _unaverage(line: bytes, prior: bytes, bpp: int) -> bytearray:
    length = len(line)
    out = bytearray(length)
    for i in range(min(bpp, length)):
        out[i] = (line[i] + (prior[i] >> 1)) & 0xFF
    for i in range(bpp, length):
        out[i] = (line[i] + ((out[i - bpp] + prior[i]) >> 1)) & 0xFF
    return out


def _unpaeth(line: bytes, prior: bytes, bpp: int) -> bytearray:
    """Undo Paeth, copying zero runs while the left neighbour equals the byte above it.

    With ``a`` (left) equal to ``c`` (above left), the Paeth distances are ``|b - c|``, ``0`` and
    ``|b - c|``, so the predictor is ``b`` (above). A zero filter byte then reproduces the byte
    above, which keeps the next byte in the same state. ``synced`` counts the trailing bytes that
    equal the row above; once it reaches ``bpp`` every left neighbour does.
    """
    length = len(line)
    out = bytearray(length)
    search = _NONZERO.search
    i = 0
    synced = bpp
    while i < length:
        if synced >= bpp:
            found = search(line, i)
            stop = found.start() if found is not None else length
            if stop > i:
                out[i:stop] = prior[i:stop]
                i = stop
                if i == length:
                    break
        b = prior[i]
        if i >= bpp:
            a = out[i - bpp]
            c = prior[i - bpp]
            pa = b - c if b >= c else c - b
            pb = a - c if a >= c else c - a
            pc = a + b - c - c
            if pc < 0:
                pc = -pc
            if pa <= pb and pa <= pc:
                value = (line[i] + a) & 0xFF
            elif pb <= pc:
                value = (line[i] + b) & 0xFF
            else:
                value = (line[i] + c) & 0xFF
        else:
            value = (line[i] + b) & 0xFF
        out[i] = value
        if value == b:
            synced += 1
        else:
            synced = 0
        i += 1
    return out


def _rgb_to_rgba(pixels: bytes | bytearray) -> bytearray:
    count = len(pixels) // 3
    out = bytearray(count * 4)
    out[0::4] = pixels[0::3]
    out[1::4] = pixels[1::3]
    out[2::4] = pixels[2::3]
    out[3::4] = b"\xff" * count
    return out


def _expand_palette(
    indices: bytes | bytearray, palette: bytes | None, transparency: bytes | None
) -> bytearray:
    if palette is None:
        raise VisualInputError("corrupt PNG: a palette image has no PLTE chunk")
    entries = len(palette) // 3
    alpha = bytes(transparency or b"")
    if len(alpha) > entries:
        raise VisualInputError("corrupt PNG: tRNS has more entries than PLTE")
    if indices and max(indices) >= entries:
        raise VisualInputError("corrupt PNG: a palette index is outside PLTE")
    pad = bytes(256 - entries)
    tables = (
        palette[0::3] + pad,
        palette[1::3] + pad,
        palette[2::3] + pad,
        alpha + b"\xff" * (256 - len(alpha)),
    )
    indices = bytes(indices)
    out = bytearray(len(indices) * 4)
    for channel, table in enumerate(tables):
        out[channel::4] = indices.translate(table)
    return out


# --- encoding --------------------------------------------------------------------------------


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _text_chunk(key: str, value: str) -> bytes:
    try:
        keyword = key.encode("latin-1")
    except UnicodeEncodeError:
        raise ValueError(f"PNG text keyword must be Latin-1: {key!r}") from None
    if not 1 <= len(keyword) <= 79 or b"\0" in keyword:
        raise ValueError(f"PNG text keyword must be 1 to 79 bytes with no NUL: {key!r}")
    try:
        return _chunk(b"tEXt", keyword + b"\0" + value.encode("latin-1"))
    except UnicodeEncodeError:
        return _chunk(b"iTXt", keyword + b"\0\0\0\0\0" + value.encode("utf-8"))


def _filter_sub(line: bytes, prior: bytes, bpp: int) -> bytes:
    low, high, mask = _masks(len(line))
    value = int.from_bytes(line, "little")
    return _sub_lanes(value, (value << (8 * bpp)) & mask, low, high).to_bytes(len(line), "little")


def _filter_up(line: bytes, prior: bytes, bpp: int) -> bytes:
    low, high, _mask = _masks(len(line))
    value = _sub_lanes(int.from_bytes(line, "little"), int.from_bytes(prior, "little"), low, high)
    return value.to_bytes(len(line), "little")


def _filter_average(line: bytes, prior: bytes, bpp: int) -> bytes:
    out = bytearray(len(line))
    for i, x in enumerate(line):
        a = line[i - bpp] if i >= bpp else 0
        out[i] = (x - ((a + prior[i]) >> 1)) & 0xFF
    return bytes(out)


def _filter_paeth(line: bytes, prior: bytes, bpp: int) -> bytes:
    """Paeth, computed only where this byte or its left neighbour differs from the row above."""
    length = len(line)
    _low, _high, mask = _masks(length)
    diff = int.from_bytes(line, "little") ^ int.from_bytes(prior, "little")
    touched = ((diff | (diff << (8 * bpp))) & mask).to_bytes(length, "little")
    out = bytearray(length)
    for run in _NONZERO_RUN.finditer(touched):
        for i in range(run.start(), run.end()):
            b = prior[i]
            if i >= bpp:
                a = line[i - bpp]
                c = prior[i - bpp]
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - c - c)
                predictor = a if pa <= pb and pa <= pc else b if pb <= pc else c
            else:
                predictor = b
            out[i] = (line[i] - predictor) & 0xFF
    return bytes(out)


_FILTERS = (
    lambda line, prior, bpp: line,
    _filter_sub,
    _filter_up,
    _filter_average,
    _filter_paeth,
)


def encode_png(
    image: Image,
    *,
    filter_type: int | Sequence[int] = FILTER_UP,
    alpha: bool | None = None,
    text: Mapping[str, str] | None = None,
    level: int = 6,
) -> bytes:
    """Encode ``image`` as an 8-bit PNG.

    ``filter_type`` is one filter for every row, or a sequence cycled row by row. ``alpha=None``
    writes RGB when every pixel is opaque and RGBA otherwise. ``text`` becomes tEXt chunks, or
    iTXt for values outside Latin-1.
    """
    schedule = [filter_type] if isinstance(filter_type, int) else list(filter_type)
    if not schedule or any(kind not in range(5) for kind in schedule):
        raise ValueError(f"filter types must be 0 to 4, not {filter_type!r}")
    count = image.width * image.height
    if alpha is None:
        alpha = image.data[3::4] != b"\xff" * count
    channels = 4 if alpha else 3
    if alpha:
        pixels = bytes(image.data)
    else:
        pixels = bytearray(count * 3)
        pixels[0::3] = image.data[0::4]
        pixels[1::3] = image.data[1::4]
        pixels[2::3] = image.data[2::4]
        pixels = bytes(pixels)
    stride = image.width * channels
    prior = bytes(stride)
    parts: list[bytes] = []
    for y in range(image.height):
        line = pixels[y * stride : (y + 1) * stride]
        kind = schedule[y % len(schedule)]
        parts.append(bytes((kind,)))
        parts.append(_FILTERS[kind](line, prior, channels))
        prior = line
    header = struct.pack(">IIBBBBB", image.width, image.height, 8, 6 if alpha else 2, 0, 0, 0)
    chunks = [PNG_SIGNATURE, _chunk(b"IHDR", header)]
    chunks.extend(_text_chunk(key, value) for key, value in (text or {}).items())
    chunks.append(_chunk(b"IDAT", zlib.compress(b"".join(parts), level)))
    chunks.append(_chunk(b"IEND", b""))
    return b"".join(chunks)


def write_png(path: str | Path, image: Image, **options) -> None:
    try:
        Path(path).write_bytes(encode_png(image, **options))
    except OSError as exc:
        raise VisualInputError(f"cannot write {path}: {exc.strerror or exc}") from None


# --- drawing ---------------------------------------------------------------------------------


def _check_box(image: Image, box: Iterable[int]) -> Box:
    try:
        left, top, right, bottom = (int(v) for v in box)
    except (TypeError, ValueError):
        raise VisualInputError(f"a box must be four integers, not {box!r}") from None
    if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
        raise VisualInputError(
            f"box {(left, top, right, bottom)} is empty or outside the "
            f"{image.width}x{image.height} image"
        )
    return left, top, right, bottom


def crop(image: Image, box: Iterable[int]) -> Image:
    """Return the region ``(left, top, right, bottom)`` as a new image, at full resolution."""
    left, top, right, bottom = _check_box(image, box)
    stride = image.stride
    rows = [image.data[y * stride + left * 4 : y * stride + right * 4] for y in range(top, bottom)]
    return Image(right - left, bottom - top, bytearray(b"".join(rows)))


def fill_rect(image: Image, box: Iterable[int], color: Sequence[int]) -> None:
    """Paint a rectangle in place, clipped to the image."""
    left, top, right, bottom = (int(v) for v in box)
    left, right = max(0, left), min(image.width, right)
    top, bottom = max(0, top), min(image.height, bottom)
    if left >= right or top >= bottom:
        return
    chunk = _rgba(color) * (right - left)
    stride = image.stride
    data = image.data
    for y in range(top, bottom):
        start = y * stride + left * 4
        data[start : start + len(chunk)] = chunk


def paste(target: Image, source: Image, x: int, y: int) -> None:
    """Copy ``source`` into ``target`` at ``(x, y)``; it must fit entirely."""
    if x < 0 or y < 0 or x + source.width > target.width or y + source.height > target.height:
        raise ValueError("pasted image does not fit inside the target")
    width = source.stride
    for row in range(source.height):
        start = (y + row) * target.stride + x * 4
        target.data[start : start + width] = source.data[row * width : (row + 1) * width]


def draw_outline(
    image: Image, box: Iterable[int], color: Sequence[int], thickness: int = BOX_THICKNESS
) -> None:
    """Outline a box in place: the band ``thickness`` pixels wide just inside its edges."""
    left, top, right, bottom = (int(v) for v in box)
    band = max(1, int(thickness))
    fill_rect(image, (left, top, right, top + band), color)
    fill_rect(image, (left, bottom - band, right, bottom), color)
    fill_rect(image, (left, top, left + band, bottom), color)
    fill_rect(image, (right - band, top, right, bottom), color)


def outline(
    image: Image,
    box: Iterable[int],
    *,
    color: Sequence[int] = BOX_COLORS[0],
    thickness: int = BOX_THICKNESS,
) -> Image:
    """Return a copy of ``image`` with ``box`` outlined; the input is not changed."""
    marked = image.copy()
    draw_outline(marked, _check_box(image, box), color, thickness)
    return marked


# A 5x7 bitmap font: each glyph is seven rows of five bits, most significant bit leftmost.
_FONT = {
    "0": (0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E),
    "1": (0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "2": (0x0E, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1F),
    "3": (0x1F, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0E),
    "4": (0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02),
    "5": (0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E),
    "6": (0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E),
    "7": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08),
    "8": (0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E),
    "9": (0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C),
    "A": (0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "C": (0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E),
    "D": (0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E),
    "E": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F),
    "F": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10),
    "I": (0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "N": (0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11),
    "O": (0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E),
    "R": (0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11),
    "T": (0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04),
}


def text_size(text: str, scale: int) -> tuple[int, int]:
    return max(0, len(text) * 6 * scale - scale), 7 * scale


def draw_text(image: Image, x: int, y: int, text: str, color: Sequence[int], scale: int) -> None:
    """Draw ``text`` with the built-in 5x7 font; characters it lacks are left blank."""
    for index, char in enumerate(text.upper()):
        glyph = _FONT.get(char)
        if glyph is None:
            continue
        origin = x + index * 6 * scale
        for row, bits in enumerate(glyph):
            for column in range(5):
                if bits & (0x10 >> column):
                    px = origin + column * scale
                    py = y + row * scale
                    fill_rect(image, (px, py, px + scale, py + scale), color)


def ruler_scale(width: int, height: int) -> int:
    return 1 if min(width, height) < 240 else 2


def ruler_margin(width: int, height: int) -> int:
    """Width of the outer border :func:`add_rulers` adds on every side."""
    scale = ruler_scale(width, height)
    return text_size("10", scale)[0] + 7 * scale


def add_rulers(
    image: Image,
    *,
    divisions: int = 10,
    background: Sequence[int] = RULER_BACKGROUND,
    ink: Sequence[int] = RULER_INK,
) -> Image:
    """Frame ``image`` in an outer margin carrying 0 to ``divisions`` ticks on all four edges.

    Ticks and labels are drawn only in the margin; the image is copied into the middle byte for
    byte, so no gridline crosses the candidate.
    """
    width, height = image.width, image.height
    scale = ruler_scale(width, height)
    margin = ruler_margin(width, height)
    framed = new_image(width + 2 * margin, height + 2 * margin, background)
    paste(framed, image, margin, margin)
    tick = 3 * scale
    for step in range(divisions + 1):
        x = margin + round(step * (width - 1) / divisions)
        y = margin + round(step * (height - 1) / divisions)
        fill_rect(framed, (x, margin - tick, x + 1, margin), ink)
        fill_rect(framed, (x, margin + height, x + 1, margin + height + tick), ink)
        fill_rect(framed, (margin - tick, y, margin, y + 1), ink)
        fill_rect(framed, (margin + width, y, margin + width + tick, y + 1), ink)
        label = str(step)
        label_w, label_h = text_size(label, scale)
        lx = min(max(0, x - label_w // 2), framed.width - label_w)
        ly = min(max(0, y - label_h // 2), framed.height - label_h)
        draw_text(framed, lx, margin - tick - scale - label_h, label, ink, scale)
        draw_text(framed, lx, margin + height + tick + scale, label, ink, scale)
        draw_text(framed, margin - tick - scale - label_w, ly, label, ink, scale)
        draw_text(framed, margin + width + tick + scale, ly, label, ink, scale)
    return framed


def contact_sheet(
    reference: Image,
    candidate: Image,
    *,
    boxes: Sequence[Iterable[int]] = (),
    gap: int = 16,
) -> tuple[Image, dict]:
    """Stitch ``Reference | Candidate | Annotated`` side by side.

    The reference and candidate panels are copied unchanged. The annotated panel is the candidate
    with each box outlined, framed by :func:`add_rulers`. The returned layout gives each panel's
    position on the sheet, and the annotated panel's ``interior`` (where the candidate sits).
    """
    annotated = candidate.copy()
    checked = [_check_box(candidate, box) for box in boxes]
    for index, box in enumerate(checked):
        draw_outline(annotated, box, BOX_COLORS[index % len(BOX_COLORS)], BOX_THICKNESS)
    framed = add_rulers(annotated)
    margin = ruler_margin(candidate.width, candidate.height)
    panels = (("reference", reference), ("candidate", candidate), ("annotated", framed))
    scale = 2 if max(p.height for _n, p in panels) >= 240 else 1
    label_h = text_size("A", scale)[1]
    top = gap + label_h + gap // 2
    sheet = new_image(
        gap + sum(p.width + gap for _n, p in panels),
        top + max(p.height for _n, p in panels) + gap,
        SHEET_BACKGROUND,
    )
    layout: list[dict] = []
    x = gap
    for name, panel in panels:
        paste(sheet, panel, x, top)
        draw_text(sheet, x, gap, name.upper(), SHEET_INK, scale)
        entry = {"name": name, "x": x, "y": top, "width": panel.width, "height": panel.height}
        if name == "annotated":
            entry["interior"] = {
                "x": x + margin,
                "y": top + margin,
                "width": candidate.width,
                "height": candidate.height,
            }
        layout.append(entry)
        x += panel.width + gap
    return sheet, {"panels": layout, "ruler_margin": margin, "boxes_px": [list(b) for b in checked]}


def analysis_factor(width: int, max_width: int = ANALYSIS_MAX_WIDTH) -> int:
    """The whole-number downsample factor that brings ``width`` to at most ``max_width``."""
    return max(1, -(-width // max_width))


def downsample(image: Image, factor: int) -> Image:
    """Keep every ``factor``-th pixel of every ``factor``-th row (nearest neighbour)."""
    if factor <= 1:
        return image
    width = image.width
    with memoryview(image.data) as raw, raw.cast(PIXEL_CODE) as pixels:
        rows = [
            pixels[y * width : (y + 1) * width : factor].tobytes()
            for y in range(0, image.height, factor)
        ]
    return Image(len(range(0, width, factor)), len(rows), bytearray(b"".join(rows)))


# --- colour ----------------------------------------------------------------------------------

_SRGB_TO_LINEAR = tuple(
    (v / 255) / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4
    for v in range(256)
)


def pixel_rgb(value: int) -> tuple[int, int, int]:
    """Split a packed pixel (from a ``PIXEL_CODE`` memoryview) into its R, G and B bytes."""
    packed = value.to_bytes(4, sys.byteorder)
    return packed[0], packed[1], packed[2]


def pack_pixel(r: int, g: int, b: int, a: int = 255) -> int:
    return int.from_bytes(bytes((r, g, b, a)), sys.byteorder)


def parse_hex_color(text: str) -> tuple[int, int, int]:
    value = text.strip().lstrip("#") if isinstance(text, str) else ""
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in value):
        raise ValueError(f"not a #rgb or #rrggbb colour: {text!r}")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def hex_color(rgb: Sequence[int]) -> str:
    return "#{:02x}{:02x}{:02x}".format(*rgb[:3])


def srgb8_to_oklab(r: int, g: int, b: int) -> tuple[float, float, float]:
    """Ottosson's sRGB to OKLab, from 8-bit gamma-encoded channels."""
    lr, lg, lb = _SRGB_TO_LINEAR[r], _SRGB_TO_LINEAR[g], _SRGB_TO_LINEAR[b]
    lms_l = math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb)
    lms_m = math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb)
    lms_s = math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb)
    return (
        0.2104542553 * lms_l + 0.7936177850 * lms_m - 0.0040720468 * lms_s,
        1.9779984951 * lms_l - 2.4285922050 * lms_m + 0.4505937099 * lms_s,
        0.0259040371 * lms_l + 0.7827717662 * lms_m - 0.8086757660 * lms_s,
    )


def oklab_to_srgb8(lightness: float, a: float, b: float) -> tuple[int, int, int]:
    """Ottosson's OKLab to sRGB, rounded and clipped to 8-bit channels."""
    lms_l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    lms_m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    lms_s = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (
        4.0767416621 * lms_l - 3.3077115913 * lms_m + 0.2309699292 * lms_s,
        -1.2684380046 * lms_l + 2.6097574011 * lms_m - 0.3413193965 * lms_s,
        -0.0041960863 * lms_l - 0.7034186147 * lms_m + 1.7076147010 * lms_s,
    )

    def encode(value: float) -> int:
        value = min(1.0, max(0.0, value))
        gamma = value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055
        return round(gamma * 255)

    return encode(linear[0]), encode(linear[1]), encode(linear[2])


def oklab_to_oklch(lightness: float, a: float, b: float) -> tuple[float, float, float]:
    return lightness, math.hypot(a, b), math.degrees(math.atan2(b, a)) % 360.0


def delta_e_ok(first: Sequence[float], second: Sequence[float]) -> float:
    """Euclidean distance in OKLab (Delta E OK)."""
    return math.dist(first[:3], second[:3])


def relative_luminance(rgb: Sequence[int]) -> float:
    """WCAG 2.1 relative luminance of an 8-bit sRGB colour."""
    return (
        0.2126 * _SRGB_TO_LINEAR[rgb[0]]
        + 0.7152 * _SRGB_TO_LINEAR[rgb[1]]
        + 0.0722 * _SRGB_TO_LINEAR[rgb[2]]
    )


def contrast_ratio(first: Sequence[int], second: Sequence[int]) -> float:
    """WCAG 2.1 contrast ratio, from 1 to 21."""
    lighter, darker = sorted((relative_luminance(first), relative_luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)
