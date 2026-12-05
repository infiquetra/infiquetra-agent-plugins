# Native window acceptance evidence

## Capture matrix

Use the 1440×900 desktop and 1280×800 split-width logical window sizes. Record the actual app content layout at each width. Capture the window without surrounding shadow or desktop pixels. Keep a separate evidence directory for each state and width.

| State | Desktop | Split width |
| --- | --- | --- |
| Populated | Representative data and main action visible | Main action and selected row remain reachable |
| Empty | No records, correct explanation and next action | Explanation wraps and the next action remains visible |
| Loading | Pending indicator, stable window bounds | Indicator remains visible through reflow |
| Error/stale | Failure or stale fixture with recovery affordance | Recovery control stays in view |
| Keyboard-focus | Focus a named control with the keyboard | Focus order and visible ring survive the narrower layout |

For each cell, record the app window's accessibility identifier, role and bounds, the focused node, and the bounds of the primary and recovery controls when present. Compare AccessKit nodes where available to the native AX tree. Convert screen coordinates into window-local logical points before comparing to scaled screenshot pixels. Inspect clipped controls, focus rings, and off-window hit regions directly.

## Capture sidecar

Keep `shot.capture.json` beside `shot.png`. For example, substitute the observed values for these synthetic ones.

```json
{
  "scope": "window",
  "guest_hostname": "macos-test-02",
  "host_hostname": "example-host",
  "logical_size": {"width": 1440, "height": 900},
  "backing_scale": 2,
  "git_sha": "abcdef0",
  "window_id": 17
}
```

The offline check also accepts `[1440, 900]` or `"1440x900"`. A 1440×900 window at scale 2 must have a 2880×1800 pixel header. The guest must differ from the initiating host, any explicit host override, and the local machine. Record actual provenance at capture time. Inspect the edges because dimensions alone cannot identify a desktop crop.

## Visual review

Set `VISUAL_REVIEW` to the Reviews package's `scripts/visual_review.py`. Index the approved reference and its tokens, then use a distinct view or output root for each matrix cell and revision. Keep truthful window sidecars beside all captures.

```sh
python3 "$VISUAL_REVIEW" index-ref --reference reference.png --tokens tokens.json --out design-twin.json
python3 "$VISUAL_REVIEW" evaluate --view "$VIEW" --reference reference.png --candidate after.png \
  --twin design-twin.json --require-isolated-capture --out-root "$AUDIT_DIR"
python3 "$VISUAL_REVIEW" compare --view "$VIEW" --reference reference.png --before before.png \
  --after after.png --twin design-twin.json --require-isolated-capture --out-root "$AUDIT_DIR"
```

Use the Liquid `d1.2-ultra` rubric for the scored evaluation. Keep `visual-run.json` and the report for each candidate. A pass requires a composite ≥ 3.8/5.0 and zero 2.0 hygiene caps. Record any defect veto. For repairs, keep `compare-run.json` with the verdict from both candidate orders. A `REVERT` verdict rejects the repair even when the individual score meets the floor.
