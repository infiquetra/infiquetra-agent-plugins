"""Tests for the three-provider decision router (issue #438).

No test here touches the network. One fake ``urlopen`` stands in for all three
vendors and tells them apart by host. The keys are recognizable sentinels, so
every path can assert that none of them leaked.
"""

from __future__ import annotations

import email.message
import importlib.util
import io
import json
import sys
import urllib.error
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
FLEET_COMMONS = REPO_ROOT / "plugins/fleet-core/scripts/fleet_commons"
KEYS = {
    "fastino": ("FASTINO_API_KEY", "SENTINEL-fastino-3d1f"),
    "liquid": ("LIQUID_API_KEY", "SENTINEL-liquid-88ca"),
    "typesafe": ("TYPESAFE_API_KEY", "SENTINEL-typesafe-07be"),
}
MODELS_BY_PROVIDER = {
    "fastino": "fastino/GLiDE", "liquid": "d1.3-ultra", "typesafe": "jev-1.16.0",
}


def _load() -> Any:
    path = FLEET_COMMONS / "decision_router.py"
    spec = importlib.util.spec_from_file_location("decision_router_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


router = _load()
VERBS = router.jev_verbs.VERBS


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://example.invalid", code, "refused", email.message.Message(), io.BytesIO(b"")
    )


def answers_for(
    questions: dict[str, Any], given: dict[str, Any], *, provider: str = "liquid",
    confidence: float = 0.95,
) -> dict[str, Any]:
    """A full answer set: the values in ``given``, and confident dull ones for the rest.

    A value may be ``(value, confidence)`` for a choice or a score.
    """
    answers: dict[str, Any] = {}
    for key, question in questions.items():
        kind, value, sure = question["type"], given.get(key), confidence
        if isinstance(value, tuple):
            value, sure = value
        if kind == "noul":
            answers[key] = {"type": kind, "noul": 0.02 if value is None else value}
        elif kind == "choice":
            chosen = next(iter(question["criteria"])) if value is None else value
            answers[key] = {"type": kind, "choice": chosen, "confidence": sure}
        else:
            level = 0 if value is None else value
            shape = {"score": level, "expected_level": float(level)} if provider == "fastino" else {
                "score": float(level)
            }
            answers[key] = {"type": kind, "confidence": sure, **shape}
    return answers


class Net:
    """Scripted vendors. Each script is an exception, or the answers to give."""

    def __init__(self, **scripts: Any) -> None:
        self.scripts = scripts
        self.calls: list[str] = []
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, request: Any, timeout: float | None = None) -> io.BytesIO:
        provider = next(name for name in KEYS if name in request.full_url)
        body = json.loads(request.data)
        self.calls.append(provider)
        self.bodies.append(body)
        script = self.scripts.get(provider, {})
        if isinstance(script, BaseException):
            raise script
        model = script.get("_model", MODELS_BY_PROVIDER[provider])
        reply = {
            "model": model,
            "answers": script["_answers"] if "_answers" in script else answers_for(
                body["questions"], script, provider=provider,
                confidence=script.get("_confidence", 0.95),
            ),
            "usage": {"input_tokens": 100, "output_tokens": 1},
        }
        return io.BytesIO(json.dumps(reply).encode())


def env(*providers: str):
    chosen = providers or tuple(KEYS)
    return dict(KEYS[name] for name in chosen).get


def run(verb: str, net: Net, *, state: Any = None, keys: tuple[str, ...] = (), **kwargs: Any):
    result = router.ask(
        verb, {"title": "Fix README typo"} if state is None else state, urlopen=net,
        getenv=env(*keys), sleep=lambda _s: None, **kwargs,
    )
    shown = json.dumps(result.to_dict()) + repr(result)
    for _name, secret in KEYS.values():
        assert secret not in shown
    return result


STRUCTURED = {
    "triage", "tier", "risk-tier", "issue-flags", "qa-strategies", "lenses", "consequence",
    "handoff-check", "memory-curate",
}
HIGH_VOLUME = {
    "journal-nudge", "journal-route", "bucket", "dedupe", "status", "roster-check", "sweep",
}


