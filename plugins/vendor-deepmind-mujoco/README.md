# Vendor DeepMind MuJoCo

This package carries two skills: `mujoco-python` and `mujoco-spec-editing`. Everything under `skills/` is copied from [google-deepmind/mujoco](https://github.com/google-deepmind/mujoco) at one pinned commit. The upstream license is Apache-2.0; the full text is in [LICENSE](LICENSE).

## Where it installs

Only `infiquetra/ai-research-lab`. The list is `installation.target_repos` in the [port descriptor](../../ports/vendor-deepmind-mujoco.json).

## Skills

- [mujoco-python](skills/mujoco-python/SKILL.md): loads on its own in a target repository.
- [mujoco-spec-editing](skills/mujoco-spec-editing/SKILL.md): loads on its own in a target repository.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

Both upstream skill documents are longer than this catalog's 400-line limit, so each is cut at a heading and ends with a footer naming the upstream file that holds the rest.

## Moving the pin

Check out google-deepmind/mujoco at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-deepmind-mujoco --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-deepmind-mujoco --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
