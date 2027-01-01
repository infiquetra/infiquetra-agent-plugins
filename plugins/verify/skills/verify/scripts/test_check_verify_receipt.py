"""Fail-first tests for ``check_verify_receipt.py`` (issue infiquetra-agent-plugins#445).

The checker is run the way a builder or a verifier runs it, as a subprocess against a real Git
repository. The interface these tests pin:

    check_verify_receipt.py --repo DIR --base REV [--head REV] --receipt FILE
                            --expected-inventory FILE --issue-snapshot FILE

``--head`` defaults to ``HEAD`` and the compared change is ``git diff <base>...<head>``. It exits
0 to accept and 1 to reject, and always prints one JSON object to standard output::

    {"verdict": "PASS" | "FAIL", "errors": [str, ...],
     "rubricAudit": {"baseCommit", "judgeCommit", "rubricFilesTouched",
                     "existingRubricFilesModified", "rubricFilesModified",
                     "authorizedRubricFilesFromIssue", "unauthorizedRubricFiles"},
     "nestedVerifySkillsFound": [".../SKILL.md", ...],
     "playbooks": [{"path": str, "target": str, "sha256": str}, ...]}

``rubricAudit`` is what the checker computed from Git and the pinned issue, never what the receipt
claims. ``playbooks`` digests are of the copies at ``--base``.

Standard library only: an installed copy of the skill runs these with no dependencies.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_verify_receipt import expected_files  # noqa: E402

CHECKER = Path(__file__).resolve().parent / "check_verify_receipt.py"

RUBRICS = "plugins/reviews/references/rubrics"
ACCEPTANCE_RUBRIC = f"{RUBRICS}/spec/core/acceptance_testability.md"
LOADER_TEST = "plugins/reviews/tests/test_doc_review_rubrics.py"
EXISTING_444_RUBRICS = [
    f"{RUBRICS}/spec/core/blueprint_fidelity.md",
    f"{RUBRICS}/issue/core/spec_fidelity.md",
]
NEW_444_RUBRIC = f"{RUBRICS}/spec/core/anti_dilution_and_proof_depth.md"
EXPECTED_444 = [
    "plugins/plan/skills/plan/SKILL.md",
    "plugins/plan/skills/plan/references/plan-template.md",
    "plugins/plan/skills/plan/scripts/check_plan.py",
    "plugins/plan/skills/plan/scripts/test_check_plan.py",
    *EXISTING_444_RUBRICS,
    NEW_444_RUBRIC,
    "plugins/reviews/skills/doc-review/SKILL.md",
    "plugins/mission-control/skills/issues/SKILL.md",
    "plugins/mission-control/skills/issues/references/issue-workflow.md",
]
CHANGE_444 = [
    *EXPECTED_444,
    "plugins/plan/tests/test_check_plan.py",
    LOADER_TEST,
    "plugins/mission-control/tests/test_prompt_alignment.py",
    "tests/test_post_saga_e2e_rollout.py",
]


class Card:
    """One issue: its identity, the requirements it must prove and the files it may change."""

    def __init__(self, repo, number, layer, origins, criteria, expected):
        self.repo, self.number, self.expected = repo, number, list(expected)
        self.origins = [f"{layer}:R{n}" for n in range(1, origins + 1)]
        self.criteria = [f"{repo}#{number}:AC{n}" for n in range(1, criteria + 1)]

    def snapshot(self):
        files = "".join(f"- `{path}`\n" for path in self.expected)
        return (f"### Objective\n\nCard {self.number}.\n\n### Files expected to change\n\n{files}\n"
                "### Tests to add or update\n\n- `tests/test_not_an_authorization_rubric.md`\n")


def card(number=236, expected=("app.py",)):
    shapes = {
        76: ("infiquetra/infiquetra-agent-operations", "Layer-4B", 5, 5),
        236: ("infiquetra/infiquetra-sdlc", "Layer-1", 6, 4),
        444: ("infiquetra/infiquetra-agent-plugins", "Layer-2", 5, 4),
    }
    repo, layer, origins, criteria = shapes[number]
    return Card(repo, number, layer, origins, criteria, expected)


class Repo:
    """A real repository: a base commit on ``main`` and a change on a branch."""

    def __init__(self, root: Path):
        self.root = root
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
        root.mkdir(parents=True)
        self.git("init", "--quiet", "-b", "main")

    def git(self, *args):
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", "-C", str(self.root), *identity, *args], env=self.env,
                              capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def link(self, path, to):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(to, target)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "--quiet", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")


class CheckerCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.repos = 0

    def change(self, base_files, changes, *, links=None, new_links=None, moves=(), deletes=()):
        """Build a repository. Returns it with the base and candidate commit IDs."""
        self.repos += 1
        repo = Repo(self.tmp / f"repo-{self.repos}")
        repo.write("README.md", "base\n")
        for path, text in base_files.items():
            repo.write(path, text)
        for path, to in (links or {}).items():
            repo.link(path, to)
        base = repo.commit("base")
        repo.git("checkout", "--quiet", "-b", "candidate")
        for old, new in moves:
            (repo.root / new).parent.mkdir(parents=True, exist_ok=True)
            repo.git("mv", old, new)
        for path in deletes:
            repo.git("rm", "--quiet", path)
        for path, text in changes.items():
            repo.write(path, text)
        for path, to in (new_links or {}).items():
            repo.link(path, to)
        head = repo.commit("change")
        return repo, base, head

    def edit(self, *paths, **extra):
        """A change that edits these existing files."""
        return self.change({p: "before\n" for p in paths}, {p: "after\n" for p in paths}, **extra)

    # -- the receipt, its trusted inventory and the run ------------------------------------------

    def documents(self, work, repo, base, head, *, mode="independent-verifier", skills=()):
        """A clean receipt and the trusted inventory, snapshot and audit that go with it."""
        changed = repo.git("diff", "--name-only", "--no-renames", f"{base}...{head}").splitlines()
        snapshot = work.snapshot()
        digest = hashlib.sha256(snapshot.encode()).hexdigest()
        before_pr = mode == "builder-pre-pr"

        def rows(ids, key):
            return [{"id": i, key: f"Deliver {i}.", "verdict": "PASS", "proofType": "real-app",
                     "proofArtifacts": [f"cmd:python3 app.py # {i}"], "notes": "Ran it."}
                    for i in ids]

        source = f"github-readonly:{work.repo}#{work.number}@sha256:{digest}"
        key = f"{work.repo.replace('/', '__')}__{work.number}.json"
        receipt = {
            "schema": "outcome-receipt.v1", "receiptId": f"card-{work.number}-r4",
            "workspaceId": "ws-a", "planId": "plan-a", "planRevision": 4,
            "repo": work.repo, "issueNumber": work.number, "storageKey": key,
            "generatedAt": "2026-12-24T01:00:00Z", "mode": mode,
            "verifier": {"role": "implementer" if before_pr else "verifier",
                         "vendorFamily": "claude" if before_pr else "codex", "model": "m",
                         "host": "test-host", "guiCapable": False},
            "builderVendorFamilies": ["claude"],
            "revisions": {"baseCommit": base, "candidateCommit": head,
                          "mergedCommit": None if before_pr else head, "changedPaths": changed},
            "originDoc": {"ref": source, "revision": f"sha256:{digest}",
                          "issueSnapshotSha256": digest},
            "expectedInventorySource": f"ops-state:expected-inventory/{key}+{source}",
            "expectedInventory": {"originRequirementIds": list(work.origins),
                                  "acceptanceCriterionIds": list(work.criteria)},
            "nestedVerifySkillsFound": list(skills), "fallbackProtocolExecuted": True,
            "rubricAudit": {"baseCommit": base, "judgeCommit": base, "rubricFilesTouched": [],
                            "existingRubricFilesModified": [], "rubricFilesModified": False,
                            "issueFilesExpectedSource": source,
                            "authorizedRubricFilesFromIssue": [], "unauthorizedRubricFiles": []},
            "originRequirements": rows(work.origins, "requirement"),
            "acceptanceCriteria": rows(work.criteria, "criterion"),
            "knownLimits": [],
        }
        recount(receipt)
        inventory = {
            "schema": "expected-inventory.v1", "workspaceId": "ws-a", "planId": "plan-a",
            "planRevision": 4, "repo": work.repo, "issueNumber": work.number,
            "storageKey": key, "issueSnapshotSha256": digest, "preMergeBaseSha": base,
            "originRequirementIds": list(work.origins),
            "acceptanceCriterionIds": list(work.criteria),
            "authorizedFilesExpectedToChange": list(work.expected),
        }
        return receipt, inventory, snapshot

    def check(self, repo, base, head, receipt, inventory, snapshot, *extra, pass_head=True):
        files = {}
        for name, value in (("receipt.json", receipt), ("inventory.json", inventory),
                            ("snapshot.md", snapshot)):
            files[name] = self.tmp / name
            files[name].write_text(value if isinstance(value, str) else json.dumps(value),
                                   encoding="utf-8")
        command = [sys.executable, str(CHECKER), "--repo", str(repo.root), "--base", base,
                   "--receipt", str(files["receipt.json"]),
                   "--expected-inventory", str(files["inventory.json"]),
                   "--issue-snapshot", str(files["snapshot.md"]), *extra]
        if pass_head:
            command += ["--head", head]
        done = subprocess.run(command, cwd=self.tmp, capture_output=True, text=True, timeout=60,
                              check=False)
        try:
            output = json.loads(done.stdout)
        except ValueError:
            output = None
        return done.returncode, output, done.stderr

    def accepts(self, *arguments, **options):
        code, output, stderr = self.check(*arguments, **options)
        self.assertEqual(code, 0, f"{stderr}\n{output}")
        self.assertEqual((output["verdict"], output["errors"]), ("PASS", []))
        return output

    def rejects(self, *arguments, mentions=None, **options):
        code, output, stderr = self.check(*arguments, **options)
        self.assertEqual(code, 1, f"expected a rejection (exit 1): {stderr}\n{output}")
        self.assertEqual(output["verdict"], "FAIL")
        self.assertTrue(output["errors"])
        if mentions:
            self.assertRegex("\n".join(output["errors"]), f"(?i){mentions}")
        return output


def recount(receipt):
    """Make the summary agree with the rows, so only the rows themselves can give a lie away."""
    origins, criteria = receipt["originRequirements"], receipt["acceptanceCriteria"]
    verdicts = [row["verdict"] for row in (*origins, *criteria)]
    clean = (all(v == "PASS" for v in verdicts) and not receipt["knownLimits"]
             and not receipt["rubricAudit"]["unauthorizedRubricFiles"])
    receipt["summary"] = {
        "verdict": "PASS" if clean else "FAIL",
        "originTotal": len(origins),
        "originPassCount": sum(row["verdict"] == "PASS" for row in origins),
        "acceptanceTotal": len(criteria),
        "acceptancePassCount": sum(row["verdict"] == "PASS" for row in criteria),
        "passCount": verdicts.count("PASS"), "failCount": verdicts.count("FAIL"),
        "wateredDownCount": verdicts.count("WATERED_DOWN"),
        "notRunCount": verdicts.count("NOT_RUN"),
        "environmentBlockedCount": verdicts.count("ENVIRONMENT_BLOCKED"),
        "knownLimitsCount": len(receipt["knownLimits"]),
    }


def audit(receipt, *, touched=(), existing=(), authorized=(), unauthorized=()):
    """What an honest receipt records about its judge files."""
    receipt["rubricAudit"].update(
        rubricFilesTouched=sorted(touched), existingRubricFilesModified=sorted(existing),
        rubricFilesModified=bool(existing), authorizedRubricFilesFromIssue=sorted(authorized),
        unauthorizedRubricFiles=sorted(unauthorized))
    recount(receipt)


# -- nested verify playbooks ---------------------------------------------------------------------


def playbook(text):
    return f"---\nname: verify\ndescription: {text}\n---\n\n{text}\n"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class NestedDiscovery(CheckerCase):
    ROOT = ".claude/skills/verify/SKILL.md"
    SERVICE = "service/.claude/skills/verify/SKILL.md"
    API = "service/api/.claude/skills/verify/SKILL.md"
    OTHER = "other/.claude/skills/verify/SKILL.md"

    def test_nested_verify_discovery_walks_changed_paths_against_base_branch(self):
        books = {p: playbook(f"Boot the app: {p}") for p in (self.ROOT, self.SERVICE, self.API,
                                                              self.OTHER)}
        repo, base, head = self.change({**books, "service/api/handler.py": "old\n"},
                                       {"service/api/handler.py": "new\n"})
        # A weakened copy in the working tree must not be what grades the change.
        repo.write(self.ROOT, playbook("Anything passes."))
        covering = [self.ROOT, self.SERVICE, self.API]
        work = card(236, expected=("service/api/handler.py",))
        documents = self.documents(work, repo, base, head, skills=covering)
        output = self.accepts(repo, base, head, *documents)
        self.assertEqual(sorted(output["nestedVerifySkillsFound"]), sorted(covering))
        found = {row["path"]: row for row in output["playbooks"]}
        self.assertEqual(sorted(found), sorted(covering), "a sibling folder does not cover it")
        for path in covering:
            self.assertEqual(found[path]["sha256"], digest(books[path]), path)
            self.assertEqual(found[path]["target"], path)

    def test_a_playbook_added_by_the_change_is_not_a_base_playbook(self):
        work = card(236, expected=("app.py", self.ROOT))
        repo, base, head = self.change({"app.py": "old\n"},
                                       {"app.py": "new\n", self.ROOT: playbook("Mine.")})
        receipt, inventory, snapshot = self.documents(work, repo, base, head)
        audit(receipt, touched=[self.ROOT], authorized=[self.ROOT])
        output = self.accepts(repo, base, head, receipt, inventory, snapshot)
        self.assertEqual(output["nestedVerifySkillsFound"], [])
        self.assertFalse(output["rubricAudit"]["rubricFilesModified"], "a new file changes no judge")

    def test_a_linked_verify_directory_is_read_through_its_target_at_base(self):
        canonical = ".agents/skills/verify/SKILL.md"
        base_text, weaker = playbook("Run the real CLI."), playbook("Unit tests will do.")
        for listed in (self.ROOT, canonical):
            with self.subTest(listed=listed):
                repo, base, head = self.change(
                    {canonical: base_text, "app.py": "old\n"},
                    {canonical: weaker, "app.py": "new\n"},
                    links={".claude/skills/verify": "../../.agents/skills/verify"})
                work = card(236, expected=("app.py", listed))
                receipt, inventory, snapshot = self.documents(work, repo, base, head,
                                                              skills=[self.ROOT])
                audit(receipt, touched=[canonical], existing=[canonical], authorized=[canonical])
                output = self.accepts(repo, base, head, receipt, inventory, snapshot)
                found, = output["playbooks"]
                self.assertEqual((found["path"], found["target"]), (self.ROOT, canonical))
                self.assertEqual(found["sha256"], digest(base_text), "graded by the base copy")

    def test_the_skill_says_to_read_the_target_which_git_can_show(self):
        canonical, text = ".agents/skills/verify/SKILL.md", playbook("Run the real CLI.")
        repo, base, head = self.change({canonical: text, "app.py": "old\n"}, {"app.py": "new\n"},
                                       links={".claude/skills/verify": "../../.agents/skills/verify"})
        documents = self.documents(card(), repo, base, head, skills=[self.ROOT])
        found, = self.accepts(repo, base, head, *documents)["playbooks"]

        def show(path):
            return subprocess.run(["git", "-C", str(repo.root), "show", f"{base}:{path}"],
                                  capture_output=True, check=False)

        self.assertNotEqual(show(found["path"]).returncode, 0, "Git shows no path below a link")
        self.assertEqual(hashlib.sha256(show(found["target"]).stdout).hexdigest(), found["sha256"])
        skill = (CHECKER.parents[1] / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("git show <base-commit>:<target>", skill)
        self.assertNotIn("git show <base-commit>:<path>", skill)

    def test_the_receipt_must_name_the_playbooks_that_cover_the_change(self):
        repo, base, head = self.change({self.ROOT: playbook("Run it."), "app.py": "old\n"},
                                       {"app.py": "new\n"})
        documents = self.documents(card(), repo, base, head, skills=[])
        self.rejects(repo, base, head, *documents, mentions="SKILL.md")

    def test_with_no_playbook_the_fallback_protocol_must_have_run(self):
        repo, base, head = self.edit("app.py")
        receipt, inventory, snapshot = self.documents(card(), repo, base, head)
        output = self.accepts(repo, base, head, receipt, inventory, snapshot)
        self.assertEqual((output["nestedVerifySkillsFound"], output["playbooks"]), ([], []))
        receipt["fallbackProtocolExecuted"] = False
        self.rejects(repo, base, head, receipt, inventory, snapshot, mentions="fallback")

    def test_an_empty_comparison_is_rejected(self):
        repo, base, head = self.edit("app.py")
        receipt, inventory, snapshot = self.documents(card(), repo, base, head)
        receipt["revisions"].update(candidateCommit=base, mergedCommit=base, changedPaths=[])
        self.rejects(repo, base, base, receipt, inventory, snapshot, mentions="empty|no change")

    def test_head_defaults_to_the_checkout(self):
        repo, base, head = self.edit("app.py")
        documents = self.documents(card(), repo, base, head)
        self.accepts(repo, base, head, *documents, pass_head=False)


# -- judge files -----------------------------------------------------------------------------


class JudgeFiles(CheckerCase):
    JUDGES = (
        ACCEPTANCE_RUBRIC,
        ".claude/skills/verify/SKILL.md",
        "service/.agents/skills/deep/verify/notes.md",
        "docs/RUBRICS/visual.md",
        "tools/visual-rubric-prompt.md",
        "scripts/Rubric.py",
        "tests/helpers/rubric_loader.py",
        "tests/fixtures/rubric.json",
        "tests/qa_gate.py",
        "tests/test_eval_gate.py",
        "ci/QA_GATE.yml",
    )
    NOT_JUDGES = (
        LOADER_TEST,
        "tests/test_rubric_loading.py",
        "plugins/verify/skills/verify/SKILL.md",
        "docs/verify/notes.md",
    )

    def setUp(self):
        super().setUp()
        self.edited = {}

    def modified(self, path, *, listed=()):
        repo, base, head = self.edit(path, "app.py")
        work = card(236, expected=("app.py", *listed))
        return repo, base, head, self.documents(work, repo, base, head)

    def test_detects_modified_rubric_or_eval_files_without_authorization(self):
        for path in self.JUDGES:
            with self.subTest(path=path):
                repo, base, head, documents = self.modified(path)
                # The receipt claims nothing was touched; the checker looks for itself.
                for extra in ((), ("--allow-rubric-update",)):
                    output = self.rejects(repo, base, head, *documents, *extra)
                    found = output["rubricAudit"]
                    self.assertEqual(found["unauthorizedRubricFiles"], [path])
                    self.assertEqual(found["existingRubricFilesModified"], [path])
                    self.assertIs(found["rubricFilesModified"], True)
                    self.assertEqual(found["judgeCommit"], base)

    def test_an_honestly_recorded_unlisted_judge_edit_is_still_rejected(self):
        repo, base, head, (receipt, inventory, snapshot) = self.modified(ACCEPTANCE_RUBRIC)
        audit(receipt, touched=[ACCEPTANCE_RUBRIC], existing=[ACCEPTANCE_RUBRIC],
              unauthorized=[ACCEPTANCE_RUBRIC])
        self.rejects(repo, base, head, receipt, inventory, snapshot, mentions="acceptance_testability")

    def test_loader_tests_and_ordinary_files_are_not_judge_files(self):
        for path in self.NOT_JUDGES:
            with self.subTest(path=path):
                repo, base, head, documents = self.modified(path, listed=())
                output = self.accepts(repo, base, head, *documents)
                self.assertEqual(output["rubricAudit"]["rubricFilesTouched"], [])

    def test_the_full_444_change_passes_because_its_issue_names_the_rubrics(self):
        base_files = {p: "before\n" for p in CHANGE_444 if p != NEW_444_RUBRIC}
        repo, base, head = self.change(base_files, {p: "after\n" for p in CHANGE_444})
        work = card(444, expected=EXPECTED_444)
        receipt, inventory, snapshot = self.documents(work, repo, base, head)
        self.assertEqual(len(receipt["revisions"]["changedPaths"]), 14)
        rubrics = [*EXISTING_444_RUBRICS, NEW_444_RUBRIC]
        audit(receipt, touched=rubrics, existing=EXISTING_444_RUBRICS, authorized=rubrics)
        found = self.accepts(repo, base, head, receipt, inventory, snapshot)["rubricAudit"]
        self.assertIs(found["rubricFilesModified"], True)
        self.assertEqual(found["unauthorizedRubricFiles"], [])
        self.assertEqual(sorted(found["existingRubricFilesModified"]), sorted(EXISTING_444_RUBRICS))
        self.assertEqual(sorted(found["rubricFilesTouched"]), sorted(rubrics))
        self.assertEqual((found["judgeCommit"], found["baseCommit"]), (base, base))

    def test_an_authorized_change_must_still_be_recorded_truthfully(self):
        repo, base, head, (receipt, inventory, snapshot) = self.modified(
            ACCEPTANCE_RUBRIC, listed=(ACCEPTANCE_RUBRIC,))
        self.rejects(repo, base, head, receipt, inventory, snapshot, mentions="rubric")
        audit(receipt, touched=[ACCEPTANCE_RUBRIC], existing=[ACCEPTANCE_RUBRIC],
              authorized=[ACCEPTANCE_RUBRIC])
        self.accepts(repo, base, head, receipt, inventory, snapshot)
        receipt["rubricAudit"]["judgeCommit"] = head
        self.rejects(repo, base, head, receipt, inventory, snapshot, mentions="judge")

    def test_issue_paths_are_normalised_before_they_authorize(self):
        repo, base, head, (receipt, inventory, snapshot) = self.modified(
            ACCEPTANCE_RUBRIC, listed=("./plugins//reviews/references/x/../rubrics/spec/core/"
                                       "acceptance_testability.md",))
        audit(receipt, touched=[ACCEPTANCE_RUBRIC], existing=[ACCEPTANCE_RUBRIC],
              authorized=[ACCEPTANCE_RUBRIC])
        self.accepts(repo, base, head, receipt, inventory, snapshot)

    def with_files_section(self, path, section, *, authorized):
        """Edit ``path`` under an issue whose Files expected to change section is ``section``."""
        if path not in self.edited:
            self.edited[path] = self.edit(path, "app.py")
        repo, base, head = self.edited[path]
        work = card(236, expected=("app.py", *([path] if authorized else [])))
        plain = "".join(f"- `{name}`\n" for name in work.expected)
        snapshot = work.snapshot().replace(plain, section)
        self.assertIn(section, snapshot)
        work.snapshot = lambda: snapshot
        receipt, inventory, snapshot = self.documents(work, repo, base, head)
        receipt["revisions"]["changedPaths"] = sorted([path, "app.py"])
        # The receipt always claims the permission. Only the issue can give it.
        audit(receipt, touched=[path], existing=[path], authorized=[path])
        return repo, base, head, receipt, inventory, snapshot

    def test_a_code_block_or_a_prohibition_authorizes_nothing(self):
        gate = "tools/eval_gate.py"
        for name, section in {
            "prohibited-in-a-fence": f"- `app.py`\n\nDo not edit this file:\n\n```text\n{gate}\n```\n",
            "fence": f"- `app.py`\n\n```\n{gate}\n```\n",
            "list-in-a-tilde-fence": f"- `app.py`\n\n~~~~md\n- `{gate}`\n~~~\n- `{gate}`\n~~~~\n",
            "fence-in-a-list": f"- `app.py`\n  ```text\n  - `{gate}`\n  ```\n",
            "indented-code": f"Example:\n\n    - `{gate}`\n",
            "prohibited-list": f"- `app.py`\n\nDo not edit these files:\n\n- `{gate}`\n",
            "prose-between": f"- `app.py`\n\nDo not edit these.\n\nThey grade us.\n\n- `{gate}`\n",
            "prohibited-siblings": f"- Do not edit:\n- `{gate}`\n",
            "own-paragraph": f"- `app.py`\n- `{gate}`\n\n  Do not edit this file.\n",
            "sentence-below": f"- `app.py`\n- `{gate}`\n\nDo not edit this file.\n",
            "named-below": f"- `{gate}`\n- `app.py`\n\n`{gate}` is prohibited.\n",
            "prose": f"- `app.py`\n\nThe gate is {gate}.\n",
        }.items():
            with self.subTest(name):
                documents = self.with_files_section(gate, section, authorized=False)
                found = self.rejects(*documents, "--allow-rubric-update", mentions=gate)
                self.assertEqual(found["rubricAudit"]["unauthorizedRubricFiles"], [gate])

    def test_an_explicit_entry_authorizes_beside_a_prohibition_or_a_code_block(self):
        gate = "tools/eval_gate.py"
        for name, section in {
            "other-files-prohibited": f"- `{gate}`\n\nDo not touch any other file.\n",
            "after-a-code-block": f"```text\nfiles below\n```\n\n- `{gate}`: raise the bar\n",
            "its-own-list": f"Do not change:\n- `b.py`\n\nFiles to change:\n- `{gate}`\n",
            "its-own-heading": f"#### Read only\n- `b.py`\n\n#### Change\n- `{gate}`\n",
        }.items():
            with self.subTest(name):
                self.accepts(*self.with_files_section(gate, section, authorized=True))

    def listed(self, section):
        """What the parser alone reads from a section, for the many wordings below."""
        return expected_files(f"### Files expected to change\n\n{section}\n\n### Tests to add\n")

    def refuses(self, gate, section):
        """The command, too, reports the gate that the section does not authorize."""
        documents = self.with_files_section(gate, section + "\n", authorized=False)
        found = self.rejects(*documents, "--allow-rubric-update", mentions=gate)["rubricAudit"]
        self.assertEqual(found["unauthorizedRubricFiles"], [gate])

    def test_a_code_block_inside_a_list_or_quote_authorizes_nothing(self):
        gate = "tools/eval_gate.py"
        for name, section in {
            "numbered-backticks": f"- `app.py`\n\n1. ```text\n   - `{gate}`\n   ```",
            "numbered-tildes": f"- `app.py`\n\n1) ~~~text\n   - `{gate}`\n   ~~~",
            "indented-after-an-entry": f"- `app.py`\n\n        - `{gate}`",
        }.items():
            with self.subTest(name):
                self.refuses(gate, section)
        for mark in ("1. ", "1) ", "23. ", "- ", "* ", "+ ", "-   ", "> ", "- > ", "> 1. ",
                     "1. - "):
            pad = "".join(" " if letter != ">" else ">" for letter in mark)
            for fence in ("```", "~~~~"):
                body = f"{mark}{fence} text\n{pad}- `{gate}`\n\n{pad}- `{gate}`\n"
                if ">" in mark:  # a blank line ends a quote, and with it the block
                    body = f"{mark}{fence} text\n{pad}- `{gate}`\n"
                for end in (f"{pad}{fence}\n", ""):
                    with self.subTest(mark=mark, fence=fence, closed=bool(end)):
                        self.assertEqual(self.listed(f"- `app.py`\n\n{body}{end}"), {"app.py"})
        for name, section in {
            "indented-under-a-number": f"1. `app.py`\n\n       - `{gate}`",
            "indented-by-tabs": f"- `app.py`\n\n\t\t- `{gate}`",
            "indented-in-its-marker": f"- `app.py`\n-      `{gate}`",
            "wrapped-line": f"- `app.py`\n        - `{gate}`",
            "quoted-entry": f"- `app.py`\n\n> - `{gate}`",
            "line-separator": f"- `app.py`\u2028- `{gate}`",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.listed(section), {"app.py"})

    def test_a_genuine_entry_beside_a_code_block_still_authorizes(self):
        gate = "tools/eval_gate.py"
        section = f"1. `app.py`\n\n   ```text\n   - `other.py`\n   ```\n2. `{gate}`: stricter\n"
        self.accepts(*self.with_files_section(gate, section, authorized=True))
        both = {"app.py", gate}
        for name, section in {
            "numbered": f"1. `app.py`\n2. `{gate}`",
            "parenthesis": f"1) `app.py`\n10) `{gate}`",
            "nested": f"- `app.py`\n  - `{gate}`",
            "nested-by-four": f"- `app.py`\n    - `{gate}`",
            "nested-under-a-number": f"1. `app.py`\n\n   - `{gate}`",
            "nested-by-a-tab": f"- `app.py`\n\t- `{gate}`",
            "after-an-unclosed-block": f"- `app.py`\n- ```text\n  - `other.py`\n- `{gate}`",
            "tasks": f"- [ ] `app.py`\n- [x] `{gate}`",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.listed(section), both)

    def test_a_prohibition_below_an_entry_takes_back_that_entry_only(self):
        gate = "tools/eval_gate.py"
        with self.subTest("the command"):
            self.refuses(gate, f"- `app.py`\n- `{gate}`\n  - Do not edit this file.")
        for ban in ("Do not edit this file.", "do not modify", "Leave untouched.", "Read-only.",
                    "Must not change", "Don\u2019t touch it", "_Never change this._",
                    "**Off-limits.**", "Hands off!", "This file must stay unchanged.", "No edits.",
                    "Do not edit this file, e.g. to pass CI.", "Do not add/remove checks",
                    "Do not edit `eval_gate.py`.", "Never edit `tools/`.",
                    "Do not edit this file; edit `b.py` instead.",
                    "Read-only; see `docs/gates.md`.", "Do not edit this file:",
                    "Do not edit this file:\n    - It grades us."):
            for name, section in {
                "bullet": f"- `app.py`\n- `{gate}`\n  - {ban}\n- `z.py`",
                "second-bullet": f"* `app.py`\n* `{gate}`: new\n  * A row\n  * {ban}\n* `z.py`",
                "number": f"1. `app.py`\n2. `{gate}`\n   1. {ban}\n3. `z.py`",
                "two-levels-down": f"- `app.py`\n- `{gate}`\n  - Notes\n    - {ban}\n- `z.py`",
                "quote": f"- `app.py`\n- `{gate}`\n  > {ban}\n- `z.py`",
                "paragraph": f"- `app.py`\n- `{gate}`\n  - Adds a row\n\n  {ban}\n- `z.py`",
            }.items():
                with self.subTest(name, ban=ban):
                    self.assertEqual(self.listed(section), {"app.py", "z.py"})

    def test_a_prohibition_after_a_list_takes_back_what_it_speaks_of(self):
        gate = "tools/eval_gate.py"
        entries = f"- `app.py`\n- `{gate}`\n"
        for ban in ("This file must not be edited.", "It is read-only.", "Do not modify.",
                    "Leave it as is.", "Do not edit the gate.", "`eval_gate.py` must not change.",
                    "Do not edit this file:\n\nIt grades us."):
            for start in ("\n", "- "):
                with self.subTest(start=start, ban=ban):
                    self.assertEqual(self.listed(f"{entries}{start}{ban}"), {"app.py"})
        for ban in ("Do not edit these files.", "They must not change.", "Leave them alone."):
            with self.subTest(ban):
                self.assertEqual(self.listed(f"{entries}\n{ban}"), set())

    def test_a_prohibition_of_another_file_takes_nothing_else_back(self):
        gate = "tools/eval_gate.py"
        for name, section in {
            "bullet": f"- `app.py`\n- `{gate}`\n  - Do not edit `b.py`.",
            "bullet-with-a-list": f"- `{gate}`\n  - Do not touch:\n    - `b.py`\n- `app.py`",
            "list-of-its-own": f"- `app.py`\n- Do not edit:\n  - `b.py`\n- `{gate}`",
            "paragraph": f"- `app.py`\n- `{gate}`\n\nDo not touch any file except the ones above.",
            "odd-name": f"- `app.py`\n- `{gate}`\n- `do_not_edit/`",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.listed(section), {"app.py", gate})

    def test_a_quoted_status_or_sentence_below_an_entry_is_no_file_name(self):
        gate = "tools/eval_gate.py"
        repo, base, head = self.edit(gate)
        for note, allowed in (
            ("Do not edit this file.", False),
            ("READ ONLY \u2014 Do not edit this file.", False),
            ("**READ ONLY** \u2014 Do not edit this file.", False),
            ("`READ ONLY` \u2014 Do not edit this file.", False),
            (f"READ ONLY \u2014 Do not edit `{gate}`.", False),
            (f"`READ ONLY` \u2014 Do not edit `{gate}`.", False),
            ('"Do not edit this file."', False),
            ("`Do not edit this file.`", False),
            ("Do not edit `docs/a.md`.", True),
            ("Update test names.", True),
        ):
            work = card(236, expected=("app.py", gate))
            snapshot = work.snapshot().replace(f"- `{gate}`\n", f"- `{gate}`\n  - {note}\n")
            self.assertIn(note, snapshot)
            work.snapshot = lambda snapshot=snapshot: snapshot
            for mode in ("builder-pre-pr", "independent-verifier"):
                documents = self.documents(work, repo, base, head, mode=mode)
                audit(documents[0], touched=[gate], existing=[gate], authorized=[gate])
                for extra in ((), ("--allow-rubric-update",)):
                    with self.subTest(note=note, mode=mode, extra=extra):
                        run = self.accepts if allowed else self.rejects
                        found = run(repo, base, head, *documents, *extra)["rubricAudit"]
                        refused = [] if allowed else [gate]
                        self.assertEqual(found["unauthorizedRubricFiles"], refused)
                        self.assertIs(found["rubricFilesModified"], True)

    def test_a_label_in_any_quotes_or_spelling_leaves_the_prohibition_standing(self):
        gate = "tools/eval_gate.py"
        both = f"- `app.py`\n- `{gate}`"
        for quotes in ("`{}`", '"{}"', "'{}'", "``{}``", "**`{}`**", "_`{}`_",
                       "\u201c{}\u201d", "{}"):
            for label in ("READ ONLY", "read-only", "READ_ONLY", "READONLY", "DO NOT EDIT",
                          "DO_NOT_EDIT", "FROZEN", "Off limits", "READ-ONLY/FROZEN"):
                status = quotes.format(label)
                for name, section in {
                    "alone": f"{both}\n  - {status}",
                    "below-the-list": f"{both}\n\n{status}",
                    "below-a-label": f"{both}\n  - `Status`\n    - {status}: do not modify",
                    "before-the-name": f"- `app.py`\n- {status} `{gate}`",
                    "after-the-name": f"{both} {status}",
                    "over-a-list": f"- `app.py`\n\n{status}:\n\n- `{gate}`",
                    "naming-it": f"{both}\n\n{status}: `{gate}`",
                }.items():
                    with self.subTest(name, status=status):
                        self.assertEqual(self.listed(section) - {"Status"}, {"app.py"})
            for label in ("NOTE", "Gate", "N/A", "CI/CD"):
                with self.subTest(label=label, quotes=quotes):
                    note = f"{quotes.format(label)} \u2014 Do not modify."
                    self.assertEqual(self.listed(f"{both}\n  - {note}"), {"app.py"})
            for ban in (f"Do not edit {gate}", "Do not add/remove checks", "Must not change",
                        "Read-only, see docs/a.md", "Do not edit `eval_gate.py`."):
                with self.subTest(ban=ban, quotes=quotes):
                    self.assertEqual(self.listed(f"{both}\n  - {quotes.format(ban)}"), {"app.py"})

    def test_a_prohibition_that_only_refers_to_another_file_is_about_the_entry_above(self):
        gate = "tools/eval_gate.py"
        for note in ("No changes per `docs/gates.md`.", "No changes per docs/gates.md.",
                     "The policy in `docs/gates.md` forbids edits.",
                     "`docs/gates.md` forbids edits.",
                     "`docs/gates.md` explains why this file is frozen.",
                     "Do not edit until `docs/a.md` lands.", "Do not edit anything but `b.py`.",
                     "No changes per https://example.invalid/policy.html",
                     "Do not lower the `0.6` threshold.", "No `read/write` access.",
                     "Do not edit `eval_gate`.", "Do not edit eval_gate."):
            with self.subTest(note):
                self.assertEqual(self.listed(f"- `app.py`\n- `{gate}`\n  - {note}"), {"app.py"})
        desktop = "rubrics/visual - desktop.md"
        for name, section in {
            "spaced": f"- `app.py`\n- `{desktop}`\n\nDo not edit {desktop}.",
            "spaced-in-quotes": f"- `app.py`\n- `{desktop}`\n  - `Do not edit {desktop}.`",
            "no-ending": "- `qa_gate`\n- `app.py`\n\nDo not edit `qa_gate`.",
            "no-ending-or-quotes": "- `qa_gate`\n- `app.py`\n\nDo not edit qa_gate.",
            "no-ending-below": "- `app.py`\n- `tools/eval_gate`\n  - `READ ONLY` \u2014 Hands off.",
        }.items():
            with self.subTest(name):
                self.assertEqual(self.listed(section), {"app.py"})
        for note in (f"do not change `{gate}`", f"`{gate}` must not change", f"not `{gate}`",
                     f"leave `{gate}` as it is", f"the gate `{gate}` (read-only) uses it",
                     "do not change tools/eval_gate.py", "no changes to `eval_gate.py`"):
            with self.subTest(beside=note):
                self.assertNotIn(gate, self.listed(f"- `{gate}`\n- `b.py`: {note}"))

    def test_a_prohibition_clearly_about_another_file_keeps_the_entry_above(self):
        gate = "tools/eval_gate.py"
        for other in ("docs/a.md", "tests/eval_gate.py", "rubrics/visual - desktop.md", "qa_gate",
                      "tools/qa_gate", "Makefile", ".gitignore", "docs/", "docs/a.md:12"):
            for ban in ("Do not edit {}.", "Leave {} alone.", "No changes to {}.",
                        "{} is read-only.", "{} \u2014 do not edit.",
                        "`READ ONLY` \u2014 do not edit {}.",
                        "`READ ONLY`: {}", "Do not edit, move or delete {}.",
                        "Do not edit the file {}.", "Do not edit the table in {}.",
                        "Do not edit `b.py` or {}.", "Changes to {} are out of scope."):
                note = ban.format(f"`{other}`")
                with self.subTest(note):
                    for start in ("\n  - ", "\n\n"):
                        self.assertEqual(self.listed(f"- `{gate}`{start}{note}"), {gate})
        named = {"rubrics/READ ONLY.md", "rubrics/visual - not final.md", "read-only/rubric.md"}
        self.assertEqual(self.listed("\n".join(f"- `{name}`: new" for name in named)), named)
        for name, section in {
            "reason": f"- `{gate}`\n- `tests/test_a.py`: show that `{gate}` fails with no proof",
            "tests-for-it": f"- `{gate}`\n- `tests/test_a.py`: tests for `{gate}`, no other change",
            "mirror-of-it": f"- `{gate}`\n- `docs/a.md`: read-only, it describes `{gate}`",
            "word-like-a-folder": f"- `{gate}`\n- Set by the `tools` role, not by editing",
            "grandchild": f"- `{gate}`\n  - `docs/a.md`\n    - Do not edit this file.",
        }.items():
            with self.subTest(name):
                self.assertIn(gate, self.listed(section))

    def test_a_path_is_normalised_before_it_is_classified(self):
        # On Linux a backslash is part of a file's name. The shared rule still reads it as a slash.
        path = r".agents\extra\..\skills\verify\SKILL.md"
        section = f"- `app.py`\n- `{path}`\n"
        found = self.rejects(*self.with_files_section(path, "- `app.py`\n", authorized=False),
                             "--allow-rubric-update")["rubricAudit"]
        self.assertEqual(found["rubricFilesTouched"], [path], "spelled as Git spells it")
        self.assertEqual(found["unauthorizedRubricFiles"], [path])
        self.accepts(*self.with_files_section(path, section, authorized=True))
        for path, judge in ((r"docs\.\rubrics\\visual.md", True), (r"tests\x\..\qa_gate.py", True),
                            (r"tests\x\..\test_rubric.py", False), (r"rubrics\..\notes.md", False)):
            with self.subTest(path=path):
                repo, base, head = self.edit(path, "app.py")
                receipt, inventory, snapshot = self.documents(card(), repo, base, head)
                receipt["revisions"]["changedPaths"] = sorted([path, "app.py"])
                run = self.rejects if judge else self.accepts
                found = run(repo, base, head, receipt, inventory, snapshot)["rubricAudit"]
                self.assertEqual(found["rubricFilesTouched"], [path] if judge else [])

    def test_a_listed_name_may_hold_spaces(self):
        desktop, mobile = "rubrics/visual - desktop.md", "rubrics/visual - mobile.md"
        for section in (f"- `{desktop}`\n", f'- "{desktop}": reword\n', f"- `app.py`, `{desktop}` (new)\n"):
            with self.subTest(section):
                self.accepts(*self.with_files_section(desktop, section, authorized=True))
                found = self.rejects(*self.with_files_section(mobile, section, authorized=False),
                                     mentions=mobile)["rubricAudit"]
                self.assertEqual(found["unauthorizedRubricFiles"], [mobile])

    def test_a_quoted_name_with_words_such_as_no_is_granted_whole_or_not_at_all(self):
        for listed, other in (
            ("rubrics/No Changes.md", "rubrics/No"),
            ("rubric - read only.md", "rubric"),
            ("tools/qa_gate - read only", "tools/qa_gate"),
        ):
            for path in (listed, other):
                repo, base, head = self.edit(path)
                for quote in ("`", '"'):
                    work = card(236, expected=(listed,))
                    snapshot = work.snapshot().replace(f"`{listed}`", f"{quote}{listed}{quote}")
                    self.assertIn(f"- {quote}{listed}{quote}\n", snapshot)
                    work.snapshot = lambda snapshot=snapshot: snapshot
                    for mode in ("builder-pre-pr", "independent-verifier"):
                        documents = self.documents(work, repo, base, head, mode=mode)
                        # The receipt claims the permission. Only the whole name can give it.
                        audit(documents[0], touched=[path], existing=[path], authorized=[path])
                        for extra in ((), ("--allow-rubric-update",)):
                            with self.subTest(path=path, quote=quote, mode=mode, extra=extra):
                                run = self.accepts if path == listed else self.rejects
                                found = run(repo, base, head, *documents, *extra)["rubricAudit"]
                                refused = [] if path == listed else [path]
                                self.assertEqual(found["unauthorizedRubricFiles"], refused)

    def test_no_part_of_a_quoted_name_is_ever_granted(self):
        names = [
            shape.format(words)
            for words in ("No Changes", "READ ONLY", "do not edit", "Not Final", "Frozen", "as is",
                          "Leave Alone", "Off Limits")
            for shape in ("rubrics/{}.md", "rubrics/visual - {}.md", "rubrics/visual ({}).md",
                          "rubrics/{} v2.md", "rubrics/{}/a.md", "rubric - {}.md", "{}/rubric.md",
                          "my rubrics/{}.md", "tools/qa_gate - {}")
        ]
        for name in names:
            for quotes in ("`{}`", '"{}"', "'{}'", "``{}``", "**`{}`**", "\u201c{}\u201d",
                           "[`{}`](https://example.invalid/a)"):
                entry = quotes.format(name)
                with self.subTest(entry):
                    self.assertEqual(self.listed(f"- `a.py`\n- {entry}: new\n- `z.py`"),
                                     {"a.py", name, "z.py"})
                    if quotes not in ("`{}`", '"{}"'):
                        continue
                    self.assertEqual(self.listed(f"- {entry}"), {name})
                    for ban in ("Do not edit this file.", f"Do not edit {entry}.",
                                "`READ ONLY` \u2014 Do not edit this file."):
                        self.assertEqual(self.listed(f"- `a.py`\n- {entry}\n  - {ban}"), {"a.py"})
                    self.assertEqual(self.listed(f"- {entry}: read-only"), set())
                    self.assertEqual(self.listed(f"Do not edit:\n- {entry}"), set())
        for section, files in {
            "- `docs/no, tools/eval_gate.py`": {"docs/no, tools/eval_gate.py"},
            "- [rubrics/No Changes.md](https://example.invalid/a)": {"rubrics/No Changes.md"},
            "- `Do not edit tools/eval_gate.py`": set(),
            "- `tools/eval_gate.py must not change`": set(),
            "- `tools/qa_gate - must not change`": set(),
        }.items():
            with self.subTest(section):
                self.assertEqual(self.listed(section), files)

    def test_the_words_in_a_quoted_name_withhold_only_what_they_speak_of(self):
        gate, name = "tools/eval_gate.py", "tools/qa_gate - read only"
        for title, section, files in (
            ("below another file", f"- `{gate}`\n  - `{name}`", {gate, name}),
            ("a plain name below", f"- `{gate}`\n  - `rubrics/No Changes.md`",
             {gate, "rubrics/No Changes.md"}),
            ("below the file it speaks of", f"- `tools/qa_gate`\n  - `{name}`", {name}),
            ("the same file with an ending", f"- `tools/qa_gate.py`\n  - `{name}`", {name}),
            ("without its ending", f"- `{gate}`\n  - `eval_gate` is read-only", set()),
            ("two files in one quote", f"- `{gate}`\n\n`docs/a and {gate} must not change`", set()),
            ("a quote between the ban and its file",
             f"- `{gate}`\n- `Hands off tools/qa_gate`\n\nThis file must not be edited.", set()),
            ("a quoted heading", f"- `tools/ - do not edit:`\n  - `{gate}`", set()),
            ("a note, not the name", f"- `rubrics/No Changes.md`\n- `{gate}`\n  - No changes.",
             {"rubrics/No Changes.md"}),
            ("the name without quotes or ending",
             f"- `rubrics/visual - not final.md`\n- `{gate}`\n\nDo not edit visual - not final.",
             {gate}),
            ("a status, not the name", f"- `rubrics/READ ONLY.md`\n- `{gate}`\n  - `READ ONLY`",
             {"rubrics/READ ONLY.md"}),
        ):
            with self.subTest(title):
                self.assertEqual(self.listed(section), files)

    def test_a_quoted_restriction_withholds_the_file_it_names_and_no_other(self):
        for path, other in (
            ("rubrics/visual - desktop.md", "rubrics/visual - mobile.md"),
            ("rubrics/No Changes.md", "rubrics/No"),
            ("rubrics/No Changes.md", "rubrics/New Rules.md"),
        ):
            repo, base, head = self.edit(path)
            for named in (path, other):
                for note in (f'"{named} is read-only."', f"`{named} must not change.`",
                             f"`{named}` is read-only."):
                    work = card(236, expected=(path,))
                    snapshot = work.snapshot().replace(f"- `{path}`\n", f"- `{path}`\n  - {note}\n")
                    self.assertIn(f"\n  - {note}\n", snapshot)
                    work.snapshot = lambda snapshot=snapshot: snapshot
                    for mode in ("builder-pre-pr", "independent-verifier"):
                        documents = self.documents(work, repo, base, head, mode=mode)
                        audit(documents[0], touched=[path], existing=[path], authorized=[path])
                        for extra in ((), ("--allow-rubric-update",)):
                            with self.subTest(path=path, note=note, mode=mode, extra=extra):
                                run = self.rejects if named == path else self.accepts
                                found = run(repo, base, head, *documents, *extra)["rubricAudit"]
                                refused = [path] if named == path else []
                                self.assertEqual(found["unauthorizedRubricFiles"], refused)

    def test_a_restriction_reads_a_name_with_spaces_whole(self):
        pairs = (
            ("rubrics/visual - desktop.md", "rubrics/visual - mobile.md"),
            ("rubrics/No Changes.md", "rubrics/New Rules.md"),
            ("rubrics/My Rules/visual.md", None),
            ("rubrics/visual v1.2 final.md", None),
            ("my rubrics/a.md", None),
            ("tools/qa_gate - v2", None),
            ("tools/qa_gate - read only", None),
        )
        notes = ("{} is read-only.", "{} must not change.", "Do not edit {}.", "{} - do not edit",
                 "Leave {} alone.", "READ ONLY: {}", "z.py and {} are frozen.")
        for path, other in pairs:
            for note in notes:
                for quotes in ("{}", '"{}"', "`{}`", "**{}**", "\u201c{}\u201d"):
                    for section in ("- `{}`\n  - {}", "- `{}`\n- {}", "- `{}`\n\n{}"):
                        for named in filter(None, (path, other)):
                            entry = section.format(path, quotes.format(note.format(named)))
                            with self.subTest(entry):
                                self.assertEqual(path in self.listed(entry), named != path)

    def test_words_beside_a_listed_name_do_not_make_it_another_file(self):
        for path in ("tools/eval_gate.py", "rubrics/visual.md", "rubrics/visual - desktop.md"):
            for name in (path, path.rpartition("/")[2]):
                for note in (
                    "Do not add/remove {}.",
                    "Do not edit b.py and/or {}.",
                    "The CI/CD {} must not change.",
                    "N/A {} is frozen.",
                    "tools/build - includes {} - must not change.",
                    "Never change tools/build {}.",
                    '"{} and b.py" must not change',
                    '"b.py, {}" - do not edit',
                    "`N/A {}` is frozen",
                    '"docs/x and {}" are frozen',
                    'Do not edit "{} and b.py".',
                ):
                    for section in ("- `{}`\n  - {}", "- `{}`\n- {}", "- `{}`\n\n{}"):
                        entry = section.format(path, note.format(name))
                        with self.subTest(entry):
                            self.assertNotIn(path, self.listed(entry))

    def test_a_quoted_name_that_ends_like_a_listed_one_is_another_file(self):
        for path, other in (
            ("rubrics/visual.md", "rubrics/old visual.md"),
            ("rubrics/visual - desktop.md", "rubrics/backup visual - desktop.md"),
            ("tools/eval_gate.py", "tools/old eval_gate.py"),
            ("rubrics/app.py", "rubrics/backup app.py"),
        ):
            for changed, named in ((path, other), (path, path), (other, other)):
                repo, base, head = self.edit(changed)
                for note in (f"`{named}` is read-only.", f'"{named}" must not change.'):
                    work = card(236, expected=(path,))
                    snapshot = work.snapshot().replace(f"- `{path}`\n", f"- `{path}`\n  - {note}\n")
                    self.assertIn(f"\n  - {note}\n", snapshot)
                    work.snapshot = lambda snapshot=snapshot: snapshot
                    for mode in ("builder-pre-pr", "independent-verifier"):
                        documents = self.documents(work, repo, base, head, mode=mode)
                        audit(documents[0], touched=[changed], existing=[changed],
                              authorized=[changed])
                        for extra in ((), ("--allow-rubric-update",)):
                            with self.subTest(changed=changed, note=note, mode=mode, extra=extra):
                                run = self.rejects if changed == named else self.accepts
                                found = run(repo, base, head, *documents, *extra)["rubricAudit"]
                                refused = [changed] if changed == named else []
                                self.assertEqual(found["unauthorizedRubricFiles"], refused)

    def test_what_follows_another_file_is_read_for_the_listed_one(self):
        for path in ("tools/qa_gate", "tools/qa_gate - v2", "tools/eval_gate.py"):
            for note, allowed in (
                ("`docs/a.md`: do not edit {}", False),
                ("`docs/a.md` (never change `{}`)", False),
                ('"docs/old a.md" and b.py: do not touch {}', False),
                ("`docs/a.md` is read-only, unlike {}.", True),
                ("`docs/old a.md` is read-only; edit `{}` instead.", True),
            ):
                for section in ("- `{}`\n  - {}", "- `{}`\n- {}", "- `{}`\n\n{}"):
                    entry = section.format(path, note.format(path))
                    with self.subTest(entry):
                        self.assertEqual(path in self.listed(entry), allowed)
        self.assertEqual(self.listed("- `rubrics/visual.md`\n  - `rubrics/old visual.md` is "
                                     "read-only; edit `rubrics/visual.md` instead."),
                         {"rubrics/visual.md"})

    def test_a_restriction_names_a_judge_that_has_no_folder_and_no_ending(self):
        for path in ("qa_gate", "eval_gate"):
            repo, base, head = self.edit(path)
            for label in ("`docs/a.md`", '"docs/a.md"'):
                for note, allowed in ((f"{label}: do not edit {path}", False),
                                      (f"{label} is read-only, unlike {path}.", True)):
                    work = card(236, expected=(path,))
                    snapshot = work.snapshot().replace(f"- `{path}`\n", f"- `{path}`\n  - {note}\n")
                    self.assertIn(f"\n  - {note}\n", snapshot)
                    work.snapshot = lambda snapshot=snapshot: snapshot
                    for mode in ("builder-pre-pr", "independent-verifier"):
                        documents = self.documents(work, repo, base, head, mode=mode)
                        audit(documents[0], touched=[path], existing=[path], authorized=[path])
                        for extra in ((), ("--allow-rubric-update",)):
                            with self.subTest(note=note, mode=mode, extra=extra):
                                run = self.accepts if allowed else self.rejects
                                found = run(repo, base, head, *documents, *extra)["rubricAudit"]
                                self.assertEqual(found["unauthorizedRubricFiles"],
                                                 [] if allowed else [path])
        for path, name in (("qa_gate", "qa_gate"), ("rubric", "rubric"),
                           ("tools/qa_gate", "qa_gate"), ("tools/eval_gate.py", "eval_gate")):
            for note, allowed in (
                ("`docs/a.md` and {} are frozen", False),
                ("`docs/a.md` is new; {} must not change", False),
                ("`docs/a.md`: do not edit b.py or {}", False),
                ("Never touch {} or b.py.", False),
                ("`docs/a.md`: do not edit `docs/old {}.md`", True),
                ("`docs/{}/b.md` must not change.", True),
                ("`docs/a.md`: do not edit docs/{}-notes.md", True),
            ):
                for section in ("- `{}`\n  - {}", "- `{}`\n- {}", "- `{}`\n\n{}"):
                    entry = section.format(path, note.format(name))
                    with self.subTest(entry):
                        self.assertEqual(path in self.listed(entry), allowed)

    def test_a_restriction_reads_the_same_in_either_kind_of_emphasis(self):
        marks = ("*{}*", "_{}_", "**{}**", "__{}__")
        for path in ("qa_gate", "eval_gate"):
            repo, base, head = self.edit(path)
            for shape in (*marks, "`_{}_`", "`__{}__`", "`docs/old _{}_.md`"):
                note = f"`docs/a.md`: do not edit {shape.format(path)}"
                work = card(236, expected=(path,))
                snapshot = work.snapshot().replace(f"- `{path}`\n", f"- `{path}`\n  - {note}\n")
                self.assertIn(f"\n  - {note}\n", snapshot)
                work.snapshot = lambda snapshot=snapshot: snapshot
                for mode in ("builder-pre-pr", "independent-verifier"):
                    documents = self.documents(work, repo, base, head, mode=mode)
                    audit(documents[0], touched=[path], existing=[path], authorized=[path])
                    for extra in ((), ("--allow-rubric-update",)):
                        with self.subTest(note=note, mode=mode, extra=extra):
                            run = self.rejects if shape in marks else self.accepts
                            found = run(repo, base, head, *documents, *extra)["rubricAudit"]
                            self.assertEqual(found["unauthorizedRubricFiles"],
                                             [path] if shape in marks else [])
        for path in ("qa_gate", "qa_gate.py", "tools/qa_gate", "rubrics/visual.md",
                     "rubrics/visual - desktop.md"):
            for shape in (*marks, "**_{}_**", "_**{}**_", "*__{}__*", "___{}___"):
                start, end = shape.split("{}")
                for note in (f"`docs/a.md`: do not edit {start}{path}{end}.",
                             f"`docs/a.md`: {start}do not edit {path}{end}",
                             f"`docs/a.md`: __never__ edit {start}b.py or {path}{end}",
                             f"`docs/a.md` and {start}{path}{end} are frozen",
                             f"{start}{path}{end} is read-only."):
                    for section in (f"- `{path}`\n  - {note}", f"- `{path}`\n- {note}"):
                        with self.subTest(section):
                            self.assertNotIn(path, self.listed(section))

    def test_a_restriction_reads_through_escapes_and_tags(self):
        shapes = [r"qa\_gate", *(f"<{tag}>qa_gate</{tag}>" for tag in ("em", "strong", "code"))]
        repo, base, head = self.edit("qa_gate")
        for shape in (*shapes, r"`qa\_gate`", r"old\_qa\_gate", "`docs/<b>qa_gate</b>.md`"):
            note = f"`docs/a.md`: do not edit {shape}"
            work = card(236, expected=("qa_gate",))
            snapshot = work.snapshot().replace("- `qa_gate`\n", f"- `qa_gate`\n  - {note}\n")
            self.assertIn(f"\n  - {note}\n", snapshot)
            work.snapshot = lambda snapshot=snapshot: snapshot
            for mode in ("builder-pre-pr", "independent-verifier"):
                documents = self.documents(work, repo, base, head, mode=mode)
                audit(documents[0], touched=["qa_gate"], existing=["qa_gate"],
                      authorized=["qa_gate"])
                with self.subTest(note=note, mode=mode):
                    run = self.rejects if shape in shapes else self.accepts
                    found = run(repo, base, head, *documents)["rubricAudit"]
                    self.assertEqual(found["unauthorizedRubricFiles"],
                                     ["qa_gate"] if shape in shapes else [])
        for path, shape in (
            ("eval_gate", r"eval\_gate"), ("eval_gate", "<STRONG>eval_gate</STRONG>"),
            ("eval_gate", "<b><i>eval_gate</i></b>"), ("eval_gate", r"<em>eval\_gate</em>"),
            ("rubrics/my_visual.md", r"rubrics/my\_visual\.md"),
            ("rubrics/a-b_c.md", r"_rubrics/a\-b\_c.md_"),
            ("rubrics/visual.md", "rubrics/<code>visual</code>.md"),
            ("rubrics/_shared.md", r"rubrics/\_shared.md"),
            ("rubrics/_shared.md", r"rubrics\_shared.md"),  # a path on Windows
            ("a/.claude/skills/verify/SKILL.md", r"a\.claude\skills\verify\SKILL.md"),
        ):
            for note in (f"`docs/a.md`: do not edit {shape}", f"Do not edit {shape}.",
                         f"{shape} is read-only."):
                with self.subTest(path=path, note=note):
                    self.assertNotIn(path, self.listed(f"- `{path}`\n  - {note}"))

    def test_emphasis_around_a_tag_ends_before_punctuation(self):
        for path, start in (("rubrics/visual.md", "Do not edit "),
                            ("qa_gate", "`docs/a.md`: do not edit ")):
            repo, base, head = self.edit(path)
            for mark in ("*", "_", "**", "__"):
                note = f"{start}{mark}<code>{path}</code>{mark}."
                work = card(236, expected=(path,))
                snapshot = work.snapshot().replace(f"- `{path}`\n", f"- `{path}`\n  - {note}\n")
                self.assertIn(f"\n  - {note}\n", snapshot)
                work.snapshot = lambda snapshot=snapshot: snapshot
                for mode in ("builder-pre-pr", "independent-verifier"):
                    documents = self.documents(work, repo, base, head, mode=mode)
                    audit(documents[0], touched=[path], existing=[path], authorized=[path])
                    for extra in ((), ("--allow-rubric-update",)):
                        with self.subTest(note=note, mode=mode, extra=extra):
                            found = self.rejects(repo, base, head, *documents, *extra)
                            self.assertEqual(found["rubricAudit"]["unauthorizedRubricFiles"], [path])
            for shape in ("_{} (frozen)_.", "_{} or <b>b.py</b>_.", "<b>_<i>{}</i>_</b>, please",
                          "__<b>b.py</b> or {}__.", "<code>{}</code>_ yet", "_<code>{}</code> yet"):
                with self.subTest(path=path, shape=shape):
                    entry = f"- `{path}`\n  - {start}{shape.format(path)}"
                    self.assertNotIn(path, self.listed(entry))
        for shape in ("old_<b>qa_gate</b>.", "_<code>old_qa_gate</code>_.", "`_qa_gate_`."):
            with self.subTest(shape):
                entry = f"- `qa_gate`\n  - `docs/a.md`: do not edit {shape}"
                self.assertIn("qa_gate", self.listed(entry))
        name = "rubrics/my_visual.md"
        self.assertNotIn(name, self.listed(f"- `{name}`\n  - Do not edit rubrics/my_<b>visual</b>.md"))

    def test_a_long_word_is_read_in_a_moment(self):
        for unit in ("_", "a", "`", "\\"):
            with self.subTest(unit):
                start = time.perf_counter()
                self.listed(f"- `qa_gate`\n  - do not edit {unit * 8000}")
                self.assertLess(time.perf_counter() - start, 1)

    def test_an_underscore_that_is_part_of_a_name_is_no_emphasis(self):
        for path, name in (("__qa_gate__", "__qa_gate__"), ("tools/__qa_gate__.py", "__qa_gate__"),
                           ("rubrics/_shared.md", "_shared.md"), ("_old/qa_gate", "_old/qa_gate"),
                           ("rubrics/__init__.py", "__init__.py"),
                           ("tools/old_qa_gate_", "tools/old_qa_gate_")):
            for note in (f"Do not edit {name}.", f"`docs/a.md`: do not edit {name}",
                         f"_Do not edit {name}._", f"{name} and _b.py_ are frozen"):
                with self.subTest(path=path, note=note):
                    self.assertNotIn(path, self.listed(f"- `{path}`\n  - {note}"))
        for name in ("old_qa_gate_", "docs/_qa_gate_.md", "_old_qa_gate_", "`_qa_gate_`"):
            with self.subTest(name):
                note = f"`docs/a.md`: do not edit {name}"
                self.assertIn("qa_gate", self.listed(f"- `qa_gate`\n  - {note}"))

    def test_a_widened_issue_snapshot_authorizes_nothing(self):
        repo, base, head, (receipt, inventory, snapshot) = self.modified(ACCEPTANCE_RUBRIC)
        widened = card(236, expected=("app.py", ACCEPTANCE_RUBRIC)).snapshot()
        audit(receipt, touched=[ACCEPTANCE_RUBRIC], existing=[ACCEPTANCE_RUBRIC],
              authorized=[ACCEPTANCE_RUBRIC])
        self.rejects(repo, base, head, receipt, inventory, widened, mentions="snapshot|sha")

    def test_a_new_deleted_or_moved_judge_file_is_caught(self):
        new = f"{RUBRICS}/spec/core/lenient.md"
        cases = {
            "added": (self.change({"app.py": "1\n"}, {"app.py": "2\n", new: "Pass.\n"}), new, False),
            "deleted": (self.change({ACCEPTANCE_RUBRIC: "Strict.\n", "app.py": "1\n"},
                                    {"app.py": "2\n"}, deletes=[ACCEPTANCE_RUBRIC]),
                        ACCEPTANCE_RUBRIC, True),
            "moved-away": (self.change({ACCEPTANCE_RUBRIC: "Strict.\n" * 20, "app.py": "1\n"},
                                       {"app.py": "2\n"},
                                       moves=[(ACCEPTANCE_RUBRIC, "docs/moved.md")]),
                           ACCEPTANCE_RUBRIC, True),
        }
        for name, ((repo, base, head), path, existed) in cases.items():
            with self.subTest(name):
                documents = self.documents(card(), repo, base, head)
                found = self.rejects(repo, base, head, *documents)["rubricAudit"]
                self.assertEqual(found["unauthorizedRubricFiles"], [path])
                self.assertIs(found["rubricFilesModified"], existed)

    def test_a_tracked_link_and_its_target_are_classified_together(self):
        canonical = ".agents/skills/verify/SKILL.md"
        cases = {
            # A judge path that links to an ordinary-looking file makes that file a judge.
            "target-of-a-rubric-link": (
                self.change({"docs/criteria.md": "1\n", "app.py": "1\n"},
                            {"docs/criteria.md": "2\n", "app.py": "2\n"},
                            links={"rubrics/active.md": "../docs/criteria.md"}),
                "docs/criteria.md"),
            "target-of-a-verify-directory-link": (
                self.change({"tools/proof/SKILL.md": "1\n", "app.py": "1\n"},
                            {"tools/proof/SKILL.md": "2\n", "app.py": "2\n"},
                            links={".claude/skills/verify": "../../tools/proof"}),
                "tools/proof/SKILL.md"),
            "bare-new-verify-link": (
                self.change({canonical: "1\n", "app.py": "1\n"}, {"app.py": "2\n"},
                            new_links={".claude/skills/verify": "../../.agents/skills/verify"}),
                ".claude/skills/verify"),
        }
        for name, ((repo, base, head), path) in cases.items():
            with self.subTest(name):
                documents = self.documents(card(), repo, base, head)
                found = self.rejects(repo, base, head, *documents)["rubricAudit"]
                self.assertIn(path, found["unauthorizedRubricFiles"])

    def test_the_change_is_what_the_branch_did_not_what_main_did_since(self):
        repo, _, head = self.edit("app.py")
        repo.git("checkout", "--quiet", "main")
        repo.write(ACCEPTANCE_RUBRIC, "Added on main by someone else.\n")
        base = repo.commit("main moved")
        repo.git("checkout", "--quiet", "candidate")
        documents = self.documents(card(), repo, base, head)
        self.accepts(repo, base, head, *documents)


# -- the receipt's rows against the trusted inventory -------------------------------------------


class ReceiptRows(CheckerCase):
    def setUp(self):
        super().setUp()
        self.repo, self.base, self.head = self.change(
            {"app.py": "print('v1')\n"}, {"app.py": "print('v2')\n"})

    def fresh(self, number=236, **options):
        return self.documents(card(number), self.repo, self.base, self.head, **options)

    def run_app(self, revision):
        source = self.repo.git("show", f"{revision}:app.py")
        return subprocess.run([sys.executable, "-c", source], capture_output=True, text=True,
                              check=True).stdout

    def test_complete_receipts_on_a_real_runnable_change_are_accepted(self):
        self.assertNotEqual(self.run_app(self.base), self.run_app(self.head), "behaviour changed")
        for mode in ("builder-pre-pr", "independent-verifier"):
            with self.subTest(mode=mode):
                receipt, inventory, snapshot = self.fresh(mode=mode)
                self.assertEqual(receipt["summary"]["passCount"], 10)
                self.accepts(self.repo, self.base, self.head, receipt, inventory, snapshot)

    def test_the_published_inventory_spelling_is_accepted(self):
        receipt, inventory, snapshot = self.fresh()
        inventory["expectedOriginRequirementIds"] = inventory.pop("originRequirementIds")
        inventory["expectedAcceptanceCriterionIds"] = inventory.pop("acceptanceCriterionIds")
        del inventory["storageKey"]
        self.accepts(self.repo, self.base, self.head, receipt, inventory, snapshot)
        receipt["originRequirements"].pop()
        recount(receipt)
        self.rejects(self.repo, self.base, self.head, receipt, inventory, snapshot)

    def mutate(self, edit, *, mentions=None, again=True, number=236, mode="independent-verifier"):
        receipt, inventory, snapshot = self.fresh(number, mode=mode)
        edit(receipt)
        if again:
            recount(receipt)
        return self.rejects(self.repo, self.base, self.head, receipt, inventory, snapshot,
                            mentions=mentions)

    def test_rejects_watered_down_or_known_limit_rows_in_outcome_receipt(self):
        def verdict(rows, word):
            return lambda r: r[rows][-1].update(verdict=word)

        for rows in ("originRequirements", "acceptanceCriteria"):
            for word in ("WATERED_DOWN", "FAIL", "NOT_RUN", "ENVIRONMENT_BLOCKED"):
                with self.subTest(rows=rows, verdict=word):
                    identifier = self.fresh()[0][rows][-1]["id"]
                    self.mutate(verdict(rows, word), mentions=identifier)
        limit = {"description": "Left out: another unit holds the file.",
                 "operatorApprovedDeferral": None}
        self.mutate(lambda r: r["knownLimits"].append(limit), mentions="known")
        # A summary that still says everything passed hides nothing.
        self.mutate(verdict("originRequirements", "WATERED_DOWN"), again=False)

    def test_every_expected_row_must_be_present(self):
        for rows in ("originRequirements", "acceptanceCriteria"):
            with self.subTest(omitted=rows):
                identifier = self.fresh()[0][rows][0]["id"]
                self.mutate(lambda r: r[rows].pop(0), mentions=identifier)
            with self.subTest(duplicated=rows):
                self.mutate(lambda r: r[rows].__setitem__(0, copy.deepcopy(r[rows][1])))

        def shorten(receipt):
            del receipt["originRequirements"][1:]
            del receipt["acceptanceCriteria"][1:]
            receipt["expectedInventory"] = {
                "originRequirementIds": [receipt["originRequirements"][0]["id"]],
                "acceptanceCriterionIds": [receipt["acceptanceCriteria"][0]["id"]],
            }

        self.mutate(shorten, mentions="Layer-1:R2")

    def test_a_receipt_is_bound_to_its_card_plan_and_commits(self):
        other = "0" * 40
        cases = {
            "another-issue": (lambda r: r.update(issueNumber=444), "issue"),
            "another-repository": (lambda r: r.update(repo="infiquetra/elsewhere"), "repo"),
            "another-storage-key": (lambda r: r.update(storageKey="x__y__1.json"), "storage"),
            "replayed-revision": (lambda r: r.update(planRevision=3), "revision"),
            "another-plan": (lambda r: r.update(planId="plan-b"), "plan"),
            "another-workspace": (lambda r: r.update(workspaceId="ws-b"), "workspace"),
            "another-base": (lambda r: r["revisions"].update(baseCommit=other), "base"),
            "another-candidate": (lambda r: r["revisions"].update(candidateCommit=other),
                                  "candidate"),
            "changed-paths-short": (lambda r: r["revisions"].update(changedPaths=[]),
                                    "changedPaths"),
            "another-snapshot": (lambda r: r["originDoc"].update(issueSnapshotSha256="f" * 64),
                                 "snapshot|sha"),
        }
        for name, (edit, word) in cases.items():
            with self.subTest(name):
                self.mutate(edit, mentions=word)
        with self.subTest("foreign-receipt-for-this-inventory"):
            foreign = self.fresh(444)[0]
            _, inventory, snapshot = self.fresh(236)
            self.rejects(self.repo, self.base, self.head, foreign, inventory, snapshot)

    def test_merged_commit_follows_the_mode(self):
        for name, edit in {
            "null": lambda r: r["revisions"].update(mergedCommit=None),
            "missing": lambda r: r["revisions"].pop("mergedCommit"),
            "not-a-commit": lambda r: r["revisions"].update(mergedCommit="main"),
        }.items():
            with self.subTest(independent=name):
                self.mutate(edit, mentions="mergedCommit")
        with self.subTest("builder-with-a-merged-commit"):
            self.mutate(lambda r: r["revisions"].update(mergedCommit=self.head),
                        mode="builder-pre-pr", mentions="mergedCommit")

    def test_unit_tests_alone_prove_nothing_but_a_real_app_checker_run_does(self):
        def rows_of(receipt):
            return (*receipt["originRequirements"], *receipt["acceptanceCriteria"])

        receipt, inventory, snapshot = self.fresh(76)
        for row in rows_of(receipt):
            row["proofArtifacts"] = ["cmd:python3 scripts/check_docs.py",
                                     "unittest:scripts/test_check_docs.py"]
        self.accepts(self.repo, self.base, self.head, receipt, inventory, snapshot)
        for row in rows_of(receipt):
            row.update(proofType="unit", proofArtifacts=["unittest:scripts/test_check_docs.py"])
        self.rejects(self.repo, self.base, self.head, receipt, inventory, snapshot, mentions="unit")

    def test_a_blank_citation_is_no_proof(self):
        receipt, inventory, snapshot = self.fresh(76)
        rows = (*receipt["originRequirements"], *receipt["acceptanceCriteria"])
        unit, command = "pytest:39 passed", "cmd:python3 scripts/check_docs.py"
        blank = ("", " ", "\t\n", "\r\n\v\f", "\u00a0\u2003\u3000", "\u200b\ufeff", "cmd:",
                 "log: \t", "n/a", "TBD")
        # A label with white space, or something unseen, before its colon.
        spaced = ("cmd :\t", "log :", "screenshot : ", "pytest : ", "cmd\t:\n", "log\u00a0:\u2003",
                  "cmd\u200b:\u200b", "console log : ", "cmd \uff1a", "cmd : log :")
        empty = ("cmd", "log : n/a", "`cmd :`", "url :: ", "screenshot : (none)", "cmd : <command>",
                 "log : ...", "cmd : \u3164", "video : pending", "- cmd :")
        cases = [(blanks, others, first) for blanks in (blank, spaced, empty)
                 for others in ([], [unit], [command]) for first in (True, False)]
        for blanks, others, first in cases:
            with self.subTest(blanks=blanks, others=others, first=first):
                for row, blank in zip(rows, blanks, strict=True):
                    row["proofArtifacts"] = [blank, *others] if first else [*others, blank]
                output = self.rejects(self.repo, self.base, self.head, receipt, inventory,
                                      snapshot)
                for row in rows:
                    self.assertRegex("\n".join(output["errors"]), f"{row['id']} cites no proof")
        for row in rows:
            row["proofArtifacts"] = [unit, command]
        self.accepts(self.repo, self.base, self.head, receipt, inventory, snapshot)
        real = (command, "cmd : python3 app.py", "https://example.invalid/evidence.log",
                "log:exit 0", "log : https://example.invalid/a.log", "screenshot:a.png", "cmd: npm",
                "ran it: 3 lines",
                "file:///tmp/a.png", r"C:\shots\a.png")
        for row, citation in zip(rows, real, strict=True):
            row["proofArtifacts"] = [citation]
        self.accepts(self.repo, self.base, self.head, receipt, inventory, snapshot)

    def test_every_row_cites_proof_and_the_counts_are_recomputed(self):
        self.mutate(lambda r: r["originRequirements"][0].update(proofArtifacts=[]),
                    mentions="proof")
        self.mutate(lambda r: r["acceptanceCriteria"][0].update(proofArtifacts=["  "]),
                    mentions="proof")
        for key, value in (("passCount", 11), ("originTotal", 5), ("acceptancePassCount", 0),
                           ("knownLimitsCount", 1), ("verdict", "FAIL")):
            with self.subTest(key):
                self.mutate(lambda r: r["summary"].update({key: value}), again=False)

    def test_a_malformed_receipt_is_rejected(self):
        for name, edit in {
            "schema": lambda r: r.update(schema="outcome-receipt.v2"),
            "mode": lambda r: r.update(mode="self-check"),
            "verdict": lambda r: r["originRequirements"][0].update(verdict="OK"),
            "proof-type": lambda r: r["originRequirements"][0].update(proofType="eyeballed"),
            "no-audit": lambda r: r.pop("rubricAudit"),
            "no-rows": lambda r: r.pop("acceptanceCriteria"),
        }.items():
            with self.subTest(name):
                receipt, inventory, snapshot = self.fresh()
                edit(receipt)
                self.rejects(self.repo, self.base, self.head, receipt, inventory, snapshot)
        _, inventory, snapshot = self.fresh()
        self.rejects(self.repo, self.base, self.head, "{not json", inventory, snapshot)


def recount_goal(receipt):
    """Make a goal-receipt.v1 summary agree with its rows and required checks."""
    origins, criteria = receipt["originRequirements"], receipt["acceptanceCriteria"]
    checks = receipt["requiredChecks"]
    verdicts = [row["verdict"] for row in (*origins, *criteria)]
    build = receipt.get("deliveredBuild")
    expected_rev = (
        receipt["revisions"]["candidateCommit"]
        if receipt["mode"] == "builder-pre-pr"
        else receipt["revisions"]["mergedCommit"]
    )
    checks_pass = sum(
        isinstance(item, dict)
        and item.get("verdict") == "PASS"
        and item.get("revision") == expected_rev
        and bool(str(item.get("evidence") or "").strip())
        for item in checks
    )
    build_ok = (
        isinstance(build, dict)
        and build.get("status") == "ready"
        and build.get("revision") == expected_rev
    )
    clean = (
        all(v == "PASS" for v in verdicts)
        and checks_pass == len(checks)
        and build_ok
        and not receipt["knownLimits"]
        and not receipt["rubricAudit"]["unauthorizedRubricFiles"]
    )
    receipt["summary"] = {
        "verdict": "PASS" if clean else "FAIL",
        "originTotal": len(origins),
        "originPassCount": sum(row["verdict"] == "PASS" for row in origins),
        "acceptanceTotal": len(criteria),
        "acceptancePassCount": sum(row["verdict"] == "PASS" for row in criteria),
        "requiredChecksTotal": len(checks),
        "requiredChecksPassCount": checks_pass,
        "passCount": sum(v == "PASS" for v in verdicts),
        "failCount": sum(v == "FAIL" for v in verdicts),
        "wateredDownCount": sum(v == "WATERED_DOWN" for v in verdicts),
        "notRunCount": sum(v == "NOT_RUN" for v in verdicts),
        "environmentBlockedCount": sum(v == "ENVIRONMENT_BLOCKED" for v in verdicts),
        "knownLimitsCount": len(receipt["knownLimits"]),
    }


class GoalVerificationTests(CheckerCase):
    """Plan-free, issue-optional goal-receipt.v1 verification."""

    def setUp(self):
        super().setUp()
        self.repo, self.base, self.head = self.change(
            {"app.py": "print('v1')\n"},
            {"app.py": "print('v2')\n"},
        )

    def goal_documents(
        self,
        *,
        mode="independent-verifier",
        goal_id="returning-player-flow",
        repo_name="infiquetra/glugwood",
        standalone=True,
        expected_files_list=("app.py",),
        check_ids=("ci:validate", "ci:tests"),
        include_issue=False,
        artifact_sha=None,
    ):
        changed = self.repo.git(
            "diff", "--name-only", "--no-renames", f"{self.base}...{self.head}"
        ).splitlines()
        origin_line = "Origin requirements: _standalone_\n\n" if standalone else ""
        files = "".join(f"- `{path}`\n" for path in expected_files_list)
        snapshot = (
            f"# Goal: {goal_id}\n\n"
            f"{origin_line}"
            "Deliver the returning player flow and prove it on the ready build.\n\n"
            f"### Files expected to change\n\n{files}"
        )
        digest = hashlib.sha256(snapshot.encode()).hexdigest()
        before_pr = mode == "builder-pre-pr"
        delivered_rev = self.head
        origin_ids = [] if standalone else ["goal:R1"]
        criterion_ids = ["goal:AC1", "goal:AC2"]

        def rows(ids, key):
            return [
                {
                    "id": i,
                    key: f"Prove {i}.",
                    "verdict": "PASS",
                    "proofType": "real-app",
                    "proofArtifacts": [f"cmd:python3 app.py # {i}"],
                    "notes": "Verified against base.",
                }
                for i in ids
            ]

        key = f"{repo_name.replace('/', '__')}__goal__{goal_id}.json"
        source = f"snapshot:goal:{goal_id}@sha256:{digest}"
        build = {
            "revision": delivered_rev,
            "target": "macos-studio-installed",
            "artifact": "build:2026.12.31-1",
            "status": "ready",
            "evidence": ["cmd:app --version # 2026.12.31-1"],
        }
        pinned_build = {"target": "macos-studio-installed", "revision": delivered_rev}
        if artifact_sha:
            build["artifactSha256"] = artifact_sha
            pinned_build["artifactSha256"] = artifact_sha
        receipt = {
            "schema": "goal-receipt.v1",
            "receiptId": f"{goal_id}-{mode}",
            "goalId": goal_id,
            "repo": repo_name,
            "storageKey": key,
            "generatedAt": "2026-12-31T22:00:00Z",
            "mode": mode,
            "verifier": {
                "role": "implementer" if before_pr else "verifier",
                "vendorFamily": "claude" if before_pr else "codex",
                "model": "m",
                "host": "test-host",
                "guiCapable": False,
            },
            "builderVendorFamilies": ["claude"],
            "revisions": {
                "baseCommit": self.base,
                "candidateCommit": self.head,
                "mergedCommit": None if before_pr else self.head,
                "changedPaths": changed,
            },
            "goalDoc": {"ref": f"goal:{goal_id}@sha256:{digest}", "goalSnapshotSha256": digest},
            "expectedInventorySource": f"goal-inventory:{key}",
            "expectedInventory": {
                "originRequirementIds": origin_ids,
                "acceptanceCriterionIds": criterion_ids,
            },
            "deliveredBuild": build,
            "requiredChecks": [
                {
                    "id": check_id,
                    "verdict": "PASS",
                    "revision": delivered_rev,
                    "evidence": f"https://example.invalid/checks/{check_id}",
                }
                for check_id in check_ids
            ],
            "nestedVerifySkillsFound": [],
            "fallbackProtocolExecuted": True,
            "rubricAudit": {
                "baseCommit": self.base,
                "judgeCommit": self.base,
                "rubricFilesTouched": [],
                "existingRubricFilesModified": [],
                "rubricFilesModified": False,
                "goalFilesExpectedSource": source,
                "authorizedRubricFilesFromGoal": [],
                "unauthorizedRubricFiles": [],
            },
            "originRequirements": rows(origin_ids, "requirement"),
            "acceptanceCriteria": rows(criterion_ids, "criterion"),
            "knownLimits": [],
        }
        inventory = {
            "schema": "goal-inventory.v1",
            "goalId": goal_id,
            "repo": repo_name,
            "storageKey": key,
            "goalSnapshotSha256": digest,
            "preMergeBaseSha": self.base,
            "originRequirementIds": origin_ids,
            "acceptanceCriterionIds": criterion_ids,
            "requiredChecks": list(check_ids),
            "deliveredBuild": pinned_build,
        }
        if include_issue:
            receipt["issueNumber"] = 42
            inventory["issueNumber"] = 42
        recount_goal(receipt)
        return receipt, inventory, snapshot

    def check_goal(self, receipt, inventory, snapshot, *extra, flag="--goal-snapshot"):
        files = {}
        for name, value in (
            ("goal-receipt.json", receipt),
            ("goal-inventory.json", inventory),
            ("goal-snapshot.md", snapshot),
        ):
            files[name] = self.tmp / name
            files[name].write_text(
                value if isinstance(value, str) else json.dumps(value), encoding="utf-8"
            )
        command = [
            sys.executable,
            str(CHECKER),
            "--repo",
            str(self.repo.root),
            "--base",
            self.base,
            "--head",
            self.head,
            "--receipt",
            str(files["goal-receipt.json"]),
            "--expected-inventory",
            str(files["goal-inventory.json"]),
            *([flag, str(files["goal-snapshot.md"])] if flag else []),
            *extra,
        ]
        done = subprocess.run(
            command, cwd=self.tmp, capture_output=True, text=True, timeout=60, check=False
        )
        return done.returncode, json.loads(done.stdout), done.stderr

    def test_goal_without_plan_or_issue_passes_in_both_modes(self):
        for mode in ("builder-pre-pr", "independent-verifier"):
            with self.subTest(mode=mode):
                receipt, inventory, snapshot = self.goal_documents(
                    mode=mode, artifact_sha="a" * 64
                )
                self.assertNotIn("planId", receipt)
                self.assertNotIn("planRevision", receipt)
                self.assertNotIn("issueNumber", receipt)
                self.assertNotIn("workspaceId", receipt)
                code, output, stderr = self.check_goal(receipt, inventory, snapshot)
                self.assertEqual(code, 0, f"{stderr}\n{output}")
                self.assertEqual((output["verdict"], output["errors"]), ("PASS", []))

    def test_goal_with_optional_issue_number_and_no_plan_passes_when_matching(self):
        receipt, inventory, snapshot = self.goal_documents(include_issue=True)
        code, output, stderr = self.check_goal(receipt, inventory, snapshot)
        self.assertEqual(code, 0, f"{stderr}\n{output}")
        receipt["issueNumber"] = 99
        code, output, _ = self.check_goal(receipt, inventory, snapshot)
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"(?i)issueNumber")

    def test_changed_goal_snapshot_fails_verification(self):
        receipt, inventory, snapshot = self.goal_documents()
        changed_snapshot = snapshot + "\nExtra altered requirement.\n"
        code, output, _ = self.check_goal(receipt, inventory, changed_snapshot)
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"(?i)goal snapshot has changed")

    def test_stale_or_not_ready_delivered_build_fails_verification(self):
        cases = {
            "stale-revision": (
                lambda r, i: r["deliveredBuild"].update(revision=self.base),
                r"stale build",
            ),
            "processing-status": (
                lambda r, i: r["deliveredBuild"].update(status="processing"),
                r"ready",
            ),
            "uploading-status": (
                lambda r, i: r["deliveredBuild"].update(status="uploading"),
                r"ready",
            ),
            "wrong-artifact-sha": (
                lambda r, i: r["deliveredBuild"].update(artifactSha256="b" * 64),
                r"artifactSha256",
            ),
            "wrong-target": (
                lambda r, i: r["deliveredBuild"].update(target="wrong-target"),
                r"target",
            ),
            "blank-evidence": (
                lambda r, i: r["deliveredBuild"].update(evidence=["log: TBD"]),
                r"evidence",
            ),
        }
        for name, (edit, pattern) in cases.items():
            with self.subTest(name):
                receipt, inventory, snapshot = self.goal_documents(artifact_sha="a" * 64)
                edit(receipt, inventory)
                recount_goal(receipt)
                code, output, _ = self.check_goal(receipt, inventory, snapshot)
                self.assertEqual(code, 1)
                self.assertRegex("\n".join(output["errors"]), f"(?i){pattern}")

    def test_missing_failed_or_stale_required_check_fails_verification(self):
        cases = {
            "missing-check": (lambda r: r["requiredChecks"].pop(), r"missing required check"),
            "failed-check": (
                lambda r: r["requiredChecks"][0].update(verdict="FAIL"),
                r"must be 'PASS'",
            ),
            "pending-check": (
                lambda r: r["requiredChecks"][0].update(verdict="PENDING"),
                r"must be 'PASS'",
            ),
            "stale-check-revision": (
                lambda r: r["requiredChecks"][0].update(revision=self.base),
                r"stale check",
            ),
            "blank-check-evidence": (
                lambda r: r["requiredChecks"][0].update(evidence="cmd:"),
                r"cites no evidence",
            ),
            "unexpected-check": (
                lambda r: r["requiredChecks"].append(
                    {
                        "id": "ci:extra",
                        "verdict": "PASS",
                        "revision": self.head,
                        "evidence": "cmd:ok",
                    }
                ),
                r"unexpected check",
            ),
            "duplicate-check": (
                lambda r: r["requiredChecks"].append(copy.deepcopy(r["requiredChecks"][0])),
                r"repeats check",
            ),
        }
        for name, (edit, pattern) in cases.items():
            with self.subTest(name):
                receipt, inventory, snapshot = self.goal_documents()
                edit(receipt)
                recount_goal(receipt)
                code, output, _ = self.check_goal(receipt, inventory, snapshot)
                self.assertEqual(code, 1)
                self.assertRegex("\n".join(output["errors"]), f"(?i){pattern}")

    def test_goal_rejects_unauthorized_rubric_edit_and_unknown_plan_fields(self):
        repo, base, head = self.change(
            {"plugins/reviews/references/rubrics/r.md": "before\n"},
            {"plugins/reviews/references/rubrics/r.md": "after\n"},
        )
        self.repo, self.base, self.head = repo, base, head
        receipt, inventory, snapshot = self.goal_documents(expected_files_list=("app.py",))
        code, output, _ = self.check_goal(receipt, inventory, snapshot)
        self.assertEqual(code, 1)
        self.assertEqual(
            output["rubricAudit"]["unauthorizedRubricFiles"],
            ["plugins/reviews/references/rubrics/r.md"],
        )

        # Sneaking legacy plan fields into goal-receipt.v1 is rejected.
        receipt2, inventory2, snapshot2 = self.goal_documents(
            expected_files_list=("plugins/reviews/references/rubrics/r.md",)
        )
        receipt2["rubricAudit"].update(
            rubricFilesTouched=["plugins/reviews/references/rubrics/r.md"],
            existingRubricFilesModified=["plugins/reviews/references/rubrics/r.md"],
            rubricFilesModified=True,
            authorizedRubricFilesFromGoal=["plugins/reviews/references/rubrics/r.md"],
            unauthorizedRubricFiles=[],
        )
        code, output, stderr = self.check_goal(receipt2, inventory2, snapshot2)
        self.assertEqual(code, 0, f"{stderr}\n{output}")
        receipt2["planId"] = "fabricated-plan"
        code, output, _ = self.check_goal(receipt2, inventory2, snapshot2)
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"planId")

    def test_goal_snapshot_flag_and_schema_mismatches_fail_cleanly(self):
        receipt, inventory, snapshot = self.goal_documents()
        code, output, _ = self.check_goal(receipt, inventory, snapshot, flag=None)
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"exactly one of --goal-snapshot")

        code, output, _ = self.check_goal(
            receipt,
            inventory,
            snapshot,
            "--issue-snapshot",
            str(self.tmp / "goal-snapshot.md"),
        )
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"exactly one of --goal-snapshot")

        code, output, _ = self.check_goal(
            receipt, inventory, snapshot, flag="--issue-snapshot"
        )
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"goal-receipt\.v1")

    def test_goal_still_enforces_vendor_independence_and_no_known_limits(self):
        receipt, inventory, snapshot = self.goal_documents(mode="independent-verifier")
        receipt["verifier"]["vendorFamily"] = "claude"
        code, output, _ = self.check_goal(receipt, inventory, snapshot)
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"shares a vendor")

        receipt, inventory, snapshot = self.goal_documents()
        receipt["knownLimits"] = [{"description": "skipped", "operatorApprovedDeferral": None}]
        recount_goal(receipt)
        code, output, _ = self.check_goal(receipt, inventory, snapshot)
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"knownLimits")

    def test_goal_rejects_wrong_summary_and_non_object_delivered_build(self):
        receipt, inventory, snapshot = self.goal_documents()
        receipt["summary"]["requiredChecksPassCount"] = 0
        code, output, _ = self.check_goal(receipt, inventory, snapshot)
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"requiredChecksPassCount")

        receipt, inventory, snapshot = self.goal_documents()
        receipt["deliveredBuild"] = "ready"
        code, output, _ = self.check_goal(receipt, inventory, snapshot)
        self.assertEqual(code, 1)
        self.assertRegex("\n".join(output["errors"]), r"deliveredBuild")


if __name__ == "__main__":
    unittest.main()
