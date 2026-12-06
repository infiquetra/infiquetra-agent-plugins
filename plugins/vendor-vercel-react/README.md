# Vendor Vercel React

This package carries three skills: `react-best-practices`, `composition-patterns`, and `web-design-guidelines`. Everything under `skills/` is copied from [vercel-labs/agent-skills](https://github.com/vercel-labs/agent-skills) at one pinned commit. The upstream license is MIT; the upstream repository carries no license file, and each skill states the license in its frontmatter.

## Where it installs

The 4 repositories named in `installation.target_repos` of the [port descriptor](../../ports/vendor-vercel-react.json). It is not installed anywhere else.

## Skills

- [composition-patterns](skills/composition-patterns/SKILL.md): runs only when named.
- [react-best-practices](skills/react-best-practices/SKILL.md): runs only when named.
- [web-design-guidelines](skills/web-design-guidelines/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

The upstream repository carries no license file at the pinned commit. Each skill states the MIT license in its own frontmatter, and the upstream package.json states MIT for the repository.

## Moving the pin

Check out vercel-labs/agent-skills at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-vercel-react --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-vercel-react --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
