# Vendor Grafana

This package carries seven skills: `grafana-oss`, `promql`, `alerting-irm`, `dashboarding`, `prometheus`, `tempo`, and `mimir`. Everything under `skills/` is copied from [grafana/skills](https://github.com/grafana/skills) at one pinned commit. The upstream license is Apache-2.0; the full text is in [LICENSE](LICENSE).

## Where it installs

Only `infiquetra/home-lab`. The list is `installation.target_repos` in the [port descriptor](../../ports/vendor-grafana.json).

## Skills

- [alerting-irm](skills/alerting-irm/SKILL.md): runs only when named.
- [dashboarding](skills/dashboarding/SKILL.md): runs only when named.
- [grafana-oss](skills/grafana-oss/SKILL.md): runs only when named.
- [mimir](skills/mimir/SKILL.md): runs only when named.
- [prometheus](skills/prometheus/SKILL.md): runs only when named.
- [promql](skills/promql/SKILL.md): runs only when named.
- [tempo](skills/tempo/SKILL.md): runs only when named.

## Custody

[PROVENANCE.json](PROVENANCE.json) records the upstream commit, the upstream path of every file, and a SHA-256 digest for each. Do not edit a file under `skills/` here: `scripts/check_repo.py` refuses a file whose digest no longer matches. A change comes from upstream, by moving the pin.

The upstream grafana-plugins, grafana-datasources and grafana-cloud skill groups are left out on purpose. They sit outside source.included_prefixes and are never read: home-lab runs self-hosted Grafana and builds no plugins.

The upstream loki skill is left out as well, for the same reason as the alerting reference file below: its SKILL.md shows a log search pattern shaped like a URL with a password in it. Loki guidance returns when that example can be carried.

The alerting-irm reference file references/alerting.md is not carried: one of its example alert rules is a log search pattern shaped like a URL with a password in it, which this catalog's credential check refuses in every file. The alerting-irm skill still points at that file; read it upstream at the pinned commit.

## Moving the pin

Check out grafana/skills at the new commit, then run from this repository's root:

```sh
python3 scripts/sync_vendor_source.py --package vendor-grafana --source PATH --commit SHA
python3 scripts/sync_codex_packaging.py
python3 scripts/sync_vendor_source.py --package vendor-grafana --source PATH --commit SHA --check
```

Set the same commit for this package in [schemas/vendor-pins.json](../../schemas/vendor-pins.json). `scripts/ci/check_vendor_license_isolation.py` fails until the pin, the descriptor and `PROVENANCE.json` agree, and the vendor security scan runs on the new bytes.
