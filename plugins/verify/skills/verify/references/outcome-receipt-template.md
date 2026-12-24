# Outcome receipt template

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
