# Eval-driven development

This Full-tier package installs in the nine evaluation repositories named in the [port descriptor](../../ports/eval-driven-dev.json).

- [Eval corpus hygiene](skills/eval-corpus-hygiene/SKILL.md) checks split integrity offline and keeps prompt iteration on development cases.
- [Model routing sweep](skills/model-routing-sweep/SKILL.md) compares reasoning effort against measured recall, latency, cost, and runtime guard failures.

From the target repository, run the installed checker with Python 3.12 or later. Pass local paths to the two split files.

```sh
python3 .agents/skills/eval-corpus-hygiene/scripts/check_eval_split.py \
  --dev corpus/dev.jsonl --held-out corpus/held_out.jsonl --json
```
