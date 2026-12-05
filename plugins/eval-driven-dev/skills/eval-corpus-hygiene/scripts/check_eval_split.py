#!/usr/bin/env python3
"""Validate local development and held-out evaluation cases without printing case content."""

import argparse
import hashlib
import json
import re
from fractions import Fraction
from pathlib import Path

ORACLES = ("expected", "oracle", "rubric", "assertions", "ground_truth")
FIXTURE_FIELDS = {"world_fixture", "fixture", "fixtures", "fixture_payload"}
SENSITIVE = {
    "email": re.compile(r"\b[\w.+%-]+@[\w.-]+\.[a-z]{2,}\b", re.I),
    "phone": re.compile(
        r"(?<!\w)(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}(?!\w)"
        r"|(?<!\w)\+[1-9]\d{0,2}(?:[ .-]?\d){7,12}(?!\w)"
    ),
    "social security number": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "credential": re.compile(
        r"\b(?:sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{8,}|AKIA[0-9A-Z]{16}"
        r"|AIza[A-Za-z0-9_-]{35})|-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----"
    ),
}


def finding(rule_id, split, record, message):
    return {"rule_id": rule_id, "split": split, "record": record, "message": message}


def reject_constant(token):
    raise ValueError(f"Invalid JSON constant {token}")


def read_split(path, split, findings):
    """Yield (location, object) pairs. Locations are 1-based lines or array items."""
    try:
        source = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        findings.append(finding("MALFORMED_RECORD", split, None, "Invalid UTF-8."))
        return
    try:
        document = json.loads(source, parse_constant=reject_constant)
    except ValueError:
        # A whole JSONL file generally isn't a single JSON document.
        for index, line in enumerate(source.split("\n"), 1):
            if not line.strip():
                continue
            try:
                case = json.loads(line, parse_constant=reject_constant)
            except ValueError:
                findings.append(finding("MALFORMED_RECORD", split, index, "Invalid JSON."))
                continue
            if isinstance(case, dict):
                yield index, case
            else:
                findings.append(
                    finding("MALFORMED_RECORD", split, index, "Expected a case object.")
                )
        return

    if isinstance(document, dict) and "cases" in document:
        document = document["cases"]
        if not isinstance(document, list):
            findings.append(finding("MALFORMED_RECORD", split, None, "Expected a cases array."))
            return
    cases = document if isinstance(document, list) else [document]
    for index, case in enumerate(cases, 1):
        if isinstance(case, dict):
            yield index, case
        else:
            findings.append(finding("MALFORMED_RECORD", split, index, "Expected a case object."))


def has_expectation(value):
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(map(has_expectation, value.values()))
    if isinstance(value, list):
        return any(map(has_expectation, value))
    return value is not None  # False and zero are valid predictions to expect.


def prompt_text(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from prompt_text(item)
    elif isinstance(value, dict):
        for key in sorted(value):
            if key not in ("role", "type", "name", "metadata"):
                yield from prompt_text(value[key])


def prompt_hashes(case):
    for key in ("prompt", "input", "messages"):
        text = " ".join(prompt_text(case.get(key)))
        normalized = " ".join(text.casefold().split())
        if normalized:
            yield hashlib.sha256(normalized.encode("utf-8", errors="surrogatepass")).digest()


def fixture_strings(value, inside=False):
    if isinstance(value, dict):
        for key, item in value.items():
            if inside:
                yield key
            yield from fixture_strings(item, inside or key in FIXTURE_FIELDS)
    elif isinstance(value, list):
        for item in value:
            yield from fixture_strings(item, inside)
    elif inside and isinstance(value, (str, int, float)):
        yield str(value)


def validate(dev, held_out, target):
    findings = []
    seen_ids = set()
    dev_prompts = set()
    counts = {}
    for split, path in (("dev", dev), ("held_out", held_out)):
        count = 0
        for index, case in read_split(path, split, findings):
            count += 1
            ids = {
                str(case[key]).strip()
                for key in ("id", "case_id")
                if type(case.get(key)) in (str, int) and str(case[key]).strip()
            }
            if ids & seen_ids:
                findings.append(finding("LEAK_CASE_ID", split, index, "Case ID already used."))
            seen_ids.update(ids)
            hashes = set(prompt_hashes(case))
            if split == "dev":
                dev_prompts.update(hashes)
            elif hashes & dev_prompts:
                findings.append(finding("LEAK_PROMPT_HASH", split, index, "Prompt matches dev."))
            if not any(has_expectation(case.get(key)) for key in ORACLES):
                findings.append(
                    finding("MISSING_ORACLE", split, index, "Missing oracle expectation.")
                )
            detected = {
                kind
                for text in fixture_strings(case)
                for kind, pattern in SENSITIVE.items()
                if pattern.search(text)
            }
            for kind in sorted(detected):
                findings.append(
                    finding("FIXTURE_PII_OR_SECRET", split, index, f"Fixture contains {kind}.")
                )
        counts[split] = count
        if not count:
            findings.append(finding("SPLIT_EMPTY", split, None, "Split has no case objects."))

    total = sum(counts.values())
    if total:
        deviation = abs(Fraction(counts["dev"], total) - Fraction(str(target)))
        tolerance = max(Fraction(1, 20), Fraction(1, total))
        if deviation > tolerance:
            message = (
                f"{counts['dev']} of {total} cases are dev. Target {target:g} ± {float(tolerance):g}."
            )
            findings.append(finding("SPLIT_RATIO_OUT_OF_BOUNDS", "both", None, message))
    return {"counts": counts, "findings": findings}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev", type=Path, required=True, help="development JSON or JSONL file")
    parser.add_argument("--held-out", type=Path, required=True, help="held-out JSON or JSONL file")
    parser.add_argument("--json", action="store_true", help="emit counts and structured findings")
    parser.add_argument(
        "--allow-custom-ratio",
        type=float,
        default=0.70,
        metavar="R",
        help="target dev fraction strictly between 0 and 1 (default 0.70)",
    )
    args = parser.parse_args()
    if not 0 < args.allow_custom_ratio < 1:
        parser.error("--allow-custom-ratio must be strictly between 0 and 1")
    try:
        report = validate(args.dev, args.held_out, args.allow_custom_ratio)
    except OSError as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Cases: dev={report['counts']['dev']}, held_out={report['counts']['held_out']}")
        for item in report["findings"]:
            print("{rule_id} {split} (record {record}): {message}".format(**item))
    return int(bool(report["findings"]))


if __name__ == "__main__":
    raise SystemExit(main())
