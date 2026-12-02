#!/usr/bin/env python3
"""Visual review command line: Design Twin, pixel hygiene, System-1 rubric (issues 381 and 383).

Subcommands:

``index-ref``
    Build ``design-twin.json`` from reference PNGs (or an HTML mockup screenshotted with the
    optional playwright CLI) and a token palette JSON, optionally with DOM or AccessKit bounds.
``hygiene``
    Run the deterministic hygiene checks on a candidate screenshot and print the JSON report.
``contact-sheet``
    Write a ``Reference | Candidate | Annotated`` PNG, the annotated panel carrying outlined
    boxes and outer 0 to 10 rulers.
``evaluate``
    Score a candidate against its reference: deterministic hygiene plus the System-1 rubric in
    ``references/visual-rubric.json``. Call 1 sends ``[Reference, Candidate]`` with the noul and
    score questions. Call 2 sends the candidate alone with the boxes questions, because Liquid
    accepts exactly one image with a box question; each returned box is cut out, zoomed and
    asked about once more. Writes ``.reviews/visual/<view>/{visual-run.json,report.md,
    contact-sheet.png}`` and appends a ``visual_verdict`` to ``visual-verdicts.jsonl``.
``compare``
    Ask which of two versions is better in both orders, ``(Before, After)`` and
    ``(After, Before)``. PROMOTE only when After wins, or ties with a hygiene gain, in both.
``override``
    Record an operator's pass or fail against a ``verdict_hash`` already in the ledger.

Exit codes are closed: 0 is a pass (or PROMOTE, or a recorded override), 1 is findings, a score
below the gate, or REVERT, and 2 is a missing, corrupt or unsupported input, a capture the
isolated-capture guard refused, missing credentials, or a provider failure. Exit 2 is never a
pass. ``evaluate`` and ``compare`` need ``LIQUID_API_KEY`` (or ``TYPESAFE_API_KEY`` with
``--provider typesafe``); ``evaluate --offline-hygiene-only`` and every other subcommand need no
credentials and no network. Only the standard library is imported: the System-1 client and the
verdict ledger are the Fleet Core copies bundled under ``runtime/_bundled``.

The subcommand table, :data:`SUBCOMMANDS`, is the extension point: a later subcommand is one more
:class:`Subcommand` entry with its own ``configure`` and ``run``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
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
visual_hygiene = _load_sibling("visual_hygiene")
VisualInputError = visual_image.VisualInputError

EXIT_PASS = 0
EXIT_FINDINGS = 1
EXIT_DEGRADED = 2

EPILOG = """exit codes:
  0  pass; for compare, PROMOTE; for override, recorded
  1  hygiene or rubric findings, a score below the gate; for compare, REVERT
  2  missing, corrupt or unsupported input, a capture that is not isolated, missing
     credentials, or a provider failure (never a pass)

