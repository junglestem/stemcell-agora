# Per-Integration Model Selection — Design Record

Status: design approved by the owner Dec 22, 2026 (issue #345). The interim wiring (the measured per-integration map, in settings) merged as PR #347 on Dec 22, 2026. The full build — record-backed selection, the bakeoff machinery, the sidecar controls, the onboarding auto-tune gate, and the two-color indicator — is separately dispatched. This record carries the design as ruled.


## Problem (measured, Dec 22, 2026)

The composer model is one global setting, so every model choice is a fleet-wide experiment, and the models do not fail in the same places. A controlled A/B (3 recertification runs per model, assisted mode, production meta/muse-wonder vs anthropic/claude-sonnet-4.6):

- The candidate passed an identical 8 of 12 integrations on all three runs, with the same four assisted refusals every time (homeassistant, porkbun, render, square).
- The production model passed 4, then 5, then 7 of 12, with the failures rotating between runs.
- The failure sets barely overlap: plaid and quickbooks refused on every production run and passed on every candidate run; homeassistant, porkbun and render show the reverse pattern.
- The refusals are assisted-mode only: literal reads pass the same integrations on the same data in the same runs. A specific, well-formed question (Plaid: "Show my account balances and recent transactions") also refuses under the production model, so the vague recert ask is not the only trigger.

No single model is best everywhere. The wiring should be per integration, chosen by measurement.

## Design (owner, Dec 22, 2026)

1. **Bakeoff per integration.** A short, repeatable battery per integration: real asks for that integration (not only the recert's "Show data"), run against each candidate model. Scoring: assisted pass, repeat-stability across runs, board richness/relevance; cost is the tiebreak. The battery is the quality battery built for the Dec 22 A/B, productized.
2. **Pin at tune time.** The bakeoff's winner is wired to that integration and stays until re-tuned or overridden. The choice is made once, by measurement — per-request determinism is preserved (no runtime fallback chain; the same question keeps meeting the same model).
3. **Isolation.** Tuning or repairing one integration's model never disturbs another integration's wiring. We keep the wirings we prefer where we have a good match; the blast radius of a model change is one integration.
4. **Controls, in the integration detail sidecar (E10):**
   - An **auto-tune button** that runs (or re-runs) the bakeoff for that integration and applies the winner.
   - A **manual dropdown (E7, the shared abos-dropdown)** listing the candidate models, to force a model regardless of the bakeoff. Manual choice wins until the next auto-tune.
   - The bakeoff scores are visible where the tune state lives — the result is inspectable, not a black box.
5. **New integrations auto-tune by process.** Onboarding a new integration kicks off its bakeoff automatically, as one of the onboarding gates (same standing as the #277 exposure check: an integration is not done until it passes). Until a tune completes, the integration uses the global default model.
6. **Two-color indicator.** The integration's status indicator becomes two halves: one half shows API connection health (the existing status colors), the other half is color-coded to the selected model, so health and wiring read at a glance. Rules for the model half:
   - Models get NEW colors — their own palette, outside the health palette (green/amber/red already mean health; a model colored green would lie).
   - The model-to-color mapping lives in ONE registry, with the legend in the Integrations interface.
   - Every model color must have good contrast against the text labels it sits beside, verified AS RENDERED, not at token level (the #284 gold-tag lesson).
   - The indicator extends the existing status-badge family (the E8c two-segment badge is the precedent); it is not a new control shape.

## Relationship to other work

- This routes around the assisted refusals per integration. The refusal-contract question (a scoped integration with staged data declining a data ask as "unsupported") stays tracked on #320; this issue does not close it.
- The controls land on the integration detail surface that #321/#322 is rebuilding as the E10 sidecar. If that sidecar is absent from main at launch, the separately dispatched build posts a blocker on #345 instead of forking the detail surface.
- Composer resolution order becomes: per-integration manual override, then per-integration tuned winner, then the global default. The global COMPOSER_MODEL remains the fallback and the pre-tune default.

## Acceptance

- Each enabled integration carries a wired model (tuned or manually forced) and the composer resolves it per the order above; changing one integration's model changes no other integration's behavior.
- Auto-tune from the sidecar runs the battery, applies the winner, and shows the scores it decided on.
- The manual dropdown (E7) forces any candidate model; the forced choice survives restarts and is what the indicator shows.
- A newly onboarded integration starts its bakeoff by process and lands on a tuned model without a manual step.
- The two-color indicator renders on the integration list and detail: health half unchanged in meaning, model half matching the registry color for the wired model, contrast against the label text verified as rendered.
- The Dec 22 A/B reproduces under the shipped battery: plaid wires to the candidate model, homeassistant to the production model (or the battery's measured equivalents at build time).
