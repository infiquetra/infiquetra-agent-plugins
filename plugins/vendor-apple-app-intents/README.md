# Vendor Apple App Intents

This repository-scoped package carries Anton Novoselov's App Intents skill to
the checkouts named in the
[port descriptor](../../ports/vendor-apple-app-intents.json). It is derived from
[n0an/App-Intents-Agent-Skill](https://github.com/n0an/App-Intents-Agent-Skill)
at a pinned commit.

- [App Intents](skills/app-intents/SKILL.md) writes and reviews Swift App Intents code for Siri, Shortcuts, Spotlight, widgets, and Apple Intelligence. It runs only when asked for by name.

The skill document differs from upstream in two recorded ways. It gains the frontmatter line `disable-model-invocation: true`. It is also trimmed, because the upstream document is longer than this repository's 400-line skill budget: the worked example and the closing index of reference files are cut, and a footer names the upstream file that holds the full text. Every reference file is carried unchanged and is still named in the kept sections.

From the catalog root, preview the matching installs with
`python3 scripts/install_client.py --workspace /path/to/checkouts --package vendor-apple-app-intents`.
Add `--execute` to install or `--check` to detect drift. Each checkout gets
one copy per skill and relative links for Claude and Cursor.

## Custody

Every file under `skills/` and the license file come from the upstream commit
recorded in [`PROVENANCE.json`](PROVENANCE.json), which lists each path with its
SHA-256 digest. Do not edit them here. To move to a newer upstream commit,
update the pin in [`schemas/vendor-pins.json`](../../schemas/vendor-pins.json)
and run `python3 scripts/sync_vendor_source.py --package vendor-apple-app-intents --source <upstream checkout> --commit <commit>`.
This file, the changelog and the three manifests are written in this repository.

The skill is Anton Novoselov's, under the [MIT License](LICENSE).
