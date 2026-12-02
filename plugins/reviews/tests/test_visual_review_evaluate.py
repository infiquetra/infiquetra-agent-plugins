"""Tests for visual_review.py evaluate, compare and override (issue 383).

Every System-1 answer comes from :class:`FakeSystemOne`, an injected opener that reads the real
request body the bundled client built and answers in the vendors' published shapes:

* noul, score, choice and boxes answers follow https://docs.liquid.ai/lfm/models/d1
  (retrieved 2026-11-29): ``{"type": "noul", "noul": p}``, ``{"type": "score", "score": level,
  "probabilities", "legend", "confidence"}``, ``{"type": "choice", "choice", "probabilities",
  "confidence"}`` and ``{"type": "boxes", "boxes": [{"box": {top, bottom, left, right},
  "found", "confidence"}], "count", "at_least", "presence"}``.
* The response envelope ``{"model", "answers", "usage"}`` is the same page's.

No test reaches the network: an autouse fixture makes every socket connection fail, and the key
is an inert sentinel that the tests check never reaches a packet, the ledger or the output.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import importlib.util
import json
import math
import os
import random
import re
import socket
import subprocess
import sys
import urllib.error
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PACKAGE = REPO_ROOT / "plugins" / "reviews"
SCRIPTS = PACKAGE / "scripts"
BUNDLED = PACKAGE / "runtime" / "_bundled"
CLI = SCRIPTS / "visual_review.py"
RUBRIC = PACKAGE / "references" / "visual-rubric.json"
SENTINEL_KEY = "SENTINEL-visual-review-do-not-leak-41d7"  # noqa: S105 - an inert test value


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
visual_review = _load("visual_review")

W, H = 480, 300
GROUND = (11, 15, 20, 255)
SURFACE = (20, 26, 34, 255)
ACCENT = (63, 185, 80, 255)
TEXT = (230, 237, 243, 255)
MUDDY = (58, 63, 71, 255)
PALETTE = {
    "tolerance": 0.03,
    "tokens": {
        "ground": {"value": "#0b0f14", "role": "ground"},
        "surface": {"value": "#141a22", "role": "surface"},
        "accent": {"value": "#3fb950", "role": "accent"},
        "text": {"value": "#e6edf3", "role": "text"},
    },
}


def _text(image, box, color, seed: int) -> None:
    rng = random.Random(seed)
    left, top, right, bottom = box
    for line in range(top, bottom - 9, 14):
        x = left
        while x < right - 3:
            stroke = rng.choice((1, 1, 2))
            vi.fill_rect(image, (x, line, x + stroke, line + 9), color)
            x += stroke + rng.choice((1, 2, 2, 3, 6))


def _screen(seed: int = 1, *, sidebar=SURFACE, chart_offset: int = 0):
    image = vi.new_image(W, H, GROUND)
    vi.fill_rect(image, (0, 0, 96, H), sidebar)
    vi.fill_rect(image, (96, 0, W, 24), SURFACE)
    _text(image, (12, 40, 84, H - 10), TEXT, seed)
    for x in range(120, W - 20):
        y = 170 + chart_offset + int(50 * math.sin(x / 40))
        vi.fill_rect(image, (x, y, x + 1, y + 2), ACCENT)
    return image


def _png(path: Path, image) -> Path:
    path.write_bytes(vi.encode_png(image, filter_type=vi.FILTER_PAETH))
    return path


def _sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


# --- the fake System-1 transport -----------------------------------------------------------------


class _Response:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def _score(level: float, levels: int) -> dict:
    top = round(level)
    probabilities = {str(n): (0.96 if n == top else 0.04 / (levels - 1)) for n in range(levels)}
    return {
        "type": "score",
        "score": level,
        "confidence": 0.96,
        "probabilities": probabilities,
        "legend": {str(n): f"level {n}" for n in range(levels)},
    }


def _boxes(items: list[tuple[tuple[float, float, float, float], float]]) -> dict:
    return {
        "type": "boxes",
        "boxes": [
            {
                "box": {"left": box[0], "top": box[1], "right": box[2], "bottom": box[3]},
                "found": found,
                "confidence": 0.6,
            }
            for box, found in items
        ],
        "count": len(items),
        "at_least": False,
        "presence": [found for _box, found in items],
    }


class FakeSystemOne:
    """An opener that answers from the request it receives. Records every request.

    ``noul`` maps a question key to its probability (default 0.05). ``level`` is every score
    question's expected level (default 5, the top of the rubric's six levels). ``boxes`` maps a
    boxes key to ``[((left, top, right, bottom), found), ...]``. ``zoom`` is the follow-up
    probability for every zoomed crop (default 0.1). ``choose`` picks the compare answer from the
    image names in order. ``fail`` is an exception to raise instead of answering.
    """

    def __init__(
        self,
        *,
        noul: dict[str, float] | None = None,
        level: float | dict[str, float] = 5.0,
        boxes: dict[str, list] | None = None,
        zoom: float | Callable[[int], float] = 0.1,
        choose: Callable[[list[str]], str] | None = None,
        names: dict[str, str] | None = None,
        fail: BaseException | None = None,
    ) -> None:
        self.noul = noul or {}
        self.level = level
        self.boxes = boxes or {}
        self.zoom = zoom
        self.choose = choose
        self.names = names or {}
        self.fail = fail
        self.requests: list[Any] = []
        self.zooms = 0

    def __call__(self, request: Any, timeout: float | None = None) -> _Response:
        self.requests.append(request)
        if self.fail is not None:
            raise self.fail
        body = json.loads(request.data)
        answers: dict[str, Any] = {}
        for key, question in body["questions"].items():
            kind = question["type"]
            if kind == "noul" and key == "defect_visible":
                value = self.zoom(self.zooms) if callable(self.zoom) else self.zoom
                self.zooms += 1
                answers[key] = {"type": "noul", "noul": value}
            elif kind == "noul":
                answers[key] = {"type": "noul", "noul": self.noul.get(key, 0.05)}
            elif kind == "score":
                level = self.level.get(key, 5.0) if isinstance(self.level, dict) else self.level
                answers[key] = _score(level, len(question["criteria"]))
            elif kind == "boxes":
                answers[key] = _boxes(self.boxes.get(key, []))
            elif kind == "choice":
                slot = self.choose(self.image_names(request)) if self.choose else "tie"
                answers[key] = {
                    "type": "choice",
                    "choice": slot,
                    "probabilities": {
                        name: (0.9 if name == slot else 0.05) for name in question["criteria"]
                    },
                    "confidence": 0.9,
                }
            else:  # pragma: no cover - the rubric asks nothing else
                raise AssertionError(kind)
        payload = {
            "model": body.get("model"),
            "answers": answers,
            "usage": {"input_tokens": 100, "output_tokens": 0},
        }
        return _Response(json.dumps(payload).encode("utf-8"))

    @staticmethod
    def body(request: Any) -> dict:
        return json.loads(request.data)

    def image_names(self, request: Any) -> list[str]:
        names = []
        for url in self.body(request).get("images", []):
            blob = base64.b64decode(url.split(",", 1)[1])
            names.append(self.names.get(_sha(blob), "?"))
        return names


# --- fixtures ------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any live connection attempt fails the test loudly."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("a test tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture()
def env(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    ledger = tmp_path / "ledger"
    monkeypatch.setenv("LIQUID_API_KEY", SENTINEL_KEY)
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setenv("INFIQUETRA_VISUAL_VERDICT_LOG_DIR", str(ledger))
    tokens = tmp_path / "tokens.json"
    tokens.write_text(json.dumps(PALETTE), encoding="utf-8")
    reference = _png(tmp_path / "reference.png", _screen(1))
    twin = tmp_path / "design-twin.json"
    code = visual_review.main(
        ["index-ref", "--reference", str(reference), "--tokens", str(tokens), "--out", str(twin)]
    )
    assert code == 0
    return {
        "root": tmp_path,
        "ledger": ledger,
        "tokens": tokens,
        "twin": twin,
        "reference": reference,
        "good": _png(tmp_path / "good.png", _screen(2)),
        "muddy": _png(tmp_path / "muddy.png", _screen(3, sidebar=MUDDY)),
        "out": tmp_path / "out",
    }


def _use(monkeypatch, fake: FakeSystemOne) -> FakeSystemOne:
    monkeypatch.setattr(visual_review, "URLOPEN", fake)
    return fake


def _evaluate(env, capsys, *extra: str, candidate: str = "good", view: str = "home") -> tuple:
    code = visual_review.main(
        [
            "evaluate",
            "--view",
            view,
            "--reference",
            str(env["reference"]),
            "--candidate",
            str(env[candidate]),
            "--twin",
            str(env["twin"]),
            "--out-root",
            str(env["out"]),
            "--ledger-dir",
            str(env["ledger"]),
            "--no-require-isolated-capture",
            *extra,
        ]
    )
    summary = json.loads(capsys.readouterr().out)
    packet = env["out"] / view
    run = json.loads((packet / "visual-run.json").read_text(encoding="utf-8"))
    assert summary["exit_code"] == run["exit_code"] == code
    return code, run, packet


def _ledger_lines(env) -> list[dict]:
    path = env["ledger"] / "visual-verdicts.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _assert_no_secret_or_bytes(*roots: Path) -> None:
    for root in roots:
        files = [root] if root.is_file() else [p for p in root.rglob("*") if p.is_file()]
        for path in files:
            blob = path.read_bytes()
            assert SENTINEL_KEY.encode() not in blob, f"the key leaked into {path}"
            if path.suffix in (".json", ".jsonl", ".md"):
                text = blob.decode("utf-8")
                assert "base64," not in text and "iVBORw0KGgo" not in text, f"image bytes in {path}"


RUBRIC_DATA = json.loads(RUBRIC.read_text(encoding="utf-8"))
PAIR_KEYS = set(RUBRIC_DATA["questions"]["pair"])
BOX_KEYS = set(RUBRIC_DATA["questions"]["candidate"])


# --- the rubric file -----------------------------------------------------------------------------


def test_default_rubric_has_sixteen_questions_and_the_documented_defaults() -> None:
    rubric = visual_review.load_rubric(RUBRIC)
    pair = rubric["questions"]["pair"]
    kinds = [q["type"] for q in pair.values()] + [
        q["type"] for q in rubric["questions"]["candidate"].values()
    ]
    assert len(kinds) == 16
    assert set(kinds) == {"noul", "score", "boxes"}
    assert rubric["thresholds"]["pass_floor"] == 3.8
    assert rubric["thresholds"]["max_score"] == 5.0
    assert rubric["thresholds"]["noul_defect_fail"] == 0.7
    assert rubric["hygiene_cap"]["score"] == 2.0
    assert rubric["provider"]["models"]["liquid"] == "d1.2-ultra"
    assert all(q["type"] in ("noul", "score") for q in pair.values())


# --- evaluate: the two calls, the packet, the ledger ---------------------------------------------


def test_evaluate_makes_a_pair_call_then_a_candidate_only_boxes_call(env, capsys, monkeypatch):
    fake = _use(monkeypatch, FakeSystemOne())
    code, run, packet = _evaluate(env, capsys)
    assert code == 0 and run["status"] == "pass" and run["mode"] == "system1"
    assert len(fake.requests) == 2, "no boxes were returned, so no zoom follow-ups"
    first, second = (fake.body(r) for r in fake.requests)
    assert len(first["images"]) == 2 and set(first["questions"]) == PAIR_KEYS
    assert len(second["images"]) == 1 and set(second["questions"]) == BOX_KEYS
    assert first["model"] == "d1.2-ultra"
    reference_blob = env["reference"].read_bytes()
    candidate_blob = env["good"].read_bytes()
    assert fake.image_names(fake.requests[0]) == ["?", "?"]
    sent = [base64.b64decode(u.split(",", 1)[1]) for u in first["images"]]
    assert sent == [reference_blob, candidate_blob], "call 1 is [Reference, Candidate]"
    assert base64.b64decode(second["images"][0].split(",", 1)[1]) == candidate_blob
    for question in (*first["questions"].values(), *second["questions"].values()):
        assert "weight" not in question and "label" not in question, "local keys stay local"
    for request in fake.requests:
        assert request.get_header("Authorization") == f"Bearer {SENTINEL_KEY}"

    assert {p.name for p in packet.iterdir()} >= {
        "visual-run.json",
        "report.md",
        "contact-sheet.png",
    }
    sheet = vi.read_png(packet / "contact-sheet.png")
    assert sheet.width > 3 * W
    assert run["scores"]["system1"] == 5.0
    assert run["scores"]["composite"] >= 3.8
    assert run["inputs"]["candidate"]["sha256"] == _sha(candidate_blob)
    assert [c["name"] for c in run["system1"]["calls"]] == ["pair_scorecard", "candidate_boxes"]

    (record,) = _ledger_lines(env)
    assert record["kind"] == "visual_verdict"
    assert record["verdict_hash"] == run["verdict_hash"]
    assert record["reference_sha256"] == _sha(reference_blob)
    assert record["candidate_sha256"] == _sha(candidate_blob)
    assert record["verdict"] == "pass"
    assert run["verdict_hash"] in (packet / "report.md").read_text(encoding="utf-8")
    _assert_no_secret_or_bytes(packet, env["ledger"])


def test_boxes_are_cut_out_zoomed_and_inspected_once_each(env, capsys, monkeypatch):
    boxes = {
        "sibling_defect_regions": [((0.05, 0.2, 0.15, 0.3), 1.0), ((0.05, 0.4, 0.15, 0.5), 0.9)],
        "clipped_text_regions": [((0.5, 0.5, 0.6, 0.55), 0.3)],  # under found 0.5: dropped
    }
    fake = _use(monkeypatch, FakeSystemOne(boxes=boxes, zoom=lambda n: 0.92 if n == 0 else 0.1))
    code, run, packet = _evaluate(env, capsys)
    assert len(fake.requests) == 4, "pair call, boxes call, then one zoom per kept box"
    for request in fake.requests[2:]:
        body = fake.body(request)
        assert len(body["images"]) == 1 and list(body["questions"]) == ["defect_visible"]
        assert "misaligned" in body["questions"]["defect_visible"]["instructions"]
    located = run["system1"]["localizations"]
    assert [item["found"] for item in located] == [1.0, 0.9]
    first = located[0]
    assert first["box_px"] == [24, 60, 72, 90]
    assert first["zoom"]["confirmed"] is True and located[1]["zoom"]["confirmed"] is False
    crop = vi.read_png(packet / first["zoom"]["file"])
    assert min(crop.width, crop.height) >= 280, "the crop is zoomed for the follow-up pass"
    assert first["zoom"]["sha256"] == _sha((packet / first["zoom"]["file"]).read_bytes())
    sent = base64.b64decode(fake.body(fake.requests[2])["images"][0].split(",", 1)[1])
    assert _sha(sent) == first["zoom"]["sha256"], "the zoomed crop is what was inspected"
    assert code == 1 and run["status"] == "fail", "a confirmed zoomed defect fails the view"
    assert any("zoomed inspection confirmed" in item for item in run["failures"])
    record = _ledger_lines(env)[-1]
    assert "zoom.sibling_defect_regions.0" in record["answers"]
    _assert_no_secret_or_bytes(packet, env["ledger"])


def test_zoom_follow_ups_are_bounded_by_the_rubric(env, capsys, monkeypatch):
    many = [((0.1 * n, 0.1, 0.1 * n + 0.05, 0.2), 1.0) for n in range(1, 7)]
    fake = _use(monkeypatch, FakeSystemOne(boxes={"overlap_regions": many}))
    _code, run, _packet = _evaluate(env, capsys)
    limit = RUBRIC_DATA["zoom"]["max_crops"]
    assert len(fake.requests) == 2 + limit
    statuses = [item["zoom"]["status"] for item in run["system1"]["localizations"]]
    assert statuses.count("inspected") == limit
    assert all(s.startswith("not inspected") for s in statuses[limit:])


def test_a_thin_located_region_is_widened_into_a_crop_the_provider_accepts(
    env, capsys, monkeypatch
):
    sliver = {"clipped_text_regions": [((0.0, 0.5, 1.0, 0.503), 1.0)]}
    fake = _use(monkeypatch, FakeSystemOne(boxes=sliver))
    code, run, packet = _evaluate(env, capsys)
    assert code == 0 and len(fake.requests) == 3
    (item,) = run["system1"]["localizations"]
    left, top, right, bottom = item["zoom"]["region_px"]
    assert (right - left) <= visual_review.MAX_CROP_RATIO * (bottom - top)
    crop = vi.read_png(packet / item["zoom"]["file"])
    assert max(crop.width, crop.height) <= 1568


def test_an_identical_rerun_is_answered_from_the_cache(env, capsys, monkeypatch):
    first = _use(monkeypatch, FakeSystemOne(noul={"text_clipped": 0.9}))
    code, run, _packet = _evaluate(env, capsys)
    assert code == 1 and len(first.requests) == 2
    again = _use(monkeypatch, FakeSystemOne())
    code, run, _packet = _evaluate(env, capsys)
    assert again.requests == [], "the same images and questions are not sent twice"
    assert code == 1, "the cached answers give the same verdict"
    assert {c["transport"] for c in run["system1"]["calls"]} == {"cache"}
    fresh = _use(monkeypatch, FakeSystemOne())
    code, _run, _packet = _evaluate(env, capsys, "--no-cache")
    assert code == 0 and len(fresh.requests) == 2


def test_a_rerun_leaves_no_stale_crops_or_contact_sheet(env, capsys, monkeypatch):
    _use(monkeypatch, FakeSystemOne(boxes={"overlap_regions": [((0.2, 0.2, 0.3, 0.3), 1.0)]}))
    _code, _run, packet = _evaluate(env, capsys)
    assert [p.name for p in (packet / "crops").iterdir()] == ["overlap_regions-0.png"]
    _use(monkeypatch, FakeSystemOne())
    _code, _run, packet = _evaluate(env, capsys, "--no-cache")
    assert list((packet / "crops").iterdir()) == [], "the earlier run's crop is gone"
    env["broken"] = env["root"] / "broken.png"
    env["broken"].write_bytes(b"not a png")
    code, run, packet = _evaluate(env, capsys, candidate="broken")
    assert code == 2 and run["status"] == "degraded"
    assert not (packet / "contact-sheet.png").exists(), "no sheet from an earlier run remains"


@pytest.mark.parametrize(("probability", "expected"), [(0.70, 1), (0.69, 0)])
def test_a_noul_defect_at_the_threshold_hard_fails(env, capsys, monkeypatch, probability, expected):
    _use(monkeypatch, FakeSystemOne(noul={"text_clipped": probability}))
    code, run, _packet = _evaluate(env, capsys)
    assert code == expected
    (item,) = [d for d in run["system1"]["defects"] if d["question"] == "text_clipped"]
    assert item["hard_fail"] is (expected == 1)


def test_a_critical_hygiene_finding_caps_the_composite_at_two(env, capsys, monkeypatch):
    _use(monkeypatch, FakeSystemOne())
    code, run, _packet = _evaluate(env, capsys, candidate="muddy")
    assert run["scores"]["system1"] == 5.0, "System-1 alone would pass this view"
    assert run["scores"]["hygiene_cap_applied"] is True
    assert any(r.startswith("off_palette_drift") for r in run["scores"]["hygiene_cap_reasons"])
    assert run["scores"]["composite"] == 2.0
    assert code == 1 and run["status"] == "fail"


def test_a_low_score_falls_under_the_pass_floor(env, capsys, monkeypatch):
    _use(monkeypatch, FakeSystemOne(level=2.0))
    code, run, _packet = _evaluate(env, capsys)
    assert run["scores"]["system1"] == 2.0
    assert run["scores"]["composite"] < 3.8
    assert code == 1 and "below the pass floor" in run["failures"][0]


def test_thresholds_are_calibrated_in_the_rubric_file_alone(env, capsys, monkeypatch, tmp_path):
    _use(monkeypatch, FakeSystemOne(level=4.0, noul={"broken_render": 0.8}))
    code, _run, _packet = _evaluate(env, capsys, view="default")
    assert code == 1, "0.8 is over the default 0.70 defect threshold"
    custom = json.loads(json.dumps(RUBRIC_DATA))
    custom["thresholds"]["noul_defect_fail"] = 0.95
    path = tmp_path / "custom-rubric.json"
    path.write_text(json.dumps(custom), encoding="utf-8")
    code, run, _packet = _evaluate(env, capsys, "--rubric", str(path), view="loose")
    assert code == 0 and run["rubric"]["file"] == "custom-rubric.json"
    custom["thresholds"]["pass_floor"] = 4.9
    path.write_text(json.dumps(custom), encoding="utf-8")
    code, run, _packet = _evaluate(env, capsys, "--rubric", str(path), view="strict")
    assert code == 1 and "below the pass floor of 4.9" in run["failures"][0]


@pytest.mark.parametrize(
    "breakage",
    [
        lambda r: r["thresholds"].update(pass_floor=7),
        lambda r: r["thresholds"].update(noul_defect_fail=1.5),
        lambda r: r["questions"]["pair"]["hierarchy"].pop("weight"),
        lambda r: r["questions"]["candidate"]["overlap_regions"].update(type="noul"),
        lambda r: r["questions"]["compare"]["better_version"].update(criteria={"a": "A"}),
        lambda r: r.update(schema="something-else"),
    ],
)
def test_a_malformed_rubric_is_degraded_and_sends_nothing(
    env, capsys, monkeypatch, tmp_path, breakage
):
    fake = _use(monkeypatch, FakeSystemOne())
    broken = json.loads(json.dumps(RUBRIC_DATA))
    breakage(broken)
    path = tmp_path / "broken.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    code, run, _packet = _evaluate(env, capsys, "--rubric", str(path))
    assert code == 2 and run["status"] == "degraded" and "rubric" in run["reason"]
    assert fake.requests == []


# --- degraded honesty ----------------------------------------------------------------------------


def test_missing_credentials_exit_2_and_never_pass(env, capsys, monkeypatch):
    fake = _use(monkeypatch, FakeSystemOne())
    monkeypatch.delenv("LIQUID_API_KEY")
    code, run, packet = _evaluate(env, capsys)
    assert code == 2 and run["status"] == "degraded" and run["mode"] == "system1"
    assert "LIQUID_API_KEY is not set" in run["reason"]
    assert "scores" not in run, "a degraded run carries no score that could read as a pass"
    assert fake.requests == []
    assert _ledger_lines(env) == []
    assert (packet / "report.md").read_text(encoding="utf-8").count("degraded") >= 1


def test_typesafe_without_its_key_is_degraded_too(env, capsys, monkeypatch):
    _use(monkeypatch, FakeSystemOne())
    code, run, _packet = _evaluate(env, capsys, "--provider", "typesafe")
    assert code == 2 and "TYPESAFE_API_KEY is not set" in run["reason"]


def test_offline_hygiene_only_runs_without_credentials(env, capsys, monkeypatch):
    fake = _use(monkeypatch, FakeSystemOne())
    monkeypatch.delenv("LIQUID_API_KEY")
    code, run, packet = _evaluate(env, capsys, "--offline-hygiene-only")
    assert code == 0 and run["mode"] == "offline_hygiene_only" and run["status"] == "pass"
    assert run["scores"]["system1"] is None
    assert run["scores"]["composite"] == run["scores"]["hygiene"]
    assert fake.requests == [] and _ledger_lines(env) == []
    assert run["ledger"]["status"].startswith("skipped")
    assert (packet / "contact-sheet.png").exists()
    code, run, _packet = _evaluate(env, capsys, "--offline-hygiene-only", candidate="muddy")
    assert code == 1 and run["scores"]["composite"] == 2.0


def test_offline_mode_fails_a_major_hygiene_finding_the_composite_would_pass(
    env, capsys, monkeypatch
):
    patched = _screen(4)
    vi.fill_rect(patched, (384, 236, W, H), MUDDY)  # about 4% off-palette: major, not critical
    env["patched"] = _png(env["root"] / "patched.png", patched)
    monkeypatch.delenv("LIQUID_API_KEY")
    code, run, _packet = _evaluate(env, capsys, "--offline-hygiene-only", candidate="patched")
    assert run["scores"]["hygiene_cap_applied"] is False
    assert run["scores"]["composite"] >= run["scores"]["pass_floor"]
    assert run["hygiene"]["verdict"] == "fail"
    assert code == 1 and "deterministic hygiene failed" in run["failures"]


def test_a_provider_failure_is_degraded_and_keeps_the_key_out(env, capsys, monkeypatch):
    error = urllib.error.HTTPError("https://example.invalid", 401, "no", None, None)
    _use(monkeypatch, FakeSystemOne(fail=error))
    code, run, packet = _evaluate(env, capsys)
    assert code == 2 and run["status"] == "degraded"
    assert "401" in run["reason"] and run.get("provider_status") == 401
    assert _ledger_lines(env) == []
    _assert_no_secret_or_bytes(packet)


def test_an_unknown_view_name_is_refused(env, capsys, monkeypatch):
    _use(monkeypatch, FakeSystemOne())
    code = visual_review.main(
        [
            "evaluate",
            "--view",
            "../escape",
            "--reference",
            str(env["reference"]),
            "--candidate",
            str(env["good"]),
            "--out-root",
            str(env["out"]),
        ]
    )
    assert code == 2
    assert not (env["root"] / "escape").exists()


# --- compare: the position-swapped Select-Best guard ---------------------------------------------


def _compare(
    env, capsys, fake: FakeSystemOne, before: str, after: str, *extra: str
) -> tuple[int, dict]:
    fake.names = {
        _sha(env[before].read_bytes()): "before",
        _sha(env[after].read_bytes()): "after",
        _sha(env["reference"].read_bytes()): "reference",
    }
    code = visual_review.main(
        [
            "compare",
            "--view",
            "home",
            "--before",
            str(env[before]),
            "--after",
            str(env[after]),
            "--tokens",
            str(env["tokens"]),
            "--out-root",
            str(env["out"]),
            "--ledger-dir",
            str(env["ledger"]),
            *extra,
        ]
    )
    summary = json.loads(capsys.readouterr().out)
    run = json.loads((env["out"] / "home" / "compare-run.json").read_text(encoding="utf-8"))
    assert summary["exit_code"] == run["exit_code"] == code
    return code, run


def _prefers(name: str) -> Callable[[list[str]], str]:
    return lambda names: "candidate_a" if names[-2] == name else "candidate_b"


@pytest.mark.parametrize("with_reference", [False, True])
@pytest.mark.parametrize("fixed_slot", [None, "candidate_a", "candidate_b"])
def test_compare_with_and_without_reference_uses_unambiguous_candidate_slot_criteria(
    env, capsys, monkeypatch, with_reference, fixed_slot
):
    choose = (lambda _names: fixed_slot) if fixed_slot else _prefers("after")
    fake = _use(monkeypatch, FakeSystemOne(choose=choose))
    flags = ("--reference", str(env["reference"])) if with_reference else ()
    code, run = _compare(env, capsys, fake, "muddy", "good", *flags)

    if fixed_slot:
        assert code == 1 and run["decision"] == "REVERT"
        assert any(reason.startswith("position_bias") for reason in run["reasons"])
        expected_slots = [fixed_slot, fixed_slot]
    else:
        assert code == 0 and run["decision"] == "PROMOTE" and run["reasons"] == []
        expected_slots = ["candidate_b", "candidate_a"]

    prefix = ["reference"] if with_reference else []
    image_a, image_b = (2, 3) if with_reference else (1, 2)
    if with_reference:
        assert run["inputs"]["reference"]["sha256"] == _sha(env["reference"].read_bytes())
    for request, order, record, sides, slot in zip(
        fake.requests,
        run["orders"],
        _ledger_lines(env),
        [("before", "after"), ("after", "before")],
        expected_slots,
        strict=True,
    ):
        roles = prefix + list(sides)
        assert fake.image_names(request) == roles
        assert [image["role"] for image in order["call"]["images"]] == roles
        body = fake.body(request)
        assert f"Candidate A is Image {image_a}" in body["state"]
        assert f"Candidate B is Image {image_b}" in body["state"]
        if with_reference:
            assert "Image 1 is the design reference" in body["state"]
        criteria = body["questions"]["better_version"]["criteria"]
        assert set(criteria) == {"candidate_a", "candidate_b", "tie"}
        assert re.findall(r"Image (\d+)", criteria["candidate_a"]) == [str(image_a)]
        assert re.findall(r"Image (\d+)", criteria["candidate_b"]) == [str(image_b)]
        assert order["slot"] == slot
        assert order["winner"] == (sides[0] if slot == "candidate_a" else sides[1])
        assert record["kind"] == "visual_verdict"
        assert set(record) == {
            "kind", "decision_id", "provider", "requested_model", "resolved_model", "images",
            "image_digests", "reference_sha256", "candidate_sha256", "questions_hash", "answers",
            "verdict", "rationale", "label", "at", "verdict_hash",
        }
        assert [image["role"] for image in record["images"]] == roles
        assert record["answers"]["better_version"]["value"] == slot
    _assert_no_secret_or_bytes(env["out"], env["ledger"])


def test_compare_reverts_a_regression(env, capsys, monkeypatch):
    fake = _use(monkeypatch, FakeSystemOne(choose=_prefers("before")))
    code, run = _compare(env, capsys, fake, "good", "muddy")
    assert code == 1
    assert any(r.startswith("regressed") for r in run["reasons"])
    assert any(r.startswith("hygiene_regressed") for r in run["reasons"])


def test_compare_promotes_a_tie_only_with_a_hygiene_gain(env, capsys, monkeypatch):
    fake = _use(monkeypatch, FakeSystemOne(choose=lambda _names: "tie"))
    code, run = _compare(env, capsys, fake, "muddy", "good")
    assert run["hygiene"]["gain"] is True
    assert code == 0 and run["decision"] == "PROMOTE"
    fake = _use(monkeypatch, FakeSystemOne(choose=lambda _names: "tie"))
    code, run = _compare(env, capsys, fake, "good", "good")
    assert run["hygiene"]["gain"] is False
    assert code == 1 and run["decision"] == "REVERT"
    assert sum("tie without a hygiene gain" in r for r in run["reasons"]) == 2


def test_compare_reverts_when_after_wins_only_once(env, capsys, monkeypatch):
    answers = iter(["candidate_b", "tie"])
    fake = _use(monkeypatch, FakeSystemOne(choose=lambda _names: next(answers)))
    code, run = _compare(env, capsys, fake, "good", "good")
    assert code == 1 and run["decision"] == "REVERT"


def test_compare_refuses_a_desktop_capture_before_sending_it(env, capsys, monkeypatch):
    fake = _use(monkeypatch, FakeSystemOne(choose=_prefers("after")))
    sidecar = env["good"].with_suffix(".capture.json")
    sidecar.write_text(json.dumps({"scope": "desktop"}), encoding="utf-8")
    code, run = _compare(env, capsys, fake, "muddy", "good")
    assert code == 2 and run["status"] == "degraded" and fake.requests == []


def test_compare_without_credentials_is_degraded(env, capsys, monkeypatch):
    fake = _use(monkeypatch, FakeSystemOne(choose=_prefers("after")))
    monkeypatch.delenv("LIQUID_API_KEY")
    code, run = _compare(env, capsys, fake, "muddy", "good")
    assert code == 2 and run["status"] == "degraded" and fake.requests == []
    assert "decision" not in run


@pytest.mark.parametrize(
    ("winners", "gain", "regressed", "decision"),
    [
        (("after", "after"), False, False, "PROMOTE"),
        (("tie", "tie"), True, False, "PROMOTE"),
        (("after", "tie"), True, False, "PROMOTE"),
        (("after", "tie"), False, False, "REVERT"),
        (("after", "after"), True, True, "REVERT"),
        (("before", "before"), True, False, "REVERT"),
    ],
)
def test_select_best_rule(winners, gain, regressed, decision) -> None:
    orders = []
    for winner, order in zip(winners, visual_review.ORDERS):
        slot = {order[0]: "candidate_a", order[1]: "candidate_b", "tie": "tie"}[winner]
        orders.append({"order": "/".join(order), "slot": slot, "winner": winner})
    assert visual_review.decide(orders, gain, regressed)[0] == decision


# --- override --------------------------------------------------------------------------------------


def test_override_links_to_a_prior_verdict_hash(env, capsys, monkeypatch):
    _use(monkeypatch, FakeSystemOne())
    _code, run, _packet = _evaluate(env, capsys)
    code = visual_review.main(
        [
            "override",
            "--verdict-hash",
            run["verdict_hash"],
            "--verdict",
            "fail",
            "--rationale",
            "The chart legend overlaps the axis at this width.",
            "--ledger-dir",
            str(env["ledger"]),
        ]
    )
    printed = json.loads(capsys.readouterr().out)
    assert code == 0
    verdict, override = _ledger_lines(env)
    assert override["kind"] == "visual_override"
    assert override["verdict_hash"] == verdict["verdict_hash"] == run["verdict_hash"]
    assert override["chosen"] == {"verdict": "fail", "system1_verdict": "pass"}
    assert printed["recorded"]["verdict_hash"] == run["verdict_hash"]


def test_override_refuses_an_unknown_hash_and_image_payloads(env, capsys, monkeypatch):
    _use(monkeypatch, FakeSystemOne())
    _code, run, _packet = _evaluate(env, capsys)
    capsys.readouterr()
    base = ["override", "--verdict", "pass", "--ledger-dir", str(env["ledger"])]
    unknown = visual_review.main([*base, "--verdict-hash", "0" * 64, "--rationale", "fine"])
    assert unknown == 2
    payload = "data:image/png;base64," + base64.b64encode(env["good"].read_bytes()).decode()
    refused = visual_review.main(
        [*base, "--verdict-hash", run["verdict_hash"], "--rationale", payload]
    )
    assert refused == 2
    assert [r["kind"] for r in _ledger_lines(env)] == ["visual_verdict"]
    _assert_no_secret_or_bytes(env["ledger"])


# --- the bundle, the process, the standard library ----------------------------------------------


def test_the_system1_modules_load_from_this_packages_bundle() -> None:
    client = visual_review._client()
    ledger = visual_review._ledger()
    assert Path(client.__file__).resolve() == (BUNDLED / "systemone_client.py").resolve()
    assert Path(ledger.__file__).resolve() == (BUNDLED / "visual_verdict_log.py").resolve()
    for name in ("systemone_client", "visual_verdict_log", "typesafe_client", "retry_backoff"):
        assert (BUNDLED / f"{name}.py").is_file(), f"{name} is not bundled"
    declared = json.loads((PACKAGE / "fleet-bundle.json").read_text(encoding="utf-8"))
    names = {module["name"] for module in declared["modules"]}
    assert {"systemone_client", "visual_verdict_log"} <= names
    assert ledger.VERDICT_FILENAME == "visual-verdicts.jsonl"


def _bare_env(tmp_path: Path) -> dict[str, str]:
    env = {"PATH": os.defpath, "HOME": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}
    assert not any(key.endswith(("_API_KEY", "_TOKEN")) for key in env)
    return env


@pytest.mark.parametrize("subcommand", ["evaluate", "compare", "override"])
def test_new_subcommands_answer_help_with_no_credentials(tmp_path: Path, subcommand) -> None:
    result = subprocess.run(
        [sys.executable, "-I", str(CLI), subcommand, "--help"],
        capture_output=True,
        text=True,
        env=_bare_env(tmp_path),
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "exit codes" in result.stdout


def test_evaluate_process_without_credentials_exits_2(env, tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(CLI),
            "evaluate",
            "--view",
            "proc",
            "--reference",
            str(env["reference"]),
            "--candidate",
            str(env["good"]),
            "--out-root",
            str(env["out"]),
            "--ledger-dir",
            str(env["ledger"]),
            "--no-require-isolated-capture",
        ],
        capture_output=True,
        text=True,
        env=_bare_env(tmp_path),
        timeout=120,
        check=False,
    )
    assert result.returncode == 2, result.stderr
    assert "Traceback" not in result.stderr
    assert json.loads(result.stdout)["status"] == "degraded"


def _imports(path: Path) -> tuple[set[str], set[str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    loaded: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path.name} uses a relative import"
            imported.add((node.module or "").split(".")[0])
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "__import__":
            pytest.fail(f"{path.name} calls __import__")
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", None) in ("_load_sibling", "_fleet")
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            loaded.add(node.args[0].value)
    return imported, loaded


def test_visual_review_and_its_bundle_import_only_the_standard_library() -> None:
    allowed = set(sys.stdlib_module_names) | {"__future__"}
    siblings = {path.stem for path in SCRIPTS.glob("*.py")}
    bundled = {path.stem for path in BUNDLED.glob("*.py")}
    imported, loaded = _imports(CLI)
    assert not imported - allowed - siblings, sorted(imported - allowed - siblings)
    assert loaded <= siblings | bundled, sorted(loaded - siblings - bundled)
    assert {"systemone_client", "visual_verdict_log"} <= loaded
    for name in ("systemone_client", "visual_verdict_log"):
        imported, loaded = _imports(BUNDLED / f"{name}.py")
        assert not imported - allowed, f"{name}: {sorted(imported - allowed)}"
        assert loaded <= bundled, f"{name} loads {sorted(loaded - bundled)} outside the bundle"


# --- R1 repairs: operational failures, rubric validation, stale crops, surviving mutants ---------


def _run_main(argv: list[str], capsys) -> tuple[int, dict]:
    code = visual_review.main(argv)
    return code, json.loads(capsys.readouterr().out)


def _evaluate_argv(env, *extra: str, view: str = "home", candidate: str = "good") -> list[str]:
    return [
        "evaluate",
        "--view",
        view,
        "--reference",
        str(env["reference"]),
        "--candidate",
        str(env[candidate]),
        "--out-root",
        str(env["out"]),
        *extra,
    ]


def test_an_unwritable_ledger_degrades_evaluate_and_compare(env, capsys, monkeypatch):
    blocked = env["root"] / "ledger-is-a-file"
    blocked.write_text("not a directory", encoding="utf-8")
    _use(monkeypatch, FakeSystemOne())
    argv = _evaluate_argv(env, "--ledger-dir", str(blocked), "--no-require-isolated-capture")
    code, summary = _run_main(argv, capsys)
    run = json.loads((env["out"] / "home" / "visual-run.json").read_text(encoding="utf-8"))
    assert code == 2 and summary["status"] == run["status"] == "degraded"
    assert "not recorded in the ledger" in run["reason"]
    assert "scores" not in run and "verdict_hash" not in run, "an unrecorded run is not a pass"
    assert capsys.readouterr().err == ""
    fake = _use(monkeypatch, FakeSystemOne(choose=_prefers("after")))
    fake.names = {
        _sha(env["muddy"].read_bytes()): "before",
        _sha(env["good"].read_bytes()): "after",
    }
    code, summary = _run_main(
        [
            "compare",
            "--view",
            "cmp",
            "--before",
            str(env["muddy"]),
            "--after",
            str(env["good"]),
            "--out-root",
            str(env["out"]),
            "--ledger-dir",
            str(blocked),
        ],
        capsys,
    )
    assert code == 2 and summary["status"] == "degraded" and summary["decision"] is None


def test_an_unreadable_ledger_cache_degrades_instead_of_crashing(env, capsys, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("root reads files regardless of mode")
    env["ledger"].mkdir()
    cache = env["ledger"] / "visual-cache.jsonl"
    cache.write_text("", encoding="utf-8")
    cache.chmod(0)
    try:
        fake = _use(monkeypatch, FakeSystemOne())
        argv = _evaluate_argv(
            env, "--ledger-dir", str(env["ledger"]), "--no-require-isolated-capture"
        )
        code, summary = _run_main(argv, capsys)
    finally:
        cache.chmod(0o600)
    assert code == 2 and summary["status"] == "degraded"
    assert "Permission denied" in summary["reason"]
    assert fake.requests == []


def test_hygiene_check_names_match_the_hygiene_module() -> None:
    tree = ast.parse((SCRIPTS / "visual_hygiene.py").read_text(encoding="utf-8"))
    reported = {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", None) == "Finding"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    }
    assert reported == visual_review.HYGIENE_CHECKS
    assert set(RUBRIC_DATA["hygiene_cap"]["checks"]) <= reported


@pytest.mark.parametrize(
    ("breakage", "message"),
    [
        (lambda r: r["hygiene_cap"]["checks"].update(wcag_contrst="critical"), "unknown hygiene"),
        (lambda r: r["provider"].update(models=["d1.2"]), "provider.models"),
        (lambda r: r["provider"]["models"].update(liquid=7), "provider.models"),
        (lambda r: r["provider"]["models"].update(openai="gpt"), "provider.models"),
        (lambda r: r["zoom"].update(question="Is {label} in {region}?"), "only the {label}"),
        (lambda r: r["zoom"].update(question=["{label}"]), "zoom.question"),
    ],
)
def test_the_rubric_loader_refuses_names_that_would_silently_do_nothing(
    tmp_path, breakage, message
) -> None:
    broken = json.loads(json.dumps(RUBRIC_DATA))
    breakage(broken)
    path = tmp_path / "rubric.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    with pytest.raises(visual_review.VisualInputError, match=message.replace("{", "\\{")):
        visual_review.load_rubric(path)


def test_a_misspelt_cap_check_exits_2_before_sending(env, capsys, monkeypatch, tmp_path):
    fake = _use(monkeypatch, FakeSystemOne())
    broken = json.loads(json.dumps(RUBRIC_DATA))
    broken["hygiene_cap"]["checks"]["off_palete_drift"] = "critical"
    path = tmp_path / "typo.json"
    path.write_text(json.dumps(broken), encoding="utf-8")
    code, run, _packet = _evaluate(env, capsys, "--rubric", str(path), candidate="muddy")
    assert code == 2 and "off_palete_drift" in run["reason"] and fake.requests == []


@pytest.mark.parametrize("second", ["offline", "degraded", "typesafe"])
def test_crops_from_an_earlier_run_are_cleared_in_every_mode(env, capsys, monkeypatch, second):
    _use(monkeypatch, FakeSystemOne(boxes={"overlap_regions": [((0.2, 0.2, 0.3, 0.3), 1.0)]}))
    _code, _run, packet = _evaluate(env, capsys)
    assert list((packet / "crops").glob("*.png")), "the first run wrote a crop"
    _use(monkeypatch, FakeSystemOne())
    if second == "offline":
        code, run, _packet = _evaluate(env, capsys, "--offline-hygiene-only")
        assert code == 0
    elif second == "degraded":
        monkeypatch.delenv("LIQUID_API_KEY")
        code, run, _packet = _evaluate(env, capsys)
        assert code == 2
    else:
        monkeypatch.setenv("TYPESAFE_API_KEY", SENTINEL_KEY)
        code, run, _packet = _evaluate(env, capsys, "--provider", "typesafe", "--no-cache")
        assert code == 2, "TypeSafe images without --allow-typesafe-images are refused"
    assert list((packet / "crops").glob("*.png")) == []


@pytest.mark.parametrize("winners", [("before", "tie"), ("tie", "before")])
def test_select_best_last_rule_reverts_a_split_that_no_other_rule_names(winners) -> None:
    orders = []
    for winner, order in zip(winners, visual_review.ORDERS):
        slot = {order[0]: "candidate_a", order[1]: "candidate_b", "tie": "tie"}[winner]
        orders.append({"order": "/".join(order), "slot": slot, "winner": winner})
    decision, reasons = visual_review.decide(orders, True, False)
    assert decision == "REVERT"
    assert reasons == ["After did not win in both orders"]


def test_typesafe_images_go_only_with_the_opt_in_and_carry_its_header(env, capsys, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", SENTINEL_KEY)
    monkeypatch.delenv("TYPESAFE_BASE_URL", raising=False)
    fake = _use(monkeypatch, FakeSystemOne())
    code, run, _packet = _evaluate(env, capsys, "--provider", "typesafe", view="ts-refused")
    assert code == 2 and fake.requests == []
    code, run, _packet = _evaluate(
        env, capsys, "--provider", "typesafe", "--allow-typesafe-images", view="ts"
    )
    assert code == 0 and len(fake.requests) == 1, "TypeSafe has no boxes call"
    (request,) = fake.requests
    headers = {name.lower(): value for name, value in request.header_items()}
    assert headers["typesafe-danger-zone-images"] == "true"
    body = fake.body(request)
    assert "images" not in body and len(body["assets"]) == 2
    assert body["state"]["images"] == list(body["assets"])
    assert run["system1"]["provider"] == "typesafe"
    assert run["system1"]["localization_status"].startswith("skipped")


@pytest.mark.parametrize("which", ["candidate", "reference"])
def test_evaluate_refuses_a_desktop_capture_before_sending_it(env, capsys, monkeypatch, which):
    fake = _use(monkeypatch, FakeSystemOne())
    target = env["good"] if which == "candidate" else env["reference"]
    target.with_suffix(".capture.json").write_text(
        json.dumps({"scope": "desktop"}), encoding="utf-8"
    )
    code, summary = _run_main(_evaluate_argv(env, "--ledger-dir", str(env["ledger"])), capsys)
    assert code == 2 and summary["status"] == "degraded" and fake.requests == []
    assert _ledger_lines(env) == []


def test_score_questions_are_weighted_by_the_rubric(env, capsys, monkeypatch):
    _use(monkeypatch, FakeSystemOne(level={"hierarchy": 0.0}))
    _code, run, _packet = _evaluate(env, capsys)
    weights = {k: q["weight"] for k, q in RUBRIC_DATA["questions"]["pair"].items() if "weight" in q}
    expected = sum(w * (0.0 if k == "hierarchy" else 5.0) for k, w in weights.items()) / sum(
        weights.values()
    )
    assert run["scores"]["system1"] == pytest.approx(expected) == pytest.approx(4.0)
    assert run["scores"]["system1"] != pytest.approx(5.0 * 6 / 7), "not an unweighted mean"
    (hierarchy,) = [s for s in run["system1"]["scores"] if s["question"] == "hierarchy"]
    assert hierarchy["score"] == 0.0 and hierarchy["weight"] == 0.2
