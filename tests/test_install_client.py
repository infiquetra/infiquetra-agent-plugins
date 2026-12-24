"""Installer plans, readback, and legacy removal against a fake home.

Client binaries are shell stubs on PATH. They record the argv and stdin they
were given and exit. Nothing in this file reads or writes the operator's home.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import install_client as installer  # noqa: E402
import muse_cli  # noqa: E402


LEGACY_URL = "https://github.com/infiquetra/infiquetra-claude-plugins.git"
MUSE_LEGACY_MARKETPLACE = "claude-code-Marketplace"
DEDICATED_CODEX = "https://github.com/infiquetra/infiquetra-codex-plugins.git"


def write_executable(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _private(path: Path) -> None:
    """Staging custody refuses a path group or others can write."""
    path.chmod(0o755 if path.is_dir() else 0o644)


def _write_owned_muse_staging(staging: Path, catalog: Path, packages: list[str]) -> None:
    """A Muse projection whose marker and marketplace both name this catalog."""
    plugins = staging / "plugins"
    manifest_dir = staging / ".claude-plugin"
    plugins.mkdir(parents=True, exist_ok=True)
    manifest_dir.mkdir(parents=True, exist_ok=True)
    write_json(
        manifest_dir / "marketplace.json",
        {"plugins": [{"name": name, "source": f"./plugins/{name}"} for name in packages]},
    )
    write_json(
        staging / ".infiquetra-muse-staging",
        {"version": 1, "catalog": str(catalog.resolve()), "packages": packages},
    )
    for path in (
        staging,
        plugins,
        manifest_dir,
        staging / ".infiquetra-muse-staging",
        manifest_dir / "marketplace.json",
    ):
        _private(path)


def _write_git_origin(root: Path, url: str) -> None:
    git = root / ".git"
    git.mkdir(parents=True)
    (git / "config").write_text(f'[remote "origin"]\n\turl = {url}\n', encoding="utf-8")


class InstallFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.base = Path(self._temporary.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.catalog = self.base / "catalog"
        self.argv_log = self.base / "argv.log"
        self._write_catalog()
        for name in set(installer.CLIENT_BINARIES.values()):
            write_executable(
                self.bin,
                name,
                '{\n'
                '  printf "CMD"\n'
                '  printf " %s" "$0" "$@"\n'
                '  printf "\\nSTDIN:"\n'
                "  cat\n"
                '  printf "\\nEND\\n"\n'
                '} >> "$ARGV_LOG"\n'
                "exit 0\n",
            )
        self.muse_state([], available=["unifi", "voice"])
        self._saved = {
            key: os.environ.get(key) for key in ("HOME", "PATH", "ARGV_LOG")
        }
        os.environ["HOME"] = str(self.home)
        os.environ["PATH"] = os.pathsep.join([str(self.bin), os.environ.get("PATH", "")])
        os.environ["ARGV_LOG"] = str(self.argv_log)
        self.addCleanup(self._restore_env)

    def muse_state(self, rows: list[dict], *, available: list[str] | None = None,
                   skipped: list[dict] | None = None, raw: str | None = None) -> None:
        registry_path = self.home / muse_cli.MUSE_REGISTRY_RELATIVE
        registry = json.loads(registry_path.read_text()) if registry_path.exists() else {"marketplaces": {}}
        for row in rows:
            alias = row.get("record", {}).get("source", {}).get("marketplace")
            if alias == muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS:
                registry["marketplaces"].setdefault(alias, {"source": {"path": str((self.catalog / "build/muse-marketplace").resolve())}})
            elif alias == MUSE_LEGACY_MARKETPLACE:
                registry["marketplaces"].setdefault(alias, {"source": {"path": LEGACY_URL}})
        if registry["marketplaces"]:
            write_json(registry_path, registry)
        installed = json.dumps({"plugins": rows}) if raw is None else raw
        offered = json.dumps({"available": [{"name": name, "marketplace": muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS} for name in (available or [])], "skipped": skipped or []})
        write_executable(self.bin, "muse",
            'printf "%s\\n" "$*" >> "$ARGV_LOG"\n'
            'case "$*" in\n'
            '  "plugins list --available --json") printf "%s\\n" ' + shlex.quote(offered) + ' ;;\n'
            '  "plugins list --json") printf "%s\\n" ' + shlex.quote(installed) + ' ;;\n'
            '  "plugins install "*"@"*"--scope"*) exit 2 ;;\n'
            '  "skills uninstall "*"--scope"*) exit 2 ;;\n'
            '  *) exit 0 ;;\n'
            'esac\n')

    def _restore_env(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _write_catalog(self) -> None:
        write_json(
            self.catalog / ".claude-plugin" / "marketplace.json",
            {
                "name": "infiquetra-agent-plugins",
                "plugins": [
                    {"name": "unifi", "source": "./plugins/unifi"},
                    {"name": "voice", "source": "./plugins/voice"},
                ],
            },
        )
        self._package("voice", ["voice"])
        self._package("unifi", ["unifi-network", "unifi-protect"])
        self._package("fleet-core", [])
        write_json(
            self.catalog / ".agents" / "plugins" / "marketplace.json",
            {
                "name": "infiquetra-agent-plugins",
                "interface": {"displayName": "Infiquetra Agent Plugins"},
                "plugins": [
                    {
                        "name": "unifi",
                        "source": {"source": "local", "path": "./plugins/unifi"},
                        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                    },
                    {
                        "name": "voice",
                        "source": {"source": "local", "path": "./plugins/voice"},
                        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                    },
                ],
            },
        )

    def _package(self, name: str, skills: list[str]) -> None:
        root = self.catalog / "plugins" / name
        write_json(root / "plugin.json", {"name": name, "version": "0.0.1"})
        if skills:
            write_json(root / ".claude-plugin/plugin.json", {"name": name, "version": "0.0.1", "skills": ["./skills/"]})
        for skill in skills:
            skill_dir = root / "skills" / skill
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text(
                f"---\nname: {skill}\ndescription: test\n---\n\n",
                encoding="utf-8",
            )

    def invoke(self, *args: str) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = installer.main(["--catalog", str(self.catalog), *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def command(self, client: str, *args: str, stdin: str | None = None) -> str:
        executable = str(self.bin / installer.CLIENT_BINARIES[client])
        text = f"{client}: command: {shlex.join((executable, *args))}"
        if stdin is not None:
            text += " stdin=" + stdin.replace("\n", "\\n")
        return text

    def logged(self) -> str:
        if not self.argv_log.is_file():
            return ""
        return self.argv_log.read_text(encoding="utf-8")


class ClaudeInstallTest(InstallFixture):
    def test_dry_run_registers_a_missing_marketplace_and_installs_listed_packages(self) -> None:
        code, out, err = self.invoke("--client", "claude", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn(
            self.command(
                "claude", "plugin", "marketplace", "add", "infiquetra/infiquetra-agent-plugins"
            ),
            out,
        )
        self.assertNotIn(str(self.catalog.resolve()), out)
        self.assertIn(self.command("claude", "plugin", "install", "unifi@infiquetra-agent-plugins"), out)
        self.assertIn(self.command("claude", "plugin", "install", "voice@infiquetra-agent-plugins"), out)
        self.assertIn("fleet-core is not listed in .claude-plugin/marketplace.json", out)
        self.assertEqual(self.logged(), "")
        self.assertFalse((self.home / ".claude").exists())

    def test_default_is_dry_run(self) -> None:
        code, out, err = self.invoke("--client", "claude")
        self.assertEqual(code, 0, err)
        self.assertIn("plugin marketplace add", out)
        self.assertEqual(self.logged(), "")

    def test_existing_directory_registration_is_not_duplicated(self) -> None:
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-agent-plugins": {
                    "source": {"source": "directory", "path": str(self.catalog.resolve())}
                }
            },
        )
        code, out, err = self.invoke("--client", "claude", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertNotIn("marketplace add", out)
        self.assertIn(f"already registered from {self.catalog.resolve()}", out)
        self.assertIn(self.command("claude", "plugin", "install", "voice@infiquetra-agent-plugins"), out)

    def test_a_different_registration_is_not_retargeted(self) -> None:
        other = self.base / "other-checkout"
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-agent-plugins": {
                    "source": {"source": "directory", "path": str(other)}
                }
            },
        )
        code, out, err = self.invoke("--client", "claude", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertNotIn("marketplace add", out)
        self.assertIn("not retargeting", out)
        self.assertIn(str(other), out)

    def _register_claude(self, source: dict) -> None:
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {"infiquetra-agent-plugins": {"source": source}},
        )

    def _install_claude_voice(self) -> None:
        write_json(
            self.home / ".claude/plugins/installed_plugins.json",
            {"version": 2, "plugins": {"voice@infiquetra-agent-plugins": [{"scope": "user"}]}},
        )
        write_json(
            self.home / ".claude/settings.json",
            {"enabledPlugins": {"voice@infiquetra-agent-plugins": True}},
        )

    def test_a_github_registration_of_this_repository_is_not_added_again(self) -> None:
        self._register_claude({"source": "github", "repo": "infiquetra/infiquetra-agent-plugins"})
        code, out, err = self.invoke("--client", "claude", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertNotIn("marketplace add", out)
        self.assertIn("already registered from infiquetra/infiquetra-agent-plugins", out)
        self.assertNotIn("not retargeting", out)

    def test_check_counts_a_github_registration_of_this_repository_as_catalog(self) -> None:
        self._register_claude({"source": "github", "repo": "Infiquetra/Infiquetra-Agent-Plugins"})
        self._install_claude_voice()
        code, out, err = self.invoke("--client", "claude", "--package", "voice", "--check")
        self.assertEqual(code, 0, err)
        self.assertIn("claude voice installed-from-catalog", out)

    def test_check_counts_a_directory_registration_of_this_checkout_as_catalog(self) -> None:
        self._register_claude({"source": "directory", "path": str(self.catalog.resolve())})
        self._install_claude_voice()
        code, out, err = self.invoke("--client", "claude", "--package", "voice", "--check")
        self.assertEqual(code, 0, err)
        self.assertIn("claude voice installed-from-catalog", out)

    def test_check_counts_this_repository_url_forms_as_catalog(self) -> None:
        for source in (
            {"source": "git", "url": "https://github.com/infiquetra/infiquetra-agent-plugins"},
            {"source": "git", "url": "https://github.com/infiquetra/infiquetra-agent-plugins.git"},
            {"source": "git", "url": "git@github.com:infiquetra/infiquetra-agent-plugins.git"},
            {"source": "url", "url": "https://github.com/infiquetra/infiquetra-agent-plugins.git"},
        ):
            with self.subTest(source=source):
                self._register_claude(source)
                self._install_claude_voice()
                code, out, err = self.invoke("--client", "claude", "--package", "voice", "--check")
                self.assertEqual(code, 0, err)
                self.assertIn("claude voice installed-from-catalog", out)

    def test_check_names_a_registration_that_is_not_this_catalog(self) -> None:
        other = self.base / "other-checkout"
        for source, shown in (
            ({"source": "directory", "path": str(other)}, str(other)),
            (
                {"source": "github", "repo": "infiquetra/infiquetra-codex-plugins"},
                "infiquetra/infiquetra-codex-plugins",
            ),
        ):
            with self.subTest(source=source):
                self._register_claude(source)
                self._install_claude_voice()
                code, out, err = self.invoke("--client", "claude", "--package", "voice", "--check")
                self.assertEqual(code, 0, err)
                self.assertIn(f"claude voice installed-from-elsewhere ({shown})", out)

    def test_execute_invokes_the_stub_and_does_not_edit_the_marketplace_file(self) -> None:
        code, _out, err = self.invoke("--client", "claude", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        log = self.logged()
        self.assertIn("plugin marketplace add", log)
        self.assertIn("plugin install voice@infiquetra-agent-plugins", log)
        self.assertFalse((self.home / ".claude").exists())

    def test_execute_is_idempotent_when_already_installed_from_this_catalog(self) -> None:
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-agent-plugins": {
                    "source": {"source": "directory", "path": str(self.catalog.resolve())}
                }
            },
        )
        write_json(
            self.home / ".claude/plugins/installed_plugins.json",
            {"version": 2, "plugins": {"voice@infiquetra-agent-plugins": [{"scope": "user"}]}},
        )
        write_json(
            self.home / ".claude/settings.json",
            {"enabledPlugins": {"voice@infiquetra-agent-plugins": True}},
        )
        code, out, err = self.invoke("--client", "claude", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("voice already installed from this catalog", out)
        self.assertNotIn("plugin install", self.logged())

    def test_execute_skips_a_legacy_installed_package_without_the_uninstall_flag(self) -> None:
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-agent-plugins": {
                    "source": {"source": "directory", "path": str(self.catalog.resolve())}
                },
                "infiquetra-plugins": {"source": {"source": "git", "url": LEGACY_URL}},
            },
        )
        write_json(
            self.home / ".claude/plugins/installed_plugins.json",
            {"version": 2, "plugins": {"voice@infiquetra-plugins": [{"scope": "user"}]}},
        )
        code, out, err = self.invoke("--client", "claude", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("voice already installed from voice@infiquetra-plugins; not replacing", out)
        self.assertIn("--uninstall-legacy --execute", out)
        self.assertNotIn("plugin install", self.logged())

    def test_check_classifies_catalog_elsewhere_and_absent(self) -> None:
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-agent-plugins": {
                    "source": {"source": "directory", "path": str(self.catalog.resolve())}
                },
                "infiquetra-plugins": {
                    "source": {"source": "git", "url": LEGACY_URL}
                },
            },
        )
        write_json(
            self.home / ".claude/plugins/installed_plugins.json",
            {
                "version": 2,
                "plugins": {
                    "voice@infiquetra-agent-plugins": [{"scope": "user"}],
                    "unifi@infiquetra-plugins": [{"scope": "user", "installPath": "/cache/unifi"}],
                },
            },
        )
        write_json(
            self.home / ".claude/settings.json",
            {"enabledPlugins": {"voice@infiquetra-agent-plugins": True, "unifi@infiquetra-plugins": True}},
        )
        code, out, err = self.invoke("--client", "claude", "--check")
        self.assertEqual(err, "")
        self.assertIn("claude voice installed-from-catalog", out)
        self.assertIn("claude unifi installed-from-elsewhere (unifi@infiquetra-plugins)", out)
        self.assertIn("claude fleet-core not-applicable (library)", out)
        self.assertEqual(code, 0)

    def test_disabled_catalog_install_is_not_counted_as_catalog(self) -> None:
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-agent-plugins": {
                    "source": {"source": "directory", "path": str(self.catalog.resolve())}
                }
            },
        )
        write_json(
            self.home / ".claude/plugins/installed_plugins.json",
            {"version": 2, "plugins": {"voice@infiquetra-agent-plugins": [{"scope": "user"}]}},
        )
        write_json(self.home / ".claude/settings.json", {"enabledPlugins": {"voice@infiquetra-agent-plugins": False}})
        code, out, err = self.invoke("--client", "claude", "--package", "voice", "--check")
        self.assertEqual(code, 0, err)
        self.assertIn("installed-from-elsewhere (voice@infiquetra-agent-plugins disabled)", out)

    def test_uninstall_removes_only_the_legacy_git_marketplace(self) -> None:
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-plugins": {"source": {"source": "git", "url": LEGACY_URL}},
                "infiquetra-agent-plugins": {
                    "source": {"source": "directory", "path": str(self.catalog.resolve())}
                },
            },
        )
        write_json(
            self.home / ".claude/plugins/installed_plugins.json",
            {
                "version": 2,
                "plugins": {
                    "unifi@infiquetra-plugins": [{"scope": "user"}],
                    "voice@infiquetra-agent-plugins": [{"scope": "user"}],
                },
            },
        )
        before = (self.home / ".claude/plugins/known_marketplaces.json").read_text(encoding="utf-8")
        code, out, err = self.invoke("--client", "claude", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn(self.command("claude", "plugin", "uninstall", "unifi@infiquetra-plugins"), out)
        self.assertIn(self.command("claude", "plugin", "marketplace", "remove", "infiquetra-plugins"), out)
        self.assertNotIn("voice@infiquetra-agent-plugins", out)
        self.assertEqual(
            (self.home / ".claude/plugins/known_marketplaces.json").read_text(encoding="utf-8"),
            before,
        )

    def test_uninstall_refuses_the_name_when_the_url_is_not_legacy(self) -> None:
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-plugins": {
                    "source": {
                        "source": "github",
                        "repo": "infiquetra/infiquetra-antigravity-plugins",
                    }
                }
            },
        )
        code, out, err = self.invoke("--client", "claude", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("dedicated repository", out)
        self.assertEqual(self.logged(), "")


class CodexTest(InstallFixture):
    def test_codex_hook_install_check_update_and_prune_preserve_user_trust(self) -> None:
        self.catalog = self.catalog.rename(self.base / "catalog with spaces")
        plugin = self.catalog / "plugins" / "voice"
        script = plugin / "scripts/hooks/example.py"
        script.parent.mkdir(parents=True)
        script.write_text("print('example')\n")
        template = plugin / "com.infiquetra.codex/hooks/hooks.json"
        hook = {"type": "command", "command": 'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/hooks/example.py"',
                "timeout": 5}
        group = {"matcher": "Bash", "hooks": [hook]}
        write_json(template, {"hooks": {"PreToolUse": [group]}})
        self._write_config("[marketplaces.infiquetra-agent-plugins]",
                           f'source = "{self.catalog}"', '[plugins."voice@infiquetra-agent-plugins"]',
                           "enabled = true", '[hooks.state."example:PreToolUse:0:0"]',
                           'trusted_hash = "inert-example"')
        config = self.home / ".codex/config.toml"
        before_config = config.read_bytes()
        hooks_file = self.home / ".codex/hooks.json"
        user = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user"}]}
        document = {"hooks": {"PreToolUse": [user], "PostToolUse": [user]}, "extra": "keep"}
        write_json(hooks_file, document)
        args = ("--client", "codex", "--package", "voice")
        self.assertEqual(self.invoke(*args, "--check")[0], 1)
        code, output, error = self.invoke(*args, "--dry-run")
        self.assertEqual(code, 0, error)
        self.assertIn("approve", output)
        self.assertEqual(json.loads(hooks_file.read_text()), document)
        code, output, error = self.invoke(*args, "--execute")
        self.assertEqual(code, 0, error)
        self.assertIn("approve", output)
        installed = json.loads(hooks_file.read_text())
        groups = installed["hooks"]["PreToolUse"]
        self.assertEqual(groups[0], user)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[1]["hooks"][0]["command"], f'python3 "{script.resolve()}"')
        groups.append(user)
        write_json(hooks_file, installed)
        previous = hooks_file.read_bytes()
        self.assertEqual(self.invoke(*args, "--check")[0], 0)
        code, output, error = self.invoke(*args, "--execute")
        self.assertEqual(code, 0, error)
        self.assertNotIn("approve", output)
        self.assertEqual(hooks_file.read_bytes(), previous)

        hook["timeout"] = 3
        hook["command"] = hook["command"].replace("python3", "exec python3 -S")
        group["matcher"] = "Bash|exec_command"
        write_json(template, {"hooks": {"PreToolUse": [group]}})
        self.assertEqual(self.invoke(*args, "--check")[0], 1)
        code, output, error = self.invoke(*args, "--execute")
        self.assertEqual(code, 0, error)
        self.assertIn("approve", output)
        installed = json.loads(hooks_file.read_text())
        groups = installed["hooks"]["PreToolUse"]
        self.assertEqual([groups[0], groups[2]], [user, user])
        self.assertEqual(groups[1]["matcher"], group["matcher"])
        self.assertEqual(groups[1]["hooks"][0]["timeout"], 3)
        self.assertEqual(groups[1]["hooks"][0]["command"], f'exec python3 -S "{script.resolve()}"')
        self.assertEqual(self.invoke(*args, "--check")[0], 0)

        retired = self.catalog / "plugins/saga/scripts/hooks/example.py"
        groups[1]["hooks"][0]["command"] = f'python3 "{retired}"'
        write_json(hooks_file, installed)
        code, output, error = self.invoke("--client", "codex", "--prune-retired", "--execute")
        self.assertEqual(code, 0, error)
        self.assertIn("approve", output)
        result = json.loads(hooks_file.read_text())
        self.assertEqual(result["hooks"]["PreToolUse"][1]["hooks"], [])
        self.assertEqual(result["hooks"]["PreToolUse"][2], user)
        self.assertEqual(result["hooks"]["PostToolUse"], [user])
        self.assertEqual(result["extra"], "keep")
        self.assertEqual(config.read_bytes(), before_config)

    def _write_config(self, *tables: str) -> None:
        config = self.home / ".codex" / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_text("\n".join(tables) + "\n", encoding="utf-8")

    def test_dry_run_adds_the_marketplace_and_the_listed_plugins(self) -> None:
        code, out, err = self.invoke("--client", "codex", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn(
            self.command("codex", "plugin", "marketplace", "add", str(self.catalog.resolve())),
            out,
        )
        self.assertIn(self.command("codex", "plugin", "add", "voice@infiquetra-agent-plugins"), out)
        self.assertIn(self.command("codex", "plugin", "add", "unifi@infiquetra-agent-plugins"), out)
        self.assertIn("fleet-core is not listed in .agents/plugins/marketplace.json", out)
        self.assertNotIn("codex unsupported:", out)
        self.assertEqual(self.logged(), "")

    def test_a_missing_marketplace_file_is_an_error(self) -> None:
        (self.catalog / ".agents" / "plugins" / "marketplace.json").unlink()
        code, _out, err = self.invoke("--client", "codex", "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("marketplace.json", err)
        self.assertIn("sync_codex_packaging.py", err)

    def test_an_existing_registration_of_this_checkout_is_not_added_again(self) -> None:
        catalog = str(self.catalog.resolve())
        self._write_config(
            "[marketplaces.infiquetra-agent-plugins]",
            'source_type = "local"',
            f'source = "{catalog}"',
            "",
            '[plugins."voice@infiquetra-agent-plugins"]',
            "enabled = true",
            "",
            '[plugins."unifi@infiquetra-agent-plugins"]',
            "enabled = true",
            "",
        )
        code, out, err = self.invoke("--client", "codex", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn(f"marketplace infiquetra-agent-plugins already registered at {catalog}", out)
        self.assertIn("voice@infiquetra-agent-plugins already enabled", out)
        self.assertIn("unifi@infiquetra-agent-plugins already enabled", out)
        self.assertNotIn("marketplace add", out)
        self.assertNotIn("plugin add", out)

    def test_a_registration_elsewhere_is_not_retargeted_and_installs_nothing(self) -> None:
        self._write_config(
            "[marketplaces.infiquetra-agent-plugins]",
            'source_type = "local"',
            'source = "/tmp/some-other-checkout"',
            "",
        )
        code, out, err = self.invoke("--client", "codex", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("not retargeting", out)
        self.assertIn("points at /tmp/some-other-checkout", out)
        self.assertNotIn("marketplace add", out)
        self.assertNotIn("plugin add", out)

    def test_check_reads_an_enabled_plugin_whose_marketplace_is_this_checkout(self) -> None:
        catalog = str(self.catalog.resolve())
        self._write_config(
            "[marketplaces.infiquetra-agent-plugins]",
            'source_type = "local"',
            f'source = "{catalog}"',
            "",
            '[plugins."voice@infiquetra-agent-plugins"]',
            "enabled = true",
            "",
        )
        code, out, err = self.invoke("--client", "codex", "--check")
        self.assertEqual(err, "")
        self.assertEqual(code, 1)
        self.assertIn("codex voice installed-from-catalog", out)
        self.assertIn("codex unifi absent", out)
        self.assertIn("codex fleet-core not-applicable (library)", out)

    def test_check_treats_a_symlink_to_this_checkout_as_the_catalog(self) -> None:
        link = self.base / "catalog-link"
        link.symlink_to(self.catalog, target_is_directory=True)
        self._write_config(
            "[marketplaces.infiquetra-agent-plugins]",
            'source_type = "local"',
            f'source = "{link}"',
            "",
            '[plugins."voice@infiquetra-agent-plugins"]',
            "enabled = true",
            "",
        )
        code, out, err = self.invoke("--client", "codex", "--check")
        self.assertEqual(err, "")
        self.assertEqual(code, 1)
        self.assertIn("codex voice installed-from-catalog", out)

    def test_check_reports_a_disabled_plugin_as_elsewhere(self) -> None:
        catalog = str(self.catalog.resolve())
        self._write_config(
            "[marketplaces.infiquetra-agent-plugins]",
            'source_type = "local"',
            f'source = "{catalog}"',
            "",
            '[plugins."voice@infiquetra-agent-plugins"]',
            "enabled = false",
            "",
        )
        code, out, err = self.invoke("--client", "codex", "--check")
        self.assertEqual(code, 1, err)
        self.assertIn(
            "codex voice installed-from-elsewhere (voice@infiquetra-agent-plugins disabled)",
            out,
        )

    def test_check_reports_the_dedicated_marketplace_as_elsewhere(self) -> None:
        self._write_config(
            "[marketplaces.infiquetra-codex-plugins]",
            'source_type = "git"',
            f'source = "{DEDICATED_CODEX}"',
            "",
            '[plugins."voice@infiquetra-codex-plugins"]',
            "enabled = true",
            "",
        )
        code, out, err = self.invoke("--client", "codex", "--check")
        self.assertEqual(code, 1, err)
        self.assertIn(f"codex voice installed-from-elsewhere ({DEDICATED_CODEX})", out)
        self.assertIn("codex unifi absent", out)

    def test_uninstall_removes_a_legacy_marketplace_and_keeps_the_dedicated_one(self) -> None:
        config = self.home / ".codex" / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_text(
            "\n".join(
                [
                    "[marketplaces.infiquetra-codex-plugins]",
                    'source_type = "git"',
                    f'source = "{DEDICATED_CODEX}"',
                    "",
                    "[marketplaces.old-claude]",
                    'source_type = "git"',
                    f'source = "{LEGACY_URL}"',
                    "",
                ]
            ),
            encoding="utf-8",
        )
        before = config.read_text(encoding="utf-8")
        code, out, err = self.invoke("--client", "codex", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("dedicated repository", out)
        self.assertIn(self.command("codex", "plugin", "marketplace", "remove", "old-claude"), out)
        self.assertNotIn("remove infiquetra-codex-plugins", out)
        self.assertEqual(config.read_text(encoding="utf-8"), before)


class CursorTest(InstallFixture):
    def test_dry_run_adds_the_git_url(self) -> None:
        code, out, err = self.invoke("--client", "cursor", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn(
            self.command(
                "cursor",
                "plugin",
                "marketplace",
                "add",
                installer.CATALOG_GIT_URL,
            ),
            out,
        )
        self.assertIn("cursor-agent", out)

    def test_check_reads_the_cache_for_this_repo_and_the_old_one(self) -> None:
        write_json(
            self.home
            / ".cursor/plugins/marketplaces/github.com/infiquetra/infiquetra-agent-plugins/abc/.claude-plugin/marketplace.json",
            {"plugins": [{"name": "voice"}]},
        )
        write_json(
            self.home
            / ".cursor/plugins/marketplaces/github.com/infiquetra/infiquetra-claude-plugins/def/.claude-plugin/marketplace.json",
            {"plugins": [{"name": "unifi"}, {"name": "voice"}]},
        )
        code, out, err = self.invoke("--client", "cursor", "--check")
        self.assertEqual(err, "")
        self.assertIn("cursor voice installed-from-catalog", out)
        self.assertIn(
            f"cursor unifi installed-from-elsewhere ({installer.LEGACY_GIT_URL})",
            out,
        )
        self.assertIn("cursor fleet-core not-applicable (library)", out)
        self.assertEqual(code, 0)

    def test_cached_catalog_is_not_added_again(self) -> None:
        write_json(
            self.home
            / ".cursor/plugins/marketplaces/github.com/infiquetra/infiquetra-agent-plugins/abc/.claude-plugin/marketplace.json",
            {"plugins": [{"name": "voice"}]},
        )
        code, out, err = self.invoke("--client", "cursor", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("already has a manifest", out)
        self.assertNotIn("marketplace add", out)

    def test_uninstall_removes_the_legacy_url_only(self) -> None:
        write_json(
            self.home
            / ".cursor/plugins/marketplaces/github.com/infiquetra/infiquetra-claude-plugins/def/.claude-plugin/marketplace.json",
            {"plugins": [{"name": "unifi"}]},
        )
        code, out, err = self.invoke("--client", "cursor", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn(
            self.command("cursor", "plugin", "marketplace", "remove", installer.LEGACY_GIT_URL),
            out,
        )
        self.assertNotIn(installer.CATALOG_GIT_URL, self.logged())


class GrokTest(InstallFixture):
    def test_install_passes_trust(self) -> None:
        code, out, err = self.invoke("--client", "grok", "--package", "voice", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn(
            self.command("grok", "plugin", "install", str((self.catalog / "plugins" / "voice").resolve()), "--trust"),
            out,
        )

    def test_execute_is_idempotent_when_already_installed_from_this_catalog(self) -> None:
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "version": 1,
                "repos": {
                    "voice-local": {
                        "kind": {"type": "Local", "source_path": str((self.catalog / "plugins" / "voice").resolve())},
                        "plugins": {"voice": {"version": "0.0.1"}},
                    },
                },
            },
        )
        code, out, err = self.invoke("--client", "grok", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("voice already installed from this catalog", out)
        self.assertEqual(self.logged(), "")

    def test_execute_skips_a_legacy_installed_package_without_the_uninstall_flag(self) -> None:
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "version": 1,
                "repos": {
                    "unifi-old": {
                        "marketplace": {"source_url_or_path": LEGACY_URL},
                        "plugins": {"voice": {"version": "1"}},
                    },
                },
            },
        )
        code, out, err = self.invoke("--client", "grok", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn(f"voice already installed from {LEGACY_URL}; not replacing", out)
        self.assertIn("--uninstall-legacy --execute", out)
        self.assertEqual(self.logged(), "")

    def test_check_reads_the_registry_source(self) -> None:
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "version": 1,
                "repos": {
                    "voice-local": {
                        "kind": {"type": "Local", "source_path": str((self.catalog / "plugins" / "voice").resolve())},
                        "plugins": {"voice": {"version": "0.0.1"}},
                    },
                    "unifi-old": {
                        "marketplace": {"source_url_or_path": LEGACY_URL},
                        "plugins": {"unifi": {"version": "2.0.6"}},
                    },
                },
            },
        )
        code, out, err = self.invoke("--client", "grok", "--check")
        self.assertEqual(err, "")
        self.assertIn("grok voice installed-from-catalog", out)
        self.assertIn(f"grok unifi installed-from-elsewhere ({LEGACY_URL})", out)
        self.assertIn("grok fleet-core not-applicable (library)", out)
        self.assertEqual(code, 0)

    def test_uninstall_removes_legacy_plugins_and_skips_a_dedicated_source(self) -> None:
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "version": 1,
                "repos": {
                    "saga-1": {
                        "marketplace": {"source_url_or_path": LEGACY_URL},
                        "plugins": {"unifi": {"version": "1"}},
                    },
                    "codex-1": {
                        "marketplace": {"source_url_or_path": DEDICATED_CODEX},
                        "plugins": {"voice": {"version": "1"}},
                    },
                },
            },
        )
        code, out, err = self.invoke("--client", "grok", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn(self.command("grok", "plugin", "uninstall", "unifi", "--confirm"), out)
        self.assertNotIn("uninstall voice", out)
        self.assertIn("dedicated repository", out)

    def test_uninstall_removes_a_marketplace_backed_legacy_entry_by_marketplace(self) -> None:
        # The real registry records a marketplace name for a legacy install
        # (`source_display_name`), and a same-named catalog install shares no
        # part of that marketplace-cache entry. Removing by marketplace name
        # must not touch the catalog entry, and must run only once even
        # though two plugins share the marketplace.
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "version": 1,
                "repos": {
                    "unifi-old": {
                        "kind": {
                            "type": "Local",
                            "source_path": str(self.home / ".grok/marketplace-cache/abc/plugins/unifi"),
                        },
                        "marketplace": {
                            "source_url_or_path": LEGACY_URL,
                            "source_display_name": "infiquetra-plugins",
                        },
                        "plugins": {"unifi": {"version": "1"}},
                    },
                    "voice-old": {
                        "kind": {
                            "type": "Local",
                            "source_path": str(self.home / ".grok/marketplace-cache/abc/plugins/voice"),
                        },
                        "marketplace": {
                            "source_url_or_path": LEGACY_URL,
                            "source_display_name": "infiquetra-plugins",
                        },
                        "plugins": {"voice": {"version": "1"}},
                    },
                    "unifi-catalog": {
                        "kind": {
                            "type": "Local",
                            "source_path": str((self.catalog / "plugins/unifi").resolve()),
                        },
                        "plugins": {"unifi": {"version": "2"}},
                    },
                },
            },
        )
        code, out, err = self.invoke("--client", "grok", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertEqual(
            out.count(self.command("grok", "plugin", "marketplace", "remove", "infiquetra-plugins")),
            1,
        )
        self.assertNotIn("uninstall unifi", out)
        self.assertNotIn("uninstall voice", out)

    def test_uninstall_removes_a_plain_legacy_entry_with_no_catalog_twin(self) -> None:
        legacy_root = self.base / "infiquetra-claude-plugins" / "plugins" / "voice"
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "version": 1,
                "repos": {
                    "voice-old": {
                        "kind": {"type": "Local", "source_path": str(legacy_root)},
                        "plugins": {"voice": {"version": "1"}},
                    },
                },
            },
        )
        code, out, err = self.invoke("--client", "grok", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn(self.command("grok", "plugin", "uninstall", "voice", "--confirm"), out)

    def test_uninstall_skips_a_plain_legacy_entry_ambiguous_with_a_catalog_entry(self) -> None:
        legacy_root = self.base / "infiquetra-claude-plugins" / "plugins" / "voice"
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "version": 1,
                "repos": {
                    "voice-old": {
                        "kind": {"type": "Local", "source_path": str(legacy_root)},
                        "plugins": {"voice": {"version": "1"}},
                    },
                    "voice-catalog": {
                        "kind": {
                            "type": "Local",
                            "source_path": str((self.catalog / "plugins/voice").resolve()),
                        },
                        "plugins": {"voice": {"version": "2"}},
                    },
                },
            },
        )
        code, out, err = self.invoke("--client", "grok", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertNotIn("uninstall voice", out)
        self.assertIn("ambiguous", out)
        self.assertEqual(self.logged(), "")


class OpenCodeTest(InstallFixture):
    def test_dry_run_prints_symlinks_and_writes_nothing(self) -> None:
        code, out, err = self.invoke("--client", "opencode", "--package", "voice", "--dry-run")
        self.assertEqual(code, 0, err)
        link = self.home / ".config/opencode/skills/voice"
        target = (self.catalog / "plugins/voice/skills/voice").resolve()
        self.assertIn(f"opencode: symlink: {link} -> {target}", out)
        self.assertIn("opencode: write:", out)
        self.assertFalse(link.exists())
        self.assertFalse((self.home / ".config/opencode/.infiquetra-plugins.json").exists())

    def test_execute_links_and_preserves_a_dedicated_repo_entry(self) -> None:
        dedicated = self.base / "infiquetra-opencode-plugins" / "plugins" / "saga" / "skills" / "brainstorm"
        dedicated.mkdir(parents=True)
        (dedicated / "SKILL.md").write_text("other", encoding="utf-8")
        link = self.home / ".config/opencode/skills/brainstorm"
        link.parent.mkdir(parents=True)
        link.symlink_to(dedicated)
        write_json(
            self.home / ".config/opencode/.infiquetra-plugins.json",
            {
                "schema": installer.OPENCODE_SCHEMA,
                "links": [{"target": str(dedicated), "link": str(link)}],
            },
        )
        code, _out, err = self.invoke("--client", "opencode", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        voice = self.home / ".config/opencode/skills/voice"
        self.assertTrue(voice.is_symlink())
        self.assertEqual(voice.resolve(), (self.catalog / "plugins/voice/skills/voice").resolve())
        self.assertEqual(link.resolve(), dedicated.resolve())
        document = json.loads(
            (self.home / ".config/opencode/.infiquetra-plugins.json").read_text(encoding="utf-8")
        )
        links = {(item["link"], item["target"]) for item in document["links"]}
        self.assertIn((str(link), str(dedicated)), links)
        self.assertIn((str(voice), str(voice.resolve())), links)

    def test_does_not_retarget_an_existing_skill_link(self) -> None:
        other = self.base / "elsewhere" / "voice"
        other.mkdir(parents=True)
        dest = self.home / ".config/opencode/skills/voice"
        dest.parent.mkdir(parents=True)
        dest.symlink_to(other)
        code, out, err = self.invoke("--client", "opencode", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("already points at", out)
        self.assertEqual(dest.resolve(), other.resolve())
        self.assertFalse((self.home / ".config/opencode/.infiquetra-plugins.json").exists())

    def test_check_reads_the_symlink_target(self) -> None:
        dest = self.home / ".config/opencode/skills/voice"
        dest.parent.mkdir(parents=True)
        dest.symlink_to((self.catalog / "plugins/voice/skills/voice").resolve())
        code, out, err = self.invoke("--client", "opencode", "--package", "voice", "--check")
        self.assertEqual(code, 0, err)
        self.assertIn("opencode voice installed-from-catalog", out)

    def test_uninstall_refuses_an_unsourced_copy_and_unlinks_a_legacy_manifest_entry(self) -> None:
        skills = self.home / ".config/opencode/skills"
        skills.mkdir(parents=True)
        unsourced = skills / "voice"
        unsourced.mkdir()
        (unsourced / "keep").write_text("keep", encoding="utf-8")
        legacy_target = self.base / "infiquetra-claude-plugins" / "plugins" / "unifi" / "skills" / "unifi-network"
        legacy_target.mkdir(parents=True)
        (legacy_target / "SKILL.md").write_text("upstream", encoding="utf-8")
        legacy_link = skills / "unifi-network"
        legacy_link.symlink_to(legacy_target)
        catalog_skill = (self.catalog / "plugins/unifi/skills/unifi-protect").resolve()
        (catalog_skill / "keep").write_text("catalog", encoding="utf-8")
        protect = skills / "unifi-protect"
        protect.symlink_to(catalog_skill)
        write_json(
            self.home / ".config/opencode/.infiquetra-plugins.json",
            {
                "schema": installer.OPENCODE_SCHEMA,
                "links": [
                    {"target": str(legacy_target), "link": str(legacy_link)},
                    {"target": str(catalog_skill), "link": str(protect)},
                ],
            },
        )
        code, out, err = self.invoke("--client", "opencode", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("no manifest entry", out)
        self.assertTrue((unsourced / "keep").is_file())
        self.assertFalse(legacy_link.exists())
        self.assertTrue((legacy_target / "SKILL.md").is_file())
        self.assertTrue(protect.is_symlink())
        self.assertTrue((catalog_skill / "keep").is_file())
        document = json.loads(
            (self.home / ".config/opencode/.infiquetra-plugins.json").read_text(encoding="utf-8")
        )
        self.assertEqual([item["link"] for item in document["links"]], [str(protect)])


class GeminiMuseHermesTest(InstallFixture):
    def test_hermes_symlinks_because_its_installer_rejects_a_local_path(self) -> None:
        code, out, err = self.invoke("--client", "hermes", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        dest = self.home / ".hermes/skills/voice"
        self.assertTrue(dest.is_symlink())
        self.assertEqual(dest.resolve(), (self.catalog / "plugins/voice/skills/voice").resolve())
        self.assertNotIn("hermes skills install", self.logged())
        self.assertIn("fleet-core has no skill units", self.invoke("--client", "hermes", "--package", "fleet-core")[1])

    def test_hermes_uninstall_refuses_an_unsourced_copy(self) -> None:
        dest = self.home / ".hermes/skills/voice"
        dest.mkdir(parents=True)
        (dest / "keep").write_text("keep", encoding="utf-8")
        code, out, err = self.invoke("--client", "hermes", "--package", "voice", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("no manifest entry", out)
        self.assertEqual((dest / "keep").read_text(encoding="utf-8"), "keep")

    def test_hermes_uninstall_unlinks_a_legacy_manifest_entry_without_deleting_its_target(self) -> None:
        catalog_skill = (self.catalog / "plugins/voice/skills/voice").resolve()
        (catalog_skill / "keep").write_text("catalog", encoding="utf-8")
        dest = self.home / ".hermes/skills/voice"
        dest.parent.mkdir(parents=True)
        dest.symlink_to(catalog_skill)
        legacy = self.base / "infiquetra-claude-plugins" / "plugins" / "voice" / "skills" / "voice"
        write_json(
            self.home / ".hermes/.infiquetra-skills.json",
            {
                "schema": installer.HERMES_SCHEMA,
                "links": [{"target": str(legacy), "link": str(dest)}],
            },
        )
        code, _out, err = self.invoke("--client", "hermes", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertFalse(dest.exists())
        self.assertEqual((catalog_skill / "keep").read_text(encoding="utf-8"), "catalog")



class AgyTest(InstallFixture):
    def test_execute_installs_the_package_directory_and_records_the_source(self) -> None:
        code, out, err = self.invoke("--client", "agy", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        root = str((self.catalog / "plugins/voice").resolve())
        self.assertIn(self.command("agy", "plugin", "install", root), out)
        document = json.loads(
            (self.home / ".gemini/config/plugins/.infiquetra-install.json").read_text(encoding="utf-8")
        )
        self.assertEqual(document["packages"]["voice"]["source"], root)

    def test_execute_is_idempotent_when_already_installed_from_this_catalog(self) -> None:
        root = str((self.catalog / "plugins/voice").resolve())
        (self.home / ".gemini/config/plugins/voice").mkdir(parents=True)
        write_json(
            self.home / ".gemini/config/plugins/.infiquetra-install.json",
            {"schema": installer.AGY_SCHEMA, "packages": {"voice": {"source": root}}},
        )
        code, out, err = self.invoke("--client", "agy", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("voice already installed from this catalog", out)
        self.assertEqual(self.logged(), "")

    def test_install_does_not_replace_an_unsourced_directory(self) -> None:
        plugins = self.home / ".gemini/config/plugins"
        (plugins / "voice").mkdir(parents=True)
        (plugins / "voice" / "keep").write_text("keep", encoding="utf-8")
        code, out, err = self.invoke("--client", "agy", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("no source manifest", out)
        self.assertEqual((plugins / "voice" / "keep").read_text(encoding="utf-8"), "keep")
        self.assertEqual(self.logged(), "")
        self.assertFalse((plugins / ".infiquetra-install.json").exists())

    def test_check_requires_the_installed_directory_and_the_source_manifest(self) -> None:
        root = str((self.catalog / "plugins/voice").resolve())
        (self.home / ".gemini/config/plugins/voice").mkdir(parents=True)
        write_json(
            self.home / ".gemini/config/plugins/.infiquetra-install.json",
            {"schema": installer.AGY_SCHEMA, "packages": {"voice": {"source": root}}},
        )
        (self.home / ".gemini/config/plugins/unifi").mkdir()
        code, out, err = self.invoke("--client", "agy", "--check")
        self.assertEqual(err, "")
        self.assertIn("agy voice installed-from-catalog", out)
        self.assertIn("agy unifi installed-from-elsewhere (unsourced)", out)
        self.assertIn("agy fleet-core not-applicable (library)", out)
        self.assertEqual(code, 0)

    def test_uninstall_skips_the_antigravity_marketplace_and_refuses_an_unsourced_copy(self) -> None:
        plugins = self.home / ".gemini/config/plugins"
        write_json(
            plugins / "known_marketplaces.json",
            {
                "infiquetra-plugins": {
                    "source": "github",
                    "repo": "infiquetra/infiquetra-antigravity-plugins",
                }
            },
        )
        (plugins / "voice").mkdir(parents=True)
        (plugins / "voice" / "keep").write_text("keep", encoding="utf-8")
        code, out, err = self.invoke("--client", "agy", "--package", "voice", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("infiquetra-antigravity-plugins", out)
        self.assertIn("no source manifest", out)
        self.assertEqual((plugins / "voice" / "keep").read_text(encoding="utf-8"), "keep")
        self.assertEqual(self.logged(), "")

    def test_uninstall_removes_a_package_whose_manifest_records_the_old_url(self) -> None:
        plugins = self.home / ".gemini/config/plugins"
        write_json(
            plugins / ".infiquetra-install.json",
            {
                "schema": installer.AGY_SCHEMA,
                "packages": {"voice": {"source": LEGACY_URL}, "unifi": {"source": str(self.catalog)}},
            },
        )
        code, out, err = self.invoke("--client", "agy", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn(self.command("agy", "plugin", "uninstall", "voice"), out)
        self.assertNotIn("uninstall unifi", self.logged())
        document = json.loads((plugins / ".infiquetra-install.json").read_text(encoding="utf-8"))
        self.assertNotIn("voice", document["packages"])
        self.assertIn("unifi", document["packages"])


class AgyCompanyTest(InstallFixture):
    def company(self) -> Path:
        return self.base / "company"

    def test_company_dry_run_plans_into_company_gemini_only(self) -> None:
        company = self.company()
        code, out, err = self.invoke(
            "--client", "agy", "--package", "voice",
            "--agy-account", "company", "--agy-company-home", str(company), "--dry-run",
        )
        self.assertEqual(code, 0, err)
        self.assertIn(str(company / "gemini/config/plugins/.infiquetra-install.json"), out)
        self.assertIn(str(company / "gemini/skills/voice"), out)
        self.assertIn(str(company / "gemini/.infiquetra-skills.json"), out)
        self.assertNotIn(str(self.home / ".gemini"), out)
        self.assertEqual(self.logged(), "")
        self.assertFalse((self.home / ".gemini").exists())
        self.assertFalse(company.exists())

    def test_company_check_reads_company_manifest_only(self) -> None:
        company = self.company()
        root = str((self.catalog / "plugins/voice").resolve())
        (company / "gemini/config/plugins/voice").mkdir(parents=True)
        write_json(
            company / "gemini/config/plugins/.infiquetra-install.json",
            {"schema": installer.AGY_SCHEMA, "packages": {"voice": {"source": root}}},
        )
        code, out, err = self.invoke(
            "--client", "agy", "--package", "voice",
            "--agy-account", "company", "--agy-company-home", str(company), "--check",
        )
        self.assertEqual(code, 0, err)
        self.assertIn("agy voice installed-from-catalog", out)
        self.assertFalse((self.home / ".gemini").exists())

    def test_company_env_var_selects_company(self) -> None:
        company = self.company()
        with patch.dict(os.environ, {"AGY_COMPANY_HOME": str(company)}):
            code, out, err = self.invoke(
                "--client", "agy", "--package", "voice", "--agy-account", "company", "--dry-run"
            )
        self.assertEqual(code, 0, err)
        self.assertIn(str(company / "gemini"), out)

    def test_company_execute_is_refused_and_runs_nothing(self) -> None:
        code, _out, err = self.invoke(
            "--client", "agy", "--package", "voice",
            "--agy-account", "company", "--agy-company-home", str(self.company()), "--execute",
        )
        self.assertEqual(code, 2)
        self.assertIn("company Agy --execute is not supported", err)
        self.assertEqual(self.logged(), "")

    def test_company_missing_home_is_an_error(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGY_COMPANY_HOME", None)
            code, _out, err = self.invoke(
                "--client", "agy", "--agy-account", "company", "--dry-run"
            )
        self.assertEqual(code, 2)
        self.assertIn("requires --agy-company-home or AGY_COMPANY_HOME", err)

    def test_company_degenerate_and_symlinked_roots_fail_closed(self) -> None:
        real = self.company()
        (real / "gemini").mkdir(parents=True)
        link = self.base / "company-link"
        link.symlink_to(real, target_is_directory=True)
        personal_link = self.base / "company-personal"
        (personal_link / "gemini").mkdir(parents=True)
        (personal_link / "gemini").rmdir()
        (personal_link / "gemini").symlink_to(
            self.home / ".gemini", target_is_directory=True
        )
        ancestor_link = self.base / "ancestor-link"
        (self.home / ".gemini").mkdir(parents=True, exist_ok=True)
        ancestor_link.symlink_to(self.home / ".gemini", target_is_directory=True)
        for bad in (
            "~",
            str(self.home),
            str(self.home / ".gemini"),
            str(self.home / ".gemini/company"),
            str(link),
            str(personal_link),
            str(ancestor_link / "company"),
        ):
            code, _out, err = self.invoke(
                "--client", "agy", "--agy-account", "company",
                "--agy-company-home", bad, "--dry-run",
            )
            self.assertEqual(code, 2, bad)
            self.assertTrue(
                "must not be the real home" in err or "must not use a symlinked" in err,
                (bad, err),
            )
        self.assertEqual(self.logged(), "")

    def test_company_skill_plan_and_check_helpers(self) -> None:
        gemini_dir = installer.resolve_agy_company_gemini_dir(
            self.company(), home=self.home
        )
        self.assertEqual(gemini_dir, self.company() / "gemini")
        self.assertEqual(
            installer.agy_company_skill_destinations(gemini_dir),
            (gemini_dir / "skills", gemini_dir / ".infiquetra-skills.json", installer.GEMINI_SCHEMA),
        )
        packages = installer.select_packages(self.catalog, ["voice"])
        actions = installer.plan_agy_company_skills(packages, gemini_dir, self.home)
        self.assertIn(str(gemini_dir / "skills/voice"), [a.path for a in actions])
        dest = gemini_dir / "skills/voice"
        dest.parent.mkdir(parents=True)
        target = (self.catalog / "plugins/voice/skills/voice").resolve()
        dest.symlink_to(target, target_is_directory=True)
        write_json(
            gemini_dir / ".infiquetra-skills.json",
            {"schema": installer.GEMINI_SCHEMA, "links": [{"target": str(target), "link": str(dest)}]},
        )
        rows = installer.check_agy_company_skills(packages, gemini_dir, self.home, self.catalog)
        self.assertEqual(
            [installer.format_readback(r) for r in rows], ["agy voice installed-from-catalog"]
        )


class InvocationTest(InstallFixture):
    def test_binary_override_refuses_the_launcher_on_path(self) -> None:
        code, _out, err = self.invoke(
            "--client",
            "grok",
            "--binary",
            f"grok={self.bin / 'grok'}",
            "--dry-run",
        )
        self.assertEqual(code, 2)
        self.assertIn("same file", err)
        self.assertIn("recursively", err)

    def test_binary_override_uses_a_different_executable(self) -> None:
        real = write_executable(self.bin, "grok-real", "exit 0\n")
        code, out, err = self.invoke(
            "--client",
            "grok",
            "--package",
            "voice",
            "--binary",
            f"grok={real}",
            "--dry-run",
        )
        self.assertEqual(code, 0, err)
        self.assertIn(str(real), out)
        self.assertNotIn(str(self.bin / "grok") + " plugin", out)

    def test_package_filter_and_unknown_package(self) -> None:
        code, out, err = self.invoke("--client", "claude", "--package", "voice", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertNotIn("unifi@infiquetra-agent-plugins", out)
        self.assertIn("voice@infiquetra-agent-plugins", out)
        code, _out, err = self.invoke("--client", "claude", "--package", "missing")
        self.assertEqual(code, 2)
        self.assertIn("unknown package", err)

    def test_execute_and_dry_run_together_are_rejected(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            installer.main(["--catalog", str(self.catalog), "--client", "claude", "--execute", "--dry-run"])
        self.assertEqual(raised.exception.code, 2)

    def test_all_dry_run_mentions_every_client_and_changes_nothing(self) -> None:
        code, out, err = self.invoke("--client", "all", "--dry-run")
        self.assertEqual(code, 0, err)
        for client in installer.CLIENTS:
            self.assertIn(client, out)
        self.assertIn("plugin marketplace add", out)
        self.assertNotIn("codex unsupported:", out)
        self.assertEqual(self.logged(), "")
        self.assertFalse((self.home / ".qwen").exists())
        self.assertFalse((self.home / ".hermes").exists())

    def test_check_all_exits_nonzero_when_a_package_is_absent(self) -> None:
        code, out, err = self.invoke("--client", "all", "--check")
        self.assertEqual(err, "")
        self.assertEqual(code, 1)
        self.assertIn("claude voice absent", out)
        self.assertIn("codex voice absent", out)
        self.assertNotIn("codex unsupported:", out)

    def test_check_all_does_not_exit_nonzero_for_not_applicable_packages_alone(self) -> None:
        # Every package here is either installed from this catalog or not applicable
        # to the client reading it, so no package is genuinely absent.
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-agent-plugins": {
                    "source": {"source": "directory", "path": str(self.catalog.resolve())}
                }
            },
        )
        write_json(
            self.home / ".claude/plugins/installed_plugins.json",
            {
                "version": 2,
                "plugins": {
                    "unifi@infiquetra-agent-plugins": [{"scope": "user"}],
                    "voice@infiquetra-agent-plugins": [{"scope": "user"}],
                },
            },
        )
        write_json(
            self.home / ".claude/settings.json",
            {
                "enabledPlugins": {
                    "unifi@infiquetra-agent-plugins": True,
                    "voice@infiquetra-agent-plugins": True,
                }
            },
        )
        code, out, err = self.invoke("--client", "claude", "--check")
        self.assertEqual(err, "")
        self.assertEqual(code, 0, out)
        self.assertIn("claude fleet-core not-applicable (library)", out)

    def test_client_all_execute_continues_past_a_failing_client_and_exits_nonzero(self) -> None:
        write_executable(
            self.bin,
            "grok",
            (
                '{\n'
                '  printf "CMD"\n'
                '  printf " %s" "$0" "$@"\n'
                '  printf "\\nSTDIN:"\n'
                "  cat\n"
                '  printf "\\nEND\\n"\n'
                '} >> "$ARGV_LOG"\n'
                'case "$*" in\n'
                '  *voice*) exit 7 ;;\n'
                '  *) exit 0 ;;\n'
                "esac\n"
            ),
        )
        code, out, err = self.invoke("--client", "all", "--package", "voice", "--execute")
        self.assertEqual(code, 1)
        self.assertIn("failures", err)
        self.assertIn("grok", err)
        log = self.logged()
        self.assertIn("plugin install voice@infiquetra-agent-plugins", log)
        self.assertIn("agy plugin install", log)

    def test_client_all_execute_continues_past_a_planning_failure(self) -> None:
        (self.catalog / ".agents" / "plugins" / "marketplace.json").unlink()
        code, out, err = self.invoke("--client", "all", "--package", "voice", "--execute")
        self.assertEqual(code, 1)
        self.assertIn("failures", err)
        self.assertIn("codex", err)
        log = self.logged()
        self.assertIn("plugin install voice@infiquetra-agent-plugins", log)
        self.assertIn("agy plugin install", log)


class MuseMarketplaceTest(InstallFixture):
    def row(self, name="voice", marketplace=None, **changes):
        alias = marketplace or muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS
        source = (
            (self.catalog / "build/muse-marketplace/plugins" / name).resolve()
            if alias == muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS
            else self.home
            / ".local/share/muse/plugins/marketplaces"
            / alias
            / "source/plugins"
            / name
        )
        row = {
            "record": {
                "id": name,
                "enabled": True,
                "source": {
                    "marketplace": alias,
                    "path": str(source),
                    "provenance": "marketplace-user-added",
                },
            },
            "valid": True,
            "diagnostics": [],
        }
        row.update(changes)
        return row

    def test_dry_run_stages_and_installs_plugins_without_running_or_writing(
        self,
    ) -> None:
        sentinel = self.home / ".muse/keep"
        sentinel.parent.mkdir()
        sentinel.write_text("keep")
        code, out, err = self.invoke("--client", "muse", "--dry-run")
        self.assertEqual(code, 0, err)
        staging = (self.catalog / "build/muse-marketplace").resolve()
        self.assertIn(str(staging), out)
        self.assertIn(self.command("muse", "plugins", "marketplace", "add", str(staging)), out)
        for name in ("unifi", "voice"):
            self.assertIn(
                self.command(
                    "muse",
                    "plugins",
                    "install",
                    f"{name}@{muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS}",
                ),
                out,
            )
        self.assertNotIn("skills install", out)
        self.assertNotIn("fleet-core@", out)
        self.assertEqual(self.logged(), "")
        self.assertFalse(staging.exists())
        self.assertEqual(sentinel.read_text(), "keep")

    def test_execute_materializes_the_projection_and_registers_it_before_install(
        self,
    ) -> None:
        source = (self.catalog / "plugins/voice/plugin.json").read_bytes()
        staging = self.base / "staged marketplace"
        code, out, err = self.invoke(
            "--client",
            "muse",
            "--package",
            "voice",
            "--staging-dir",
            str(staging),
            "--scope",
            "user",
            "--execute",
        )
        self.assertEqual(code, 0, err)
        manifest = json.loads((staging / ".claude-plugin/marketplace.json").read_text())
        self.assertEqual(manifest["name"], muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS)
        self.assertEqual([row["name"] for row in manifest["plugins"]], ["voice"])
        self.assertFalse((staging / "plugins/voice/plugin.json").exists())
        self.assertTrue((staging / "plugins/voice/.claude-plugin/plugin.json").is_file())
        self.assertEqual((self.catalog / "plugins/voice/plugin.json").read_bytes(), source)
        log = self.logged()
        self.assertLess(log.index("marketplace add"), log.index("plugins install"))
        self.assertNotIn("--scope", log)
        self.assertFalse((self.home / ".config/muse/skills").exists())

    def test_unrestricted_real_catalog_includes_every_installable_package(self) -> None:
        catalog = installer.discover_packages(ROOT)
        packages = installer.muse_packages(ROOT, catalog, filtered=False)
        names = [package.name for package in packages]
        self.assertCountEqual(
            names, [package.name for package in catalog if package.name != "fleet-core"]
        )
        self.assertIn("web-and-prototype", names)
        self.assertIn("aws-serverless-polyglot", names)
        self.assertIn("reviews", names)
        self.assertIn("agent-launcher", names)
        self.assertIn("muse", installer.CLIENT_CHOICES)
        self.assertIn("muse", installer.selected_clients("all"))
        self.assertNotIn("muse", installer.SKILL_CLIENTS)

    def test_explicit_non_applicable_packages_are_refused_before_mutation(self) -> None:
        self._package("house-style", [])
        write_json(
            self.catalog / "plugins/house-style/.claude-plugin/plugin.json",
            {"name": "house-style", "outputStyles": "./styles"},
        )
        for name in ("fleet-core", "house-style"):
            for mode in ("--dry-run", "--execute", "--check"):
                with self.subTest(name=name, mode=mode):
                    code, out, err = self.invoke("--client", "muse", "--package", name, mode)
                    self.assertEqual(code, 2)
                    self.assertIn("not installable in Muse", err)
        self.assertEqual(self.logged(), "")
        self.assertFalse((self.catalog / "build").exists())

    def test_a_command_only_package_is_applicable(self) -> None:
        self._package("commands-only", [])
        root = self.catalog / "plugins/commands-only"
        (root / "commands").mkdir()
        (root / "commands/run.md").write_text("run")
        write_json(
            root / ".claude-plugin/plugin.json",
            {"name": "commands-only", "commands": ["./commands/run.md"]},
        )
        code, out, err = self.invoke("--client", "muse", "--package", "commands-only")
        self.assertEqual(code, 0, err)
        self.assertIn("commands-only@", out)

    def test_partial_staging_keeps_unselected_packages(self) -> None:
        self.assertEqual(self.invoke("--client", "muse", "--execute")[0], 0)
        sentinel = self.catalog / "build/muse-marketplace/plugins/unifi/keep"
        sentinel.write_text("unselected")
        code, out, err = self.invoke("--client", "muse", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        self.assertEqual(sentinel.read_text(), "unselected")
        self.assertNotIn("unifi@", out)

    def test_a_wrong_marketplace_registration_is_removed_before_add(self) -> None:
        write_json(
            self.home / ".local/share/muse/plugins/marketplaces.json",
            {
                "marketplaces": {
                    muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS: {
                        "source": {"kind": "local", "path": str(self.catalog)}
                    }
                }
            },
        )
        code, out, err = self.invoke("--client", "muse", "--execute")
        self.assertEqual(code, 0, err)
        log = self.logged()
        self.assertLess(log.index("marketplace remove"), log.index("marketplace add"))
        self.assertLess(log.index("marketplace add"), log.index("plugins install"))

    def test_an_existing_staging_registration_is_updated(self) -> None:
        staging = (self.catalog / "build/muse-marketplace").resolve()
        write_json(
            self.home / ".local/share/muse/plugins/marketplaces.json",
            {
                "marketplaces": {
                    muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS: {"source": {"path": str(staging)}}
                }
            },
        )
        code, out, err = self.invoke("--client", "muse")
        self.assertEqual(code, 0, err)
        self.assertIn("marketplace update", out)
        self.assertNotIn("marketplace remove", out)
        self.assertNotIn("marketplace add", out)
        self.assertEqual(self.logged(), "")

    def test_legacy_plugin_migration_is_selected_and_source_proven(self) -> None:
        self.muse_state(
            [
                self.row("voice", MUSE_LEGACY_MARKETPLACE),
                self.row("unifi", MUSE_LEGACY_MARKETPLACE),
                self.row("external", MUSE_LEGACY_MARKETPLACE),
            ]
        )
        code, out, err = self.invoke(
            "--client", "muse", "--package", "voice", "--uninstall-legacy", "--execute"
        )
        self.assertEqual(code, 0, err)
        log = self.logged()
        expected = f"plugins uninstall voice@{MUSE_LEGACY_MARKETPLACE} --scope user"
        self.assertIn(expected, log)
        self.assertNotIn("uninstall unifi", log)
        self.assertNotIn("uninstall external", log)
        self.assertLess(log.index(expected), log.index("plugins install"))

    def test_legacy_flag_dry_run_does_not_call_the_client(self) -> None:
        self.muse_state([self.row("voice", MUSE_LEGACY_MARKETPLACE)])
        code, out, err = self.invoke("--client", "muse", "--uninstall-legacy", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("inspect:", out)
        self.assertEqual(self.logged(), "")
        self.assertFalse((self.catalog / "build").exists())

    def test_legacy_plugin_in_another_marketplace_is_preserved(self) -> None:
        self.muse_state([self.row("voice", "external-marketplace")])
        code, out, err = self.invoke("--client", "muse", "--uninstall-legacy", "--execute")
        self.assertEqual(code, 0, err)
        self.assertNotIn("plugins uninstall", self.logged())

    def test_skill_manifest_cleanup_keeps_unselected_and_unsourced_copies(self) -> None:
        skills = self.home / ".config/muse/skills"
        manifest = skills.parent / ".infiquetra-skills.json"
        for name in ("voice", "unifi-network", "unifi-protect"):
            (skills / name).mkdir(parents=True)
        write_json(
            manifest,
            {
                "schema": installer.MUSE_SCHEMA,
                "links": [
                    {
                        "target": str(self.catalog / "plugins/voice/skills/voice"),
                        "link": str(skills / "voice"),
                    },
                    {
                        "target": str(self.base / "infiquetra-claude-plugins/skills/unifi-network"),
                        "link": str(skills / "unifi-network"),
                    },
                ],
            },
        )
        code, out, err = self.invoke(
            "--client", "muse", "--package", "voice", "--uninstall-legacy", "--execute"
        )
        self.assertEqual(code, 0, err)
        self.assertIn("skills uninstall voice", self.logged())
        self.assertFalse((skills / "voice").exists())
        self.assertTrue((skills / "unifi-network").exists())
        self.assertTrue((skills / "unifi-protect").exists())
        self.assertEqual(len(json.loads(manifest.read_text())["links"]), 1)
        code, out, err = self.invoke(
            "--client", "muse", "--package", "unifi", "--uninstall-legacy", "--execute"
        )
        self.assertEqual(code, 0, err)
        self.assertFalse(manifest.exists())
        self.assertTrue((skills / "unifi-protect").exists())
        self.assertIn("no manifest entry or lock source", out)

    def test_native_skill_lock_proves_custody_and_preserves_other_entries(self) -> None:
        skills = self.home / ".config/muse/skills"
        (skills / "voice").mkdir(parents=True)
        lock = skills / ".muse/lock.json"
        write_json(
            lock,
            {
                "version": 1,
                "skills": {
                    "voice": {
                        "source": {
                            "type": "local",
                            "path": str(self.catalog / "plugins/voice/skills/voice"),
                        }
                    },
                    "external": {"source": {"type": "local", "path": str(self.base / "external")}},
                },
            },
        )
        code, out, err = self.invoke(
            "--client", "muse", "--package", "voice", "--uninstall-legacy", "--execute"
        )
        self.assertEqual(code, 0, err)
        self.assertFalse((skills / "voice").exists())
        self.assertEqual(set(json.loads(lock.read_text())["skills"]), {"external"})

    def test_check_requires_installed_enabled_clean_marketplace_plugins(self) -> None:
        self.muse_state([self.row("voice"), self.row("unifi")], available=["voice", "unifi"])
        code, out, err = self.invoke("--client", "muse", "--check")
        self.assertEqual(code, 0, err)
        self.assertIn("muse voice installed-from-catalog", out)
        self.assertIn("muse fleet-core not-applicable (library)", out)
        self.assertIn("plugins list --json", self.logged())
        self.assertIn("plugins list --available --json", self.logged())
        self.assertNotIn("plugins install", self.logged())
        self.assertFalse((self.catalog / "build").exists())

    def test_check_fails_for_missing_elsewhere_disabled_invalid_or_diagnostic_plugins(
        self,
    ) -> None:
        disabled = self.row()
        disabled["record"]["enabled"] = False
        for row in (
            None,
            self.row(marketplace="external"),
            disabled,
            self.row(valid=False),
            self.row(diagnostics=[{"code": "warning"}]),
            self.row(diagnostics=None),
        ):
            with self.subTest(row=row):
                self.muse_state([] if row is None else [row], available=["voice"])
                code, out, err = self.invoke("--client", "muse", "--package", "voice", "--check")
                self.assertEqual(code, 1, out + err)

    def test_check_rejects_unavailable_or_skipped_catalog_packages(self) -> None:
        for available, skipped in (
            ([], []),
            (
                ["voice"],
                [
                    {
                        "marketplace": muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS,
                        "name": "unselected",
                        "reason": "invalid",
                    }
                ],
            ),
        ):
            with self.subTest(available=available, skipped=skipped):
                self.muse_state([self.row()], available=available, skipped=skipped)
                code, out, err = self.invoke("--client", "muse", "--package", "voice", "--check")
                self.assertEqual(code, 1, out + err)

    def test_external_diagnostics_and_skipped_packages_do_not_fail_our_check(
        self,
    ) -> None:
        self.muse_state(
            [
                self.row(),
                self.row("external", "external", diagnostics=[{"code": "warning"}]),
            ],
            available=["voice"],
            skipped=[{"marketplace": "external", "name": "external"}],
        )
        code, out, err = self.invoke("--client", "muse", "--package", "voice", "--check")
        self.assertEqual(code, 0, err)

    def test_check_rejects_invalid_json_and_malformed_records(self) -> None:
        for raw in ("not json", "[]", "{}", '{"plugins":[{}]}'):
            with self.subTest(raw=raw):
                self.muse_state([], available=["voice"], raw=raw)
                code, out, err = self.invoke("--client", "muse", "--package", "voice", "--check")
                self.assertEqual(code, 1, out + err)

    def test_check_uses_the_binary_override(self) -> None:
        self.muse_state([self.row()], available=["voice"])
        real = self.base / "muse-real"
        real.write_bytes((self.bin / "muse").read_bytes())
        real.chmod(0o755)
        code, out, err = self.invoke(
            "--client",
            "muse",
            "--package",
            "voice",
            "--binary",
            f"muse={real}",
            "--check",
        )
        self.assertEqual(code, 0, err)

    def test_staging_failure_never_registers_or_installs(self) -> None:
        code, out, err = self.invoke(
            "--client", "muse", "--staging-dir", str(self.catalog), "--execute"
        )
        self.assertEqual(code, 1)
        self.assertIn("staging would overwrite", err)
        self.assertEqual(self.logged(), "")

    def test_known_older_parser_forms_are_supported_without_retrying_runtime_failures(
        self,
    ) -> None:
        argv = ("muse", "plugins", "marketplace", "add", "/example/staged")
        self.assertEqual(
            muse_cli.fallback_argv(
                argv, "", "usage: muse plugins marketplace add <name> <source> [--json]"
            ),
            (
                "muse",
                "plugins",
                "marketplace",
                "add",
                muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS,
                "/example/staged",
            ),
        )
        self.assertIsNone(muse_cli.fallback_argv(argv, "", "failed to load marketplace"))
        old = (
            "muse",
            "plugins",
            "uninstall",
            "voice@claude-code-Marketplace",
            "--scope",
            "user",
        )
        self.assertEqual(
            muse_cli.fallback_argv(old, "", "unsupported plugins command `uninstall`"),
            ("muse", "plugins", "remove", "voice"),
        )
        self.assertIsNone(
            muse_cli.fallback_argv(
                (*old[:-1], "project"), "", "unsupported plugins command `uninstall`"
            )
        )

    def test_client_selection_is_required(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            installer.parse_args([])
        self.assertEqual(caught.exception.code, 2)

    def test_local_path_marketplace_provenance_is_verified_against_available_sources(
        self,
    ) -> None:
        source = str(self.base / "staged/plugins/voice")
        row = self.row()
        row["record"]["source"] = {
            "provenance": "marketplace-user-added",
            "path": source,
        }
        installed = json.dumps({"plugins": [row]})
        available = json.dumps(
            {
                "available": [
                    {
                        "name": "voice",
                        "marketplace": muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS,
                        "install": {"source": source},
                    }
                ],
                "skipped": [],
            }
        )
        write_json(
            self.home / muse_cli.MUSE_REGISTRY_RELATIVE,
            {
                "marketplaces": {
                    muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS: {
                        "source": {"path": str(self.base / "staged")}
                    }
                }
            },
        )
        with patch.object(
            installer,
            "muse_json",
            side_effect=[json.loads(installed), json.loads(available)],
        ):
            packages = installer.select_packages(self.catalog, ["voice"])
            self.assertEqual(
                installer.check_muse(packages, self.catalog, self.home, self.base / "staged", {})[
                    0
                ].status,
                "installed-from-catalog",
            )
        row["record"]["source"]["provenance"] = "foreign-import"
        self.assertEqual(muse_cli.source_marketplace(row["record"], json.loads(available)), "")

    def test_conflicting_native_skill_provenance_prevents_removal(self) -> None:
        skills = self.home / ".config/muse/skills"
        dest = skills / "voice"
        dest.mkdir(parents=True)
        (dest / "keep").write_text("unrelated replacement")
        write_json(
            skills.parent / ".infiquetra-skills.json",
            {
                "schema": installer.MUSE_SCHEMA,
                "links": [
                    {
                        "target": str(self.catalog / "plugins/voice/skills/voice"),
                        "link": str(dest),
                    }
                ],
            },
        )
        write_json(
            skills / ".muse/lock.json",
            {"skills": {"voice": {"source": {"path": str(self.base / "unrelated/voice")}}}},
        )
        code, out, err = self.invoke(
            "--client", "muse", "--package", "voice", "--uninstall-legacy", "--execute"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual((dest / "keep").read_text(), "unrelated replacement")
        self.assertNotIn("skills uninstall voice", self.logged())
        self.assertIn("refuse:", out)

    def test_all_stops_muse_dependency_actions_after_staging_failure(self) -> None:
        code, out, err = self.invoke(
            "--client", "all", "--staging-dir", str(self.catalog), "--execute"
        )
        self.assertEqual(code, 1)
        self.assertIn("muse", err)
        self.assertNotIn("plugins install", self.logged())
        self.assertIn("hermes:", out)

    def test_older_marketplace_add_parser_retry_runs_as_a_real_subprocess(self) -> None:
        write_executable(
            self.bin,
            "muse",
            'printf "%s\\n" "$*" >> "$ARGV_LOG"\n'
            'if [ "$1 $2 $3" = "plugins marketplace add" ] && [ "$#" = 4 ]; then\n'
            '  echo "usage: muse plugins marketplace add <name> <source> [--json]" >&2\n'
            "  exit 2\nfi\nexit 0\n",
        )
        code, out, err = self.invoke("--client", "muse", "--package", "voice", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("marketplace add infiquetra-agent-plugins", self.logged())
        self.assertIn("plugins install voice@", self.logged())

    def stateful_muse(self):
        script = r"""
