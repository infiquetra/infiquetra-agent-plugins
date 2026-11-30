"""Tests for the Design Twin indexer, the pixel hygiene checks and the visual_review CLI (issue 381).

Every screen is synthetic: a dark telemetry-style layout drawn with ``visual_image`` from a
four-token palette, then changed one way per test (an off-palette panel, a low-contrast label,
two stacked panels whose left edges miss by four pixels, a text wall over the canvas). The CLI
runs in process through ``visual_review.main`` except where the test is about the process
itself (``--help`` with no credentials in the environment).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import random
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "plugins" / "reviews" / "scripts"
CLI = SCRIPTS / "visual_review.py"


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
design_twin = _load("design_twin")
hygiene = _load("visual_hygiene")
visual_review = _load("visual_review")

W, H = 480, 300
GROUND = (11, 15, 20, 255)
SURFACE = (20, 26, 34, 255)
ACCENT = (63, 185, 80, 255)
TEXT = (230, 237, 243, 255)
MUDDY = (58, 63, 71, 255)
DIM_TEXT = (110, 118, 129, 255)  # 4.19:1 on GROUND: passes large text, fails body text
FAINT = (42, 48, 56, 255)  # under 3:1 on SURFACE
PALETTE = {
    "tolerance": 0.03,
    "tokens": {
        "ground": {"value": "#0b0f14", "role": "ground"},
        "surface": {"value": "#141a22", "role": "surface"},
        "accent": {"value": "#3fb950", "role": "accent"},
        "text": {"value": "#e6edf3", "role": "text"},
    },
}
SIDEBAR = (0, 0, 96, H)
TOPBAR = (96, 0, W, 24)
CANVAS = (96, 24, W, H)


def _text(image, box, color, seed: int, pitch: int = 14) -> None:
    rng = random.Random(seed)
    left, top, right, bottom = box
    for line in range(top, bottom - 9, pitch):
        x = left
        while x < right - 3:
            stroke = rng.choice((1, 1, 2))
            vi.fill_rect(image, (x, line, x + stroke, line + 9), color)
            x += stroke + rng.choice((1, 2, 2, 3, 6))


def _screen(seed: int = 1, *, sidebar=SURFACE, chart: bool = True):
    image = vi.new_image(W, H, GROUND)
    vi.fill_rect(image, SIDEBAR, sidebar)
    vi.fill_rect(image, TOPBAR, SURFACE)
    _text(image, (12, 40, 84, H - 10), TEXT, seed)
    if chart:
        for x in range(120, W - 20):
            y = 170 + int(50 * math.sin(x / 40))
            vi.fill_rect(image, (x, y, x + 1, y + 2), ACCENT)
    return image


def _write_png(path: Path, image, text=None) -> Path:
    path.write_bytes(vi.encode_png(image, filter_type=vi.FILTER_PAETH, text=text))
    return path


def _write_json(path: Path, payload) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _bounds(**overrides) -> dict:
    """Mocked headless DOM bounds in CSS pixels at half the capture size (device ratio 2)."""
    elements = {
        "sidebar": {"id": "sidebar", "role": "navigation", "bounds": [0, 0, 48, 150]},
        "topbar": {"id": "topbar", "role": "banner", "bounds": [48, 0, 192, 12]},
        "canvas": {"id": "canvas", "role": "canvas", "bounds": [48, 12, 192, 138]},
    }
    elements.update(overrides)
    return {
        "viewport": {"width": 240, "height": 150},
        "elements": [value for value in elements.values() if value is not None],
    }


@pytest.fixture()
def workspace(tmp_path: Path) -> dict[str, Path]:
    paths = {
        "tokens": _write_json(tmp_path / "tokens.json", PALETTE),
        "reference": _write_png(tmp_path / "reference.png", _screen(1)),
        "bounds": _write_json(tmp_path / "bounds.json", _bounds()),
        "root": tmp_path,
    }
    twin = tmp_path / "design-twin.json"
    code = visual_review.main(
        [
            "index-ref",
            "--reference",
            str(paths["reference"]),
            "--tokens",
            str(paths["tokens"]),
            "--out",
            str(twin),
        ]
    )
    assert code == 0
    paths["twin"] = twin
    return paths


def _hygiene(capsys, candidate: Path, *extra: str) -> tuple[int, dict]:
    code = visual_review.main(["hygiene", "--candidate", str(candidate), *extra])
    report = json.loads(capsys.readouterr().out)
    assert report["exit_code"] == code
    return code, report


def _checks(report: dict) -> dict[str, dict]:
    return {finding["check"]: finding for finding in report["findings"]}


# --- index-ref ----------------------------------------------------------------------------------


def test_index_ref_records_oklch_palette_shares_canvas_and_edges(workspace) -> None:
    twin = json.loads(workspace["twin"].read_text(encoding="utf-8"))
    assert twin["schema"] == design_twin.TWIN_SCHEMA
    tokens = {token["name"]: token for token in twin["palette"]["tokens"]}
    assert set(tokens) == {"ground", "surface", "accent", "text"}
    lightness, chroma, _hue = tokens["text"]["oklch"]
    assert 0.9 < lightness < 1.0 and chroma < 0.02
    assert tokens["accent"]["oklch"][1] > 0.1, "the accent token is chromatic"
    (reference,) = twin["references"]
    assert reference["file"] == "reference.png", "the twin stores a file name, not a local path"
    assert reference["sha256"] == hashlib.sha256(workspace["reference"].read_bytes()).hexdigest()
    assert (reference["width"], reference["height"]) == (W, H)
    shares = reference["token_shares"]
    assert shares["ground"] > 0.6 and 0.2 < shares["surface"] < 0.3
    assert 0 < shares["accent"] < 0.02 and 0 < shares["text"] < 0.1
    assert sum(shares.values()) <= 1.0 + 1e-9
    canvas = reference["primary_canvas"]
    assert canvas["source"] == "estimated"
    assert canvas["token"] == "ground", "the twin records which token paints the canvas"
    expected = (W - 96) * (H - 24) / (W * H)
    assert abs(canvas["ratio"] - expected) < 0.06
    assert any(abs(edge["position"] - 0.2) < 0.01 for edge in reference["panel_edges"]["x"])
    assert any(abs(edge["position"] - 24 / H) < 0.01 for edge in reference["panel_edges"]["y"])
    assert reference["text_wall_ratio"] < 0.3
    assert twin["summary"]["primary_canvas_ratio"] == canvas["ratio"]
    assert twin["summary"]["primary_canvas_token"] == "ground"


@pytest.mark.parametrize("size", [(256, 200), (400, 400)])
def test_noise_is_quantised_and_never_reads_as_panel_edges(size) -> None:
    width, height = size
    rng = random.Random(width)
    noise = vi.Image(width, height, bytearray(rng.randbytes(width * height * 4)))
    layout = design_twin.analyze_layout(noise, design_twin.palette_from_data(PALETTE, "test"))
    assert len(layout.histogram) <= design_twin.MAX_ANALYSIS_COLORS
    assert layout.x_edges == [] and layout.y_edges == []
    report = hygiene.evaluate(noise)
    assert "panel_misalignment" not in _checks(report)


def test_index_ref_with_dom_bounds_records_region_proportions(workspace, capsys) -> None:
    out = workspace["root"] / "twin-bounds.json"
    code = visual_review.main(
        [
            "index-ref",
            "--reference",
            str(workspace["reference"]),
            "--tokens",
            str(workspace["tokens"]),
            "--bounds",
            str(workspace["bounds"]),
            "--out",
            str(out),
        ]
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["out"] == str(out)
    (reference,) = json.loads(out.read_text(encoding="utf-8"))["references"]
    regions = {region["id"]: region for region in reference["regions"]}
    assert regions["sidebar"]["box"] == [0.0, 0.0, 0.2, 1.0]
    assert regions["sidebar"]["area_ratio"] == pytest.approx(0.2)
    assert regions["canvas"]["box"] == [0.2, 0.08, 1.0, 1.0]
    assert reference["primary_canvas"] == {
        "source": "bounds",
        "ratio": pytest.approx(0.736, abs=1e-3),
        "box": [0.2, 0.08, 1.0, 1.0],
    }


def test_index_ref_html_without_playwright_degrades(workspace, tmp_path, monkeypatch, capsys):
    page = tmp_path / "mockup.html"
    page.write_text("<html><body>mockup</body></html>", encoding="utf-8")
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    out = tmp_path / "twin-html.json"
    base = ["index-ref", "--html", str(page), "--tokens", str(workspace["tokens"])]
    assert visual_review.main([*base, "--out", str(out)]) == 2
    assert "playwright" in capsys.readouterr().err
    assert not out.exists()
    code = visual_review.main(
        [*base, "--fallback-png", str(workspace["reference"]), "--out", str(out)]
    )
    assert code == 0
    (reference,) = json.loads(out.read_text(encoding="utf-8"))["references"]
    assert reference["capture"]["method"] == "static-fallback"
    assert "playwright" in reference["capture"]["reason"]


@pytest.mark.parametrize(
    "tokens",
    [
        {"tokens": {"ground": "#zzzzzz"}},
        {"tokens": {}},
        {"tolerance": -1, "tokens": {"ground": "#000000"}},
        "not json",
    ],
)
def test_index_ref_rejects_bad_palettes(workspace, tmp_path, tokens) -> None:
    path = tmp_path / "bad-tokens.json"
    if isinstance(tokens, str):
        path.write_text(tokens, encoding="utf-8")
    else:
        _write_json(path, tokens)
    code = visual_review.main(
        [
            "index-ref",
            "--reference",
            str(workspace["reference"]),
            "--tokens",
            str(path),
            "--out",
            str(tmp_path / "x.json"),
        ]
    )
    assert code == 2


# --- hygiene ------------------------------------------------------------------------------------


def test_clean_candidate_passes(workspace, capsys) -> None:
    candidate = _write_png(workspace["root"] / "clean.png", _screen(seed=5))
    code, report = _hygiene(capsys, candidate, "--twin", str(workspace["twin"]))
    assert code == 0, report["findings"]
    assert report["verdict"] == "pass"
    assert report["score"] == 5.0 and report["findings"] == []
    assert report["checks"]["palette"] == "ran"
    assert report["checks"]["contrast"].startswith("skipped")
    assert report["capture_isolation"] == "unverified: no capture metadata"


def test_off_palette_muddy_gray_panel_is_critical_drift(workspace, capsys) -> None:
    candidate = _write_png(workspace["root"] / "muddy.png", _screen(seed=5, sidebar=MUDDY))
    code, report = _hygiene(capsys, candidate, "--tokens", str(workspace["tokens"]))
    assert code == 1
    drift = _checks(report)["off_palette_drift"]
    assert drift["severity"] == "critical"
    (worst,) = drift["evidence"]["colors"][:1]
    assert worst["hex"] == "#3a3f47"
    assert worst["muddy_gray"] is True
    assert worst["delta_e_ok"] > 0.1
    assert worst["nearest_token"] == "surface"
    assert report["score"] <= 2.0 and report["score_cap_applied"] is True


def test_small_off_palette_card_is_major_drift(workspace, capsys) -> None:
    image = _screen(seed=5)
    vi.fill_rect(image, (384, 236, W, H), MUDDY)
    candidate = _write_png(workspace["root"] / "card.png", image)
    code, report = _hygiene(capsys, candidate, "--twin", str(workspace["twin"]))
    assert code == 1
    found = _checks(report)
    assert found["off_palette_drift"]["severity"] == "major"
    assert "collapsed_focal_canvas" not in found
    assert report["score_cap_applied"] is False
    assert report["score"] == pytest.approx(5.0 - hygiene.PENALTY["major"])


def test_wcag_contrast_floors_use_supplied_bounds(workspace, capsys) -> None:
    image = _screen(seed=5)
    _text(image, (120, 40, 300, 60), DIM_TEXT, seed=11, pitch=40)
    _text(image, (120, 80, 300, 100), DIM_TEXT, seed=12, pitch=40)
    _text(image, (120, 120, 300, 140), TEXT, seed=13, pitch=40)
    vi.fill_rect(image, (320, 40, 400, 64), SURFACE)
    _text(image, (330, 46, 390, 58), FAINT, seed=14, pitch=40)
    candidate = _write_png(workspace["root"] / "contrast.png", image)
    bounds = _write_json(
        workspace["root"] / "contrast-bounds.json",
        {
            "elements": [
                {
                    "id": "body",
                    "role": "text",
                    "bounds": {"x": 120, "y": 40, "width": 180, "height": 20},
                },
                {"id": "big", "role": "heading", "large_text": True, "bounds": [120, 80, 180, 20]},
                {
                    "id": "ok",
                    "role": "label",
                    "bounds": {"left": 120, "top": 120, "right": 300, "bottom": 140},
                },
                {
                    "id": "button",
                    "role": "button",
                    "bounds": {"x0": 320, "y0": 40, "x1": 400, "y1": 64},
                },
            ]
        },
    )
    code, report = _hygiene(
        capsys, candidate, "--tokens", str(workspace["tokens"]), "--bounds", str(bounds)
    )
    assert code == 1
    contrast = [f for f in report["findings"] if f["check"] == "wcag_contrast"]
    by_element = {f["evidence"]["element"]: f for f in contrast}
    assert set(by_element) == {"body", "button"}
    body = by_element["body"]
    assert body["severity"] == "critical"
    assert body["evidence"]["required"] == 4.5
    assert 3.0 < body["evidence"]["contrast"] < 4.5
    assert body["evidence"]["foreground"] == "#6e7681"
    assert by_element["button"]["severity"] == "major"
    assert by_element["button"]["evidence"]["required"] == 3.0
    assert report["score"] <= 2.0


def _stacked_cards(offset: int):
    image = _screen(seed=5)
    vi.fill_rect(image, (140, 60, 300, 150), SURFACE)
    vi.fill_rect(image, (140 + offset, 180, 300, 280), SURFACE)
    return image


def test_sobel_projection_flags_near_miss_panel_edges(workspace, capsys) -> None:
    misaligned = _write_png(workspace["root"] / "misaligned.png", _stacked_cards(4))
    code, report = _hygiene(capsys, misaligned, "--tokens", str(workspace["tokens"]))
    assert code == 1
    finding = _checks(report)["panel_misalignment"]
    assert finding["severity"] == "major"
    (pair,) = finding["evidence"]["pairs"]
    assert pair["axis"] == "x"
    assert pair["offset_px"] == pytest.approx(4, abs=0.5)
    assert pair["positions_px"][0] == pytest.approx(139.5, abs=1)

    aligned = _write_png(workspace["root"] / "aligned.png", _stacked_cards(0))
    _code, report = _hygiene(capsys, aligned, "--tokens", str(workspace["tokens"]))
    assert "panel_misalignment" not in _checks(report)


def test_contrast_floor_compares_the_unrounded_ratio(workspace, capsys) -> None:
    """#77767c on white is 4.4999:1, which shows as 4.5 but is below the 4.5:1 floor."""
    image = vi.new_image(W, H, (255, 255, 255, 255))
    _text(image, (40, 40, 240, 60), (119, 118, 124, 255), seed=31, pitch=40)
    candidate = _write_png(workspace["root"] / "edge.png", image)
    bounds = _write_json(
        workspace["root"] / "edge-bounds.json",
        {"elements": [{"id": "body", "role": "text", "bounds": [40, 40, 200, 20]}]},
    )
    code, report = _hygiene(capsys, candidate, "--bounds", str(bounds))
    assert code == 1
    (finding,) = [f for f in report["findings"] if f["check"] == "wcag_contrast"]
    assert finding["severity"] == "critical"
    assert finding["evidence"]["contrast"] == 4.5
    assert 4.495 <= finding["evidence"]["contrast_exact"] < 4.5


