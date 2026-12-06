---
name: connectiq-monkeyc
description: Write and review Garmin Connect IQ apps in Monkey C. Covers strict typing, the small memory budget, AMOLED burn-in rules for watch faces, and manifest.xml. Includes an offline manifest checker that wraps the strict monkeyc type check.
---

# Connect IQ and Monkey C

Use this skill for Monkey C (`.mc`) source, `manifest.xml`, `monkey.jungle`, and resources in a Garmin Connect IQ project. A watch runs an app in tens to low hundreds of kilobytes, so the defaults that are right on a phone are wrong here.

## Check before you hand back

Run the checker from the target checkout after any change to `manifest.xml` or to typed source:

```sh
C=.agents/skills/connectiq-monkeyc/scripts/check_connectiq_build.py
python3 "$C" --project . --manifest-only          # manifest and jungle only; needs no SDK
python3 "$C" --project . --json                   # also compiles when the SDK is installed
python3 "$C" --project . --device fenix7 --developer-key "$KEY_PATH" --require-sdk
```

- The manifest step is offline and uses only the Python standard library.
- The compile step runs `monkeyc -f monkey.jungle -d <device> -o <scratch>.prg -y <key> -l 3`. Level 3 is the strict type check. The build output goes to a temporary directory and is deleted.
- The compiler builds the manifest `monkey.jungle` names, so the checker fails when a `project.manifest` line names any file other than the manifest it validated. Keep `project.manifest` a plain path, with no `$(...)` reference.
- Without `monkeyc` on `PATH`, a device, or a developer key, the compile is reported as `skipped` and the exit status follows the manifest. Add `--require-sdk` where a skipped compile must fail, such as a release gate.
- The key is passed by path, with `--developer-key` or the `CONNECTIQ_DEVELOPER_KEY_PATH` variable. Never commit the key or paste its contents.
- Exit status: `0` passed, `1` a check failed, `2` the manifest could not be read.

## Manifest rules the checker enforces

```xml
<iq:manifest version="3" xmlns:iq="http://www.garmin.com/xml/connectiq">
  <iq:application id="0f8fad5b-d9cb-469f-a165-70867728950e" type="watchface"
      name="@Strings.AppName" entry="ExampleApp"
      launcherIcon="@Drawables.LauncherIcon" minApiLevel="3.2.0">
    <iq:products>
      <iq:product id="fenix7"/>
    </iq:products>
    <iq:permissions>
      <iq:uses-permission id="Communications"/>
    </iq:permissions>
    <iq:languages><iq:language>eng</iq:language></iq:languages>
  </iq:application>
</iq:manifest>
```

- The root is `iq:manifest` in the namespace shown, with exactly one `iq:application`.
- `id`, `type`, `name`, and `entry` are required. `id` is a UUID, with or without hyphens. Never change the `id` of a published app: the store treats a new id as a new app.
- `minApiLevel` is required and has three numeric parts, such as `3.2.0`. Older manifests spell it `minSdkVersion`; the checker accepts that with a warning and refuses both together.
- Target devices go in `iq:products` as `iq:product` elements with lowercase ids such as `fenix7`, `venu3`, or `edge_1000`. There is no `iq:devices` element. Each id is listed once.
- Permissions are `iq:uses-permission` elements with capitalized ids such as `Communications`, `Positioning`, `Sensor`, `SensorHistory`, `Background`, `Fit`, `FitContributor`, `UserProfile`, `BluetoothLowEnergy`, and `Ant`. A misspelled id is a warning; a malformed or repeated one is an error.
- A manifest that carries a `<!DOCTYPE` or `<!ENTITY` declaration is refused before it is parsed.

Raise `minApiLevel` only as far as the newest API the code calls without a guard. A product that does not support that level cannot run the app, so remove it from `iq:products`.

## Typing

Write for the strict level from the first line, because retrofitting types across a project is slow.

```monkeyc
import Toybox.Lang;
import Toybox.Graphics;
import Toybox.WatchUi;

class StepsView extends WatchUi.View {
    private var _steps as Number? = null;

    function initialize() {
        View.initialize();
    }

    function setSteps(steps as Number?) as Void {
        _steps = steps;
        WatchUi.requestUpdate();
    }

    function onUpdate(dc as Dc) as Void {
        View.onUpdate(dc);
        var steps = _steps;
        var text = (steps != null) ? steps.format("%d") : "--";
        dc.drawText(dc.getWidth() / 2, dc.getHeight() / 2, Graphics.FONT_MEDIUM, text,
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
    }
}
```

