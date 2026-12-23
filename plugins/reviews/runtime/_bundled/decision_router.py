# --- generated bundle stamp: do not edit ---
# generated-by: scripts/bundle_fleet_module.py
# source-version: 0.37.1
# source-commit: authored
# source-path: scripts/fleet_commons/decision_router.py
# source-sha256: 3b8723214ee91d18c4aa4d3dbb2caf35bb3a489430ba61e44e63da949c7b47c5
# output-sha256: 3b8723214ee91d18c4aa4d3dbb2caf35bb3a489430ba61e44e63da949c7b47c5
# --- end generated bundle stamp ---
"""Route each judgment verb across three System One providers (issue #438).

Every verb in ``jev_verbs`` and the sweep has a primary provider matched to its
strengths, an ordered fallback chain, and an ordered list of providers that may
give a second opinion. One call to :func:`ask` does the whole cascade:

1. Ask the primary, failing over in order when a provider cannot answer.
2. Ask a different provider for a second opinion when the lowest confidence is
   below 0.80 or missing, or when a boundary flag's yes probability is 0.35 or
   more. ``memory-curate`` has two triggers of its own, listed below.
3. Combine the two answers. Risk and safety answers only ever widen.
4. Set ``escalate_to_operator`` when the answers disagree, when a required
   second opinion could not be had, when a confidence is missing, or when the
   combined confidence is below 0.60.

Four properties this module exists to guarantee:

* **No provider confirms itself.** The second opinion never goes to the provider
  that answered, including when it answered as a fallback.
* **Failure is closed.** When no provider answers, ``status`` is
  ``router_unavailable``, ``ok`` is false, and ``risk_tier`` is ``tier-1``, or
  ``tier-2`` when a pattern in the state matches a boundary.
* **A pattern match cannot be argued away.** For ``risk-tier`` the regular
  expressions below set a floor that no model answer lowers.
* **Nothing here carries a key.** Results hold provider names, model names,
  numbers and reason codes. Vendor text is checked before it is kept.

A yes/no answer has two numbers that must not be confused. Its raw probability
``p`` is compared with 0.35 and with the verb's floor. Its confidence,
``abs(p - 0.5) * 2``, is compared with 0.80 and 0.60.

``memory-curate`` runs with nobody present to take an escalation, so
:func:`curate_verdict` turns its result into promote, hold or drop.
:func:`ask_memory_curate` judges one takeaway and :func:`ask_batch` a list. Its
yes/no answers are cut at 0.50, and it also asks for a second opinion on an
operator preference or a contradiction probability of 0.35 or more.

Standard library only. Siblings load from this file's directory, so the module
works in ``fleet_commons/`` and in any generated ``_bundled/`` copy.
"""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any


def _load_sibling(name: str):
    """Load ``<this file's directory>/<name>.py``."""
    import importlib.util
    import sys
    from pathlib import Path

    sibling_dir = Path(__file__).resolve().parent
    cache_key = f"_fleet_commons_{name}@{sibling_dir}"
    cached = sys.modules.get(cache_key)
    if cached is not None:
        return cached
    module_path = sibling_dir / f"{name}.py"
    if not module_path.is_file():
        raise RuntimeError(f"fleet-commons: module {name!r} not found at {module_path}")
    spec = importlib.util.spec_from_file_location(cache_key, module_path)
    if spec is None or spec.loader is None:  # pragma: no cover - importlib internal failure
        raise RuntimeError(f"fleet-commons: importlib could not load {module_path}")
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[cache_key] = loaded
    try:
        spec.loader.exec_module(loaded)
    except BaseException:
        sys.modules.pop(cache_key, None)
        raise
    return loaded


typesafe_client = _load_sibling("typesafe_client")
systemone_client = _load_sibling("systemone_client")
jev_verbs = _load_sibling("jev_verbs")
jev_widen = _load_sibling("jev_widen")

FASTINO = systemone_client.PROVIDER_FASTINO
LIQUID = systemone_client.PROVIDER_LIQUID
TYPESAFE = systemone_client.PROVIDER_TYPESAFE

STATUS_OK = typesafe_client.STATUS_OK
STATUS_MALFORMED = typesafe_client.STATUS_MALFORMED
STATUS_UNAVAILABLE = "router_unavailable"

SWEEP_VERB = "sweep"
RISK_VERB = "risk-tier"
RISK_KEY = "risk_tier"
CURATE_VERB = "memory-curate"

# --------------------------------------------------------------------------- #
# Thresholds
# --------------------------------------------------------------------------- #

#: Confidence below this asks for a second opinion.
SECOND_OPINION_CONFIDENCE = 0.80
#: A boundary flag's raw yes probability at or above this asks for one too.
BOUNDARY_TRIGGER_PROBABILITY = 0.35
#: Combined confidence below this goes to the operator.
OPERATOR_CONFIDENCE = 0.60
#: The yes/no threshold for the sweep, which has no registry entry.
DEFAULT_THRESHOLD = 0.60
#: ``memory-curate`` reads a yes/no answer as yes from here, not from its confidence floor.
#: Cut at the floor, 0.55 and 0.05 would both be "no" and two opposed answers would agree.
CURATION_YES_PROBABILITY = 0.50
#: ``memory-curate`` asks for a second opinion at this raw probability of a contradiction.
CONTRADICTION_TRIGGER_PROBABILITY = 0.35
#: Per-provider retry deadline, so a full fallback chain stays bounded.
PROVIDER_DEADLINE_SECONDS = 30.0

# ``abs(p - 0.5) * 2`` leaves noise in the last bits of a float. Twelve places
# removes it without moving any value a vendor reports across a threshold.
_CONFIDENCE_PLACES = 12

# --------------------------------------------------------------------------- #
# Routing
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Route:
    """The primary provider, then its fallbacks, and who may give a second opinion."""

    chain: tuple[str, ...]
    second: tuple[str, ...]


