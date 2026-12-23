"""Tests for the calibration harness (issue #438). Every figure here is worked out by hand.

No test touches the network: each injects a fake router, or a fake ``urlopen``
under the real one.
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = REPO_ROOT / "plugins/fleet-core/scripts/fleet_commons/decision_eval.py"
MODES = ("fastino", "liquid", "typesafe", "cascade")
KEYS = {
    "FASTINO_API_KEY": "SENTINEL-eval-fastino-1",
    "LIQUID_API_KEY": "SENTINEL-eval-liquid-2",
    "TYPESAFE_API_KEY": "SENTINEL-eval-typesafe-3",
}


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("decision_eval_under_test", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ev = _load()


def _row(ident: str, verb: str, label: Any, **extra: Any) -> dict[str, Any]:
    return {"id": ident, "verb": verb, "state": {"title": ident}, "expected_label": label, **extra}


def _result(answers: dict[str, Any] | None, *, latency: int = 10, risk_tier: str | None = None,
            usage: dict[str, int] | None = None) -> Any:
    return SimpleNamespace(
        ok=answers is not None, answers=answers or {}, latency_ms=latency, risk_tier=risk_tier,
        usage={"input_tokens": 7, "output_tokens": 3} if usage is None else usage,
        requests=1, escalate_to_operator=False,
    )


def _noul(probability: float) -> dict[str, Any]:
    return {"same": {"type": "noul", "noul": probability}}


def _choice(key: str, choice: str, **probabilities: float) -> dict[str, Any]:
    spread = {name.replace("_", "-"): value for name, value in probabilities.items()}
    return {key: {"type": "choice", "choice": choice, "confidence": 0.9, "probabilities": spread}}


def test_calibration_harness_scores_all_three_models_and_cascade(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []

    def scripted(replies: dict[str, Any]):
        def router_fn(verb: str, state: Any, **kwargs: Any) -> Any:
            seen.append({"verb": verb, **kwargs})
            return replies[state["title"]]
        return router_fn

    # Forecasts 0.8 and 0.4 against labels 1 and 0: (0.2^2 + 0.4^2) / 2 = 0.10.
    pair = [_row("yes", "dedupe", 1), _row("no", "dedupe", 0)]
    report = ev.evaluate_fixtures(
        pair, router_fn=scripted({"yes": _result(_noul(0.8)), "no": _result(_noul(0.4))})
    )
    assert tuple(report["modes"]) == MODES
    for mode in MODES:
        metrics = report["modes"][mode]
        assert (metrics["answered_accuracy"], metrics["effective_accuracy"]) == (1.0, 1.0)
        assert metrics["brier_error"] == pytest.approx(0.10)
    # A single mode asks one provider with no second opinion. The cascade is the plain call.
    assert [call.get("providers") for call in seen[::2]] == [
        ("fastino",), ("liquid",), ("typesafe",), None,
    ]
    assert [call.get("second_opinion", True) for call in seen[::2]] == [False, False, False, True]

    # One right, one wrong, one unavailable.
    three = [_row("right", "dedupe", True), _row("wrong", "dedupe", True), _row("gone", "dedupe", 0)]
    replies = {
        "right": _result(_noul(0.9), latency=10), "wrong": _result(_noul(0.1), latency=30),
        "gone": _result(None, latency=500, usage={}),
    }
    metrics = ev.evaluate_fixtures(three, modes=("liquid",), router_fn=scripted(replies))[
        "modes"]["liquid"]
    assert (metrics["total"], metrics["answered"], metrics["correct"]) == (3, 2, 1)
    assert metrics["unavailable_count"] == 1
    assert metrics["answered_accuracy"] == 0.5
    assert metrics["effective_accuracy"] == pytest.approx(1 / 3)
    # (0.1^2 + 0.9^2) / 2, with the unavailable row left out.
    assert metrics["brier_error"] == pytest.approx(0.41)
    assert (metrics["latency_ms_mean"], metrics["latency_ms_p95"]) == (180, 500)
    assert all(isinstance(metrics[name], int) for name in ("latency_ms_mean", "latency_ms_p95"))
    assert metrics["total_tokens"] == 20

    # Three classes: ((0.7-1)^2 + 0.2^2 + 0.1^2) / 3 = 0.14 / 3.
    tier = [_row("tier", "risk-tier", "tier-0")]
    answer = _choice("risk_tier", "tier-0", tier_0=0.7, tier_1=0.2, tier_2=0.1)
    metrics = ev.evaluate_fixtures(
        tier, modes=("cascade",), router_fn=scripted({"tier": _result(answer, risk_tier="tier-0")})
    )["modes"]["cascade"]
    assert metrics["brier_error"] == pytest.approx(0.14 / 3)
    assert metrics["answered_accuracy"] == 1.0
    # Eleven classes: a certain wrong consequence costs (1 + 1) / 11.
    harm = [_row("harm", "consequence", "data-lost-or-corrupted")]
    metrics = ev.evaluate_fixtures(
        harm, modes=("fastino",),
        router_fn=scripted({"harm": _result(_choice("consequence", "style", style=1.0))}),
    )["modes"]["fastino"]
    assert metrics["brier_error"] == pytest.approx(2 / 11)
    assert metrics["answered_accuracy"] == 0.0
    # A score is scored on its level, named by number or by criterion.
    score = {"risk": {"type": "score", "score": 2, "expected_level": 1.8,
                      "probabilities": {"0": 0.0, "1": 0.2, "2": 0.8}}}
    for label in (2, "high"):
        metrics = ev.evaluate_fixtures(
            [_row("s", "triage", label, question="risk")], modes=("liquid",),
            router_fn=scripted({"s": _result(score)}),
        )["modes"]["liquid"]
        assert metrics["answered_accuracy"] == 1.0
        assert metrics["brier_error"] == pytest.approx(0.08 / 3)

    # A model alone is scored on what it said, the cascade on what the router decided.
    forced = {"risk_tier": {**answer["risk_tier"], "choice": "tier-2", "model_choice": "tier-0"}}
    report = ev.evaluate_fixtures(
        [_row("tier", "risk-tier", "tier-2")], modes=("fastino", "cascade"),
        router_fn=scripted({"tier": _result(forced, risk_tier="tier-2")}),
    )["modes"]
    assert report["fastino"]["answered_accuracy"] == 0.0
    assert report["cascade"]["answered_accuracy"] == 1.0

    # The wording is frozen by hash.
    digest = ev.questions_hash("dedupe")
    frozen = [_row("yes", "dedupe", 1, questions_hash=digest, control=True)]
    fake = scripted({"yes": _result(_noul(0.2))})
    report = ev.evaluate_fixtures(frozen, modes=("liquid",), router_fn=fake)
    assert report["questions_hashes"] == {"dedupe": digest}
    assert report["modes"]["liquid"]["control_failures"] == ["yes"]
    with pytest.raises(ValueError, match="questions_hash"):
        ev.evaluate_fixtures([{**frozen[0], "questions_hash": "0" * 64}], router_fn=fake)

    # Empty and malformed input.
    empty = ev.evaluate_fixtures([], router_fn=fake)["modes"]["cascade"]
    assert (empty["total"], empty["answered_accuracy"], empty["effective_accuracy"]) == (0, 0.0, 0.0)
    assert (empty["brier_error"], empty["latency_ms_p95"]) == (None, 0)
    good = _row("x", "dedupe", 1)
    for change in (
        {"state": ...}, {"expected_label": ...}, {"id": ...}, {"verb": "nonsense"},
        {"expected_label": "maybe"}, {"expected_label": None}, {"question": "absent"},
        {"expected_prob": 2}, {"verb": "risk-tier", "expected_label": "tier-9"},
        {"verb": "issue-flags"},
    ):
        bad = {k: v for k, v in {**good, **change}.items() if v is not ...}
        with pytest.raises(ValueError):
            ev.evaluate_fixtures([bad], router_fn=fake)
    with pytest.raises(ValueError, match="more than once"):
        ev.evaluate_fixtures([good, good], router_fn=fake)
    with pytest.raises(ValueError, match="mode"):
        ev.evaluate_fixtures([good], modes=("other",), router_fn=fake)
    with pytest.raises(ValueError, match="cache_policy"):
        ev.evaluate_fixtures([good], cache_policy="sometimes", router_fn=fake)

    # End to end through the real router: retries and the second opinion both cost tokens,
    # "bypass" asks again, and "replay" does not.
    calls: list[str] = []

    def urlopen(request: Any, timeout: float | None = None) -> io.BytesIO:
        calls.append(request.full_url)
        body = json.loads(request.data)
        return io.BytesIO(json.dumps({
            "model": body["model"], "usage": {"input_tokens": 100, "output_tokens": 5},
            "answers": {key: {"type": "noul", "noul": 0.7} for key in body["questions"]},
        }).encode())

    def real(verb: str, state: Any, **kwargs: Any) -> Any:
        return ev.decision_router.ask(verb, state, urlopen=urlopen, getenv=KEYS.get, **kwargs)

    report = ev.evaluate_fixtures(pair[:1], router_fn=real)
    assert [report["modes"][mode]["total_tokens"] for mode in MODES] == [105, 105, 105, 210]
    assert len(calls) == 5
    ev.evaluate_fixtures(pair[:1], router_fn=real)
    assert len(calls) == 10
    for _ in range(2):
        report = ev.evaluate_fixtures(
            pair[:1], router_fn=real, cache_policy="replay", cache_dir=tmp_path
        )
    # Three providers were asked once each. The cascade and the second run came from the cache.
    assert len(calls) == 13
    shown = json.dumps(report)
    for secret in KEYS.values():
        assert secret not in shown


def test_a_reply_with_no_answers_is_unavailable_not_correct() -> None:
    # The router's floor for an outage is tier-1, so this fixture would be scored right by luck.
    row = [_row("standard", "risk-tier", "tier-1")]
    tier = {"type": "choice", "choice": "tier-1", "confidence": 0.95,
            "probabilities": {"tier-0": 0.03, "tier-1": 0.95, "tier-2": 0.02}}

    def scored(keys: tuple[str, ...], modes: tuple[str, ...], **replies: Any) -> dict[str, Any]:
        def urlopen(request: Any, timeout: float | None = None) -> io.BytesIO:
            del timeout
            body = json.loads(request.data)
            provider = next(name for name in MODES if name in request.full_url)
            return io.BytesIO(json.dumps({
                "model": body["model"], "usage": {"input_tokens": 100, "output_tokens": 5},
                "answers": replies.get(provider, {}),
            }).encode())

        env = {name: KEYS[name] for name in keys}
        return ev.evaluate_fixtures(
            row, modes=modes,
            router_fn=lambda verb, state, **kwargs: ev.decision_router.ask(
                verb, state, urlopen=urlopen, getenv=env.get, **kwargs
            ),
        )["modes"]

    report = scored(("TYPESAFE_API_KEY",), ("typesafe", "cascade"))
    for mode in ("typesafe", "cascade"):
        metrics = report[mode]
        assert (metrics["answered"], metrics["correct"], metrics["unavailable_count"]) == (0, 0, 1)
        assert (metrics["answered_accuracy"], metrics["effective_accuracy"]) == (0.0, 0.0)
        assert (metrics["brier_count"], metrics["operator_escalations"]) == (0, 0)
        # The empty reply still cost tokens.
        assert (metrics["requests"], metrics["total_tokens"]) == (1, 105)

    # The first provider replies with nothing and the next one answers.
    flags = {name: {"type": "noul", "noul": 0.02} for name in ev.decision_router.BOUNDARY_FLAGS}
    metrics = scored(
        ("FASTINO_API_KEY", "LIQUID_API_KEY"), ("cascade",), liquid={"risk_tier": tier, **flags}
    )["cascade"]
    assert (metrics["answered"], metrics["correct"], metrics["unavailable_count"]) == (1, 1, 0)
    assert metrics["requests"] == 2


def test_decision_eval_command_line(tmp_path: Path) -> None:
    """Run the way a user runs it, with no key in the environment."""
    fixtures = tmp_path / "rows.jsonl"
    canonical = {"id": "ctrl-01", "verb": "risk-tier", "state": {"title": "Fix README typo"},
                 "expected_label": "tier-0", "expected_prob": 0.0, "control": True}
    fixtures.write_text(json.dumps(canonical) + "\n\n", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}

    def command(*argv: str, module: bool = False) -> subprocess.CompletedProcess[str]:
        start = ["-m", "decision_eval"] if module else [str(MODULE_PATH)]
        return subprocess.run(
            [sys.executable, *start, *argv], capture_output=True, text=True, env=env, check=False,
            cwd=MODULE_PATH.parent,
        )

    for module in (False, True):
        done = command(
            "--fixtures", str(fixtures), "--modes", "fastino,cascade", "--cache-policy", "bypass",
            module=module,
        )
        assert done.returncode == 0, done.stderr
        report = json.loads(done.stdout)
        assert list(report["modes"]) == ["fastino", "cascade"]
        assert report["modes"]["cascade"]["unavailable_count"] == 1
    fixtures.write_text("{not json\n", encoding="utf-8")
    refused = command("--fixtures", str(fixtures))
    assert (refused.returncode, refused.stdout) == (2, "")
    assert "line 1" in refused.stderr


def test_the_documented_fixture_row_is_accepted() -> None:
    page = REPO_ROOT / "plugins/fleet-core/references/systemone-multimodal.md"
    rows = [
        json.loads(line) for line in page.read_text(encoding="utf-8").splitlines()
        if line.startswith('{"id": "ctrl-01"')
    ]
    assert len(rows) == 1
    report = ev.evaluate_fixtures(rows, modes=("cascade",), router_fn=lambda *_a, **_k: _result(None))
    assert report["modes"]["cascade"]["total"] == 1