evaluate and compare read LIQUID_API_KEY (or TYPESAFE_API_KEY with --provider typesafe)
from the environment and never print it. evaluate --offline-hygiene-only and the other
subcommands need no credentials or network access. Only the Python standard library is used."""


@dataclass(frozen=True)
class Subcommand:
    name: str
    help: str
    configure: Callable[[argparse.ArgumentParser], None]
    run: Callable[[argparse.Namespace], int]


def _emit(payload: dict, out: Path | None = None) -> None:
    text = json.dumps(payload, indent=2, sort_keys=True)
    if out is not None:
        try:
            out.write_text(text + "\n", encoding="utf-8")
        except OSError as exc:
            raise VisualInputError(f"cannot write {out}: {exc.strerror or exc}") from None
    print(text)


def _viewport(text: str) -> tuple[int, int]:
    try:
        width, height = (int(part) for part in text.lower().split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"viewport must look like 1440x900, not {text!r}"
        ) from None
    if width <= 0 or height <= 0:
        raise argparse.ArgumentTypeError("viewport sides must be positive")
    return width, height


def _isolation_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--require-isolated-capture",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="refuse (exit 2) captures whose metadata shows a full desktop or host windows "
        "(default: on)",
    )


# --- index-ref -------------------------------------------------------------------------------


def _configure_index(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--reference",
        action="append",
        type=Path,
        default=[],
        metavar="PNG",
        help="reference mockup PNG (repeatable)",
    )
    parser.add_argument(
        "--html",
        type=Path,
        metavar="FILE",
        help="HTML mockup to screenshot with the optional playwright CLI",
    )
    parser.add_argument(
        "--fallback-png",
        type=Path,
        metavar="PNG",
        help="static PNG to index when the --html capture is unavailable",
    )
    parser.add_argument(
        "--viewport",
        type=_viewport,
        default=(1440, 900),
        help="viewport for --html, as WIDTHxHEIGHT (default 1440x900)",
    )
    parser.add_argument(
        "--tokens", type=Path, required=True, metavar="JSON", help="design token palette JSON"
    )
    parser.add_argument(
        "--bounds",
        action="append",
        type=Path,
        default=[],
        metavar="JSON",
        help="DOM or AccessKit bounding boxes: one for every reference, or one "
        "for all (repeatable)",
    )
    parser.add_argument(
        "--out", type=Path, required=True, metavar="JSON", help="where to write design-twin.json"
    )


def _run_index(args: argparse.Namespace) -> int:
    palette = design_twin.load_palette(args.tokens)
    sources: list[tuple[str, bytes, dict]] = []
    for path in args.reference:
        try:
            blob = path.read_bytes()
        except FileNotFoundError:
            raise VisualInputError(f"reference image not found: {path}") from None
        except OSError as exc:
            raise VisualInputError(f"cannot read {path}: {exc.strerror or exc}") from None
        sources.append((path.name, blob, {"method": "png"}))
    if args.html is not None:
        try:
            blob = design_twin.capture_html(args.html, args.viewport)
            capture = {
                "method": "playwright",
                "source": args.html.name,
                "viewport": f"{args.viewport[0]}x{args.viewport[1]}",
            }
            sources.append((args.html.name, blob, capture))
        except VisualInputError as exc:
            if args.fallback_png is None:
                raise VisualInputError(
                    f"cannot capture {args.html.name}: {exc}; pass --fallback-png to index a "
                    "static PNG instead"
                ) from None
            try:
                blob = args.fallback_png.read_bytes()
            except OSError as read_exc:
                raise VisualInputError(
                    f"cannot read fallback PNG {args.fallback_png}: {read_exc.strerror or read_exc}"
                ) from None
            capture = {"method": "static-fallback", "source": args.html.name, "reason": str(exc)}
            sources.append((args.fallback_png.name, blob, capture))
    if not sources:
        raise VisualInputError("index-ref needs --reference or --html")
    if len(args.bounds) not in (0, 1, len(sources)):
        raise VisualInputError(
            f"pass one --bounds for all references or one per reference ({len(sources)})"
        )
    references = []
    for index, (name, blob, capture) in enumerate(sources):
        try:
            image = visual_image.decode_png(blob)
        except VisualInputError as exc:
            raise VisualInputError(f"{name}: {exc}") from None
        elements = []
        if args.bounds:
            bounds = args.bounds[index if len(args.bounds) > 1 else 0]
            elements = design_twin.load_bounds(bounds, image.width, image.height)
        references.append(
            design_twin.index_reference(
                image,
                name=name,
                sha256=design_twin.sha256_file(blob),
                palette=palette,
                elements=elements,
                capture=capture,
            )
        )
    twin = design_twin.build_twin(references, palette)
    try:
        args.out.write_text(json.dumps(twin, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        raise VisualInputError(f"cannot write {args.out}: {exc.strerror or exc}") from None
    _emit({"out": str(args.out), "references": len(references), "summary": twin["summary"]})
    return EXIT_PASS


# --- hygiene ---------------------------------------------------------------------------------


def _configure_hygiene(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--candidate", type=Path, required=True, metavar="PNG", help="candidate screenshot PNG"
    )
    parser.add_argument(
        "--tokens",
        type=Path,
        metavar="JSON",
        help="design token palette JSON (default: the twin's palette)",
    )
    parser.add_argument(
        "--twin", type=Path, metavar="JSON", help="design-twin.json to compare proportions against"
    )
    parser.add_argument(
        "--bounds",
        type=Path,
        metavar="JSON",
        help="DOM or AccessKit bounding boxes for contrast and regions",
    )
    parser.add_argument(
        "--capture-meta",
        type=Path,
        metavar="JSON",
        help="capture metadata (default: <candidate>.capture.json if present)",
    )
    parser.add_argument(
        "--gate",
        type=float,
        default=visual_hygiene.DEFAULT_GATE,
        help=f"lowest passing score out of 5 (default {visual_hygiene.DEFAULT_GATE})",
    )
    parser.add_argument(
        "--min-canvas-ratio",
        type=float,
        default=visual_hygiene.CANVAS_ABSOLUTE_FLOOR,
        help="primary canvas floor when no twin is given (default "
        f"{visual_hygiene.CANVAS_ABSOLUTE_FLOOR})",
    )
    parser.add_argument("--out", type=Path, metavar="JSON", help="also write the report here")
    _isolation_flag(parser)


def _run_hygiene(args: argparse.Namespace) -> int:
    isolation = "not checked"
    try:
        image = visual_image.read_png(args.candidate)
        isolation = "violated"
        isolation = visual_hygiene.guard_capture(
            image,
            args.candidate,
            explicit=args.capture_meta,
            required=args.require_isolated_capture,
        )
        palette = design_twin.load_palette(args.tokens) if args.tokens else None
        twin = design_twin.load_twin(args.twin) if args.twin else None
        elements = (
            design_twin.load_bounds(args.bounds, image.width, image.height) if args.bounds else []
        )
        report = visual_hygiene.evaluate(
            image,
            palette=palette,
            twin=twin,
            elements=elements,
            gate=args.gate,
            min_canvas_ratio=args.min_canvas_ratio,
            capture_isolation=isolation,
        )
    except VisualInputError as exc:
        if isolation == "violated" and not isinstance(exc, visual_hygiene.CaptureIsolationError):
            isolation = "not checked"
        print(f"visual_review hygiene: {exc}", file=sys.stderr)
        _emit(visual_hygiene.degraded_report(str(exc), capture_isolation=isolation), args.out)
        return EXIT_DEGRADED
    report["candidate"]["file"] = args.candidate.name
    _emit(report, args.out)
    return report["exit_code"]


# --- contact-sheet ---------------------------------------------------------------------------


def load_boxes(path: Path, width: int, height: int) -> tuple[list[tuple[int, int, int, int]], int]:
    """Read boxes as fractions (the System-1 box shape) or pixels; return pixel boxes and skips."""
    data = design_twin.read_json(path, "boxes file")
    units, items = "fraction", data
    if isinstance(data, dict):
        units, items = data.get("units", "fraction"), data.get("boxes")
    if units not in ("fraction", "px") or not isinstance(items, list):
        raise VisualInputError(
            f"boxes file {path} must be a list, or an object with units fraction|px and boxes"
        )
    boxes: list[tuple[int, int, int, int]] = []
    skipped = 0
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise VisualInputError(f"boxes file {path}: box {index} is not an object")
        spec = item.get("box") if "box" in item else item
        if spec is None:
            skipped += 1
            continue
        try:
            left, top, right, bottom = (
                float(spec[key]) for key in ("left", "top", "right", "bottom")
            )
        except (KeyError, TypeError, ValueError):
            raise VisualInputError(
                f"boxes file {path}: box {index} needs numeric left, top, right and bottom"
            ) from None
        if not all(math.isfinite(v) for v in (left, top, right, bottom)):
            raise VisualInputError(f"boxes file {path}: box {index} has a non-finite edge")
        if units == "fraction":
            if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
                raise VisualInputError(f"boxes file {path}: box {index} is not inside 0..1")
            left, right = left * width, right * width
            top, bottom = top * height, bottom * height
        boxes.append((round(left), round(top), round(right), round(bottom)))
    return boxes, skipped


def _configure_sheet(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reference", type=Path, required=True, metavar="PNG")
    parser.add_argument("--candidate", type=Path, required=True, metavar="PNG")
    parser.add_argument(
        "--boxes", type=Path, metavar="JSON", help="boxes to outline on the annotated panel"
    )
    parser.add_argument(
        "--capture-meta",
        type=Path,
        metavar="JSON",
        help="candidate capture metadata (default: its .capture.json sidecar)",
    )
    parser.add_argument(
        "--out", type=Path, required=True, metavar="PNG", help="where to write the contact sheet"
    )
    _isolation_flag(parser)


def _run_sheet(args: argparse.Namespace) -> int:
    reference = visual_image.read_png(args.reference)
    candidate = visual_image.read_png(args.candidate)
    statuses = {
        "reference": visual_hygiene.guard_capture(
            reference, args.reference, required=args.require_isolated_capture
        ),
        "candidate": visual_hygiene.guard_capture(
            candidate,
            args.candidate,
            explicit=args.capture_meta,
            required=args.require_isolated_capture,
        ),
    }
    boxes, skipped = (
        load_boxes(args.boxes, candidate.width, candidate.height) if args.boxes else ([], 0)
    )
    sheet, layout = visual_image.contact_sheet(reference, candidate, boxes=boxes)
    visual_image.write_png(args.out, sheet)
    _emit(
        {
            "out": str(args.out),
            "width": sheet.width,
            "height": sheet.height,
            "skipped_boxes": skipped,
            "capture_isolation": statuses,
            **layout,
        }
    )
    return EXIT_PASS


# --- System-1 rubric: shared pieces --------------------------------------------------------------

RUN_SCHEMA = "infiquetra.reviews.visual-run/v1"
COMPARE_SCHEMA = "infiquetra.reviews.visual-compare/v1"
RUBRIC_SCHEMA = "infiquetra.reviews.visual-rubric/v1"
DEFAULT_RUBRIC = Path(__file__).resolve().parents[1] / "references" / "visual-rubric.json"
DEFAULT_OUT_ROOT = Path(".reviews") / "visual"
MODE_SYSTEM1 = "system1"
MODE_OFFLINE = "offline_hygiene_only"
SEVERITY_RANK = {"minor": 0, "major": 1, "critical": 2}
# Every check name visual_hygiene.py reports. A rubric cap naming anything else would silently
# never fire, so the loader refuses it; a test keeps this set equal to the checks in that file.
HYGIENE_CHECKS = frozenset(
    {
        "collapsed_focal_canvas",
        "excessive_text_wall",
        "off_palette_drift",
        "panel_misalignment",
        "region_proportion_drift",
        "token_share_shift",
        "wcag_contrast",
    }
)
PROVIDER_NAMES = ("liquid", "typesafe")
VIEW_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
PAIR_TYPES = frozenset({"noul", "score"})
LOCATE_TYPES = frozenset({"boxes"})
# Keys the rubric file carries for this script only; they never go on the wire.
WIRE_KEYS = ("type", "instructions", "criteria", "max", "multiple")
DOWNSAMPLE_STEPS = (1, 2, 3, 4)
MAX_CROP_RATIO = 4

# Injection seam: tests replace it with a fake opener so no test reaches the network. ``None``
# means the System-1 client's own HTTPS opener.
URLOPEN: Callable[..., Any] | None = None


class Degraded(Exception):
    """The run cannot produce an honest verdict. The command exits 2 with status ``degraded``."""


def _fleet(name: str) -> Any:
    """Load a Fleet Core module from this package's build-time bundle, on first use only."""
    return _load_sibling("bundled_fleet").load(name)


