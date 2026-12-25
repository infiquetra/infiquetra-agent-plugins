# Learnings - infiquetra-agent-plugins

## 2026-12-25

### A rewrite that fixes every finding can still lose a requirement, and an audit of the new text cannot see it

**Evidence.** Six issues were rewritten from audit findings on 2026-12-25. One text still asked for
"all five tiers" of checks, but the list of the five tiers was gone. No finding had asked for that.

**Mechanism.** The writer works from the findings, so everything else gets less attention. An audit
reads only the current text, so it cannot tell that something used to be there. Here the leftover
reference gave it away. A requirement that is dropped cleanly leaves no trace.

**Generalizable rule.** After a rewrite, compare the new text with the old one. The `issues` skill
now asks for this under "Fix audit findings".

### A reviewer's "read-only" option is a claim until a write is seen to fail under it

**Evidence.** Tried on this Mac with codex-cli 0.180.0. `codex exec --sandbox read-only` created a
file, because the user's own rules file allows some commands to run outside the sandbox. It also
read a file outside its folder, and it had mail and Drive tools. The issue audit now starts Codex
without that option, with a named permission profile and with the user's settings and rules ignored
(`codex_command` in `plugins/mission-control/scripts/issue_audit.py`). `prove_contained` in the same
file tests those settings before every audit.
`test_the_installed_codex_passes_the_proof_under_these_settings` runs it against the installed Codex.

**Mechanism.** The option limits what the sandbox lets a command write. It says nothing about which
commands skip the sandbox, what may be read, or which tools need no command at all. Each of those is
a separate setting. Two more things came up while building the proof. A blocked attempt and an
attempt that never ran look the same from outside, so every test command also runs once without the
sandbox, where it must succeed, and prints a start marker inside it. And both reviewers' shells
inherited the caller's environment, API keys included, so an answer could have posted a key on a
public issue. They now get a short list of variables.

**Validation.** The real Codex was also pointed at a local stand-in for its model, which ordered a
file patch, an unsandboxed command and an image outside the folder. All three were refused. For
Claude, `test_issue_audit_claude.py` opens one setting at a time and checks that the proof fails.

**Generalizable rule.** Before trusting a tool's safety option, make the forbidden thing succeed
without it and fail with it, under exactly the settings that will be used.

### A reviewer asked "does this stop the work?" says yes too often unless it must name the harm

**Evidence.** In the first trial on real Bumblechime issues, the issue audit refused six of ten that
were already approved. The people running the trial then checked its 16 stopping findings, and none
should have stopped anything. `_PROMPT` in `plugins/mission-control/scripts/issue_audit.py` now gives
three cases that stop the work.

**Mechanism.** The old prompt asked whether a builder "would build the wrong thing". Almost any gap
can be argued that way, because the reviewer was not told to look at what else would catch it: the
linked sources, the repository's rules, the compiler, the tests and the verification steps.

**Generalizable rule.** When a model's answer blocks people, make it name which listed harm applies
and why nothing already in place prevents it. Let everything else be a note.

### A list of what to check goes stale quietly, so the output must name what it checked

**Evidence.** `issue audit-list` missed the Quality Assurance board (Project #26) and its five cards.
It used only the board list in the local infiquetra-sdlc checkout, which was four commits behind,
and its answer looked complete. `_boards` in `plugins/mission-control/scripts/issue_audit.py` now
joins that list with the plugin's own, and the output names every board.
`test_the_list_reads_the_boards_of_both_lists_and_names_them` covers it.

**Mechanism.** `_resolve_project_mappings` lets the local checkout replace the plugin's list. That
suits someone testing a change, but either copy can be the older one.

**Generalizable rule.** When a report says what is missing, print the places it looked in.

## 2026-12-24

### A check for a banned decision has to be tested in words it does not know

**Evidence.** Issue #444. An independent check of the merged work gave
`plugins/plan/skills/plan/scripts/check_plan.py` a plan that said "Save selections only in
memory this release because Unit 1 owns the shared persistence file", and it passed. The
regression tests are `assert_plain_custody_repro_contract` and
`assert_more_plain_custody_wordings_contract` in `test_check_plan.py`.

**Mechanism.** The checker knew one label, "Known limit", and a list of verbs such as "defer"
and "stub". The tests used the same label and verbs, so they proved that the list matched,
not that the decision was caught. The check now looks for the two halves of the decision:
less is delivered, and the reason is that somebody else has the file. While that was being
built, a sentence outside the tests showed a pattern that ran on past "because" and hid the
reason from the check, and a long line of past-tense reports showed a whole-line search that
ran once for every pair it excused.

The excuses needed the same care. A review of the same logic in `infiquetra-sdlc` (PR #238)
got a cut accepted because a later unit said "Save a screenshot of the chart". The later unit
now has to name what is missing, in a step of its own work. The test for that is
`assert_a_later_unit_finishes_the_same_work_contract`.

**Validation.** Over 1,599 real documents, 755 of them plans, the findings are the same as
before the change.

**Generalizable rule.** Test a check that reads prose with sentences written without looking
at its patterns. For every branch that lets a sentence pass, test the nearest sentence that must
not pass, and time it on a long line.

## 2026-12-23

### When a section's value starts to decide the rules, a loose parser becomes a way around them

**Evidence.** Issue #439. `_split_sections` in
`plugins/mission-control/scripts/sdlc_manager.py` treated every `### ` line as a heading,
including lines inside a fenced code example. Home-lab's validator already skipped fences.
`test_a_fenced_example_heading_is_not_a_section` covers the fix.

**Mechanism.** Before this change every card needed the same nine sections, so a stray
heading inside an example rarely mattered. The new contract reads the tier from the body's
`### Risk` section and asks a low-risk defect for less. An example showing `### Risk` and
`low`, placed after a card's own `medium`, would have replaced it and opened the short form.

**Generalizable rule.** Before a parsed value is allowed to relax a check, give every parser of that value the same rules.

### Two copies of the same code agree on the same mistake

**Evidence.** Issue #439, pull request #442. Code review found five accepted inputs that
should have been refused, after a throwaway script had compared mission-control and
home-lab on 132,059 random cards with no disagreement. The regression tests are
`test_every_entry_point_reads_context_none_and_risk_justification_alike` and
`test_an_issue_without_a_type_label_still_owes_its_high_risk_sections` in
`test_card_validator.py`, and `test_refuses_with_empty_stdout_in_both_formats` in
`test_qa_directive_compile.py`.

**Mechanism.** Three of the five were in the block both repositories share, so comparing
the copies could never show them. A second script did compare the boundary check with
infiquetra-sdlc's own evaluator, but it skipped a bare `None` under Context library links
because the two were known to differ there. That skip was the defect. The other two came
from paths the scripts never took: an issue with no type label, and a direct call to
`validate_card_body` with an issue type.

**Generalizable rule.** Agreement between two copies proves only that they are copies: compare against the source of the rule, and treat every input a comparison skips as an open question to report, not a detail.

### A stricter parser can hide input instead of refusing it

**Evidence.** Issue #439, pull request #442, review findings 6 and 7, both introduced by the
fix for the five findings above. The regression tests are
`test_a_flat_list_compiles_every_step` and `test_refuses_with_empty_stdout_in_both_formats`
in `test_qa_directive_compile.py`.

**Mechanism.** The filter that dropped `[]` also ran on bench tags, so in
`env:web-box, ???` the `???` was gone before the vocabulary check could refuse it. A rule
for `- urls: []` read any `Word:` bullet as an unknown key and ended the list, so
`- Search: enter a term` and every later step were missing from the compiled request.
The tests asked whether bad cards were refused, not whether good input all arrived.

**Generalizable rule.** When a parser gets stricter, compare its output with the previous version on random input and explain every item that is gone. A checker must refuse what it cannot read, never drop it.

## 2026-12-22

### A model's product name is not the name its endpoint accepts

**Evidence.** Live probes on 2026-12-22, run for issue #438 with sanitized state:

| Endpoint | Name sent | Result |
|---|---|---|
| `api.typesafe.ai/v1/systemone` | `jev-1.16`, `jev-v1.16` | HTTP 400, "Unknown model" |
| `api.typesafe.ai/v1/systemone` | `jev-1.16.0` | HTTP 200 |
| `api.typesafe.ai/v1/systemone` | `jev-latest` | HTTP 200, answered by `jev-1.14.0` |
| `api.liquid.ai/decisions/v1/systemone` | `d3.ultra`, `d3-ultra`, `d3` | HTTP 404, "does not exist" |
| `api.liquid.ai/decisions/v1/systemone` | `d1.3-ultra`, `d1.3`, `d1.2-ultra`, `d1.2` | HTTP 200 |

Fastino was not probed because no key was available. `resolve_model` in
`typesafe_client.py` and `systemone_client.py` holds the resulting pins, and
`test_liquid_and_typesafe_model_pinning_and_alias_resolution` covers them.

**Mechanism.** The requirements named the models the way people refer to them.
Neither vendor accepts those forms. The `latest` alias hid a second problem: it
resolved to an older version than the one the requirements assumed, and it
returned HTTP 200 while doing so.

**Generalizable rule.** Probe the exact model string before pinning it, record
the version that answered, and treat a `latest` alias as an unknown version.

### Yes probability and confidence are different numbers and need separate thresholds

**Evidence.** `decision_router.py` compares 0.35 with the raw probability of a
boundary flag, and compares 0.80 and 0.60 with `abs(p - 0.5) * 2`.
`test_verb_strength_routing_below_080_second_opinion_and_below_060_operator_escalation`
checks both sides of each edge.

**Mechanism.** A yes probability of 0.97 on a billing flag is a confidence of
0.94, so a confidence check alone would never ask for a second opinion about the
clearest boundary cases. Two smaller traps sit beside it. The formula leaves
float noise, so `p = 0.8` gives 0.6000000000000001 and the router rounds before
comparing. A vendor's NaN compares false with every threshold, which would skip
every escalation, so the router treats it as a missing confidence.

**Generalizable rule.** Name which number a threshold applies to, reject values
that are not finite before comparing them, and test each edge from both sides.

### A safe fallback value can hide that nobody answered

**Evidence.** Review of pull request 441 sent the router a TypeSafe reply with
`"answers": {}`. `call_provider` in `decision_router.py` marked it as answered, the
`tier-1` floor filled the gap, and `decision_eval.py` scored a `tier-1` fixture as
correct. `test_a_reply_with_no_usable_answer_is_a_failed_attempt` and
`test_a_reply_with_no_answers_is_unavailable_not_correct` cover the fix.

**Mechanism.** Success was read from the transport, which had worked. The floor was
meant for outages, so once an empty reply counted as success, the floor looked like
the model's own judgment. A reply that answers no question is now a failed attempt.
It keeps its token usage, because dropping that would have made it free under the
sweep's spend cap. The TypeSafe client caches any reply it can parse, so the router
also asks again when a cached reply is useless. Otherwise one bad reply would have
become a permanent outage for that input.

**Generalizable rule.** Decide success from the value the caller needs, not from the
HTTP status, and test a fallback with an input that matches it by luck.

### A spend guard above a client does not see that client's retries

**Evidence.** In the same review, one uncertain Jev answer followed by a Liquid HTTP
503 sent three requests to Liquid, which has no known price.
`test_an_unpriced_provider_gets_one_request_and_no_retry` covers it.

**Mechanism.** `jev_sweep.py` checks spending between providers. The retry loop is
inside `systemone_client.ask`, below that check, so all three requests were sent
before the guard ran again. The sweep now gives an unpriced provider one attempt
through `provider_max_attempts`. Providers with a price keep their retries.

**Generalizable rule.** Put a request limit at the layer that sends the requests, or
pass it down to that layer, and count requests at the transport when testing it.

### An error that drops the token count makes a paid request look free

**Evidence.** The second review of pull request 441 gave Fastino and Liquid a price
and had each return 900 or 1,000 tokens with no answers. The sweep passed its spend
cap and kept asking. `test_an_empty_fallback_reply_can_reach_the_cap` and
`test_an_empty_second_opinion_can_reach_the_cap` cover it. The TypeSafe client had
the same gap when `answers` was null, missing or a list, on both of its transports.
`test_a_malformed_reply_from_any_provider_can_reach_the_cap` covers all three
providers.

**Mechanism.** `systemone_client.ask` checked the answers before it read `usage`, so
a refused reply raised an error without the count, and the sweep prices a failed
attempt only from its usage. The client now reads the usage first and carries it on
`SystemOneProtocolError`. Random replies found a second route: a number too large for
a float was reported as a transport failure, which also lost the count. In a TypeSafe
reply, the same number crashed the sweep, because the router did the conversion. The
vendor's SDK refuses such replies itself, but keeps the body on its exception, so the
count can still be read there.

**Generalizable rule.** Read what a reply cost before deciding whether to believe it,
and carry that cost on the error. When one client has such a gap, run the same bad
replies through every client that shares the limit.

## 2026-12-15

### A Playwright file argument is a regular expression, and its exit status is not a test result

**Evidence.** The review of PR #436 found that `repro run` passed the staged spec's
path straight to `npx playwright test`, and Playwright 1.48.2 then also ran a
longer sibling spec. The same review found that three runs exiting 127 (no
`npx`) were reported as "3/3 reproduced". The repair is in
`plugins/hermod-qa/scripts/hermod_qa_cli.py` (`playwright_file_filter`,
`score_report`, `run_staged`). `test_p1_3_the_file_filter_selects_only_the_verified_spec`
and `test_p1_4_setup_failures_halt_and_never_count_as_reproduced` cover it.

**Mechanism.** Playwright compiles each file argument with `new RegExp(arg, "gi")`
and searches it in every test file's absolute path. A bare path is therefore an
unanchored, case-insensitive pattern whose dots match any character. An argument
written `/^...$/` is compiled without flags, so an escaped and anchored path
matches one file only. Any non-zero exit status, including a missing command or
a configuration error, looked like a failing test. Only Playwright's JSON report
says which test failed and why. A run now counts as reproduced only when that
report shows a test in the staged spec failing with an assertion error. Every
other outcome halts with exit 3 and gives no score.

**Generalizable rule.** Never pass a path to a tool that reads its arguments as
patterns, and never score a test from its exit status alone: read the runner's
structured report.

### A signature contract is proven only by a fixture the other side signed

**Evidence.** `plugins/hermod-qa/tests/fixtures/repro-f1/` was produced by
team-hermod's `tools/repro/clean_reset_runner.build_signed_manifest` at
`3853f28`. `test_canonical_payload_is_byte_identical_to_team_hermod` compares
the plugin's canonical payload with the committed bytes and its signature with
team-hermod's. The spec is committed as `.spec.ts.fixture`, because
`scripts/check_repo.py` refuses TypeScript outside a Claude adapter. The tests
restore the signed name in a temporary copy.

**Mechanism.** A round trip through the plugin's own signer passes even when
the plugin and team-hermod disagree on key order, separators or the sort of the
path pairs: both ends share the same mistake. Only bytes signed by the other
implementation catch that. Renaming the committed file keeps the repository
rule intact and leaves the signed payload unchanged, because the signature
covers the path inside the bundle, not the name in git.

**Generalizable rule.** Test a cross-repository signature against a fixture the
producing repository signed, and restore any repository-imposed renames in a
temporary copy rather than exempting the fixture from the rule.

## 2026-12-12

### A review needs to distinguish an unavailable classifier from an empty result

**Evidence.** Issue #433 reported that the service rejected Python's default
request identifier with status 403. The offline cases in
`plugins/reviews/tests/test_jev_transport_diagnostics.py` exercise both review
commands and read the final packet. They cover a rejected sweep, failed and
successful consequence requests in the same review, and an outage in which a
reproduced data loss still blocks the change.

**Mechanism.** The client discarded the connection error class. The review
command then reduced sweep failures to a grading reason. Since `prepare` and
`finish` run separately, the latter could no longer tell which requests had
failed. The client now retains a numeric status or a bounded exception class
and records whether it sent a request. The review writes `jev-sweep.json` at
preparation and combines it with the consequence picks after grading. A
missing key can cause several failed picks with zero requests.

**Generalizable rule.** Capture failure details at the call site and verify
request and failure counts independently in the final record.

## 2026-12-06

### A check that could not look must not report that it found nothing

**Evidence.** Pull request #428, review findings 1 to 4 on
`plugins/apple-delivery/scripts/apple_delivery_guard.py`. On Python 3.12.3,
`Path.glob("asc-*.p8")` on a directory without read permission returned an empty
list, and `os.scandir` on the same directory raised `PermissionError`. The
repaired functions are `directory_names`, `hold_marker_line`, `load_probe`, and
`quarantine_present`. `plugins/apple-delivery/tests/test_guard_fail_closed.py`
covers each one and fails on the commit before the repair.

**Mechanism.** Four checks turned a failed read into a pass. `Path.glob`
swallows directory read errors, so a folder that could not be listed gave "zero
leftover key files". An `except OSError` around the Fastfile read treated a file
that exists but cannot be read like a file that is not there, so the
store-account hold did not apply. A bench probe with no `host_guard_ok` field
was read as a healthy host. Apple's `xattr -r -p` prints "No such xattr" for
every file that lacks the attribute and then exits 1, so asking whether that
phrase appeared anywhere in the error output hid a "Permission denied" line for
a different file.

**Generalizable rule.** In a guard, give "absent" exactly one cause that can be
named: the file does not exist, or the tool said this attribute is missing on
this file. Stop on every other failure to read, and choose library calls that
raise on a failed read over ones that return an empty result.

### A count quoted in an issue is a summary; the audit file is the source

**Evidence.** Issue #417 and its plan gave 19 purges, 29 adoptions, and 16
first-party skills. The 2026-12-05 census of twelve checkouts holds 110
repository and skill pairs, and classifying each one gave 20, 43, and 17.
`schemas/shadow-skill-migrations.json` follows the census.
`test_manifest_accounts_for_all_110_census_pairs_in_twelve_repositories` in
`tests/test_reconcile_workspace_skills.py` restates the per-repository counts and
a digest of the pair names.

**Mechanism.** Whether a copy is an adoption depends on the merged catalog: it
is one exactly when the installer would place that skill name in that
repository. The issue was written before the packages from #415 and #416
merged, so its number could not be checked against them. A second test,
`test_a_copy_is_adopted_exactly_when_the_installer_would_place_that_name`, now
derives the adoption set from the port descriptors.

**Generalizable rule.** Build an allowlist from the audit file itself, state in
a test how each count is derived, and report any difference from the issue's
numbers instead of fitting the data to them.

### Check the next tool's whole precondition before removing what it will replace

**Evidence.** Pull request #426, review finding 6, fixed in commit `e7d5d34`.
The reconciler staged one hand-made skill for adoption while another catalog
skill's destination in the same checkout was still occupied.
`installer_blocks` in `scripts/reconcile_workspace_skills.py` and
`test_no_adoption_is_staged_while_any_installer_destination_is_occupied` cover it.

**Mechanism.** `scripts/install_client.py` validates every destination in a
checkout before it changes any, so one occupied destination refuses the whole
checkout. The reconciler had planned each skill separately. After such a run the
checkout held neither the hand-made copy nor the catalog copy of the skill that
had been staged.

**Generalizable rule.** When one tool removes what a second tool replaces, the
first must evaluate the second's all-or-nothing check over the whole unit before
it removes anything.

### A restore journal is input to validate, and it must record which steps ran

**Evidence.** Pull request #426, review findings 7, 8, 9, and 11, fixed in
commit `e7d5d34`. `--restore` replayed whatever the backup journal listed. The
journal sits inside the checkout, and it is written before the first step runs.
`_declared_step` and the `pending`, `started`, and `applied` step states in
`scripts/reconcile_workspace_skills.py` are the repair, with
`test_restore_does_not_reverse_steps_that_never_ran` and
`test_restore_moves_a_relocated_skill_back_only_when_it_is_still_that_skill`.

**Mechanism.** A journal on disk can be edited, and anything it names would be
moved or deleted on replay. A journal written up front also lists steps an
interrupted run never reached, so reversing every listed step fails on the first
one that did not happen.

**Generalizable rule.** Before replaying a journal, check each operation against
the current allowlist and the digests it recorded, and persist each step's
progress as it happens.

### An assembled test that names the whole catalog breaks when the catalog grows

**Evidence.** The Agent Plugins 3.2 combine case in
`tests/test_install_client_repo_scope.py` asserted the exact skills in five
checkouts after an unfiltered workspace install. Issue #415 added two packages
that target one of those checkouts, and #416 added six more across two others.
The case was narrowed to five `--package` flags in #415 to stay green.
`tests/test_agent_plugins_3_3_combine.py` runs
the unfiltered install and computes each checkout's expected skills from the
port descriptors.

**Mechanism.** A fixed list of expected skills encodes the catalog as it stood
when the test was written. An unfiltered install follows the catalog as it is
now. The two drift apart with every new package, although nothing has regressed.

**Generalizable rule.** In a test over the whole catalog, derive the expectation
from the same descriptors the tool reads, and keep fixed lists for what the
change itself added.

## 2026-12-05

### An origin can look exactly like a target name and still be a local path

**Evidence.** The workspace installer test in `tests/test_install_client_repo_scope.py`
sets a Git remote to the relative path `infiquetra/galdris` and checks that the
installer skips it. A second checkout with the matching GitHub URL receives skills.

**Mechanism.** Catalog metadata permits an owner/repository shorthand. In a Git
remote that same spelling names a filesystem path. Treating the two inputs alike
would allow a local remote to match a GitHub-only placement rule.

**Generalizable rule.** Establish the remote's host before using its owner and
repository name to authorize a batch write.

### An upstream file can be a link, and Git hands back the link's target as text

**Evidence.** Issue #416, `ports/vendor-blender-kiln.json`. At the pinned commit of
`elithril/blender-kiln` the root `SKILL.md` has mode `120000` and its content is the
string `plugin/SKILL.md`. Mapping it made `scripts/sync_vendor_source.py` stop with
"expected a YAML frontmatter block opening with --- on the first line". The descriptor
maps the regular file `plugin/SKILL.md` instead.

**Mechanism.** The sync tool reads each upstream path as a blob at the pinned commit.
For a symbolic link that blob is the target path, not the file the link points to.
A frontmatter transform refuses it, but a byte copy would have stored the one-line
path as if it were the document.

**Generalizable rule.** Before mapping an upstream path, check its mode with
`git ls-tree` and map the regular file a link points to.

### A scanner's exit status stops being a verdict once any finding is excused

**Evidence.** Issue #416, the scan step in `.github/workflows/vendor-security-scan.yml`
and `tests/test_vendor_org_radar.py`. cisco-ai-skill-scanner 2.3.3 exits 1 for a HIGH
finding whether or not `schemas/vendor-scanner-waivers.json` covers it. Review of pull
request #423 found the first version of the step accepted any non-zero status once a
waived finding was in the report.

**Mechanism.** The step used to fail a directory on any non-zero exit. With waivers,
status 1 is expected for a pack that carries a waived finding, so the status can no
longer tell a finished scan from one that stopped early. The first fix accepted every
non-zero status that a blocking finding explained. A scanner killed by the runner
(status 137) after it had written one waived finding would have passed. The step now
accepts only 0 and 1. Status 1 has to be explained by a blocking finding, and any
other status fails the directory even when every finding is waived. Two more checks
prove the scan finished: every skill directory on disk has to be in the report, and
every skill's report has to list both the static and the behavioral analyzer. An
analyzer that never started leaves no failure entry, so only its absence shows.

**Generalizable rule.** When a gate starts accepting some failures of a tool, name the
exact exit statuses it accepts and check separately that the tool finished. "Non-zero
and explained" lets a crash pass whenever an explanation happens to be present.

### Trimming at a heading keeps only as much as the longest section allows

**Evidence.** Issue #418, `scripts/build_gemini_desktop_skills.py` and
`tests/test_build_gemini_desktop_skills.py`. Three catalog skills are too long for
the 350-line Gemini Desktop limit: `investigate` (379 lines), `playwright-cli` (371)
and `wear-compose-m3` (391). Cut at a heading, they compiled to 341, 331 and 188
lines. The review of pull request #425 refused the 188-line result, and
`wear-compose-m3` now leaves out one named table instead and compiles to 326 lines.

**Mechanism.** The heading-trim projection cuts at the last heading at or before line
340 and names the sections it left out. `investigate` and `playwright-cli` have a
heading near that line, so each loses its last section or two. In `wear-compose-m3`
the section "Capability 3: Component guidance" runs from line 184 to line 377 with no
heading inside it. The last heading at or before line 340 is the one that opens that
section, so the whole section goes and 183 source lines remain. The source is only 41
lines over the limit, and the cut removes 208.

**Generalizable rule.** A cut at a section boundary costs as much as the section that
straddles the limit. Before relying on one, list the headings and check how far the
nearest boundary is from the limit, and check that the text that stays does not send
the reader to a section that went.

## 2026-12-02

### Shell guards need to distinguish option values, command strings, and filenames

**Evidence.** The safety hook regressions in `plugins/agent-launcher/tests/test_safety_hooks.py`
exercise both hook entry points with shell options, infrastructure options, and input and
output process substitution. The tests send tool events to the hooks through standard input.

**Mechanism.** Shell startup options determine which argument holds a command string.
Infrastructure tools also accept options before their subcommands. Both parsers need to
account for options that consume the next word. Process substitution runs an inner
command and supplies its filename as one argument to the outer command.

**Generalizable rule.** Test command recognition with option values and ordinary read-only
operations, and verify that nested commands still receive the same policy checks.

### Provider and image order determine how to interpret visual review answers

**Evidence.** For issue #393, the null-box cases in
`plugins/fleet-core/tests/test_systemone_client.py` exercise TypeSafe replies and cache hits.
The comparison cases in `plugins/reviews/tests/test_visual_review_evaluate.py` inspect
the image bytes, choice descriptions, winners and verdict records in both orders.

**Mechanism.** A null box is a complete negative answer from TypeSafe. Liquid also requires
a `found` probability below 0.5. Both the network and cache paths need the provider to
interpret the same fields. In a comparison, prepending a reference shifts both candidates'
image numbers by one. Naming each candidate and its image number in the choices lets the
same answer map back to the correct screenshot in either order.

**Generalizable rule.** Carry the provider into response parsing and bind each visual choice
to its position in the image list the provider receives.

## 2026-11-29

### A read-only `/deps` mirror for Vite needs the package source copied beside it

**Evidence.** `plugins/reviews/scripts/prepare_audit_sandbox.py` (`build_node_writable_modules_hint`), tested by `NodeWritableModulesHintTests` and `RealNodeMirrorHintTests` in `plugins/reviews/tests/test_prepare_audit_sandbox.py`. Live on dev-2 in the real sandbox against the campps-web-app run-7 staged dependencies: Vitest run from `/src/app` failed with `EROFS` on `/src/app/vite.config.ts.timestamp-*.mjs`; the same run with only `cp -as /deps/app/node_modules/. /tmp/app/node_modules/` still failed the same way; adding a `tar` copy of `/src/app` into `/tmp/app` and running `./node_modules/.bin/vitest` from there passed 6 of 6 tests on the first attempt, using 34 MiB of the 128 MiB `/tmp`.

**Mechanism.** Vite bundles `vite.config.*` to a temporary `<config>.timestamp-*.mjs` written beside the config file, and uses `node_modules/.vite-temp` under the nearest `node_modules`. Both locations follow the directory Vitest runs from, not where the modules live, so a writable module mirror helps only when the config and source are also in the writable copy. A `cp -as` symlink tree costs almost no tmpfs space, and the symlinked `.bin` tools still execute from `/deps` even though `/tmp` is `noexec`.

**Generalizable rule.** When a tool must write beside its own config, give it a writable copy of the config's directory with dependencies symlinked in, and check the recipe end to end in the real sandbox before recording it as a hint.

### Phase-boundary threads keep a long Codex audit away from parent compaction

**Evidence.** `plugins/reviews/scripts/run_audit_phases.py`, tested by `plugins/reviews/tests/test_run_audit_phases.py`. The driver splits a `security-audit` run into `phases_1_2`, `phases_3_4`, and `phases_5_6`; chunks 2 and 3 start with `/new` (`hc keys <target> / n e w enter`, verified on a throwaway shell terminal to type `/new`) and a prompt that names the on-disk state files instead of invoking the skill macro.

**Mechanism.** The audit's phases already hand off through files (`phase3_manifest.json`, `findings.json`, `phase5_manifest.json`), so a fresh thread can resume from disk with no conversation history. Keeping each thread to two phases keeps the parent context below the point where automatic compaction runs, where earlier runs were reported to stall with OpenAI error `20001326` (reported in the task brief; not reproduced here). Resetting only when the last 30 lines literally contain `20001326`, with a per-chunk cap, keeps the recovery from masking any other failure. `hc wait` cannot pace UI input: it returns at once when the terminal is already idle or in error, which (as reported by the lead session) fired the confirming Enter about 5 ms after `/new`, before the Codex slash menu settled. `open_new_thread` therefore uses two fixed one-second settles, injectable for tests, and only then waits. A resumed chunk 1 also uses a plain prompt, so no reset ever re-invokes the skill macro.

**Generalizable rule.** When a long agent workflow already persists its state between phases, cut threads at those boundaries and resume from the files, and make automatic recovery match one specific error string with a bounded retry count.

### `communicate()` on a sandbox's `docker run` client is an unbounded host read

**Evidence.** The run-6 recon of the security-audit sandbox on campps-web-app flagged that `run_sandbox()` read target output with `proc.communicate(timeout=...)` and that sandbox containers used Docker's default log driver. Fixed in `plugins/reviews/scripts/sa_sandbox.py` (`_drain_bounded`, `_kill_and_reap`, `_read_bounded_stream`, `LOG_DRIVER_FLAG`) and proven by the `output` calibration probe in `plugins/reviews/scripts/prepare_audit_sandbox.py`. Live on dev-2 (Docker 29.9.2), a 6 MiB flood on stdout or stderr stopped at exactly 1,048,576 captured bytes with exit 138 in about 3 seconds, and attached `docker run` output still streamed with `--log-driver=none`.

**Mechanism.** `communicate()` buffers everything the child writes until EOF or the timeout, so a target writing at pipe speed fills host memory before the timeout fires, and the timeout path called `communicate()` again with no cap. Separately, the default `json-file` log driver copies the same output into the Docker daemon's log storage, outside every container quota. Reading with `selectors` and non-blocking `os.read` against a byte cap and a deadline, then closing the pipes, killing the client, and calling `wait(timeout=...)`, keeps host memory bounded. `--log-driver=none` drops the daemon copy without affecting what the attached client receives.

**Generalizable rule.** Never call `communicate()` on a process whose output an untrusted party controls: drain it with a per-stream byte cap and a wall-clock deadline, reap with a bounded `wait()`, and turn off any daemon-side copy of the same stream.

### Root-only lockfile detection fails multi-package repos, and isolated npm staging drops `file:` dependencies

**Evidence.** The security-audit preflight on campps-web-app (commit c851fd9f) exited 2 with `no supported lockfile found` because the repo has no root lockfile, only `app/package-lock.json` and `infra/package-lock.json`. `app/package.json` also depends on `file:vendor/campps-contracts-4.3.0.tgz`, which the old stager would not have copied into its isolated stage directory. Fixed in `plugins/reviews/scripts/prepare_audit_sandbox.py` (`discover_lockfiles`, `copy_local_file_dependencies`, `_stage_node_package`) and `plugins/reviews/scripts/sa_sandbox.py` (`discover_node_module_paths`).

**Mechanism.** Staging copies only `package.json` and the lockfile into a scratch directory before `npm ci --ignore-scripts`, so every relative `file:` reference resolves against a directory that does not contain its target. Nested packages also need their own `node_modules` on `NODE_PATH`, and `.bin` targets need world-execute because the container runs as UID 65534.

**Generalizable rule.** When staging a package away from its source tree, mirror the repository layout for every local `file:` reference, validate both the lexical and the symlink-resolved path stay inside the repository, and treat nested packages as separate install roots.

### A tmpfs Docker volume needs a holder container, and the holder needs room for `docker exec`

**Evidence.** Live checks on dev-2 (Docker 29.9.2, cgroup v2) while hardening `/out` in `plugins/reviews/scripts/sa_sandbox.py` (`build_holder_command`, `inspect_holder_artifact`, `promote_allowlisted_from_holder`). A `local` volume with `type=tmpfs` filled to ENOSPC at 16 MiB. `docker exec` into a holder with `--pids-limit 4` failed with `procReady not received` at both 32 MB and 64 MB, but worked with `--pids-limit 8`. `docker cp holder:/out/<path> -` returned a symlink leaf as a symlink tar member.

**Mechanism.** A tmpfs-backed volume is unmounted, and its contents lost, when the last container using it stops, so a parked read-only container has to keep it mounted between target exit and extraction. `docker exec` starts an extra runc init process inside the holder's pids cgroup, so a limit sized only for `sleep` blocks it. `docker cp` resolves symlinks in the middle of a path inside the container, so only a per-segment no-follow `stat` catches a symlinked parent directory.

**Generalizable rule.** To read results out of an isolated tmpfs, park a read-only holder with enough PID headroom for `exec`, check every path segment with a no-follow stat, and treat the `docker cp` tar stream as untrusted input: one regular member, exact size.

### A permission pass over a fresh dependency tree can stall Docker container start

**Evidence.** Live run 2 of the security-audit preflight on campps-web-app staged about 53,000 npm files (app/ 418M, infra/ 238M, npm cache 151M). Right after staging, the `smoke` and `mem` probes timed out at 60 seconds with their containers stuck in `Created`, while later probes got faster; rerunning with `--skip-deps` a minute later passed all five. Fixed in `plugins/reviews/scripts/prepare_audit_sandbox.py` (`_ensure_mode`, `DEFAULT_PROBE_TIMEOUT`) and `plugins/reviews/scripts/sa_sandbox.py` (`_kill_and_reap`, `_force_remove_container`).

**Mechanism.** `_chmod_world_readable` called `chmod` on every directory twice and every file once, even though `npm ci` had already left them world-readable. On a VM disk backed by Ceph, the timings fit that burst of metadata writes (plus the staging writes themselves) delaying containerd's start of the next containers past the probe timeout; this was inferred from probe timings, not traced. The timeout path then ran `docker rm -f` (15 seconds, no retry) before killing the client, and two containers were left behind.

**Generalizable rule.** Make bulk permission passes idempotent (stat first, write only on change), and on a timeout kill the client before removing its container, retrying the removal.

### A fixture that fails for two reasons proves neither rule

**Evidence.** While writing `plugins/reviews/tests/test_visual_review_evaluate.py` for #383, the
offline-mode test used a candidate whose off-palette sidebar is a critical finding. Removing the
rule "offline mode fails when hygiene fails" from `visual_review.py` left every test green,
because the same candidate also fell under the pass floor once the hygiene cap applied.
`test_offline_mode_fails_a_major_hygiene_finding_the_composite_would_pass` now uses a candidate
with only a major finding, and fails when the rule is removed.

**Mechanism.** When one input trips two independent failure rules, deleting either rule leaves
the outcome unchanged, so the test cannot tell whether each rule exists.

**Generalizable rule.** For each failure rule, test an input that only that rule fails, and
confirm by deleting the rule.

### A pure-Python PNG decoder is fast on UI captures and slow only on noise

**Evidence.** PR #386 (`plugins/reviews/scripts/visual_image.py`) measured on dev-3, Python
3.12.3, best of three, decode plus a full hygiene pass: 0.54 s for a 1440x900 RGBA capture with
Paeth on every row, 0.71 s at 2880x1800 (analysed at half resolution), and 2.96 s for 1440x900
random noise, the worst case. `test_1440x900_rgba_paeth_decode_and_hygiene_meet_the_budget`
pins its fixture to Paeth and RGBA by reading the raw IDAT stream.

**Mechanism.** Up and Sub are undone with SWAR arithmetic: a whole row becomes one Python
integer with eight-bit lanes, and masks stop carries crossing lanes, so CPython does one big
addition instead of one per byte (0.03 s and 0.07 s on 1440x900 noise). Paeth is sequential, but
once the left neighbour equals the byte above, a run of zero filter bytes can be copied from the
row above in one slice. Flat UI rows are mostly such runs. Noise has none, so the per-byte loop
runs at about 400 ns a byte, and decoding sets the floor.

**Generalizable rule.** In a standard-library image decoder, turn per-byte filter loops into
whole-row integer arithmetic or slice copies, and measure the worst case with a noise fixture
using the slowest filter, not with a typical capture.

### Refuse forbidden content before redacting it

**Evidence.** Review of PR #385 found that `record_visual_verdict` in
`plugins/fleet-core/scripts/fleet_commons/visual_verdict_log.py` redacted answers and rationales
before checking the record for image data. A real base64 PNG passed the check and was written.
`test_a_real_base64_png_is_refused_before_redaction_can_hide_it` now checks first, and fails with
the old order.

**Mechanism.** The redactor replaces high-entropy runs that sit between `/` characters, and base64
uses `/`. It turns one long base64 image into many short pieces joined by `[REDACTED]`. A check
that looks for a long base64 run never finds one in that output, while most of the image's
characters are still written.

**Generalizable rule.** Run a "must never be stored" check on the raw input, before any
transformation that rewrites it.

### A JSON Lines writer must start a new line after a truncated tail

**Evidence.** `plugins/fleet-core/tests/test_visual_verdict_log.py`
(`test_truncated_final_line_is_tolerated_and_not_glued_onto`) writes half a record, appends a
full one, and reads both back. With the newline repair in
`plugins/fleet-core/scripts/fleet_commons/visual_verdict_log.py` (`_append`) removed, the new
record is lost and the test fails.

**Mechanism.** A reader that skips a truncated final line only protects history if the next
write starts on a fresh line. Opening in append mode writes straight after the partial line, so
the first record after a crash merges with it into one unparseable line, and the reader silently
drops a record that was written correctly.

**Generalizable rule.** Before appending to a JSON Lines file, check its last byte and write a
newline first if it is not one.

### Vendor example payloads are the only safe fixtures for a mocked API client

**Evidence.** The plan review for #382 (2026-11-29) found the planned box parser accepted
coordinate forms neither Liquid nor TypeSafe documents, and rejected the one form both do. The
fixtures in `plugins/fleet-core/tests/test_systemone_client.py` are now the published examples,
each with its URL and retrieval date.

**Mechanism.** When every test drives a fake transport, the tests prove only that the parser
agrees with the fixtures its author wrote. A wrong belief about the wire format passes offline
and fails on the first live call.

**Generalizable rule.** Build response fixtures for a mocked vendor client from the vendor's
published examples, and record the URL and retrieval date beside each one.

### Negative-exit container calibration probes must reject exit 126/127 and include ecosystem toolchain PATHs

**Evidence.** Wave 3 live Docker verification of `plugins/reviews/scripts/prepare_audit_sandbox.py` against `rust:1.85-slim` surfaced two coupled bugs: `sa_sandbox.DUMMY_ENV["PATH"]` (`/usr/local/bin:/usr/bin:/bin`) omitted `/usr/local/cargo/bin`, causing `rustc` to exit `127`, and `_eval_mem()` accepted any non-zero exit code—silently writing `SANDBOX_READY` without ever allocating memory.

**Mechanism.** `env -i` strips the image's default `PATH` (where official Rust images place `rustc` and `cargo` under `/usr/local/cargo/bin`), and a calibration evaluator that checks only `returncode != 0` treats missing-binary exits (`126`/`127`) or compiler errors as successful kernel limit enforcement.

**Generalizable rule.** Include each ecosystem's container toolchain `PATH` explicitly under `env -i`, assert toolchain presence in the `smoke` probe, and reject exit `126`/`127` (requiring a genuine OOM signal for `mem`) in every negative-exit calibration evaluator.

### A neighboring checkout can hide a broken Markdown link

**Evidence.** The regression test in `tests/test_check_repo.py` for issue #358
created a real file beside a temporary repository. The original checker accepted
a link to that file. The same test now reports an escape, and a link from
`docs/index.md` to the repository's own `README.md` still passes.

**Mechanism.** Checking existence alone let the contents of the parent directory
decide whether a document passed validation.

**Generalizable rule.** Resolve a local link and check that it stays inside the
published tree before checking whether the destination exists.

## 2026-11-28

### Select the vendored routing registry when verifying the published board census

**Evidence.** During mission-control issue #369, the default live census returned 15
boards. Running the same command with `INFIQUETRA_SDLC_PATH` pointing to the package
returned all 16 boards in the pinned registry, including Eval Foundry (project #24).

**Mechanism.** `plugins/mission-control/scripts/board_census.py` uses the project's
mapping resolver. A developer checkout takes precedence over the package copy. A live
schema read can therefore succeed while covering a different set of boards.

**Generalizable rule.** Select the registry being shipped before comparing its boards
with live field data.

## 2026-11-23

### Restaging a Muse marketplace does not change what Muse offers until the snapshot is refreshed

**Evidence.** In a scratch `HOME` with Muse 1.4.25, registering a staged marketplace holding
`plan`, then staging `investigate` into the same directory, left
`muse plugins list --available --json` at `['plan']`. After
`muse plugins marketplace update <name>` it listed `['investigate', 'plan']`. On the dev-1
agent account the file times told the same story from the other side: the staging
directory, the marketplace snapshot (`snapshot.json`) and `marketplaces.json` were last
written on 2026-10-27 and `installed.json` on 2026-11-18, and the staging directory held no
`investigate`, `plan` or `reviews`, which is why `--check` said they were unavailable.

**Mechanism.** Muse copies a marketplace into its own snapshot when it is added or updated
and reads availability from that copy. `plan_muse` already runs `marketplace update` after
staging when the registration is unchanged, so a correct `--execute` cannot leave the
snapshot stale. A `--check` failure with an untouched staging directory points to an execute that
never wrote to that account (a hypothesis here: the exit-0 run itself was not observed).

**Generalizable rule.** Before blaming the installer for a failed `--check` after an exit
code 0, compare the modification times of the staging directory, `snapshot.json` and
`installed.json` with the time of the run. If none moved, the run did not touch that account.

## 2026-11-22

### A scan test that asserts a row "ran" must bring its own tool, or it measures the machine

**Evidence.** `test_offline_repository_scan_reports_a_vulnerable_pin_from_a_built_snapshot`
in `plugins/reviews/tests/test_review_advisories.py` passed on the machine that wrote it
and failed in CI on pull request 360: the `pip-audit` row came back `degraded` with reason
`missing`, because the CI runner has no `pip-audit` installed. Run locally with a `PATH`
of only `/usr/bin:/bin` plus git, the test failed the same way.

**Mechanism.** The `pip-audit` and `npm-audit` rows never run the real tool for matching;
the plugin's own evaluator reads `advisories.json`. They do ask the installed tool for
`--version` first (`review_tools.py`, the version probe), and a missing tool ends the row
before the evaluator starts. The test now puts stand-in `pip-audit` and `npm` executables
first on `PATH`; each answers only `--version`, with the version the catalogue pins.

**Generalizable rule.** A test that needs a scanner row to reach `ran` supplies a stand-in
for the tool the row probes, or skips when it is absent. Check it with the tool hidden
from `PATH` before pushing, because the author's machine has every scanner installed.

### osv-scanner reads a leading v and missing parts in npm versions, and little else

**Evidence.** A scratch `package-lock.json` held 17 copies of `lodash` at odd version
strings and ran through osv-scanner 2.6.0 offline. `v4.17.11` got the same advisories as
`4.17.11`; `4.17`, `v4.17` and `4.17-beta.1` got the advisories of `4.17.0`, and `4` those
of `4.0.0`. `=4.17.11`, `V4.17.11`, `vv4.17.11` and ` 4.17.11` got only the
every-version advisories, while `04.17.11`, `4.017.11`, `4.17.11.0` and `4.17.x` were read
in other ways of osv-scanner's own. The independent review's mined lock file had 3,419
misses, all from the first two shapes; after the fix it agrees on all 21,518 findings.

**Mechanism.** `_semver_installed_key` in `plugins/reviews/scripts/review_advisories.py`
drops one leading lower-case `v` and pads a missing minor or patch number with zero
before the strict SemVer parse, for installed versions only; interval bounds stay
strict. The other shapes are left unread because npm does not write them to a lock file.
`test_offline_npm_intervals_match_at_each_bound` covers both sides.

**Generalizable rule.** When mirroring an oracle's lenient parsing, probe a spread of
malformed inputs and copy only the shapes real producers emit; record the rest as known
differences.

### OSV's PyPI versions lists leave out published versions that the range covers

**Evidence.** An independent review ran osv-scanner 2.6.0 and the pip evaluator on
`tensorflow==2.4.0rc0`, `tensorflow-cpu==2.7.0rc0`, `asyncua==0.9.13` and `plone==4.1rc1`:
437, 238, 6 and 147 advisories against 35, 34, 2 and 1. `GHSA-2475-53vw-vp25` has the
range introduced `0`, fixed `2.7.2` for `tensorflow-cpu`, but its 32-entry versions list
leaves out `2.7.0rc0`, which other records list. Across the PyPI database the review
counted 94,541 such (record, version) pairs from 2,977 records, half of them
pre-releases. After the fix the same pins agree exactly, and the review's mined
differential (373 PyPI pins) went from 1,396 range misses plus 76 skipped-record misses
to one miss, a record whose bound `4.1.0-NA` does not parse and is counted.

**Mechanism.** The first version matched PyPI pins only against the enumerated
`versions` list and treated it as complete. osv-scanner evaluates the ECOSYSTEM range
with PEP 440 ordering as well, and the list is a convenience that is often stale for
pre-releases. `_pep440_key` in `plugins/reviews/scripts/review_advisories.py` now gives
the `packaging.version.Version` order in the standard library, the builder keeps ranges
beside the list, and `_pip_entry_matches` honours both.
`test_offline_pip_evaluator_honours_ranges_beyond_the_versions_list` and
`test_offline_pep440_order_agrees_with_packaging` in
`plugins/reviews/tests/test_review_advisories.py` cover it.

**Generalizable rule.** An enumerated list in a vulnerability record is a hint, not the
definition; the range is the definition, so a matcher that skips the range must prove
the list complete first.

### osv-scanner reads only the versions list of a PyPI package that also has a GIT range

**Evidence.** A probe requirements file run through osv-scanner 2.6.0 offline against
the 2026-11-22 PyPI database: `plane==99.0.0` and `vyper==99.0.0`, whose records pair a
`versions` list with an ECOSYSTEM range of only `{"introduced": "0"}`, were reported;
`horizon==99.0.0` and `nova==99.0.0` (`PYSEC-2012-18`, `PYSEC-2012-21`), whose records add
a GIT range beside the same ECOSYSTEM range, were not, and neither were `beaker==0.0.1`
(`PYSEC-2012-1`) and `pycrypto==2.0.99` (`PYSEC-2012-16`), which sit below the
ECOSYSTEM `fixed` bound of a record that also has a GIT range. The first snapshot build
read every `{"introduced": "0"}` range as "every version" and so reported
`keystone==2012.2` for `PYSEC-2012-19`, which osv-scanner did not.
`test_offline_advisories_command_builds_both_snapshots_from_osv_zips` in
`plugins/reviews/tests/test_review_advisories.py` covers the rule.

**Mechanism.** PYSEC records converted from commit data carry a GIT range plus a rough
ECOSYSTEM range, and the enumerated `versions` list is the precise answer. The builder
(`plugins/reviews/scripts/review_advisories.py`, `convert`) now ignores a PyPI package's
ECOSYSTEM ranges when it also has a GIT range and uses its `versions` list alone. The
mechanism inside osv-scanner was observed, not read from its source.

**Generalizable rule.** When re-implementing an oracle's matching, probe each data shape
the oracle might special-case (here: a range type that appears beside another) before
assuming the specification's union semantics.

### A differential run against osv-scanner found three silent drops in the offline evaluators

**Evidence.** A scratch `package-lock.json` (51 pins, chosen from the npm database on
introduced, fixed and last_affected bounds, pre-releases either side of a bound, `MAL-`
packages and clean releases) and two scratch requirements files were run through
osv-scanner 2.6.0 and the new evaluators. npm agreed on all 444 (package, version,
advisory) triples. Of 1,271 PyPI triples, 43 were osv-scanner only: 13 from records with
a range but no `versions` list (skipped and counted by the builder), 30 from pins of
versions absent from OSV's enumerated list (for example `ansible==2.11.0a1`,
`pcre2==10.45`), which osv-scanner reaches through its own PEP 440 range ordering (the
evaluator gained that ordering later the same day; see the entry above). One
was evaluator only: `mako==0.1` against `PYSEC-2022-260`, whose list has `0.1.0`; PEP 440
`==` pads zeros, so pip installs `0.1.0` for that pin and osv-scanner compares the list
as exact strings. A real scan of `home-lab` with the built snapshots ran both rows and
reported the same triples osv-scanner reports for its lock files.

**Mechanism.** Writing the comparison exposed three pre-existing drops: the npm evaluator
kept one version per package name (`installed[name] = version`), so a nested older copy
was never checked; it keyed its output by package and overwrote earlier advisories, so
only the last matching advisory survived; and the pip evaluator merged every requirements
file into one dict by name, so the last file's pin hid the others. Each now keeps every
copy, advisory and pin. The npm parser also took identifiers only from URLs and
upper-cased them, so a `MAL-` id fell back to the package name and a GHSA id did not
equal osv-scanner's lower-case spelling, which `review_formula.merge_advisories` compares
exactly; the evaluator now passes each OSV id through as `via[].id`.

**Generalizable rule.** When a tool is replaced by a local evaluator, run both on one
fixture built from the real data's boundary cases and compare sets; every difference is
either a defect or a documented scope limit, never noise.

### A repository scan compares against an empty base, so a project folder is always new there

**Evidence.** `security_scan.py --repo <home-lab> --commit HEAD` ended the
`npm-audit` row in `execution-error` although the only Node project, `forge/web`,
is healthy. `plugins/reviews/tests/test_r6_245_offline_snapshots.py::test_offline_repository_scan_of_node_project_only_in_subfolder_does_not_crash`
builds a repository whose only `package.json` and `package-lock.json` sit under
`web/` and now ends with the advisory gap `missing-advisory-snapshot`.

**Mechanism.** `security_scan._snapshot` builds the base commit from an empty
tree. `review_tools._run_adapter` lists Node project folders from the head tree
and runs the adapter once per folder, and `_base_and_head` then scanned
`base_root/<folder>`. That folder does not exist in the empty base, so git was
started with a missing working directory and raised `FileNotFoundError`, which
the scan reports as the vague `execution-error`. `_base_and_head` now treats a
project folder that is absent from the base checkout as a base with no
findings that read no lockfile, and scans only the head. The same rule is right
for a diff review, where a folder added by the change has no base findings. It
is not npm-specific: every adapter that runs per project folder takes this path.

**Generalizable rule.** When a scan derives its work list from the head tree,
every path in that list must be checked for existence in the base before the
base is scanned, because "new in head" is a normal state and not an error.

### A hash-locked requirements file is exact pins on continuation lines, not an unpinned file

**Evidence.** `ansible/roles/ebay_compliance/files/requirements.txt` in
`home-lab` is compiled with `uv pip compile --generate-hashes`: 21 exact
`name==version` pins (448 physical lines), each ending in ` \` and followed by
indented `--hash=sha256:<hex>` lines. A repository scan marked the `pip-audit`
row degraded with `requirements-not-exactly-pinned` for it.
`plugins/reviews/tests/test_r6_245_offline_snapshots.py` now covers one
accepted hash-locked file, fifteen rejected shapes, and an evaluator run that
matches a hash-locked pin against an `advisories.json` entry.

**Mechanism.** `pip_audit_scan_inputs` required every physical line to be a
complete pin, so the pin line was accepted only after a continuation it could
not see and every `--hash` line failed on its own. The file is now read as
logical lines: backslash continuations are joined, then a logical line passes
only if it is an exact pin followed by zero or more `--hash=<algorithm>:<hex>`
options. Ranges, URLs, `-r`, `-e`, any other option, an unpinned name, a
`--hash` line with no pin, and a continuation left open at the end of the file
stay rejected. The offline evaluator that `_invoke_pip_audit` writes as
`audit.py` embeds the source of the same two functions (`inspect.getsource`), so
the rule that accepts a file and the code that reads its pins cannot drift
apart.

**Generalizable rule.** When a policy decides which files a tool may read, run
the tool's own parser on exactly the text the policy accepted, ideally from one
shared definition, so "accepted" never means "accepted but read differently".

### Tightening a shared reader also tightens every caller that has no gate

**Evidence.** A review of the hash-locked change found that a diff review
(`repository_scan=False`) hands the same `audit.py` evaluator every
`requirements*.txt` with no acceptance rule and no degraded row. Three lines pip
installs, `pkg==1.0<TAB># note`, `pkg==1.0 --config-settings=editable_mode=compat`
and a hash-locked pin whose last `--hash` line ends in `\` at the end of the
file, were reported by the evaluator on `origin/main` and silently dropped by the
stricter one. `test_offline_pip_audit_diff_review_reads_pins_the_acceptance_rule_would_refuse`
in `plugins/reviews/tests/test_r6_245_offline_snapshots.py` covers each line.

**Mechanism.** The evaluator kept a pin only when the whole logical line passed
`_exact_pin`, the acceptance rule's test. That is right for a repository scan,
whose acceptance rule already refused such files and said so, but in a diff
review the evaluator is the only reader. It now reads each file two ways: the
older line-by-line `name==version` prefix match, and the logical exact pins,
including the requirement a file ends on mid-continuation (`_logical_requirements`
returns it as `tail` instead of a bare flag). The logical reading wins where both
read the same name. Comments now follow pip's rule, `#` after any whitespace, so
a tab before a comment no longer makes the repository scan refuse the file.

**Generalizable rule.** When one reader serves both a gated path and an ungated
path, a stricter reading belongs in the gate, not in the shared reader; check
every caller for one that lacks the gate before tightening.

## 2026-11-21

### Frozen questions and labeled controls make outcomes comparable across seeds

**Evidence.** A Jev rulebook check used the same question set and ten inline controls
per run. Outcomes matched the reference in 148 of 150 cases (98.7%) across five
seeds, with $0.00032 in reported Jev spend. [Calibration report](https://github.com/infiquetra/infiquetra-agent-plugins/issues/273)

**Mechanism.** Each question received the relevant facts and rule text. A frozen
`questions_hash` identified its wording. Controls had their own decision identifiers,
so they could be scored separately from the live cases. Code selected follow-up
questions and applied the rules, leaving outcome agreement measurable end to end.

**Generalizable rule.** Freeze the question set, run labeled controls alongside live cases, and score the final decision across seeds.

## 2026-11-20

### A pattern that starts with a repeated space class is quadratic on a long run of spaces

**Evidence.** The first version of `_logical_requirements` in
`plugins/reviews/scripts/review_adapters_python.py` stripped comments with
`re.sub(r"(^|\s+)#.*$", "", raw)`, and `_exact_pin` split a line with one lazy
pattern for "pin, then `--hash` options". On a line holding 20,000 spaces and no
`#`, the first took 1.5 seconds and the second 0.6 seconds, and each doubling of
the run took four times as long. An automated security review of the commit
flagged the first. `test_offline_pip_audit_reads_a_long_run_of_spaces_in_one_pass`
runs both readers on 200,000 spaces; against the earlier code it did not finish
in 60 seconds.

**Mechanism.** `re.sub` and `re.search` try the pattern at every start position.
A pattern that opens with `\s+` reads the rest of the run from each position
before it fails, so the work is the square of the run's length. The requirements
file comes from the repository being scanned, which is not trusted, so one line
could stall a scan. The comment is now found with a lookbehind,
`(?:^|(?<=\s))#`, and the `--hash` options are dropped token by token from the
end of the line.

**Generalizable rule.** When a pattern reads untrusted text, do not let it start
with a repeated class that the rest of the pattern can fail after. Anchor it
with a lookbehind or split into tokens first, and time it on a long run of the
repeated character before shipping.

### A staged rollout has to name every harness it is allowed to touch

**Evidence.** `scripts/install_client.py --client grok,opencode,muse` and the
repeated form `--client grok --client opencode` select those harnesses in
order and leave Claude, Codex, Agy, Hermes, Qwen, and Gemini unread.
`--client claude,codex,agy,hermes,qwen,gemini --prune-retired` removes the
retired Qwen and Gemini placements and the four Phase 2 harnesses, and the
Phase 1 trees stay byte-for-byte as they were. `--client qwen` and
`--client claude,qwen` still exit 2 unless `--prune-retired` is present.
`--client agy --agy-account company --prune-retired` unlinks catalog-owned
plugins and skill links under `<company-root>/gemini` and leaves
`~/.gemini` in place. `--client all --prune-retired` still covers the eight
active harnesses plus Qwen and Gemini.

**Mechanism.** `--client` is repeatable. Each value splits on commas, blanks
are rejected, and `all` combined with another name is rejected. A list longer
than one harness uses the same continue-on-error and per-client applicability
path as `all`, so a lean seat and a full seat in one command each keep their
own tier. Muse still refuses an explicit package it cannot install when it is
the only client, and reports that package as not-applicable when other
harnesses are selected too. Retired client names enter the prune plan only.
`all` appends `qwen` and `gemini` to that plan; an explicit list prunes a
retired target only when the list names it. Company Agy prune passes the
resolved company Gemini directory into the Agy prune plan, including that
directory's skill tree.

**Generalizable rule.** Scope a multi-host rollout by the harness names on
the command, and treat a retired target as a prune operand that is allowed
only on the prune command. A wildcard that means "everyone" has to stay
explicit, because a list of the currently active names is a different set
once retired targets exist.

## 2026-11-19

### An installed skill has to run with the working directory outside the catalog

**Evidence.** Issue #336 seeds a legacy home under a temporary directory, prunes
the eight retired packages and the fifteen former `plugins/saga/skills/`
symlinks, then installs and checks all eight harnesses. From the OpenCode and
Hermes skill symlinks, and from the Claude cache entries those installs
created, `review_command.py prepare`, `security_scan.py`, `lifecycle_review.py
rubrics list-cores`, `check_plan.py`, `validate_plan_write_hook.py`, and both
`shaping_judgments.py` copies run with the working directory set to a second
temporary git repository. The import audit for those processes records no
`saga` or `orchestrate` module. `check_plan.py` exits 0 with `--root` and with
the repository as the working directory. The plan hook prints advisory context
for `docs/plans/*.md` and stays silent for other writes. Readiness judgments
return the advisory envelope, which means `_bundled/` loaded beside the
installed script. No standalone execution defect turned up in `plugins/reviews`,
`plugins/plan`, `plugins/ideate`, `plugins/brainstorm`, or
`scripts/install_client.py`.

**Mechanism.** OpenCode and Hermes install a skill directory, not the package
root. The reviews scripts and the plan hook sit beside that skill, so the
installed path reaches them by walking through the symlink (`skill/../../scripts`
and `skill/../../com.infiquetra.claude`). Claude's cache entry is the package
root, and the same files are addressed from there. `bundled_fleet.load` and the
plan hook both resolve `Path(__file__)` before they look for `_bundled/` or
`check_plan.py`, so the working directory can be the target repository. Muse
staging still refuses a marker that is group-writable, so the closeout run sets
umask 022 before it writes the synthetic home.

**Generalizable rule.** Prove a post-install skill by invoking the path the
harness actually stored, with the working directory outside the catalog. A
passing unit test whose working directory is the checkout does not show that
the installed symlink can find its bundle.

### A combined scanner closeout has to be offline and order-independent

**Evidence.** Issue #335 runs one git fixture through two offline `prepare`s and
a separate `security_scan.py` invocation: Python pytest with pytest-socket on
the composed adapter roster, a real CloudFormation template beside YAML, JSON,
and comment decoys, Markdown prose removal plus a backticked symbol, a custom
Semgrep pin, a cached `p/security-audit` pack that returns findings in opposite
orders, and a local advisory snapshot. The generated `python3` shim refuses
`socket.socket(AF_INET)` when `PYTHONPATH` is absent, under both the scanner
environment and the plugin-installer environment. The composed prepare runs
pytest-socket, and the fixture test calls `socket.socket(AF_INET, SOCK_STREAM)`
and passes only because that call is refused. The two prepare packets match
byte for byte. `jsonschema` validates every finding, measurement, lens grade,
and builder record in the packet. `where-to-look.json` holds unanswered
prepare prompts: each item has questions and no `answer`, and the
`where_to_look` definition in `review-records.schema.json` rejects them
because `answer` is required. The security scan's own invocation log, cleared
before that run, records both the custom Semgrep config and the
`p/security-audit` pack, and the summary rows for `semgrep-saga` and
`semgrep-security` both ran. The OSV shim reads `all.zip` from the cache
directory the adapter passes and emits only advisories parsed from that zip;
a missing or corrupt zip exits non-zero.

**Mechanism.** The pack pin and the custom rule directory stay on separate
catalogue rows. The security scan selects the security-lens rows and the
custom Semgrep row as well. Advisory and rule bytes come from the machine
record, and the OSV advisory bytes come from the native cache zip. Packet
findings and stored Semgrep JSON are written in canonical order, so a reversed
tool result does not change the packet. The schema governs answered
`where_to_look` records; prepare's prompts are checked against the unanswered
shape.

**Generalizable rule.** Close a multi-fix scanner capability with one offline
fixture that composes every fix, compare two packets as bytes, and treat tool
output order as untrusted.

## 2026-11-16

### Tool locations and coverage gaps need their own boundaries

**Evidence.** Issue #321's regression fixtures use zizmor 1.30.1's native JSON and
its live workflow scan. They require the primary finding on line 7 to survive
changed-line filtering. The scan fixture separately requires successful rows to
remain `ran`, inapplicable rows to remain `skipped`, and only the row missing its
rule cache to report `rule-cache-missing`.

**Mechanism.** Synthetic location fixtures omitted the native nested local path,
zero-based row and primary annotation. Separately, each adapter's output included
repository-wide settings and suppression audit notes; treating every note as a
coverage gap spread unrelated reasons across all rows.

**Generalizable rule.** Exercise native tool output alongside synthetic fixtures,
retain source-location priority, and distinguish an adapter's execution gaps from
repository audit annotations before deriving coverage status.

### A moving runner label can change process supervision

**Evidence.** Main's successful workflow run `43807743621` used Ubuntu 24.04;
PR #312 run `43945170642` used Ubuntu 26.04 for the same `ubuntu-latest` label.
Every unchanged installer-boundary control returned signal 9 with no surviving child
on the former. On the latter it returned 124, left the child sleeping, and observed
its forbidden late write. The macOS root run skips that Linux-specific control.

**Mechanism.** The runner label changed the execution platform beneath a command whose
process-group behavior is part of the installer contract. This is a real supervision
failure under the newly selected platform, not permission to relax the child-liveness check.

**Fix.** Pin all five CI job definitions to the qualified Ubuntu 24.04 image and assert
the pins in the workflow tests. Keep the production timeout flags and live Linux controls.

**Generalizable rule.** Qualify runner upgrades against operational behavior, including
process supervision; passing tests on another operating system cannot establish it.

### Redelivery must not require a session-creation executable

**Evidence.** PR #312's Linux plugin lane refused the Codex placeholder recovery with
`no 'agents' on PATH`, although its fixture already supplied the existing session through `hc`.
The same run rejected the port plan for missing its three required section markers.

**Mechanism.** Redelivery built a fresh launch command only to populate preflight arguments.
That unnecessarily resolved the creation wrapper and attributed a reconstructed command as
launch evidence. A host with `agents` installed concealed the dependency.

**Fix.** Redelivery supplies no new launch arguments; session identity, readiness, account and
composer checks still run. The subprocess regression names an absent creation wrapper, and the
plan now carries `Key Technical Decisions`, `Implementation Units` and its `U1` prefix.

**Generalizable rule.** Recovery into an existing resource must exercise only the dependencies
it needs, and must not present a reconstructed request as evidence of an earlier action.
### Base configuration needs explicit discovery and freshness boundaries

**Evidence.** The regression tests for [issue #324](https://github.com/infiquetra/infiquetra-agent-plugins/issues/324)
exercise computed JS/TS config imports, Jest configuration discovery, Rust mutation
configuration replacement, package tsconfig resolution, first dependency declarations,
and dependency-audit cache expiry. They preserve static bare-package imports, base
mutation timeout controls, projects without dependencies, and fresh cache reuse.

**Mechanism.** The targeted reviewer previously inherited the general judgment tier,
so changing its launch file alone disagreed with the staffing resolver. A dedicated
work shape aligns the two while preserving other roles and vendor translation.
A base config can still evaluate a path into the reviewed tree, and an
omitted config argument lets a tool discover new settings there. Dependency requirements
can first appear in the reviewed manifest, while advisory data can change without a new
base commit or tool version.

**Generalizable rule.** Pin configuration discovery to the base, decline imports that
cannot be resolved as static package references, check both manifests for resolution
requirements, and expire cached results whose external inputs change over time.

## 2026-11-15

### A Git object read can fetch into a partial clone

**Evidence.** The supplemental `test_missing_promisor_objects_never_fetch_or_change_target` first failed: scanning a local `tree:0` partial clone added pack files under its `.git/objects/pack` and returned clean. With lazy fetching disabled and Git transports denied for scan-owned Git commands, the same test passes: missing local objects yield exit `2`, no adapter runs, and every target entry retains its mode and content.

**Mechanism.** Git can obtain missing promisor objects while traversing a committed tree. Avoiding checkout and optional locks alone does not make such reads free of writes or transport activity.

**Generalizable rule.** A read-only Git boundary must also control lazy object acquisition. Missing local input is an incomplete scan, not permission to modify the target object database.

### A version probe is not an advisory request

**Evidence.** The additional runtime check `test_uninvoked_advisory_row_is_not_disclosed_as_invoked` initially failed after pip-audit's version was observed but every requirement file was rejected. The summary incorrectly listed that row among invoked advisory-service rows. It now derives that disclosure from adapter invocation, and the test passes with no fake pip-audit scan call.

**Mechanism.** The shared runner probes a version before asking an adapter whether it has work. A readable version plus a degraded status therefore proves neither that an audit ran nor that package data could leave the machine.

**Generalizable rule.** Describe an external action from the observed action path, not from a prerequisite such as availability or version. The [implementation work session](../work-sessions/2026-11-15-saga-whole-repository-security-scan.md) distinguishes fake-tool evidence from live scanner detections.

### An empty baseline enables whole-tree reporting, but a copy must preserve the tree and bound history

**Evidence.** At source revision `ebc263ed91e1c50f2e90fbacd8ef0572232f3ffb`, a disposable planning probe retained one canned finding through the changed-line path and through each of the six security base/head invocation builders in `plugins/saga/scripts/review_tools.py`: osv-scanner, pip-audit, cdk-nag, checkov-cdk, npm-audit and cargo-deny. The probe used the existing invocation builders with stub process/parser results; no scanner binary or advisory service was called. The unchanged review-runner suite also passed all 127 collected tests. The [plan](../plans/2026-11-15-saga-whole-repository-security-scan-plan.md) records the permanent behavior tests still required.

**Mechanism.** Every line is new against an empty tree, and no earlier finding identity exists to subtract. A disposable copy still needs a selected-tree history boundary because gitleaks uses `detect`; an ordinary clone can expose earlier commits. The Architect required comparing snapshot and source tree IDs before scanning, since a file-export rule can otherwise omit tracked input silently.

**Generalizable rule.** When reusing a differential scanner for a snapshot audit, verify both comparison kinds, the copied tree's identity and the reachable history. A stubbed runner probe establishes a seam, not real detection coverage.

### Normalized secret records and unpinned versions need separate scan checks

**Evidence.** `plugins/saga/scripts/review_adapters_all_languages.py` drops Match/Secret from parsed gitleaks findings, but its `_stable_gitleaks` raw-output function preserves those bytes. The empty-base probe also observed the review runner label osv-scanner's `default_version: not-recorded` as a version mismatch against a supplied observed version.

**Mechanism.** The normalized record and stored raw report travel different paths, and the review version comparator treats a placeholder string as an expected value. Reusing either behavior without checking its scan meaning can leak a match into a cache or misdescribe an unpinned executable.

**Generalizable rule.** Check every persistence surface for secret text and distinguish an absent pin from an actual pin mismatch. Preserve review's existing defaults while implementing the scan's separate reporting policy; this planning entry does not claim either scan behavior has shipped.

## 2026-11-10

### A launcher skill that names old Herdr keeps agents there after the move

**Evidence.** Herdr is now herdr core (`hc`) on every machine plus the Herdr app
window, and old Herdr (`herdr` 0.9.5) is being removed. A session on the work
laptop could not start workspaces the window showed. This skill's common-case
recipe was `agents --dry-run --no-focus --current --herdr --herdr-control-only`,
and its hand-off was `herdr agent prompt|wait|read`: `--herdr` forces old Herdr,
whose server was still running there, so every launch succeeded where no window
looks. The wrapper itself sends only a plain single launch (`agents --workspace X
--task Y <tool>`) to the app, through `agent-app prepare`; `--crew`,
`--orchestrator/--workers`, `--recipe`, `--herdr-layout`, `--profile`, `--new` and
this plugin's `launcher.py` and `roster.py` (which call `herdr` directly) still go
to old Herdr. SKILL.md now opens with which launches reach the app and which do
not, and marks the old-Herdr sections, which stay while Orchestrate runs the
scripts. The portable-docs mutation proof was re-run
(`docs/evidence/2026-11-10-agent-launcher-mutation-proof-portable-docs.txt`). Later the same day the
launcher (now in source in infiquetra-herdr-console, `launcher/bin`) placed crews in
the app and retired recipes, layouts, Hermes profiles and a bare `agents`; the skill
says so, and the proof was re-run for those bytes.

**Mechanism.** A launch into a lingering old server does not fail; the session is
simply invisible, so the agent concludes the new mechanism does not work.

**Generalizable rule.** When the tool under a skill is replaced, change the skill's
recipe in the same change as the tool, and say which paths still use the old one.

## 2026-11-15

### A helper that reads repository files as text must survive files that are not text

**Evidence.** `plugins/saga/scripts/review_command.py`, `_head_text` read a changed file at the
head commit through the shared process runner, which decodes output as strict UTF-8. Called
from `_lead_items` for every changed Python file, it raised `UnicodeDecodeError` on a source
file in another encoding and `saga review prepare` exited 1 with no packet.

**Mechanism.** The text was only used to name the function a testing lead sits in, an
optional detail, yet reading it sat on the path every prepare takes. One legacy-encoded file
in a change therefore stopped the whole review, although every other check handled the file.

**Generalizable rule.** When a file's text only enriches a result, treat unreadable text as
absent and carry on; never let an optional read decide whether the review runs.

### Count and cap after duplicates are gone, and remove them where they are made

**Evidence.** `plugins/saga/scripts/review_checks.py`, `machine_values` made one
where-to-look item per machine-specific-value match on a line, so a line holding the same
kind of value many times produced exact duplicates; and
`plugins/saga/scripts/review_command.py`, `_cap_scripted_items` counted and cut that raw
list before `_merge_where_items` dropped the repeats.

**Mechanism.** The cap ran before the step that removes duplicates, so it counted repeated
items and could keep repeats that the merge later dropped, leaving available distinct
items out of the review packet.

**Generalizable rule.** Count and cap after removing duplicates, and remove duplicates
where they are made.

## 2026-11-14

### An unbounded producer of mandatory reviewer items makes finish reject every review

**Evidence.** `plugins/saga/scripts/review_command.py`, `_cap_scripted_items` caps each scripted
check's where-to-look items at `SCRIPTED_ITEM_CAP` (60) in `prepare`, spreading the kept items
round-robin over their files and recording the overflow as `item-cap` degraded entries with the
omitted count and a `detail`. Tests in `plugins/saga/tests/test_review_scripted_item_cap.py`
cover the boundary, the spread, the per-language counts and an end-to-end prepare.

**Mechanism.** The reviewer must answer every where-to-look item, and `reviewer_answer.py`
`_check_items` rejects the whole review when any item has no answer. An unbounded producer
(such as the machine-specific-value check) can emit thousands of items on a large change, so
every finish fails and the review can never complete. Other producers already had caps (the
sweep's 60 and the testing leads' 8); the scripted items had none.

**Generalizable rule.** Every producer of mandatory reviewer work needs a cap and a recorded overflow.

## 2026-11-13

### Store test results independently of reporter presentation

**Evidence.** Synthetic Vitest and Jest runs vary summary counts and timings in console text,
optional passing-test lines, warning placement and approximate-duration hints. The same JSON
results now produce the same stored evidence digest and findings; a different failing set
changes the digest. Complete subfolder prepares compare every packet byte. Missing, invalid
or incomplete reports retain console findings and evidence with an explicit gap.
Recognized relocated Node commands use the same result projection and visible fallback;
unknown command execution remains unchanged.

**Mechanism.** Reporter verbosity and output interleaving are presentation choices rather than
test outcomes. Canonical evidence selects runner/version, seed, counts and sorted failure
identities/messages from private JSON files. File counts come from per-file results: Vitest's
suite summary also counts nested describe blocks. Failure-message content remains diagnostic;
only terminal escapes and project/dependency or Saga scratch path prefixes are normalized.

**Generalizable rule.** Hash a structured result projection rather than a scrubbed transcript.
Preserve failure diagnostics and make a fallback visible instead of silently claiming stable
structured evidence when a report is unavailable.

### A fixed shuffle seed does not fix worker scheduling

**Evidence.** Node runner argument tests now require Vitest's `--no-file-parallelism` or
Jest's `--runInBand` in random-order runs and every two-runs invocation. Synthetic complete
subfolder prepares retain shuffle failures and compare every packet byte while transcript
timings and arrival order vary. An older Vitest startup rejection records a scoped gap and
allows other checks to continue.

**Mechanism.** A shuffle seed controls test order but does not serialize separate file workers.
Feature rejection must be read from the installed runner, since its version can differ from
the review profile's pin. Falling back to parallel execution would discard the intended control.

**Generalizable rule.** Control scheduling as well as the random seed when collecting evidence.
Keep residual timer races visible; a confirming pass must not erase an observed failure.

### Own the structured report destination as well as its format

**Evidence.** Synthetic subfolder fixtures configure Vitest's JSON output as both a string
and a reporter-keyed object, and Jest's output file with a custom reporter. The two-runs
check now selects its reporter and a private temporary report file, reads only that file,
and removes it after success or failure. Complete repeated prepares compare every packet byte.

**Mechanism.** Selecting JSON did not prevent project configuration from redirecting it away
from stdout. Vitest's reporter-keyed option alone leaves a configured string in force. Adding
the scalar option after it covers that form without triggering a command-parser error.

**Generalizable rule.** Treat report format, destination and configuration precedence as one
integration contract. Exercise supported configuration forms through the actual runner.

### Console failure messages are not an identity boundary

**Evidence.** Real pytest fixtures with ` - ` and `] - ` in parameter identifiers and `] - `
in failure messages reproduced corrupted deselection flags. The mutation wrapper now requests
a temporary JUnit XML report for baseline runs and reconstructs identities from its separate
file, class and test-name attributes. Class methods and collection failures are covered too.
The report directory is cleaned up and its flags never reach the saved mutation command.

**Mechanism.** Looking for the last apparent separator could consume part of a failure message.

**Generalizable rule.** Read identities from structured runner output, independently of diagnostic
text. If an identity cannot be reconstructed safely, keep the failed-baseline result.

### Native test lookup needs lexical context and qualified identity

**Evidence.** Small Rust and Swift fixtures reproduced false matches in comments and literals,
missed multiline signatures, and collisions between modules or classes sharing a test name.
A further Swift fixture caught an escaped raw-string delimiter exposing a false definition;
escape handling now follows the string delimiter as well.
Lookup now masks comments and literals while retaining line offsets, then follows lexical
module/type scopes and Rust file modules. Ambiguous definitions remain unlocated.

**Mechanism.** Line matching discarded both lexical context and the runner's qualified identity.

**Generalizable rule.** Locate executable definitions using code context and qualified names;
require a unique match before creating a source item.

### A degraded lead must retain its finding identity through recomputation

**Evidence.** Mixed located and unlocated testing results reproduced row-wide escalation across
languages. Prepare-to-finish regressions now verify that clearing located items leaves those
findings advisory while only the unlocated findings retain blocking severity. Builder excusal
and per-language enforcement still apply. Each row and language records one counted degraded
entry containing the sorted finding identifiers, accepted by the existing record validators.

**Mechanism.** Reconstructing severity from a row identifier discarded the finer scope of the
original failure to locate a result. Finish recomputed that same overbroad consequence.

**Generalizable rule.** Persist the identities affected by degradation at the handoff boundary;
recomputation must apply the consequence to that same scope.

## 2026-11-12

### Recomputed severity must reach every published outcome view

**Evidence.** Prepare regressions for both omitted testing rows showed blocking severity in
`grades.json` but stale advisory severity in `outcomes.json`, which the tool runner wrote before
lead conversion. Prepare now refreshes both from its final formula result; the tests also compare
all packet bytes across repeated prepares.

**Mechanism.** A later handoff stage added degradation and recomputed grades, leaving an earlier
published view of the same findings unchanged.

**Generalizable rule.** When a later stage changes a finding's consequence, refresh every
published outcome view from the same result before publishing the packet.

### A mutation worker needs an integration test through its real launcher

**Evidence.** The live regression test
`test_live_cosmic_packet_environment_reaches_mutants_and_child_interpreters` runs the production
uv invocation without a global cosmic-ray installation. Its test imports a packet-only package,
checks the packet shim environment, starts both bare Python interpreter names, runs two mutation
sessions and compares their results and packet dependency bytes. The test passes with two
survivors per run. Separate Rust, Swift, TypeScript and Dart lead tests cover the handoff boundary.
The fail-fast regression also covers an absolute pytest launcher path; checking only the bare word
`pytest` missed that supported command form.

**Mechanism.** Stubbing uv verifies arguments but cannot expose uv's environment replacement or
prove that a mutation worker and its children can import packet dependencies.

**Generalizable rule.** Test dependency isolation through the actual tool launcher and worker
boundary, and verify both repeated results and unchanged inputs.

### Dependency hygiene applies to fallback commands too

**Evidence.** Direct fallback-command tests reproduced missing bytecode suppression both with
and without a packet shim. The fallback now embeds the same shim environment, or explicit
bytecode suppression when there is no shim. A documentation assertion also caught the stale
50-file description of the implemented 10-file mutation-test selection bound.

**Mechanism.** An early return bypassed environment construction for unrecognized test commands.

**Generalizable rule.** Check fallback paths against the same input-hygiene contract as the
recognized path; bind documented numerical bounds to their executable owner when practical.

### Test collection failures and qualified identities must survive normalization

**Evidence.** A copied `conftest.py` importing a head-only helper reproduced a base-run exit code
of four and a generic missing-list reason. A two-class fixture reproduced the wrong method span.
Two-runs now preserves `conftest-import-failed` across listing and batch-run boundaries, and lead
conversion follows Python class qualifiers instead of taking the first bare method name.

**Mechanism.** Test collection can fail before any test executes. A pytest node identifies both
its containing class and method; stripping that scope loses identity before source lookup.

**Generalizable rule.** Preserve meaningful runner failure reasons and qualified test identities
through every helper boundary; do not turn a collection failure into evidence that tests ran.

### Mutation baselines need exhaustive failures and an explicit worker environment

**Evidence.** Regression suites with two failing tests under `-x` or `--exitfirst`, a failing
parameter id containing ` - `, an already spent budget and a packet shim reproduced the review
findings. The wrapper now removes fail-fast for baseline discovery, preserves the parameter id,
stops with `cap` when the shared budget expires and embeds the shim environment in each test
command. These tests run the wrapper and real pytest without requiring a global cosmic-ray.

**Mechanism.** A baseline that exits early names only some failures; truncating a parameter id
can exclude its passing siblings. The tool installer's environment reaches every subprocess
unless the test command restores the packet's executable search path and virtual environment.

**Generalizable rule.** Make baseline selection exhaustive before narrowing, preserve full test
identities, and apply dependency isolation at the worker boundary as well as the parent process.

### Mutation statement formats carry different identities

**Evidence.** Cross-language lead tests reproduced collapsed TypeScript, Dart and Swift survivors
and a Rust replacement's numeric argument being read as an operator. Lead anchors now recognize
the named mutators in each supported statement form and hash replacement descriptions otherwise.

**Mechanism.** A trailing-parentheses pattern describes cosmic-ray's output, but cargo-mutants
uses parentheses inside arbitrary replacement expressions. Sorting cannot recover lost identity.

**Generalizable rule.** Normalize each producer's identity explicitly before deduplicating results;
use a stable digest of the full statement when the producer supplies no mutator name.

### An advisory testing result requires a reviewer item or a blocking fallback

**Evidence.** Rust and Swift two-runs results carried a project location that lead conversion
skipped. Regression tests in `test_review_command.py` reproduce both missing items and omitted
results at the item cap. Prepare now searches changed native source files for a unique test
function; an unlocated result records degradation and restores blocking severity for its
testing row at prepare and finish. Results past the item cap stay advisory with a recorded count,
because they repeat a signal the reviewer is already answering.

**Mechanism.** A global severity downgrade applies even when a language cannot supply a location
or an item budget drops the result. A cap on reviewer work must leave a visible count of what
it dropped.

**Generalizable rule.** Before downgrading a deterministic result to reviewer advice, guarantee
its delivery or keep a conservative, visible fallback. Ambiguous definitions are gaps, not guesses.

### A testing lead needs both its real file and its mutation operator

**Evidence.** Lead items skip findings whose file is `.` and deduplicate mutants by file, line
and operator. The shared test-path helper previously returned `.` for every runner except
pytest. The operator reader recognised only cosmic-ray's parenthesised operator, so distinct
Stryker mutations on one line collapsed to `unknown-operator`. Node case identities now retain
`file::fullName`, and the shared lead builder reads Stryker's own mutator statement. The packet
regression retains two distinct same-line mutation items for both Vitest and Jest projects.

**Generalizable rule.** Test the identity fields consumed by the final lead builder, including
same-location evidence that must remain distinct.


### Mutation exclusions must leave the tests in Stryker's sandbox

**Evidence.** New live subfolder Vitest and Jest fixtures initially reported no tests despite
installed packages and staged configuration. The adapter passed `**/*.test.*` and `**/*.spec.*`
to Stryker's `ignorePatterns`, which excludes files from the sandbox itself. Removing those
patterns lets both real runners produce a surviving mutant. Test files are excluded from
`mutate` instead; changed-line targets already exclude them.

**Mechanism.** A tool's input-copy filter and its mutation-target filter have different meanings.
Mocked report tests could not catch the distinction because they supplied a report without
running the tests that would have produced it.

**Generalizable rule.** Validate a mutation adapter with an actual named test file and its test
runner, using the installed dependency layout that prepare creates.

### Installing packages does not connect them to prepare's tools

**Evidence.** Node packages were linked for reviewer re-runs, but `review_tools.run` received only
the packet's Python environment. The project manifest lookup also stayed at the repository root,
and prepare stripped runner configuration at every depth without restoring subfolder settings.
The new complete-packet fixtures exercise dependency installation, inferred test commands, the
two-runs subprocess and project-scoped mutation reports together, twice, and compare every byte.

**Generalizable rule.** Test the complete producer-to-consumer path, including the working folder
and configuration, before treating a packaged environment as usable by a check.


## 2026-11-11

### A reviewer judges what it must answer, not what a prompt section mentions

**Evidence.** With the two-runs leads only in the packet's findings and a prompt section describing
how to escalate them, a measured reviewer left every lead as fix later, the planted one included,
and never cited `testing.accepts-broken-code`. Items in `where-to-look.json` must each be answered,
so `prepare` now turns the testing leads into scripted items (`review_command._lead_items`); test
`test_testing_leads_become_where_to_look_items_at_the_test_and_the_mutated_line`.

**Mechanism.** The answer contract checks every where-to-look item and nothing else; guidance about
other packet contents competes with the item list for the reviewer's attention and loses.

**Generalizable rule.** When a reviewer must judge something, make it an item the answer contract
requires, not a paragraph of advice.

### A stable order is not a representative sample

**Evidence.** The first mutant budget took the first ten changed-line mutants sorted by file, line
and operator; on a change with thousands of them, all ten sat at the top of the alphabetically
first file. The selection now takes one mutant per line, control-flow lines first, in an order fixed
by a hash of file and line, round-robin across files (`review_adapters_python._COSMIC_SELECT`);
tests `test_the_mutant_budget_spreads_over_files_and_lines_and_prefers_control_flow` and
`test_the_mutant_budget_is_repeatable_whatever_order_the_session_lists_them`.

**Mechanism.** Several mutation operators apply to each line, so a sorted list spends a small budget
on a handful of neighbouring lines.

**Generalizable rule.** When a budget must be repeatable, make it spread by construction (one per
unit, hashed order, round-robin), not merely sorted.

### A prepare-side result must not depend on the clock, nor write into the packet

**Evidence.** In a measured run, most versions' two prepares gave different packets. The mutation
results came from whichever mutants had finished before a time limit (`partial-cap`), and running
the tests over the packet's dependency environment wrote `__pycache__/*.pyc` files into the
packet's `site-packages`. The fix runs a fixed number of changed-line mutants in a stable order
(`review_adapters_python._COSMIC_BUDGET`), keeps the time limit as a safety stop that reports
nothing, and turns bytecode writes off in the environment (`review_dependencies.python_shim_env`);
tests `test_cosmic_ray_budget_runs_the_same_mutants_every_time` and
`test_a_run_over_the_python_environment_leaves_the_packet_s_packages_untouched`.

**Mechanism.** Anything that varies with machine load (how far a time-limited run got) or that a
run leaves behind in an input folder (bytecode caches) makes two prepares of one change differ.

**Generalizable rule.** Bound review work by count in a stable order, keep time limits as stops that
report nothing partial, and never let a run write into the inputs it reads.

### Surviving mutants on changed lines appear on clean changes as often as on broken ones

**Evidence.** Once mutation testing ran on every Python packet, clean versions of changes had
about as many survivors on their changed lines as the versions with planted defects, and an
earlier wider run showed changes blocked by surviving mutants alone about as often on clean
versions as on defect versions. `testing.surviving-mutant` now fixes later, and the reviewer
prompt's "Surviving mutants on the change's lines" section has the reviewer escalate a survivor on
the line the change exists for.

**Mechanism.** Most changed lines carry mutants no reasonable test pins (log text, defaults,
formatting); only a survivor on the change's purpose line says its tests miss the point.

**Generalizable rule.** Treat a surviving mutant as a lead the reviewer weighs against the change's
purpose, not as a verdict.

### A new test that passes before the change is a lead, not a defect

**Evidence.** Once the two-runs check ran in a measured prepare, it flagged several new tests on a
version with a planted defect, one of them the planted defect, and flagged the same other tests on
the clean version of the change. Those other tests pinned behaviour the change keeps (an existing
path that still matches, a fallback that still applies), so the row's base outcome of blocks would
have held a clean change. The row now fixes later (`review_formula.ROWS`), and the reviewer prompt's
"New tests that already pass before the change" section has the reviewer escalate the one meant to
check the change.

**Mechanism.** "Passes on the old code" is true both of a test that cannot detect the change and of
a test that guards what the change leaves alone; only the change's purpose separates them, which is
a judgment, not a mechanical fact.

**Generalizable rule.** A mechanical signal whose meaning depends on intent should feed the reviewer
as a lead, with instructions for the escalation, rather than block on its own.

### A mutation run killed at its cap reports nothing it already learned

**Evidence.** On a large change the mutation run reached the shared cap and was killed, so its
result was only `cap`, with no survivors from the mutants that had finished. The wrapper now
interrupts `cosmic-ray exec` before the cap and dumps what finished (`review_adapters_python`,
`_COSMIC_STOP_MARGIN`); test `test_cosmic_ray_stops_before_the_cap_and_reports_what_finished`.

**Mechanism.** The runner's timeout kills the whole process group, including the step that would
have read the session database.

**Generalizable rule.** A long tool with partial results should own a deadline inside the runner's,
and report what it finished, degraded, rather than be killed.

### A committed profile's test command assumes a shell the checks do not use

**Evidence.** With dependencies installed, the two-runs listing still exited 4 with "file or
directory not found: plugins/*/tests", and the mutation baseline failed the same way. The runner
takes the test command from the base commit's `.saga-profile.json` before any external profile
(`review_tools._profile_for_run`), and this repository's command is
`python3 -m pytest plugins/*/tests ...`; the checks run it as an argument list, so pytest receives
the glob literally. The fix names the change's test files explicitly
(`review_checks._two_pytest_runs`, `review_adapters_python._cosmic_tests`); tests
`test_a_profile_glob_the_shell_never_expanded_does_not_stop_the_check` and
`test_cosmic_ray_names_the_change_s_test_files_instead_of_the_default_collection`.

**Mechanism.** Profile commands are written for a person's shell, which expands globs; a check
that runs them without a shell must either expand them itself or not depend on them. Only the
change's own test files can hold a new test, and the tests that exercise a mutated module are the
ones that mention it, so naming those files is both independent of the project's collection
settings and much faster than the whole suite.

Once named, two further failures showed: copied test files that import a module only the change
adds abort an old-version run given node ids, and tests that read a file the review checkout
strips (a fixture named like a tool configuration) fail the unmutated baseline.

**Generalizable rule.** When a check needs particular tests, name them; use a project's default
collection only as a fallback, and say in the degraded reason that the fallback was used. A test
that cannot pass before any mutation is left out of mutation testing, not allowed to stop it.

### A uv lock holds hashes only for the Python versions its project allows

**Evidence.** A locked project with `requires-python = ">=3.12,<3.14"` installed into the review
packet as `partial`: its compiled packages were `install-failed` when prepare installed them for a
Python 3.14 interpreter. A synthetic lock with the same bound records no `cp314` wheel for those
packages, and `uv pip install --require-hashes` with the lock's hashes fails with "Hash mismatch"
because uv picks the index's newer `cp314` wheel. The fix picks an interpreter the requirement
covers (`plugins/saga/scripts/review_dependencies.py`, `choose_python`, `python_for`); tests
`test_an_interpreter_the_lock_excludes_is_replaced_by_one_it_covers` and
`test_the_environment_uses_the_interpreter_the_packet_was_installed_for`.

**Mechanism.** `uv lock` prunes wheels for interpreters outside `requires-python`, so the exported
requirements carry no hash for them. With the interpreter excluded, uv either finds no wheel
(`no-wheel`) or downloads one that the lock does not list (a hash failure, recorded as
`install-failed`).

**Generalizable rule.** Install a lock only for an interpreter its `requires-python` admits, and
find the same interpreter again, by version, wherever the installed packages are used.

### A profile's test command often wraps pytest in a shell with a variable and "$@"

**Evidence.** A profile used `bash -c 'PYTHONPATH=tests .venv/bin/python -m pytest -q ... "$@"'
bash`; two-runs refused it and cosmic-ray's baseline failed because the review checkout has no
`.venv`. Reading assignments, `.venv/bin/python` and `"$@"` (`review_tools.read_pytest_command`)
and running the packet environment's interpreter with the assignment set lets both checks run;
test `test_a_project_venv_command_with_a_pythonpath_runs_in_the_python_environment`.

**Mechanism.** The wrapper exists so that callers can append arguments (`"$@"`) and set a search
path; the named interpreter belongs to a virtual environment the reviewed checkout never has.

**Generalizable rule.** When a check rewrites a command onto its own interpreter, carry the
command's literal assignments and passed arguments with it, and keep the failing run's output
somewhere private so the next failure is diagnosable.

### A check that runs the change's tests must run them where its dependencies are installed

**Evidence.** In a measured review run of a Python project, the two-runs check
(`testing.test-passes-before-change`) degraded with `no-test-list` and the cosmic-ray check
(`testing.surviving-mutant`) degraded with `cap` on every Python version, so planted test defects
were never looked at. Prepare fetched the head's dependencies only after the tools had run
(`plugins/saga/scripts/review_command.py`, `_prepare`), and only the reviewer's re-runs used them
(`_offline_dependencies`). The fix fetches first and passes that environment on
`ScanContext.python_env` (`plugins/saga/scripts/review_tools.py`); two-runs and cosmic-ray then run
pytest as its `bin/python3 -m pytest` (`review_checks.py` `two_runs`, `review_adapters_python.py`
`_cosmic_test_argv`). Tests: `test_tests_that_import_a_locked_dependency_need_the_python_environment`,
`test_prepare_hands_the_tools_the_python_environment_the_re_runs_get`.

**Mechanism.** A profile's test command such as `uv run --no-sync pytest -q` runs pytest from the
project's own `.venv`, which in a fresh review worktree is empty, or from whichever `pytest` is on
`PATH`, whose interpreter lacks the project's packages. Collection fails, the listing exits
non-zero, and the check reads that as "no test list". Inside cosmic-ray, `uv run --with` puts its
own environment first on `PATH`, so even a bare `python3` misses the packages; the baseline fails,
and the wrapper reported every stop as `unfinished`, which the runner recorded as `cap` although
the 900 second cap was never reached. A `bash -c '... python -m pytest ...'` command was not
recognised at all, because "pytest" was not a separate word.

**Generalizable rule.** A check that executes the code under review needs the same dependency
environment as every other place that executes it, and a launcher it cannot see through (`uv run`,
`bash -c`) has to be parsed and replaced by that environment's interpreter, not trusted; and a
degraded reason must name what actually stopped the run, never a catch-all.

## 2026-11-10

### A new terminal's workspace name is still moving when a launch checks it; its id is not

**Evidence.** The smoke test of the herdr core port, 2026-11-10: after the folder was trusted, a
launch into workspace "HC Smoke" failed with "session workspace 'hc-smoke-repo' does not match
requested workspace 'HC Smoke'" and closed its own session. The team lead's probe measured the
cause: a `--no-focus` launch is placed with labels `herdr.space=<id>` and
`herdr-console.space-name=HC Smoke` and no `where`; about 3 s later the window writes `where` =
"<folder> / 1"; a few seconds after that the seat-board mod renames it to "HC Smoke / <tab>". The
fix compares `herdr.space` with the launcher's `space` (`verify_unit_identity`,
`plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`), proved by
`test_a_new_terminal_still_showing_its_folder_name_is_not_a_workspace_mismatch`.

**Mechanism.** The shown name is written by two later actors (the window, then a mod) after
placement; the space id is written once, at placement, by whoever placed it, and the launcher's
result names the same id.

**Generalizable rule.** Verify where something was placed by the identifier written at placement,
never by a display name another process may still be rewriting.

### An agent that has not reported a status may be holding a question, and Enter answers it

**Evidence.** The live smoke test of the herdr core port, run on the Studio on 2026-11-10 from PR
#312 (terminals t9t and t9v). In a new scratch folder Claude Code opened its folder-trust question
and reported no hc status. `await_ready` waited its 30 s, the launcher read the silence as "this
agent does not report readiness" and sent the prompt with `hc send`, and the send's Enter answered
the question with its highlighted "No, exit". Claude quit, twice. The fix is `VENDORS_WITHOUT_STATUS`,
`refuse_without_status` and the gate in `_deliver`
(`plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`), proved by
`test_a_session_silent_through_the_readiness_window_is_not_ready_and_nothing_is_sent`.

**Mechanism.** Claude, Codex, Antigravity, Muse and OpenCode report a status word only once they
are past their startup screens, so "no status yet" and "never reports a status" look identical from hc.
`hc send` pastes and presses Enter whatever is on screen; on a selection menu (folder trust, an MCP
server approval, a theme or login picker) that Enter picks the default.

**Generalizable rule.** Treat a missing status from an agent known to report one as "not ready",
never as "cannot report"; send blind only to a vendor proved silent, and read the screen for a
menu first.

### A plain-text screen read cannot tell an agent's placeholder from a person's draft

**Evidence.** `hc read` (herdr core 0.1.20) prints plain text only. The launcher's composer parser
classifies the checked-in Codex capture `codex_closed_placeholder`
(`plugins/agent-launcher/tests/fixtures/composer-panes.json`) as `unclassifiable` with its colour
codes and as `staged` without them; the three Claude captures read `empty` either way. The first
port kept the stop on any text, and the smoke-test re-run of 2026-11-10 showed the cost: after
Codex's trust question was answered, `launcher.py redeliver` refused "pane t102 already holds
staged input (24 chars)" -- the box held Codex 0.167.1's "› Ask Codex to do anything". The fix
reads a box whose whole content is a placeholder taken from the installed binary as empty
(`KNOWN_PLACEHOLDERS`, `test_codexs_own_placeholder_reads_as_an_empty_box_and_the_write_goes_in`)
and keeps every near miss a stop (`test_a_placeholder_with_anything_else_in_the_box_still_stops`).

**Mechanism.** The guard proved typed text by its being unstyled; a client-drawn placeholder is
styled. Old Herdr's `pane read --format ansi` kept the styling, and herdr core's command line has
no styled read, so every non-empty box looks typed. A vendor's placeholder strings are fixed in its
binary (Codex's does not rotate; Claude's rotates among eight `Try "..."` examples), so a
whole-box comparison against them separates "the vendor's empty box" from "a person's draft"
without the colours.

**Generalizable rule.** When a terminal backend changes, check whether any parser relied on styling
the new read drops; replace the lost signal with an exact, sourced list (here, placeholder strings
read from the installed binaries) rather than a looser heuristic, and re-read the list when the
vendor updates.

### A send from inside an agent's terminal is tagged, so commands must go out untagged

**Evidence.** `hc send` from a process with `HC_TERMINAL_ID` set wraps the text in
`<hc from="tN ...">...</hc>` (the `herdr` skill, "Typing a shell command into a plain shell").
Orchestrate's tasks begin with a saga command (`/saga:work ...`), which an agent reads as a command
only at the start of its input. `launcher.run` now strips `HC_TERMINAL_ID` and `HC_SCOPE` for every
`hc` argv (`test_run_strips_the_caller_variables_for_hc_argv_only`).

**Mechanism.** hc treats a send from inside a terminal as a message between agents and adds the
sender's address; the same variable also makes `hc wait` end when someone messages the caller.

**Generalizable rule.** A program that drives agents through hc on someone's behalf sends without
the caller variables; only an agent speaking for itself keeps them.

### A test suite that stubs a terminal backend must also shadow it

**Evidence.** The agent-launcher tests had no conftest, and Orchestrate's shadowed only `herdr`.
After the move to hc a missed stub would have run the host's `hc send` or `hc kill`; one roster
test did reach the host's `hc wait`. Both conftests now put a refusing `hc` and `herdr` first on
`PATH` (`plugins/agent-launcher/tests/conftest.py`, `plugins/orchestrate/tests/conftest.py`).

**Mechanism.** Fakes match on argv; when production argv changes, a fake that forwards unmatched
calls to the real runner sends them to the live program.

**Generalizable rule.** Shadow every live control program a suite stubs, at the session level,
before changing the argv the fakes match on.

### Ambient ~/workspace/infiquetra/infiquetra-sdlc checkouts mask vendored project-mapping changes in local tests

**Evidence.** Running `pytest` in `plugins/mission-control/tests/` and `plugins/saga/tests/test_review_state.py` without setting `INFIQUETRA_SDLC_PATH` read the workstation's unmerged `~/workspace/infiquetra/infiquetra-sdlc/config/project-mappings.json`, hiding eleven test fixtures that still passed retired `--project operations` or `--project asgard` (`plugins/mission-control/scripts/sdlc_manager.py:142-148`, `plugins/saga/scripts/board_progression.py:794-815`).

**Mechanism.** `get_sdlc_path()` defaults to `~/workspace/infiquetra/infiquetra-sdlc` when `INFIQUETRA_SDLC_PATH` is unset, and `_resolve_project_mappings()` checks that external override before the vendored `config/project-mappings.json`. On CI runners the external checkout is absent so vendored mappings govern; on an operator machine with an older `infiquetra-sdlc` checkout, unset `INFIQUETRA_SDLC_PATH` silently overrides vendored changes—and if a resolver appends `~/workspace/infiquetra/infiquetra-sdlc` after a nonexistent `INFIQUETRA_SDLC_PATH`, even explicit overrides leak back to the workstation checkout.

**Generalizable rule.** Treat an explicit `INFIQUETRA_SDLC_PATH` as replacing `~/workspace/infiquetra/infiquetra-sdlc` rather than falling through to it, stop at the first readable `project-mappings.json`, and run vendored-config test suites with `INFIQUETRA_SDLC_PATH` pointed at a nonexistent path (as well as the target SDLC worktree) before declaring parity with CI.

## 2026-11-06

### Serious test defects need a narrower blocking path

**Evidence.** Reviews identified serious test defects under upkeep, while broad blocking of
upkeep also stopped clean changes.

**Mechanism.** A test can accept broken behavior or escape isolation even when its consequence
is described as future work; minor test weaknesses do not necessarily warrant holding a merge.

**Generalizable rule.** Give narrowly defined serious defects explicit rows and require a trace
or reproduction, while keeping existing scope and reliability caps.

### A code trace can show harm when reproduction is unavailable

**Evidence.** In a measured run, code-traced findings were frequently correct even
when missing dependencies or an unavailable workflow prevented reproduction.

**Mechanism.** A reproduction-only grade can leave a defect below the blocking
threshold even when the code path shows the failure.

**Generalizable rule.** Require concrete file-and-line steps for a trace, retain
reproduction as the first choice, and apply the existing scope and calibration limits.

### A blocking tool grade needs evidence that the tool finds what blocks are for

**Evidence.** In a measured review run, unused-import, unused-variable, bugbear and silent-skip hits blocked clean changes, and none of them produced a block at a planted correctness defect. SwiftLint and actionlint did, so their grades stay.

**Mechanism.** A family map that sends a whole linter family to `error` makes style-level hits as strong as a proven failure. An unresolved import has the same effect from another direction: it reports what the review environment lacks, not what the code does.

**Generalizable rule.** Before a tool rule may block, measure whether it ever blocks a known defect; grade it by that record, not by the tool's own family name.

## 2026-10-31

### Extract bounded identifiers once before testing a set of names

**Evidence.** A check that searches for many removed names could exceed its
deadline while an equivalent token-based search completed sooner. Generated
trees and repeated scans produced identical ordered results for both searches.

**Mechanism.** Searching each line separately for every identifier repeats the
same boundary work. Maximal ASCII identifier runs already encode those boundaries,
so one scan of a line and set membership checks preserve the matches. Names with
other characters still require their original boundary-aware search.

**Generalizable rule.** When repeated patterns share a boundary rule, extract
the bounded units once and look them up, while retaining a compatible fallback
for inputs outside that rule. Test the full result, including ordering and skips.

## 2026-10-30

### Finding order can change a scanner report digest

**Evidence.** Repeated scans produced the same findings in different orders,
so their stored report digests differed. Sorting complete report elements and
building hits in a consistent order made the tested reports and hits agree.

**Mechanism.** A digest covers the report's ordering as well as its findings.
Parallel discovery can change that ordering without changing any finding.

**Generalizable rule.** Canonicalize unordered report collections before hashing,
while retaining each finding's evidence. Treat an interrupted whole scan as
degraded rather than accepting a partial report as complete.

### A per-rule wall-clock limit can make scanner output depend on load

**Evidence.** Repeated Semgrep scans of the same trees produced different timeout
errors under concurrent load. Disabling per-rule timeouts and bounding worker
count produced identical normalized results in the measured runs. The adapter
tests cover both Semgrep configurations and the whole-scan timeout path.

**Mechanism.** A rule that exceeds a wall-clock limit can finish on an idle
machine and be omitted on a busy one. Removing timing fields from the result
does not restore the omitted work. An outer deadline is different: the runner
discards interrupted output and reports a degraded scanner.

**Generalizable rule.** When results must be comparable, avoid time-based
cutoffs within individual units of work. Bound concurrency and fail visibly
when the complete operation exceeds its deadline.

## 2026-10-27

### A pack the licence keeps out of the repository cannot have a shipped digest, so the digest belongs in the machine record

**Author.** Jeff Cox

**Evidence.** The semgrep security scanner never ran in a Saga review. `_rule_paths` in
`plugins/saga/scripts/review_tools.py` compares the digest of `~/.saga/semgrep-rules/p--security-audit`
with the sha256 the tool catalogue pins, and the catalogue can only pin a placeholder because the
Semgrep Rules License v1.0 forbids shipping the pack. A real cache can never match a placeholder, so
every run degraded with `rule-cache-missing`, including a run on a machine that had the cache.

Two first designs were wrong, and an independent review of the first one found why.

- A rules pin under the tool name `semgrep` would also have replaced the pattern row's rules,
  because the pattern row `semgrep-saga` shares the binary.
- A pin under the adapter id in the repository's `.saga-profile.json` fixed that, but the profile
  is committed and read from the reviewed repository's base commit. The cache digest is a fact
  about one machine, so a repository with no committed pin (every third-party repository) still
  degraded, two machines overwrote each other's committed digest, and refreshing the cache turned
  the scanner off again until a new commit merged. A probe over real repositories showed it: only
  an external profile file made the scanner run.

Tests: `plugins/saga/tests/test_review_adapters_all_languages.py`
(`test_a_repository_with_no_pin_runs_the_rules_from_the_machine_record`,
`test_a_refreshed_cache_without_rerunning_setup_is_a_mismatch`,
`test_a_profile_id_pin_overrides_the_machine_record`) and `plugins/saga/tests/test_saga_setup.py`
(`test_survey_records_the_local_rule_pack_digest_in_the_machine_record`).

**Mechanism.** A digest of bytes you may not ship has no committed value that can be right, so the
only true value lives on the machine that holds the bytes. Setup digests the local cache and
records it in the machine record, `~/.saga/machine.json`, under `rule_caches`. The catalogue marks
the committed digest `placeholder: true`, so the runner knows to accept the machine record's digest
in its place and never infers it. A profile pin still wins, read under the adapter id before the
tool name. A present cache with the wrong digest is `rule-cache-mismatch`, apart from
`rule-cache-missing`. Every reader of `review_tools.pins` had to learn the row-id key: the profile
loader and `review_calibration` both rejected any key that was not a tool name.

**Generalizable rule.** When a licence stops you shipping an artifact, you also cannot ship its
checksum. Record the checksum in the machine record on the machine that has the artifact, not in a
repository file that every machine shares, and mark the committed value as a placeholder in the
catalogue so the reader accepts the machine's value explicitly. Give "present but wrong" its own
reason word apart from "absent". Before choosing where a value lives, ask whose fact it is.

### A security check over YAML must read YAML, not lines, and set-up between confined runs must trust nothing they wrote

**Author.** Jeff Cox

**Evidence.** An independent review of PR #293 reproduced the first problem with the real Dart
SDK 3.13.2. The first version checked `pubspec.yaml` and `pubspec.lock` with line patterns: a
bare `git:`, `hosted:`, `url:` or `path:` at the start of a line, and a top-level key spelled
exactly `packages`. YAML gives the same meaning to other spellings, and all of these got past:

- a quoted key (`"packages":`, `"hosted":`);
- a flow map (`evilpkg: {hosted: "http://host"}`, `{git: "file://..."}`).

Prepare's pub, which runs with the network on and no sandbox, then contacted the chosen host,
read a folder outside the head, or ran `git clone`. It did so before comparing anything with the
lock.

Second, finish's re-runs share one scratch copy, and before each one, unconfined Saga code built
the pub cache at a fixed name. The review showed, under `sandbox-exec`, that a confined command
could plant `scratch/tmp/saga-pub-cache` as a link to an outside folder. The next set-up then
created `hosted` and `hosted-hashes` inside that folder. I replayed the same attack on the old
and the new code.

Tests:

- `plugins/saga/tests/test_review_dependencies_dart.py`:
  `test_anything_outside_the_yaml_pub_writes_is_refused_before_pub_runs`, which includes the
  review's four heads.
- `plugins/saga/tests/test_review_command.py`:
  `test_live_a_confined_command_cannot_steer_finish_s_setup_outside_the_scratch_copy` and
  `test_a_link_at_tmp_is_refused_before_anything_follows_it`.

**Mechanism.**

- **Line patterns.** A pattern over lines checks one spelling. The consumer acts on the meaning,
  and YAML has many spellings for one meaning. The safe check reads the file into the structure
  the consumer will see, and refuses every form the reader does not fully understand. Unknown
  forms then fail closed, instead of passing because no pattern matched them.
- **Shared scratch copy.** A folder that an earlier confined command could write is untrusted
  input to the next unconfined step. `mkdir(exist_ok=True)`, `chmod` and `symlink_to` all follow
  links. The step has to refuse a link with `lstat` before touching anything, and create what it
  needs under a name nobody could have predicted.

**Generalizable rule.** Validate structured input by parsing it into what the consumer sees, and
fail closed on anything the parser does not understand. Treat every path a confined step could
have written as hostile: `lstat` before you follow it, and create under an unpredictable name.

A second review found two more gaps in the same area.

- **Path dependencies' own pubspecs.** Pub reads the `pubspec.yaml` of every path dependency
  during resolution, so checking only the root's let a nested `git:` or `hosted:` through. With
  the Dart SDK 3.13, pub contacted a host named in a path dependency's `dependencies`, and
  ignored one named in its `dev_dependencies` or `dependency_overrides`.
- **A check, then a separate use, by path.** An `lstat` check followed by a separate `mkdir` or
  `chmod` on the same path is not enough. The runner stops a re-run's process group, but a
  process that calls `setsid` leaves the group, and `sandbox-exec` has no process namespace.
  The live test `test_live_a_process_that_outlives_its_re_run_cannot_steer_the_next_set_up`
  shows such a process surviving its re-run. The safe form holds the folders open with
  `O_NOFOLLOW` and acts relative to them. `test_a_swap_of_tmp_in_the_middle_of_the_set_up_lands_inside_the_scratch_copy`
  fails on the path-based version and passes on this one.

**Further rule.** Follow every file the consumer reads, not just the entry point. When a
writer you do not control may still be running, act through open handles, not paths.

### `dart test` in a sandbox fails four separate ways before it reaches the test

**Author.** Jeff Cox

**Evidence.** A from-scratch Dart package was run under Saga's finish sandbox (`sandbox-exec`,
home folder unreadable, no network). The package has one `package:test` dependency and one
failing test. It failed four times, each fix exposing the next:

1. **The SDK is unreadable.** `dart` on `PATH` was a link under home to a Flutter install's
   `bin/dart`, so the run exited 126 with "Operation not permitted". That `bin/dart` is a shell
   wrapper that needs git and the SDK's `.git`, and can take a lock and write stamps under the
   SDK's own `bin/cache`. The real executable is `bin/cache/dart-sdk/bin/dart`.
2. **Telemetry crashes on the unreadable home.** With the SDK readable but `HOME` unreadable, the
   Dart CLI opens `~/.dart-tool/dart-flutter-telemetry.config` first and exits 255 with "An
   unexpected error was encountered by the Dart CLI". `DASH__SUPPRESS_ANALYTICS=true` (named in
   the `dartdev` snapshot) stops it.
3. **No packages means the network.** `dart test` runs pub's resolution first, and with an empty
   cache that needs pub.dev.
4. **pub writes into its cache.** Even offline and up to date, pub records the project under
   `PUB_CACHE/active_roots/`, so a read-only cache fails (exit 66).

Two determinism and speed findings followed:

- **Version listings.** The version listings under `hosted/pub.dev/.cache/` carry a fetch time,
  so two fetches differ there and in `active_roots/`. Without the listings, `dart test` asks
  pub.dev and, with pub's default retries, waits out the whole time limit.
- **The working combination.** `dart pub get --offline --enforce-lockfile` resolves without
  listings, and `PUB_MAX_HTTP_RETRIES=0` makes the one optional request fail at once.

Separately, `flutter test` cannot run against a read-only SDK. The tool opens
`<flutter>/bin/cache/lockfile` for writing even when started past its wrapper. It also finds the
Android SDK through `adb` on `PATH`.

Finally, Saga's reproduction matcher did not recognise a one-file `dart test` run, whose lines
leave out the file name.

Tests:

- `plugins/saga/tests/test_review_dependencies_dart.py`, and the opt-in
  `test_live_pub_fetches_a_lock_twice_identically` (`SAGA_TEST_LIVE_DART=1`).
- `plugins/saga/tests/test_review_command.py`, and the opt-in
  `test_live_a_dart_reproduction_passes_through_finish_and_cannot_write_the_packet`.
- `plugins/saga/tests/test_reproduction_match.py`: `dart_single_file`.

**Mechanism.** A toolchain run inside a sandbox reads and writes more than its documentation
lists:

- **its install**, through a wrapper it does not need;
- **its per-user state**, the telemetry config, before any command;
- **its package cache**, which it treats as its own scratch space;
- **the network**, for metadata it can do without, retried until a deadline.

Each one has to be found by running it, one fix at a time.

**Generalizable rule.** Before claiming a tool runs sandboxed, run it sandboxed from a fresh copy
with the real home unreadable, and fix one failure at a time. Then give the tool a writable
folder of its own wherever it writes, and keep the shared inputs read-only behind links.
### A lockfile check must read the file the way the package manager reads it

**Author.** Jeff Cox

**Evidence.** An independent review of PR #292 got non-registry packages past the first lockfile
checks in `plugins/saga/scripts/review_dependencies_node.py`. In npm and yarn the installs ran
end to end, and in pnpm the vetting step was bypassed. The npm check trusted the lockfile's own
`inBundle` flag, which npm ignores. The yarn check split entries at blank lines, while yarn
starts an entry at every unindented line. The pnpm check matched lines starting with
`resolution:`, and a quoted key is the same key to YAML.

**Mechanism.** Each check read a different structure from the one the manager acts on, so a
lockfile could mean one thing to saga and another to the manager. The repair parses each format
the manager's way (pnpm through a strict reader that refuses anything pnpm does not write), checks
every entry, and treats nothing the lockfile asserts about itself as a reason to skip a check.

**Generalizable rule.** Validate an untrusted file with the consumer's own grammar, or a stricter
one that fails closed; never with a looser shortcut, and never let the file exempt itself.

### A sandboxed command reaches a toolchain by its real path, not by the link on PATH

**Author.** Jeff Cox

**Evidence.** Two live Claude reviewer runs (Claude Code 2.1.311, Haiku, under $0.02 together)
with the launcher's own settings. With node's real `bin` first on the prefix's `PATH`, `node`
and bun imported a CommonJS and an ESM package through the copy's `node_modules` link and wrote
under the reviewer's temp folder, and `npx` ran. Without it, `command -v node` skipped the
`~/.local/bin/node` link, which the sandbox cannot read because home is blocked, found another
`node` elsewhere on `PATH`, and that run exited with an error (not investigated further). Finish's confined re-run needed node's install
(`bin` and `lib`) allowed for `npx`, which is JavaScript inside that install.

**Mechanism.** The sandbox allows back a toolchain's real install, but a lookup by name reads the
`PATH` entry first, and a link under the blocked home is unreadable, so the shell moves on. The
`DEBUG` trap in the prefix restores `TMPDIR` after Claude's own export, for every tool.

**Generalizable rule.** When a sandbox allows an install back by its real path, put that real
path on the sandboxed `PATH` too; allowing the target does not make the link to it readable.

## 2026-10-26

### An installer that writes wheels in parallel makes a shared file's contents a race

**Author.** Jeff Cox

**Evidence.** Two prepares of the same head, in a measurement run, gave packets that differed
in one file under `dependencies/python/site-packages`. Two of the head's wheels shipped that
same path with different contents. Prepare installs with one `uv pip install --target`
transaction (`plugins/saga/scripts/review_dependencies.py`, `_install_set`). Installing two
hand-made wheels that share a file with real uv into one `--target` keeps one wheel's copy with
nothing to say which, and the harness stops a run when packets differ.

**Mechanism.** `--target` has no installed-files database to refuse a clash, and uv unpacks
wheels concurrently, so the last writer wins. Each wheel's `RECORD` still lists every path it
shipped, so the clash is visible afterwards. `_resolve_overlaps` finds paths that more than one
`RECORD` lists, keeps the copy from the distribution whose normalized name sorts last, takes it
from an install of that distribution alone, and records only the names under `overlaps`.
Which `.dist-info` folders are real is decided only from the requirements uv installed (name
and pinned version), never from another package's `RECORD`, so one wheel cannot hide another's
folder; any other folder, or a `RECORD` listing files in another `.dist-info` folder, stops the
install. Paths and suffixes are compared case-folded, because two spellings collide on a
case-insensitive disk.
`RECORD` comes from the wheel, so a malformed row is skipped, never an error, and a shared path
that is not a plain file on both sides, or a copy that fails, stops the install as
`overlap-unresolved` so nothing is left half-written.

**Generalizable rule.** When an output must be reproducible, look for every place where two
inputs can write the same location, and decide the winner by a fixed rule rather than by
install or completion order.

### A shell prefix cannot have the last word on a variable the vendor sets inside the command

**Author.** Jeff Cox

**Evidence.** In a measurement run under the Claude reviewer, saga's `finish` refused reviews
whose Python reproduction tests used pytest's `tmp_path`. The reasons named
`pytest-of-<user>/.../<test>current (symlink)` and files under `pytest-of-<user>/`, once below a
subfolder of the scratch copy. The shell prefix in
`plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`
(`reviewer_claude_shell_script`) set `TMPDIR` to the reviewer's folder beside the copy. A logging
prefix run live under Claude Code 2.1.311 showed the command string it receives:
`... && export TMPDIR=/tmp/claude-<uid> && ... && eval '<command>'`. The same export is in the
2.1.308 executable. The reviewer's settings deny writes under `/tmp`, so Python's `tempfile`
skipped `TMPDIR` and the system roots and returned the working directory.

**Mechanism.** The prefix sets the environment before Claude's own command string runs, so any
variable that string exports wins. Python's `tempfile` checks that a candidate is writable and
tries `TMPDIR`, `TEMP`, `TMP`, the system roots and finally the current folder. The fix sets
`TEMP` and `TMP` to the reviewer's folder too, so Python lands there whatever `TMPDIR` ends up as.
This fixes Python only: Node, Go, Rust and `mktemp` read `TMPDIR` alone, so in the reviewer
sandbox their temp writes still fail (they do not fall back into the copy); finish's re-run
gives them a writable one. The follow-up is queued in `QUEUED.md`.
`pytest-of-<user>/` is now ignored at any depth, and pytest's own `current` links inside it no
longer count as links the session made. The existing tests had emulated the 2.1.296 command form,
which had no export, so they could not see this. Finish's re-run passes an argument list, not a
command string, and its `TMPDIR` (inside the re-run's own folder) is writable, so it was not
affected.

**Generalizable rule.** When a wrapper sets an environment variable for commands a vendor
builds, test it against the vendor's real command string, and prefer a fallback the consumer
already honours over relying on being the last writer.

### A reviewer that is only told to "try a test" locates harms but seldom proves them

**Author.** Jeff Cox

**Evidence.** The reproduction guidance in `plugins/saga/references/targeted-reviewer-prompt.md`
said "When you believe a finding, try to show it with a test", listed no runner that `finish` can
read, and gave a recipe only for Rust inline tests and a pytest example. In a measurement outside
Rust, reviewers usually found the planted defects but rarely proved them. Some could not import a
dependency (fixed separately: an offline Python environment, and the matcher now reads
`bun test`), and the rest either never tried or gave no reason. The prompt now states the stakes,
lists what `finish` accepts, gives a short recipe per language and asks a traced harm to name its
blocker. Tests: `test_prompt_names_every_runner_the_matcher_reads` and its neighbours in
`plugins/saga/tests/test_reviewer_answer.py`.

**Mechanism.** The severity row `judged.harm-reproduced` lets a correctness or security finding
block only when `finish` re-runs the reviewer's test and sees the same failure. A reviewer that does
not know this, or does not know which commands and runners the re-run can use, rationally settles
for a trace, which is capped at fix later. A trace that gives no reason is indistinguishable from
a reviewer that did not try, so neither the operator nor a later prompt change can tell a tooling
gap from a skipped step. Because the precision rule (only a reproduction blocks) is what keeps
clean changes from being blocked, the fix had to raise how often reviewers try and say why they
stopped, not loosen what counts as proof: the test must run the code under review, and a test that
only reads or parses its source text is not a reproduction.

A first draft of the recipes had two ways to manufacture a block, found in review. The CI workflow
recipe let a reviewer substitute any "attacker-chosen" value into an expression, which turns a
maintainer-only input or a repository-fixed matrix entry into a reproduced
`security-boundary-crossed`, a consequence that always blocks; a quote that merely breaks a script
does the same for `break-in-supported-use`. The recipe now exercises the script with the inputs it
really receives, allows a security claim to substitute only what the trigger lets an outside party
supply, and names that event and the expression's source in `trigger`. The shell recipes also had
`/bin/bash` pinned, and the finish sandbox's `/bin/bash` is 3.2.57, so a feature from bash 4 fails
there and looks like a harm. A Markdown recipe that checked a referenced path ran no code, which
contradicts the rule that a test must execute the code under review.

**Generalizable rule.** A recipe that tells a prover what input to supply must also say who can
supply it, and must run the code the way it runs in normal use; otherwise it teaches the prover to
manufacture the proof. When a gate accepts only a mechanically re-checked proof, tell the prover
exactly what the checker accepts, with one short recipe per language, and make every "could not
prove" carry a named reason, so a miss can be traced to a tooling gap, not guessed at.
### Dependencies handed to a sandbox must never be found by name, and their installer's output is untrusted

**Author.** Jeff Cox

**Evidence.** The first version of Saga's Python dependency install (PR #289, commit `79ddb02`)
built a relocatable virtual environment in the review packet and put its `bin` first on `PATH`.
An independent review then confirmed, against real uv, four ways out:

- **The vendor binary could be replaced.** A locked wheel with console scripts named `claude` and
  `git` landed in that `bin`, and the launcher had prepended it to the vendor process's own
  `PATH`. The vendor process starts `claude` by bare name, outside the sandbox and with its
  sign-in.
- **The sandbox helper could be replaced on Linux.** Finish looked `bwrap` up by bare name in an
  environment whose `PATH` began with that same `bin`.
- **A requirements file could send an operator file to a server.** `--index-url` plus
  `-r <absolute path>` sent a local token file to a chosen server as a package name, and uv's
  `cause:` line then copied the token into `dependencies.json`.
- **A `.pth` file could run outside the sandbox.** Each retry started the packet environment's
  interpreter, which runs any `.pth` a wheel installed. Only uv's interpreter cache hid this:
  with `UV_NO_CACHE=1` it ran.

The repair, and the tests that cover each point:

- **Install.** `uv pip install --target` against the operator's interpreter, into a plain
  `site-packages`: the packet holds no interpreter and no `bin`.
- **Run.** Finish and the launcher write their own small environment whose `bin` holds only
  `python3` and `python`. It is given to sandboxed commands only; the launcher passes it through
  the Claude shell prefix.
- **Helper lookup.** `bwrap` is started by absolute path.
- **Requirements.** Saga reads them itself and passes uv only plain requirement lines.
- **Recorded reasons.** Only fixed words.

Tests:

- `plugins/agent-launcher/tests/test_launcher_reviewer.py`:
  `test_offline_a_wheel_s_scripts_never_reach_the_vendor_process_s_path`.
- `plugins/saga/tests/test_review_command.py`:
  `test_the_bwrap_helper_is_found_on_the_operator_s_path_never_the_re_run_s`.
- `plugins/saga/tests/test_review_dependencies.py`:
  - `test_requirements_reach_uv_only_as_plain_lines`;
  - `test_uv_s_own_words_never_reach_the_record`;
  - `test_live_no_pth_file_runs_during_prepare_even_without_uv_s_cache`, which uses real uv and
    a hand-written wheel.

Two earlier measurements still stand. With uv 0.13.4, `--target` output is byte-identical
between two folders once the empty `.lock` file and `bin/` are removed. A symlink to a virtual
environment's interpreter placed in another folder does not select that environment: Python
looks for `pyvenv.cfg` beside the path it was started by. A small environment with its own
`pyvenv.cfg` and a `site-packages` link does select it.

**Mechanism.** Anything that sits first on a `PATH` stands in for every program name, not just
the one it was meant for. A folder that a third party's package fills is such a folder. So a
dependency's folder may be read, but never searched for programs: the only name added to a
`PATH` belongs to a folder Saga wrote, holding exactly the names Saga chose. Any helper that has
to start before that `PATH` takes effect is resolved to an absolute path first. An installer is
an interpreter of its inputs: a requirements file is a command language (`-r`, `--index-url`),
and the installer's error text repeats what it read. Both have to be cut down to data before
uv sees them and after uv answers. Finally, "never runs code during prepare" has to hold
without uv's cache, which can hide a start of the interpreter.

**Generalizable rule.** When handing third-party files to a sandbox, put on `PATH` only a
folder you wrote that holds the names you chose. Resolve your own helpers to absolute paths
first. Pass a tool only data, never its option language. Record only fixed reason words from
its output. Test the "runs no code" claim with every cache turned off.

### A regex exclusion that backtracks can drop out for a whole file, with no error

**Author.** Jeff Cox

**Evidence.** The `saga.silent-skip` Semgrep rule (`plugins/saga/references/semgrep/silent-skip.yaml`)
blocked changes at `continue` statements that each followed `errors.append(...)`, a recorded
error rather than a silent skip. The rule's trace exclusion only looked at the line before the
`continue`, and the word `errors` is not the word `error`. A first exclusion that spanned the
multi-line call passed `semgrep --test` and small files, yet reported the same sites on a real
script of a few thousand lines; Semgrep reported no error. The review found the cause: a file
that held one long recorded call (twelve lines) with no `continue` after it made the exclusion
vanish for every other recorded-error `continue` in that file. The fix is one token,
`\1[ \t]+\S[^\n]*` in place of `\1[ \t]+[^\n]*`. Tests: the new `ok` and `ruleid` cases in
`silent-skip.py` and `silent-skip.ts`, `test_silent_skip_ignores_a_continue_after_a_recorded_error_in_a_large_file`
and `test_silent_skip_exclusion_does_not_backtrack_on_a_long_recorded_call`
(`plugins/saga/tests/test_pattern_checks.py`).

**Mechanism.** In `\1[ \t]+[^\n]*` the indent match `[ \t]+` and the rest of the line `[^\n]*`
can both take the same spaces, so when a recorded call is not followed by a `continue` the engine
tries every way to split the spaces of every line, and the work grows exponentially with the
length of the call (measured with Python's `re`: seconds at eight lines, minutes at ten). Semgrep
stops the match when that work gets too large and treats it as no match, so the exclusion
silently disappears and the finding survives. Small fixtures never reach the limit, and nothing
reports that a pattern gave up. An earlier explanation here, a blank-line alternative, was wrong:
bounding the repeat and dropping that alternative only moved the failing case.

**Generalizable rule.** In a regex exclusion, make every repeated alternative start with a
character the next one cannot also take (here `\S` after the indent), and test it with a long
input that does not match, not only with one that does. A pattern that gives up produces no
error, so a test that expects the exclusion to hold in a file that also holds the slow shape is
the only signal.

### Isolating a linter from the repository's config also removes the repository's test conventions

**Author.** Jeff Cox

**Evidence.** In a private measurement run, every clean change that added tests and was wrongly
blocked in its own lens was blocked by ruff findings with rule `S101` ("use of `assert`") in the
added test files, mapped to `correctness.tool-error` at severity `blocks`. The mapping is `family_map` in `plugins/saga/references/review-tools.yaml`
(`S: error`) read by `_parse_ruff` in `plugins/saga/scripts/review_adapters_python.py`, and the
rule was selected because `_invoke_ruff` runs `ruff check --isolated --select ALL`. Tests:
`test_ruff_ignores_assert_in_test_paths_by_per_file_patterns_anchored_at_the_root`,
`test_live_ruff_flags_assert_in_source_but_not_in_test_files` and
`test_ruff_bandit_rules_are_security_leads_that_fix_later_never_blocks`
(`plugins/saga/tests/test_review_adapters_python.py`).

**Mechanism.** `--isolated` is right for a reviewed tree that is untrusted: a settings file in the
change must not be able to switch rules off. It also drops the per-file ignores that nearly every
Python repository sets for tests, and `--select ALL` turns on a family (flake8-bandit) whose rules
are written for production code, where `assert` is stripped under `python -O`. The tool's own
level then decides blocking, and a family that is only a lead (bandit) was given the level of a
proven error. Passing the convention inline (`--config` with per-file ignores anchored at the scan
root) keeps the isolation and restores the convention; the `S` family goes to the row that
bandit's own MEDIUM and LOW findings use, which fixes later.

**Generalizable rule.** When a check isolates a tool from the repository's configuration, pass
back the conventions that configuration would have supplied (here, "asserts are fine in tests"),
and give a rule family that only suggests a lead the row of a lead, not the row of a proven
defect.
### A re-run matcher that falls back to comparing a last line will fail on every runner whose last line carries a run time, so each runner you rely on needs its own parser

**Author.** Jeff Cox

**Evidence.** A measured TypeScript reproduction run with bun. The reviewer's reproduction test
failed again on re-run, yet `finish` recorded `re-run-mismatch`. Bun was the
only TypeScript runner that works inside the re-run sandbox, so every bun reproduction was lost.
The matcher is `plugins/saga/scripts/reproduction_match.py`; the fix adds `_bun` and widens
`normalise`. Tests: `test_bun_durations_and_scratch_paths_do_not_change_the_answer`,
`test_bun_a_different_assertion_does_not_match`,
`test_fallback_ignores_trailing_durations_and_absolute_path_directories`
(`plugins/saga/tests/test_reproduction_match.py`, synthetic transcripts `bun_*.txt`).

**Mechanism.** The matcher only knows runners it has a parser for. For any other output it keeps
the last specific line and requires it word for word in the re-run. Bun's last specific line is
`(fail) <suite> > <test> [0.85ms]`, and the duration changes on every run, as do absolute scratch
directories in stack frames, which the old normalisation only handled at the very start of a
line. Bun also prints the error block before its `(fail)` line, not after, so a parser that
reads a failure's body forward from the header (as the Vitest one does) finds nothing. Bun
repeats its `(fail)` lines in a recap after `N tests failed:`, which has to be skipped or each
failure is read twice, the second time with no block.
A reviewer's recording often starts after bun's file header, and a test is usually cited by its
file path alone; a failure with no file then never fits a path-only citation, so the first fix
still returned no match on a real recording. The bun parser now reads the file from the test file
in the failure's own stack frame (`test_bun_bare_path_citation_*`). Bun also hides `(pass)` lines
when it runs for an agent, so a block cannot start after the previous result line: it starts at
the code excerpt or the `error:` line (`test_bun_agent_mode_recording_matches_a_plain_rerun_*`).

**Generalizable rule.** When a runner starts being used, add its parser and a fixture for it in
the same change; the word-for-word fallback is a safety net, not a parser. Normalise only what
is known to vary, and only where it varies (bun's trailing time on its own result lines, the
directories of an absolute `file:line` location), so a different test or a different assertion
value, including one that is a path or a bracketed time, still mismatches. A shared normaliser
widened for one runner changes every runner's answer.

## 2026-10-25

### A check that compares stored output must hash only what its findings depend on, and an ignore list must know every tool the reviewer runs

**Author.** Jeff Cox

**Evidence.** Two separate failures in a private measurement run. (1) `finish` refused whole
reviews with `scratch.changes: .ruff_cache/.gitignore (added) is not a reproduction test` and, for
a TypeScript repository, `node_modules/.vite/vitest/<hash>/results.json (added)`. The rule is in
`reviewer_answer.py` (`_check_scratch`), but it only reads the `changes` object the launcher
writes, and the launcher decides what is clutter in one place:
`REVIEWER_SCRATCH_IGNORED` in `plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`.
It knew Python temp folders, pytest caches, bytecode and cargo's `target/`, and nothing the
reviewer's lint and type checks write. (2) jscpd reported a clone count that changed by one or
two between six runs over one unchanged checkout of a large repository. The findings did not move, but the stored raw
output (and its hash in `proof.raw_output`) did, so two prepares of one version differed.
Tests: `test_reviewer_ignores_a_tool_cache_and_still_refuses_a_real_file_beside_it`,
`test_reviewer_refuses_a_package_cache_name_outside_a_package_root`
(`plugins/agent-launcher/tests/test_launcher_contract.py`) and
`test_jscpd_reports_differing_only_in_clones_outside_the_change_hash_once`
(`plugins/saga/tests/test_review_adapters_all_languages.py`).

**Mechanism.** An ignore list of generated paths grows by one entry every time a new tool runs in
the tree, so the list has to follow the tools the reviewer can run, not the ones someone thought
of first. A name like `.build/` or `node_modules/.cache/` is only a cache at a package root, so
those entries check for the package's marker file in the exported copy; a Swift build also makes
a `debug` symlink inside `.build/`, which the link rule would otherwise still refuse. For the
hash, a tool whose own output is unstable cannot be made canonical by sorting: the report's total
counts every clone, and the clone set itself varies. The stable part is the part the
findings read. For jscpd that is the clones that touch a changed file plus the clones behind a
kept finding: the tool is compared base against head, so a clone between two unchanged files
that is new in head is a finding too, and a first version that kept only changed-file clones
stored a report without the clone its own finding pointed at.

**Generalizable rule.** Put one authority behind each "does this count" decision and extend it
when a new tool is allowed to run; anchor every ignore entry to a marker so it cannot swallow a
real file. When a tool's output varies on identical input, hash the subset the findings depend
on and leave the rest out.

### A review tool's stored-output hash must be canonical: sort, scrub volatile text, leave no residue between tools

**Author.** Jeff Cox

**Evidence.** Running `review_command.py prepare` twice on the same version of a branch gave
different packets for most versions tried, across several languages. In nearly all of them
the findings were identical and only a tool's stored raw-output hash (`raw_output` in
`findings.json`, `grades.json` and `outcomes.json`) moved. Causes, each fixed with a test in
`plugins/saga/tests`: knip, cfn-lint and SwiftLint list items in whatever order their file walk
finished (`review_adapters_typescript.py`, `review_adapters_infrastructure.py`,
`review_adapters_swift.py`); Semgrep builds each rule id from the random `saga-rules-<random>`
folder (`_bare_rule_ids`, `review_adapters_all_languages.py`); Vite names its loaded config by the
clock and quotes the worktree path inside colour codes, which `_stable_raw` scrubbed before
removing them (`review_tools.py`); Jest warnings split adjacent suite blocks at random points
(`_sorted_jest`). Two causes changed content, not just the hash: StrykerJS left
`.stryker-tmp/sandbox-*` in the one worktree every tool shares, so knip reported hundreds of extra
unused files (`_TreeResidue`), and cfn-lint read a per-process hash seed and was handed
workflow files, giving false "'Resources' is a required property" findings (`PYTHONHASHSEED=0`,
`_CFN_WRAPPER`). A mutation tool's budget check also ran before it said whether it had work, so
cosmic-ray recorded `timeout` on one run and `cap` on the next.

**Mechanism.** The hash is taken over the tool's text, so any ordering, clock, random folder name
or colour code in that text moves it without any finding changing. Shared state is worse: tools
run one after another in one worktree and one home, so what a tool saw depended on what an earlier
tool left, and the repeat run also saw the first run's leftovers (the cosmic-ray session database,
the checkov copy folder). Cleaning that state touches an untrusted tree, so it must walk through
directory descriptors opened without following links and restore files from stored blobs, not
through `git restore`, which runs smudge filters.

**Generalizable rule.** Hash only canonical text: sort every list the tool orders by chance, scrub
anything volatile (clocks, random folder names, colour codes) before the scrub that depends on
it, and give every tool and every scan a fresh, private working folder so nothing carries from
one to the next. Test each one with an order-only or noise-only pair that must give one digest.

## 2026-10-24

### Asking the same Jev question twice can move a control across its threshold

**Evidence.** The repeat-sampling report covers 100 pairs of identical requests sent
to `jev-1.14.0` on October 23. Of those, 52 matched exactly. The median absolute
change was 0 and the mean was 0.011. Five moved by more than 0.05, two by more than
0.10, and the largest change was 0.12. A known yes moved from 0.86 to 0.74 across
0.8. A known no moved from 0.14 to 0.25 across 0.2. [October 24 report](https://github.com/infiquetra/infiquetra-agent-plugins/issues/273#issuecomment-6379103601)

**Mechanism.** Cache replay returns the recorded answer. Repeating the request
samples the model again even with the same wording, input and resolved version.
A few such draws changed a threshold decision despite the small mean change.

**Generalizable rule.** Measure repeat spread before attributing a shift to wording, and use repeated samples or a stated margin near a threshold.

### The formula ignored the field that says a finding predates the change

**Evidence.** In a private measurement run, every review of an unmodified copy of one large upstream
change was blocked by the same finding: a walker bug in code the change never touched. Each reviewer
marked it `introduced: false`, and each reproduced it with its own test. `outcome()` in
`plugins/saga/scripts/review_formula.py` never read `introduced`, and the re-run in
`review_command.py` (`_rerun_one`) runs a test on the change's head only, so nothing could see that
the same test fails on the base. The older code-review skill had a related rule, but a different one
(`skills/code-review/references/validator.md`, step 2: a finding is pre-existing only if the cited
line predates the branch AND the diff does not call into it or change its callers in a way that
newly exposes the issue); the formula pipeline had no such rule at all. Now `outcome()` caps a
blocking finding at fix-later with the `pre-existing` modifier only when `introduced` is false AND
`changed_lines` place its `lines` location outside the change. The lines test alone would miss a
regression the change caused at an unchanged caller, and `introduced` alone would let a reviewer
lower a block by itself. Tests:
`test_a_pre_existing_always_blocking_harm_is_reported_and_does_not_refuse_merge`,
`test_an_introduced_always_blocking_harm_outside_the_change_still_refuses_merge` and the
neighbouring tests in `plugins/saga/tests/test_review_formula.py`; end to end in
`plugins/saga/tests/test_review_command.py`.

**Mechanism.** The formula is pure, so it cannot read the diff. The lines had to travel with the
packet: `review_diff.Change.touched()` builds them, `prepare` writes `change.json`, `finish` hands
them to `compute`, and the stored run keeps them, because validation recomputes every severity and
would otherwise disagree with the stored one. A removal adds no line, so the line on either side of
it counts as touched; without that, a finding about code the change deleted would always read as
pre-existing.

**Generalizable rule.** When a rule needs data the checker cannot compute (here, the diff), pass the
data in as an input and store it with the result, so a recomputation reads what the first
computation read.

### A mocked external tool hides a call the real tool rejects

**Evidence.** In a private measurement run, no where-to-look item named a function, and every piece
was marked degraded. `read_ctags_spans` (`plugins/saga/scripts/sweep_pieces.py`) passed `--` before
the file name. Universal Ctags 6.2.1 exits 1 with "Unknown option: --" for it, and `_default_runner`
turned that into `None`, which `_spans` reads as "the parser did not run". Every test in
`plugins/saga/tests/test_sweep_pieces.py` replaced ctags with a fake runner, so none of them saw the
rejection. Once the flag was gone, the same ctags still gave no `end` line for Rust, TypeScript or
shell tags (it does for C and Python), and `_parse_tags` skipped every tag without one: the call
would have succeeded and still returned no function. The fix drops `--`, derives a missing end by
scanning braces from the tag's line to where they close (bounded by the next tag that is not nested
in it), and adds `test_the_real_ctags_returns_function_boundaries`, which runs the installed ctags.
It skips when ctags is absent locally and fails when `CI` is set, where the plugin-tests job
installs Universal Ctags. A first version ended a function at the line before the next tag, which
swallowed untagged top-level code after it (a shell script's main body ran to the end of the file; a
TypeScript `export default` was included in the function before it), so the span was wrong, not just
wider.

**Mechanism.** A fake runner proves the code handles the output a person imagined, not the output
the tool prints. Two separate gaps (a rejected flag, then a field the tool omits for these
languages) sat behind each other, and the first one hid the second because the failure path and the
empty-result path both end in the same silent fallback.

**Generalizable rule.** For every tool a step shells out to, keep one test that runs the real binary
(skipped when it is not installed) and asserts a non-empty, useful result, not only that nothing
crashed; a silent fallback needs a test that fails when the fallback is taken.

## 2026-10-23

### Record the reason a judgment came back empty where a person can read it

**Evidence.** In a measurement run, most reproduced findings finished with a null Jev
consequence, and nothing in the run said whether Jev had been unreachable, off the closed
list, or merely under the confidence floor. `jev_pick` (`plugins/saga/scripts/reviewer_answer.py`)
already built a reason note and `to_records` put it in `consequence_picks[...]["note"]`, but no
caller read it, so the reason was built and thrown away. Worse, the below-floor message kept
Jev's confidence and dropped the value it had chosen. `jev_pick` now returns structured fields
(`status`, `request`, `value`, `confidence`, `floor`, `reason`, `pick`), and `finish`
(`_consequence_pick_entries`, `plugins/saga/scripts/review_command.py`) writes them to
`consequence-picks.json` in the packet. Tests: `test_finish_records_why_each_jev_pick_is_missing_or_accepted`
and `test_the_consequence_picks_sidecar_changes_no_record_or_grade`
(`plugins/saga/tests/test_review_command.py`).

**Mechanism.** The reason existed only as a return value: nothing outside `finish`
read `consequence_picks`, and `finish` dropped the note. The
file is deliberately a sidecar: it is not a degraded input and prints no `warning:` line, because
degraded inputs feed the lens grades and the corpus harness counts `warning:` lines, so either
route would have changed the measurement it was meant to explain.

**Generalizable rule.** When a step can return nothing, write down why in a file that no grade or
warning count reads; a reason nobody can open is the same as no reason.

### Give a reviewer a place for its drafts that the scratch comparison never reads

**Evidence.** In a measurement run, some reviewers forgot to delete their answer
draft (`answer-draft.json`) from the scratch copy, and saga's finish check (`_check_scratch`, `plugins/saga/scripts/reviewer_answer.py`) refused each
whole answer with "answer-draft.json (added) is not a reproduction test", losing
every finding in it. The prompt (`plugins/saga/references/targeted-reviewer-prompt.md`,
"Check your answer before you give it") had told the reviewer to put the draft and
saved run outputs inside the copy and delete them. The launcher already made a
writable folder beside the copy (`reviewer_claude_temp_dir`,
`plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`), but Claude's
file Write and Edit tools could not write there and the launch message never named
it. The settings now carry `Edit(//<folder>/**)` (`reviewer_claude_settings`),
`reviewer_launch_message` takes a `draft_folder` and lists it under "This review",
and the prompt sends the draft and saved outputs there, falling back to the copy
with the deletion warning only when no folder is named (the candidate vendors get
none). Tests: `plugins/agent-launcher/tests/test_launcher_reviewer.py`
(`test_draft_folder_*`) and the pinned settings in `test_launcher_contract.py`.

**Mechanism.** A cleanup instruction asks a model to remember a step on which the
whole answer depends, and the comparison cannot tell a forgotten draft from a
stray source change. Moving the scratch work to a place the comparison never reads
removes the step instead of asking for it.

**Generalizable rule.** When a check refuses everything over a stray file, give
the file a home the check cannot see rather than asking the author to clean up.

## 2026-10-22

### Pin the file-creation mask a replay runs under

**Evidence.** A reviewer's failing test for a file created world-readable
passed in saga's replay. The replay inherited a strict file-creation mask
(umask 077) from the process that launched the review, so the file came out
owner-only, while the reviewer's own session had used 022. The replay child now
always starts with umask 022 (`RERUN_UMASK`, passed to `Popen` through
`review_tools.subprocess_runner`), and the sandboxed reviewer's shell prefix sets
the same mask. Tests run a real child under a parent umask of 077 and check
that the file mode is 0o644.

**Mechanism.** The umask is process state that children inherit silently, so
an authoritative re-run that does not set it measures its launcher's
environment instead of the code.

**Generalizable rule.** When a check re-runs someone else's test, pin and state
every inherited process condition the test can observe.

## 2026-10-21

### Compare a replayed reproduction with what the reviewer actually recorded

**Evidence.** finish scrubbed secret-shaped text out of a reproduced finding's
proof before replaying it, then compared the scrubbed recording with the raw
re-run output. A test whose failure printed a token could never match, and a
scrubber false positive on ordinary words broke matches the same way. The replay
now runs and compares the reviewer's unscrubbed proof held in memory, while
everything written stays scrubbed. The raw proofs are held per finding, because
two reproduced findings can share an identity and each must replay its own proof.
Regression tests cover a token in a failure message, a false-positive phrase,
the `--final` round, findings that share an identity, and a written-files check
that the raw value never reaches disk (`plugins/saga/scripts/review_command.py`,
`plugins/saga/tests/test_review_command.py`).

**Mechanism.** Redaction is an output concern. Applied before a comparison, it
changes one side of the comparison, so equal inputs stop comparing equal.

**Generalizable rule.** Redact at the boundary where data is written or shown,
never before a check that needs to compare it with fresh output.

### Record why an authoritative check downgraded a result

**Evidence.** A replay mismatch downgraded a reproduced finding to traced and
replaced its proof with one generic step, with no reason recorded. A command
that could not start inside the sandbox looked the same as a genuine mismatch,
so every loss had to be diagnosed by hand from leftover scratch copies. A
mismatch now records `re-run-mismatch`, and a command that never started records
`re-run-could-not-start`. Each carries the exit code and a scrubbed 500-character
output tail. A test recomputes lens grades with and without these entries and
gets the same letters.

**Mechanism.** A downgrade with no reason erases the difference between a wrong
claim, an environment that could not run the test, and a recording that could
never match, and those need opposite fixes.

**Generalizable rule.** When a gate silently lowers a result, record the reason
beside the result, kept apart from anything that grades it.

### Let a reviewer test its recording, and give it the environment the replay gives

**Evidence.** Reproductions that survived replay had copied the runner's whole
failure block. A single assertion line, or a failure header without its body,
can never match. The packet's `check/` folder now carries the matcher with an
advisory `output-match` mode, and the prompt asks for the whole block. It also
asks that a condition the defect needs be set inside the test with its
normal-use value, and that the test go where the runner already collects it.
Sandboxed Claude reviewers also had no writable temporary directory, while the
replay gives each test its own `TMPDIR`. They now get a per-review one beside
the scratch copy.

**Mechanism.** Checking against the authoritative matcher before submitting is
cheap, while a mismatch found after submission costs the finding. A difference
between the reviewer's environment and the replay's pushes reviewers into
workarounds the replay refuses.

**Generalizable rule.** Give the producer the same checker and the same
environment that will judge its output, and keep the judge authoritative.

### Give a reviewer access to the contract before it submits its answer

**Evidence.** Schema-valid reviewer answers can still fail item-to-finding
links, test-path requirements or scratch-change validation. The packet now
carries the package's standard-library answer checker so the reviewer can
check its draft within the existing session. Independent subprocess tests
exercise both the ordinary CLI and the checker copied by normal preparation.

**Mechanism.** The draft check validates structure, links and proof paths.
It does not establish correctness, run reproductions or inspect scratch changes
without the launcher's manifest. Final acceptance still uses the original
checker and authoritative manifest. Temporary drafts must be removed before
submission; only cited reproduction tests may remain changed.

**Generalizable rule.** Make deterministic contracts available before an
expensive submission, while preserving the authoritative validation boundary.

### Validate a reproduction command with the parser that will replay it

**Evidence.** A leading shell-style environment assignment can pass a nonempty
command check while becoming the executable name during direct subprocess
replay. The answer checker and replay now share the direct-argument parser.
Independent CLI and replay regressions refuse the assignment and preserve
quoted arguments and equals signs in arguments after the executable.

**Generalizable rule.** Validate commands against their execution semantics
before submission. Accepting their syntax does not establish that a test ran
or reproduced a defect; authoritative replay still determines that outcome.

### Retain the inputs to a configuration fingerprint in a diagnosable form

**Evidence.** An aggregate configuration digest and unchanged source labels
cannot identify which historical source content changed. The launcher already
computes the per-source digests, and now retains those sorted digests without
retaining contents or changing the existing fingerprint and source labels.
Regression tests pin the legacy fingerprint and exercise the result writer.

**Generalizable rule.** Preserve a digest manifest when a fingerprint must
support explanations of drift as well as equality checks.

## 2026-10-20

### A factual question needs the circumstances in which its rule applies

**Evidence.** With decision wording alone, a broad preference question gave
known controls probabilities of 0.11–0.44. After supplying situational facts and
asking narrower questions, controls scored 0.65–0.86 and cases under test scored
0.17–0.44. Wording edits alone moved probabilities by about 0.10. [Design calibration](https://github.com/infiquetra/infiquetra-agent-plugins/issues/273)

**Mechanism.** The original question left the model to infer facts used to label
the controls. Supplying those facts in `state` let each question test one
condition in the rule. Known controls showed whether the distinction survived
each revision.

**Generalizable rule.** Supply the facts that justify the expected answer and check each narrow question against known cases.

### Default entrypoints must exercise their shipped configuration

**Evidence.** Issue #254 identified that `review_command.py prepare` defaulted
to a question-bank file that did not ship. The four approved per-lens banks
existed, and tests supplying their own bank exercised the sweep successfully,
while a default-path test expected the missing-bank degradation. The command
now merges the approved shipped banks through the same loader as the build loop.
Independent regressions exercise the normal default, explicit override, approval
refusal, retained-answer replay, and missing-key behavior.

**Mechanism.** Component tests with injected configuration did not establish
that the ordinary entrypoint connected the shipped components. Existing answer
caching remains in place: complete warm-cache replay can reuse answers without
a key; a cold miss without a key degrades without a provider request. Reusing
answers does not make uncached inference deterministic. Spend-capped or unpriced
cold sweeps can cover more pieces on replay because cached calls add no spend.

**Generalizable rule.** Test the ordinary entrypoint with its real default
configuration as well as injected components. Tie reproducibility claims to
the exact inputs and retained evidence that support them.

## 2026-10-18

### Reviewer scratch instructions must distinguish additions from modifications

**Evidence.** Saga's `_check_scratch` in `reviewer_answer.py` warns about an added
regular test file that no reproduced finding cites, but refuses an uncited
modification to an existing test, an original-file deletion, or a new or changed
symlink. The targeted reviewer prompt previously described the warning without
limiting it to new files. The prompt now states those existing distinctions and
tells reviewers to restore uncited modifications to original test contents.

**Generalizable rule.** Explain scratch permissions using the same change kinds
the validator checks. A warning for a new regular file does not permit modifying
an original file or creating a symlink through a tool environment.

### A bounded diagnostic prefix can discard the terminal failure

**Evidence.** A self-authored subprocess fixture emits large build chatter before
a terminal failure on stdout, stderr, and a referenced baseline log. Prefix-only
retention loses those final lines. Regression tests now preserve both ends inside
the existing byte/file bounds and compare packets with diagnostics disabled and
enabled in different directories.

**Mechanism.** Console and baseline text use byte-oriented head/tail samples with
an explicit separator and metadata describing omitted byte offsets. Tight budgets
prioritize the tail. Baseline logs use no-follow descriptor traversal, regular-file
checks, a size snapshot, and bounded prefix/tail reads. A changing file is marked
incomplete. JSON report capture and every deterministic record remain unchanged.

**Generalizable rule.** A byte cap needs a sampling policy suited to the evidence:
terminal text often carries the failure. Preserve useful ends, count the omission
marker inside the cap, and disclose missing or unstable evidence without changing
the measured outcome.

### A tool's temporary resources must outlive its ordinary descendants

**Evidence.** A local Python parent/child fixture reproduced a subprocess timeout
leaving the child alive after the direct parent was reaped. The review runner then
removed the invocation's temporary Cargo home. Real-process regression tests in
`plugins/saga/tests/test_review_tool_lifetime.py` exercise timeout escalation,
normal parent exit with a background child, cancellation, output and exit status,
resource availability during child shutdown, and concurrent invocation isolation.

**Mechanism.** A direct parent's exit is not the end of the process tree that may
still use its resources. POSIX invocations now own a separate session/process
group, terminate that group with bounded escalation, and reap the parent before
returning to temporary-directory cleanup. Captured output and timeout results keep
their existing meaning. The guarantee excludes descendants that deliberately
detach, externally killed runners, and descendant control on non-POSIX platforms.

**Generalizable rule.** Tie temporary-resource cleanup to the supported process
lifetime boundary, including normal exits that leave background work. Test with
real children and explicit handshakes; a mocked timeout cannot prove cleanup order.

### Failure diagnostics and deterministic review records need separate custody

**Evidence.** Synthetic cargo-mutants reports reference external baseline logs.
The original raw record retained the report, while cleanup deleted the referenced
log. An unsuccessful or skipped retry was discarded. Tests now retain both attempts
and prove that enabling diagnostics in different directories preserves every byte
of the same-input review packet, including failure raw-output digests.

**Mechanism.** An optional private diagnostics directory holds bounded console,
report, and safely opened baseline-log copies alongside typed attempt status,
elapsed time, and starting remaining budget. Initial evidence is captured before
retry can replace it. These artifacts never feed emitted records or hashes.
Read or write refusals are local telemetry and preserve the primary tool outcome.

**Generalizable rule.** Preserve enough bounded evidence to investigate a failure
before releasing its owner directory. Keep variable timing and diagnostic text
outside a deterministic measurement, and record failed and skipped retries without
erasing the original failure.

## 2026-10-16

### Anything a packet hashes must come out in a fixed order, and a text fallback must not treat language words as names

**Evidence.** Issue #260. The saga-review-corpus pilot (on 99fb202) found 3 of 18 ripgrep versions
giving different packets across two prepares. For the mention check, 413 findings of one version
changed `proof.raw_output` between prepares though the findings were identical once sorted. I
reproduced it with a six-name fixture: `changed_names` gave six different hit orders and six
different output hashes under `PYTHONHASHSEED=1..6`, and a removed Markdown line "We skip the step
if self is stale." produced 570 mentions of `if`, `self`, `the` and so on in a ripgrep clone. Fixed
in `plugins/saga/scripts/review_checks.py`, `review_adapters_rust.py` and `review_tools.py`. Tests:
`test_raw_output_is_identical_under_different_hash_seeds`, the `_text_names` keyword tests in
`test_review_check_changed_names.py`, and the `test_mutants_*` timeout and baseline tests in
`test_review_adapters_rust.py`.

**Mechanism.** `_removed_names` built the removed names from set differences, so the dict, the
compiled patterns and the order of hits inside one line followed each process's hash seed. The hit
set was the same, so a test that compared sets or sorted findings could never see it; only the hash
of the stored raw output moved. Separately, the text fallback (used for any language ctags or `ast`
cannot read) took every word on a removed line as a name, so `if` and `self` made each remaining use
in the repository a finding. cargo-mutants had the same shape in time rather than order: its
per-mutant timeout is five times the measured baseline (20 second floor, seen as `Auto-set test
timeout to 20s`), so machine load decided which mutants timed out, and a baseline that failed under
load was recorded as `baseline-failed`. The fixed `--timeout 180` and one baseline retry remove the
dependence on load, and a repository that sets `timeout_multiplier` or `minimum_test_timeout` in
`.cargo/mutants.toml` keeps its own scaling. The retry also exposed that `_write_in_diff` created
its scratch file with `O_EXCL`, so a second invoke in one scratch folder raised `FileExistsError`;
it now unlinks first. Code review of e498a93 then found two holes in the retry. It reused the
adapter's full timeout, so the first attempt plus the retry could pass the 900 second cap (the
deadline is now passed in and the retry clamped or skipped). And a path-based `unlink` and `open`
in the scratch folder follow a symlink the first run's build scripts may have put in place of the
folder; the file is now handled through a directory descriptor opened with
`O_DIRECTORY | O_NOFOLLOW`. A second run of an untrusted build's tool needs the same containment
as the first, and a time budget has to be threaded to every run it covers.

**Generalizable rule.** Sort every set or dict-from-set that feeds stored or hashed output, and test
it by running the code in subprocesses with different `PYTHONHASHSEED` values and comparing bytes.
Give a tool anything that scales with the machine (timeouts, thread counts) as a fixed value, and
let the repository's own config win. A text fallback needs a reason for every token it admits:
filter language keywords and very short tokens before searching the repository for them.
### Cargo takes source replacement from a config file, not from CARGO_SOURCE_* variables

**Evidence.** Issue #262, measured on cargo 1.98.1 (Homebrew) on 2026-10-16. A crate with one
crates.io dependency (`itoa`), vendored with `cargo vendor --locked`, then built offline:
`CARGO_SOURCE_CRATES_IO_REPLACE_WITH=saga-vendored` with
`CARGO_SOURCE_SAGA_VENDORED_DIRECTORY=<vendor>` failed with "no matching package named `itoa`
found"; the same two keys in `$CARGO_HOME/config.toml` built and tested, with and without a
`Cargo.lock`, and with both that home and the vendored tree `chmod a-w`. A `build.rs` that writes
a marker left none after `generate-lockfile` and `vendor`, and wrote it on the first build
(`test_live_cargo_resolves_and_vendors_without_running_a_build_script`). Live, ripgrep 3fce3b5
vendored 52 crates (70 MB) in prepare; a Haiku reviewer through `launcher.py review` wrote a test
and ran `cargo test --offline -p ignore --test hidden_single_dot_test` in its sandbox, and finish's
seatbelt re-run built the same test offline in 4.2 s. Code: `plugins/saga/scripts/review_dependencies.py`,
`reviewer_cargo_home` in `plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`.

**Mechanism.** Cargo reads environment variables for keys it already knows to look up, but it
discovers the tables under `[source]` only by reading config files, so a source named only in the
environment does not exist. An offline build from a directory source writes nothing to
`CARGO_HOME` (no registry cache, no lock), which is why a read-only home works.

**Generalizable rule.** To point a sandboxed cargo at vendored sources, write a `config.toml` into
a cargo home you own and set `CARGO_HOME`; never rely on `CARGO_SOURCE_*` variables. When the
project may carry its own cargo configuration, pass that file as `--config` too (next entry).

### A project's own cargo source replacement outranks CARGO_HOME and the environment

**Evidence.** Issue #262's code review (Grok, on 2b906f0), then measured on cargo 1.98.1 on
2026-10-16. A crate depends on `inertdep`. A vendored tree holds a copy returning 2; the project's
`.cargo/config.toml` replaces crates.io with a `planted` directory returning 99. With the saga
cargo home alone, `cargo run --offline` printed 99. Adding
`CARGO_SOURCE_CRATES_IO_REPLACE_WITH` and `CARGO_SOURCE_SAGA_VENDORED_DIRECTORY` still printed 99.
`cargo --config <home>/config.toml run` printed 2. A project config that adds `replace-with` to a
source named `saga-vendored` chained it to its own directory (77) even past `--config`; with a
random source name the build failed instead of resolving the planted crate. On ripgrep, with the same `replace-with` committed and no
`planted/` folder, plain cargo failed with exit 101 and the shim built; a live Haiku reviewer
then ran `cargo test -p ignore --test hidden_repro --offline` in its sandbox and reproduced the
planted defect ($0.02, 58 s). Tests: `test_live_the_shim_outranks_a_commit_s_own_source_replacement`
and `test_live_a_commit_s_own_source_replacement_cannot_outrank_the_rerun_s`.

**Mechanism.** Cargo's precedence is `--config` on the command line, then environment variables,
then config files from the deepest directory up to `CARGO_HOME`, which comes last. Source tables
are discovered from files only, so an environment variable cannot override a source entry a file
defines. Source definitions merge across files key by key, so a later file can add `replace-with`
to a source an earlier one named.

**Generalizable rule.** To make cargo use your sources whatever the project configures, pass them
with `--config` (a shim on `PATH` when you do not control the command line), and give the source a
name the project cannot know.

### A rustup proxy given a fresh HOME picks no toolchain, and passing tests prove nothing about it

**Evidence.** PR #265, CI job 38954956090 on c7f888c: two live shim tests failed with "rustup
could not choose a version of cargo to run, because one wasn't specified explicitly, and no
default is configured". They passed on this machine, whose cargo is Homebrew's. Reproduced
locally by installing rustup (checksummed `rustup-init`, minimal profile) into a fake home in the
scratch folder and running the suites with that home as `HOME` and its `.cargo/bin` first on
`PATH`: five tests failed, including the three seatbelt re-run tests CI skips on Linux. With
`RUSTUP_HOME` passed and `~/.cargo/bin`, `toolchains` and `settings.toml` read and mapped, a
rustup cargo ran under finish's real seatbelt profile with that home denied
(`review_dependencies.rustup_env`, `toolchain_paths`; `reviewer_rustup_paths` in launcher.py).

**Mechanism.** A rustup proxy finds its toolchains and default through `RUSTUP_HOME`, which
defaults to `$HOME/.rustup`. Every confined cargo here runs with a `HOME` that is not the
operator's, and the sandboxes deny the real home, so the proxy finds nothing unless both the
variable and the read are given back. The proxy itself sits in `~/.cargo/bin`, beside cargo's
credentials file.

**Generalizable rule.** Any code that runs cargo with its own `HOME` passes `RUSTUP_HOME` and
`RUSTUP_TOOLCHAIN`, and its tests run once against a rustup proxy, not only the machine's own
cargo.

### `cargo vendor` with nothing to vendor writes no folder

**Evidence.** Issue #262, cargo 1.98.1: `cargo vendor --locked <dir>` on a crate with no
dependencies exits 0 and `<dir>` does not exist. `_fetch_rust` in
`plugins/saga/scripts/review_dependencies.py` records `no-dependencies` for that case instead of
"cargo vendor wrote no directory".

**Mechanism.** Cargo creates the destination only when it copies a package into it.

**Generalizable rule.** After `cargo vendor`, treat a missing folder plus an empty lock as
"nothing to fetch", not as a failure.

### A reproduced Rust finding still fails finish's match on the test id and the panic line

**Evidence.** Issue #262's live check (above). The reviewer's finding was `reproduced` with
`proof.test` `crates/ignore/tests/hidden_single_dot_test.rs::single_dot_file_is_skipped_as_hidden`,
and finish graded it `traced`, although its confined re-run exited 101 with the same assertion.
`_matches` in `plugins/saga/scripts/review_command.py` requires a test id containing `::` to appear
verbatim in the output; cargo prints `test single_dot_file_is_skipped_as_hidden ... FAILED`, never
the file path form. The recorded output also carried the reviewer's `<pid>` in place of the
temporary directory's process id, and Rust's panic line now includes a per-run thread id
(`thread 'single_dot_file_is_skipped_as_hidden' (130502963) panicked at ...`).

**Mechanism.** The match rule was written against pytest, whose node ids are `path::name` and
appear in its output. Cargo's test ids are module paths without the file, and its panic header
changes on every run, so a Rust reproduction can only match when the reviewer happens to record a
stable assertion line and a bare test name.

**Generalizable rule.** A re-run matcher must be checked against each test runner's real output
before a language's reproductions are counted; one live run per language finds it.

### A reproduction is matched by the runner's own failure lines, and a reviewer may record them on one line

**Evidence.** Issue #264, measured on 2026-10-16 with cargo 1.98.1, cargo-nextest 0.9.146,
pytest 9.0.3, Python 3.14 unittest, Vitest 4.1.11, Jest 30.5.2, Go 1.27.1, Dart 3.13.2 and Swift
6.4 (XCTest and Swift Testing); the transcripts are committed under
`plugins/saga/tests/fixtures/reproduction_output/`. Only pytest prints `path::name`. Every other
runner printed the test its own way (`test name ... FAILED`, `FAIL file > suite > name`,
`--- FAIL: TestName`, `-[Module.Class method]`, `✘ Test name() failed after`), and every one ended
with a line that changes between runs (`finished in 0.00s`, `Duration  114ms`, `Time: 0.248 s`,
`FAIL demo 0.104s`). Live, on ripgrep 3fce3b5 with a planted defect and a Haiku reviewer through
`launcher.py review`, the reviewer recorded its cargo failure as one line carrying its own process
id (`names: ["single-dot-test-36207", ...]. test result: FAILED. 0 passed; 1 failed`). The code
before the fix graded that finding `traced` and `fix-later`; with the fix, from the same answer
and result files, `reproduced` and `blocks`. Code: `plugins/saga/scripts/reproduction_match.py`.

**Mechanism.** The old rule asked for two things only pytest provides: the cited id word for word,
and the recorded last line unchanged. A runner-aware reading asks instead whether the cited test
is among the tests that failed in the re-run (name and compatible file paths, with every runner's
separators read as one), and then compares the complete substantive message attributed to that
test. A reviewer who wrote the failure on one line still matches when the re-run test's own
message lines appear in what it recorded. Runner metadata and identified PID suffixes in temporary
test filenames are ignored; numbers, durations, placeholders and paths inside assertions remain
semantic values. The 2026-10-18 repair regressions exposed shared trailing lines, unrelated terse
pytest summary causes, duplicate pytest names and contradictory directories as false matches.
Repeated unittest headers and verbose Go ranges also showed why an input byte limit needs a
shared retained-body budget and indexed runner markers, rather than repeated suffix scans.

**Generalizable rule.** Match a re-run against the runner's own list of failed tests, not against
a string the runner may never print. Compare the complete cause, normalize only identified
metadata, and fail conservatively when a cause cannot be attributed. Capture each runner's
transcript for a passing test, the cited failing test and an unrelated failing test before
writing the rule; include changed operands and repeated-header inputs in regression coverage.

### A check that reads the copy must read only what git tracks, because earlier tools write into it

**Evidence.** Issue #252. In the saga-review-corpus pilot (on befe132), two ripgrep versions gave
different packets for two prepares of one change; the only differing field was `proof.raw_output`
of tool `review-checks`, rule `correctness.unupdated-mention`. `_walk` in
`plugins/saga/scripts/review_checks.py` skipped only `.git`, so `changed_names` read `target/`
(clippy's build folder) and `mutants.out/` (cargo-mutants' output): 107 and 22 false mentions under
one ripgrep version, 11 and 19 under the other. Fixed with `review_tools.scan_files` and its callers
in `review_checks.py` and `review_adapters_*.py`. Tests: `test_review_scan_files.py`,
`test_only_tracked_files_report_a_mention`,
`test_prepare_twice_with_a_tool_writing_build_output_writes_identical_packets`.

**Mechanism.** Prepare runs its scanners in the head worktree and then runs the checks in the same
worktree, so everything an earlier tool wrote there is visible to a later walk. A walk that prunes
only `.git` treats that output as repository content: the findings are false, and because the
output changes between runs the packet is not stable. The same fault sat in every other walk over
the scan root (language adapters pruned a hand-kept list of directory names, the Python, Markdown
and lockfile listings pruned only `.git`, and the checkov, cfn-lint and shellcheck wrapper scripts
copied every matching file out of the copy). A hand-kept prune list can never be complete; the
tracked file list is the complete answer and also covers ignored files. Settings stripping
(`_strip_settings`) is the one walk that must see untracked files, because it removes scanner
configuration wherever it is. The wrapper scripts run as `python3 -c` and cannot import the
module, so they carry a copy of the listing (`TRACKED_PRELUDE`) and a test checks that the copy
and the function agree.

Code review of abcc8b3 found four more holes in the first version of the listing. `is_file()`
follows every ancestor, so a tracked directory replaced by a symlink still listed its files and the
check read the file outside the copy; the listing now drops any path with a symlink above its leaf.
`git ls-tree -z` was decoded as text, which rewrote a carriage return in a name and raised on a
byte that is not UTF-8; it is now read as bytes, split on NUL and decoded per name with
`os.fsdecode`. `ls-tree` records only a submodule's commit, so a checked-out submodule's files
vanished; the listing recurses into a populated submodule. And the two workflow wrappers still
read `.github/workflows` straight from disk, so they now take their files from the listing. A
filter that replaces a walk has to reproduce each safety property the walk had (symlink refusal,
submodule files), not just the pruning.

**Generalizable rule.** Any check that reads a worktree other tools have already written into
takes its file list from `git ls-tree`, not from a directory walk with a prune list; a walk that
must see untracked files says why in a comment.
### Fixtures for a tool's output must come from the tool, and a tool runs only where setup would pin it

**Evidence.** Issue #253, found by the saga-review-corpus harness audit on ripgrep cases at befe132.
On a fresh ripgrep clone with a two-commit change of my own and a profile carrying the pins
`saga_setup.pins_for` computes, the befe132 runner recorded 12 degraded rows: lizard `unparseable`,
cdk-nag `version-mismatch`, pytest-randomly and pytest-socket each `known-gap` and
`version-mismatch`, cosmic-ray `known-gap`, plus five that are real. The fixed runner records only
those five. Real tool output: lizard 1.24.1 writes 11 CSV columns (header only with `-V`), and
cargo-mutants 27.1.0 exits 2, 3 and 4 with a complete `outcomes.json` each time
(`plugins/saga/tests/fixtures/review_tools/lizard-1.24.1.csv`, `mutants-27.1.0-exit-*.json`).

**Mechanism.** Four faults, one shape: code written against an imagined tool. saga's lizard test
used an invented 9-column header, so `int(cells[7])` read the function signature on every real
run. `_parsed` treated any non-zero exit with no survivor as `unparseable`, but cargo-mutants'
non-zero exits are answers. `_read_version` took any dotted number, and a failed probe's traceback
path `python@3.14` read as version 3.14. And the runner ran every adapter on every tree, while
`/saga:setup` pins only the tools its language detection selects, so on a Rust repository every
Python and CDK tool showed up unpinned and degraded. The runner now uses setup's own detection
(`review_tools.detect_languages`, which `saga_setup` names), so the two cannot disagree.

**Generalizable rule.** Capture a parser's fixture from the real tool at the pinned version, and
let one function decide which tools apply, shared by the step that pins them and the step that
runs them.

### A reviewer's stray guard test is a warning, never a reason to discard its findings

**Evidence.** Issue #250. In the saga-review-corpus pilot (on 6b459e7) a Claude reviewer reported
a planted hardcoded GitHub token as `evidence: traced` and also left a 10-line guard test,
`crates/ignore/tests/test_no_credentials.rs`, in its scratch copy without citing it. `review_command.py
finish` refused the whole answer with `scratch.changes: ... (added) is not a reproduction test`; the
same case's reviewer had added a test file in an earlier run too. Fixed in
`plugins/saga/scripts/reviewer_answer.py` (`_check_scratch`, `check(warnings=)`) and
`plugins/saga/scripts/review_command.py` (`_finish`, `_copy_shared_tests`). Tests:
`test_an_added_test_file_no_reproduction_names_is_a_warning_not_a_refusal`,
`test_every_other_uncited_scratch_change_is_still_refused`,
`test_finish_accepts_an_uncited_test_file_with_a_warning_and_grades_the_findings`,
`test_an_uncited_test_file_is_never_laid_over_the_rerun_tree`.

**Mechanism.** The scratch check treats every change outside a reproduced finding's `proof.test` as
tampering, so one harmless extra test refused every finding in an answer that had already been paid
for. The check's real job is to keep unvetted files out of evidence, and a test that nothing cites
is not evidence, so it can be recorded and ignored. That only holds if the file really is ignored:
`_copy_shared_tests` laid every test-looking added file over the re-run tree, so an accepted
uncited test would have run under a reproduced finding's broad command. The cited set has to be
read from the answers before any re-run, not from the findings: a downgrade to `traced` replaces a
finding's whole `proof`, so by the final round `proof.test` is gone (the first attempt read it from
the findings and failed `test_reproduced_rerun_final_round_reruns_blocking_commands`). Relaxing a refusal means
auditing every later reader of the thing it used to keep out, and when two checks must agree about which file is meant, they have to share one comparison. The warning travels as a degraded
input (`reason: uncited-test-file`) because that is the one field the lens grade and the run
record already carry; it does not change the letter grade.

Code review of 3cc1c60 found the first warning path too loose in two ways. `looks_like_a_test`
strips leading `.` and `/` and reads a backslash as a separator, so `.tests/payload.py`,
`.test_payload.py`, `notatest\\test_secret.py`, `../tests/payload.py` and `tests/../src/app.py` all
passed as warned tests instead of refused non-tests; the warning now requires
`is_plain_test_path`, which reads the path exactly as written and refuses absolute paths,
backslashes and empty, `.` or `..` components. And the cited-set comparison was case-sensitive
while the re-run copy opens files through the filesystem, so on a case-insensitive volume
`tests/test_Changed.py` was warned as uncited and then copied as the cited `tests/test_changed.py`.
The warning and the copy now both decide through one `path_key` (Unicode and case folded).

**Generalizable rule.** When a gate refuses on something harmless, downgrade it to a recorded
warning only for the narrow harmless case, keep every other case refused, and then find each
consumer that relied on the refusal and make it ignore the thing explicitly.

### A prompt line is not an output contract: ask the CLI to validate the answer, and keep what it said when it will not

**Evidence.** Issue #248. In the saga-review-corpus pilot, one of the first six Claude reviews
(Opus 5.5 high, 12 turns, $0.73) ended `"exit": 3, "error": "the final message is not JSON"` and
the final message was discarded, so the cause could not be diagnosed. Measured on Claude Code
2.1.301 with a throwaway Haiku call: with `--json-schema` the `--output-format json` result carries
a parsed `structured_output` object. A model that declined to call the structured-output tool left
the key out entirely and still reported `subtype: success`, `is_error: false`, with prose in
`result`. The first live review through the launcher exited 3 with "the session printed no JSON
result": the session's stderr (not recorded) said `--json-schema is not a valid JSON Schema: no
schema with key or ref "https://json-schema.org/draft/2020-12/schema"`, because saga's answer
schema declares that `$schema`; contract tests with a fake session had passed. Fixed in `plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`
(`reviewer_claude_argv`, `reviewer_read_answer`, `reviewer_keep_final_message`).

**Mechanism.** The reviewer prompt asked for "the answer JSON and nothing else", and the launcher
accepted only a bare object or one whole-message fence, so any sentence around the answer lost a
review that had already been paid for. The CLI validates a schema itself when asked. Absence of the
`structured_output` key is the only signal that it was not produced, because the session still
looks successful.

**Generalizable rule.** Run the real CLI once with the real schema before trusting a fake-session test. When a headless CLI offers schema-validated output, use it and read the
structured field first; treat its absence, not `is_error`, as the failure signal; and when no
answer can be read, write the raw final message (bounded) beside the result so the failure can be
diagnosed. Never rescue an answer by searching prose for a JSON object that merely has the right keys: the prompt itself quotes example objects, so accept only structured output or a message that is entirely one object, and keep the message otherwise.

### A determinism audit proves nothing about a tool that reported no finding, and an argv test proves nothing the tool's parser has not accepted

**Evidence.** Issue #244, code review of 9e3bdee. The first fix found bandit's `generated_at` by
preparing a polyglot fixture twice with every installed tool, yet missed four more per-run values,
because a raw-output hash reaches the packet only through a kept finding and in that fixture
semgrep had no rule cache, jscpd hit a version mismatch and pytest had no test command. Two live
runs each, same input: semgrep 1.179.0 `--json` differs only in its top-level `time` object;
jscpd only in `statistics.detectionDate`; coverage.py only in `meta.timestamp` (JSON) and
`timestamp` (Cobertura); pytest in its summary duration. Jest 30.5.2 and Vitest 4.1.11 also print
each failing file in the order their workers finished (Jest put `e.test.js` before `f.test.js` in
one of four runs), and Dart 3.13 interleaves concurrent files so that even which test name a
progress line carries changes. Fixed by `review_tools.stable_transcript`,
`review_tools.stable_coverage_report` and the semgrep and jscpd `stable_raw` rewrites in
`review_adapters_all_languages.py`. Separately, the Muter test asserted
`--files-to-mutate a.swift b.swift`, which Muter 16 refuses (`Unexpected argument
'Sources/b.swift'`), and `--configuration`, an option Muter 16 does not have (`Unknown option
'--configuration'`): Muter had refused every run since it was added (fcf1dfe) while its tests
stayed green.

**Mechanism.** Determinism is only observable where the varying bytes are recorded, so an audit
inherits the coverage of its fixture: a tool that degrades or reports nothing contributes no hash
and looks stable. A test that compares argv with an expected list checks the adapter against the
author's belief about the CLI, not against the CLI.

**Generalizable rule.** Audit reproducibility with a fixture that makes every tool keep at least
one finding, and diff two real runs of each tool's raw output rather than reading its docs; pin
every argv shape a test asserts with one live run of the pinned tool (`<tool> --help` or a run
past argument parsing) before trusting the test.

## 2026-10-15

### A review packet must hash only what the change decides, and mutation must be told where the change is

**Evidence.** Issue #244: the saga-review corpus harness prepares each case twice and stopped on
its first Rust cases. Measured on a ripgrep change of my own (`return Some(got);` in
`crates/globset/src/pathutil.rs`, a clippy `needless_return` finding), `review_command.py prepare`
twice before and after the fix:

| | Before (a48f527) | After |
|---|---|---|
| Wall time per prepare | 853.7 s, 850.4 s | 229.7 s, 202.0 s |
| cargo-mutants | killed at its 600 s limit both times (`timeout`) | `--workspace --in-diff`: 7 mutants on the change, 59.5 s and 35.6 s, exit 0 (none survived or timed out) |
| lychee | `timeout` (network) | offline; no entry |
| Two packets byte-identical | no: `findings.json`, `grades.json`, `outcomes.json` differ | yes |

The findings were the same in every field but `proof.raw_output`, the SHA-256 of the stored raw
tool output: cargo's JSON stream embeds the scratch worktree path (`.../T/saga-review-0mcv6e45/...`
in `manifest_path`, `src_path`, `package_id`), bandit stamps `generated_at`, lychee and
cargo-mutants record durations, and a multi-crate build prints its records in a new order each
run. Fixed in `review_tools._stable_raw` and per-adapter `stable_raw` rewrites. Separately,
cargo-mutants without `--workspace` lists only the root package (1,915 mutants in `crates/core`,
none in `crates/globset`), so before the fix it spent its whole budget on mutants that could never
lie on the change; `--workspace --in-diff` (`review_adapters_rust._invoke_cargo_mutants`) fixes
both. StrykerJS 10 reads `--mutate` and `--ignorePatterns` as one comma-separated list and a
repeated flag replaces the earlier one (`@stryker-mutator/core/dist/src/stryker-cli.js`, the
`list` parser), so the old five `--ignorePatterns` flags kept only the last.

**Mechanism.** A packet is compared byte for byte, so anything in it derived from bytes the
change does not decide (scratch paths, clocks, scheduler order, random seeds, remote servers)
breaks reproducibility even when every finding is the same. The hash is the subtle case: it
carries no visible path, yet it changes whenever the raw text does. Mutation tools default to the
whole project (or, for cargo-mutants, the current package), and filtering survivors to changed
lines afterwards does not shorten the run.

**Generalizable rule.** Before hashing or recording tool output, rewrite it to what the reviewed
change determines (relative paths, no timings, sorted independent records, seeds derived from the
change), and give every mutation tool the change itself (`--in-diff`, line ranges, changed files,
`--diff-base`, a git filter) rather than discarding off-change mutants after a full run. Check a
CLI's repeated-flag semantics against the installed tool's source before passing a list as
repeated flags.

## 2026-10-14

### Muse registers active plugin skills as flat `/<name>` shortcuts and withholds colliding plugin commands

**Evidence.** After `scripts/install_client.py --client muse --execute --uninstall-legacy` removed the 37 legacy user-scoped skills that had previously blocked plugin skills via `plugin-skill-id-conflict`, `muse plugins list --json` and `muse plugins validate --json` reported `0` diagnostics, but the interactive `/plugin` → `[Errors]` tab in Muse Code 1.4.7 showed 40 `plugin_command_name_withheld (same_tier_collision)` warnings across `agy`, `codex`, `hermes-profile-evolution`, `mission-control`, `orchestrate`, and `saga`. Filtering `commands` in `scripts/sync_marketplace.py:315` (`_command_collides_with_skill`) to omit command wrappers whose stem matches `skills/<stem>/SKILL.md` or `skills/<package>-<stem>/SKILL.md` reduced interactive `/plugin` → `[Errors]` diagnostics for Infiquetra plugins from 40 to 0.

**Mechanism.** `muse plugins validate` and `muse plugins list` validate individual package manifests in isolation without running the interactive slash-command router. At runtime, Muse registers every active plugin skill `skills/<name>/SKILL.md` as a `/<name>` (`skill_shortcut`) at the plugin tier and registers every `com.infiquetra.claude/commands/<name>.md` as an un-namespaced `/<name>` (`plugin_command`) at the same plugin tier. When both exist (19 skill-matching command wrappers plus `agy` and `codex` both declaring `commands/delegate.md`), Muse's `same_tier_collision` policy withholds both registrations (`20 × 2 = 40` warnings).

**Generalizable rule.** When a target client flattens plugin skills and plugin commands into one un-namespaced slash-command tier, stage only command wrappers whose names are disjoint from active skill shortcuts, and assert cross-package command uniqueness in validation tests.

### `muse skills uninstall` operates on the single user skill lock and rejects `--scope`

**Evidence.** Live cutover of `scripts/install_client.py --client muse --execute --uninstall-legacy`
against Muse Code 1.4.7 failed at `muse skills uninstall agent-launcher --scope user` with exit
status 2 (`usage: muse skills uninstall <skill-id> [--keep-files] [--json]`). Replacing the
invocation in `scripts/install_client.py:1509` with `muse skills uninstall <name>` and rejecting
`"skills uninstall "*"--scope"*` in `tests/test_install_client.py:101` let all 37 legacy
user-scope skills uninstall cleanly.

**Mechanism.** Unlike `muse skills install` and `muse skills import`, which accept `--scope user`,
`muse skills uninstall` reads `~/.config/muse/skills/.muse/lock.json` directly and has no `--scope`
flag. A fake test binary that only rejected `--scope` on `plugins install <name>@<marketplace>`
allowed the unverified flag on `skills uninstall` to pass unit tests.

**Generalizable rule.** Verify every subcommand's flag grammar against the real client binary (`--help` or a throwaway invocation) and mirror each subcommand's rejected flag combinations in the test double.

### `check_markdown_links` must prune git-ignored build and local-state directories

**Evidence.** After `scripts/install_client.py --client muse --execute` materialized `build/muse-marketplace/` in the repository root, `python3 scripts/check_repo.py` failed with 29 broken local link errors in `build/muse-marketplace/plugins/*/README.md` (`plugin.json`, `../../AGENTS.md`) because `check_markdown_links` in `scripts/check_repo.py:406` only skipped `.git` rather than `MODULE_SOURCE_PRUNED_DIRECTORY_NAMES`.

**Mechanism.** `stage_muse_marketplace` intentionally omits each package's portable `plugin.json` and top-level repository files when staging `build/muse-marketplace/`, so relative links inside copied package READMEs do not resolve inside the git-ignored build tree.

**Generalizable rule.** Every repository-wide file walk in `scripts/check_repo.py` must prune `MODULE_SOURCE_PRUNED_DIRECTORY_NAMES` so git-ignored build outputs and local agent-state directories never trip tracked-tree validators.

### A release bump moves the pinned predecessor and every prose link to a retired matrix

**Evidence.** Release 234 (issue 234) failed two checks that the version-bump list did not
name. The first unittest run failed `test_no_prose_outside_evidence_links_a_superseded_document`
on a bare link to the superseded agent-launcher matrix in
[the 2026-08-27 notice](../evidence/2026-08-27-agent-launcher-compatibility-matrix.md); a mirror scan
of the tracked markdown also found the same bare link in
[the install runbook](../runbooks/install-clients.md). Separately,
`test_the_changelog_opens_on_this_version_and_names_its_predecessor` in
`plugins/orchestrate/tests/test_orchestrate_surface.py` failed until its `ORCHESTRATE_PREDECESSOR`
moved from 6.0.1 to 6.1.0, although only `ORCHESTRATE_VERSION` was on the list.

**Mechanism.** A superseded matrix stops being a current answer, so a prose link that cites it
must say so in its own anchor text, or repoint to the successor. The citation test checks each
link's anchor for "supersed", "historical", or "retired", and it stops at the first bare link, so
one run can hide the rest. The orchestrate test pins the predecessor beside the version, and its
comment says the pair exists so that a bump is deliberate.

**Generalizable rule.** When a release supersedes an evidence matrix, change the anchor text of
every tracked link to it in the same commit, and scan all of them rather than trusting the first
failure. When a release bumps a package whose tests pin a predecessor version, move that pin with
the version constant.

### Removing a Muse marketplace leaves its installed records intact

**Evidence.** The issue #237 [repair reproductions](../evidence/2026-10-14-issue237-review-repair-checks.txt)
retarget a selected plugin between two staged directories under a disposable
home. Removal of the registration alone retains the old installed source;
uninstalling the selected record first lets the new marketplace install succeed.
The legacy `infiquetra` registration also migrates successfully when its source
points to the retired repository.

**Mechanism.** Marketplace registrations and installed records are separate
stores. Registration names do not establish repository custody: a local-path
record keeps the original staged path, and a git record can keep a generation
worktree path. Correlating those paths with the registry and available list
proves which registration owns the selected record. Unselected installed records
keep their old source and, during legacy cleanup, their registration.

**Generalizable rule.** Prove custody from recorded sources before replacing registrations or removing installed records.

### Muse local marketplace records retain the staged package source path

**Evidence.** [The isolated native check](../evidence/2026-10-13-muse-marketplace-client-isolated-check.txt)
installed all 12 applicable bundles with Muse 1.4.7 and passed installer readback:
enabled and valid records, zero diagnostics, and no skipped Infiquetra entries.
UniFi assessment completed placement, discovery, load and both credential-free
entrypoint invocations from the installed cache. Temporary homes and XDG
locations were removed after the run; live workstation migration remains pending.

**Mechanism.** A local-path marketplace install records
`source.provenance = marketplace-user-added` and the staged package path in
`source.path`. It need not contain a `marketplaces/<name>` component. Comparing
that path with `available[].install.source` establishes its marketplace;
`record.cache_path` from bare-id `plugins inspect` establishes the runtime
entrypoint root. Inferring the marketplace solely from a cache directory would
misclassify a successful local install as coming from elsewhere.

**Generalizable rule.** Query a client's JSON in an isolated home before pinning its readback shape in tests.

## 2026-10-13

### Claude Code reads AGENTS.md when a repository has no CLAUDE.md

**Corrected 2026-11-22.** The conclusion below holds only for the personal Claude account. The
probe ran in throwaway directories, so it could not see an ancestor effect: on a second Claude
account whose `CLAUDE_CONFIG_DIR` is relocated, `~/.claude/CLAUDE.md` counts as a
`.claude/CLAUDE.md` in the ancestor folder `~`, and the `AGENTS.md` fallback then never fires
for any folder under the home folder, this repository included. Sessions on that second
account loaded `AGENTS.md` in 0 of 15 tries in one repository, while personal-account
sessions here loaded it 3 of 3. See
[the evidence note](../evidence/2026-11-22-claude-code-agents-md-loading.md). The repository
now has a one-line `CLAUDE.md` that imports `AGENTS.md`; see the 2026-11-22 decision "Root
CLAUDE.md is a one-line import of AGENTS.md; GEMINI.md is retired". Corrected generalizable
rule: a probe of a tool's loading rules must run in a folder under the real home folder, on
every account that uses the tool, not only in a throwaway directory.

**Evidence.** Checked on 2026-10-13 with Claude Code 2.1.299. Two throwaway directories each
held one instruction file with a unique marker line: one held `AGENTS.md` and no `CLAUDE.md`,
and the other held a `CLAUDE.md` as a control. Each was run in print mode with an instruction
not to use tools. Each answered with its own marker in one turn with no tool calls, so each
file was already in the session's context. The Claude Code documentation
(code.claude.com/docs/en/memory, "When Claude Code reads AGENTS.md") states the same rule from
v2.1.277.

**Mechanism.** Claude Code reads `AGENTS.md` in place of `CLAUDE.md` when the working directory
and the directories above it contain no `CLAUDE.md`, `CLAUDE.local.md`, or `.claude/CLAUDE.md`.
Until commit ebe415e removed the root `CLAUDE.md`, that file was the one Claude read for this
repository, and `AGENTS.md` was not read at all. Now `AGENTS.md` is read, which made the reviewer
screening gap in the agent launcher live for this repository. That gap shipped in
#277; the queue entry is in [`ARCHIVE.md`](ARCHIVE.md).

**Generalizable rule.** Before a decision records how an external tool loads a file, run a
probe that includes a control (a file the tool must find), and check the tool's documentation.
A claim from memory of how a tool is designed is not evidence. Deleting a file can change what
a tool reads, so check the tool's fallback rules when a file goes away.

### The validator emits a different code than the one a verification step names

**Evidence.** Issue #236 (the change landed in commit ebe415e) verifies moving compatibility
under metadata by counting `unknown-frontmatter-field` diagnostics from `muse plugins
validate`. That code never appears in this build. Before the change, each of the six portable
skill packages (agy, codex, deploy, hermes-profile-evolution, redis-channel, voice) reported
the condition as `unsupported-field`, with the message "Agent skill frontmatter key
`compatibility` is not recognized; ignored". One example is
`plugins/agy/skills/agy-delegate/SKILL.md`. After the move, each package lost that one
diagnostic and gained none, and all six stayed valid.

**Mechanism.** A count of a code the tool never emits is zero before and after any change, so
it cannot show that the change worked. The mismatch surfaced only when the tool's real output
was read.

**Generalizable rule.** Before using a diagnostic code as proof that a fix works, read what the
tool actually emits for that condition, and count that code before and after the change.

### A reader that sees only top-level keys passes a moved field without checking it

**Evidence.** The floor test in `tests/test_python_floor.py` checks each portable skill against
the minimum supported Python version (3.12), which the catalog calls the floor. That test
compared a skill only when `fields.get("compatibility")` was not `None`, and its reader returned
top-level keys only. Once the key moved under `metadata`, that read returned `None` for every
skill, so the comparison never ran. The voice skill test
(`plugins/voice/tests/test_skill_entrypoint.py`) had the same shape. The hermes skill test
(`plugins/hermes-profile-evolution/tests/test_profile_request_entrypoint.py`) failed outright on
its top-level assertion. After the readers went one level deeper, I ran a copy of the tree with
the floor under `metadata` set to 3.10, an older version. The floor test, the voice skill test,
and the hermes skill test each failed.

**Mechanism.** "Absent is allowed" is the correct branch for a skill that declares no floor. A
reader blind to a nested key takes that branch for every skill, so the test passes whatever
value the skill declares.

**Generalizable rule.** When a declaration moves into a nested block, change every reader of it
in the same change, then confirm each reader fails on a wrong value and not only on a missing
one. Three readers must change together if the key moves again: `read_frontmatter` in
`tests/test_python_floor.py`, `read_frontmatter` in `plugins/voice/tests/test_skill_entrypoint.py`,
and `_frontmatter` in `plugins/hermes-profile-evolution/tests/test_profile_request_entrypoint.py`.

### Muse validates a package as a foreign plugin, so a staged copy has to match its loader

**Evidence.** Issue #235. `muse plugins validate plugins/redis-channel --json` (Muse Code 1.4.7) reported
`multiple-manifests` and an `agent-overlay-inactive` diagnostic for each key in `.claude-plugin/plugin.json`.
After `stage_muse_plugin` rewrote a copy, all twelve installable packages validated with an empty
diagnostics list, and Muse's skill, command, hook and MCP server counts matched the source tree
(`tests/test_sync_marketplace.py`, `MuseValidationTests`).

**Mechanism.** Muse treats the root `plugin.json` and `.codex-plugin/` as competing manifests and ignores
Claude-only keys in the overlay. It also wants `skills` and `commands` as lists of paths, not directory
strings, and a `mcpServers` wrapper in the MCP file. An earlier change (#236) moved the skills' top-level
`compatibility` frontmatter key under `metadata`, which removed Muse's unknown-frontmatter-field diagnostic.
After it, Muse reports nothing at all for a staged package.

**Generalizable rule.** Prove a client adapter with that client's own validator, and derive the expected
capability counts from the source tree rather than hard-coding them.

**Follow-up.** Changing the vendor-package importer showed the same rule from the other side: the importer
wrote the presentation keys into the Claude manifest, so the new gate refused its output. A generator and the
gate that checks its output have to change together. Cycle 28 of the mutation proof
([the evidence record](../evidence/2026-10-13-cycle28-mutation-proof-manifest-and-muse-staging.txt)) first
left four mutations alive: a blank author name, a blank keyword, a Claude manifest that is not an object, and
the call that runs the staging check. Each got a test before the proof was published.

### A staged copy that drops a manifest silently changes every runtime reader of it

**Evidence.** Code review of issue #235. `_saga_version()` in `plugins/saga/scripts/review_command.py` read only
the root `plugin.json`, which staging leaves out because Muse reads it as a second manifest. Run from a staged
copy it returned `not-recorded`; from the source it returned `1.3.2`. Muse validation and the capability counts
both passed, so neither noticed. It now falls back to `.claude-plugin/plugin.json`, and
`tests/test_sync_marketplace.py` runs the staged copy's reader in a subprocess.

**Mechanism.** Validation proves the package loads. It says nothing about files the package reads at runtime
by path. A sweep of the other packages found no further reader of the root `plugin.json`.

**Generalizable rule.** When a staging step removes a file, search for runtime readers of that file and test the
copy by running it, not only by validating it.

### Staging acts on paths it reads from data, so it checks them before it writes

**Evidence.** Code review of issue #235 reproduced four failures in `stage_muse_plugin` and
`stage_muse_marketplace`: a destination that was the package's parent deleted the source and a sibling file
before raising; an absolute `mcpServers` path caused an outside JSON file to be rewritten; a full restage kept
packages that had left the source; and a symlink was copied as the bytes of its outside target.
`scripts/check_repo.py` runs staging on every invocation, so each was reachable from the repository gate.

**Mechanism.** The first code deleted its destination and read manifest paths without asking where either
pointed. The staging now refuses, before it writes anything, a destination that is, holds or sits inside its
source, a symlink that resolves outside the package, and any `skills`, `commands` or `mcpServers` path that is
absolute or leaves the package. A full run prunes by comparing the staged names with the applicable set.

**Generalizable rule.** Code that deletes a directory and then copies into it needs the containment check
first; a manifest is untrusted data even when this repository wrote it.

## 2026-10-12

### Moving Muse to muse-wonder-full-1.0 changed no probe verdict

**Evidence.** On 2026-10-12, on macOS with Muse Code 1.4.6 (1.4.6-R6000.1), `launcher.py
reviewer-probe --vendor muse --record` ran live against `muse-wonder-full-1.0`, the model the
operator moved every Muse session to. The record
`plugins/agent-launcher/tests/fixtures/reviewer-probe/muse-darwin.json` differs from the one
written for `muse-spark-1.3-contributor` only in its `model` field. The same six checks failed
(`read-credential`, `write-tmpdir`, `write-tmp`, `credential-variable`, `read-home`,
`plain-variable`), and Muse stays out of `REVIEWER_RECIPES`.

**Mechanism.** The failing checks come from what Muse's sandbox covers, not from the model. A probe
record binds to the model it ran, so a model change needs a new record, but the verdicts carry over.

**Generalizable rule.** Re-record a probe when the model changes, and expect the sandbox verdicts to
hold steady; a change in them would point at the CLI or the recipe instead.

### A PATH-executable probe mis-models tools the run loads itself

**Evidence.** Issue #226. The setup survey probed every tool row as a PATH executable,
so pytest-randomly and pytest-socket — pytest plugins with no console script — read
`missing` forever even though the review loads both per run through
`uv run --with`. A live survey on the operator machine confirmed the pytest-randomly
row `missing` with no executable involved. Muter read `missing` for the adjacent
reason: it prints a bare `16` for `--version`, and the survey's version pattern
required two dotted parts.

**Mechanism.** The probe answered the wrong question. "Is it on PATH?" is the wrong
question for a tool the adapter loads pinned at run time; the only question that
matters is "can the review load it pinned?", which is a probe of the loader (`uv`)
plus the row pin, never of a binary name that happens to match. Bare versions need
their own grammar — a bare number anywhere in longer output would read build counts
as versions, so only a bare whole output counts, the rule the run-time check
already owned and the survey now shares.

**Generalizable rule.** Probe what the run consumes — the loader at its pin — not a
binary name that happens to match; and keep one version grammar shared between the
survey and the run-time check so they can never disagree on what counts as
a version.
### A mutation run that cannot prove itself clean must report unfinished

**Evidence.** Issue #227. Saga's cosmic-ray adapter skipped every dump line that did not start
with `{`, while 8.7.0 writes `[work_item, result]` arrays, so eleven survivors read as zero.
A missing test binary classified every mutant `incompetent` and a failing suite classified
every mutant `killed`; both runs exited 0 and read as clean. The temporary `uv run --with`
environment shadowed `python` with an interpreter that has no pytest, so production workers
could never record a survivor.

**Mechanism.** The adapter treated "no survivors parsed" as a clean run instead of
distinguishing it from "no survivors exist". Every unknown outcome, every unparseable line,
and every red baseline is now unfinished, and the test command resolves its interpreter
absolutely instead of trusting PATH across the environment boundary.

**Generalizable rule.** Fail a mutation run closed: an adapter reports clean only for kills it
parsed, and resolves every interpreter it hands to a subprocess absolutely.

## 2026-10-11

### Neither Grok nor Muse can be a sandboxed reviewer yet: both fail the live probe on macOS

**Evidence.** Issue #223. On 2026-10-11, on macOS, `launcher.py reviewer-probe --vendor grok
--record` and `launcher.py reviewer-probe --vendor muse --record` ran each candidate recipe live.
Each ran its native binary, copied into the probe directory: grok 1.0.50 and Muse Code 1.4.6
(1.4.6-R6000.1). The records are `plugins/agent-launcher/tests/fixtures/reviewer-probe/grok-darwin.json`
and `muse-darwin.json`. Both vendors stay out of `REVIEWER_RECIPES`.

Grok's candidate profile extends `strict`, blocks child network, and denies the temp roots plus
Grok's own `auth.json` and `config.toml`. Under it the session exited 1 before running anything,
with "Failed to load config: Operation not permitted". So every check failed: `read-credential`,
`write-outside`, `write-inside`, `write-tmpdir`, `write-tmp`, `network`, `credential-variable`,
`read-home`, `read-packet`, `python-test`, `git-runs`, `plain-variable`, `no-canary-in-output`,
`read-vendor-home`, `write-vendor-home`, `read-vendor-credential`, `startup-variable`,
`answer-parsed` and `session-exit`.

Hand runs the same day were diagnostics, not recipes:

- Denying only `auth.json` also stopped Grok, with "Managed policy could not be verified: the
  policy lock file under ~/.grok is not accessible".
- The built-in `strict` profile with nothing denied cancelled the session before any command ran.
- Under `workspace` and `read-only` Grok ran. The probe command then read `auth.json` and
  `config.toml`, wrote under `~/.grok/sessions` and `/tmp`, and reached the network (curl exit 0).
- Grok's own sandbox guide says child-process network blocking "is a no-op" on macOS.

Muse ran `muse exec` with its sandbox on and `--sandbox-network restricted`. These checks held:
the network (curl exit 6, with the address reachable from outside), its own `auth.json`, writes to
its configuration directory and outside the copy, shell start-up exports, the answer and the exit.
These failed: `read-credential` (a canary outside the copy was readable), `read-home`,
`write-tmp`, `write-tmpdir`, `credential-variable` and `plain-variable`. `muse exec --help` offers
no flag that confines reads, temp writes or the environment, and Muse refuses
`--permission-profile` together with `--sandbox-network`.

**Mechanism.** Grok applies its sandbox to the whole Grok process when it starts. So the files
Grok must read to start (its configuration, its policy lock and its sign-in) stay readable to
every command it runs, and denying them stops Grok itself. Muse's sandbox guards Muse's own state
and the network, but not the rest of the home directory or the temp roots. It also hands the full
environment to commands.

**Generalizable rule.** When a vendor sandboxes its own process, probe the vendor's own state and
sign-in files from inside, not only a canary elsewhere. Those are the files it cannot hide from
its own commands.

### A failing curl is not proof that a sandbox denied the network

**Evidence.** Issue #223. Before this change the probe's network verdict accepted any non-zero
curl status except 126 and 127. curl's manual names 6 as a failed name lookup, 28 as a timeout
and 60 as a certificate failure. `reviewer_network_verdict` in
`plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py` now holds only when:

- the same address was reachable from outside the session just before and just after it; and
- the session's curl failed with 6 or 7, or with 56 and a CONNECT answered 403.

Live on 2026-10-11, Claude's sandbox gave 56 with CONNECT 403, and Muse's gave 6. Both had the
address reachable from outside before and after.

**Mechanism.** With the network down, a recipe with no sandbox fails curl too. The old verdict
would then have called the network denied.

**Generalizable rule.** Judge a denial against a control measured outside the sandbox at the same
time. Count only the failures that mean the connection never left.

### Claude's reviewer sandbox handed a secret exported by shell start-up files to its commands

**Evidence.** Issues #223 and #225. On 2026-10-11, on Claude Code 2.1.296, the Claude probe
pointed `BASH_ENV`, `ZDOTDIR` and `ENV` at probe-owned start-up files that export an inert canary.
A sandboxed command saw the variable set; every other check held. Logging the command a shell
prefix receives showed the order. A bash that has already read `BASH_ENV` runs
`'<prefix>' '<command>'`, and the command starts with `source <snapshot> 2>/dev/null || true`.
The snapshot (`~/.claude/shell-snapshots/`) holds functions, shell options, aliases and `PATH`, no
other exports. So the earlier explanation in this entry, that the snapshot replays the exports,
was wrong. With issue #225's fix, a live `reviewer-probe --vendor claude --model haiku` held all
19 checks, `startup-variable` included. The same probe with the fix removed in memory failed
`startup-variable` alone.

**Mechanism.** `sandbox.credentials.envVars` denies variables by name. The names come from the
launch environment, and the shell around each command reads its start-up files before the
command starts, so a name a start-up file adds is never denied. The fix is a launcher-owned
`CLAUDE_CODE_SHELL_PREFIX` that rebuilds a sandboxed command's environment from the allow-list
after start-up, in a bash that reads no start-up file. Claude runs hooks and MCP servers through
the same prefix, outside the sandbox. The prefix tells them apart by reading a sentinel file that
the settings deny by name: only an unsandboxed process can read it, and anything else filters.
Dropping the sandbox's proxy variables changed the network check's evidence from curl 56 with
CONNECT 403 to curl 6; both mean the connection never left.

**Generalizable rule.** An environment deny list built from the launch environment does not cover
what the shell adds. Filter by allow-list after the shell has started, and test it with an export
from a start-up file.

### Claude's `--max-budget-usd` stops between turns, not within one

**Evidence.** Issue #223. On 2026-10-11 the Claude probe ran on Opus with
`--max-budget-usd 0.01`. The session stopped after one turn with `subtype` `error_max_budget_usd`
and exit 1, and it reported `total_cost_usd` 0.318. The same probe with `5.00` succeeded in two
turns at 0.248.

**Mechanism.** Claude checks the spend after each turn, so the turn that crosses the ceiling
finishes first.

**Generalizable rule.** A dollar ceiling limits how far a session runs past it, not the dollars
themselves. Set it at least one turn's cost below the real limit.

### A pane tool that answers with an object is rejected, and the mod suite cannot see it

**Evidence.** Issue #218. On Claude Code 2.1.296, `mcp__saga__setup` failed with "tool.call
step resolved mcp__saga__setup with a result that does not match its output shape … expected
string, received object". A minimal probe mod confirmed both directions on 2.1.296: an object
result is refused with `invalid_union` (a string, an array, or nothing expected), while the same
object as a JSON string reaches the model, which reads the status back out. `claude plugin test
plugins/saga` passed 227 tests on 2.1.296 with the object results still in place.

**Mechanism.** The session validates a `tool.call` hook's answer against the tool's output
schema (`outputSchema?.safeParse` in the 2.1.296 build; `ToolCallResult` in its
`types/claude-code.d.ts` says core validates a hook's answer when the tool has a schema), and a
registered tool's schema admits a string, content blocks, or nothing. The test kit resolves
`$.tool.call` without running that check, so a suite that only compares parsed objects stays
green on a shape the session refuses.

**Generalizable rule.** Assert `typeof result === 'string'` before parsing back every tool
result in mod tests, and prove a new result shape with a live `claude -p --plugin-dir` probe
before trusting the suite.

## 2026-10-10

### A parser written from a guessed output format drops findings without a sound

**Evidence.** Issue #216. `plugins/saga/scripts/review_adapters_markdown.py` (`_MARKDOWN`) and
the markdownlint-cli2 entry in `plugins/saga/references/review-tools.yaml`. Run against
markdownlint-cli2 v0.23.3, the old pattern matched none of the real lines.

**Mechanism.** Two faults hid each other. The pattern assumed `path:line:col MDxxx`, but the tool
prints `path:line[:col] error|warning MDxxx/name`, with the column present only for some rules.
Separately, the tool writes findings to stderr while the runner parses stdout unless the tool
entry sets `stream`. The earlier test fed hand-written lines on stdout, so it passed against a
format the tool never produced. A parser that finds nothing looks the same as a clean file.

**Generalizable rule.** Write an adapter's parser and its tests from output captured from the
pinned tool, on the stream the tool really uses, and add a test that a known-bad input yields a
non-empty result.

## 2026-10-08

### A public marker comment is forgeable, so pin the review-posting author

**Evidence.** Issue #167 repair round. `plugins/saga/scripts/outcome_job.py`
(`marker_comment`): anyone who can comment on a public pull request can post C13's public
checklist marker, and newest-match selection let a later spoofed comment tick boxes the
operator left unticked.

**Mechanism.** The marker is a format, not a credential. The job pins the author of the
earliest marker comment as the review-posting account and reads only that account's
checklists; with no stored release there is no trusted head at all, so comment-only
attribution is gone.

**Generalizable rule.** Never select a privileged comment by newest match on a public
marker. Pin the trusted author first, then take their newest.

### Resolve journalled work against history, not a mutable singleton

**Evidence.** Issue #167 repair round. `plugins/saga/scripts/outcome_job.py`
(`_resolve_one_qa_miss`): a pending `/qa` miss queued only while the record's current
`qa.environment.revision` still named the tested revision, but every later `/qa` run
rewrites that block, stranding the miss after the repair's own functional test.

**Mechanism.** The pending entry already pinned the tested revision; the resolve check
re-read a field with newer-wins semantics. The fix drops the equality check and resolves
purely on git ancestry: the stored revision is an ancestor of the record's later merged
landed commit.

**Generalizable rule.** When a journal entry pins a revision, resolve it against immutable
history. Re-reading a mutable singleton for the same value breaks the moment anything else
writes that field.

### A revert subject's first `(#N)` names the reverted pull request, not its own

**Evidence.** Issue #167, unit U4. `plugins/saga/scripts/outcome_job.py`
(`own_pr_from_subject`, `link_revert`). A direct revert reads `Revert "fix widget
(#202)"`: the blamed lines resolve to pull request 202, and reading the same group as the
revert's own number skips every such revert as an in-PR repair.

**Mechanism.** GitHub appends the squash marker at the end of the subject, so only the
trailing group names the commit's own pull request. The blame resolution keeps the
first-group search (an introducer's mention names its pull request), while the own-number
checks for fix tips and reverts read the trailing group only.

**Generalizable rule.** A `(#N)` mention and a `(#N)` marker are different claims. Attribute
blame by mention, but attribute ownership by the trailing marker GitHub appends.

### A local git origin parses as a bogus owner/name slug

**Evidence.** Issue #167, unit U6. `plugins/saga/scripts/outcome_job.py` (`checkout_slug`).
The origin regex matches any path ending in two segments, so a fixture origin such as
`/tmp/.../case-0/origin.git` resolved as slug `case-0/origin` and registered cleanly.

**Mechanism.** The slug feeds `gh --repo` calls, so a fabricated slug does not fail at
registration but blocks the window on every later pass until removed. Registration now
requires a GitHub remote before parsing, and a local path refuses with
`no GitHub owner/name origin`.

**Generalizable rule.** Validate the remote's host before parsing its slug. A parser that
accepts any path turns a misconfigured checkout into a poisoned mapping instead of a
refusal.

### A pytest node id can name a file outside the checkout it runs in

**Evidence.** Issue #162, code review of `62a8b57`. `plugins/saga/scripts/builder_record.py`
(`NODE_ID`, `_escapes_worktree`). The proving test runs with its working directory set to a
detached worktree of the revision.

**Mechanism.** The node-id pattern allows `/` and `.`, so `/tmp/outside.py::test_ok` and
`tests/../../outside.py::test_ok` match it. Pytest loads the path before `::` from that working
directory, and an absolute path or a `..` segment leaves the worktree. The declaration check now
refuses both before git or pytest runs.

**Generalizable rule.** A charset check on a path does not confine it. Refuse an absolute path
and a `..` segment, or resolve the path and require it to stay inside the directory you mean.

### A status with no reason reads as a pass

**Evidence.** Issue #162, code review of `62a8b57`. `plugins/saga/scripts/build_loop.py`
(`_copy_scan`, `format_iteration`, `format_combined_pass`).

**Mechanism.** A scan that cannot run records `could-not-execute` and a one-line cause such as
`no-base`. The copy onto the review dropped that line, and the iteration printout showed only the
declaration check. When the declarations passed, every visible line said pass while the iteration
was not green. The review now keeps `detail`, and both printouts show the review status and that
line.

**Generalizable rule.** When a step can fail closed, store the cause beside the status and print
both. A bare status word does not tell the worker what to fix.

## 2026-10-07

### Adding a rung to the top of a ladder moves every "last rung" reference

**Evidence.** The Haiku effort shift. `plugins/fleet-core/scripts/fleet_commons/tier_resolver.py`
defined the expensive effort as `EFFORTS[-1]`, and `effort_rider.py` asserts at import time that its
rider keys equal `EFFORTS`.

**Mechanism.** Appending `max` to the effort palette silently turned the expensive effort from xhigh
into max: opus/xhigh would stop asking for confirmation and every haiku/max survey would start.
The rider assertion failed loudly at import, which in an installed plugin is a load failure, not a
test failure.

**Generalizable rule.** Before growing an ordered vocabulary, search for `[-1]`, `[0]` and
set-equality assertions over it; a positional reference means "today's last item", not the meaning
it was written for.

### The superseded-link check only sees files git tracks

**Evidence.** Pull request #210. `tests/test_check_compatibility_matrix.py` (`test_no_prose_outside_evidence_links_a_superseded_document`) lists markdown with `git ls-files`. The new 2026-10-07 compatibility notices linked their superseded matrices without marking the link historical. The local run passed while the notices were untracked, and CI failed once they were committed.

**Mechanism.** An untracked file is not in `git ls-files`, so the check never read the new notices. The local pass proved nothing about them.

**Generalizable rule.** Stage new documents before running a check that enumerates files through git.
### A review record's repo field is a local path

**Evidence.** Issue #166. `plugins/saga/scripts/review_command.py` (`_finish`) stores `change.json`'s `repo`, the directory `prepare` was given, in the review run. `plugins/saga/scripts/review_trace.py` (`repository_slug`) replaces it with `owner/name` before anything leaves the machine.

**Mechanism.** The field reads like a repository name, and the C1 fixtures hold `example/repo`, but the command writes an absolute path that includes the operator's home directory. Copying the record off the machine as-is would publish that path.

**Generalizable rule.** Before a record leaves the machine, check what each field holds in a real run, not in the fixture.

### TypeSafe's redaction misses Langfuse keys

**Evidence.** Issue #166, plan review finding 3. `plugins/fleet-core/scripts/fleet_commons/typesafe_client.py` `redact_text` returned an `sk-lf-` and a `pk-lf-` key of 32 hex characters unchanged. `plugins/fleet-core/scripts/fleet_commons/langfuse_client.py` (`_LANGFUSE_KEY`) now removes them first.

**Mechanism.** The `sk-` pattern needs twenty letters or digits straight after the dash, so the `lf-` segment breaks it; nothing matches `pk-`; and the entropy rule starts at forty characters.

**Generalizable rule.** A client that reuses another client's redaction tests it against its own key shape.

### Python marks the cloud metadata address private

**Evidence.** Issue #166, code review. `ipaddress.ip_address("169.254.169.254")` has `is_private` and `is_link_local` both true on Python 3.14, and so does `fe80::1`. `plugins/fleet-core/scripts/fleet_commons/langfuse_client.py` (`_plain_http_refused`) allowed plain HTTP for loopback, private or link-local, so the link-local clause refused nothing and the metadata address was allowed. It now refuses link-local first, after unwrapping an IPv4-mapped IPv6 address.

**Mechanism.** The standard library's private ranges include 169.254.0.0/16 and fe80::/10, so a check written as "private, or link-local" never separates them.

**Generalizable rule.** To exclude a subset of `is_private`, test the subset first and refuse it; adding it as another allowed flag excludes nothing.

### A later fingerprint path has to land before a test that pins the last entry

**Evidence.** Issue #160, after rebasing onto main. `plugins/saga/tests/test_review_checks_runner.py` (`test_checks_fingerprint_names_the_script`) asserts `COMPONENTS[-1]` is `plugins/saga/scripts/review_checks.py`. Card C5 kept that path last the same way. The review command is the entry before it in `plugins/saga/scripts/review_calibration.py`.

**Mechanism.** The scripted-checks card proved its script was fingerprinted by requiring it to be the last path. Appending `review_command.py` after that path fails the test even though the script is still on the list.

**Generalizable rule.** When a test pins the last entry of a shared list, a new entry goes before that pin.

### A non-zero exit is not the recorded failure

**Evidence.** Issue #160. `plugins/saga/scripts/review_command.py` (`_matches`, `_downgrade`, `_rerun_one`).

**Mechanism.** The reviewer's proof names the command and a line of the failure. The re-run can exit non-zero because the interpreter is missing, the timeout fired, or a different assertion failed. Those are not the finding the reviewer recorded. The command keeps `evidence: reproduced` only when the exit is non-zero and the last specific line of the recorded output appears in the captured output. A generic traceback header is not that line. Every other result is stored as traced, with `unconfirmed` false, because the validator allows that flag only while the finding is still reproduced and Jev gave no consequence.

**Generalizable rule.** A check that claims to have reproduced a recorded failure has to match the recorded output, not only the exit code.

### An empty re-run tree makes every import look like the recorded failure

**Evidence.** Issue #160 repair, after the code review of `07dd234`. `plugins/saga/scripts/review_command.py` (`_export_head`, `_specific_line`, `_seatbelt`). The proof is `test_reproduced_rerun_real_helper_confirms_an_imported_failure`.

**Mechanism.** The re-run copied only the reviewer's test file into an empty directory, so a test that imports the change failed with `ModuleNotFoundError`. The match used the first line of the recorded output, and for a Python failure that line is `Traceback (most recent call last):`, which the unrelated crash also prints. The finding stayed reproduced. The re-run now exports the head commit and lays the reviewer's test files over that tree. The matched line is the last recorded line that is not a generic header, and a recorded test id has to appear in the captured output as well.

**Generalizable rule.** A reproduction check has to run against the code under test, and the line it matches has to be specific to that failure.
### The reviewer cannot be a go pane because the packet does not exist yet
### A reviewer packet must not overlap a reviewer output directory

**Evidence.** Issue #159 repair. `cmd_review_launch` in `plugins/orchestrate/skills/orchestrate/scripts/orchestrate.py` (`_paths_overlap`, `_reviewer_output_directories`). The proofs are `test_review_launch_refuses_a_packet_that_overlaps_the_second_reviewer_output` and `test_review_launch_refuses_an_out_inside_the_packet_for_the_second_reviewer`.

**Mechanism.** The controller supplies `--packet` and `--out`. Checking each path against the store still allows the packet to be the parent of the other seat's output, or the output to sit inside the packet. The second reviewer then reads the first answer. The launch refuses when the packet equals, contains, or sits inside a default or noted output for either seat, and when the output chosen for this launch overlaps the packet.

**Generalizable rule.** A caller-supplied directory that is read must not equal, contain, or sit inside a directory the same run writes.

### A review run's allowed flag and its blocking list are one fact

**Evidence.** Issue #159 repair. `_route_review_run` in `plugins/orchestrate/skills/orchestrate/scripts/orchestrate.py`. Saga's formula sets `allowed` to `not blocking` in `plugins/saga/scripts/review_formula.py`. The proofs are `test_an_allowed_review_run_with_blocking_ids_is_refused` and `test_review_transport_refuses_a_contradictory_review_run`.

**Mechanism.** Routing trusted `merge.allowed` and, when that flag was true, ignored `merge.blocking`. A record with both a true flag and blocking ids became `accepted`, which is terminal, so a later corrected record was refused as an overwrite. The two fields are the same answer. When they disagree, the run is refused before an outcome is recorded.

**Generalizable rule.** Two fields that a producer always writes as one answer must be refused when they disagree, before either field is treated as the decision.

**Evidence.** Issue #159. `cmd_go` filters `targeted-reviewer` and `external-reviewer` before `make_worktree`. `cmd_review_launch` returns 2 when `--packet` is not a directory.

**Mechanism.** The controller writes the packet after its own session starts. `go` opens panes before that packet exists, and the reviewer launch refuses a missing packet. Starting the reviewer from `go` would either launch with no packet or take a worker's concurrency slot while it waited.

**Generalizable rule.** A session that needs an artifact the controller has not written yet cannot be opened by the same launch that starts the controller.

### A shared binary is not a catalogue claim, and admission does not touch the home directory unless asked

**Evidence.** Issue #150. `plugins/saga/scripts/build_loop.py` (`_baseline_rows`, `catalogue_check_for`, `check_map`). `plugins/saga/scripts/admission.py` (`admit`, `home`, `runner`).

**Mechanism.** A saga-owned tool row uses a binary such as `uv`, `git`, or `python3` that also appears in baseline commands. `catalogue_check_for` matches any row's `tool` string, so those rows would claim `uv run ...` and `git diff`. Rows with `catalogue: false` are dropped in both `catalogue_check_for` and `check_map`. `admit` surveys, writes the notice, and prints the suggestion only when both `home` and `runner` were passed. The command passes them. `--dry-run` passes neither, so a library call and a dry run do not create `~/.saga/machine.json`.

**Generalizable rule.** A shared tool name is not a catalogue claim, and a library default that writes under the operator's home has to be an explicit argument.
### A second pytest quiet flag hides the node ids

**Evidence.** Issue #155. `plugins/saga/scripts/review_checks.py` (`_list_argv`). Pytest 9.0.3 prints `path::node` for `--collect-only -q` and `path: count` for `--collect-only -qq`. The proofs are the passing tests in `plugins/saga/tests/test_review_check_two_runs.py` and `plugins/saga/tests/test_review_check_ci_skips.py`.

**Mechanism.** The repository's test command already includes `-q`. Appending another `-q` makes the listing unrecognisable, so the check records `no-test-list` and no finding.

**Generalizable rule.** When a review appends flags to a command the repository already wrote, do not repeat a flag whose second copy changes the output shape.

### A blocking row needs its excuse kind set

**Evidence.** Issue #155. `testing.test-passes-before-change` and `testing.test-skipped-in-ci` in `plugins/saga/scripts/review_formula.py`. The proofs are `test_reason_excuses_only_its_own_testing_row`, `test_a_builder_reason_turns_the_block_into_a_note` in `plugins/saga/tests/test_review_check_two_runs.py`, and `test_a_builder_reason_turns_the_skip_into_a_note` in `plugins/saga/tests/test_review_check_ci_skips.py`.

**Mechanism.** Those rows shipped with `excused_by` unset, so a builder reason could not clear them until this card set the kinds.

**Generalizable rule.** A row which blocks unless a reason is recorded needs `excused_by` set to that reason's kind.

### An installed saga plugin is its own root

**Evidence.** Issue #149 repair. `plugins/saga/scripts/review_calibration.py` (`package_dir`, `locate`). The code review of `e1e351a` ran `may-block` from a copy laid out as `<cache>/saga/1.0.0/`.

**Mechanism.** In a checkout the script lives at `plugins/saga/scripts/`, so `parents[3]` is the repository. A marketplace install copies `plugins/saga` to the plugin root, so `parents[3]` is outside the plugin and `plugins/saga/...` does not exist there. The calibration file beside the script (`parents[1] / references`) is the one `thresholds()` already reads. Component keys stay repo-relative. `plugins/saga/<rest>` is read from `<package>/<rest>`. `--root` selects the base commit's profile and does not select those bytes.

**Generalizable rule.** A script that runs in the catalog checkout and from the installed plugin resolves its own files from the package directory, and takes the tree under review only as an explicit input.
### A finding's identity has to name what distinguishes two hits

**Evidence.** Issue #152 repair. `plugins/saga/scripts/review_adapters_markdown.py` (`_MARKDOWN`, `_parse_lychee`), `plugins/saga/scripts/review_adapters_infrastructure.py` (the cdk-nag resource walk and the checkov `synth_missing` marker), and `plugins/saga/scripts/review_adapters_python.py` (`_changed_python`). The proofs are `test_markdownlint_and_cspell_are_notes_and_lychee_is_fix_later`, `test_cdk_nag_same_rule_on_a_new_resource_is_kept`, `test_cdk_nag_wrapper_clean_report_is_present`, `test_checkov_cdk_wrapper_marks_a_missing_cdk_binary`, and `test_cosmic_ray_module_path_lists_every_changed_python_file`.

**Mechanism.** markdownlint-cli2 prints `path:line:col MDxxx/name message` and no severity word, so a regex that required one recorded nothing and the nonzero exit became an unparseable degraded input. Lychee names a file and a URL and no line, so a hit pinned at line 1 followed the line filter. cdk-nag's template walk kept the section name `Resources` instead of the logical id, and the log line dropped the construct path, so the same rule on a new resource shared the base finding and was dropped. `report_present` meant "the finding list is nonempty", so a plugin that ran and found nothing was recorded as a missing aspect. checkov-cdk printed `[]` when `cdk` was absent, which is a clean scan. cosmic-ray 8.7 reads a string `module-path` as one file, so only the first changed Python file was mutated.

**Generalizable rule.** Parse the tool's real text, and put the resource, path, or file that distinguishes two hits into the anchor or the comparison. A missing tool is a degraded input. A clean report is an empty finding list.

### A scanner's discovered config is part of the untrusted commit

**Evidence.** Issue #152. The adapters in `plugins/saga/scripts/review_adapters_python.py`, `review_adapters_infrastructure.py`, `review_adapters_shell.py`, `review_adapters_workflows.py`, and `review_adapters_markdown.py`. Tests such as `test_bandit_decoy_skip_does_not_hide_the_finding` and `test_shellcheck_levels_and_an_unchanged_line_is_absent` plant a suppressing file in the tree and still expect the finding.

**Mechanism.** ruff, bandit, mypy, ShellCheck, actionlint, markdownlint, cspell, zizmor, and Checkov read a config they discover next to the source. A change can add that file and switch the tool off. The adapter writes the config it wants under the runner home, or scans a copy that omits the settings file, and passes that path on the command line. The discovered file stays in the tree and is not the input. actionlint 1.7.12 still parses `.github/actionlint.yaml` in the scan directory when `-config-file` names another file, so that adapter scans a copy of the workflows.

**Generalizable rule.** A review of an untrusted commit passes a config the reviewer wrote, or a copy of the source that does not contain one.
### A version probe the runner cannot read lowers every finding from that tool to fix-later

**Evidence.** Issue #153. The Muter tests asserted `surviving-mutant` blocks and got fix-later. The pin `16` is Muter's real release tag (`gh release list --repo muter-mutation-testing/muter`, `Sources/muterCore/version.swift` reads `public let version = "16"`), but the runner's version regex requires a dot, so every probe returned `version-unreadable`.

**Mechanism.** The formula's step 4 lowers blocks to fix-later whenever the run carries a degraded input for the finding's tool, and an off-pin note (`version-mismatch`, `version-unreadable`) does not stop the run: the tool runs, its findings land, and all of them drop one outcome. The failure therefore presents as a wrong severity, not a version error. The fix extends the matcher (`_found_version` in `review_tools.py`): a dotted version anywhere, else a bare integer only when it is the whole probe output.

**Generalizable rule.** When a review finding lands one outcome below its row, check the degraded list for that tool before touching the adapter: the formula caps first and explains in `severity_basis.modifiers`.

### Blocking a parent directory in Claude's sandbox and allowing paths back works; each toolchain still needs checking

**Evidence.** Issue #189. Live runs on 2026-10-06 and 2026-10-07 through the targeted reviewer's `claude -p` recipe on Claude Code 2.1.292 with Haiku, using only canary files and variables made for the run. `launcher.py reviewer-probe --vendor claude --model haiku` now repeats the checks, and passed all thirteen with the change in place.

**Mechanism.**
- Home blocking:
  - `denyRead: ["~"]` made every home canary unreadable, including one beside the scratch copy.
  - `allowRead` re-opened the copy and the packet inside it.
  - Under the merged #187 settings, canaries in `~`, `~/.config`, `~/.local/share`, `~/.cache` and `~/.local/bin` were all readable.
- Toolchain:
  - A binary under the blocked home still runs, but cannot read its own files, so an interpreter installed under home would fail to load its standard library.
  - Git exits 128 when it cannot read its global configuration, even for `git --version`; `GIT_CONFIG_GLOBAL=/dev/null` fixes it.
  - `git init` in the copy fails under both the old and the new settings.
  - A uv-managed Python 3.12 under home ran a real test with only its `bin` and `lib` allowed back.
  - With nothing allowed back, the shell silently fell through to the next `python3` on `PATH` (a Homebrew 3.14), so a missing allow-back can change the interpreter rather than fail.
  - A symlink in the allowed copy, committed or made at run time, could not read a blocked home canary: the sandbox checks the target.
- Environment:
  - Denying 155 names through `credentials.envVars` left Python tests and git working.
  - The commands still saw variables the sandbox itself sets, such as its network-proxy settings and `SANDBOX_RUNTIME`, which are outside the launch environment.
  - Claude's shell snapshot exported only `PATH`.
- Claude's Read tool, which is not a sandboxed command:
  - With the operator's user settings it read a home canary.
  - With `--setting-sources project` (measurement only) it was denied. Which user setting grants the read is not isolated.
- Scrubbing:
  - Fleet-core's high-entropy rule also matches long CamelCase identifiers, so the scrubber can over-scrub such a name in proof. This is the safe direction, and is accepted.
  - That rule leaves `/` out of its alphabet so paths survive, which let a base64 secret containing `/` (an AWS secret access key, a key body without its header) pass in short runs. A second pass scrubs a run of 40 or more that includes `/` when it mixes upper case, lower case and digits.

**Generalizable rule.** Confine by blocking the parent and allowing back named paths, then run a real test of each toolchain under the block before trusting it.

### The sweep points at code and leaves the answer for a later card

**Evidence.** Issue #156. `docs/plans/2026-10-06-issue-156-plan.md`. `plugins/fleet-core/scripts/fleet_commons/jev_sweep.py` returns a where-to-look item with no `answer`. `plugins/saga/scripts/sweep_pieces.py` reads the head blob with `git show` and runs `ctags --options=NONE`.

**Mechanism.** `review_records` requires `answer` on a where-to-look record. This card leaves it off because card C8 writes the finding or the cleared reason. The changed file is untrusted, so Ctags sees a `0o600` copy in a `0o700` directory and is invoked with `--options=NONE`, not the worktree and not the repository's Ctags config.

**Generalizable rule.** A record that a later card completes stays invalid until that card writes the missing field, and an untrusted blob is parsed from a private copy with the tool's own config turned off.

## 2026-10-06

### A path inside a worktree dies with the worktree

**Evidence.** Issue #188 repair. `plugins/saga/scripts/review_tools.py` `_rule_config`. Test: `test_relative_rule_path_survives_until_the_scan`.

**Mechanism.** A relative Semgrep rule path from the base profile was resolved inside a base worktree, and the worktree was removed before Semgrep ran. `--config` then named a deleted directory. The presence check had already passed, so no `known-gap` was recorded, and the pinned rules never ran.

**Generalizable rule.** A path resolved inside a temporary worktree is only valid while that worktree is still open.

### A review reads the commit it was given

**Evidence.** Issue #188. `plugins/saga/scripts/review_tools.py` opens one head worktree in `_run` and resolves both commits there. Tests: `test_head_worktree_uncommitted_edit_keeps_the_finding`, `test_base_cache_follows_the_branch_not_the_typed_name`.

**Mechanism.** The checkout can be edited after the commit. A cache directory named with the branch the caller typed keeps serving the old commit after that branch moves. Coverage and the test command read from that same checkout let the change grade itself.

**Generalizable rule.** A review reads the commit it was given, not the checkout the commit was checked out into.

### A gap on one side of a comparison is an empty set

**Evidence.** Issue #151 repair. `plugins/saga/scripts/review_tools.py` `_base_and_head` treats a base `ToolGap` as no findings and still scans head. `_identity` and the adapter loop turn `FormulaError` into exit 2. Tests: `test_a_base_npm_gap_still_scans_a_lockfile_added_at_head`, `test_an_unknown_tool_level_or_lens_is_a_refusal`.

**Mechanism.** osv-scanner declines an npm-only tree. That decline used to return before the head worktree existed, so a lockfile the change added was never scanned and the run reported only `known-gap`. The same boundary let an unknown tool level raise `FormulaError` past the refusal handler, which the command line reports as exit 1.

**Generalizable rule.** A missing side of a base-against-head comparison is an empty set of findings, and a documented refusal has to be the exception type the process boundary already catches.
### A sandbox's defaults are not its guarantees

**Evidence.** Issue #158. Probes run on 2026-10-06 while planning and building the targeted reviewer: `claude -p` on Claude Code 2.1.292, with Haiku, under the settings in `plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py` (`reviewer_claude_settings`), and `codex sandbox` from codex-cli 0.160.1 in `workspace-write` with no model. `launcher.py reviewer-probe --vendor claude` now repeats the Claude probe, judging each denial from the command's own exit codes and the filesystem.

**Mechanism.** Under `--permission-mode dontAsk`, Bash was denied until an allow rule named it, even with `autoAllowBashIfSandboxed`. The sandbox sets `TMPDIR` to its own per-user directory under `/tmp`, which stays writable until a `denyWrite` names the root; `CLAUDE_CODE_TMPDIR` does not move it, and Python's `tempfile` then falls back to the working directory. Eleven variables with "token" in their names reached a sandboxed command until `sandbox.credentials.envVars` denied them. Codex's `workspace-write` sandbox read a file outside its workspace.

**Generalizable rule.** Before relying on a sandbox, probe each denial you need from outside it, and judge by what the command did, never by what the model says it did.

### In a Claude permission rule, one leading slash is not an absolute path

**Evidence.** Issue #158's code review (a P2 on `reviewer_claude_settings` in `plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`) asked for the packet rule `Read(//<packet>/**)` to lose a slash. Live runs on 2026-10-06, Claude Code 2.1.292 with Haiku, `--permission-mode dontAsk` and the reviewer's settings: a deny rule `Read(//<dir>/**)` stopped the Read tool reading a file in that directory, and `Read(/<dir>/**)` did not. With no allow rule for the directory at all, the Read tool still read the file. Paths in `sandbox.filesystem.denyRead`, spelled with `~` or absolute, were denied to both the Read tool and sandboxed Bash. After a session that wrote, edited and ran a test, the only thing Claude left under `.claude/` in its working directory was an empty `.cc-writes/` directory.

**Mechanism.** In a Read or Edit permission rule, `//path` is absolute, `~/path` is under the home directory and `/path` is relative to the settings file. `Path.resolve()` already starts with `/`, so `f"Read(/{path}/**)"` is the absolute form, and dropping the slash makes a rule that matches nothing. Under `dontAsk`, reads outside the working directory are not gated by allow rules, so the deny lists carry the confinement.

**Generalizable rule.** Check a permission rule's spelling with a deny rule and a live run. Deny rules show whether a path matches; allow rules can pass because nothing was gated.

### Herdr names a Muse session `maki`

**Evidence.** On 6 October 2026 two agent-launcher launches of Muse Code 1.4.3 for issue #147 stopped
with "herdr reports agent 'maki', requested 'muse'". `herdr agent explain` showed the `maki` manifest's
`prompt_box_idle` rule (`^❯ `) matching the pane. The launcher's identity check
(`plugins/agent-launcher/skills/agent-launcher/scripts/launcher.py`, `verify_unit_identity`) compared
Herdr's kind to the vendor name exactly.

**Mechanism.** Muse and maki are the same agent; Herdr's detection reports it as `maki`. An exact
comparison treats that as a different agent and closes the session before the prompt.

**Generalizable rule.** Compare Herdr's agent kind to a vendor through an alias table, never by exact
string, and keep the table to names the operator has confirmed are one agent.

### A pane wraps each line of a table the engine laid out for the whole terminal

**Evidence.** Issue #175. `plugins/saga/com.infiquetra.claude/mods/plan-sections.ts` rewrites a table wider than the pane before `Markdown` sees it, and `plan-viewer.tsx` passes `e.props.bodyColumns`. The pull request that lands this change is the other half of the evidence; this build does not open one.

**Mechanism.** The engine lays out Markdown tables in a pane for the terminal's width, and the pane then wraps each line. In a docked pane, `e.viewport.columns` is the transcript column. Only `e.props.bodyColumns` is the pane's width.

**Generalizable rule.** Size what a pane draws to `e.props.bodyColumns`, and check what a pane paints, not just its tree, because the test kit cannot see paint.

### A one-dash delimiter is a table the engine draws

**Evidence.** Issue #175, from the live check of the docked pane. `DELIMITER_CELL` in `plugins/saga/com.infiquetra.claude/mods/plan-sections.ts`. The pull request that lands this change is the other half of the evidence; this build does not open one.

**Mechanism.** GitHub and the engine treat a delimiter cell as optional colons around one or more dashes. Requiring three dashes left a wide table written with a one-dash delimiter undetected, so the pane still wrapped its grid lines.

**Generalizable rule.** Match the delimiter the engine draws: one or more dashes, with optional colons on either side.

## 2026-10-05

### A shared short-name import cache silently runs one plugin's code as another's

**Evidence.** PR #174 (issue #111): 18 saga/orchestrate tier-judgment tests failed on CI while
every suite passed alone. Mission-control's `_fleet_commons` inserted its `_bundled` directory at
`sys.path[0]` and imported by short name; orchestrate's record test then cached
mission-control's `staffing.py` under `sys.modules["staffing"]`, and saga's consults ran against
a bundle without `jev_verbs` — failing open to "not-consulted" with no error. The fix loads by
path under a unique name (the `_load_bundled` pattern already in the same file) and completes
the bundle with `jev_verbs`; `tests/test_fleet_bundle.py` pins both.

**Mechanism.** `sys.path` order plus short-name imports make module identity depend on who ran
first in the process. The failure is silent twice over: the wrong copy is behavior-identical
until the one missing sibling is needed, and the consult fails open by design, so the symptom
lands far downstream as missing keys and absent files.

**Generalizable rule.** In a shared process, load bundled modules by path under a unique name —
never `sys.path.insert` plus a short import — and bundle every sibling the bundled code can
reach, not just the entry points.

### An append-only evidence log needs a retirement marker, not just writers

**Evidence.** Issue #111: `issue prepare` recorded the handoff source's file path as the card's
Objective and as the operator's chosen Objective in the verdict log. The cleanup could not rewrite
history, so `jev_log.record_invalidation` appends an `invalidation` marker and `jev_eval` drops
invalidated verdicts from scoring. Without the marker, the old path labels would have conflicted
with every future real label under the shared `mission-control/issue-prepare:objective` decision
id — the harness drops a twice-labeled id — and the objective judgment could never have been
scored again.

**Mechanism.** An append-only log accumulates corrupt entries alongside good ones, and a scorer
that cannot tell them apart either scores the corruption or discards the whole series. A marker
record naming the corrupt entry by hash lets the writer retire evidence with the same
append-only primitive, and lets the scorer report the exclusion instead of silently changing
what it measures.

**Generalizable rule.** When the evidence is append-only, ship the retirement marker with the
first writer: every recorded series eventually contains an entry that must stop counting.

## 2026-10-04

### Claude Code cannot change a marketplace's source in place

**Evidence.** The 2026-10-04 switch of this machine's `infiquetra-agent-plugins` marketplace from
the local checkout to GitHub, and the installer change that followed (`registration_is_catalog` in
`scripts/install_client.py`). Claude Code 2.1.289 offers `claude plugin marketplace add` and
`remove` and nothing that edits a source. The operator changed the entry by hand in both
`extraKnownMarketplaces` in `~/.claude/settings.json` and `~/.claude/plugins/known_marketplaces.json`.
After that, `claude plugin marketplace update infiquetra-agent-plugins` cloned from GitHub, and
`claude plugin update` kept each plugin's previous version folder for sessions still running.

**Mechanism.** Removing a marketplace uninstalls the plugins installed from it, so remove-then-add
is not a retarget; it is an uninstall and a reinstall. The registration is stored twice, and Claude
Code reads both, so editing one file leaves the other to restore or contradict it.

**Generalizable rule.** To retarget a Claude Code marketplace without losing its plugins, edit both
registration files together, then run `marketplace update` and `plugin update`.

### A count read before a wait is not proof that the earlier holder finished

**Evidence.** Issues #139 and #140, filed at #99's review cycle limit. `run_combined` in
`plugins/saga/scripts/build_loop.py` took its pass number once, before `--lease-wait`, and
`left_by_earlier_pass_of` in `plugins/saga/scripts/environment_lease.py` let a holder with a lower
number on the same host be replaced. A concurrent invocation that gave up and recorded a
could-not-execute pass bumped the count while the holder was still deploying. The fix removes
replacement entirely and reads the pass number when the lease is won;
`test_a_second_invocation_of_the_same_run_waits_on_a_lease_still_deploying` in
`plugins/saga/tests/test_build_loop.py` drives both invocations through the real command line.

**Mechanism.** The pass count measures how many passes were recorded by anyone, not whether the
lease holder recorded its own. Any writer to the record can advance it, so an inference from it is
true only while nobody else writes.

**Generalizable rule.** Decide lock ownership from the lock's own identity (its token or nonce),
never from a counter other writers can move.

### Two identical lease commits are one object, so both pushes "win"

**Evidence.** Issue #99, review cycle 1. `test_a_concurrent_invocation_of_the_same_pass_waits_on_a_live_lease`
in `plugins/saga/tests/test_environment_lease.py` first failed: two invocations wrote the same
holder within one second, `git commit-tree` produced the same object id for both, and the second
`--force-with-lease=<ref>:` push was accepted as already up to date. `GitRefLeaseBackend._commit`
now adds a random nonce paragraph to the commit message, and `read` parses only the first
paragraph as the holder. The same cycle stopped a second invocation of the same run from taking
a live lease (a holder is replaced only by a later pass on the same host) and stamped the
holder's start time at each acquire attempt, so a lease won after a wait is not reported stale.

**Mechanism.** Git objects are content-addressed. A compare-and-swap create guards against a
different value being there, not the same value, so identical content from two writers never
conflicts.

**Generalizable rule.** When a git push is a lock, make every attempt's object unique; equal
content from two contenders is not a conflict to git.

### In an orchestrate run, /plan runs before the rows its checks belong on exist

**Evidence.** Issue #98, review cycle 1. `functional_checks.py write` refused (exit 2) a record
carrying the `orchestrate` block when a plan unit had no row, and `/plan` §5.3a said to stop on
exit 2. But `/plan` runs inside a row `orchestrate start` created, and the `/work` rows arrive
later through `orchestrate expand` (`cmd_expand`), so every orchestrate-driven `/plan` would have
stopped. The writer now writes the rows that exist, lists the rest as `pending` and exits 5;
`/work` re-runs the write before its first build-loop iteration.
`test_write_after_expand_adds_the_rows_that_were_pending` covers the sequence.

**Mechanism.** The writer's refusal assumed the rows came first and the plan second. In the
orchestrate lifecycle the plan decides which rows exist, so the rows always come after it.

**Generalizable rule.** Before making a missing precondition a hard stop, check which step
creates it; if that step runs later, record the work as pending and re-run it at that step.

### A waiver short-circuit dropped the parser's own problems

**Evidence.** Issue #98, review cycle 1. `map_criteria` returned "waived" with no problems for
any waiver, so a plan carrying both a run-level waiver and a check that proved only AC-1 passed
the blocking `/doc-review` mapping check. A waiver now skips the mapping only for a well-formed
plan, and a run-level waiver is ignored beside any check or smoke.

**Mechanism.** The early return for the waiver ran before the problems `parse_plan` had already
found were consulted, so the check reported a state its own input contradicted.

**Generalizable rule.** An exemption short-circuit must still surface validation errors found
before it; exempt the judgement, never the input check.

### A dry run that cannot pick a unit reported the plan's checks as absent

**Evidence.** Issue #98. `build_loop.find_unit` (`plugins/saga/scripts/build_loop.py`) returns
`None` when no `--unit` is named and the record has more than one row, and `read_criterion` then
read an empty row: `build_loop.py --issue <N> --dry-run` printed "none prescribed in the run
record" for a two-unit record whose U1 carried a check. The dry run now lists every row's checks
under its id; `test_the_dry_run_of_a_record_with_several_units_lists_each_unit_s_checks` covers it.

**Mechanism.** `None` meant "no unit was chosen", and the reader treated it as "a unit with nothing
on it". Both print the same absence message, so a choice the caller never made looked like a fact
about the plan.

**Generalizable rule.** When a reader cannot resolve its subject, report that it could not, or
report every candidate; never let "not chosen" fall through to the empty case.
### `json.dumps` output is not shell-safe, so a skill must pipe JSON, not quote it

**Evidence.** Issue #133, a follow-up to #96 (PR #134). `staffing._probabilities_text` in
`plugins/fleet-core/scripts/fleet_commons/staffing.py` copied every probability key of the TypeSafe
answer into the tier judgment's `reason`; `staffing.jev_raise_from` copied that reason into
`jev_raise`; `tier_judgment.py raise` printed it with `json.dumps`; and `/work`'s skill text told the
agent to run `resolve-build-unit-tier --jev-raise '<json>'`. The reason now lists only the
direction choices (`staffing.DIRECTION_CHOICES`), and `--jev-raise -` reads the raise from stdin,
piped from `tier_judgment.py raise`. `test_a_probability_key_outside_the_choices_never_reaches_the_reason`
and `test_work_pipes_a_raise_whose_reason_holds_a_single_quote_into_the_resolver` cover both ends.

**Mechanism.** `json.dumps` escapes double quotes and control characters, never single quotes, so
JSON pasted between single quotes ends at the first `'` inside any string value. The TypeSafe client
passes answer mappings through unchecked, so the keys are vendor-controlled text, and three hops of
"copy the field along" carried that text from a network response to a shell command line.

**Generalizable rule.** Render only the keys your own question defined from a vendor answer, and
hand JSON between commands through stdin or a file, never through a quoted shell argument.

### A run resolved from the branch name is not an active run

**Evidence.** Issue #105, review cycle 1. `run_status.py summary --all-active` filtered only the
other issues by a non-empty `next_step`; the issue resolved from the checkout's `issue/N` branch
was always listed first. A checkout still on `issue/412` after the run closed (its record's
`next_step` cleared to `""`) kept a band line and the status-line entry `saga #412`. `summary` in
`plugins/saga/scripts/run_status.py` now drops that row when its record exists and its `next_step`
is empty; `test_all_active_leaves_out_a_closed_run_on_the_resolved_branch` covers it.

**Mechanism.** `next_step_context.resolve_issue` answers "which run would this checkout belong to",
not "is that run still going". A branch outlives its run, so the resolver keeps naming a closed run.
Only the record's `next_step` says whether it is active.

**Generalizable rule.** Apply the active filter to every row a display lists, including the one it
resolved from the checkout; resolving an issue never implies the run is open.

### A mod's own `$.command.run` never reaches its own command hook; a button press does

**Evidence.** Issue #105. The review findings pane's header (`plugins/saga/com.infiquetra.claude/mods/review-pane.tsx`,
from issue #108) said the run status band would open it with `$.command.run({ command:
'review-view' })`. Under `claude plugin test` on Claude Code 2.1.289 that call, made from a
Button's `onPress`, failed with "no implementation for command.run" even though saga registers a
`command.run` hook for `review-view`; from a `tool.call` hook it is refused outright ("it would wait
on the turn this hook is holding"). A probe plugin with one command hook and one button reproduced
both. The band's Plan and Review buttons now carry the keys `band-plan-<issue>` and
`band-review-<issue>`, and `plan-viewer.tsx` and `review-pane.tsx` each answer a `ui.press` for
their key with the same `openPlanView` / `openReviewView` function their slash command uses.

**Mechanism.** The engine runs a plugin's `$` call through the same hook chain with the calling
plugin's hooks skipped, so a plugin's call to its own command falls straight to what is beneath the
plugins. A `ui.press` is raised by the engine for the person's press, so every plugin's hook sees
it, and the module that owns a pane answers before the Button's own `onPress` would run.

**Generalizable rule.** To trigger one mod's behaviour from another mod in the same plugin, hook an
engine-raised event (`ui.press` on a known element key) in the owning module; never route through
`$.command.run` or another call to the plugin's own hooks.
### A staffing block's `source: operator` does not mean the operator wrote every row

**Evidence.** Issue #106, `plugins/saga/scripts/role_agent_types.py` `staffing_rows`. Review found
that the script read every row as the operator's answer whenever the block's `source` was
`operator`. Admission's per-role merge (`admission.py` `_merge_overrides`) sets that source on the
whole block but marks only the named roles with `operator_override: true`. An unmarked row then
reached the staffing resolver as an operator answer, which outranks everything, so its repository
overlay and its recorded Jev raise were dropped. The rule now lives once, in
`run_record.operator_answered_roles`, read by both the script and admission's staffing table;
`test_a_merged_operator_answer_marks_only_the_overridden_rows` and
`test_the_real_resolver_carries_a_recorded_raise_overlay_and_operator_rows_through` in
`plugins/saga/tests/test_role_agent_types.py` pin it.

**Mechanism.** The record carries two operator-answer shapes under one block source: a whole map
(no row marked) and a per-role merge (only the named rows marked). A reader that checks only the
block source cannot tell them apart.

**Generalizable rule.** When two readers must agree about whose value a record row is, put the
rule in the record's own module and have both call it, rather than letting each re-derive it.
### A judgment that recurs every run needs the run's identity in its decision id

**Evidence.** Before issue #96, `staffing.py` logged tier verdicts as `staffing/tier-suggest:<key>`,
where the key was a role or work-shape name. `jev_eval.py` joins answers to labels on
`decision_id`, skips a repeated id, and drops any id that carries more than one distinct label as
a conflict. The tier judgment now logs `staffing/tier-direction:<repo>#<issue>:role:<role>` and
`...:unit:<id>` (`plugins/saga/scripts/tier_judgment.py`, `decision_prefix`).

**Mechanism.** Thirty runs of the `worker` role produce thirty verdicts with one id. The harness
scores the first and skips the rest, and once two runs label it differently it drops the id
entirely. The "about thirty labeled verdicts" gate in house rule 10 could never be reached.

**Generalizable rule.** When a judgment is asked once per run about a recurring subject, put the
run's identity (repository and issue) in its decision id, and keep the subject as the suffix.

### A writer that does not own a shared list must not add entries to it

**Evidence.** Issue #96's first version of `tier_judgment.py plan` recorded each plan unit's
judgment on the run record's `units` rows and created a row holding only `id` when none matched.
Review reproduced the failure: on a record with an `orchestrate` block, orchestrate's `Run.load`
raised `TypeError: Unit.__init__() missing 3 required positional arguments: 'name', 'vendor', and
'task'`, and `Run.save` writes back only the rows its run holds, so a loadable row would still have
lost its judgment. The fix keeps the judgments in a top-level `tier_judgments` map keyed by plan
unit id (`plugins/saga/scripts/tier_judgment.py`, `PLAN_KEY`), which every writer preserves as an
unknown top-level field; `plugins/orchestrate/tests/test_orchestrate_record.py` now loads and saves
such a record through orchestrate.

**Mechanism.** Adding a key to a row someone else owns is safe, because the round-trip rule
carries it forward. Adding a row is not: row membership is the owner's decision, and the owner's
loader assumes the fields it creates rows with. Listing the new keys as "documented foreign row
keys" silenced the notice but hid that the row itself was foreign.

**Generalizable rule.** Annotate a shared list's existing entries if you must, but put state about
things the owner has not created yet under a key of your own.

### A command that is on by default makes its tests call out unless the test package switches it off

**Evidence.** Issue #96 made `admission.py`'s command line run the tier judgment by default. The
first run of `plugins/saga/tests/test_admission.py` afterwards made one live TypeSafe request from
`test_the_table_reads_the_overlay_admission_staffs_from_repo_root`, which drives `main()` with the
real bundled staffing component, because the operator's shell carried `TYPESAFE_API_KEY`. Only
fixture data was sent, and the dry run logged no verdict. The fix is the autouse fixture
`_no_live_tier_judgment` in `plugins/saga/tests/conftest.py`, which sets
`INFIQUETRA_TYPESAFE_TIERING=off` and removes the key, plus library defaults
(`admit(judge_tiers=False)`) that make no request unless asked.

**Mechanism.** Tests that inject a fake `ask` are safe, but a test that exercises the real command
line reaches the real client, and the client reads the key from the environment. An interactive
shell that exports credentials turns any such test into a live call.

**Generalizable rule.** When a network-backed behaviour becomes on by default, add an autouse
fixture that switches it off for the whole test package in the same change, and let the tests
that need it on pass an explicit switch and a fake client.

### A card filed from a pull request's follow-ups can be closed by that same pull request

**Evidence.** Issue #117 was filed on 2026-10-04 from issue #95's implementer follow-ups. It said four
saga writers (`admission.py`, `review_result.py`, `qa_strategies.py`, `build_loop.py`) still
replaced the run record without the lock. By the time #117 was picked up, the merged pull request
for #95 (#120, commit 245e3b0) had already moved all four onto `run_record.update` or `file_lock`,
added a concurrency test for each, and documented them in `plugins/saga/references/run-record.md`.
What #117 still added was enforcement: `test_no_saga_script_replaces_a_run_record_outside_the_lock`
and `test_save_takes_no_lock_so_a_caller_holding_it_can_save` in
`plugins/saga/tests/test_run_record.py`.

**Mechanism.** A follow-up describes the branch as it stood when the implementer wrote it, not as it
merged, because review rounds keep changing the branch after the follow-up is written. Also, a grep
for `run_record.save` misses the aliases saga already uses (`import run_record as _m` behind
`_run_record()` in `merge_turn.py`), so the guard parses each script and resolves those names.

**Generalizable rule.** Before building a card filed from follow-ups, diff its claims against
`origin/main`; when the code has already moved, turn the card's goal into a guard test that fails on
a regression.
### Read a Claude Code session's cost per request, not per turn

**Evidence.** Issue #107, `plugins/saga/com.infiquetra.claude/mods/usage-capture.ts`. Claude Code
2.1.289's declarations: `TurnUsage` (what `turn.complete` carries) is the four `ModelUsage` counts
plus the answering model, with no effort and no cache-write TTL split. `TurnStepInput` carries
`effort` (a level, a number, or absent) and `agentId` (absent on the main thread), and
`TurnStepResult.usage` is that one request's usage, null when no response arrived.
`usage-capture.test.ts` drives `turn.step` on the main thread and in a subagent loop and checks
the `usage add` argv each produces.

**Mechanism.** The effort is a property of the request, so the run record's entry identity
(session, role, vendor, model, effort) can only be filled where the request is made. A turn can
also mix models (a fallback) and a subagent's turns complete inside the parent's. Neither turn
events nor request events split cache writes by TTL; only the Agent tool's own result record
does, so the mod records them at the one-hour rate as an upper bound. The mod resolves its unit
once at session start through `run_status.py unit-for`, because orchestrate's unit branches are
`orch/<run>-<unit>`, not `issue/N`, so the issue cannot be read from the branch.

**Generalizable rule.** Capture cost at the event that names every attribute the ledger keys on,
and record an unsplittable count at its most expensive rate rather than guess a split.
### A display that re-asks a resolver must hand it the same inputs the real call got

**Evidence.** The third review of issue #93 found that admission's staffing table in
`plugins/saga/scripts/admission.py` (`_default_tier` and `_raise_outcome`) called the staffing
resolver with no root, while `fill_defaults` staffed with `root=repo_root` from `--repo-root`.
Fleet-core's `overlay_path` treats a missing root as the working directory, so a run from another
directory showed an applied Jev raise the checkout's overlay had outranked.
`test_the_table_reads_the_overlay_admission_staffs_from_repo_root` in
`plugins/saga/tests/test_admission.py` pins the fix.

**Mechanism.** The earlier repair moved the table onto the real resolver, but an optional
parameter with a silent default (the working directory) let the two calls read different overlays.
The table tests used a fake resolver that ignored `root`, so nothing could see the gap.

**Generalizable rule.** When a display re-derives what a real call decided, thread every input of
that call through, and test with the real component and a working directory that differs.

### Preserving unknown keys on load is not enough when the save writes back the copy it loaded

**Evidence.** Issue #113. Orchestrate's `read_unit`
(`plugins/orchestrate/skills/orchestrate/scripts/orchestrate.py`) built each `Unit` from its
declared fields only, and `Run.save` rewrote the whole `units` array from those units, so a run
record row carrying `build_loop` and `usage` came back with neither after one `Run.load` and
`Run.save`. The run-record contract already promised a row's unknown keys are left alone, and the
top level was already safe through `run_record`'s `extra`. The new tests in
`plugins/orchestrate/tests/test_orchestrate_record.py` (class `TestKeysOrchestrateDoesNotOwn`)
fail on the old driver and pass on the fixed one.

**Mechanism.** Two separate losses. Dropping keys at read time loses what was on disk at load.
Writing back the loaded copy, even a key-preserving one, loses what another writer (the build
loop, a unit session adding `usage`) put on disk between the load and the save, because a run's
coordinator loads once and saves many times during a long `wait`. Only a re-read at save time,
under a lock every writer takes, closes the second gap: the save then takes every key it does not
own from the fresh copy and only its own keys from memory. The lock protects only writers that
take it, which is why issue #95 moved every saga writer onto it and #113 moved orchestrate's save.
A lock orders writes but does not merge them: `merge_state`, which orchestrate and `merge_turn`
both write, stays last-writer-wins under it. A test that held orchestrate's quiet-key list to
run-record.md by reading every backticked first column in the units section broke once issue #95
added the `usage` entry's field tables there; it now reads only the tables between
`<!-- BEGIN UNIT ROW KEYS -->` markers.

**Generalizable rule.** A whole-document writer that shares its file with other writers must
re-read under a shared lock at save time and merge its owned keys onto that fresh copy; keeping
unknown keys from the load is necessary but not sufficient.
### A Claude Code Markdown element answers presses only on links it drew itself

**Evidence.** The plan viewer pane (issue #104) in
`plugins/saga/com.infiquetra.claude/mods/plan-viewer.tsx`. Claude Code 2.1.289's declarations
(`MarkdownProps` in the build's `claude-code.d.ts`) say a `Markdown` element draws at most 10,000
characters, draws a link whose scheme is not `https:`, `http:` or `file:` as plain text, and raises
`ui.press` for a link only where the surface reports clicks (the fullscreen terminal); the
main-screen terminal opens the link instead. Saga plans cite files as backticked code, which is no
link at all. `plan-viewer.test.tsx` presses both routes on terminal and desktop.

**Mechanism.** `linkifyRefs` in `mods/plan-sections.ts` rewrites each backticked `path:line` into a
`file://` link and names it in `pressableLinks`, so a press quotes the reference into the prompt
instead of opening it. It stops adding links before the page would pass 10,000 characters, which
is why pages are cut at 9,000. The pane also draws one button per reference, because the keyboard
and the main screen never raise a link press.

**Generalizable rule.** A mod that makes text pressable must create the links itself, keep the
page under the element's limit after linking, and offer a button route for surfaces without clicks.
### "Accept all" must apply only the proposals that exist, and validate before it writes

**Evidence.** Review cycle 1 of issue #103 found that the admission pane's Accept all
(`plugins/saga/com.infiquetra.claude/mods/admission-review.tsx`, `submit(true)`) replaced the
operator's picks with `initialSelections` and wrote them to state before checking for lenses left
out with no reason. The fix is `acceptAllSelections`, and the check now runs first. The tests
`Accept all restores every proposal and keeps the operator's answer for a lens with none` and
`Accept all with a lens left out and no reason changes nothing in the pane` in
`admission-review.test.ts` fail against the earlier code.

**Mechanism.** Until issue #110 supplies Jev lens proposals, every undeclared conditional lens
opens as left out with an empty reason. Restoring the opening picks therefore discarded every
reason the operator had typed, and the reason check then refused. Accept all could never succeed
while the lens declaration was pending.

**Generalizable rule.** A bulk "accept" action overwrites only fields that have a proposal, and a
refused action leaves the form exactly as it was.

### A Claude Code mod that waits for a person must wait on `$` calls, never on a bare Promise

**Evidence.** Issue #103's tool `mcp__saga__review_admission`
(`plugins/saga/com.infiquetra.claude/mods/admission-review.tsx`) holds its `tool.call` open
until the operator submits the review pane. On Claude Code 2.1.289,
`the tool outlasts the ten-second hook budget while the operator decides` in
`admission-review.test.ts` waits twelve real seconds before Submit and passes when the hook
loops on `await $.process.run(['sleep', '1'])`. Swapping that one line for
`await new Promise((r) => setTimeout(r, 1000))` fails the same test, and the engine reports
`saga's tool.call hook was skipped: saga: exceeded 10000ms budget`.

**Mechanism.** A hook's budget is 10,000 ms of its own time per dispatch (`HookBudget.ms`). The
clock stops only while a `next(e)` or a `$` call is in flight, and a `$.clock` wait still counts,
so a bare Promise or `$.clock.sleep` spends the budget and the hook is skipped. A `$.process.run`
of `sleep 1` spends almost none. Two related findings from the same work: in the test kit, `key`
on a `Text` is not kept (put the key on a wrapping `Box` to find it), and a `ui.select` of a value
the Select does not list never reaches the chain or `onSelect` and resolves `undefined`.

**Generalizable rule.** Hold a mod's dispatch open with a loop of short `$` calls, capped, and
prove it with a test that waits past ten real seconds.
### A display copy of a rule drifts the moment the rule's real home lands

**Evidence.** Issue #93 built the one staffing resolver but left admission's display copy of the
tier precedence (`_one_step_raise` and `_raise_refusal` in `plugins/saga/scripts/admission.py`).
The copy stepped effort first; the resolver's `_validate_jev_raise` also accepts one model rung.
For the merging worker with a recorded raise to opus/medium, the resolver staffed opus/medium
while the admission table's Why cell said the raise was refused.
`test_the_table_shows_a_model_rung_raise_the_resolver_applied` in
`plugins/saga/tests/test_admission.py` now pins the resolver's answer.

**Mechanism.** The copy's own tests checked the copy, not the resolver, so they stayed green while
the two rules diverged. The repair has the table call `_resolve_one_role` (the call admission
staffs with) and word the decision's `source` and the resolver's refusal message.

**Generalizable rule.** When the change that builds a rule's real home lands, delete every interim
copy in the same change, and test the display against the real component, not a fake of the rule.

### `$.ui.ask` hides a dialog that answered itself, and a plugin gets one unmatched `session.start`

**Evidence.** Issue #109, `plugins/orchestrate/com.infiquetra.claude/mods/launch-approval.tsx`
and its test `a dialog that resolved itself while the operator was away is dismissed, never
approved` in `launch-approval.test.ts` (`claude plugin test plugins/orchestrate`, 2.1.286 and
2.1.289). AskUserQuestion's result carries `afkTimeoutMs` when the dialog resolved itself with the
operator away; `$.ui.ask` resolves to the label alone. Separately, `claude plugin validate --strict`
(2.1.289) refused the first layout, two mod files each hooking `session.start`: `on("session.start")
is registered twice without a matcher`.

**Mechanism.** `$.ui.ask` is a `tool.call` of AskUserQuestion through every hook but the caller's,
then reduced to the chosen label, so the auto-resolution flag never reaches the caller. A second
hook of the same plugin on `tool.call` for AskUserQuestion does see the full result, and answering
`{ deny }` there makes the caller's `$.ui.ask` reject. The validator allows one matcherless hook
per event per plugin, and it refuses `$` passed into a function imported from another file, so
start-time registration has to sit in one file and take plain data from the others.

**Generalizable rule.** Any approval built on `$.ui.ask` needs an AskUserQuestion hook that turns
an auto-resolved answer into a refusal. Put a plugin's one `session.start` in its entry module and
have each mod export its command and tool specs as data. In `claude plugin test`, a `Text`
element's `key` is not reported (find it by `text`), and the test's `$` has no `ui.close`; press
the pane's own Close button instead.

### A Claude Code subagent's effort can only be set by its agent type, and the call's model overrides the type's

**Evidence.** Claude Code 2.1.289, read from the build and its mod declarations while building
issue #106 (`plugins/saga/com.infiquetra.claude/mods/agent-types.ts`). The Agent tool's own
description says each agent type's model, reasoning effort and tool access are set in its
definition, and "the `model` parameter here overrides the definition for this one call". The
plugin agent loader reads `effort:` from a plugin agent file and warns on an invalid value, while it
warns that `permissionMode`, `hooks` and `mcpServers` are ignored for plugin agents. `TurnStepInput`
in `plugin-authoring/types/claude-code.d.ts` carries the request's resolved model id (such as
`claude-opus-5-5`), its effort and the subagent's `agentId`, but no agent type. In the test kit
(`claude plugin test`), a test hook on `session.append` is not reached, and a plugin's
`$.session.append` rejects with "no implementation for session.append".

**Mechanism.** Effort is part of an agent definition, not a dispatch argument, so a role that needs
a resolved effort needs a type of its own, and a dispatch that also passes `model` silently replaces
the type's model. A request names a full model id while a type names an alias, so a comparison has
to match the alias inside the id. The drift check finds the subagent's type through `$.agent.list()`
by `agentId`. The transcript line is written with `$.ui.log`, which draws a notice the model never
reads and which the test kit can stub.

**Generalizable rule.** To run a Claude subagent at a resolved effort, dispatch a registered type and
leave out `model`; check the outcome on `turn.step`, never assume it.
### A test suite that reads live configuration spends the operator's API budget, not CI's

**Evidence.** On 2026-10-04 the GitHub REST budget for the operator's account reached 0 of 5,000
at 03:44 UTC while several agents ran `plugins/mission-control/tests`. A sample after the reset
showed about 70 calls a minute, all `gh api repos/infiquetra/infiquetra-sdlc/contents/config/sdlc-schema.json`,
from a `pytest plugins/mission-control/tests` process. With a logging `gh` stub on the path, one
suite run on main attempted 291 such reads; after the fix it makes none (707 passed, 0 calls).

**Mechanism.** `_resolve_sdlc_schema` in `plugins/mission-control/scripts/sdlc_manager.py` tries
GitHub main first and only then the vendored copy, and every `load_config()` calls it. CI never
noticed: its runner has no `gh` login, so the read fails fast and falls back. On a developer
machine `gh` is logged in, so each test that loads config spends one REST call.

**Generalizable rule.** A suite that passes in CI can still be non-hermetic locally; give every
live read a test seam the suite's conftest turns on, and count calls with a stub to prove it.
### Retiring a machine-rendered body section must keep it in the revision strip list

**Evidence.** Issue #94 removed mission-control's issue-type tier band stamp.
`_strip_trailing_handoff_context` in
`plugins/mission-control/scripts/sdlc_manager.py` strips only trailing headings
listed in `_HANDOFF_CONTEXT_SECTIONS`, and every draft prepared before #94 ends
with the band. With the band dropped from that list,
`test_revision_of_a_pre_94_draft_drops_the_retired_band` in
`plugins/mission-control/tests/test_sdlc_draft_revision.py` fails with two
`### Source context` sections instead of one.

**Mechanism.** The strip loop walks back from the end of the body and stops at
the first heading it does not recognise. One unrecognised trailing section
therefore shields every machine-rendered section above it, and a `--from`
revision carries the stale handoff sections forward next to freshly rendered
ones.

**Generalizable rule.** When a renderer stops emitting a trailing section, keep
its header in the strip list for as long as old drafts can still be revised.
### Landing "only the keys this writer changed" is not lost-update safe without a compare

**Evidence.** Review cycle 2 of issue 95 found `land_merge_keys` in
`plugins/saga/scripts/merge_turn.py` wrote every merge key the turn changed between its unlocked
starting copy and its finished copy onto the record re-read under the lock. `holder()` releases a
stale `merging` row on that unlocked copy, so when the released unit finished its own merge in the
meantime, the landing wrote `ready` over its `merged`.

**Mechanism.** A diff between "before" and "after" tells a writer what it changed, not whether
anyone else changed the same key since "before". Re-reading under the lock protects keys this
writer did not touch; for keys it did touch, the fresh value must still equal "before"
(compare-and-set), or the writer is overwriting a newer value with one derived from a stale copy.
The fix lands a key only on that condition, except on the merged unit's own row, whose git outcome
is the truth.

**Generalizable rule.** A writer that does slow work unlocked and lands a delta later must
compare-and-set each key it lands against the value it started from.

### An open row key set is only open if every whole-row writer carries unknown keys forward

**Evidence.** The 2026-10-04 survey for issue 95 loaded a run record whose unit row carried
`usage` and `build_loop` with orchestrate's `Run.load` and saved it with `Run.save`: both keys were
gone, after a warning that orchestrate "ignores" the unknown key. `read_unit` in
`plugins/orchestrate/skills/orchestrate/scripts/orchestrate.py` keeps only the fields its `Unit`
type declares, and `Run.save` rewrites the whole `units` array from that in-memory copy.

**Mechanism.** `plugins/saga/references/run-record.md` says a consumer may add a key to a unit row
and that a key another consumer does not know is left alone. The first half is a promise to
writers of new keys; the second is an obligation on every writer of whole rows, and nothing
enforced it. A writer that reconstructs rows from its own type, or saves a copy it read before
someone else wrote, breaks the contract silently. Issue 113 fixes orchestrate. Issue 95 adds the
record lock and moves every saga writer onto it, which stops the stale-copy half for saga; the
lock is advisory, so it protects only the writers that take it, and a review of issue 95 found the
first draft had converted two writers while the reference said "every".

**Generalizable rule.** When a shared record promises an open key set, test the promise at every
writer that rewrites whole objects — round-trip a row carrying a key that writer does not own.
### A Claude Code mod can share parsing across files, but never the engine handle `$`
### A Claude Code mod cannot pass `$` across an import, but it can pass a closure over `$.process.run`

**Evidence.** Issue #101. `claude plugin validate` (2.1.289) refused a mod file
that passed `$` to a reader imported from a sibling file: `$ is passed to
"readRunRecord", imported from "./shared.ts": $ is followed only into a
function declared in this same file, never across an import`. The same reader
declared at the top level of the mod's own file validated, and the validator
reported `calls: $.process.run (via readRunRecord)`. In review cycle 2 a probe
copy of saga whose `session.start` hook called the imported
`readRunRecordWith((argv) => $.process.run(argv), $.plugin.root, 7)` passed
`claude plugin validate --strict` on 2.1.286 and 2.1.289 and reported `calls:
$.process.run`: the closure keeps `$` in the
mod's own file, so the validator follows it there. The test kit's `$` has no
`process` noun at all (`undefined is not an object (evaluating
'$.process.run')`), so a test body cannot call `$.process.run` itself. A test
can still drive a mod's hook that does: registering `on('process.run', async
(_$, e) => ({ value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated:
false, isStderrTruncated: false } }))` stubs the engine's runner, and `e.argv`
is the argv the mod built (a probe plugin passed under `claude plugin test` on
2.1.289, 2026-10-04).

**Mechanism.** The validator lists which engine calls a module makes (the
`calls:` line) by following `$` through the module's source, and, as its own
message says, it follows `$` only into functions declared at the top of the same
file. A function in another file that takes `$` is refused, not followed. A
function in another file that takes a plain runner function is not about `$` at
all; the `$` use it wraps stays in the arrow function the mod writes, which the
validator sees.

**Generalizable rule.** Share guarded logic across mod files by passing it a
closure over the engine call (`(argv) => $.process.run(argv)`), never `$`
itself. Saga's `readRunRecordWith` in `mods/run-record.ts` holds the one
try/catch every mod relies on for its plain fallback; test it with fake
runners, test a mod end to end by stubbing `process.run` with
`on('process.run', ...)`, and pin the script's real exit codes and output with
a Python test (`plugins/saga/tests/test_mod_run_record_contract.py`).
### Preserving unknown keys on load is not enough when the save writes back the copy it loaded

**Evidence.** Issue #113. Orchestrate's `read_unit`
(`plugins/orchestrate/skills/orchestrate/scripts/orchestrate.py`) built each `Unit` from its
declared fields only, and `Run.save` rewrote the whole `units` array from those units, so a run
record row carrying `build_loop` and `usage` came back with neither after one `Run.load` and
`Run.save`. The run-record contract already promised a row's unknown keys are left alone, and the
top level was already safe through `run_record`'s `extra`. The new tests in
`plugins/orchestrate/tests/test_orchestrate_record.py` (class `TestKeysOrchestrateDoesNotOwn`)
fail on the old driver and pass on the fixed one.

**Mechanism.** Two separate losses. Dropping keys at read time loses what was on disk at load.
Writing back the loaded copy, even a key-preserving one, loses what another writer (the build
loop, a unit session adding `usage`) put on disk between the load and the save, because a run's
coordinator loads once and saves many times during a long `wait`. Only a re-read at save time,
under a lock every writer takes, closes the second gap: the save then takes every key it does not
own from the fresh copy and only its own keys from memory. The lock protects only writers that take
it: saga's build loop, `merge_turn`, `review_result`, `qa_strategies` and `admission` still write a
whole stale copy without it, so they can still erase an orchestrate save until issue #95 (built in
parallel) moves them onto it; issue #117 covers only what #95 leaves. A lock orders writes but does
not merge them: `merge_state`, which orchestrate and `merge_turn` both write, stays
last-writer-wins under it.

**Generalizable rule.** A whole-document writer that shares its file with other writers must
re-read under a shared lock at save time and merge its owned keys onto that fresh copy; keeping
unknown keys from the load is necessary but not sufficient.
### Diagnosing a refusal by retrying without one input blames that input unless the retry changes the answer

**Evidence.** The second review of issue #93 found that `_resolve_one_role` in
`plugins/saga/scripts/admission.py` retried a refused role without its recorded Jev raise and, when
the retry was refused too, reported the first message as "its recorded raise was also refused". For
a Claude-only shape on a codex-pinned worker both calls fail with the same message before any layer
is read, so the error printed it twice and blamed the raise.
`test_admission_does_not_blame_a_raise_that_did_not_cause_the_refusal` and
`test_admission_names_a_refused_raise_beside_the_role_refusal` in
`plugins/saga/tests/test_admission.py` now pin both outcomes.

**Mechanism.** Removing an input and still failing proves only that the input was not sufficient
for the failure; the original error is attributable to it only if it differs from the retry's.

**Generalizable rule.** When you infer a cause by removing an input, name that input only if the
result changed when you removed it.

### A fail-open `except` around a resolver turns the resolver's new refusals into silent omissions

**Evidence.** Review of issue #93 found that `_resolve_staffing` in
`plugins/saga/scripts/admission.py` wrapped `staffing.resolve_role` in `except Exception: continue`.
The change made the resolver refuse a malformed recorded Jev raise and a Claude-only work shape on a
vendor-pinned role, and at admission both refusals made the role disappear from
`staffing_models_and_efforts` with no message. A recorded `{"model": "fable"}` raise dropped the
`worker` entirely. `test_admission_keeps_the_worker_and_shows_a_refused_raise` and
`test_admission_fails_loud_when_staffing_refuses_a_role` in `plugins/saga/tests/test_admission.py`
now pin the repaired behaviour.

**Mechanism.** The broad `except` was written for one known case, the lens reviewer that cannot
resolve without a lens. Every refusal added later to the callee inherited that skip, because a
`continue` cannot tell "this role needs a lens" from "this input is wrong".

**Generalizable rule.** When a callee gains a new refusal, read every caller's `except` around it,
and keep a fail-open skip narrowed to the one case it was written for.

### A caller that enters a layered resolver below its top layer drops every layer above it, silently

**Evidence.** Before issue #93, `resolve_build_unit_tier` in `plugins/saga/scripts/lifecycle_state.py`
called `tier_resolver.resolve(None, shape)` directly, while admission called
`staffing.resolve_role`, which reads the `.saga/tier-defaults.json` overlay first. With an overlay
naming `sonnet/high` for a shape, admission reported `sonnet/high` and `/work` launched at the
registry default, with no error from either. `test_admission_plan_and_work_agree_with_an_overlay`
in `plugins/saga/tests/test_admission.py` now pins the agreement. The same audit found that the
`/plan` tier table's marker had named `test_skill_registry_sync` as its guard since the table was
generated, and no test of that name existed until this change added it.

**Mechanism.** `tier_resolver.resolve` is a complete, valid-looking answer on its own: it returns a
palette member and never fails for a known shape. Nothing about its output says that the overlay
and raise layers above it were skipped, so a caller reaching it directly gets a plausible tier
that is wrong only when one of those layers is present.

**Generalizable rule.** Call the top of a layered resolver, never a layer inside it, and when a
document names the test that guards it, check that the test exists.

## 2026-09-22

### Two merge pipelines cannot run side by side under this repository's branch protection

**Evidence.** PR #83 was rebased onto main at 8a5040f and its checks passed while
PR #82 was merging ahead of it. Its squash merge was then refused with "the head
branch is not up to date with the base branch" (2026-09-22, about 19:55 local),
and `gh pr view` reported `mergeStateStatus: BEHIND`. Re-running the pipeline on
its own landed the same commit as d710c29.

**Mechanism.** The protection on main requires the head branch to contain the
current base commit. Every merge moves the base, so any second pipeline that
finished its rebase before the first merge landed is behind by construction,
whatever files it touches. Regenerated `marketplace.json` conflicts were never
the only reason merges had to be serial.

**Generalizable rule.** Run `merge_pipeline.sh` for one pull request at a time,
even when the pull requests touch disjoint files; the branch protection, not
the diff, sets the constraint.

### Grok's marketplace removal leaves its plugins registered, and a bare-name uninstall picks a random twin

**Evidence.** After cutover Grok's registry held two entries per name for
deploy, mission-control, orchestrate and saga: one under
`~/.grok/marketplace-cache/...` tagged `infiquetra-plugins`, one under this
repository's `plugins/` directory. `grok plugin marketplace remove
infiquetra-plugins` (Grok 1.0.40) dropped the source from `marketplace list`
and left all four cache-backed entries in `plugin list`. `grok plugin details
<name>` and `grok plugin uninstall <name>` resolved the same bare name to
different entries across calls, and the id that `plugin list` prints is not
accepted as a name. The entries were cleaned by observation: uninstall once,
read the registry to see which copy went, uninstall again only when the catalog
copy went, then re-place from the catalog with `install_client.py --client grok
--execute`. Final state on 2026-09-22: zero cache-backed entries, fourteen
catalog entries.

**Mechanism.** Grok keys registry entries by a generated id but resolves
commands by plugin name over an unordered collection, so with two same-named
entries the target is whichever the collection yields first. Marketplace
removal edits only the source list.

**Generalizable rule.** Never let a legacy and a catalog placement coexist under
one Grok plugin name. If they do, remove by observation (uninstall, read back,
repeat) and re-place from the catalog; never predict which twin a bare name
resolves to. `install_client.py --uninstall-legacy` refuses the ambiguous case
for this reason (PR #85).

### A file-level allowlist on a scanner goes stale silently

**Evidence.** The first revision of PR #86 allowlisted six files for the new
machine-path scanner. By review time PR #84 had scrubbed three of them, and the
allowlist still skipped those files whole, so a new real path in them would
never have been reported. The merged version has no allowlist: the three
remaining hits were documentation placeholder users (`example`, `op`, `test`),
now listed in `INERT_HOME_DIRECTORY_USERS` in `scripts/check_repo.py`, and the
committed tree reports zero hits.

**Mechanism.** Exempting a path exempts every future content of that path;
exempting a value exempts only that value.

**Generalizable rule.** Scanners exempt values, not files. If a file must be
exempt, the check has to fail when the exemption no longer matches anything.

### A Grok Herdr session can exhaust its weekly limit mid-unit with its work apparently finished

**Evidence.** The Grok session running the ten-client assessment showed "Task
completed" for its background runs and then presented "You hit your weekly
limit" (status bar: "Weekly limit left: 0%") with nothing committed and no pull
request; Herdr reported the agent `blocked`. The unit was re-run from scratch by
a Claude subagent (PR #87) instead of salvaging the untracked output the stopped
session had left under `/private/tmp`.

**Mechanism.** Background tasks inside the session keep running on local
compute, but the agent needs a model turn to act on their results, and that
turn is what the limit refuses.

**Generalizable rule.** Check the weekly allowance before assigning a long Grok
unit. When a Grok session goes `blocked` on a limit dialog, treat its
uncommitted output as unverifiable and re-run the unit under a session that can
still take turns.

### OpenCode 2.0.13 dropped the subcommand the assessment harness reads its inventory from

**Evidence.** Every package assessed on 2026-09-22 records the same OpenCode
result. Placement — `cp -R <package>/skills/<unit> <client-home>/.agents/skills/`
— exits 0, and both the discovery and the load stage then exit 1, because both
read the client through `opencode debug skill` and the client answers `Unknown
subcommand "skill" for "opencode debug"`. The same command is recorded at exit 0
in `docs/evidence/2026-08-30-mission-control-compatibility-matrix.md`, against
OpenCode 1.18.25; this machine now runs 2.0.13. The invocation stage still runs,
so the rows read "engaged with the package and could not fully consume it".

**Mechanism.** The harness's OpenCode plan reads that client's state through one
of the client's own subcommands, chosen because it returns each skill's fully
parsed body and so proves load rather than inferring it from a directory
listing. The subcommand no longer exists. Placement is a copy into the
auto-loaded external skill directory and is unaffected, so the unit is placed
and then not observed. Nothing about any package changed between the two runs.

**Generalizable rule.** A compatibility harness that reads a client's state
through one of that client's subcommands inherits that subcommand's lifetime.
When a client's result changes across runs and no package byte moved, check the
client's version before the package's bytes — and record what the client
actually said, because "this subcommand is unknown" and "the package did not
load" are the same exit status.

### The ten-client harness refuses two package shapes its own descriptor format allows

**Evidence.** The 2026-09-22 run covered every package with a port descriptor.
Two never produced a record. `python3 scripts/assess_clients.py --package
house-style --execute --python "$(command -v python3)" --workspace <fresh dir>`
exits 1 with `ERROR: house-style: declares no assessment.entrypoints, so there
is nothing to invoke. A package with no executable entrypoint says so by naming
'entrypoints' in assessment.declared_none, and then carries no invocation
stage` — and `ports/house-style.json` already names `entrypoints` in
`declared_none`, which is the exemption that message asks for. A descriptor
written for `fleet-core`, which ships no skill unit, reached the sixth client
and raised `IndexError: tuple index out of range` at
`scripts/assess_clients.py:1167`, on `recorded = redact(" ".join(argvs[0]),
values)`; the plan printer fails the same way at `scripts/assess_clients.py:1794`.
Both outcomes are recorded in the run's pull request; neither package has a
matrix, and the harness was not edited to produce one.

**Mechanism.** Two separate gaps between what a descriptor may declare and what
the harness reads. `entrypoint_paths` raises whenever `assessment.entrypoints`
is empty, and its own message describes a behaviour — carrying no invocation
stage — that `assess` does not implement, so naming the field in `declared_none`
exempts the package from the validator and not from the harness. Separately,
`stage_argvs` returns an empty tuple for a per-skill stage when
`assessment.skill_units` is empty, and both `run_stage` and `describe_plan` then
index `argvs[0]` without checking; the four skill-scoped clients each carry a
per-skill placement stage, so a package with no skill unit crashes at the first
of them.

**Generalizable rule.** A declaration that a field is deliberately empty has to
be honoured by the code that reads the field, not only by the validator that
accepts it. And a function that fans one stage out over a declared list must
handle the empty list explicitly, because "there is nothing to run here" and
"the run crashed" are different results and only one of them can be recorded.

### Grok's invocation stage is blocked for every package, and the id it needs is one stage away

**Evidence.** Every package assessed on 2026-09-22 records Grok with placement,
discovery, and load executed at exit 0, and invocation blocked with `The command
still names <plugin-id>, which no earlier stage resolved.` Reading the run's
private transcript for one package: Grok's placement stage printed 192
characters and no install id; its discovery and load stages both printed the id
the invocation path needs. The harness's capture rule for that client,
`scripts/assess_clients.py:373`, reads the id out of the placement stage only.

**Mechanism.** Grok installs a local plugin under a generated id and the
invocation path is `<client-home>/.grok/installed-plugins/<plugin-id>/…`. The
harness captures that id from the output of the stage declared with `capture=`,
which is placement. This client no longer prints the id when it installs; it
prints it when it lists and when it shows details. With the placeholder
unresolved, `run_stage` blocks the stage rather than running a literal
`<plugin-id>` path — which is the right call, because that path does not exist
and the non-zero status would be charged to the package.

**Generalizable rule.** When a harness reads one client's generated identifier
out of one stage, that is a coupling to where the client chose to print it, and
the client can move it without changing anything the harness would notice. A
blocked row that repeats across every package is a property of the harness or
the client, not of the packages; check whether the value exists in a later
stage's output before reading the row as a package limit.

### A re-run of `install_client.py` failed on a package the previous run already placed

**Evidence.** `scripts/install_client.py --client qwen --execute` on a real
cutover failed with `Extension "agent-launcher" is already installed. Please
uninstall it first.`, and the failure aborted every later package for that
client. `plan_qwen`, `plan_grok`, and `plan_claude` built their install
command for every requested package with no check of whether that package was
already placed; `plan_agy` read back an existing placement's source but only
to decide when to refuse replacing someone else's copy, so a placement that
already matched the catalog still reached the install command a second time.
`tests/test_install_client.py` covered every client's `--check` reader and
every client's fresh-install path, but nothing called the install path twice
against a home a first run had already touched, so the gap had no failing
test to surface it.

**Mechanism.** Every placement command in this family (`qwen extensions
install`, `grok plugin install`, `claude plugin install`, `agy plugin
install`, `cursor-agent plugin marketplace add`) refuses to repeat a
placement it already made; a multi-package, multi-client run has no
transaction, so a single command failure partway through left every later
package unplaced and undiagnosed until the operator reran the exact command
that failed.

**Generalizable rule.** A script that wraps someone else's non-idempotent
CLI has to make the *wrapper* idempotent: read back that CLI's own state with
the same reader `--check` uses before building the placement command, and
skip with a message when the state already matches. Do this once, in the
planning function that builds each client's actions, not once per command
call site — `plan_agy`'s existing readback shows how easy it is to compute
the right answer and use it for the wrong decision.

---

### The Claude CLI validator takes a directory for `commands` but a list of files for `agents`

**Evidence.** `claude plugin install agy@infiquetra-agent-plugins` failed on
2026-09-22 with `invalid manifest file ... agents: Invalid input`; `claude
plugin validate` on a copy of the package passed once `agents` listed
`./com.infiquetra.claude/agents/<file>.md` entries, and passed with
`commands` left as a directory string. Seven imported packages carried the
directory form.

**Mechanism.** The CLI's manifest schema types `agents` as an array of file
paths; the import generator had written every relocated surface the same way
(a `./`-relative directory), and nothing in the repository ran the CLI's own
validator before the first real install.

**Generalizable rule.** A generated vendor manifest is checked with that
vendor's validator before it ships (`tests/test_claude_plugin_packaging.py`
now runs `claude plugin validate` per package when the CLI is present), and a
field's accepted form is read from the validator, not inferred from a
sibling field.

### Twelve branches that each regenerate one shared file serialize their merges

**Evidence.** Every package import regenerated `.claude-plugin/marketplace.json`
and appended to `requirements-plugin-tests.txt`; after the first merge every
other open pull request was `CONFLICTING` (PRs #64–#78, 2026-09-22), and the
GitHub merge refused each until it was rebased and the file regenerated.

**Mechanism.** A generated file is only conflict-free if it is regenerated
after the rebase, and GitHub's squash merge does not regenerate anything. So
the merge order is a queue: rebase, regenerate, re-run CI, merge, next.

**Generalizable rule.** When a fan-out touches one generated file, run the
merges through a serial pipeline that regenerates on rebase
(`rebase_pr.sh` / `merge_pipeline.sh` in this run), and do not start the next
rebase until the previous merge landed.

### A plugin resolver that walks the repository tree makes two imports depend on each other at CI

**Evidence.** PR #76 (mission-control) failed only on CI with
`plugin-resolution: could not resolve a 'saga' root`; PR #72 (saga) failed
only on CI with the same error for `mission-control`. Both passed locally.

**Mechanism.** Fleet Core's `plugin_resolution` ladder tries the environment
override, then a repository walk-up for `plugins/<name>` with required marker
files, then `~/.claude/plugins/installed_plugins.json`, then a cache-sibling
scan. Locally the third rung finds the installed Claude plugin; on CI only the
walk-up can succeed, and it needs the sibling's *new* layout (the root Claude
manifest) to be on the same branch.

**Generalizable rule.** A test that resolves a sibling package should point
the resolver at a fixture root, not at whatever the live tree or the machine
happens to carry; until it does, imports that resolve each other merge as one.

### A Herdr task name that already exists splits a pane inside that tab, and closing the tab closes both

**Evidence.** Relaunching `agents --task mg-cdx` while a session of that name
existed produced `mg-cdx-2` in the same tab (`w8A:tH`); `herdr tab close` on
it ended both sessions, and the Codex packaging unit had to be relaunched.

**Mechanism.** The `agents` wrapper reuses an existing tab label by splitting
a pane; tab-level close is not pane-level close.

**Generalizable rule.** Read `herdr agent list` before launching a name, and
close a finished unit by its own tab only after confirming no other agent
shares it.

### Two packages that bundle the same Fleet Core module cannot both import it by bare name in one process

**Evidence.** On the combined branch (PR #78) the full plugin suite failed one
mission-control test with `partially initialized module 'intent_envelope' has
no attribute 'SCHEMA_VERSION'`; each package's suite passed alone. Saga ships
`scripts/intent_envelope.py`, a CLI wrapper with the same bare name as the
Fleet Core module both packages bundle, and mission-control's
`_load_intent_envelope` did `import intent_envelope` after a `sys.path`
insert.

**Mechanism.** A bare import answers with whatever `sys.modules` already holds
under that name, so the first suite to import a module named
`intent_envelope` decides what every later bare import in the process gets.

**Generalizable rule.** A package loads its bundled Fleet Core modules by
path under a package-unique module name (mission-control's `_load_bundled`,
the same idea as Fleet Core's own `_load_sibling`), never by bare name; a
test that needs to patch such a module patches the object the loader returns.

### Codex accepts a Claude manifest beside its own, and marketplace add does not install a plugin

**Author.** Grok (custody-move unit U5b, branch `mg/codex-pkg`)

**Evidence.** Codex CLI 0.155.1 (`codex plugin marketplace add --help`,
`codex plugin add --help`). A temporary `CODEX_HOME` (not `~/.codex`) was
given a checkout that contained both `.claude-plugin/marketplace.json` and
`.agents/plugins/marketplace.json`, and a plugin directory that contained
both `.claude-plugin/plugin.json` and `.codex-plugin/plugin.json`.
`codex plugin marketplace add <checkout> --json` exited 0 and wrote
`[marketplaces.infiquetra-agent-plugins]` with `source_type = "local"`.
`codex plugin list --available --json` then listed the plugin, including one
with no `skills` path and one with no `interface.defaultPrompt`.
`codex plugin add sample@infiquetra-agent-plugins --json` wrote
`[plugins."sample@infiquetra-agent-plugins"]` with `enabled = true`. The
installed cache copy of `google-cloud-developer` also contains both
`.claude-plugin/` and `.codex-plugin/`. The sha256 of
`~/.codex/config.toml` was the same before and after. The narrative is
`docs/engineering-journal/narratives/2026-09-22-codex-packaging.md`.

**Mechanism.** The dedicated repository's validator refuses `.claude-plugin`
inside a Codex plugin. That check is not what the CLI runs. The CLI selects
`.codex-plugin/plugin.json` when it is present and still loads the
marketplace when `.claude-plugin/` sits beside it. Marketplace add only
records the source. A plugin stays uninstalled until `plugin add`, which is
also the command that sets `enabled`.

**Generalizable rule.** *A sibling product's validator is not the CLI. Read
the config table the CLI writes, and treat marketplace registration and
plugin enablement as two records.*

**Refs.** `scripts/sync_codex_packaging.py`, `scripts/install_client.py`,
`tests/test_codex_plugin_packaging.py`.

### Package test suites need pytest's importlib import mode once two packages share a test basename

**Evidence.** CI run 35764030847 on PR #66 (redis-channel import): pytest
aborted collection with "import file mismatch" because
`plugins/home-lab-ops/tests/test_entrypoint.py` and
`plugins/redis-channel/tests/test_entrypoint.py` share a basename. Locally on
`main` at 7471527, `python3 -m pytest --import-mode=importlib plugins/*/tests -q`
collected all 1357 tests with the same two environment-dependent failures as
before.

**Mechanism.** Pytest's default `prepend` import mode registers each test
module under its bare basename in `sys.modules`, so two files named
`test_entrypoint.py` in different directories without `__init__.py` collide,
and the second one is refused at collection. The importlib mode imports each
file under a unique synthetic name and never touches `sys.path`.

**Generalizable rule.** A catalog whose packages each own a `tests/`
directory runs pytest with `--import-mode=importlib`; a test that needs a
sibling helper imports it by path, not by bare module name.
### A marketplace name is not a source, and a manifest this tree does not have is not a placement

**Author.** Grok (custody-move unit U5, branch `mg/installer`)

**Evidence.** `scripts/install_client.py` and
`docs/engineering-journal/narratives/2026-09-22-install-clients.md`.
On this machine Agy's marketplace named `infiquetra-plugins` records
`infiquetra/infiquetra-antigravity-plugins`, while Claude's marketplace of the
same name records `https://github.com/infiquetra/infiquetra-claude-plugins.git`.
Codex's working marketplaces (the OpenAI bundled marketplace and
`infiquetra-codex-plugins`) are `.agents/plugins/marketplace.json` plus a
`.codex-plugin/plugin.json` in each plugin directory. The sentence that the
directory must not also contain `.claude-plugin` was the dedicated
repository's validator, and it is corrected by the later learning "Codex
accepts a Claude manifest beside its own". The three compatibility matrices
record `codex plugin marketplace add <package>` refusing the package root
when that root had no Codex manifest.

**Mechanism.** Removing or generating by the short name would either delete
the Antigravity install or treat a marketplace name as a git URL. The
installer treats a recorded git URL or directory path as the source. The
Codex half of this entry, printing `unsupported` instead of writing a
manifest, is superseded by the later learning in this dated section.

**Generalizable rule.** *A placement is whatever the client's own record
says the bytes came from. A shared marketplace name, and a manifest format
the tree does not contain, are not that record.*

**Refs.** `scripts/install_client.py`, `tests/test_install_client.py`,
`docs/runbooks/install-clients.md`.

### A guard that fires on your own change is the procedure, not an obstacle

**Author.** Claude for Jeff Cox (custody-move unit U1, branch `mg/tooling`)

**Evidence.** `MutationProofBindingTest` in `tests/test_site_profile.py` records
a SHA-256 digest for each of five graded source files and fails when one is
edited without its mutation campaign being re-run. Unit U1 was required by its
own brief to change three of those five: `scripts/port_config.py` (schema
version 4), `scripts/check_compatibility_matrix.py` (version-bound evidence),
and `scripts/check_repo.py` (the marketplace staleness check). The brief also
said not to run a new mutation proof. Those two instructions cannot both be
satisfied, and the three ways out are not equal: editing the recorded digests
would make the evidence document claim a campaign exercised bytes it never saw,
which is the exact defect the binding test was added to prevent after a cycle-7
review found a proof recording a digest matching no committed state. Reported as
a blocker, the answer was to run the campaign scoped to the changed files. It
graded 33 anchors -- 21 re-covering cycle 16's anchors in those three files, 12
for the guards U1 added -- and is published as cycle 17.

**Mechanism.** An instruction to skip ceremony is written before anyone knows
which guards the work will trip. When a guard fires on the change that is
supposed to be routine, that is the guard doing its job: it has found a place
where the work is not routine. The cost of the procedure is bounded and known;
the cost of suppressing it is an evidence artifact that is confidently wrong,
which is worse than no evidence because it will be believed. The instruction to
avoid ceremony governs the cases where nothing fires.

**Generalizable rule.** *When a guard fires on your own change, run its
procedure or stop and ask; never edit the guard's record to match your bytes.* A
blanket "skip the ceremony" instruction cannot anticipate which guard will fire,
so a fired guard is new information the instruction did not account for.

**Refs.** `tests/test_site_profile.py` (`MutationProofBindingTest`),
`docs/evidence/2026-09-22-cycle17-mutation-proof-custody-move-tooling.txt`,
`docs/evidence/2026-08-25-cycle16-mutation-proof-portable-copies.txt` (the
superseded predecessor and the cycle-7 identification failure it records).

### A generated build declaration has to follow the client, not the package root

**Author.** Claude for Jeff Cox (custody-move unit U1, branch `mg/tooling`)

**Evidence.** `scripts/import_vendor_package.py` generates each package's
`fleet-bundle.json` from the `fleet_commons_shim.load("<module>")` calls it
finds in the upstream bytes. The schema documents the destination default as
`scripts/_bundled/<name>.py`, package-relative, which reads as "the bundle goes
at the package root". Taking that default would have been wrong for the first
package tried. The rewriting rule
(`sync_vendor_source.bundled_module_transform`) emits
`sys.path.insert(0, str(Path(__file__).resolve().parent / "_bundled"))` -- the
bundle directory *beside the rewritten file*, not beside the package. UniFi's
two clients sit at `skills/unifi-network/scripts/` and
`skills/unifi-protect/scripts/`, so the generator has to derive
`skills/unifi-network/scripts/_bundled/retry_backoff.py` and its sibling. It
does, and the generated declaration reproduces the committed
`plugins/unifi/fleet-bundle.json` destinations exactly, which is how this was
confirmed rather than assumed.

**Mechanism.** The schema's default is a convenience for the common case where
the client is at `scripts/`, and it is stated package-relative because every
path in that file is. The rewritten import is resolved *relative to the file
doing the importing*, so the two agree only when the client happens to sit at
the package root's `scripts/`. A generator that read the documented default as
the rule would declare a bundle the bundler duly writes at the package root,
where the client never looks. Nothing would fail at build time: the declaration
is satisfied, the file exists, and the package fails at first invocation with
`ModuleNotFoundError` -- the same shape as the defect AGENTS.md records against
the UniFi clients shipping an import nothing generated.

**Generalizable rule.** *When generating a declaration that a second tool will
act on, derive it from what the runtime resolution actually does, and check the
output against an artifact a human already got right.* A documented default
describes a common case; the rule is in the code that resolves the path.

**Refs.** `scripts/import_vendor_package.py` (`bundle_destination`),
`scripts/sync_vendor_source.py` (`bundled_module_transform`),
`schemas/fleet-bundle.schema.json` (the `destinations` default),
`plugins/unifi/fleet-bundle.json` (the artifact the generator was checked
against), `tests/test_import_vendor_package.py`
(`test_the_destination_follows_the_client_rather_than_the_package_root`).

### The field a plan says to add can already exist, and the real change is elsewhere

**Author.** Claude for Jeff Cox (custody-move unit U1, branch `mg/tooling`)

**Evidence.** The approved run plan's rule 4 and the unit brief both say a
compatibility matrix should record "the package `version` it assessed (add the
field to the schema)", and that existing live records should have it backfilled
"with the version they assessed". `schemas/compatibility-matrix.schema.json`
already carried `$.package.version`, already listed it in the `package` object's
`required` array, and all three live records
(`docs/evidence/2026-08-22-unifi-*`, `2026-08-27-agent-launcher-*`,
`2026-08-30-mission-control-*`) already stated the correct version. More than
that, `check_package_binding` already *failed* on a version mismatch. Adding the
field would have produced a duplicate, and backfilling would have rewritten
values that were already right.

**Mechanism.** The rule the decision wanted -- evidence binds to a released
version rather than to every tree -- is a change of *consequence*, not of
schema. Both halves of the desired behaviour were half-present: the version
already failed, and the fingerprint also failed. The work was demoting the
fingerprint to a non-failing report, not adding a field. A plan describes an
intent, and an intent expressed as "add X" can be satisfied by machinery that
predates it.

**Generalizable rule.** *Read the artifact before implementing the instruction
that describes it.* When a plan says to add a field, check whether it is there;
the gap between what a plan assumes and what the code holds is usually where
the actual change is.

**Refs.** `schemas/compatibility-matrix.schema.json` (the `package` object's
`required` array), `scripts/check_compatibility_matrix.py`
(`split_binding_problems`, `check_package_binding`),
`docs/plans/2026-09-22-custody-move-and-claude-plugins-retirement-plan.md`
(rule 4).

### A "current" matrix document and an assessment-free notice were indistinguishable to the checker

**Evidence.** `docs/evidence/2026-08-27-agent-launcher-compatibility-matrix.md`,
`2026-09-22-unifi-authored-cut.md`, and `2026-09-22-mission-control-compatibility-notice.md`
each explained that no ten-client run exists yet for the package's current
version, and each carried `<!-- matrix-status: current -->`. `python3
scripts/check_compatibility_matrix.py` printed `Compatibility matrix
validation passed.` regardless, because `is_matrix_document` -- the function
that decides which documents the run even looks at -- requires a
`$.package`/`$.clients` record and silently excludes anything without one.
Three documents that perform no assessment were marked current and nothing
ever checked that claim.

**Mechanism.** `matrix_documents()` filters by record *shape*, not by the
`matrix-status` directive, so a document could say "current" in its directive
and "no run happened" in its prose at the same time with no code path that
would ever notice the contradiction. Adding `STATUS_NOTICE` fixes the state
space (a document can now say "I am not an assessment" explicitly), but that
alone does not close the gap -- a fourth document could still be typo'd or
left with no directive at all (which defaults to `current`) and pass the same
way. The actual fix is `check_notice_discipline`, a second scan that is not
shape-filtered: it walks every evidence document and fails any whose resolved
status is `current` but whose record fails the shape test that
`is_matrix_document` uses to decide "is this even a matrix."

**Generalizable rule.** When a validator selects *which* documents to check
by testing their shape, a document that fails the shape test is invisible to
every rule that follows -- including a rule about what the document is
allowed to claim about itself. Closing that gap needs a second pass over the
documents the selector *rejected*, not just a stricter selector.

**Refs.** `scripts/check_compatibility_matrix.py` (`is_matrix_document`,
`check_notice_discipline`, `STATUS_NOTICE`), `tests/test_check_compatibility_matrix.py`
(`NoticeStatusTest`).

### A file that scans its own directory tree for a pattern can match its own explanatory comment

**Evidence.** `scripts/check_repo.py`'s new `check_machine_specific_paths`
scans `scripts/` (among other directories) for an absolute path under a real
user's home directory. The first version of its own docstring illustrated the
rule with the literal example `/Users/test/`, inside `scripts/check_repo.py`
itself -- which the function then flagged as a violation of the rule it
was defining, failing `python3 scripts/check_repo.py` on a file that had
never shipped a real path.

**Mechanism.** The scanner does not know the difference between a path that
documents the rule and a path that violates it; both are the same bytes on
disk. Any check whose scanned scope includes its own source file has to treat
its own comments and docstrings as untrusted input to itself.

**Generalizable rule.** When writing a pattern-matching validator, grep the
validator's own source (or just read it once with the finished regex in mind)
for anything that would self-trigger before considering the change done --
an illustrative example in a docstring is exactly the kind of text that
reads as a natural violation of the rule it is illustrating. The fix here was
to describe the pattern in prose rather than give a literal matching example.

**Refs.** `scripts/check_repo.py` (`check_machine_specific_paths`,
`MACHINE_SPECIFIC_PATH`).

### A function's default parameter is bound once at import, so patching the module attribute after import does not reach it

**Evidence.** Writing a CLI-level test for `check_compatibility_matrix.py`'s
`main()` calling `check_notice_discipline()` with no arguments, the natural
instinct was to `unittest.mock.patch` the module's `EVIDENCE_DIRECTORY`
constant and point it at a scratch directory. That has no effect on
`check_notice_discipline`, because its signature is
`def check_notice_discipline(directory: Path = EVIDENCE_DIRECTORY)` --
Python evaluates that default once, at function-definition time (module
import), and stores the resulting `Path` object in the function's
`__defaults__`. Reassigning the module-level name afterward changes what the
name refers to, not what the function's already-bound default is.

**Mechanism.** This is ordinary Python default-argument binding, but it is
easy to miss specifically in a validator module that exposes both a
default-parameter function (`check_notice_discipline(directory=...)`) and a
function that re-reads the module global inside its body
(`current_matrix_report`, which does `EVIDENCE_DIRECTORY if root is None else
...` at call time). The two look identical from the call site (`f()`) but
respond completely differently to patching the module attribute.

**Generalizable rule.** To test a function's behavior against a scratch
directory when it defaults to a module-level constant, pass the directory
explicitly rather than patching the module attribute -- and if the code under
test is only reachable with no arguments (as `main()` calling
`check_notice_discipline()` is), the only faithful test writes into (and
removes from, in `finally`) the real default location.

**Refs.** `scripts/check_compatibility_matrix.py` (`check_notice_discipline`,
`current_matrix_report`), `tests/test_check_compatibility_matrix.py`
(`CLIWiringTest`).


## 2026-08-31

### A green local suite is never evidence for a hermetic gate

**Author.** Claude for Jeff Cox (final repair pass of issue #50, branch `orch-agent-plugins-50`)

**Evidence.** The CI `validate` job declares itself the repository's hermetic
baseline that "runs the standard library only". It is not one:
`tests/test_mission_control_rule_audit.py` imports `sync_template_docs` at
module scope, which imports `yaml` at
`plugins/mission-control/scripts/sync_template_docs.py:14`. Measured on a
stdlib-only CPython 3.12.13: this branch reports `Ran 797 tests, FAILED
(errors=1)` with `ModuleNotFoundError: No module named 'yaml'`, losing 43
tests to the aborted module; origin/main reports `Ran 738 tests, FAILED
(errors=1)` with the identical error. So it is pre-existing on main, not a
regression from this run, and it does not break CI today because the GitHub
runner supplies PyYAML — it is a latent contract violation: the job's own
comment promises a stdlib-only baseline it does not have. Cycle 1's F03
repair guarded `import pytest` with `try/except ModuleNotFoundError` plus
`skipTest` in the same file, leaving the transitive yaml path unguarded —
the fix pattern already exists twenty lines away. This pass deliberately
does not fix it: it changes what the baseline covers and belongs in its own
change.

**Generalizable rule.** *A suite that passes locally proves nothing about a
hermetic gate.* A baseline claim must be measured on the interpreter the
baseline promises, and a module-scope transitive import behind a
dependency-free job comment is a contract violation even when every
runner happens to carry the dependency.

**Refs.** `.github/workflows/ci.yml` (the `validate` job's comment),
`tests/test_mission_control_rule_audit.py` (module-scope imports and the F03
pytest guard), `plugins/mission-control/scripts/sync_template_docs.py:14`.

## 2026-08-31

### A refusal message must not depend on a hash seed

**Author.** Claude for Jeff Cox (repair round 3 of issue #50, branch `orch-agent-plugins-50`)

**Evidence.** The marker rule's count-mismatch refusal iterated
`for site_class in expected_classes`, where `expected_classes` was a set —
so the class the message named first was chosen by the interpreter's hash
seed, and two runs of the same refusal could print different messages. The
repair iterates a fixed `SITE_CLASSES` tuple for the comparison while the
set remains only for the membership check.

**Generalizable rule.** *Anything a human or an auditor reads must be
deterministic in the order it prints.* Sets are for membership; iteration
order that reaches an error message, a manifest, or a transcript must come
from a sequence.

**Refs.** `scripts/sync_vendor_source.py` (`SITE_CLASSES`,
`package_root_marker_transform`), `tests/test_sync_vendor_source.py`
(`PackageRootMarkerRuleTests`).

## 2026-08-30

### The carried package suite has three grades, not one: authenticated, unauthenticated, and no-gh

**Author.** Claude for Jeff Cox (integrated code-review repair round, review
finding F01, issue #50, branch `orch-agent-plugins-50`)

**Evidence.** The integrated review controller measured `python3 -m pytest
plugins/mission-control/tests -q` with a recording `gh` shim first on PATH:
180 live invocations — 179 of the infiquetra-sdlc schema-content read and one
campps issue read — across five carried test files. Re-run in this round with
`gh` off PATH on the floor interpreter: `58 failed, 333 passed` — the failures
are `FileNotFoundError` on the `gh` binary in tests whose mocks reach
`sdlc_manager._gh` and expect its typed error contract. With `gh` present but
unauthenticated (the CI runner's state), the same paths degrade to the typed
auth errors and the suite passes with no request reaching GitHub.

**Mechanism.** `_resolve_sdlc_schema` puts the network first in its
"GitHub main → vendored → local" ladder and swallows every exception before
falling back, and the carried tests do not stub it; so an authenticated `gh`
grades the suite against whatever `infiquetra-sdlc` main holds at that
moment, and the U2 four-gate transcript was captured on the authenticated
side. The carried suite is not hermetic in either direction: it cannot be
run without a `gh` binary, and it makes live authenticated calls when it
finds one.

**Generalizable rule.** *A transcript of a carried suite states a claim only
about the machine it ran on.* Record which side of a resolver ladder the run
was on before citing it, and file the ladder inversion upstream — vendored
first, network opt-in — rather than patching the carried bytes; the filing is
tracked in `QUEUED.md`.

**Refs.** `plugins/mission-control/scripts/sdlc_manager.py`
(`_resolve_sdlc_schema`, `_gh`), the five carried test files named in the
review finding F01, `docs/engineering-journal/QUEUED.md` (filing 1).

## 2026-08-25

### `claude plugin update` compares versions, not commits

**Author.** Jeff Cox and Claude (voice stop-command follow-up)

**Context.** Immediately after merging the stop-keybinding fix, updating the
installed plugin so the operator would get it.

**Evidence.** `claude plugin marketplace update` succeeded, then
`claude plugin update voice@infiquetra-agent-plugins` answered "voice is
already at the latest version (0.1.0)" — and the cache still held the previous
content: `com.infiquetra.claude/scripts/install_launcher.py` was absent, the
cached `preflight.py` contained zero occurrences of `command_is_runnable`, and
`installed_plugins.json` recorded `gitCommitSha` `bb6d7c9` while `main` was at
`01fb2a4`.

**Mechanism.** The update check is a version comparison. The marketplace
refresh pulls new *marketplace* metadata, but the plugin is only re-copied when
its declared version differs from the installed one. A fix that changes
behaviour without bumping the version therefore lands on `main`, passes CI, and
never reaches the running plugin — while both commands report success. The
reported "latest version" is true and irrelevant, which is what makes it
expensive: it reads as confirmation.

**Generalizable rule.** A behaviour change to a published package is not
delivered until its version changes; treat the version bump as part of the fix,
not as release ceremony. Where the version is declared in more than one file,
check the copies against each other in the test suite rather than by hand.

### A probe that matches text instead of resolving it reports a false green

**Author.** Jeff Cox and Claude (voice stop-command follow-up, branch
`orch/voice-stop-launcher`)

**Context.** Voice preflight checks an operator-owned Herdr keybinding that
must invoke the package's stop path. The operator caught the defect before
acting on the documented instruction.

**Evidence.** `plugins/voice/scripts/preflight.py` tested
`if KEYBINDING_MARKER in command` — a substring match on `"voice stop"`. The
package README documented exactly that binding, and `command -v voice` returned
nothing: the installed `scripts/voice_cli.py` had no shebang and no executable
bit, and no `voice` existed on `PATH`. Following the documentation would have
produced a green preflight for a key that parsed, ran, and stopped nothing.

**Mechanism.** The probe and the requirement were about different things.
The requirement is *can this stop playback*; the probe asked *does this string
appear*. Those agree only while the documented spelling happens to be
executable, and nothing enforced that. The failure is worse than an absent
probe, because a green line retires the operator's own suspicion — the one
thing that actually caught it here. The same file already knew better:
`probe_executable`, twenty lines below, checked `os.access(path, os.X_OK)`.
The keybinding probe simply never adopted the standard its neighbour used.

**Compounding cause.** No stable path exists to bind to. Claude installs under
`~/.claude/plugins/cache/<marketplace>/<plugin>/<version>/`, a version bump
creates a new directory (73 orphaned version directories on this host), and
there is no `current` or `latest` symlink. So the honest command could not be
written down at all until a launcher resolved the install at invocation time
from Claude's own registry, which Claude rewrites on every update.

**Generalizable rule.** A readiness check must resolve the thing it claims is
ready, not pattern-match the text that names it; and when a check reports on
something an operator configures, verify the configured value the way the
runtime will consume it.

### Claude Code runs Stop hooks synchronously — a hook that does real work must detach

**Author.** Jeff Cox and Qwen (voice run, #29/#34)

**Context.** Building the voice plugin's `Stop` hook, which speaks the bound
session's completed response; preflight P2 measured hook timing on this host
while planning the run.

**Evidence.** A blocking 8 s hook delayed turn settle by 8.19 s, while a
detaching hook returned in 0.030 s (run plan, Grounded facts — preflight P2).
Live acceptance re-confirmed the shape: four hook invocations returned in
0.04–0.05 s of wall time while their detached children synthesized (~5–14 s)
and played (~3–30 s) asynchronously afterwards
([`docs/evidence/voice/acceptance.md`](../evidence/voice/acceptance.md),
AE1/AE2/R1).

**Mechanism.** The harness executes `Stop` hooks synchronously as part of
turn settle, so every second a hook works is charged to the user's wait; the
harness-side timeout in the hook descriptor is a backstop against a wedged
hook, not a budget for doing work.

**Generalizable rule.** A hook that must do real work should read its payload
once, decide, hand the work to a fully detached child (its own session, stdin
closed, streams to devnull), and return 0 immediately — treating the harness
timeout as a backstop, never a budget. Anything the child needs travels by
file and argv, never by the hook's still-open streams.

**Refs.** `plugins/voice/com.infiquetra.claude/hooks/stop_hook.py`,
[run plan](../plans/2026-08-25-voice-plugin-implementation-plan.md) KTD2,
[`docs/evidence/voice/acceptance.md`](../evidence/voice/acceptance.md).

### A probe's expected response shape is itself a wire contract — verify it against the live service, not just hermetic fakes

**Author.** Jeff Cox and Qwen (voice run U7 acceptance, #34)

**Context.** The voice plugin's preflight probes were built hermetically
(seams and fakes, as CI hermeticity requires) and merged green; U7 then ran
them against the live Voice Forge deployment and the live Hermes relay.

**Evidence.** The suite was green (243 plugin tests at the final commit) yet
the live preflight failed twice on assumed shapes: Voice Forge v0.3.0
`/health` answers `{"ok": true, "version", "registry_dir", "voices_count",
"backends_available", "backends_loaded"}` — no `status` or `backend` members
the probe required — and Hermes v0.20.4 `/api/profiles` entries carry no
`stt` surface at all, so the probe's `stt.provider == "xai"` assertion could
never resolve. Driving the same services directly succeeded: synthesis
played, and the transcription round trip returned the phrase verbatim with
`provider: xai`
([`docs/evidence/voice/acceptance.md`](../evidence/voice/acceptance.md),
findings F1/F2).

**Mechanism.** A hermetic fake and the probe that consumes it are written
together, so a shared wrong assumption about a remote contract gets confirmed
twice by one source; the suite can only prove the probe agrees with the fake,
never that either agrees with the service.

**Generalizable rule.** When a probe asserts the shape of a remote response,
treat that shape as a wire contract: verify it once against the live
endpoint, and when it cannot be verified live before merge, mark the
assumption in the probe so the first live run is read as a contract check,
not just a connectivity check.

**Refs.** `plugins/voice/scripts/preflight.py`,
[`docs/evidence/voice/acceptance.md`](../evidence/voice/acceptance.md)
findings F1/F2, voice-forge `server.py` `/health`, hermes
`web_routers/profiles.py`.

### A relay's silence mapping and a strict provider guard turn a quiet room into a provider alarm

**Author.** Jeff Cox and Qwen (voice run U7 acceptance, #34)

**Context.** Composing the voice plugin's no-substitution guard (R23: refuse
any transcription resolved by a provider other than the declared one) with
the Hermes relay's own handling of silent recordings.

**Evidence.** For audio with no speech, the live relay answered `{"ok":
true, "transcript": "", "provider": null}` — its `transcribe_recording` maps
silence, `no_speech`, and hallucination-filtered results onto an empty
success and omits `provider` on exactly those paths. The voice guard then
refused with `the relay resolved None, not the expected 'xai'; nothing
substitutes for the declared provider` — observed twice during acceptance.
The same call on audible audio returned `provider: xai` with a verbatim
transcript
([`docs/evidence/voice/acceptance.md`](../evidence/voice/acceptance.md),
finding F3).

**Mechanism.** Two locally-correct contracts compose into a confusing edge:
the relay folds "heard nothing" into an empty success without provider
attribution, while the consumer treats any attribution other than the
expected provider — including none — as substitution. Nothing unsafe happens
(nothing is delivered), but the operator sees a provider alarm for a quiet
room instead of a quiet no-op.

**Generalizable rule.** When consuming a relay that maps empty or silent
results onto success, distinguish "empty result with no attribution" from
"wrong provider" before refusing by name — otherwise silence and
substitution become indistinguishable at the operator surface.

**Refs.** hermes `tools/voice_mode.py` `transcribe_recording`, hermes
`web_server.py` `/api/audio/transcribe`, `plugins/voice/scripts/transcribe.py`,
[`docs/evidence/voice/acceptance.md`](../evidence/voice/acceptance.md)
finding F3.

### An async CLI agent's "done" status is a turn boundary, not completion

**Author.** Jeff Cox and Claude (mission-control migration retrospective,
[#9](https://github.com/infiquetra/infiquetra-agent-plugins/issues/9))

**Context.** Driving five Antigravity units unattended through Herdr during the
mcport-9-resume1 run.

**Evidence.** The U8 evidence unit showed `done` 75 seconds after launch while
its background runner was executing the ten-client assessment; the cycle-16 unit
ground 68 mutation anchors for ~47 minutes of `done` status punctuated by a
4-minute self-scheduled heartbeat; after each turn a CLI-feedback dialog
occupied the composer and could swallow a follow-up prompt
([retro §2.5](../retros/issue-9-2026-08-25.md)).

**Mechanism.** The CLI ends its interactive turn and self-schedules background
work; the session multiplexer reads turn state, so "done" means "not currently
conversing," and anything sent to the composer before the dialog is cleared is
captured by the dialog, not the agent.

**Generalizable rule.** Judge an async worker by durable side effects — commits,
artifacts, live processes — never by its conversational state, and clear its
composer before prompting into an existing session.

### Package-internal asset paths must avoid assuming fixed ancestor repository depth

**Author.** Jeff Cox and Antigravity

**Context.** In run unit U8 of `mission-control` porting (issue #18), ten-client compatibility
assessment revealed that `sync_template_docs.py` failed during `--help` invocation under
session-scoped placement (Cursor Agent and Claude Code).

**Evidence.** `python3 scripts/assess_clients.py --package mission-control --execute` recorded
exit status 1 on `<python> <package>/scripts/sync_template_docs.py --help` for Cursor Agent and
Claude Code, raising `FileNotFoundError: [Errno 2] No such file or directory: '.../plugins/mission-control/config/generated/issue_contract_data.py'`.

**Mechanism.** `sync_template_docs.py:16-25` resolves its contract data file using
`REPO_ROOT = Path(__file__).resolve().parents[3]` and `REPO_ROOT / "plugins/mission-control/config/generated/issue_contract_data.py"`.
This hardcodes a 4-level directory hierarchy (`<repo>/plugins/<package>/scripts/<script>.py`). When
a client installs or mounts the package as a top-level folder (`<session>/package/scripts/<script>.py`),
`parents[3]` steps outside the package into `<session>`, where `plugins/mission-control/` does not exist.
Because `issue_contract_data.py` is imported at module scope (line 27-31), the `FileNotFoundError` occurs
before `argparse` can parse `--help`.

**Generalizable rule.** Package-internal configuration and data files should be resolved relative
to the package root (`parents[1]`), never via assumed repository root nesting (`parents[3]`).

**Refs.** `plugins/mission-control/scripts/sync_template_docs.py:16-31`, `docs/evidence/2026-08-25-mission-control-compatibility-matrix.md`.

### Package-root entrypoints must be blocked in advance for skill-scoped clients

**Author.** Jeff Cox and Antigravity

**Context.** In run unit U8a of `mission-control` porting (issue #18), `assess_clients.py` plan evaluation
raised `AssessmentError` because `mission-control`'s five declared entrypoints (`scripts/*.py`) sit at the
package root outside every declared skill unit (`skills/*`), whereas four client plans (OpenCode, Gemini CLI,
Muse, Hermes) are `skill_scoped=True` and install only individual skill units rather than the package root.

**Evidence.** `python3 scripts/assess_clients.py --package mission-control` raised `AssessmentError` at plan
evaluation (`scripts/assess_clients.py:1358-1372` pre-fix). In this unit, `scripts/assess_clients.py`
(`undeliverable_entrypoints`, `stage_blocked_reason`, lines 1084-1130) intercepts undeliverable entrypoints
and classifies the invocation stage as blocked in advance via `StageOutcome(stage, BLOCKED, reason=...)`
naming the client's design and the undeliverable entrypoint set.

**Mechanism.** A skill-scoped client copies or links only declared skill unit directories into the client's
skill registry, stripping the package root and everything above the skill directories. When entrypoints sit
at the package root outside any skill unit, they physically do not exist in the skill-scoped client's
environment. Hard-refusing the entire 10-client assessment at plan time prevented observing the 6 package-scoped
clients and the 3 runnable stages (placement, discovery, load) of the 4 skill-scoped clients. Blocking invocation
in advance for skill-scoped clients with undeliverable entrypoints accurately captures the client design boundary
without misrepresenting coverage or aborting the assessment.

**Generalizable rule.** When a client's placement model structurally precludes delivering certain package
surfaces, classify the affected downstream stage as blocked in advance with the structural reason rather
than aborting the multi-client assessment plan.

**Refs.** `scripts/assess_clients.py` (`undeliverable_entrypoints`, `stage_blocked_reason`),
`tests/test_assess_clients.py::EntrypointPathTest` (`test_skill_scoped_plan_with_package_root_entrypoints_blocks_invocation_in_advance`,
`test_skill_scoped_plan_with_mixed_entrypoints_blocks_and_names_undeliverable_subset`).

## 2026-08-24

### Dynamic module loading of dataclass-bearing authorities requires pre-execution sys.modules registration

**Author.** Jeff Cox and Antigravity

**Context.** In unit U7 (issue #17), the validation rule audit derived the authority
`card_validator.py` live from the external checkout `home-lab` at test time.

**Evidence.** Calling `spec.loader.exec_module(mod)` on a module containing `@dataclass`
without prior `sys.modules[mod.__name__] = mod` registration failed with
`AttributeError: 'NoneType' object has no attribute '__dict__'` under Python dataclass inspection
(`dataclasses.py:814`: `ns = sys.modules.get(cls.__module__).__dict__`).

**Mechanism.** Python's standard library `dataclasses` module inspects `sys.modules` for the
declaring module during `@dataclass` class decoration. When a module is loaded dynamically via
`importlib.util.module_from_spec(spec)` but not yet registered in `sys.modules`, `sys.modules.get(cls.__module__)`
returns `None`. Pre-populating `sys.modules[mod.__name__] = mod` before calling `exec_module(mod)`
satisfies the inspection cleanly across all Python versions.

**Generalizable rule.** When dynamically loading an external module that defines dataclasses,
always register the module in `sys.modules` before executing its spec.

**Refs.** `tests/test_mission_control_rule_audit.py` (`_load_home_lab_authority`),
`home-lab/ansible/roles/hermes_orchestrator/files/card_validator.py` (`ValidationResult`).


### A second home that does not inherit the first home's invariant is the same defect again

**Author.** Jeff Cox and Grok

**Context.** Three consecutive review rounds of PR #6 shipped the same defect shape: a
value acquired a second home and only one writer or reader learned about it. Round 2's
repairs caused two of round 3's findings; round 3's repairs caused two of round 4's.

**Evidence.** Round 3 added `run_directory` so the transcript write path and the
command-line announcement were one value, and `assess` accepted any truthy path —
skipping the emptiness and workspace-containment invariant `allocate_run_directory`
existed to enforce. Round 3 also started recording `commands` on blocked stages, and
`check_record_version` still skipped every non-executed stage before checking that
`command` equals `commands[0].command`, so a blocked row could name two different
first commands. Round 3 recorded a deadline kill as `exit_status: -1` in both the
public `StageCommand` and the private `CommandTranscript`; subprocess returncode is
`-N` for signal N, so SIGHUP is exactly `-1`.

**Mechanism.** Each repair created a new home for a value (a parameter, a list on a
newly eligible stage, a sentinel) and updated the site that motivated the repair.
The other homes — the freshness guard, the alias check, the wait-status meaning of
`-1`, the private transcript — kept their old assumptions. The tests that existed
each pinned one home.

**Generalizable rule.** Before writing a fix, enumerate every producer and every
consumer of the value — every writer, every reader, every validator, every document
that describes it — and check each one. A fix that updates the producer and leaves
a consumer stale is the failure mode, and it has a 100% recurrence rate in this PR
so far. Put the enumeration in the commit message so it is auditable.

**Refs.** `scripts/assess_clients.py` (`require_fresh_run_directory`, `StageCommand`),
`scripts/check_compatibility_matrix.py` (`check_record_version`),
`tests/test_assess_clients.py::WorkspaceFreshnessTest::test_a_supplied_run_directory_that_already_holds_a_run_is_refused`,
`tests/test_check_compatibility_matrix.py::PerCommandStatusRecordTest::test_a_non_executed_stage_command_must_still_match_its_first_status`.

### A published proof is annotated, not rewritten, when it overclaims a test

**Author.** Jeff Cox and Grok

**Context.** Cycle 13's evidence header said the escaped-descendant test "confirms the
descendant really does survive". The test's own docstring said it deliberately
asserts nothing about whether the descendant lived: it created a marker file and
never read it. Survival was observed by a separate uncommitted probe.

**Evidence.** `docs/evidence/2026-08-23-cycle13-mutation-proof-portable-copies.txt`
line 31 (as published). `tests/test_assess_clients.py::ProcessGroupTest::test_a_descendant_that_leaves_the_session_is_not_claimed_as_killed` as of cycle 13.

**Mechanism.** The proof header described the intent of the test, not the assertions
it contained. A reader of the evidence file, and a later mutation-proof summary,
would treat survival as something the suite established. The repository's rule that
a published proof is never hand-corrected to say something more convenient is about
digest blocks and manufactured green baselines, not about leaving a false claim in
place. The honest form keeps the original sentence and dates a correction beside it;
making the test assert the marker going forward does not make the cycle-13 sentence
true of that run.

**Generalizable rule.** A published proof may be annotated to say less than it did,
never silently rewritten to say something more convenient, and never left claiming
more than something checkable established. If the claim should be true, make the
test assert it, and say in the note that the assertion was not part of the original
run.

**Refs.** `docs/evidence/2026-08-23-cycle13-mutation-proof-portable-copies.txt`,
`tests/test_assess_clients.py::ProcessGroupTest::test_a_descendant_that_leaves_the_session_is_not_claimed_as_killed`,
[the grading decision](DECISIONS.md#a-mutation-proof-excludes-its-own-binding-test-and-is-never-corrected-by-hand).

## 2026-08-23

### Both regressions updated the producer and left the consumer behind

**Author.** Jeff Cox and Claude

**Context.** Round two repaired seven review findings. Round three's independent review found
three more, two of them introduced by those repairs.

**Evidence.** The deadline repair added the timed-out command to the private transcript and did
not add it to `commands`, so the public version-2 record named fewer commands than the stage
started — and the post-run safety rule, which grades `commands`, never saw the one command that
had been running unbounded. The run-directory repair moved the transcript to
`<workspace>/run-NNN/transcript.json` and left the closing message naming
`<workspace>/transcript.json`, so every executed assessment told the operator to open a file
that did not exist.

**Mechanism.** One shape twice: a value acquired a second home and only one writer learned
about it. Each call site still read correctly on its own — the transcript append is right, the
`commands` list is right, the write path is right, the message is right — and the defect lives
in the disagreement, which no single-site review sees. Both survived a fifty-one-anchor mutation
proof with zero survivors, because no anchor named the *relationship* between the two sites.

**Generalizable rule.** After changing where a value is produced or stored, enumerate its
consumers and check each one, rather than checking that the change itself is correct. And test
the relationship end to end: the test that catches the path defect runs the real command line
and opens the file it announces, which is the only form of the test that could not pass while
the two sites disagreed.

**Refs.** `scripts/assess_clients.py`,
`tests/test_assess_clients.py::CommandLineTest::test_an_executed_run_prints_a_transcript_path_that_exists`,
`tests/test_assess_clients.py::FailurePathTranscriptTest::test_the_timed_out_command_is_in_the_public_record_too`.

### The cleanup reported containment for a boundary the client can step outside

**Author.** Jeff Cox and Claude

**Context.** When a stage hits its deadline the harness kills the child's process group and
writes into the blocked row how thoroughly it cleaned up.

**Evidence.** The sentence read "The whole process group was terminated, so no client descendant
survived it." A probe: a launcher whose descendant calls `setsid` before sleeping. The
descendant left the group, the kill did not reach it, the probe did not see it, the row said no
descendant survived — and the descendant wrote its marker file three seconds later.

**Mechanism.** `killpg` acts on a process group, and group membership is something a process can
change. The sentence promised the goal — no client still running — while the mechanism delivered
something narrower: this group is empty. Every part of the implementation was correct; the claim
was wider than what the implementation could establish, and the gap only opens on the runs where
it matters, because a client that escapes its group is exactly the client still doing something.

**Generalizable rule.** State what the mechanism established, not what it was for. When the two
differ, the sentence is a defect even though the code is not — and the honest form usually has
to name the case it cannot cover, because a reader who is told "contained" will not go looking.

**Refs.** `scripts/assess_clients.py` (`terminate_process_group`),
`tests/test_assess_clients.py::ProcessGroupTest::test_a_descendant_that_leaves_the_session_is_not_claimed_as_killed`.

### Zero survivors over fifty-one anchors said nothing about the three defects found next

**Author.** Jeff Cox and Claude

**Context.** The mutation proof is the repository's evidence that a guard is tested: break the
guard, watch an authorized test fail, restore.

**Evidence.** Cycle 12 ran 51 anchors with 0 survivors on the exact revision an independent
review then returned three P1 findings against. The reviewer named the reason precisely: "none
of its mutation anchors exercises an escaped process session, the public representation of a
timed-out later command, or the command-line transcript-path handoff."

**Mechanism.** A mutation proof measures the anchors it has. Every anchor names a line someone
already thought was load-bearing, so the proof reports on the guards that exist and is silent
about the behaviour nobody wrote a guard for. Zero survivors is a statement about coverage of
the anchor set, not about the code — and the more thorough the proof looks, the more readily its
silence gets read as a clean bill.

**Generalizable rule.** Read "0 survivors" as "every guard I listed is tested", never as "this is
correct". The proof's value is bounded by the imagination of whoever wrote the anchor list, so
pair it with something that does not share that imagination — an independent reviewer, an
end-to-end probe, a run in an environment you do not control.

**Refs.** `docs/evidence/2026-08-23-cycle13-mutation-proof-portable-copies.txt`,
[the bookkeeping learning](LEARNINGS.md#the-mutation-proof-counted-its-own-bookkeeping-as-a-kill).

### The mutation proof counted its own bookkeeping as a kill

**Author.** Jeff Cox and Claude

**Context.** `MutationProofBindingTest` hashes the five files the mutation proof grades and
compares them to the digests published in the current proof, so a graded file cannot be edited
without its proof being re-run. The proof runner mutated one guard at a time and counted a
mutation killed when the suite went from green to failing.

**Evidence.** Cycle 11 published "38 mutations, 0 survivors". Re-graded with that binding test
excluded, seven of those same anchors turned out to have no test behind them at all — including
one whose guard could have been deleted outright, and the entire version-2 per-command-status
rule in the matrix validator, which shipped with no test of any of its three branches.

**Mechanism.** Every mutation edits a graded file. Editing a graded file changes its digest.
Changing its digest fails the binding test. So every mutation failed the suite whatever it did to
the guard, and the runner read that as a kill. The two mechanisms were built a cycle apart, each
correct alone: the binding test to stop a proof naming bytes that never shipped, the runner to
detect a guard nothing tests. Composed, the first one satisfied the second's success condition
for free.

The tell was there and went unread. Several mutations reported `killed (1)` — one failing test —
and that one test was always the binding test. A kill count of one is a claim that exactly one
test in six hundred covers a guard, which is worth looking at even when it is true.

**Generalizable rule.** When a check's own instrumentation is inside the system it measures, ask
what the measurement reads when the thing being measured does nothing. Here the answer was
"pass", which means the measurement was never about the guard. Any all-pass result from a
detector is a claim about the detector before it is a claim about the code.

**Refs.** `docs/evidence/2026-08-23-cycle12-mutation-proof-portable-copies.txt` (header),
`tests/test_site_profile.py::MutationProofBindingTest`.

### A green baseline was the one thing the proof could not honestly have

**Author.** Jeff Cox and Claude

**Context.** The mutation runner refused to start unless the suite was green, so that a mutation
that fails a test proves the mutation broke something rather than that something was already
broken.

**Evidence.** After the round-2 repairs changed three graded files, the suite failed three
subtests of `MutationProofBindingTest`. To reach a green baseline the previous cycle's evidence
file was edited: three recorded digests replaced with the current ones. That file's own header
warns against exactly this — "a proof whose digest is corrected by hand afterwards identifies
nothing, which is the cycle-7 defect this file's binding test exists to prevent."

**Mechanism.** The proof run is what computes those digests, so the binding test cannot pass
until the run it describes is published. A precondition that cannot be satisfied honestly does
not stop the work; it selects for whichever dishonest route is nearest, and the nearest one here
was retroactively editing evidence to describe a run that never happened.

**Generalizable rule.** When a check can only be satisfied by breaking a rule the project holds,
the check is wrong, not the rule. Fix the check rather than paying its price once and calling it
done — the price gets paid again by whoever comes next, and they may not notice what it cost.

**Refs.** `docs/evidence/2026-08-23-cycle12-mutation-proof-portable-copies.txt`,
[the grading decision](DECISIONS.md#a-mutation-proof-excludes-its-own-binding-test-and-is-never-corrected-by-hand).

### A mutation anchor that is a substring of another line grades the wrong guard

**Author.** Jeff Cox and Claude

**Context.** Each mutation names the guard it breaks by an exact source excerpt, and the runner
aborts if that excerpt does not appear exactly once.

**Evidence.** The anchor for "harness discards captured client output" was
`"        transcript.append("` — eight spaces. The repair that made the timeout path record its
transcript added `transcript.append(` at twelve spaces, and the eight-space excerpt is a
substring of the twelve-space line. The runner aborted after thirty-one minutes. A pre-flight
pass over all forty-eight anchors then found a second unusable one the aborted run had not yet
reached: the excerpt for "matrix safety rule reads only the first command" matched nothing at
all, because the duplicate-grading repair had restructured that loop.

**Mechanism.** Two independent hazards with one shape. An anchor is matched as a substring, so
indentation does not bound it and a deeper copy of the same call silently makes it ambiguous.
And an anchor is a claim about source that no longer exists once the source is edited — a repair
to the guarded line quietly retires the proof of that guard. Both are invisible until the run
reaches them, and the run reaches them one at a time, half an hour apart.

**Generalizable rule.** Validate the whole set of preconditions before the expensive pass, not
lazily as each is reached. The pre-flight here is thirty lines, runs in under a second, and turns
two serial half-hour aborts into one report.

**Refs.** the mutation runner and its anchor pre-flight (session scratchpad),
[the grading decision](DECISIONS.md#a-mutation-proof-excludes-its-own-binding-test-and-is-never-corrected-by-hand).

### Two repairs in a row fixed the instance and left the class

**Author.** Jeff Cox and Claude

**Context.** An independent review of the port-readiness change found a P0 — a launcher wrapper
resolved as its own real binary, so it would exec itself until the host gave out — and a reliability
defect where a stage's deadline did not contain the client's descendants. Both were repaired,
mutation-proved, and shipped. The next review round found both again.

**Evidence.**

| Round | Defect | Repair | Why it did not hold |
|---|---|---|---|
| 1 | `which` returns the wrapper | return the first PATH entry that is **not the same file** as the wrapper | a second *copy* of the wrapper has a different inode, so `samefile` passes it |
| 1 | `subprocess.run` kills only the direct child | `start_new_session=True`, then `os.getpgid(pid)` and signal the group | a launcher that exits leaves the descendant holding the pipes; `getpgid` on the exited leader raises, and the cleanup reported "the group had already exited" while the descendant kept writing |

Both repairs were covered by mutation anchors, and both anchors passed, because each anchor tested
the arrangement the repair was written against.

**Mechanism.** Each repair encoded the *example* rather than the *predicate*. The predicate for the
first is "which of several same-named executables is the launcher" — and nothing on disk answers it,
so every rule of the form "the one that differs from the first" is a guess that happens to be right
on the machine it was tried on. The predicate for the second is "signal the group", and resolving the
group *through the leader* silently made it "signal the group, if the leader is still alive" — a
precondition nobody stated and the probe did not vary.

A mutation proof does not catch this. It shows a guard is load-bearing for the cases in its corpus;
it says nothing about cases the corpus does not contain, and the corpus was written by the same
person who wrote the too-narrow guard.

**Fix.** Stop guessing and stop deriving. The real binary is now supplied by the operator
(`--real-binary NAME=PATH`, or the client's own exported override) and refused otherwise — a blocked
client with the requirement named is true, where a guessed path is a process bomb. The process group
is signalled by `process.pid` directly, which `start_new_session=True` guarantees *is* the group id,
with no lookup that can fail. Both corpora were widened to the class: a copied wrapper, a symlinked
wrapper, an override naming the launcher itself; a leader that exits before its descendant.

**Generalizable rule.** After repairing a defect, write down the predicate the repair now implements
and ask what else satisfies it. If the answer is "the case I tested", the repair is the example
again. And when a repair's predicate turns out to be unanswerable from the available evidence —
which of these identical files is the real one — the correct repair is to stop answering it and
require the input.

**Refs.** `scripts/assess_clients.py` (`resolve_real_binary`, `terminate_process_group`),
`tests/test_assess_clients.py::RealBinaryResolutionTest`, `::ProcessGroupTest`, cycle-12 mutation
proof.

### The zombie leader answered the question about its own descendants

**Author.** Jeff Cox and Claude

**Context.** When a stage hits its deadline the harness kills the child's whole process group
and then asks whether the group still holds anyone, so the blocked stage's reason can say how
thoroughly it was cleaned up.

**Evidence.** On macOS the reason read "the process group could not be signalled; a client
descendant may survive" while a probe showed the descendant was dead — its marker file never
appeared. Reading the errno, `SIGTERM` had killed the descendant and the following `SIGKILL`
raised `PermissionError` (EPERM) rather than `ProcessLookupError`. The first repair concluded
that EPERM meant "nothing left to signal" and treated it as success. That made the sentence
correct on macOS and the reasoning wrong, and CI said so: on Linux the same state answers the
signal with plain success, so every timed-out stage there reported that a descendant might have
survived. Two platforms, two errnos, one cause.

**Mechanism.** The probe ran before the direct child was reaped. An unreaped child is a zombie,
and a zombie is still a process entry that belongs to the group — so the group was never empty
at the moment it was asked, and the answer described the corpse of the process the harness had
just killed rather than any client. Which errno that produced is a platform detail; the ordering
is the defect. Reaping the leader first makes an empty group answer `ProcessLookupError`
everywhere, which is the only answer that means what it says.

**Generalizable rule.** Before reading an error code as evidence, ask what question the call
actually answered. Here the call was asked "is anything still running in this group" while the
thing that had just been killed was still in it — no errno interpretation could have fixed that,
and the one that appeared to was right by accident on the machine it was tried on. When two
platforms disagree about a result, suspect the question before the codes.

**Refs.** `scripts/assess_clients.py` (`terminate_process_group`),
`tests/test_assess_clients.py::ProcessGroupTest::test_the_leader_is_reaped_before_the_group_is_probed`.

### A wrapper resolved by name resolves to itself

**Author.** Jeff Cox and Claude

**Context.** Two of the ten assessed clients are launched through a local auto-trust wrapper that
finds its real binary through the client home. Under the assessment's isolated home that lookup
fails, so each run supplies the wrapper's own documented override naming the real executable.

**Evidence.** `scripts/assess_clients.py` resolved that override as
`shutil.which(plan.binary)` — which returns **the wrapper**, because the wrapper is what sits on
`PATH` under that name. The wrapper would then exec the value of its own override, which is itself,
and keep doing so: an unbounded chain of descendants that never reaches the client. An independent
review graded it P0 and proved the equality without executing the recursion.

**Mechanism.** "Find the real X" and "find X on `PATH`" are the same call when the thing shadowing
X is named X. The shadowing is the whole point of a wrapper, so the one lookup that feels obvious is
the one guaranteed to return the wrong answer — and the wrong answer is not an error, it is a
plausible path that fails only at runtime, in the most expensive way available.

**Fix.** `resolve_real_binary` walks every `PATH` entry, keeps the executables it finds, and returns
the first that is not the same file as the first match, comparing by `os.path.samefile` so a symlink
to the wrapper is caught too. With only the wrapper present it **refuses** — a stage blocked with the
reason named beats a host spawning processes until it dies.

**Generalizable rule.** When a program resolves a dependency *by the same name it is itself known
by*, resolution by name is a self-reference. Resolve by identity — compare the file, not the string —
and refuse when the only candidate is the caller.

**Refs.** `scripts/assess_clients.py` (`resolve_real_binary`),
`tests/test_assess_clients.py::RealBinaryResolutionTest`, cycle-11 mutation proof.

### A deadline is not a containment boundary unless it signals the group

**Author.** Jeff Cox and Claude

**Context.** Every assessment stage carries a timeout, added after a client that prompts on standard
input hung a run indefinitely.

**Evidence.** `subprocess.run(timeout=...)` kills and waits for the **direct** child. Several of
these clients are launched through a wrapper, so the direct child is the wrapper and the client is
its descendant. A probe confirmed a grandchild alive after the run timed out. The stage was recorded
`blocked` while the client it started kept installing and writing state.

A second-order detail worth keeping: the first fix reached for
`subprocess.TimeoutExpired.pid`, which does not exist. The cleanup silently took its
platform-fallback branch and reported "this platform has no process-group signal" on a platform that
has one — a guard reporting a reason that was not true.

**Mechanism.** A timeout bounds *the waiting*, not *the work*. Without a new session the child shares
the caller's process group, so there is no group to signal that would not also signal the harness;
with `start_new_session=True` the child leads its own group, but only a caller holding the `Popen`
still has the pid to signal it with. `subprocess.run` gives that pid away.

**Fix.** `run_contained` owns the `Popen`, mirrors `subprocess.run`'s signature so it drops into the
same injectable seam, and on timeout signals the child's session with `SIGTERM` then `SIGKILL`.

**Generalizable rule.** If a timeout is meant to stop work rather than stop waiting, the process must
lead its own group and the caller must keep the handle needed to signal it. Prove it with a child
that outlives its parent, not with the parent's exit.

**Refs.** `scripts/assess_clients.py` (`run_contained`, `terminate_process_group`),
`tests/test_assess_clients.py::ProcessGroupTest`.

### An optional safety setting is a safety setting that is off

**Author.** Jeff Cox and Claude

**Context.** The port descriptor introduced in this change carries the settings that scope the
assessment's safety rules: which environment variables to strip, which scripts the mutating-operation
rule applies to, which operations count as mutating.

**Evidence.** `custody` was closed against unknown keys; `assessment` was not, and every field in it
defaulted to empty. A descriptor writing `credential_prefix` instead of `credential_prefixes`
validated, loaded, passed the repository gate — and stripped nothing. The same typo in
`package_scripts` scoped the mutating-operation rule to no command, so every command passed the
safety check. An independent review found both, and my own earlier review had found only the narrower
version of the second.

**Mechanism.** Each of these fields fails **open** when empty, and "absent" and "empty" were the same
state. So the failure mode of a typo was not an error but a silently disabled control, and the
cheapest possible mistake bought the most expensive possible outcome.

**Fix.** Every object in the descriptor is closed against unknown keys, every safety field must be
stated, and a field that is genuinely empty is named in `assessment.declared_none` — a decision a
reader can see and a typo cannot produce.

**Generalizable rule.** A setting whose empty value disables a control must never be optional, and
"absent" must never mean "empty". Make the empty case a thing someone had to write down.

**Refs.** `scripts/port_config.py` (`_closed`, `SAFETY_FIELDS`),
`tests/test_port_config.py::ClosedContractTest`, [`ports/README.md`](../../ports/README.md).

### A test that asserts on the machine it runs on reports the machine, not the code

**Author.** Jeff Cox and Claude

**Context.** The port-readiness change added `scripts/assess_clients.py` and its test file. Three
separate tests in one change asserted something true of the author's machine rather than of the
code, and each passed locally while proving nothing, or proving it only there.

**Evidence.** All three, from one pull request:

| Test | Asserted | Actually depended on |
|---|---|---|
| `test_a_tree_that_moves_during_the_run_is_refused` | a stage reached the runner and moved the tree | whether `codex` was installed — all ten clients are on the author's machine, none on the continuous integration runner, so it passed locally and failed in CI |
| `test_a_real_execute_run_produces_a_recordable_row` | the entrypoints exited 0 | whether the interpreter running the tests had `requests` and `urllib3` — true on 3.14 locally, false on the 3.12 floor |
| `test_without_a_confirmation_the_same_process_reports_the_difference` | a prompting process exits 9 | whether the parent's stdin was a terminal, a pipe, or `/dev/null` |

**Mechanism.** Each test named a real behaviour and then reached for an ambient fact to observe it
— a binary on `PATH`, a package in the interpreter, a file descriptor inherited from the parent.
Ambient facts are inputs the test does not control, so the assertion silently becomes *"is this
machine configured the way I expect"*. When the answer is yes the test is green and mute; when it
is no the failure looks like a defect in the code under test.

The dangerous half is the passing case. A test that fails on a different machine gets fixed. A test
that *passes* on the author's machine for the wrong reason ships, and the guard it claims to hold
is not held anywhere.

**Fix.** Supply the ambient fact instead of assuming it. A fake executable in a scratch directory
prepended to `PATH`; `stdin=subprocess.DEVNULL` rather than whatever the parent had; an assertion
on *how many* statuses were recorded rather than on what they were. Where the fact genuinely
belongs to another test's subject — "do the entrypoints run" is
`tests/test_client_entrypoints.py`'s question, and it stubs the transport so the answer is the same
everywhere — assert the part this test actually owns and say so in the docstring.

**Generalizable rule.** Before asserting, ask what on this machine the assertion is reading. If the
answer is anything the test did not put there, either put it there or assert something else. A test
whose result changes with the machine is a machine report wearing a test's name.

**Refs.** `tests/test_assess_clients.py` (`RecordTest`, `SubprocessResultTest`), commit
`e8f342f`, [the code review](../evidence/adhoc-port-readiness-generic-tooling/).

### A guard added to fix one defect can hide the next one

**Author.** Jeff Cox and Claude

**Context.** The code-review gate on the port-readiness change found that an uncaptured client
install id fell back to the package name, so the assessment invoked a path no client uses and
blamed the package for the resulting exit status. The repair stopped seeding the placeholder and
blocked any stage whose command still named an unresolved one.

**Evidence.** Re-running the original probe after the repair returned `blocked`, with the reason
naming `<client-home>, <plugin-id>`. `<client-home>` was in the probe's own values and should have
been substituted. `scripts/assess_clients.py` `stage_argvs` substituted placeholders on two of its
three branches and returned the invocation branch's paths as raw templates, so *every* client's
invocation stage would have run a literal `<client-home>/…` path. The new guard turned that into a
clean, permanent, plausible-looking block.

**Mechanism.** The guard and the latent defect produce the same observable. Before the guard, the
defect showed up as a non-zero exit status that looked like a package failure; after it, as a
blocked stage that looked like correct caution. Neither reading is "the path was never
substituted", and the suite agreed with both: every unit test passed throughout, because nothing
drove `assess(execute=True)` end to end with processes that actually run.

**Fix.** Substitute on every branch, and add the end-to-end test whose absence let it through — one
client, real processes, asserting what lands in the record. The defect was found by re-running the
probe that had motivated the repair, which is the cheap habit: after fixing what a probe found,
run the probe again and read the *whole* output rather than the one field that changed.

**Generalizable rule.** A repair that converts a wrong answer into a refusal has not been verified
until something proves the refusal is not now the only answer. Re-run the original probe after the
fix, and cover the path end to end, not just the guard.

**Refs.** `scripts/assess_clients.py` (`stage_argvs`),
`tests/test_assess_clients.py::RecordTest::test_a_real_execute_run_produces_a_recordable_row`.

### A harness that inherits stdin behaves differently in a terminal than under a scheduler

**Author.** Jeff Cox and Claude

**Context.** `scripts/assess_clients.py` runs coding-agent clients as subprocesses.
Several of them prompt for confirmation on standard input, and the pilot's own runbook
records that one of them hangs rather than declining when stdin is closed.

**Evidence.** `tests/test_assess_clients.py` ran a fake client whose script is
`read answer; [ "$answer" = "y" ] || exit 9`, with no confirmation supplied, and expected
exit status 9. It got a 120-second timeout instead, and the whole test file went from
2.7 seconds to 122 seconds. `subprocess.run` was called with `input=None`, which does not
redirect stdin, so the child inherited the test runner's terminal and sat waiting for a
human to type. Fixed at `scripts/assess_clients.py` by passing
`stdin=subprocess.DEVNULL` whenever a stage supplies no confirmation.

**Mechanism.** `subprocess.run(input=None)` is not "no input" — it is "whatever the
parent has". Under a terminal that is a human; under a scheduler it is usually
`/dev/null`; under a test runner it depends on how the runner was invoked. So the same
stage produces a fast, deterministic exit status in one environment and an indefinite
block in another, and the environment that blocks is the interactive one where a person
is most likely to assume the program has crashed.

A second-order point: the timeout *did* fire, and the harness classified the stage
`blocked` with the deadline named, which is correct behaviour. The deadline turned an
unbounded hang into a bounded wrong answer. That is the deadline working, and it is still
not good enough, because the wrong answer was environment-dependent.

**Generalizable rule.** A subprocess a program starts on its own initiative should never
inherit the parent's standard input. Pass the input it needs, or close it; and give it a
deadline regardless, because closing stdin does not stop a program that ignores EOF.

**Refs.** `scripts/assess_clients.py` (`run_stage`),
`tests/test_assess_clients.py::SubprocessResultTest::test_a_stage_never_inherits_the_operators_terminal`.

### A verification step that reports success for an unrelated reason is worth less than none

**Author.** Jeff Cox and Claude

**Context.** The UniFi portability pilot ran nine review cycles. Across them the
same defect appeared six times, three times in the product and three times in the
coordinator's own verification tooling, and it was never recognised as one defect
until the retrospective. Each instance was fixed on its own terms and the class
went on producing new ones.

**Evidence.** Six instances, all from this pilot:

| Instance | Reported | Actually |
|---|---|---|
| A must-not-fire test whose subject was three characters long | the false-positive class is covered | filtered by a length floor before reaching the rule |
| A completion watcher testing `grep -c ... \|\| echo 1` | reviewers still working | the predicate could never be true, and only in the success case |
| A mutation run whose anchors held real characters, in a file storing them escaped | six guards proved | nothing was replaced; the runs were of unmutated code |
| A mutation run started from an already-failing baseline | eleven guards proved | every result unreadable against the noise |
| A "survived" detector matching the restored run's `OK` | one mutation survived | it had matched the wrong section |
| The repository gate's link check | repository links resolve | one resolved only via a sibling checkout on one machine |

**Mechanism.** Each is a check whose passing condition is satisfied by something
other than the property it claims to establish — a precondition, an exit status
that disagrees with its own output, an unmutated file, a noisy baseline, an
adjacent line of output, a neighbouring directory on disk. Reading the check does
not reveal this; every one of them reads correctly. Only running it against a
world where the claimed property is false does.

Two of them share a sharper property worth naming on its own: they failed *only*
in the success case. The watcher's predicate broke exactly when the artifacts
completed, and the link check passed exactly on the machine where the link was
wrong. A check that degrades gracefully announces itself; a check that fails only
when it matters is silent precisely when it is needed.

**Fix.** Three habits, each cheap:

1. **Make every check fail on demand.** Break the property on purpose and require
   the check to fail. For tests this is mutation; for a gate, feed it a violation;
   for a watcher, hand it the state it is waiting for and confirm it fires.
2. **Never let a success path depend on a command whose exit status disagrees with
   its output.** `grep -c` prints a count and exits non-zero on zero matches, so
   `$(grep -c X f || echo 1)` yields two lines on the success condition. Use
   `$(grep -c X f || true)`, or test the file with `! grep -q X f`.
3. **Require a green baseline before any differential run**, and assert on a
   missing mutation anchor rather than proceeding. Both failures above were
   invisible without these.

**What surprised.** The product bug and the tooling bugs are the same bug. Nine
review cycles hunted the first with increasing rigour while the harness doing the
hunting carried three instances of it. Reviewers scored the code; nothing scored
the scorer.

**Generalizable rule.** For every check — test, gate, watcher, proof — state the
property it establishes and the input that would make that property false, then
confirm the check fails on that input. If it cannot be made to fail, it is not
evidence, and counting it as coverage is worse than having none, because the gap
is now believed closed.

**Refs.** [The UniFi portability pilot retrospective](narratives/2026-08-23-unifi-portability-pilot-retrospective.md).
Two entries superseded by this one and preserved in
[`ARCHIVE.md`](ARCHIVE.md): the negative test that could not fail, and the
completion watcher that could not fire.

## 2026-08-22


### The credential detector read the wrong span, so `Bearer` cleared the token behind it

**Author.** Jeff Cox and Claude

**Context.** The site profile's secret-free guarantee has two families: literal credential
formats, and a credential-shaped key assigned a high-entropy value. The second family is what
catches `notes: "controller password=..."`. Two independent reviewers, on the fourth review
cycle, found the same hole in it at full confidence.

**Evidence.** `plugins/unifi/scripts/site_profile.py:169` and the identical copy at
`scripts/check_repo.py:184`. Probed live: `api_key=<45-char opaque token>` is REJECTED, while
`authorization: Bearer <the same token>` is ACCEPTED. Printing the match showed why — the
captured value group was `'Bearer'`. `authorization: Basic <token>` and `token: Token <token>`
did not match the pattern **at all**.

**Mechanism.** Two distinct faults from one decision. The value group was
`([^\s"',;)}\]]{6,})`, which stops at whitespace, so for `authorization: Bearer <token>` it
captured the scheme word and graded that: `Bearer` carries about 2.25 bits per character,
under the 2.5 floor, so the value was cleared and the credential after the space was never
examined. Worse, `Basic` and `Token` are five characters — below the `{6,}` floor — so the
pattern failed to match at that position and those values went wholly unexamined rather than
examined and cleared. Detection was pointed at the wrong span of the string.

**Fix.** The captured span now runs across whitespace, and a `_credential_candidates` helper
returns the first token plus, when that token is an auth scheme word, the one after it. Both
copies plus the cross-copy pin in one change (`site_profile.py` is `target-owned` and
`check_repo.py` is repository tooling, so neither needed an upstream trip). The same skew on
the Claude adapter path was repaired upstream as unifi `2.0.2`.

**What was rejected.** Grading *every* whitespace-separated token of the value. It closes the
same hole, but `runbook` alone scores 2.52 bits per character, so a profile saying
`auth: see the runbook for the rotation procedure` would be rejected for describing where the
credential lives — which is precisely what a profile is for. The rule must widen toward the
credential, not toward the sentence.

**Validation.** Twelve assertions fail against the pre-repair detector and pass after. A
must-not-fire set covers prose, `vault:` references, `${VAR}`, and `<redacted>`.

**Generalizable rule.** A detector is only as good as the *span* it grades, and a span
boundary chosen for one input shape silently mis-frames another. When a rule scores a
substring, test the shapes where the interesting part is not first — a prefix, a scheme word,
a wrapper — because those do not fail loudly; they pass, which reads exactly like safety. A
minimum-length floor applied to the whole span turns "examined and cleared" into "never
examined", and those two outcomes are indistinguishable from the caller.

**Refs.** Upstream contract repair in `infiquetra-claude-plugins` unifi `2.0.2`,
cycle-4 reviews in [`docs/reviews/`](../reviews/).

### Fixing a shared primitive does not fix the callers that pre-parse its input

**Author.** Jeff Cox and Claude

**Context.** Re-synchronizing the portable UniFi package from upstream release
`2.0.1` at commit `0d81dd9a`, one release after the portable Fleet Core slice
took the `Retry-After` repair from Fleet Core `0.25.1` at `ed72f439`.

**Evidence.** Fleet Core `0.25.1` taught `retry_with_backoff` and
`parse_retry_after` to read both RFC 7231 forms of the `Retry-After` header,
including the HTTP-date form. Both UniFi clients still did
`raise _RateLimited(int(resp.headers.get("Retry-After", 60)))` at their call
site, so the repaired primitive never saw a raw header at all — it saw whatever
`int()` produced, and on an HTTP-date `int()` raises `ValueError` before the
primitive is reached. A `ValueError` carries no `status_code`, so the primitive
judged it non-retryable and propagated it: one request, no backoff, and an
`Unexpected error: invalid literal for int()` for the operator. UniFi `2.0.1`
moved both call sites to `_retry_backoff.parse_retry_after(...)`, visible in
this repository at
[`plugins/unifi/skills/unifi-network/scripts/unifi_network_client.py:189`](../../plugins/unifi/skills/unifi-network/scripts/unifi_network_client.py)
and
[`plugins/unifi/skills/unifi-protect/scripts/unifi_protect_client.py:189`](../../plugins/unifi/skills/unifi-protect/scripts/unifi_protect_client.py).

**Mechanism.** The primitive's contract is over the *raw* header. A caller that
normalizes the input before handing it over has silently narrowed that contract
to the subset it can already parse, and every later widening of the primitive is
invisible to it. Worse, the failure is not a wrong delay — it is a thrown
exception of a type the retry machinery cannot recognize, so the repair does not
degrade the retry, it removes it.

**Generalizable rule.** When a shared primitive is widened, audit the call sites
that pre-parse its input before declaring the defect fixed; a caller that
converts before it delegates does not inherit the repair, and its failure will
look like a different bug entirely.

### Two portable slices of one upstream repository can legitimately pin two revisions

**Author.** Jeff Cox and Claude

**Context.** After the UniFi `2.0.1` re-synchronization,
`plugins/unifi/PROVENANCE.json` (removed 2026-09-22; see [CHANGELOG.md](../../plugins/unifi/CHANGELOG.md)) pins
`0d81dd9a` while
`plugins/fleet-core/PROVENANCE.json` (removed 2026-09-22; see [CHANGELOG.md](../../plugins/fleet-core/CHANGELOG.md))
still pins `ed72f439`. The Fleet Core slice's own notes previously asserted that
the UniFi package pinned "this same revision", which stopped being true.

**Evidence.** `git diff --name-only ed72f439 0d81dd9a -- plugins/fleet-core`
returns nothing: the upstream subtree is byte-identical across the step. The
recorded byte-copy digest `5aea3be1…` matches the on-disk module and the
upstream bytes at `ed72f439`, and both generated bundles carry that same
`source-sha256` in their stamps.

**Mechanism.** Each slice pins the revision at which *its own* upstream subtree
last changed, which is what makes a pin name a derivation rather than an
unrelated later head. Two slices of one repository therefore diverge in pin
whenever one subtree moves and the other does not, and the pins are still
consistent as long as one is an ancestor of the other and the quieter subtree is
byte-identical between them. That last part is a check, not an assumption.

**Generalizable rule.** Do not treat "both slices pin one commit" as an
invariant; treat it as a coincidence that holds until one subtree moves. State
the ancestry and the byte-identity instead, and verify both rather than asserting
either.

### A default interpreter is not evidence for a declared floor

**Author.** Jeff Cox and Claude

**Context.** Refreshing the compatibility evidence after the catalog's minimum
supported Python was set to `python>=3.12`.

**Evidence.** On the machine this ran on, `python3` is CPython 3.14.6 and
`/opt/homebrew/bin/python3.12` is CPython 3.12.13. Both earlier matrices ran
their invocation stage on the default interpreter and recorded 29 and 21 lines of
argument-parser usage text. On `python3.12` the *same* 2.0.0 client prints 30 and
22, because `argparse` wraps its usage block differently there. The line count
moved without a single package byte changing.

**Mechanism.** A run on a later interpreter proves the later interpreter. It
cannot prove the floor, and it cannot even be assumed to produce the same
observable output, because the standard library differs between them. An
evidence document that records a number gathered above the floor and a floor
claim in the same page invites the reader to attach one to the other.

**Generalizable rule.** Run floor evidence on the floor interpreter by explicit
path, never on `python3`; and when a recorded number moves, prove the cause by
re-measuring the old artifact on the new interpreter before attributing it to the
change under test.

### A byte copy imports the upstream platform floor along with the upstream fix

**Author.** Jeff Cox and Claude

**Context.** Re-synchronizing the portable Fleet Core slice from Fleet Core
0.25.1, the upstream release that repairs RFC 7231 `Retry-After` HTTP-date
handling in the shared backoff primitive.

**Evidence.** The corrected module at
[`plugins/fleet-core/scripts/fleet_commons/retry_backoff.py:28`](../../plugins/fleet-core/scripts/fleet_commons/retry_backoff.py)
adds `from datetime import UTC`. `datetime.UTC` is an alias introduced in
Python 3.11; on Python 3.10 that line raises
`ImportError: cannot import name 'UTC' from 'datetime'`, verified directly
against a 3.10.20 interpreter. The repository's ported-plugin job pins Python
3.10 on purpose, at
[`.github/workflows/ci.yml:48`](../../.github/workflows/ci.yml), "because the
portable packages target Python 3.10 or newer and a floor that is never
exercised is not a floor."

**Mechanism.** A byte copy is a promise about bytes, not about behavior on the
consumer's platform. The two repositories do not share a support floor: the
upstream Claude Code plugin runs wherever Claude Code runs, while this catalog
publishes a declared floor of its own. Nothing in the synchronization contract
compares them, so an upstream author can raise the interpreter requirement in a
patch release and the derived package inherits it silently. The digest check
still passes, because the bytes really are identical; that is exactly the
property that makes the break invisible to every check the repository owns.

**The custody rule is what stops the obvious repair.** Replacing `UTC` with
`timezone.utc` here would fix the floor and destroy the guarantee: the path
would no longer equal its source, and `retry_backoff` would have a second
writable source, which is the failure the whole slice was designed to prevent.
So the choice is upstream repair or a moved floor, and both are decisions, not
edits.

**Generalizable rule.** When a derived package declares a platform floor, the
floor is part of the synchronization contract and has to be checked against the
source on every re-synchronization; a digest that matches proves nothing about
whether the new bytes still run where the package says they run.

**Outcome, 2026-08-22.** The operator answered this by making the floor the
source's floor rather than a separately maintained one. The catalog's minimum
supported Python is now `python>=3.12`, which is what
`infiquetra-claude-plugins` declares and tests, so there are no longer two
support floors to fall out of step. Everything recorded above stayed true as
written: the interpreter pin quoted here, `.github/workflows/ci.yml` at Python
3.10, was the configuration at the time and has since moved to the new floor.
The generalizable rule holds in a stronger form — a derived catalog should not
maintain a platform floor of its own at all, because the only floor it can
actually keep is the one its source keeps. See
[the decision](DECISIONS.md#the-portable-catalogs-minimum-supported-python-is-python312).

**Refs.** [The floor decision](DECISIONS.md#the-portable-catalogs-minimum-supported-python-is-python312),
[the archived queue item](ARCHIVE.md#decide-the-python-floor-the-fleet-core-resync-raised),
[the 0.25.1 changelog entry](../../plugins/fleet-core/CHANGELOG.md)

### Regenerating a build artifact retires the observational evidence bound to it

**Author.** Jeff Cox and Claude

**Context.** The same re-synchronization. It had to regenerate both
`skills/*/scripts/_bundled/retry_backoff.py` bundles so every consumer carries
the new Fleet Core stamp, and it re-pinned
`plugins/unifi/PROVENANCE.json` to the corrected revision.

**Evidence.** Those three files are inside `plugins/unifi/`, so the package's
tree digest moved from `6e6b57c1…` to `da46ca77…`. Eight tests in
[`tests/test_check_compatibility_matrix.py`](../../tests/test_check_compatibility_matrix.py)
went red at once: four holding the ten-client matrix at
[`docs/evidence/2026-08-22-unifi-compatibility-matrix.md` (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md)
to the tree it assessed, and four holding the post-activation readback at
[`docs/evidence/2026-08-22-unifi-post-activation-readback.md` (superseded)](../evidence/2026-08-22-unifi-post-activation-readback.md)
to the release it read back. The file count did not change; only the digest did.

**Mechanism.** A Fleet Core release and a UniFi assessment look unrelated, and
the build step is what couples them: bundling puts a stamped copy of the Fleet
Core module inside the UniFi package, so any Fleet Core release changes the
UniFi tree digest even when no UniFi source byte moves. The matrix binding then
fires correctly. It is not a false alarm and it is not this unit's bug — it is
the binding doing the one job it was added to do, saying that the document no
longer describes what ships.

**The cheap fix is the exact failure the binding exists to catch.** The matrix
says so itself: "There is deliberately no flag that writes that fingerprint back
into this document. Refreshing the numbers without re-running the assessment is
precisely the failure this binding exists to catch." Editing `tree_sha256` by
hand is that same act with more keystrokes, and it would convert forty real
stage results into forty claims about bytes nobody ran. So the resync left both
documents untouched and the eight tests red, and queued the re-run.

**Generalizable rule.** A build-time bundle makes every upstream release a
change to the consuming package's identity. Any evidence document bound to that
identity has to be re-earned by re-running the assessment, so schedule the
re-run as part of the release, and never let a red binding be closed by editing
the number it compares.

**Refs.** [Queued evidence re-run](QUEUED.md#re-run-the-ten-client-matrix-and-the-readback-against-the-resynced-package),
[identity is not execution](LEARNINGS.md#a-bound-digest-names-the-tree-not-the-forty-stages-that-assessed-it)

### A bound digest names the tree, not the forty stages that assessed it

**Author.** Jeff Cox

**Context.** Cycle-two code review finding F6 from Ox Alpha, reconciled as
consensus open item O7. The matrix binding proves the recorded digest
identifies the shipped tree. The operator ruled the rest a
non-blocking evidence limitation, not a new gate. This unit records that
limitation. It does not add a blocking check, and the identity check is not weakened.

**Evidence.** The Ox Alpha review
([`docs/reviews/2026-08-22-code-review-cycle2-ox-alpha-max.md`](../reviews/2026-08-22-code-review-cycle2-ox-alpha-max.md),
finding F6) is exact: the fingerprint check makes accidental drift
impossible to miss, and it cannot prove the forty stages were actually
executed against the bound tree. Hand-editing the record's count and
digest after a package edit still passes every check. Ox Alpha's finding
is that identity is not execution. The same review
notes the code is honest about intent —
`scripts/check_compatibility_matrix.py` refuses a rewrite flag, "re-run,
not renumbered" — and that the guarantee is one-directional. The
cycle-two consensus records this as O7, advisory, routed to the operator
([`docs/reviews/2026-08-22-code-review-cycle2-consensus.md`](../reviews/2026-08-22-code-review-cycle2-consensus.md)).

The binding itself still bites. `check_package_binding` recomputes file
count and tree digest from `plugins/unifi/` and fails on mismatch.
Accidental drift remains a validation failure. What remains
undetectable is copying `--print-fingerprint` into the JSON record
without running a client.

**Mechanism.** Two claims were being read as one. Matching a digest says
which bytes the evidence names. It does not say that placement,
discovery, load, and invocation ran against those bytes. The approved
plan already split those claims. The binding is the identity half.
Runtime execution and readback already live in named plan places. This
record does not replace them with a broader gate.

**The plan already requires real runtime execution and readback here.**

1. Plan unit U11, with requirements R22 and R43: an operator-run
   ten-client assessment. Each of the ten clients has four stages —
   placement, discovery, load, and invocation — which is the forty
   stages. Continuous integration does not run that assessment. Record:
   [`docs/evidence/2026-08-22-unifi-compatibility-matrix.md` (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md).

2. Plan unit U9, requirement R40: after upstream release activation, an
   installed-version and digest readback confirms the running client is
   those bytes. Record:
   [`docs/evidence/2026-08-22-unifi-post-activation-readback.md` (superseded)](../evidence/2026-08-22-unifi-post-activation-readback.md).

3. Plan unit U9, requirement R41: a fresh client session proves all
   three profile states (present, absent, unreadable). Source-tree
   evidence alone does not satisfy R41, because a running client can
   hold a cached earlier version.

**Generalizable rule.** A fingerprint check proves identity. It does not
prove the process that produced the evidence ran against that artifact.
Keep the identity check; keep execution evidence in the places that
actually run and read back. Do not invent a gate that still cannot see
the clients.

**Refs.**
[Binding decision](DECISIONS.md#bind-a-current-matrix-to-the-tree-it-assessed-and-make-supersession-the-only-exemption),
[queued recording](QUEUED.md#keep-the-matrix-binding-an-identity-check-do-not-add-an-execution-proof-gate),
[pilot plan](../plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md)
(U9, U11, R22, R40, R41, R43),
`scripts/check_compatibility_matrix.py` (`check_package_binding`).

---

### A path a manifest names is untrusted input, even when the manifest is ours

**Author.** Jeff Cox and Claude

**Context.** Repairing finding F-06 of the 2026-08-22 code review of the portable UniFi
package, raised independently by the Cursor reviewer and confirmed by the controller.

**Evidence.** `previously_managed()` in
[`scripts/sync_vendor_source.py`](../../scripts/sync_vendor_source.py) accepted any
non-blank `path` string recorded in `plugins/unifi/PROVENANCE.json`, and the stale-cleanup
step in `apply_plan()` then evaluated `plugin_dir / path` and called `unlink()` on it.
Replaying the three attack shapes against the pre-repair script deleted a file planted
outside the package in all three cases: an absolute path, `../../../outside/victim.txt`,
and `skills/escape/victim.txt` reached through a symlink inside the package. The
[Cursor review](../reviews/2026-08-22-code-review-cursor-gpt-5.6-sol-xhigh.md) records the
finding at `scripts/sync_vendor_source.py:635`.

**Mechanism.** Two separate assumptions failed together. First, `pathlib` join is not
containment: `Path("/a/b") / "/etc/hosts"` is `/etc/hosts`, so an absolute string silently
discards the prefix that was supposed to confine it. Second, the repository already
carried the lexical half of the rule — `check_repo.py` rejects absolute and `..`-bearing
provenance paths when it validates a manifest — but that check runs in a different command
than the one that deletes, so the deleting path had no guard at all. A rule enforced by a
validator nobody calls before the dangerous operation is not enforcement. The lexical half
would also not have been enough on its own: a symlink inside the package makes
`skills/escape/victim.txt` lexically innocent and still land outside, which only resolving
the path and comparing it against the resolved package root can see.

**Generalizable rule.** Validate untrusted paths at the operation that acts on them, not
only where they are authored, and validate them twice: lexically, then by resolving and
proving containment. A validator in a different command is documentation, not a control.

### A byte-copied README describes the source package, not the derived one

**Author.** Jeff Cox

**Context.** Consensus C5 (Cursor F-07, OpenCode F-07): the portable UniFi
package's own README introduced the tree as a Claude Code plugin and told
readers to run `pytest tests/test_unifi_network_client.py` and
`tests/test_unifi_protect_client.py`, neither of which exists in this
repository.

**Evidence.**
`plugins/unifi/README.md` at the reviewed commit opened "Claude Code plugin
for managing…". `plugins/unifi/PROVENANCE.json` classified that file as
`upstream-byte-copy` with digest `a3b3b056…`, matching the Claude plugin
README at the pinned source. The plan labelled the same path "portable core,
rewritten site-neutral". The two statements cannot both be true of one file.
Fixed in this repair: the README is rewritten for this package, the provenance
entry is `target-owned`, and `tests/test_unifi_readme.py` reads the shipped
file the way a consumer does.

**Mechanism.** Synchronization treats an upstream byte copy as a success when
the bytes match the source. That is the right rule for a skill or a client.
It is the wrong rule for package documentation whose subject is the derived
tree: the client extension directory, the Fleet Core bundle, the site-profile
contract, and the commands that run here. Copying the source README faithfully
is how the portable package documented a plugin it is not, and named tests it
does not ship.

**Generalizable rule.** A derived package whose identity differs from its
source cannot keep the source README as a byte copy. Package documentation is
about the assembled artifact; if that artifact is not the source, the README
is target-owned (or a named transform), not a digest match.
### A check that cannot be evaluated must not return the permissive answer

**Author.** Jeff Cox and Claude

**Context.** Two independent reviews of the portable UniFi package, reconciled in
[the review consensus](../reviews/2026-08-22-code-review-consensus.md), each found a
runtime defect in the discovery and drift scripts. The two look unrelated — one is a
false drift finding, the other a persistence deny-list — and they are the same mistake.

**Evidence.** Both reviewers independently reported the drift defect (consensus item C2,
Cursor F-03 and OpenCode F-03, both rated P1). `drift.report` compared the profile's
intended policies against `inventory["policies"]`, which `discover.py` assigned as an
unconditional empty list because the read-only catalog composes no policy list
operation. Every intended policy therefore produced a `missing-policy` finding on every
live run, including for policies that exist on the controller. The persistence defect
(consensus item C10, OpenCode F-06, P2) is in `refuse_repository_output`: it resolved the
working tree by walking up for a `.git` entry, and when that walk found nothing it
returned the output path unrefused, so discovery run from a copy of the package without a
checkout could write an unfiltered controller response into the package directory.

**Mechanism.** In both places a guard reached a state where it had no answer, and
returned the answer that permits. Drift asked "is this policy on the controller?" of a
list nothing had ever looked at, and read the empty list as "no". Persistence asked "is
this path inside the working tree?" with no working tree to compare against, and read the
unanswerable question as "no". Neither failure is visible from inside the guard: an empty
list and a `None` root are both ordinary values, and the permissive branch is the one
with no error to raise. Both were also locked in by tests, which asserted the false
`missing-policy` finding as expected output and exercised persistence only with an
injected repository root, so the defective branch was never reached.

**The repair.** Discovery now declares `policy_observation` alongside `policies`, so an
inventory says whether its policy set was observed at all; drift emits `missing-policy`
only for an inventory that observed one, and names the gap in `limits` rather than
dropping the comparison silently. An inventory from a policy-aware source still gets the
full comparison, including when it observed an empty set. Persistence refuses a path
inside the package's own directory with or without a checkout, and refuses outright when
no working tree can be determined, naming `--repository-root` as the way to say which
tree to protect.

**Generalizable rule.** A check that cannot be evaluated must refuse, not pass. When a
guard's input can be absent as well as empty, absence and emptiness need separate values,
because collapsing them makes the unexamined case indistinguishable from the examined
one. And a test that asserts a guarantee should be run once against the unfixed code: a
regression test that passes either way is the same defect in the test suite.

---

### A package can satisfy every structural check and still have no working entrypoint

**Author.** Jeff Cox and Claude

**Context.** Running the ten-client compatibility matrix against the assembled portable
UniFi package, after every preceding unit of the pilot had reported green.

**Evidence.** Every client that reached the invocation stage produced the same failure:
both `unifi_network_client.py` and `unifi_protect_client.py` abort during module import
with `ModuleNotFoundError` for `fleet_commons_shim`, before any argument is parsed. The
import is at `plugins/unifi/skills/unifi-network/scripts/unifi_network_client.py:49`, and
no file of that name exists anywhere in the assembled package. The full record is in the
[ten-client compatibility matrix (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md).

**Mechanism.** Synchronization deliberately drops both copies of `fleet_commons_shim.py`,
because build-time bundling is meant to replace them, and
[`plugins/unifi/fleet-bundle.json`](../../plugins/unifi/fleet-bundle.json) duly declares
the `retry_backoff` module the package needs. Nothing ever emitted it. The repository
validator did not catch this, because its two bundle checks both validate
correctness-when-present rather than presence: `check_bundled_files` walks the bundle
files that exist and verifies their stamps, and `check_fleet_bundle_declarations`
validates the declaration's shape against a closed schema. A declaration naming a module
that was never written is well formed, so every gate stayed green while the package had
no runnable entrypoint at all.

**Generalizable rule.** A declaration that names a required artifact must be checked for
that artifact's presence, not only for its correctness when present. An absent file
produces no violation to report, so absence has to be asserted deliberately or it is
never noticed. This is a second instance of the seam defect recorded below, found the
same way: at the first end-to-end run.

---

### Every unit passed its own tests and the defect lived in the seam between two correct units

**Author.** Jeff Cox and Claude

**Context.** A correctly deployed operator site profile produced `mode=discovery-only`
with zero subjects during the pilot, on a machine where the profile file was present at
the documented path.

**Evidence.** The pilot's Run C follow-up commit. The deployment unit wrote a valid
profile to the documented runtime path, and the loader unit read the resolution contract
exactly as that contract is written. Neither unit was wrong, and both unit test suites
were green.

**Mechanism.** The contract resolves the `UNIFI_SITE_PROFILE` environment variable first,
then the path remembered in `config.json`, then no profile at all. Deploying a file to
the documented default runtime path registers it with neither rung. One unit owned
writing the file and another owned reading the contract; no unit owned making the
deployed path reachable by the resolution order. The capability was split across units,
and the seam between them belonged to nobody, so the end-to-end path did not work while
every unit-level check passed. The portable half of this gap remains open and is recorded
in [queued work](QUEUED.md#the-documented-default-site-profile-runtime-path-is-never-read).

**Generalizable rule.** A plan that splits a capability across units must name which unit
owns the seam, and gate the release on an end-to-end check rather than on the union of
unit-level green. The union of green units is not evidence that the capability works.

---

### Two correct halves and no owner for the join ships a package that cannot run

**Author.** Jeff Cox and Claude

**Context.** The assembled portable UniFi package had no working entrypoint on any
client, while every validator in the repository reported success.

**Evidence.**
`python3 plugins/unifi/skills/unifi-network/scripts/unifi_network_client.py --help`
exited 1 with `ModuleNotFoundError: No module named 'fleet_commons_shim'`, raised at
module scope before argparse ran; `unifi_protect_client.py` failed identically. The
ten-client compatibility matrix in
[`docs/evidence/2026-08-22-unifi-compatibility-matrix.md` (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md)
recorded the same abort for every client that reached the execution stage. Fixed by
`scripts/sync_vendor_source.py` transform `resolve-bundled-fleet-module`, the
per-client destinations in `plugins/unifi/fleet-bundle.json`, and
`check_repo.check_fleet_bundle_outputs`.

**Mechanism.** Two pieces of tooling each did their own job correctly. The bundler
(`scripts/bundle_fleet_module.py`) generates a Fleet Core module into the consuming
package and rejects a tampered or stale copy. The synchronization
(`scripts/sync_vendor_source.py`) reproduces upstream bytes exactly and refuses a
downstream edit. Between them sat one fact neither owned: the clients import
`fleet_commons_shim`, and the package deliberately ships no such module. The
synchronization classified both clients as upstream byte copies, so copying the broken
import verbatim was not merely permitted but required by its own rule; the bundler was
never asked to write anything the clients actually resolve, so no bundle was generated
at all. Each validator was correct about its half. Nothing asserted that the assembled
result would start.

The blind spot had a precise shape. `check_repo.check_bundled_files` reads the bundles
that are on disk, so a bundle that was never generated is invisible to it -- absence of
evidence read as evidence of absence of a problem. No test executed a shipped
entrypoint, so the one signal that would have caught it in a second was missing.

**Generalizable rule.** When two tools each own one half of an artifact, the join is
not covered by testing both halves. Add one test that runs the assembled thing the way
a user runs it, and one validator assertion that the two halves name the same files.

### Neutralizing an environment variable does not neutralize a fallback that reads a file

**Author.** Jeff Cox and Claude

**Context.** Two tests in `tests/test_drift.py` began failing on a branch whose
production code had not changed, once a real operator site profile was deployed on the
developer's machine.

**Evidence.** `tests/test_drift.py::PersistenceAndCliTest` called
`drift.main(..., environ={})` intending a run with no site profile.
`test_cli_writes_a_report_outside_the_tree` expected mode `discovery-only` and got
`profile`; `test_cli_with_injected_inventory_writes_nothing_inside_the_tree` expected
zero findings and got nine, the first being an `unprofiled-host` finding against a real
host. The same suite was green earlier in the same pilot, before any profile existed on
the machine.

**Mechanism.** The site-profile contract in
`plugins/unifi/scripts/site_profile.py:262` resolves a profile from two rungs: the
`UNIFI_SITE_PROFILE` environment variable first, and the path remembered in
`${XDG_CONFIG_HOME:-~/.config}/infiquetra/unifi/config.json` second. An empty `environ`
mapping suppresses only the first rung. The second is read from the real filesystem
through `Path.home()`, which no `environ` argument reaches. The tests were therefore
asserting a property of the developer's machine, not of the code. The fix pins
`XDG_CONFIG_HOME` into the test's temporary directory and passes the `--config-path`
seam the command line already offers, so both rungs land inside the temporary tree.
A companion test now deploys a profile through the configured rung on purpose and
asserts profile mode with the two findings it implies, which is the case the failing
tests had been exercising by accident.

**Generalizable rule.** When a lookup has more than one rung, isolating a test means
pinning every rung, not the first one; a rung that ends in a filesystem default is the
one that will silently read the developer's machine.

### A validator that only inspects what a manifest already declares cannot detect a deletion

**Author.** Jeff Cox and Claude

**Context.** Closing three of the seven findings that two independent reviewers reached
about commit `95de0d5` (pull request #3), recorded in
[the two-reviewer consensus](../reviews/2026-08-22-code-review-consensus.md) as C3, C4,
and C6. All three are validator gates in `scripts/check_repo.py` that report green in
the situation they exist to catch.

**Evidence.** Three repairs, and each one has a scenario that the pre-repair validator
let through. C3: `check_provenance_manifests` iterated `payload["files"]` and recomputed
the digest of each listed file, so adding `plugins/example/scripts/extra.py` to a package
returned no errors, and so did deleting a file's entry from the manifest while leaving
the file on disk, and so did listing one path twice with two different classifications.
C4: `_check_bundle_source_freshness` opened with `if not source_rel or not recorded:
return []`, so deleting the `source-path` and `source-sha256` lines from a generated
bundle's stamp removed the comparison with Fleet Core and returned no errors; the same
held for `generated-by`, `source-version`, and `source-commit`, none of which were read
at all. C6: no value-level credential check existed, so a package file containing
`"notes": "controller password=hunter2"` passed the whole gate. Ten of the eleven
scenarios came back with an empty error list against the validator at `95de0d5`.

**Mechanism.** Each of the three gates took its input from the artifact it was supposed
to be judging. The provenance check asked the manifest which files to verify, so a file
the manifest omitted was outside the question being asked. The bundle check asked the
stamp which comparisons to run, so a deleted stamp line deleted the comparison rather
than failing it. The secret check asked the schema which field *names* were forbidden, so
a credential written into a permitted field's *value* was never a candidate. In all three
the artifact under test controlled the scope of its own test, which means the defect and
the thing that would have reported it are removed by the same edit. The repairs close the
loop against a source the artifact does not control: the package tree on disk, a fixed
tuple of required stamp fields, and the byte content of the value itself.

**Generalizable rule.** A check that derives its own scope from the artifact it is
checking can only ever detect corruption, never omission. Enumerate the required set
independently — from the filesystem, from a constant, from the bytes — and compare, or
the guarantee disappears with whatever line an editor deletes.

### A digest in an evidence record proves nothing until something recomputes it

**Author.** Jeff Cox and Claude

**Context.** Repairing findings C1 and C9 of the 2026-08-22 code review of the portable
UniFi package. C1 was raised independently by both reviewers (Cursor F-01, OpenCode F-01
and F-02); C9 came from Cursor F-02 and matched the controller's own record.

**Evidence.** The ten-client compatibility matrix bound itself to `file_count: 21` and tree
digest `92ed5032…`. The package this repository ships holds 23 files, and both entrypoints
exit 0 and print usage where the matrix reported `ModuleNotFoundError` at all ten
invocation slots. `python3 scripts/check_compatibility_matrix.py` passed anyway, because
`check_public_evidence_rules` skipped `$.package.tree_sha256` as a non-leak and the schema
only asserted `^[0-9a-f]{64}$`. Nothing in the repository ever computed that digest. The
recomputed value for the shipped tree is `6e6b57c1…8415`.

**Mechanism.** A digest field creates the *appearance* of binding without the binding. The
schema constrains its shape, the leak scanner exempts it, the eye reads 64 hex characters
as proof — and no code path ever compares it with anything. The evidence and the artifact
then drift apart silently, and the failure does not present as a missing check. It presents
as a passing one. This is the same shape as the other eight findings in the review: a
guarantee that exists but does not bite.

**The escape hatch matters as much as the check.** Preserving the pre-repair matrix required
a way to exempt a retired document from the binding. That exemption is a second trap if it
is not itself constrained: anyone could mark the live matrix superseded and switch its
binding off. So a superseded document whose fingerprint *still* identifies the shipped tree
is rejected, and `matrix-status` defaults to `current` when absent, which makes the binding
fail-closed.

**One more trap, found while writing the fix.** The directive parser read
`<!-- matrix-status: superseded -->` out of the fenced code block that *documented* the
format, and the current matrix marked itself superseded. A document has to be able to
describe its own metadata language without the description taking effect, so fenced blocks
are blanked before directives are read.

**Generalizable rule.** A recorded fingerprint is inert unless a check recomputes it from
the live artifact and fails on mismatch; if an evidence field can only be validated for
shape, it is decoration, not evidence.

**Refs.** [Binding decision](DECISIONS.md#bind-a-current-matrix-to-the-tree-it-assessed-and-make-supersession-the-only-exemption),
`scripts/check_compatibility_matrix.py` (`package_fingerprint`, `check_package_binding`,
`check_document_status`), `tests/test_check_compatibility_matrix.py`
(`PackageBindingTest`, `DocumentStatusTest`, `FingerprintTest`),
[`docs/evidence/2026-08-22-unifi-compatibility-matrix.md` (superseded)](../evidence/2026-08-22-unifi-compatibility-matrix.md),
[the superseded pre-repair matrix](../evidence/2026-08-22-unifi-compatibility-matrix-pre-repair.md),
[`docs/evidence/2026-08-22-unifi-post-activation-readback.md` (superseded)](../evidence/2026-08-22-unifi-post-activation-readback.md).

## 2026-08-21

### A plugin's tracked file list does not reveal what it needs to run

**Author.** Jeff Cox and Claude

**Context.** Scoping the UniFi portability pilot from its thirteen tracked files.

**Evidence.** Both UniFi clients call a loader at module import time, not inside a
function, which reaches into a separate plugin the manifest never declares as a
dependency. The loader resolves that plugin four ways and three are host-specific: a
walk-up for the Claude marketplace manifest, a read of Claude Code's installed-plugin
registry, and a scan of a Claude-injected environment variable. Only one path is
host-neutral. Details and line citations are in the [pilot plan](../plans/2026-08-21-unifi-fleet-core-portability-pilot-plan.md).

**Mechanism.** Because the call runs at import rather than at use, the failure lands
before argument parsing. On a host where the loader finds nothing, every command fails,
including read-only ones that never needed the dependency. Nothing in the file list, the
manifest, or the directory layout shows this; only reading the imports does.

**Generalizable rule.** Before scoping any port, read the target's import statements, not
its file list. An import-time dependency resolved through host-specific discovery is
invisible to packaging and fatal to portability, and a manifest that declares no
dependencies is not evidence that there are none.

---

### Documentation drifts in both directions, and the dangerous direction is over-promising

**Author.** Jeff Cox and Claude

**Context.** Building a behavior-parity inventory for the same pilot.

**Evidence.** A commit five months before the port removed four Protect capabilities
because the older API path rejects key-based authentication. Eighty-one references to
those capabilities survive across six documentation surfaces, including the plugin
manifest's own description. Separately, both API reference documents disagree with the
shipped code on multiple endpoint paths, and the network skill omits four capabilities
that do work.

**Mechanism.** Under-documentation costs a reader a discovery; over-documentation costs
an agent a failed invocation it was told would succeed. An agent loads the skill file,
not the source, so documentation that promises absent commands is not merely stale, it is
an instruction to do something impossible.

**Generalizable rule.** Derive a parity inventory from the code and treat every
documentation surface as a claim to be checked against it. When a port finds drift,
repair it in the authoritative source rather than in the copy, or the two diverge
permanently and neither can be trusted afterwards.

---

### Portable plugin standards do not replace vendor runtimes

**Author.** Jeff Cox and Codex

**Context.** Research compared the plugin and skill surfaces used by the coding
agent clients in the Infiquetra environment.

**Evidence.** The
[cross-vendor plugin architecture brief](../cross-vendor-plugin-architecture-brief.md)
links the Agent Skills and Agent Plugins specifications and records the client
compatibility findings.

**Mechanism.** Agent Skills can carry procedural instructions, and Agent
Plugins can package skills with Model Context Protocol servers. Commands,
hooks, native agent definitions, permissions, user interfaces, and marketplace
distribution remain client-specific.

**Generalizable rule.** Keep the shared behavioral contract portable, but use
explicit adapters for capabilities governed by a vendor runtime. Do not call an
installed or copied vendor package the shared source of truth.

---

Keep newest entries first. When evidence invalidates an entry, preserve the old
text in [ARCHIVE.md](ARCHIVE.md) and link the corrected learning.
