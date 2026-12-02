---
phases: [spec]
applicability: conditional
---
# Rollout and recovery

Apply to migrations, staged rollouts or changes to durable state. Follow failure after partial completion through to a safe stopping point.

- **PASS** — Cite an observable stop condition, who acts and what happens to data or users after stopping.
- **REVISE_WITH_QUOTE** — Quote the rollout or recovery instruction and ask for the trigger or recovery step it leaves open.
- **BLOCK** — Show where the documented procedure can cause an irreversible outcome that violates a stated preservation requirement. Cite the decisive evidence and name the decision or prerequisite needed to proceed.