def test_verb_strength_routing_below_080_second_opinion_and_below_060_operator_escalation() -> None:
    # Every verb is routed, and each goes to the provider matched to it.
    assert set(router.ROUTES) == set(router.jev_verbs.verb_names()) | {"sweep"}
    assert len(router.jev_verbs.verb_names()) == 17
    one = {"q": {"type": "noul", "instructions": "Is it?"}}
    for verb in router.ROUTES:
        # memory-curate asks twice about an operator preference, which is the first
        # option the fake would pick.
        dull = {"memory_class": "architecture_decision"}
        net = Net(fastino=dull) if verb == "memory-curate" else Net()
        result = run(verb, net, questions=one if verb == "sweep" else None)
        expected = (
            "fastino" if verb in STRUCTURED else "typesafe" if verb in HIGH_VOLUME else "liquid"
        )
        assert (result.provider, result.model) == (expected, MODELS_BY_PROVIDER[expected]), verb
        assert net.calls == [expected], verb
        assert net.bodies[0]["model"] == MODELS_BY_PROVIDER[expected]
        assert (result.second_required, result.escalate_to_operator) == (False, False)

    # The second opinion never comes from the provider that answered.
    unsure = {"_confidence": 0.5}
    for verb, second in (("bucket", "liquid"), ("triage", "liquid")):
        net = Net(fastino=unsure, liquid=unsure, typesafe=unsure)
        assert run(verb, net).second_provider == second
        assert len(set(net.calls)) == len(net.calls) == 2
    net = Net(liquid={"ready": 0.6})
    assert run("readiness", net).second_provider == "fastino"
    # After failover the rule follows the provider that answered, not the one planned.
    net = Net(fastino=_http_error(400), liquid=unsure, typesafe=unsure)
    result = run("triage", net)
    assert (result.provider, result.second_provider) == ("liquid", "typesafe")
    net = Net(typesafe=_http_error(400), fastino=unsure, liquid=unsure)
    result = run("bucket", net)
    assert (result.provider, result.second_provider) == ("fastino", "liquid")
    # Jev alone cannot confirm itself.
    net = Net(typesafe=unsure)
    result = run("bucket", net, keys=("typesafe",))
    assert net.calls == ["typesafe"]
    assert result.second_opinion_unavailable and result.escalate_to_operator
    assert not result.escalated

    # 0.80, for a reported confidence and for one derived from a probability. No lower limit.
    for sure, wanted in ((0.80, False), (0.79, True), (0.54, True), (0.0, True)):
        net = Net(typesafe={"_confidence": sure})
        assert run("bucket", net).second_required is wanted, sure
    for probability, wanted in ((0.9, False), (0.1, False), (0.895, True), (0.105, True)):
        net = Net(typesafe={"same": probability})
        assert run("dedupe", net).second_required is wanted, probability

    # 0.35 is the raw probability of a boundary flag. A confident model isolates it: 0.34 and
    # 0.35 both have low confidence, so the trigger list is what tells them apart.
    for flag in router.BOUNDARY_FLAGS:
        for probability, fires in ((0.34, []), (0.35, [flag])):
            result = run("issue-flags", Net(fastino={flag: probability}))
            assert result.provenance["boundary_triggers"] == fires
    # A confident yes on a boundary flag needs a second opinion too.
    net = Net(fastino={"billing": 0.97}, liquid={"billing": 0.99})
    result = run("issue-flags", net)
    assert result.primary_confidence >= 0.8 and result.second_required and result.escalated
    assert not result.escalate_to_operator
    assert result.boundary_flags == ("billing",)
    # The same probability on a flag that is not a boundary does not.
    assert not run("issue-flags", Net(fastino={"has_refactor": 0.97})).second_required

    # 0.60 after both opinions. Agreement keeps the higher confidence, disagreement the lower.
    for sure, wanted in ((0.60, False), (0.59, True)):
        both = {"_confidence": sure}
        result = run("bucket", Net(typesafe=both, liquid=both))
        assert (result.combined_confidence, result.escalate_to_operator) == (sure, wanted)
    result = run("bucket", Net(typesafe={"_confidence": 0.5}, liquid={"_confidence": 0.9}))
    assert (result.combined_confidence, result.escalate_to_operator) == (0.9, False)
    # A yes/no probability of 0.2 is a confidence of exactly 0.6 once float noise is removed.
    result = run("dedupe", Net(typesafe={"same": 0.2}, liquid={"same": 0.2}))
    assert (result.combined_confidence, result.escalate_to_operator) == (0.6, False)

    # A required second opinion that cannot be had goes to the operator at any confidence.
    slow = TimeoutError("private detail")
    result = run("bucket", Net(typesafe={"_confidence": 0.75}, liquid=slow))
    assert (result.combined_confidence, result.second_opinion_unavailable) == (0.75, True)
    assert result.escalate_to_operator and result.escalated
    assert "private detail" not in json.dumps(result.to_dict())
    result = run("issue-flags", Net(fastino={"billing": 0.99}), keys=("fastino",))
    assert result.combined_confidence >= 0.9
    assert result.second_opinion_unavailable and result.escalate_to_operator

    # A missing confidence is never compared with a number.
    result = run("bucket", Net(typesafe={"_confidence": None}, liquid={}))
    assert result.missing_confidence and result.escalate_to_operator
    assert result.combined_confidence is None
    result = run("bucket", Net(typesafe=unsure, liquid={"_confidence": None}))
    assert result.missing_confidence and result.combined_confidence is None
    result = run("bucket", Net(typesafe={"_confidence": float("nan")}), keys=("typesafe",))
    assert result.missing_confidence and result.second_opinion_unavailable

    # Widening follows severity, not spelling, in both directions.
    for verb, key, low, high in (
        ("tier", "direction", "below", "above"),
        ("tier", "direction", "same", "above"),
        ("tier", "direction", "below", "same"),
        ("consequence", "consequence", "style", "data-lost-or-corrupted"),
        ("consequence", "consequence", "costs-future-work", "misleads-a-person"),
        ("risk-tier", "risk_tier", "tier-0", "tier-1"),
    ):
        for first, other in ((low, high), (high, low)):
            net = Net(fastino={key: (first, 0.7)}, liquid={key: (other, 0.9)})
            result = run(verb, net)
            assert result.answers[key]["choice"] == high
            assert result.disagreements == (key,)
            assert result.combined_confidence == 0.7
            assert result.escalate_to_operator
            assert result.answer_models[key] == MODELS_BY_PROVIDER[
                "fastino" if first == high else "liquid"
            ]
    # Two consequences of one severity: the primary's stands, marked as a disagreement.
    net = Net(fastino={"consequence": ("style", 0.7)}, liquid={"consequence": "costs-future-work"})
    result = run("consequence", net)
    assert (result.answers["consequence"]["choice"], result.disagreed) == ("style", True)
    # A score takes the higher level.
    net = Net(fastino={"risk": (0, 0.7)}, liquid={"risk": 2})
    result = run("triage", net)
    assert (result.answers["risk"]["score"], result.answers["risk"]["expected_level"]) == (2, 2.0)
    # An unordered choice keeps the primary's.
    net = Net(fastino={"type": ("defect", 0.7)}, liquid={"type": "capability"})
    result = run("triage", net)
    assert (result.answers["type"]["choice"], result.disagreements) == ("defect", ("type",))

    # Yes/no agreement is by side of the verb's threshold (0.70 here), and flags widen.
    result = run("issue-flags", Net(fastino={"production": 0.72}, liquid={"production": 0.95}))
    assert not result.disagreed
    assert result.answers["production"]["noul"] == 0.95
    result = run("issue-flags", Net(fastino={"production": 0.40}, liquid={"production": 0.90}))
    assert result.disagreed and result.boundary_flags == ("production",)
    result = run("issue-flags", Net(fastino={"production": 0.90}, liquid={"production": 0.01}))
    assert result.disagreed and result.boundary_flags == ("production",)
    # "Is it ready?" is permissive, so a second yes never raises the primary's answer.
    result = run("readiness", Net(liquid={"ready": 0.4}, fastino={"ready": 0.99}))
    assert result.answers["ready"]["noul"] == 0.4
    assert result.disagreed and result.escalate_to_operator

    # A vendor that echoes a key in its model name does not get it recorded.
    for echoed in (KEYS["typesafe"][1], f"jev-{KEYS['liquid'][1]}", "x" * 300, "a b"):
        result = run("dedupe", Net(typesafe={"_model": echoed}))
        assert result.model in ("[REDACTED]", "unrecognized")

    # Provenance stays off the verdict record.
    assert {"router_model", "confidence", "escalated_to", "boundary_flags", "decided_at"} <= set(
        result.provenance
    )

    with pytest.raises(ValueError, match="no such verb"):
        run("nonsense", Net())
    with pytest.raises(ValueError, match="pass questions"):
        run("sweep", Net())


