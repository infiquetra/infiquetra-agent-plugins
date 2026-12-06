# Vendor Hugging Face ML

This package carries three skills: `hf-cli`, `trl-training`, and `huggingface-datasets`. Everything under `skills/` is copied from [huggingface/skills](https://github.com/huggingface/skills) at one pinned commit. The upstream license is Apache-2.0; the full text is in [LICENSE](LICENSE).

## Where it installs

The 3 repositories named in `installation.target_repos` of the [port descriptor](../../ports/vendor-hf-ml.json). It is not installed anywhere else.

## Skills

- [hf-cli](skills/hf-cli/SKILL.md): runs only when named.
- [huggingface-datasets](skills/huggingface-datasets/SKILL.md): runs only when named.
- [trl-training](skills/trl-training/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

## Moving the pin

Check out huggingface/skills at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-hf-ml --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-hf-ml --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
