---
name: native-cockpit-perf
description: Design and verify native operational cockpits in GPUI, egui/wgpu, or Ratatui. Apply bounded viewport, telemetry honesty, and frame-time gates during layout and render changes.
---

# Native cockpit performance

Apply the portable cockpit rules from architecture decision ADR-0015. Use the [gate table and verification checklist](references/cockpit-ux-gates.md) when implementing or reviewing an affected surface.

- Keep the pane within a single viewport (`<= 1.0x` fold). Reserve up to 28% of its height for fixed summary and filters. Assign scrolling to one body per active view, with zero nested vertical scroll containers. In Ratatui, calculate the visible row window from the actual draw area after chrome takes its share.
- Paint dark surfaces with a warm anti-halation foreground ramp. Replace `#FFFFFF` body copy with `#C6D5CD` on dark pine `#0B1715`. Select tabular figures (`tabular-nums`) for changing numeric values. In a terminal, align formatted values in fixed-width cells.
- Show a compact `StatTile` with no sparkline for 0–1 historical samples. A measured zero is data. A missing value displays as unknown, and a stale reading retains its value with an age.
- Fetch, decode and aggregate data asynchronously off the render thread. Publish a prepared snapshot to GPUI or egui, or send it to the Ratatui event loop. Paint the last snapshot while a refresh is pending. Keep network calls, waits, and blocking locks out of paint and input handlers.
- At `1440x900`, measure cached hover, moving a pane to the central view, and docking. The 95th-percentile draw time must meet `p95 <= 8.30 ms`. Record timings per interaction so a fast idle path cannot hide a slow transition. For terminal renderers, record the cell dimensions alongside the host viewport.