def test_provider_failover_and_all_failed_router_unavailable_floor() -> None:
    chains = {
        "bucket": ("typesafe", "fastino", "liquid"),
        "triage": ("fastino", "liquid", "typesafe"),
        "preflight": ("liquid", "fastino", "typesafe"),
    }
    failures = {
        "http_429": lambda: _http_error(429),
        "http_503": lambda: _http_error(503),
        "timeout": lambda: TimeoutError("private detail"),
    }
    for verb, chain in chains.items():
        for reason, failure in failures.items():
            net = Net(**{chain[0]: failure()})
            result = run(verb, net, max_attempts=1)
            assert result.ok and result.provider == chain[1]
            assert result.failover_reason == f"{chain[0]}: {reason}"
            assert net.calls == list(chain[:2])
        net = Net(**{chain[0]: _http_error(503), chain[1]: _http_error(500)})
        result = run(verb, net, max_attempts=1)
        assert result.provider == chain[2]
        assert result.failover_reason == f"{chain[0]}: http_503; {chain[1]}: http_500"
        # A missing key costs no request.
        net = Net()
        result = run(verb, net, keys=chain[1:])
        assert (result.provider, net.calls) == (chain[1], [chain[1]])
        assert result.failover_reason == f"{chain[0]}: no_key"
        assert result.requests == 1

    # Retries inside one provider are counted.
    net = Net(fastino=_http_error(503))
    result = run("triage", net)
    assert net.calls == ["fastino"] * 3 + ["liquid"]
    assert result.requests == 4

    # An unusable model setting fails over. It is not replaced with another model.
    def bad_model(name: str) -> str | None:
        return "gpt-example" if name == "TYPESAFE_MODEL" else env()(name)

    net = Net()
    result = router.ask("bucket", {}, urlopen=net, getenv=bad_model)
    assert (result.provider, result.failover_reason) == ("fastino", "typesafe: config_error")

    # Tiers when providers answer.
    result = run("risk-tier", Net(fastino={"risk_tier": "tier-0"}))
    assert (result.risk_tier, result.boundary_flags) == ("tier-0", ())
    assert not result.escalate_to_operator
    ordinary = {"title": "Add pagination to the report list", "paths": ["app/report_list.py"]}
    result = run("risk-tier", Net(fastino={"risk_tier": "tier-1"}), state=ordinary)
    assert result.risk_tier == "tier-1"
    result = run(
        "risk-tier", Net(fastino={"risk_tier": "tier-0", "permissions": 0.9}, liquid={}),
        state=ordinary,
    )
    assert (result.risk_tier, result.boundary_flags) == ("tier-2", ("permissions",))
    assert result.answers["risk_tier"]["choice"] == "tier-2"
    assert result.answers["risk_tier"]["model_choice"] == "tier-0"

    # A pattern in the state decides even when every model is sure it is routine.
    matched = {
        "has_security": {"files": ["src/auth_handler.py"]},
        "credentials": {"title": "Rotate the deploy-free API key"},
        "permissions": {"body": "Adds an IAM role for the worker"},
        "production": {"paths": ["db/migrations/0004_add_column.sql"]},
        "destructive": {"body": "Drop the table left by the old importer"},
        "billing": {"title": "Update Stripe webhook retries"},
        "external_commitments": {"body": "Changes the SLA we publish"},
        "process_authority": {"files": [".github/CODEOWNERS"]},
    }
    assert set(matched) == set(router.BOUNDARY_FLAGS)
    down = {name: _http_error(503) for name in KEYS}
    for flag, state in matched.items():
        assert flag in router.mechanical_flags(state), flag
        result = run("risk-tier", Net(fastino={"risk_tier": "tier-0"}), state=state)
        assert result.risk_tier == "tier-2" and flag in result.boundary_flags
        result = run("risk-tier", Net(**down), state=state, max_attempts=1)
        assert (result.status, result.risk_tier) == ("router_unavailable", "tier-2")
        assert flag in result.boundary_flags
    assert router.mechanical_flags({"file": "authMiddleware.ts"}) == ("has_security",)
    for routine in ("Fix README typo", "Author a guide to tokens", "Improve product copy"):
        assert router.mechanical_flags({"title": routine}) == ()

    # Nobody answers: closed, never approving, and no lower than tier-1.
    net = Net(**down)
    result = run("risk-tier", net, max_attempts=1)
    assert (result.status, result.ok, result.risk_tier) == ("router_unavailable", False, "tier-1")
    assert result.answers == {} and result.escalate_to_operator
    assert net.calls == ["fastino", "liquid", "typesafe"]
    silent = Net()
    result = router.ask("risk-tier", {"title": "Fix README typo"}, urlopen=silent, getenv={}.get)
    assert (result.status, result.risk_tier, silent.calls) == ("router_unavailable", "tier-1", [])
    assert run("triage", Net(**down), max_attempts=1).risk_tier is None

    # A tier nobody can read is not evidence of routine work.
    result = run("risk-tier", Net(typesafe={"risk_tier": "tier-9"}), keys=("typesafe",))
    assert result.risk_tier == "tier-1" and result.escalate_to_operator