import json, os, sys
from pathlib import Path
home = Path(os.environ['HOME'])
registry = home / '.local/share/muse/plugins/marketplaces.json'
state = home / 'fake-muse-installed.json'
def read(path, fallback):
    return json.loads(path.read_text()) if path.exists() else fallback
def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
args = sys.argv[1:]
with open(os.environ['ARGV_LOG'], 'a') as stream:
    stream.write(json.dumps(args) + '\n')
entries = read(registry, {'marketplaces': {}})['marketplaces']
rows = read(state, [])
if args[:3] == ['plugins', 'marketplace', 'add']:
    if len(args) == 4:
        print('usage: muse plugins marketplace add <name> <source> [--json]', file=sys.stderr)
        sys.exit(2)
    entries[args[3]] = {'source': {'path': args[4]}}
    write(registry, {'marketplaces': entries})
elif args[:3] == ['plugins', 'marketplace', 'remove']:
    entries.pop(args[3], None)
    write(registry, {'marketplaces': entries})
elif args[:2] == ['plugins', 'install']:
    if '--scope' in args:
        sys.exit(2)
    name, alias = args[2].split('@')
    source = str((Path(entries[alias]['source']['path']) / 'plugins' / name).resolve())
    existing = next((row for row in rows if row['record']['id'] == name), None)
    if existing and existing['record']['source']['path'] != source:
        print('already installed from a different source', file=sys.stderr)
        sys.exit(1)
    rows = [row for row in rows if row['record']['id'] != name]
    rows.append({'record': {'id': name, 'enabled': True, 'source': {
        'provenance': 'marketplace-user-added', 'path': source}}, 'valid': True, 'diagnostics': []})
    write(state, rows)
