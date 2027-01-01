# Outcome receipt templates

Use **`goal-receipt.v1`** for plan-free, issue-optional goal verification (`--goal-snapshot` with `goal-inventory.v1`). Use **`outcome-receipt.v1`** for historical plan-and-issue records (`--issue-snapshot` with `expected-inventory.v1`).

Write the JSON record, then the truth table. Replace every `<...>` and leave out no required field. The checker rejects any field that is not defined by the schema.

## Plan-free goal receipt (`goal-receipt.v1`)

No `planId`, `planRevision`, `workspaceId`, or `issueNumber` is required. Omit optional fields (`workspaceId`, `issueNumber`, `goalRevision`) or set them to `null` when the goal inventory does not pin them.

```json
{
  "schema": "goal-receipt.v1",
  "receiptId": "<goalId>-<mode>",
  "goalId": "<from goal-inventory.v1>",
  "repo": "<owner>/<repository>",
  "storageKey": "<owner>__<repository>__goal__<goalId>.json",
  "generatedAt": "2026-12-31T12:00:00Z",
  "mode": "builder-pre-pr",
  "verifier": {
    "role": "implementer",
    "vendorFamily": "<vendor>",
    "model": "<model>",
    "host": "<host>",
    "guiCapable": false
  },
  "builderVendorFamilies": ["<vendor of every builder>"],
  "revisions": {
    "baseCommit": "<full commit>",
    "candidateCommit": "<full commit>",
    "mergedCommit": null,
    "changedPaths": ["<path>"]
  },
  "goalDoc": {
    "ref": "goal:<goalId>@sha256:<sha256 of the goal snapshot>",
    "goalSnapshotSha256": "<sha256 of the goal snapshot>"
  },
  "expectedInventorySource": "<where goal-inventory.v1 is published>",
  "expectedInventory": {
    "originRequirementIds": ["<ID>"],
    "acceptanceCriterionIds": ["<ID>"]
  },
  "deliveredBuild": {
    "revision": "<full commit matching candidateCommit or mergedCommit>",
    "target": "<local-checkout | macos-studio-installed | testflight-internal | nonprod-aws | ...>",
    "artifact": "<build id, installed path, deployment URL, or binary reference>",
    "artifactSha256": "<optional lowercase 64-hex sha256>",
    "version": "<optional version or build number>",
    "status": "ready",
    "evidence": ["cmd:<command showing the ready version/build>"]
  },
  "requiredChecks": [
    {
      "id": "<check id from goal-inventory.v1>",
      "verdict": "PASS",
      "revision": "<full commit matching candidateCommit or mergedCommit>",
      "evidence": "cmd:<command or CI run URL>"
    }
  ],
  "nestedVerifySkillsFound": [],
  "fallbackProtocolExecuted": true,
  "rubricAudit": {
    "baseCommit": "<full commit>",
    "judgeCommit": "<the same commit>",
    "rubricFilesTouched": [],
    "existingRubricFilesModified": [],
    "rubricFilesModified": false,
    "goalFilesExpectedSource": "snapshot:goal:<goalId>@sha256:<sha256 of the goal snapshot>",
    "authorizedRubricFilesFromGoal": [],
    "unauthorizedRubricFiles": []
  },
  "originRequirements": [
    {
      "id": "<ID>",
      "requirement": "<the requirement in full>",
      "verdict": "PASS",
      "proofType": "real-app",
      "proofArtifacts": ["cmd:<command and what it showed>", "screenshot:<path>"],
      "notes": "<what differed from the base commit>"
    }
  ],
  "acceptanceCriteria": [
    {
      "id": "<ID>",
      "criterion": "<the criterion in full>",
      "verdict": "PASS",
      "proofType": "ablation",
      "proofArtifacts": ["log:<path>: <what it shows>"],
      "notes": "<what differed from the base commit>"
    }
  ],
  "knownLimits": [],
  "summary": {
    "verdict": "PASS",
    "originTotal": 1,
    "originPassCount": 1,
    "acceptanceTotal": 1,
    "acceptancePassCount": 1,
    "requiredChecksTotal": 1,
    "requiredChecksPassCount": 1,
    "passCount": 2,
    "failCount": 0,
    "wateredDownCount": 0,
    "notRunCount": 0,
    "environmentBlockedCount": 0,
    "knownLimitsCount": 0
  }
}
```

Companion `goal-inventory.v1` required fields: `schema`, `goalId`, `repo`, `goalSnapshotSha256`, `preMergeBaseSha`, `originRequirementIds` (or `expectedOriginRequirementIds`), `acceptanceCriterionIds` (or `expectedAcceptanceCriterionIds`), and `requiredChecks` (list of check ID strings). Optional inventory fields: `workspaceId`, `issueNumber`, `goalRevision`, `storageKey`, `candidateHeadSha`, `squashMergeSha`, and `deliveredBuild` (object pinning any subset of `revision`, `target`, `artifact`, `artifactSha256`, `version`).

- **Goal binding.** `goalDoc.goalSnapshotSha256` and `rubricAudit.goalFilesExpectedSource` (containing `goal:<goalId>` and the digest) bind the receipt to the exact agreed goal text. Any edit to the goal snapshot fails verification until the inventory is updated.
- **Delivered build.** `deliveredBuild.revision` must match `candidateCommit` in `builder-pre-pr` mode or `mergedCommit` in `independent-verifier` mode. `deliveredBuild.status` must be `"ready"`.
- **Required checks.** Every ID in `goal-inventory.v1`'s `requiredChecks` must appear once in `requiredChecks` with `verdict: "PASS"`, `revision` matching the delivered revision, and non-blank `evidence`.
- **Optional fields.** When `issueNumber`, `workspaceId`, or `goalRevision` is pinned in the inventory, the receipt must match it; when not pinned in the inventory, omit it or set it to `null`.
- **Truth table header.** Use `**<owner>/<repository> goal:<goalId>, <mode>: <PASS or FAIL>.**` followed by the same columns as below.

