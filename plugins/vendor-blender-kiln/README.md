# Vendor Blender Kiln

This package carries the `blender-kiln` skill. Everything under `skills/` is copied from [elithril/blender-kiln](https://github.com/elithril/blender-kiln) at one pinned commit. The upstream license is MIT; the full text is in [LICENSE](LICENSE).

## Where it installs

Only `infiquetra/ai-native-engine`. The list is `installation.target_repos` in the [port descriptor](../../ports/vendor-blender-kiln.json).

## Skills

- [blender-kiln](skills/blender-kiln/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

The upstream skill document is longer than this catalog's 400-line limit, so it is cut at a heading and ends with a footer naming the upstream file that holds the rest.

The skill is read from plugin/SKILL.md, the file the upstream root SKILL.md links to. Three files are carried: the skill document, LICENSE, and tools/review_renders.py, the helper the skill runs inside Blender to render review views when no Blender session is connected. The helper is a byte copy; it needs Blender 4.4 or newer and imports only Blender's own Python modules, NumPy and the standard library. The other upstream tools the skill names (open_blender.py, review_sheet.py, uv_check.py, autorig.py, quadruped.py, presets.py), the studio directory and the references directory sit outside source.included_prefixes, so each of those is read or run from the upstream repository.

## Moving the pin

Check out elithril/blender-kiln at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-blender-kiln --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-blender-kiln --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