@pytest.mark.parametrize("useless", [
    {},
    {"risk_tier": None},
    {"risk_tier": {"type": "choice", "choice": "tier-9", "confidence": 0.99}},
    {"risk_tier": {"type": "noul", "noul": 0.9}, "production": {"type": "noul", "noul": "yes"}},
    {"unasked": {"type": "noul", "noul": 0.9}},
])
def test_a_reply_with_no_usable_answer_is_a_failed_attempt(useless: dict[str, Any]) -> None:
    # The only provider replies and answers nothing: an outage, not a tier-1 judgment.
    net = Net(typesafe={"_answers": useless})
    result = run("risk-tier", net, keys=("typesafe",))
    assert (result.status, result.ok, result.risk_tier) == ("router_unavailable", False, "tier-1")
    assert result.answers == {} and result.escalate_to_operator
    assert result.failover_reason == "fastino: no_key; liquid: no_key; typesafe: malformed"
    last = result.attempts[-1]
    assert (last.ok, last.status, last.reason, dict(last.answers)) == (
        False, "malformed", "malformed", {},
    )
    # It was a live request that used tokens, and both are still counted.
    assert (net.calls, result.requests) == (["typesafe"], 1)
    assert result.usage == {"input_tokens": 100, "output_tokens": 1}
    result = run(
        "risk-tier", Net(typesafe={"_answers": useless}), keys=("typesafe",),
        state={"title": "Rotate the API key"},
    )
    assert (result.status, result.risk_tier) == ("router_unavailable", "tier-2")

    # Another provider can still answer, whichever client read the useless reply.
    net = Net(fastino={"_answers": useless}, liquid={"risk_tier": "tier-0"})
    result = run("risk-tier", net)
    assert (result.ok, result.provider, result.risk_tier) == (True, "liquid", "tier-0")
    assert (net.calls, result.failover_reason) == (["fastino", "liquid"], "fastino: malformed")
    net = Net(typesafe={"_answers": useless}, fastino={"bucket": "later"})
    result = run("bucket", net)
    assert (result.ok, result.provider) == (True, "fastino")
    assert (net.calls, result.failover_reason) == (["typesafe", "fastino"], "typesafe: malformed")

    # As a second opinion it is a missing one, and it does not touch the first answer.
    net = Net(fastino={"risk_tier": ("tier-0", 0.7)}, typesafe={"_answers": useless})
    result = run("risk-tier", net, keys=("fastino", "typesafe"))
    assert net.calls == ["fastino", "typesafe"]
    assert (result.ok, result.risk_tier, result.combined_confidence) == (True, "tier-0", 0.7)
    assert result.second_opinion_unavailable and result.escalate_to_operator
    assert result.provenance["second_reason"] == "malformed"


