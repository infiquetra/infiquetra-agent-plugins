from pathlib import Path


SKILLS = Path(__file__).resolve().parents[1] / "skills"


def test_home_lab_skill_inventory() -> None:
    assert not (SKILLS / "team-scaffold").exists()
    assert {doc.parent.name for doc in SKILLS.glob("*/SKILL.md")} == {
        "agent-remote-control", "ai-keys", "ansible-preflight", "inventory-sync", "monitoring-guard",
        "proxmox-operations", "vault-helper",
    }


def test_specialists_require_explicit_invocation() -> None:
    for doc in SKILLS.glob("*/SKILL.md"):
        specialist = doc.parent.name in {"inventory-sync", "monitoring-guard"}
        frontmatter = doc.read_text().split("---", 2)[1].splitlines()
        assert ("disable-model-invocation: true" in frontmatter) == specialist, doc
        policy = doc.parent / "agents/openai.yaml"
        assert policy.is_file() == specialist, doc
        if specialist:
            assert policy.read_bytes() == b"policy:\n  allow_implicit_invocation: false\n"
