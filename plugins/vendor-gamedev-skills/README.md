# Vendor Gamedev Skills

This package carries nineteen skills. Three load on their own in a target repository (`game-feel`, `game-ui-ux`, `game-docs`); the other sixteen run only when named. Everything under `skills/` is copied from [gamedev-skills/awesome-gamedev-agent-skills](https://github.com/gamedev-skills/awesome-gamedev-agent-skills) at one pinned commit. The upstream license is Apache-2.0; the full text is in [LICENSE](LICENSE).

## Where it installs

The 4 repositories named in `installation.target_repos` of the [port descriptor](../../ports/vendor-gamedev-skills.json). It is not installed anywhere else.

## Skills

- [ai-behavior-trees-utility-ai](skills/ai-behavior-trees-utility-ai/SKILL.md): runs only when named.
- [audio-design](skills/audio-design/SKILL.md): runs only when named.
- [camera-systems](skills/camera-systems/SKILL.md): runs only when named.
- [create-game-assets](skills/create-game-assets/SKILL.md): runs only when named.
- [dialogue-systems](skills/dialogue-systems/SKILL.md): runs only when named.
- [game-ai](skills/game-ai/SKILL.md): runs only when named.
- [game-docs](skills/game-docs/SKILL.md): loads on its own in a target repository.
- [game-feel](skills/game-feel/SKILL.md): loads on its own in a target repository.
- [game-ui-ux](skills/game-ui-ux/SKILL.md): loads on its own in a target repository.
- [performance-optimization](skills/performance-optimization/SKILL.md): runs only when named.
- [procedural-gen](skills/procedural-gen/SKILL.md): runs only when named.
- [prototype-fast](skills/prototype-fast/SKILL.md): runs only when named.
- [save-systems](skills/save-systems/SKILL.md): runs only when named.
- [shader-programming](skills/shader-programming/SKILL.md): runs only when named.
- [survival-crafting](skills/survival-crafting/SKILL.md): runs only when named.
- [unity-build-pipeline](skills/unity-build-pipeline/SKILL.md): runs only when named.
- [unity-build-size](skills/unity-build-size/SKILL.md): runs only when named.
- [unity-csharp-scripting](skills/unity-csharp-scripting/SKILL.md): runs only when named.
- [unity-input-system](skills/unity-input-system/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

The upstream agents/openai.yaml files are not carried: this catalog generates each skill's Codex invocation policy at that path, and refuses any other file there.

## Moving the pin

Check out gamedev-skills/awesome-gamedev-agent-skills at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-gamedev-skills --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-gamedev-skills --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