elif args[:2] == ['plugins', 'uninstall']:
    print('unsupported plugins command `uninstall`', file=sys.stderr)
    sys.exit(2)
elif args[:2] == ['plugins', 'remove']:
    write(state, [row for row in rows if row['record']['id'] != args[2]])
elif args[:2] == ['plugins', 'list']:
    if '--available' not in args:
        print(json.dumps({'plugins': rows}))
    else:
        available = []
        for alias, entry in entries.items():
            source = entry['source'].get('worktree_path', entry['source']['path'])
            marketplace = Path(source) / '.claude-plugin/marketplace.json'
            for plugin in read(marketplace, {'plugins': []})['plugins']:
                available.append({'name': plugin['name'], 'marketplace': alias,
                                  'install': {'source': str((Path(source) / plugin['source']).resolve())}})
        print(json.dumps({'available': available, 'skipped': []}))
"""
        target = self.bin / "muse"
        target.write_text("#!/usr/bin/env python3\n" + script)
        target.chmod(0o755)

    def test_retarget_uninstalls_only_selected_records_before_registration_removal(self) -> None:
        self.stateful_muse()
        stage_a, stage_b = self.base / "stage-a", self.base / "stage-b"
        code, _, err = self.invoke("--client", "muse", "--staging-dir", str(stage_a), "--execute")
        self.assertEqual(code, 0, err)
        code, _, err = self.invoke(
            "--client", "muse", "--package", "voice", "--staging-dir", str(stage_b), "--execute"
        )
        self.assertEqual(code, 0, err)
        rows = json.loads((self.home / "fake-muse-installed.json").read_text())
        paths = {row["record"]["id"]: row["record"]["source"]["path"] for row in rows}
        self.assertEqual(paths["voice"], str((stage_b / "plugins/voice").resolve()))
        self.assertEqual(paths["unifi"], str((stage_a / "plugins/unifi").resolve()))
        commands = [json.loads(line) for line in self.logged().splitlines()]
        removed = commands.index(["plugins", "remove", "voice"])
        retarget = commands.index(
            ["plugins", "marketplace", "remove", muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS]
        )
        self.assertLess(removed, retarget)
        self.assertNotIn(["plugins", "remove", "unifi"], commands)

    def retired_registration(self, source: Path, *, installed: tuple[str, ...] = ()) -> None:
        """Muse state as earlier installers left it: the projection under the retired name."""
        retired = muse_cli.MUSE_RETIRED_MARKETPLACE_ALIAS
        write_json(
            self.home / muse_cli.MUSE_REGISTRY_RELATIVE,
            {"marketplaces": {retired: {"source": {"path": str(source)}}}},
        )
        rows = []
        for name in installed:
            row = self.row(name)
            row["record"]["source"] = {
                "provenance": "marketplace-user-added",
                "path": str((source / "plugins" / name).resolve()),
            }
            rows.append(row)
        write_json(self.home / "fake-muse-installed.json", rows)

    def test_retired_marketplace_name_is_migrated_to_the_catalog_name(self) -> None:
        self.stateful_muse()
        stage = self.base / "stage"
        installer.sync_marketplace.stage_muse_marketplace(self.catalog, stage)
        self.retired_registration(stage, installed=("voice", "unifi"))
        retired = muse_cli.MUSE_RETIRED_MARKETPLACE_ALIAS
        alias = muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS
        code, out, err = self.invoke(
            "--client", "muse", "--package", "voice", "--staging-dir", str(stage), "--execute"
        )
        self.assertEqual(code, 0, err)
        self.assertIn(f"uninstall every installed plugin from {retired}", out)
        entries = json.loads((self.home / muse_cli.MUSE_REGISTRY_RELATIVE).read_text())[
            "marketplaces"
        ]
        self.assertEqual(list(entries), [alias])
        rows = json.loads((self.home / "fake-muse-installed.json").read_text())
        self.assertEqual([row["record"]["id"] for row in rows], ["voice"])
        commands = [json.loads(line) for line in self.logged().splitlines()]
        removals = [commands.index(["plugins", "remove", name]) for name in ("voice", "unifi")]
        unregister = commands.index(["plugins", "marketplace", "remove", retired])
        register = commands.index(["plugins", "marketplace", "add", alias, str(stage.absolute())])
        install = commands.index(["plugins", "install", f"voice@{alias}"])
        self.assertLess(max(removals), unregister)
        self.assertLess(unregister, register)
        self.assertLess(register, install)
        code, out, err = self.invoke(
            "--client", "muse", "--package", "voice", "--staging-dir", str(stage), "--check"
        )
        self.assertEqual(code, 0, err)

    def test_retired_marketplace_name_from_another_source_is_reported_not_touched(self) -> None:
        self.stateful_muse()
        foreign = self.base / "somebody-elses-marketplace"
        (foreign / "plugins" / "voice").mkdir(parents=True)
        self.retired_registration(foreign, installed=("voice",))
        retired = muse_cli.MUSE_RETIRED_MARKETPLACE_ALIAS
        stage = self.base / "stage"
        code, out, err = self.invoke(
            "--client", "muse", "--package", "unifi", "--staging-dir", str(stage), "--execute"
        )
        self.assertEqual(code, 0, err)
        self.assertIn(f"marketplace {retired} is registered from {foreign}", out)
        entries = json.loads((self.home / muse_cli.MUSE_REGISTRY_RELATIVE).read_text())[
            "marketplaces"
        ]
        self.assertEqual(entries[retired]["source"]["path"], str(foreign))
        self.assertIn(muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS, entries)
        commands = [json.loads(line) for line in self.logged().splitlines()]
        self.assertNotIn(["plugins", "marketplace", "remove", retired], commands)
        self.assertNotIn(["plugins", "remove", "voice"], commands)
        self.assertIn(
            ["plugins", "install", f"unifi@{muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS}"], commands
        )

    def test_retired_marketplace_name_is_found_by_the_staging_custody_marker(self) -> None:
        self.stateful_muse()
        recorded = self.base / "recorded-stage"
        installer.sync_marketplace.stage_muse_marketplace(self.catalog, recorded)
        self.retired_registration(recorded)
        _, out, err = self.invoke(
            "--client", "muse", "--package", "voice", "--staging-dir", str(self.base / "other"),
            "--dry-run",
        )
        self.assertEqual(err, "")
        self.assertIn("uninstall every installed plugin from", out)
        self.assertNotIn("left untouched", out)

    def test_check_names_the_migration_when_the_retired_name_is_still_registered(self) -> None:
        stage = self.base / "stage"
        installer.sync_marketplace.stage_muse_marketplace(self.catalog, stage)
        self.retired_registration(stage)
        code, _, err = self.invoke(
            "--client", "muse", "--package", "voice", "--staging-dir", str(stage), "--check"
        )
        self.assertEqual(code, 1)
        self.assertIn(
            f"still registered as {muse_cli.MUSE_RETIRED_MARKETPLACE_ALIAS}", err
        )

    def test_same_registration_is_refreshed_after_staging_so_new_bundles_appear(self) -> None:
        self.stateful_muse()
        stage = self.base / "stage"
        for _ in range(2):
            code, _, err = self.invoke(
                "--client", "muse", "--package", "voice", "--staging-dir", str(stage), "--execute"
            )
            self.assertEqual(code, 0, err)
        alias = muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS
        commands = [json.loads(line) for line in self.logged().splitlines()]
        update = commands.index(["plugins", "marketplace", "update", alias])
        self.assertLess(update, commands.index(["plugins", "install", f"voice@{alias}"], update))

    def test_legacy_git_registration_under_infiquetra_is_migrated_by_source(self) -> None:
        self.stateful_muse()
        old = self.base / "legacy-stage"
        installer.sync_marketplace.stage_muse_marketplace(self.catalog, old)
        row = self.row()
        row["record"]["source"] = {
            "provenance": "marketplace-user-added",
            "path": str((old / "plugins/voice").resolve()),
        }
        write_json(self.home / "fake-muse-installed.json", [row])
        write_json(
            self.home / muse_cli.MUSE_REGISTRY_RELATIVE,
            {
                "marketplaces": {
                    "infiquetra": {"source": {"path": LEGACY_URL, "worktree_path": str(old)}}
                }
            },
        )
        code, _, err = self.invoke(
            "--client", "muse", "--package", "voice", "--uninstall-legacy", "--execute"
        )
        self.assertEqual(code, 0, err)
        entries = json.loads((self.home / muse_cli.MUSE_REGISTRY_RELATIVE).read_text())[
            "marketplaces"
        ]
        self.assertNotIn("infiquetra", entries)
        self.assertIn(muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS, entries)
        commands = [json.loads(line) for line in self.logged().splitlines()]
        self.assertIn(["plugins", "uninstall", "voice@infiquetra", "--scope", "user"], commands)
        self.assertIn(["plugins", "marketplace", "remove", "infiquetra"], commands)

    def test_partial_legacy_migration_keeps_registration_needed_by_unselected_records(self) -> None:
        self.stateful_muse()
        old = self.base / "legacy-stage"
        installer.sync_marketplace.stage_muse_marketplace(self.catalog, old)
        rows = [self.row(name) for name in ("voice", "unifi")]
        for row in rows:
            row["record"]["source"] = {
                "provenance": "marketplace-user-added",
                "path": str((old / "plugins" / row["record"]["id"]).resolve()),
            }
        write_json(self.home / "fake-muse-installed.json", rows)
        write_json(
            self.home / muse_cli.MUSE_REGISTRY_RELATIVE,
            {
                "marketplaces": {
                    "infiquetra": {"source": {"path": LEGACY_URL, "worktree_path": str(old)}}
                }
            },
        )
        self.assertEqual(
            self.invoke(
                "--client", "muse", "--package", "voice", "--uninstall-legacy", "--execute"
            )[0],
            0,
        )
        entries = json.loads((self.home / muse_cli.MUSE_REGISTRY_RELATIVE).read_text())[
            "marketplaces"
        ]
        self.assertIn("infiquetra", entries)
        self.assertNotIn('["plugins", "remove", "unifi"]', self.logged())

    def test_all_reports_non_applicable_muse_packages_in_every_mode(self) -> None:
        self._package("house-style", [])
        write_json(
            self.catalog / "plugins/house-style/.claude-plugin/plugin.json",
            {"name": "house-style", "outputStyles": "./styles"},
        )
        for package in ("fleet-core", "house-style"):
            for mode in ("--dry-run", "--check", "--execute"):
                with self.subTest(package=package, mode=mode):
                    code, out, err = self.invoke("--client", "all", "--package", package, mode)
                    self.assertIn(code, (0, 1), err)
                    self.assertIn(f"muse {package} not-applicable", out)
                    self.assertIn("claude", out)
                    self.assertIn("codex", out)
                    self.assertNotIn("not installable in Muse", err)
        self.assertNotIn("plugins install", self.logged())

    def test_muse_project_scope_is_refused_before_planning_or_commands(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit) as caught:
            installer.main(
                [
                    "--catalog",
                    str(self.catalog),
                    "--client",
                    "muse",
                    "--scope",
                    "project",
                    "--execute",
                ]
            )
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("only user scope", err.getvalue())
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(self.logged(), "")
        self.assertFalse((self.catalog / "build").exists())

    def test_check_requires_the_requested_registration_and_source_paths(self) -> None:
        self.muse_state([self.row()], available=["voice"])
        code, out, err = self.invoke(
            "--client",
            "muse",
            "--package",
            "voice",
            "--staging-dir",
            str(self.base / "different"),
            "--check",
        )
        self.assertEqual(code, 1, err)
        self.assertIn("installed-from-elsewhere", out)
        self.assertEqual(self.invoke("--client", "muse", "--package", "voice", "--check")[0], 0)

    def test_check_fails_for_selected_standalone_skills_without_deleting_them(self) -> None:
        self.muse_state([self.row()], available=["voice"])
        dest = self.home / ".config/muse/skills/voice"
        for symlink in (False, True):
            with self.subTest(symlink=symlink):
                dest.parent.mkdir(parents=True, exist_ok=True)
                if symlink:
                    dest.symlink_to(self.catalog / "plugins/voice/skills/voice")
                else:
                    dest.mkdir()
                    (dest / "SKILL.md").write_text("collision")
                write_json(
                    dest.parent.parent / ".infiquetra-skills.json",
                    {
                        "schema": installer.MUSE_SCHEMA,
                        "links": [{"link": str(dest), "target": str(self.base / "external")}],
                    },
                )
                code, _, err = self.invoke("--client", "muse", "--package", "voice", "--check")
                self.assertEqual(code, 1)
                self.assertIn(str(dest), err)
                self.assertTrue(dest.exists())
                if symlink:
                    dest.unlink()
                else:
                    import shutil

                    shutil.rmtree(dest)
        other = dest.parent / "unifi-network"
        other.mkdir()
        self.assertEqual(self.invoke("--client", "muse", "--package", "voice", "--check")[0], 0)

    def test_uninstall_api_never_installs_muse_plugins(self) -> None:
        packages = installer.select_packages(self.catalog, ["voice"])
        actions = installer.plan_uninstall(
            "muse",
            packages,
            self.catalog,
            self.home,
            {},
            required=False,
            options=installer.InstallOptions(uninstall_legacy=True),
        )
        self.assertFalse(any(action.argv[1:3] == ("plugins", "install") for action in actions))

    def test_unmarked_staging_is_refused_before_any_client_command(self) -> None:
        stage = self.base / "valuable"
        sentinel = stage / "plugins/precious-data/keep"
        sentinel.parent.mkdir(parents=True)
        sentinel.write_text("preserved")
        code, _, err = self.invoke("--client", "muse", "--staging-dir", str(stage), "--execute")
        self.assertEqual(code, 1)
        self.assertIn("lacks .infiquetra-muse-staging", err)
        self.assertEqual(sentinel.read_text(), "preserved")
        self.assertEqual(self.logged(), "")

    def test_legacy_source_using_the_catalog_alias_is_not_removed_twice(self) -> None:
        self.stateful_muse()
        old = self.base / "old"
        installer.sync_marketplace.stage_muse_marketplace(self.catalog, old)
        row = self.row()
        row["record"]["source"] = {
            "provenance": "marketplace-user-added",
            "path": str((old / "plugins/voice").resolve()),
        }
        write_json(self.home / "fake-muse-installed.json", [row])
        write_json(
            self.home / muse_cli.MUSE_REGISTRY_RELATIVE,
            {
                "marketplaces": {
                    muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS: {
                        "source": {"path": LEGACY_URL, "worktree_path": str(old)}
                    }
                }
            },
        )
        code, _, err = self.invoke(
            "--client", "muse", "--package", "voice", "--uninstall-legacy", "--execute"
        )
        self.assertEqual(code, 0, err)
        commands = [json.loads(line) for line in self.logged().splitlines()]
        self.assertEqual(
            commands.count(
                ["plugins", "marketplace", "remove", muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS]
            ),
            1,
        )


FULL_PACKAGES = (
    "agent-launcher",
    "apple-delivery",
    "brainstorm",
    "deploy",
    "hermod-qa",
    "ideate",
    "investigate",
    "mission-control",
    "plan",
    "reviews",
    "strategy",
    "verify",
)
LEAN_PACKAGES = ("investigate", "plan", "reviews", "verify")


class HarnessTierTest(InstallFixture):
    """Tiers and retirement run against a temporary home. The real catalog is only read."""

    def test_verify_installs_on_all_eight_full_and_lean_harnesses(self) -> None:
        tiers = installer.harness_installation()["tiers"]
        clients = [*tiers["full"]["clients"], *tiers["lean"]["clients"]]
        self.assertEqual(len(set(clients)), 8)
        packages = installer.discover_packages(ROOT)
        options = installer.InstallOptions()
        for client in clients:
            with self.subTest(client=client):
                names = [p.name for p in installer.selected_packages(client, packages, ROOT, options)]
                self.assertIn("verify", names)
        code, out, err = self.invoke_root("--client", "all", "--dry-run")
        self.assertEqual(code, 0, err)
        for client in clients:
            self.assertNotIn(f"{client} verify not-applicable", out)

    def test_verify_installs_into_an_isolated_home_and_its_checker_runs_from_there(self) -> None:
        for client, skills in (("opencode", ".config/opencode/skills"), ("hermes", ".hermes/skills")):
            with self.subTest(client=client):
                installed = self.home / skills / "verify"
                code, out, err = self.invoke_root("--client", client, "--package", "verify", "--dry-run")
                self.assertEqual(code, 0, err)
                self.assertIn(str(installed), out)
                self.assertFalse(installed.exists(), "a dry run writes nothing")
                code, out, err = self.invoke_root("--client", client, "--package", "verify", "--execute")
                self.assertEqual(code, 0, err)
                self.assertTrue((installed / "references/outcome-receipt-template.md").is_file())
                ran = subprocess.run(
                    [sys.executable, str(installed / "scripts/check_verify_receipt.py"), "--help"],
                    cwd=self.base, capture_output=True, text=True, timeout=60, check=False,
                )
                self.assertEqual(ran.returncode, 0, ran.stderr)
                for flag in ("--base", "--receipt", "--expected-inventory", "--issue-snapshot"):
                    self.assertIn(flag, ran.stdout)

    def invoke_root(self, *args: str) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = installer.main(["--catalog", str(ROOT), *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_full_tier_clients_include_opencode_hermes_claude_agy_codex(self) -> None:
        packages = installer.discover_packages(ROOT)
        options = installer.InstallOptions()
        full = installer.harness_installation()["tiers"]["full"]["clients"]
        self.assertEqual(full, ["claude", "agy", "codex", "opencode", "hermes"])
        for client in full:
            names = [
                package.name
                for package in installer.selected_packages(client, packages, ROOT, options)
                if not installer.is_library_package(package)
            ]
            self.assertEqual(names, list(FULL_PACKAGES), client)

    def test_repo_scoped_packages_are_global_only_by_explicit_name(self) -> None:
        code, out, err = self.invoke_root("--client", "all", "--dry-run")
        self.assertEqual(code, 0, err)
        for client in installer.CLIENTS:
            for name in (
                "aws-serverless-polyglot", "eval-driven-dev", "rust-native-ffi", "macos-guest-uat", "home-lab-ops", "unifi",
                "web-and-prototype",
            ):
                self.assertIn(f"{client} {name} not-applicable (repo-scoped)", out)
        code, out, err = self.invoke_root("--client", "grok", "--profile", "full")
        self.assertEqual(code, 0, err)
        self.assertIn("grok unifi not-applicable (repo-scoped)", out)
        for name in ("unifi", "home-lab-ops"):
            code, out, err = self.invoke_root("--client", "grok", "--package", name)
            self.assertEqual(code, 0, err)
            self.assertIn(str(ROOT / "plugins" / name), out)

    def test_repo_install_preserves_settings_and_syncs_runnable_skills(self) -> None:
        repo = self.base / "consumer"
        settings = repo / ".claude/settings.json"
        original = {"worktree": {"bgIsolation": "none"}, "enabledPlugins": {"other@local": False},
                    "extraKnownMarketplaces": {"local": {"source": {"source": "directory"}}}}
        write_json(settings, original)
        args = ("--target-repo", str(repo), "--package", "home-lab-ops", "--package", "unifi")
        code, out, err = self.invoke_root(*args, "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn("unifi-network", out)
        self.assertFalse((repo / ".agents").exists())
        self.assertEqual(json.loads(settings.read_text()), original)
        self.assertEqual(self.invoke_root(*args, "--check")[0], 1)
        code, out, err = self.invoke_root(*args, "--execute")
        self.assertEqual(code, 0, err)
        merged = json.loads(settings.read_text())
        self.assertEqual(merged["worktree"], original["worktree"])
        self.assertFalse(merged["enabledPlugins"]["other@local"])
        self.assertEqual(merged["extraKnownMarketplaces"]["local"], original["extraKnownMarketplaces"]["local"])
        market = installer.marketplace_name(ROOT)
        self.assertEqual(merged["extraKnownMarketplaces"][market]["source"]["repo"], installer.CATALOG_SLUG)
        for name in ("unifi", "home-lab-ops"):
            self.assertIs(merged["enabledPlugins"][f"{name}@{market}"], True)
            for skill in (ROOT / "plugins" / name / "skills").iterdir():
                link = repo / ".claude/skills" / skill.name
                self.assertEqual(os.readlink(link), f"../../.agents/skills/{skill.name}")
                self.assertEqual((link / "SKILL.md").read_bytes(), (skill / "SKILL.md").read_bytes())
        script = repo / ".agents/skills/unifi-network/scripts/unifi_network_client.py"
        # The transport libraries are optional in baseline CI. --help only needs their imports.
        (self.bin / "requests.py").touch()
        (self.bin / "urllib3.py").write_text(
            "class exceptions:\n    InsecureRequestWarning = Warning\ndef disable_warnings(*args): pass\n"
        )
        result = subprocess.run([sys.executable, str(script), "--help"], cwd=repo,
                                env={**os.environ, "PYTHONPATH": str(self.bin)},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage:", result.stdout)
        self.assertEqual(self.invoke_root(*args, "--check")[0], 0)
        self.assertEqual(self.invoke_root(*args, "--execute")[0], 0)
        script.write_text("stale")
        self.assertEqual(self.invoke_root(*args, "--check")[0], 1)
        self.assertEqual(self.invoke_root(*args, "--execute")[0], 0)
        self.assertEqual(self.invoke_root(*args, "--check")[0], 0)

    def test_repo_default_matches_origin_and_invalid_settings_are_never_overwritten(self) -> None:
        repo = self.base / "consumer"
        _write_git_origin(repo, "https://github.com/infiquetra/home-lab.git")
        args = ("--target-repo", str(repo))
        code, out, err = self.invoke_root(*args)
        self.assertEqual(code, 0, err)
        self.assertIn("unifi-network", out)
        for content in ("{", "null", '{"enabledPlugins": []}', '{"x": NaN}', '{"a":1,"a":2}'):
            settings = repo / ".claude/settings.json"
            settings.parent.mkdir(exist_ok=True)
            settings.write_text(content)
            code, _, err = self.invoke_root(*args, "--execute")
            self.assertNotEqual(code, 0)
            self.assertIn("settings.json", err)
            self.assertEqual(settings.read_text(), content)
            self.assertFalse((repo / ".agents").exists())
        settings.unlink()
        (repo / ".agents").symlink_to(self.home)
        code, _, err = self.invoke_root(*args, "--execute")
        self.assertNotEqual(code, 0)
        self.assertIn("symlink", err)
        self.assertFalse((self.home / "skills").exists())

    def test_unmatched_repository_requires_explicit_package(self) -> None:
        repo = self.base / "home-lab"
        _write_git_origin(repo, "https://github.com/example/home-lab.git")
        args = ("--target-repo", str(repo), "--execute")
        self.assertNotEqual(self.invoke_root(*args)[0], 0)
        self.assertNotEqual(self.invoke_root(*args, "--package", "reviews")[0], 0)
        self.assertFalse((repo / ".agents").exists())
        self.assertEqual(self.invoke_root(*args, "--package", "unifi")[0], 0)
        self.assertFalse((repo / ".agents/skills/vault-helper").exists())

    def test_repo_prune_checks_marketplace_source_and_user_scope(self) -> None:
        user = [{"scope": "user"}]
        project = [{"scope": "project"}]
        write_json(self.home / ".claude/plugins/installed_plugins.json", {"plugins": {
            "unifi@catalog": user, "unifi@other": user, "home-lab-ops@catalog": project,
            "reviews@catalog": user, "saga@catalog": user,
        }})
        write_json(self.home / ".claude/plugins/known_marketplaces.json", {
            "catalog": {"source": {"source": "github", "repo": installer.CATALOG_SLUG}},
            "other": {"source": {"source": "github", "repo": "example/elsewhere"}},
        })
        code, out, err = self.invoke_root("--client", "claude", "--prune-repo-scoped")
        self.assertEqual(code, 0, err)
        self.assertIn("plugin uninstall unifi@catalog --scope user", out)
        for kept in ("unifi@other", "home-lab-ops", "reviews", "saga"):
            self.assertNotIn(kept, out)

    def test_prune_repo_scoped_keeps_foreign_and_unsourced_placements(self) -> None:
        skills = self.home / ".hermes/skills"
        skills.mkdir(parents=True)
        owned = skills / "unifi-network"
        owned.symlink_to(ROOT / "plugins/unifi/skills/unifi-network")
        foreign = skills / "unifi-protect"
        foreign.symlink_to(self.base / "elsewhere")
        manifest = self.home / ".hermes/.infiquetra-skills.json"
        write_json(manifest, {"schema": installer.HERMES_SCHEMA, "links": [
            {"link": str(owned), "target": str(owned.resolve())},
            {"link": str(foreign), "target": str(ROOT / "plugins/unifi/skills/unifi-protect")},
        ]})
        (skills / "vault-helper").mkdir()
        args = ("--client", "hermes", "--prune-repo-scoped", "--prune-retired")
        code, out, err = self.invoke_root(*args)
        self.assertEqual(code, 0, err)
        self.assertIn(str(owned), out)
        self.assertTrue(owned.is_symlink())
        self.assertEqual(self.invoke_root(*args, "--execute")[0], 0)
        self.assertFalse(owned.is_symlink())
        self.assertEqual([item["link"] for item in json.loads(manifest.read_text())["links"]],
                         [str(foreign)])
        self.assertTrue(foreign.is_symlink())
        self.assertTrue((skills / "vault-helper").is_dir())

    def test_full_tier_plans_include_strategy(self) -> None:
        for client in ("opencode", "hermes", "agy", "claude", "codex"):
            code, out, err = self.invoke_root("--client", client, "--dry-run")
            self.assertEqual(code, 0, err)
            self.assertIn("strategy", out, client)
            if client in {"opencode", "hermes", "agy"}:
                self.assertIn(str(ROOT / "plugins" / "strategy"), out, client)

    def test_lean_tier_clients_select_reviews_plan_investigate_by_default_and_pass_check(self) -> None:
        packages = installer.discover_packages(ROOT)
        options = installer.InstallOptions()
        lean = installer.harness_installation()["tiers"]["lean"]["clients"]
        self.assertEqual(lean, ["cursor", "muse", "grok"])
        for client in lean:
            names = [
                package.name
                for package in installer.selected_packages(client, packages, ROOT, options)
                if not installer.is_library_package(package)
            ]
            self.assertEqual(names, list(LEAN_PACKAGES), client)
        code, out, err = self.invoke_root("--client", "grok", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn(str(ROOT / "plugins" / "reviews"), out)
        self.assertNotIn(str(ROOT / "plugins" / "strategy"), out)
        self.assertIn("grok strategy not-applicable (tier)", out)

        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "repos": {
                    "catalog": {
                        "kind": {"source_path": str(ROOT)},
                        "plugins": {name: {} for name in LEAN_PACKAGES},
                    }
                }
            },
        )
        code, out, err = self.invoke_root("--client", "grok", "--check")
        self.assertEqual(code, 0, err + out)
        self.assertIn("grok reviews installed-from-catalog", out)
        self.assertIn("grok plan installed-from-catalog", out)
        self.assertIn("grok investigate installed-from-catalog", out)
        self.assertIn("grok verify installed-from-catalog", out)
        self.assertIn("grok strategy not-applicable (tier)", out)

        write_json(
            self.home
            / ".cursor/plugins/marketplaces/github.com/infiquetra/infiquetra-agent-plugins/checkout/.claude-plugin/marketplace.json",
            {"plugins": [{"name": name} for name in (*LEAN_PACKAGES, "strategy")]},
        )
        code, out, err = self.invoke_root("--client", "cursor", "--check")
        self.assertEqual(code, 0, err + out)
        self.assertIn("whole-repository", out)
        self.assertIn("cursor reviews installed-from-catalog", out)
        self.assertIn("cursor strategy not-applicable (tier)", out)

        staging = self.base / "muse-stage"
        rows = []
        for name in LEAN_PACKAGES:
            source = staging / "plugins" / name
            source.mkdir(parents=True)
            rows.append(
                {
                    "record": {
                        "id": name,
                        "enabled": True,
                        "source": {
                            "marketplace": muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS,
                            "path": str(source.resolve()),
                            "provenance": "marketplace-user-added",
                        },
                    },
                    "valid": True,
                    "diagnostics": [],
                }
            )
        write_json(
            self.home / muse_cli.MUSE_REGISTRY_RELATIVE,
            {
                "marketplaces": {
                    muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS: {
                        "source": {"path": str(staging.resolve())}
                    }
                }
            },
        )
        installed = json.dumps({"plugins": rows})
        offered = json.dumps(
            {
                "available": [
                    {"name": name, "marketplace": muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS}
                    for name in LEAN_PACKAGES
                ],
                "skipped": [],
            }
        )
        write_executable(
            self.bin,
            "muse",
            'printf "%s\\n" "$*" >> "$ARGV_LOG"\n'
            'case "$*" in\n'
            '  "plugins list --available --json") printf "%s\\n" ' + shlex.quote(offered) + " ;;\n"
            '  "plugins list --json") printf "%s\\n" ' + shlex.quote(installed) + " ;;\n"
            "  *) exit 0 ;;\n"
            "esac\n",
        )
        code, out, err = self.invoke_root(
            "--client", "muse", "--staging-dir", str(staging), "--check"
        )
        self.assertEqual(code, 0, err + out)
        self.assertIn("muse reviews installed-from-catalog", out)
        self.assertIn("muse strategy not-applicable (tier)", out)

    def test_explicit_package_or_full_profile_overrides_lean_default(self) -> None:
        code, out, err = self.invoke_root("--client", "grok", "--package", "strategy", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn(str(ROOT / "plugins" / "strategy"), out)
        self.assertNotIn("not-applicable (tier)", out)
        code, out, err = self.invoke_root("--client", "cursor", "--profile", "full", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertNotIn("cursor strategy not-applicable (tier)", out)
        self.assertIn("whole GitHub repository", out)
        code, out, err = self.invoke_root("--client", "grok", "--profile", "full", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertIn(str(ROOT / "plugins" / "strategy"), out)
        self.assertIn(str(ROOT / "plugins" / "reviews"), out)

    def test_qwen_and_gemini_clients_are_rejected_as_retired(self) -> None:
        for client in ("qwen", "gemini"):
            with self.subTest(client=client):
                stderr = io.StringIO()
                with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
                    installer.main(["--catalog", str(self.catalog), "--client", client, "--dry-run"])
                self.assertEqual(raised.exception.code, 2)
                self.assertIn("retired", stderr.getvalue())

    def test_prune_retired_removes_catalog_owned_retired_packages_and_former_saga_skills(self) -> None:
        self.assertEqual(len(installer.RETIRED_PACKAGES), 8)
        self.assertEqual(len(installer.SAGA_SKILL_NAMES), 15)
        skills = self.home / ".config" / "opencode" / "skills"
        skills.mkdir(parents=True)
        saga_work = self.catalog / "plugins" / "saga" / "skills" / "work"
        dangling = skills / "work"
        dangling.symlink_to(saga_work)
        active = self.catalog / "plugins" / "plan" / "skills" / "plan"
        active.mkdir(parents=True)
        (active / "SKILL.md").write_text("plan\n", encoding="utf-8")
        plan_link = skills / "plan"
        plan_link.symlink_to(active)
        foreign_target = self.base / "foreign" / "skills" / "custom"
        foreign_target.mkdir(parents=True)
        (foreign_target / "SKILL.md").write_text("foreign\n", encoding="utf-8")
        foreign = skills / "custom"
        foreign.symlink_to(foreign_target)
        unsourced = skills / "voice"
        unsourced.mkdir()
        (unsourced / "keep").write_text("keep\n", encoding="utf-8")
        hermes_skills = self.home / ".hermes" / "skills"
        hermes_skills.mkdir(parents=True)
        hermes_dangling = hermes_skills / "qa"
        hermes_dangling.symlink_to(self.catalog / "plugins" / "saga" / "skills" / "qa")
        write_json(
            self.home / ".config/opencode/.infiquetra-plugins.json",
            {
                "schema": installer.OPENCODE_SCHEMA,
                "links": [
                    {"target": str(saga_work), "link": str(dangling)},
                    {"target": str(active), "link": str(plan_link)},
                    {"target": str(foreign_target), "link": str(foreign)},
                ],
            },
        )
        voice = self.home / ".gemini/config/plugins/voice"
        voice.mkdir(parents=True)
        (voice / "owned").write_text("owned\n", encoding="utf-8")
        foreign_plugin = self.home / ".gemini/config/plugins/house-style"
        foreign_plugin.mkdir()
        (foreign_plugin / "keep").write_text("keep\n", encoding="utf-8")
        write_json(
            self.home / ".gemini/config/plugins/.infiquetra-install.json",
            {
                "schema": installer.AGY_SCHEMA,
                "packages": {
                    "voice": {"source": str((self.catalog / "plugins" / "voice").resolve())},
                    "house-style": {"source": "https://github.com/example/other"},
                },
            },
        )
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "repos": {
                    "owned": {
                        "kind": {"source_path": str(self.catalog.resolve())},
                        "plugins": {"voice": {}},
                    },
                    "foreign": {
                        "marketplace": {"source_url_or_path": "https://github.com/example/other"},
                        "plugins": {"my-notes": {}},
                    },
                },
            },
        )
        staging = self.catalog / "build" / "muse-marketplace"
        (staging / "plugins" / "saga").mkdir(parents=True)
        (staging / "plugins" / "reviews").mkdir()
        (staging / "plugins" / "reviews" / "keep").write_text("keep\n", encoding="utf-8")
        _write_owned_muse_staging(staging, self.catalog, ["saga", "reviews"])

        code, out, err = self.invoke("--client", "all", "--prune-retired")
        self.assertEqual(code, 0, err)
        self.assertTrue(dangling.is_symlink())
        self.assertIn(str(dangling), out)
        self.assertIn("plugin uninstall voice", out)
        self.assertNotIn("my-notes", out)

        code, out, err = self.invoke("--client", "all", "--prune-retired", "--execute")
        self.assertEqual(code, 0, err)
        self.assertFalse(dangling.exists())
        self.assertFalse(hermes_dangling.exists())
        self.assertTrue(plan_link.is_symlink())
        self.assertTrue(foreign.is_symlink())
        self.assertEqual((unsourced / "keep").read_text(), "keep\n")
        self.assertFalse(voice.exists())
        self.assertTrue((foreign_plugin / "keep").is_file())
        self.assertFalse((staging / "plugins" / "saga").exists())
        self.assertEqual((staging / "plugins" / "reviews" / "keep").read_text(), "keep\n")
        document = json.loads(
            (self.home / ".config/opencode/.infiquetra-plugins.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            sorted(item["link"] for item in document["links"]),
            sorted([str(plan_link), str(foreign)]),
        )
        agy = json.loads(
            (self.home / ".gemini/config/plugins/.infiquetra-install.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("voice", agy["packages"])
        self.assertIn("house-style", agy["packages"])

    def test_prune_does_not_unlink_a_symlink_repointed_from_a_stale_sidecar(self) -> None:
        skills = self.home / ".config" / "opencode" / "skills"
        skills.mkdir(parents=True)
        foreign = self.base / "foreign-skill"
        foreign.mkdir()
        (foreign / "SKILL.md").write_text("foreign\n", encoding="utf-8")
        link = skills / "work"
        link.symlink_to(foreign)
        recorded = self.catalog / "plugins" / "saga" / "skills" / "work"
        write_json(
            self.home / ".config/opencode/.infiquetra-plugins.json",
            {
                "schema": installer.OPENCODE_SCHEMA,
                "links": [{"target": str(recorded), "link": str(link)}],
            },
        )
        code, out, err = self.invoke("--client", "opencode", "--prune-retired")
        self.assertEqual(code, 0, err)
        self.assertTrue(link.is_symlink())
        self.assertIn("points outside catalog ownership", out)
        self.assertNotIn(f"opencode: remove: {link}", out)
        code, out, err = self.invoke("--client", "opencode", "--prune-retired", "--execute")
        self.assertEqual(code, 0, err)
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(), foreign.resolve())
        self.assertEqual((foreign / "SKILL.md").read_text(), "foreign\n")

    def test_foreign_legacy_basename_is_rejected_and_real_legacy_skills_are_pruned(self) -> None:
        skills = self.home / ".hermes" / "skills"
        skills.mkdir(parents=True)
        foreign_root = self.base / "mirror" / "infiquetra-claude-plugins"
        foreign_skill = foreign_root / "plugins" / "saga" / "skills" / "qa"
        foreign_skill.mkdir(parents=True)
        _write_git_origin(foreign_root, "https://github.com/example/other.git")
        foreign_link = skills / "qa"
        foreign_link.symlink_to(foreign_skill)
        legacy_root = self.base / "legacy-checkout"
        legacy_skill = legacy_root / "plugins" / "saga" / "skills" / "work"
        legacy_skill.mkdir(parents=True)
        _write_git_origin(legacy_root, "https://github.com/infiquetra/infiquetra-claude-plugins.git")
        legacy_link = skills / "work"
        legacy_link.symlink_to(legacy_skill)
        self.assertFalse(installer.is_legacy_source(str(foreign_skill)))
        self.assertTrue(installer.is_legacy_source(str(legacy_skill)))
        code, out, err = self.invoke("--client", "hermes", "--prune-retired", "--execute")
        self.assertEqual(code, 0, err)
        self.assertTrue(foreign_link.is_symlink())
        self.assertFalse(legacy_link.exists())
        self.assertIn(str(legacy_link), out)
        self.assertNotIn(f"hermes: remove: {foreign_link}", out)

    def test_grok_does_not_uninstall_a_foreign_plugin_that_reuses_a_retired_name(self) -> None:
        foreign_root = self.base / "grok-foreign" / "infiquetra-claude-plugins"
        foreign_root.mkdir(parents=True)
        _write_git_origin(foreign_root, "https://github.com/example/other.git")
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "repos": {
                    "owned": {
                        "kind": {"source_path": str(self.catalog.resolve())},
                        "plugins": {"voice": {}, "saga": {}},
                    },
                    "foreign": {
                        "marketplace": {
                            "source_url_or_path": str(foreign_root / "plugins" / "saga")
                        },
                        "plugins": {"saga": {}},
                    },
                },
            },
        )
        code, out, err = self.invoke("--client", "grok", "--prune-retired", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn("plugin uninstall voice", out)
        self.assertNotIn("plugin uninstall saga", out)
        self.assertIn("saga is installed from an unowned source", out)

    def test_muse_prune_keeps_unowned_bundles_and_cleans_owned_installations(self) -> None:
        staging = self.catalog / "build" / "muse-marketplace"
        kept = staging / "plugins" / "saga" / "keep"
        kept.parent.mkdir(parents=True)
        kept.write_text("foreign\n", encoding="utf-8")
        (staging / "plugins" / "reviews").mkdir()
        write_json(
            staging / ".infiquetra-muse-staging",
            {"version": 1, "catalog": str((self.base / "other-catalog").resolve()), "packages": ["saga"]},
        )
        _private(staging)
        _private(staging / "plugins")
        _private(staging / ".infiquetra-muse-staging")
        code, out, err = self.invoke("--client", "muse", "--prune-retired")
        self.assertEqual(code, 0, err)
        self.assertTrue(kept.is_file())
        self.assertIn("not catalog-owned", out)
        self.assertNotIn(f"muse: remove: {kept.parent}", out)

        _write_owned_muse_staging(staging, self.catalog, ["saga", "reviews"])
        write_json(
            self.home / muse_cli.MUSE_REGISTRY_RELATIVE,
            {
                "marketplaces": {
                    muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS: {
                        "source": {"path": str(staging.resolve())}
                    },
                    "old-claude": {
                        "source": "https://github.com/infiquetra/infiquetra-claude-plugins.git"
                    },
                    "foreign": {"source": "https://github.com/example/other"},
                }
            },
        )
        code, out, err = self.invoke("--client", "muse", "--prune-retired", "--execute")
        self.assertEqual(code, 0, err)
        self.assertFalse((staging / "plugins" / "saga").exists())
        self.assertTrue((staging / "plugins" / "reviews").is_dir())
        self.assertIn(
            f"plugins uninstall saga@{muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS}", out
        )
        self.assertIn("plugins uninstall saga@old-claude", out)
        self.assertIn("marketplace remove old-claude", out)
        self.assertNotIn("plugins uninstall saga@foreign", out)
        self.assertNotIn(
            f"marketplace remove {muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS}", out
        )


class StagedRolloutTest(InstallFixture):
    """Multi-client selection and scoped prune, always under the fixture home."""

    def _parse_error(self, *argv: str) -> str:
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            installer.parse_args(list(argv))
        self.assertEqual(raised.exception.code, 2)
        return stderr.getvalue()

    def _reject(self, *argv: str) -> str:
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            installer.main(["--catalog", str(self.catalog), *argv])
        self.assertEqual(raised.exception.code, 2)
        return stderr.getvalue()

    def _tree(self, root: Path) -> tuple[tuple[str, str], ...]:
        if not root.exists():
            return ()
        rows: list[tuple[str, str]] = []
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                rows.append((rel, "symlink:" + os.readlink(path)))
            elif path.is_file():
                rows.append((rel, "file:" + path.read_text(encoding="utf-8")))
        return tuple(rows)

    def _plant_retired_skill(self, skills: Path, manifest: Path, schema: str) -> Path:
        skills.mkdir(parents=True, exist_ok=True)
        link = skills / "work"
        target = self.catalog / "plugins" / "saga" / "skills" / "work"
        link.symlink_to(target)
        write_json(
            manifest,
            {
                "schema": schema,
                "links": [{"target": str(target), "link": str(link)}],
            },
        )
        return link

    def _plant_qwen(self) -> Path:
        directory = self.home / ".qwen" / "extensions" / "voice"
        directory.mkdir(parents=True)
        (directory / "keep").write_text("owned\n", encoding="utf-8")
        write_json(
            directory / ".qwen-extension-install.json",
            {"source": str(self.catalog.resolve())},
        )
        return directory

    def _plant_gemini_skill(self) -> Path:
        return self._plant_retired_skill(
            self.home / ".gemini" / "skills",
            self.home / ".gemini" / ".infiquetra-skills.json",
            installer.GEMINI_SCHEMA,
        )

    def _seed_grok_catalog(self, *names: str) -> None:
        write_json(
            self.home / ".grok/installed-plugins/registry.json",
            {
                "version": 1,
                "repos": {
                    "catalog": {
                        "kind": {"source_path": str(self.catalog.resolve())},
                        "plugins": {name: {} for name in names},
                    }
                },
            },
        )

    def _seed_claude_catalog(self, *names: str) -> None:
        selected = names or ("unifi", "voice")
        write_json(
            self.home / ".claude/plugins/known_marketplaces.json",
            {
                "infiquetra-agent-plugins": {
                    "source": {"source": "directory", "path": str(self.catalog.resolve())}
                }
            },
        )
        write_json(
            self.home / ".claude/plugins/installed_plugins.json",
            {
                "version": 2,
                "plugins": {
                    f"{name}@infiquetra-agent-plugins": [{"scope": "user"}] for name in selected
                },
            },
        )
        write_json(
            self.home / ".claude/settings.json",
            {
                "enabledPlugins": {
                    f"{name}@infiquetra-agent-plugins": True for name in selected
                }
            },
        )

    def _seed_codex_catalog(self, *names: str) -> None:
        selected = names or ("voice", "unifi")
        catalog = str(self.catalog.resolve())
        path = self.home / ".codex" / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "[marketplaces.infiquetra-agent-plugins]",
            'source_type = "local"',
            f'source = "{catalog}"',
            "",
        ]
        for name in selected:
            lines.extend(
                [f'[plugins."{name}@infiquetra-agent-plugins"]', "enabled = true", ""]
            )
        path.write_text("\n".join(lines), encoding="utf-8")

    def _hide_cli(self, name: str) -> None:
        """Drop one stub and ignore every binary outside the fixture."""
        binary = self.bin / name
        if binary.is_symlink() or binary.exists():
            binary.unlink()
        os.environ["PATH"] = str(self.bin)

    def _link_catalog_skill(self, skills: Path, package: str, skill: str) -> Path:
        skills.mkdir(parents=True, exist_ok=True)
        dest = skills / skill
        target = (self.catalog / "plugins" / package / "skills" / skill).resolve()
        dest.symlink_to(target)
        return dest

    def _muse_row(self, name: str) -> dict:
        alias = muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS
        source = (self.catalog / "build/muse-marketplace/plugins" / name).resolve()
        return {
            "record": {
                "id": name,
                "enabled": True,
                "source": {
                    "marketplace": alias,
                    "path": str(source),
                    "provenance": "marketplace-user-added",
                },
            },
            "valid": True,
            "diagnostics": [],
        }

    def test_client_selection_parses_lists_and_rejects_invalid_input(self) -> None:
        args = installer.parse_args(
            ["--client", "grok,opencode", "--client", "muse", "--client", "grok", "--dry-run"]
        )
        self.assertEqual(args.clients, ("grok", "opencode", "muse"))
        self.assertFalse(args.client_all)
        spaced = installer.parse_args(["--client", " grok , opencode ", "--dry-run"])
        self.assertEqual(spaced.clients, ("grok", "opencode"))
        repeated_all = installer.parse_args(["--client", "all", "--client", "all", "--dry-run"])
        self.assertTrue(repeated_all.client_all)
        self.assertEqual(repeated_all.clients, installer.CLIENTS)
        self.assertIn("all", self._parse_error("--client", "all,grok"))
        self.assertIn("all", self._parse_error("--client", "grok", "--client", "all"))
        self.assertIn("empty", self._parse_error("--client", ""))
        self.assertIn("empty", self._parse_error("--client", "grok,"))
        self.assertIn("empty", self._parse_error("--client", "grok, ,muse"))
        self.assertIn("nope", self._parse_error("--client", "grok,nope"))
        pruned = installer.parse_args(
            ["--client", "qwen,gemini", "--prune-retired", "--dry-run"]
        )
        self.assertEqual(pruned.clients, ("qwen", "gemini"))

    def test_retired_names_still_fail_without_prune_retired(self) -> None:
        for argv in (
            ("--client", "qwen", "--dry-run"),
            ("--client", "gemini", "--check"),
            ("--client", "claude,qwen", "--dry-run"),
            ("--client", "claude,qwen", "--check"),
            ("--client", "qwen", "--client", "gemini", "--dry-run"),
        ):
            with self.subTest(argv=argv):
                message = self._reject(*argv)
                self.assertIn("retired", message)

    def test_multi_client_reports_inapplicable_muse_packages_and_continues(self) -> None:
        self._package("house-style", [])
        write_json(
            self.catalog / "plugins/house-style/.claude-plugin/plugin.json",
            {"name": "house-style", "outputStyles": "./styles"},
        )
        code, out, err = self.invoke(
            "--client", "grok,muse", "--package", "house-style", "--dry-run"
        )
        self.assertEqual(code, 0, err)
        self.assertIn("muse house-style not-applicable", out)
        self.assertIn("grok", out)
        self.assertNotIn("not installable in Muse", err)
        code, _out, err = self.invoke("--client", "muse", "--package", "house-style", "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("not installable in Muse", err)

        write_executable(
            self.bin,
            "grok",
            '{\n'
            '  printf "CMD"\n'
            '  printf " %s" "$0" "$@"\n'
            '  printf "\\nEND\\n"\n'
            '} >> "$ARGV_LOG"\n'
            "exit 7\n",
        )
        code, out, err = self.invoke(
            "--client", "grok,opencode", "--package", "voice", "--execute"
        )
        self.assertEqual(code, 1)
        self.assertIn("grok", err)
        voice = self.home / ".config/opencode/skills/voice"
        self.assertTrue(voice.is_symlink(), out)
        self.assertEqual(
            voice.resolve(), (self.catalog / "plugins/voice/skills/voice").resolve()
        )

    def test_multi_client_check_reads_each_named_client(self) -> None:
        self._seed_grok_catalog("voice", "unifi")
        write_json(
            self.home
            / ".cursor/plugins/marketplaces/github.com/infiquetra/infiquetra-agent-plugins/checkout/.claude-plugin/marketplace.json",
            {"plugins": [{"name": "voice"}, {"name": "unifi"}]},
        )
        code, out, err = self.invoke("--client", "grok,cursor", "--check")
        self.assertEqual(code, 0, err + out)
        self.assertIn("grok voice installed-from-catalog", out)
        self.assertIn("grok unifi installed-from-catalog", out)
        self.assertIn("cursor voice installed-from-catalog", out)
        self.assertIn("whole-repository", out)
        self.assertNotIn("claude voice", out)
        self.assertLess(out.index("grok voice"), out.index("whole-repository"))

    def test_phase1_subset_touches_only_grok_opencode_and_muse(self) -> None:
        self._seed_grok_catalog("voice", "unifi", "saga")
        opencode_retired = self._plant_retired_skill(
            self.home / ".config" / "opencode" / "skills",
            self.home / ".config" / "opencode" / ".infiquetra-plugins.json",
            installer.OPENCODE_SCHEMA,
        )
        staging = self.catalog / "build" / "muse-marketplace"
        (staging / "plugins" / "saga").mkdir(parents=True)
        (staging / "plugins" / "reviews").mkdir(parents=True)
        (staging / "plugins" / "reviews" / "keep").write_text("keep\n", encoding="utf-8")
        _write_owned_muse_staging(staging, self.catalog, ["saga", "reviews"])
        self.muse_state(
            [self._muse_row("voice"), self._muse_row("unifi")],
            available=["voice", "unifi"],
        )
        agy_voice = self.home / ".gemini/config/plugins/voice"
        agy_voice.mkdir(parents=True)
        (agy_voice / "keep").write_text("personal-agy\n", encoding="utf-8")
        write_json(
            self.home / ".gemini/config/plugins/.infiquetra-install.json",
            {
                "schema": installer.AGY_SCHEMA,
                "packages": {
                    "voice": {"source": str((self.catalog / "plugins/voice").resolve())}
                },
            },
        )
        gemini_link = self._plant_gemini_skill()
        hermes_link = self._plant_retired_skill(
            self.home / ".hermes" / "skills",
            self.home / ".hermes" / ".infiquetra-skills.json",
            installer.HERMES_SCHEMA,
        )
        qwen = self._plant_qwen()
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / "keep").write_text("claude\n", encoding="utf-8")
        self._seed_codex_catalog()
        untouched = [
            self.home / ".claude",
            self.home / ".codex",
            self.home / ".gemini",
            self.home / ".hermes",
            self.home / ".qwen",
        ]
        before = {str(root): self._tree(root) for root in untouched}

        code, out, err = self.invoke(
            "--client", "grok,opencode,muse", "--prune-retired", "--execute"
        )
        self.assertEqual(code, 0, err)
        self.assertFalse(opencode_retired.exists())
        self.assertFalse((staging / "plugins" / "saga").exists())
        self.assertEqual((staging / "plugins" / "reviews" / "keep").read_text(), "keep\n")
        self.assertIn(self.command("grok", "plugin", "uninstall", "saga", "--confirm"), out)
        self.assertIn(self.command("grok", "plugin", "uninstall", "voice", "--confirm"), out)
        self.assertIn(f"muse: remove: {staging / 'plugins' / 'saga'}", out)
        for root in untouched:
            self.assertEqual(self._tree(root), before[str(root)], str(root))
        self.assertTrue(agy_voice.is_dir())
        self.assertTrue(gemini_link.is_symlink())
        self.assertTrue(hermes_link.is_symlink())
        self.assertTrue(qwen.is_dir())

        self._seed_grok_catalog("unifi")
        code, out, err = self.invoke("--client", "grok,opencode,muse", "--execute")
        self.assertEqual(code, 0, err)
        alias = muse_cli.MUSE_CATALOG_MARKETPLACE_ALIAS
        self.assertIn(
            self.command(
                "grok",
                "plugin",
                "install",
                str((self.catalog / "plugins" / "voice").resolve()),
                "--trust",
            ),
            out,
        )
        self.assertIn(self.command("muse", "plugins", "marketplace", "update", alias), out)
        self.assertIn(self.command("muse", "plugins", "install", f"voice@{alias}"), out)
        self.assertIn(self.command("muse", "plugins", "install", f"unifi@{alias}"), out)
        voice = self.home / ".config/opencode/skills/voice"
        self.assertTrue(voice.is_symlink())
        self.assertEqual(
            voice.resolve(), (self.catalog / "plugins/voice/skills/voice").resolve()
        )
        for root in untouched:
            self.assertEqual(self._tree(root), before[str(root)], str(root))

        self._seed_grok_catalog("voice", "unifi")
        code, out, err = self.invoke("--client", "grok,opencode,muse", "--check")
        self.assertEqual(code, 0, err + out)
        self.assertIn("grok voice installed-from-catalog", out)
        self.assertIn("opencode voice installed-from-catalog", out)
        self.assertIn("opencode unifi installed-from-catalog", out)
        self.assertIn("muse voice installed-from-catalog", out)
        self.assertIn("muse unifi installed-from-catalog", out)
        self.assertNotIn("claude voice", out)
        self.assertNotIn("codex voice", out)
        for root in untouched:
            self.assertEqual(self._tree(root), before[str(root)], str(root))
        log = self.logged()
        for name in ("claude", "codex", "agy", "hermes", "cursor"):
            self.assertNotIn(str(self.bin / name), log, name)

    def test_phase2_prunes_retired_targets_and_leaves_phase1(self) -> None:
        self._seed_grok_catalog("voice", "unifi", "saga")
        opencode_retired = self._plant_retired_skill(
            self.home / ".config" / "opencode" / "skills",
            self.home / ".config" / "opencode" / ".infiquetra-plugins.json",
            installer.OPENCODE_SCHEMA,
        )
        (self.home / ".config" / "opencode" / "skills" / "keep.txt").write_text(
            "phase1\n", encoding="utf-8"
        )
        staging = self.catalog / "build" / "muse-marketplace"
        (staging / "plugins" / "saga").mkdir(parents=True)
        (staging / "plugins" / "saga" / "keep").write_text("phase1\n", encoding="utf-8")
        _write_owned_muse_staging(staging, self.catalog, ["saga"])
        (self.home / ".config" / "muse" / "keep").mkdir(parents=True)
        (self.home / ".config" / "muse" / "keep" / "note").write_text("phase1\n", encoding="utf-8")
        qwen = self._plant_qwen()
        (self.home / ".qwen" / "keep.txt").write_text("stay\n", encoding="utf-8")
        gemini_link = self._plant_gemini_skill()
        (self.home / ".gemini" / "keep.txt").write_text("stay\n", encoding="utf-8")
        self._seed_claude_catalog("saga")
        self._seed_codex_catalog("saga")
        plugins = self.home / ".gemini/config/plugins"
        (plugins / "unifi").mkdir(parents=True)
        write_json(
            plugins / ".infiquetra-install.json",
            {
                "schema": installer.AGY_SCHEMA,
                "packages": {
                    "unifi": {"source": str((self.catalog / "plugins/unifi").resolve())}
                },
            },
        )
        hermes_skills = self.home / ".hermes" / "skills"
        self._link_catalog_skill(hermes_skills, "unifi", "unifi-network")
        self._link_catalog_skill(hermes_skills, "unifi", "unifi-protect")
        write_executable(
            self.bin,
            "agy",
            '{\n'
            '  printf "CMD"\n'
            '  printf " %s" "$0" "$@"\n'
            '  printf "\\nEND\\n"\n'
            '} >> "$ARGV_LOG"\n'
            'if [ "$1" = "plugin" ] && [ "$2" = "install" ]; then\n'
            '  mkdir -p "$HOME/.gemini/config/plugins/$(basename "$3")"\n'
            "fi\n"
            "exit 0\n",
        )
        phase1 = [
            self.home / ".grok",
            self.home / ".config" / "opencode",
            self.home / ".config" / "muse",
            staging,
        ]
        before = {str(root): self._tree(root) for root in phase1}
        self.assertTrue(gemini_link.is_symlink())
        self.assertTrue(os.path.lexists(gemini_link))
        self.assertFalse(gemini_link.exists())

        code, out, err = self.invoke(
            "--client",
            "claude,codex,agy,hermes,qwen,gemini",
            "--prune-retired",
            "--execute",
        )
        self.assertEqual(code, 0, err)
        self.assertIn(
            self.command("claude", "plugin", "uninstall", "saga@infiquetra-agent-plugins"),
            out,
        )
        self.assertIn(
            self.command("codex", "plugin", "remove", "saga@infiquetra-agent-plugins"),
            out,
        )
        self.assertFalse(qwen.exists(), out)
        self.assertFalse(gemini_link.is_symlink(), out)
        self.assertFalse(os.path.lexists(gemini_link), out)
        self.assertEqual((self.home / ".qwen" / "keep.txt").read_text(), "stay\n")
        self.assertEqual((self.home / ".gemini" / "keep.txt").read_text(), "stay\n")
        self.assertTrue(opencode_retired.is_symlink())
        self.assertTrue((staging / "plugins" / "saga" / "keep").is_file())
        for root in phase1:
            self.assertEqual(self._tree(root), before[str(root)], str(root))

        code, out, err = self.invoke("--client", "claude,codex,agy,hermes", "--execute")
        self.assertEqual(code, 0, err)
        self.assertIn(
            self.command("claude", "plugin", "install", "voice@infiquetra-agent-plugins"),
            out,
        )
        self.assertIn(
            self.command("claude", "plugin", "install", "unifi@infiquetra-agent-plugins"),
            out,
        )
        self.assertIn(
            self.command("codex", "plugin", "add", "voice@infiquetra-agent-plugins"),
            out,
        )
        self.assertIn(
            self.command("codex", "plugin", "add", "unifi@infiquetra-agent-plugins"),
            out,
        )
        for root in phase1:
            self.assertEqual(self._tree(root), before[str(root)], str(root))
        hermes_voice = hermes_skills / "voice"
        self.assertTrue(hermes_voice.is_symlink())

        self._seed_claude_catalog()
        self._seed_codex_catalog()
        code, out, err = self.invoke("--client", "claude,codex,agy,hermes", "--check")
        self.assertEqual(code, 0, err + out)
        for client in ("claude", "codex", "agy", "hermes"):
            self.assertIn(f"{client} unifi installed-from-catalog", out)
            self.assertIn(f"{client} voice installed-from-catalog", out)
        self.assertNotIn("grok voice", out)
        self.assertNotIn("opencode voice", out)
        self.assertNotIn("muse voice", out)
        for root in phase1:
            self.assertEqual(self._tree(root), before[str(root)], str(root))
        log = self.logged()
        for name in ("grok", "opencode", "muse"):
            self.assertNotIn(str(self.bin / name), log, name)

    def test_all_prune_still_removes_qwen_and_gemini(self) -> None:
        qwen = self._plant_qwen()
        gemini_link = self._plant_gemini_skill()
        self.assertTrue(gemini_link.is_symlink())
        self.assertTrue(os.path.lexists(gemini_link))
        self.assertFalse(gemini_link.exists())
        code, _out, err = self.invoke("--client", "all", "--prune-retired", "--execute")
        self.assertEqual(code, 0, err)
        self.assertFalse(qwen.exists())
        self.assertFalse(gemini_link.is_symlink())
        self.assertFalse(os.path.lexists(gemini_link))

    def test_company_agy_prune_targets_the_company_dir_only(self) -> None:
        company = self.base / "company"
        personal_voice = self.home / ".gemini/config/plugins/voice"
        personal_voice.mkdir(parents=True)
        (personal_voice / "keep").write_text("personal\n", encoding="utf-8")
        write_json(
            self.home / ".gemini/config/plugins/.infiquetra-install.json",
            {
                "schema": installer.AGY_SCHEMA,
                "packages": {
                    "voice": {"source": str((self.catalog / "plugins/voice").resolve())}
                },
            },
        )
        personal_skill = self._plant_gemini_skill()
        company_voice = company / "gemini/config/plugins/voice"
        company_voice.mkdir(parents=True)
        (company_voice / "owned").write_text("company\n", encoding="utf-8")
        write_json(
            company / "gemini/config/plugins/.infiquetra-install.json",
            {
                "schema": installer.AGY_SCHEMA,
                "packages": {
                    "voice": {"source": str((self.catalog / "plugins/voice").resolve())}
                },
            },
        )
        company_skill = self._plant_retired_skill(
            company / "gemini/skills",
            company / "gemini/.infiquetra-skills.json",
            installer.GEMINI_SCHEMA,
        )
        code, out, err = self.invoke(
            "--client",
            "agy",
            "--agy-account",
            "company",
            "--agy-company-home",
            str(company),
            "--prune-retired",
            "--dry-run",
        )
        self.assertEqual(code, 0, err)
        self.assertIn(str(company_voice), out)
        self.assertIn(str(company_skill), out)
        self.assertNotIn(str(personal_voice), out)
        self.assertNotIn(str(personal_skill), out)
        self.assertTrue(company_voice.is_dir())
        self.assertTrue(personal_voice.is_dir())

        code, out, err = self.invoke(
            "--client",
            "agy",
            "--agy-account",
            "company",
            "--agy-company-home",
            str(company),
            "--prune-retired",
            "--execute",
        )
        self.assertEqual(code, 0, err)
        self.assertFalse(company_voice.exists(), out)
        self.assertFalse(company_skill.exists(), out)
        self.assertEqual((personal_voice / "keep").read_text(), "personal\n")
        self.assertTrue(personal_skill.is_symlink())
        company_manifest = json.loads(
            (company / "gemini/config/plugins/.infiquetra-install.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("voice", company_manifest["packages"])
        personal_manifest = json.loads(
            (self.home / ".gemini/config/plugins/.infiquetra-install.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn("voice", personal_manifest["packages"])

    def test_phase1_prune_continues_when_grok_cli_is_missing(self) -> None:
        self._hide_cli("grok")
        self._seed_grok_catalog("saga")
        link = self._plant_retired_skill(
            self.home / ".config" / "opencode" / "skills",
            self.home / ".config" / "opencode" / ".infiquetra-plugins.json",
            installer.OPENCODE_SCHEMA,
        )
        self.assertTrue(link.is_symlink())
        code, out, err = self.invoke(
            "--client", "grok,opencode", "--prune-retired", "--execute"
        )
        self.assertEqual(code, 1, out + err)
        self.assertIn("grok", err)
        self.assertIn("not on PATH", err)
        self.assertIn("opencode: remove:", out)
        self.assertFalse(link.is_symlink())
        self.assertFalse(os.path.lexists(link))

    def test_phase2_prune_continues_when_claude_cli_is_missing(self) -> None:
        self._hide_cli("claude")
        self._seed_claude_catalog("saga")
        qwen = self._plant_qwen()
        gemini_link = self._plant_gemini_skill()
        self.assertTrue(gemini_link.is_symlink())
        self.assertTrue(os.path.lexists(gemini_link))
        self.assertFalse(gemini_link.exists())
        code, out, err = self.invoke(
            "--client", "claude,qwen,gemini", "--prune-retired", "--execute"
        )
        self.assertEqual(code, 1, out + err)
        self.assertIn("claude", err)
        self.assertIn("not on PATH", err)
        self.assertFalse(qwen.exists(), out)
        self.assertFalse(gemini_link.is_symlink(), out)
        self.assertFalse(os.path.lexists(gemini_link), out)

    def _company_argv(self, company: Path, *extra: str) -> tuple[str, ...]:
        return (
            "--client",
            "agy",
            "--agy-account",
            "company",
            "--agy-company-home",
            str(company),
            "--prune-retired",
            *extra,
        )

    def test_company_prune_rejects_symlinked_descendants_into_personal_agy(self) -> None:
        company = self.base / "company"
        personal_plugins = self.home / ".gemini/config/plugins"
        personal_voice = personal_plugins / "voice"
        personal_voice.mkdir(parents=True)
        (personal_voice / "keep").write_text("personal\n", encoding="utf-8")
        personal_manifest = personal_plugins / ".infiquetra-install.json"
        write_json(
            personal_manifest,
            {
                "schema": installer.AGY_SCHEMA,
                "packages": {
                    "voice": {"source": str((self.catalog / "plugins/voice").resolve())}
                },
            },
        )
        personal_manifest_text = personal_manifest.read_text(encoding="utf-8")
        personal_skill = self._plant_gemini_skill()
        personal_target = os.readlink(personal_skill)
        gemini = company / "gemini"
        (gemini / "config").mkdir(parents=True)
        (gemini / "config" / "plugins").symlink_to(personal_plugins)
        (gemini / "skills").symlink_to(self.home / ".gemini" / "skills")

        code, out, err = self.invoke(*self._company_argv(company, "--execute"))
        self.assertEqual(code, 1, out + err)
        self.assertIn("symlink", out + err)
        self.assertEqual((personal_voice / "keep").read_text(encoding="utf-8"), "personal\n")
        self.assertEqual(personal_manifest.read_text(encoding="utf-8"), personal_manifest_text)
        self.assertTrue(personal_skill.is_symlink())
        self.assertEqual(os.readlink(personal_skill), personal_target)
        self.assertTrue((gemini / "config" / "plugins").is_symlink())
        self.assertTrue((gemini / "skills").is_symlink())

    def test_company_prune_rejects_a_symlinked_manifest(self) -> None:
        company = self.base / "company"
        personal_plugins = self.home / ".gemini/config/plugins"
        personal_voice = personal_plugins / "voice"
        personal_voice.mkdir(parents=True)
        (personal_voice / "keep").write_text("personal\n", encoding="utf-8")
        personal_manifest = personal_plugins / ".infiquetra-install.json"
        write_json(
            personal_manifest,
            {
                "schema": installer.AGY_SCHEMA,
                "packages": {
                    "voice": {"source": str((self.catalog / "plugins/voice").resolve())}
                },
            },
        )
        personal_manifest_text = personal_manifest.read_text(encoding="utf-8")
        personal_skill = self._plant_gemini_skill()
        plugins = company / "gemini/config/plugins"
        plugins.mkdir(parents=True)
        (plugins / ".infiquetra-install.json").symlink_to(personal_manifest)
        company_skill = self._plant_retired_skill(
            company / "gemini/skills",
            company / "gemini/.infiquetra-skills.json",
            installer.GEMINI_SCHEMA,
        )
        self.assertTrue(company_skill.is_symlink())

        code, out, err = self.invoke(*self._company_argv(company, "--execute"))
        self.assertEqual(code, 1, out + err)
        self.assertIn("symlink", out + err)
        self.assertEqual(personal_manifest.read_text(encoding="utf-8"), personal_manifest_text)
        self.assertEqual((personal_voice / "keep").read_text(encoding="utf-8"), "personal\n")
        self.assertTrue(personal_skill.is_symlink())
        self.assertFalse(company_skill.is_symlink())
        self.assertFalse(os.path.lexists(company_skill))

    def test_invalid_company_plugin_json_still_prunes_owned_skills(self) -> None:
        company = self.base / "company"
        personal = self.home / ".gemini/config/plugins/keep"
        personal.mkdir(parents=True)
        (personal / "keep").write_text("personal\n", encoding="utf-8")
        manifest = company / "gemini/config/plugins/.infiquetra-install.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("{not json\n", encoding="utf-8")
        company_skill = self._plant_retired_skill(
            company / "gemini/skills",
            company / "gemini/.infiquetra-skills.json",
            installer.GEMINI_SCHEMA,
        )
        self.assertTrue(company_skill.is_symlink())
        self.assertTrue(os.path.lexists(company_skill))

        code, out, err = self.invoke(*self._company_argv(company, "--execute"))
        self.assertEqual(code, 1, out + err)
        self.assertIn("not valid JSON", out + err)
        self.assertIn("agy: remove:", out)
        self.assertFalse(company_skill.is_symlink())
        self.assertFalse(os.path.lexists(company_skill))
        self.assertEqual(manifest.read_text(encoding="utf-8"), "{not json\n")
        self.assertEqual((personal / "keep").read_text(encoding="utf-8"), "personal\n")