_HIGH_VOLUME = Route(chain=(TYPESAFE, FASTINO, LIQUID), second=(LIQUID, FASTINO, TYPESAFE))
_STRUCTURED = Route(chain=(FASTINO, LIQUID, TYPESAFE), second=(LIQUID, FASTINO, TYPESAFE))
_READINESS = Route(chain=(LIQUID, FASTINO, TYPESAFE), second=(FASTINO, LIQUID, TYPESAFE))

ROUTES: Mapping[str, Route] = {
    "journal-nudge": _HIGH_VOLUME,
    "journal-route": _HIGH_VOLUME,
    "bucket": _HIGH_VOLUME,
    "dedupe": _HIGH_VOLUME,
    "status": _HIGH_VOLUME,
    "roster-check": _HIGH_VOLUME,
    SWEEP_VERB: _HIGH_VOLUME,
    "triage": _STRUCTURED,
    "tier": _STRUCTURED,
    RISK_VERB: _STRUCTURED,
    "issue-flags": _STRUCTURED,
    "qa-strategies": _STRUCTURED,
    "lenses": _STRUCTURED,
    "consequence": _STRUCTURED,
    "handoff-check": _STRUCTURED,
    CURATE_VERB: _STRUCTURED,
    "readiness": _READINESS,
    "preflight": _READINESS,
}

# --------------------------------------------------------------------------- #
# Severity
# --------------------------------------------------------------------------- #

APPROVAL_BOUNDARIES = (
    "production",
    "destructive",
    "credentials",
    "permissions",
    "billing",
    "external_commitments",
    "process_authority",
)
BOUNDARY_FLAGS = ("has_security", *APPROVAL_BOUNDARIES)

RISK_TIERS = ("tier-0", "tier-1", "tier-2")

_CONSEQUENCE_GROUPS = (
    ("costs-future-work", "style"),
    ("fails-loudly-and-recoverably", "misleads-a-person"),
    (
        "data-lost-or-corrupted",
        "money-or-resources-wrongly-moved",
        "security-boundary-crossed",
        "two-holders-of-one-exclusive-thing",
        "wrong-result-reported-as-success",
        "required-behaviour-missing",
        "break-in-supported-use",
    ),
)

#: Question key -> option -> rank. A choice question not listed here is unordered.
SEVERITY: Mapping[str, Mapping[str, int]] = {
    RISK_KEY: {name: rank for rank, name in enumerate(RISK_TIERS)},
    "direction": {"below": 0, "same": 1, "above": 2},
    "consequence": {
        name: rank for rank, group in enumerate(_CONSEQUENCE_GROUPS) for name in group
    },
}

#: Verbs whose yes answers add a flag, a lens, a strategy or a place to look, so
#: the higher probability is the cautious one. Boundary flags widen in any verb.
#: Elsewhere ("is it ready?") a higher yes is the permissive answer, so the
#: primary's stands and a disagreement goes to the operator.
WIDENING_VERBS = frozenset({RISK_VERB, "issue-flags", "lenses", "qa-strategies", SWEEP_VERB})

# --------------------------------------------------------------------------- #
# Mechanical patterns for risk-tier
# --------------------------------------------------------------------------- #


def _words(*alternatives: str) -> re.Pattern[str]:
    # Underscores, slashes and hyphens end a word here, unlike with ``\b``, so
    # ``src/auth_handler.py`` matches ``auth``.
    return re.compile(rf"(?i)(?<![a-z0-9])(?:{'|'.join(alternatives)})(?![a-z0-9])")


MECHANICAL_PATTERNS: Mapping[str, re.Pattern[str]] = {
    "has_security": _words(
        r"security", r"vulnerabilit(?:y|ies)", r"cve", r"auth[nz]?",
        r"authenticat(?:e[sd]?|ion|or)",
        r"authori[sz](?:e[sd]?|ation|er)", r"oauth2?", r"oidc", r"saml", r"sso", r"jwts?", r"csrf",
        r"xss", r"mfa", r"totp", r"passkeys?", r"crypto(?:graph(?:y|ic))?",
        r"(?:en|de)crypt(?:s|ed|ion|ing)?", r"tls", r"ssl",
    ),
    "credentials": _words(
        r"credentials?", r"secrets?", r"api[ _-]?keys?", r"passwords?", r"passwd", r"keychain",
        r"private[ _-]?keys?", r"(?:access|refresh|bearer|session)[ _-]?(?:keys?|tokens?)",
        r"rotat(?:e|es|ed|ing)[ a-z]{0,20}(?:keys?|tokens?)", r"\.env",
    ),
    "permissions": _words(
        r"iam", r"rbac", r"acls?", r"permissions?", r"privileges?", r"sudo",
        r"access[ _-]?(?:control|grants?|polic(?:y|ies))",
        r"(?:assume[ _-]?)?role[ _-]?(?:bindings?|polic(?:y|ies)|assignments?)",
        r"assume[ _-]?role",
    ),
    "production": _words(
        r"prod", r"production", r"deploy(?:s|ed|ing|ments?)?", r"rollouts?", r"rollbacks?",
        r"hotfix(?:es)?",
        r"migrat(?:e[sd]?|ions?|ing)",
    ),
    "destructive": _words(
        r"destructive", r"destroy(?:s|ed|ing)?", r"irreversibl[ey]", r"purg(?:e[sd]?|ing)",
        r"truncate[sd]?", r"wip(?:e[sd]?|ing)", r"rm -rf", r"force[ -]push(?:e[sd]|ing)?",
        r"reset --hard",
        r"drop(?:s|ped|ping)?[ _-](?:the )?(?:tables?|columns?|databases?|schemas?|index(?:es)?)",
        r"delet(?:e[sd]?|ing|ion)[ a-z_-]{0,30}"
        r"(?:data|rows?|records?|tables?|buckets?|volumes?|backups?|accounts?|users?|repositor(?:y|ies))",
    ),
    "billing": _words(
        r"billing", r"billable", r"invoic(?:es?|ing)", r"stripe", r"pricing", r"payments?",
        r"refunds?",
    ),
    "external_commitments": _words(
        r"external[ _-]commitments?", r"slas?", r"service[ -]level agreements?",
        r"(?:vendor|partner|customer)[ -](?:agreements?|contracts?|commitments?)",
        r"terms[ -]of[ -]service", r"press releases?", r"public announcements?",
    ),
    "process_authority": _words(
        r"process[ _-]authority", r"decision[ -](?:authority|rights)", r"codeowners",
        r"branch protections?", r"governance", r"team (?:structure|authority)",
        r"approval (?:process(?:es)?|gates?|polic(?:y|ies)|authority|rules?)",
    ),
}

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, (list, tuple, set, frozenset)):
        return [text for item in value for text in _strings(item)]
    return []


