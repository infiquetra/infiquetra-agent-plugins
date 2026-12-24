"""Enforced closeout: multi-harness upgrade, prune, and standalone execution.

The synthetic home, XDG directories, and client binaries all live under the
test temporary directory. Client names on PATH are hermetic shims. Nothing in
this module reads or writes the operator's real home.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import tomllib
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import check_repo  # noqa: E402
import install_client as installer  # noqa: E402
import sync_marketplace  # noqa: E402


BASE_COMMIT = "5550acfbc3ffe1eaf2016c17b007c98e80fb46dc"
FORMULA_SHA256 = "528540c6958cf628d5cdf3ea44dc7fff45c16862ad11412c56a945ceb7e4e839"
SCHEMA_SHA256 = "a505807b505fbb65f98c58f36375256dd99b7afb2e7f3346bac9f79a9b90acd8"
LEAN_PACKAGES = ("reviews", "plan", "investigate", "verify")
EXPECTED_FULL_PACKAGES = frozenset(
    {
        "reviews",
        "plan",
        "strategy",
        "ideate",
        "brainstorm",
        "investigate",
        "mission-control",
        "deploy",
        "agent-launcher",
        "apple-delivery",
        "hermod-qa",
        "verify",
    }
)
EXPECTED_LEAN_PACKAGES = frozenset(LEAN_PACKAGES)
FULL_CLIENTS = ("claude", "agy", "codex", "opencode", "hermes")
LEAN_CLIENTS = ("cursor", "muse", "grok")
RETIRED_MODULES = frozenset(
    {
        "saga",
        "orchestrate",
        "agy",
        "codex",
        "voice",
        "house_style",
        "hermes_profile_evolution",
        "redis_channel",
    }
)
FOREIGN_MARKET = "https://github.com/example/other"
LEGACY_MARKET = "https://github.com/infiquetra/infiquetra-claude-plugins.git"

SHIM_SOURCE = r'''
import json
import os
import shlex
import shutil
import sys
from pathlib import Path

MARKET = "infiquetra-agent-plugins"
ALIAS = MARKET


def home() -> Path:
    return Path(os.environ["HOME"])


def catalog() -> Path:
    return Path(os.environ["CATALOG"])


def log_call() -> None:
    path = os.environ.get("SHIM_LOG")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(shlex.join(sys.argv) + "\n")


def read_json(path: Path, fallback: dict) -> dict:
    if not path.is_file():
        return fallback
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def owned(source: str) -> bool:
    if not source:
        return False
    root = str(catalog())
    if source == root or source.startswith(root + os.sep):
        return True
    lowered = source.lower()
    return (
        "infiquetra/infiquetra-agent-plugins" in lowered
        or "infiquetra/infiquetra-claude-plugins" in lowered
    )


def claude_known() -> Path:
    return home() / ".claude" / "plugins" / "known_marketplaces.json"


def claude_installed() -> Path:
    return home() / ".claude" / "plugins" / "installed_plugins.json"


def claude_settings() -> Path:
    return home() / ".claude" / "settings.json"


def claude_marketplace_add(slug: str) -> None:
    known = read_json(claude_known(), {})
    known[MARKET] = {"source": {"source": "github", "repo": slug}}
    write_json(claude_known(), known)


def claude_enable(plugin_id: str, present: bool) -> None:
    installed = read_json(claude_installed(), {"plugins": {}})
    plugins = installed.setdefault("plugins", {})
    settings = read_json(claude_settings(), {})
    enabled = settings.setdefault("enabledPlugins", {})
    name = plugin_id.split("@", 1)[0]
    cache = home() / ".claude" / "plugins" / "cache" / MARKET / name
    if present:
        plugins[plugin_id] = [{"version": "0.0.0"}]
        enabled[plugin_id] = True
        target = catalog() / "plugins" / name
        if target.is_dir():
            if cache.is_symlink():
                cache.unlink()
            if not cache.exists():
                cache.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(target, cache, symlinks=False)
    else:
        plugins.pop(plugin_id, None)
        enabled.pop(plugin_id, None)
        if cache.is_symlink():
            cache.unlink()
        elif cache.is_dir():
            shutil.rmtree(cache)
    write_json(claude_installed(), installed)
    write_json(claude_settings(), settings)


def load_codex() -> list[tuple[str, list[str]]]:
    path = home() / ".codex" / "config.toml"
    if not path.is_file():
        return []
    tables: list[tuple[str, list[str]]] = []
    header: str | None = None
    body: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            if header is not None:
                tables.append((header, body))
            header = line[1:-1].strip()
            body = []
            continue
        if header is not None and line:
            body.append(line)
    if header is not None:
        tables.append((header, body))
    return tables


def dump_codex(tables: list[tuple[str, list[str]]]) -> None:
    path = home() / ".codex" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for header, body in tables:
        lines.append("[" + header + "]")
        lines.extend(body)
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def codex_marketplace_add(source: str) -> None:
    header = "marketplaces." + MARKET
    tables = [(name, body) for name, body in load_codex() if name != header]
    tables.append((header, ['source = "' + source + '"']))
    dump_codex(tables)


def codex_plugin(plugin_id: str, enabled: bool | None) -> None:
    header = 'plugins."' + plugin_id + '"'
    tables = [(name, body) for name, body in load_codex() if name != header]
    if enabled is not None:
        tables.append((header, ["enabled = " + ("true" if enabled else "false")]))
    dump_codex(tables)


def grok_registry() -> Path:
    return home() / ".grok" / "installed-plugins" / "registry.json"


def grok_source(entry: dict) -> str:
    market = entry.get("marketplace") if isinstance(entry.get("marketplace"), dict) else {}
    source = market.get("source_url_or_path") if isinstance(market, dict) else ""
    if isinstance(source, str) and source:
        return source
    kind = entry.get("kind") if isinstance(entry.get("kind"), dict) else {}
    source = kind.get("source_path") if isinstance(kind, dict) else ""
    return source if isinstance(source, str) else ""


def grok_uninstall(name: str) -> None:
    document = read_json(grok_registry(), {"repos": {}})
    for entry in document.get("repos", {}).values():
        if isinstance(entry, dict) and owned(grok_source(entry)):
            plugins = entry.get("plugins")
            if isinstance(plugins, dict):
                plugins.pop(name, None)
    write_json(grok_registry(), document)


def grok_install(package: str) -> None:
    document = read_json(grok_registry(), {"repos": {}})
    repos = document.setdefault("repos", {})
    chosen = None
    for entry in repos.values():
        if isinstance(entry, dict) and owned(grok_source(entry)):
            chosen = entry
            break
    if chosen is None:
        chosen = {"kind": {"source_path": str(catalog())}, "plugins": {}}
        repos["catalog"] = chosen
    plugins = chosen.setdefault("plugins", {})
    plugins[Path(package).name] = {}
    write_json(grok_registry(), document)


def cursor_add() -> None:
    destination = (
        home()
        / ".cursor"
        / "plugins"
        / "marketplaces"
        / "github.com"
        / "infiquetra"
        / "infiquetra-agent-plugins"
        / ".claude-plugin"
    )
    destination.mkdir(parents=True, exist_ok=True)
    source = catalog() / ".claude-plugin" / "marketplace.json"
    (destination / "marketplace.json").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


def agy_install(package: str) -> None:
    destination = home() / ".gemini" / "config" / "plugins" / Path(package).name
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() or destination.is_symlink():
        return
    os.symlink(package, destination)


def agy_uninstall(name: str) -> None:
    destination = home() / ".gemini" / "config" / "plugins" / name
    if destination.is_symlink() or destination.is_file():
        destination.unlink()
        return
    if not destination.is_dir():
        return
    resolved = destination.resolve()
    root = catalog().resolve()
    if resolved == root or root in resolved.parents:
        raise SystemExit("refusing to delete the catalog through an agy placement")
    import shutil
    shutil.rmtree(destination)


def muse_registry() -> Path:
    return home() / ".local" / "share" / "muse" / "plugins" / "marketplaces.json"


def muse_state() -> Path:
    return home() / ".local" / "share" / "muse" / "e2e-installed.json"


def muse_names() -> list[str]:
    document = read_json(muse_state(), {"installed": []})
    names = document.get("installed", [])
    return [name for name in names if isinstance(name, str)]


def muse_set(names: list[str]) -> None:
    write_json(muse_state(), {"installed": names})


def muse_root() -> Path | None:
    document = read_json(muse_registry(), {"marketplaces": {}})
    entry = document.get("marketplaces", {}).get(ALIAS)
    if not isinstance(entry, dict):
        return None
    source = entry.get("source")
    if isinstance(source, str):
        return Path(source)
    if isinstance(source, dict) and isinstance(source.get("path"), str):
        return Path(source["path"])
    return None


def muse_add(staging: str) -> None:
    document = read_json(muse_registry(), {"marketplaces": {}})
    markets = document.setdefault("marketplaces", {})
    markets[ALIAS] = {"source": {"path": staging}}
    write_json(muse_registry(), document)


def muse_remove_market(alias: str) -> None:
    document = read_json(muse_registry(), {"marketplaces": {}})
    markets = document.setdefault("marketplaces", {})
    markets.pop(alias, None)
    write_json(muse_registry(), document)


def muse_install(plugin_id: str) -> None:
    name = plugin_id.split("@", 1)[0]
    names = muse_names()
    if name not in names:
        names.append(name)
    muse_set(names)


def muse_uninstall(plugin_id: str) -> None:
    name = plugin_id.split("@", 1)[0]
    muse_set([item for item in muse_names() if item != name])


def muse_list() -> None:
    root = muse_root()
    rows = []
    if root is not None:
        for name in muse_names():
            rows.append(
                {
                    "record": {
                        "id": name + "@" + ALIAS,
                        "enabled": True,
                        "source": {
                            "marketplace": ALIAS,
                            "path": str(root / "plugins" / name),
                            "provenance": "marketplace-user-added",
                        },
                    },
                    "valid": True,
                    "diagnostics": [],
                }
            )
    sys.stdout.write(json.dumps({"plugins": rows}) + "\n")


def muse_available() -> None:
    offered = [
        {"name": name, "marketplace": ALIAS}
        for name in muse_names()
    ]
    sys.stdout.write(json.dumps({"available": offered, "skipped": []}) + "\n")


def main() -> int:
    log_call()
    client = Path(sys.argv[0]).name
    args = sys.argv[1:]
    if client == "claude" and args[:3] == ["plugin", "marketplace", "add"] and len(args) == 4:
        claude_marketplace_add(args[3])
        return 0
    if client == "claude" and args[:2] == ["plugin", "install"] and len(args) == 3:
        claude_enable(args[2], True)
        return 0
    if client == "claude" and args[:2] == ["plugin", "uninstall"] and len(args) == 3:
        claude_enable(args[2], False)
        return 0
    if client == "codex" and args[:3] == ["plugin", "marketplace", "add"] and len(args) == 4:
        codex_marketplace_add(args[3])
        return 0
    if client == "codex" and args[:2] == ["plugin", "add"] and len(args) == 3:
        codex_plugin(args[2], True)
        return 0
    if client == "codex" and args[:2] == ["plugin", "remove"] and len(args) == 3:
        codex_plugin(args[2], None)
        return 0
    if client == "cursor-agent" and args[:3] == ["plugin", "marketplace", "add"] and len(args) == 4:
        cursor_add()
        return 0
    if client == "grok" and args[:2] == ["plugin", "install"] and args[-1:] == ["--trust"]:
        grok_install(args[2])
        return 0
    if client == "grok" and args[:2] == ["plugin", "uninstall"] and args[-1:] == ["--confirm"]:
        grok_uninstall(args[2])
        return 0
    if client == "agy" and args[:2] == ["plugin", "install"] and len(args) == 3:
        agy_install(args[2])
        return 0
    if client == "agy" and args[:2] == ["plugin", "uninstall"] and len(args) == 3:
        agy_uninstall(args[2])
        return 0
    if client == "muse" and args == ["plugins", "list", "--json"]:
        muse_list()
        return 0
    if client == "muse" and args == ["plugins", "list", "--available", "--json"]:
        muse_available()
        return 0
    if client == "muse" and args[:3] == ["plugins", "marketplace", "add"] and len(args) == 4:
        muse_add(args[3])
        return 0
    if client == "muse" and args[:3] == ["plugins", "marketplace", "remove"] and len(args) == 4:
        muse_remove_market(args[3])
        return 0
    if client == "muse" and args[:2] == ["plugins", "install"] and len(args) == 3:
        muse_install(args[2])
        return 0
    if client == "muse" and args[:2] == ["plugins", "uninstall"]:
        if len(args) >= 3:
            muse_uninstall(args[2])
        return 0
    sys.stderr.write("unhandled shim command: " + shlex.join(sys.argv) + "\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _chmod_private(path: Path) -> None:
    if path.is_symlink():
        return
    path.chmod(0o755 if path.is_dir() else 0o644)
    if path.is_dir():
        for child in path.iterdir():
            _chmod_private(child)


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o644)


class PostSagaE2ERolloutTest(unittest.TestCase):
    """Upgrade a legacy home, then run the installed skills outside this repo."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._old_umask = os.umask(0o022)
        cls.addClassCleanup(lambda: os.umask(cls._old_umask))
        cls._temporary = tempfile.TemporaryDirectory(prefix="post-saga-e2e-")
        cls.addClassCleanup(cls._temporary.cleanup)
        cls.base = Path(cls._temporary.name)
        cls.home = cls.base / "home"
        cls.home.mkdir()
        cls.bin = cls.base / "bin"
        cls.bin.mkdir()
        cls.shim_log = cls.base / "shim.log"
        cls.empty_gitconfig = cls.base / "empty-gitconfig"
        cls.empty_gitconfig.write_text("", encoding="utf-8")
        cls.repo = REPO.resolve()
        cls.host_git = shutil.which("git")
        if cls.host_git is None:
            raise RuntimeError("git executable is required for E2E rollout tests")
        cls.catalog = cls.base / "catalog"
        cls._copy_catalog()
        cls._staging = cls.catalog / sync_marketplace.MUSE_STAGING_DEFAULT
        packages = installer.discover_packages(cls.catalog)
        cls.active = [p.name for p in installer.selected_packages(
            "claude", packages, cls.catalog, installer.InstallOptions()
        ) if not installer.is_library_package(p)]
        cls.library = [package.name for package in packages if installer.is_library_package(package)]
        cls._install_shims()
        cls._seed_legacy_home()
        env = cls._installer_env()
        cls.prune = cls._invoke(env, "--client", "all", "--prune-retired", "--execute")
        cls.install = cls._invoke(env, "--client", "all", "--execute")
        cls.check = cls._invoke(env, "--client", "all", "--check")

    @classmethod
    def _copy_catalog(cls) -> None:
        cls.catalog.mkdir(parents=True, exist_ok=True)
        ignore = shutil.ignore_patterns("__pycache__", ".pytest_cache", ".git", "build")
        for directory in (".agents", ".claude-plugin", "plugins", "ports", "schemas", "scripts"):
            source = cls.repo / directory
            if source.is_dir():
                shutil.copytree(source, cls.catalog / directory, symlinks=True, ignore=ignore)
        for path in [cls.catalog, *cls.catalog.rglob("*")]:
            if not path.is_symlink():
                path.chmod(path.stat().st_mode & ~0o022)

    @classmethod
    def _install_shims(cls) -> None:
        shim = cls.bin / "harness-shim"
        shim.write_text(f"#!{sys.executable}\n" + SHIM_SOURCE, encoding="utf-8")
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        for name in set(installer.CLIENT_BINARIES.values()):
            link = cls.bin / name
            link.symlink_to(shim)
        (cls.bin / "python3").symlink_to(sys.executable)
        (cls.bin / "git").symlink_to(cls.host_git)

    @classmethod
    def _git_env(cls, env: dict[str, str] | None = None) -> dict[str, str]:
        updated = dict(os.environ if env is None else env)
        updated["GIT_CONFIG_GLOBAL"] = str(cls.empty_gitconfig)
        updated["GIT_CONFIG_SYSTEM"] = os.devnull
        updated["GIT_CONFIG_NOSYSTEM"] = "1"
        updated["GIT_CONFIG_COUNT"] = "1"
        updated["GIT_CONFIG_KEY_0"] = "core.hooksPath"
        updated["GIT_CONFIG_VALUE_0"] = os.devnull
        updated["GIT_OPTIONAL_LOCKS"] = "0"
        return updated

    @classmethod
    def _installer_env(cls) -> dict[str, str]:
        env = cls._git_env()
        env["HOME"] = str(cls.home)
        env["CATALOG"] = str(cls.catalog)
        env["SHIM_LOG"] = str(cls.shim_log)
        env["XDG_CONFIG_HOME"] = str(cls.home / ".config")
        env["XDG_DATA_HOME"] = str(cls.home / ".local" / "share")
        env["XDG_CACHE_HOME"] = str(cls.home / ".cache")
        env["XDG_STATE_HOME"] = str(cls.home / ".local" / "state")
        env["PATH"] = str(cls.bin)
        env.pop("AGY_COMPANY_HOME", None)
        return env

    @classmethod
    def _invoke(cls, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(cls.catalog / "scripts" / "install_client.py"), "--catalog", str(cls.catalog), *args],
            cwd=cls.catalog,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

    @classmethod
    def _seed_legacy_home(cls) -> None:
        catalog = cls.catalog
        retired = installer.RETIRED_PACKAGES
        skills = installer.SAGA_SKILL_NAMES
        cls.foreign_skill = cls.base / "foreign-skill"
        cls.foreign_skill.mkdir()
        (cls.foreign_skill / "SKILL.md").write_text("foreign-skill\n", encoding="utf-8")
        cls.kept_bytes: dict[str, bytes] = {}

        def seed_skill_client(root: Path, manifest: Path, schema: str, kept_name: str) -> None:
            skill_root = root / "skills"
            skill_root.mkdir(parents=True)
            links = []
            for name in skills:
                link = skill_root / name
                link.symlink_to(catalog / "plugins" / "saga" / "skills" / name)
                links.append({"target": str(catalog / "plugins" / "saga" / "skills" / name), "link": str(link)})
            foreign = skill_root / "foreign-notes"
            foreign.symlink_to(cls.foreign_skill)
            links.append({"target": str(cls.foreign_skill), "link": str(foreign)})
            kept = skill_root / "kept-skill"
            kept.mkdir()
            payload = (kept_name + "\n").encode()
            (kept / "KEEP").write_bytes(payload)
            cls.kept_bytes[str(kept / "KEEP")] = payload
            _write_json(manifest, {"schema": schema, "links": links})

        seed_skill_client(
            cls.home / ".config" / "opencode",
            cls.home / ".config" / "opencode" / ".infiquetra-plugins.json",
            installer.OPENCODE_SCHEMA,
            "kept-opencode",
        )
        seed_skill_client(
            cls.home / ".hermes",
            cls.home / ".hermes" / ".infiquetra-skills.json",
            installer.HERMES_SCHEMA,
            "kept-hermes",
        )
        seed_skill_client(
            cls.home / ".config" / "muse",
            cls.home / ".config" / "muse" / ".infiquetra-skills.json",
            installer.MUSE_SCHEMA,
            "kept-muse",
        )

        plugins_root = cls.home / ".gemini" / "config" / "plugins"
        packages = {}
        for name in retired:
            directory = plugins_root / name
            directory.mkdir(parents=True)
            (directory / "owned").write_text("retired\n", encoding="utf-8")
            packages[name] = {"source": str((catalog / "plugins" / name).resolve())}
        foreign_plugin = plugins_root / "foreign-plugin"
        foreign_plugin.mkdir()
        (foreign_plugin / "keep").write_text("foreign-plugin\n", encoding="utf-8")
        cls.kept_bytes[str(foreign_plugin / "keep")] = b"foreign-plugin\n"
        packages["foreign-plugin"] = {"source": FOREIGN_MARKET}
        unsourced = plugins_root / "unsourced-plugin"
        unsourced.mkdir()
        (unsourced / "keep").write_text("unsourced-plugin\n", encoding="utf-8")
        cls.kept_bytes[str(unsourced / "keep")] = b"unsourced-plugin\n"
        _write_json(
            plugins_root / ".infiquetra-install.json",
            {"schema": installer.AGY_SCHEMA, "packages": packages},
        )

        installed = {
            f"{name}@{installer.marketplace_name(catalog)}": [{"version": "0.0.0"}]
            for name in retired
        }
        installed["my-notes@foreign-market"] = [{"version": "9.9.9"}]
        _write_json(
            cls.home / ".claude" / "plugins" / "installed_plugins.json",
            {"plugins": installed},
        )
        _write_json(
            cls.home / ".claude" / "plugins" / "known_marketplaces.json",
            {
                installer.marketplace_name(catalog): {
                    "source": {"source": "github", "repo": installer.CATALOG_SLUG}
                },
                "foreign-market": {"source": {"source": "github", "repo": "example/other"}},
            },
        )
        _write_json(
            cls.home / ".claude" / "settings.json",
            {
                "enabledPlugins": {
                    **{f"{name}@{installer.marketplace_name(catalog)}": True for name in retired},
                    "my-notes@foreign-market": True,
                }
            },
        )

        codex_lines = [
            f"[marketplaces.{installer.marketplace_name(catalog)}]",
            f'source = "{catalog}"',
            "",
            "[marketplaces.foreign]",
            f'source = "{FOREIGN_MARKET}"',
            "",
        ]
        for name in retired:
            codex_lines.extend(
                [f'[plugins."{name}@{installer.marketplace_name(catalog)}"]', "enabled = true", ""]
            )
        codex_lines.extend(['[plugins."my-notes@foreign"]', "enabled = true", ""])
        codex_config = cls.home / ".codex" / "config.toml"
        codex_config.parent.mkdir(parents=True, exist_ok=True)
        codex_config.write_text("\n".join(codex_lines), encoding="utf-8")

        _write_json(
            cls.home / ".grok" / "installed-plugins" / "registry.json",
            {
                "repos": {
                    "owned": {
                        "kind": {"source_path": str(catalog)},
                        "plugins": {name: {} for name in retired},
                    },
                    "foreign": {
                        "marketplace": {"source_url_or_path": FOREIGN_MARKET},
                        "plugins": {"my-notes": {}},
                    },
                }
            },
        )

        legacy_cursor = (
            cls.home
            / ".cursor"
            / "plugins"
            / "marketplaces"
            / "github.com"
            / "infiquetra"
            / "infiquetra-claude-plugins"
        )
        legacy_cursor.mkdir(parents=True)
        (legacy_cursor / "LEGACY").write_text("leave-this-cache\n", encoding="utf-8")
        cls.kept_bytes[str(legacy_cursor / "LEGACY")] = b"leave-this-cache\n"

        staging = cls._staging
        staged_plugins = staging / "plugins"
        for name in retired:
            directory = staged_plugins / name
            directory.mkdir(parents=True)
            (directory / "owned").write_text("staged-retired\n", encoding="utf-8")
        foreign_bundle = staged_plugins / "foreign-bundle"
        foreign_bundle.mkdir(parents=True)
        (foreign_bundle / "keep").write_text("foreign-bundle-keep\n", encoding="utf-8")
        cls.kept_bytes[str(foreign_bundle / "keep")] = b"foreign-bundle-keep\n"
        manifest = staging / ".claude-plugin"
        manifest.mkdir(parents=True, exist_ok=True)
        _write_json(
            manifest / "marketplace.json",
            {
                "plugins": [
                    {"name": name, "source": f"./plugins/{name}"}
                    for name in retired
                ]
            },
        )
        _write_json(
            staging / ".infiquetra-muse-staging",
            {"version": 1, "catalog": str(catalog), "packages": list(retired)},
        )
        _chmod_private(staging)
        _write_json(
            cls.home / ".local" / "share" / "muse" / "plugins" / "marketplaces.json",
            {
                "marketplaces": {
                    "old-claude": {"source": LEGACY_MARKET},
                    "foreign-mkt": {"source": FOREIGN_MARKET},
                }
            },
        )

    def _failure_text(self, completed: subprocess.CompletedProcess[str]) -> str:
        shim = self.shim_log.read_text(encoding="utf-8") if self.shim_log.is_file() else ""
        return f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}\nshim:\n{shim}"

    def test_legacy_home_upgrades_cleanly_with_prune_retired_across_full_and_lean_tiers(self) -> None:
        self.assertEqual(len(installer.RETIRED_PACKAGES), 8)
        self.assertEqual(len(installer.SAGA_SKILL_NAMES), 15)
        self.assertEqual(self.library, ["fleet-core"])
        self.assertEqual(set(self.active), EXPECTED_FULL_PACKAGES)
        self.assertEqual(set(LEAN_PACKAGES), EXPECTED_LEAN_PACKAGES)
        self.assertEqual(self.prune.returncode, 0, self._failure_text(self.prune))
        self.assertEqual(self.install.returncode, 0, self._failure_text(self.install))
        self.assertEqual(self.check.returncode, 0, self._failure_text(self.check))

        live_skills = {
            path.name
            for path in self.catalog.glob("plugins/*/skills/*")
            if path.is_dir() and (path / "SKILL.md").is_file()
        }
        expected_full_skills = {
            path.name
            for package in EXPECTED_FULL_PACKAGES
            for path in (self.catalog / "plugins" / package / "skills").glob("*")
            if path.is_dir() and (path / "SKILL.md").is_file()
        }
        for root in (
            self.home / ".config" / "opencode" / "skills",
            self.home / ".hermes" / "skills",
            self.home / ".config" / "muse" / "skills",
        ):
            for name in installer.SAGA_SKILL_NAMES:
                link = root / name
                if link.is_symlink():
                    self.assertNotIn("/plugins/saga/", os.readlink(link), str(link))
                if name not in live_skills:
                    self.assertFalse(link.exists(), f"{link} still occupies a retired saga skill name")
            for child in root.iterdir():
                if child.is_symlink():
                    target = os.readlink(child)
                    for package in installer.RETIRED_PACKAGES:
                        self.assertNotIn(f"/plugins/{package}/", target, str(child))

        for name in installer.RETIRED_PACKAGES:
            self.assertFalse((self.home / ".gemini" / "config" / "plugins" / name).exists(), name)
            self.assertFalse((self._staging / "plugins" / name).exists(), name)
        self.assertEqual(
            (self.home / ".gemini" / "config" / "plugins" / "foreign-plugin" / "keep").read_bytes(),
            self.kept_bytes[str(self.home / ".gemini" / "config" / "plugins" / "foreign-plugin" / "keep")],
        )
        self.assertEqual(
            (self.home / ".gemini" / "config" / "plugins" / "unsourced-plugin" / "keep").read_bytes(),
            b"unsourced-plugin\n",
        )
        for kept in self.kept_bytes:
            self.assertEqual(Path(kept).read_bytes(), self.kept_bytes[kept], kept)
        self.assertEqual((self.foreign_skill / "SKILL.md").read_text(encoding="utf-8"), "foreign-skill\n")
        for client_root in (self.home / ".config" / "opencode", self.home / ".hermes"):
            foreign = client_root / "skills" / "foreign-notes"
            self.assertTrue(foreign.is_symlink(), str(foreign))
            self.assertEqual(foreign.resolve(), self.foreign_skill.resolve())

        market = installer.marketplace_name(self.catalog)
        # Full-tier: Claude (installed_plugins.json, settings.json, standalone cache dir)
        installed = json.loads(
            (self.home / ".claude" / "plugins" / "installed_plugins.json").read_text(encoding="utf-8")
        )
        claude_settings = json.loads((self.home / ".claude" / "settings.json").read_text(encoding="utf-8"))
        for name in installer.RETIRED_PACKAGES:
            self.assertNotIn(f"{name}@{market}", installed["plugins"])
        self.assertIn("my-notes@foreign-market", installed["plugins"])
        self.assertIn("my-notes@foreign-market", claude_settings["enabledPlugins"])
        self.assertEqual(
            {key.split("@", 1)[0] for key in installed["plugins"] if key.endswith(f"@{market}")},
            EXPECTED_FULL_PACKAGES,
        )
        self.assertEqual(
            {
                key.split("@", 1)[0]
                for key, val in claude_settings["enabledPlugins"].items()
                if key.endswith(f"@{market}") and val is True
            },
            EXPECTED_FULL_PACKAGES,
        )
        claude_cache = self.home / ".claude" / "plugins" / "cache" / market
        self.assertEqual({p.name for p in claude_cache.iterdir()}, EXPECTED_FULL_PACKAGES)
        for p in claude_cache.iterdir():
            self.assertFalse(p.is_symlink(), f"{p} must be a copied cache, not a symlink")

        # Full-tier: Agy (disk dirs + manifest)
        agy_root = self.home / ".gemini" / "config" / "plugins"
        agy_manifest = json.loads((agy_root / ".infiquetra-install.json").read_text(encoding="utf-8"))
        self.assertEqual(
            {p.name for p in agy_root.iterdir()} - {"foreign-plugin", "unsourced-plugin", ".infiquetra-install.json"},
            EXPECTED_FULL_PACKAGES | {"fleet-core"},
        )
        self.assertEqual(set(agy_manifest["packages"]) - {"foreign-plugin"}, EXPECTED_FULL_PACKAGES | {"fleet-core"})

        # Full-tier: Codex (config.toml)
        codex_text = (self.home / ".codex" / "config.toml").read_text(encoding="utf-8")
        for name in installer.RETIRED_PACKAGES:
            self.assertNotIn(f'[plugins."{name}@{market}"]', codex_text)
        codex_doc = tomllib.loads(codex_text)
        self.assertIn("my-notes@foreign", codex_doc["plugins"])
        self.assertEqual(
            {
                key.split("@", 1)[0]
                for key, body in codex_doc["plugins"].items()
                if key.endswith(f"@{market}") and body.get("enabled") is True
            },
            EXPECTED_FULL_PACKAGES | {"fleet-core"},
        )

        # Full-tier: OpenCode & Hermes (skills directories + manifests)
        for root, manifest_name in (
            (self.home / ".config" / "opencode", ".infiquetra-plugins.json"),
            (self.home / ".hermes", ".infiquetra-skills.json"),
        ):
            skills_dir = root / "skills"
            self.assertEqual({p.name for p in skills_dir.iterdir()} - {"foreign-notes", "kept-skill"}, expected_full_skills)
            manifest = json.loads((root / manifest_name).read_text(encoding="utf-8"))
            self.assertEqual(
                {Path(item["link"]).name for item in manifest["links"]} - {"foreign-notes"},
                expected_full_skills,
            )

        # Lean-tier: Grok (registry.json must hold ONLY reviews, plan, investigate)
        grok = json.loads(
            (self.home / ".grok" / "installed-plugins" / "registry.json").read_text(encoding="utf-8")
        )
        owned_plugins = grok["repos"]["owned"]["plugins"]
        for name in installer.RETIRED_PACKAGES:
            self.assertNotIn(name, owned_plugins)
        self.assertEqual(set(owned_plugins), EXPECTED_LEAN_PACKAGES)
        self.assertEqual(set(grok["repos"]), {"owned", "foreign"})
        self.assertEqual(set(grok["repos"]["foreign"]["plugins"]), {"my-notes"})

        # Lean-tier: Muse (staging, marketplace.json, marker, installed state, and clean skills tree)
        muse_markets = json.loads(
            (self.home / ".local" / "share" / "muse" / "plugins" / "marketplaces.json").read_text(
                encoding="utf-8"
            )
        )["marketplaces"]
        self.assertNotIn("old-claude", muse_markets)
        self.assertIn("foreign-mkt", muse_markets)
        muse_installed = json.loads(
            (self.home / ".local" / "share" / "muse" / "e2e-installed.json").read_text(encoding="utf-8")
        )["installed"]
        self.assertEqual(set(muse_installed), EXPECTED_LEAN_PACKAGES)
        self.assertEqual(len(muse_installed), len(EXPECTED_LEAN_PACKAGES))
        self.assertEqual({p.name for p in (self._staging / "plugins").iterdir()} - {"foreign-bundle"}, EXPECTED_LEAN_PACKAGES)
        muse_staged_manifest = json.loads(
            (self._staging / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
        )
        self.assertEqual({entry["name"] for entry in muse_staged_manifest["plugins"]}, EXPECTED_LEAN_PACKAGES)
        muse_marker = json.loads((self._staging / ".infiquetra-muse-staging").read_text(encoding="utf-8"))
        self.assertEqual(set(muse_marker["packages"]), EXPECTED_LEAN_PACKAGES)
        self.assertEqual(
            {p.name for p in (self.home / ".config" / "muse" / "skills").iterdir()},
            {"foreign-notes", "kept-skill"},
        )
        muse_skills_manifest = json.loads(
            (self.home / ".config" / "muse" / ".infiquetra-skills.json").read_text(encoding="utf-8")
        )
        self.assertEqual({Path(item["link"]).name for item in muse_skills_manifest["links"]}, {"foreign-notes"})

        # Lean-tier: Cursor (marketplace manifest registered, no per-package extra installs)
        cursor_manifest = (
            self.home
            / ".cursor"
            / "plugins"
            / "marketplaces"
            / "github.com"
            / "infiquetra"
            / "infiquetra-agent-plugins"
            / ".claude-plugin"
            / "marketplace.json"
        )
        self.assertTrue(cursor_manifest.is_file())
        shim_calls = [shlex.split(line) for line in self.shim_log.read_text(encoding="utf-8").splitlines() if line.strip()]
        grok_installs = {Path(argv[3]).name for argv in shim_calls if Path(argv[0]).name == "grok" and argv[1:3] == ["plugin", "install"]}
        muse_installs = {argv[3].split("@", 1)[0] for argv in shim_calls if Path(argv[0]).name == "muse" and argv[1:3] == ["plugins", "install"]}
        cursor_calls = [argv[1:] for argv in shim_calls if Path(argv[0]).name == "cursor-agent"]
        self.assertEqual(grok_installs, EXPECTED_LEAN_PACKAGES)
        self.assertEqual(muse_installs, EXPECTED_LEAN_PACKAGES)
        self.assertEqual(cursor_calls, [["plugin", "marketplace", "add", installer.CATALOG_GIT_URL]])

        lines = set(self.check.stdout.splitlines())
        for client in installer.CLIENTS:
            for name in ("unifi", "home-lab-ops"):
                self.assertIn(f"{client} {name} not-applicable (repo-scoped)", lines)
        self.assertTrue(any(line.startswith("cursor marketplace whole-repository") for line in lines))
        for client in FULL_CLIENTS:
            for name in self.active:
                self.assertIn(f"{client} {name} installed-from-catalog", lines, client + " " + name)
            self.assertIn(f"{client} fleet-core not-applicable (library)", lines)
        for client in LEAN_CLIENTS:
            for name in LEAN_PACKAGES:
                self.assertIn(f"{client} {name} installed-from-catalog", lines)
            for name in self.active:
                if name not in LEAN_PACKAGES:
                    self.assertIn(f"{client} {name} not-applicable (tier)", lines)
            self.assertIn(f"{client} fleet-core not-applicable (library)", lines)

    @classmethod
    def _install_scanner_stubs(cls, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        script = directory / "scanner-stub.py"
        script.write_text(
            f"#!{sys.executable}\n"
            "import json\n"
            "import sys\n"
            "from pathlib import Path\n"
            "log = Path(__file__).resolve().parent / 'invocations.log'\n"
            "name = Path(sys.argv[0]).name\n"
            "with log.open('a', encoding='utf-8') as handle:\n"
            "    handle.write(json.dumps({'name': name, 'argv': sys.argv[1:]}) + '\\n')\n"
            "versions = {\n"
            "    'semgrep': '1.179.0',\n"
            "    'bandit': '1.9.4',\n"
            "    'pip-audit': '2.10.1',\n"
            "    'gitleaks': '8.24.0',\n"
            "    'osv-scanner': '1.7.0',\n"
            "}\n"
            "if '--version' in sys.argv[1:]:\n"
            "    print(versions.get(name, '1.0.0'))\n"
            "    raise SystemExit(0)\n"
            "payloads = {\n"
            "    'semgrep': '{\"results\":[]}',\n"
            "    'bandit': '{\"results\":[]}',\n"
            "    'gitleaks': '[]',\n"
            "    'osv-scanner': '{\"results\":[]}',\n"
            "    'pip-audit': '{\"dependencies\":[]}',\n"
            "}\n"
            "print(payloads.get(name, '{}'))\n"
            "raise SystemExit(0)\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        for name in ("semgrep", "gitleaks", "osv-scanner", "bandit", "pip-audit"):
            link = directory / name
            if not link.exists():
                link.symlink_to(script)
        for name, target in (("git", cls.host_git), ("python3", sys.executable)):
            link = directory / name
            if not link.exists():
                link.symlink_to(target)
        return directory / "invocations.log"

    def test_installed_reviews_and_plan_execute_standalone_from_opencode_hermes_and_claude_layouts(
        self,
    ) -> None:
        self.assertEqual(self.install.returncode, 0, self._failure_text(self.install))
        target = self.base / "target-repo"
        self._git_repo(target)
        scan_bin = self.base / "scan-bin"
        invocations_log = self._install_scanner_stubs(scan_bin)

        pack_cache = self.home / ".config" / "infiquetra" / "reviews" / "semgrep-rules" / "p--security-audit"
        pack_cache.mkdir(parents=True, exist_ok=True)
        rules_file = pack_cache / "rules.yml"
        rules_file.write_text("rules: []\n", encoding="utf-8")
        hasher = hashlib.sha256()
        hasher.update(b"rules.yml\0")
        hasher.update(rules_file.read_bytes())
        hasher.update(b"\0")
        pack_digest = hasher.hexdigest()
        _write_json(
            self.home / ".config" / "infiquetra" / "reviews" / "machine.json",
            {"rule_caches": {"semgrep-security": pack_digest, "p/security-audit": pack_digest}},
        )

        audit = self.base / "audit"
        audit.mkdir()
        (audit / "sitecustomize.py").write_text(
            textwrap.dedent(
                """\
                import os
                import sys

                _LOG = os.environ.get("IMPORT_AUDIT_LOG", "")
                _FORBIDDEN = {"saga", "orchestrate"}

                def _note(fullname):
                    if not _LOG:
                        return
                    if any(part in _FORBIDDEN for part in fullname.split(".")):
                        with open(_LOG, "a", encoding="utf-8") as handle:
                            handle.write(fullname + "\\n")

                class _Finder:
                    def find_spec(self, fullname, path, target=None):
                        _note(fullname)
                        return None

                sys.meta_path.insert(0, _Finder())
                """
            ),
            encoding="utf-8",
        )
        audit_log = self.base / "imports.log"
        env = self._git_env()
        env["HOME"] = str(self.home)
        env["XDG_CONFIG_HOME"] = str(self.home / ".config")
        env["XDG_DATA_HOME"] = str(self.home / ".local" / "share")
        env["XDG_CACHE_HOME"] = str(self.home / ".cache")
        env["XDG_STATE_HOME"] = str(self.home / ".local" / "state")
        env["PATH"] = str(scan_bin)
        env["PYTHONPATH"] = str(audit)
        env["IMPORT_AUDIT_LOG"] = str(audit_log)
        env["SEMGREP_ENABLE_VERSION_CHECK"] = "0"
        for name in ("TYPESAFE_API_KEY", "TYPESAFE_TRANSPORT", "AGY_COMPANY_HOME"):
            env.pop(name, None)

        profile = self.base / "profile.json"
        profile.write_text(json.dumps({"schema": "repository_profile.v1"}) + "\n", encoding="utf-8")
        builder = self.base / "builder.json"
        builder.write_text(
            json.dumps(
                {
                    "kind": "builder_record",
                    "schema": "review_records.v1",
                    "unit": "U9",
                    "acceptance_criteria": [
                        {"id": "AC-1", "text": "The changed line is reviewed.", "checks": ["line"]}
                    ],
                    "declarations": [],
                    "reasons": [],
                }
            ),
            encoding="utf-8",
        )
        plan = self._complete_plan(target)
        incomplete = target / "docs" / "plans" / "incomplete.md"
        incomplete.write_text("# Draft\n\nTBD\n", encoding="utf-8")
        readme = target / "README.md"
        readme.write_text("# Notes\n", encoding="utf-8")
        doc = target / "docs" / "brainstorms" / "example.md"
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text("A local reader for one committed file.\n", encoding="utf-8")
        base, head = self._revisions(target)
        claude_cache = self.home / ".claude" / "plugins" / "cache" / installer.marketplace_name(self.catalog)

        for layout, roots in self._layouts().items():
            with self.subTest(layout=layout):
                reviews = roots["reviews"]
                plan_script = roots["plan"]
                hook = roots["hook"]
                ideate = roots["ideate"]
                brainstorm = roots["brainstorm"]
                for script in (reviews / "review_command.py", reviews / "security_scan.py", reviews / "lifecycle_review.py", plan_script, hook, ideate, brainstorm):
                    self.assertTrue(script.is_file(), script)
                    self.assertTrue(str(script).startswith(str(self.home)), script)
                    if layout == "claude":
                        resolved = script.resolve()
                        self.assertTrue(str(resolved).startswith(str(self.home.resolve())), resolved)
                        self.assertFalse(str(resolved).startswith(str(self.repo.resolve())), resolved)
                        self.assertFalse(str(resolved).startswith(str(self.catalog.resolve())), resolved)
                if layout == "claude":
                    for pkg in ("reviews", "plan", "ideate", "brainstorm"):
                        self.assertFalse((claude_cache / pkg).is_symlink(), pkg)

                audit_log.write_text("", encoding="utf-8")
                packet = self.base / f"packet-{layout}"
                prepared = self._python(
                    env,
                    reviews / "review_command.py",
                    "prepare",
                    "--repo",
                    str(target),
                    "--base",
                    base,
                    "--head",
                    head,
                    "--profile",
                    str(profile),
                    "--builder-record",
                    str(builder),
                    "--out",
                    str(packet),
                    "--home",
                    str(self.home),
                    cwd=self.base,
                )
                self.assertEqual(prepared.returncode, 0, prepared.stderr)
                self.assertTrue((packet / "grades.json").is_file())
                self.assertNotIn("Traceback", prepared.stderr)

                invocations_log.write_text("", encoding="utf-8")
                scan_out = self.base / f"scan-{layout}"
                scanned = self._python(
                    env,
                    reviews / "security_scan.py",
                    "--repo",
                    str(target),
                    "--output",
                    str(scan_out),
                    cwd=self.base,
                )
                self.assertNotIn("Traceback", scanned.stderr)
                summary_path = scan_out / "summary.json"
                self.assertTrue(summary_path.is_file(), scanned.stderr)
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
                self.assertEqual(scanned.returncode, 0, scanned.stdout + "\n" + scanned.stderr)
                self.assertEqual(summary["exit_code"], 0, summary)
                self.assertEqual(summary["unscanned_submodules"], [])
                degraded_rows = [row for row in summary["rows"] if row["status"] == "degraded"]
                self.assertEqual(degraded_rows, [], summary)
                ran_rows = {row["id"]: row for row in summary["rows"] if row["status"] == "ran"}
                self.assertTrue({"semgrep-security", "semgrep-saga", "gitleaks", "bandit"} <= set(ran_rows), summary)
                self.assertEqual(ran_rows["semgrep-security"]["version"], "1.179.0")
                self.assertEqual(ran_rows["semgrep-saga"]["version"], "1.179.0")
                self.assertEqual(ran_rows["gitleaks"]["version"], "8.24.0")
                self.assertEqual(ran_rows["bandit"]["version"], "1.9.4")
                for row_id in ("semgrep-security", "semgrep-saga", "gitleaks", "bandit"):
                    self.assertEqual(ran_rows[row_id]["counts"], {"blocks": 0, "fix-later": 0, "note": 0})
                summary_md = (scan_out / "summary.md").read_text(encoding="utf-8")
                self.assertIn("Repository security scan", summary_md)
                self.assertIn("Exit status: 0", summary_md)
                self.assertIn("No findings reported", summary_md)
                invoked_tools = {
                    json.loads(line)["name"]
                    for line in invocations_log.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                }
                self.assertTrue({"semgrep", "gitleaks", "bandit"} <= invoked_tools, invoked_tools)

                rubrics = self._python(
                    env,
                    reviews / "lifecycle_review.py",
                    "rubrics",
                    "list-cores",
                    "--phase",
                    "idea",
                    cwd=self.base,
                )
                self.assertEqual(rubrics.returncode, 0, rubrics.stderr)
                self.assertIn("problem_framing", rubrics.stdout)
                extras = self._python(
                    env, reviews / "lifecycle_review.py", "rubrics", "list-extras",
                    "--phase", "issue", "--json", cwd=self.base,
                )
                self.assertEqual(extras.returncode, 0, extras.stderr)
                self.assertEqual(json.loads(extras.stdout), [])
                research = ideate.parents[2] / "deep-research" / "SKILL.md"
                self.assertTrue(research.is_file(), research)

                outside = self._python(
                    env,
                    plan_script,
                    "--root",
                    str(target),
                    str(plan),
                    cwd=self.base,
                )
                self.assertEqual(outside.returncode, 0, outside.stdout + outside.stderr)
                inside = self._python(env, plan_script, str(plan.relative_to(target)), cwd=target)
                self.assertEqual(inside.returncode, 0, inside.stdout + inside.stderr)

                fired = self._hook(env, hook, target, incomplete)
                self.assertEqual(fired.returncode, 0, fired.stderr)
                self.assertIn("additionalContext", fired.stdout)
                self.assertIn("missing section: Summary", fired.stdout)
                silent = self._hook(env, hook, target, readme)
                self.assertEqual(silent.returncode, 0, silent.stderr)
                self.assertEqual(silent.stdout, "")

                for script in (ideate, brainstorm):
                    judged = self._python(env, script, "readiness", "--doc", str(doc), cwd=target)
                    self.assertEqual(judged.returncode, 0, judged.stderr)
                    self.assertNotIn("Traceback", judged.stderr)
                    payload = json.loads(judged.stdout)
                    self.assertEqual(payload.get("judgment"), "readiness")
                    self.assertIs(payload.get("advisory"), True)

                imported = audit_log.read_text(encoding="utf-8")
                self.assertEqual(imported, "", imported)

    def test_zero_retired_package_imports_or_broken_doc_links_remain(self) -> None:
        offenders = self._retired_imports()
        self.assertEqual(offenders, [], "\n".join(offenders))
        self._assert_d2_bytes()
        for script in (
            "bundle_fleet_module.py",
            "sync_marketplace.py",
            "sync_codex_packaging.py",
        ):
            completed = subprocess.run(
                [sys.executable, str(self.repo / "scripts" / script), "--check"],
                cwd=self.repo,
                env=self._git_env(),
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            self.assertEqual(
                completed.returncode,
                0,
                f"{script} --check failed\n{completed.stdout}\n{completed.stderr}",
            )
        broken = self._broken_doc_links()
        self.assertEqual(broken, [], "\n".join(broken))

    @classmethod
    def _layouts(cls) -> dict[str, dict[str, Path]]:
        cache = cls.home / ".claude" / "plugins" / "cache" / "infiquetra-agent-plugins"

        def skill_layout(skills: Path) -> dict[str, Path]:
            code_review = skills / "code-review"
            plan = skills / "plan"
            return {
                "reviews": code_review / ".." / ".." / "scripts",
                "plan": plan / "scripts" / "check_plan.py",
                "hook": plan / ".." / ".." / "com.infiquetra.claude" / "hooks" / "validate_plan_write_hook.py",
                "ideate": skills / "ideate" / "scripts" / "shaping_judgments.py",
                "brainstorm": skills / "brainstorm" / "scripts" / "shaping_judgments.py",
            }

        claude_plan = cache / "plan" / "skills" / "plan"
        return {
            "opencode": skill_layout(cls.home / ".config" / "opencode" / "skills"),
            "hermes": skill_layout(cls.home / ".hermes" / "skills"),
            "claude": {
                "reviews": cache / "reviews" / "scripts",
                "plan": claude_plan / "scripts" / "check_plan.py",
                "hook": cache / "plan" / "com.infiquetra.claude" / "hooks" / "validate_plan_write_hook.py",
                "ideate": cache / "ideate" / "skills" / "ideate" / "scripts" / "shaping_judgments.py",
                "brainstorm": cache / "brainstorm" / "skills" / "brainstorm" / "scripts" / "shaping_judgments.py",
            },
        }

    def _python(self, env: dict[str, str], script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

    def _hook(
        self, env: dict[str, str], hook: Path, root: Path, path: Path
    ) -> subprocess.CompletedProcess[str]:
        payload = json.dumps(
            {"tool_name": "Write", "cwd": str(root), "tool_input": {"file_path": str(path)}}
        )
        return subprocess.run(
            [sys.executable, str(hook)],
            input=payload,
            cwd=self.base,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def _git_repo(self, repo: Path) -> None:
        repo.mkdir()
        git_env = self._git_env()
        git = [
            self.host_git,
            "-c",
            f"core.hooksPath={os.devnull}",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=main",
        ]
        subprocess.run([*git, "init", "-b", "main"], cwd=repo, env=git_env, check=True, capture_output=True)
        subprocess.run([*git, "config", "user.email", "review@example.com"], cwd=repo, env=git_env, check=True, capture_output=True)
        subprocess.run([*git, "config", "user.name", "review"], cwd=repo, env=git_env, check=True, capture_output=True)
        (repo / "src").mkdir()
        (repo / "src" / "app.py").write_text("def changed():\n    return 1\n", encoding="utf-8")
        subprocess.run([*git, "add", "-A"], cwd=repo, env=git_env, check=True, capture_output=True)
        subprocess.run([*git, "commit", "-m", "base"], cwd=repo, env=git_env, check=True, capture_output=True)
        (repo / "src" / "app.py").write_text("def changed():\n    return 2\n", encoding="utf-8")
        subprocess.run([*git, "add", "-A"], cwd=repo, env=git_env, check=True, capture_output=True)
        subprocess.run([*git, "commit", "-m", "head"], cwd=repo, env=git_env, check=True, capture_output=True)

    def _revisions(self, repo: Path) -> tuple[str, str]:
        git_env = self._git_env()
        git = [self.host_git, "-c", f"core.hooksPath={os.devnull}"]
        head = subprocess.run(
            [*git, "rev-parse", "HEAD"], cwd=repo, env=git_env, check=True, capture_output=True, text=True
        ).stdout.strip()
        base = subprocess.run(
            [*git, "rev-parse", "HEAD~1"], cwd=repo, env=git_env, check=True, capture_output=True, text=True
        ).stdout.strip()
        return base, head

    def _complete_plan(self, repo: Path) -> Path:
        (repo / "pkg").mkdir()
        (repo / "pkg" / "reader.py").write_text("reader\n", encoding="utf-8")
        (repo / "pkg" / "test_reader.py").write_text("test\n", encoding="utf-8")
        plan = repo / "docs" / "plans" / "2026-11-19-widget-plan.md"
        plan.parent.mkdir(parents=True, exist_ok=True)
        plan.write_text(
            "\n".join(
                [
                    "# Widget",
                    "",
                    "## Summary",
                    "",
                    "Add a local reader.",
                    "",
                    "## Non-Goals",
                    "",
                    "- No network calls.",
                    "",
                    "## Key Decisions",
                    "",
                    "- **Read from disk:** the input is already a local file.",
                    "",
                    "## Origin Coverage",
                    "",
                    "| Origin ID / Issue AC | Unit # | Proof Type | Anti-Shortcut Invariant |",
                    "| --- | --- | --- | --- |",
                    "| R1 | 1 | unit | An empty file returns an empty list, not an error. |",
                    "",
                    "## Units",
                    "",
                    "### 1. Reader",
                    "",
                    "- **Files:** `pkg/reader.py`, `pkg/widget.py` (new)",
                    "- **Tests:** empty input returns an empty list.",
                    "- **Verify:** `python3 -m unittest pkg/test_reader.py`",
                    "",
                    "## Verification",
                    "",
                    "Run the unit test named in the unit.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return plan

    def _retired_imports(self) -> list[str]:
        offenders: list[str] = []
        roots = [self.repo / "plugins", self.repo / "scripts"]
        for root in roots:
            for path in sorted(root.rglob("*.py")):
                if any(part in check_repo.MODULE_SOURCE_PRUNED_DIRECTORY_NAMES for part in path.parts):
                    continue
                if "__pycache__" in path.parts:
                    continue
                try:
                    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                except SyntaxError as exc:
                    offenders.append(f"{path.relative_to(self.repo)}: {exc}")
                    continue
                for node in ast.walk(tree):
                    modules: list[str] = []
                    if isinstance(node, ast.Import):
                        modules.extend(alias.name for alias in node.names)
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        modules.append(node.module)
                    elif isinstance(node, ast.Call):
                        func = node.func
                        called = isinstance(func, ast.Attribute) and func.attr == "import_module"
                        if called or (isinstance(func, ast.Name) and func.id == "__import__"):
                            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                                modules.append(node.args[0].value)
                    for module in modules:
                        parts = {part.replace("-", "_") for part in module.split(".")}
                        if parts & RETIRED_MODULES:
                            offenders.append(
                                f"{path.relative_to(self.repo)}:{getattr(node, 'lineno', 0)} imports {module}"
                            )
        return offenders

    def _assert_d2_bytes(self) -> None:
        formula = self.repo / "plugins" / "reviews" / "scripts" / "review_formula.py"
        schema = self.repo / "plugins" / "reviews" / "references" / "review-records.schema.json"
        formula_bytes = formula.read_bytes()
        schema_bytes = schema.read_bytes()
        self.assertEqual(hashlib.sha256(formula_bytes).hexdigest(), FORMULA_SHA256)
        self.assertEqual(hashlib.sha256(schema_bytes).hexdigest(), SCHEMA_SHA256)

        git_env = self._git_env()
        git = [self.host_git, "-c", f"core.hooksPath={os.devnull}", "-C", str(self.repo)]
        has_commit = (
            subprocess.run(
                [*git, "cat-file", "-e", f"{BASE_COMMIT}^{{commit}}"],
                env=git_env,
                capture_output=True,
                check=False,
            ).returncode
            == 0
        )
        if not has_commit:
            return

        expected_formula = self.base / "d2-review_formula.py"
        expected_schema = self.base / "d2-review-records.schema.json"
        expected_formula.write_bytes(
            subprocess.check_output(
                [*git, "show", f"{BASE_COMMIT}:plugins/saga/scripts/review_formula.py"],
                env=git_env,
            )
        )
        expected_schema.write_bytes(
            subprocess.check_output(
                [*git, "show", f"{BASE_COMMIT}:plugins/saga/references/review-records.schema.json"],
                env=git_env,
            )
        )
        formula_cmp = subprocess.run(["cmp", str(formula), str(expected_formula)], capture_output=True, check=False)
        schema_cmp = subprocess.run(["cmp", str(schema), str(expected_schema)], capture_output=True, check=False)
        self.assertEqual(formula_cmp.returncode, 0, formula_cmp.stdout + formula_cmp.stderr)
        self.assertEqual(schema_cmp.returncode, 0, schema_cmp.stdout + schema_cmp.stderr)
        self.assertEqual(json.loads(schema_bytes)["$id"], json.loads(expected_schema.read_bytes())["$id"])

    def _broken_doc_links(self) -> list[str]:
        errors: list[str] = []
        roots = [self.repo / "plugins", self.repo / "docs"]
        # The repository gate does not judge links inside verified upstream text,
        # and this walk restates the gate's link check, so it skips the same files.
        upstream = check_repo.verified_upstream_files(self.repo)
        for root in roots:
            for document in sorted(root.rglob("*.md")):
                relative = document.relative_to(self.repo)
                if any(part in check_repo.MODULE_SOURCE_PRUNED_DIRECTORY_NAMES for part in relative.parts):
                    continue
                if relative.as_posix() == "docs/engineering-journal/ARCHIVE.md":
                    continue
                if relative.as_posix() in upstream:
                    continue
                text = document.read_text(encoding="utf-8")
                for match in check_repo.MARKDOWN_LINK.finditer(text):
                    raw = match.group(1).strip()
                    if raw.startswith(check_repo.EXTERNAL_PREFIXES) or raw.startswith("#"):
                        continue
                    target = check_repo._link_target(raw)
                    if not target or "{" in target or "}" in target:
                        continue
                    destination = (document.parent / target).resolve()
                    if not destination.exists():
                        errors.append(f"broken local link in {relative}: {raw}")
        return errors


if __name__ == "__main__":
    unittest.main()
