# Vendor Trail of Bits

This package carries six security skills: `sharp-edges`, `rust-review`, `dwarf-expert`, `property-based-testing`, `fp-check`, and `agentic-actions-auditor`. Everything under `skills/` is copied from [trailofbits/skills](https://github.com/trailofbits/skills) at one pinned commit. The upstream license is CC-BY-SA-4.0; the full text is in [LICENSE](LICENSE).

## Where it installs

The 7 repositories named in `installation.target_repos` of the [port descriptor](../../ports/vendor-trailofbits.json). It is not installed anywhere else.

## Skills

- [agentic-actions-auditor](skills/agentic-actions-auditor/SKILL.md): runs only when named.
- [dwarf-expert](skills/dwarf-expert/SKILL.md): runs only when named.
- [fp-check](skills/fp-check/SKILL.md): runs only when named.
- [property-based-testing](skills/property-based-testing/SKILL.md): runs only when named.
- [rust-review](skills/rust-review/SKILL.md): runs only when named.
- [sharp-edges](skills/sharp-edges/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

Every file in this package other than the manifests, README.md, CHANGELOG.md and PROVENANCE.json is licensed CC-BY-SA-4.0 by Trail of Bits. The full license text is in LICENSE. Share-alike material stays inside this package and is never copied into another.

Reference files, agent metadata, images and LICENSE are byte copies. The six skill documents are changed only in their frontmatter: disable-model-invocation: true is added, and a top-level key this catalog does not accept is moved under metadata. The instruction text is not edited.

The upstream agents/openai.yaml files are not carried: this catalog generates each skill's Codex invocation policy at that path, and refuses any other file there.

## Moving the pin

Check out trailofbits/skills at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-trailofbits --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-trailofbits --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.

The vendor security scan flags passages in this package that were reviewed and found benign. The reviewed exceptions are in [schemas/vendor-scanner-waivers.json](../../schemas/vendor-scanner-waivers.json). Each one is bound to the pinned commit and to the SHA-256 digest of the file it covers, so it stops applying when the pin moves. After a resync, read each flagged passage again at the new commit, then renew its entry with the new commit, digest and line, or remove it.