def mechanical_flags(state: Any) -> tuple[str, ...]:
    """The boundary flags whose patterns match any text, title, path or file name in ``state``.

    Runs on this machine over the caller's own state and needs no provider.
    """
    texts = _strings(state)
    # ``authMiddleware.ts`` and ``DeployStack`` name a boundary in camel case.
    texts += [split for text in texts if (split := _CAMEL.sub(" ", text)) != text]
    return tuple(
        flag
        for flag in BOUNDARY_FLAGS
        if any(MECHANICAL_PATTERNS[flag].search(text) for text in texts)
    )


# --------------------------------------------------------------------------- #
# Results
# --------------------------------------------------------------------------- #

ROLE_PRIMARY = "primary"
ROLE_FAILOVER = "failover"
ROLE_SECOND = "second_opinion"
#: A batch screening turn whose answer did not settle the item.
ROLE_PREFILTER = "prefilter"

REASON_NO_KEY = "no_key"
REASON_SPEND = "spend_guard"


@dataclass(frozen=True)
class Attempt:
    """One provider's turn. ``requests`` counts what was sent, retries included."""

    provider: str
    role: str
    ok: bool
    status: str
    reason: str = ""
    requested_model: str = ""
    model: str = ""
    transport: str = ""
    requests: int = 0
    latency_ms: int = 0
    usage: Mapping[str, int] = field(default_factory=dict)
    http_status: int | None = None
    transport_error: str | None = None
    truncation: tuple[str, ...] = ()
    answers: Mapping[str, Any] = field(default_factory=dict, repr=False)

    @property
    def live(self) -> bool:
        return self.requests > 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "role": self.role,
            "ok": self.ok,
            "status": self.status,
            "reason": self.reason,
            "requested_model": self.requested_model,
            "resolved_model": self.model,
            "transport": self.transport,
            "requests": self.requests,
            "latency_ms": self.latency_ms,
            "usage": dict(self.usage),
        }


@dataclass(frozen=True)
class RouterResult:
    """The combined judgment, how it was reached, and whether a person must decide."""

    verb: str
    status: str
    answers: dict[str, Any] = field(default_factory=dict)
    provider: str = ""
    requested_model: str = ""
    model: str = ""
    #: The version that produced each answer, because widening can take one from either provider.
    answer_models: dict[str, str] = field(default_factory=dict)
    primary_confidence: float | None = None
    second_confidence: float | None = None
    combined_confidence: float | None = None
    second_required: bool = False
    escalated: bool = False
    second_provider: str = ""
    second_opinion_unavailable: bool = False
    disagreed: bool = False
    disagreements: tuple[str, ...] = ()
    missing_confidence: bool = False
    escalate_to_operator: bool = True
    failover_reason: str = ""
    boundary_flags: tuple[str, ...] = ()
    risk_tier: str | None = None
    attempts: tuple[Attempt, ...] = ()
    provenance: dict[str, Any] = field(default_factory=dict)
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK

    @property
    def resolved_model(self) -> str:
        return self.model

    @property
    def requests(self) -> int:
        return sum(attempt.requests for attempt in self.attempts)

    @property
    def latency_ms(self) -> int:
        return sum(attempt.latency_ms for attempt in self.attempts)

    @property
    def usage(self) -> dict[str, int]:
        total: dict[str, int] = {}
        for attempt in self.attempts:
            for name, count in attempt.usage.items():
                total[name] = total.get(name, 0) + count
        return total

    @property
    def _answering(self) -> Attempt | None:
        for attempt in self.attempts:
            if attempt.ok and attempt.role in (ROLE_PRIMARY, ROLE_FAILOVER):
                return attempt
        return None

    @property
    def transport(self) -> str:
        return self._answering.transport if self._answering else ""

    @property
    def truncation(self) -> tuple[str, ...]:
        return self._answering.truncation if self._answering else ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "answers": self.answers,
            "model": self.model,
            "transport": self.transport,
            "truncation": list(self.truncation),
            "usage": self.usage,
            "latency_ms": self.latency_ms,
            "note": self.note,
            "verb": self.verb,
            "ok": self.ok,
            "provider": self.provider,
            "requested_model": self.requested_model,
            "resolved_model": self.model,
            "answer_models": dict(self.answer_models),
            "primary_confidence": self.primary_confidence,
            "second_confidence": self.second_confidence,
            "combined_confidence": self.combined_confidence,
            "second_required": self.second_required,
            "escalated": self.escalated,
            "second_provider": self.second_provider,
            "second_opinion_unavailable": self.second_opinion_unavailable,
            "disagreed": self.disagreed,
            "disagreements": list(self.disagreements),
            "missing_confidence": self.missing_confidence,
            "escalate_to_operator": self.escalate_to_operator,
            "failover_reason": self.failover_reason,
            "boundary_flags": list(self.boundary_flags),
            "risk_tier": self.risk_tier,
            "requests": self.requests,
            "attempts": [attempt.to_dict() for attempt in self.attempts],
            "provenance": dict(self.provenance),
        }


