#!/usr/bin/env python3
"""Design Twin: the structural summary of a reference mockup, written as design-twin.json (issue 381).

Pixel SSIM tracks human judgement of directional UI builds poorly, because a mockup and a faithful
build differ in sample text and in small offsets. A Design Twin keeps what does carry over: the
share of the screen each design token covers (matched in OKLab, so a slightly different starter
hex still lands on its role), how much of the screen the primary canvas takes, where the long
panel edges fall, how much of the screen is text, and, when a headless DOM or AccessKit dump is
supplied, the proportions of each named region.

:func:`analyze_layout` is shared with the hygiene pass, which runs the same analysis on the
candidate. It works on a grid at most 1440 pixels wide (a 2880 pixel Retina capture is analysed
at half resolution) and never visits every pixel in Python:

* Colours are counted with ``collections.Counter`` over the packed pixels, at C speed.
* Panel edges come from a Sobel axis projection. The 3x3 Sobel kernel runs along about 225
  sampled rows (for vertical edges) and 225 sampled columns (for horizontal edges); a position
  counts as a panel edge when its strong responses form one contiguous run across at least 8% of
  the sampled lines, which separates a panel's edge from the scattered strokes of text.
* The screen is cut into 16 pixel blocks. A block is text when its sampled rows average two or
  more separate edge groups that are not panel edges. Each block's dominant colour comes from
  16 sample points.
* The primary canvas is the largest connected region of non-text blocks sharing one dominant
  token (or one exact colour when no palette is given).

The optional ``--html`` capture shells out to the ``playwright`` command-line tool when it is on
``PATH``. When it is absent or fails, indexing stops with exit 2, or uses ``--fallback-png``.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess  # nosec B404  (playwright runs as an argument vector, never a shell)
import sys
import tempfile
from collections import Counter, deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from operator import add, sub
from pathlib import Path
from typing import Any


def _load_sibling(name: str) -> Any:
    """Load a reviews sibling as ``infiquetra_reviews.<name>``."""
    import importlib.util

    key = "infiquetra_reviews.reviews_loader"
    loader = sys.modules.get(key)
    if loader is None:
        path = Path(__file__).resolve().parent / "reviews_loader.py"
        spec = importlib.util.spec_from_file_location(key, path)
        if spec is None or spec.loader is None:
            raise ImportError(path)
        loader = importlib.util.module_from_spec(spec)
        sys.modules[key] = loader
        spec.loader.exec_module(loader)
    return loader.load(name)


visual_image = _load_sibling("visual_image")
VisualInputError = visual_image.VisualInputError

TWIN_SCHEMA = "infiquetra.reviews.design-twin/v1"
#: Delta E OK within which a colour counts as a design token.
DEFAULT_TOLERANCE = 0.03
#: Sobel response (on 0-255 luma, kernel weights 1-2-1) that counts as an edge.
EDGE_THRESHOLD = 24
#: The centre line's own central difference must also reach this, so the kernel's 1-2-1
#: smoothing cannot join the tops of separate text strokes into one long edge.
CENTRE_THRESHOLD = EDGE_THRESHOLD // 4
#: Lines sampled along each axis for the Sobel projection.
SAMPLED_LINES = 225
#: The widest gap between sampled rows. Text blocks are judged from sampled rows, so a tall
#: full-page capture (over 900 rows) samples more rows instead of skipping whole 16 pixel blocks.
MAX_ROW_STEP = 4
#: A panel edge's contiguous run must cover this share of the sampled lines (and at least 3).
EDGE_MIN_RUN_FRACTION = 0.08
BLOCK = 16
#: Average separate edge groups per sampled row that make a block text.
TEXT_GROUPS_PER_ROW = 2.0
#: Above this many distinct colours the analysis grid is quantised to five bits a channel.
MAX_ANALYSIS_COLORS = 32768
#: A colour must cover this share of the grid to take part in token shares.
SIGNIFICANT_SHARE = 0.0005
#: OKLCH chroma under which an off-palette colour is reported as a muddy grey.
MUDDY_CHROMA = 0.04
TEXT_ROLES = frozenset(
    {"text", "label", "paragraph", "statictext", "static_text", "heading", "link", "body", "title"}
)
UI_ROLES = frozenset(
    {
        "button",
        "checkbox",
        "radio",
        "textinput",
        "text_input",
        "textbox",
        "combobox",
        "border",
        "icon",
        "ui",
        "toggle",
        "switch",
        "slider",
        "tab",
        "chrome",
    }
)
CANVAS_ROLES = frozenset({"canvas", "chart", "plot", "primary", "main", "viewport"})
_QUANTIZE = bytes((v & 0xF8) | 0x04 for v in range(256))


# --- inputs ----------------------------------------------------------------------------------


def read_json(path: str | Path, what: str) -> Any:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise VisualInputError(f"{what} not found: {path}") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise VisualInputError(f"cannot read {what} {path}: {exc}") from None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise VisualInputError(
            f"{what} {path} is not valid JSON: {exc.msg} (line {exc.lineno})"
        ) from None


@dataclass(frozen=True)
class Token:
    name: str
    role: str
    rgb: tuple[int, int, int]
    lab: tuple[float, float, float]

    @property
    def hex(self) -> str:
        return visual_image.hex_color(self.rgb)

    @property
    def oklch(self) -> tuple[float, float, float]:
        return visual_image.oklab_to_oklch(*self.lab)


@dataclass(frozen=True)
class Palette:
    tokens: tuple[Token, ...]
    tolerance: float = DEFAULT_TOLERANCE

    def nearest(self, lab: Sequence[float]) -> tuple[Token, float]:
        best = min(self.tokens, key=lambda token: visual_image.delta_e_ok(token.lab, lab))
        return best, visual_image.delta_e_ok(best.lab, lab)

    def to_json(self) -> dict:
        return {
            "tolerance": self.tolerance,
            "tokens": [
                {
                    "name": token.name,
                    "role": token.role,
                    "hex": token.hex,
                    "oklch": [round(v, 4) for v in token.oklch],
                }
                for token in self.tokens
            ],
        }


def _token(name: str, value: Any, role: Any) -> Token:
    if not isinstance(name, str) or not name:
        raise VisualInputError(f"token names must be non-empty strings, not {name!r}")
    try:
        rgb = visual_image.parse_hex_color(value)
    except ValueError as exc:
        raise VisualInputError(f"token {name!r}: {exc}") from None
    return Token(name, str(role or name), rgb, visual_image.srgb8_to_oklab(*rgb))


def palette_from_data(data: Any, origin: str) -> Palette:
    """Build a palette from ``{"tokens": {...}}``, a flat ``{name: hex}`` map, or a token list."""
    tolerance: Any = DEFAULT_TOLERANCE
    entries: Any = data
    if isinstance(data, dict):
        tolerance = data.get("tolerance", DEFAULT_TOLERANCE)
        if "tokens" in data:
            entries = data["tokens"]
        else:
            entries = {k: v for k, v in data.items() if k != "tolerance"}
    tokens: list[Token] = []
    if isinstance(entries, dict):
        for name, spec in entries.items():
            if isinstance(spec, dict):
                tokens.append(_token(name, spec.get("value", spec.get("hex")), spec.get("role")))
            else:
                tokens.append(_token(name, spec, None))
    elif isinstance(entries, list):
        for spec in entries:
            if not isinstance(spec, dict):
                raise VisualInputError(f"{origin}: each token must be an object")
            tokens.append(
                _token(spec.get("name"), spec.get("value", spec.get("hex")), spec.get("role"))
            )
    else:
        raise VisualInputError(f"{origin}: tokens must be an object or a list")
    if not tokens:
        raise VisualInputError(f"{origin}: the token palette has no tokens")
    if len({token.name for token in tokens}) != len(tokens):
        raise VisualInputError(f"{origin}: token names must be unique")
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)):
        raise VisualInputError(f"{origin}: tolerance must be a number")
    if not 0 < tolerance <= 0.5:
        raise VisualInputError(f"{origin}: tolerance must be above 0 and at most 0.5")
    return Palette(tuple(tokens), float(tolerance))


def load_palette(path: str | Path) -> Palette:
    return palette_from_data(read_json(path, "token palette"), f"token palette {path}")


def load_twin(path: str | Path) -> dict:
    twin = read_json(path, "design twin")
    schema = twin.get("schema") if isinstance(twin, dict) else None
    if schema != TWIN_SCHEMA:
        raise VisualInputError(
            f"{path} is not a design twin (schema {schema!r}, need {TWIN_SCHEMA})"
        )
    if not isinstance(twin.get("summary"), dict) or not isinstance(twin.get("palette"), dict):
        raise VisualInputError(f"design twin {path} has no summary or palette")
    _check_twin(twin, f"design twin {path}")
    return twin


def _is_share(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value <= 1
    )


def _check_twin(twin: dict, origin: str) -> None:
    """Refuse wrong-typed twin fields here, so they exit 2 instead of failing mid-analysis."""
    summary, palette = twin["summary"], twin["palette"]
    for name in ("primary_canvas_ratio", "text_wall_ratio", "off_palette_area_share"):
        value = summary.get(name)
        if value is not None and not _is_share(value):
            raise VisualInputError(f"{origin}: summary.{name} must be a number from 0 to 1")
    token = summary.get("primary_canvas_token")
    if token is not None and not isinstance(token, str):
        raise VisualInputError(f"{origin}: summary.primary_canvas_token must be a string or null")
    shares = summary.get("token_shares", {})
    if not isinstance(shares, dict) or not all(
        isinstance(k, str) and _is_share(v) for k, v in shares.items()
    ):
        raise VisualInputError(f"{origin}: summary.token_shares must map names to 0..1 shares")
    regions = summary.get("regions", [])
    if not isinstance(regions, list):
        raise VisualInputError(f"{origin}: summary.regions must be a list")
    for index, region in enumerate(regions):
        box = region.get("box") if isinstance(region, dict) else None
        if (
            not isinstance(region, dict)
            or not isinstance(region.get("id"), str)
            or not isinstance(box, list)
            or len(box) != 4
            or not all(_is_share(v) for v in box)
        ):
            raise VisualInputError(
                f"{origin}: summary.regions[{index}] needs a string id and a box of four 0..1 "
                "numbers"
            )
    tokens = palette.get("tokens")
    if not isinstance(tokens, list) or not all(
        isinstance(t, dict) and isinstance(t.get("name"), str) and isinstance(t.get("hex"), str)
        for t in tokens
    ):
        raise VisualInputError(f"{origin}: palette.tokens must be a list of {{name, hex}} objects")


def palette_from_twin(twin: dict) -> Palette:
    data = twin["palette"]
    tokens = [
        {"name": t.get("name"), "value": t.get("hex"), "role": t.get("role")}
        for t in data.get("tokens", [])
        if isinstance(t, dict)
    ]
    return palette_from_data(
        {"tolerance": data.get("tolerance", DEFAULT_TOLERANCE), "tokens": tokens}, "design twin"
    )


@dataclass(frozen=True)
class Element:
    """One bounding box from a DOM or AccessKit dump, in image pixels."""

    id: str
    role: str
    box: tuple[int, int, int, int]
    large: bool = False
    primary: bool = False

    @property
    def is_text(self) -> bool:
        return self.role in TEXT_ROLES

    @property
    def is_ui(self) -> bool:
        return self.role in UI_ROLES


def _number(value: Any, origin: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise VisualInputError(f"{origin}: bounds must be finite numbers, not {value!r}")
    return float(value)


def _rect(spec: Any, origin: str) -> tuple[float, float, float, float]:
    if isinstance(spec, (list, tuple)) and len(spec) == 4:
        x, y, w, h = (_number(v, origin) for v in spec)
        return x, y, x + w, y + h
    if isinstance(spec, dict):
        for keys in (("x0", "y0", "x1", "y1"), ("left", "top", "right", "bottom")):
            if all(k in spec for k in keys):
                left, top, right, bottom = (_number(spec[k], origin) for k in keys)
                return left, top, right, bottom
        if all(k in spec for k in ("x", "y", "width", "height")):
            x, y, w, h = (_number(spec[k], origin) for k in ("x", "y", "width", "height"))
            return x, y, x + w, y + h
    raise VisualInputError(
        f"{origin}: bounds must be [x, y, width, height] or an object with x/y/width/height, "
        "left/top/right/bottom or x0/y0/x1/y1"
    )


def elements_from_data(data: Any, width: int, height: int, origin: str) -> list[Element]:
    items: Any = data
    viewport = None
    if isinstance(data, dict):
        viewport = data.get("viewport")
        items = data.get("elements", data.get("nodes", data.get("regions")))
    if not isinstance(items, list):
        raise VisualInputError(f"{origin}: expected a list of elements (or nodes)")
    scale_x = scale_y = 1.0
    if viewport is not None:
        if not isinstance(viewport, dict):
            raise VisualInputError(f"{origin}: viewport must be an object")
        view_w = _number(viewport.get("width"), origin)
        view_h = _number(viewport.get("height"), origin)
        if view_w <= 0 or view_h <= 0:
            raise VisualInputError(f"{origin}: viewport width and height must be positive")
        scale_x, scale_y = width / view_w, height / view_h
    elements: list[Element] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise VisualInputError(f"{origin}: element {index} is not an object")
        spec = item.get("bounds", item.get("box", item.get("rect", item)))
        left, top, right, bottom = _rect(spec, f"{origin} element {index}")
        box = (
            max(0, min(width, round(left * scale_x))),
            max(0, min(height, round(top * scale_y))),
            max(0, min(width, round(right * scale_x))),
            max(0, min(height, round(bottom * scale_y))),
        )
        if box[0] >= box[2] or box[1] >= box[3]:
            continue
        role = str(item.get("role", "")).strip().lower()
        size = item.get("font_size_px")
        bold = bool(item.get("bold")) or str(item.get("font_weight", "")) in (
            "bold",
            "700",
            "800",
            "900",
        )
        large = bool(item.get("large_text", item.get("large", False)))
        if isinstance(size, (int, float)) and not isinstance(size, bool):
            large = large or size >= 24 or (bold and size >= 18.66)
        elements.append(
            Element(
                id=str(item.get("id", item.get("name", f"element-{index}"))),
                role=role,
                box=box,
                large=large,
                primary=item.get("primary") is True or role in CANVAS_ROLES,
            )
        )
    return elements


def load_bounds(path: str | Path, width: int, height: int) -> list[Element]:
    return elements_from_data(read_json(path, "bounds file"), width, height, f"bounds file {path}")


# --- layout analysis -------------------------------------------------------------------------


@dataclass
class EdgeCluster:
    start: int
    end: int
    mask: int
    hits: int
    run: int

    @property
    def center(self) -> float:
        return (self.start + self.end) / 2


@dataclass
class Layout:
    width: int
    height: int
    scale: int
    grid_width: int
    grid_height: int
    histogram: Counter
    lab: dict[int, tuple[float, float, float]]
    x_edges: list[EdgeCluster]
    y_edges: list[EdgeCluster]
    x_samples: int
    y_samples: int
    text_wall_ratio: float
    canvas_ratio: float
    canvas_box: tuple[int, int, int, int]
    #: The design token the primary canvas is painted in, when a palette matched it.
    canvas_token: str | None = None
    #: The largest region of each token, as (area share, box in source pixels).
    token_regions: dict[str, tuple[float, tuple[int, int, int, int]]] = field(default_factory=dict)
    token_shares: dict[str, float] = field(default_factory=dict)
    off_palette_pixel_share: float = 0.0
    unclassified_share: float = 0.0
    off_palette_area_share: float = 0.0
    off_palette_colors: list[dict] = field(default_factory=list)

    def edge_positions(self, axis: str) -> list[dict]:
        clusters, samples, extent = (
            (self.x_edges, self.x_samples, self.width)
            if axis == "x"
            else (self.y_edges, self.y_samples, self.height)
        )
        return [
            {
                "position": round((c.center + 0.5) * self.scale / extent, 4),
                "coverage": round(c.run / samples, 4) if samples else 0.0,
            }
            for c in clusters
        ]


def _longest_run(mask: int) -> int:
    run = 0
    while mask:
        mask &= mask >> 1
        run += 1
    return run


def _sobel_scan(
    line_at: Callable[[int], list[int]], positions: Iterable[int], threshold: int
) -> tuple[dict[int, int], list[tuple[int, list[int]]], int]:
    """Run the 3x3 Sobel kernel across each sampled line and record where it fires.

    ``line_at(k)`` returns the luma along the axis at perpendicular index ``k``. For each sampled
    ``k`` the kernel combines lines ``k - 1``, ``k`` and ``k + 1`` with weights 1, 2 and 1. The
    result maps each position along the axis to a bit mask of the sampled lines where the
    response reached ``threshold`` and the centre line's own difference reached
    :data:`CENTRE_THRESHOLD`.
    """
    centre = CENTRE_THRESHOLD
    cache: dict[int, list[int]] = {}

    def central(k: int) -> list[int]:
        found = cache.get(k)
        if found is None:
            line = line_at(k)
            found = cache[k] = list(map(sub, line[2:], line[:-2]))
            cache.pop(k - 3, None)
        return found

    masks: dict[int, int] = {}
    strong_lines: list[tuple[int, list[int]]] = []
    sampled = 0
    for bit, k in enumerate(positions):
        d0, d1, d2 = central(k - 1), central(k), central(k + 1)
        response = map(add, map(add, d0, d1), map(add, d1, d2))
        strong = [
            j + 1
            for j, (v, c) in enumerate(zip(response, d1))
            if (v >= threshold or v <= -threshold) and (c >= centre or c <= -centre)
        ]
        strong_lines.append((k, strong))
        sampled += 1
        if len(strong) * 5 > len(d1) * 3:
            # Over 60% of the line is edges: photographic texture or noise, never a panel edge.
            continue
        flag = 1 << bit
        get = masks.get
        for position in strong:
            masks[position] = get(position, 0) | flag
    return masks, strong_lines, sampled


def _edge_clusters(masks: dict[int, int], samples: int) -> list[EdgeCluster]:
    if not samples:
        return []
    min_run = max(3, math.ceil(EDGE_MIN_RUN_FRACTION * samples))
    qualifying = sorted(
        p for p, m in masks.items() if m.bit_count() >= min_run and _longest_run(m) >= min_run
    )
    clusters: list[EdgeCluster] = []
    group: list[int] = []

    def close() -> None:
        mask = 0
        for p in group:
            mask |= masks[p]
        clusters.append(
            EdgeCluster(group[0], group[-1], mask, mask.bit_count(), _longest_run(mask))
        )

    for position in qualifying:
        if group and position - group[-1] > 1:
            close()
            group = []
        group.append(position)
    if group:
        close()
    return clusters


def _sample_positions(length: int, max_step: int | None = None) -> range:
    step = max(1, length // SAMPLED_LINES)
    if max_step is not None:
        step = min(step, max_step)
    return range(1, length - 1, step)


def analyze_layout(image: Any, palette: Palette | None = None) -> Layout:
    """Measure palette shares, panel edges, text blocks and the primary canvas of ``image``."""
    scale = visual_image.analysis_factor(image.width)
    grid = visual_image.downsample(image, scale)
    width, height = grid.width, grid.height
    count = width * height
    buffer = bytearray(grid.data)
    buffer[3::4] = b"\xff" * count
    with memoryview(buffer) as raw, raw.cast(visual_image.PIXEL_CODE) as view:
        # A photographic or noisy capture would build a histogram with a key per pixel before
        # learning it must quantise; a one-in-sixteen sample decides that first.
        if len(set(view[::16])) > MAX_ANALYSIS_COLORS // 4:
            histogram = None
        else:
            histogram = Counter(view)
    if histogram is None or len(histogram) > MAX_ANALYSIS_COLORS:
        buffer = buffer.translate(_QUANTIZE)
        buffer[3::4] = b"\xff" * count
        with memoryview(buffer) as raw, raw.cast(visual_image.PIXEL_CODE) as view:
            histogram = Counter(view)
    luma: dict[int, int] = {}
    for value in histogram:
        r, g, b = visual_image.pixel_rgb(value)
        luma[value] = (54 * r + 183 * g + 19 * b) >> 8
    lab_cache: dict[int, tuple[float, float, float]] = {}

    def lab(value: int) -> tuple[float, float, float]:
        found = lab_cache.get(value)
        if found is None:
            found = lab_cache[value] = visual_image.srgb8_to_oklab(*visual_image.pixel_rgb(value))
        return found

    raw = memoryview(buffer)
    pixels = raw.cast(visual_image.PIXEL_CODE)
    try:
        get = luma.__getitem__

        def row(y: int) -> list[int]:
            return list(map(get, pixels[y * width : (y + 1) * width]))

        def column(x: int) -> list[int]:
            return list(map(get, pixels[x::width]))

        x_masks, row_strokes, x_samples = (
            _sobel_scan(row, _sample_positions(height, MAX_ROW_STEP), EDGE_THRESHOLD)
            if width >= 3
            else ({}, [], 0)
        )
        y_masks, _cols, y_samples = (
            _sobel_scan(column, _sample_positions(width), EDGE_THRESHOLD)
            if height >= 3
            else ({}, [], 0)
        )
        x_edges = _edge_clusters(x_masks, x_samples)
        y_edges = _edge_clusters(y_masks, y_samples)
        blocks_w, blocks_h = -(-width // BLOCK), -(-height // BLOCK)
        text = _text_blocks(row_strokes, x_edges, blocks_w, blocks_h)
        dominant = _dominant_colors(pixels, width, height, blocks_w, blocks_h)
    finally:
        pixels.release()
        raw.release()

    def block_area(bx: int, by: int) -> int:
        return min(BLOCK, width - bx * BLOCK) * min(BLOCK, height - by * BLOCK)

    classes: dict[int, Any] = {}
    for value in {v for line in dominant for v in line}:
        if palette is None:
            classes[value] = ("color", value)
        else:
            token, distance = palette.nearest(lab(value))
            classes[value] = (
                ("token", token.name) if distance <= palette.tolerance else ("color", value)
            )

    text_area = sum(
        block_area(bx, by) for by in range(blocks_h) for bx in range(blocks_w) if text[by][bx]
    )
    largest = _largest_regions(text, dominant, classes, block_area)

    def source_box(blocks: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        bx0, by0, bx1, by1 = blocks
        return (
            bx0 * BLOCK * scale,
            by0 * BLOCK * scale,
            min(image.width, bx1 * BLOCK * scale),
            min(image.height, by1 * BLOCK * scale),
        )

    canvas_area, canvas_box, canvas_token = 0, (0, 0, 0, 0), None
    token_regions: dict[str, tuple[float, tuple[int, int, int, int]]] = {}
    for kind, (area, blocks) in largest.items():
        if kind[0] == "token":
            token_regions[kind[1]] = (area / count, source_box(blocks))
        if area > canvas_area:
            canvas_area, canvas_box = area, source_box(blocks)
            canvas_token = kind[1] if kind[0] == "token" else None
    layout = Layout(
        width=image.width,
        height=image.height,
        scale=scale,
        grid_width=width,
        grid_height=height,
        histogram=histogram,
        lab=lab_cache,
        x_edges=x_edges,
        y_edges=y_edges,
        x_samples=x_samples,
        y_samples=y_samples,
        text_wall_ratio=text_area / count,
        canvas_ratio=canvas_area / count,
        canvas_box=canvas_box,
        canvas_token=canvas_token,
        token_regions=token_regions,
    )
    if palette is not None:
        _palette_metrics(layout, palette, lab, dominant, classes, block_area)
    return layout


def _text_blocks(
    row_strokes: list[tuple[int, list[int]]],
    x_edges: list[EdgeCluster],
    blocks_w: int,
    blocks_h: int,
) -> list[list[bool]]:
    excluded: set[int] = set()
    for cluster in x_edges:
        excluded.update(range(cluster.start - 1, cluster.end + 2))
    groups = [[0] * blocks_w for _ in range(blocks_h)]
    samples = [0] * blocks_h
    for y, strong in row_strokes:
        by = y // BLOCK
        samples[by] += 1
        line = groups[by]
        previous = -2
        for x in strong:
            if x - previous > 1 and x not in excluded:
                line[x // BLOCK] += 1
            previous = x
    return [
        [
            bool(samples[by]) and groups[by][bx] / samples[by] >= TEXT_GROUPS_PER_ROW
            for bx in range(blocks_w)
        ]
        for by in range(blocks_h)
    ]


def _dominant_colors(
    pixels: memoryview, width: int, height: int, blocks_w: int, blocks_h: int
) -> list[list[int]]:
    offsets = sorted({BLOCK * (2 * i + 1) // 8 for i in range(4)})
    dominant: list[list[int]] = []
    for by in range(blocks_h):
        line: list[int] = []
        ys = [min(by * BLOCK + oy, height - 1) * width for oy in offsets]
        for bx in range(blocks_w):
            xs = [min(bx * BLOCK + ox, width - 1) for ox in offsets]
            counts = Counter(pixels[y + x] for y in ys for x in xs)
            line.append(counts.most_common(1)[0][0])
        dominant.append(line)
    return dominant


def _largest_regions(
    text: list[list[bool]],
    dominant: list[list[int]],
    classes: dict[int, Any],
    block_area: Callable[[int, int], int],
) -> dict[Any, tuple[int, tuple[int, int, int, int]]]:
    """For each colour class, its largest 4-connected region of non-text blocks."""
    blocks_h, blocks_w = len(text), len(text[0]) if text else 0
    seen = [[False] * blocks_w for _ in range(blocks_h)]
    best: dict[Any, tuple[int, tuple[int, int, int, int]]] = {}
    for sy in range(blocks_h):
        for sx in range(blocks_w):
            if seen[sy][sx] or text[sy][sx]:
                continue
            kind = classes[dominant[sy][sx]]
            seen[sy][sx] = True
            queue = deque([(sx, sy)])
            area, box = 0, [sx, sy, sx + 1, sy + 1]
            while queue:
                x, y = queue.popleft()
                area += block_area(x, y)
                box[0], box[1] = min(box[0], x), min(box[1], y)
                box[2], box[3] = max(box[2], x + 1), max(box[3], y + 1)
                for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                    if (
                        0 <= nx < blocks_w
                        and 0 <= ny < blocks_h
                        and not seen[ny][nx]
                        and not text[ny][nx]
                        and classes[dominant[ny][nx]] == kind
                    ):
                        seen[ny][nx] = True
                        queue.append((nx, ny))
            if area > best.get(kind, (0, None))[0]:
                best[kind] = (area, (box[0], box[1], box[2], box[3]))
    return best


def _palette_metrics(
    layout: Layout,
    palette: Palette,
    lab: Callable[[int], tuple[float, float, float]],
    dominant: list[list[int]],
    classes: dict[int, Any],
    block_area: Callable[[int, int], int],
) -> None:
    total = layout.grid_width * layout.grid_height
    floor = max(1, total * SIGNIFICANT_SHARE)
    shares = {token.name: 0 for token in palette.tokens}
    off_palette = significant = 0
    for value, n in layout.histogram.items():
        if n < floor:
            continue
        significant += n
        token, distance = palette.nearest(lab(value))
        if distance <= palette.tolerance:
            shares[token.name] += n
        else:
            off_palette += n
    layout.token_shares = {name: n / total for name, n in shares.items()}
    layout.off_palette_pixel_share = off_palette / total
    layout.unclassified_share = (total - significant) / total
    areas: Counter = Counter()
    for by, line in enumerate(dominant):
        for bx, value in enumerate(line):
            if classes[value][0] == "color":
                areas[value] += block_area(bx, by)
    layout.off_palette_area_share = sum(areas.values()) / total
    colors = []
    for value, area in sorted(areas.items(), key=lambda item: (-item[1], item[0])):
        color_lab = lab(value)
        token, distance = palette.nearest(color_lab)
        lightness, chroma, hue = visual_image.oklab_to_oklch(*color_lab)
        colors.append(
            {
                "hex": visual_image.hex_color(visual_image.pixel_rgb(value)),
                "area_share": round(area / total, 4),
                "oklch": [round(lightness, 4), round(chroma, 4), round(hue, 1)],
                "nearest_token": token.name,
                "delta_e_ok": round(distance, 4),
                "muddy_gray": chroma < MUDDY_CHROMA,
            }
        )
    layout.off_palette_colors = colors


# --- the twin --------------------------------------------------------------------------------


def normalized_box(box: Sequence[int], width: int, height: int) -> list[float]:
    left, top, right, bottom = box
    return [
        round(left / width, 4),
        round(top / height, 4),
        round(right / width, 4),
        round(bottom / height, 4),
    ]


def primary_canvas(layout: Layout, elements: Sequence[Element], token: str | None = None) -> dict:
    """The primary canvas from a canvas-role element when one is supplied, else the estimate.

    ``token`` names the token the reference canvas is painted in. When given, the estimate is
    the largest region of that token (zero when there is none), so a candidate whose canvas was
    buried under text is not credited with its sidebar instead.
    """
    width, height = layout.width, layout.height
    for element in elements:
        if element.primary:
            left, top, right, bottom = element.box
            return {
                "source": "bounds",
                "ratio": round((right - left) * (bottom - top) / (width * height), 4),
                "box": normalized_box(element.box, width, height),
            }
    if token is not None:
        share, box = layout.token_regions.get(token, (0.0, (0, 0, 0, 0)))
        return {
            "source": "estimated",
            "ratio": round(share, 4),
            "box": normalized_box(box, width, height),
            "token": token,
        }
    return {
        "source": "estimated",
        "ratio": round(layout.canvas_ratio, 4),
        "box": normalized_box(layout.canvas_box, width, height),
        "token": layout.canvas_token,
    }


def regions(elements: Sequence[Element], width: int, height: int) -> list[dict]:
    return [
        {
            "id": element.id,
            "role": element.role,
            "box": normalized_box(element.box, width, height),
            "area_ratio": round(
                (element.box[2] - element.box[0])
                * (element.box[3] - element.box[1])
                / (width * height),
                4,
            ),
        }
        for element in elements
    ]


def index_reference(
    image: Any,
    *,
    name: str,
    sha256: str,
    palette: Palette,
    elements: Sequence[Element] = (),
    capture: dict | None = None,
) -> dict:
    layout = analyze_layout(image, palette)
    return {
        "file": name,
        "sha256": sha256,
        "width": image.width,
        "height": image.height,
        "analysis_scale": layout.scale,
        "capture": capture or {"method": "png"},
        "token_shares": {k: round(v, 4) for k, v in layout.token_shares.items()},
        "off_palette_pixel_share": round(layout.off_palette_pixel_share, 4),
        "off_palette_area_share": round(layout.off_palette_area_share, 4),
        "unclassified_share": round(layout.unclassified_share, 4),
        "primary_canvas": primary_canvas(layout, elements),
        "text_wall_ratio": round(layout.text_wall_ratio, 4),
        "panel_edges": {"x": layout.edge_positions("x"), "y": layout.edge_positions("y")},
        "regions": regions(elements, image.width, image.height),
    }


def _mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def build_twin(references: Sequence[dict], palette: Palette) -> dict:
    if not references:
        raise VisualInputError("a design twin needs at least one reference image")
    shares = {
        token.name: _mean([ref["token_shares"].get(token.name, 0.0) for ref in references])
        for token in palette.tokens
    }
    with_regions = next((ref["regions"] for ref in references if ref["regions"]), [])
    canvas_token = next(
        (
            ref["primary_canvas"].get("token")
            for ref in references
            if ref["primary_canvas"]["source"] == "estimated"
        ),
        None,
    )
    return {
        "schema": TWIN_SCHEMA,
        "generated_by": "visual_review.py index-ref",
        "palette": palette.to_json(),
        "references": list(references),
        "summary": {
            "references": len(references),
            "primary_canvas_ratio": _mean([ref["primary_canvas"]["ratio"] for ref in references]),
            "primary_canvas_token": canvas_token,
            "text_wall_ratio": _mean([ref["text_wall_ratio"] for ref in references]),
            "off_palette_area_share": _mean([ref["off_palette_area_share"] for ref in references]),
            "token_shares": shares,
            "regions": with_regions,
        },
    }


def sha256_file(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def capture_html(html: Path, viewport: tuple[int, int], timeout: float = 120.0) -> bytes:
    """Screenshot ``html`` with the playwright CLI and return the PNG bytes.

    Raises :class:`VisualInputError` when playwright is not on ``PATH`` or the capture fails, so
    the caller can fall back to a static PNG or exit 2. The browser playwright starts may fetch
    whatever the page links to; index a self-contained mockup, or pass a static PNG.
    """
    if not html.is_file():
        raise VisualInputError(f"HTML mockup not found: {html}")
    executable = shutil.which("playwright")
    if executable is None:
        raise VisualInputError("the playwright command-line tool is not on PATH")
    with tempfile.TemporaryDirectory(prefix="design-twin-") as scratch:
        out = Path(scratch) / "capture.png"
        command = [
            executable,
            "screenshot",
            f"--viewport-size={viewport[0]},{viewport[1]}",
            html.resolve().as_uri(),
            str(out),
        ]
        try:
            result = subprocess.run(  # nosec B603  (fixed argument vector, no shell)
                command, capture_output=True, text=True, timeout=timeout, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise VisualInputError(f"playwright screenshot did not run: {exc}") from None
        if result.returncode != 0 or not out.is_file():
            raise VisualInputError(f"playwright screenshot failed with exit {result.returncode}")
        return out.read_bytes()