def _client() -> Any:
    return _fleet("systemone_client")


def _ledger() -> Any:
    return _fleet("visual_verdict_log")


def _number(value: Any, where: str, *, low: float = 0.0, high: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise VisualInputError(f"rubric {where} must be a number")
    if value < low or (high is not None and value > high):
        bound = f"from {low:g} to {high:g}" if high is not None else f"at least {low:g}"
        raise VisualInputError(f"rubric {where} must be {bound}, not {value!r}")
    return float(value)


def _section(data: Any, key: str, where: str = "rubric") -> dict:
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, dict):
        raise VisualInputError(f"{where} needs an object {key!r}")
    return value


def _check_questions(questions: dict, where: str, allowed: frozenset[str]) -> None:
    if not questions:
        raise VisualInputError(f"rubric {where} has no questions")
    for key, question in questions.items():
        if not isinstance(question, dict):
            raise VisualInputError(f"rubric {where}.{key} must be an object")
        kind = question.get("type")
        if kind not in allowed:
            raise VisualInputError(
                f"rubric {where}.{key} has type {kind!r}; expected {', '.join(sorted(allowed))}"
            )
        if not isinstance(question.get("instructions"), str) or not question["instructions"]:
            raise VisualInputError(f"rubric {where}.{key} needs instructions")
        if kind == "score":
            _number(question.get("weight"), f"{where}.{key}.weight")
            criteria = question.get("criteria")
            if not isinstance(criteria, list) or len(criteria) < 2:
                raise VisualInputError(f"rubric {where}.{key} needs a list of 2 or more criteria")
        if kind in LOCATE_TYPES and not isinstance(question.get("label"), str):
            raise VisualInputError(f"rubric {where}.{key} needs a label naming the defect")


def load_rubric(path: Path) -> dict:
    """Read and check the rubric. Every threshold, weight and question comes from this file."""
    data = design_twin.read_json(path, "rubric")
    if not isinstance(data, dict) or data.get("schema") != RUBRIC_SCHEMA:
        raise VisualInputError(f"rubric {path} is not a {RUBRIC_SCHEMA} document")
    thresholds = _section(data, "thresholds")
    top = _number(thresholds.get("max_score"), "thresholds.max_score", low=1.0)
    _number(thresholds.get("pass_floor"), "thresholds.pass_floor", high=top)
    for key in ("noul_defect_fail", "box_found_min", "zoom_confirm_fail"):
        _number(thresholds.get(key), f"thresholds.{key}", high=1.0)
    weights = _section(data, "composite_weights")
    if (
        _number(weights.get("system1"), "composite_weights.system1")
        + _number(weights.get("hygiene"), "composite_weights.hygiene")
        <= 0
    ):
        raise VisualInputError("rubric composite_weights must not both be zero")
    cap = _section(data, "hygiene_cap")
    _number(cap.get("score"), "hygiene_cap.score", high=top)
    checks = cap.get("checks")
    if not isinstance(checks, dict) or not all(v in SEVERITY_RANK for v in checks.values()):
        raise VisualInputError("rubric hygiene_cap.checks must map check names to a severity")
    unknown = sorted(set(checks) - HYGIENE_CHECKS)
    if unknown:
        raise VisualInputError(
            f"rubric hygiene_cap.checks names unknown hygiene checks {unknown}; "
            f"known checks are {sorted(HYGIENE_CHECKS)}"
        )
    zoom = _section(data, "zoom")
    crops = zoom.get("max_crops")
    if isinstance(crops, bool) or not isinstance(crops, int) or not 0 <= crops <= 8:
        raise VisualInputError("rubric zoom.max_crops must be a whole number from 0 to 8")
    _number(zoom.get("padding"), "zoom.padding", high=1.0)
    _number(zoom.get("min_side"), "zoom.min_side", low=1.0)
    _number(zoom.get("max_side"), "zoom.max_side", low=float(zoom["min_side"]))
    question = zoom.get("question")
    if not isinstance(question, str) or "{label}" not in question:
        raise VisualInputError("rubric zoom.question must be text containing {label}")
    try:
        question.format(label="probe")
    except (KeyError, IndexError, ValueError):
        raise VisualInputError(
            "rubric zoom.question may use only the {label} placeholder; write other braces as "
            "{{ and }}"
        ) from None
    state = _section(data, "state")
    for key in ("pair", "candidate", "zoom", "compare"):
        if not isinstance(state.get(key), str):
            raise VisualInputError(f"rubric state.{key} must be text")
    questions = _section(data, "questions")
    _check_questions(_section(questions, "pair", "rubric questions"), "questions.pair", PAIR_TYPES)
    _check_questions(
        _section(questions, "candidate", "rubric questions"), "questions.candidate", LOCATE_TYPES
    )
    compare = _section(questions, "compare", "rubric questions")
    _check_questions(compare, "questions.compare", frozenset({"choice"}))
    for key, question in compare.items():
        criteria = question.get("criteria")
        if not isinstance(criteria, dict) or set(criteria) != {"candidate_a", "candidate_b", "tie"}:
            raise VisualInputError(
                f"rubric questions.compare.{key} criteria must be exactly "
                "candidate_a, candidate_b and tie"
            )
        if not all(isinstance(text, str) and text.strip() for text in criteria.values()):
            raise VisualInputError(f"rubric questions.compare.{key} needs text for each choice")
    provider = _section(data, "provider")
    if provider.get("default") not in PROVIDER_NAMES:
        raise VisualInputError("rubric provider.default must be liquid or typesafe")
    models = provider.get("models", {})
    if not isinstance(models, dict) or not all(
        name in PROVIDER_NAMES and (model is None or (isinstance(model, str) and model.strip()))
        for name, model in models.items()
    ):
        raise VisualInputError(
            "rubric provider.models must map liquid or typesafe to a model name or null"
        )
    data["_sha256"] = design_twin.sha256_file(path.read_bytes())
    data["_file"] = path.name
    return data


def _wire(questions: dict) -> dict:
    return {
        key: {name: question[name] for name in WIRE_KEYS if name in question}
        for key, question in questions.items()
    }


def _view(name: str) -> str:
    if not VIEW_NAME.fullmatch(name):
        raise VisualInputError(
            f"view name {name!r} must be 1 to 64 letters, digits, '.', '_' or '-', "
            "starting with a letter or digit"
        )
    return name


def _read_image(path: Path, role: str) -> tuple[Any, bytes]:
    try:
        blob = path.read_bytes()
    except FileNotFoundError:
        raise VisualInputError(f"{role} image not found: {path}") from None
    except OSError as exc:
        raise VisualInputError(f"cannot read {path}: {exc.strerror or exc}") from None
    try:
        return visual_image.decode_png(blob), blob
    except VisualInputError as exc:
        raise VisualInputError(f"{role} {path.name}: {exc}") from None


