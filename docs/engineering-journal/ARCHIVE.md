# Archive - shipped, rejected, and superseded items

## 2026-11-29

### Follow-ups from the 2026-09-22 custody-move run

**Archived in issue #358.** The September assessment ran for the assessable imports.
House Style and Saga retired in the catalog cutover, Fleet Core ships through consumer
bundles, and the vendor catalog is archived. The installer runbook now governs client
placement. The retired merge pipeline no longer ships here. Remaining assessment, test,
site-profile, and external cleanup follow-ups stay in the queue.

Activation trigger for all of these: the cutover (every harness on the Mac
Studio reads back as installed from this repository) has completed.

- **Ten-client assessments for the authored versions (U6).** Done on
  2026-09-22 for every package the harness could assess. Each carries
  `docs/evidence/2026-09-22-<package>-compatibility-matrix.md`, bound to the
  version it ships. Two packages are still outstanding and are blocked on the
  harness rather than on themselves; the next three items are those blocks.
- **Let the harness assess a package with no declared entrypoint.**
  `scripts/assess_clients.py` refuses `house-style` although
  `ports/house-style.json` already names `entrypoints` in `declared_none`,
  which is the exemption the script's own error message asks for. Until that is
  closed, house-style can carry no matrix.
- **Let the harness assess a package with no declared skill unit.** The same
  script raises `IndexError` in `run_stage` when a per-skill stage has no units
  to fan out over, which is any package shipping no skill unit. This is why
  `ports/fleet-core.json` was removed rather than committed.
- **Read Grok's install id from a stage that prints it.** The capture rule is
  declared on the placement stage. Grok 1.0.40 prints the generated id at
  `plugin list` and at `plugin details`, not at install, so every package in
  the 2026-09-22 run records Grok's invocation blocked on an unresolved
  `<plugin-id>` placeholder.
- **Repoint the OpenCode plan at a subcommand that exists.** `opencode debug
  skill` is gone in OpenCode 2.0.13, so the discovery and load stages exit 1
  for every package. The skill unit is still placed; it is no longer
  observed.
- **Site-neutralize `home-lab-ops`.** Move host addresses and team-scaffold
  host specs into an operator site profile as UniFi did; the package today
  carries what the public upstream carried.
- **Retire or refit the derived-only repository tests.** Twenty-six
  repository-level tests skip with "authored here, no provenance manifest";
  delete them or move them onto a synthetic derived fixture so the skip count
  returns to environment-dependent cases only.
- **Fixture-rooted plugin resolution in tests.** Give Fleet Core's
  `plugin_resolution` an explicit fixture root for tests so sibling imports
  stop depending on each other at CI.
- **Archive `infiquetra-claude-plugins`** on GitHub after cutover, and update
  the home-lab repository's `scripts/vendor_blueprint_rubrics.sh` default and
  the `hermes_orchestrator` watched-repo list, which still name it.
- **Antigravity still places six packages from infiquetra-antigravity-plugins.**
  `deploy`, `hermes-profile-evolution`, `home-lab-ops`, `mission-control`,
  `saga` and `unifi` under `~/.gemini/config/plugins` are byte-identical to that
  repository at 87caa36 and carry no source manifest, so
  `install_client.py --uninstall-legacy` refuses them by design. Decide whether
  Antigravity moves to this catalog for those six or keeps its dedicated
  repository.
- **OpenCode still places saga's skills from infiquetra-opencode-plugins.**
  `~/.config/opencode/skills/*` link to that repository's saga skills. Same
  decision as above, for OpenCode.