def test_contrast_weights_red_green_and_blue_differently() -> None:
    black = vi.new_image(60, 20, (0, 0, 0, 255))
    ratios = {}
    for name, color in (("red", (255, 0, 0)), ("green", (0, 255, 0)), ("blue", (0, 0, 255))):
        image = black.copy()
        vi.fill_rect(image, (10, 5, 30, 15), color)
        result = hygiene.element_contrast(image, (0, 0, 60, 20))
        assert result["foreground"] == vi.hex_color(color)
        ratios[name] = result["contrast_exact"]
    assert ratios["green"] == pytest.approx(15.304, abs=1e-3)
    assert ratios["red"] == pytest.approx(5.252, abs=1e-3)
    assert ratios["blue"] == pytest.approx(2.444, abs=1e-3)


def test_tall_full_page_capture_keeps_every_text_block_row_sampled() -> None:
    """A 4000-row page reads the same text-wall share as a 900-row capture of the same text.

    With an unbounded stride (4000 // 225 = 17 rows, wider than a 16 pixel block) whole block
    rows went unsampled and the tall page read about 0.58 against 0.65.
    """

    def ratio(height: int) -> float:
        image = vi.new_image(400, height, GROUND)
        _text(image, (8, 8, 392, height - 8), TEXT, seed=41)
        return design_twin.analyze_layout(image).text_wall_ratio

    short, tall = ratio(900), ratio(4000)
    assert short > 0.6
    assert abs(tall - short) < 0.03, (short, tall)


