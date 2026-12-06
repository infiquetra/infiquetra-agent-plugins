# Vendor Stripe

This package carries the `stripe-best-practices` skill and its reference guides. Everything under `skills/` is copied from [stripe/ai](https://github.com/stripe/ai) at one pinned commit. The upstream license is MIT; the full text is in [LICENSE](LICENSE).

## Where it installs

Only `infiquetra/campps-payments`. The list is `installation.target_repos` in the [port descriptor](../../ports/vendor-stripe.json).

## Skills

- [stripe-best-practices](skills/stripe-best-practices/SKILL.md): loads on its own in a target repository.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

This package installs into infiquetra/campps-payments only. No other repository takes payments through Stripe.

## Moving the pin

Check out stripe/ai at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-stripe --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-stripe --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
