"""Tier-0 security boundary, QA Directive checks, and the team-hermod intake compiler.

Three jobs, all offline and pure standard library:

* refuse the five-section fast track to a low-risk defect that touches the Tier-0
  security boundary;
* validate a card's `### QA Directive` section;
* compile a valid `mode: hermod` directive into a team-hermod request, as the JSON job
  payload or as the Markdown intake brief.

The vocabulary and the boundary patterns come from the vendored contract data. The
intake shape follows team-hermod `docs/intake/job-payload.schema.json` and
`docs/intake/verify-handoff-contract.md` at ef575f3c05d71a8c818b554c1a0e8e5acb06cc0c.
"""

from __future__ import annotations

import importlib.util
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

_CONTRACT_DATA_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "generated" / "issue_contract_data.py"
)
_spec = importlib.util.spec_from_file_location("issue_contract_data", _CONTRACT_DATA_PATH)
if _spec is None or _spec.loader is None:  # pragma: no cover - defensive
    raise ImportError(f"vendored issue-contract data not loadable at {_CONTRACT_DATA_PATH}")
_contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_contract)


def _compile_from_data(pattern: str, flag_names: Iterable[str]) -> re.Pattern[str]:
    """Compile a vendored regex source string with its list of flag names."""
    flags = 0
    for name in flag_names:
        flags |= getattr(re, name)
    return re.compile(pattern, flags)


# BEGIN shared-card-checks
# This block is identical, character for character, in home-lab `card_validator.py`
# and mission-control `qa_directive.py`: both gates must give an author the same
# answer in the same words. Change both copies together; mission-control's
# `test_card_validator_agreement.py` compares them. Everything here is pure standard
# library, and the vocabulary comes from the vendored contract data (KTD2).

QA_REQUIRED_LABEL = "qa:required"
_QA_VOCABULARY = _contract.QA_PARSING["qa_directive"]
QA_MODES = tuple(_QA_VOCABULARY["modes"])
QA_ENVIRONMENTS = tuple(_QA_VOCABULARY["environments"])
QA_BENCH_TAGS = tuple(_QA_VOCABULARY["bench_tags"])
_QA_NONE_MARKER = _QA_VOCABULARY["none_marker"]
_QA_PREFIX = f"**{_contract.FIELD_HEADERS['qa_directive']}**: "
_QA_TAG_GUIDE = f"(valid bench tags: {', '.join(QA_BENCH_TAGS)})"
_QA_SCALAR_KEYS = ("mode", "type", "system", "repo", "environment", "priority", "regression_ring")
_QA_LIST_KEYS = ("bench_tags", "personas", "journeys", "desired_outcomes")

_FOLDED_PLACEHOLDERS = frozenset(line.strip().lower() for line in _contract.PLACEHOLDER_LINES)

_TIER0_BOUNDARY_RES = {
    category: _compile_from_data(spec["pattern"], spec["flags"])
    for category, spec in _contract.TIER0_SECURITY_BOUNDARY_PATTERNS.items()
}
if not _TIER0_BOUNDARY_RES:
    raise ImportError("vendored issue-contract data carries no Tier-0 security boundary patterns")

# Credential shapes that must never sit in a QA Directive, which is copied into another
# repository's issue. Matching is deliberately broad: a false alarm costs one reworded
# line, a miss publishes a credential. Failures never repeat the matched text.
_SECRET_RES = tuple(
    re.compile(pattern)
    for pattern in (
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY",
        r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{6,}",
        r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{6,}",
        r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{6,}",
        r"(?<![A-Za-z0-9])[prs]k_(?:live|test)_[A-Za-z0-9]{6,}",
        r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{8,}",
        r"(?<![A-Za-z0-9])xox[abprs]-[A-Za-z0-9-]{6,}",
        r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}",
        r"://[^/\s:@]+:[^/\s@]+@",
        r"(?i)(?<![a-z])bearer\s+[A-Za-z0-9._~+/=$:{}-]{3,}",
        r"(?i)(?<![a-z])authorization[\"'`*]*\s*[:=]\s*[\"'`*]*(?:basic|digest|token)\s+\S",
        # name=value and name: value on one line, with an optional prefix (QA_PASSWORD=...).
        r"(?i)(?:password|passwd|pwd|pass[-_ ]?phrase|pass[-_ ]?code|access[-_ ]?code"
        r"|(?:api|access|private|signing)[-_ ]?key|secret|token|(?<![a-z])(?:otp|pin))"
        r"[\"'`*]*[^\S\n]*[:=][^\S\n]*[^\s]",
    )
)