def _text_wall():
    image = _screen(seed=5, chart=False)
    _text(image, (104, 32, W - 8, H - 4), TEXT, seed=21)
    return image


def test_text_wall_collapses_the_focal_canvas_against_the_twin(workspace, capsys) -> None:
    candidate = _write_png(workspace["root"] / "wall.png", _text_wall())
    code, report = _hygiene(capsys, candidate, "--twin", str(workspace["twin"]))
    assert code == 1
    found = _checks(report)
    assert found["collapsed_focal_canvas"]["severity"] == "critical"
    assert found["collapsed_focal_canvas"]["evidence"]["reference_ratio"] > 0.6
    assert found["excessive_text_wall"]["severity"] == "major"
    assert report["metrics"]["text_wall_ratio"] > 0.5
    assert report["score"] <= hygiene.CRITICAL_CAP
    assert report["score_cap_applied"] is True


def test_collapsed_canvas_without_twin_uses_the_absolute_floor(workspace, capsys) -> None:
    candidate = _write_png(workspace["root"] / "wall2.png", _text_wall())
    _code, report = _hygiene(capsys, candidate, "--tokens", str(workspace["tokens"]))
    canvas = _checks(report)["collapsed_focal_canvas"]
    assert canvas["evidence"]["floor"] == hygiene.CANVAS_ABSOLUTE_FLOOR
    assert canvas["evidence"]["ratio"] < hygiene.CANVAS_ABSOLUTE_FLOOR


