# Port descriptors

One JSON file per portable package, named for the package. It is the only place
package identity, custody, and assessment settings live, and three tools read it:

| Tool | What it takes from the descriptor |
|---|---|
| [`scripts/sync_vendor_source.py`](../scripts/sync_vendor_source.py) | The upstream repository and path, the custody table, and the provenance notes it writes into `PROVENANCE.json` |
| [`scripts/check_compatibility_matrix.py`](../scripts/check_compatibility_matrix.py) | The package root a matrix fingerprint must identify, and the scripts and mutating operations its safety rule is scoped by |
| [`scripts/assess_clients.py`](../scripts/assess_clients.py) | The entrypoints and skill units the assessment invokes, and the credential variable prefixes it strips |

`scripts/port_config.py` is the single authority for the format. There is no
second schema file: a rule written twice is a rule that can disagree with
itself, and [`tests/test_port_config.py`](../tests/test_port_config.py) derives
its expectations from that module rather than restating them.

## Why these live outside `plugins/`

A compatibility matrix binds itself to a fingerprint of the package tree. A
descriptor stored inside the tree it describes would move that fingerprint every
time the tooling's own configuration changed, and invalidate assessment evidence
that is still perfectly true.

## Fields

```jsonc
{
  "schema_version": "5",              // refused rather than read with assumed defaults
  "package": "unifi",                 // must equal the file name
  "package_root": "plugins/unifi",    // must be plugins/<package>
  "package_manifest": "plugin.json",  // optional; this is the default

  // Optional. Schema version 5. Absent means no tier is declared, which the
  // installer treats as outside the lean default. `full` is required when the
  // object is present. `lean` marks the focused seat (reviews, plan,
  // investigate). Which harness is which tier is schemas/harness-installation.json.
  "installation": {
    "tiers": ["full", "lean"]
  },

  // `source` and `custody` are optional *together* (schema version 4). Both
  // present: the package is derived from an upstream pin. Both absent: the
  // package is authored in this repository. Either one alone is refused.
  "source": {
    "repository": "https://github.com/...",   // required
    "package_path": "plugins/unifi",          // required; path inside the upstream repo
    "manifest_path": ".claude-plugin/plugin.json",  // optional; input to relocate-claude-manifest
    "client_extension_dir": "com.infiquetra.claude", // required by client_byte_copies and by manifest_path

    // The four fields below are optional and additive. See "Bare Agent Skills
    // upstreams" for what each one does.
    "layout": "claude-plugin",       // or "agent-skills"; "claude-plugin" is the default
    "pinned_version": "1.4.0",       // recorded when the upstream has no manifest version
    "included_prefixes": {           // agent-skills only: upstream path -> portable path
      "wear/wear-compose-m3": "skills/wear-compose-m3"
    },
    "semver_pins": {                 // npm package -> exact version, read by the pinning rules
      "@playwright/cli": "0.1.1"
    }
  },

  // Every upstream path falls in exactly one class. A path in two is refused,
  // and a path in none stops a synchronization rather than being dropped.
  "custody": {
    "byte_copies": [],                 // identical to source; digest must match exactly
    "entrypoint_transforms": [         // rewritten by a versioned rule; keeps its path
      { "path": "scripts/example.py", "rule": "resolve-bundled-fleet-module" }
    ],
    "client_byte_copies": [],          // byte copies under the client extension directory
    "superseded_by_target_owned": [],  // upstream path this package replaces; never copied
    "dropped_from_source": []          // not carried; needs provenance.dropped_reason
  },

  // Closed against unknown keys, like every object here. Each safety field
  // must be stated: absent, every one of them fails open.
  "assessment": {
    "credential_prefixes": [],   // variables stripped from every assessment subprocess
    "package_scripts": [],       // scopes the mutating-operation rule to this package
    "mutating_operations": [],   // the package's own classification of what writes
    "entrypoints": [],           // executables the assessment invokes (see below)
    "skill_units": [],           // unit directories skill-scoped clients install
    "declared_none": []          // safety fields this package deliberately leaves empty
  },

  "provenance": {
    "notes": [],           // written verbatim into PROVENANCE.json
    "dropped_reason": ""   // recorded against every dropped_from_source path
  }
}
```