def contains_secret(text: str) -> bool:
    """True when `text` holds something shaped like a credential value."""
    return any(pattern.search(text) for pattern in _SECRET_RES)


def _has_content(text: str) -> bool:
    """True when `text` holds more than blank lines and template placeholders."""
    lines = (line.strip() for line in text.splitlines())
    return any(line and line.lower() not in _FOLDED_PLACEHOLDERS for line in lines)


def missing_relaxed_fields(fields: Mapping[str, str], relaxed: Iterable[str]) -> list[str]:
    """The `relaxed` baseline fields the card leaves absent, empty or as placeholders.

    Same rule as infiquetra-sdlc `planning_readiness.py`: an explicit `_none_` is an
    answer, a bare `None` is a placeholder. The older context-link parsing accepts both,
    but it only decides whether a required section is present.
    """
    return [name for name in relaxed if not _has_content(fields.get(name, ""))]


def tier0_boundary_failure(missing: Sequence[str], title: str, body: str) -> str | None:
    """Refuse the low-risk defect fast track to a card inside the security boundary.

    `missing` names the baseline fields the card omits only because the fast track
    relaxes them. A card that omits none does not rely on the fast track and passes.
    The title and the whole body are scanned, so a term cannot hide in any section.
    """
    if not missing:
        return None
    text = f"{title}\n{body}"
    categories = [name for name, pattern in _TIER0_BOUNDARY_RES.items() if pattern.search(text)]
    if not categories:
        return None
    return (
        f"C4 failed: the card touches the Tier-0 security boundary ({', '.join(categories)}), "
        f"so it does not get the low-risk defect fast track; supply {', '.join(missing)}; "
        "promote Risk to medium or higher and supply the full 9/12 sections"
    )


def _qa_words(item: str) -> str:
    """The item without the brackets, quotes and asterisks around it."""
    return item.strip("[]\"'`*, ")


def _says_nothing(item: str) -> bool:
    words = _qa_words(item)
    return words.lower() == _QA_NONE_MARKER or not _has_content(words)


def _qa_items(key: str, text: str) -> list[str]:
    """Split one value or bullet of a list key.

    Free text drops blanks, placeholders and bare punctuation, so `[]` has no items.
    Bench tags keep every nonempty token: a malformed one is refused later, never ignored.
    """
    if key == "bench_tags":
        tags = (part.strip("[]`\"'*") or part.strip("[]") for part in re.split(r"[,\s]+", text))
        return [tag for tag in tags if tag]
    if key == "personas":
        parts = text.strip().strip("[]").split(",")
    else:
        parts = re.sub(r"^\[[ xX]\]\s*", "", text.strip()).split(";")
    items = (part.strip() for part in parts)
    return [item for item in items if re.search(r"\w", item) and not _says_nothing(item)]


def _parse_qa_directive(text: str) -> dict[str, Any]:
    """Read the directive's `key: value` lines; list keys may continue as bullets.

    Later duplicates replace earlier ones. Unknown keys and prose are ignored.
    """
    scalars: dict[str, str] = {}
    lists: dict[str, list[str]] = {key: [] for key in _QA_LIST_KEYS}
    open_key = ""
    open_indent = -1  # indent of the open list's own bullet; -1 when it is not a bullet
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("```", "~~~")):
            continue
        indent = len(raw_line) - len(raw_line.lstrip())
        bulleted = line[0] in "-*+" and line[1:2].isspace()
        content = line[1:].strip() if bulleted else line
        head, colon, value = content.partition(":")
        key = re.sub(r"[\s-]+", "_", head.strip(" *_`").lower()) if colon else ""
        starts_key = not bulleted or not open_key or indent <= open_indent
        if key in _QA_SCALAR_KEYS and starts_key:
            scalars[key] = value.strip(" \t*`\"'")
            open_key = ""
        elif key in _QA_LIST_KEYS and starts_key:
            lists[key] = _qa_items(key, value.strip(" \t*"))
            open_key, open_indent = key, indent if bulleted else -1
        elif open_key and bulleted:
            lists[open_key].extend(_qa_items(open_key, content))
        elif open_key and indent and lists[open_key] and open_key != "bench_tags":
            lists[open_key][-1] += f" {content}"
        elif open_key and (indent or not re.match(r"[A-Za-z_-]+:(?:\s|$)", content)):
            lists[open_key].extend(_qa_items(open_key, content))
        else:
            open_key = ""
    for key, items in lists.items():
        # Only placeholders, or only labels without a value such as `urls: []`: an empty list.
        # Beside a real item they stay: `Search:` may head a step, and a stray tag is an error.
        if key == "bench_tags":
            empty = all(_says_nothing(item) for item in items)
        else:
            empty = all(_qa_words(item).endswith(":") for item in items)
        if empty:
            lists[key] = []
    # None means the key was left out. A blank value stays "", which is not a boolean.
    ring = scalars["regression_ring"].lower() if "regression_ring" in scalars else None
    return {
        "mode": scalars.get("mode", ""),
        "type": scalars.get("type", ""),
        "system": scalars.get("system") or scalars.get("repo", ""),
        "environment": scalars.get("environment", ""),
        "priority": scalars.get("priority", ""),
        "bench_tags": list(dict.fromkeys(lists["bench_tags"])),
        "personas": lists["personas"],
        "journeys": lists["journeys"] + lists["desired_outcomes"],
        "regression_ring": {"true": True, "false": False}.get(ring, ring),
    }