def test_twin_comparison_flags_token_share_and_region_drift(workspace, tmp_path, capsys) -> None:
    twin = tmp_path / "twin-with-regions.json"
    assert (
        visual_review.main(
            [
                "index-ref",
                "--reference",
                str(workspace["reference"]),
                "--tokens",
                str(workspace["tokens"]),
                "--bounds",
                str(workspace["bounds"]),
                "--out",
                str(twin),
            ]
        )
        == 0
    )
    capsys.readouterr()
    image = _screen(seed=5)
    vi.fill_rect(image, CANVAS, SURFACE)
    candidate = _write_png(tmp_path / "shifted.png", image)
    wide = _write_json(
        tmp_path / "wide.json",
        _bounds(sidebar={"id": "sidebar", "role": "navigation", "bounds": [0, 0, 100, 150]}),
    )
    code, report = _hygiene(capsys, candidate, "--twin", str(twin), "--bounds", str(wide))
    assert code == 1
    found = _checks(report)
    shift = found["token_share_shift"]["evidence"]["tokens"]
    assert {entry["token"] for entry in shift} >= {"ground", "surface"}
    drift = found["region_proportion_drift"]["evidence"]["regions"]
    assert [entry["id"] for entry in drift] == ["sidebar"]


def test_score_cap_and_gate_arithmetic() -> None:
    critical = hygiene.Finding("x", "critical", "m", {})
    major = hygiene.Finding("y", "major", "m", {})
    minor = hygiene.Finding("z", "minor", "m", {})
    assert hygiene.score([]) == (5.0, False)
    assert hygiene.score([minor]) == (4.75, False)
    assert hygiene.score([major, major]) == (3.5, False)
    assert hygiene.score([critical]) == (2.0, True)
    assert hygiene.score([critical, major, major, major]) == (1.25, True)
    assert hygiene.verdict([], 5.0, gate=4.0) == "pass"
    assert hygiene.verdict([minor], 4.75, gate=4.0) == "pass"
    assert hygiene.verdict([minor] * 5, 3.75, gate=4.0) == "fail"
    assert hygiene.verdict([major], 4.25, gate=4.0) == "fail"


