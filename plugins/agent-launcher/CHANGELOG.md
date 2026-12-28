# Changelog

## [3.5.0] - 2026-12-28

### Added

- Describe `agents --<machine> --attach (codex|agy)`: the interface and microphone on this machine,
  the agent on another one.

The roles library is unchanged and stays at `infiquetra-sdlc` revision `e3c5e78`.

## [3.4.0] - 2026-12-24

### Added

- Add the `Verifier` role prompt, `roles/verifier.md`, and its `outcome-receipt` contract. The
  Verifier comes from another vendor than every builder, reads the builder's account last, and judges
  the merged result against the origin requirements and the issue. The Functional Tester keeps its
  job (#445).

### Changed

- Re-pin every role prompt and the roles index, and regenerate `roles/lifecycle-snapshot.json`, from
  `infiquetra-sdlc` revision `e3c5e78`.

## [3.3.1] - 2026-12-11

### Changed

- Delivery Manager gate and blocker reports now ask one short question and give the operator the
  governing constraint, structured choices with a recommendation, and separate evidence references.
  The roles library follows `infiquetra-sdlc` revision `90bd5aa` (#431).

## [3.3.0] - 2026-12-09

### Added

- Add the Delivery Manager `progress-report` contract to `roles/delivery-manager.md` and `roles/index.json`, documenting `herdr-ops reports write` and `lead-report.v1` wire fields (including conditional `neededInput`, `deploy_go_ahead` target, Job `"local"` host/terminal isolation, and incident open/close lifecycle) and updating the Delivery Manager stop rule to name the gate kind and machine (#429).
- Re-pin the roles library and regenerate `roles/lifecycle-snapshot.json` from `infiquetra-sdlc` revision `e3e2dad`.

## [3.2.0] - 2026-12-02

- Claude Code and Codex now block local macOS desktop and audio commands on operator hosts,
  writes to harness configuration, and destructive infrastructure commands without operator approval.
- The roles library uses software development lifecycle revision `1d2e33e`.

## [3.1.1] - 2026-12-02

- Require explicit skill invocation to start the agent session workflow.
- The role prompts use revision `1d2e33e` of `infiquetra-sdlc`.

## [3.1.0] - 2026-11-29

### Added

- Document `agents --security-audit [--audit-run <dir>]` in `skills/agent-launcher/SKILL.md` for single-engine and dual-engine (`gpt-daybreak-blue-latest` + `claude-opus-5-5`) defensive security audits (#370).
- The roles library stays pinned to SDLC `1d2e33e`.

## [3.0.1] - 2026-11-19

### Changed

- Role prompts follow `references/subagent-presentation-preamble.md` beside the prompt. They no longer send the reader to another repository for that preamble.
- The implementer prompts carry the `builder_record` handoff field and no longer call a writer script.
- The roles library stays pinned to SDLC `1d2e33e`.

## [3.0.0] - 2026-11-19

### Changed

- **Breaking: the package no longer launches sessions (#333).** `launcher.py` keeps `review` and `reviewer-probe`. Session creation is the installed `agents` wrapper (`--workspace`, `--app-machine`, `--crew`) and herdr core (`hc ls`, `hc read`, `hc send`, `hc wait`). `roster.py`, `composer.py`, and the old launch commands are removed. Orchestrate's tests pin a snapshot of the pre-slim package.
- The macOS reviewer sandbox and the Claude `AGENTS.md` screen from 2.0.1 stay in the headless reviewer.
- The roles library stays pinned to SDLC `1d2e33e`.

## [2.0.1] - 2026-11-19

### Fixed

- **The macOS reviewer sandbox denies `/private/var/folders` as well as `/var/folders` (#277).** `reviewer_temp_roots` names both spellings, and `reviewer_work_root` refuses a scratch copy that sits under either one or resolves into one. Linux temp roots stay `/tmp` and `/var/tmp`.
- **The Claude reviewer screens `AGENTS.md` for `@` imports that leave the copy (#277).** Claude Code reads `AGENTS.md` when no `CLAUDE.md` is present and expands those imports. An escaping import withholds the file, as it already does for `CLAUDE.md`.
- The roles library stays pinned to SDLC `1d2e33e`.

## [2.0.0] - 2026-11-16

### Changed

- Re-pin the roles library to SDLC `1d2e33e`: thirteen staffable prompts, updated handoff fields and fixed review rounds; retire lens slicing and the two superseded prompts.

Breaking: this major release replaces the old session transport. Herdr is now herdr core (`hc`, the terminals on each machine) plus the Herdr app (the window), and
old Herdr (`herdr agent|tab|pane|workspace`) is being removed; a session it starts does not appear
in the window. `launcher.py` and `roster.py` now start sessions through the `agents` launcher's
Herdr app path and do everything after that with `hc`. The plan, with its inventory of every old
Herdr call and the decisions below, is `docs/plans/2026-11-10-orchestrate-hc-port-plan.md`.

### Changed

- **Breaking: sessions start in the Herdr app.** `agent_argv` passes `--app --no-focus --task
  --cwd [--workspace]` and no longer passes `--current`, `--herdr` or `--herdr-control-only`. The
  wrapper's result is agent-app's JSON line; its `terminal` (an hc address such as `t7`) becomes
  both `tab_id` and `pane` in the receipt, and the window's own tab id is kept as `app_tab`. A
  result naming another machine's terminal (`mini/t7`) or none at all is a named stop.
- **Breaking: every Herdr call is an `hc` call.** The session list and the ownership snapshot are
  `hc ls --json` (this machine's terminals only; other machines' rows are dropped on read).
  Readiness is one bounded `hc wait`. Screen reads are `hc read --lines N`. Both write doors are
  `hc send`. A close is `hc kill` then `hc rm`; a terminal hc no longer has, or one already
  finished, counts as closed, and an id that is not a terminal on this machine's core (an old
  Herdr tab) is never handed to hc.
- Every `hc` call runs without `HC_TERMINAL_ID` and `HC_SCOPE`. From inside an agent's terminal
  `hc send` otherwise wraps the text in an `<hc from=...>` tag, which stops a leading `/saga:...`
  command being read as a command.
- Ownership is the pre-launch snapshot of this machine's terminal addresses (finished ones
  included). hc never reuses an address, so a terminal absent from it was created by the launch.
- `launcher.py preview` and `launch` refuse unless the dry run reports `backend=herdr-app`, so
  nothing silently lands in old Herdr. `confirm_preview` now takes the requested workspace name.
- The identity preflight reads the agent's own name for itself from hc (`claude-code`, `codex`,
  `antigravity`, `muse` and `opencode`, and the console's name for Grok). Before an agent reports,
  hc shows a shell or a version string instead: that stops an unowned session, as before, and is
  recorded as an unconfirmed kind for a session the launch created.
- The workspace is checked by id: the terminal's `herdr.space` label against the `space` in the
  launcher's result (or, when the result names none, the id `herdr-app ls` gives the one workspace
  of that name). A new terminal's shown name moves while the window adopts it -- "<folder> / 1"
  first, the requested name a few seconds later -- and a name read in that gap closed a session
  that was in the right workspace during the smoke test. The shown name is kept in the receipt as
  `workspace_shown`.
- Each `hc` status is read in its own command's shape: `hc get` prints the Status record
  (`{"app", "state", ...}`, null until the program reports), while `hc ls` rows and `hc wait`
  print the bare word. Roster's status read follows the same rule.
- The input-box guard reads plain text, because `hc read` has no styled form. Any text in the box
  is a staged-input stop, except a placeholder the vendor itself draws in an empty box, matched
  against the whole box: Codex 0.167.1's "Ask Codex to do anything" and "Ask a follow-up
  question", Claude Code 2.1.322's `Try "<example>"` hints, and OpenCode v2.2.7's
  `Ask anything… "<example>"` and shell-mode hints, all read from the installed binaries (the
  parser has no marker for OpenCode's box, so OpenCode writes are sent with an
  `unsupported_vendor` note and never stop on staged input). The receipt records the match as
  `input_box_placeholder`. The placeholder with any
  typed text beside it is still a stop. Found by the smoke test: a redeliver into a Codex session
  refused its own placeholder as staged input.
- `launcher.py redeliver` takes `--vendor`, `--task`, `--cwd` and `--workspace` from the receipt
  when they are not passed, and refuses a `--vendor` the receipt contradicts (exit 2).
- A blocked session refuses a send (hc exit 9) and the launcher never forces it.
- `PANE_WRITE_SECONDS` is 90 (was 30): `hc send` holds a send for up to 60 seconds while a
  person's draft is open.
- A session that reports no status is not sent anything. Claude, Codex, Antigravity and Muse
  report one once they are past their startup screens, so silence after the 30-second readiness
  window means "not ready" (Claude says nothing while its folder-trust question is open, and a
  send's Enter would answer it with its default). The launch stops with "<task> has not reported a
  status after 30 s; a startup question such as folder trust may be open: read it with
  `hc read tN`", leaves the session open, and records `status_reported: false` and
  `prompt_delivered: false` in the receipt; every later write is held to the same rule. Only a
  vendor confirmed never to report a status (`VENDORS_WITHOUT_STATUS`, none today) is sent a line
  without one, after its screen shows no selection menu, and a long task to it is handed over as a
  file. Found by the live smoke test of 2026-11-10, where a prompt answered Claude's trust
  question "No, exit".
- `roster.py` requires `HC_TERMINAL_ID` instead of `HERDR_ENV`, waits on each seat's terminal with
  `hc wait`, reads status with `hc get` and a blocked screen with `hc read`, and records the
  workspace from the receipt's `space`.

### Removed

- `workspace_id_for_name` and every old Herdr call (`herdr agent list|prompt|get|read|wait`,
  `herdr pane read|run|current`, `herdr tab list|close`, `herdr workspace list`).

### Fixed

- The note a no-status send leaves is written once, not once per send: its old text carried the
  note separator, so its de-duplication never matched.

### Tests

- The contract and roster suites fake `hc`, and a package `conftest.py` shadows the host's `hc`
  and `herdr` so a missed stub fails instead of reaching a live terminal.

The roles library is unchanged at infiquetra-sdlc revision `f8d0994`.

## [1.7.3] - 2026-10-14

The roles library moves to infiquetra-sdlc revision `f8d0994` (X1a: the lifecycle records saga's
new review model). The snapshot gains the `targeted_reviewer` role, `implementation-result` gains
the `builder_record` field, and the four review findings descriptions point at saga's finding
record. The plan-reviewer, issue-reviewer, and planner prompts follow the new finding format; the
three implementer prompts name `builder_record`; and a minimal `targeted-reviewer.md` wrapper lands
for C8 to extend.

### Added

- **The Claude reviewer's copy links the packet's npm packages.** When saga's `dependencies.json`
  has a `node` entry that says `installed`, the copy gets a `node_modules` symlink at its root to
  the packet's folder, made before the scratch baseline so it is never a change. The folder is
  allowed back for reading and named in `denyWrite`. When the session's `node` is reached through
  a symlink (a link under home, which the sandbox cannot read), the shell prefix puts node's real
  `bin` first on a sandboxed command's `PATH`; nothing from the packet is ever on a `PATH`.
- **Every sandboxed tool now sees the reviewer's temp folder.** Claude's command string exports
  its own unwritable `TMPDIR` after the prefix sets the reviewer's. The prefix's bash now runs
  that string through `eval` under a one-shot `DEBUG` trap: the first time `TMPDIR` differs from
  the reviewer's folder (right after Claude's export) it sets it back and removes itself. So
  node's `os.tmpdir()`, bun, Go, Rust and `mktemp` write beside the copy, not only Python. The
  trap saves and restores `$_`, and is gone before the reviewer's own command runs, so `$_`,
  `PIPESTATUS` (which any `DEBUG` trap resets on bash 3.2) and exit statuses behave as without the
  prefix. Claude's own `export TMPDIR=...` is overridden. A `TMPDIR` the reviewer's command sets
  itself, by `export TMPDIR=x` or a leading `TMPDIR=x cmd`, is kept. A live run under Claude Code
  2.1.311 showed node and bun importing CommonJS and ESM packages through the link,
  `os.tmpdir()` at the reviewer's folder, and a shell write into the packages denied.
- **Claude's file tools may never write the read-only dependencies.** The reviewer settings deny
  `Edit` (which covers `Write`) on every read-only dependency folder by its real path, and on
  `./node_modules` and `./node_modules/**` in the copy. A live Haiku run found the tools already
  refused a write through the link without these rules (the allow rule `Edit(./**)` does not
  match the resolved packet path); the rules make that explicit.
- **The reviewer's sandboxed `dart` runs the SDK against the packet's pub packages.** When
  saga's `dependencies.json` names an `installed` pub cache inside the packet and the session's
  `PATH` finds a Dart SDK (behind Flutter's `bin/dart` wrapper too), the launcher writes a folder
  beside the copy whose `bin` holds only `dart`, and a writable pub cache in the reviewer's temp
  folder linked to the packet's. The Claude shell prefix gives sandboxed commands that `bin`
  first on `PATH`, `PUB_CACHE`, `DASH__SUPPRESS_ANALYTICS=true` and `PUB_MAX_HTTP_RETRIES=0`; the
  vendor process's own `PATH` never changes. The folder, the packet's cache and the SDK's root are
  allowed back for reading and named in `denyWrite`.
  No Dart is given when the SDK is of another major or minor version than the one that fetched
  the packages, or when its root cannot be allowed back for reading.
  Claude's file tools are also denied the two `hosted` links in that writable pub cache, which
  point into the packet: every read-only path gets the `Edit` deny rule described above.
- **The reviewer's sandboxed `python3` uses the packet's Python packages.** When saga's
  `dependencies.json` names `installed` or `partial` packages inside the packet, and the session's
  `python3` has the recorded major and minor version, the launcher writes a small environment
  beside the copy whose `bin` holds only `python3` and `python`, with `site-packages` linked to the
  packet's folder. The Claude shell prefix puts it first on `PATH`, and sets `VIRTUAL_ENV`, for
  sandboxed commands only; the vendor process's own `PATH` never changes, so nothing a wheel
  installs can stand in for the vendor binary or git. Both folders are allowed back for reading
  and named in `denyWrite`. `VIRTUAL_ENV` joins the variable allow-list; the operator's own value
  is always removed.
- Issue #162: the implementer, standard-repair implementer, and expert-repair implementer prompts
  tell the builder to read `plugins/saga/references/question-banks/policy-questions.json` and store
  one declaration per question with `builder_record.py write` before the build loop.
- **The targeted reviewer, started headless.** `launcher.py review` starts saga's targeted
  reviewer on its staffed vendor with that vendor's normal configuration (instruction files,
  plugins, hooks and the subscription sign-in), in a fresh export of the head commit with no `.git`.
  For Claude it runs `claude -p` with a per-launch `--settings` file that turns on the command
  sandbox and fails closed: writes outside the scratch copy, every temp root, the network and
  credential files are denied, and credential-named environment variables are hidden from
  sandboxed commands. It removes API-key variables, so the session never uses an API key, and
  returns the answer plus a result with the session's usage, the vendor and its version, the
  requested and resolved model, the prompt and schema fingerprints, a fingerprint of the
  instruction files and enabled plugins, and the scratch copy's changes. The reviewed change is
  untrusted, so the copy is written from git's object store (its `.gitattributes` cannot shape
  it) and withholds every `.claude/` directory and `.mcp.json` (Claude would run their hooks and
  servers outside the sandbox) in any letter case, symlinks leaving the copy, and instruction files
  with an `@` import that is not a plain relative path; a head whose paths differ only by case is
  refused, and no export write passes through a symlink; the result lists what was withheld. The launch refuses when user or managed
  settings would widen the sandbox, lists any symlink the session makes apart, which saga's
  check refuses, and counts a file the session writes under `.claude/` as a change. Every other vendor is
  refused by name until it has a sandbox recipe that passes `launcher.py reviewer-probe`, which runs
  the recipe live and checks each denial from outside the session; a probe whose `curl` could
  not run fails rather than passing as a network denial.
- **`roles/targeted-reviewer.md`**, a thin wrapper naming saga's prompt. The roster plans it one
  seat, never one per lens, and leaves it to `launcher.py review` rather than opening a pane.
- **Candidate reviewer recipes for Grok and Muse, admitted only on a live probe (issue #223).**
  `REVIEWER_CANDIDATES` holds recipes that `reviewer-probe` runs and `review` never does. Each
  recipe was built from that CLI's own help: Grok runs headless under a per-launch `strict`-based
  profile, and Muse runs `muse exec` with its sandbox on and `--sandbox-network restricted`. Each
  removes its own API-key variables (`XAI_API_KEY`, `GROK_DEPLOYMENT_KEY`; `META_API_KEY`) and
  withholds its own project files. A candidate reviews only when `REVIEWER_ADMISSIONS` holds a
  complete probe record for its platform and executable. The launcher runs the vendor's native
  binary, never a wrapper script. Its bytes are hashed and compared with the record before anything
  runs it, then copied into the launch directory and checked again, and its version is read from
  that verified copy. Both candidates failed their probes on macOS on 2026-10-11 and stay
  refused; the journal records each failing check.
- **`reviewer-probe` checks more, and can record what it saw (issue #223).** `--record <file>`
  writes the vendor, platform, executable identity, sign-in path and every verdict, with no path
  in it. New checks cover the vendor's own state directory (read and write), its sign-in files,
  a secret exported by shell start-up files (every vendor, Claude included since issue #225), a
  parsed answer and a zero exit.
  `--model` now defaults to the recipe's probe model.

### Changed

- Presentation metadata (author, repository, license, and keywords) now lives in the
  portable `plugin.json`. The Claude manifest keeps `author` and its paths, and no longer
  repeats `repository` or `keywords`.

- The Muse reviewer candidate's probe model is now `muse-wonder-full-1.0`, and its probe record
  was re-recorded live against it. The verdicts are unchanged: the same six checks fail, so Muse
  stays refused as a reviewer.
- **A Claude reviewer launch requires `--max-budget-usd` (issue #223).** `launcher.py review`
  passes the ceiling to `claude -p` and records it as `ceiling_usd` in `result.json`. A Claude
  launch without one, or with an amount that is not a positive figure with at most two decimal
  places, is refused (exit 2) before anything is created. A vendor with no dollar ceiling refuses
  the flag. The probe's own Claude launch carries `REVIEWER_PROBE_CEILING_USD` (1.00). Measured:
  Claude stops at the first turn boundary past the ceiling, so one turn can overshoot it.
- **The probe's network check proves sandbox denial (issue #223).** It now holds only when the
  same address was reachable from outside the session before and after it, and the session's curl
  failed in a way that means the connection never left (6, 7, or 56 with a refused proxy tunnel).
  A timeout, a certificate failure or an offline machine no longer counts as denial.
- **Claude's sandboxed commands no longer see variables exported by shell start-up files (issue
  #225).** The shell around each command read its start-up files before the command ran, and the
  sandbox denies only names the launch environment had, so an export from a start-up file reached
  the code under review. `launcher.py review` now writes a per-launch `CLAUDE_CODE_SHELL_PREFIX`
  beside the copy and names it in `--settings` and the session environment. Inside the sandbox it
  runs each command with only the allow-listed variables, in a bash that reads no start-up file;
  hooks and MCP servers, which run outside the sandbox, keep their environment. It tells the two
  apart by reading a sentinel file the settings deny, so a failed read always filters. The sandbox's
  proxy variables no longer reach commands either; the network stays denied (curl now exits 6). A
  user, local or managed settings file that sets `env.CLAUDE_CODE_SHELL_PREFIX` refuses the launch,
  because managed settings would replace the filter. The Claude probe now makes the start-up check
  too, and the live probe holds all 19 checks.

### Fixed

- **Python's temp files no longer land in the Claude reviewer's scratch copy.** Claude Code
  (seen live on 2.1.311, and in the 2.1.308 executable) exports its own sandbox temp folder as
  `TMPDIR` inside every sandboxed command string, after the shell prefix has set the reviewer's,
  and the reviewer's settings deny writes there. Python's `tempfile` then skipped `TMPDIR` and the denied system
  roots and fell back to the working directory, so a test using pytest's `tmp_path` wrote a
  `pytest-of-<user>/` tree, with `current` symlinks, into the copy, and saga's `finish` refused the
  review. The prefix now also sets `TEMP` and `TMP` to the reviewer's temp folder, which Python
  tries next. This fixes Python only: Node, Go, Rust and `mktemp` read `TMPDIR` alone, so in the
  reviewer sandbox their temp writes still fail (they do not land in the copy); finish's re-run
  gives them a writable `TMPDIR`. A live run under Claude Code 2.1.311 shows `tempfile.gettempdir()` resolving to the
  folder beside the copy and a `tmp_path` test leaving nothing in the copy. As defence in depth,
  `pytest-of-<user>/` is ignored at any depth (it was root only), and a new link inside it counts
  as clutter only when it is one of pytest's own `current` links pointing at a numbered folder
  beside it. Every other link the session makes is still reported.
- `REVIEWER_SCRATCH_IGNORED` covers the tool caches a reviewer's own checks write into the
  scratch copy, so saga's `finish` no longer refuses a review for them (it read each as an added
  file that is not a reproduction test). Added: `.pytest_cache/` at any depth (it was root
  only), `.ruff_cache/`, `.mypy_cache/`, `.hypothesis/`, `.eslintcache` and `*.tsbuildinfo`,
  matched whole at a path boundary. New `REVIEWER_PACKAGE_CACHES` holds the entries other things
  also use, which count only at a package root of the exported copy: `node_modules/.vite/`,
  `node_modules/.cache/`, `coverage/` and `.nyc_output/` (`package.json`), `.coverage` (the root
  of the copy or beside `pyproject.toml`, `setup.py` or `setup.cfg`), `.dart_tool/` and
  `pubspec.lock` (`pubspec.yaml`), `.build/` and `Package.resolved` (`Package.swift`) and
  `cdk.out/` (`cdk.json`). All of it applies to new paths only: a tracked file at one of these
  paths that the session edits or deletes is still a change. A new symlink inside a package
  cache is ignored with it (SwiftPM's `.build/debug`), but a symlink that replaces or retargets
  a tracked path is still listed under `links`. Each entry's reason is in the code comment.
  `ruff`, `mypy`, Dart 3.13 and Swift 6.4 were run to confirm the folders they write. A real file
  beside a cache path, a cache name outside a package root and a symlink elsewhere stay refused.
  No version bump.
- **A Rust reviewer builds offline from the packet's vendored crates (issue #262).** When the
  packet's `dependencies.json` says saga vendored the head's Rust dependencies, and names a plain
  folder inside the packet, `launcher.py review` writes `cargo-home/config.toml` beside the copy
  (read-only; crates.io replaced by the vendored tree; `net.offline = true`) and sets
  `CARGO_HOME` and `CARGO_NET_OFFLINE=true` in place of any operator value. Both names join the
  sandboxed commands' allow-list. Claude's sandbox and Grok's profile read the cargo home and the
  vendored tree, and Claude's `denyWrite` names both. Without vendored crates the cargo home is
  still written, offline and without a replacement, so the reviewer's cargo never looks for
  `~/.cargo`. A new `target/` and a new `Cargo.lock` in the copy are tool clutter, like
  `__pycache__/`; a tracked lock the session changes still counts. `cargo` and `rustc` join the
  toolchain commands. A rustup proxy under `~/.cargo/bin` gets that folder back on its own,
  never `~/.cargo`, which holds cargo's credentials file, plus rustup's `toolchains` and
  `settings.toml` (never the rustup home, which also keeps downloads); `RUSTUP_HOME` is set and
  it and `RUSTUP_TOOLCHAIN` join the allow-list, so a rustup machine (CI's) builds too. Network
  and credential denials are unchanged.
- **A commit's own cargo source replacement no longer outranks the reviewer's (issue #262).** On
  cargo 1.98.1 a `[source.crates-io] replace-with` in the copy's `.cargo/config.toml` outranked
  both `CARGO_HOME`'s configuration and `CARGO_SOURCE_*` variables, so the reviewer's build
  resolved the commit's directory, not the vendored tree. The cargo home now holds `bin/cargo`, a
  shim that runs the cargo found on the session's `PATH` with the home's `config.toml` passed as
  `--config`, which outranks every config file; a rustup `+toolchain` argument stays first. The
  shim's folder comes first on the session's `PATH`, and the probe runs with it in place. The
  vendored source's name now has a random suffix per launch, so the commit cannot name it to
  redefine it or chain it to another source. A cargo called by its absolute path skips the shim.
- **A Claude reviewer's answer comes from structured output, and an unreadable answer leaves
  evidence (issue #248).** `launcher.py review` now passes the request's answer schema to
  `claude -p` as `--json-schema` and reads the answer from the `structured_output` field of
  `--output-format json`; the result records `answer_source` (`structured_output` or
  `final_message`). Without structured output it falls back to the final message: a bare object or
  one whole-message fence as before. A message that only contains an object is never read, because
  the reviewer prompt quotes example objects and a quoted one must not pass for the answer. When no answer can be read
  the final message is kept, cut at 64 KiB, as `final-message.txt` beside `result.json` (never in
  the scratch copy), and the result's `final_message` gives its path, size and whether it was cut.
  Claude Code 2.1.301 refuses a schema that declares the 2020-12 `$schema` URI (`--json-schema is
  not a valid JSON Schema: no schema with key or ref ...`) before the session starts, so the
  launcher drops `$schema` and `$id` from the copy it passes; nothing else changes.
  Grok and Muse accept the new keyword and ignore it.
- **The targeted reviewer's sandbox reads only what the review needs (issue #189).** Claude's
  command sandbox now blocks reads of the whole home directory and allows back only the scratch
  copy, the review packet, and the `bin`, `lib` and `pyvenv.cfg` of the toolchain install `python3`
  or `node` on the session's `PATH` resolves to under home (never the install whole). A path that
  would re-open home, a shared root such as `~/.config`, or a credential path is never allowed back;
  for the copy or packet the launch refuses. The result's `sandbox_reads` names each allowed path
  with its reason. Sandboxed commands receive only the variables on `REVIEWER_ENVIRONMENT_ALLOWED`,
  so a secret in an ordinarily named variable no longer passes, and git is pointed at `/dev/null`
  for its global configuration. The credential path list gains `~/.git-credentials`, `~/.pypirc`,
  `~/.cargo/credentials*`, `~/.terraform.d`, `~/.vault-token`, `~/.config/hub`,
  `~/.local/share/keyrings` and `~/.npmrc`. `reviewer-probe` also checks that a canary planted in
  the home directory is unreadable, that the packet is readable, that a real Python test and git
  run, and that an ordinary-named variable is hidden.

- **A Muse launch no longer stops when Herdr names the session `maki`.** Muse Code is the agent
  Herdr detects as `maki`, so the identity check now accepts either kind for `muse`
  (`HERDR_KIND_ALIASES`, `accepted_herdr_kinds`). Every other vendor still needs Herdr to report its
  own name. Found on 6 October 2026 when two Muse launches for issue #147 stopped with
  "herdr reports agent 'maki', requested 'muse'".

## [1.7.2] - 2026-10-04

Re-pins the roles library to the infiquetra-sdlc revision that requires combined-branch functional testing, and makes roster writes lock-safe.

### Changed

- **The roles library is re-pinned to infiquetra-sdlc revision `e5a2be10`** (issue #97), the merge
  of infiquetra-sdlc#174, which requires functional testing of the combined branch before code
  review. `roles/lifecycle-snapshot.json` is regenerated from the lifecycle at that revision: the
  `implementation-result` contract gains the required field `combined_branch_functional_run`, and
  four field descriptions change. The prompts follow the lifecycle there. The three implementer
  prompts name the new field, and the Initial Implementation Worker's stop rule drops the per-unit
  branch preview for the combined-branch run. The Delivery Manager records the repository's
  declared functional-test environment or its waiver. The Review Controller checks the run before a
  cycle starts. The Planner and the Plan Reviewer carry the run-level waiver rule.
  `test_changelog_names_the_pin` now reads the `[Unreleased]` entry when there is one, because a
  pin move lands there before the release that bumps the version.
- `roster.py` writes the run record's `roster` through saga's `run_record.update` (issue 95): it
  takes the record's lock, re-reads the record and replaces only `roster` on that fresh copy, so a
  unit row or usage entry written since the roster was read survives. With a saga older than issue
  95, which has no `update`, it falls back to the old unlocked write.
- `roster.STAFFING_ROLE_TO_ROLE_ID` is now read at run time by saga's `role_agent_types.py`
  (issue 106); its comment says so. No behaviour changed.

## [1.7.1] - 2026-09-22

1.7.1 — imported from infiquetra-claude-plugins@acc99fe71e25ad8a898eace7033051a7f1c3079e (upstream 1.7.0); authored here from this commit; no provenance manifest from now on.

The roles library is unchanged and still written against infiquetra-sdlc revision `5efc869f`.

### Changed

- Removed the Claude plugin-cache fallback (`~/.claude/plugins/cache/*/agent-launcher/`) from `SKILL.md` and this README. That ladder resolved a Claude install instead of this package. Claude still reaches the scripts through `$CLAUDE_PLUGIN_ROOT/skills/...`, because skills stay at the package root. Every other harness runs `python3 skills/agent-launcher/scripts/launcher.py` from the package root.
- Removed the personal keychain service name and the home-lab Ansible pointer from the skill. Credentials are named only as environment variables.
- The three manifests agree on 1.7.1. The patch bump marks the authored cut of upstream 1.7.0.
- The slug example in `claude_project_slug` and the statusline example in `pane_account_label` use inert names. Account-label behaviour is unchanged: the label is read from the statusline beside whatever `USER` the process has.

### Dropped tests

These came from upstream and their premise is the upstream repository (the Orchestrate plugin beside this one, that repository's journal, or its marketplace), so they are not carried:

- `test_orchestrate_has_no_private_launcher_copy`
- `test_degraded_path_binds_settle_and_review_names`
- `test_orchestrate_subprocess_cli_is_not_the_launcher_cli`
- `test_orchestrate_ingests_this_script`
- `test_orchestrate_sorts_launcher_cache_versions_numerically`
- `test_orchestrate_rejects_a_launcher_below_its_declared_floor`
- `test_orchestrate_declares_agent_launcher_dependency_and_breaking_version`
- `test_shipped_launcher_defines_every_name_orchestrate_requires`
- `test_skill_bound_name_list_matches_required_launcher_names`
- `test_journal_43_pane_citations_are_named_not_reproducible`
- The Orchestrate half of `test_every_pane_write_goes_through_the_one_writer` and `test_forcing_the_guard_off_at_each_write_site_is_observed` (the launcher half stays)
- The journal and Orchestrate assertions inside `test_release_and_journal_record_the_composer_contract` (the changelog, skill, and `composer.py` assertions stay)
- From upstream `tests/test_agent_launcher_plugin.py`, every test whose subject is Orchestrate's install, ingest, floor, or marketplace registration. Kept, rewritten under `plugins/agent-launcher/tests/test_plugin_surface.py`: `test_agent_launcher_packaged_files`, `test_standalone_launcher_missing_composer_is_a_named_stop`, `test_standalone_launcher_broken_composer_is_a_named_stop`. Dropped by name: `test_agent_launcher_metadata_is_marketplace_registered`, `test_installed_layout_names_cache_dirs_from_the_manifest`, `test_orchestrate_declares_agent_launcher_dependency_in_metadata`, `test_orchestrate_skill_matches_the_deferred_floor_failure_contract`, `test_orchestrate_readme_and_command_agree_the_launcher_floor_is_enforced`, `test_orchestrate_skill_states_the_staged_input_recovery_runbook`, `test_installed_orchestrate_roster_fails_fast_without_launcher`, `test_installed_orchestrate_expand_and_go_fail_before_worktree_creation`, `test_installed_orchestrate_with_discoverable_launcher_passes_preflight`, `test_read_only_help_and_roster_survive_a_stale_launcher_while_go_enforces_the_floor`, `test_a_launcher_root_that_lacks_the_bound_names_is_the_named_companion_fault`, `test_missing_composer_is_deferred_and_reported_without_a_traceback`, `test_ingested_launcher_broken_composer_uses_the_same_named_contract`, `test_internal_launcher_failure_uses_the_same_deferred_named_contract`, `test_installed_cache_discovery_selects_and_validates_the_highest_numeric_version`, `test_the_companion_floor_matrix`, `test_plugin_root_discovery_selects_the_highest_numeric_version`, `test_bad_agent_launcher_root_override_exits_with_the_named_message`, `test_malformed_floor_requirements_exit_with_the_named_message`, `test_each_companion_fault_names_its_own_cause_and_remedy`, `test_a_launcher_that_fails_mid_file_binds_nothing`, `test_installed_orchestrate_help_describes_orchestrate`, `test_the_degraded_stub_roster_covers_every_referenced_launcher_name`, `test_the_four_shared_constants_agree_between_orchestrate_and_the_launcher`, `test_every_sibling_plugin_path_goes_through_the_layout_helper`, `test_a_name_only_stub_is_not_a_usable_companion`, `test_a_launcher_root_that_lacks_a_read_path_bound_name_degrades_status`, `test_check_does_not_agree_when_liveness_was_not_performed`, `test_highest_cache_version_that_dropped_a_bound_name_is_not_a_write_companion`, `test_orchestrate_install_sentence_names_the_agent_launcher_floor`, `test_write_gate_comments_name_the_live_write_path`, `test_live_docs_do_not_present_deleted_say_or_used_pane_as_current`.

`tests/test_roster.py` is carried. A test that needs saga's `run_record.py` or Fleet Core's `staffing.json` skips when that file is not in this checkout, because those packages are imported on other branches. It does not fail for their absence.

## [1.7.0] - 2026-09-19

**Bumped from 1.6.0**, the agent-launcher version on the integration branch `origin/parent/1018`
when this card branched; saga's 0.164.0 entry names that same head by commit. The roles library this
helper briefs its sessions from is unchanged and still written against `infiquetra-sdlc` revision
`5efc869f`.

### Added

- `skills/agent-launcher/scripts/roster.py`: the roster helper (issue #1024). `up` reads an issue's
  run record, resolves every role its staffing plan names to a vendor, model, effort and prompt from
  the roles library, and creates one named herdr pane per role **through `launcher.py`**, so every
  pane carries an ownership receipt. `wait` waits for those panes under a caller timeout. `down`
  closes exactly the panes the run record says this helper created, and nothing else.
- A `roster_entry.v1` row per created pane in the run record's `roster` array, carrying the role,
  the pane, tab and workspace identifiers, and the absolute path of the launch receipt that proves
  ownership. The receipts live beside the run record, outside every worktree, so removing a unit's
  worktree cannot strand a pane no one can prove the right to close.
- `--account company|personal` on `up`, because the staffing plan carries tiers and an account is
  not one: without it the helper appends no account flag and the wrapper's own default applies,
  which is the personal account. A staffing row carrying its own `account` overrides the flag for
  that role. Found by running the helper against the live herdr server rather than by reading it.
- `A whole roster from a run record` in `SKILL.md`: the helper's contract, its refusals, and the
  rule that `down` is the only teardown.

### Guards

- `up` is idempotent per role, so re-running it after an interruption repairs the roster rather than
  doubling it; `down` never reads `herdr agent list` to decide what to close, skips any row whose
  ownership receipt is gone or whose `created_by` is not this helper, and refuses the pane it is
  itself running in; a blocked role is reported with its output tail, never answered; every wait
  carries a timeout and takes herdr's own settled-state default; every subcommand refuses outside a
  herdr pane with exit 4; and a staffing role the roles library has no prompt for — `merging-worker`
  is the one that exists today — is a named refusal rather than an invented briefing.

## [1.6.0] - 2026-09-19

### Added

- **A roles library at `roles/`, one reusable prompt per lifecycle role (#1022).** Fourteen prompts plus a README stating the contract each follows: the role and its authority boundary, the inputs it reads from the run record, the handoff contract it posts, and its stop rule. Written in the vocabulary of `infiquetra-sdlc` at revision `5efc869f`, read at that pin with `git show` so a checkout on a moving default branch still serves the pinned documents.
- **Fourteen is the lifecycle's fifteen roles minus the Human Operator**, who is a person rather than a session. The two historical role identifiers are carried in frontmatter rather than in filenames: the Architect's identifier is `orchestrator` and the Delivery Manager's is `controller`.
- **`roles/lens-reviewer.md` carries a shared reviewer half plus one section per lens**, keyed to the fifteen identifiers in the lifecycle's lens catalogue. It states no threshold of its own; the catalogue owns the strictness ladder.
- **`tests/test_roles_library.py`**, which reads the expected role set from the README's map and the lens, contract and role identifiers from the sibling lifecycle checkout when one resolves.

### Notes

- Nothing here spawns, orders, gates or aggregates a role; the roster helper and the run chain consume these prompts later.
- The `team-execution` plugin's 25 agent prompts and two criteria documents were the source material and are unchanged by this release. The README accounts for where each one's substance went.

## [1.5.2] - 2026-09-16

### Changed

- **SKILL.md's bound-name list names `AccountMismatchError` and matches Orchestrate's `REQUIRED_LAUNCHER_NAMES`, including `ComposerState` (#1003).** Removing or renaming one remains a major change that moves Orchestrate's declared floor.

## [1.5.1] - 2026-09-16

### Changed

- **A blank-separated empty marker under a staged draft is a decoy, not an empty live box (#961).** `inspect_composer` walks trailing empty markers and returns the earlier staged inspection when every row between them is blank or another empty decoy. A content row between an echoed prompt and a last empty box still reads empty (CORR-05).
- **The structural pane-write detector reports the enumerated evasion shapes (#972).** `_raw_door_calls` follows argv through lists, tuples, concatenation, assigned constants, f-strings, aliases, keyword `args=`, and `subprocess.run`, plus `._raw` / `._type` and `w.write`. The snippet test drives that helper with no special-case returns.

## [1.5.0] - 2026-09-16

### Changed

- **Composer classification no longer treats a quoted Claude continuation as empty, and an adjacent painted empty marker cannot authorize a write (#1002).** A still-empty Claude box whose next row begins with another vendor glyph is that draft. An immediately adjacent empty marker under a staged block returns the staged inspection. A blank or content row between blocks still lets last-block-wins keep an empty live box empty.
- **`done` is a started session. `redeliver` will not send into one (#1002).** `NEVER_STARTED_STATUSES` is `(None, "idle", "unknown")`. A receipt that already delivered, or that is missing `unit_name`, `pane`, `tab_id`, `owned`, or `agent_name`, is refused at exit 2.
- **`PaneWriter.write` owns both Herdr doors as nested functions; `_raw` and `_type` are gone (#1002).** A failed or timed-out composer read refuses the write. The structural test is a net for enumerated AST shapes, not a proof of impossibility.
- **OpenCode picker options are the effort ladder; the typed-token echo is not session confirmation (#1002).** Notes and stops no longer interpolate scraped tokens. `picker_menu_only` does not write a verified note.
- **`herdr workspace list` is bounded, account labels are read from the visible tail, inspect windows have both a row cap and a 131072-byte cap, and task-file writes refuse symlink escape (#1002).** Empty-box receipts drop a stale `input_box_text_chars`.

## [1.4.0] - 2026-09-02

### Changed

- **Every line that enters a session goes through one door, `PaneWriter.write`, and that
  door owns the inspection (#907).** Both raw Herdr write calls exist only inside the class;
  the OpenCode picker's two keystrokes, each setup slash command, the task, each resend, and
  every prompt Orchestrate sends later are calls on the same writer, which inspects before
  each write from its own record of having written. An uninspected write can no longer be
  introduced by forgetting a flag. `say()` is removed. On an owned OpenCode launch the picker
  opening is the one exempt first write; the variant selection and the task are inspected.
- **`redeliver` retries an undelivered prompt as well as a staged-input stop, refuses by exit
  code, and reads the session's status in the same vocabulary as delivery (#907).** A receipt
  with `prompt_delivered: false` is retryable. Refusals -- an empty `--prompt`, another task's
  receipt, neither retryable marker, no pane -- exit 2 before any Herdr call; a retry whose
  prompt was not observed to be taken exits 1; success exits 0. A session reporting `done`,
  `unknown` or no status has not started and is retried; only a visibly started one is refused.
  The dead `pane_id` alias is gone; the README documents the receipt's key set.
- **The composer parser is handed at most `PANE_INSPECT_MAX_LINES` rows, never a byte cut
  (#907).** A byte cut could land inside the marker row and turn a staged draft into `not_found`.
- **The picker refusal reports the count of options, not the scraped tokens (#907).**
- **The OpenCode variant confirmation records where the token was seen (#907).**
  `variant_confirmed_from` is `session` or `picker_menu_only`; the preflight confirms the
  variant only in the first case.
- **The pane-typing door's timeout names the ambiguity like the prompt door (#907).**
- **The delivery warning names the recovery (#907).**

## [1.3.0] - 2026-09-02

### Added

- **`redeliver` subcommand (#907).** The standalone retry for a staged-input stop. It takes the
  tab, pane and ownership from the receipt the stop wrote and the task from the same flags
  `launch` takes; it refuses a receipt written for another task, one that does not record a
  staged-input stop, or one with no pane; it never runs the wrapper create; and it exits
  nonzero when the prompt was not observed to be taken. Before, the only visible recovery was
  a second `launch`, which created a second session over the first owned tab.

### Changed

- **Every pane write after the first is inspected, whatever the ownership (#907).** The write
  half of the guard predicate now records that the launcher wrote into the session, not which
  door carried the line. Before, a successful `herdr agent prompt` left it false, so an owned
  session's two resends -- and every write of a redelivery -- went out with no composer
  inspection. The rule has one owner, `should_guard_pane_write`, which Orchestrate's later
  senders call too. The 1.2.2 line below describing the resend rule as "unowned or the launcher
  already typed into it" described the defective predicate. *In this release the OpenCode
  picker's two writes sat outside the rule and never set the write flag, so an owned OpenCode
  launch still made three uninspected writes; 1.4.0 closes that by construction.*
- **`redeliver()` refuses a session that has left idle (#907).** It inherits the resend loop's
  own precondition: a working, blocked or gone session may already hold the task, so the retry
  route closes as `prompt_undelivered` for the operator to check instead of risking a second
  delivery.
- **Both pane writes carry a timeout, `PANE_WRITE_SECONDS` (#907).** They were the only Herdr
  calls with no bound. A prompt that times out is a named stop and never falls through to the
  pane door.
- **The composer parser is linear on unterminated OSC sequences, and is handed at most
  `PANE_INSPECT_MAX_CHARS` characters from the tail of the pane (#907).**
- **`say()` and `send()` return nothing; `pane_input_text()` is removed (#907).** No caller was
  left that could use either safely.

## [1.2.2] - 2026-09-02

### Fixed

- **A broken composer parser is one named stop in both entry modes (#907).** A parser file
  that raises on import stops `launch` with the exception type and message, standalone and
  ingested by Orchestrate, instead of escaping as a traceback.
- **A failed tab close records its note once (#907).** `close_run_session` is the single
  writer of the close-failure note and tests membership on the whole note, so repeated
  failures no longer stack copies.

- **The composer row rule is one classification per physical row (#907).** A row
  continues an open block when it is bordered or when it is unbordered and
  indented past the marker column; a blank, a horizontal rule, a marker, or a
  row at or left of the marker ends the block.
- **A resend inspects when the pane is unowned or the launcher already typed
  into it (#907).** The inspection sits immediately before the write it
  authorises.
- **Adjacent glyph-led rows stay `unclassifiable` when the viewport cannot prove
  a new box (#907).**
- **`input_box_text_chars` is the visible length of the absorbed draft (#907).**
  One definition, recorded only when the box is staged.

## [1.2.1] - 2026-08-31

### Fixed

- **Composer geometry no longer turns pane chrome into a draft or an ambiguous draft into empty
  (#907).** Paired borders are structural, blank and merely indented rows no longer become input
  continuations, and adjacent glyph-led rows produce `unclassifiable` when the viewport cannot
  prove whether they are a new box. Marker detection remains anchored at the row prefix.
- **Every unowned-pane resend performs a fresh input inspection (#907).** A successful agent-prompt
  send no longer lets a later pane fallback bypass the staged-input guard.
- **The composer loader owns its source location and produces a named stop (#907).** Standalone and
  Orchestrate-ingested launchers resolve `composer.py` from the compiled launcher path without a
  caller-injected global; missing or unreadable parser files no longer escape as tracebacks.
- **The serialized input-box receipt is now documented as a complete contract (#907).** The skill
  and README enumerate every `input_box` value and the conditional redacted
  `input_box_text_chars` field.

## [1.2.0] - 2026-08-30

### Fixed

- **The unowned-pane guard no longer mistakes scrollback for the live composer (#907).** Composer
  parsing now lives in a bounded terminal parser, selects the last block positionally, terminates
  it at the first non-continuation row, understands bordered composers and per-attribute terminal
  resets, and covers the complete vendor roster. Claude, Codex, Grok, Agy, and Qwen have verified
  glyphs; Muse and OpenCode are explicit unsupported cases. Receipts distinguish
  `unclassifiable`, `not_found`, `unsupported_vendor`, `read_failed`, and `read_timeout`; an
  unambiguous staged draft still stops with only `input_box_text_chars`, never the text.
- **Launch and teardown failures retain recoverable session identity (#907).** A create timeout
  reconciles the target workspace's tab set into a minimal receipt, a genuine wrapper exit 124 is
  no longer confused with a synthesized timeout, and an already-absent owned tab is an idempotent
  successful close. Pane reads and close calls are bounded.
- **Receipt evidence now says exactly which checks ran (#907).** One receipt shape is completed in
  place, empty permission-token lists no longer claim argv confirmation, malformed receipt files
  produce a named recovery stop, and transcript files removed during preflight are skipped.

## [1.1.0] - 2026-08-30

### Fixed

- **A hanging session create is a named stop, not a blocked launch (#890).** `launch` runs the
  wrapper under an explicit deadline (`LAUNCH_CREATE_SECONDS`, 120 seconds — larger than every
  other deadline because it may reach another machine and cold-start a vendor CLI) and stops with
  a named message when the create times out or exits nonzero, instead of blocking without bound.
- **A pane this launch did not create is inspected before it is prompted (#897).** A session
  whose tab already existed may hold text somebody staged in its input box, and a prompt typed
  behind it can submit that text. The guard reads the box with styling intact and stops on
  unambiguous staged text, recorded only by character count and never cleared. Fully styled text
  can be byte-indistinguishable from a placeholder; version 1.2.0 records that case separately
  instead of claiming a distinction. The guard keys on tab ownership, not the wrapper's `reused`
  bit, which names the workspace and would inspect the ordinary create path.
- **A declared permission is honoured and confirmed, never silently downgraded (#896).** A
  permission value outside the vendor's map stops with a named message instead of falling back to
  the auto flags, and preflight confirms the declared posture against the launch argv, recording
  `permission_resolved` in the receipt distinctly from the requested value.
- **A stale transcript can no longer certify a launch's account (#889).** `launch` captures the
  create instant and passes it as a recency floor, so a statusline-silent session is confirmed
  only from a transcript written at or after that instant (one second of mtime slack absorbs
  filesystem granularity). The receipt records `account_evidence` — statusline, transcript, or
  none — beside the requested account.
- **A failing owned close is surfaced instead of swallowed (#888).** `close_run_session` returns
  the Herdr result and records a failing close (returncode and error text) on the unit note;
  `close_owned_session`, the CLI-facing variant, exits nonzero on the same failure. Unowned
  sessions still close nothing and report nothing.
- **A missing receipt path stops with a cause and a recovery, not a traceback (#887).**
  `close --receipt-json` on an argument that is neither an existing file nor inline JSON raises a
  `SystemExit` naming the path and the remedy. Inline JSON — object or array — keeps its existing
  behaviour, including the `receipt must be a JSON object` stop.
- **The skill stops overselling `--dry-run` (#880).** The guidance now names what dry-run confirms
  (resolved working directory, Herdr workspace, flag ordering, exact command) and what it does not
  validate (model, reasoning effort, account), and documents the real preflight — a bounded live
  launch with a read-back — under an ordering rule with secret-safety safeguards.

## [1.0.0] - 2026-08-25

### Added

- **Portable single-session launch contract (#777).** New plugin owns create-via-`agents`,
  verify-via-Herdr, prompt delivery, and owned cleanup. An ordinary session can launch one
  verified agent without starting an Orchestrate run. Orchestrate consumes the same module
  (`skills/agent-launcher/scripts/launcher.py`) and no longer keeps a private copy of the
  launcher seam. Explicit dependency on the canonical `herdr` skill for every interaction
  after the session exists; this plugin does not duplicate it. The Agent Plugins port is
  tracked at infiquetra-agent-plugins#22 and does not gate this release.
