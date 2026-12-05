---
name: rust-ffi-determinism
description: Check Rust C-ABI entrypoints for panic guards and deterministic simulation modules for unstable collections, randomness, and clocks. Review interface versions, socket permissions, and dependency policy.
---

# Rust panic boundaries and replay determinism

## Run the source checks

From the target checkout, pass all Rust source roots that contain exports. Mark each replay-sensitive subtree explicitly. Paths are relative to the current directory.

```sh
python3 .agents/skills/rust-ffi-determinism/scripts/check_ffi_surface.py \
  crates/bridge crates/sim --sim-dir crates/sim --guard-symbol ffi_guard --json
```

- **`FFI_UNGUARDED_EXTERN_C`** checks named `extern "C" fn` definitions for a `catch_unwind` token inside the body. Wrap the work that can panic and translate failure to the documented foreign error value. An imported declaration or a function-pointer type has no Rust implementation to guard.
- For a project helper or macro that contains the panic, pass its identifier with `--guard-symbol` once per name. Where the guard comes from generated code, place `// ffi-panic-guarded` immediately above the signature, on its line, or within its body. Identify the wrapper in the comment. Review the wrapper and its coverage of the body separately. The checker recognizes tokens and annotations and does not expand macros or prove control flow.
- **`SIM_NONDETERMINISTIC_COLLECTION`** reports `HashMap` and `HashSet` in the selected simulation paths, including imports. Use `BTreeMap` or `BTreeSet` where traversal feeds a state transition or serialized replay.
- **`SIM_NONDETERMINISTIC_SOURCE`** reports `thread_rng` and `SystemTime::now` in those same paths. Feed simulation steps the replay seed and simulation tick. Capture external time and input at the boundary.

Exit status 0 means no findings in the scanned files, 1 reports findings, and 2 signals a command or input error. JSON findings include the file, one-based line, rule ID, and symbol.

## Verify separately in the target repository

- Pin separate FFI, save-format, and schema version constants. Check exported versions against the consumer and round-trip a versioned save fixture before changing its format.
- Bind the Unix domain socket in an owner-only directory. Set the socket itself to mode `0600` before accepting clients and check the resulting mode after a rebind.
- Keep the repository's dependency policy in `deny.toml` and run `cargo deny check` against the workspace lockfile. The bundled source checker leaves these three invariants to their integration tests and dependency checks.
