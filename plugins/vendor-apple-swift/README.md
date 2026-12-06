# Vendor Apple Swift

This repository-scoped package carries Antoine van der Lee's SwiftUI skill to
the checkouts named in the [port descriptor](../../ports/vendor-apple-swift.json).
It is derived from
[AvdLee/SwiftUI-Agent-Skill](https://github.com/AvdLee/SwiftUI-Agent-Skill) at a
pinned commit.

- [SwiftUI expert](skills/swiftui-expert-skill/SKILL.md) covers state and data flow, view composition, layout, performance, Liquid Glass, and API migration. Agents select it on their own.
- Two trace scripts under `skills/swiftui-expert-skill/scripts/` record an Instruments trace with `xctrace` and summarize an exported one. They use only the Python standard library and need a Mac with Xcode to record.

Every carried byte matches upstream. The upstream Codex metadata file and its logo images are not carried, because this repository generates Codex metadata itself.

From the catalog root, preview the matching installs with
`python3 scripts/install_client.py --workspace /path/to/checkouts --package vendor-apple-swift`.
Add `--execute` to install or `--check` to detect drift. Each checkout gets
one copy per skill and relative links for Claude and Cursor.

## Custody

Every file under `skills/` and the license file come from the upstream commit
recorded in [`PROVENANCE.json`](PROVENANCE.json), which lists each path with its
SHA-256 digest. Do not edit them here. To move to a newer upstream commit,
update the pin in [`schemas/vendor-pins.json`](../../schemas/vendor-pins.json)
and run `python3 scripts/sync_vendor_source.py --package vendor-apple-swift --source <upstream checkout> --commit <commit>`.
This file, the changelog and the three manifests are written in this repository.

The skill is Antoine van der Lee's, under the [MIT License](LICENSE).