# --------------------------------------------------------------------------- #
# Reading answers
# --------------------------------------------------------------------------- #


def _finite(value: Any) -> float | None:
    """A number as a float, or ``None``. Refuses booleans, NaN, infinities and overflow."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _fraction(value: Any) -> float | None:
    """A number from 0 to 1, or ``None``."""
    number = _finite(value)
    return number if number is not None and 0.0 <= number <= 1.0 else None


def answer_confidence(answer: Mapping[str, Any]) -> float | None:
    """``typesafe_client.answer_confidence``, bounded to 0..1 and free of float noise.

    A NaN would compare false with every threshold and so skip every escalation.
    """
    if answer.get("type") == "noul" and _fraction(answer.get("noul")) is None:
        return None
    value = _fraction(typesafe_client.answer_confidence(answer))
    return None if value is None else round(value, _CONFIDENCE_PLACES)


def _spread(raw: Any) -> dict[str, float] | None:
    if not isinstance(raw, Mapping):
        return None
    spread = {str(name): _fraction(value) for name, value in raw.items()}
    if any(value is None for value in spread.values()):
        return None
    return {name: value for name, value in spread.items() if value is not None}


def _normalize(raw: Any, question: Mapping[str, Any]) -> dict[str, Any]:
    """One vendor answer in the shape every caller of the verbs reads.

    Only known fields with usable values are kept, so nothing else a vendor
    returns reaches a log or an operator. An answer that cannot be read keeps
    its key and its type and has no value and no confidence.
    """
    kind = str(question.get("type"))
    unreadable: dict[str, Any] = {"type": kind}
    if not isinstance(raw, Mapping) or raw.get("type") != kind:
        return unreadable
    if kind == "noul":
        probability = _fraction(raw.get("noul"))
        return unreadable if probability is None else {"type": kind, "noul": probability}

    answer = dict(unreadable)
    if raw.get("probabilities") is not None:
        spread = _spread(raw["probabilities"])
        if spread is None:
            return unreadable
        answer["probabilities"] = spread
    confidence = _fraction(raw.get("confidence"))
    if confidence is not None:
        answer["confidence"] = confidence

    if kind == "choice":
        choice = raw.get("choice")
        criteria = question.get("criteria")
        if not isinstance(choice, str) or (criteria and choice not in criteria):
            return unreadable
        if criteria:
            answer["probabilities"] = {
                name: value for name, value in answer.get("probabilities", {}).items()
                if name in criteria
            }
            if not answer["probabilities"]:
                del answer["probabilities"]
        return {**answer, "choice": choice}

    if kind == "score":
        expected = _finite(raw.get("expected_level", raw.get("score")))
        if expected is None:
            return unreadable
        level = raw.get("score") if "expected_level" in raw else None
        if isinstance(level, bool) or not isinstance(level, int):
            level = systemone_client.likely_level(answer.get("probabilities", {}), expected)
        return {**answer, "score": level, "expected_level": expected}
    return unreadable


def _value(answer: Mapping[str, Any]) -> Any:
    kind = answer["type"]
    return answer.get(kind) if kind in ("noul", "choice", "score") else None


def _lowest_confidence(answers: Mapping[str, Mapping[str, Any]]) -> float | None:
    """The lowest confidence, or ``None`` when any answer has none."""
    values = [answer_confidence(answer) for answer in answers.values()]
    known = [value for value in values if value is not None]
    return min(known) if known and len(known) == len(values) else None


# --------------------------------------------------------------------------- #
# Calling a provider
# --------------------------------------------------------------------------- #

_MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}")


def _safe_model(name: Any, getenv: Callable[[str], str | None]) -> str:
    """A model name fit to record: short, plain, and never a configured key."""
    text = str(name or "")
    if not text:
        return ""
    keys = [key for env in systemone_client.KEY_ENVS.values() if (key := getenv(env))]
    if any(key in text for key in keys) or typesafe_client.redact_text(text) != text:
        return typesafe_client.REDACTION_PLACEHOLDER
    return text if _MODEL_NAME.fullmatch(text) else "unrecognized"


def _usage(raw: Any) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(name): count
        for name, count in raw.items()
        if isinstance(count, int) and not isinstance(count, bool)
    }


def configured(provider: str, *, getenv: Callable[[str], str | None] | None = None) -> bool:
    """Is there a key for ``provider``? Reads only whether one is set."""
    read = getenv if getenv is not None else os.environ.get
    return bool(read(systemone_client.KEY_ENVS[provider]))


def _read(answers: Any, questions: Mapping[str, Any]) -> dict[str, Any]:
    """Every question's normalized answer, or nothing when none has a usable value."""
    raw = answers if isinstance(answers, Mapping) else {}
    read = {key: _normalize(raw.get(key), spec) for key, spec in questions.items()}
    return read if any(_value(answer) is not None for answer in read.values()) else {}


def _answered(answers: Any, questions: Mapping[str, Any], **fields: Any) -> Attempt:
    """The attempt for a reply that arrived: failed when it answers none of the questions.

    One usable value is enough, with or without a confidence. The usage is kept
    either way, because the provider did the work.
    """
    read = _read(answers, questions)
    if not read:
        return Attempt(ok=False, status=STATUS_MALFORMED, reason=STATUS_MALFORMED, **fields)
    return Attempt(ok=True, status=STATUS_OK, answers=read, **fields)


def _reason(status: str, http_status: int | None) -> str:
    if http_status:
        return f"http_{http_status}"
    return status