def check_qa_directive(
    text: str | None, labels: Iterable[str]
) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate a card's QA Directive section; return (directive, failures).

    `text` is None when the card has no such section. The directive is returned only
    when the section is filled in and valid. No failure repeats what the author typed,
    except a bench tag that has the shape of one.
    """
    required = QA_REQUIRED_LABEL in set(labels)
    unmet = f"{_QA_PREFIX}label `{QA_REQUIRED_LABEL}` needs mode hermod or self-verify, but "
    if text is None or text.strip().lower() == _QA_NONE_MARKER or not _has_content(text):
        if not required:
            return None, []
        state = "empty"
        if text is None:
            state = "missing"
        elif text.strip().lower() == _QA_NONE_MARKER:
            state = f"declared `{_QA_NONE_MARKER}`"
        return None, [f"{unmet}the section is {state} {_QA_TAG_GUIDE}"]
    if contains_secret(text):
        return None, [
            f"{_QA_PREFIX}contains an inline secret or credential (value withheld); remove it "
            f"and name where the credential is stored instead {_QA_TAG_GUIDE}"
        ]

    directive = _parse_qa_directive(text)
    mode, environment = directive["mode"], directive["environment"]
    hermod = mode == "hermod"
    failures: list[str] = []
    if mode not in QA_MODES:
        problem = "mode is not valid" if mode else "mode is required"
        failures.append(f"{_QA_PREFIX}{problem} (use one of: {', '.join(QA_MODES)})")
    elif required and mode == "none":
        failures.append(f"{unmet}the directive says `mode: none` {_QA_TAG_GUIDE}")
    if environment not in QA_ENVIRONMENTS and (environment or hermod):
        problem = "environment is not valid" if environment else "mode hermod needs environment"
        failures.append(f"{_QA_PREFIX}{problem} (use one of: {', '.join(QA_ENVIRONMENTS)})")
    unknown = [tag for tag in directive["bench_tags"] if tag not in QA_BENCH_TAGS]
    if unknown:
        shown = ", ".join(
            tag if re.fullmatch(r"env:[a-z0-9-]{1,40}", tag) else "(value withheld)"
            for tag in unknown
        )
        failures.append(f"{_QA_PREFIX}unknown bench tag {shown} {_QA_TAG_GUIDE}")
    elif hermod and not directive["bench_tags"]:
        failures.append(f"{_QA_PREFIX}mode hermod needs at least one bench tag {_QA_TAG_GUIDE}")
    if hermod and not directive["journeys"]:
        failures.append(
            f"{_QA_PREFIX}mode hermod needs at least one journey (a bullet under `journeys:`)"
        )
    if directive["regression_ring"] not in (True, False, None):
        failures.append(f"{_QA_PREFIX}regression_ring is not valid (use true or false)")
    return (None if failures else directive), failures


# END shared-card-checks


# --------------------------------------------------------------------------- #
# team-hermod intake compiler
# --------------------------------------------------------------------------- #

JOB_TYPES = ("engagement", "e2e", "security-privacy", "retest")
PRIORITIES = ("P0", "P1", "P2", "P3")
_PRIORITY_BY_LABEL = (("critical", "P0"), ("high-priority", "P1"))
_DEFAULT_PRIORITY = "P2"
_MAX_TEXT = 300
_MAX_OUTCOME = 8000
_MAX_OUTCOMES = 50
_MAX_PERSONAS = 30


class QaIntakeError(ValueError):
    """The directive or the build details cannot become a team-hermod request."""


def _bounded(name: str, value: str, limit: int = _MAX_TEXT) -> str:
    """One line of text within the intake schema's limits. Errors never repeat the value."""
    text = " ".join(value.split())
    if not text:
        raise QaIntakeError(f"{name} must not be empty")
    if len(text) > limit:
        raise QaIntakeError(f"{name} is longer than {limit} characters")
    if contains_secret(text):
        raise QaIntakeError(f"{name} contains an inline secret or credential (value withheld)")
    return text


