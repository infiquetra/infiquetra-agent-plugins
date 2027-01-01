#!/usr/bin/env python3
"""Read-only six-state operator board projection over stored GitHub Project fields.

Maps existing ``stage_flow`` Stage/Status values, issue state, reviewer labels, and optional
audit/review/validation signals into the six operator states without mutating any stored
GitHub Project fields, options, or cross-board automation:

    Shaping -> Ready -> In Progress -> In Review -> Awaiting Validation -> Done

Condition flags (``blocked``, ``needs_jeff``, ``not_picked_up``, ``evidence_out_of_date``)
ride alongside the state rather than replacing it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

SIX_STATES: tuple[str, ...] = (
    "Shaping",
    "Ready",
    "In Progress",
    "In Review",
    "Awaiting Validation",
    "Done",
)

CONDITION_FLAGS: tuple[str, ...] = (
    "blocked",
    "needs_jeff",
    "not_picked_up",
    "evidence_out_of_date",
)

REVIEWER_LABEL_PREFIX = "review:"

# Stored stage_flow Status -> operator state (and legacy Mount Olympus read-only history).
# Cross-cutting "Blocked" is handled separately so its underlying Stage selects the state.
STORED_STATUS_TO_STATE: dict[str, str] = {
    # Intake & Shaping & pre-Ready Planning
    "": "Shaping",
    "No Status": "Shaping",
    "Capturing": "Shaping",
    "Needs clarification": "Shaping",
    "Triage": "Shaping",
    "Backlog": "Shaping",
    "Discovering": "Shaping",
    "Defining requirements": "Shaping",
    "Designing": "Shaping",
    "Design review": "Shaping",
    "Execution planning": "Shaping",
    # Ready (board status alone does not prove an audit passed or authorize work)
    "Ready for Planning": "Ready",
    "Ready for Active": "Ready",
    # In Progress (active work before independent review)
    "Implementing": "In Progress",
    "Integrating": "In Progress",
    # In Review (one continuous phase covering independent review and builder corrections)
    "Code review": "In Review",
    "Repairing": "In Review",
    # Awaiting Validation (review/corrections complete, delivering or waiting on validation)
    "Ready to merge": "Awaiting Validation",
    "Deploying to non-production": "Awaiting Validation",
    "Awaiting verification": "Awaiting Validation",
    "Verifying": "Awaiting Validation",
    "Verification failed": "Awaiting Validation",
    "Closeout": "Awaiting Validation",
    "Ready to close": "Awaiting Validation",
    "Gathering evidence": "Awaiting Validation",
    "Awaiting operator input": "Awaiting Validation",
    "Capturing learnings": "Awaiting Validation",
    # Legacy Mount Olympus read-only timeline aliases
    "Idea": "Shaping",
    "Ready": "Ready",
    "Assigned": "In Progress",
    "In Review": "In Review",
    "Done": "Done",
    "Done / Closed": "Done",
}

_STAGE_FALLBACK_TO_STATE: dict[str, str] = {
    "Intake": "Shaping",
    "Shaping": "Shaping",
    "Planning": "Shaping",
    "Active": "In Progress",
    "Verify": "Awaiting Validation",
    "Retro": "Awaiting Validation",
}

_VALIDATION_STATUSES = frozenset(
    {
        "Ready to merge",
        "Deploying to non-production",
        "Awaiting verification",
        "Verifying",
        "Verification failed",
        "Closeout",
        "Ready to close",
        "Gathering evidence",
        "Awaiting operator input",
        "Capturing learnings",
    }
)

_BLOCKED_LABELS = frozenset({"blocked", "pause/operator-deferred"})
_NEEDS_JEFF_LABELS = frozenset(
    {"needs-jeff", "needs-operator", "needs-decision", "waiting-for-jeff"}
)
_NOT_PICKED_UP_LABELS = frozenset({"not-picked-up", "missed-pickup"})
_STALE_EVIDENCE_LABELS = frozenset({"evidence-out-of-date", "stale-evidence"})

_COMPLETED_REASONS = frozenset({"", "completed"})


def _field_value(item: Mapping[str, Any], field_name: str) -> str:
    for node in (item.get("fieldValues") or {}).get("nodes") or ():
        if not isinstance(node, Mapping):
            continue
        field = node.get("field") or {}
        if field.get("name") == field_name:
            return str(node.get("name") or node.get("text") or node.get("date") or "")
    return ""


def _labels_of(content: Mapping[str, Any]) -> list[str]:
    nodes = (content.get("labels") or {}).get("nodes") or ()
    return [str(node["name"]) for node in nodes if isinstance(node, Mapping) and node.get("name")]


def _owners_of(content: Mapping[str, Any], item: Mapping[str, Any]) -> list[str]:
    nodes = (content.get("assignees") or {}).get("nodes") or ()
    logins = [
        str(node["login"]) for node in nodes if isinstance(node, Mapping) and node.get("login")
    ]
    if logins:
        return logins
    owner_field = _field_value(item, "Owner").strip()
    return [owner_field] if owner_field else []


def _ref_of(content: Mapping[str, Any]) -> tuple[str, str]:
    repo_info = content.get("repository") or {}
    repo_full = str(repo_info.get("nameWithOwner") or repo_info.get("name") or "unknown")
    number = content.get("number")
    ref = f"{repo_full}#{number}" if number is not None else f"{repo_full}#?"
    return ref, repo_full


def _sub_issue_progress(
    content: Mapping[str, Any],
    child_items: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any] | None:
    if child_items is not None:
        total = len(child_items)
        if total == 0:
            return None
        completed = sum(
            1
            for child in child_items
            if str((child.get("content") or child).get("state") or "").upper() == "CLOSED"
        )
        open_count = total - completed
        return {
            "total": total,
            "completed": completed,
            "open": open_count,
            "percent": round((completed / total) * 100),
            "all_completed": completed == total,
        }

    summary = content.get("subIssuesSummary")
    if not isinstance(summary, Mapping):
        return None
    total = int(summary.get("total") or 0)
    if total == 0:
        return None
    completed = int(summary.get("completed") or 0)
    open_count = max(total - completed, 0)
    raw_percent = summary.get("percentCompleted")
    percent = (
        int(round(float(raw_percent)))
        if raw_percent is not None
        else round((completed / total) * 100)
    )
    return {
        "total": total,
        "completed": completed,
        "open": open_count,
        "percent": percent,
        "all_completed": completed >= total,
    }


def _next_action(
    state: str,
    *,
    stored_status: str,
    conditions: Mapping[str, bool],
    reviewer_labels: Sequence[str],
    sub_progress: Mapping[str, Any] | None,
    non_completed: bool,
    audit_state_name: str | None,
) -> str:
    if state == "Done":
        return "None (closed as non-completed)" if non_completed else "None (verified and closed)"
    if conditions["not_picked_up"]:
        who = ", ".join(reviewer_labels) if reviewer_labels else "requested reviewer"
        return f"Follow up with {who} on missed review pickup"
    if conditions["needs_jeff"]:
        return "Wait for Jeff's decision or input"
    if conditions["evidence_out_of_date"]:
        if stored_status == "Verification failed":
            return "Return observed gap to builder under the same goal"
        return "Re-run audit or refresh evidence against current revision"
    if conditions["blocked"]:
        return "Clear blocker before continuing"
    if state == "Shaping":
        if audit_state_name in ("missing", "changed", "not_ready"):
            return f"Resolve audit ({audit_state_name}) and clarify outcome"
        return "Clarify outcome, acceptance checks, and prerequisites"
    if state == "Ready":
        if audit_state_name and audit_state_name not in ("valid", "exempt", "finished"):
            return f"Complete audit ({audit_state_name}) before starting goal"
        return "Confirm goal audit readiness and start when Jeff says go"
    if state == "In Progress":
        if sub_progress and sub_progress["all_completed"]:
            return "All sub-issues complete; request independent review for the parent outcome"
        if sub_progress:
            return (
                f"Complete remaining sub-issues ({sub_progress['open']}/{sub_progress['total']} "
                "open) and open final PR with reviewer label"
            )
        return "Complete agreed goal and apply reviewer label on final PR"
    if state == "In Review":
        if stored_status == "Repairing":
            return "Apply verified fixes and re-run checks (same review round)"
        if sub_progress and sub_progress["all_completed"]:
            return "Sub-issues complete; finish review and corrections before validation"
        return "Complete independent review and apply builder fixes in one round"
    # Awaiting Validation
    if stored_status == "Ready to close":
        return "Confirm validation evidence and close issue"
    if stored_status in ("Ready to merge", "Deploying to non-production"):
        return "Complete delivery to agreed reversible target and confirm access"
    if sub_progress and sub_progress["all_completed"]:
        return "Sub-issues complete; validate combined parent outcome to close"
    return "Run goal-defined validation on the delivered build"


def project_item(
    item: Mapping[str, Any],
    *,
    audit_state: Mapping[str, Any] | None = None,
    review_picked_up: bool | None = None,
    has_validation_proof: bool | None = None,
    child_items: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Project a single GitHub Project item into the read-only six-state operator model.

    Never mutates ``item`` or any stored GitHub status/stage field.
    """
    content = item.get("content") or {}
    ref, _ = _ref_of(content)
    stored_stage = _field_value(item, "Stage")
    stored_status = _field_value(item, "Status")
    stored_issue_state = str(content.get("state") or "OPEN").upper()
    stored_state_reason = str(content.get("stateReason") or "").upper()
    labels = _labels_of(content)
    labels_lower = {label.lower() for label in labels}
    reviewer_labels = sorted(
        label for label in labels if label.lower().startswith(REVIEWER_LABEL_PREFIX)
    )
    audit_state_name = str(audit_state.get("state")) if audit_state else None
    owners = _owners_of(content, item)
    sub_progress = _sub_issue_progress(content, child_items)

    # Derive condition flags independently of the primary operator state.
    condition_reasons: dict[str, list[str]] = {flag: [] for flag in CONDITION_FLAGS}
    if stored_status == "Blocked":
        condition_reasons["blocked"].append("stored Status is Blocked")
    if labels_lower & _BLOCKED_LABELS:
        condition_reasons["blocked"].append(
            f"label {', '.join(sorted(labels_lower & _BLOCKED_LABELS))}"
        )

    if stored_status in ("Awaiting operator input", "Needs clarification"):
        condition_reasons["needs_jeff"].append(f"stored Status is {stored_status}")
    if labels_lower & _NEEDS_JEFF_LABELS:
        condition_reasons["needs_jeff"].append(
            f"label {', '.join(sorted(labels_lower & _NEEDS_JEFF_LABELS))}"
        )
    if audit_state_name == "waiting_for_jeff":
        condition_reasons["needs_jeff"].append("audit left question(s) for Jeff")

    if review_picked_up is False and reviewer_labels and stored_issue_state != "CLOSED":
        condition_reasons["not_picked_up"].append(
            f"reviewer label {', '.join(reviewer_labels)} applied with no pickup yet"
        )
    if labels_lower & _NOT_PICKED_UP_LABELS:
        condition_reasons["not_picked_up"].append(
            f"label {', '.join(sorted(labels_lower & _NOT_PICKED_UP_LABELS))}"
        )

    if audit_state_name == "changed":
        condition_reasons["evidence_out_of_date"].append("title or body changed after audit")
    if stored_status == "Verification failed":
        condition_reasons["evidence_out_of_date"].append("stored Status is Verification failed")
    if labels_lower & _STALE_EVIDENCE_LABELS:
        condition_reasons["evidence_out_of_date"].append(
            f"label {', '.join(sorted(labels_lower & _STALE_EVIDENCE_LABELS))}"
        )

    conditions = {flag: bool(reasons) for flag, reasons in condition_reasons.items()}

    # Derive the single operator state. Stored fields are preserved verbatim alongside it.
    non_completed = False
    in_review_trigger: str | None = None
    if stored_issue_state == "CLOSED":
        operator_state = "Done"
        if stored_state_reason.lower() not in _COMPLETED_REASONS:
            non_completed = True
    elif reviewer_labels and stored_status not in _VALIDATION_STATUSES:
        # Settled rule: In Review begins when the reviewer label is applied, while
        # Daily Operations tracks pickup and missed-request escalation underneath.
        operator_state = "In Review"
        in_review_trigger = "reviewer_label"
    elif stored_status == "Blocked":
        operator_state = _STAGE_FALLBACK_TO_STATE.get(stored_stage, "Shaping")
    elif stored_status in STORED_STATUS_TO_STATE:
        operator_state = STORED_STATUS_TO_STATE[stored_status]
    else:
        operator_state = _STAGE_FALLBACK_TO_STATE.get(stored_stage, "Shaping")

    # Flag genuine discrepancies (parent staying open even at 10/10 children is NOT one).
    discrepancy: str | None = None
    if stored_issue_state == "CLOSED" and non_completed:
        discrepancy = f"closed without completion ({stored_state_reason.lower()})"
    elif stored_issue_state == "CLOSED" and has_validation_proof is False:
        discrepancy = "closed without recorded validation proof"
    elif stored_issue_state != "CLOSED" and stored_status == "Ready to close":
        discrepancy = "marked Ready to close while still open"

    kind = "PullRequest" if content.get("__typename") == "PullRequest" else "Issue"
    last_progress = content.get("updatedAt") or item.get("updatedAt") or None
    next_action = _next_action(
        operator_state,
        stored_status=stored_status,
        conditions=conditions,
        reviewer_labels=reviewer_labels,
        sub_progress=sub_progress,
        non_completed=non_completed,
        audit_state_name=audit_state_name,
    )

    return {
        "ref": ref,
        "title": str(content.get("title") or ""),
        "url": str(content.get("url") or ""),
        "kind": kind,
        "state": operator_state,
        "stored_stage": stored_stage,
        "stored_status": stored_status,
        "stored_issue_state": stored_issue_state,
        "stored_state_reason": stored_state_reason,
        "conditions": conditions,
        "condition_reasons": {k: v for k, v in condition_reasons.items() if v},
        "owner": owners,
        "next_action": next_action,
        "last_real_progress": last_progress,
        "reviewer_labels": reviewer_labels,
        "in_review_trigger": in_review_trigger,
        "sub_issue_progress": sub_progress,
        "non_completed": non_completed,
        "discrepancy": discrepancy,
        "audit_state": audit_state_name,
        "read_only": True,
    }