@pytest.mark.parametrize("answers", [{}, None, []])
@pytest.mark.parametrize("provider", ["typesafe", "fastino", "liquid"])
def test_a_malformed_reply_keeps_its_usage_on_the_failed_attempt(
    provider: str, answers: Any
) -> None:
    result = run("risk-tier", Net(**{provider: {"_answers": answers}}), keys=(provider,))
    failed = next(a for a in result.attempts if a.provider == provider)
    assert (failed.ok, failed.reason, failed.requests) == (False, "malformed", 1)
    assert dict(failed.usage) == {"input_tokens": 100, "output_tokens": 1}
    assert result.usage == {"input_tokens": 100, "output_tokens": 1}
    # A refusal reports no usage, and still shows none.
    result = run("risk-tier", Net(**{provider: _http_error(400)}), keys=(provider,))
    failed = next(a for a in result.attempts if a.provider == provider)
    assert (failed.reason, dict(failed.usage)) == ("http_400", {})


@pytest.mark.parametrize("provider", ["typesafe", "fastino", "liquid"])
def test_a_number_too_large_for_a_float_is_unusable_not_a_crash(provider: str) -> None:
    huge = 10**400
    for verb, answers in (
        ("journal-nudge", {"_all": {"type": "noul", "noul": huge}}),
        ("bucket", {"bucket": {"type": "choice", "choice": "later", "confidence": huge}}),
    ):
        questions = VERBS[verb].question_set()
        reply = {key: answers.get(key, answers.get("_all")) for key in questions}
        result = run(verb, Net(**{provider: {"_answers": reply}}), keys=(provider,))
        assert result.escalate_to_operator
        assert result.usage == {"input_tokens": 100, "output_tokens": 1}
    scored = {"type": "score", "criteria": {"0": "low", "1": "high"}}
    assert router._normalize({"type": "score", "score": huge}, scored) == {"type": "score"}


