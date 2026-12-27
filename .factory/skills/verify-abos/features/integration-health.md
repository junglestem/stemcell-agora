# Integration health

## Sub-features

System beat, capture cards, and live refresh.

## How to get to it

As the tenant owner, open Integration health at `/health/integration-health/`.

## Driving it

Read one named `article.capture-card` without changing it. `#system-beat-seconds` is `input[type=number]` inside `#system-beat-form`. Capture mode is `select[name=capture_mode]`. Stewardship is `select[name=capture_hold]`. `#health-refresh` is a hidden HTMX poller. Read its `hx-trigger`. A pass that does not see a second GET says the refresh was not observed.

The 2026-12-27 proof pass found the heading Integration health, the signed-in shell, `#system-beat-seconds` at 44px high, `#health-refresh` set to `every 300s`, and 15 cards. The first card exposed both selects. No beat, capture mode, stewardship, or reason was changed. The refresh GET was not observed.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare a status badge with E8c and the card template before calling it a pass or a defect. Screenshot the heading when the card body is not needed.

## Gotchas

The beat form posts on change. Do not type in `#system-beat-seconds` or change a select. Reading the current value is enough, and the value stays out of evidence. A poll can replace the controls. Re-read the card id after a poll before comparing.
