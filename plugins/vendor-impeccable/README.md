# Vendor Impeccable

This package carries the `impeccable` skill and its design reference guides. Everything under `skills/` is copied from [pbakaus/impeccable](https://github.com/pbakaus/impeccable) at one pinned commit. The upstream license is Apache-2.0; the full text is in [LICENSE](LICENSE).

## Where it installs

The 8 repositories named in `installation.target_repos` of the [port descriptor](../../ports/vendor-impeccable.json). It is not installed anywhere else.

## Skills

- [impeccable](skills/impeccable/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

The skill runs the bundled launcher scripts/impeccable. On first use the launcher downloads a version-pinned engine binary from the upstream project and checks it against the SHA-256 digests in scripts/engine-checksums.txt, which is carried in this package. Nothing is downloaded at install time.

JavaScript module sources are not carried: this catalog accepts TypeScript and JavaScript only inside a Claude adapter directory.

## Moving the pin

Check out pbakaus/impeccable at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-impeccable --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-impeccable --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.

The vendor security scan flags passages in this package that were reviewed and found benign. The reviewed exceptions are in [schemas/vendor-scanner-waivers.json](../../schemas/vendor-scanner-waivers.json). Each one is bound to the pinned commit and to the SHA-256 digest of the file it covers, so it stops applying when the pin moves. After a resync, read each flagged passage again at the new commit, then renew its entry with the new commit, digest and line, or remove it.