# --- exit 2: degraded inputs and the isolated-capture guard -------------------------------------


def test_missing_and_corrupt_inputs_exit_2(workspace, capsys) -> None:
    root = workspace["root"]
    code, report = _hygiene(capsys, root / "absent.png")
    assert code == 2 and report["verdict"] == "degraded"
    broken = root / "broken.png"
    broken.write_bytes(workspace["reference"].read_bytes()[:-40])
    code, report = _hygiene(capsys, broken)
    assert code == 2 and "truncated" in report["reason"]
    clean = _write_png(root / "ok.png", _screen(seed=5))
    code, report = _hygiene(capsys, clean, "--tokens", str(root / "no-tokens.json"))
    assert code == 2
    code, report = _hygiene(capsys, clean, "--twin", str(workspace["tokens"]))
    assert code == 2 and "design twin" in report["reason"]


@pytest.mark.parametrize(
    "metadata",
    [
        {"scope": "desktop"},
        {"capture_scope": "Full-Screen"},
        {"scope": "window", "windows": [{"app": "Finder"}]},
        {"scope": "window", "windows": [{"app": "Talaria"}, {"app": "Signal"}]},
        {"isolated": False},
        {"scope": "window", "windows": [{"owner_name": "Dock"}]},
        {"scope": "window", "windows": [{"owner_name": "Finder"}]},
        {"scope": "window", "windows": [{"name": "Dock"}]},
        {"scope": "window", "windows": [{"title": "Desktop"}]},
        {"scope": "window", "windows": ["Finder"]},
        {"scope": "window", "windows": ["Talaria", "Signal"]},
        {},
        {"scope": "banana"},
        {"app": "Talaria"},
    ],
)
def test_isolated_capture_guard_refuses_host_desktop_markers(workspace, capsys, metadata) -> None:
    candidate = _write_png(workspace["root"] / "capture.png", _screen(seed=5))
    sidecar = workspace["root"] / "capture.png.capture.json"
    _write_json(sidecar, metadata)
    code, report = _hygiene(capsys, candidate)
    assert code == 2
    assert report["verdict"] == "degraded"
    assert report["capture_isolation"] == "violated"
    assert "Signal" not in json.dumps(report), "the guard must not echo personal app names"
    code, report = _hygiene(capsys, candidate, "--no-require-isolated-capture")
    assert code in (0, 1)
    assert report["capture_isolation"] == "not required"


