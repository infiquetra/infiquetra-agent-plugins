# <title>

Origin requirements: <`source document@commit` [R1-<name>, R2-<name>]>
Operator-approved deferrals: `_none_`

## Summary

<1-3 sentences: what will be true when this work is done.>

## Non-Goals

- <what this work will not do>

## Key Decisions

- **<choice>:** <one-line rationale, including the tradeoff>

## Origin Coverage

| Origin ID / Issue AC | Unit # | Proof Type | Anti-Shortcut Invariant |
| --- | --- | --- | --- |
| R1 | 1 | real-app | <the cheapest substitute that would pass a weak check, and what gives it away> |
| R2 | 2 | live-service | <...> |
| AC1 | 1 | ablation | <...> |
| AC2 | 1 | unit | <...> |

One row for each origin requirement and each checkbox under the issue's Acceptance criteria. Proof Type is one of `real-app`, `ablation`, `live-service`, or `unit`. A claim about a screen, an interaction, or a live service needs one of the first three, or `Justification: <reason>` in its invariant. A plan with no upstream requirements and no issue replaces the two lines under the title with `Origin: _standalone_` and leaves this section out.

## Units

### 1. <name>

- **Depends on:** none
- **Files:** `path/to/existing.py`, `path/to/added.py` (new)
- **Tests:** <input, action, and expected outcome, written so the test fails until the unit lands>
- **Verify:** `<command>`
- **Boundaries:** empty or malformed input, partial failure, and idempotency or rollback — say which apply and what should happen

### 2. Combine Integration

- **Depends on:** Unit 1
- **Files:** `path/to/shared-registry.py`
- **Tests:** <the behavior that only works once the earlier units are wired together>
- **Verify:** `<command>`

Use a final Combine unit when parallel units need the same shared file. It owns that file and depends on every unit it joins. Leave it out when no file is shared.

An existing top-level directory anchors all nested additions. Mark a new top-level directory explicitly:

- **Files:** `new-package/` (new), `new-package/README.md` (new)

## Verification

```bash
<commands that prove the units>
```

<For each row above that is not `unit`: how the real app, live service, or ablation check is run, and what a reader sees when it passes.>
