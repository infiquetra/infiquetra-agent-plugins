---
name: verify
disable-model-invocation: true
description: Prove that a change works by running the real thing against its base commit, then write a checked outcome receipt. Use as the builder before a pull request, or as an independent verifier after a merge.
metadata:
  compatibility: python>=3.12
---

# Verify

Someone asked for an outcome. Find out whether the running software delivers it, and leave a record that another person can check. A row you cannot prove does not pass.

## Pick the mode

| | Builder pre-PR | Independent verifier |
| --- | --- | --- |
| `mode` in the receipt | `builder-pre-pr` | `independent-verifier` |
| Who | The session that built the change | A session from a vendor that built none of it |
| When | Before the pull request opens or is marked ready | After the merge, before the issue closes |
| Base and head | The branch's base commit and its latest commit | The frozen base commit from before the merge, and the merged commit |
| `mergedCommit` | `null` | The full merged commit |
| Enough to close the issue | Never | Yes, when the receipt passes the checker |

As the independent verifier, do not read the pull request's description, summary or comments until every row has a verdict. They are claims to test and never the rubric.

After a merge, `origin/main` already holds the change, so comparing with it shows nothing. Use the frozen base commit.

## Collect the inputs

Preferred path (plan-free, issue-optional goal verification with `goal-receipt.v1`):

1. The pinned agreed goal snapshot (`--goal-snapshot`), a file holding the exact agreed goal text. When the goal has no separate upstream origin document, include `Origin requirements: _standalone_`.
2. The trusted goal inventory (`goal-inventory.v1`), listing `goalId`, `repo`, `goalSnapshotSha256`, `preMergeBaseSha`, `originRequirementIds`, `acceptanceCriterionIds`, `requiredChecks`, and optional pinned `deliveredBuild` facts. No `planId`, `planRevision`, or GitHub issue number is required.
3. Access to the actual delivered build or running software for that revision, so `deliveredBuild` binds verification evidence to the real ready artifact (`status: "ready"`).

Historical path (plan-and-issue records with `outcome-receipt.v1`):

1. The origin requirements document, at the revision the issue pins. An issue that says `_standalone_` has none. The pinned issue can also be the origin itself, when the lead says so.
2. The pinned issue snapshot (`--issue-snapshot`), a file with the issue's exact text.
3. The trusted expected inventory, an `expected-inventory.v1` file that lists every requirement and criterion ID and the frozen base commit.

The lead or operations publishes the inventory. If a required input is missing, stop and ask for it. Do not write or shorten the inventory yourself, because it is what catches a dropped row or missing required check.

## Find the judges

Run the checker before you write the receipt. It rejects the missing receipt, which is expected, and it prints what you need:

```bash
# Plan-free goal verification (goal-receipt.v1)
python3 plugins/verify/skills/verify/scripts/check_verify_receipt.py --repo <repository> --base <base-commit> --head <head-commit> --receipt <receipt.json> --expected-inventory <goal-inventory.json> --goal-snapshot <goal.md>

# Historical plan-and-issue verification (outcome-receipt.v1)
python3 plugins/verify/skills/verify/scripts/check_verify_receipt.py --repo <repository> --base <base-commit> --head <head-commit> --receipt <receipt.json> --expected-inventory <inventory.json> --issue-snapshot <issue.md>
```

Pass exactly one of `--goal-snapshot` or `--issue-snapshot`. That path is for a checkout of the plugin catalog. In an installed copy, the script is `scripts/check_verify_receipt.py` beside this file. If the change edits this skill, use the base commit's copy where there is one.

- `playbooks` lists each nested playbook that covers a changed path, from the repository root down: the files at `<folder>/.claude/skills/verify/SKILL.md` and `<folder>/.agents/skills/verify/SKILL.md`. Each has a `path`, a `target` and a `sha256`. Report the `path`, as in the receipt's `nestedVerifySkillsFound`. Read the `target`, which is the real file when the path leads through a link.
- `rubricAudit` lists the verify skills, rubrics, QA gates and eval gates that the change touched.