def test_isolated_capture_guard_reads_png_text_metadata(workspace, capsys) -> None:
    candidate = _write_png(
        workspace["root"] / "meta.png",
        _screen(seed=5),
        text={"infiquetra:capture": json.dumps({"scope": "display"})},
    )
    code, report = _hygiene(capsys, candidate)
    assert code == 2 and report["capture_isolation"] == "violated"
    isolated = _write_png(
        workspace["root"] / "window.png",
        _screen(seed=5),
        text={"infiquetra:capture": json.dumps({"scope": "window", "app": "Talaria"})},
    )
    code, report = _hygiene(capsys, isolated, "--tokens", str(workspace["tokens"]))
    assert code == 0
    assert report["capture_isolation"] == "verified: isolated capture"


@pytest.mark.parametrize(
    "metadata",
    [
        {"scope": "window", "app": "Talaria"},
        {"isolated": True, "app": "Talaria"},
        {"scope": "window", "windows": [{"owner_name": "Talaria", "title": "Talaria - run 42"}]},
    ],
)
def test_isolated_capture_guard_verifies_positive_isolation(workspace, capsys, metadata) -> None:
    candidate = _write_png(workspace["root"] / "isolated.png", _screen(seed=5))
    _write_json(workspace["root"] / "isolated.capture.json", metadata)
    code, report = _hygiene(capsys, candidate, "--tokens", str(workspace["tokens"]))
    assert code == 0, report
    assert report["capture_isolation"] == "verified: isolated capture"


