---
name: utm-guest-session
description: Plan a hidden UTM guest session, coordinate exclusive access to a macOS test guest, and verify window capture provenance offline.
---

# UTM guest session

Keep the operator's desktop free of test windows, capture, and input. Use only `macos-test-02` or `macos-test-03`. The tool rejects the local hostname, including its short form. Use the target repository's existing fixture, build, and capture procedures inside the guest.

## Plan the session

From the target checkout, set the script path and supply the session's unique owner ID. These commands print the exact argument list. Add `--execute` to an individual command when authorized to run it. Guest operations require the configured UTM command on the virtualization host or an SSH connection with a known guest host key.

```sh
G=.agents/skills/utm-guest-session/scripts/guest_uat_session.py
python3 "$G" start-guest --guest macos-test-02 --json
python3 "$G" acquire --guest macos-test-02 --lock-name gui-uat --owner "$SESSION_ID" --json
python3 "$G" status --guest macos-test-02 --lock-name gui-uat --json
python3 "$G" release --guest macos-test-02 --lock-name gui-uat --owner "$SESSION_ID" --json
python3 "$G" stop-guest --guest macos-test-02 --json
```

- Start a stopped guest with `utmctl start --hide`. Use the established shared lock name for that guest across products and sessions. Choosing a new name creates a different lock.
- Acquire before any application launch, capture, or input. SSH checks the destination hostname, then uses atomic `mkdir /tmp/<lock-name>.lock`. Only the successful creator writes `owner.json` with the owner ID, initiating hostname, and UTC acquisition time.
- On conflict, inspect the reported owner and leave the lock in place. If creation was interrupted before metadata appeared, treat the guest as occupied and contact the operator. Status reads the published record.
- Release using the same owner ID. A mismatch exits 1 and reports the stored owner. Coordinate shutdown with the guest scheduler before stopping a guest that others can acquire.

## Accept capture evidence offline

```sh
python3 "$G" verify-sidecar --png shot.png --sidecar shot.capture.json --host-hostname "$UAT_HOST" --json
```

Use a logical window size of 1440×900 or 1280×800. The checker reads the PNG header and verifies dimensions against the recorded backing scale, checks the guest against each supplied hostname, and requires a hexadecimal Git revision and positive window ID. Exit codes are 0 for verified, 1 for an evidence mismatch, and 2 for bad arguments or unavailable files. Check the pixels and accessibility bounds separately for capture bleed.