## Historical plan-and-issue receipt (`outcome-receipt.v1`)

Write the JSON record, then the truth table. Replace every `<...>` and leave out no field. The checker rejects a field that is not shown here.

```json
{
  "schema": "outcome-receipt.v1",
  "receiptId": "<repository>-<issue>-r<plan revision>-<mode>",
  "workspaceId": "<from the inventory>",
  "planId": "<from the inventory>",
  "planRevision": 1,
  "repo": "<owner>/<repository>",
  "issueNumber": 123,
  "storageKey": "<owner>__<repository>__123.json",
  "generatedAt": "2026-01-31T12:00:00Z",
  "mode": "builder-pre-pr",
  "verifier": {
    "role": "implementer",
    "vendorFamily": "<vendor>",
    "model": "<model>",
    "host": "<host>",
    "guiCapable": false
  },
  "builderVendorFamilies": ["<vendor of every builder>"],
  "revisions": {
    "baseCommit": "<full commit>",
    "candidateCommit": "<full commit>",
    "mergedCommit": null,
    "changedPaths": ["<path>"]
  },
  "originDoc": {
    "ref": "<document, or the pinned issue when it is the origin>",
    "revision": "<commit, or sha256:...>",
    "issueSnapshotSha256": "<sha256 of the issue snapshot>"
  },
  "expectedInventorySource": "<where the published inventory is>",
  "expectedInventory": {
    "originRequirementIds": ["<ID>"],
    "acceptanceCriterionIds": ["<ID>"]
  },
  "nestedVerifySkillsFound": [],
  "fallbackProtocolExecuted": true,
  "rubricAudit": {
    "baseCommit": "<full commit>",
    "judgeCommit": "<the same commit>",
    "rubricFilesTouched": [],
    "existingRubricFilesModified": [],
    "rubricFilesModified": false,
    "issueFilesExpectedSource": "snapshot:<owner>/<repository>#123@sha256:<sha256 of the issue snapshot>",
    "authorizedRubricFilesFromIssue": [],
    "unauthorizedRubricFiles": []
  },
  "originRequirements": [
    {
      "id": "<ID>",
      "requirement": "<the requirement in full>",
      "verdict": "PASS",
      "proofType": "real-app",
      "proofArtifacts": ["cmd:<command and what it showed>", "screenshot:<path>"],
      "notes": "<what differed from the base commit>"
    }
  ],
  "acceptanceCriteria": [
    {
      "id": "<ID>",
      "criterion": "<the criterion in full>",
      "verdict": "PASS",
      "proofType": "ablation",
      "proofArtifacts": ["log:<path>: <what it shows>"],
      "notes": "<what differed from the base commit>"
    }
  ],
  "knownLimits": [],
  "summary": {
    "verdict": "PASS",
    "originTotal": 1,
    "originPassCount": 1,
    "acceptanceTotal": 1,
    "acceptancePassCount": 1,
    "passCount": 2,
    "failCount": 0,
    "wateredDownCount": 0,
    "notRunCount": 0,
    "environmentBlockedCount": 0,
    "knownLimitsCount": 0
  }
}
```

## Filling it in

- **IDs.** Copy the two ID lists and `workspaceId`, `planId`, `planRevision`, `repo` and `issueNumber` from the trusted inventory. Give each ID one row, and copy its text word for word from the origin document or the issue. `storageKey` is a fixed name made from the repository and issue number, whatever the file is called now.
- **Independent verifier.** Set `mode` to `independent-verifier`, `verifier.role` to `verifier` and `mergedCommit` to the full merged commit. `vendorFamily` must not be in `builderVendorFamilies`.
- **Proof.** Start each entry with what it is, such as `cmd:`, `log:` or `screenshot:`, and say what it shows. `proofType` is the kind of proof you used, also on a row that failed.
- **Changed paths.** List every path from `git diff --name-only --no-renames <base>...<head>`. A moved file is two paths.
- **Rubric audit.** Copy the lists from the checker's `rubricAudit`. `rubricFilesModified` is true when a judge file that already existed was changed, moved or deleted, even with permission. The receipt passes on `unauthorizedRubricFiles` being empty. In `issueFilesExpectedSource`, name the source you read: `snapshot:` for the pinned file, or `github-readonly:` for GitHub itself.
- **Playbooks.** Copy `nestedVerifySkillsFound` from the checker. `fallbackProtocolExecuted` must be true when that list is empty.
- **Summary.** Count the rows. `verdict` is `PASS` only when every row is `PASS`, `knownLimits` is empty and no judge file changed without permission. Otherwise it is `FAIL`.

## Truth table

Write it beside the JSON, with one line for each row in the record.

**<owner>/<repository>#123, <mode>: <PASS or FAIL>.** Base `<commit>`, candidate `<commit>`, merged `<commit or none>`. Verifier: <vendor, model, host>. Judge files changed without permission: <none, or the paths>.

| ID | Requirement or criterion | Verdict | Proof type | Proof | What differed from the base |
| --- | --- | --- | --- | --- | --- |
| `<ID>` | <in full> | PASS | real-app | <command, screenshot or log> | <before, then after> |