# --- contact-sheet ------------------------------------------------------------------------------


def test_contact_sheet_cli_writes_reference_candidate_annotated(workspace, capsys) -> None:
    root = workspace["root"]
    candidate = _write_png(root / "candidate.png", _screen(seed=5))
    boxes = _write_json(
        root / "boxes.json",
        {
            "units": "fraction",
            "boxes": [
                {"left": 0.1, "top": 0.2, "right": 0.5, "bottom": 0.6, "label": "panel"},
                {"box": {"left": 0.6, "top": 0.1, "right": 0.9, "bottom": 0.3}, "found": 0.9},
                {"box": None, "found": 0.2},
            ],
        },
    )
    out = root / "sheet.png"
    code = visual_review.main(
        [
            "contact-sheet",
            "--reference",
            str(workspace["reference"]),
            "--candidate",
            str(candidate),
            "--boxes",
            str(boxes),
            "--out",
            str(out),
        ]
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["boxes_px"] == [[48, 60, 240, 180], [288, 30, 432, 90]]
    assert summary["skipped_boxes"] == 1
    sheet = vi.read_png(out)
    assert (sheet.width, sheet.height) == (summary["width"], summary["height"])
    panels = {panel["name"]: panel for panel in summary["panels"]}
    source = vi.read_png(candidate)
    for y in range(H):
        start = ((panels["candidate"]["y"] + y) * sheet.width + panels["candidate"]["x"]) * 4
        assert sheet.data[start : start + W * 4] == source.row(y)


def test_contact_sheet_refuses_unisolated_capture_and_corrupt_png(workspace, capsys) -> None:
    root = workspace["root"]
    candidate = _write_png(root / "desk.png", _screen(seed=5))
    _write_json(root / "desk.capture.json", {"scope": "desktop"})
    args = [
        "contact-sheet",
        "--reference",
        str(workspace["reference"]),
        "--out",
        str(root / "s.png"),
    ]
    assert visual_review.main([*args, "--candidate", str(candidate)]) == 2
    broken = root / "broken.png"
    broken.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 10)
    assert visual_review.main([*args, "--candidate", str(broken)]) == 2
    assert not (root / "s.png").exists()


