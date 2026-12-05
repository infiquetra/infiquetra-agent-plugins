# macOS guest user acceptance testing

The Full-tier package installs two skills in the five repositories selected by the [port descriptor](../../ports/macos-guest-uat.json).

- [UTM guest session](skills/utm-guest-session/SKILL.md) plans hidden guest startup, coordinates ownership over SSH, and verifies screenshot metadata offline.
- [Native window audit](skills/native-window-audit/SKILL.md) defines the shared capture matrix and visual acceptance criteria. Use the target repository's own visual rubric for product-specific states.

From a target checkout, inspect the default plan with Python 3.12 or later.

```sh
python3 .agents/skills/utm-guest-session/scripts/guest_uat_session.py start-guest --guest macos-test-02 --json
```