Read each playbook as it stood at the base commit, with `git show <base-commit>:<target>`, and check that the SHA-256 digest of that output is the `sha256` you were given. The branch's own copy may have been made easier to pass. Follow every playbook you find.

Never edit, weaken or skip a verify skill, rubric or gate to make a change pass. If one of them is wrong or blocks you, stop and escalate. A change to one is allowed only when the issue's "Files expected to change" section names that file. No flag allows it.

## Prove each row

List every ID from the inventory before you run anything. Builders do this before they build. Beside each, write what a person would see if it were true, and the cheapest imitation that could look the same. Keep the list with your proof files. Then prove each row.

1. Build and start the real program, screen or service. Use no mocks.
2. Do the same thing on the base commit, in a temporary worktree outside the repository that you remove afterwards. Record both results. If they are the same, the change did not deliver the row. If they differ, still check that the new result is the one the row asks for.
3. Try the imitation you wrote down, and check that it is not what was built.
4. Save the proof where a reader of the receipt can open it, such as a screenshot, or a log with the command and its output.

| `proofType` | What it proves |
| --- | --- |
| `real-app` | You saw the behavior in the running product or command. |
| `live-service` | You saw it against the real service or database. |
| `ablation` | A repeatable check fails without the change and passes with it. |
| `unit` | Tests alone. Use it only for logic that no reader or live service sees. |

A mock, a search of the source, a passing test suite alone, or the builder's word does not prove something that a person sees or a live service does. A receipt that rests on unit tests alone is rejected.

Give each row one verdict:

- `PASS`: you saw the whole requirement work, and the proof shows it.
- `FAIL`: it is missing or does not work.
- `WATERED_DOWN`: something cheaper was built in its place, such as an option that is accepted and ignored. This counts as a failure.
- `NOT_RUN`: you did not exercise it.
- `ENVIRONMENT_BLOCKED`: this host lacks the screen, simulator, device, GPU or service that the row needs.

For `ENVIRONMENT_BLOCKED`, stop and escalate for a host that can run it. Never fall back to unit tests and call that a pass.

When you are unsure, the row does not pass. Strength in one row does not make up for another. "Known limit" is a name for undelivered work, so the checker rejects any receipt that has one. Only the operator can approve a deferral. If the issue records one, tell the lead, who owns the inventory.

## When no playbook exists

Many repositories have no verify playbook. Run this fallback protocol in full:

1. Check the judges. Read `rubricAudit` and compare each touched file with its base copy.
2. Build and start the real app, command or service, the way its README says to.
3. Compare its behavior with the base commit, row by row, as above.
4. Fill in the truth table for every origin requirement and acceptance criterion.

Record `nestedVerifySkillsFound: []` and `fallbackProtocolExecuted: true`. An empty list means that you did this work, not that there was nothing to check.

## Write and check the receipt

Fill in [the receipt template](references/outcome-receipt-template.md): the JSON record first (`goal-receipt.v1` for plan-free goals, or `outcome-receipt.v1` for historical plan-and-issue records), then the Markdown truth table from the same rows. Keep both outside the change, at the storage path your lead gives you.

In `goal-receipt.v1`, record `deliveredBuild` with `revision` matching `candidateCommit` (builder pre-PR) or `mergedCommit` (independent verifier), `status: "ready"`, and non-empty `evidence`. Any upload still processing, older installed artifact, or deployment serving a previous revision fails verification. Also record every check listed in `goal-inventory.v1`'s `requiredChecks` with `verdict: "PASS"`, matching `revision`, and non-empty `evidence`.

Run the same checker command again. Exit 0 means the receipt is complete, agrees with Git and the pinned goal or issue snapshot, and every row and required check passed. Exit 1 lists what is wrong. An honest receipt with a failed row also exits 1, and then the failed rows are the only errors. The checker cannot tell whether your proof is true, so do not report its exit code as proof that the product works.

A receipt that records a failure is still a good result. Report it as it is.

- **Builder.** Fix the work, commit it, and prove every row again on the new commit. Open the pull request only when the checker exits 0. If you may not fix it, or only a weaker check would pass, stop and escalate with the failing receipt.
- **Independent verifier.** Repair nothing. Hand over the receipt and name each row that did not pass.
