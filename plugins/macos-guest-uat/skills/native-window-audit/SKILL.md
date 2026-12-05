---
name: native-window-audit
description: Audit isolated macOS app windows at desktop and split widths using capture sidecars, accessibility bounds, and the Design Twin visual rubric.
---

# Native window audit

Use the repository's own fixtures and product rubric alongside this shared acceptance test. Acquire the guest's shared lock before changing its interface.

1. Capture the app window by its guest window ID with shadows excluded. Inspect all four edges at native pixel scale. Reject wallpaper, desktop chrome, drop shadows outside the window, and neighboring windows. Record the original window ID, logical size, backing scale, guest and host names, and tested Git revision in the sidecar.
2. Fill all ten cells in the [state matrix](references/state-matrix-and-sidecar.md). Exercise populated, empty, loading, error/stale, and keyboard-focus states at desktop and split widths. Retain a distinct PNG and sidecar for each cell.
3. Verify each sidecar offline. Inspect the guest's macOS accessibility (AX) tree alongside the image. Where the app uses AccessKit, compare its node bounds and focus with the native AX window and the visible controls.
4. Index the approved design reference as a Design Twin. Evaluate each candidate with Liquid `d1.2-ultra`. For a proposed repair, compare before and after in both positions against that reference. Require a passing verdict, a composite of at least 3.8/5.0, and zero 2.0 hygiene caps in the matrix. Require `PROMOTE` for each repair. Keep the evaluation and comparison evidence with the corresponding capture.
