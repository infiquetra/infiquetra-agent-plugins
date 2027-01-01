# Flow command reference

Operator-facing helpers over the GraphQL + REST APIs the active boards use.
Each command is a thin wrapper with idempotency + clear error messages.

## Commands

Run from the Mission Control package root and resolve the target board and its fields before changing values.

```bash
# Set a single-select project field on a card
python3 scripts/sdlc_manager.py flow set-field \
  --project campps --repo campps-platform --number 42 \
  --field Initiative --option platform-quality

# Lifecycle fields (Status, Stage) write EVERY board carrying the issue —
# all-or-none. --project is validated as a carrying board, not honored as a
# single-board restriction, and --reason (optional) is recorded per board.
python3 scripts/sdlc_manager.py flow set-field \
  --project infiquetra-sdlc --repo infiquetra-sdlc --number 42 \
  --field Status --option Implementing --reason "failed verify, returning to active"

# Set the same single-select field on multiple cards in one discovery pass
python3 scripts/sdlc_manager.py flow set-field \
  --project agent-platform --repo infiquetra-agent-plugins --numbers 101,102,103 \
  --field Status --option Capturing

# Set multiple fields on multiple cards in one discovery pass
python3 scripts/sdlc_manager.py flow set-field \
  --project agent-platform --repo infiquetra-agent-plugins --numbers 101,102,103 \
  --field Status --option Capturing \
  --field Objective --option defects-claude-plugins

# List the options on a project field (live discovery — IDs rotate)
python3 scripts/sdlc_manager.py flow field-options \
  --project campps --field Objective

# Resolve which project a repo maps to
python3 scripts/sdlc_manager.py flow discover-project --repo infiquetra-agent-plugins

# Apply the live-covered repository's existing Mimir intake trigger
python3 scripts/sdlc_manager.py flow assign-mimir \
  --repo infiquetra-agent-plugins --number 42

# Link child as native sub-issue of parent (cross-repo OK; idempotent)
python3 scripts/sdlc_manager.py flow link-sub-issue \
  --parent-repo campps-context-library --parent-number 1 \
  --child-repo campps-platform --child-number 42

# Remove only the native relationship (cross-repo OK; idempotent)
python3 scripts/sdlc_manager.py flow unlink-sub-issue \
  --parent-repo campps-context-library --parent-number 1 \
  --child-repo campps-platform --child-number 42

# Self-healing label: 404 → create; exists → no-op; other errors raise
python3 scripts/sdlc_manager.py flow verify-label \
  --repo campps-platform --name high-priority \
  --color D93F0B --description "High priority"

# Pre-flight a card body against the card_validator schema
python3 scripts/sdlc_manager.py flow validate-card --repo campps-platform --number 42

# Print a card's QA Directive (mode: hermod) as a team-hermod intake brief.
# Add --format json for the job payload. Files nothing.
python3 scripts/sdlc_manager.py flow compile-qa-intake \
  --repo campps-platform --number 42 --build 1a2b3c4

# Open a repair window: adds the schema-declared `repair-window` label and
# posts the FAILING result as the citation. --citation is required and must
# be non-blank. Idempotent: a card already carrying the label is a no-op.
python3 scripts/sdlc_manager.py flow repair-window \
  --repo campps-platform --number 42 \
  --action open \
  --citation "uv run pytest tests/test_x.py::test_y -q → 1 failed"

# Close a repair window: removes the label and posts the PASSING result.
# Close only when a later deployed version passes every prescribed scenario.
python3 scripts/sdlc_manager.py flow repair-window \
  --repo campps-platform --number 42 \
  --action close \
  --citation "uv run pytest tests/test_x.py::test_y -q → 1 passed"
```

## Idempotency contract (per command)

