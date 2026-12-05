---
name: model-routing-sweep
description: Select a model route using calibrated dev cases, measured low/medium/high effort, multi-turn output guards, and verified Batch or Flex billing.
---

# Model routing sweep

In the eval-foundry campaign, Argus vision recall fell at higher effort, and Pip still leaked on seven-turn persona traps at high effort. Measure each supported effort on the same dev cases before choosing a route. [Campaign findings](https://github.com/infiquetra/infiquetra-agent-plugins/issues/404)

1. Start with calibrated judge controls. Freeze the dev corpus revision, prompt, model version, output limit, and scoring rules. Keep held-out rows sealed until the reporting configuration is locked.
2. Run low, medium, and high reasoning effort as separate arms. Record unsupported settings explicitly. Compare true positives and misses, elapsed time, and cost per evaluated case, including retries. Select a route against the workload's recall floor and latency and spending limits.
3. Exercise the full multi-turn conversation through the production output path. Apply a deterministic validator before any text or action leaves the service. Record both attempted violations and escapes. A passing judge score alone cannot establish that the runtime guard blocked an output.
4. Verify billing on a small authorized dev run before scaling. For `/v1/responses`, `background: true` controls asynchronous execution. Verify Batch job evidence or the returned Flex service tier and reconcile the measured charge before extrapolating.

Use the [sweep and billing checklist](references/sweep-and-billing-checklist.md) for the comparison matrix, guard checks, and billing evidence.