def call_provider(
    provider: str,
    state: Any,
    questions: Mapping[str, Any],
    *,
    role: str = ROLE_PRIMARY,
    model: str | None = None,
    transport: str | None = None,
    getenv: Callable[[str], str | None] | None = None,
    urlopen: Callable[..., Any] | None = None,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
    timeout: float | None = None,
    max_attempts: int | None = None,
    total_deadline: float | None = None,
    cache_dir: Any = None,
) -> Attempt:
    """Ask one provider once, retries included, and never raise."""
    read = getenv if getenv is not None else os.environ.get
    options: dict[str, Any] = {
        name: value
        for name, value in {
            "getenv": getenv,
            "urlopen": urlopen,
            "clock": clock,
            "sleep": sleep,
            "timeout": timeout,
            "max_attempts": max_attempts,
            "total_deadline": total_deadline,
            "cache_dir": cache_dir,
        }.items()
        if value is not None
    }
    requested = _safe_model(systemone_client.requested_model(provider, model, getenv=read), read)
    base = {"provider": provider, "role": role, "requested_model": requested}
    tick = clock if clock is not None else time.monotonic
    started = tick()

    def _elapsed() -> int:
        return max(0, int((tick() - started) * 1000))

    if provider == TYPESAFE:
        if transport is None and urlopen is not None:
            transport = typesafe_client.TRANSPORT_URLLIB
        if transport is not None:
            options["transport"] = transport
        try:
            wire = typesafe_client.resolve_model(model, getenv=read)
        except typesafe_client.TypeSafeClientError:
            return Attempt(ok=False, status="error", reason="config_error", **base)
        try:
            result = typesafe_client.ask(state, questions, model=wire, **options)
            if getattr(result, "transport", "") == "cache" and not _read(result.answers, questions):
                # This client caches any reply it could parse. Replaying one that answers
                # nothing would make a passing fault permanent, so ask past the cache.
                options.pop("cache_dir", None)
                result = typesafe_client.ask(state, questions, model=wire, **options)
        except Exception as exc:  # noqa: BLE001 - a cache that cannot be written raises
            return Attempt(
                ok=False, status="error", reason="error", requests=1, latency_ms=_elapsed(),
                transport_error=type(exc).__name__, **base,
            )
        cached = getattr(result, "transport", "") == "cache"
        sent = 0 if cached else (
            getattr(result, "attempts", 0) or int(getattr(result, "attempted", True))
        )
        common = {
            **base,
            "transport": str(getattr(result, "transport", "") or ""),
            "requests": sent,
            "latency_ms": int(getattr(result, "latency_ms", 0) or 0),
            "http_status": getattr(result, "http_status", None),
            "transport_error": getattr(result, "transport_error", None),
            "truncation": tuple(getattr(result, "truncation", ()) or ()),
        }
        status = str(result.status)
        if status != STATUS_OK:
            reason = (
                REASON_NO_KEY if typesafe_client.no_key(result)
                else _reason(status, common["http_status"])
            )
            return Attempt(
                ok=False, status=status, reason=reason,
                usage=_usage(getattr(result, "usage", None)), **common,
            )
        return _answered(
            result.answers, questions, model=_safe_model(result.model, read),
            usage=_usage(result.usage), **common,
        )

    if not configured(provider, getenv=read):
        return Attempt(ok=False, status="error", reason=REASON_NO_KEY, **base)
    options.setdefault("total_deadline", PROVIDER_DEADLINE_SECONDS)
    try:
        answered = systemone_client.ask(
            state, questions, provider=provider, model=model, **options
        )
    except systemone_client.SystemOneError as exc:
        code = getattr(exc, "status_code", 0) or None
        if isinstance(exc, systemone_client.SystemOneTimeoutError):
            status, reason = "timeout", "timeout"
        elif isinstance(exc, systemone_client.SystemOneTransportError):
            status, reason = "error", _reason("error", code)
        elif isinstance(exc, systemone_client.SystemOneProtocolError):
            status, reason = STATUS_MALFORMED, STATUS_MALFORMED
        elif isinstance(exc, systemone_client.SystemOneConfigError):
            status, reason = "error", "config_error"
        else:
            status, reason = "error", "request_refused"
        return Attempt(
            ok=False, status=status, reason=reason, requests=exc.attempts, http_status=code,
            usage=_usage(getattr(exc, "usage", None)), latency_ms=_elapsed(), **base,
        )
    except Exception as exc:  # noqa: BLE001 - never pass an unexamined failure on
        return Attempt(
            ok=False, status="error", reason="error", requests=1, latency_ms=_elapsed(),
            transport_error=type(exc).__name__, **base,
        )
    raw_answers = {
        key: {
            "type": answer.type,
            {"noul": "noul", "choice": "choice"}.get(answer.type, "score"): (
                answer.level if answer.type == "score" else answer.value
            ),
            **({"expected_level": answer.expected_level} if answer.type == "score" else {}),
            **({"probabilities": answer.probabilities} if answer.probabilities else {}),
            "confidence": answer.confidence,
        }
        for key, answer in answered.answers.items()
    }
    return _answered(
        raw_answers, questions, model=_safe_model(answered.resolved_model, read),
        transport=answered.transport, requests=answered.attempts,
        latency_ms=answered.latency_ms, usage=_usage(answered.usage),
        truncation=answered.truncation, **base,
    )


# --------------------------------------------------------------------------- #
# Combining two answers
# --------------------------------------------------------------------------- #


def _arbitrate(
    key: str,
    first: Mapping[str, Any],
    second: Mapping[str, Any],
    *,
    threshold: float,
    widen: bool,
) -> tuple[bool, bool]:
    """``(take the second answer, the two agree)`` for one question."""
    one, two = _value(first), _value(second)
    if two is None:
        return False, one is None
    if one is None:
        return True, False
    kind = first["type"]
    if kind == "noul":
        agreed = (one >= threshold) == (two >= threshold)
        return (widen or key in BOUNDARY_FLAGS) and two > one, agreed
    if kind == "score":
        return two > one, one == two
    ranks = SEVERITY.get(key)
    if ranks is None:
        return False, one == two
    return ranks.get(two, -1) > ranks.get(one, -1), one == two


