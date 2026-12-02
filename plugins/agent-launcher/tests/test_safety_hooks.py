"""Exercise hook stdin and exit status without executing any tool payload."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

HOOKS = Path(__file__).resolve().parents[1] / "scripts" / "hooks"


def invoke(script, tool, tool_input, cwd, *, platform=None, hostname="operator", env=None):
    argv = [sys.executable, str(HOOKS / script)]
    if platform:
        # Probe the real entry point with host facts injected only in the test process.
        argv = [sys.executable, "-c", """
import runpy, sys
path, platform, hostname = sys.argv[1:]
sys.path.insert(0, path.rsplit('/', 1)[0])
sys.argv = [path]
sys.exit(runpy.run_path(path)["main"](platform=platform, hostname=hostname))
""", str(HOOKS / script), platform, hostname]
    environment = os.environ.copy()
    for key in ("INFIQUETRA_GUEST_VM", "INFIQUETRA_ALLOW_DESTRUCTIVE"):
        environment.pop(key, None)
    return subprocess.run(argv, text=True, capture_output=True, env=environment | (env or {}),
                          input=json.dumps({"tool_name": tool, "tool_input": tool_input,
                                            "cwd": str(cwd)}), timeout=5)


def test_guard_host_gui_blocks_local_darwin_gui_capture_and_audio_but_allows_utm_ssh_and_headless_tests(tmp_path):
    def run(command, **kwargs):
        return invoke("guard_host_gui.py", "Bash", {"command": command}, tmp_path,
                      platform=kwargs.pop("platform", "darwin"), **kwargs)

    for command in ("screencapture example.png", "osascript -e 'tell app \"System Events\" to click'",
                    "osascript -e 'tell application \"Example\" to activate'",
                    "afplay sample.wav", "say example", "sox -d clip.wav", "rec clip.wav",
                    "play clip.wav", "./herdr-app", "/example/mimir", "infiquetra-company",
                    "sovereign-circuit", "open -a Example", "open -na Example", "osascript example.scpt",
                    'ssh macos-test-03 "echo $(screencapture example.png)"',
                    "ssh macos-test-02 true && screencapture example.png"):
        result = run(command)
        assert result.returncode == 2 and "ssh macos-test-02" in result.stderr, command
    for command in ('ssh macos-test-02 "screencapture example.png"', "ssh macos-test-03 afplay a",
                    "cargo test --lib", "pytest -k screencapture", "node --test",
                    "python3 -m unittest", "osascript -e 'return 2+2'"):
        assert run(command).returncode == 0, command
    assert run("afplay example.wav", platform="linux").returncode == 0
    assert run("afplay example.wav", hostname="macos-test-03").returncode == 0
    assert run("afplay example.wav", env={"INFIQUETRA_GUEST_VM": "1"}).returncode == 0
    assert invoke("guard_host_gui.py", "exec_command", {"cmd": "say example"}, tmp_path,
                  platform="darwin").returncode == 2


def test_guard_control_plane_blocks_harness_config_writes_across_claude_and_codex_payloads(tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / ".codex", target_is_directory=True)
    for tool, value in [
        ("Write", {"file_path": ".claude/preferences"}), ("Edit", {"file_path": "alias/new"}),
        ("MultiEdit", {"file_path": ".mcp.json"}),
        ("apply_patch", {"command": "*** Begin Patch\n*** Update File: alias/new\n@@\n+new\n*** End Patch"}),
        ("apply_patch", "*** Begin Patch\n*** Update File: old\n*** Move to: .git/hooks/new\n@@\n-a\n+b\n*** End Patch"),
        ("exec_command", {"cmd": "echo sample >> '.claude/new file'"}),
        ("Bash", {"command": "cp source alias/new"}),
        ("Bash", {"command": "cp source alias/new 2>/dev/null"}),
        ("Bash", {"command": "mv .git/hooks/pre-commit old"}),
        ("Bash", {"command": "printf x | tee .mcp.json"}),
        ("Bash", {"command": "cat <<'EOF' > .mcp.json\nexample\nEOF"}),
        ("Bash", {"command": "apply_patch <<'PATCH'\n*** Begin Patch\n*** Add File: alias/hook\n+x\n*** End Patch\nPATCH"}),
        ("exec_command", {"workdir": "alias", "cmd": "cp sample config"}),
        ("Bash", {"command": "cd alias && touch new"}),
        ("Bash", {"command": "echo > '.git/hooks/oops"}),
        ("apply_patch", {"command": "malformed .codex/settings"}),
        ("Bash", {"command": "echo " + "x" * (4 * 1024 * 1024) + " > .mcp.json"}),
    ]:
        result = invoke("guard_control_plane.py", tool, value, tmp_path)
        assert result.returncode == 2 and result.stderr.strip(), (tool, result.stderr)
    for tool, value in [
        ("Bash", {"command": "cat .claude/preferences | head"}),
        ("Bash", {"command": "cp .mcp.json example.json"}),
        ("Bash", {"command": "(cd alias && echo location); touch example"}),
        ("Bash", {"command": "cat <<'TEXT'\nexample: terraform destroy\nTEXT"}),
        ("Write", {"file_path": "docs/claude.md"}),
        ("apply_patch", {"command": "*** Begin Patch\n*** Add File: notes\n+.codex/settings\n*** End Patch"}),
    ]:
        assert invoke("guard_control_plane.py", tool, value, tmp_path).returncode == 0


def test_guard_control_plane_blocks_destructive_iac_across_compound_subshells_and_inline_env_spoofing(tmp_path):
    def run(command, env=None):
        return invoke("guard_control_plane.py", "exec_command", {"cmd": command}, tmp_path, env=env)

    for command in ("cdk destroy", "true; terraform destroy", "true || tofu destroy",
                    "true | pvesh delete", "(qm destroy)", 'echo "$(pct destroy)"',
                    "echo `ceph osd purge`", "true && " * 65 + "INFIQUETRA_ALLOW_DESTRUCTIVE=1 cdk destroy",
                    "env INFIQUETRA_ALLOW_DESTRUCTIVE=1 cdk destroy",
                    "sudo -u example terraform destroy",
                    "cat <<TEXT\nsample $(tofu destroy)\nTEXT"):
        result = run(command)
        assert result.returncode == 2 and result.stderr.strip(), command
    allowed = {"INFIQUETRA_ALLOW_DESTRUCTIVE": "1"}
    assert run("cdk destroy", env=allowed).returncode == 0
    assert run("echo example > .mcp.json", env=allowed).returncode == 2
    assert run("echo 'terraform destroy' && terraform plan").returncode == 0


@pytest.mark.parametrize("options", [
    "bash --norc -c", "bash --noprofile --norc -c", "bash --init-file example.rc -ec",
    "bash -O extglob -c", "bash +O extglob -c", "bash -o pipefail -lc", "sh -lc",
    "bash -c -x --", "zsh -oNO_RCS -c",
])
def test_shell_options_locate_the_command_string(tmp_path, options):
    result = invoke("guard_control_plane.py", "Bash",
                    {"command": f'{options} "terraform destroy"'}, tmp_path)
    assert result.returncode == 2 and "terraform destroy requires" in result.stderr


def test_shell_options_preserve_script_arguments_and_host_audio_policy(tmp_path):
    for sound, expected in [("beep", 2), ("return 1", 0)]:
        command = f'''bash --rcfile /tmp/x -c "osascript -e '{sound}'"'''
        result = invoke("guard_host_gui.py", "exec_command", {"cmd": command}, tmp_path,
                        platform="darwin")
        assert result.returncode == expected
        if expected == 2:
            assert "osascript" in result.stderr and "ssh macos-test-02" in result.stderr
    for command in ('sh -- example.sh -c "terraform destroy"',
                    'bash example.sh -c "terraform destroy"',
                    'bash --norc -c "printf ok" -c "terraform destroy"'):
        result = invoke("guard_control_plane.py", "Bash", {"command": command}, tmp_path)
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("options", "blocked", "allowed"), [
    ("cdk --profile prod", "destroy", "synth destroy"),
    ("cdk -c env=prod", "destroy", "synth"),
    ('cdk --app "python3 example.py"', "destroy", "synth"),
    ("cdk --profile=destroy --debug false", "destroy", "synth"),
    ("cdk --verbose", "destroy", "synth destroy"),
    ("cdk --profile destroy", "destroy", "synth"),
    ("cdk -cenv=prod --", "destroy", "synth destroy"),
    ("ceph -c /etc/ceph/ceph.conf", "osd purge", "status"),
    ("ceph --cluster example", "osd purge", "osd status"),
    ("ceph --example-option example", "osd purge", "osd status"),
    ("ceph --example-switch", "osd purge", "osd status"),
    ("pvesh --output-format json", "delete /nodes/example", "get /nodes"),
    ("terraform -chdir=foo", "destroy", "plan"),
    ("tofu -chdir=foo", "destroy", "show"),
    ("qm --output-format json", "destroy", "list"),
    ("pct --output-format json", "destroy", "list"),
])
def test_global_options_preserve_the_command_position(tmp_path, options, blocked, allowed):
    result = invoke("guard_control_plane.py", "exec_command",
                    {"cmd": f"{options} {blocked}"}, tmp_path)
    assert result.returncode == 2 and "requires parent-process" in result.stderr
    result = invoke("guard_control_plane.py", "exec_command",
                    {"cmd": f"{options} {allowed}"}, tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("command", "reason"), [
    ("diff <(git show a) <(git show b)", ""),
    ("tee >(cat) < <(printf sample)", ""),
    ('printf "%s" "<(terraform destroy)"', ""),
    ("cat <(terraform destroy)", "terraform destroy requires"),
    ("diff <(pvesh delete /nodes/example) /dev/null", "pvesh delete requires"),
    ("tee >(cat > .codex/settings)", "protected harness path"),
    ("cat <(cat <(terraform destroy))", "terraform destroy requires"),
])
def test_process_substitution_inspects_commands_and_supplies_a_filename(tmp_path, command, reason):
    result = invoke("guard_control_plane.py", "Bash", {"command": command}, tmp_path)
    assert result.returncode == (2 if reason else 0), result.stderr
    if reason:
        assert reason in result.stderr


def test_entrypoint_help():
    for name in ("guard_host_gui.py", "guard_control_plane.py"):
        result = subprocess.run([sys.executable, str(HOOKS / name), "--help"],
                                text=True, capture_output=True, timeout=5)
        assert result.returncode == 0 and "usage:" in result.stdout