## Why every object is closed, and every safety field is stated

An unknown key in a descriptor is not a syntax error. It is a setting that
silently did not take effect, and the cost is asymmetric: `credential_prefix`
instead of `credential_prefixes` reads as "strip nothing", and the run that finds
out is the one that hands the operator's real credentials to ten clients. So
every object refuses keys it does not define.

The four fields under `assessment` marked as safety declarations fail *open* when
absent, each in its own way:

| Field | What an empty value means |
|---|---|
| `credential_prefixes` | no variable is stripped from any assessment subprocess |
| `package_scripts` | the mutating-operation rule matches no command, so every command passes |
| `mutating_operations` | the same rule has no verbs to match |
| `entrypoints` | the assessment invokes nothing, and a package can be called compatible without any executable having run |

Every path in `entrypoints` must name a file the package actually carries.
`scripts/check_repo.py` and the harness both refuse one that does not: left to
run, the interpreter exits non-zero on a missing file and the row is graded as a
package failure — charging a descriptor typo to the package.

Each must be stated. A package for which one is genuinely empty names it in
`declared_none` — a decision a reader can see, and one a typo cannot produce.

## Installation tiers (schema version 5)

`installation.explicit_only_skills` optionally lists unique names of directories
under the package's `skills/`. These skills remain available by name. Claude
reads `disable-model-invocation: true` from their frontmatter and Codex reads
the policy generated by `scripts/sync_codex_packaging.py`. Repository scope and
explicit invocation are independent settings.

`installation.tiers` names which harness tiers install the package. The object
is optional. When it is present, `full` is required, and `lean` is added only
for the focused seat. The harness map, including which clients are retired, is
`schemas/harness-installation.json`. OpenCode and Hermes are full-tier clients
in that map. A descriptor that omits `installation` declares no tier.

`installation.scope` defaults to `global`. A package with scope `repo` must
declare a non-empty `installation.target_repos` list of unique GitHub
`owner/repo` names. Only repo-scoped packages may declare this field.

## Derived and authored packages (schema version 4)

A descriptor describes a package in one of two modes, and says which by what it
states:

| Mode | `source` | `custody` | What the package is |
|---|---|---|---|
| derived | present | present | Every byte comes from one upstream pin, classified exactly once |
| authored | absent | absent | The package is written and maintained in this repository |

The two fields are optional as a pair and never singly. `source` without
`custody` is a synchronization with no classification table; `custody` without
`source` classifies paths in a repository nobody named. Either one alone is
refused rather than half-read.

`assessment` stays mandatory in both modes, with every safety field still
stated. Custody moving into this repository changes where a package's bytes
come from; it does not change what an assessment must strip, scope, or invoke,
and a safety field that fails open fails open just as hard for source authored
here. `provenance` is optional in both modes and carries nothing an authored
package needs: there is no upstream tree for a path to be left behind in, so
`dropped_reason` is not required of one.

`port_config.PortConfig.is_authored` is the question a tool asks. In authored
mode `source` and `custody` are `None` rather than empty objects, deliberately:
[`scripts/sync_vendor_source.py`](../scripts/sync_vendor_source.py) refuses an
authored descriptor outright, and a tool that reaches for a custody table
without asking first fails loudly instead of reading the emptiness as "nothing
to classify" and planning the deletion of every managed path in the only copy
of the package that exists.
[`scripts/check_repo.py`](../scripts/check_repo.py),
[`scripts/assess_clients.py`](../scripts/assess_clients.py), and
[`scripts/check_compatibility_matrix.py`](../scripts/check_compatibility_matrix.py)
read identity and assessment only, so all three validate an authored descriptor
unchanged.

A package is brought under this repository's custody once, by
[`scripts/import_vendor_package.py`](../scripts/import_vendor_package.py), and
is edited in place afterwards. Version 3 is not accepted: the three committed
descriptors migrated in the same commit that bumped the version.

## Transform-rule selection is explicit (schema version 3)

Schema version 2 carried `custody.entrypoint_transforms` as bare path strings:
the synchronization tool had one rewriting rule and applied it to every one of
them. With more than one rule in play that stops being a selection — it is a
default. Version 3 makes every entry an object stating both fields:

