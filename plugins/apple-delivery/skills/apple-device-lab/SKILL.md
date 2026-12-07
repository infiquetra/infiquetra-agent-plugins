---
name: apple-device-lab
disable-model-invocation: true
description: Check that the physical hardware a verification needs is ready on the Mac mini bench. Reads the bench probe and reports Verify / Blocked with the exact wake or unlock instruction when a device is locked or offline. A Simulator result never stands in for a device.
---

# Apple device lab

Some verification needs real hardware: an iPhone, an iPad, a Pixel, a USB microphone, Safari on the Mac mini, or the Intel Mac. This skill answers one question before such a run: is that hardware ready now? When it is not, the honest result is blocked, with the instruction a person needs. It is never a Simulator pass under a device's name.

## Resolve the guard

```bash
# SKILL_DIR is the directory that contains this SKILL.md.
# CLAUDE_PLUGIN_ROOT is the package root when the package is installed.
if [ -n "${CLAUDE_PLUGIN_ROOT:-}" ]; then
  G="$CLAUDE_PLUGIN_ROOT/scripts/apple_delivery_guard.py"
else
  G="$SKILL_DIR/../../scripts/apple_delivery_guard.py"
fi
```

## Check readiness

```bash
ssh jeff-mac-mini.infiquetra.com mac-mini-bench-probe --json \
  | python3 "$G" device-lab --probe - --require env:ipados-device --json
```

The probe exits 2 on a host-guard breach and still prints its report, so read the guard's answer, not the pipeline's status. Repeat `--require` for each tag the verification needs:

| Tag | Hardware |
|---|---|
| `env:ios-sim` | iOS Simulator on the Mac mini |
| `env:ios-device` | a physical iPhone |
| `env:ipados-device` | a physical iPad |
| `env:android-pixel` | the Pixel over adb |
| `env:audio-mic` | a USB audio input |
| `env:mac-safari` | Safari through safaridriver |
| `env:macos-intel` | the Intel Mac over SSH |

## Read the answer

| Exit | Meaning | What to do |
|---|---|---|
| 0 | every required tag is `ok` | run the verification on that hardware |
| 75 | at least one tag is not `ok`, or the host guard is breached | stop; report the board state and the needed inputs |
| 2 | the probe output is unreadable or has the wrong schema | fix the probe run; do not guess |

On exit 75 the result holds:

- `board_state`, for example `Verify / Blocked (env:ipados-device screen_locked)`. Put the card in that state with that text.
- `targets`, one per required tag, with the probe's `status`, `reason`, and `action`. `satisfied_by` is `"physical"` or `null`, never a Simulator.
- `needed_inputs`, one per blocked tag, with `identifier`, `kind`, `question`, and `choices`. The question is the probe's own instruction, such as which device to unlock. Pass it to the operator unchanged.

Finding codes are `HARDWARE_LOCKED`, `HARDWARE_OFFLINE`, `HARDWARE_TOOL_MISSING`, `HARDWARE_ERROR`, and `HOST_GUARD_BREACH`. A host-guard breach means the Mac mini is running more guests or using more memory than its limit, and it blocks every target.

## Rules

- `env:ios-sim` being `ok` does not satisfy `env:ios-device` or `env:ipados-device`. There is no flag that allows it.
- Do not unlock, pair, or wake a device by any means other than asking the operator with the probe's instruction.
- After the operator acts, run the probe again. Readiness is the new probe's answer, not the operator's reply.
- Ask once and wait. Do not poll the probe on a timer for a device that needs a person.