def project_board(
    items: Sequence[Mapping[str, Any]],
    *,
    project: str,
    audit_by_ref: Mapping[str, Mapping[str, Any]] | None = None,
    review_pickup_by_ref: Mapping[str, bool] | None = None,
    validation_proof_by_ref: Mapping[str, bool] | None = None,
    child_items_by_ref: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    status_filter: str | None = None,
) -> dict[str, Any]:
    """Project a board's items into the read-only six-state operator view."""
    columns: dict[str, list[dict[str, Any]]] = {state: [] for state in SIX_STATES}
    condition_counts = {flag: 0 for flag in CONDITION_FLAGS}
    audit_lookup = {k.lower(): v for k, v in (audit_by_ref or {}).items()}
    pickup_lookup = {k.lower(): v for k, v in (review_pickup_by_ref or {}).items()}
    proof_lookup = {k.lower(): v for k, v in (validation_proof_by_ref or {}).items()}
    children_lookup = {k.lower(): v for k, v in (child_items_by_ref or {}).items()}

    normalized_filter = status_filter.strip().lower() if status_filter else None
    total = 0

    for item in items:
        content = item.get("content") or {}
        if not content:
            continue
        ref, _ = _ref_of(content)
        key = ref.lower()
        card = project_item(
            item,
            audit_state=audit_lookup.get(key),
            review_picked_up=pickup_lookup.get(key),
            has_validation_proof=proof_lookup.get(key),
            child_items=children_lookup.get(key),
        )
        if normalized_filter and card["state"].lower() != normalized_filter:
            continue
        columns[card["state"]].append(card)
        total += 1
        for flag in CONDITION_FLAGS:
            if card["conditions"][flag]:
                condition_counts[flag] += 1

    return {
        "project": project,
        "read_only": True,
        "stored_fields_mutated": False,
        "states": list(SIX_STATES),
        "total": total,
        "counts": {state: len(columns[state]) for state in SIX_STATES},
        "condition_counts": condition_counts,
        "columns": columns,
    }


