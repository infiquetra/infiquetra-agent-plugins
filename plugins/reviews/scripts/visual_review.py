#!/usr/bin/env python3
"""Visual review command line: Design Twin indexing, pixel hygiene and contact sheets (issue 381).

Subcommands:

``index-ref``
    Build ``design-twin.json`` from reference PNGs (or an HTML mockup screenshotted with the
    optional playwright CLI) and a token palette JSON, optionally with DOM or AccessKit bounds.
``hygiene``
    Run the deterministic hygiene checks on a candidate screenshot and print the JSON report.
``contact-sheet``
    Write a ``Reference | Candidate | Annotated`` PNG, the annotated panel carrying outlined
    boxes and outer 0 to 10 rulers.

Exit codes are closed: 0 is a pass, 1 is hygiene findings or a score below the gate, and 2 is a
missing, corrupt or unsupported input, or a capture the isolated-capture guard refused. Exit 2 is
never a pass. Nothing here needs credentials or the network, and only the standard library is
imported.

The subcommand table, :data:`SUBCOMMANDS`, is the extension point: a later subcommand is one more
:class:`Subcommand` entry with its own ``configure`` and ``run``.
"""

from __future__ import annotations

import argparse
import json
import math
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
  0  pass
  1  hygiene findings, or a score below the gate
  2  missing, corrupt or unsupported input, or a capture that is not isolated (never a pass)

Only the Python standard library is used; no credentials or network access are needed."""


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
)


def build_parser(subcommands: Sequence[Subcommand] = SUBCOMMANDS) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="visual_review.py",
        description="Standard-library visual review: Design Twin, pixel hygiene, contact sheets.",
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
