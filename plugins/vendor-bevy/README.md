# Vendor Bevy

This package carries six skills: `bevy-core-concepts`, `bevy-ecs-components`, `bevy-ecs-queries`, `bevy-ecs-systems`, `bevy-assets`, and `bevy-diagnostics-profiling`. Everything under `skills/` is copied from [chrisgliddon/bevy-skills](https://github.com/chrisgliddon/bevy-skills) at one pinned commit. The upstream license is MIT; the full text is in [LICENSE](LICENSE).

## Where it installs

Only `infiquetra/ai-native-engine`. The list is `installation.target_repos` in the [port descriptor](../../ports/vendor-bevy.json).

## Skills

- [bevy-assets](skills/bevy-assets/SKILL.md): runs only when named.
- [bevy-core-concepts](skills/bevy-core-concepts/SKILL.md): loads on its own in a target repository.
- [bevy-diagnostics-profiling](skills/bevy-diagnostics-profiling/SKILL.md): runs only when named.
- [bevy-ecs-components](skills/bevy-ecs-components/SKILL.md): runs only when named.
- [bevy-ecs-queries](skills/bevy-ecs-queries/SKILL.md): runs only when named.
- [bevy-ecs-systems](skills/bevy-ecs-systems/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

## Moving the pin

Check out chrisgliddon/bevy-skills at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-bevy --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-bevy --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
