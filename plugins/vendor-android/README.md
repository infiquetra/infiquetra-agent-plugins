# Vendor Android

This repository-scoped package carries two of Google's Android skills to the
checkouts named in the [port descriptor](../../ports/vendor-android.json). It is
derived from [android/skills](https://github.com/android/skills) at a pinned
commit.

- [Wear Compose Material 3](skills/wear-compose-m3/SKILL.md) covers creating and migrating Wear OS apps with Compose Material 3. Agents select it on their own.
- [AGP 9 upgrade](skills/agp-9-upgrade/SKILL.md) migrates an Android project to Android Gradle Plugin 9. It runs only when asked for by name.

The AGP 9 upgrade skill gains one frontmatter line, `disable-model-invocation: true`. Every other byte matches upstream. The Kotlin Multiplatform skills and the rest of the upstream repository are not carried.

From the catalog root, preview the matching installs with
`python3 scripts/install_client.py --workspace /path/to/checkouts --package vendor-android`.
Add `--execute` to install or `--check` to detect drift. Each checkout gets
one copy per skill and relative links for Claude and Cursor.

## Custody

Every file under `skills/` and the license file come from the upstream commit
recorded in [`PROVENANCE.json`](PROVENANCE.json), which lists each path with its
SHA-256 digest. Do not edit them here. To move to a newer upstream commit,
update the pin in [`schemas/vendor-pins.json`](../../schemas/vendor-pins.json)
and run `python3 scripts/sync_vendor_source.py --package vendor-android --source <upstream checkout> --commit <commit>`.
This file, the changelog and the three manifests are written in this repository.

The skills are Google's, under the [Apache License 2.0](LICENSE.txt).