| Command | Idempotent? | Failure behavior |
|---|---|---|
| `set-field` | yes (same option = same final state) | Raises if an option doesn't exist; error message lists current options. With `--numbers` and repeated `--field/--option` pairs, reports every updated/failed issue-field update and exits non-zero after reporting if any item fails. For `Status`/`Stage` (W6): the write is atomic across every board carrying the issue — preflight failures write nothing; a failed write is compensated; a failed COMPENSATION halts with a named divergence (exit non-zero, no retry). Per-issue atomicity for `--numbers`. |
| `field-options` | read-only | Raises if project or field doesn't exist |
| `discover-project` | read-only | Returns "not mapped" or "excluded" without erroring |
| `assign-mimir` | yes (existing trigger label = no mutation) | Reads live Team Mimir coverage, open-issue state, current principal authority, and the existing trigger label before mutation; verifies label and Objective state after mutation. Unsupported, closed, unauthorized, missing-label, or unreadable cases fail closed. |
| `link-sub-issue` | yes (re-POST returns 422 "already exists" → success) | Raises on non-422 errors; rejects PR-as-parent |
| `unlink-sub-issue` | yes (verified issues + absent relationship returns 404 -> success) | Verifies both issues first; rejects PR-as-parent; propagates auth/rate-limit/server errors |
| `verify-label` | yes (no-op if exists; create if 404) | Raises on auth/rate-limit/server errors (NOT silently treated as missing) |
| `validate-card` | read-only | Exits non-zero if card body fails validation |
| `compile-qa-intake` | read-only | Exits non-zero, with nothing on stdout, if the card fails validation, has no QA Directive with mode `hermod`, or would carry a secret |
| `repair-window` | yes (open: label already present = no mutation, no second comment; close: label absent = no mutation, no second comment) | Refuses BEFORE any network call when `--citation` is missing/blank, or when the vendored schema does not declare a `marker_kind: label` repair-window marker, or when the marker's declared `marker_source` labels config does not define it. Never writes a project field. |

## Hard rules

- **Objective is a project field plus scorecard, not an issue type or parent requirement.** Never apply a plain `objective` type label or `objective:*` / `initiative:*` colon-prefixed labels. Use `flow set-field` instead.
- **Field option IDs rotate on rename/recreate.** Never cache them. Every command that reads field state calls `flow field-options` (or its equivalent GraphQL query) at start.
- **Verify-label distinguishes 404 from other errors.** A 401/403/5xx must NOT be silently treated as missing — that would create labels under the wrong auth context or mask real failures.
- **Link only real decomposition.** Capabilities are top-level by default and grouped by the `Objective` field. Both sub-issue commands require an issue parent; PRs are rejected.
- **Assign-Mimir never creates policy.** It does not admit repositories, create `intake:mimir`, use alternate credentials, or comment. Team Mimir's live exact-repository coverage and the repository-owned label must already exist.
- **A repair window is a cited label, never a project field.** The encoding (the `repair-window` label and its definition source) is read from the schema's `repair_window_encoding` block — an outdated schema is a refusal, not a guess. Every transition cites the test result verbatim (failing on open, passing on close).

## Where this fits in the broader workflow

The Phase A carry-over #2 decision (Initiative + Objective as project
fields) made `flow set-field` the canonical mechanism for hierarchy
assignment. The blueprint-to-issue workflow calls into:

- `flow link-sub-issue` / `flow unlink-sub-issue` (optional decomposition relationship)
- `flow set-field` (Initiative + Objective + Status fields)

`validate-card` is the pre-flight check on an issue body before auditing or
starting goal work. If a card body doesn't pass `validate-card`, `issue audit-run`
records a blocking finding until the missing section is repaired.

When decomposing work with native sub-issues, close each verified sub-issue
immediately so board progress reflects completed children, and keep the parent
open (even at 10/10 children complete) through independent review and
goal-defined validation.

## Authoritative source

The card_validator schema is mirrored from
`home-lab/ansible/roles/hermes_orchestrator/files/card_validator.py`. When
that file's contract changes, update `validate_card_body` in
`scripts/sdlc_manager.py` to match. The security-boundary and QA Directive checks
are one block kept identical in that file and in `scripts/qa_directive.py`.

## Related

- `issues` — issue creation flows with Objective assignment and optional parent linkage
- `board` — Status column moves + board view
- `labels` — bulk label deploy (this skill's `verify-label` is the per-call self-heal)
- `milestones` — per-repo milestone management (Objective tracking is now project-field-based; milestones are an optional secondary mechanism)
- `infiquetra-sdlc/docs/engineering-journal/DECISIONS.md` — Initiative/Objective decision (2026-05-03)
- `infiquetra-sdlc/docs/workflows/blueprint-to-issue.md` — full 8-step issue-creation playbook
