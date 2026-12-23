# --- generated bundle stamp: do not edit ---
# generated-by: scripts/bundle_fleet_module.py
# source-version: 0.37.1
# source-commit: authored
# source-path: scripts/fleet_commons/decision_eval.py
# source-sha256: 8452ca9157c3e96a808654402d9b9147642c486adf465856b28886a6c5b72222
# output-sha256: 8452ca9157c3e96a808654402d9b9147642c486adf465856b28886a6c5b72222
# --- end generated bundle stamp ---
#!/usr/bin/env python3
"""Score each System One provider and the cascade on labeled fixtures (issue #438).

    python3 -m decision_eval --fixtures rows.jsonl --modes fastino,liquid,typesafe,cascade \\
        --cache-policy bypass

The three single modes ask one provider and score what it said. ``cascade`` runs
``decision_router`` as a caller would and scores what it decided.

The denominators are fixed. ``answered_accuracy`` is correct over answered.
``effective_accuracy`` is correct over every fixture, so a provider that often
fails to answer cannot look accurate. Brier error leaves unavailable rows out;
``unavailable_count`` says how many there were.

Run from the command line this makes paid requests to every provider that has a
key. An offline arithmetic check injects ``router_fn`` instead, and its figures
say nothing about any vendor. Keep the two apart.

The fixture format is in ``plugins/fleet-core/references/systemone-multimodal.md``.
Standard library only.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any


def _load_sibling(name: str):
    """Load ``<this file's directory>/<name>.py``."""
    import importlib.util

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


decision_router = _load_sibling("decision_router")
jev_verbs = _load_sibling("jev_verbs")
jev_log = _load_sibling("jev_log")

CASCADE = "cascade"
DEFAULT_MODES = (
    decision_router.FASTINO, decision_router.LIQUID, decision_router.TYPESAFE, CASCADE,
)
CACHE_BYPASS = "bypass"
CACHE_REPLAY = "replay"
CACHE_POLICIES = (CACHE_BYPASS, CACHE_REPLAY)

#: The question a fixture scores when it names none. A verb with one question needs no entry.
PRIMARY_QUESTIONS: Mapping[str, str] = {
    "risk-tier": "risk_tier", "tier": "direction", "triage": "type",
}


def questions_hash(verb: str) -> str:
    """The hash of ``verb``'s current wording, computed as the verdict log computes it."""
    return jev_log.digest(jev_verbs.VERBS[verb].question_set())


def _classes(question: Mapping[str, Any]) -> tuple[str, ...]:
    """The declared classes: option names, or whole levels for a score."""
    criteria = question["criteria"]
    if question["type"] == "score":
        return tuple(str(level) for level in range(len(criteria)))
    return tuple(criteria)


def _target(label: Any, question: Mapping[str, Any]) -> Any:
    """The label as the scorer compares it, or ``ValueError``."""
    kind = question["type"]
    if kind == "noul":
        if label in (0, 1):  # True and False compare equal to these
            return bool(label)
    elif kind == "score":
        if label in question["criteria"]:
            return str(question["criteria"].index(label))
        if not isinstance(label, bool) and str(label) in _classes(question):
            return str(label)
    elif label in question["criteria"]:
        return label
    raise ValueError(f"expected_label {label!r} is not an answer the question offers")


