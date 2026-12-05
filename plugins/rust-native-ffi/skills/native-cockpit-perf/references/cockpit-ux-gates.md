# Portable cockpit gates

Apply each row to the surface that owns the interaction. Measure graphical layouts in pixels and use the terminal's actual cell bounds for Ratatui.

| Gate | Passing behavior | Verification |
| --- | --- | --- |
| G-UX-01 | The root fits the viewport. A fixed header uses at most 28% of height. Up to four tabs can share that space. | At solo and split widths, show at least six data rows or fourteen log rows below the header. Root content height fits its bounds. |
| G-UX-02 | Each active pane has at most one vertical scroll owner. | Wheel over the grid and its parent. At most one scroll offset changes. |
| G-UX-03 | Prose wraps within its column. A deliberately shortened token exposes its full value. | Inspect glyph bounds for a multiline reply and a long table value in narrow and wide panes. |
| G-UX-04 | On dark pine, use primary `#DCE6E0`, body `#C6D5CD`, muted `#8FA69B`. Body contrast stays between 4.5:1 and 13.5:1. | Inspect painted colors and sizes. Graphical body and table text is at least 13 px, chat prose at least 14 px. |
| G-UX-05 | The composer grows upward from one to seven lines before scrolling its input. | At one, three, and nine lines check heights of 36, about 84, and 168 px and inspect visible descenders. |
| G-UX-06 | Title the thread asynchronously after turn one. Keep the collapsed header compact. | Check a new conversation gets a descriptive title and leaves at least 75% of a 640×780 view for the transcript, with a header at most 40 px tall. |
| G-UX-07 | Asking about a row attaches a removable context chip, focuses the input, and offers two or three starters. | Verify an existing draft survives. Only an explicit submit or starter selection sends the context. |
| G-UX-08 | An answer comparing at least four entities or two columns opens or updates a focused structured pane. | Check the requested columns, a chat summary of at most four sentences, and default operator context of at most 2 KiB. |
| G-UX-09 | Acknowledge in one click with inline undo and note. Keep approval, deferral, and denial on the affected item. | Observe the dispatched action and its receipt. Show readable target names and deferral choices. |
| G-UX-10 | Reserve the single central banner for a critical incident or a destructive operation awaiting approval. | A routine maintenance hold appears in its own pane and leaves the central view clear. |
| G-UX-11 | At 0–1 samples, render a 44 px sparkline-free tile. Draw a trend at two or more observations. Put shared freshness in the header. | Exercise missing, zero, stale and gapped series. Bucket log volume at the source and coalesce repeated events. At 1440×900 each side holds at most four hydrated summary cards without scrolling. |

## Verification checklist

- Exercise a solo pane at 858×488 and a split pane at 503×588. Capture bounds and wheel behavior alongside the screenshot or terminal snapshot.
- Delay the data response while navigating with the cached snapshot. Record draw durations at 1440×900 during hover, undocking, and docking. Check the 95th percentile against 8.30 ms for each interaction.
- Drive acknowledgements, context attachment, and structured answers with representative fixtures. Capture the actual receipt, focused pane, or retained draft for the applicable gate.

Sources are the [cockpit architecture decision](https://github.com/infiquetra/infiquetra-context-library/blob/main/docs/governance/adrs/adr-0015-operational-cockpit-ux-and-team-domain-boundaries.md) and the [telemetry and dynamic pane standard](https://github.com/infiquetra/infiquetra-context-library/blob/main/docs/ai-context/telemetry-and-dynamic-pane-standard.md).
