# Mobile Garmin Connect IQ

This repository-scoped package supplies one skill to the checkout named in the
[port descriptor](../../ports/mobile-garmin-connectiq.json).

- [Connect IQ and Monkey C](skills/connectiq-monkeyc/SKILL.md) covers strict typing, the memory budget, AMOLED burn-in rules for watch faces, and `manifest.xml`.
- [`check_connectiq_build.py`](skills/connectiq-monkeyc/scripts/check_connectiq_build.py) validates `manifest.xml` offline with the Python standard library. When the Connect IQ SDK is installed it also compiles the project with `monkeyc` at strict type-check level 3.

The manifest check needs no SDK, so it runs on any machine:

```sh
python3 skills/connectiq-monkeyc/scripts/check_connectiq_build.py --project /path/to/project --manifest-only
```

Without `monkeyc` on `PATH` the compile step is reported as skipped. Pass
`--require-sdk` where a skipped compile must fail. A manifest that carries a
`<!DOCTYPE` or `<!ENTITY` declaration is refused before it is parsed.

From the catalog root, preview the matching installs with
`python3 scripts/install_client.py --workspace /path/to/checkouts --package mobile-garmin-connectiq`.
Add `--execute` to install or `--check` to detect drift. Each checkout gets
one copy of the skill and relative links for Claude and Cursor.

The package uses the MIT License. Upstream credit is in [NOTICE](NOTICE).
