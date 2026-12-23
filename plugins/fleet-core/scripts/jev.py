#!/usr/bin/env python3
"""``jev`` -- the command-line front door to the decision models (plan U5, issue #438).

Any harness that can run a shell command can use this without the plugin being
visible to it.  Output is JSON on standard output; failures exit non-zero with a
reason on standard error.

    jev ask --state '{"x":"hello"}' --noul 'Is `x` a greeting?'
    jev ask --state-file state.json --noul '...' --dry-run
    jev tier --state '{"task": {"description": "rename a variable across 12 files",
                                "default_tier": "sonnet/medium"}}'

    jev risk-tier --state '{"title": "Fix README typo"}'
    jev memory-curate --batch --state-file takeaways.json

A named verb goes through ``decision_router``: the provider matched to that verb,
failover, and a second opinion when the answer is uncertain.  Naming a
``--provider``, a ``--model`` or a ``--transport`` pins the call to one provider
instead.  ``jev ask`` has no verb to route by, so it asks TypeSafe unless told
otherwise.

``--dry-run`` prints the first request body and makes no call.  The body never
carries the credential -- it lives only in a request header -- so the dry run is
safe to print and to paste into an issue.

``jev memory-curate`` adds the promote, hold or drop verdict to its output, and
``--batch`` takes a JSON list of states.  State that is not JSON, and flags that do
not go together, exit 2 there; for the other verbs they exit 1.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path


def _load_sibling(name: str):
    """Load ``fleet_commons/<name>.py`` beside this script.

    Portable stand-in for ``fleet_commons_shim.load``. See the same helper in
    the fleet_commons modules: resolution is the directory that holds the
    modules, never the Claude Code plugin ladder.
    """
    import importlib.util
    import sys

    sibling_dir = Path(__file__).resolve().parent / "fleet_commons"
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
decision_router = _load_sibling("decision_router")
jev_log = _load_sibling("jev_log")
jev_sweep = _load_sibling("jev_sweep")
jev_verbs = _load_sibling("jev_verbs")


def _fail(message: str, code: int = 1) -> int:
    print(f"ERROR: {message}", file=sys.stderr)
    return code


def _refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not a JSON value")


def _load_state(args: argparse.Namespace, *, strict: bool = False) -> object:
    """``strict`` refuses ``NaN`` and the infinities, which Python reads and JSON does not have."""
    if args.state is not None and args.state_file is not None:
        raise ValueError("pass either --state or --state-file, not both")
    if args.state_file is not None:
        path = Path(args.state_file)
        if not path.is_file():
            raise ValueError(f"no such state file: {path}")
        raw = path.read_text(encoding="utf-8")
    elif args.state is not None:
        raw = args.state
    else:
        raise ValueError("a state is required; pass --state or --state-file")
    try:
        return json.loads(raw, parse_constant=_refuse_constant if strict else None)
    except ValueError as exc:
        source = "--state-file" if args.state_file else "--state"
        raise ValueError(f"{source} is not valid JSON: {exc}") from None


def _questions_from_flags(args: argparse.Namespace) -> dict[str, object]:
    questions: dict[str, object] = {}
    for index, instructions in enumerate(args.noul or []):
        questions[f"noul_{index + 1}" if index else "noul"] = {
            "type": "noul",
            "instructions": instructions,
        }
    for index, spec in enumerate(args.choice or []):
        instructions, _, options = spec.partition("::")
        if not options:
            raise ValueError(
                "--choice takes 'question::option1,option2'; no '::' separator was found"
            )
        criteria = {opt.strip(): "" for opt in options.split(",") if opt.strip()}
        if len(criteria) < 2:
            raise ValueError("--choice needs at least two comma-separated options")
        questions[f"choice_{index + 1}" if index else "choice"] = {
            "type": "choice",
            "instructions": instructions,
            "criteria": criteria,
        }
    for index, spec in enumerate(args.score or []):
        instructions, _, levels = spec.partition("::")
        if not levels:
            raise ValueError("--score takes 'question::low,medium,high'; no '::' separator found")
        ordered = [level.strip() for level in levels.split(",") if level.strip()]
        if len(ordered) < 2:
            raise ValueError("--score needs at least two ordered levels")
        questions[f"score_{index + 1}" if index else "score"] = {
            "type": "score",
            "instructions": instructions,
            "criteria": ordered,
        }
    if not questions:
        raise ValueError("at least one of --noul, --choice or --score is required")
    return questions


def _emit(payload: object) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True, default=str))


def _pinned_provider(args: argparse.Namespace) -> str | None:
    """The one provider the flags ask for, or ``None`` when the verb may be routed."""
    if args.transport and args.provider not in (None, decision_router.TYPESAFE):
        raise ValueError("--transport applies to the typesafe provider only")
    if args.provider or args.transport:
        return args.provider or decision_router.TYPESAFE
    if not args.model:
        return None
    for provider in systemone_client.PROVIDERS:
        try:
            systemone_client.resolve_model(provider, args.model)
        except systemone_client.SystemOneConfigError:
            continue
        return provider
    raise ValueError("--model names no model that any provider here accepts")


def _dry_run(provider: str, state: object, questions: dict[str, object], model: str | None) -> int:
    try:
        if provider == decision_router.TYPESAFE:
            prepared = typesafe_client.prepare_state(state, questions)
            body = typesafe_client.build_body(prepared, typesafe_client.resolve_model(model))
        else:
            prepared = systemone_client.build_request(
                state, questions, provider=provider, model=model
            )
            body = prepared.body
    except (typesafe_client.TypeSafeClientError, systemone_client.SystemOneError) as exc:
        return _fail(str(exc))
    _emit(
        {
            "dry_run": True,
            "provider": provider,
            "request": body,
            "truncation": list(prepared.truncation),
        }
    )
    return 0


def _ask_one(
    provider: str, state: object, questions: dict[str, object], args: argparse.Namespace
) -> tuple[object, dict[str, object]]:
    """An ad-hoc question set to one provider, with no routing and no second opinion."""
    if provider == decision_router.TYPESAFE:
        result = typesafe_client.ask(state, questions, model=args.model, transport=args.transport)
        return result, result.to_dict()
    result = decision_router.call_provider(provider, state, questions, model=args.model)
    note = "" if result.ok else f"{provider}: {result.reason}"
    return result, {
        **result.to_dict(),
        "answers": result.answers,
        "model": result.model,
        "truncation": list(result.truncation),
        "note": note,
    }


def _log_answers(
    args: argparse.Namespace,
    decision_id: str,
    state: object,
    questions: dict[str, object],
    payload: dict[str, object],
) -> None:
    models = payload.get("answer_models") or {}
    for key, answer in payload["answers"].items():
        jev_log.record_verdict(
            decision_id=f"{decision_id}:{key}",
            state=state,
            questions=questions,
            answer=answer,
            confidence=typesafe_client.answer_confidence(answer),
            threshold=args.confidence_floor,
            resolved_model=models.get(key, payload["model"]),
        )


def _run_ask(args: argparse.Namespace, questions: dict[str, object]) -> int:
    try:
        state = _load_state(args)
        pinned = _pinned_provider(args)
    except ValueError as exc:
        return _fail(str(exc))

    if args.dry_run:
        routed = decision_router.ROUTES.get(args.verb)
        first = pinned or (routed.chain[0] if routed else decision_router.TYPESAFE)
        return _dry_run(first, state, questions, args.model)

    if args.verb == "ask":
        result, payload = _ask_one(pinned or decision_router.TYPESAFE, state, questions, args)
    else:
        result = decision_router.ask(
            args.verb, state, questions=questions, model=args.model, transport=args.transport,
            providers=(pinned,) if pinned else None,
        )
        payload = result.to_dict()

    if result.status != typesafe_client.STATUS_OK:
        _emit(payload)
        return _fail(payload.get("note") or f"the request failed with status {result.status}")

    if args.log:
        _log_answers(args, args.decision_id or args.verb, state, questions, payload)

    _emit(payload)
    return 0


def _run_curate(args: argparse.Namespace, questions: dict[str, object]) -> int:
    """Exit 2 on state or flags it cannot use, 1 when nobody judged one takeaway, else 0.

    A batch exits 0 whatever its items say, because each one carries its own status.
    """
    try:
        state = _load_state(args, strict=True)
        pinned = _pinned_provider(args)
        if args.batch and (pinned or args.dry_run):
            raise ValueError(
                "--batch chooses its own providers; it does not take --provider, --model, "
                "--transport or --dry-run"
            )
        if args.batch and not isinstance(state, list):
            raise ValueError("--batch takes a JSON list of states")
    except ValueError as exc:
        return _fail(str(exc), 2)

    if args.dry_run:
        first = pinned or decision_router.ROUTES[args.verb].chain[0]
        return _dry_run(first, state, questions, args.model)

    decision_id = args.decision_id or args.verb
    if args.batch:
        payload = decision_router.ask_batch(args.verb, state)
        judged = [
            (f"{decision_id}:{index}", item_state, item)
            for index, (item_state, item) in enumerate(zip(state, payload["items"], strict=True))
        ]
    else:
        payload = decision_router.ask_memory_curate(
            state, model=args.model, transport=args.transport,
            providers=(pinned,) if pinned else None,
        )
        judged = [(decision_id, state, payload)]

    if args.log:
        for item_id, item_state, item in judged:
            _log_answers(args, item_id, item_state, questions, item)

    _emit(payload)
    if payload["status"] != decision_router.STATUS_OK:
        return _fail(payload["note"])
    return 0


class _Usage(Exception):
    """A sweep flag is missing, unreadable, or not the shape the command accepts."""


def _read_json(path: str, label: str) -> object:
    file = Path(path)
    if not file.is_file():
        raise _Usage(f"no such {label} file: {file}")
    try:
        raw = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise _Usage(f"{label} could not be read: {exc}") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise _Usage(f"{label} is not valid JSON: {exc}") from exc


def _run_sweep(args: argparse.Namespace) -> int:
    """Exit 0 when the classifier fails open. Exit 2 is a usage error, not ask's exit 1."""
    try:
        bank = _read_json(args.bank, "bank")
        prepared = _read_json(args.pieces, "pieces")
        thresholds = _read_json(args.thresholds, "thresholds")
        rate = _read_json(args.rate, "rate")
        result = jev_sweep.sweep(
            bank, prepared, thresholds, rate, repo=args.repo, head=args.head,
        )
    except (_Usage, jev_sweep.SweepInputError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    _emit(result)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jev", description="Typed judgments from the System One decision models."
    )
    sub = parser.add_subparsers(dest="verb", required=True)

    def _add_common(target: argparse.ArgumentParser) -> None:
        target.add_argument("--state", help="the state as an inline JSON document")
        target.add_argument("--state-file", help="a file holding the state as JSON")
        target.add_argument("--provider", choices=list(systemone_client.PROVIDERS))
        target.add_argument("--model", help="a model name; pins the call to its provider")
        target.add_argument("--transport", choices=list(typesafe_client.TRANSPORTS))
        target.add_argument(
            "--dry-run",
            action="store_true",
            help="print the request body and make no call",
        )
        target.add_argument("--log", action="store_true", help="append to the verdict log")
        target.add_argument("--decision-id", help="identifier recorded in the verdict log")

    ask = sub.add_parser("ask", help="ask an ad-hoc question set")
    _add_common(ask)
    ask.add_argument("--noul", action="append", help="a yes/no question")
    ask.add_argument("--choice", action="append", help="'question::option1,option2'")
    ask.add_argument("--score", action="append", help="'question::low,medium,high'")
    ask.set_defaults(confidence_floor=None)

    for name in jev_verbs.verb_names():
        verb = jev_verbs.VERBS[name]
        target = sub.add_parser(name, help=f"{verb.summary} ({verb.state_help})")
        _add_common(target)
        target.set_defaults(confidence_floor=verb.confidence_floor)
        if name == decision_router.CURATE_VERB:
            target.add_argument(
                "--batch",
                action="store_true",
                help="the state is a JSON list; judge each entry and keep the order",
            )

    sweep = sub.add_parser("sweep", help="classify pieces into a where-to-look list")
    sweep.add_argument("--bank", required=True, help="question bank JSON file")
    sweep.add_argument("--pieces", required=True, help="piece list JSON file")
    sweep.add_argument("--thresholds", required=True, help="threshold map JSON file")
    sweep.add_argument("--rate", required=True, help="five-category rate JSON file")
    sweep.add_argument("--repo", default="local", help="repository name recorded on each verdict")
    sweep.add_argument("--head", default="unknown", help="head revision recorded on each verdict")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.verb == "sweep":
        return _run_sweep(args)

    if args.verb == "ask":
        try:
            questions = _questions_from_flags(args)
        except ValueError as exc:
            return _fail(str(exc))
    else:
        questions = jev_verbs.VERBS[args.verb].question_set()

    if args.verb == decision_router.CURATE_VERB:
        return _run_curate(args, questions)
    return _run_ask(args, questions)


if __name__ == "__main__":
    sys.exit(main())