def _write_text(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise VisualInputError(f"cannot write {path}: {exc.strerror or exc}") from None


def _packet(root: Path, view: str) -> Path:
    packet = root / view
    try:
        packet.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise VisualInputError(f"cannot create {packet}: {exc.strerror or exc}") from None
    return packet


def _hygiene_cap(report: dict, rubric: dict) -> list[str]:
    """The findings that trigger the rubric's deterministic cap, as ``check (severity)``."""
    checks = rubric["hygiene_cap"]["checks"]
    hits = []
    for finding in report.get("findings", []):
        floor = checks.get(finding.get("check"))
        if floor is not None and SEVERITY_RANK[finding["severity"]] >= SEVERITY_RANK[floor]:
            hits.append(f"{finding['check']} ({finding['severity']})")
    return hits


def _provider_and_model(args: argparse.Namespace, rubric: dict) -> tuple[str, str | None]:
    provider = args.provider or rubric["provider"]["default"]
    model = args.model or (rubric["provider"].get("models") or {}).get(provider)
    return provider, model


def _require_key(provider: str) -> None:
    """Refuse to start without a key. Only whether it is set is read here, never its value."""
    client = _client()
    name = client.LIQUID_KEY_ENV if provider == client.PROVIDER_LIQUID else client.TYPESAFE_KEY_ENV
    if not os.environ.get(name, "").strip():
        raise Degraded(
            f"{name} is not set, so the System-1 rubric cannot run; this is not a pass. Set it, "
            "or pass --offline-hygiene-only to evaluate with deterministic hygiene alone"
        )


def _fit_images(
    state: str,
    questions: dict,
    images: Sequence[tuple[Any, bytes]],
    *,
    provider: str,
    model: str | None,
    allow_typesafe: bool,
) -> tuple[list[bytes], int]:
    """Return image bytes the provider accepts, downsampling by a whole factor when needed.

    The client's own pre-flight (``build_request``) is the judge, so the limits live in one
    place. Nothing leaves the machine here.
    """
    client = _client()
    last: Exception | None = None
    for factor in DOWNSAMPLE_STEPS:
        if factor == 1:
            blobs = [blob for _image, blob in images]
        else:
            blobs = [
                visual_image.encode_png(visual_image.downsample(image, factor))
                for image, _blob in images
            ]
        try:
            client.build_request(
                state,
                questions,
                provider=provider,
                images=blobs,
                model=model,
                allow_typesafe_retained_images=allow_typesafe,
            )
        except client.ImageBudgetExceededError as exc:
            last = exc
            continue
        return blobs, factor
    raise Degraded(f"the images exceed the {provider} limits even at 1/{factor} size: {last}")


def _ask(
    state: str,
    questions: dict,
    images: Sequence[tuple[Any, bytes]],
    *,
    args: argparse.Namespace,
    provider: str,
    model: str | None,
    cache_dir: Path | None,
) -> tuple[Any, int]:
    allow = bool(getattr(args, "allow_typesafe_images", False))
    wire = _wire(questions)
    blobs, factor = _fit_images(
        state, wire, images, provider=provider, model=model, allow_typesafe=allow
    )
    result = _client().ask(
        state,
        wire,
        provider=provider,
        images=blobs,
        model=model,
        allow_typesafe_retained_images=allow,
        urlopen=URLOPEN,
        cache_dir=cache_dir,
    )
    return result, factor


def _call_record(name: str, roles: Sequence[str], result: Any, factor: int) -> dict:
    return {
        "name": name,
        "images": [
            {**info.to_dict(), "role": role} for role, info in zip(roles, result.budget.images)
        ],
        "downsample_factor": factor,
        "questions": sorted(result.answers),
        "requested_model": result.requested_model,
        "resolved_model": result.resolved_model,
        "attempts": result.attempts,
        "transport": result.transport,
        "latency_ms": result.latency_ms,
        "usage": dict(result.usage),
        "cache_write_error": result.cache_write_error,
    }


def _ledger_dir(args: argparse.Namespace) -> Path | None:
    return args.ledger_dir


def _cache_dir(args: argparse.Namespace) -> Path | None:
    if args.no_cache:
        return None
    return args.ledger_dir if args.ledger_dir is not None else _ledger().log_dir()


def _system1_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--rubric",
        type=Path,
        default=DEFAULT_RUBRIC,
        metavar="JSON",
        help="visual rubric (default: the package's references/visual-rubric.json)",
    )
    parser.add_argument(
        "--provider",
        choices=("liquid", "typesafe"),
        help="System-1 provider (default: the rubric's provider.default)",
    )
    parser.add_argument(
        "--model", help="model alias (default: the rubric's model for the provider)"
    )
    parser.add_argument(
        "--allow-typesafe-images",
        action="store_true",
        help="with --provider typesafe, send images (TypeSafe requires its images header)",
    )
    parser.add_argument(
        "--out-root",
        type=Path,
        default=DEFAULT_OUT_ROOT,
        metavar="DIR",
        help="packet root; the packet is <out-root>/<view>/ (default .reviews/visual)",
    )
    parser.add_argument(
        "--ledger-dir",
        type=Path,
        metavar="DIR",
        help="directory holding visual-verdicts.jsonl (default: $INFIQUETRA_VISUAL_VERDICT_LOG_DIR "
        "or ~/.config/infiquetra/reviews)",
    )
    parser.add_argument(
        "--no-cache", action="store_true", help="do not read or write the System-1 answer cache"
    )


# --- evaluate --------------------------------------------------------------------------------