def test_malformed_bounds_and_boxes_exit_2_not_a_traceback(workspace, capsys) -> None:
    root = workspace["root"]
    zero = _write_json(
        root / "zero.json", {"viewport": {"width": 0, "height": 150}, "elements": []}
    )
    code, report = _hygiene(capsys, workspace["reference"], "--bounds", str(zero))
    assert code == 2 and "viewport" in report["reason"]
    nan_box = root / "nan.json"
    nan_box.write_text(
        '{"units": "px", "boxes": [{"left": NaN, "top": 0, "right": 5, "bottom": 5}]}',
        encoding="utf-8",
    )
    args = [
        "contact-sheet",
        "--reference",
        str(workspace["reference"]),
        "--candidate",
        str(workspace["reference"]),
        "--boxes",
        str(nan_box),
        "--out",
        str(root / "nan.png"),
    ]
    assert visual_review.main(args) == 2
    assert "non-finite" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        ("summary", "primary_canvas_ratio", "big"),
        ("summary", "text_wall_ratio", [0.1]),
        ("summary", "token_shares", {"ground": "most"}),
        ("summary", "regions", [{"id": "sidebar", "box": "left"}]),
        ("summary", "primary_canvas_token", 7),
        ("palette", "tokens", "ground"),
        ("palette", "tolerance", "tight"),
    ],
)
def test_wrong_typed_twin_fields_exit_2_from_the_cli(workspace, tmp_path, section, field, value):
    twin = json.loads(workspace["twin"].read_text(encoding="utf-8"))
    twin[section][field] = value
    broken = _write_json(tmp_path / "broken-twin.json", twin)
    candidate = _write_png(tmp_path / "c.png", _screen(seed=5))
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(CLI),
            "hygiene",
            "--candidate",
            str(candidate),
            "--twin",
            str(broken),
        ],
        capture_output=True,
        text=True,
        env=_bare_env(tmp_path),
        timeout=60,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert "Traceback" not in result.stderr
    assert json.loads(result.stdout)["verdict"] == "degraded"


# --- offline help -------------------------------------------------------------------------------


def _bare_env(tmp_path: Path) -> dict[str, str]:
    env = {"PATH": os.defpath, "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}
    assert not any(key.endswith(("_API_KEY", "_TOKEN")) for key in env)
    return env


@pytest.mark.parametrize("subcommand", [None, "index-ref", "hygiene", "contact-sheet"])
def test_help_runs_offline_with_no_credentials(tmp_path: Path, subcommand) -> None:
    argv = [sys.executable, "-I", str(CLI)] + ([subcommand] if subcommand else []) + ["--help"]
    result = subprocess.run(
        argv, capture_output=True, text=True, env=_bare_env(tmp_path), timeout=60, check=False
    )
    assert result.returncode == 0, result.stderr
    if subcommand is None:
        for name in ("index-ref", "hygiene", "contact-sheet"):
            assert name in result.stdout
        assert "exit" in result.stdout.lower()
    else:
        assert "--out" in result.stdout or "--candidate" in result.stdout


def test_cli_process_exit_codes_end_to_end(workspace, tmp_path: Path) -> None:
    env = _bare_env(tmp_path)
    candidate = _write_png(tmp_path / "e2e.png", _screen(seed=5, sidebar=MUDDY))
    base = [sys.executable, "-I", str(CLI), "hygiene", "--candidate"]
    findings = subprocess.run(
        [*base, str(candidate), "--tokens", str(workspace["tokens"])],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert findings.returncode == 1
    assert json.loads(findings.stdout)["verdict"] == "fail"
    missing = subprocess.run(
        [*base, str(tmp_path / "nope.png")],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert missing.returncode == 2
    usage = subprocess.run(
        [sys.executable, "-I", str(CLI), "hygiene"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert usage.returncode == 2
