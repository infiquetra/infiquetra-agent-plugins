# Web and Prototype

This repository-scoped package supplies three skills to the checkouts named in
the [port descriptor](../../ports/web-and-prototype.json).

- [Modern web guidance](skills/modern-web-guidance/SKILL.md) looks up browser capabilities and fallbacks before implementation.
- [Frontend design](skills/frontend-design/SKILL.md) sets layout, typography, contrast, and viewport checks.
- [Prototype spike](skills/prototype-spike/SKILL.md) defines a throwaway experiment and checks its decision thresholds.

From the catalog root, preview the matching installs with
`python3 scripts/install_client.py --workspace /path/to/checkouts --package web-and-prototype`.
Add `--execute` to install or `--check` to detect drift. Each checkout gets
one copy per skill and relative links for Claude and Cursor.

The package uses the [Apache License 2.0](LICENSE). Upstream credits are in [NOTICE](NOTICE).
