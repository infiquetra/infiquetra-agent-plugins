"""Render issue drafts from validated security-audit findings.json records."""

import json
import re
from dataclasses import dataclass
from pathlib import Path


FINGERPRINT = r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*"
MARKER = re.compile(r"<!-- security-audit:fingerprint=(" + FINGERPRINT + r") -->")
PRIORITY = {"critical": "P0", "high": "P1", "medium": "P2", "low": "P3", "informational": "P3"}


@dataclass
class AuditCard:
    fingerprint: str
    verdict: str
    title: str
    body: str
    labels: tuple[str, ...]
    fields: dict[str, str]

    @property
    def marker(self) -> str:
        return f"<!-- security-audit:fingerprint={self.fingerprint} -->"


def _text(value: str) -> str:
    # Keep report prose inside its section and prevent forged workflow markers.
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty report text")
    return " ".join(value.split()).replace("<", "&lt;")


def _render(record: dict, objective: str) -> AuditCard:
    fp = record["fingerprint"]
    if not isinstance(fp, str) or not re.fullmatch(FINGERPRINT, fp):
        raise ValueError("invalid security-audit fingerprint")
    verdict = record["verdict"]
    if verdict == "rejected":
        return AuditCard(
            fp,
            verdict,
            "",
            _text(record["reason"]),
            (),
            {"Stage": "Retro", "Status": "Ready to close"},
        )

    title = _text(record["title"])
    description = _text(record["description"])
    fields = {"Objective": _text(objective)}
    if verdict == "needs_validation":
        prefix = "[EXPLORATION]"
        labels = ("exploration", "research")
        fields.update(Stage="Intake", Status="Triage")
        sections = {
            "Research Question": f"Does the evidence support this claim? {_text(record['claimed_root_cause'])}",
            "Context": description,
            "Success Criteria": "Record the evidence that confirms or refutes the claim.",
            "Timebox": "Agree on a time limit during triage.",
            "Evaluation Criteria": "Compare the observed behavior with the intended behavior.",
            "Deliverables": "A disposition and supporting evidence for this finding.",
            "Key Questions to Answer": "\n".join(f"- {_text(b)}" for b in record["blockers"]),
            "Investigation Approach": "\n".join(
                f"- {where}: {_text(plan)}"
                for where, plan in record["validation_plan"].items()
                if where in {"local", "deployment"}
            )
            or "Review the outstanding blockers during triage.",
            "Objective field option (optional)": fields["Objective"],
        }
    elif verdict == "confirmed":
        prefix = "[DEFECT]"
        labels = ("defect", "needs-plan")
        severity = record["severity"]["overall_severity"]
        fields.update(Stage="Shaping", Status="Defining requirements", Priority=PRIORITY[severity])
        evidence = record["evidence"]
        paths = dict.fromkeys(_text(e["file"]) for e in evidence)
        sections = {
            "Objective": _text(record["remediation"]["strategy"]),
            "Intent": f"{description}\n\nIntended behavior: {_text(record['intended_behavior'])}",
            "Out-of-scope / non-goals": "Limit the change to the reported root cause.",
            "Inputs inventory": "\n".join(
                f"- {_text(e['file'])}:{int(e['line'])}" for e in evidence
            ),
            "Files expected to change": "\n".join(f"- `./{p}`" for p in paths),
            "Tests to add or update": f"Add regression coverage for: {_text(record['intended_behavior'])}",
            "Failure modes / pre-mortem": _text(record["root_cause"]),
            "Stop conditions": "Return to triage if the cited evidence no longer matches the code.",
            "Context library links": "_none_",
            "Notes / conventions": f"Audit severity: {severity}. Board objective: {fields['Objective']}.",
            "Acceptance criteria": (
                f"- [ ] A regression test demonstrates: {_text(record['intended_behavior'])}\n"
                "- [ ] Re-run the security audit and validate the new report with "
                "`node validate-findings.cjs findings.json`. The fingerprint is absent or rejected."
            ),
            "Verification": "```sh\nnode validate-findings.cjs findings.json\n```",
            "Risk": {"critical": "high", "informational": "low"}.get(severity, severity),
        }
    else:
        raise ValueError(f"unknown audit verdict {verdict!r}")

    body = "\n\n".join(f"### {name}\n\n{value}" for name, value in sections.items())
    card = AuditCard(fp, verdict, f"{prefix} {title}", body, labels, fields)
    card.body += f"\n\n{card.marker}"
    return card


def read_cards(path: Path, objective: str) -> list[AuditCard]:
    """Check the consumed fields and deduplicate before issuing any GitHub writes."""
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(records, list):
            raise ValueError("expected an array of validated findings")
        cards: dict[str, AuditCard] = {}
        for index, record in enumerate(records, start=1):
            try:
                card = _render(record, objective)
            except (KeyError, TypeError, AttributeError, ValueError) as exc:
                raise ValueError(f"record {index}: {exc}") from exc
            if cards.setdefault(card.fingerprint, card) != card:
                raise ValueError(f"conflicting records for fingerprint {card.fingerprint!r}")
        return list(cards.values())
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Cannot ingest {path}: {exc}") from exc
