# Integration health

## Sub-features

All integrations summary, system beat, capture cards, and live refresh.

## How to get to it

As the tenant owner, open Integration health at `/health/integration-health/`.

## Driving it

The first card is the fleet rollup, `article#capture-totals.list-card.capture-card`. Its heading is All integrations. It uses the same card and `dl.capture-figures` treatment as the integration cards below it. The short coverage line is `p.capture-coverage`. Figure values use `dd[id^=capture-total-]`. Compression and the other totals stay plain figures on this card. The long staged-snapshot callout is not on this page.

Read the summary heading, the coverage line, and one figure id. Do not copy the beat or the figure values into evidence. `#health-refresh` replaces `#capture-totals-body` out of band on the same beat as the integration cards.

Then read one named integration `article.capture-card` without changing it. `#system-beat-seconds` is `input[type=number]` inside `#system-beat-form`. Capture mode is `select[name=capture_mode]`. Stewardship is `select[name=capture_hold]`. `#health-refresh` is a hidden HTMX poller. Read its `hx-trigger`. A pass that does not see a second GET says the refresh was not observed.

`/health/collector-state/` is not a route. It returns 404. The sidebar has no Collector state entry. Do not open that URL as a surface.

The 2026-12-27 proof pass found the heading Integration health, the signed-in shell, `#system-beat-seconds` at 44px high, and a periodic HTMX trigger on `#health-refresh`. A capture card exposed both selects. No beat, capture mode, stewardship, or reason was changed. The refresh GET was not observed.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure). Compare a status badge with E8c and the card template before calling it a pass or a defect. Screenshot the heading when the card body is not needed.

## Gotchas

The beat form posts on change. Do not type in `#system-beat-seconds` or change a select. Reading the current value is enough, and the value stays out of evidence. A poll can replace the controls and `#capture-totals-body`. Re-read the card id and `p.capture-coverage` after a poll before comparing.
