# Data retention and read routing

**Summary**: ABOS stages source data in a rolling 12-month window, enforced at capture and by purge, and answers queries from that staged data by default — a query that explicitly asks beyond the window is routed to the source system itself.

**Sources**: The standard is documented in open jstem-devops PR #201, [Data retention and read routing — the rolling 12-month window](https://github.com/junglestem/jstem-devops/pull/201) (STD-DATA-08, STD-DATA-09, STD-DATA-10), ruled 2026-12-30. Decision records: [jstem-devops #198](https://github.com/junglestem/jstem-devops/issues/198) (retention) and [jstem-devops #185](https://github.com/junglestem/jstem-devops/issues/185) (routing). This page states the doctrine for ABOS readers; where this page and the standard differ, the standard governs.

**Last updated**: 2026-12-30

---

## Retention

ABOS is not an archive and not a replacement for the line-of-business applications. It is a day-to-day operations tool, and the staged store (the shed) holds a rolling 12 months of data. The source systems hold the deep record.

The window applies at both ends:

- **At capture (the front door)**, a record is staged only if its catalog-declared date — the transaction date, last-updated date, or series entry date the dataset's catalog declares — is inside the window.
- **On the shelf (the back end)**, superseded observations become eligible for the scheduled sweep when either their capture age or their declared record age crosses 12 months. The sweep preserves current pointers and the payload anchors needed by retained Dittos. A complete source capture can retire a current record under its normal reconciliation rules. Websites probe history follows the poller's 30-day declaration.

The window governs staged source data and its observation history. Authored ABOS assets — workflow programs, boards, runbooks — are the tool itself, not captured data. A tighter per-integration window declared for a specific integration stands alongside this one; 12 months is the ceiling.

Year-over-year questions are not answered from the shed — the data is not there. They are answered through the bypass below. Dormant records do not earn their keep: a record the source has not touched inside the window does not stay staged.

## The window

The barrier is **B = today (UTC) minus 12 calendar months** — calendar months, not 365 days, with month-end subtraction clamped to the last valid day of the target month.

The window is half-open, **[B, ∞)**: a record is in the window when its declared date is on or after B. B itself is the oldest staged day. The collector's capture gate, the purge, and the query router must all compute B using one shared function so they agree on the boundary.

## Read routing

Queries in Analytics are answered from the shed by default, across the rolling 12-month history.

Each date belongs to one territory. The shed stores and serves dates on or after B, including B itself. Dates before B are reachable only through the source API bypass. Each query is answered wholly from one route. A query with an explicit end routes wholly to the source API when the end precedes B or the bounded range includes a day before B. A query without an explicit end stays on the shed.

Bypass answers are never staged: the poll leaves nothing in the shed, and the front door is unchanged. A bypass answer states its source and its as-of plainly. Freshness is shown everywhere as the data's age or as-of time, never as a "stale" verdict. Where a source API cannot serve a date-bounded query, that is reported plainly. The live bypass poll runs inside the web request under the existing Gunicorn worker timeout. A longer, separately configured source read budget remains under consideration in #757. Submit controls and query cancellation are tracked in #758.

There is no switch for the bypass. Asking for a date outside the window is what routes the query — the ask is the switch.

Workflows are unaffected: they read facts from the shed only, as before. The bypass is for queries in Analytics; live API calls from workflows remain for actions in external systems only.
