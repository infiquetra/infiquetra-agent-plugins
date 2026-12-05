---
name: modern-web-guidance
description: Look up current platform guidance before implementing browser UI, CSS, or client-side JavaScript. Scan an existing web project when asked to modernize legacy patterns.
license: Apache-2.0
---

# Modern web guidance

Before choosing a browser API, dependency, or fallback, search for one visible
capability in two to five words. Translate product terms into the platform
primitive. Leave out framework names. Split unrelated capabilities into separate searches.

```sh
export NPM_CONFIG_CACHE=/tmp/npm-cache
npx -y modern-web-guidance@latest search "light dismiss dialog" --skill-version 2026_11_10-47b4c80e
npx -y modern-web-guidance@latest retrieve "<id returned by search>"
```

Select by the returned description. Rephrase a weak search once. Read the
complete retrieved guide, including any file the command writes for long output.
Use the project's browser support policy when applying its fallbacks.

On sandboxed Codex or Claude seats with a read-only home cache, keep the
writable cache above. If the network is unavailable, retry the same command
with the cached runner, for example:

```sh
NPM_CONFIG_CACHE=/tmp/npm-cache npx --offline -y modern-web-guidance@latest search "light dismiss dialog" --skill-version 2026_11_10-47b4c80e
```

If the cache has no usable copy, report the lookup as unavailable.
Record the guide ID and the specific fallback or implementation choice it informed.

For a requested project-wide legacy review, run:

```sh
npx -y modern-web-guidance@latest legacy-scan <path> --json
```

Check each match against its `keepWhen` and `dropWhen` rules. Retrieve the
guide for confirmed matches before changing code. After an authorized edit,
scan the affected paths again and record intentional fallbacks.
