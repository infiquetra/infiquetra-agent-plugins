# Vendor Playwright CLI

This package carries the `playwright-cli` skill and its reference guides. Everything under `skills/` is copied from [microsoft/playwright-cli](https://github.com/microsoft/playwright-cli) at one pinned commit. The upstream license is Apache-2.0; the full text is in [LICENSE](LICENSE).

## Where it installs

The 8 repositories named in `installation.target_repos` of the [port descriptor](../../ports/vendor-playwright-cli.json). It is not installed anywhere else.

## Skills

- [playwright-cli](skills/playwright-cli/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

The global install command is pinned to @playwright/cli 0.1.25, the version published on npm and declared by the upstream package.json at the pinned commit. The local probe npx --no-install playwright-cli --version is left as upstream wrote it.

The upstream skill document is longer than this catalog's 400-line limit, so it is cut at a heading and ends with a footer naming the upstream file that holds the rest.

One command is not pinned: references/test-generation.md is a byte copy and keeps the upstream line npm init playwright@latest, which installs whatever version is current when it runs.

## Moving the pin

Check out microsoft/playwright-cli at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-playwright-cli --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-playwright-cli --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
