---
name: frontend-design
description: Apply Infiquetra typography, layout, and contrast rules when designing or reviewing a frontend. Exercise the main action at desktop and phone sizes in Playwright.
license: Apache-2.0
---

# Frontend design

- Start the first viewport with the content or action that brought the user there. Remove decorative eyebrows and badges. Avoid the default 50/50 hero with copy on one side and a generic illustration on the other.
- Work within the product's type system. Use at most two font families and three body font sizes across the page. Use spacing, grouping, and weight for additional hierarchy.
- Measure computed foreground and background colors for Web Content Accessibility Guidelines (WCAG) 2.2 AA contrast. Ordinary text needs 4.5:1 and large text needs 3:1. Check the visual cues that identify controls and their states against adjacent colors at 3:1. Include placeholder text and focus states. [Text contrast](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html) · [Non-text contrast](https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html)
- In Playwright, open the real route at the project's desktop viewport and at **390×844** CSS pixels. Perform the main action at both sizes. Tab through the controls, inspect focus and error feedback, and check that the phone layout has no clipped controls or unintended horizontal scrolling.
- Report the route, viewport sizes, and observed result. If either viewport could not be exercised, identify the missing check.