- **Archive infiquetra-claude-plugins on GitHub.** Every harness reads back
  from this repository (closure paragraph in DECISIONS.md, entry "The
  custody-move run: decisions taken while it ran"); the archive is an outward
  step and waits for the operator's confirmation. The claude.ai account
  marketplace listing "infiquetra-claude-plugins (available, not added)" is an
  organisation-level listing, not a local registration.
- **Grok's cache of the removed marketplace remains.**
  `~/.grok/marketplace-cache/a27130f557770874` is Grok's own cache of the
  removed `infiquetra-plugins` source; nothing in the registry references it.
  Leave it to Grok or remove it by hand.
- **Conventional squash-merge subjects.** `merge_pipeline.sh` uses the pull
  request title as the squash commit subject, so main carries "Ten-client
  compatibility assessment for the imported packages (#87)" without a type
  prefix. Have the pipeline refuse a title that is not a conventional-commit
  subject.

### Consume the eight open upstream mission-control filings via a deliberate repin + resync

**Archived in issue #358.** The 2.15.2 resynchronization consumed all eight filings in
issue #50.

**Consumed by the 2.15.2 resynchronization (issue #50, landed 2026-08-30).**
All eight filings landed upstream (#818–#822, #828–#830) and reached this
repository through the recorded resync policy: repin at `3b2b7083`,
`sync_vendor_source.py --check` round-trip, re-run suites, and re-run of the
fingerprint-bound evidence (fresh ten-client matrix and readback,
`docs/evidence/2026-08-30-mission-control-*.md`). The entry stays as the
worked example of the policy; nothing in it remains open.

### Upstream filings raised by the integrated code review of the 2.15.2 resync

**Archived in issue #358.** The September custody transfer superseded the upstream
filing and resynchronization procedure. The queue carries the remaining work against the
authored Mission Control package.

The integrated review (cycle 1, reviewed revision `853411d`) attributed seven
defects to upstream bytes this repository may not patch. Six of the seven are
upstream-owned outright and reach the portable catalog only through a future
repin, per the recorded resync policy; item 7 is split, and its downstream
half is gated only on accepting a fingerprint move (the six sibling skills'
path rewrite is a downstream transform over already-transformed bytes):

1. **Schema-resolution ladder puts the network first.** `sdlc_manager.py`
   `_resolve_sdlc_schema` resolves `sdlc-schema.json` as GitHub main →
   vendored → local, swallowing every exception before falling back, so on a
   machine with an authenticated `gh` the ported suite grades itself against
   whatever `infiquetra-sdlc` main holds at that moment. File the
   inversion upstream: vendored first, the network read opt-in. What was
   actually measured, in the three grades: with `gh` absent the carried suite
   fails 58 tests (`_gh`'s FileNotFoundError handler raises SystemExit past
   the ladder's `except Exception`, so the binary-absent path is not caught
   alongside the other gh errors — and the 2.12.2 package under the same
   condition failed only 1 test, so the 58-failure delta is a regression this
   resync introduced); with a non-network `gh` stub that exits 1 the suite
   passes all 391 tests with the stub invoked exactly 180 times, 179 of them
   the same infiquetra-sdlc schema read. The fallback therefore works when a
   `gh` binary exists and fails; the gap is the binary-absent path, and the
   suite's verdicts are only hermetic in the unauthenticated middle.
2. **Five agent surfaces instruct option creation via a no-op verb.**
   `labels/SKILL.md`, `labels/references/labels-reference.md`,
   `milestones/references/objective-workflow.md`, and the `sdlc-operator`
   agent route "create a missing option" onto `fields create-option`, which
   this run reclassified read-only (it only discovers and prints). Route the
   instruction onto `fields set-options --options-file` or the Projects UI,
   and have the replacement wording carry the constraint `fields create-option`
   already prints: the option-set mutation overwrites the whole set, so a
   one-option write deletes every other option and clears each item value.
3. **`--format json` silently ignored by twelve subcommands.** Ten handlers
   take the `fmt` parameter and never reference it, and two more — `fields
   set-options` (dispatched without a fmt argument) and
   `issue intent-envelope` (renderer `issue_render_intent_envelope`, which
   prints markdown unconditionally) — accept
   the top-level `--format` without honouring it, so an agent's `json.loads`
   raises with no hint the flag was unsupported. File the parser-level
   refusal first — reject json/markdown for subcommands that cannot honour
   them, closing all twelve at once — and JSON records per handler only where
   a subcommand genuinely needs machine-readable inspection output.
4. **`fields create-option` exits 0 after doing nothing.** Only the
   field-not-found arm exits non-zero; the documented no-op path falls off the
   end, so an exit-code gate records success for a mutation never attempted.
   File an exit code or a structured `{"mutated": false, ...}` record.
5. **`_open_mapping_pr` leaves orphan remote branches.** `gh pr create`
   failure removes only the local worktree; the pushed branch (name embeds a
   second-precision timestamp) is never deleted and a retry mints another.
   File the cleanup: delete the pushed branch on failure and name it in the
   raised error.
6. **Board skill ships knowingly wrong Operations/Asgard ladders.** The
   project table gives two of three boards the retired `intent_flow` ladder
   names that the shipped `sdlc-schema.json` `stage_flow` does not carry; the
   corrective note sits eight lines below the table. File the correction.
7. **Flow skill examples are not runnable as written.** Split across two
   owners. *Upstream*: `skills/flow/SKILL.md` has no Script Location section
   and no `python3` instruction, and every fenced example begins with a bare
   `sdlc_manager.py` that nothing installs on PATH. *Downstream transform*:
   the six sibling skills each carry a Script Location path pointing inside
   the upstream repository — all seven skills are already
   `normalize-skill-frontmatter` transforms, so the path rewrite belongs to a
   downstream transform (a portable-path rewrite of the fenced script path),
   never to a filing against upstream, whose layout that path correctly
   describes.
8. **Degraded label catalog makes gap-analysis report false compliance (F72).**
   `rollout gap-analysis` prints "All labels present" against a repository
   carrying zero SDLC labels whenever the label catalog degrades to `{}`
   (`labels.json` is a remote-only input from a private repository, and the
   loader's failure paths leave the key empty). File upstream a refusal: gap-
   analysis and the labels audit must refuse an empty catalog, matching the
   guard `_validate_label_taxonomy` already carries. This file is a
   deterministic-transform output, so the runbook forbids repairing it here.

No client-specific remediation follows from any of these.

Repair-round red-window record, for the auditor: `a1e84e0` (round 2's
fingerprint-moving commit) declared its six expected-red binding tests in its
commit message; `f4da07e` and `0ff932e` (round 1) each introduced the
superseded-link guard ahead of the `docs/README.md` repoint without declaring
that one-red window in their messages. Both windows were real and both are
recorded here rather than rewritten.

The #9 migration filed eight defects/enhancements against
`infiquetra/infiquetra-claude-plugins`, all open as of 2026-08-25: #818–#822
(during the run: stale 2.1.0 paths, `/issue` self-alias, README `flow`
omission, `beads-config.json` help text, `sync_template_docs.py` `parents[3]`)
and #828–#830 (at the retrospective: module-scope `yaml` import deferral, the
two tests' `parents[3]` assumptions, an upstream card-validator
verdict-agreement test). When upstream lands any of them, the fix reaches this
repository only through the resync policy — repin, `sync_vendor_source.py
--check`, re-run the suites, and re-run exactly the fingerprint-bound evidence
whose binding moved — never an in-place edit. One related proposal was
deliberately **declined**, not deferred (restructuring
`test_prompt_alignment.py`'s repository-structural premises); the
[retrospective](../retros/issue-9-2026-08-25.md) records all dispositions.

### The link checker validates against the filesystem, not against the repository

**Archived in issue #358.** The validator now enforces repository containment. The tests
cover both an existing external target and an in-repository parent link.

`check_repo.py` resolves each local markdown link with `(document.parent /
target).resolve()` and accepts it if `.exists()` returns true. Nothing requires
the target to stay inside the repository, so a link that escapes the root passes
on any machine where the neighbouring path happens to exist and fails everywhere
else.

That is not hypothetical. A journal entry in this repository linked
`../../../infiquetra-claude-plugins`, which resolves in a working tree that has
the upstream repository checked out beside it. The gate passed locally, every
time, and failed in CI where only this repository exists. The link was replaced
with a plain name; the gate that let it through was not changed, because that is
outside the repair authorized for this cycle.

**Why it matters.** A gate whose verdict depends on what else is on the disk is
not a gate — it reports the environment, not the repository. This is the same
shape as the defects the credential rule went through: a check that passes for a
reason unrelated to what it claims to establish.

**Suggested fix.** Reject any local link whose resolved target falls outside the
repository root, with the message naming the escape rather than the missing file.
Pin it with a test that adds an escaping link and expects a finding.

### Declare the catalog's Python floor in the UniFi skills' frontmatter, upstream

**Archived in issue #358.** The September custody transfer retired the byte-copy
restriction. The frontmatter follow-up remains actionable here if a client needs the
declaration.

**Author.** Jeff Cox and Claude

**Priority.** P2

**Effort.** One upstream change in `infiquetra-claude-plugins`: add
`metadata.compatibility: python>=3.12` to both UniFi `SKILL.md` documents, release it, and
take it here by re-synchronization. Downstream, nothing but a re-sync and a matrix
re-run.

**Worth it when.** Whenever the next UniFi re-synchronization happens for another reason.
It is not worth a re-synchronization of its own, because the floor is already declared and
checked in five other places and a consuming client that reads only frontmatter is a
hypothetical, not an observed one.

**Context.** The pilot plan's KTD7 claimed the floor is declared in the skills'
compatibility field (now `metadata.compatibility`). It never was. Both
[`plugins/unifi/skills/unifi-network/SKILL.md`](../../plugins/unifi/skills/unifi-network/SKILL.md)
and
[`plugins/unifi/skills/unifi-protect/SKILL.md`](../../plugins/unifi/skills/unifi-protect/SKILL.md)
carry only `name` and `description`, and both are classified `upstream-byte-copy` in
`plugins/unifi/PROVENANCE.json` (removed 2026-09-22; see [CHANGELOG.md](../../plugins/unifi/CHANGELOG.md)).

**Why it cannot be fixed downstream.** Two independent reasons, either one sufficient.
Adding a field would break digest equality with the source, which is the byte-copy rule the
whole port rests on. And any byte change under `plugins/unifi/` moves the assessed package's
tree fingerprint, which retires the ten-client matrix and the post-activation readback bound
to it — the same eight-test failure the 0.25.1 re-synchronization caused, and one that can
only be cleared honestly by re-running an operator-run ten-client assessment.

**What is enforced meanwhile.** [`tests/test_python_floor.py`](../../tests/test_python_floor.py)
does not require a portable skill to declare `metadata.compatibility`, but it does require
that one which declares it declares the catalog floor. So the upstream change can land
without a downstream edit, and it cannot land at the wrong value.

**Refs.** [The floor decision](DECISIONS.md#the-portable-catalogs-minimum-supported-python-is-python312),
[pilot plan KTD7](../plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md)

### Decide, per client, what follows the compatibility matrix

**Archived in issue #358.** The pilot pause was superseded by the later custody
decision, client-specific packaging, and install runbook. The recorded matrix still
describes its original run.

**Author.** Jeff Cox and Claude

**Priority.** P1

**Effort.** One operator decision session; any resulting repair is separately scoped work.

**Worth it when.** After the operator has read the matrix and before any remediation is
attempted. The pilot is paused here on purpose.

**Context.** Ten clients were assessed identically across placement, discovery, load, and
invocation. Nine consumed the portable package or its skill units directly. OpenAI Codex is
the one client that did not: it is recorded as works through an adapter, because it needs a
marketplace manifest to be reachable at all, and building that adapter is remediation. It
needs its own decision among repair, an adapter, a different distribution path, or an
explicitly unsupported status.

Cursor Agent was recorded as failed in a superseded publication of the matrix and is now
recorded as works directly. The package did not change to earn that. The earlier run
exported an empty scratch home for isolation, which stripped that client's existing
authentication and measured an unauthenticated client rather than a first-run one; the
recorded failure was an artifact of the harness. Reassessed against the operator's real
home under the same read-only, credential-free rules, its session-scoped local-plugin path
places, discovers, and loads the package and runs its entrypoints. Its marketplace still
accepts only a git repository URL, which is a distribution limitation rather than a
compatibility result, and it is covered by the separate distribution-gap entry below.

**Guardrail.** Coverage was mandatory and passing was not. No failing client blocks the
pilot, and no client-specific remediation has begun or may begin without a separate
operator decision.

**Refs.** [Compatibility matrix (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md),
[operator pause decision](DECISIONS.md#pause-the-pilot-at-the-compatibility-matrix-and-take-no-client-specific-remediation),
[pilot plan](../plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md)

### The repository carries no marketplace manifest, so it cannot be registered as a catalog

**Archived in issue #358.** The repository now publishes generated Claude and Codex
marketplaces. The original decision and its distribution scope are retained below.

**Consumed by the 2026-09-22 custody decision (custody moves here;
`infiquetra-claude-plugins` is retired).** The gap this entry recorded was that
catalog registration of *this repository* had never been assessed, and its
guardrail withheld any widening of distribution scope until an operator decided.
That is the decision. Every package becomes Claude-installable from this
repository: each package root carries `.claude-plugin/plugin.json`, and the root
`.claude-plugin/marketplace.json` lists exactly the set of packages that do.
`tests/test_claude_plugin_packaging.py` derives that set from the tree and checks
the agreement in both directions, and the agent-launcher assertion that the
marketplace lists voice only was retired in the same change, the operator
decision it was withholding on having been taken.

What remains open is narrower than what this entry recorded, and is carried by
the plan's own units rather than here: per-harness placement is unit U5
(`scripts/install_client.py`), and reading each harness back as installed from
this repository is unit U7 (cutover). Neither is a missing manifest.

**Author.** Jeff Cox and Claude

**Priority.** P1

**Effort.** Unknown until scoped. Writing a manifest is the obvious move and is explicitly
NOT authorized here; what the format must be, which clients it has to satisfy, and whether
one manifest can serve several are open questions.

**Worth it when.** Before anyone is told this repository can be added to a client as a
catalog. The operator's intended distribution path is catalog registration, and nothing in
the pilot has tested it.

**What it is.** The compatibility matrix proves that the individual `plugins/unifi/` package
installs from a local path. It says nothing about registering *this repository* as a client
marketplace or catalog, which is a different surface and was never assessed for any client.

For Qwen specifically, the two are distinct commands. `qwen extensions install <path>` takes
a package and is what the matrix exercises. `qwen extensions sources add <source>` is the
catalog command, and its own help declares it "Adds a marketplace source (Claude format)".
The repository does ship a Claude marketplace manifest (`.claude-plugin/marketplace.json`,
carrying the voice package), but catalog registration of this repository has never been
assessed for any client — the matrix records only package-scoped commands, and whether the
shipped manifest registers cleanly per client remains open. The related
`marketplace-url:plugin-name` form of `extensions install` presupposes a registered source
and is likewise unassessed.

What remains open is the assessment, not a missing manifest. Nothing published claims
otherwise: the matrix's scope section says in as many words that catalog registration was
not assessed.

**Guardrail.** No manifest may be written and no distribution scope may be widened without a
separate operator decision. This entry records a gap; it does not authorize closing it.

**Refs.** [Compatibility matrix (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md),
[per-client decision entry](#decide-per-client-what-follows-the-compatibility-matrix)

### The ported Fleet Core test still pins the pre-2.0.1 caller shape

**Archived in issue #358.** The Fleet Core 0.25.2 resynchronization updated the caller
test. The entry already recorded its resolution.

**Author.** Jeff Cox and Claude

**Priority.** P2

**Effort.** None remaining. The custody question this entry framed as open was answered by
re-synchronization rather than by decision: the Fleet Core pin moved to `3b5faa6c` for
release 0.25.2, and the ported test was re-derived at that revision by re-applying the
`guard-pytest-import` transform, so it no longer pins a pre-2.0.1 caller shape.

**Status.** Resolved. Retained here only until the next curation pass moves it to
[ARCHIVE.md](ARCHIVE.md); the entry is kept rather than deleted because this journal's
convention is that shipped work is archived, not silently removed.

**What it is.** [`tests/test_retry_backoff.py`](../../tests/test_retry_backoff.py) is a
`guard-pytest-import` version 2 transform of the upstream test at `ed72f439`, the revision
`plugins/fleet-core/PROVENANCE.json` (removed 2026-09-22; see [CHANGELOG.md](../../plugins/fleet-core/CHANGELOG.md)) pins. Its
recorded source digest `7d80f735…` still matches the upstream bytes at that revision
exactly, so the port is faithful and the suite passes.

Upstream changed that file at `0d81dd9a`. It inverted
`test_a_caller_that_pre_parses_with_int_still_loses_the_retry` into
`test_a_caller_that_pre_parses_with_parse_retry_after_keeps_the_retry`, because the UniFi
clients that test characterized were repaired in `2.0.1`. The ported copy therefore still
asserts what happens to a caller shape this repository no longer ships.

**Why this is not a defect today.** The assertion is still true of the primitive, which is
what the test exercises; nothing here is failing or lying about the primitive's behaviour.
What is stale is the *scenario* it pins, not the result.

**The custody question.** Re-deriving it means reading the file at `0d81dd9a`, which is
not the revision the Fleet Core slice pins. That slice's own rule is that its pin names the
revision at which the upstream `plugins/fleet-core` subtree last changed — and that subtree
did not change at `0d81dd9a`. So either the derived-test entry gets a pin of its own,
separate from the package pin, or the test waits for the next Fleet Core release. Deciding
that is the work; it should not be settled by whoever next touches the file.

**Refs.** `plugins/fleet-core/PROVENANCE.json` (removed 2026-09-22; see [CHANGELOG.md](../../plugins/fleet-core/CHANGELOG.md))
`derived_files`, [learning](LEARNINGS.md#two-portable-slices-of-one-upstream-repository-can-legitimately-pin-two-revisions)

### Give the synchronization script a Fleet Core target

**Archived in issue #358.** Fleet Core is authored here. The proposal to generate a
provenance manifest and resynchronize the upstream byte copy no longer applies.

**Author.** Jeff Cox and Claude

**Priority.** P2

**Status.** Half done. The generalization shipped on 2026-08-23: package identity and the
custody table are now data in [`ports/`](../../ports/README.md), and
`scripts/sync_vendor_source.py` takes `--package NAME`. What remains is the Fleet Core
descriptor itself.

**Effort.** One implementation unit: write `ports/fleet-core.json` with its one byte copy
and its one derived test, and extend
[`tests/test_sync_vendor_source.py`](../../tests/test_sync_vendor_source.py) to cover it.

**Worth it when.** Before the next Fleet Core release has to be re-synchronized, so the
second package goes through the same contract as the first rather than beside it.

**Context.** `plugins/fleet-core/PROVENANCE.json` is currently generated by a different
route than `plugins/unifi/`'s, so writing the descriptor rewrites that manifest. Doing it
in the readiness change would have moved the Fleet Core tree, and a package tree that
moves invalidates evidence bound to its fingerprint — which is why it was left here rather
than folded in. The plan's requirement R32 says the Fleet Core slice is derived "under the
same synchronization rule as UniFi", and today that rule is still enforced by the
provenance digest check rather than by a shared code path.

The remaining blocker named in the entry above still applies: the derived-test pin and the
package pin may legitimately differ, and that has to be decided rather than settled by
whoever next touches the file.

**How the 0.25.1 resync worked around it.** The module was extracted with
`git show <commit>:<source_path>` and the ported test was re-derived by applying the recorded
`guard-pytest-import` rule to the same source bytes — the same primitive the script itself
uses internally to read a source byte, so the copy was a mechanical extraction from the
pinned revision rather than a hand edit. `scripts/check_repo.py` then recomputed and matched
every digest. That is sound but unshared: the next person has to know to do it the same way.

**Refs.** `plugins/fleet-core/PROVENANCE.json` (removed 2026-09-22; see [CHANGELOG.md](../../plugins/fleet-core/CHANGELOG.md)),
[the pilot plan's requirement R32](../plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md)

### Make code-review lens selection an operator-approved planning contract

**Archived in issue #358.** Saga retired in the catalog cutover. Its proposed planning
contract is archived with the original scope.

**Author.** Jeff Cox and Codex

**Priority.** P2

**Effort.** One focused design and implementation unit during the future Saga
port, followed by cross-vendor compatibility proof.

**Worth it when.** Before Saga Plan and Saga Code Review become authoritative
from this repository.

**Context.** The current Claude Saga Plan does not select the later code-review
lenses. Saga Code Review instead loads the canonical roster, runs its four
always-on lenses, and judgment-selects conditional lenses from the completed
diff. Preserve that diff check, but move the operator decision earlier: Saga
Plan should recommend applicable conditional lenses with reasons and ask the
operator once. The approved roster, roster version, and reasons become part of
the plan contract. The review Arbiter (the Code Review coordinator) compares
the final diff with that contract and asks again only when implementation adds
material scope. Any later roster change must be an operator-approved, versioned
addendum created before findings influence lens selection; the Arbiter must not
silently add or remove lenses after seeing review results. Do not add a ritual
operator question when the approved contract still matches the diff.

**Guardrail.** This entry defers implementation. Do not change the current
vendor Saga plugins or transfer their custody until the relevant portability
pilot and custody decision authorize that work.

**Refs.** [Architecture brief](../cross-vendor-plugin-architecture-brief.md),
[archived pilot decision](ARCHIVE.md#choose-the-first-portability-pilot-and-custody-gate),
[current Saga Plan](https://github.com/infiquetra/infiquetra-claude-plugins/blob/main/plugins/saga/skills/plan/SKILL.md),
[current Saga Code Review](https://github.com/infiquetra/infiquetra-claude-plugins/blob/main/plugins/saga/skills/code-review/SKILL.md).

## 2026-11-19

### SHIPPED - Retire hermes-profile-evolution with the saga-family catalog

**Resolution.** Shipped in #332. The package, its port descriptor, and the
queued keep-or-retire question left with the catalog cutover. The same cutover
deleted the agy and saga fixture trees, so the queued scrub of those
transcripts is superseded.

### SHIPPED - Claude's reviewer does not screen AGENTS.md for '@' imports

**Resolution.** Shipped in #277. `REVIEWER_INSTRUCTION_NAMES` in
`plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py` now includes
`AGENTS.md`, and `reviewer_withhold_untrusted` withholds that file when an `@`
import can leave the review copy. The same change names macOS `/private/var/folders`
beside `/var/folders` and compares resolved scratch paths with resolved temp roots.
The same release is agent-launcher 2.0.1.

### Claude's reviewer does not screen AGENTS.md for '@' imports

**Author.** Jeff Cox and Claude

**Priority.** P2

**Effort.** One change in `plugins/agent-launcher`: add `AGENTS.md` to the instruction files
the Claude reviewer screens, so that an `@` import in it reaching outside the review copy
withholds the file, as it already does for `CLAUDE.md`. Add a test beside the existing
`CLAUDE.md` case.

**Worth it when.** Before the next Claude review of a change to this repository. Since #236
removed the root `CLAUDE.md`, that review loads the reviewed copy's `AGENTS.md`.

**Context.** The Claude reviewer's instruction-file list is `CLAUDE.md` and `CLAUDE.local.md`
(`REVIEWER_INSTRUCTION_NAMES` in
`plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`, line 2178). The Grok and
Muse reviewer recipes list `AGENTS.md` as well (lines 3192 and 3213). The screen that
withholds a file whose `@` imports reach outside the review copy runs only on files in that
list, so Claude's reviewer does not screen `AGENTS.md`. Claude Code reads `AGENTS.md` as
project instructions when no `CLAUDE.md` is present, and it expands `@` imports in that file.
That was checked on 2026-10-13 with Claude Code 2.1.299; the 2026-10-13 LEARNINGS entry
"Claude Code reads AGENTS.md when a repository has no CLAUDE.md" records the probe. The gap
was found in the review of #236 and is not changed there.

**Refs.** `plugins/agent-launcher/tests/test_launcher_reviewer.py` (line 260 pins the Claude
recipe's instruction names).

## 2026-08-23

### SUPERSEDED - A completion watcher that can never fire looks exactly like work that never finished

**Resolution.** Superseded by [A verification step that reports success for an
unrelated reason is worth less than none](LEARNINGS.md), which generalises this
instance together with five others from the same pilot. The mechanism recorded
here is accurate and is cited by the successor as one of its six cases; what it
lacked was the observation that the same defect was simultaneously live in the
product, in the mutation harness, and in the repository gate. Archived rather
than deleted, per this journal's convention.

### A completion watcher that can never fire looks exactly like work that never finished

**Author.** Jeff Cox and Claude

**Context.** The cycle-7 review panel finished and wrote both artifacts. The coordinator's
background watcher never reported them, so the coordinator sat idle while two complete,
schema-valid reports sat on disk. The operator noticed and reconciled from the artifacts
directly.

**Evidence.** Background task `bo084hhi2` (PID 97405), the watcher loop in this session. Its
completion test was:

```bash
mo=$( [ -f "$OX" ] && grep -c APPEND_HERE "$OX" || echo 1 )
[ "$so" -gt 3000 ] && [ "$mo" -eq 0 ] && ...
```

**Mechanism.** `grep -c` prints the count *and* exits non-zero when the count is zero. Zero
matches is the success condition being waited for, so on exactly that condition the command
printed `0`, exited 1, and the `|| echo 1` branch fired too. `mo` became the two-line string
`"0\n1"`, and `[ "0\n1" -eq 0 ]` is never true. The watcher was structurally incapable of
reporting success: the closer the artifacts got to done, the more certainly it stayed silent.

Two things made this worse than a stuck loop. It failed *only* in the success case, so every
partial-progress poll behaved correctly and the bug was invisible until it mattered. And its
silence was indistinguishable from the condition it was built to detect — a reviewer stalled
mid-delivery with the marker still present — which is the failure this same session had already
hit three times, so the silence read as expected rather than anomalous.

**Generalizable rule.** Never let a predicate's success path depend on a command whose exit
status disagrees with its output. For `grep -c`, capture the count with `$(grep -c X f || true)`,
or test the file directly with `! grep -q X f`. More generally: a watcher must be able to fail
*loudly*, so give it a bounded timeout that prints the observed state rather than one that
prints nothing, and prefer checking the artifact and the reviewer's real foreground process over
a derived boolean. When a watcher goes quiet on work that should be finishing, read the artifact
before believing the watcher.

### SUPERSEDED - A negative test that passed for the wrong reason reported coverage that did not exist

**Resolution.** Superseded by the same successor entry, which cites this as its
first case. The remedy recorded here — break the code on purpose and require the
new assertions to fail — became the general habit rather than a credential-rule
habit, and the successor states it for every kind of check rather than for
must-not-fire tests alone. Archived rather than deleted, per this journal's
convention.

### A negative test that passed for the wrong reason reported coverage that did not exist

**Author.** Jeff Cox and Claude

**Context.** The credential-value rule was repaired once for grading the wrong span, and the
repair broke in both directions: it cleared a real credential hidden behind a placeholder, and
it rejected ordinary operational prose. Two independent reviewers found both on the next
cycle. The repair had shipped with a must-not-fire test written specifically to catch the
second class.

**Evidence.** The cycle-4 negative set used `auth: see the runbook for the rotation
procedure`. It passed. The cycle-5 reviewers used `token: rotation happens quarterly`, which
failed. Both are the same shape — a credential-shaped key assigned English prose — and the
difference is only that the first sentence begins with `see`, three characters, which falls
under the rule's six-character length floor before any grading happens.

**Mechanism.** The test exercised the length floor, not the rule it was written for. Its
subject never reached the code under test, so it could not have failed no matter how wrong
that code was. It looked like coverage of the false-positive category and was coverage of
nothing.

**Fix.** The replacement set is chosen so each case would fail for the *right* reason if the
rule were wrong: first tokens that are long English words (`rotation`, `managed`,
`internationalization`), capitalized forms, and a ticket number that carries a digit. Twenty
eight assertions fail against the defective rule.

**What surprised.** Reviewing my own test set would not have caught this. Reading it, the
example plainly belongs to the category; only running it against deliberately broken code
shows that it never touches the rule. Mutation is the only cheap check that distinguishes a
test from a test-shaped statement.

**Generalizable rule.** For any test that exists to prove a guard does *not* fire, verify it
would fire if the guard were wrong. A negative case that is filtered out by a precondition
before reaching the logic is worse than no test, because it is counted as coverage. Cheapest
implementation: break the code on purpose and require the new assertions to fail. Every repair
in this pilot now ships with that count recorded, which is how this one was caught.

**Refs.** the upstream repository `infiquetra-claude-plugins`,
cycle-5 reviews in [`docs/reviews/`](../reviews/).

## 2026-08-22

### SHIPPED - Emit the declared Fleet Core bundle so the package has a working entrypoint

**Resolution.** Shipped in `4c1d30f`, before the cycle-1 review baseline. Both
`plugins/unifi/skills/*/scripts/_bundled/retry_backoff.py` copies are emitted,
`scripts/check_repo.py` rejects a declared-but-missing bundle, and
`tests/test_client_entrypoints.py` runs the shipped scripts as an operator does (5 tests,
green). The entry's own text still read "No repair has begun" through four review cycles;
an operator reading the queue would have believed the package unusable and re-authorized
finished work. Archived rather than deleted, per this journal's convention.

### Emit the declared Fleet Core bundle so the package has a working entrypoint

**Author.** Jeff Cox and Claude

**Priority.** P0

**Effort.** One implementation unit: emit the declared module into the package, add a
presence check to the repository validator, and re-run the invocation stage.

**Worth it when.** Before anyone installs or uses the portable UniFi package, and before
any client-specific remediation is considered. This blocks real use on every client and
is independent of all of them.

**Recording only.** This entry records a finding. No repair has begun, and none may begin
without a separate operator decision, under the
[operator pause](DECISIONS.md#pause-the-pilot-at-the-compatibility-matrix-and-take-no-client-specific-remediation).

**Context.** Both skill entrypoints import `fleet_commons_shim` at module import time and
abort with `ModuleNotFoundError` before parsing any argument.
[`plugins/unifi/fleet-bundle.json`](../../plugins/unifi/fleet-bundle.json) declares the
`retry_backoff` module that would replace the dropped shim, but no bundle was ever written
into the package. Every repository check passes anyway, because the bundle checks validate
correctness-when-present rather than presence. The fix has two halves that must ship
together: emit the bundle, and make an unemitted declared module a validation failure.

**Refs.** [Compatibility matrix (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md),
[learning](LEARNINGS.md#a-package-can-satisfy-every-structural-check-and-still-have-no-working-entrypoint)

### SHIPPED - Drop README.md from the UniFi byte-copy table so a resync keeps the portable docs

**Resolution.** Shipped. `scripts/sync_vendor_source.py:105` carries
`SUPERSEDED_BY_TARGET_OWNED = ("README.md",)`, `plugins/unifi/PROVENANCE.json` classifies
`README.md` as `target-owned`, and `tests/test_sync_vendor_source.py` asserts a target-owned
file survives a re-run. Stale for the same reason as the entry above, and found by the same
reviewer in the same pass.

### Drop README.md from the UniFi byte-copy table so a resync keeps the portable docs

**Author.** Jeff Cox

**Priority.** P2

**Effort.** One line in `scripts/sync_vendor_source.py`
(`PORTABLE_BYTE_COPIES`) plus the fixture expectations in
`tests/test_sync_vendor_source.py`. The live `PROVENANCE.json` entry is already
`target-owned`.

**Worth it when.** Before the next authorized `synchronize()` of the UniFi
package. Until then, `tests/test_unifi_readme.py` fails closed if a resync
restores the Claude README, so the defect cannot return unnoticed; a
deliberate sync would still have to fight that test.

**Context.** Consensus C5 rewrote `plugins/unifi/README.md` for the portable
package. The sync script still lists `README.md` as an upstream byte copy, and
that tuple is owned by the C8 path-safety repair running concurrently, so this
unit did not edit it. `target_owned_paths()` would record the rewritten README
as target-owned automatically once it is no longer in the managed set.

**Refs.** [README custody decision](DECISIONS.md#the-portable-unifi-readme-is-target-owned-rewritten-site-neutral),
[byte-copy README learning](LEARNINGS.md#a-byte-copied-readme-describes-the-source-package-not-the-derived-one)

## 2026-08-22

### Re-run the ten-client matrix and the readback against the resynced package

**Status.** Shipped on 2026-08-22, and then shipped a second time the same day.

**Outcome.** Done twice, for two different re-synchronizations, by the same method both
times. The first re-run cleared the Fleet Core 0.25.1 resync: the package tree digest had
moved from `6e6b57c1…` to `da46ca77…`, and forty stage results were executed again rather
than the digest edited. The second re-run cleared the UniFi 2.0.1 resync, which replaced
both client entrypoints and moved the tree digest to `cafe8836…` and the manifest version
to `2.0.1`; forty stage results were executed again against that tree, and the readback
was re-captured from three fresh installs.

No verdict changed in either re-run: eight clients work directly, OpenAI Codex works
through an adapter, Cursor Agent failed, 34 executed and 6 blocked stage results both
times. What changed was digests, one manifest version, and — in the second re-run — the
interpreter, which is now the catalog's declared floor rather than whatever was default.

**Refs.** [Compatibility matrix (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md),
[post-activation readback (superseded)](../evidence/2026-08-22-unifi-post-activation-readback.md),
[the matrix superseded before the 2.0.1 re-run](../evidence/2026-08-22-unifi-compatibility-matrix-pre-unifi-201.md)

### Decide the Python floor the Fleet Core resync raised

**Status.** Resolved by operator decision on 2026-08-22.

**Outcome.** Neither of the two options this item framed was taken. The item asked whether
to repair the import upstream and keep a 3.10 floor, or to move the floor to 3.11 — the
minimum that one import happened to require. The operator rejected both premises and set
the catalog's minimum supported Python to `python>=3.12`, the floor the authoritative
source repository already declares and tests, on the grounds that a derived catalog must
not promise more compatibility than the source it is derived from. A floor read off the
current bytes gets re-derived by every byte copy; a floor inherited from the source is
stable across them. The declared floor now lives in one place with a gate over every site
that states it, and the ported-plugin continuous-integration job pins `3.12` so the floor
is actually exercised. Recorded as
[the floor decision](DECISIONS.md#the-portable-catalogs-minimum-supported-python-is-python312).

**Not closed by this.** The `compatibility` frontmatter declaration KTD7 claimed, which
cannot be authored downstream and is
[queued as upstream work](#declare-the-catalogs-python-floor-in-the-unifi-skills-frontmatter-upstream).

**Original text.** Preserved as written:

> ### Decide the Python floor the Fleet Core resync raised
>
> **Author.** Jeff Cox and Claude
>
> **Priority.** P1
>
> **Effort.** One operator decision, then either an upstream repair released and
> re-synchronized, or a floor change across the catalog's documentation and the ported-plugin
> continuous-integration job.
>
> **Worth it when.** Before the portable catalog is offered to anyone running Python 3.10,
> and before the ported-plugin job is trusted as a floor check.
>
> **Context.** Fleet Core 0.25.1 added `from datetime import UTC` at
> [`plugins/fleet-core/scripts/fleet_commons/retry_backoff.py:28`](../../plugins/fleet-core/scripts/fleet_commons/retry_backoff.py).
> `datetime.UTC` exists only in Python 3.11 and newer; under 3.10 that line raises
> `ImportError`, verified against a 3.10.20 interpreter. The catalog documents a 3.10 floor
> and [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) pins Python 3.10 for the
> ported-plugin job precisely so the floor is exercised. The byte-copy rule forbids repairing
> this downstream, because an edit here would make the path diverge from its source and give
> `retry_backoff` a second writable source.
>
> **The two options.** Author the repair upstream — `timezone.utc` is available on every
> supported version and the change is one line — release it, and re-synchronize. Or move the
> declared floor to 3.11, which means the changelog note, the ported-plugin job's pinned
> interpreter, and any other place the catalog states 3.10, all moving together.
>
> **Refs.** [learning](LEARNINGS.md#a-byte-copy-imports-the-upstream-platform-floor-along-with-the-upstream-fix),
> [the 0.25.1 changelog entry](../../plugins/fleet-core/CHANGELOG.md)


### Choose the first portability pilot and custody gate

**Status.** Shipped. The pilot was chosen, planned, executed, and stopped at its operator
pause on 2026-08-22.

**Outcome.** The pilot is `unifi` plus a one-module portable Fleet Core slice, and both
packages now exist in this repository as derived artifacts pinned by provenance to a
corrected upstream revision. The ten-client compatibility matrix is complete: ten clients,
forty stage results, ten overall statuses, eight of them works directly. The custody gate
resolved by not moving: existing vendor repositories remain authoritative, the portable
copy is derived and digest-verified rather than a second writable source, and no custody
transfer was made. Two things the pilot found are recorded rather than repaired — the
assembled package has no working entrypoint, and two clients did not consume it — because
the pilot ends in an operator decision per client rather than in remediation.

**Original text.** Preserved as written:

> **Author.** Jeff Cox and Codex
>
> **Priority.** P1
>
> **Effort.** One focused design session followed by a separately approved pilot.
>
> **Worth it when.** Before any existing vendor plugin is migrated or generated
> from this repository.
>
> **Status update, 2026-08-21.** The design session is complete and its output is the
> UniFi and portable Fleet Core portability pilot plan. The pilot is `unifi`
> plus a one-module portable Fleet Core slice; the client matrix is all ten installed
> clients as mandatory coverage rather than a pass gate; and the source-custody rule is
> that the Claude repository stays authoritative, is repaired and released first, and is
> then synchronized from by a digest-verified derivation. This item stays queued until the
> pilot itself is executed and its compatibility matrix reaches the operator pause.
>
> **Still open.** The Herdr execution boundary is untouched by this pilot, and the
> custody-transfer question remains deliberately unanswered until the pilot produces
> evidence.
>
> **Original context.** The architecture research recommends `home-lab-ops`,
> `mission-control`, or `unifi` as the first pilot. The work still needs a chosen
> pilot, required client matrix, Herdr boundary, source-custody rule, and semantic
> parity evidence.

**What stayed open.** The two questions the entry named as still open are still open, and
neither was answered by the pilot. The Herdr execution boundary was untouched, and the
custody-transfer question remains deliberately unanswered. Closing this item records that
the pilot ran, not that everything it deferred was settled.

**Refs.** [Pilot plan](../plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md),
[compatibility matrix (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md),
[operator pause decision](DECISIONS.md#pause-the-pilot-at-the-compatibility-matrix-and-take-no-client-specific-remediation),
[pilot decision](DECISIONS.md#choose-unifi-plus-a-portable-fleet-core-slice-as-the-first-portability-pilot),
[architecture brief](../cross-vendor-plugin-architecture-brief.md)

---

## 2026-08-21

### Void parity baseline recorded in error

**Status.** Void. Never a valid decision at any point.

**Original text.** "Parity with code; correct the ported docs downstream." Under this
reading the portable skill and reference documents would have been corrected in this
repository only, the Claude source would have kept its stale documentation, and the
provenance manifest would have carried a per-file `intentional-deviation` status to
legitimize the difference.

**Why it was invalid.** It was not the operator's selection. The controlling client
mis-entered the choice: the operator selected "fix the authoritative source first, then
port," and the downstream-correction option was recorded instead. Nothing downstream of
the mis-entered option was ever approved. Downstream-only documentation correction and
intentional target divergence are both explicitly unapproved.

**Replacement.** The authoritative source is repaired, verified, and released before the
port synchronizes from it. See
[the pilot decision](DECISIONS.md#choose-unifi-plus-a-portable-fleet-core-slice-as-the-first-portability-pilot)
and the [pilot plan](../plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md).

**Preserved because.** The repository's supersession convention requires the original
text to survive rather than be erased, and an audit trail that hides a mis-entry teaches
nothing about how the mis-entry happened.

---


When an item reaches a terminal state, preserve the original entry, its outcome,
the date, and the validating commit, pull request, issue, or evidence link.