```jsonc
{ "path": "scripts/example.py", "rule": "resolve-bundled-fleet-module" }
```

`path` keeps its upstream-relative path through synchronization; `rule` names
the versioned rule the synchronization tool applies to it. Both fields are
required and the entry object is closed like every other object here: a bare
path string is the version-2 shape, an entry with no rule name would be read
with an assumed default, and both are refused. The names a descriptor may use
are the synchronization tool's `TRANSFORM_RULES` registry —
`relocate-claude-manifest` is never selected this way (the client manifest
always relocates under it); the selectable rules are the
`resolve-bundled-fleet-module` family (`resolve-bundled-fleet-module`,
`resolve-bundled-fleet-module-split`, `resolve-bundled-fleet-module-guarded`),
`normalize-skill-frontmatter`, the four third-party skill rules described under
"Bare Agent Skills upstreams" (`pin-npx-package-version`,
`normalize-agent-skill-frontmatter`, `trim-skill-to-line-budget`, and
`normalize-vendor-skill`), and `resolve-package-root-marker` — whose
per-file site-count table is keyed by package name, so a second package that
selects it extends the table with its own slice rather than editing
mission-control's, and every path key must be unique across all packages'
slices (the transform resolves its row by path alone, so a duplicate key is
refused as an ambiguous table, never guessed). A name the tool does not implement is
refused at synchronization, never matched by a fallback. Version 2 is not
accepted: both descriptors migrated in the same commit that bumped the
version. Selection lives in the descriptor rather than a script-internal
registry because AGENTS.md places porting-tool package configuration in the
descriptor, never as a constant inside a script.

## Bare Agent Skills upstreams

Many third-party repositories publish skills as plain directories, with no
Claude plugin manifest and sometimes at the root of the repository. Four
optional `source` fields describe that shape. All four are additive within
schema version 5: a descriptor that states none of them reads exactly as it did
before.

| Field | What it does |
|---|---|
| `layout` | `claude-plugin` (the default) or `agent-skills`. Any other value is refused. |
| `pinned_version` | The version written to `PROVENANCE.json` when the upstream has no manifest to read one from. |
| `included_prefixes` | `agent-skills` only. Maps an upstream file or directory, relative to `package_path`, to the portable path it lands at. |
| `semver_pins` | Maps an npm package name to one exact version. The pinning rules replace an `@latest` tag with it. |

`package_path` may be `"."`, the upstream repository root, only in the
`agent-skills` layout.

When `included_prefixes` is stated, the synchronization reads only upstream
paths under one of its keys. A skill added upstream outside every key is never
read, so it neither stops a synchronization nor arrives uninvited. Every path
under a key still needs a custody assignment, exactly as before, and the custody
table names each one by its upstream path. The portable path is the upstream
path with its key replaced by the mapped value; `PROVENANCE.json` records the
true upstream path beside it. Client byte copies are not remapped: they keep
their upstream path under the client extension directory.

The validator refuses an empty `included_prefixes` object, a key or value that
is absolute, contains `..`, or is not in canonical form (a leading `./`, a
trailing `/`), two keys where one contains the other, and two values where one
contains the other. A key that matches nothing at the pinned commit stops the
synchronization.