def compile_qa_intake_payload(
    directive: Mapping[str, Any],
    *,
    title: str,
    source_issue: str,
    build: str,
    requester: str = "mission-control",
    labels: Iterable[str] = (),
) -> dict[str, Any]:
    """Map a validated `mode: hermod` directive onto the team-hermod job payload.

    `source_issue` is the qualified reference, `owner/repo#number`. The repository is the
    system under test unless the directive names one.
    """
    if directive.get("mode") != "hermod":
        raise QaIntakeError("only a QA Directive with mode hermod compiles to a QA intake")
    label_set = set(labels)
    priority = directive["priority"]
    if priority not in PRIORITIES:
        by_label = (level for label, level in _PRIORITY_BY_LABEL if label in label_set)
        priority = next(by_label, _DEFAULT_PRIORITY)
    personas, journeys = directive["personas"], directive["journeys"]
    if len(personas) > _MAX_PERSONAS or len(journeys) > _MAX_OUTCOMES:
        raise QaIntakeError(
            f"a QA intake takes at most {_MAX_PERSONAS} personas and {_MAX_OUTCOMES} journeys"
        )
    ring = directive["regression_ring"]
    return {
        "type": directive["type"] if directive["type"] in JOB_TYPES else "e2e",
        "title": _bounded("title", title.strip()[:_MAX_TEXT]),
        "system": _bounded("system", directive["system"] or source_issue.partition("#")[0]),
        "environment": directive["environment"],
        "priority": priority,
        "requester": _bounded("requester", requester),
        "build": _bounded("build", build),
        "desired_outcomes": [_bounded("journey", item, _MAX_OUTCOME) for item in journeys],
        "personas": [_bounded("persona", item) for item in personas],
        "target_issues": [_bounded("source issue", source_issue)],
        "regression_ring": True if ring is None else ring,
        "bench_tags": list(directive["bench_tags"]),
    }


def _how_to_reach(build: str, repository: str) -> str:
    """Where the testers get the build, from the build reference alone."""
    if re.match(r"https?://", build):
        return f"Open or install it from {build}"
    # An all-digit reference is a build number unless it has a full SHA's length.
    if re.fullmatch(r"[0-9a-f]{40}|(?=\d*[a-f])[0-9a-f]{7,39}", build):
        return f"Commit https://github.com/{repository}/commit/{build}"
    return f"Version `{build}` of https://github.com/{repository} (see its releases and tags)"


def render_qa_intake_markdown(payload: Mapping[str, Any]) -> str:
    """Render the payload as a team-hermod intake brief.

    `Bench tags:` stays on one line because the QA lead routes on it. The section names
    are the ones the team-hermod issue forms use.
    """
    source = payload["target_issues"][0]
    repository, _, number = source.partition("#")
    build = payload["build"]
    sections = (
        ("System / product", payload["system"]),
        (
            "Build / version / commit under test",
            f"- Build: `{build}`\n- How to reach it: {_how_to_reach(build, repository)}",
        ),
        ("Environment", payload["environment"]),
        ("Desired outcomes", _bullets(payload["desired_outcomes"])),
        ("Personas / roles involved", _bullets(payload["personas"]) or "Not specified"),
        ("Regression ring", "Yes" if payload["regression_ring"] else "No"),
        ("Priority", payload["priority"]),
        (
            "Product issues to attach scenarios to",
            f"- {source}: https://github.com/{repository}/issues/{number}",
        ),
        ("Request type", payload["type"]),
        ("Requester / point of contact", payload["requester"]),
        ("Hygiene", "No secrets, codes or token links in this issue."),
    )
    lines = [f"# {payload['title']}", "", f"Bench tags: {', '.join(payload['bench_tags'])}", ""]
    for heading, text in sections:
        lines += [f"### {heading}", "", text, ""]
    return "\n".join(lines).rstrip() + "\n"


def _bullets(items: Sequence[str]) -> str:
    return "\n".join(f"- {item}" for item in items)
