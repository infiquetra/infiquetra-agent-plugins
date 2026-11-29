# Documentation

`infiquetra/infiquetra-agent-plugins` has been the sole source for Infiquetra
plugins since custody moved on 2026-09-22. Archiving the earlier vendor
repositories began on 2026-11-22.

The [12-package catalog](../README.md#packages) includes nine global plugins
(`agent-launcher`, `brainstorm`, `deploy`, `ideate`, `investigate`,
`mission-control`, `plan`, `reviews`, and `strategy`), the shared
`fleet-core` library, and two plugins scoped to the `infiquetra/home-lab`
repository (`home-lab-ops` and `unifi`).

## Installing skills for one repository

Run `python3 scripts/install_client.py --target-repo ../home-lab` from the catalog
to preview the skills selected for that checkout's GitHub origin. Add `--execute`
to install or `--check` to verify. To preview removal of their former global
placements, run `python3 scripts/install_client.py --client all --prune-repo-scoped`.
The installer runbook covers explicit package selection and cleanup.
[Repository-scoped installs](runbooks/install-clients.md#repository-scoped-installs)

## Architecture

- [Cross-vendor plugin architecture brief](cross-vendor-plugin-architecture-brief.md)
  records the research, proposed boundaries, compatibility observations, and
  decisions that remain open.

## Plans and reviews

- [UniFi and portable Fleet Core portability pilot plan](plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md)
  is the first portability pilot. It has been executed and completed; the
  recorded operator decision was to stop at the ten-client compatibility matrix
  with no client-specific remediation. The plan text itself is unchanged by
  execution.
- [Document review of that plan](reviews/2026-08-22-unifi-fleet-core-portability-pilot-plan-doc-review.md)
  is preserved unmodified as incoming evidence, with its
  [validation and repair record](reviews/2026-08-22-unifi-fleet-core-portability-pilot-plan-doc-review-disposition.md)
  alongside it.
- [Mission Control portability run plan](plans/2026-08-24-mission-control-port-run-plan.md)
  is the approved run plan for the mission-control package port. It has been
  executed and completed across all implementation units under porting runbook
  v1.0.0.
- [Mission Control migration retrospective](retros/issue-9-2026-08-25.md)
  is the evidence-based retrospective of that run: what made the unattended
  execution work, every deviation with its mechanism, the lessons folded into
  runbook v1.1.0, and the upstream filing dispositions including the one
  declined proposal.
- [Agent Launcher port run plan](plans/2026-08-27-agent-launcher-port-plan.md)
  is the approved run plan for the agent-launcher package port, executed under
  porting runbook v1.1.0. Document review blocked cycle 1 with eleven findings,
  returned PROCEED in cycle 2 with two residual wording findings, and a
  closing verification pass confirmed both repaired
  ([reviews/2026-08-27-agent-launcher-port-plan-doc-review.md](reviews/2026-08-27-agent-launcher-port-plan-doc-review.md),
  [reviews/2026-08-27-agent-launcher-port-plan-doc-review-r2.md](reviews/2026-08-27-agent-launcher-port-plan-doc-review-r2.md)).
- [PR #6 independent code reviews](code-reviews/2026-08-24-pr-6-code-review-index.md)
  indexes the five review rounds that preceded the porting tools being merged,
  each preserved byte-for-byte with the revision it reviewed and its digest.
  `docs/code-reviews/` is where a code review belongs from 2026-08-24 onward;
  the 2026-08-22 per-engine reviews in `reviews/` predate that and stay put.

## Evidence

- The 2026-09-22 ten-client run recorded a current compatibility matrix for
  twelve authored packages, one file each at
  `evidence/2026-09-22-<package>-compatibility-matrix.md`. Every record binds
  to the version its package ships, carries all four stage results for all ten
  installed clients, and states each reason from what those stages recorded.
  `house-style` has no matrix: it declares no executable entrypoint, and
  [`scripts/assess_clients.py`](../scripts/assess_clients.py) refuses the
  package rather than recording an assessment of nothing.
- The 2026-10-04 nine-client run replaced four of those records, for saga,
  orchestrate, mission-control and agent-launcher, whose versions moved. It
  assesses nine clients because Agy replaced Gemini CLI on the operator's
  machine; the other eight 2026-09-22 records keep their ten rows until their
  own versions move. Each new record is at
  `evidence/2026-10-04-<package>-compatibility-matrix.md`.
- The 2026-10-07 release moved saga, mission-control, agy and codex without a fresh
  client run. Each has a notice at
  `evidence/2026-10-07-<package>-compatibility-notice.md` in place of a current
  matrix until its next assessment; the matrix is not a release gate.
- The 2026-10-14 release bumped twelve packages. Seven moved from a current matrix to a
  notice at `evidence/2026-10-14-<package>-compatibility-notice.md`: agent-launcher, deploy,
  hermes-profile-evolution, home-lab-ops, orchestrate, redis-channel and voice. Saga,
  mission-control, agy and codex moved again, and their 2026-10-07 notices now cover the new
  versions. house-style has no matrix to retire. None of these moves has a fresh client run,
  and the matrix is not a release gate.
- The 2026-11-16 catalog release moves Saga to 2.0.0, Orchestrate to 7.0.0,
  Agent Launcher to 2.0.0 and Fleet Core to 0.34.0. Mission Control 2.21.6,
  Agy 0.6.6 and Codex 0.1.9 carry regenerated bundles. The six installable
  packages have notices at `evidence/2026-11-16-<package>-compatibility-notice.md`;
  no fresh multi-client assessment is claimed. Fleet Core is a bundled library.
  Saga subsequently moved to 2.0.1 for the workflow-location and scan-status fixes;
  its 2026-11-16 notice now covers that patch without claiming a client assessment.
  Agent Launcher subsequently moved to 2.0.1 for the macOS reviewer temp-root and
  Claude `AGENTS.md` screen, then to 3.0.0 when the package kept only the headless
  reviewer, the roles library, and the herdr-app plus hc workflow. Its 2026-11-16
  notice covers those moves without claiming a client assessment. The #332 catalog
  cutover publishes agent-launcher 3.0.1, deploy 0.2.5, and mission-control 2.21.7.
  Those patches publish the cutover payload and do not claim a fresh client assessment.
- [Agent Launcher nine-client compatibility matrix, superseded 2026-10-14](evidence/2026-10-04-agent-launcher-compatibility-matrix.md)
  records what every installed coding-agent client did with the portable
  agent-launcher package across four stages with fingerprint-bound
  verification, with post-activation readback in
  [evidence/2026-08-27-agent-launcher-post-activation-readback.md, superseded 2026-09-22 and kept as historical context](evidence/2026-08-27-agent-launcher-post-activation-readback.md).
- [Mission Control ten-client compatibility matrix, superseded](evidence/2026-08-30-mission-control-compatibility-matrix.md)
  records what every installed coding-agent client did with the resynchronized
  portable mission-control package across four stages with fingerprint-bound
  verification, with post-activation readback in
  [superseded evidence/2026-08-30-mission-control-post-activation-readback.md](evidence/2026-08-30-mission-control-post-activation-readback.md).
  The plain filename always holds the current document; three retired
  generations are kept as history under descriptive suffixes — the
  2026-08-25 pair (tree `651ac28a…`), the `-pre-fingerprint-move` pair (tree
  `1f49322e…`), and the `-pre-beads-config-ladder` pair (tree `659f91f6…`) —
  while the current pair binds tree `5fc16652…`.
- [UniFi ten-client compatibility matrix (superseded)](evidence/2026-08-22-unifi-compatibility-matrix.md)
  records what every installed coding-agent client did with the portable UniFi
  package, across four stages each, with the command and evidence behind every
  result. Coverage was mandatory and passing was not: a client that could not
  load the package is recorded with its reason rather than repaired. Nothing in
  it is a release gate, and no remediation follows from it without a separate
  operator decision.

Evidence documents in this public repository carry no site-identifying address,
hostname, hardware address, camera name, or credential value, and
[`scripts/check_compatibility_matrix.py`](../scripts/check_compatibility_matrix.py)
enforces that mechanically for the matrix.

That assessment is a script rather than a method to follow:
[`scripts/assess_clients.py`](../scripts/assess_clients.py) carries the ten-client
roster, the four stages, and every client quirk the pilot learned. It runs
nothing unless `--execute` is passed, removes the package's declared credential
variables from every subprocess, refuses any command that would confirm a write,
and refuses to emit a record if the assessed tree moved while it was being read.

For each installable package, the porting tools read its
[port descriptor](../ports/README.md) under `ports/`.

## Repository guidance

- [Public-safe Infiquetra summary](public-safe-summary.md) gives contributors
  the local rules needed for this public repository.
- [Engineering journal](engineering-journal/README.md) stores durable
  repository learnings, decisions, queued work, and archive history.