- Give every member, parameter, and return a type. `Number?` means the value may be `null`.
- Copy a nullable member into a local before testing it. The type checker narrows a local after `!= null`; it does not narrow a member, because another call could change it.
- `as` is an unchecked cast. Use it for values the API returns loosely, such as `Storage.getValue("k") as Number?`, and not to silence an error.
- Type containers: `Array<Number>`, `Dictionary<String, Number>`. A dictionary literal is `{ "a" => 1 }` and a symbol is `:name`.
- `Number` is a 32-bit integer and `/` between two of them truncates. Use `Long` (`5l`), `Float`, or `Double` (`5.0d`) deliberately, and convert with `toFloat()` before dividing when a fraction is wanted.
- Call the parent `initialize()` in every subclass constructor, and call `View.onUpdate(dc)` first in `onUpdate` when a layout is in use.
- Guard an API that only newer devices have with `has`: `if (Toybox has :Weather) { ... }` or `if (dc has :setAntiAlias) { ... }`.
- Sensor and activity fields are nullable by contract. `Activity.getActivityInfo()` and its fields can each be `null`.

## Memory

- Memory is reference counted. Two objects that hold each other are never freed. Hold the back-reference weakly: `var _owner = owner.weak();`, then `var o = _owner.get(); if (o != null) { ... }`.
- Running out of memory ends the app. It is not an exception and cannot be caught, so stay well under the limit instead of handling the failure.
- The limit depends on the device and on the app type. Watch faces, data fields, glances, and background services get much less than a device app. Read the figure for each listed product in the simulator's memory view, and size for the smallest.
- Measure with `System.getSystemStats()`, which reports `usedMemory`, `freeMemory`, and `totalMemory`. Log it in a debug build after the first `onUpdate`, when resources are loaded.
- Load a bitmap or font with `WatchUi.loadResource` in `onLayout` or `onShow` and set the member to `null` in `onHide`. A loaded bitmap can cost its full decoded size.
- Prefer drawing with `dc` calls over loading images, and a custom font with only the glyphs used over a full one.
- Annotate code a background service needs with `(:background)` and code a glance needs with `(:glance)`. Only annotated code is loaded into those smaller processes, so keep both sets minimal.
- Build strings once per update, not per draw call, and reuse arrays instead of allocating in `onUpdate`.

## Watch faces and AMOLED burn-in

- `onUpdate` runs once a minute in low power mode. `onPartialUpdate` runs once a second on devices that support it, under an execution budget. Set a clip with `dc.setClip` and redraw only what changed. If the budget is exceeded the system calls `onPowerBudgetExceeded` and stops the partial updates.
- Track the mode in `onEnterSleep` and `onExitSleep`, and call `WatchUi.requestUpdate()` in both so the face redraws for the new mode.
- Ask the device, not the model name: `System.getDeviceSettings().requiresBurnInProtection` is `true` on a display that needs protection in always-on mode. Guard the read with `has :requiresBurnInProtection` when `minApiLevel` is older than the property.
- When it is `true` and the face is asleep, draw a reduced face on a black background: the time in thin or outlined digits, with no seconds, no filled shapes, and no bright bitmap. Black pixels are off on AMOLED.
- Move the reduced face by a few pixels each minute so no pixel stays lit. A common pattern alternates an offset from the minute value.
- Garmin's published always-on budget when this skill was written was at most 10 percent of pixels lit and no pixel lit for more than 3 minutes. A face that breaks it is blanked by the system. Confirm the figures in the Connect IQ watch face guidance for the SDK in use before relying on them.
- Test the sleep path in the simulator's low power mode on an AMOLED product and on a memory-in-pixel product. The two take different branches.

## Before a release build

1. `python3 "$C" --project . --require-sdk --device <id> --developer-key "$KEY_PATH"` passes for the smallest-memory product listed.
2. The simulator shows peak memory under the limit for each app type the project ships.
3. An AMOLED product shows the reduced face after `onEnterSleep`.
4. Every permission in the manifest is one the code uses, and every one the code needs is listed.

Parts of this skill adapt material from TheoInTech/monkey-c-garmin under the MIT License. See the package `NOTICE`.
