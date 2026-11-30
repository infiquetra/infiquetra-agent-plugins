"""Tests for the standard-library PNG codec and drawing helpers (issue 381).

Every fixture is synthetic and built in the test. The decoder is checked against a naive
reference encoder written here, byte loop by byte loop, so a mistake shared by the module's
encoder and decoder cannot hide behind a round trip.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import random
import struct
import sys
import time
import zlib
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "plugins" / "reviews" / "scripts"
NEW_SCRIPTS = ("visual_image", "design_twin", "visual_hygiene", "visual_review")


def _load(name: str) -> ModuleType:
    key = f"infiquetra_reviews.{name}"
    path = SCRIPTS / f"{name}.py"
    existing = sys.modules.get(key)
    if existing is not None and getattr(existing, "__file__", None) == str(path):
        return existing
    spec = importlib.util.spec_from_file_location(key, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


vi = _load("visual_image")

GROUND = (11, 15, 20, 255)
SURFACE = (20, 26, 34, 255)
TEXT = (230, 237, 243, 255)
ACCENT = (63, 185, 80, 255)


# --- a naive reference codec, written for clarity rather than speed -------------------------


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _naive_filter(line: bytes, prior: bytes, bpp: int, kind: int) -> bytes:
    out = bytearray(len(line))
    for i, x in enumerate(line):
        a = line[i - bpp] if i >= bpp else 0
        b = prior[i]
        c = prior[i - bpp] if i >= bpp else 0
        predictor = (0, a, b, (a + b) // 2, _paeth(a, b, c))[kind]
        out[i] = (x - predictor) & 0xFF
    return bytes(out)


def _naive_unfilter(raw: bytes, height: int, stride: int, bpp: int) -> bytes:
    out = bytearray()
    prior = bytes(stride)
    pos = 0
    for _ in range(height):
        kind = raw[pos]
        line = raw[pos + 1 : pos + 1 + stride]
        pos += stride + 1
        cur = bytearray(stride)
        for i, x in enumerate(line):
            a = cur[i - bpp] if i >= bpp else 0
            b = prior[i]
            c = prior[i - bpp] if i >= bpp else 0
            predictor = (0, a, b, (a + b) // 2, _paeth(a, b, c))[kind]
            cur[i] = (x + predictor) & 0xFF
        out += cur
        prior = bytes(cur)
    return bytes(out)


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _naive_png(
    pixels: bytes,
    width: int,
    height: int,
    *,
    color_type: int,
    filters: list[int],
    depth: int = 8,
    interlace: int = 0,
    extra: list[bytes] = (),
) -> bytes:
    channels = {2: 3, 6: 4, 3: 1, 0: 1}[color_type]
    stride = width * channels
    raw = bytearray()
    prior = bytes(stride)
    for y in range(height):
        line = pixels[y * stride : (y + 1) * stride]
        kind = filters[y % len(filters)]
        raw.append(kind)
        raw += _naive_filter(line, prior, channels, kind)
        prior = line
    header = struct.pack(">IIBBBBB", width, height, depth, color_type, 0, 0, interlace)
    return (
        vi.PNG_SIGNATURE
        + _chunk(b"IHDR", header)
        + b"".join(extra)
        + _chunk(b"IDAT", zlib.compress(bytes(raw)))
        + _chunk(b"IEND", b"")
    )


def _noise(width: int, height: int, channels: int, seed: int) -> bytes:
    rng = random.Random(seed)
    return bytes(rng.randrange(256) for _ in range(width * height * channels))


def _as_rgba(pixels: bytes, channels: int) -> bytes:
    if channels == 4:
        return pixels
    out = bytearray(len(pixels) // 3 * 4)
    out[0::4], out[1::4], out[2::4] = pixels[0::3], pixels[1::3], pixels[2::3]
    out[3::4] = b"\xff" * (len(pixels) // 3)
    return bytes(out)


def _ui_screen(width: int, height: int, seed: int = 7) -> object:
    """A flat dark UI with a sidebar of text strokes and a chart line, like a telemetry app."""
    rng = random.Random(seed)
    image = vi.new_image(width, height, GROUND)
    side = width // 5
    vi.fill_rect(image, (0, 0, side, height), SURFACE)
    vi.fill_rect(image, (side, 0, width, height // 15), SURFACE)
    for top in range(height // 10, height - 20, max(14, height // 40)):
        x = 12
        while x < side - 16:
            stroke = rng.choice((1, 1, 2))
            vi.fill_rect(image, (x, top, x + stroke, top + 9), TEXT)
            x += stroke + rng.choice((1, 2, 2, 3, 6))
    for x in range(side + 20, width - 20):
        y = height // 2 + int((height // 5) * ((x * 7919) % 97 - 48) / 48)
        vi.fill_rect(image, (x, y, x + 1, y + 2), ACCENT)
    return image


# --- codec ------------------------------------------------------------------------------------


@pytest.mark.parametrize("filter_type", [0, 1, 2, 3, 4])
@pytest.mark.parametrize("channels", [3, 4])
def test_decoder_matches_naive_encoder_for_every_filter(filter_type: int, channels: int) -> None:
    width, height = 37, 23
    pixels = _noise(width, height, channels, seed=filter_type * 10 + channels)
    blob = _naive_png(
        pixels, width, height, color_type=6 if channels == 4 else 2, filters=[filter_type]
    )
    image = vi.decode_png(blob)
    assert (image.width, image.height) == (width, height)
    assert bytes(image.data) == _as_rgba(pixels, channels)


@pytest.mark.parametrize("filter_type", [0, 1, 2, 3, 4])
@pytest.mark.parametrize("alpha", [True, False])
def test_encoder_output_matches_naive_decoder(filter_type: int, alpha: bool) -> None:
    width, height = 41, 19
    channels = 4 if alpha else 3
    pixels = _noise(width, height, channels, seed=99 + filter_type)
    image = vi.Image(width, height, bytearray(_as_rgba(pixels, channels)))
    blob = vi.encode_png(image, filter_type=filter_type)
    header = blob[16:29]
    _, _, depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", header)
    assert (depth, color_type, interlace) == (8, 6 if alpha else 2, 0)
    idat = blob.index(b"IDAT")
    (length,) = struct.unpack(">I", blob[idat - 4 : idat])
    raw = zlib.decompress(blob[idat + 4 : idat + 4 + length])
    stride = width * channels
    assert {raw[y * (stride + 1)] for y in range(height)} == {filter_type}
    assert _naive_unfilter(raw, height, stride, channels) == pixels
    assert vi.decode_png(blob).data == image.data


def test_round_trip_flat_ui_rows_and_mixed_filters() -> None:
    image = _ui_screen(160, 120)
    for filters in ([4], [0, 1, 2, 3, 4], [3, 4, 1]):
        blob = vi.encode_png(image, filter_type=filters)
        assert vi.decode_png(blob).data == image.data
    naive = _naive_png(bytes(image.data), 160, 120, color_type=6, filters=[4, 2, 1, 3, 0])
    assert vi.decode_png(naive).data == image.data


def test_palette_png_expands_plte_and_trns() -> None:
    palette = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255])
    indices = bytes([0, 1, 2, 1, 0, 2])
    blob = _naive_png(
        indices,
        3,
        2,
        color_type=3,
        filters=[4, 1],
        extra=[_chunk(b"PLTE", palette), _chunk(b"tRNS", bytes([255, 128]))],
    )
    image = vi.decode_png(blob)
    assert image.pixel(0, 0) == (255, 0, 0, 255)
    assert image.pixel(1, 0) == (0, 255, 0, 128)
    assert image.pixel(2, 0) == (0, 0, 255, 255)
    assert image.pixel(2, 1) == (0, 0, 255, 255)


def test_text_chunks_round_trip() -> None:
    image = vi.new_image(4, 4, GROUND)
    blob = vi.encode_png(image, text={"infiquetra:capture": '{"scope": "window"}', "Note": "é"})
    assert vi.decode_png(blob).text == {
        "infiquetra:capture": '{"scope": "window"}',
        "Note": "é",
    }


def _valid_blob() -> bytes:
    return vi.encode_png(_ui_screen(48, 32), filter_type=4)


def _with_header(**overrides: int) -> bytes:
    fields = {"width": 4, "height": 4, "depth": 8, "color_type": 6, "interlace": 0}
    fields.update(overrides)
    header = struct.pack(
        ">IIBBBBB",
        fields["width"],
        fields["height"],
        fields["depth"],
        fields["color_type"],
        0,
        0,
        fields["interlace"],
    )
    raw = b"\x00" * (4 * (4 * 4 + 1))
    return (
        vi.PNG_SIGNATURE
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


def _flip(blob: bytes, offset: int) -> bytes:
    damaged = bytearray(blob)
    damaged[offset] ^= 0x40
    return bytes(damaged)


@pytest.mark.parametrize(
    ("label", "blob", "needle"),
    [
        ("signature", b"GIF89a" + b"\x00" * 40, "signature"),
        ("empty", b"", "signature"),
        ("truncated-header", _valid_blob()[:20], "truncated"),
        ("truncated-middle", _valid_blob()[:-30], "truncated"),
        ("no-iend", _valid_blob()[:-12], "IEND"),
        ("crc", _flip(_valid_blob(), 45), "CRC"),
        ("interlaced", _with_header(interlace=1), "interlaced"),
        ("sixteen-bit", _with_header(depth=16), "16-bit"),
        ("greyscale", _with_header(color_type=0), "colour type 0"),
        ("bad-filter", _naive_png(b"\x00" * 12, 2, 2, color_type=2, filters=[0]), None),
    ],
)
def test_corrupt_and_unsupported_pngs_fail_closed(label: str, blob: bytes, needle: str) -> None:
    if label == "bad-filter":
        stride = 2 * 3
        raw = bytes([7]) + b"\x00" * stride + bytes([0]) + b"\x00" * stride
        blob = (
            vi.PNG_SIGNATURE
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw))
            + _chunk(b"IEND", b"")
        )
        needle = "filter type 7"
    with pytest.raises(vi.VisualInputError) as caught:
        vi.decode_png(blob)
    assert caught.value.exit_code == 2
    assert needle in str(caught.value)


def test_short_and_oversized_image_data_fail_closed() -> None:
    header = struct.pack(">IIBBBBB", 4, 4, 8, 6, 0, 0, 0)
    for raw in (b"\x00" * 30, b"\x00" * 200):
        blob = (
            vi.PNG_SIGNATURE
            + _chunk(b"IHDR", header)
            + _chunk(b"IDAT", zlib.compress(raw))
            + _chunk(b"IEND", b"")
        )
        with pytest.raises(vi.VisualInputError):
            vi.decode_png(blob)
    stream = zlib.compress(b"\x00" * (4 * 17))
    cut = (
        vi.PNG_SIGNATURE
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", stream[:-4])
        + _chunk(b"IEND", b"")
    )
    with pytest.raises(vi.VisualInputError, match="truncated"):
        vi.decode_png(cut)


def test_unknown_critical_chunk_is_rejected_and_ancillary_is_ignored() -> None:
    blob = _valid_blob()
    after_header = len(vi.PNG_SIGNATURE) + 25
    critical = blob[:after_header] + _chunk(b"ZZZZ", b"data") + blob[after_header:]
    with pytest.raises(vi.VisualInputError, match="unknown critical chunk ZZZZ") as caught:
        vi.decode_png(critical)
    assert caught.value.exit_code == 2
    ancillary = blob[:after_header] + _chunk(b"zzZz", b"data") + blob[after_header:]
    assert vi.decode_png(ancillary).data == vi.decode_png(blob).data


def test_palette_index_outside_plte_is_rejected() -> None:
    blob = _naive_png(
        bytes([0, 1, 5, 1]),
        2,
        2,
        color_type=3,
        filters=[0],
        extra=[_chunk(b"PLTE", bytes([255, 0, 0, 0, 255, 0]))],
    )
    with pytest.raises(vi.VisualInputError, match="outside PLTE") as caught:
        vi.decode_png(blob)
    assert caught.value.exit_code == 2


def test_unsupported_message_names_the_supported_format() -> None:
    with pytest.raises(vi.VisualInputError) as caught:
        vi.decode_png(_with_header(interlace=1))
    assert "8-bit RGB/RGBA non-interlaced PNG" in str(caught.value)


def test_read_png_reports_missing_file(tmp_path: Path) -> None:
    with pytest.raises(vi.VisualInputError, match="not found"):
        vi.read_png(tmp_path / "absent.png")


# --- drawing ----------------------------------------------------------------------------------


def test_crop_returns_exact_region() -> None:
    image = vi.Image(9, 7, bytearray(_noise(9, 7, 4, seed=3)))
    part = vi.crop(image, (2, 1, 7, 5))
    assert (part.width, part.height) == (5, 4)
    for y in range(4):
        for x in range(5):
            assert part.pixel(x, y) == image.pixel(x + 2, y + 1)
    for bad in ((0, 0, 0, 3), (5, 5, 3, 6), (-1, 0, 3, 3), (0, 0, 10, 3)):
        with pytest.raises(vi.VisualInputError):
            vi.crop(image, bad)


def test_outline_paints_only_the_border_band() -> None:
    image = vi.new_image(20, 20, GROUND)
    marked = vi.outline(image, (4, 5, 15, 16), color=(255, 0, 255, 255), thickness=2)
    assert image.pixel(4, 5) == GROUND, "outline must not mutate its input"
    for x, y in ((4, 5), (14, 15), (5, 10), (13, 6), (10, 14)):
        assert marked.pixel(x, y) == (255, 0, 255, 255)
    for x, y in ((6, 7), (12, 13), (3, 5), (15, 16), (10, 10)):
        assert marked.pixel(x, y) == GROUND


@pytest.mark.parametrize(("width", "height"), [(120, 80), (640, 400)])
def test_rulers_live_in_the_outer_margin_and_leave_the_interior_identical(
    width: int, height: int
) -> None:
    source = _ui_screen(width, height)
    # A one pixel border at the very edge of the capture must survive untouched.
    vi.fill_rect(source, (0, 0, width, 1), (255, 255, 0, 255))
    vi.fill_rect(source, (0, 0, 1, height), (255, 255, 0, 255))
    ruled = vi.add_rulers(source)
    margin = vi.ruler_margin(width, height)
    assert (ruled.width, ruled.height) == (width + 2 * margin, height + 2 * margin)
    for y in range(height):
        start = ((y + margin) * ruled.width + margin) * 4
        assert ruled.data[start : start + width * 4] == source.row(y), f"interior row {y} changed"
    background = vi.RULER_BACKGROUND
    ink_columns = {
        x for x in range(ruled.width) if ruled.pixel(x, margin - 1)[:3] != background[:3]
    }
    expected = {margin + round(i * (width - 1) / 10) for i in range(11)}
    assert expected <= ink_columns, "each 0..10 tick touches the top margin's inner edge"
    for side_pixels in (
        [ruled.pixel(x, y) for y in range(margin) for x in range(ruled.width)],
        [
            ruled.pixel(x, y)
            for y in range(margin + height, ruled.height)
            for x in range(ruled.width)
        ],
        [ruled.pixel(x, y) for y in range(ruled.height) for x in range(margin)],
        [
            ruled.pixel(x, y)
            for y in range(ruled.height)
            for x in range(margin + width, ruled.width)
        ],
    ):
        assert any(p[:3] != background[:3] for p in side_pixels), "every edge carries ticks"


def test_contact_sheet_keeps_reference_and_candidate_byte_identical() -> None:
    reference = _ui_screen(200, 120, seed=1)
    candidate = _ui_screen(200, 120, seed=2)
    box = (30, 20, 90, 70)
    sheet, layout = vi.contact_sheet(reference, candidate, boxes=[box])
    assert [p["name"] for p in layout["panels"]] == ["reference", "candidate", "annotated"]
    panels = {p["name"]: p for p in layout["panels"]}

    def region(panel: dict, width: int, height: int) -> list[bytes]:
        return [
            bytes(sheet.data[((panel["y"] + y) * sheet.width + panel["x"]) * 4 :][: width * 4])
            for y in range(height)
        ]

    assert region(panels["reference"], 200, 120) == [reference.row(y) for y in range(120)]
    assert region(panels["candidate"], 200, 120) == [candidate.row(y) for y in range(120)]
    interior = panels["annotated"]["interior"]
    annotated = region(interior, 200, 120)
    outlined = vi.outline(candidate, box, color=vi.BOX_COLORS[0], thickness=vi.BOX_THICKNESS)
    assert annotated == [outlined.row(y) for y in range(120)]
    assert annotated != [candidate.row(y) for y in range(120)]
    blob = vi.encode_png(sheet)
    assert vi.decode_png(blob).data == sheet.data


def test_downsample_factor_and_nearest_sampling() -> None:
    assert vi.analysis_factor(1440) == 1
    assert vi.analysis_factor(1441) == 2
    assert vi.analysis_factor(2880) == 2
    image = vi.Image(6, 4, bytearray(_noise(6, 4, 4, seed=5)))
    half = vi.downsample(image, 2)
    assert (half.width, half.height) == (3, 2)
    assert half.pixel(2, 1) == image.pixel(4, 2)


# --- colour math ------------------------------------------------------------------------------


def test_oklab_matches_published_values_and_round_trips() -> None:
    # Ottosson's sRGB red, as also printed in CSS Color 4: oklab(0.62796 0.22486 0.12585).
    lab = vi.srgb8_to_oklab(255, 0, 0)
    assert lab == pytest.approx((0.627955, 0.224863, 0.125846), abs=1e-4)
    assert vi.srgb8_to_oklab(255, 255, 255) == pytest.approx((1.0, 0.0, 0.0), abs=1e-4)
    for rgb in ((11, 15, 20), (63, 185, 80), (230, 237, 243), (128, 64, 200)):
        assert vi.oklab_to_srgb8(*vi.srgb8_to_oklab(*rgb)) == rgb
    lightness, chroma, _hue = vi.oklab_to_oklch(*vi.srgb8_to_oklab(128, 128, 128))
    assert chroma < 1e-4 and 0.59 < lightness < 0.61


def test_wcag_contrast_controls() -> None:
    assert vi.contrast_ratio((0, 0, 0), (255, 255, 255)) == pytest.approx(21.0)
    assert vi.contrast_ratio((118, 118, 118), (255, 255, 255)) == pytest.approx(4.54, abs=0.01)
    assert vi.contrast_ratio((255, 255, 255), (255, 255, 255)) == pytest.approx(1.0)


# --- performance --------------------------------------------------------------------------------


def _ceiling(variable: str, default: float) -> float:
    value = os.environ.get(variable)
    return float(value) if value else default


def _paeth_fixture(width: int, height: int) -> bytes:
    blob = vi.encode_png(_ui_screen(width, height), filter_type=vi.FILTER_PAETH, alpha=True)
    idat = blob.index(b"IDAT")
    (length,) = struct.unpack(">I", blob[idat - 4 : idat])
    raw = zlib.decompress(blob[idat + 4 : idat + 4 + length])
    stride = width * 4 + 1
    assert {raw[y * stride] for y in range(height)} == {4}, "fixture must use Paeth on every row"
    assert blob[25] == 6, "fixture must be RGBA"
    return blob


def test_1440x900_rgba_paeth_decode_and_hygiene_meet_the_budget() -> None:
    hygiene = _load("visual_hygiene")
    blob = _paeth_fixture(1440, 900)
    ceiling = _ceiling("INFIQUETRA_VISUAL_PERF_CEILING_SECONDS", 2.0)
    started = time.perf_counter()
    image = vi.decode_png(blob)
    report = hygiene.evaluate(image)
    elapsed = time.perf_counter() - started
    assert report["metrics"]["analysis_scale"] == 1
    assert elapsed < ceiling, f"1440x900 Paeth decode + hygiene took {elapsed:.2f}s (>= {ceiling}s)"


def test_2880x1800_retina_capture_is_analysed_at_half_resolution() -> None:
    hygiene = _load("visual_hygiene")
    blob = _paeth_fixture(2880, 1800)
    ceiling = _ceiling("INFIQUETRA_VISUAL_RETINA_CEILING_SECONDS", 8.0)
    started = time.perf_counter()
    image = vi.decode_png(blob)
    report = hygiene.evaluate(image)
    elapsed = time.perf_counter() - started
    assert report["metrics"]["analysis_scale"] == 2
    assert elapsed < ceiling, f"2880x1800 Paeth decode + hygiene took {elapsed:.2f}s"


# --- standard library only --------------------------------------------------------------------


def test_new_scripts_import_only_the_standard_library_and_siblings() -> None:
    allowed = set(sys.stdlib_module_names) | {"__future__"}
    siblings = {path.stem for path in SCRIPTS.glob("*.py")}
    for name in NEW_SCRIPTS:
        tree = ast.parse((SCRIPTS / f"{name}.py").read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"{name} uses a relative import"
                imported.add((node.module or "").split(".")[0])
            elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "__import__":
                pytest.fail(f"{name} calls __import__")
        unexpected = imported - allowed - siblings
        assert not unexpected, f"{name} imports non-stdlib modules: {sorted(unexpected)}"
        loaded = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", None) == "_load_sibling"
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                loaded.add(node.args[0].value)
        assert loaded <= siblings, f"{name} loads unknown siblings {sorted(loaded - siblings)}"
