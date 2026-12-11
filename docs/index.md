# Documentation index

Start here. Every document collection in this repo is linked from this page, and every collection is added here when it is created.

## Product definition

Agora is jungleSTEM's business operations product for process manufacturers, built first for Eagle Bridges as its BatchMaster replacement. It covers **formulation** (a versioned formulation library, batch scaling), **production** (production runs with QC checkpoints; the workflow instance's audit trail is the electronic batch record) and **orders** (external order/CRM ingest into order workflows), all on a business rules/workflow engine. It also hosts the suite's **kernel tier**: central identity (RBAC + SSO), the CRM location registry, and the notification substrate shared by Canopy and Moab.

Scope discipline: operational back office only. Financials stay in the client's accounting system of record, joined by an integration seam; no general ledger. Inventory (RFID) is explicitly later. Modules go live one at a time (strangler pattern). Decisions live in the design record below, not in this repo.

## Module map

A module is present when its app is in `INSTALLED_APPS`; there are no feature flags. Cross-app calls go only through `apps.<app>.services` (enforced by `lint-imports`).

| Module | Status | Role |
| --- | --- | --- |
| `apps.core` | **installed** | The shell: `/healthz`, base layout and theme, Agora favicon, the suite icon bar (signed-in surfaces only), UTC/viewer-local time helpers, the login throttle. |
| `apps.outbox` | **installed** | Transactional email through an outbox; the only code in Agora that sends mail, by SMTP to the suite mail relay. |
| `relay/` | **built** (not an app) | The suite mail relay (stemcell-agora #62): a private service in the worker tier, SMTP submission in with a credential per service, Microsoft Graph out as the notifications mailbox. [mail-relay.md](mail-relay.md) |
| `apps.tenancy`, `apps.accounts`, `apps.access` | **installed** (kernel K1) | Identity and org-tree RBAC: tenants and the org tree, the custom user model and memberships, the role catalog, grants with `can_grant` ceilings, the single policy path and the append-only audit. [rbac.md](rbac.md) |
| `apps.locations` | **installed** (kernel K1) | The CRM location registry uses one location model; a production site is a location type. Tenant sites and client sites, client companies, and the site-kind rules (tenant sites produce and never receive; client sites only receive). [rbac.md](rbac.md) |
| `apps.oidc` | **installed** (kernel K1) | The OIDC issuer (django-oauth-toolkit), the one-way identity sync feed for read-only client caches, and the push worker that delivers identity changes to registered consumers. Central SSO spans STEMcell apps (#25), with one identity instance per client stack (ruling 1) and Agora as the sole writer (ruling 5). [consumer-contract.md](consumer-contract.md) (what Moab and Canopy build against), [oidc-clients.md](oidc-clients.md), [sync-push.md](sync-push.md) (identity changes and revocations pushed to consumers), [sync-feed.md](sync-feed.md) (initial sync and recovery), [claims v1](schema/claims-v1.md) |
| `apps.units` | **installed** (issue #52) | Operations/Units: units, containers and quantity patterns (a container's pattern overrides its unit's), the starter set, read-only for tenant administrators and authored by the tenant owner; Agora-provided reference data that consumer stacks read through `GET /sync/v1/reference/units`. [units.md](units.md) |
| `apps.breakglass` | **installed** (kernel K1) | The one break-glass local account: unadvertised path, narrow scope, every use logged. [breakglass.md](breakglass.md) |
| `apps.console` | **installed** (kernel K1) | The one HTMX management UI, at tenant scope only (the tenant owner is the top in-app authority; there is no platform layer). |
| `apps.notifications` | **installed** (events panel only) | Agora's business events (order updated, shipped, backlogged, complete, confirmed; shipping commitment missed; low inventory) and the signed-in events right panel that reads them, Canopy's panel mechanics over Agora's own records. A viewer sees the events of the sites and types they opted into, per site and individually switchable (there is no master switch; device-level control is the person's own); the domain is business events only (device telemetry is Canopy's). Producers call `apps.notifications.services.record_event`; none exist yet. |
| `apps.logs` | **installed** | The admin logs (owner ruling on #48): status changes, notifications, sign-offs and system events, read-only in the console as a rolling 48-hour window, kept 12 months and trimmed. A business-process audit trail as well as a troubleshooting aid. [rbac.md](rbac.md) |
| notifications (kernel), the rest | planned | Notification substrate shared by Canopy and Moab (the outbox is its first piece). Alerts ship through Canopy/Grafana rather than a notifier of our own (jstem-devops #52, the historical alert-delivery note, not the engine spike). |
| formulation | planned | Versioned formulation library, batch scaling. |
| production | planned | Production runs, QC checkpoints, the electronic batch record. |
| orders | planned | External order/CRM ingest into order workflows. |
| `apps.rules` | **installed** (engines E1, issue #85) | The rules engine core: versioned, immutable GoRules ZEN decision definitions (stored as text, hash-checked, frozen by the database once published), the loader callback, JDM lint (function nodes refused), and `apps.rules.services.evaluate`, which validates the input shape first and fails closed, returning the decision evidence. No workflow integration yet (E2 onward). [Execution spec §4](planning/engines-execution-spec.md) |
| `apps.workflow` | **installed** (engines E2, core only) | SpiffWorkflow embedded as a library (owner ruling, Dec 8): process definitions and instances as Postgres rows, the transactional runner, the handler registry, and the `start` / `complete` / `deliver_message` / `tick` services. No WorkItem projection, event table, effects, drain or admin surface yet (E3–E6). [workflow.md](workflow.md) |

## Design record

- [#53](https://github.com/junglestem/jstem-devops/issues/53) — opportunity and rulings: the BatchMaster replacement for Eagle Bridges
- [#52](https://github.com/junglestem/jstem-devops/issues/52) — historical. The workflow-engine spike moved to stemcell-agora #15. Not the open spike of record.
- [#15](https://github.com/junglestem/stemcell-agora/issues/15) — the open spike of record: ZEN + SpiffWorkflow for Agora (moved from jstem-devops #52)
- [#51](https://github.com/junglestem/jstem-devops/issues/51) — Canopy platform direction (the stack Agora's notifications and twin state ride on)
- [#25](https://github.com/junglestem/jstem-devops/issues/25) — SSO and app-switcher pattern across STEMcell apps

## Planning

- [Kernel committee report](planning/kernel-committee-report.md) — the approved synthesis for the kernel tier (identity, RBAC, locations, notifications), with the owner's six rulings (§6) and the amendment log (§8)
- [Kernel S0 spike report](planning/kernel-s0-spike-report.md) — OIDC issuer, inheritance in claims, and the ruling-5 failover proven on the scaffold; findings and the recommended shape for K1 (code: [`spikes/kernel_s0/`](../spikes/kernel_s0/README.md), throwaway-grade)
- [Engines committee report](planning/engines-committee-report.md) — the Dec 9 synthesis for the workflow and rules engines (unanimous vote for Approach A, overruled on the async pattern by the owner's Dec 9 addendum at the end), with the chair's resolutions of the divergences (§5) and the four owner questions (§7); draft for owner approval
- [Engines execution spec](planning/engines-execution-spec.md) — Approach B as specified: embedded SpiffWorkflow + ZEN, Postgres outbox drained by Huey workers, Redis as the broker; draft for owner approval. §3 carries the E0 spike corrections (state blob is text, never JSONB)

## Repo

- [README](../README.md) — what Agora is, its shape, and how to develop it
- [Agent entry point](../AGENTS.md) — the short version for agents landing in this repo
- [Deploying and operating the kernel](deploy.md) — environment, deploy sequence, first deploy, routine operations
- [Work logs](worklog/) — one log per session, `<session-id>.md`; PR bodies carry the matching `Session:` line

## Knowledge base

- [Wiki](wiki/README.md) — the compiled wiki
- [Inbox](inbox/README.md) — notes dropped for ingest
- [Raw sources](raw/README.md) — source documents, read-only
- [Schema](schema/README.md) — the documentation standard
