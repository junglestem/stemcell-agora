# Initial ABOS verification

2026-12-27, recovery seat, after a critical review of an unverified harvest. Viewport 1280×800. The deployment URL was read from `ABOS_VERIFY_URL` and is not copied here. `/healthz` did not expose a git revision. The feature map matches main `a99edec8`.

## Launch, doctor, sign-in, cleanup

- Unsigned `/login/` rendered Email, Password, and Sign in with empty fields. Screenshot: [sign-in-before.png](sign-in-before.png). The inputs were native `email` and `password`, 48px high, 8px radius. The vertical gaps were 11.25px. The Sign in button was 42.5px high and 12px radius.
- `.factory/skills/verify-abos/doctor` printed `ABOS health returned HTTP 200`.
- Sign-in reached `/` (Home · Agora). Integration health then rendered the heading Integration health, the signed-in shell, and its controls. Heading screenshot: [sign-in-after.png](sign-in-after.png).
- Cleanup used the account menu, then Log out, with no screenshot of the open menu. `/health/integration-health/` redirected to `/login/` with a `next` query. No beat, capture setting, integration credential, intake record, or analytics question was changed.

The full E1–E24 prose verdict is blocked. `element-standards.md` is not in this repo. The measurements above are the rendered sign-in check.

An earlier seat the same day reported this sign-in journey as passing, including the same input height and gap, and a darker login capture. This file replaces that capture with the render from this seat. That seat's partner-detail timeout is below. It was not a pass.

## Integration health

Read-only. `#system-beat-seconds` was a number input, 44px high. `#health-refresh` was `every 300s`. Fifteen cards rendered, and the first card had capture-mode and stewardship selects. The poll was not observed. Values were not edited.

## Partner integrations

The list rendered 15 name links. A hit-test click on the first `a[data-shell-detail]` failed with `Node is either not clickable or not an Element` and did not open the dialog. That attempt is not a pass. The earlier seat also timed out before a verified detail state. That timeout is not a pass.

A DOM activation of the cPanel name link then opened `dialog#shell-detail` on `#partner-integration-detail`. The mounted heading was an `h2`, cPanel. Enabled was a switch with `aria-checked=false`. Department was a select, 44px high. One password field was present and was not revealed or screenshotted. Back to integrations closed the dialog. The list still had 15 links. Enabled was not toggled.

## Analytics literal and Analytics assisted

`/monitor/analytics/ask/` rendered `#open-scope`, `#question`, an empty `#thread`, and `form#ask`, whose submit button is Ask. Scope opened `dialog#scope-card` with 13 source buttons in `#selector-integrations` and was closed with Escape. The Smart Board switch was not clicked. No question was submitted. Literal execution and assisted execution are blocked: this pass had no approved fixture value, phrasing, or query provenance. The composer rendered. That is not an answer check.

## Public intake

Unsigned `/client-intake/` rendered the heading Client intake, no shell, no `#intake-form`, no `#intake-progress`, and no `#intake-status`. Start was a primary submit button, 35.69px high, 12px radius. Screenshot: [public-intake-landing.png](public-intake-landing.png). Start was not clicked. The tokenized wizard was not driven. On checkout `a99edec8` the wizard template uses E13 checkboxes and has no public progress pills. That template fact was not confirmed on a deployed `#intake-form`. #495 remains draft pull request #498 and is outside this checkout.

## Admin intake

Signed-in `/console/client-intakes/` rendered inside the shell with Open and Archived tabs and two rows. Progress badges were visible for Contact, Departments, Integrations, and Questions, in the In progress and Not started states. One row was opened read-only. Detail stayed in the shell and showed those progress badges, a Vapi call line, a resume field, and the buttons Capture deployment packet and Archive. No start, archive, or export was submitted. The client name, email, phone, and resume URL were not recorded, and no list or detail screenshot was kept. #496 is open. The missing-shell part of that issue was not reproduced. The progress badges and the Vapi line were. Those rendered defects stand.
