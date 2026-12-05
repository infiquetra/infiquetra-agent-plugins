---
name: prototype-spike
description: Timebox one greybox experiment with a throwaway brief and numeric keep and kill thresholds. Use the bundled checker before building or assessing the spike.
license: Apache-2.0
metadata:
  compatibility: python>=3.12
---

# Prototype spike

Run the smallest greybox that can answer one question. Pick one observable
verb. Use local fixtures in a separate spike directory, with enough feedback
to measure the verb. Leave production services, imports, and styling out.

Write `BRIEF.md` before building. Specify the same observable and units in both
thresholds and say what happens to an inconclusive result at the time limit.

```text
# [EXPLORATION] Find the next task
QUESTION: Can a first-time user identify the next task without prompting?
CORE VERB: Select
TIMEBOX: 45 minutes
THROWAWAY: true
KEEP IF: At least 4 of 5 users select the intended task on their first attempt.
KILL IF: At most 3 of 5 users select the intended task on their first attempt.
```

Run the checker from this skill's directory, pointing it at the experiment:

```sh
python3 scripts/check_spike_brief.py path/to/BRIEF.md --code-dir path/to/spike --json
```

Give `--code-dir` the isolated source directory. The static check covers Python
import statements and quoted JavaScript/TypeScript module imports, re-exports,
and literal `require()` or `import()` calls. Keep Python imports in the standard
library or the spike tree. Use relative local imports in browser code. Inspect
computed loaders and other source languages separately. Exit codes are 0 for a
valid brief, 1 for violations, and 2 for an argument or read error.

At the time limit, record the observed count and compare it with both thresholds.
Carry the evidence into the product decision. Discard the greybox code.
