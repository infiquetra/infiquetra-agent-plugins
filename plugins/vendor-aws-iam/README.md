# Vendor AWS IAM

This package carries the `aws-iam` skill: verified corrections for IAM behaviour that agents often get wrong. Everything under `skills/` is copied from [aws/agent-toolkit-for-aws](https://github.com/aws/agent-toolkit-for-aws) at one pinned commit. The upstream license is Apache-2.0; the full text is in [LICENSE](LICENSE).

## Where it installs

The 24 repositories named in `installation.target_repos` of the [port descriptor](../../ports/vendor-aws-iam.json). It is not installed anywhere else.

## Skills

- [aws-iam](skills/aws-iam/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

Only skills/core-skills/aws-iam is carried from the upstream toolkit. Every other upstream skill sits outside source.included_prefixes and is never read.

One command is not pinned: references/aws-iam-policy-generation.md is a byte copy and keeps the upstream command uvx iam-policy-autopilot@latest, which runs whatever version is current at that moment.

The upstream aws-serverless skill is not carried: the authored aws-serverless-polyglot package is this catalog's only Lambda and CDK authority.

## Moving the pin

Check out aws/agent-toolkit-for-aws at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-aws-iam --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-aws-iam --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