def _active_flags(
    verb: str,
    questions: Mapping[str, Any],
    answers: Mapping[str, Any] | None,
    floors: Sequence[str],
    threshold: float,
) -> tuple[str, ...]:
    """The boundary flags in force: a pattern floor, or a probability at the threshold.

    ``jev_widen`` owns that union, so it is asked for it with answers already in
    hand. With no answers it returns the floors alone.
    """
    asked = [flag for flag in BOUNDARY_FLAGS if flag in questions or flag in floors]
    if not asked or verb not in jev_verbs.VERBS:
        return tuple(floors)
    result = SimpleNamespace(
        status=STATUS_OK if answers is not None else STATUS_UNAVAILABLE, answers=answers or {}
    )
    widened = jev_widen.widen(
        None,
        verb,
        {flag: flag in floors for flag in asked},
        decision_prefix=verb,
        threshold=threshold,
        ask=lambda _state, _questions: result,
        log=False,
    )
    unions = widened.unions()
    return tuple(flag for flag in asked if unions[flag])


def _final_tier(answers: Mapping[str, Any], flags: Sequence[str]) -> str:
    if flags:
        return "tier-2"
    choice = answers.get(RISK_KEY, {}).get("choice")
    # An answer with no usable tier is no evidence that the work is routine.
    return choice if choice in RISK_TIERS else "tier-1"


# --------------------------------------------------------------------------- #
# The cascade
# --------------------------------------------------------------------------- #


def ask(
    verb: str,
    state: Any,
    *,
    questions: Mapping[str, Any] | None = None,
    providers: Sequence[str] | None = None,
    second_opinion: bool = True,
    model: str | None = None,
    transport: str | None = None,
    may_spend: Callable[[Sequence[Attempt]], bool] | None = None,
    getenv: Callable[[str], str | None] | None = None,
    urlopen: Callable[..., Any] | None = None,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
    timeout: float | None = None,
    max_attempts: int | None = None,
    provider_max_attempts: Mapping[str, int] | None = None,
    total_deadline: float | None = None,
    cache_dir: Any = None,
    wall_clock: Callable[[], float] = time.time,
) -> RouterResult:
    """Ask ``verb``'s questions about ``state`` through the cascade above.

    ``questions`` replaces the registry's question set and is required for the
    sweep, which has none. ``providers`` limits and orders who may be asked.
    ``model`` and ``transport`` apply to a single named provider. ``second_opinion=False``
    asks one provider and applies no escalation for its absence, which is what
    the evaluation harness needs to score a model alone.

    ``may_spend`` is consulted before every request after the first with the
    attempts made so far. When it returns false nothing more is sent. It cannot
    stop the retries inside one provider's turn, so ``provider_max_attempts``
    limits those by provider name. Other providers follow ``max_attempts``.

    Raises ``ValueError`` for an unknown verb or provider. Every provider
    failure is reported in the result instead.
    """
    if verb not in ROUTES:
        raise ValueError(f"no such verb in the routing table: {verb}")
    entry = jev_verbs.VERBS.get(verb)
    if questions is None:
        if entry is None:
            raise ValueError(f"{verb} has no registered questions; pass questions")
        questions = entry.question_set()
    threshold = entry.confidence_floor if entry is not None else DEFAULT_THRESHOLD
    if verb == CURATE_VERB:
        threshold = CURATION_YES_PROBABILITY
    chain, seconds = ROUTES[verb].chain, ROUTES[verb].second
    if providers is not None:
        unknown = [name for name in providers if name not in systemone_client.PROVIDERS]
        if unknown or not providers:
            raise ValueError(f"unknown providers: {', '.join(map(str, unknown)) or 'none given'}")
        chain = tuple(providers)
        seconds = tuple(name for name in seconds if name in providers)
    if (model is not None or transport is not None) and len(chain) != 1:
        raise ValueError("model and transport need exactly one provider")

    read = getenv if getenv is not None else os.environ.get
    floors = mechanical_flags(state) if verb == RISK_VERB else ()
    attempts: list[Attempt] = []

    def _call(provider: str, role: str) -> Attempt:
        attempt = call_provider(
            provider, state, questions, role=role, model=model, transport=transport,
            getenv=getenv, urlopen=urlopen, clock=clock, sleep=sleep, timeout=timeout,
            max_attempts=(provider_max_attempts or {}).get(provider, max_attempts),
            total_deadline=total_deadline, cache_dir=cache_dir,
        )
        attempts.append(attempt)
        return attempt

    def _blocked() -> bool:
        return bool(attempts) and may_spend is not None and not may_spend(tuple(attempts))

    def _skip(provider: str, role: str, reason: str) -> None:
        attempts.append(
            Attempt(provider=provider, role=role, ok=False, status="skipped", reason=reason)
        )

    primary: Attempt | None = None
    for index, provider in enumerate(chain):
        role = ROLE_FAILOVER if index else ROLE_PRIMARY
        if _blocked():
            _skip(provider, role, REASON_SPEND)
            continue
        attempt = _call(provider, role)
        if attempt.ok:
            primary = attempt
            break
    failover_reason = "; ".join(
        f"{attempt.provider}: {attempt.reason}" for attempt in attempts if not attempt.ok
    )

    def _provenance(**fields: Any) -> dict[str, Any]:
        return {
            "verb": verb,
            "failover_reason": failover_reason,
            "mechanical_flags": list(floors),
            "decided_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(wall_clock())),
            **fields,
        }

    if primary is None:
        flags = _active_flags(verb, questions, None, floors, threshold)
        return RouterResult(
            verb=verb,
            status=STATUS_UNAVAILABLE,
            escalate_to_operator=True,
            failover_reason=failover_reason,
            boundary_flags=flags,
            risk_tier=_final_tier({}, flags) if verb == RISK_VERB else None,
            attempts=tuple(attempts),
            provenance=_provenance(router_model="", confidence=None, escalated_to=None,
                                   boundary_flags=list(flags)),
            note=f"no provider answered ({failover_reason})",
        )

    answers = {key: dict(answer) for key, answer in primary.answers.items()}
    answer_models = {key: primary.model for key in answers}
    first_confidence = _lowest_confidence(answers)
    triggers = tuple(
        flag
        for flag in BOUNDARY_FLAGS
        if (probability := answers.get(flag, {}).get("noul")) is not None
        and probability >= BOUNDARY_TRIGGER_PROBABILITY
    )
    if verb == CURATE_VERB:
        triggers += _curation_triggers(answers)
    low = first_confidence is None or first_confidence < SECOND_OPINION_CONFIDENCE
    required = second_opinion and (low or bool(triggers))

    second: Attempt | None = None
    if required:
        # A provider that already failed in this call is not asked again: it
        # would most likely fail the same way and cost the second opinion.
        tried = {attempt.provider for attempt in attempts}
        eligible = [
            name for name in seconds if name not in tried and configured(name, getenv=read)
        ]
        if eligible and _blocked():
            _skip(eligible[0], ROLE_SECOND, REASON_SPEND)
        elif eligible:
            second = _call(eligible[0], ROLE_SECOND)
    answered = second is not None and second.ok
    unavailable = required and not answered

    second_confidence: float | None = None
    disagreements: list[str] = []
    if second is not None and second.ok:
        second_confidence = _lowest_confidence(second.answers)
        for key in answers:
            take, agreed = _arbitrate(
                key, answers[key], second.answers[key], threshold=threshold,
                widen=verb in WIDENING_VERBS,
            )
            if take:
                answers[key] = dict(second.answers[key])
                answer_models[key] = second.model
            if not agreed:
                disagreements.append(key)

    missing = first_confidence is None or (answered and second_confidence is None)
    combined = first_confidence
    if answered:
        if first_confidence is None or second_confidence is None:
            combined = None
        elif disagreements:
            combined = min(first_confidence, second_confidence)
        else:
            combined = max(first_confidence, second_confidence)

    flags = _active_flags(verb, questions, answers, floors, threshold)
    tier = None
    if verb == RISK_VERB:
        tier = _final_tier(answers, flags)
        judged = answers.get(RISK_KEY, {})
        if judged.get("choice") != tier:
            # A caller that reads the answer instead of ``risk_tier`` must not see a lower tier.
            answers[RISK_KEY] = {
                **judged, "type": "choice", "choice": tier, "model_choice": judged.get("choice"),
            }

    return RouterResult(
        verb=verb,
        status=STATUS_OK,
        answers=answers,
        provider=primary.provider,
        requested_model=primary.requested_model,
        model=primary.model,
        answer_models=answer_models,
        primary_confidence=first_confidence,
        second_confidence=second_confidence,
        combined_confidence=combined,
        second_required=required,
        escalated=second is not None,
        second_provider=second.provider if second is not None else "",
        second_opinion_unavailable=unavailable,
        disagreed=bool(disagreements),
        disagreements=tuple(disagreements),
        missing_confidence=missing,
        escalate_to_operator=(
            bool(disagreements)
            or unavailable
            or missing
            or combined is None
            or combined < OPERATOR_CONFIDENCE
        ),
        failover_reason=failover_reason,
        boundary_flags=flags,
        risk_tier=tier,
        attempts=tuple(attempts),
        provenance=_provenance(
            router_model=primary.model,
            confidence=combined,
            escalated_to=second.provider if second is not None else None,
            second_model=second.model if second is not None else "",
            second_reason=next(
                (a.reason for a in attempts if a.role == ROLE_SECOND and not a.ok),
                "no_distinct_provider" if unavailable else "",
            ),
            boundary_triggers=list(triggers),
            boundary_flags=list(flags),
        ),
    )


