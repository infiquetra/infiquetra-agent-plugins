# Rust Native FFI

Two skills for the ten Rust repositories in the [Full-tier port descriptor](../../ports/rust-native-ffi.json).

- [Rust FFI determinism](skills/rust-ffi-determinism/SKILL.md) checks panic containment at Rust foreign function interface (FFI) boundaries and locates sources of replay divergence in simulation code.
- [Native cockpit performance](skills/native-cockpit-perf/SKILL.md) sets layout, telemetry, and frame-time checks for GPUI, egui/wgpu, and Ratatui.

From an installed checkout, scan the Rust sources and apply the simulation rules to the indicated subtree. The checker runs offline with Python 3.12 or later.

```sh
python3 .agents/skills/rust-ffi-determinism/scripts/check_ffi_surface.py crates --sim-dir crates/sim --json
```