def _prepare(row: Any, index: int) -> dict[str, Any]:
    """Check one fixture row and resolve the question it scores."""
    where = f"fixture {index + 1}"
    if not isinstance(row, Mapping):
        raise ValueError(f"{where} is not an object")
    for name in ("id", "verb", "state", "expected_label"):
        if row.get(name) is None:
            raise ValueError(f"{where} is missing {name}")
    verb = row["verb"]
    if verb not in jev_verbs.VERBS:
        raise ValueError(f"{where} names an unknown verb: {verb}")
    questions = jev_verbs.VERBS[verb].question_set()
    key = row.get("question") or PRIMARY_QUESTIONS.get(verb)
    if key is None and len(questions) == 1:
        key = next(iter(questions))
    if key not in questions:
        raise ValueError(f"{where} must name one of {verb}'s questions: {', '.join(questions)}")
    frozen = row.get("questions_hash")
    if frozen is not None and frozen != questions_hash(verb):
        raise ValueError(
            f"{where} was labeled for another wording of {verb}: its questions_hash does not match"
        )
    chance = row.get("expected_prob")
    if chance is not None and (
        isinstance(chance, bool) or not isinstance(chance, (int, float)) or not 0 <= chance <= 1
    ):
        raise ValueError(f"{where} has an expected_prob that is not a number from 0 to 1")
    try:
        target = _target(row["expected_label"], questions[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{where}: {exc}") from None
    return {
        "id": str(row["id"]),
        "verb": verb,
        "state": row["state"],
        "key": key,
        "question": questions[key],
        "threshold": jev_verbs.VERBS[verb].confidence_floor,
        "target": target,
        "control": bool(row.get("control", False)),
    }


def _predicted(result: Any, row: Mapping[str, Any], mode: str) -> Any:
    """What ``mode`` answered, in the terms of the target, or ``None``."""
    answer = result.answers.get(row["key"]) if result.ok else None
    if not isinstance(answer, Mapping):
        return None
    kind = row["question"]["type"]
    if kind == "noul":
        chance = answer.get("noul")
        return None if chance is None else chance >= row["threshold"]
    if kind == "score":
        level = answer.get("score")
        return None if level is None else str(level)
    if mode != CASCADE and "model_choice" in answer:
        # The router raised this tier. A model alone is scored on its own answer.
        return answer["model_choice"]
    return answer.get("choice")


def _brier(answer: Mapping[str, Any], row: Mapping[str, Any]) -> float | None:
    """Squared error of one forecast, or ``None`` when the answer carries no spread."""
    if row["question"]["type"] == "noul":
        return (answer["noul"] - float(row["target"])) ** 2
    spread = answer.get("probabilities")
    if not spread:
        return None
    classes = _classes(row["question"])
    return sum(
        (spread.get(name, 0.0) - float(name == row["target"])) ** 2 for name in classes
    ) / len(classes)


def _tokens(usage: Mapping[str, int]) -> int:
    counted = [usage[name] for name in ("input_tokens", "output_tokens") if name in usage]
    return sum(counted) if counted else usage.get("total_tokens", 0)


def _percentile_95(values: Sequence[int]) -> int:
    """Nearest rank: the smallest value at least 95% of the others do not exceed."""
    return sorted(values)[math.ceil(0.95 * len(values)) - 1] if values else 0


def _mean(values: Sequence[float]) -> float | None:
    return math.fsum(values) / len(values) if values else None


def _score(rows: Sequence[Mapping[str, Any]], results: Sequence[Any], mode: str) -> dict[str, Any]:
    answered = correct = escalated = 0
    binary: list[float] = []
    multiclass: list[float] = []
    control_failures: list[str] = []
    for row, result in zip(rows, results, strict=True):
        escalated += bool(result.ok and result.escalate_to_operator)
        predicted = _predicted(result, row, mode)
        right = predicted is not None and predicted == row["target"]
        if row["control"] and not right:
            control_failures.append(row["id"])
        if predicted is None:
            continue
        answered += 1
        correct += right
        error = _brier(result.answers[row["key"]], row)
        if error is not None:
            (binary if row["question"]["type"] == "noul" else multiclass).append(error)
    latencies = [int(result.latency_ms) for result in results]
    total = len(rows)
    return {
        "total": total,
        "answered": answered,
        "correct": correct,
        "unavailable_count": total - answered,
        "answered_accuracy": correct / answered if answered else 0.0,
        "effective_accuracy": correct / total if total else 0.0,
        "brier_error": _mean(binary + multiclass),
        "brier_binary": _mean(binary),
        "brier_multiclass": _mean(multiclass),
        "brier_count": len(binary) + len(multiclass),
        "latency_ms_mean": round(_mean(latencies) or 0),
        "latency_ms_p95": _percentile_95(latencies),
        "total_tokens": sum(_tokens(result.usage) for result in results),
        "requests": sum(result.requests for result in results),
        "operator_escalations": escalated,
        "control_failures": control_failures,
    }


def evaluate_fixtures(
    fixtures: Sequence[Mapping[str, Any]],
    *,
    modes: Sequence[str] = DEFAULT_MODES,
    router_fn: Callable[..., Any] | None = None,
    cache_policy: str = CACHE_BYPASS,
    cache_dir: Any = None,
) -> dict[str, Any]:
    """Score every mode on ``fixtures`` and return the report as plain data.

    ``router_fn`` takes what ``decision_router.ask`` takes and defaults to it.
    ``bypass`` draws a fresh answer for every row. ``replay`` answers from the
    cache in ``cache_dir`` and asks only for what is not there. Every row is
    checked before the first request, so a bad one costs nothing.
    """
    if cache_policy not in CACHE_POLICIES:
        raise ValueError(f"cache_policy must be one of {', '.join(CACHE_POLICIES)}")
    unknown = [mode for mode in modes if mode not in DEFAULT_MODES]
    if unknown or not modes:
        raise ValueError(f"each mode must be one of {', '.join(DEFAULT_MODES)}")
    rows = [_prepare(row, index) for index, row in enumerate(fixtures)]
    seen: set[str] = set()
    for row in rows:
        if row["id"] in seen:
            raise ValueError(f"fixture id {row['id']!r} appears more than once")
        seen.add(row["id"])

    route = router_fn if router_fn is not None else decision_router.ask
    common: dict[str, Any] = {}
    if cache_policy == CACHE_REPLAY:
        common["cache_dir"] = Path(cache_dir) if cache_dir is not None else jev_log.log_dir()
    scored: dict[str, Any] = {}
    for mode in modes:
        options = dict(common)
        if mode != CASCADE:
            options.update(providers=(mode,), second_opinion=False)
        results = [route(row["verb"], row["state"], **options) for row in rows]
        scored[mode] = _score(rows, results, mode)
    return {
        "fixtures": len(rows),
        "cache_policy": cache_policy,
        "questions_hashes": {verb: questions_hash(verb) for verb in sorted({r["verb"] for r in rows})},
        "modes": scored,
    }


def read_fixtures(path: Path) -> list[Any]:
    """Read one JSON object per line. Blank lines are skipped."""
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name} line {number} is not valid JSON: {exc}") from None
    return rows


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="decision_eval",
        description="Score decision models on labeled fixtures. Makes paid requests.",
    )
    parser.add_argument("--fixtures", required=True, type=Path, help="JSON Lines fixture file")
    parser.add_argument("--modes", default=",".join(DEFAULT_MODES), help="comma-separated modes")
    parser.add_argument("--cache-policy", choices=CACHE_POLICIES, default=CACHE_BYPASS)
    parser.add_argument("--cache-dir", type=Path, help="where replay keeps its answers")
    args = parser.parse_args(argv)
    try:
        report = evaluate_fixtures(
            read_fixtures(args.fixtures),
            modes=tuple(mode.strip() for mode in args.modes.split(",") if mode.strip()),
            cache_policy=args.cache_policy,
            cache_dir=args.cache_dir,
        )
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=False))
    return 0


__all__: Sequence[str] = (
    "DEFAULT_MODES",
    "evaluate_fixtures",
    "main",
    "questions_hash",
    "read_fixtures",
)


if __name__ == "__main__":
    sys.exit(main())
