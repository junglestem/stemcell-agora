# System Heartbeat — Design Record

Status: approved by the owner Dec 22, 2026 (issue #349). Dispatch is HELD at the owner's direction until the current rounds of work settle; it is not auto-fired on any single merge. This record carries the design as ruled, including the Dec 22 amendments (seconds as the one language; manual as the narrow exception).


Owner design: ruled Dec 20, 2026 (one global beat) and completed Dec 22, 2026. Build after the current scheduler rounds land (PR #329 is the last of them).

### The beat
- ONE global beat for the whole deployment. Default **300s**. Never per-app.
- The primary beat is set by the tenant owner in the configuration sidecar.
- Internal storage and comparison in UTC; local time only at display.
- Data cuts land on beats only.

### Snapping
- Everything is expressed in **seconds** — one language everywhere (owner, Dec 22: the seconds-based manual cancels multiples as a way of expressing cadence).
- The beat is the grid, not the unit: default and auto cadences are beat-aligned (300s, 600s, 900s, 3000s at the default beat), and polls land on beat boundaries. Today's per-integration `cadence_seconds` stays a seconds value; the fleet currently sits at the 300s default.

### Modes (per integration, in its configuration sidecar)
- **Auto — the default.** The system tunes the back-off when required: API throttling pressure, low observed change. Auto moves in beat-aligned steps (at the default beat: 300s → 600s → 900s → 3000s) and only ever backs off or returns toward the beat; it never goes sub-beat.
- **Manual override — the exception, for very narrow cases only** (owner, Dec 22). It is not the norm and not a routine tuning knob: if manual pins start accumulating, that is a smell — Auto should have handled the case, and the accumulation is worth surfacing rather than normalizing. Owner enters a cadence **in seconds** in the configuration sidecar — any value, including faster than the beat (e.g. 60s against a 300s beat). A manual pin is visible as an exception wherever the integration's beat shows, and its tag shows the seconds value.

### The tag
- Every integration's API configuration carries a **color-coded beat tag** (E8c two-segment badge family) showing its effective beat and timing — e.g. "Beat | 900s". The tag's value text is the cadence in seconds.
- Working assumption (Rexy, owner to correct): the color encodes mode — the standard color for global/auto, a distinct exception color for a manual pin — because the manual exception is what an operator needs to spot at a glance.

### Throttle waits
- An API-mandated wait (e.g. a rate-limit reset) is a floor, not a cadence: the next poll snaps to the first beat at or after the reset. Working assumption (Rexy, owner to correct) — this keeps the GoDaddy pacing behavior from PR #329 on the beat grid instead of off it.

### Scope of this build
- The collector's capture clock and the Integrations configuration surfaces. The global beat setting is the single source; the workflow and rules engines read it when they build out — no second clock is introduced for them later.

### Acceptance
- With the beat at 300s, every enabled integration on a default or Auto cadence lands its polls on beat boundaries at its effective cadence; changing the primary beat re-bases every beat-aligned cadence without touching each integration. A manual pin keeps the authorized sub-beat exception.
- An integration under throttle pressure backs off in beat-aligned steps and returns as pressure clears, with the back-off visible in its tag.
- A manual pin survives collector restarts and shows as the exception color until returned to Auto.
