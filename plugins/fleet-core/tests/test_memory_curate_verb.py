"""Tests for the ``memory-curate`` decision-router verb (issue #440).

No test here touches the network. Every HTTP client in ``fleet_commons`` sends
through ``urllib``'s opener, so one fake stands in there for all three vendors
and tells them apart by host. The Python calls and the command line therefore run
the same code they run in production, with no injected seams.
"""

from __future__ import annotations

import builtins
import email.message
import importlib.util
import io
import json
import math
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "plugins/fleet-core/scripts"


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


jev = _load("jev_cli_memory_curate", SCRIPTS / "jev.py")
router = jev.decision_router
jev_verbs = router.jev_verbs

VERB = "memory-curate"
DURABLE_CLASSES = (
    "operator_preference",
    "architecture_decision",
    "root_cause_fix",
    "repo_constraint",
)
MEMORY_CLASSES = (*DURABLE_CLASSES, "ephemeral_noise")
VERDICT_KEYS = (
    "promote",
    "disposition",
    "memory_class",
    "durability_score",
    "contradicts_prior",
    "router_model",
)
FASTINO_MODEL = "fastino/GLiDE"
LIQUID_MODEL = "d1.3-ultra"
TYPESAFE_MODEL = "jev-1.16.0"
MODELS = {"fastino": FASTINO_MODEL, "liquid": LIQUID_MODEL, "typesafe": TYPESAFE_MODEL}
HOSTS = {"api.fastino.ai": "fastino", "api.liquid.ai": "liquid", "api.typesafe.ai": "typesafe"}
KEYS = {
    "fastino": ("FASTINO_API_KEY", "SENTINEL-fastino-440a"),
    "liquid": ("LIQUID_API_KEY", "SENTINEL-liquid-440b"),
    "typesafe": ("TYPESAFE_API_KEY", "SENTINEL-typesafe-440c"),
}
#: A provider scripted as DOWN answers HTTP 503.
DOWN = None


def say(
    *,
    durable: float = 0.97,
    contradicts: float = 0.02,
    memory_class: str = "architecture_decision",
    class_confidence: float | None = 0.95,
    omit: tuple[str, ...] = (),
) -> dict[str, Any]:
    """One provider's reply. A yes/no confidence is ``abs(p - 0.5) * 2``."""
    chosen: dict[str, Any] = {"type": "choice", "choice": memory_class}
    if class_confidence is not None:
        chosen["confidence"] = class_confidence
    answers = {
        "durable_worthy": {"type": "noul", "noul": durable},
        "contradicts_prior": {"type": "noul", "noul": contradicts},
        "memory_class": chosen,
    }
    return {key: value for key, value in answers.items() if key not in omit}


NOISE = say(durable=0.03, memory_class="ephemeral_noise")


