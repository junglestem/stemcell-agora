# Analytics literal

## Sub-features

Scope selection, the question composer, and a deterministic result.

## How to get to it

Open Analytics at `/monitor/analytics/ask/`.

## Driving it

`#open-scope` opens `dialog#scope-card`. Source buttons are in `#selector-integrations`. Close the dialog with Escape or the Close scope button. Do not toggle `#smart-board` and do not change `#rotation-seconds`.

`#question` is the input inside `form#ask`. The Ask control is `form#ask button[type=submit][aria-label=Ask]`. `#ask` itself is the form, not the button. Submit only a known literal from an approved dataset, then compare `#thread` with that value and with query provenance.

The 2026-12-27 proof opened Scope, saw 13 source buttons, closed the dialog with Escape, and submitted nothing. `#thread` was empty. Literal execution is blocked on that pass: there was no approved fixture value and no query provenance. The composer rendered. That is not a literal result.

Apply the [rendered standards procedure](README.md#rendered-standards-procedure) to the composer and the scope dialog. Do not pin, share, vote, upload, or clear the board.

## Gotchas

A result without provenance is not this surface. Preserve a preexisting board. The proof pass found an empty thread.