# --------------------------------------------------------------------------- #
# Memory curation
# --------------------------------------------------------------------------- #

DISPOSITION_PROMOTE = "promote"
DISPOSITION_HELD = "below_confidence_floor"
DISPOSITION_NOISE = "ephemeral_noise"

NOISE_CLASS = "ephemeral_noise"
#: The only classes that may be promoted. A class added to the verb and not here is held.
DURABLE_CLASSES = (
    "operator_preference",
    "architecture_decision",
    "root_cause_fix",
    "repo_constraint",
)

#: What a batch caller may pass on to :func:`ask`. The batch chooses its own providers.
_BATCH_OPTIONS = frozenset({
    "getenv", "urlopen", "clock", "sleep", "timeout", "max_attempts", "provider_max_attempts",
    "total_deadline", "cache_dir", "wall_clock",
})


def _curation_triggers(answers: Mapping[str, Mapping[str, Any]]) -> tuple[str, ...]:
    """What brings a second provider to a memory however confident the first one is."""
    contradiction = _fraction(answers.get("contradicts_prior", {}).get("noul"))
    triggers = []
    if contradiction is not None and contradiction >= CONTRADICTION_TRIGGER_PROBABILITY:
        triggers.append("contradicts_prior")
    if answers.get("memory_class", {}).get("choice") == "operator_preference":
        triggers.append("operator_preference")
    return tuple(triggers)