No upstream file may land on a path the package owns outright: the package
manifest (`package_manifest`, normally `plugin.json`),
`.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, or `PROVENANCE.json`.
The synchronization stops rather than write over one, in either layout and
without regard to letter case, because a file it writes is recorded as upstream
custody and would replace the package's own manifest. An upstream file of that
name belongs under `superseded_by_target_owned` or `dropped_from_source`, or is
mapped to another portable path.

The recorded version comes from `pinned_version` when the layout is
`agent-skills` and no `manifest_path` is named. Otherwise the upstream manifest
is read first, and `pinned_version` is used only when the pinned commit does not
hold that file or the file states no version. With neither, the synchronization
stops.

Four transform rules prepare a third-party skill document. Each is selected per
path under `custody.entrypoint_transforms`, like every other rule:

| Rule | What it does |
|---|---|
| `pin-npx-package-version` | Rewrites `npx`, `npx -y`, `pnpx`, and `npm install -g` package specs from `@latest` to the `semver_pins` version. `latest` is matched as a whole tag, so another registry tag such as `@latest.beta` or `@latest-rc` is left alone. Stops when a matched package has no pin, when the file has nothing to pin, or when an `@latest` spec remains beside a package runner in a shape the rule does not describe. |
| `normalize-agent-skill-frontmatter` | Moves every top-level frontmatter key other than `name`, `description`, `license`, `metadata`, and `disable-model-invocation` under `metadata`, sets `name` to the portable skill directory, and sets `disable-model-invocation: true` for a skill listed in `installation.explicit_only_skills`. Two moved keys are renamed: `allowed-tools` becomes `metadata.upstream-allowed-tools`, so a derived skill never grants itself tools, and `compatibility` becomes `metadata.upstream-compatibility`, so an upstream list of supported clients is never read as this catalog's Python floor. |
| `trim-skill-to-line-budget` | Cuts a document over the 400-line skill budget at a heading boundary and appends a footer naming the upstream repository and path. A pinned install command the cut removed is listed in the footer once and whole, arguments included: the full line of a fenced code block, the full inline code span, or, in running text, from the invocation to the end of the line. |
| `normalize-vendor-skill` | Applies the three rules above in that order. This is the rule a third-party `SKILL.md` normally selects, because a descriptor names one rule per path. Inside it, a file with no install command passes the pinning step unchanged. |

`installation.explicit_only_skills` is validated against skill directories that
already exist in the package. A new derived package therefore synchronizes once
without the list, then adds the list and synchronizes again; the second run
rewrites each listed skill's frontmatter.

### What the repository gate does not judge in upstream text

Third-party prose fails three of [`scripts/check_repo.py`](../scripts/check_repo.py)'s
checks for reasons nobody here can repair, because the bytes may not be edited:

- the Markdown link check, which reads Swift's grammar-agreement syntax (bracketed
  text followed by `inflect: true` in parentheses) as a link, and reports a link
  to an upstream file this package did not carry;
- the credential *assignment* heuristic, which reads a documentation example such
  as `password=...` as a credential;
- the home directory check, which reports an example path.

Those three skip a file only when all of this holds: the package's port
descriptor is a derived one; its `PROVENANCE.json` classifies the file
`upstream-byte-copy` or `deterministic-transform`; exactly one entry names it;
the file still has the digest that entry records; and neither the file, the
manifest, nor any directory above them inside the repository is a symbolic link.
Edit the file and it is checked like any other. A `target-owned` file, such as
the package's `README.md`, is always checked in full, and so is every file of an
authored package, even one that still carries a provenance manifest from before
its custody moved here.

Every file, upstream or not, is still refused when it carries a literal
credential format (a provider key, a token, a private key block), and still
passes through the provenance, skill frontmatter, and module source checks. The
gate proves a file has not changed since its manifest was written;
`sync_vendor_source.py --check` against the pinned commit is what proves the
manifest matches upstream.

## Entrypoints are declared, not inferred from custody

`assessment.entrypoints` lists the package's executables, package-relative, and
is deliberately independent of the `custody` table. What makes a file executable
is that the package says it is; how its bytes were obtained is a separate
question. Reading entrypoints out of `custody.entrypoint_transforms` meant a
package whose executable is an upstream byte copy or target-owned source had no
assessable entrypoint at all — the harness only ever worked for one custody
layout.

## Adding a package

A derived package, which keeps its upstream pin:

```bash
$EDITOR ports/<package>.json
python3 scripts/check_repo.py                 # validates every descriptor
python3 scripts/sync_vendor_source.py --package <package> --source PATH --commit SHA --check
python3 scripts/assess_clients.py --package <package>          # prints the plan, runs nothing
```

An authored package, which is imported from an upstream once and maintained
here afterwards:

```bash
python3 scripts/import_vendor_package.py --package <package> --source PATH --commit SHA --dry-run
python3 scripts/import_vendor_package.py --package <package> --source PATH --commit SHA
python3 scripts/sync_marketplace.py           # the package is now Claude-installable
$EDITOR ports/<package>.json                  # identity and assessment; no source, no custody
python3 scripts/check_repo.py
python3 scripts/assess_clients.py --package <package>
```

`sync_vendor_source.py` refuses an authored descriptor: there is no upstream
revision to synchronize from and no custody table to classify against.
