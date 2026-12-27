# Analytics assisted

## Sub-features

A scoped natural-language question and an assisted result.

## How to get to it

Open Analytics at `/monitor/analytics/ask/` and select the approved ready source through Scope.

## Driving it

Use the same composer as [Analytics literal](analytics-literal.md). `#question` is the input. Ask is `form#ask button[type=submit][aria-label=Ask]`. Submit only an approved phrasing that is known to take the assisted path. `#thread` plus query provenance has to show that path. An answer alone does not.

The 2026-12-27 proof did not submit a question. Assisted execution is blocked on that pass: there was no approved phrasing and no query provenance. Scope rendered 13 source buttons and was closed without toggling Smart Board.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure) to the composer, the result, and any progress or refusal state that actually renders.

## Gotchas

Require known data and query provenance. Do not pin, share, vote, upload, or clear the board. Preserve a preexisting board.