def _configure_evaluate(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--view", required=True, help="view name; the packet directory's name")
    parser.add_argument("--reference", type=Path, required=True, metavar="PNG")
    parser.add_argument("--candidate", type=Path, required=True, metavar="PNG")
    parser.add_argument("--twin", type=Path, metavar="JSON", help="design-twin.json")
    parser.add_argument("--tokens", type=Path, metavar="JSON", help="design token palette JSON")
    parser.add_argument(
        "--bounds", type=Path, metavar="JSON", help="candidate DOM or AccessKit bounding boxes"
    )
    parser.add_argument(
        "--capture-meta",
        type=Path,
        metavar="JSON",
        help="candidate capture metadata (default: its .capture.json sidecar)",
    )
    parser.add_argument(
        "--offline-hygiene-only",
        action="store_true",
        help="run deterministic hygiene alone, with no credentials or network "
        "(recorded as mode offline_hygiene_only)",
    )
    _system1_flags(parser)
    _isolation_flag(parser)


def _scaled(answer: Any, question: dict, top: float) -> float:
    levels = len(question["criteria"]) - 1
    return round(max(0.0, min(top, float(answer.value) / levels * top)), 4)


def _box_px(box: Any, width: int, height: int) -> tuple[int, int, int, int] | None:
    left, right = math.floor(box.left * width), math.ceil(box.right * width)
    top, bottom = math.floor(box.top * height), math.ceil(box.bottom * height)
    left, top = max(0, left), max(0, top)
    right, bottom = min(width, right), min(height, bottom)
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def _upscale(image: Any, factor: int) -> Any:
    """Nearest-neighbour enlargement by a whole factor: every pixel becomes a factor-square."""
    if factor <= 1:
        return image
    rows = []
    for y in range(image.height):
        line = image.row(y)
        wide = b"".join(line[x : x + 4] * factor for x in range(0, len(line), 4))
        rows.append(wide * factor)
    return visual_image.Image(
        image.width * factor, image.height * factor, bytearray(b"".join(rows))
    )


def _grow(low: int, high: int, size: int, limit: int) -> tuple[int, int]:
    """Widen ``low..high`` around its centre to ``size``, kept inside ``0..limit``."""
    size = min(size, limit)
    low = max(0, min((low + high - size) // 2, limit - size))
    return low, low + size


def _balanced(region: tuple[int, int, int, int], width: int, height: int):
    """Widen a thin region so neither side is more than ``MAX_CROP_RATIO`` times the other.

    A located sliver (one line of text across the screen) would otherwise make a crop the
    provider refuses on aspect ratio, and that refusal would degrade the whole run.
    """
    left, top, right, bottom = region
    if right - left > MAX_CROP_RATIO * (bottom - top):
        top, bottom = _grow(top, bottom, math.ceil((right - left) / MAX_CROP_RATIO), height)
    elif bottom - top > MAX_CROP_RATIO * (right - left):
        left, right = _grow(left, right, math.ceil((bottom - top) / MAX_CROP_RATIO), width)
    return left, top, right, bottom


def zoom_crop(image: Any, box: tuple[int, int, int, int], zoom: dict) -> tuple[Any, dict]:
    """Cut ``box`` with padding, then enlarge it so its short side reaches ``zoom.min_side``."""
    left, top, right, bottom = box
    pad_x = max(4, round((right - left) * zoom["padding"]))
    pad_y = max(4, round((bottom - top) * zoom["padding"]))
    region = _balanced(
        (
            max(0, left - pad_x),
            max(0, top - pad_y),
            min(image.width, right + pad_x),
            min(image.height, bottom + pad_y),
        ),
        image.width,
        image.height,
    )
    cut = visual_image.crop(image, region)
    factor = max(1, math.ceil(zoom["min_side"] / min(cut.width, cut.height)))
    while factor > 1 and max(cut.width, cut.height) * factor > zoom["max_side"]:
        factor -= 1
    shrink = 1
    if max(cut.width, cut.height) > zoom["max_side"]:
        shrink = math.ceil(max(cut.width, cut.height) / zoom["max_side"])
        cut = visual_image.downsample(cut, shrink)
    return _upscale(cut, factor), {"region_px": list(region), "zoom": factor, "shrink": shrink}


def _localize(
    candidate: tuple[Any, bytes],
    rubric: dict,
    packet: Path,
    *,
    args: argparse.Namespace,
    provider: str,
    model: str | None,
    cache_dir: Path | None,
) -> tuple[list[dict], list[dict], dict]:
    """Call 2 (candidate alone, boxes questions), then one zoomed follow-up per box, bounded."""
    questions = rubric["questions"]["candidate"]
    image = candidate[0]
    result, factor = _ask(
        rubric["state"]["candidate"],
        questions,
        [candidate],
        args=args,
        provider=provider,
        model=model,
        cache_dir=cache_dir,
    )
    calls = [_call_record("candidate_boxes", ["candidate"], result, factor)]
    answers = {key: answer.to_dict() for key, answer in result.answers.items()}
    floor = rubric["thresholds"]["box_found_min"]
    found: list[dict] = []
    for key, answer in result.answers.items():
        for index, box in enumerate(answer.value):
            if box.found is not None and box.found < floor:
                continue
            pixels = _box_px(box, image.width, image.height)
            if pixels is None:
                continue
            found.append(
                {
                    "question": key,
                    "label": questions[key]["label"],
                    "index": index,
                    "box": box.to_dict(),
                    "box_px": list(pixels),
                    "found": box.found,
                }
            )
    found.sort(key=lambda item: (-(item["found"] or 0.0), item["question"], item["index"]))
    zoom = rubric["zoom"]
    crops_dir = packet / "crops"
    try:
        crops_dir.mkdir(exist_ok=True)
    except OSError as exc:
        raise VisualInputError(f"cannot prepare {crops_dir}: {exc.strerror or exc}") from None
    for rank, item in enumerate(found):
        if rank >= zoom["max_crops"]:
            item["zoom"] = {
                "status": f"not inspected: over the zoom.max_crops of {zoom['max_crops']}"
            }
            continue
        crop, geometry = zoom_crop(image, tuple(item["box_px"]), zoom)
        name = f"{item['question']}-{item['index']}.png"
        blob = visual_image.encode_png(crop)
        try:
            (crops_dir / name).write_bytes(blob)
        except OSError as exc:
            raise VisualInputError(
                f"cannot write {crops_dir / name}: {exc.strerror or exc}"
            ) from None
        key = "defect_visible"
        follow, crop_factor = _ask(
            rubric["state"]["zoom"],
            {key: {"type": "noul", "instructions": zoom["question"].format(label=item["label"])}},
            [(crop, blob)],
            args=args,
            provider=provider,
            model=model,
            cache_dir=cache_dir,
        )
        probability = float(follow.answers[key].value)
        calls.append(
            _call_record(f"zoom:{item['question']}:{item['index']}", ["crop"], follow, crop_factor)
        )
        answers[f"zoom.{item['question']}.{item['index']}"] = follow.answers[key].to_dict()
        item["zoom"] = {
            "status": "inspected",
            "file": f"crops/{name}",
            "sha256": design_twin.sha256_file(blob),
            "defect_probability": round(probability, 4),
            "confirmed": probability >= rubric["thresholds"]["zoom_confirm_fail"],
            **geometry,
        }
    return found, calls, answers


def _scorecard(result: Any, rubric: dict) -> tuple[list[dict], list[dict], float]:
    questions = rubric["questions"]["pair"]
    top = rubric["thresholds"]["max_score"]
    noul_floor = rubric["thresholds"]["noul_defect_fail"]
    defects, scores = [], []
    total = weight_sum = 0.0
    for key, question in questions.items():
        answer = result.answers[key]
        if question["type"] == "noul":
            probability = round(float(answer.value), 4)
            defects.append(
                {
                    "question": key,
                    "probability": probability,
                    "hard_fail": probability >= noul_floor,
                }
            )
        else:
            value = _scaled(answer, question, top)
            weight = float(question["weight"])
            total += value * weight
            weight_sum += weight
            scores.append(
                {
                    "question": key,
                    "level": round(float(answer.value), 4),
                    "score": value,
                    "weight": weight,
                    "confidence": answer.confidence,
                }
            )
    system1 = round(total / weight_sum, 4) if weight_sum else 0.0
    return defects, scores, system1


def _composite(system1: float | None, hygiene: float, rubric: dict, capped: bool) -> float:
    weights = rubric["composite_weights"]
    if system1 is None:
        value = hygiene
    else:
        value = (weights["system1"] * system1 + weights["hygiene"] * hygiene) / (
            weights["system1"] + weights["hygiene"]
        )
    if capped:
        value = min(value, rubric["hygiene_cap"]["score"])
    return round(value, 4)


def _input_record(path: Path, blob: bytes, image: Any) -> dict:
    return {
        "file": path.name,
        "sha256": design_twin.sha256_file(blob),
        "width": image.width,
        "height": image.height,
    }


def _report_md(run: dict) -> str:
    lines = [f"# Visual review: {run['view']}", ""]
    lines.append(f"- Status: **{run['status']}** (exit {run['exit_code']})")
    lines.append(f"- Mode: `{run['mode']}`")
    if run.get("reason"):
        lines.append(f"- Reason: {run['reason']}")
    scores = run.get("scores") or {}
    if scores:
        lines.append(
            f"- Composite: {scores.get('composite')} / {scores.get('max_score')} "
            f"(pass floor {scores.get('pass_floor')})"
        )
        lines.append(f"- System-1 score: {scores.get('system1')}")
        lines.append(f"- Hygiene score: {scores.get('hygiene')}")
        if scores.get("hygiene_cap_applied"):
            lines.append(
                f"- Hygiene cap of {scores.get('hygiene_cap')} applied: "
                + ", ".join(scores.get("hygiene_cap_reasons", []))
            )
    system1 = run.get("system1") or {}
    if system1.get("defects"):
        lines += [
            "",
            "## Defect questions",
            "",
            "| Question | Probability | Hard fail |",
            "|---|---|---|",
        ]
        for item in system1["defects"]:
            lines.append(f"| {item['question']} | {item['probability']} | {item['hard_fail']} |")
    if system1.get("scores"):
        lines += ["", "## Score questions", "", "| Question | Score | Weight |", "|---|---|---|"]
        for item in system1["scores"]:
            lines.append(f"| {item['question']} | {item['score']} | {item['weight']} |")
    if system1.get("localizations") is not None:
        lines += ["", "## Located regions", ""]
        if not system1["localizations"]:
            lines.append("None found.")
        for item in system1["localizations"]:
            zoom = item.get("zoom", {})
            detail = zoom.get("status", "")
            if zoom.get("status") == "inspected":
                detail = (
                    f"zoom defect probability {zoom['defect_probability']}, "
                    f"confirmed {zoom['confirmed']}, crop `{zoom['file']}`"
                )
            lines.append(f"- {item['label']} at {item['box_px']} (found {item['found']}): {detail}")
    elif system1.get("localization_status"):
        lines += ["", "## Located regions", "", system1["localization_status"]]
    hygiene = run.get("hygiene") or {}
    if hygiene.get("findings"):
        lines += ["", "## Hygiene findings", ""]
        for finding in hygiene["findings"]:
            lines.append(f"- {finding['severity']} `{finding['check']}`: {finding['message']}")
    if run.get("failures"):
        lines += ["", "## Why it failed", ""] + [f"- {item}" for item in run["failures"]]
    lines += ["", "## Files", "", "- `visual-run.json`", "- `contact-sheet.png`"]
    if run.get("verdict_hash"):
        lines += ["", f"Ledger verdict hash: `{run['verdict_hash']}`"]
    return "\n".join(lines) + "\n"


def _write_packet(packet: Path, run: dict, sheet_inputs: tuple[Any, Any] | None, boxes) -> None:
    if sheet_inputs is not None:
        try:
            sheet, _layout = visual_image.contact_sheet(*sheet_inputs, boxes=boxes)
            visual_image.write_png(packet / "contact-sheet.png", sheet)
            run["files"]["contact_sheet"] = "contact-sheet.png"
        except VisualInputError as exc:
            run["files"]["contact_sheet"] = f"not written: {exc}"
    if run["files"].get("contact_sheet") != "contact-sheet.png":
        # Never leave an earlier run's sheet beside this run's record.
        (packet / "contact-sheet.png").unlink(missing_ok=True)
    _write_text(packet / "visual-run.json", json.dumps(run, indent=2, sort_keys=True) + "\n")
    _write_text(packet / "report.md", _report_md(run))


def _record_verdict(
    run: dict,
    *,
    decision_id: str,
    images: Sequence[tuple[str, Any]],
    questions: dict,
    answers: dict,
    model: tuple[str, str],
    args: argparse.Namespace,
) -> None:
    """Append the run's ``visual_verdict``: digests and answers only, never image bytes."""
    ledger = _ledger()
    try:
        record = ledger.record_visual_verdict(
            decision_id=decision_id,
            images=[ledger.describe_image(info, role=role) for role, info in images],
            questions=questions,
            answers=answers,
            provider=run["system1"]["provider"],
            requested_model=model[0],
            resolved_model=model[1],
            verdict=run["status"],
            rationale="; ".join(run.get("failures", [])) or "met the rubric",
            directory=_ledger_dir(args),
        )
    except (ledger.VisualLogError, OSError) as exc:
        # An unrecorded verdict cannot be overridden or audited later, so the run is not done.
        run["ledger"] = {"status": "not written"}
        raise Degraded(f"the verdict was not recorded in the ledger: {exc}") from None
    run["verdict_hash"] = record["verdict_hash"]
    run["ledger"] = {"status": "written", "file": ledger.VERDICT_FILENAME}


def _clear_crops(packet: Path) -> None:
    """Remove the zoomed crops an earlier run wrote, whatever mode this run turns out to be."""
    try:
        for stale in (packet / "crops").glob("*.png"):
            stale.unlink()
    except OSError as exc:
        raise VisualInputError(f"cannot clear {packet / 'crops'}: {exc.strerror or exc}") from None


def _operational(exc: BaseException) -> bool:
    """True for failures that leave a run unjudged: the client's, the ledger's, the disk's."""
    return isinstance(exc, (OSError, RuntimeError)) or _is_client_error(exc)


def _degrade(run: dict, exc: BaseException) -> None:
    """Mark ``run`` degraded. Scores already computed are dropped so nothing reads as a pass."""
    reason = str(exc) or type(exc).__name__
    if isinstance(exc, OSError) and not isinstance(exc, VisualInputError):
        reason = f"{exc.strerror or exc}" + (f": {exc.filename}" if exc.filename else "")
    run["status"], run["exit_code"], run["reason"] = "degraded", EXIT_DEGRADED, reason
    for key in ("scores", "failures", "decision", "reasons", "verdict_hash", "verdict_hashes"):
        run.pop(key, None)
    if getattr(exc, "status_code", None) is not None:
        run["provider_status"] = exc.status_code


def _run_evaluate(args: argparse.Namespace) -> int:
    view = _view(args.view)
    packet = _packet(args.out_root, view)
    _clear_crops(packet)
    mode = MODE_OFFLINE if args.offline_hygiene_only else MODE_SYSTEM1
    run: dict = {
        "schema": RUN_SCHEMA,
        "view": view,
        "mode": mode,
        "status": "degraded",
        "exit_code": EXIT_DEGRADED,
        "files": {"run": "visual-run.json", "report": "report.md"},
    }
    sheet_inputs = None
    boxes: list[tuple[int, int, int, int]] = []
    try:
        rubric = load_rubric(args.rubric)
        run["rubric"] = {
            "file": rubric["_file"],
            "sha256": rubric["_sha256"],
            "version": rubric.get("version"),
        }
        reference, reference_blob = _read_image(args.reference, "reference")
        candidate, candidate_blob = _read_image(args.candidate, "candidate")
        sheet_inputs = (reference, candidate)
        run["inputs"] = {
            "reference": _input_record(args.reference, reference_blob, reference),
            "candidate": _input_record(args.candidate, candidate_blob, candidate),
        }
        isolation = {
            "reference": visual_hygiene.guard_capture(
                reference, args.reference, required=args.require_isolated_capture
            ),
            "candidate": visual_hygiene.guard_capture(
                candidate,
                args.candidate,
                explicit=args.capture_meta,
                required=args.require_isolated_capture,
            ),
        }
        run["capture_isolation"] = isolation
        palette = design_twin.load_palette(args.tokens) if args.tokens else None
        twin = design_twin.load_twin(args.twin) if args.twin else None
        elements = (
            design_twin.load_bounds(args.bounds, candidate.width, candidate.height)
            if args.bounds
            else []
        )
        thresholds = rubric["thresholds"]
        hygiene = visual_hygiene.evaluate(
            candidate,
            palette=palette,
            twin=twin,
            elements=elements,
            gate=thresholds["pass_floor"],
            capture_isolation=isolation["candidate"],
        )
        hygiene["candidate"]["file"] = args.candidate.name
        run["hygiene"] = hygiene
        cap_reasons = _hygiene_cap(hygiene, rubric)
        failures: list[str] = []
        system1_score: float | None = None
        if mode == MODE_SYSTEM1:
            provider, model = _provider_and_model(args, rubric)
            _require_key(provider)
            cache_dir = _cache_dir(args)
            pair, pair_factor = _ask(
                rubric["state"]["pair"],
                rubric["questions"]["pair"],
                [(reference, reference_blob), (candidate, candidate_blob)],
                args=args,
                provider=provider,
                model=model,
                cache_dir=cache_dir,
            )
            defects, scores, system1_score = _scorecard(pair, rubric)
            answers = {key: answer.to_dict() for key, answer in pair.answers.items()}
            calls = [_call_record("pair_scorecard", ["reference", "candidate"], pair, pair_factor)]
            questions = {
                "pair": _wire(rubric["questions"]["pair"]),
                "candidate": _wire(rubric["questions"]["candidate"]),
                "zoom": rubric["zoom"]["question"],
            }
            section: dict = {
                "provider": provider,
                "requested_model": pair.requested_model,
                "resolved_model": pair.resolved_model,
                "defects": defects,
                "scores": scores,
                "score": system1_score,
            }
            client = _client()
            if provider == client.PROVIDER_TYPESAFE:
                section["localization_status"] = (
                    "skipped: TypeSafe has no boxes question type, so call 2 was not sent"
                )
            else:
                found, located_calls, located_answers = _localize(
                    (candidate, candidate_blob),
                    rubric,
                    packet,
                    args=args,
                    provider=provider,
                    model=model,
                    cache_dir=cache_dir,
                )
                calls += located_calls
                answers.update(located_answers)
                section["localizations"] = found
                boxes = [tuple(item["box_px"]) for item in found]
                for item in found:
                    if item.get("zoom", {}).get("confirmed"):
                        failures.append(
                            f"zoomed inspection confirmed {item['label']} at {item['box_px']}"
                        )
            section["calls"] = calls
            run["system1"] = section
            for item in defects:
                if item["hard_fail"]:
                    failures.append(
                        f"defect question {item['question']} answered {item['probability']} "
                        f"(hard fail at {thresholds['noul_defect_fail']})"
                    )
        composite = _composite(system1_score, hygiene["score"], rubric, bool(cap_reasons))
        if composite < thresholds["pass_floor"]:
            failures.insert(
                0, f"composite {composite} is below the pass floor of {thresholds['pass_floor']}"
            )
        if mode == MODE_OFFLINE and hygiene["verdict"] != "pass":
            failures.append("deterministic hygiene failed")
        run["scores"] = {
            "composite": composite,
            "system1": system1_score,
            "hygiene": hygiene["score"],
            "max_score": thresholds["max_score"],
            "pass_floor": thresholds["pass_floor"],
            "hygiene_cap": rubric["hygiene_cap"]["score"],
            "hygiene_cap_applied": bool(cap_reasons),
            "hygiene_cap_reasons": cap_reasons,
        }
        run["failures"] = failures
        run["status"] = "fail" if failures else "pass"
        run["exit_code"] = EXIT_FINDINGS if failures else EXIT_PASS
        if mode == MODE_SYSTEM1:
            images = [("reference", pair.budget.images[0]), ("candidate", pair.budget.images[1])]
            _record_verdict(
                run,
                decision_id=f"visual-review:evaluate:{view}",
                images=images,
                questions=questions,
                answers=answers,
                model=(pair.requested_model, pair.resolved_model),
                args=args,
            )
        else:
            run["ledger"] = {"status": "skipped: offline_hygiene_only has no System-1 answers"}
    except (Degraded, VisualInputError) as exc:
        _degrade(run, exc)
    except Exception as exc:  # noqa: BLE001 - client, ledger and disk failures are degraded
        if not _operational(exc):
            raise
        _degrade(run, exc)
    _write_packet(packet, run, sheet_inputs, boxes)
    if run["status"] == "degraded":
        print(f"visual_review evaluate: degraded: {run['reason']}", file=sys.stderr)
    _emit(
        {
            "packet": str(packet),
            "status": run["status"],
            "mode": mode,
            "exit_code": run["exit_code"],
            "scores": run.get("scores"),
            "verdict_hash": run.get("verdict_hash"),
            "reason": run.get("reason"),
        }
    )
    return run["exit_code"]


def _is_client_error(exc: BaseException) -> bool:
    """True for the System-1 client's errors, whose messages it has already scrubbed."""
    return isinstance(exc, _client().SystemOneError)


# --- compare ---------------------------------------------------------------------------------

ORDERS = (("before", "after"), ("after", "before"))


def _configure_compare(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--view", required=True, help="view name; the packet directory's name")
    parser.add_argument("--before", type=Path, required=True, metavar="PNG")
    parser.add_argument("--after", type=Path, required=True, metavar="PNG")
    parser.add_argument(
        "--reference", type=Path, metavar="PNG", help="design reference, sent first in both orders"
    )
    parser.add_argument("--twin", type=Path, metavar="JSON", help="design-twin.json for hygiene")
    parser.add_argument("--tokens", type=Path, metavar="JSON", help="token palette for hygiene")
    _system1_flags(parser)
    _isolation_flag(parser)


def _winner(answer: Any, order: tuple[str, str]) -> str:
    return {"candidate_a": order[0], "candidate_b": order[1], "tie": "tie"}[answer.value]


def decide(orders: Sequence[dict], hygiene_gain: bool, hygiene_regressed: bool) -> tuple[str, list]:
    """The Select-Best rule. PROMOTE only when After wins, or ties with a hygiene gain, in BOTH.

    A version that wins only in one slot position (first both times, or second both times) is
    the position bias PerceptUI measured, not a preference, so it reverts.
    """
    reasons: list[str] = []
    slots = [item["slot"] for item in orders]
    winners = [item["winner"] for item in orders]
    if hygiene_regressed:
        reasons.append("hygiene_regressed: After triggers the hygiene cap and Before does not")
    if slots[0] == slots[1] and slots[0] != "tie":
        reasons.append(f"position_bias: the {slots[0]} slot won in both orders")
    elif winners == ["before", "before"]:
        reasons.append("regressed: Before won in both orders")
    for item in orders:
        if item["winner"] == "tie" and not hygiene_gain:
            reasons.append(f"tie without a hygiene gain in order {item['order']}")
    if not reasons and not all(w == "after" or (w == "tie" and hygiene_gain) for w in winners):
        reasons.append("After did not win in both orders")
    return ("REVERT" if reasons else "PROMOTE"), reasons


def _run_compare(args: argparse.Namespace) -> int:
    view = _view(args.view)
    packet = _packet(args.out_root, view)
    run: dict = {"schema": COMPARE_SCHEMA, "view": view, "status": "degraded", "exit_code": 2}
    try:
        rubric = load_rubric(args.rubric)
        run["rubric"] = {
            "file": rubric["_file"],
            "sha256": rubric["_sha256"],
            "version": rubric.get("version"),
        }
        before = _read_image(args.before, "before")
        after = _read_image(args.after, "after")
        reference = _read_image(args.reference, "reference") if args.reference else None
        run["inputs"] = {
            "before": _input_record(args.before, before[1], before[0]),
            "after": _input_record(args.after, after[1], after[0]),
        }
        if reference is not None:
            run["inputs"]["reference"] = _input_record(args.reference, reference[1], reference[0])
        sources = {"before": (args.before, before), "after": (args.after, after)}
        if reference is not None:
            sources["reference"] = (args.reference, reference)
        run["capture_isolation"] = {
            name: visual_hygiene.guard_capture(image, path, required=args.require_isolated_capture)
            for name, (path, (image, _blob)) in sources.items()
        }
        palette = design_twin.load_palette(args.tokens) if args.tokens else None
        twin = design_twin.load_twin(args.twin) if args.twin else None
        hygiene = {}
        for name, (image, _blob) in (("before", before), ("after", after)):
            report = visual_hygiene.evaluate(image, palette=palette, twin=twin)
            hygiene[name] = {
                "score": report["score"],
                "verdict": report["verdict"],
                "cap_reasons": _hygiene_cap(report, rubric),
            }
        gain = hygiene["after"]["score"] > hygiene["before"]["score"]
        regressed = bool(hygiene["after"]["cap_reasons"]) and not hygiene["before"]["cap_reasons"]
        run["hygiene"] = {**hygiene, "gain": gain, "regressed": regressed}
        provider, model = _provider_and_model(args, rubric)
        _require_key(provider)
        cache_dir = _cache_dir(args)
        image_a, image_b = (2, 3) if reference is not None else (1, 2)
        note = "Image 1 is the design reference. " if reference is not None else ""
        note += f"Candidate A is Image {image_a}. Candidate B is Image {image_b}."
        state = rubric["state"]["compare"].replace("{reference_note}", note)
        questions = rubric["questions"]["compare"]
        for question in questions.values():
            criteria = question["criteria"]
            for slot, image_number in (("candidate_a", image_a), ("candidate_b", image_b)):
                criteria[slot] = f"{criteria[slot]} (Image {image_number})"
        key = next(iter(questions))
        sides = {"before": before, "after": after}
        orders, recorded = [], []
        for order in ORDERS:
            images = ([reference] if reference is not None else []) + [sides[o] for o in order]
            roles = (["reference"] if reference is not None else []) + list(order)
            result, factor = _ask(
                state,
                questions,
                images,
                args=args,
                provider=provider,
                model=model,
                cache_dir=cache_dir,
            )
            answer = result.answers[key]
            orders.append(
                {
                    "order": "/".join(order),
                    "slot": answer.value,
                    "winner": _winner(answer, order),
                    "probabilities": dict(answer.probabilities),
                    "call": _call_record("compare:" + "/".join(order), roles, result, factor),
                }
            )
            recorded.append((order, roles, result))
        decision, reasons = decide(orders, gain, regressed)
        run.update(
            {
                "provider": provider,
                "orders": orders,
                "decision": decision,
                "reasons": reasons,
                "status": decision.lower(),
                "exit_code": EXIT_PASS if decision == "PROMOTE" else EXIT_FINDINGS,
            }
        )
        hashes = []
        for order, roles, result in recorded:
            probe = {
                "system1": {"provider": provider},
                "status": decision.lower(),
                "failures": reasons,
            }
            _record_verdict(
                probe,
                decision_id=f"visual-review:compare:{view}:{'/'.join(order)}",
                images=list(zip(roles, result.budget.images)),
                questions=_wire(questions),
                answers={k: a.to_dict() for k, a in result.answers.items()},
                model=(result.requested_model, result.resolved_model),
                args=args,
            )
            hashes.append(probe.get("verdict_hash"))
        run["verdict_hashes"] = hashes
    except (Degraded, VisualInputError) as exc:
        _degrade(run, exc)
    except Exception as exc:  # noqa: BLE001 - client, ledger and disk failures are degraded
        if not _operational(exc):
            raise
        _degrade(run, exc)
    _write_text(packet / "compare-run.json", json.dumps(run, indent=2, sort_keys=True) + "\n")
    if run["status"] == "degraded":
        print(f"visual_review compare: degraded: {run['reason']}", file=sys.stderr)
    _emit(
        {
            "packet": str(packet),
            "decision": run.get("decision"),
            "status": run["status"],
            "exit_code": run["exit_code"],
            "reasons": run.get("reasons"),
            "reason": run.get("reason"),
        }
    )
    return run["exit_code"]


# --- override --------------------------------------------------------------------------------


def _configure_override(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--verdict-hash", required=True, help="the verdict_hash of a visual_verdict in the ledger"
    )
    parser.add_argument("--verdict", required=True, choices=("pass", "fail"))
    parser.add_argument("--rationale", required=True, help="why the operator disagrees or agrees")
    parser.add_argument(
        "--ledger-dir",
        type=Path,
        metavar="DIR",
        help="directory holding visual-verdicts.jsonl (default as for evaluate)",
    )


def _run_override(args: argparse.Namespace) -> int:
    ledger = _ledger()
    if not args.rationale.strip():
        raise VisualInputError("an override needs a rationale")
    try:
        records, _skipped = ledger.read_visual_verdicts(args.ledger_dir)
        prior = [
            r
            for r in records
            if r.get("kind") == ledger.KIND_VERDICT and r.get("verdict_hash") == args.verdict_hash
        ]
        if not prior:
            raise VisualInputError(
                f"no visual_verdict with hash {args.verdict_hash[:16]}... is in the ledger"
            )
        record = ledger.record_visual_override(
            verdict_hash=args.verdict_hash,
            chosen={"verdict": args.verdict, "system1_verdict": prior[-1].get("verdict")},
            rationale=args.rationale,
            directory=args.ledger_dir,
        )
    except (ledger.VisualLogError, OSError) as exc:
        raise VisualInputError(f"the override was not recorded: {exc}") from None
    _emit({"recorded": record})
    return EXIT_PASS


SUBCOMMANDS: tuple[Subcommand, ...] = (
    Subcommand(
        "index-ref",
        "build design-twin.json from reference mockups and a token palette",
        _configure_index,
        _run_index,
    ),
    Subcommand(
        "hygiene",
        "run deterministic palette, contrast, alignment and canvas checks on a candidate",
        _configure_hygiene,
        _run_hygiene,
    ),
    Subcommand(
        "contact-sheet",
        "write a Reference | Candidate | Annotated PNG with outer 0-10 rulers",
        _configure_sheet,
        _run_sheet,
    ),
    Subcommand(
        "evaluate",
        "score a candidate against its reference: hygiene plus the two-call System-1 rubric",
        _configure_evaluate,
        _run_evaluate,
    ),
    Subcommand(
        "compare",
        "position-swapped Before/After comparison: PROMOTE (0) or REVERT (1)",
        _configure_compare,
        _run_compare,
    ),
    Subcommand(
        "override",
        "record an operator pass or fail against a prior verdict_hash in the ledger",
        _configure_override,
        _run_override,
    ),
)


def build_parser(subcommands: Sequence[Subcommand] = SUBCOMMANDS) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="visual_review.py",
        description="Standard-library visual review: Design Twin, pixel hygiene, contact sheets, "
        "and the System-1 visual rubric.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", metavar="SUBCOMMAND")
    for command in subcommands:
        sub = commands.add_parser(
            command.name,
            help=command.help,
            description=command.help,
            epilog=EPILOG,
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        command.configure(sub)
        sub.set_defaults(run=command.run)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    run = getattr(args, "run", None)
    if run is None:
        parser.print_usage(sys.stderr)
        print("visual_review.py: choose a subcommand (see --help)", file=sys.stderr)
        return EXIT_DEGRADED
    try:
        return run(args)
    except VisualInputError as exc:
        print(f"visual_review {args.command}: {exc}", file=sys.stderr)
        return EXIT_DEGRADED


if __name__ == "__main__":
    sys.exit(main())