class Wire:
    """Scripted vendors behind the real HTTP clients.

    ``script`` maps a provider to its reply. ``items`` maps a marker found in the
    request body to a script of its own, which is how a batch gets one script per
    item. A provider missing from the script in force is DOWN.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.script: dict[str, Any] = {}
        self.items: dict[str, dict[str, Any]] = {}
        self.sent: list[tuple[str, str]] = []  # (provider, request body)

        def _open(_opener: Any, request: Any, *_args: Any, **_kwargs: Any) -> io.BytesIO:
            return self._reply(request)

        monkeypatch.setattr(urllib.request.OpenerDirector, "open", _open)

    def _reply(self, request: Any) -> io.BytesIO:
        provider = next(name for host, name in HOSTS.items() if host in request.full_url)
        body = request.data.decode()
        self.sent.append((provider, body))
        script = next(
            (value for marker, value in self.items.items() if marker in body), self.script
        )
        answers = script.get(provider, DOWN)
        if answers is DOWN:
            headers = email.message.Message()
            headers["Retry-After"] = "0.001"  # keeps the retries quick; 0 counts as no hint
            raise urllib.error.HTTPError(request.full_url, 503, "down", headers, io.BytesIO(b""))
        reply = {
            "model": MODELS[provider],
            "answers": answers,
            "usage": {"input_tokens": 100, "output_tokens": 1},
        }
        return io.BytesIO(json.dumps(reply).encode())

    def reset(self, **script: Any) -> None:
        self.script, self.items = script, {}
        self.sent.clear()

    def keys(self, *providers: str) -> None:
        """Configure exactly these providers. With no argument, none of them."""
        for name, (env_name, value) in KEYS.items():
            if name in providers:
                self.monkeypatch.setenv(env_name, value)
            else:
                self.monkeypatch.delenv(env_name, raising=False)

    def providers(self, marker: str = "") -> list[str]:
        """Who was asked, in order, with one provider's retries counted once."""
        seen: list[str] = []
        for provider, body in self.sent:
            if marker in body and (not seen or seen[-1] != provider):
                seen.append(provider)
        return seen


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Wire:
    """No network, no real key and no real home directory."""
    for name in list(os.environ):
        if name.startswith(("FASTINO_", "LIQUID_", "TYPESAFE_", "INFIQUETRA_TYPESAFE_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("INFIQUETRA_TYPESAFE_TRANSPORT", "urllib")
    fake = Wire(monkeypatch)
    fake.keys(*KEYS)
    return fake


def as_dict(value: Any) -> dict[str, Any]:
    """A result as a mapping, whether the call returns a dict or a result object."""
    return dict(value) if isinstance(value, Mapping) else value.to_dict()


def verdict(value: Any) -> dict[str, Any]:
    payload = as_dict(value)
    missing = [key for key in VERDICT_KEYS if key not in payload]
    assert not missing, f"verdict keys missing: {missing}"
    return {key: payload[key] for key in VERDICT_KEYS}


def expected(
    disposition: str,
    memory_class: str | None,
    score: float,
    model: str | None,
    *,
    contradicts: bool = False,
) -> dict[str, Any]:
    return {
        "promote": disposition == "promote",
        "disposition": disposition,
        "memory_class": memory_class,
        "durability_score": score,
        "contradicts_prior": contradicts,
        "router_model": model,
    }


OUTAGE = expected("router_unavailable", None, 0.0, None)


def curate(state: Any | None = None) -> dict[str, Any]:
    default = {"takeaway": "The router fails closed when no provider answers."}
    return as_dict(router.ask_memory_curate(default if state is None else state))


def cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    try:
        code = jev.main(list(argv))
    except SystemExit as exit_:
        code = int(exit_.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_memory_curate_verb_registered_in_verbs_and_routes_and_synced_across_bundles() -> None:
    assert VERB in jev_verbs.VERBS
    assert VERB in router.ROUTES
    entry = jev_verbs.VERBS[VERB]
    assert (entry.confidence_floor, entry.auto_floor) == (0.60, 0.80)
    questions = entry.question_set()
    assert {key: question["type"] for key, question in questions.items()} == {
        "durable_worthy": "noul",
        "contradicts_prior": "noul",
        "memory_class": "choice",
    }
    assert set(questions["memory_class"]["criteria"]) == set(MEMORY_CLASSES)

    policy = jev_verbs.MEMORY_CURATION_POLICY
    assert "Personal" in policy
    assert any(
        isinstance(question["instructions"], Mapping)
        and question["instructions"].get("policy") == policy
        for question in questions.values()
    )

    route = router.ROUTES[VERB]
    assert route.chain == (router.FASTINO, router.LIQUID, router.TYPESAFE)
    assert route.second == (router.LIQUID, router.FASTINO, router.TYPESAFE)

    for relative in (
        "plugins/mission-control/scripts/_bundled/jev_verbs.py",
        "plugins/reviews/runtime/_bundled/jev_verbs.py",
    ):
        bundled = _load(f"bundled_{relative.split('/')[1]}_jev_verbs", REPO_ROOT / relative)
        assert VERB in bundled.VERBS, relative
        assert bundled.VERBS[VERB].question_set() == questions, relative
        assert bundled.MEMORY_CURATION_POLICY == policy, relative
    bundled_router = _load(
        "bundled_reviews_decision_router",
        REPO_ROOT / "plugins/reviews/runtime/_bundled/decision_router.py",
    )
    assert VERB in bundled_router.ROUTES

    check = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/bundle_fleet_module.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, check.stdout + check.stderr


def test_memory_curate_classifies_ephemeral_cli_chatter_as_non_durable(wire: Wire) -> None:
    chatter = {"takeaway": "$ ls -la\ntotal 48\ndrwxr-xr-x 2 agent agent 4096 ."}

    # A confident primary alone is enough to drop it.
    wire.reset(fastino=NOISE)
    result = curate(chatter)
    assert result["status"] == "ok"
    assert verdict(result) == expected("ephemeral_noise", "ephemeral_noise", 0.94, FASTINO_MODEL)
    assert wire.providers() == ["fastino"]

    # Two providers that agree, confidently, never promote it. Either negative signal suffices.
    for durable, memory_class in (
        (0.03, "ephemeral_noise"),
        (0.03, "root_cause_fix"),
        (0.97, "ephemeral_noise"),
    ):
        # A possible contradiction is what brings in the second provider here.
        both = say(durable=durable, memory_class=memory_class, contradicts=0.95)
        wire.reset(fastino=both, liquid=both)
        shown = verdict(curate(chatter))
        assert wire.providers() == ["fastino", "liquid"], (durable, memory_class)
        assert (shown["promote"], shown["disposition"]) == (False, "ephemeral_noise")
        assert shown["router_model"] == f"{FASTINO_MODEL}+{LIQUID_MODEL}"


def test_memory_curate_escalates_below_080_to_second_opinion_and_drops_below_060_headless_without_operator(  # noqa: E501
    wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _no_operator(*_args: Any) -> str:
        raise AssertionError("a headless curation asked a person")

    monkeypatch.setattr(builtins, "input", _no_operator)
    both_models = f"{FASTINO_MODEL}+{LIQUID_MODEL}"

    # What brings in the second opinion, and what does not.
    for reply, second in (
        (say(), False),
        (say(class_confidence=0.80), False),
        (say(class_confidence=0.79), True),
        (say(memory_class="operator_preference"), True),
        (say(contradicts=0.05), False),
        (say(contradicts=0.35), True),
        # Every confidence is at least 0.80 here, so only the raw probability can escalate.
        (say(contradicts=0.95), True),
    ):
        wire.reset(fastino=reply, liquid=reply)
        curate()
        assert wire.providers() == (["fastino", "liquid"] if second else ["fastino"]), reply

    # Affirmative agreement promotes. Agreement keeps the higher confidence.
    wire.reset(
        fastino=say(durable=0.85, memory_class="repo_constraint", class_confidence=0.75),
        liquid=say(durable=0.95, memory_class="repo_constraint", class_confidence=0.92),
    )
    assert verdict(curate()) == expected("promote", "repo_constraint", 0.9, both_models)
    # Exactly 0.60 is enough.
    edge = say(durable=0.80)
    wire.reset(fastino=edge, liquid=edge)
    assert verdict(curate()) == expected("promote", "architecture_decision", 0.6, both_models)
    # A confirmed contradiction still promotes, and says so.
    contradiction = say(contradicts=0.95, memory_class="root_cause_fix")
    wire.reset(fastino=contradiction, liquid=contradiction)
    assert verdict(curate()) == expected(
        "promote", "root_cause_fix", 0.9, both_models, contradicts=True
    )
    # An operator preference confirmed by the second opinion.
    preference = say(memory_class="operator_preference")
    wire.reset(fastino=preference, liquid=preference)
    assert verdict(curate()) == expected("promote", "operator_preference", 0.94, both_models)

    # Everything below is held, not counted as noise.
    held: dict[str, dict[str, Any]] = {
        "disputed negative": {
            "fastino": say(durable=0.15), "liquid": say(durable=0.95),
        },
        "confident disputed negative": {
            "fastino": say(durable=0.03, contradicts=0.95),
            "liquid": say(durable=0.97, contradicts=0.95),
        },
        "below the floor after arbitration": {
            "fastino": say(class_confidence=0.50), "liquid": say(class_confidence=0.59),
        },
        # Fastino and Liquid refuse a reply that omits a question, and the call fails over.
        # TypeSafe accepts one, so a partial judgment can only arrive through it.
        "answered only in part": {
            name: say(omit=("memory_class",)) for name in KEYS
        },
        "second opinion answered in part": {
            "fastino": say(class_confidence=0.75), "liquid": say(omit=("durable_worthy",)),
        },
        "no final confidence": {
            "fastino": say(class_confidence=None), "liquid": say(class_confidence=None),
        },
        "second opinion down": {"fastino": say(class_confidence=0.75), "liquid": DOWN},
        # The router's own agreement test cuts at the verb's floor (0.60), where these two
        # sit on one side. Durability cuts at 0.50, where they disagree.
        "split around 0.50": {"fastino": say(durable=0.55), "liquid": say(durable=0.05)},
    }
    for label, script in held.items():
        wire.reset(**script)
        shown = verdict(curate())
        assert (shown["promote"], shown["disposition"]) == (False, "below_confidence_floor"), label
    wire.reset(**held["no final confidence"])
    assert verdict(curate())["durability_score"] == 0.0

    # A required second opinion that nobody can give is held at any confidence.
    wire.keys("fastino")
    wire.reset(fastino=preference)
    assert verdict(curate()) == expected(
        "below_confidence_floor", "operator_preference", 0.94, FASTINO_MODEL
    )
    assert wire.providers() == ["fastino"]

    # The precedence on its own, top to bottom.
    def judged(**fields: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "verb": VERB,
            "status": "ok",
            "provider": "fastino",
            "model": FASTINO_MODEL,
            "answers": say(),
            "combined_confidence": 0.9,
        }
        result = router.RouterResult(**{**base, **fields})
        return verdict(router.curate_verdict(result, headless=True))

    negative = say(durable=0.03, memory_class="ephemeral_noise")
    for omitted in ("durable_worthy", "memory_class"):
        shown = judged(answers=say(omit=(omitted,)))
        assert (shown["promote"], shown["disposition"]) == (False, "below_confidence_floor")
    assert judged(status="router_unavailable", disagreed=True) == OUTAGE
    for fields in (
        {"disagreed": True},
        {"second_opinion_unavailable": True},
        {"combined_confidence": 0.5999},
        {"combined_confidence": None},
        {"combined_confidence": math.nan},
        {"combined_confidence": math.inf},
    ):
        for answers in (say(), negative):
            shown = judged(answers=answers, **fields)
            assert (shown["promote"], shown["disposition"]) == (False, "below_confidence_floor")
    for unusable in (None, math.nan, math.inf):
        assert judged(combined_confidence=unusable)["durability_score"] == 0.0
    assert judged(answers=negative)["disposition"] == "ephemeral_noise"
    assert judged(answers=say(durable=0.49))["disposition"] == "ephemeral_noise"
    assert judged(answers=say(durable=0.50))["disposition"] == "promote"
    assert judged(answers=say(contradicts=0.49))["contradicts_prior"] is False
    assert judged(answers=say(contradicts=0.50))["contradicts_prior"] is True
    assert judged(combined_confidence=0.6)["disposition"] == "promote"
    assert judged(combined_confidence=0.912345)["durability_score"] == 0.9123


def test_memory_curate_batch_prefilter_routes_high_volume_sweeps_via_typesafe_jev(
    wire: Wire, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # Built at run time so that no credential-shaped literal sits in the repository.
    token = "ghp_" + "a1B2c3D4" * 5
    named = "SENTINEL-named-secret-440"
    markers = ("ITEM-NOISE", "ITEM-DURABLE", "ITEM-UNSURE", "ITEM-CONTRADICTS",
               "ITEM-NOPREFILTER", "ITEM-OUTAGE")
    states = [
        {"takeaway": f"{marker} pushed with {token}", "api_key": named} for marker in markers
    ]
    preference = say(memory_class="operator_preference")
    scripts: dict[str, dict[str, Any]] = {
        "ITEM-NOISE": {"typesafe": NOISE},
        "ITEM-DURABLE": {"typesafe": say(), "fastino": say()},
        "ITEM-UNSURE": {
            "typesafe": say(durable=0.03, memory_class="ephemeral_noise", class_confidence=0.6),
            "fastino": preference,
            "liquid": preference,
        },
        "ITEM-CONTRADICTS": {
            "typesafe": say(durable=0.03, memory_class="ephemeral_noise", contradicts=0.95),
            "fastino": NOISE,
        },
        "ITEM-NOPREFILTER": {"fastino": say(memory_class="root_cause_fix")},
        "ITEM-OUTAGE": {},
    }
    want = [
        expected("ephemeral_noise", "ephemeral_noise", 0.94, TYPESAFE_MODEL),
        expected("promote", "architecture_decision", 0.94, FASTINO_MODEL),
        expected("promote", "operator_preference", 0.94, f"{FASTINO_MODEL}+{LIQUID_MODEL}"),
        expected("ephemeral_noise", "ephemeral_noise", 0.94, FASTINO_MODEL),
        expected("promote", "root_cause_fix", 0.94, FASTINO_MODEL),
        OUTAGE,
    ]
    routes = {
        "ITEM-NOISE": ["typesafe"],
        "ITEM-DURABLE": ["typesafe", "fastino"],
        "ITEM-UNSURE": ["typesafe", "fastino", "liquid"],
        "ITEM-CONTRADICTS": ["typesafe", "fastino"],
        "ITEM-NOPREFILTER": ["typesafe", "fastino"],
    }

    def check(batch: dict[str, Any]) -> None:
        assert batch["status"] == "ok"
        items = [as_dict(item) for item in batch["items"]]
        assert [verdict(item) for item in items] == want
        assert [item["status"] for item in items] == ["ok"] * 5 + ["router_unavailable"]
        for marker, route in routes.items():
            assert wire.providers(marker) == route, marker
        assert wire.providers("ITEM-OUTAGE")[:3] == ["typesafe", "fastino", "liquid"]
        for provider, body in wire.sent:
            assert token not in body and named not in body, provider
            assert "[REDACTED]" in body, provider

    wire.items = scripts
    check(as_dict(router.ask_batch(VERB, states)))

    state_file = tmp_path / "states.json"
    state_file.write_text(json.dumps(states), encoding="utf-8")
    for source in (("--state", json.dumps(states)), ("--state-file", str(state_file))):
        wire.sent.clear()
        code, out, err = cli(capsys, VERB, "--batch", *source)
        assert code == 0, err
        check(json.loads(out))

    # The single-item command line carries the same six keys.
    wire.reset(fastino=say())
    code, out, err = cli(capsys, VERB, "--state", json.dumps(states[1]))
    assert code == 0, err
    assert verdict(json.loads(out)) == want[1]
    assert verdict(curate(states[1])) == want[1]

    # An empty batch is a success with nothing in it, and costs nothing.
    wire.reset()
    empty = as_dict(router.ask_batch(VERB, []))
    assert (empty["status"], list(empty["items"])) == ("ok", [])
    code, out, err = cli(capsys, VERB, "--batch", "--state", "[]")
    assert code == 0, err
    assert (json.loads(out)["status"], json.loads(out)["items"]) == ("ok", [])
    assert wire.sent == []

    # State that is not JSON is a usage error, and no provider is called. Python's decoder
    # accepts the last three constants, and JSON does not have them.
    constants = tmp_path / "constants.json"
    constants.write_text('[{"takeaway": "x", "prior": [-Infinity]}]', encoding="utf-8")
    for argv in (
        (VERB, "--state", "{not json"),
        (VERB, "--batch", "--state", "[{"),
        (VERB, "--state", '{"takeaway":NaN}'),
        (VERB, "--batch", "--state", '[{"takeaway":Infinity}]'),
        (VERB, "--batch", "--state-file", str(constants)),
    ):
        code, out, err = cli(capsys, *argv)
        assert (code, out) == (2, ""), argv
        assert "not valid JSON" in err
    assert wire.sent == []


@pytest.mark.parametrize(
    ("screen", "disputed"),
    [
        (
            say(durable=0.15, memory_class="ephemeral_noise", class_confidence=0.75),
            ["durable_worthy", "memory_class"],
        ),
        (
            say(durable=0.03, memory_class="ephemeral_noise", contradicts=0.40),
            ["durable_worthy", "memory_class"],
        ),
        (say(contradicts=0.97), ["contradicts_prior"]),
    ],
    ids=["not durable", "not durable, possible contradiction", "durable, contradiction"],
)
def test_memory_curate_batch_holds_an_item_whose_screening_answer_conflicts(
    wire: Wire, capsys: pytest.CaptureFixture[str], screen: dict[str, Any], disputed: list[str]
) -> None:
    state = {"takeaway": "The router fails closed when no provider answers."}

    def check(batch: dict[str, Any]) -> None:
        (item,) = batch["items"]
        assert verdict(item) == expected(
            "below_confidence_floor", "architecture_decision", 0.94, FASTINO_MODEL
        )
        assert (item["disagreed"], item["escalate_to_operator"]) == (True, True)
        assert item["disagreements"] == disputed
        assert wire.providers() == ["typesafe", "fastino"]

    # Fastino alone is confident enough to promote, and TypeSafe said otherwise.
    wire.reset(typesafe=screen, fastino=say())
    check(router.ask_batch(VERB, [state]))
    wire.sent.clear()
    code, out, err = cli(capsys, VERB, "--batch", "--state", json.dumps([state]))
    assert code == 0, err
    check(json.loads(out))

    # A second provider that sides with Fastino settles it, two against one.
    sure = say(memory_class="operator_preference")
    wire.reset(typesafe=screen, fastino=sure, liquid=sure)
    (item,) = router.ask_batch(VERB, [state])["items"]
    assert (item["promote"], item["disagreed"]) == (True, False)

    # A screening answer with nothing in it for a question is not a conflict.
    wire.reset(typesafe=say(omit=tuple(disputed)), fastino=say())
    (item,) = router.ask_batch(VERB, [state])["items"]
    assert (item["promote"], item["disagreed"]) == (True, False)


@pytest.mark.parametrize(
    ("state", "lost"),
    [
        ({"takeaway": f"{'a ' * 30_000}LOST-MARKER{' b' * 30_000}"}, "LOST-MARKER"),
        (
            {
                "takeaway": "Deploys run on Fridays.",
                "prior": [f"Memory {n}. {'c ' * 90}" for n in range(900)]
                + ["LOST-MARKER: deploys never run on Fridays."],
            },
            "LOST-MARKER",
        ),
    ],
    ids=["takeaway over 100 KB", "prior list elided"],
)
def test_memory_curate_holds_a_takeaway_no_provider_saw_in_full(
    wire: Wire,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    state: dict[str, Any],
    lost: str,
) -> None:
    assert len(json.dumps(state)) > 100_000
    one, many = tmp_path / "one.json", tmp_path / "many.json"
    one.write_text(json.dumps(state), encoding="utf-8")
    many.write_text(json.dumps([state]), encoding="utf-8")

    # A confident yes is held, and so is a confident no: neither judged the whole text.
    for reply in (say(), NOISE):
        wire.reset(typesafe=reply, fastino=reply, liquid=reply)
        results = [curate(state), *router.ask_batch(VERB, [state])["items"]]
        code, out, err = cli(capsys, VERB, "--state-file", str(one))
        assert code == 0, err
        results.append(json.loads(out))
        code, out, err = cli(capsys, VERB, "--batch", "--state-file", str(many))
        assert code == 0, err
        results.extend(json.loads(out)["items"])
        assert len(results) == 4
        for result in results:
            assert (result["promote"], result["disposition"]) == (False, "below_confidence_floor")
            assert result["truncation"]
        assert wire.sent and not any(lost in body for _provider, body in wire.sent)


def test_memory_curate_counts_shortening_only_for_a_provider_that_answered() -> None:
    def judged(*attempts: Any) -> str:
        result = router.RouterResult(
            verb=VERB, status="ok", model=FASTINO_MODEL, answers=say(),
            combined_confidence=0.9, attempts=attempts,
        )
        return router.curate_verdict(result)["disposition"]

    def attempt(role: str, *, ok: bool = True, cut: bool = False) -> Any:
        return router.Attempt(
            provider="fastino", role=role, ok=ok, status="ok" if ok else "error",
            truncation=("abridge_long_strings",) if cut else (),
        )

    assert judged(attempt("primary")) == "promote"
    for role in ("primary", "failover"):
        assert judged(attempt(role, cut=True)) == "below_confidence_floor"
    for role in ("second_opinion", "prefilter"):
        assert judged(attempt("primary"), attempt(role, cut=True)) == "below_confidence_floor"
        assert judged(attempt("primary"), attempt(role, ok=False, cut=True)) == "promote"


@pytest.mark.parametrize("cause", ["every provider 503", "no provider configured"])
def test_memory_curate_returns_router_unavailable_fail_closed_when_providers_fail(
    wire: Wire, capsys: pytest.CaptureFixture[str], cause: str
) -> None:
    configured = cause == "every provider 503"
    wire.keys(*(KEYS if configured else ()))
    state = {"takeaway": "Ceph disks are defined per host."}

    def check(payload: Any) -> None:
        assert as_dict(payload)["status"] == "router_unavailable"
        assert verdict(payload) == OUTAGE

    check(curate(state))
    code, out, _err = cli(capsys, VERB, "--state", json.dumps(state))
    assert code != 0
    check(json.loads(out))

    for item in as_dict(router.ask_batch(VERB, [state, state]))["items"]:
        check(item)
    _code, out, _err = cli(capsys, VERB, "--batch", "--state", json.dumps([state, state]))
    items = json.loads(out)["items"]
    assert len(items) == 2
    for item in items:
        check(item)

    assert bool(wire.sent) is configured
