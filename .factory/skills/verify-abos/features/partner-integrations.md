# Partner integrations

## Sub-features

Integration cards and owner configuration detail.

## How to get to it

Open Integrations at `/configure/partner-integrations/`.

## Driving it

Cards live in `#partner-integration-cards`. Each name is `a[data-shell-detail]`. Activate that link and wait for `dialog#shell-detail[open] #partner-integration-detail`. The shell replaces the detail `h1` with an `h2` when it mounts the dialog. The heading text must be the card you opened. Department is `select[name=department]`. Enabled is `.shell-switch` with `role=switch`. Back is `dialog#shell-detail button[data-shell-back]` (accessible name Back to integrations). After Back, the dialog is closed and the name links are on the list again.

Do not click the Enabled switch, Reveal, or Copy. The detail includes password fields. Do not screenshot those fields.

A hit-test click on the name link can fail before the dialog exists. On 2026-12-27 that click returned `Node is either not clickable or not an Element` and opened nothing. That attempt is not a pass. The earlier seat rendered 15 links and timed out before a verified detail state. That timeout is not a pass.

A DOM activation of the same cPanel `a[data-shell-detail]` then opened the dialog. The heading was an `h2`, cPanel. Enabled was a switch with `aria-checked=false`. Department was a select, 44px high. One password field was present and was not revealed. Back closed the dialog, and the list still had 15 links. Enabled was not toggled.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Enabled stays a switch. Department stays a select. Compare a list badge with E8c and `core/labeled_value_badge.html` before judging it.

## Gotchas

The card header also contains an Enabled submit switch. Clicking it posts a change. Use the name link only. Leave enablement, department, cadence, and credentials unchanged.
