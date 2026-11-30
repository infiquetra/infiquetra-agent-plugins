#!/usr/bin/env python3
"""Deterministic pixel and layout hygiene for a candidate UI screenshot (issue 381).

A vision-language judge left on its own forgives off-palette grey drift, low contrast, jagged
panel edges and a canvas buried under text. Vision2Code reports that anchoring the judge with
hard deterministic caps lifts agreement with human ratings from ``r = -0.054`` (pixel SSIM) to
``r = 0.849``. This module produces those anchors. Each check yields findings with a severity:

``off_palette_drift``
    Blocks whose dominant colour sits more than the palette tolerance (Delta E OK) from every
    design token. Critical at 12% of the screen, major at 2%, minor at 0.5%. Low-chroma colours
    are marked as muddy greys. Anti-aliasing never counts, because only block-dominant colours do.
``wcag_contrast``
    When DOM or AccessKit bounds are supplied: the WCAG 2.1 contrast between each element's
    background (its most common colour) and its strongest foreground colour covering at least 1%
    of it. Text under 4.5:1 (3:1 when large) is critical; UI chrome under 3:1 is major.
``panel_misalignment``
    Two long panel edges from the Sobel axis projection that run parallel 3 to 8 analysis pixels
    apart over different stretches of the screen: a near miss, not a deliberate offset. Major.
``collapsed_focal_canvas``
    The primary canvas covers under 60% of the Design Twin's canvas share, or, with no twin,
    under 20% of the screen. With a twin whose canvas was estimated, the candidate's canvas is
    its largest region painted in the same token as the reference canvas. Critical.
``excessive_text_wall``
    Text blocks cover 40% of the screen or more, or 20 points more than the twin. Major.
``token_share_shift`` and ``region_proportion_drift``
    With a twin: a token's share moved by 25 points or more, or a named region's edges moved by
    10% of the screen or more. Major.

The score starts at 5.0 and loses 1.5 per critical, 0.75 per major and 0.25 per minor finding.
Any critical finding caps it at 2.0. The verdict fails on any critical or major finding, or a
score under the gate (4.0 by default).

The isolated-capture guard runs before any analysis. It reads a ``<capture>.capture.json``
sidecar (or ``--capture-meta``) and the PNG's ``infiquetra:capture`` text chunk, and refuses a
capture that declares a desktop scope, shows a host window such as the Dock or Finder (by owner,
window name or title, or a plain string window entry), or shows more than one application. Present
metadata must positively declare isolation (a scope such as ``window`` or ``headless``, or
``"isolated": true``): an empty or unrecognised object is refused, never verified. The refusal
never echoes application names other than those host markers. A capture with no metadata at all
is reported as unverified, not as isolated.
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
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
design_twin = _load_sibling("design_twin")
VisualInputError = visual_image.VisualInputError

HYGIENE_SCHEMA = "infiquetra.reviews.visual-hygiene/v1"
MAX_SCORE = 5.0
CRITICAL_CAP = 2.0
PENALTY = {"critical": 1.5, "major": 0.75, "minor": 0.25}
DEFAULT_GATE = 4.0
BODY_TEXT_MIN = 4.5
LARGE_TEXT_MIN = 3.0
UI_MIN = 3.0
DRIFT_CRITICAL, DRIFT_MAJOR, DRIFT_MINOR = 0.12, 0.02, 0.005
MISALIGN_MIN, MISALIGN_MAX = 3, 8
MISALIGN_MAX_OVERLAP = 0.2
CANVAS_RELATIVE_FLOOR = 0.6
CANVAS_ABSOLUTE_FLOOR = 0.2
TEXT_WALL_MAX = 0.4
TEXT_WALL_RELATIVE = 0.2
TOKEN_SHARE_SHIFT = 0.25
REGION_SHIFT = 0.1
#: Foreground colours must cover this share of an element to count for contrast.
FOREGROUND_MIN_SHARE = 0.01

DESKTOP_SCOPES = frozenset(
    {
        "desktop",
        "full-desktop",
        "fullscreen",
        "full-screen",
        "screen",
        "entire-screen",
        "whole-screen",
        "display",
        "monitor",
        "all-displays",
    }
)
HOST_MARKERS = frozenset(
    {
        "finder",
        "dock",
        "systemuiserver",
        "windowserver",
        "window server",
        "notification center",
        "notificationcenter",
        "control center",
        "controlcenter",
        "spotlight",
        "menu bar",
        "menubar",
        "wallpaper",
        "desktop",
        "loginwindow",
        "explorer.exe",
        "explorer",
        "taskbar",
        "shellexperiencehost",
        "gnome-shell",
        "plasmashell",
    }
)
_SCOPE_KEYS = ("scope", "capture_scope", "kind", "capture_kind", "capture_type", "mode")
_OWNER_KEYS = ("app", "application", "owner", "owner_name")
_LABEL_KEYS = ("name", "title")
ISOLATED_SCOPES = frozenset(
    {
        "window",
        "app",
        "application",
        "app-window",
        "region",
        "element",
        "component",
        "demo",
        "page",
        "viewport",
        "canvas",
        "headless",
        "offscreen",
        "test",
    }
)
NOT_DECLARED = (
    "capture metadata does not declare an isolated capture (give a scope such as window, app, "
    "region or headless, or isolated: true)"
)
CAPTURE_TEXT_KEY = "infiquetra:capture"


class CaptureIsolationError(VisualInputError):
    """The capture is not an isolated app or window capture; the CLI exits 2."""


@dataclass(frozen=True)
class Finding:
    check: str
    severity: str
    message: str
    evidence: dict

    def to_json(self) -> dict:
        return asdict(self)


# --- isolated-capture guard ------------------------------------------------------------------


def _scope(value: str) -> str:
    return "-".join(value.strip().lower().replace("_", "-").split())


def _names(values: Sequence[str]) -> set[str]:
    return {" ".join(value.strip().lower().split()) for value in values if value.strip()}


def isolation_evidence(metadata: dict) -> tuple[list[str], bool]:
    """Return why ``metadata`` is not isolated, and whether it positively declares isolation.

    Host markers are looked for in every owner field (``app``, ``application``, ``owner``,
    ``owner_name``), in window labels (``name``, ``title``) and in plain string window entries.
    Only owners count towards the one-application rule, since one application may show several
    titled windows. Isolation is positive only for a recognised isolated scope or
    ``"isolated": true``.
    """
    violations: list[str] = []
    positive = metadata.get("isolated") is True
    for key in _SCOPE_KEYS:
        value = metadata.get(key)
        if not isinstance(value, str):
            continue
        scope = _scope(value)
        if scope in DESKTOP_SCOPES:
            violations.append(f"capture {key} is {scope!r}, a full-desktop capture")
        elif scope in ISOLATED_SCOPES:
            positive = True
        else:
            violations.append(f"capture {key} {scope!r} is not a recognised isolated scope")
    if metadata.get("isolated") is False:
        violations.append("capture metadata says the capture is not isolated")
    owners = [metadata[k] for k in _OWNER_KEYS if isinstance(metadata.get(k), str)]
    labels = [metadata[k] for k in _LABEL_KEYS if isinstance(metadata.get(k), str)]
    windows = metadata.get("windows", metadata.get("visible_windows"))
    if windows is not None:
        if not isinstance(windows, list):
            violations.append("capture metadata lists windows in an unreadable form")
            windows = []
        for window in windows:
            if isinstance(window, str):
                owners.append(window)
            elif isinstance(window, dict):
                owners.extend(window[k] for k in _OWNER_KEYS if isinstance(window.get(k), str))
                labels.extend(window[k] for k in _LABEL_KEYS if isinstance(window.get(k), str))
            else:
                violations.append("capture metadata lists a window in an unreadable form")
    owner_names = _names(owners)
    for marker in sorted((owner_names | _names(labels)) & HOST_MARKERS):
        violations.append(f"host window {marker!r} is visible")
    if len(owner_names) > 1:
        violations.append(f"{len(owner_names)} different applications are visible in the capture")
    return violations, positive


def check_isolation(metadata: dict) -> list[str]:
    """Return why ``metadata`` alone does not prove an isolated capture (empty when it does)."""
    violations, positive = isolation_evidence(metadata)
    if not violations and not positive:
        violations.append(NOT_DECLARED)
    return violations


def capture_metadata(
    image: Any, path: Path | None, explicit: Path | None = None
) -> list[tuple[str, dict]]:
    """Collect capture metadata from ``explicit``, a sidecar next to ``path``, and PNG text."""
    found: list[tuple[str, dict]] = []
    sidecars = [explicit] if explicit else []
    if explicit is None and path is not None:
        sidecars = [Path(f"{path}.capture.json"), path.with_suffix(".capture.json")]
    for sidecar in sidecars:
        if explicit is None and not sidecar.is_file():
            continue
        data = design_twin.read_json(sidecar, "capture metadata")
        if not isinstance(data, dict):
            raise VisualInputError(f"capture metadata {sidecar} must be a JSON object")
        found.append(("sidecar", data))
        break
    text = image.text.get(CAPTURE_TEXT_KEY)
    if text is not None:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if not isinstance(data, dict):
            raise VisualInputError(f"the PNG's {CAPTURE_TEXT_KEY} text is not a JSON object")
        found.append(("png-text", data))
    return found


def guard_capture(
    image: Any, path: Path | None, *, explicit: Path | None = None, required: bool = True
) -> str:
    """Apply the isolated-capture guard and return the status to report.

    Raises :class:`CaptureIsolationError` when metadata shows a full desktop or host windows, or
    when metadata is present but no source positively declares an isolated capture (an empty or
    unrecognised object is never reported as verified).
    """
    if not required:
        return "not required"
    sources = capture_metadata(image, path, explicit)
    if not sources:
        return "unverified: no capture metadata"
    violations: list[str] = []
    positive = False
    for _source, data in sources:
        found, declared = isolation_evidence(data)
        violations.extend(found)
        positive = positive or declared
    if not violations and not positive:
        violations.append(NOT_DECLARED)
    if violations:
        raise CaptureIsolationError(
            "capture is not isolated: "
            + "; ".join(violations)
            + " (capture one app window or demo, or pass --no-require-isolated-capture)"
        )
    return "verified: isolated capture"


# --- checks ----------------------------------------------------------------------------------


def _drift(layout: Any) -> list[Finding]:
    share = layout.off_palette_area_share
    if share >= DRIFT_CRITICAL:
        severity = "critical"
    elif share >= DRIFT_MAJOR:
        severity = "major"
    elif share >= DRIFT_MINOR:
        severity = "minor"
    else:
        return []
    colors = layout.off_palette_colors[:8]
    muddy = any(color["muddy_gray"] for color in colors)
    return [
        Finding(
            "off_palette_drift",
            severity,
            f"{share:.1%} of the screen is painted in colours outside the token palette"
            + (" (muddy greys)" if muddy else ""),
            {"area_share": round(share, 4), "colors": colors},
        )
    ]


def element_contrast(image: Any, box: Sequence[int]) -> dict | None:
    """Background, strongest foreground and their WCAG contrast inside ``box``, for display."""
    measured = measure_contrast(image, box)
    if measured is None:
        return None
    ratio, foreground, background = measured
    return {
        "contrast": round(ratio, 2),
        "contrast_exact": round(ratio, 4),
        "foreground": visual_image.hex_color(foreground),
        "background": visual_image.hex_color(background),
    }


def measure_contrast(
    image: Any, box: Sequence[int]
) -> tuple[float, tuple[int, int, int], tuple[int, int, int]] | None:
    """The unrounded WCAG ratio, foreground and background inside ``box``."""
    left, top, right, bottom = box
    width = image.width
    step = max(1, int(math.sqrt((right - left) * (bottom - top) / 40_000)))
    counts: Counter = Counter()
    with memoryview(image.data) as raw, raw.cast(visual_image.PIXEL_CODE) as pixels:
        for y in range(top, bottom, step):
            counts.update(pixels[y * width + left : y * width + right : step])
    total = sum(counts.values())
    if not total:
        return None
    background, _n = counts.most_common(1)[0]
    background_rgb = visual_image.pixel_rgb(background)
    floor = max(2, total * FOREGROUND_MIN_SHARE)
    best: tuple[float, int] | None = None
    for value, n in counts.items():
        if value == background or n < floor:
            continue
        ratio = visual_image.contrast_ratio(visual_image.pixel_rgb(value), background_rgb)
        if best is None or ratio > best[0]:
            best = (ratio, value)
    if best is None:
        return None
    return best[0], visual_image.pixel_rgb(best[1]), background_rgb


def _contrast(image: Any, elements: Sequence[Any]) -> tuple[list[Finding], int]:
    findings: list[Finding] = []
    measured = 0
    for element in elements:
        if not (element.is_text or element.is_ui):
            continue
        measured_ratio = measure_contrast(image, element.box)
        if measured_ratio is None:
            continue
        ratio = measured_ratio[0]
        result = element_contrast(image, element.box)
        measured += 1
        if element.is_text:
            required = LARGE_TEXT_MIN if element.large else BODY_TEXT_MIN
            severity = "critical"
            kind = "large text" if element.large else "body text"
        else:
            required, severity, kind = UI_MIN, "major", "UI chrome"
        # Compare the unrounded ratio: 4.4999:1 rounds to 4.5 for display but fails 4.5:1.
        if ratio < required:
            findings.append(
                Finding(
                    "wcag_contrast",
                    severity,
                    f"{kind} {element.id!r} has {result['contrast_exact']}:1 contrast; WCAG 2.1 "
                    f"needs {required}:1",
                    {
                        "element": element.id,
                        "role": element.role,
                        "box": list(element.box),
                        "required": required,
                        **result,
                    },
                )
            )
    return findings, measured


def _misalignment(layout: Any) -> list[Finding]:
    pairs: list[dict] = []
    for axis, clusters in (("x", layout.x_edges), ("y", layout.y_edges)):
        for index, first in enumerate(clusters):
            for second in clusters[index + 1 :]:
                offset = second.center - first.center
                if offset > MISALIGN_MAX:
                    break
                if offset < MISALIGN_MIN:
                    continue
                overlap = (first.mask & second.mask).bit_count()
                if overlap > MISALIGN_MAX_OVERLAP * min(first.hits, second.hits):
                    continue
                pairs.append(
                    {
                        "axis": axis,
                        "positions_px": [
                            round(first.center * layout.scale, 1),
                            round(second.center * layout.scale, 1),
                        ],
                        "offset_px": round(offset * layout.scale, 1),
                    }
                )
    if not pairs:
        return []
    return [
        Finding(
            "panel_misalignment",
            "major",
            f"{len(pairs)} pair(s) of panel edges miss alignment by a few pixels",
            {"pairs": pairs[:10]},
        )
    ]


def _canvas(canvas: dict, reference: float | None, floor: float) -> list[Finding]:
    ratio = canvas["ratio"]
    if reference:
        limit = CANVAS_RELATIVE_FLOOR * reference
        if ratio < limit:
            return [
                Finding(
                    "collapsed_focal_canvas",
                    "critical",
                    f"the primary canvas covers {ratio:.0%} of the screen against "
                    f"{reference:.0%} in the reference",
                    {
                        "ratio": ratio,
                        "reference_ratio": reference,
                        "floor": round(limit, 4),
                        **canvas,
                    },
                )
            ]
        return []
    if ratio < floor:
        return [
            Finding(
                "collapsed_focal_canvas",
                "critical",
                f"the primary canvas covers only {ratio:.0%} of the screen",
                {"ratio": ratio, "floor": floor, **canvas},
            )
        ]
    return []


def _text_wall(ratio: float, reference: float | None) -> list[Finding]:
    over_absolute = ratio >= TEXT_WALL_MAX
    over_reference = (
        reference is not None and ratio >= reference + TEXT_WALL_RELATIVE and ratio >= 0.25
    )
    if not (over_absolute or over_reference):
        return []
    evidence = {"ratio": round(ratio, 4), "max": TEXT_WALL_MAX}
    if reference is not None:
        evidence["reference_ratio"] = reference
    return [
        Finding(
            "excessive_text_wall",
            "major",
            f"text covers {ratio:.0%} of the screen",
            evidence,
        )
    ]


def _token_shift(shares: dict[str, float], reference: dict[str, float]) -> list[Finding]:
    moved = [
        {
            "token": name,
            "reference_share": round(value, 4),
            "candidate_share": round(shares.get(name, 0.0), 4),
        }
        for name, value in reference.items()
        if abs(shares.get(name, 0.0) - value) >= TOKEN_SHARE_SHIFT
    ]
    if not moved:
        return []
    return [
        Finding(
            "token_share_shift",
            "major",
            f"{len(moved)} design token(s) cover a very different share than in the reference",
            {"tokens": moved},
        )
    ]


def _region_drift(
    elements: Sequence[Any], reference: Sequence[dict], width: int, height: int
) -> list[Finding]:
    candidate = {element.id: element for element in elements}
    moved = []
    for region in reference:
        element = candidate.get(region.get("id"))
        if element is None or not isinstance(region.get("box"), list):
            continue
        box = design_twin.normalized_box(element.box, width, height)
        shift = max(abs(a - b) for a, b in zip(box, region["box"]))
        if shift >= REGION_SHIFT:
            moved.append(
                {
                    "id": element.id,
                    "reference_box": region["box"],
                    "candidate_box": box,
                    "max_shift": round(shift, 4),
                }
            )
    if not moved:
        return []
    return [
        Finding(
            "region_proportion_drift",
            "major",
            f"{len(moved)} named region(s) moved or resized against the reference",
            {"regions": moved},
        )
    ]


# --- score and report ------------------------------------------------------------------------


def score(findings: Iterable[Finding]) -> tuple[float, bool]:
    """Return the 0 to 5 score and whether the critical cap applied."""
    findings = list(findings)
    value = max(0.0, MAX_SCORE - sum(PENALTY[f.severity] for f in findings))
    capped = any(f.severity == "critical" for f in findings)
    if capped:
        value = min(value, CRITICAL_CAP)
    return round(value, 2), capped


def verdict(findings: Iterable[Finding], value: float, *, gate: float = DEFAULT_GATE) -> str:
    blocking = any(f.severity in ("critical", "major") for f in findings)
    return "fail" if blocking or value < gate else "pass"


def evaluate(
    image: Any,
    *,
    palette: Any = None,
    twin: dict | None = None,
    elements: Sequence[Any] = (),
    gate: float = DEFAULT_GATE,
    min_canvas_ratio: float = CANVAS_ABSOLUTE_FLOOR,
    capture_isolation: str = "unverified: no capture metadata",
) -> dict:
    """Run every hygiene check on ``image`` and return the report as a JSON-ready dict."""
    if palette is None and twin is not None:
        palette = design_twin.palette_from_twin(twin)
    summary = twin["summary"] if twin is not None else {}
    layout = design_twin.analyze_layout(image, palette)
    checks: dict[str, str] = {}
    findings: list[Finding] = []

    if palette is not None:
        findings += _drift(layout)
        checks["palette"] = "ran"
    else:
        checks["palette"] = "skipped: no token palette or design twin"

    contrast, measured = _contrast(image, elements)
    findings += contrast
    checks["contrast"] = (
        f"ran on {measured} element(s)" if measured else "skipped: no text or UI bounds supplied"
    )

    findings += _misalignment(layout)
    checks["alignment"] = "ran"

    token = summary.get("primary_canvas_token") if palette is not None else None
    if token is not None and token not in {t.name for t in palette.tokens}:
        token = None
    canvas = design_twin.primary_canvas(layout, elements, token)
    findings += _canvas(canvas, summary.get("primary_canvas_ratio"), min_canvas_ratio)
    checks["focal_canvas"] = "ran"

    findings += _text_wall(layout.text_wall_ratio, summary.get("text_wall_ratio"))
    checks["text_wall"] = "ran"

    if twin is not None:
        reference_shares = summary.get("token_shares") or {}
        if palette is not None and reference_shares:
            findings += _token_shift(layout.token_shares, reference_shares)
        findings += _region_drift(elements, summary.get("regions") or [], image.width, image.height)
        checks["twin"] = "ran"
    else:
        checks["twin"] = "skipped: no design twin"

    value, capped = score(findings)
    outcome = verdict(findings, value, gate=gate)
    return {
        "schema": HYGIENE_SCHEMA,
        "verdict": outcome,
        "exit_code": 0 if outcome == "pass" else 1,
        "score": value,
        "max_score": MAX_SCORE,
        "score_cap_applied": capped,
        "critical_cap": CRITICAL_CAP,
        "gate": gate,
        "capture_isolation": capture_isolation,
        "candidate": {"width": image.width, "height": image.height},
        "checks": checks,
        "findings": [f.to_json() for f in findings],
        "metrics": {
            "analysis_scale": layout.scale,
            "primary_canvas_ratio": canvas["ratio"],
            "primary_canvas_source": canvas["source"],
            "text_wall_ratio": round(layout.text_wall_ratio, 4),
            "off_palette_area_share": round(layout.off_palette_area_share, 4),
            "token_shares": {k: round(v, 4) for k, v in layout.token_shares.items()},
            "panel_edges": {"x": len(layout.x_edges), "y": len(layout.y_edges)},
        },
    }


def degraded_report(reason: str, *, capture_isolation: str = "not checked") -> dict:
    """The report for exit 2: never a pass, and never shaped like one."""
    return {
        "schema": HYGIENE_SCHEMA,
        "verdict": "degraded",
        "exit_code": 2,
        "reason": reason,
        "capture_isolation": capture_isolation,
        "findings": [],
    }