def curate_verdict(result: RouterResult, headless: bool = True) -> dict[str, Any]:
    """Turn a ``memory-curate`` result into the six fields a curation job acts on.

    The first rule that applies wins:

    1. No provider answered: ``router_unavailable``.
    2. An answer is missing, the providers disagree, a required second opinion
       could not be had, the confidence is missing or below 0.60, or a provider
       that answered was sent a shortened state: ``below_confidence_floor``. The
       takeaway is held, even when the first provider called it noise.
    3. Not durable, or classed as noise: ``ephemeral_noise``.
    4. Otherwise ``promote``, the only rule that sets ``promote`` to true.

    ``headless`` says that nobody is there to ask. The verdict is the same either
    way, because this function never asks: a caller with a person present reads
    ``result.escalate_to_operator`` and puts the question itself.
    """
    if not result.ok:
        return {
            "promote": False,
            "disposition": STATUS_UNAVAILABLE,
            "memory_class": None,
            "durability_score": 0.0,
            "contradicts_prior": False,
            "router_model": None,
        }
    durable = _fraction(result.answers.get("durable_worthy", {}).get("noul"))
    contradiction = _fraction(result.answers.get("contradicts_prior", {}).get("noul"))
    memory_class = result.answers.get("memory_class", {}).get("choice")
    if memory_class not in (*DURABLE_CLASSES, NOISE_CLASS):
        memory_class = None
    confidence = _finite(result.combined_confidence)

    if (
        durable is None
        or memory_class is None
        or confidence is None
        or confidence < OPERATOR_CONFIDENCE
        or result.disagreed
        or result.second_opinion_unavailable
        # ``prepare_state`` shortens an oversized state, so nobody judged the whole of it.
        or any(attempt.ok and attempt.truncation for attempt in result.attempts)
    ):
        disposition = DISPOSITION_HELD
    elif durable < CURATION_YES_PROBABILITY or memory_class == NOISE_CLASS:
        disposition = DISPOSITION_NOISE
    else:
        disposition = DISPOSITION_PROMOTE

    second = [a.model for a in result.attempts if a.ok and a.role == ROLE_SECOND]
    return {
        "promote": disposition == DISPOSITION_PROMOTE,
        "disposition": disposition,
        "memory_class": memory_class,
        "durability_score": 0.0 if confidence is None else round(confidence, 4),
        "contradicts_prior": (
            contradiction is not None and contradiction >= CURATION_YES_PROBABILITY
        ),
        "router_model": "+".join(name for name in (result.model, *second) if name) or None,
    }


def _with_verdict(result: RouterResult) -> dict[str, Any]:
    return {**result.to_dict(), **curate_verdict(result)}


def ask_memory_curate(state: Any, **options: Any) -> dict[str, Any]:
    """Judge one takeaway: ``RouterResult.to_dict()`` plus the :func:`curate_verdict` fields.

    ``options`` go to :func:`ask`. The question set and the second opinion are not
    optional here, because the verdict depends on both, so passing either raises
    ``TypeError``.
    """
    return _with_verdict(ask(CURATE_VERB, state, questions=None, second_opinion=True, **options))


def _settled_as_noise(result: RouterResult) -> bool:
    """Is one provider's answer enough to drop this takeaway?"""
    floor = jev_verbs.VERBS[CURATE_VERB].auto_floor
    return (
        curate_verdict(result)["disposition"] == DISPOSITION_NOISE
        and result.combined_confidence >= floor
        and not _curation_triggers(result.answers)
    )


def _screening_conflicts(screened: RouterResult, result: RouterResult) -> tuple[str, ...]:
    """The questions on which the screening answer opposes a promotion by one provider.

    When the cascade got a second opinion, two providers have already outvoted
    the screen and it does not reopen the matter.
    """
    if not screened.ok or result.escalated or not curate_verdict(result)["promote"]:
        return ()
    return tuple(
        key
        for key, answer in result.answers.items()
        if _value(screened.answers[key]) is not None
        and not _arbitrate(
            key, screened.answers[key], answer, threshold=CURATION_YES_PROBABILITY, widen=False
        )[1]
    )


def _curate_item(state: Any, options: Mapping[str, Any]) -> dict[str, Any]:
    try:
        screened = ask(
            CURATE_VERB, state, providers=(TYPESAFE,), second_opinion=False, **options
        )
        result = screened
        if not _settled_as_noise(screened):
            screening = tuple(replace(a, role=ROLE_PREFILTER) for a in screened.attempts)
            result = ask(CURATE_VERB, state, **options)
            result = replace(result, attempts=(*screening, *result.attempts))
            if conflicts := _screening_conflicts(screened, result):
                result = replace(
                    result,
                    disagreed=True,
                    escalate_to_operator=True,
                    disagreements=(*result.disagreements, *conflicts),
                )
    except Exception as exc:  # noqa: BLE001 - one bad item must not lose its siblings
        result = RouterResult(
            verb=CURATE_VERB,
            status=STATUS_UNAVAILABLE,
            note=f"the item could not be judged ({type(exc).__name__})",
        )
    return _with_verdict(result)


def ask_batch(verb: str, states: Sequence[Any], **options: Any) -> dict[str, Any]:
    """Judge many takeaways, one item out per state in, in the same order.

    TypeSafe screens each state first. Noise it is at least 0.80 sure of is
    dropped with no further request. Everything else, including a state TypeSafe
    could not judge, goes through the same cascade as :func:`ask_memory_curate`.
    When that cascade would promote on one provider's answer and the screening
    answer opposes it, the item is held as a disagreement.

    The outer ``status`` says that the batch was processed. Each item carries its
    own, and an item that nobody could judge is ``router_unavailable`` without
    affecting the others.

    Raises ``ValueError`` for a verb other than ``memory-curate`` or for states
    that are not a list, and ``TypeError`` for an option a batch does not take.
    """
    if verb != CURATE_VERB:
        raise ValueError(f"only {CURATE_VERB} can be asked in a batch, not {verb}")
    if not isinstance(states, Sequence) or isinstance(states, (str, bytes)):
        raise ValueError("a batch takes a list of states")
    refused = sorted(set(options) - _BATCH_OPTIONS)
    if refused:
        raise TypeError(f"a batch does not take: {', '.join(refused)}")
    return {"status": STATUS_OK, "items": [_curate_item(state, options) for state in states]}


__all__: Sequence[str] = (
    "Attempt",
    "BOUNDARY_FLAGS",
    "CURATE_VERB",
    "ROUTES",
    "RouterResult",
    "STATUS_OK",
    "STATUS_UNAVAILABLE",
    "answer_confidence",
    "ask",
    "ask_batch",
    "ask_memory_curate",
    "call_provider",
    "configured",
    "curate_verdict",
    "mechanical_flags",
)