@pytest.mark.parametrize("useless", [{}, {"bucket": None}, {"bucket": {"type": "choice"}}])
def test_a_cached_reply_with_no_usable_answer_is_asked_again(
    useless: dict[str, Any], tmp_path: Path
) -> None:
    only = {"keys": ("typesafe",), "cache_dir": tmp_path}
    assert run("bucket", Net(typesafe={"_answers": useless}), **only).ok is False
    # The provider has recovered. The bad reply in the cache must not hide that.
    net = Net(typesafe={"bucket": "later"})
    result = run("bucket", net, **only)
    assert (result.ok, result.answers["bucket"]["choice"]) == (True, "later")
    assert (net.calls, result.requests) == (["typesafe"], 1)
    # Still failing: one live request, reported as such.
    net = Net(typesafe={"_answers": useless})
    result = run("bucket", net, **only, state={"title": "another"})
    result = run("bucket", net, **only, state={"title": "another"})
    assert (result.status, result.requests, len(net.calls)) == ("router_unavailable", 1, 2)


def test_a_usable_answer_without_a_confidence_is_still_an_answer() -> None:
    net = Net(typesafe={"risk_tier": ("tier-0", None)})
    result = run("risk-tier", net, keys=("typesafe",))
    assert (result.status, result.ok, result.risk_tier) == ("ok", True, "tier-0")
    assert result.missing_confidence and result.escalate_to_operator


def test_provider_max_attempts_limits_only_the_named_provider() -> None:
    down = {name: _http_error(429) for name in KEYS}
    net = Net(**down)
    result = run("bucket", net, provider_max_attempts={"fastino": 1})
    assert net.calls == ["typesafe"] * 3 + ["fastino"] + ["liquid"] * 3
    assert result.requests == 7
    net = Net(**down)
    run("bucket", net, max_attempts=2, provider_max_attempts={"fastino": 1})
    assert net.calls == ["typesafe"] * 2 + ["fastino"] + ["liquid"] * 2


def test_router_runs_from_the_reviews_bundle() -> None:
    """The bundled copy resolves its siblings from its own directory."""
    bundled = REPO_ROOT / "plugins/reviews/runtime/_bundled"
    for name in ("decision_router", "decision_eval"):
        spec = importlib.util.spec_from_file_location(f"bundled_{name}", bundled / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        sibling = module.jev_verbs.__file__
        assert Path(sibling).parent == bundled