def format_six_state_text(projection: Mapping[str, Any], *, project_label: str | None = None) -> str:
    """Render a read-only six-state projection as concise plain text."""
    title = project_label or str(projection.get("project") or "board")
    lines = [
        "",
        "=" * 60,
        f"  {title} — Six-State View (read-only)",
        "  Stored GitHub Stage/Status fields are unchanged.",
        "=" * 60,
        "",
    ]
    condition_counts = projection.get("condition_counts") or {}
    active_summary = ", ".join(
        f"{flag.replace('_', ' ')}: {condition_counts[flag]}"
        for flag in CONDITION_FLAGS
        if condition_counts.get(flag)
    )
    if active_summary:
        lines.append(f"Conditions: {active_summary}")
        lines.append("")

    columns = projection.get("columns") or {}
    for state in SIX_STATES:
        cards = columns.get(state) or []
        lines.append(f"### {state} [{len(cards)}]")
        for card in cards:
            tags = [
                f"[{flag.replace('_', ' ')}]"
                for flag in CONDITION_FLAGS
                if card["conditions"].get(flag)
            ]
            if card.get("non_completed"):
                tags.append("[non-completed]")
            if card.get("discrepancy"):
                tags.append("[discrepancy]")
            tag_text = (" " + " ".join(tags)) if tags else ""
            owner_text = f" | owner: {', '.join(card['owner'])}" if card["owner"] else ""
            sub = card.get("sub_issue_progress")
            sub_text = ""
            if sub:
                suffix = " (parent open)" if card["stored_issue_state"] != "CLOSED" and sub["all_completed"] else ""
                sub_text = f" | sub-issues: {sub['completed']}/{sub['total']}{suffix}"
            stored = " / ".join(p for p in (card["stored_stage"], card["stored_status"]) if p) or "No Status"
            lines.append(
                f"  - {card['ref']}: {card['title'][:60]}{tag_text}"
                f"{owner_text}{sub_text} (stored: {stored})"
            )
            lines.append(f"      next: {card['next_action']}")
        lines.append("")
    return "\n".join(lines)
